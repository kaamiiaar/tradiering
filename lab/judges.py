"""Judge try-out: several models each play "the Australian tradie who owns this business" and judge the
calls already in Jessa Lab, so a person can see which one judges like he would before the autoresearch trial picks one.

    .venv/bin/python lab/judges.py                         # every judge in JUDGES on every saved call (skips ones already done)
    .venv/bin/python lab/judges.py --only deepseek-flash --calls 2

Two steps per call and judge, as designed:
  1. Score only: each Jessa line 1 to 10, with a few words why (one request for the whole call).
  2. Only for the lines scored under 7, a separate follow-up: the line she should have said, and why.
The judge's background (how Aussie tradies talk and think) is lab/judge_primer.md, built from the tradie-voice corpus once
a person has confirmed it. Results: lab/data/judges/<judge>/<call id>.json, shown in Jessa Lab (judges are named A, B, C...
there until the reviewer has picked, so the model name doesn't sway him).
Models run on OpenRouter; "claude-opus-cli" runs Claude Opus through the claude CLI (the Claude subscription, no per-call cost).
"""
import argparse, asyncio, json, os, re, subprocess, sys, time

LAB = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(LAB, "data")
CALLS = os.path.join(DATA, "calls")
OUT = os.path.join(DATA, "judges")
PRIMER = os.path.join(LAB, "judge_primer.md")

JUDGES = {   # name: OpenRouter model (price per million tokens in / out at the time of writing); the 5 cheapest good ones plus Opus
    "qwen-flash": "qwen/qwen3.7-flash",                     # $0.03 / $0.13
    "deepseek-flash": "deepseek/deepseek-v4.1-flash",       # $0.05 / $0.20 (also Jessa's own brain)
    "gpt-nano": "openai/gpt-5-nano",                        # $0.05 / $0.40
    "claude-haiku": "anthropic/claude-haiku-5.5",           # $0.10 / $0.50
    "glm": "z-ai/glm-5.3",                                  # $0.07 / $1.40
    "claude-opus-cli": "cli:opus",                          # Claude subscription, no per-call cost
}

SCORE = """You are {owner}, and you own {business}, a {trade} business in Melbourne. You're on the tools all day, so an AI
receptionist called Jessa answers your phone, takes the details and you call people back.
{primer}
What you've set up for Jessa (she knows all of this):{setup}

Here is a call Jessa took for you today. Read it as the owner. For EVERY line Jessa said, give a score from 1 to 10: would you
be happy that this is exactly what your customer heard on your phone, at that moment in the call? Think about: did she get what
you need to call them back (what the job is, their name, suburb or address, the best number, when to call), did it sound like a
real friendly Aussie person and not a robot or a call centre, short and to the point, no gushing, no promises you never made
(prices, days, times), handled anything urgent properly, and didn't annoy or confuse the caller. 10 = perfect, exactly what
you'd want; 7 = fine; under 7 = you'd want it said differently.

The call:
{transcript}

Reply with JSON only: {{"scores": [{{"line": <Jessa line number>, "score": <1-10>, "why": "<a few words>"}}, ...], "overall": <1-10 for the whole call>, "overall_why": "<one sentence>"}}"""

FIX = """For these lines you scored under 7, write exactly what Jessa should have said instead at that moment in the call: her
words only, in her voice, short, fitting what the caller had just said. Keep anything from her line that was right.

{lines}

Reply with JSON only: {{"fixes": [{{"line": <line number>, "better": "<what she should have said>", "why": "<a few words>"}}, ...]}}"""


def _env():
    import envfile; envfile.load()


def setup_text(c: dict) -> str:
    """Everything Jessa knows about the business (what her prompt is built from), as the owner would know it."""
    import datetime
    b = c.get("business", {})
    svc = [x.get("name") for x in (b.get("service_list") or []) if x.get("on", True)] or [b.get("services") or ""]
    h = b.get("hours") or {}
    lines = [f"- Business: {b.get('name')}, a {b.get('trade')} business; you are {b.get('owner')}; the receptionist is called {b.get('receptionist_name') or 'Jessa'}.",
             f"- Area you cover: {b.get('area') or 'Melbourne'}.",
             f"- Services you do: {', '.join(s for s in svc if s)}.",
             f"- Jobs you don't do: {b.get('not_done') or 'nothing listed'}.",
             f"- Hours: {h.get('text') or 'not given'}." + (" Urgent jobs after hours are OK." if b.get("urgent_after_hours") else "")]
    if b.get("days_off"):
        lines.append(f"- Days off: {b['days_off']}.")
    pr = b.get("prices") or {}
    lines.append(f"- Prices you gave Jessa: {'; '.join(f'{k}: {v}' for k, v in pr.items())}." if pr else
                 "- You haven't given Jessa any prices, so she shouldn't quote any.")
    lines.append("- Your calendar is connected." if b.get("calendar") else
                 "- Your calendar isn't connected: Jessa takes the details and you call people back to book.")
    for q in b.get("faqs") or []:
        lines.append(f"- FAQ: {q.get('q')} -> {q.get('a')}")
    for k, label in (("urgent", "What counts as urgent for you"), ("outside_area", "Outside your area")):
        if b.get(k):
            lines.append(f"- {label}: {b[k]}")
    for r in b.get("rules") or []:
        lines.append(f"- Your own instruction to Jessa: {r}")
    when = c.get("call_time") or c.get("made") or ""   # simulated calls happen at text_calls.FAKE_NOW
    try:
        t = datetime.datetime.fromisoformat(when).astimezone(datetime.timezone(datetime.timedelta(hours=11)))
        lines.append(f"- The call came in {t.strftime('%A %-d %B, %-I:%M %p')} Melbourne time.")
    except ValueError:
        pass
    num = c.get("caller_number") or ""
    lines.append(f"- The caller's number showed on the call (ending {' '.join(num[-3:])})." if num else "- The caller's number was hidden.")
    return "\n" + "\n".join(lines)


def transcript(c: dict) -> tuple[str, dict]:
    """The call with Jessa's lines numbered (their turn index in the call file), and {number: text}."""
    out, jl = [], {}
    caller = (c.get("scenario", {}).get("caller") or {}).get("name") or "Caller"
    for i, t in enumerate(c["turns"]):
        if t["who"] == "jessa":
            jl[i] = t["text"]
            out.append(f"[{i}] Jessa: {t['text']}")
        else:
            out.append(f"     {caller}: {t['text']}")
    return "\n".join(out), jl


def kept_quotes() -> str:
    """The real posts kept in Jessa Lab's Quotes tab, grouped (empty until he has kept some)."""
    sys.path.insert(0, LAB)
    import server
    out, sec = [], ""
    for q in server.corpus():
        if q["vote"] != "keep":
            continue
        if q["section"] != sec:
            sec = q["section"]
            out.append(f"\n{sec}:")
        out.append(f"- {q['quote']}")
    return "\n".join(out).strip()


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


async def ask(model: str, messages: list[dict]) -> tuple[str, dict]:
    if model.startswith("cli:"):
        prompt = "\n\n".join(f"{m['role'].upper()}:\n{m['content']}" for m in messages)
        def run():
            r = subprocess.run([os.path.expanduser("~/.local/bin/claude"), "-p", "--model", model[4:], prompt],
                               capture_output=True, text=True, timeout=300)
            return r.stdout
        return await asyncio.to_thread(run), {}
    import httpx
    async with httpx.AsyncClient(timeout=180) as h:
        r = await h.post("https://openrouter.ai/api/v1/chat/completions",
                         headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
                         json={"model": model, "messages": messages, "temperature": 0.2, "usage": {"include": True}})
        d = r.json()
        if "choices" not in d:
            raise RuntimeError(str(d)[:300])
        return d["choices"][0]["message"]["content"], d.get("usage", {})


async def judge_call(name: str, model: str, c: dict, primer: str) -> dict:
    t0 = time.time()
    tx, jl = transcript(c)
    b = c.get("business", {})
    msgs = [{"role": "user", "content": SCORE.format(owner=b.get("owner"), business=b.get("name"), trade=b.get("trade"),
                                                     primer=primer, setup=setup_text(c), transcript=tx)}]
    text, u1 = await ask(model, msgs)
    got = _json(text)
    scores = {int(s["line"]): {"score": int(s["score"]), "why": s.get("why", "")} for s in got.get("scores", [])
              if str(s.get("line", "")).isdigit() and int(s["line"]) in jl}
    low = {i: s for i, s in scores.items() if s["score"] < 7}
    fixes, u2 = {}, {}
    if low:
        msgs += [{"role": "assistant", "content": text},
                 {"role": "user", "content": FIX.format(lines="\n".join(f"[{i}] Jessa: {jl[i]}  (your score {s['score']}: {s['why']})"
                                                                        for i, s in low.items()))}]
        text2, u2 = await ask(model, msgs)
        for f in _json(text2).get("fixes", []):
            if str(f.get("line", "")).isdigit() and int(f["line"]) in low:
                fixes[int(f["line"])] = {"better": f.get("better", ""), "why": f.get("why", "")}
    cost = sum(float(u.get("cost") or 0) for u in (u1, u2))
    return {"judge": name, "model": model, "call": c["id"], "overall": got.get("overall"), "overall_why": got.get("overall_why", ""),
            "lines": {str(i): {**s, **fixes.get(i, {})} for i, s in scores.items()},
            "seconds": round(time.time() - t0, 1), "cost": round(cost, 5)}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated judge names")
    ap.add_argument("--calls", type=int, default=0, help="only the newest N calls")
    ap.add_argument("--redo", action="store_true")
    ap.add_argument("--real", action="store_true", help="only real test calls (ids starting real-)")
    ap.add_argument("--id", default="", help="only this call id")
    a = ap.parse_args()
    _env()
    primer = open(PRIMER, encoding="utf-8").read().strip() if os.path.exists(PRIMER) else kept_quotes()
    primer = f"\nHow tradies like you talk and think (real posts by Australian tradies):\n{primer}\n" if primer else ""
    names = [n for n in (a.only.split(",") if a.only else JUDGES) if n in JUDGES]
    calls = [json.load(open(os.path.join(CALLS, f), encoding="utf-8")) for f in sorted(os.listdir(CALLS), reverse=True) if f.endswith(".json")]
    if a.id:
        calls = [c for c in calls if c["id"] == a.id]
    if a.real:
        calls = [c for c in calls if c["id"].startswith("real-")]
    if a.calls:
        calls = calls[: a.calls]
    sem, cli = asyncio.Semaphore(6), asyncio.Semaphore(2)   # the claude CLI is heavy on this small server: two at a time

    async def one(name, c):
        path = os.path.join(OUT, name, c["id"] + ".json")
        if os.path.exists(path) and not a.redo:
            return
        async with (cli if JUDGES[name].startswith("cli:") else sem):
            try:
                r = await judge_call(name, JUDGES[name], c, primer)
            except Exception as e:
                print(f"  {name} {c['id']}: failed {type(e).__name__}: {str(e)[:200]}", flush=True)
                return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
        print(f"  {name} {c['id']}: overall {r['overall']}, {sum(1 for l in r['lines'].values() if l['score'] < 7)} low, "
              f"{r['seconds']}s, ${r['cost']}", flush=True)

    await asyncio.gather(*(one(n, c) for n in names for c in calls))


if __name__ == "__main__":
    asyncio.run(main())
