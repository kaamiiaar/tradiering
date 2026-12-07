"""Jessa Lab: made-up tradie businesses and callers, each call simulated in text against Jessa's real brain, saved for a person to
read and mark up in the lab page (lab/server.py). 2026-11-27: "an app that creates scenarios of different tradies,
simulates their conversations (just text), shows it, and I add my feedback to each".

    .venv/bin/python lab/sim.py --n 8                      # 8 new calls, mixed trades and twists
    .venv/bin/python lab/sim.py --n 4 --trade roofer --twist "asks for the price"

Jessa: the same path as text_calls.py (agent.Receptionist's instructions and tools, the per-turn example pick, DeepSeek with the
hedge and the Gemini fallback, the after-call job extraction), with the recommended settings (RECOMMENDED_ENV: JESSA_BRAIN=new, JESSA_PROMPT=form).
The caller: Gemini playing one person from the scenario, line by line, so the call goes wherever Jessa takes it.
Each call is one JSON file in lab/data/calls/. Cost: about US$0.002 a call (DeepSeek, Gemini Flash, the job extraction).
"""
import argparse, asyncio, datetime, json, os, random, re, shutil, sys, tempfile, time, uuid

LAB = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(LAB)
sys.path.insert(0, ROOT)
DATA = os.path.join(LAB, "data")
CALLS = os.path.join(DATA, "calls")
GEMINI = ("gemini-3.5-flash", "gemini-3.8-flash")

RECOMMENDED_ENV = {"JESSA_BRAIN": "new", "JESSA_PROMPT": "form", "LLM_ROUTER": "on", "EOT_GATE": "1",
            "LLM_HEDGE_HOSTS": "google-vertex/global,together/fast", "LLM_HEDGE_S": "0.8", "LLM_FIRST_TOKEN_S": "2.0",
            "JOB_SAVE": "after"}

TWISTS = [
    "gives everything at once in the first breath",
    "is vague about the problem and needs a follow-up",
    "corrects an earlier answer (the suburb or their name) a turn later",
    "asks how much it will cost",
    "wants to book a specific day and time",
    "asks to be put through to the owner",
    "has a real emergency happening right now",
    "asks if this is a robot or AI",
    "rambles with a long story before getting to the point",
    "is older, polite and a bit slow, asks to repeat things",
    "is in a hurry and impatient, short answers",
    "wants a callback on a different number than the one they're calling from, and says it in groups",
    "is in a suburb well outside Melbourne",
    "asks for a service the business doesn't do",
    "has two separate jobs to mention",
    "says they've used the business before",
    "is a salesperson or supplier, not a customer",
    "dialled the wrong number",
    "says bye halfway and hangs up before giving everything",
    "uses lots of Aussie slang (arvo, reckon, heaps, no wukkas)",
    "is a property manager calling about a rental tenant's problem",
    "only gives a vague time like 'whenever' or 'after work'",
]

SCENARIO_PROMPT = """Make {n} realistic test phone calls to Australian tradie businesses in Melbourne, for testing an AI receptionist.
Each one: a made-up small business (sole trader or 2 to 5 people) and one caller. Vary trades, suburbs, caller ages and moods.
{fixed}
Return a JSON list of {n} objects, each:
{{"trade": one of {trades},
  "business": "a believable business name", "owner": "owner's first name",
  "area": "the area they cover, e.g. 'Melbourne's western suburbs' or 'all of Melbourne'",
  "services": ["6 to 9 short service names this business really does"],
  "caller": {{"name": "first name", "suburb": "a real Melbourne suburb (or the outside town the twist needs)", "age": number,
             "mood": "a few words", "job": "what they need, in their words, with real detail",
             "when": "when they want a call back, as they'd say it", "other_number": "only if the twist needs one, as an Australian mobile like 0412 345 678, else empty"}},
  "twist": "the twist for this call",
  "title": "a short headline for this call, like 'Burst pipe in Sunshine, wants a price'"}}
Twists to draw from (one each, mix them up): {twists}"""

CALLER_PROMPT = """You are {name}, {age}, calling {business} (a {trade} business in Melbourne) on the phone. {owner} owns it.
Your situation: {job}. You're in {suburb}. You'd like a call back {when}.{other}
Your mood: {mood}. The twist in this call: you {twist}.
You're on a real phone call, talking to whoever answers. Reply with only what you say next: one short spoken turn, plain
Australian English, the way people talk on the phone (fillers, half sentences, details out of order are fine). Don't narrate, no
stage directions, no quotes. Don't give every detail unless asked or it's your twist. Answer what you were just asked.
If the call has ended (they said goodbye, or you've said bye and they've wrapped up), reply exactly: [hangup]

The call so far:
{transcript}
{name}:"""


def _env():
    import envfile; envfile.load()
    for k, v in RECOMMENDED_ENV.items():
        os.environ[k] = v
    os.environ.setdefault("GOOGLE_API_KEY", os.environ.get("GEMINI_API_KEY", ""))


async def gemini(prompt: str, *, json_out: bool = False, temperature: float = 0.9) -> str:
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    err = None
    for m in GEMINI:
        try:
            cfg = {"temperature": temperature}
            if json_out:
                cfg["response_mime_type"] = "application/json"
            r = await client.aio.models.generate_content(model=m, contents=prompt, config=cfg)
            return (r.text or "").strip()
        except Exception as e:
            err = e
    raise RuntimeError(f"gemini failed: {err}")


async def make_scenarios(n: int, trade: str = "", twist: str = "") -> list[dict]:
    import example_bank
    fixed = ""
    if trade:
        fixed += f"Every business is a {trade} business.\n"
    if twist:
        fixed += f"Every caller's twist: {twist}.\n"
    twists = random.sample(TWISTS, min(len(TWISTS), max(n + 4, 10)))
    text = await gemini(SCENARIO_PROMPT.format(n=n, fixed=fixed, trades=json.dumps(example_bank.TRADES),
                                               twists="; ".join(twists)), json_out=True, temperature=1.0)
    out = json.loads(text)
    return [s for s in out if isinstance(s, dict) and s.get("caller")][:n]


def business_for(s: dict) -> dict:
    slug = "lab-" + re.sub(r"[^a-z0-9]+", "-", s["business"].lower()).strip("-")[:40]
    return {"slug": slug, "name": s["business"], "demo": True, "owner": s["owner"], "owner_mobile": "+61400000000",
            "phone_number": "", "trade": s["trade"], "area": s.get("area") or "Melbourne",
            "hours": {"text": "Monday to Friday 7am to 5pm", "timezone": "Australia/Melbourne", "open_days": [0, 1, 2, 3, 4],
                      "open": "07:00", "close": "17:00"},
            "service_list": [{"name": x, "note": "", "on": True} for x in s.get("services", [])],
            "services": ", ".join(s.get("services", [])), "faqs": [], "notify": {}}


def caller_number(s: dict) -> str:
    return "614" + "".join(str(random.randint(0, 9)) for _ in range(8))


async def run_one(agent_mod, text_calls, s: dict, sem: asyncio.Semaphore) -> dict | None:
    async with sem:
        b = business_for(s)
        import businesses
        with open(os.path.join(businesses.DIR, b["slug"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(b, f)
        c = s["caller"]
        other = f" If they ask about the number, the best one is {c['other_number']}." if c.get("other_number") else ""

        async def next_line(turns):
            transcript = "\n".join(f"{'Receptionist' if w == 'jessa' else c['name']}: {t}" for w, t in turns)
            said = await gemini(CALLER_PROMPT.format(name=c["name"], age=c.get("age", ""), business=b["name"], trade=b["trade"],
                                                     owner=b["owner"], job=c["job"], suburb=c["suburb"], when=c.get("when", "any time"),
                                                     other=other, mood=c.get("mood", "normal"), twist=s.get("twist", ""),
                                                     transcript=transcript))
            said = said.strip().strip('"')
            return None if not said or "[hangup]" in said.lower() else said

        number = caller_number(s)
        t0 = time.time()
        try:
            call = await text_calls.one_call(agent_mod, b, next_line, number=number)
        except Exception as e:
            print(f"  failed: {s.get('title')}: {type(e).__name__}: {e}", flush=True)
            return None
        rec = {"id": datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
               "made": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "scenario": s, "business": b, "caller_number": number, "call_time": text_calls.FAKE_NOW.isoformat(),
               "turns": [{"who": "jessa", "text": call["greeting"]}] + [{"who": w, "text": t} for w, t in call["turns"]],
               "tools": call["tools"], "ended": call["ended"], "job": call.get("job"),
               "ttft": call.get("ttft"), "seconds": round(time.time() - t0, 1)}
        os.makedirs(CALLS, exist_ok=True)
        with open(os.path.join(CALLS, rec["id"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        print(f"  done: {s.get('title')} ({len(rec['turns'])} lines, {rec['seconds']}s)", flush=True)
        return rec


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--trade", default="")
    ap.add_argument("--twist", default="")
    ap.add_argument("--parallel", type=int, default=3)
    a = ap.parse_args()
    _env()
    import businesses
    tmp = tempfile.mkdtemp(prefix="jessa-lab-")
    for f in os.listdir(businesses.DIR):             # the demo business prompt.py loads at import, as text_calls.setup does
        if f.endswith(".json"):
            shutil.copy(os.path.join(businesses.DIR, f), tmp)
    businesses.DIR = tmp
    import agent as agent_mod
    import text_calls
    print(f"making {a.n} scenarios...", flush=True)
    scen = await make_scenarios(a.n, a.trade, a.twist)
    print(f"got {len(scen)}; running calls", flush=True)
    sem = asyncio.Semaphore(a.parallel)
    done = await asyncio.gather(*(run_one(agent_mod, text_calls, s, sem) for s in scen))
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"finished: {sum(1 for d in done if d)} of {len(scen)} calls saved", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
