"""Offline checks for two-model routing (router.py, LLM_ROUTER in agent.py); no keys used, no network:
   .venv/bin/python -m unittest discover -s tests -t . -v
"""
import asyncio, os, unittest
from types import SimpleNamespace
from unittest import mock

from livekit.agents import Agent, llm

import businesses, router

BIZ = businesses.load_business("ridgeline-plumbing")


def ctx(*turns, tool_output=False):
    """A chat context: system prompt, the opening line, then alternating caller/agent turns (caller first)."""
    c = llm.ChatContext.empty()
    c.add_message(role="system", content="You are Jessa.")
    c.add_message(role="assistant", content="Ridgeline Plumbing, this is Jessa. How can I help?")
    for i, t in enumerate(turns):
        c.add_message(role="user" if i % 2 == 0 else "assistant", content=t)
    if tool_output:
        c.items.append(llm.FunctionCall(call_id="c1", name="save_job", arguments="{}"))
        c.items.append(llm.FunctionCallOutput(call_id="c1", name="save_job", output="Saved.", is_error=False))
    return c


class Decide(unittest.TestCase):
    def tier(self, *turns, **kw):
        return router.decide(ctx(*turns, **kw))

    def test_simple_turns_stay_fast(self):
        for line in ["Hi, I've got a dripping kitchen tap.", "Can I get a quote for a new hot water system?",
                     "It's Tom.", "Oh four nine one, five seven oh, one one one.", "Yep that's right.",
                     "Coburg.", "What are your hours?", "After three this arvo is good.", "Thanks, bye."]:
            self.assertEqual(self.tier(line), ("fast", "simple"), line)

    def test_price_questions_go_smart(self):
        for line in ["How much is a call-out?", "What do you charge to look at a blocked drain?",
                     "Is there a call-out fee?", "Roughly what would that cost?", "Is it more than 200 dollars?"]:
            self.assertEqual(self.tier(line), ("smart", "price"), line)

    def test_bookings_and_reschedules_go_smart(self):
        for line in ["I need to reschedule Thursday's job.", "Can we move my booking to next week?",
                     "I want to cancel.", "Dave came out last week and it's still dripping."]:
            self.assertEqual(self.tier(line)[0], "smart", line)

    def test_upset_and_confused_callers_go_smart(self):
        self.assertEqual(self.tier("This is ridiculous, nobody called me back."), ("smart", "upset"))
        self.assertEqual(self.tier("Sorry, what do you mean?"), ("smart", "confused"))

    def test_emergencies_go_smart(self):
        self.assertEqual(self.tier("A pipe's burst under the sink and there's water everywhere!"), ("smart", "emergency"))
        self.assertEqual(self.tier("I can smell gas near the hot water unit."), ("smart", "emergency"))

    def test_upset_and_emergency_are_sticky_for_two_turns(self):
        turns = ["I'm sick of waiting, this is the third time I've rung.", "Sorry about that. What's your name?",
                 "Mark.", "Thanks Mark. And the suburb?"]
        self.assertEqual(self.tier(*turns, "Preston."), ("smart", "upset (earlier)"))
        self.assertEqual(self.tier(*turns, "Preston.", "And your number?", "Oh four one two..."), ("fast", "simple"))

    def test_long_turns_go_smart(self):
        self.assertEqual(self.tier(" ".join(["so"] * router.LONG_TURN_WORDS)), ("smart", "long"))

    def test_tool_follow_up_and_opening_stay_fast(self):
        self.assertEqual(self.tier("How much is a call-out?", tool_output=True), ("fast", "tool follow-up"))
        self.assertEqual(router.decide(ctx()), ("fast", "opening"))


async def drain(agen):
    return [c async for c in agen]


class AgentRouting(unittest.TestCase):
    """Which model llm_node actually streams from, with both models faked."""
    def setUp(self):
        import agent
        self.agent = agent
        self.r = agent.Receptionist(BIZ)
        self.fast_calls = []

        async def fake_default(ag, chat_ctx, tools, model_settings):
            self.fast_calls.append(chat_ctx)
            yield "fast reply"
        self.patches = [mock.patch.object(Agent.default, "llm_node", fake_default),
                        mock.patch.object(type(self.r), "session", new_callable=mock.PropertyMock,
                                          return_value=SimpleNamespace(conn_options=SimpleNamespace(llm_conn_options=None)))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()

    def smart(self, fail=False):
        class Stream:
            async def __aenter__(s):
                if fail: raise RuntimeError("smart model down")
                return s
            async def __aexit__(s, *a): return False
            def __aiter__(s):
                async def gen(): yield "smart reply"
                return gen()
        fake = mock.Mock()
        fake.chat.return_value = Stream()
        self.r._smart_llm = fake
        return fake

    def run_node(self, c):
        return asyncio.run(drain(self.r.llm_node(c, [], SimpleNamespace(tool_choice=None))))

    def test_router_off_by_default_is_todays_behaviour(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LLM_ROUTER", None)
            import importlib
            importlib.reload(self.agent)
            self.assertFalse(self.agent.LLM_ROUTER)
            self.assertEqual(self.agent.LLM_MODEL, os.environ.get("LLM_MODEL", "openai/gpt-4.1-mini"))
        fake = self.smart()
        with mock.patch.object(self.agent, "LLM_ROUTER", False):
            self.assertEqual(self.run_node(ctx("How much is a call-out?")), ["fast reply"])
        fake.chat.assert_not_called()

    def test_router_on_sends_hard_turns_to_the_smart_model(self):
        fake = self.smart()
        with mock.patch.object(self.agent, "LLM_ROUTER", True):
            self.assertEqual(self.run_node(ctx("How much is a call-out?")), ["smart reply"])
            self.assertEqual(self.run_node(ctx("It's Tom.")), ["fast reply"])
        self.assertEqual(fake.chat.call_count, 1)

    def test_smart_model_failure_falls_back_to_fast(self):
        self.smart(fail=True)
        with mock.patch.object(self.agent, "LLM_ROUTER", True):
            self.assertEqual(self.run_node(ctx("How much is a call-out?")), ["fast reply"])

    def test_router_ignored_outside_the_pipeline(self):
        fake = self.smart()
        with mock.patch.object(self.agent, "LLM_ROUTER", True), mock.patch.object(self.agent, "PIPELINE", False):
            self.assertFalse(self.r.routing)
            self.assertEqual(self.run_node(ctx("How much is a call-out?")), ["fast reply"])
        fake.chat.assert_not_called()


class CompareHarness(unittest.TestCase):
    def test_llm_usage_reads_costs_and_picks_from_the_worker_log(self):
        import compare, tempfile
        d = tempfile.mkdtemp()
        w = compare.Worker("router", d)
        room = "cmp-x-router-1"
        tail = f'"pid": 1, "room": "{room}", "agent_name": "cmp-router"}}\x1b[0m\n'
        open(w.log_path, "w").write(
            f'2026 - \x1b[32mINFO\x1b[0m receptionist - llm_router smart (upset (earlier)) -> openai/gpt-4.1 \x1b[90m{{{tail}'
            f'2026 - \x1b[32mINFO\x1b[0m livekit.agents - LLM metrics \x1b[90m{{"model_name": "openai/gpt-4.1", "ttft": 0.7, '
            f'"prompt_tokens": 2000, "prompt_cached_tokens": 1000, "completion_tokens": 100, {tail}'
            f'2026 - \x1b[32mINFO\x1b[0m receptionist - llm_router fast (simple) -> openai/gpt-4.1-mini \x1b[90m{{{tail}'
            '2026 - INFO livekit.agents - LLM metrics {"model_name": "openai/gpt-4.1", "ttft": 0.5, "prompt_tokens": 9, '
            '"prompt_cached_tokens": 0, "completion_tokens": 9, "room": "another-call"}\n')
        u = w.llm_usage(room)
        self.assertEqual(u["picks"], ["smart:upset (earlier)", "fast:simple"])
        self.assertEqual(u["models"]["openai/gpt-4.1"]["requests"], 1)
        self.assertAlmostEqual(u["models"]["openai/gpt-4.1"]["cost_usd"], (1000 * 2 + 1000 * 0.5 + 100 * 8) / 1e6)
        self.assertEqual(compare.VARIANTS["router"], {"MODE": "cascade", "LLM_ROUTER": "on"})


if __name__ == "__main__":
    unittest.main()
