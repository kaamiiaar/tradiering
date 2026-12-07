"""Offline checks for providers.py (direct models, the fallback chain, env selection and rollback); no keys used, no
network (OpenRouter is a fake HTTP transport):
   .venv/bin/python -m unittest tests.test_providers -v
"""
import asyncio, json, os, unittest
from unittest import mock

import httpx
from livekit.agents import APIConnectionError, APIConnectOptions, inference, llm

import businesses, providers

BIZ = businesses.load_business("ridgeline-plumbing")
CLEAN = {k: "" for k in ("JESSA_BRAIN", "LLM_PROVIDER", "LLM_MODEL", "LLM_MODEL_SMART", "STT_PROVIDER", "STT_FALLBACK",
                         "OPENROUTER_PROVIDER", "LLM_PROMPT_PROFILE")}
KEYS = {"OPENROUTER_API_KEY": "or-test", "GEMINI_API_KEY": "g-test", "LIVEKIT_API_KEY": "lk", "LIVEKIT_API_SECRET": "lks"}


def env(**kw):
    """A clean model env (no LLM_FALLBACK unless given) plus kw."""
    base = {**CLEAN, **kw}
    patch = mock.patch.dict(os.environ, base)
    patch.start()
    if "LLM_FALLBACK" not in kw:
        os.environ.pop("LLM_FALLBACK", None)
    return patch


def chat_ctx():
    c = llm.ChatContext.empty()
    c.add_message(role="system", content="You are Jessa.")
    c.add_message(role="user", content="My hot water's gone, I'm in Preston.")
    return c


def chunk(text=None, tool=None, usage=False):
    if usage:
        return llm.ChatChunk(id="u", usage=llm.CompletionUsage(completion_tokens=1, prompt_tokens=10, total_tokens=11))
    calls = [llm.FunctionToolCall(name=tool, arguments='{"name": "Tom"}', call_id="c1")] if tool else []
    return llm.ChatChunk(id="x", delta=llm.ChoiceDelta(role="assistant", content=text, tool_calls=calls))


class FakeLLM(llm.LLM):
    """A model that waits `delay` seconds, then sends `chunks` (a str fails with that message instead)."""

    def __init__(self, name, steps):
        super().__init__()
        self.name, self.steps, self.calls, self.seen = name, steps, 0, []

    @property
    def model(self):
        return self.name

    def chat(self, *, chat_ctx, tools=None, conn_options=APIConnectOptions(max_retry=0), **kw):
        self.calls += 1
        self.seen.append(chat_ctx)
        return FakeStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class FakeStream(llm.LLMStream):
    async def _run(self):
        for step in self._llm.steps:
            if isinstance(step, (int, float)):
                await asyncio.sleep(step)
            elif isinstance(step, str):
                raise APIConnectionError(step, retryable=False)
            else:
                self._event_ch.send_nowait(step)


async def collect(model, ctx=None):
    out = []
    async with model.chat(chat_ctx=ctx or chat_ctx(), conn_options=APIConnectOptions(max_retry=0)) as s:
        async for c in s:
            out.append(c)
    return out


def text_of(chunks):
    return "".join(c.delta.content or "" for c in chunks if c.delta)


class Chain(unittest.TestCase):
    def setUp(self):
        providers._down_until.clear()
        self.addCleanup(providers._down_until.clear)
        p = env(**KEYS)
        self.addCleanup(p.stop)

    def chain(self, *fakes, first=0.3):
        return providers.ChainLLM([providers.Link(p, f.name, f) for p, f in fakes], first_token_s=first)

    def test_primary_answers(self):
        a, b = FakeLLM("deepseek", [0.01, chunk("Hi")]), FakeLLM("gemini", [chunk("no")])
        m = self.chain(("openrouter", a), ("gemini", b))
        self.assertEqual(text_of(asyncio.run(collect(m))), "Hi")
        self.assertEqual((a.calls, b.calls), (1, 0))
        self.assertEqual(m.last_answered, "openrouter:deepseek")

    def test_no_first_token_hands_turn_to_next(self):
        a, b = FakeLLM("deepseek", [5, chunk("late")]), FakeLLM("gemini", [chunk("From Gemini")])
        m = self.chain(("openrouter", a), ("gemini", b), first=0.2)
        out = asyncio.run(collect(m))
        self.assertEqual(text_of(out), "From Gemini")
        self.assertEqual(m.last_answered, "gemini:gemini")
        self.assertFalse(providers.is_down("openrouter"))   # a slow turn isn't a dead provider

    def test_usage_alone_doesnt_count_as_a_start(self):
        a, b = FakeLLM("deepseek", [chunk(usage=True), 5]), FakeLLM("gemini", [chunk("ok")])
        out = asyncio.run(collect(self.chain(("openrouter", a), ("gemini", b), first=0.2)))
        self.assertEqual(text_of(out), "ok")

    def test_error_falls_back(self):
        a, b = FakeLLM("deepseek", ["503 upstream overloaded"]), FakeLLM("gemini", [chunk("ok")])
        self.assertEqual(text_of(asyncio.run(collect(self.chain(("openrouter", a), ("gemini", b))))), "ok")
        self.assertFalse(providers.is_down("openrouter"))

    def test_quota_and_refused_key_skip_the_provider(self):
        for msg in ("402 insufficient credits", "401 invalid api key", "429 RESOURCE_EXHAUSTED quota"):
            providers._down_until.clear()
            a, b = FakeLLM("deepseek", [msg]), FakeLLM("gemini", [chunk("ok")])
            m = self.chain(("openrouter", a), ("gemini", b))
            asyncio.run(collect(m))
            self.assertTrue(providers.is_down("openrouter"), msg)
            asyncio.run(collect(m))              # next turn goes straight to Gemini
            self.assertEqual((a.calls, b.calls), (1, 2), msg)

    def test_all_down_still_tries_the_last(self):
        a, b = FakeLLM("deepseek", ["401 unauthorized"]), FakeLLM("gemini", ["401 unauthorized"])
        m = self.chain(("openrouter", a), ("gemini", b))
        with self.assertRaises(APIConnectionError):
            asyncio.run(collect(m))
        b.steps = [chunk("back")]
        self.assertEqual(text_of(asyncio.run(collect(m))), "back")

    def test_failure_after_reply_started_is_not_retried(self):
        a, b = FakeLLM("deepseek", [chunk("Righto, "), "connection reset"]), FakeLLM("gemini", [chunk("second")])
        m = self.chain(("openrouter", a), ("gemini", b))
        with self.assertRaises(APIConnectionError):
            asyncio.run(collect(m))
        self.assertEqual(b.calls, 0)

    def test_tool_call_counts_as_a_start_and_passes_through(self):
        a, b = FakeLLM("deepseek", [chunk(tool="save_job")]), FakeLLM("gemini", [chunk("no")])
        out = asyncio.run(collect(self.chain(("openrouter", a), ("gemini", b))))
        calls = [t for c in out if c.delta for t in c.delta.tool_calls]
        self.assertEqual([t.name for t in calls], ["save_job"])
        self.assertEqual(b.calls, 0)

    def test_last_model_has_no_first_token_limit(self):
        a, b = FakeLLM("deepseek", ["boom"]), FakeLLM("gemini", [0.4, chunk("slow but fine")])
        out = asyncio.run(collect(self.chain(("openrouter", a), ("gemini", b), first=0.1)))
        self.assertEqual(text_of(out), "slow but fine")

    def test_prompt_profile_goes_to_the_answering_model_only(self):
        a, b = FakeLLM("deepseek/x", ["boom"]), FakeLLM("gemini-x", [chunk("ok")])
        texts = {"deepseek": "DeepSeek add-on.", "gemini": ""}
        with mock.patch.object(providers, "profile_text", lambda p: texts.get(p, "")):
            asyncio.run(collect(self.chain(("openrouter", a), ("gemini", b))))
        sys_a = [m.text_content for m in a.seen[0].items if m.type == "message" and m.role == "system"]
        sys_b = [m.text_content for m in b.seen[0].items if m.type == "message" and m.role == "system"]
        self.assertEqual(sys_a, ["You are Jessa.", "DeepSeek add-on."])
        self.assertEqual(sys_b, ["You are Jessa."])

    def test_empty_profile_files_change_nothing(self):
        for fam in ("deepseek", "gemini", "openai"):
            self.assertEqual(providers.profile_text(fam), "", fam)
        c = chat_ctx()
        self.assertIs(providers.with_profile(c, "openrouter", "deepseek/deepseek-v4.1-flash-1017"), c)


class Selection(unittest.TestCase):
    def setUp(self):
        providers._down_until.clear()

    def test_default_is_exactly_livekit_inference(self):
        p = env(**KEYS)
        self.addCleanup(p.stop)
        m = providers.make_llm()
        self.assertIsInstance(m, inference.LLM)
        self.assertEqual(m.model, "openai/gpt-4.1-mini")
        self.assertEqual(providers.smart_spec(), "openai/gpt-4.1")
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "ELEVEN_API_KEY": ""}):
            self.assertEqual(providers.stt_chain(), ["livekit"])         # Deepgram via Inference is the default
            self.assertIsInstance(providers.make_stt(), inference.STT)

    def test_stt_default_is_deepgram(self):
        p = env(ELEVENLABS_API_KEY="e", **KEYS)
        self.addCleanup(p.stop)
        self.assertEqual(providers.stt_chain(), ["livekit"])

    def test_scribe_v3_with_inference_fallback(self):
        p = env(ELEVENLABS_API_KEY="e", STT_PROVIDER="elevenlabs", **KEYS)
        self.addCleanup(p.stop)
        self.assertEqual(providers.stt_chain(), ["elevenlabs", "livekit"])
        from livekit.plugins import elevenlabs
        s = providers.make_stt(BIZ)
        self.assertIsInstance(s, elevenlabs.STT)
        self.assertEqual(s._opts.model_id, "scribe_v3_live")
        self.assertTrue(s.capabilities.streaming)
        self.assertIn("Ridgeline Plumbing", s._opts.keyterms)
        # nova-3 through Inference gets the longer Deepgram list; STT_KEYTERMS=0 sends none
        n = providers.make_stt(BIZ, "livekit")
        self.assertEqual(n._opts.extra_kwargs.get("keyterm"), providers.stt_keyterms(BIZ, "deepgram"))
        with mock.patch.dict(os.environ, {"STT_KEYTERMS": "0"}):
            self.assertFalse(providers.make_stt(BIZ, "livekit")._opts.extra_kwargs.get("keyterm"))
        with mock.patch.dict(os.environ, {"STT_MODEL": "deepgram/flux-general-en", "FLUX_EOT_THRESHOLD": "0.75"}):
            f = providers.make_stt(BIZ, "livekit")
            self.assertEqual(f._opts.extra_kwargs.get("eot_threshold"), 0.75)
            self.assertIn("keyterm", f._opts.extra_kwargs)

    def test_stt_keyterms(self):
        flooring = {"name": "Hartwell", "owner": "John Smith", "trade": "flooring", "receptionist_name": "Jessa",
                    "area": "Bundoora, Heidelberg West and Heidelberg Heights", "services": "general flooring work"}
        t = providers.stt_keyterms(flooring)
        self.assertEqual(t[:4], ["Hartwell", "John", "Jessa", "flooring"])
        for w in ("hybrid", "laminate", "vinyl", "timber", "carpet", "tiles", "floorboards", "sanding", "polishing",
                  "Bundoora", "Heidelberg West", "Heidelberg Heights"):
            self.assertIn(w, t)
        self.assertEqual(providers._suburbs("Melbourne's northern and eastern suburbs"), [])
        self.assertEqual(providers.stt_keyterms(businesses.unmatched_business()), [])
        many = dict(flooring, services=", ".join(f"service number {i}" for i in range(80)),
                    area=", ".join(f"Suburb{i}" for i in range(30)))
        t = providers.stt_keyterms(many)
        self.assertTrue(len(t) <= providers.KEYTERM_MAX and sum(map(len, t)) <= providers.KEYTERM_MAX_CHARS)
        for trade in providers.TRADE_KEYTERMS:            # every app trade has its words
            self.assertGreater(len(providers.TRADE_KEYTERMS[trade]), 5)

    def test_old_llm_model_env_still_means_livekit(self):
        p = env(LLM_MODEL="openai/gpt-4.1-nano", **KEYS)
        self.addCleanup(p.stop)
        m = providers.make_llm()
        self.assertIsInstance(m, inference.LLM)
        self.assertEqual(m.model, "openai/gpt-4.1-nano")

    def test_openrouter_switch_and_chain(self):
        p = env(LLM_PROVIDER="openrouter", **KEYS)
        self.addCleanup(p.stop)
        m = providers.make_llm()
        self.assertIsInstance(m, providers.ChainLLM)
        self.assertEqual([l.name for l in m.links], ["openrouter:deepseek/deepseek-v4.1-flash-1017",
                                                     "gemini:gemini-3.5-flash-lite", "livekit:openai/gpt-4.1-mini"])
        self.assertEqual(providers.smart_spec(), "")          # the router stays off: every turn on DeepSeek

    def test_fallback_without_its_key_is_left_out(self):
        p = env(LLM_PROVIDER="openrouter", OPENROUTER_API_KEY="x", GEMINI_API_KEY="", GOOGLE_API_KEY="",
                LIVEKIT_API_KEY="", LIVEKIT_API_SECRET="")
        self.addCleanup(p.stop)
        self.assertEqual(providers.llm_chain(), [("openrouter", "deepseek/deepseek-v4.1-flash-1017")])

    def test_explicit_fallback_list(self):
        p = env(LLM_PROVIDER="gemini", LLM_FALLBACK="livekit:openai/gpt-4.1-mini, openrouter", **KEYS)
        self.addCleanup(p.stop)
        self.assertEqual(providers.llm_chain(), [("gemini", "gemini-3.5-flash-lite"), ("livekit", "openai/gpt-4.1-mini"),
                                                 ("openrouter", "deepseek/deepseek-v4.1-flash-1017")])

    def test_livekit_with_a_fallback_is_a_chain(self):
        p = env(LLM_FALLBACK="gemini", **KEYS)
        self.addCleanup(p.stop)
        self.assertIsInstance(providers.make_llm(), providers.ChainLLM)

    def test_rollback_is_env_only(self):
        p = env(LLM_PROVIDER="livekit", LLM_FALLBACK="", **KEYS)
        self.addCleanup(p.stop)
        self.assertIsInstance(providers.make_llm(), inference.LLM)

    def test_specs(self):
        self.assertEqual(providers.parse_spec("google-direct:gemini-3.8-flash"), ("gemini", "gemini-3.8-flash"))
        self.assertEqual(providers.parse_spec("openai/gpt-4.1"), ("livekit", "openai/gpt-4.1"))
        self.assertEqual(providers.parse_spec("openrouter"), ("openrouter", "deepseek/deepseek-v4.1-flash-1017"))

    def test_smart_spec_is_a_single_model(self):
        p = env(**KEYS)
        self.addCleanup(p.stop)
        self.assertIsInstance(providers.make_llm("openai/gpt-4.1"), inference.LLM)
        m = providers.make_llm("google-direct:gemini-3.8-flash")
        self.assertEqual([l.name for l in m.links], ["gemini:gemini-3.8-flash"])

    def test_openrouter_provider_object(self):
        p = env()
        self.addCleanup(p.stop)
        for k in ("OPENROUTER_IGNORE", "OPENROUTER_ZDR", "OPENROUTER_DATA_COLLECTION", "OPENROUTER_ONLY",
                  "OPENROUTER_ORDER", "OPENROUTER_SORT"):
            os.environ.pop(k, None)
        prov = providers.openrouter_provider()
        self.assertEqual(prov["data_collection"], "deny")
        self.assertTrue(prov["zdr"])
        for host in ("deepseek", "alibaba", "siliconflow", "novita", "baidu"):
            self.assertIn(host, prov["ignore"])
        with mock.patch.dict(os.environ, {"OPENROUTER_PROVIDER": '{"only": ["fireworks"]}'}):
            self.assertEqual(providers.openrouter_provider(), {"only": ["fireworks"]})

    def test_stt_options(self):
        p = env(STT_PROVIDER="elevenlabs", STT_FALLBACK="deepgram,livekit", ELEVENLABS_API_KEY="e", DEEPGRAM_API_KEY="",
                **KEYS)
        self.addCleanup(p.stop)
        self.assertEqual(providers.stt_chain(), ["elevenlabs", "livekit"])   # no Deepgram key: left out
        from livekit.plugins import elevenlabs
        self.assertIsInstance(providers.make_stt(BIZ), elevenlabs.STT)        # one provider per call, no FallbackAdapter
        self.assertIsInstance(providers.make_stt(BIZ, "livekit"), inference.STT)
        terms = providers.stt_keyterms(BIZ)
        self.assertEqual(terms[:4], ["Ridgeline Plumbing", "Dave", "Jessa", "plumbing"])
        self.assertIn("burst pipes", terms)
        self.assertTrue(len(terms) <= 50 and all(len(t) <= 50 for t in terms))
        # chosen at call start: Scribe down -> the next in the chain for the whole call; up -> Scribe
        with mock.patch.object(providers, "_scribe_ok", mock.AsyncMock(return_value=False)):
            self.assertEqual(asyncio.run(providers.pick_stt()), "livekit")
        with mock.patch.object(providers, "_scribe_ok", mock.AsyncMock(return_value=True)):
            self.assertEqual(asyncio.run(providers.pick_stt()), "elevenlabs")
        with mock.patch.dict(os.environ, {"STT_PROVIDER": "deepgram", "STT_FALLBACK": "", "DEEPGRAM_API_KEY": "d"}):
            from livekit.plugins import deepgram
            self.assertIsInstance(providers.make_stt(), deepgram.STT)


class Brain(unittest.TestCase):
    def brain_env(self, **kw):
        p = env(**{"JESSA_BRAIN": "", "LLM_TEMPERATURE": "", "EXAMPLES": "", "TEACH_RULES": "", **KEYS, **kw})
        self.addCleanup(p.stop)

    def test_legacy_is_the_default_and_fills_nothing(self):
        self.brain_env()
        self.assertEqual(providers.brain(), "legacy")
        self.assertEqual(providers.apply_brain(), {})
        self.assertIsInstance(providers.make_llm(), inference.LLM)
        self.assertEqual(providers.make_llm().model, "openai/gpt-4.1-mini")

    def test_new_without_openrouter_key_is_gemini_first(self):
        self.brain_env(JESSA_BRAIN="new", OPENROUTER_API_KEY="")
        filled = providers.apply_brain()
        self.assertEqual(filled, {"LLM_PROVIDER": "gemini", "LLM_TEMPERATURE": "0.2", "EXAMPLES": "bank", "TEACH_RULES": "on"})
        self.assertEqual(providers.llm_chain(), [("gemini", "gemini-3.5-flash-lite"), ("livekit", "openai/gpt-4.1-mini")])
        self.assertEqual(providers.smart_spec(), "")

    def test_new_with_openrouter_key_is_deepseek_first(self):
        self.brain_env(JESSA_BRAIN="new")
        providers.apply_brain()
        self.assertEqual([p for p, _ in providers.llm_chain()], ["openrouter", "gemini", "livekit"])

    def test_individual_envs_override_the_brain(self):
        self.brain_env(JESSA_BRAIN="new", LLM_PROVIDER="livekit", EXAMPLES="md")
        filled = providers.apply_brain()
        self.assertNotIn("LLM_PROVIDER", filled)
        self.assertEqual(os.environ["EXAMPLES"], "md")
        self.assertIsInstance(providers.make_llm(), inference.LLM)


class ToolFormat(unittest.TestCase):
    """The receptionist's real tools through each provider's request format."""

    def setUp(self):
        import agent
        self.tools = agent.Receptionist(BIZ).tools
        p = env(**KEYS)
        self.addCleanup(p.stop)

    def test_openrouter_request_and_streamed_tool_call(self):
        sent = {}
        sse = "".join("data: " + json.dumps(d) + "\n\n" for d in [
            {"id": "g1", "provider": "Fireworks", "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                {"index": 0, "id": "call_1", "type": "function", "function": {"name": "save_job", "arguments": ""}}]}}]},
            {"id": "g1", "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": '{"name": "Tom", "suburb": "Preston"}'}}]}}]},
            {"id": "g1", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
             "usage": {"prompt_tokens": 900, "completion_tokens": 20, "total_tokens": 920}},
        ]) + "data: [DONE]\n\n"

        def handler(request):
            sent["url"] = str(request.url)
            sent["body"] = json.loads(request.content)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())

        import openai as oa
        client = oa.AsyncClient(api_key="or-test", base_url="https://openrouter.ai/api/v1",
                                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        m = providers.make_one("openrouter", "deepseek/deepseek-v4.1-flash-1017", client=client)

        async def run():
            out = []
            async with m.chat(chat_ctx=chat_ctx(), tools=self.tools, conn_options=APIConnectOptions(max_retry=0)) as s:
                async for c in s:
                    out.append(c)
            return out
        out = asyncio.run(run())
        body = sent["body"]
        self.assertTrue(sent["url"].endswith("/chat/completions"))
        self.assertEqual(body["model"], "deepseek/deepseek-v4.1-flash-1017")
        self.assertEqual(body["temperature"], 0.2)
        self.assertIn("deepseek", body["provider"]["ignore"])
        self.assertEqual(body["provider"]["data_collection"], "deny")
        names = {t["function"]["name"] for t in body["tools"]}
        self.assertTrue({"save_job", "transfer_to_owner", "end_call"} <= names, names)
        save = next(t for t in body["tools"] if t["function"]["name"] == "save_job")["function"]["parameters"]
        self.assertIn("callback_number", save["properties"])
        calls = [t for c in out if c.delta for t in c.delta.tool_calls]
        self.assertEqual(calls[0].name, "save_job")
        self.assertEqual(json.loads(calls[0].arguments), {"name": "Tom", "suburb": "Preston"})

    def test_gemini_gets_a_placeholder_signature_for_another_models_call(self):
        from livekit.agents.llm import _provider_format
        m = providers.make_one("gemini", "gemini-3.5-flash-lite")
        c = chat_ctx()
        c.items.append(llm.FunctionCall(call_id="call_ds", name="save_job", arguments='{"name": "Tom"}'))
        c.items.append(llm.FunctionCallOutput(call_id="call_ds", name="save_job", output="Saved.", is_error=False))
        providers._gemini_signatures(providers.Link("gemini", m.model, m), c)
        turns, _ = _provider_format.google.to_chat_ctx(c, thought_signatures=m._thought_signatures)
        fc = [p for t in turns for p in t["parts"] if "function_call" in p]
        self.assertEqual(fc[0]["thought_signature"], providers.GEMINI_SKIP_SIGNATURE)
        tools = llm.ToolContext(self.tools).parse_function_tools("google")
        self.assertIn("save_job", {t["name"] for t in tools})


if __name__ == "__main__":
    unittest.main()
