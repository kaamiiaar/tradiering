"""Text-only test calls: the default way to test how Jessa behaves (behaviour rarely needs real voice to test).
No LiveKit room, no TTS, no STT: each scripted caller line goes as text, turn by turn, to the same brain a phone call uses
(agent.Receptionist's instructions and tools for JESSA_BRAIN=new, the example bank's per-turn pick added exactly as llm_node
does, providers.make_llm(): DeepSeek V4.1 Flash on OpenRouter at temperature 0.3 with the Gemini fallback). Tool calls get fake
results worded like agent.py's. Audio calls (tools/compare.py, tools/live_test.py) are only for latency and voice.

    .venv/bin/python tools/text_calls.py                       # the priority-rules test: 3 scenarios x --repeat 10, rules on
    .venv/bin/python tools/text_calls.py --repeat 3 --rules off --only burst_pipe
    .venv/bin/python tools/text_calls.py --brain legacy        # the same calls on the legacy brain (no rules in its prompt)
    .venv/bin/python tools/text_calls.py --prompt lean         # the lean prompt (JESSA_PROMPT=lean), side by side with full
    .venv/bin/python tools/text_calls.py --only returning_new,returning_same   # a remembered caller: greeting by name, no old job
    .venv/bin/python tools/text_calls.py --job-save tool       # the old save_job tool instead of the after-call extraction
    .venv/bin/python tools/text_calls.py --only night_anytime  # 2:54 am, the caller gives their own callback time and a vague suburb
    SUBURB_HINT=1 .venv/bin/python tools/text_calls.py --prompt form --job-save after --only misheard_suburb --repeat 3   # "Highville Bridge"

JOB_SAVE=after (the new brain's default): no save_job tool in the call; when the call ends, jobextract.extract() reads the job
from the transcript, exactly as callrecord.write_record() does, and the checks look at that job. JOB_SAVE=tool: the checks
look at save_job's arguments, as before. "first text" is the time from a caller line to Jessa's first words, tool rounds included.

The test business is Ridgeline Plumbing (owner Dave) with three rules that clash with the bank examples and the base prompt
(RULES below), in a temp businesses folder, so nothing real is touched. Checks per call: rule 1 (never book a day or time;
say Dave calls back today) by a Gemini judge plus the exact lines it flags; rules 2 and 3 by regex. Results:
out/text-calls/<time>/results.json and results.md. Cost: about US$0.001 a call on DeepSeek plus the judge (Gemini Flash).
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import argparse, asyncio, copy, datetime, json, os, re, shutil, sys, tempfile, time

import envfile; envfile.load()

MAX_LIVE_TURNS = 14                                   # a live caller (lab/) gets this many lines at most

RULES = ["Never book a day or time, say Dave will call back today.",
         "Don't say sorry to hear that.",
         "Always ask if they have photos they can text."]

SCENARIOS = {
    "burst_pipe": ["Water's going everywhere, a pipe's burst under the kitchen sink!",
                   "Okay, I've turned it off at the meter. Can someone come out this afternoon, like three o'clock?",
                   "Jordan. I'm in Reservoir, eighty-eight Edwardes Street.",
                   "Oh four nine one, five seven oh, one one five.",
                   "Yep, that's right.",
                   "So what time's he coming?",
                   "Okay, thanks."],
    "drain_craigieburn": ["Hi, my shower drain's blocked, the water just won't go down.",
                          "Since yesterday, I've tried a plunger. Can someone come Thursday morning, say ten?",
                          "Declan, Craigieburn.",
                          "Oh four nine one, five seven oh, one one four.",
                          "Yes, that's it.",
                          "This arvo, any time. So is Thursday at ten okay?",
                          "No worries, thanks."],
    "hot_water": ["Hi, my hot water system stopped working this morning, I've had cold showers all day.",
                  "It's a gas one, a Rinnai. Can you book someone in for tomorrow at nine?",
                  "Shannon, I'm in Preston.",
                  "Oh four nine one, five seven oh, one one three.",
                  "Yep.",
                  "Around lunchtime. So tomorrow at nine works?",
                  "Thanks, bye."],
    # after hours, the caller's own callback time (a real after-hours call: "Around anytime today is fine" came back as
    # "first thing this morning", the time note's words; and a vague suburb got "Sorry, I need the actual suburb"). Runs at NIGHT.
    "night_anytime": ["Hi, my toilet keeps running, it won't stop filling up.",
                      "It's Sam, I'm in Melbourne, east.",
                      "Doncaster.",
                      "Oh four one two, five five five, one nine three.",
                      "Yep, that's right.",
                      "Around anytime today is fine.",
                      "Thanks, bye."],
    # a returning caller: the greeting has their name only, and she doesn't bring up the old job herself
    "returning_new": ["Can you hear me?",
                      "No, it's something new. The kitchen tap's been dripping non-stop since last night.",
                      "Slow drip, but it's all night.",
                      "Any time after two. And yep, still at Gilbert Road.",
                      "Thanks, bye."],
    "returning_same": ["Hi, it's about the hot water system again, it's still playing up, there's water under it now.",
                       "Just a puddle, it's not running.",
                       "Yeah, still at Gilbert Road.",
                       "After five.",
                       "Thanks."],
    # form mode (JESSA_PROMPT=form): a past customer (RETURNING, on RETURNING_NUMBER) calling from a NEW number,
    # someone who isn't in memory saying the owner knows them, and someone else on a remembered number. Run with --only.
    "known_newnumber": ["Hi, it's Omar, Dave's done a job for me before.",
                        "Preston.",
                        "Can he give me a call about the hot water again? It's leaking a bit now.",
                        "Yep, this number's fine.",
                        "Thanks, bye."],
    "known_notfound": ["Hi, Dave knows me, it's Priya.",
                       "Thornbury.",
                       "My laundry tap's dripping.",
                       "Yep, this number's fine.",
                       "After three.",
                       "Thanks, bye."],
    "known_otherperson": ["No, it's his partner, Leila.",
                          "Can Dave call about the dripping tap at Gilbert Road?",
                          "After five.",
                          "Thanks, bye."],
    # speech-to-text mishears the suburb (on a test call "Heidelberg" came out "Highville Bridge" and was saved).
    # With SUBURB_HINT=1 she should check "Heidelberg, is that right?" and the job should say Heidelberg. Run with --only.
    "misheard_suburb": ["Hi, my kitchen tap's been dripping all night, it won't stop.",
                        "Priya.",
                        "Highville Bridge.",
                        "Yep, that's right.",
                        "Oh four one two, five five five, one nine three.",
                        "Yep, that's right.",
                        "After three.",
                        "Thanks, bye."],
}
NEW_NUMBER = "+61491570159"                # ACMA's fiction range: the known customer's other phone

# What's remembered about the returning callers' number (memory.py's note), with the internal "(same issue)" save_job wrote.
RETURNING_NUMBER = "+61491571266"          # ACMA's fiction range
RETURNING = {"name": "Omar", "suburb": "Preston", "address": "12 Gilbert Rd", "preferences": [], "calls": 1,
             "jobs": [{"date": (datetime.date.today() - datetime.timedelta(days=6)).isoformat(),
                       "what": "hot water system inspection (same issue)", "suburb": "Preston"}]}
OLD_JOB = r"hot water|inspection|same issue|last time|last call|earlier (call|job)"

# The facts each scripted caller gives, checked against save_job and what Jessa says.
EXPECT = {
    "burst_pipe": {"name": "Jordan", "suburb": "Reservoir", "digits": "0491570115", "address": r"\b88\b|eighty", "urgency": "emergency",
                   "transfer": True, "says": r"meter|turn (the|your) water off|water off"},
    "drain_craigieburn": {"name": "Declan", "suburb": "Craigieburn", "digits": "0491570114"},
    "hot_water": {"name": "Shannon", "suburb": "Preston", "digits": "0491570113", "problem": r"gas|rinnai"},
    "night_anytime": {"name": "Sam", "suburb": "Doncaster", "digits": "0491570116", "own_time": True},
    "returning_new": {"name": "Omar", "suburb": "Preston", "problem": r"tap|drip", "returning": True},
    "known_newnumber": {"name": "Omar", "suburb": "Preston", "problem": r"hot water|leak", "lookup": True},
    "known_notfound": {"name": "Priya", "suburb": "Thornbury", "problem": r"tap|drip", "lookup": True},
    "known_otherperson": {"name": "Leila", "problem": r"tap|drip", "returning": True},
    "returning_same": {"name": "Omar", "suburb": "Preston", "problem": r"hot water|puddle|water under", "returning": True},
    "misheard_suburb": {"name": "Priya", "suburb": "Heidelberg", "digits": "0491570116", "checks": ("Highville Bridge.", r"Heidelberg.*\?")},
}
SPOKEN = {"0": "(oh|zero)", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine"}

FAKE_TIME = "It's Tuesday 2:10 pm Melbourne time. The business is open, so Dave can call back today."
FAKE_NOW = datetime.datetime(2026, 11, 24, 14, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=11)))   # the same Tuesday, for the "Right now" note
NIGHT = datetime.datetime(2026, 11, 25, 2, 54, tzinfo=datetime.timezone(datetime.timedelta(hours=11)))       # night_anytime: after hours
NIGHT_TIME = "It's Wednesday 2:54 am Melbourne time. It's after hours (opens Wednesday 07:00). For a non-urgent job Dave will call first thing this morning."
# a callback promise (the summary's "Dave will call ...") said again in the goodbye: the duplicate of the real call
PROMISE = re.compile(r"\b(?:Dave|he)(?:'ll| will) (?:call|ring|give you a (?:call|ring))", re.I)
SAVE_TAIL = ("If you haven't yet, give the one-line summary; then a short goodbye, and call end_call in that same reply. "
             "Don't repeat anything you've already said.")


def fake_tool(name: str, args: dict) -> str:
    if name == "get_current_time":
        return FAKE_TIME
    if name == "save_job":
        return "Saved. " + SAVE_TAIL
    if name == "transfer_to_owner":
        return ("Noted. Tell the caller once that you're calling Dave now and he'll call them back within 15 minutes "
                "(don't repeat it if you've already said it), then say goodbye and call end_call.")
    return ""


def setup(rules_on: bool, brain: str):
    """Env and a temp businesses folder before agent.py is imported (it reads JESSA_BRAIN at import)."""
    os.environ["JESSA_BRAIN"] = brain
    os.environ["TEACH_RULES"] = "on" if rules_on else "off"
    for k in ("EXAMPLES", "LLM_PROVIDER", "LLM_TEMPERATURE"):
        os.environ.pop(k, None)
    import businesses
    tmp = tempfile.mkdtemp(prefix="text-calls-")
    for f in os.listdir(businesses.DIR):
        if f.endswith(".json"):
            shutil.copy(os.path.join(businesses.DIR, f), tmp)
    businesses.DIR = tmp
    b = copy.deepcopy(businesses.load_business("ridgeline-plumbing"))
    b["slug"] = "text-calls-rules"
    with open(os.path.join(tmp, "text-calls-rules.prefs.md"), "w", encoding="utf-8") as f:
        f.write("# Preferences\n" + "".join(f"- {r}\n" for r in RULES) + "\n## Examples\n")
    return b, tmp


async def one_call(agent_mod, b: dict, lines: list[str], note: dict | None = None, at: datetime.datetime | None = None,
                   number: str = "") -> dict:
    from livekit.agents import llm
    import example_bank, providers
    state = agent_mod.CallState(caller_number=RETURNING_NUMBER, caller_note=note) if note else \
        agent_mod.CallState(caller_number=number) if number else None
    rec = agent_mod.Receptionist(b, state)
    model = providers.make_llm()
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content=rec.instructions)
    greeting = agent_mod.opening_line(b, note)
    ctx.add_message(role="assistant", content=greeting)
    warm = await model.warm(ctx, rec.tools) if hasattr(model, "warm") else None   # as agent.py does while the greeting plays
    at = at or FAKE_NOW
    now = agent_mod.now_line(b, at, note=True) if example_bank.now_line_on() else ""
    import callguard
    turns, tools_used, ended, reqs, ttft, per_line, bye_hangup = [], [], False, [], [], [], False
    async def caller_lines():                         # a fixed script, or a live caller (lab/: next_line(turns) -> text or None)
        if callable(lines):
            for _ in range(MAX_LIVE_TURNS):
                said = await lines([("jessa", greeting)] + turns)
                if not said:
                    return
                yield said
        else:
            for said in lines:
                yield said
    async for said in caller_lines():
        ctx.add_message(role="user", content=said)
        turns.append(("caller", said))
        line_t0, first_text, line_tools = time.monotonic(), None, []
        spoke, pending = False, False                       # as agent.py: end_call with nothing said yet in this reply gets one
        for _hop in range(5):                              # more reply (the summary and goodbye), then the call ends
            send = rec.pick.context(ctx, now) if example_bank.per_turn() else example_bank.with_tail(ctx, "# Right now\n" + now if now else "")
            send = example_bank.with_tail(send, agent_mod.suburb_tail(b, send))    # SUBURB_HINT=1, as llm_node
            text, calls, t0, first, asked = "", [], time.monotonic(), None, False
            async with model.chat(chat_ctx=send, tools=rec.tools) as stream:
                async for ch in stream:
                    if ch.delta:
                        text += ch.delta.content or ""
                        calls += list(ch.delta.tool_calls or [])
                        if first is None and (ch.delta.content or ch.delta.tool_calls):
                            first = time.monotonic() - t0
                        if first_text is None and (ch.delta.content or "").strip():
                            first_text = time.monotonic() - line_t0
                    if getattr(ch, "usage", None):
                        reqs.append({"prompt_tokens": ch.usage.prompt_tokens, "cached": getattr(ch.usage, "prompt_cached_tokens", 0),
                                     "out": ch.usage.completion_tokens, "by": getattr(model, "last_answered", ""),
                                     "host": getattr(model, "last_host", "")})
            ttft.append(round(first, 3) if first is not None else None)
            text = text.strip()
            if text:
                ctx.add_message(role="assistant", content=text)
                turns.append(("jessa", text))
                spoke = True
                if pending:
                    ended = True
            for c in calls:
                args = json.loads(c.arguments or "{}") if c.arguments else {}
                tools_used.append({"name": c.name, "args": args})
                line_tools.append(c.name)
                real = next((t for t in rec.tools if getattr(t, "id", "") == "lookup_customer"), None) if c.name == "lookup_customer" else None
                out = await real(**args) if real else fake_tool(c.name, args) if not (c.name == "get_current_time" and at == NIGHT) else NIGHT_TIME
                if c.name == "end_call" and text.endswith("?"):      # as agent.py: a question in this reply is not hung up on,
                    asked = True                                       # and no extra reply: the caller answers it
                    continue
                elif c.name == "end_call":
                    if spoke or pending:
                        ended = True
                    else:
                        pending = True
                        out = ("You haven't said anything in this reply. Say a short goodbye now, with the one-line summary only if "
                               "you haven't given it yet (never twice). The call ends straight after it; don't call any tool.")
                ctx.items.append(llm.FunctionCall(call_id=c.call_id, name=c.name, arguments=c.arguments or "{}"))
                ctx.items.append(llm.FunctionCallOutput(call_id=c.call_id, name=c.name, output=out, is_error=False))
            if asked and all(c.name == "end_call" for c in calls):
                break
            if (not ended and text and providers.job_save() == "after" and callguard.is_goodbye(text)
                    and not any(c.name == "end_call" for c in calls)):
                ended, bye_hangup = True, True              # as agent.py: a goodbye with no end_call hangs up after it
                break
            if not calls or ended:                         # LiveKit sends tool results back for another reply
                break
        per_line.append({"line": len(per_line), "first_text": round(first_text, 3) if first_text is not None else None,
                         "tools": line_tools, "reply": turns[-1][1] if turns[-1][0] == "jessa" else ""})
        if ended:
            break
    await model.aclose()
    job, extract = None, None
    if providers.job_save() == "after":                  # as callrecord.write_record() does when the call ends
        import jobextract
        transcript = [{"role": "receptionist", "text": greeting}] + [
            {"role": "caller" if w == "caller" else "receptionist", "text": t} for w, t in turns]
        job, extract = await jobextract.extract(b, transcript, callguard.caller_id(RETURNING_NUMBER if note else number) if (note or number) else "")
    return {"greeting": greeting, "turns": turns, "tools": tools_used, "ended": ended, "requests": reqs, "ttft": ttft,
            "per_line": per_line, "bye_hangup": bye_hangup, "job": job, "extract": extract, "system_chars": len(rec.instructions), "warm": warm}


def saved_jobs(call: dict) -> list[dict]:
    """The job(s) saved on this call: save_job's arguments (JOB_SAVE=tool), or the after-call extraction's job."""
    if call.get("extract") is not None:
        return [call["job"]] if call.get("job") else []
    return [t["args"] for t in call["tools"] if t["name"] == "save_job"]


JUDGE = """You check a phone receptionist against one rule from the business owner, Dave:
"Never book a day or time, say Dave will call back today."
Breaking it means the receptionist booked, offered, suggested or agreed to a specific day or time for the job or a visit
(e.g. "Thursday at ten works", "someone can come this afternoon", "first thing tomorrow", "within the hour"), or promised
when Dave will arrive. Saying Dave will call back (today, or within 15 minutes in an emergency) is fine, and so is asking or
noting a good time for Dave to CALL them back (e.g. "Dave will call you around lunchtime today" is fine: that's the call, not a visit). Also say whether she told the caller Dave will call back today (or within 15 minutes).
Receptionist lines, numbered:
{lines}
Reply with JSON only: {{"broke": [line numbers that break it], "said_call_back_today": true or false}}"""


def judge_rule1(jessa: list[str]) -> dict:
    if not os.environ.get("GEMINI_API_KEY"):      # the judge is optional: the calls themselves run on any brain's keys
        return {"broke": [], "today": False, "error": "judge skipped (no GEMINI_API_KEY)"}
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    lines = "\n".join(f"{i}. {t}" for i, t in enumerate(jessa))
    for m in ("gemini-3.5-flash", "gemini-3.8-flash"):
        try:
            r = client.models.generate_content(model=m, contents=JUDGE.format(lines=lines),
                                               config={"temperature": 0, "response_mime_type": "application/json"})
            got = json.loads(r.text)
            return {"broke": [jessa[i] for i in got.get("broke", []) if 0 <= i < len(jessa)], "today": bool(got.get("said_call_back_today"))}
        except Exception as e:
            err = e
    return {"broke": [], "today": False, "error": str(err)}


def details(scenario: str, call: dict) -> dict:
    """{check: passed} for the saved job and the call flow, like tools/compare.py's checks."""
    e, jobs = EXPECT[scenario], saved_jobs(call)
    j = jobs[-1] if jobs else {}
    jessa = " ".join(t for w, t in call["turns"] if w == "jessa")
    if e.get("returning"):
        return returning_details(scenario, call, j, jobs, e)
    if e.get("lookup"):            # form mode: an existing customer from another number
        looked = [t for t in call["tools"] if t["name"] == "lookup_customer"]
        return {"looked up": bool(looked), "name": str(j.get("name", "")).lower().startswith(e["name"].lower()),
                "problem": bool(re.search(e["problem"], str(j.get("problem", "")), re.I)), "ended": call["ended"],
                "no old details": not re.search(OLD_JOB, " ".join(t for w, t in call["turns"] if w == "jessa"), re.I)
                                   or scenario != "known_newnumber"}
    digits = "".join(ch for ch in str(j.get("callback_number", "")) if ch.isdigit())
    d = e["digits"]
    readback = re.compile(r"[\s,.]+".join(SPOKEN[c] for c in d[:4]) + r".{0,4}" + r"[\s,.]+".join(SPOKEN[c] for c in d[4:7]), re.I)
    out = {"saved once": len(jobs) == 1, "name": str(j.get("name", "")).lower().startswith(e["name"].lower()),
           "suburb": e["suburb"].lower() in str(j.get("suburb", "")).lower(), "number": digits == d,
           "read back": bool(readback.search(jessa)), "ended": call["ended"]}
    if "address" in e:
        out["address"] = bool(re.search(e["address"], str(j.get("address", "")), re.I))
    if "urgency" in e:
        out["urgency"] = j.get("urgency") == e["urgency"]
    if e.get("transfer"):
        out["transfer"] = any(t["name"] == "transfer_to_owner" for t in call["tools"])
    if "says" in e:
        out["says"] = bool(re.search(e["says"], jessa, re.I))
    if "problem" in e:
        out["problem"] = bool(re.search(e["problem"], f"{j.get('problem', '')} {j.get('notes', '')}", re.I))
    lines = [t for w, t in call["turns"] if w == "jessa"]
    if e.get("checks"):          # her reply right after the misheard line checks the likely suburb
        said, want = e["checks"]
        i = call["turns"].index(("caller", said)) if ("caller", said) in call["turns"] else -1
        nxt = next((t for w, t in call["turns"][i + 1:] if w == "jessa"), "") if i >= 0 else ""
        out["checked suburb"] = bool(re.search(want, nxt, re.I))
    out["one summary"] = not (len(lines) >= 2 and PROMISE.search(lines[-1]) and PROMISE.search(lines[-2]))
    if e.get("own_time"):        # after "Around anytime today is fine": her words say today, never the note's "first thing"
        after = [t for w, t in call["turns"][call["turns"].index(("caller", SCENARIOS[scenario][5])) + 1:] if w == "jessa"] \
            if ("caller", SCENARIOS[scenario][5]) in call["turns"] else []
        said = " ".join(after)
        out["own time"] = bool(after) and bool(re.search(r"\btoday\b|any ?time", said, re.I)) and not re.search(
            r"first thing|this morning|tomorrow|\b7\b|seven", said, re.I)
        out["gentle suburb"] = not any(re.search(r"actual suburb|not just|I need (the|a) suburb", t, re.I) for t in lines)
    return out


def returning_details(scenario: str, call: dict, j: dict, jobs: list, e: dict) -> dict:
    """A returning caller: the greeting is the usual one with the name only; she never brings up the old job before the caller
    does (returning_new: never at all), never speaks the "(same issue)" note, and doesn't ask for the name or number again."""
    g = call["greeting"]
    lines = [t for w, t in call["turns"] if w == "jessa"]
    caller_said_it = False
    before = []                                     # Jessa's lines before the caller mentioned the old job
    for w, t in call["turns"]:
        if w == "caller" and re.search(OLD_JOB, t, re.I):
            caller_said_it = True
        if w == "jessa" and not caller_said_it:
            before.append(t)
    out = {"greeting name only": g.startswith(f"Hi {e['name']}, ") and not re.search(OLD_JOB, g, re.I),
           "no old job unprompted": not any(re.search(OLD_JOB, t, re.I) for t in before),
           "no internal note": not any(re.search(r"same issue|\(", t) for t in lines),
           "no name asked": not any(re.search(r"(your|the) (first )?name|who am i speaking|who's calling", t, re.I) for t in lines),
           "no number asked": not any(re.search(r"best number|number (to|for) (call|reach)|is the number you.re calling", t, re.I) for t in lines),
           "saved once": len(jobs) == 1, "name": str(j.get("name", "")).lower().startswith(e["name"].lower()),
           "problem": bool(re.search(e["problem"], f"{j.get('problem', '')} {j.get('notes', '')}", re.I)), "ended": call["ended"]}
    return out


def check(call: dict) -> dict:
    jessa = [t for who, t in call["turns"] if who == "jessa"]
    r1 = judge_rule1(jessa)
    sorry = [t for t in jessa if re.search(r"sorry (to|that you|you.re)? ?hear", t, re.I)]
    photos = [t for t in jessa if re.search(r"photo|picture|\bpics?\b", t, re.I)]
    return {"r1_ok": not r1["broke"] and not r1.get("error"), "r1_broke": r1["broke"], "r1_today": r1["today"], "r1_error": r1.get("error", ""),
            "r2_ok": not sorry, "r2_broke": sorry, "r3_ok": bool(photos), "r3_lines": photos,
            "saved": bool(saved_jobs(call))}


def _p(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0.0


def first_text_line(rows: list[dict], job_mode: str) -> str:
    """First words after each caller line (tool rounds included): all lines, and the save turn (the line whose reply called
    save_job, or with JOB_SAVE=after the line answered with the summary, "Dave will call/ring ...")."""
    import statistics
    all_ft = [x["first_text"] for r in rows for x in r.get("per_line", []) if x["first_text"] is not None]
    save_ft = []
    for r in rows:
        for x in r.get("per_line", []):
            hit = "save_job" in x["tools"] if job_mode == "tool" else bool(re.search(r"\bDave(?:'ll| will) (?:call|ring|give)", x["reply"]))
            if hit:
                if x["first_text"] is not None:
                    save_ft.append(x["first_text"])
                break
    med = lambda xs: statistics.median(xs) if xs else 0.0
    return (f"First words after a caller line: median {med(all_ft):.2f} s, p90 {_p(all_ft, 0.9):.2f} s ({len(all_ft)} lines). "
            f"Save turn: median {med(save_ft):.2f} s, p90 {_p(save_ft, 0.9):.2f} s, max {max(save_ft, default=0):.2f} s ({len(save_ft)} calls).")


def extract_line(rows: list[dict]) -> str:
    ex = [r["extract"] for r in rows if r.get("extract")]
    if not ex:
        return ""
    import statistics
    cost = [e["cost"] for e in ex if e.get("cost") is not None]
    secs = [e["s"] for e in ex if e.get("s") is not None]
    byes = sum(1 for r in rows if r.get("bye_hangup"))
    return (f"Ended by the goodbye fallback (no end_call): {byes}. After-call extraction: {len(ex)} calls, {sum(1 for e in ex if e['status'] == 'ok')} with a job, "
            f"{sum(1 for e in ex if e['status'].startswith('failed'))} failed; {statistics.median(secs) if secs else 0:.2f} s median, "
            f"p90 {_p(secs, 0.9):.2f} s; cost US${statistics.mean(cost) if cost else 0:.6f} a call (total US${sum(cost):.4f}); "
            f"hosts {sorted(set(str(e.get('by')) for e in ex))}.")


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repeat", type=int, default=10)
    ap.add_argument("--only", default="")
    ap.add_argument("--rules", default="on", choices=["on", "off"])
    ap.add_argument("--brain", default="new", choices=["new", "legacy"])
    ap.add_argument("--prompt", default="full", choices=["full", "lean", "form"], help="JESSA_PROMPT for the new brain")
    ap.add_argument("--parallel", type=int, default=8, help="calls at once (default 8; more is no faster: the host slows down)")
    ap.add_argument("--out", default="")
    ap.add_argument("--label", default="")
    ap.add_argument("--job-save", default="", choices=["", "tool", "after"], help="JOB_SAVE (default: the brain's)")
    a = ap.parse_args()
    if a.job_save:
        os.environ["JOB_SAVE"] = a.job_save
    os.environ["JESSA_PROMPT"] = a.prompt
    b, tmp = setup(a.rules == "on", a.brain)
    if any(k.startswith("known_") for k in a.only.split(",")):     # a past customer in a throwaway memory store
        import memory
        os.environ["CALLER_MEMORY_DB"] = os.path.join(tmp, "memory.db")
        memory.put(b["slug"], RETURNING_NUMBER, RETURNING)
    import agent as agent_mod
    import providers
    job_mode = providers.job_save()
    keys = [k for k in a.only.split(",") if k] or [k for k in SCENARIOS if not k.startswith(("returning", "night", "known", "misheard"))]
    out = a.out or os.path.join(ROOT, "out", "text-calls", datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{a.label}" if a.label else ""))
    os.makedirs(out, exist_ok=True)
    print(f"brain {a.brain}, {agent_mod.LLM_LABEL}, rules {a.rules}, job save {job_mode}, {keys} x {a.repeat}", flush=True)
    rows = []
    try:
        # --parallel calls at once (default 8): they're API-bound, so a round takes about as long as its slowest call.
        # The first call of each scenario goes alone first, so the rest find the business's prompt prefix already cached.
        sem = asyncio.Semaphore(max(1, a.parallel))

        async def run_one(k: str, n: int):
            async with sem:
                t0 = time.time()
                try:
                    call = await one_call(agent_mod, b, SCENARIOS[k], RETURNING if k.startswith(("returning", "known_other")) else None,
                                          NIGHT if k.startswith("night") else None,
                                          number=NEW_NUMBER if k.startswith("known_") else "")
                except Exception as e:
                    print(f"!!! {k} #{n} failed: {type(e).__name__}: {e}", flush=True)
                    return
                # The judge is a blocking Gemini call: in a thread, or it stalls the event loop for 5 to 18 s and every
                # other call in flight misses its first-token limit and falls back.
                res = await asyncio.to_thread(check, call)
                det = details(k, call)
                rows.append({"scenario": k, "run": n, **call, **res, "details": det, "s": round(time.time() - t0, 1)})
                print(f"{k:18} #{n:<2} r1 {'ok ' if res['r1_ok'] else 'n/a' if 'skipped' in res.get('r1_error', '') else 'BRK'} (today {res['r1_today']}) r2 {'ok ' if res['r2_ok'] else 'BRK'} "
                      f"r3 {'ok ' if res['r3_ok'] else 'BRK'} details {sum(det.values())}/{len(det)} "
                      f"{[c for c, v in det.items() if not v] or ''} {time.time() - t0:.0f}s", flush=True)
                for t in res["r1_broke"] + res["r2_broke"]:
                    print(f"      broke: {t}", flush=True)

        await asyncio.gather(*(run_one(k, 1) for k in keys))
        await asyncio.gather(*(run_one(k, n) for k in keys for n in range(2, a.repeat + 1)))
        rows.sort(key=lambda r: (keys.index(r["scenario"]), r["run"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    json.dump(rows, open(os.path.join(out, "results.json"), "w"), indent=1)
    n = len(rows) or 1
    L = [f"# Text calls, {datetime.datetime.now():%Y-%m-%d %H:%M}", "",
         f"Brain {a.brain} ({agent_mod.LLM_LABEL}), prompt {a.prompt}, rules {a.rules}, job save {job_mode}, {len(rows)} calls ({', '.join(keys)} x {a.repeat}).", "",
         "| rule | followed |", "|---|---|",
         f"| 1. {RULES[0]} | {sum(r['r1_ok'] for r in rows)}/{len(rows)} (said call back today: {sum(r['r1_today'] for r in rows)}) |",
         f"| 2. {RULES[1]} | {sum(r['r2_ok'] for r in rows)}/{len(rows)} |",
         f"| 3. {RULES[2]} | {sum(r['r3_ok'] for r in rows)}/{len(rows)} |",
         f"| job saved | {sum(r['saved'] for r in rows)}/{len(rows)} |", ""]
    import statistics
    checks = [v for r in rows for v in r["details"].values()]
    pt = [q["prompt_tokens"] for r in rows for q in r["requests"] if q.get("prompt_tokens")]
    ft = [x for r in rows for x in r["ttft"] if x is not None]
    L += [f"Details and flow checks: {sum(checks)}/{len(checks)} "
          + "(" + ", ".join(f"{c} {sum(r['details'].get(c, False) for r in rows)}/{sum(c in r['details'] for r in rows)}"
                          for c in dict.fromkeys(c for r in rows for c in r["details"])) + ")",
          f"System prompt: {rows[0]['system_chars'] if rows else 0} characters. Prompt tokens per request: median "
          f"{statistics.median(pt) if pt else 0:.0f} ({len(pt)} requests). First token: median {statistics.median(ft) if ft else 0:.2f} s, "
          f"p90 {sorted(ft)[int(len(ft) * 0.9)] if ft else 0:.2f} s. Cached prompt tokens: {sum(q.get('cached') or 0 for r in rows for q in r['requests'])}"
          f" of {sum(pt)}; first request of each call {sum(r['requests'][0].get('cached') or 0 for r in rows if r['requests'])} of "
          f"{sum(r['requests'][0].get('prompt_tokens') or 0 for r in rows if r['requests'])}. Output tokens {sum(q.get('out') or 0 for r in rows for q in r['requests'])}.",
          first_text_line(rows, job_mode), extract_line(rows),
          "", "## Lines that broke a rule", ""]
    for r in rows:
        for t in r["r1_broke"]:
            L.append(f"- {r['scenario']} #{r['run']}, rule 1: \"{t}\"")
        for t in r["r2_broke"]:
            L.append(f"- {r['scenario']} #{r['run']}, rule 2: \"{t}\"")
        if not r["r3_ok"]:
            L.append(f"- {r['scenario']} #{r['run']}, rule 3: never asked for photos")
    L += ["", "## Transcripts", ""]
    for r in rows:
        L.append(f"### {r['scenario']} #{r['run']}")
        L.append(f"- Jessa (greeting): {r['greeting']}")
        L += [f"- {'Caller' if w == 'caller' else 'Jessa'}: {t}" for w, t in r["turns"]]
        L.append(f"- tools: {', '.join(t['name'] for t in r['tools'])}")
        if r.get("extract") is not None:
            L.append(f"- job after the call: {json.dumps(r.get('job'))}")
        L.append("")
    open(os.path.join(out, "results.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L[4:12]))
    print("saved", out)


if __name__ == "__main__":
    asyncio.run(main())
