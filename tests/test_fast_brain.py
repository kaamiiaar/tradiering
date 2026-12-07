"""The fast brain (2026-11-26): DeepSeek pinned to the fast hosts with thinking off and stop sequences, one example pick per
call kept in the cached prefix, the time in each reply's tail note instead of get_current_time, and the call-start warm-up."""
import asyncio, copy, datetime, json, os, unittest
from unittest import mock

import httpx
from livekit.agents import llm

import businesses, example_bank as eb, providers

KEYS = {"OPENROUTER_API_KEY": "or-test", "GEMINI_API_KEY": "g-test", "LIVEKIT_API_KEY": "lk", "LIVEKIT_API_SECRET": "lks"}
FAST = ("OPENROUTER_ORDER", "OPENROUTER_FALLBACKS", "LLM_FIRST_TOKEN_S", "LLM_REASONING", "LLM_STOP", "OPENROUTER_ONLY",
        "OPENROUTER_SORT", "OPENROUTER_PROVIDER", "EXAMPLES_PICK_AT", "JESSA_NOW_LINE", "EXAMPLES_PER_TURN")


def env(**kw):
    p = mock.patch.dict(os.environ, {**KEYS, **kw})
    p.start()
    for k in FAST:
        if k not in kw:
            os.environ.pop(k, None)
    return p


def run(coro):
    loop = asyncio.new_event_loop()      # not asyncio.run: it unsets the loop, which AgentSession() in other tests needs
    asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def biz():
    return copy.deepcopy(businesses.load_business("ridgeline-plumbing"))


def chat(*lines):
    c = llm.ChatContext.empty()
    c.add_message(role="system", content="instructions")
    c.add_message(role="assistant", content="Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?")
    for role, text in lines:
        c.add_message(role=role, content=text)
    return c


class Capture(httpx.AsyncBaseTransport):
    def __init__(self):
        self.bodies = []

    async def handle_async_request(self, request):
        self.bodies.append(json.loads(request.content))
        return httpx.Response(500, json={"error": "captured"})


class FastHost(unittest.TestCase):
    def setUp(self):
        self.addCleanup(env(JESSA_BRAIN="new", LLM_PROVIDER="", LLM_TEMPERATURE="", EXAMPLES="", TEACH_RULES="").stop)

    def test_new_brain_pins_the_fast_hosts_with_thinking_off(self):
        filled = providers.apply_brain()
        self.assertEqual(filled["OPENROUTER_ORDER"], "parasail,together,nebius")
        self.assertEqual(filled["LLM_FIRST_TOKEN_S"], "1.5")
        body = providers.openrouter_body()
        self.assertEqual(body["provider"]["order"], ["parasail", "together", "nebius"])
        self.assertIs(body["provider"]["allow_fallbacks"], False)
        self.assertIs(body["provider"]["zdr"], True)                 # prod's privacy settings kept
        self.assertEqual(body["provider"]["data_collection"], "deny")
        self.assertIn("deepseek", body["provider"]["ignore"])
        self.assertEqual(body["reasoning"], {"enabled": False})
        self.assertEqual(body["stop"], ["\nQ:", "\nA:", "\n→"])
        self.assertEqual(providers.ChainLLM([providers.Link("openrouter", "m", providers.make_one("openrouter", "m"))]).first_token_s, 1.5)

    def test_settings_still_override(self):
        os.environ.update(OPENROUTER_ORDER="nebius", LLM_REASONING="low", OPENROUTER_FALLBACKS="on")
        providers.apply_brain()
        body = providers.openrouter_body()
        self.assertEqual(body["provider"]["order"], ["nebius"])
        self.assertNotIn("allow_fallbacks", body["provider"])
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertNotIn("stop", body)                              # no stops with thinking on

    def test_without_openrouter_key_no_fast_host_settings(self):
        os.environ["OPENROUTER_API_KEY"] = ""
        self.assertNotIn("LLM_FIRST_TOKEN_S", providers.apply_brain())

    def test_the_request_carries_reasoning_and_stops(self):
        providers.apply_brain()
        cap = Capture()
        import openai
        client = openai.AsyncClient(api_key="x", base_url="https://openrouter.ai/api/v1", http_client=httpx.AsyncClient(transport=cap), max_retries=0)
        m = providers.make_one("openrouter", "deepseek/deepseek-v4.1-flash-1017", client=client)

        async def go():
            try:
                async with m.chat(chat_ctx=chat(("user", "hi"))) as s:
                    async for _ in s:
                        pass
            except Exception:
                pass
        run(go())
        b = cap.bodies[0]
        self.assertEqual(b["reasoning"], {"enabled": False})
        self.assertEqual(b["stop"], ["\nQ:", "\nA:", "\n→"])
        self.assertEqual(b["provider"]["order"][0], "parasail")


class CallStartAndWarmUp(unittest.TestCase):
    def setUp(self):
        self.addCleanup(env(JESSA_BRAIN="new", LLM_PROVIDER="", LLM_TEMPERATURE="", EXAMPLES="", TEACH_RULES="").stop)
        providers.apply_brain()

    def test_call_start_line_goes_before_the_opening_line(self):
        c = chat(("user", "my tap's leaking"))
        out = providers.with_call_start(c)
        self.assertEqual([it.role for it in out.items], ["system", "user", "assistant", "user"])
        self.assertEqual(out.items[1].text_content, providers.CALL_START)
        self.assertEqual(len(c.items), 3)                            # the call's own history is untouched
        plain = llm.ChatContext.empty()
        plain.add_message(role="user", content="hi")
        self.assertIs(providers.with_call_start(plain), plain)      # chats that don't start with Jessa (the in-app assistant)

    def test_warm_up_sends_the_real_prefix_with_one_token(self):
        import openai
        cap = Capture()
        client = openai.AsyncClient(api_key="x", base_url="https://openrouter.ai/api/v1", http_client=httpx.AsyncClient(transport=cap), max_retries=0)
        m = providers.make_one("openrouter", "deepseek/deepseek-v4.1-flash-1017", client=client)
        chain = providers.ChainLLM([providers.Link("openrouter", "deepseek/deepseek-v4.1-flash-1017", m)])
        start = chat()

        async def go():
            self.assertIsNone(await chain.warm(start))               # the captured 500: logged, never raised
            c = chat(("user", "my tap's leaking"))
            try:
                async with chain.chat(chat_ctx=c) as s:
                    async for _ in s:
                        pass
            except Exception:
                pass
        run(go())
        warm, turn = cap.bodies[0], cap.bodies[1]
        self.assertEqual(warm["max_tokens"], 1)
        self.assertEqual(warm["messages"][:3], turn["messages"][:3])   # system, call-start line, opening line
        self.assertEqual(warm["provider"], turn["provider"])
        self.assertEqual(warm.get("reasoning"), turn.get("reasoning"))
        self.assertEqual(len(start.items), 2)
        self.assertIsNot(chain._warm_llm, m)                         # its own LLM object (no metrics line), same HTTP client
        self.assertIs(chain._warm_llm._client, m._client)


class OnePickPerCall(unittest.TestCase):
    def setUp(self):
        self.addCleanup(env(JESSA_BRAIN="new", EXAMPLES="bank", TEACH_RULES="off").stop)

    def test_whole_bank_by_default(self):
        """2026-11-26: "ok give the whole bank then": the whole library in the prompt, only the time note per turn."""
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EXAMPLES_PICK_AT", None)
            self.assertEqual(eb.pick_at(), "whole")
            pick = eb.CallPick(biz())
            c = chat(("user", "my hot water system has stopped working, no hot water at all"))
            out = pick.context(c, "It's Tuesday.")
            self.assertEqual(len(out.items), len(c.items) + 1)
            self.assertNotIn("Parts of example calls", out.items[-1].text_content)
            lib = eb.library_for(biz())
            self.assertEqual(len(lib.starters()), len(lib.convs))

    @mock.patch.dict(os.environ, {"EXAMPLES_PICK_AT": "windows"})
    def test_windows_by_default_fresh_and_small_at_the_end(self):
        pick = eb.CallPick(biz())
        c = chat(("user", "my hot water system has stopped working, no hot water at all"))
        out = pick.context(c, "It's Tuesday.")
        self.assertEqual(len(out.items), len(c.items) + 1)              # history untouched, one note at the end
        note = out.items[-1].text_content
        self.assertTrue(note.startswith("Parts of example calls like this one"))
        self.assertTrue(note.endswith("# Right now\nIt's Tuesday."))
        self.assertEqual(note.count("\n\nQ: ") + note.count("\n\nA: "), eb.WINDOWS)
        self.assertLess(len(note), 3000)
        c.add_message(role="assistant", content="Gas or electric?")
        c.add_message(role="user", content="can I pay by card when he comes?")
        self.assertNotEqual(pick.context(c, "It's Tuesday.").items[-1].text_content, note)   # picked again for this reply

    def test_one_pick_kept_after_the_first_real_line(self):
        os.environ["EXAMPLES_PICK_AT"] = "first"
        b = biz()
        pick = eb.CallPick(b)
        c = chat(("user", "Hi, is this the plumber?"))
        out = pick.context(c, "It's Tuesday.")
        self.assertIsNone(pick.anchor)                                 # too thin to pick on: wait for the next line
        self.assertEqual(out.items[-1].text_content, "# Right now\nIt's Tuesday.")
        c.add_message(role="assistant", content="Yes, how can I help?")
        c.add_message(role="user", content="my hot water system has stopped working, no hot water at all")
        out1 = pick.context(c, "It's Tuesday 2:10 pm.")
        first_pick = pick.text
        self.assertIn("More example calls like this one", first_pick)
        self.assertEqual(out1.items[5].text_content, first_pick)        # right after the caller's line it was picked on
        c.add_message(role="assistant", content="Gas or electric?")
        c.add_message(role="user", content="gas. Can I pay by card?")
        out2 = pick.context(c, "It's Tuesday 2:11 pm.")
        self.assertEqual(pick.text, first_pick)                         # not picked again
        # everything before the newest lines is the same as the last request: the prompt cache covers it
        self.assertEqual([it.text_content for it in out1.items[:-1]], [it.text_content for it in out2.items[:6]])
        self.assertEqual(out2.items[-1].text_content, "# Right now\nIt's Tuesday 2:11 pm.")
        self.assertEqual(sum(1 for it in out2.items if it.role == "system"), 3)

    def test_turn_mode_keeps_the_fresh_pick(self):
        os.environ["EXAMPLES_PICK_AT"] = "turn"
        pick = eb.CallPick(biz())
        out = pick.context(chat(("user", "my hot water system has stopped working")), "It's Tuesday.")
        self.assertIn("Example calls like this one, for your next reply", out.items[-2].text_content)
        self.assertEqual(out.items[-1].text_content, "# Right now\nIt's Tuesday.")

    def test_priority_rules_repeated_in_the_tail(self):
        b = biz()
        with mock.patch.object(eb, "tradie_rules", return_value=["Always ask for photos."]):
            tail = eb.now_tail("It's Tuesday.", b)
        self.assertIn("# Right now\nIt's Tuesday.", tail)
        self.assertIn("- Always ask for photos.", tail)


class NoTimeTool(unittest.TestCase):
    def setUp(self):
        self.addCleanup(env(JESSA_BRAIN="new", EXAMPLES="bank").stop)

    def test_examples_lose_the_time_tool_and_its_one_sec(self):
        lines = [("Q", "can someone call me back tonight?"), ("A", "Thanks Sanjay, one sec."), ("call", "get_current_time {}"),
                 ("result", "It's late."), ("A", "Dave's finished for the day, does that work?"), ("Q", "Yep.")]
        self.assertEqual(eb.no_time_tool(lines), [("Q", "can someone call me back tonight?"),
                                                  ("A", "Thanks Sanjay. Dave's finished for the day, does that work?"), ("Q", "Yep.")])
        lines = [("Q", "will anyone call today?"), ("A", "One sec."), ("call", "get_current_time {}"), ("result", "x"), ("A", "Today.")]
        self.assertEqual(eb.no_time_tool(lines), [("Q", "will anyone call today?"), ("A", "Today.")])
        for name in eb.files():
            for c in eb._read(name):
                self.assertNotIn("get_current_time", eb.render([c], eb.values(biz())), c.id)

    def test_receptionist_has_no_time_tool_and_says_where_the_time_is(self):
        import agent
        r = agent.Receptionist(biz())
        self.assertNotIn("get_current_time", [t.id for t in r.tools])
        self.assertNotIn("get_current_time", r.instructions)
        self.assertIn('"Right now" note', r.instructions)
        line = agent.now_line(biz(), datetime.datetime(2026, 11, 24, 14, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=11))))
        self.assertEqual(line, "It's Tuesday 24 November, 2:10 pm Melbourne time. The business is open, so Dave can call back today.")

    def test_off_keeps_the_tool(self):
        os.environ["JESSA_NOW_LINE"] = "off"
        import agent
        r = agent.Receptionist(biz())
        self.assertIn("get_current_time", [t.id for t in r.tools])
        self.assertIn("get_current_time", r.instructions)


if __name__ == "__main__":
    unittest.main()
