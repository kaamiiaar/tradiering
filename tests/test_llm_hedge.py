"""Offline checks for the hedged request (LLM_HEDGE_HOSTS in providers.py): a slow DeepSeek host gets a second host
asked after LLM_HEDGE_S, the first to speak wins, the other never says anything, and only when both miss does the turn
go to Gemini. No keys, no network.
   .venv/bin/python -m unittest tests.test_llm_hedge -v
"""
import asyncio, json, time, unittest

import httpx
from livekit.agents import APIConnectionError, APIConnectOptions, llm

import providers
from tests.test_providers import FakeLLM, KEYS, chat_ctx, chunk, collect, env, text_of

MODEL = "deepseek/deepseek-v4.1-flash-1017"


def run(coro):
    """A fresh loop that is never set as the current one (asyncio.run would leave none, and test_phonic_mode, which
    runs after this file, needs asyncio.get_event_loop() to still make one)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class Hedge(unittest.TestCase):
    def setUp(self):
        providers._down_until.clear()
        self.addCleanup(providers._down_until.clear)
        p = env(**KEYS)
        self.addCleanup(p.stop)

    def chain(self, primary, hedges=(), gemini=None, first=1.0, hedge_s=0.1):
        link = providers.Link("openrouter", MODEL, primary, hedges=[(h.name, h) for h in hedges])
        links = [link] + ([providers.Link("gemini", "gemini-3.5-flash-lite", gemini)] if gemini else [])
        return providers.ChainLLM(links, first_token_s=first, hedge_s=hedge_s)

    def test_fast_primary_never_asks_the_hedge(self):
        a, h, g = FakeLLM("parasail", [0.01, chunk("Hi")]), FakeLLM("together", [chunk("no")]), FakeLLM("g", [chunk("no")])
        m = self.chain(a, [h], g)
        self.assertEqual(text_of(run(collect(m))), "Hi")
        self.assertEqual((a.calls, h.calls, g.calls), (1, 0, 0))
        self.assertEqual((m.last_answered, m.last_host), (f"openrouter:{MODEL}", ""))

    def test_slow_primary_hedge_answers_and_gemini_is_not_asked(self):
        a = FakeLLM("parasail", [5, chunk("late")])
        h = FakeLLM("together", [0.05, chunk("Hedge "), chunk("reply")])
        g = FakeLLM("g", [chunk("From Gemini")])
        m = self.chain(a, [h], g, first=1.0, hedge_s=0.1)
        t0 = time.monotonic()
        with self.assertLogs("receptionist.providers", "WARNING") as logs:
            out = run(collect(m))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(text_of(out), "Hedge reply")
        self.assertEqual((a.calls, h.calls, g.calls), (1, 1, 0))
        self.assertEqual((m.last_answered, m.last_host), (f"openrouter:{MODEL}", "together"))
        self.assertTrue(any("llm_hedge answered by" in l and "@together" in l for l in logs.output), logs.output)
        self.assertFalse(any("llm_fallback" in l for l in logs.output), logs.output)

    def test_primary_that_speaks_first_wins_and_the_hedge_says_nothing(self):
        # the hedge is asked at 0.1 s and would speak at 0.4 s; the primary speaks at 0.2 s: only its words go out
        a = FakeLLM("parasail", [0.2, chunk("One "), 0.3, chunk("two")])
        h = FakeLLM("together", [0.3, chunk("HEDGE")])
        m = self.chain(a, [h], first=2.0, hedge_s=0.1)
        out = run(collect(m))
        self.assertEqual(text_of(out), "One two")
        self.assertEqual((a.calls, h.calls), (1, 1))
        self.assertEqual(m.last_host, "")

    def test_no_double_speak_when_both_start_close_together(self):
        a = FakeLLM("parasail", [0.12, chunk("A1 "), 0.02, chunk("A2")])
        h = FakeLLM("together", [0.025, chunk("H1 "), chunk("H2")])          # asked at 0.1, speaks at about 0.125
        for _ in range(5):
            out = run(collect(self.chain(a, [h], first=2.0, hedge_s=0.1)))
            self.assertIn(text_of(out), ("A1 A2", "H1 H2"))

    def test_both_hosts_miss_then_gemini(self):
        a, h = FakeLLM("parasail", [5, chunk("late")]), FakeLLM("together", [5, chunk("late")])
        g = FakeLLM("g", [chunk("From Gemini")])
        m = self.chain(a, [h], g, first=0.3, hedge_s=0.1)
        t0 = time.monotonic()
        with self.assertLogs("receptionist.providers", "WARNING") as logs:
            out = run(collect(m))
        took = time.monotonic() - t0
        self.assertEqual(text_of(out), "From Gemini")
        self.assertEqual((a.calls, h.calls, g.calls), (1, 1, 1))
        self.assertLess(took, 0.8)                   # the limit counts from the first request, not from the hedge
        self.assertTrue(any("no first token in 0.3 s" in l and "-> gemini" in l for l in logs.output), logs.output)

    def test_hedge_after_the_limit_is_never_asked(self):
        a, h = FakeLLM("parasail", [5, chunk("late")]), FakeLLM("together", [chunk("no")])
        g = FakeLLM("g", [chunk("From Gemini")])
        m = self.chain(a, [h], g, first=0.2, hedge_s=0.5)
        with self.assertLogs("receptionist.providers", "WARNING"):
            self.assertEqual(text_of(run(collect(m))), "From Gemini")
        self.assertEqual(h.calls, 0)

    def test_primary_error_asks_the_hedge_at_once(self):
        a = FakeLLM("parasail", [0.01, "502 bad gateway"])
        h = FakeLLM("together", [chunk("Hedge")])
        g = FakeLLM("g", [chunk("no")])
        m = self.chain(a, [h], g, first=10, hedge_s=5)
        t0 = time.monotonic()
        with self.assertLogs("receptionist.providers", "WARNING"):
            self.assertEqual(text_of(run(collect(m))), "Hedge")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(g.calls, 0)

    def test_hedge_error_keeps_waiting_for_the_primary(self):
        a = FakeLLM("parasail", [0.3, chunk("Primary")])
        h = FakeLLM("together", ["503 overloaded"])
        g = FakeLLM("g", [chunk("no")])
        m = self.chain(a, [h], g, first=2.0, hedge_s=0.1)
        with self.assertLogs("receptionist.providers", "WARNING"):
            self.assertEqual(text_of(run(collect(m))), "Primary")
        self.assertEqual(g.calls, 0)

    def test_fatal_error_skips_the_hedge(self):
        a = FakeLLM("parasail", ["401 invalid api key"])
        h = FakeLLM("together", [chunk("no")])
        g = FakeLLM("g", [chunk("From Gemini")])
        m = self.chain(a, [h], g, first=2.0, hedge_s=0.5)
        with self.assertLogs("receptionist.providers", "WARNING"):
            self.assertEqual(text_of(run(collect(m))), "From Gemini")
        self.assertEqual(h.calls, 0)
        self.assertTrue(providers.is_down("openrouter"))

    def test_all_fail_on_the_last_model_raises(self):
        a, h = FakeLLM("parasail", ["502 a"]), FakeLLM("together", ["502 b"])
        m = self.chain(a, [h], first=2.0, hedge_s=0.1)
        with self.assertRaises(APIConnectionError) as e:
            run(collect(m))
        self.assertIn("@together", str(e.exception))

    def test_hedge_tool_call_and_usage_come_through_once(self):
        a = FakeLLM("parasail", [5, chunk("late")])
        h = FakeLLM("together", [chunk(usage=True), chunk(tool="transfer_to_owner"), chunk(usage=True)])
        m = self.chain(a, [h], first=2.0, hedge_s=0.05)
        with self.assertLogs("receptionist.providers", "WARNING"):
            out = run(collect(m))
        calls = [t.name for c in out if c.delta for t in c.delta.tool_calls]
        self.assertEqual(calls, ["transfer_to_owner"])
        self.assertEqual(sum(1 for c in out if c.usage), 2)

    def test_two_hedges_are_asked_one_after_another(self):
        a, h1 = FakeLLM("parasail", [5, chunk("late")]), FakeLLM("together", [5, chunk("late")])
        h2 = FakeLLM("coreweave", [chunk("Third")])
        m = self.chain(a, [h1, h2], first=2.0, hedge_s=0.1)
        t0 = time.monotonic()
        with self.assertLogs("receptionist.providers", "WARNING"):
            self.assertEqual(text_of(run(collect(m))), "Third")
        self.assertGreaterEqual(time.monotonic() - t0, 0.19)
        self.assertEqual(m.last_host, "coreweave")


class HedgeEnv(unittest.TestCase):
    def test_off_by_default(self):
        p = env(**KEYS, JESSA_BRAIN="new")
        self.addCleanup(p.stop)
        providers.apply_brain()
        m = providers.make_llm()
        self.assertEqual(m.links[0].hedges, [])

    def test_hosts_from_env_share_the_client_and_keep_the_data_rules(self):
        p = env(**KEYS, LLM_PROVIDER="openrouter", OPENROUTER_ORDER="parasail/fp8", OPENROUTER_FALLBACKS="off",
                LLM_HEDGE_HOSTS="together/fast, coreweave/fp8", LLM_HEDGE_S="0.7")
        self.addCleanup(p.stop)
        m = providers.make_llm()
        first = m.links[0]
        self.assertEqual([h for h, _ in first.hedges], ["together/fast", "coreweave/fp8"])
        self.assertEqual(m.hedge_s, 0.7)
        for host, h in first.hedges:
            self.assertIs(h._client, first.llm._client)
            prov = h._opts.extra_body["provider"]
            self.assertEqual(prov["order"], [host])
            self.assertIs(prov["allow_fallbacks"], False)
            self.assertIs(prov["zdr"], True)
            self.assertEqual(prov["data_collection"], "deny")
            self.assertIn("deepseek", prov["ignore"])
            self.assertEqual(h._opts.extra_body.get("reasoning"), first.llm._opts.extra_body.get("reasoning"))
        self.assertEqual(first.llm._opts.extra_body["provider"]["order"], ["parasail/fp8"])
        self.assertEqual([l.provider for l in m.links[1:]], ["gemini", "livekit"])

    def test_gemini_primary_gets_no_hedges(self):
        p = env(**KEYS, LLM_PROVIDER="gemini", LLM_HEDGE_HOSTS="together/fast")
        self.addCleanup(p.stop)
        self.assertEqual(providers.make_llm().links[0].hedges, [])


class HedgeHttp(unittest.TestCase):
    """End to end over a fake OpenRouter: the primary host stalls, the hedge's request (pinned to its host) answers."""

    def test_stalled_host_hedged_over_http(self):
        p = env(**KEYS, LLM_PROVIDER="openrouter", OPENROUTER_ORDER="parasail/fp8", OPENROUTER_FALLBACKS="off")
        self.addCleanup(p.stop)
        bodies, closed = [], []

        def sse(text):
            return "".join("data: " + json.dumps(d) + "\n\n" for d in [
                {"id": "g", "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}}]},
                {"id": "g", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 900, "completion_tokens": 5, "total_tokens": 905}}]) + "data: [DONE]\n\n"

        class Stall(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.sleep(5)
                yield sse("late").encode()

            async def aclose(self):
                closed.append(True)

        async def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            if body["provider"]["order"] == ["parasail/fp8"]:
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stall())
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse("From Together").encode())

        import openai as oa
        client = oa.AsyncClient(api_key="or-test", base_url="https://openrouter.ai/api/v1",
                                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        primary = providers.make_one("openrouter", MODEL, client=client)
        hedge = providers.make_one("openrouter", MODEL, client=client, hosts=["together/fast"])
        g = FakeLLM("g", [chunk("From Gemini")])
        m = providers.ChainLLM([providers.Link("openrouter", MODEL, primary, hedges=[("together/fast", hedge)]),
                                providers.Link("gemini", "gemini-3.5-flash-lite", g)], first_token_s=2.0, hedge_s=0.1)

        async def go():
            out = []
            async with m.chat(chat_ctx=chat_ctx(), conn_options=APIConnectOptions(max_retry=0)) as s:
                async for c in s:
                    out.append(c)
            return out
        t0 = time.monotonic()
        with self.assertLogs("receptionist.providers", "WARNING"):
            out = run(go())
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual(text_of(out), "From Together")
        self.assertEqual([b["provider"]["order"] for b in bodies], [["parasail/fp8"], ["together/fast"]])
        self.assertEqual(bodies[0]["messages"], bodies[1]["messages"])       # the very same request
        self.assertEqual(g.calls, 0)
        self.assertEqual(closed, [True])                                     # the stalled stream was closed, not leaked


if __name__ == "__main__":
    unittest.main()
