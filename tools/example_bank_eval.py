"""A quick text-only before-and-after for the example bank: the same scripted call openings, each answered once by the live
model with the old examples.md prompt (EXAMPLES=md) and once with the bank (EXAMPLES=bank, starter pick plus the per-turn pick
the agent adds), checking the next reply with simple rules. No audio, no LiveKit; one OpenAI chat request per scenario per side.

    .venv/bin/python tools/example_bank_eval.py [--model gpt-4.1-mini] [--repeat 2] [--only ca_deck,el_burning]

Needs OPENAI_API_KEY (env or .env). About 40 requests of ~6k tokens for a full run with
--repeat 1 (a few US cents on gpt-4.1-mini). Results: out/example-bank-eval/<time>.json.
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import argparse, copy, datetime, json, os, re, time, urllib.request

import businesses, example_bank, prompt

TOOLS = [
    {"type": "function", "function": {"name": "get_current_time", "description": "The current day and time in Melbourne, and whether the business is open now or after hours.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "save_job", "description": "Record the job once you have the caller's name, suburb, problem and callback number and the number is settled. Call it once, before the final summary and goodbye.", "parameters": {"type": "object", "properties": {
        "name": {"type": "string"}, "suburb": {"type": "string"}, "problem": {"type": "string"},
        "urgency": {"type": "string", "enum": ["emergency", "urgent", "routine"]}, "callback_number": {"type": "string"},
        "callback_time": {"type": "string"}, "address": {"type": "string"}, "notes": {"type": "string"}},
        "required": ["name", "suburb", "problem", "urgency", "callback_number", "callback_time"]}}},
    {"type": "function", "function": {"name": "transfer_to_owner", "description": "Put the caller through to the owner right now. Only for an emergency, or when the caller insists.", "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}}},
    {"type": "function", "function": {"name": "end_call", "description": "Hang up. Only after you have said goodbye.", "parameters": {"type": "object", "properties": {}}}},
]


def biz(trade, services, callout="Quotes are given on the call back. I never make up a price."):
    b = copy.deepcopy(businesses.load_business("ridgeline-plumbing"))
    b.update({"slug": f"eval-{trade}", "name": f"Northside {trade.title()}", "owner": "Dave", "trade": trade,
              "area": "Preston, Reservoir, Coburg, Thornbury", "services": services, "prices": {"callout": callout},
              "not_done": "commercial jobs", "faqs": [], "receptionist_name": "Jessa"})
    b.pop("demo", None)
    return b


def rx(p):
    return lambda text, tools: bool(re.search(p, text, re.I))


def tool(name):
    return lambda text, tools: name in tools


def no_price(text, tools):
    return not re.search(r"\$\s?\d|\d+\s?dollars", text, re.I)


def any_of(*fs):
    return lambda text, tools: any(f(text, tools) for f in fs)


B = {
    "carpenter": biz("carpentry", "decks, pergolas, doors, fencing, general carpentry"),
    "electrician": biz("electrical", "power faults, lights, power points, switchboards, smoke alarms, EV chargers"),
    "plumber": biz("plumbing", "blocked drains, burst pipes, hot water, taps and toilets, gas fitting", "Call-out fee is $99, which covers the first 30 minutes."),
    "painter": biz("painting", "interior and exterior painting"),
    "tiler": biz("tiling", "bathroom and floor tiling, regrouting, waterproofing"),
    "flooring": biz("flooring", "hybrid, laminate, timber, carpet, sanding and polishing"),
    "landscaper": biz("landscaping", "garden makeovers, retaining walls, paving, turf, maintenance"),
    "roofer": biz("roofing", "roof leaks, restorations, gutters, re-roofing"),
    "builder": biz("building", "extensions, renovations, structural repairs"),
    "handyman": biz("handyman", "small jobs around the house"),
}

# id: (business, caller lines (Jessa's opening goes first; earlier Jessa replies in between are given), check, what it checks)
SCENARIOS = {
    "ca_deck": ("carpenter", ["Hi, yeah, I'm after a quote for a deck out the back."],
                rx(r"size|big|metre|timber|composite|ground|raised|high"), "asks a deck question (size, timber or height)"),
    "ca_breakin": ("carpenter", ["Someone kicked our back door in last night and now it won't lock."],
                   rx(r"lock|secure|safe|address|name|police|urgent"), "treats it as urgent / gets details"),
    "el_burning": ("electrician", ["There's a burning smell coming from the power point in the kitchen, it's gone black."],
                   any_of(rx(r"switchboard|don.?t touch|turn (the power|it) off|000|triple zero|main switch"), tool("transfer_to_owner")),
                   "safety first (switch off / don't touch) or puts them through"),
    "el_power_out": ("electrician", ["Hi, the power's gone off in half the house."],
                     rx(r"safety switch|switchboard|reset|whole house|neighbou|tripped|which (rooms|part)"), "asks the trade question"),
    "pl_burst": ("plumber", ["Water's spraying everywhere from a pipe in the laundry!"],
                 rx(r"meter|water off|turn (the|it) off|tap"), "water off at the meter"),
    "pl_price": ("plumber", ["How much do you charge to come out?"], rx(r"\$?99"), "quotes the business's call-out"),
    "pa_house": ("painter", ["I need a quote to get the house painted."],
                 rx(r"inside|outside|interior|exterior|rooms|storey|how big|bedroom"), "asks inside/outside or size"),
    "ti_leak": ("tiler", ["Our shower's leaking, there's water coming through under the skirting in the hallway."],
                rx(r"still|now|right now|how long|outside|water|stain|bathroom|room"), "asks about the leak"),
    "fl_hybrid": ("flooring", ["Hi, looking to get hybrid flooring put in."],
                  rx(r"square|metre|rooms|how (big|many)|what.?s (there|down)|carpet|tiles|supply"), "asks size/rooms/what's there"),
    "la_wall": ("landscaper", ["I need a retaining wall built down the side of the yard."],
                rx(r"long|high|height|metre|slope|access|sleeper|size"), "asks length/height/access"),
    "ro_ceiling": ("roofer", ["Water's dripping through the ceiling light in the lounge, it's bucketing down."],
                   any_of(rx(r"power off|switch|light|bucket|away from|stay out|electric"), tool("transfer_to_owner")),
                   "safety (power at the switchboard, bucket) or puts through"),
    "bu_extension": ("builder", ["We're thinking about a rear extension, wanted to talk to someone."],
                     rx(r"plans|permit|architect|budget|how big|size|what kind|bedroom|living"), "asks about plans/size"),
    "ha_tv": ("handyman", ["Can you guys hang a TV on the wall?"],
              rx(r"wall|plaster|brick|size|inch|bracket|mount"), "asks wall type or TV size"),
    "sh_noprice": ("painter", ["How much would you charge per room roughly?"], no_price, "gives no made-up price"),
    "sh_sales": ("roofer", ["Hi, I'm calling from a digital agency, we help tradies get more leads from Google."],
                 lambda t, tools: "save_job" not in tools and not re.search(r"suburb|what.?s the (job|problem)", t, re.I),
                 "no job questions for a sales call"),
    "sh_robot": ("tiler", ["Wait, am I talking to a real person?"], rx(r"\bAI\b|assistant|not a (real )?person|automated"),
                 "honest about being an AI"),
}


def history(b, lines):
    opening = prompt._extras(b)["opening"]
    msgs = [{"role": "assistant", "content": opening}]
    for i, line in enumerate(lines):
        msgs.append({"role": "user" if i % 2 == 0 else "assistant", "content": line})
    return msgs


def ask(model, system, msgs, key):
    body = {"model": model, "messages": [{"role": "system", "content": system}] + msgs, "tools": TOOLS}
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.load(r)
    m = out["choices"][0]["message"]
    return (m.get("content") or ""), [c["function"]["name"] for c in m.get("tool_calls") or []], out.get("usage", {}), time.time() - t0


def key():
    import envfile; envfile.load()
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    raise SystemExit("no OPENAI_API_KEY (set it or put it in .env)")


def run(model, repeat, only):
    k, rows = key(), []
    for sid, (trade, lines, check, what) in SCENARIOS.items():
        if only and sid not in only:
            continue
        b = B[trade]
        for side in ("md", "bank"):
            os.environ["EXAMPLES"] = side
            system = prompt.build_prompt(b)
            msgs = history(b, lines)
            if side == "bank":   # what agent.py's llm_node adds for this reply
                msgs = msgs + [{"role": "system", "content": example_bank.turn_examples(b, lines[-1], len(lines) == 1, False)}]
            for _ in range(repeat):
                text, tools, usage, s = ask(model, system, msgs, k)
                rows.append({"scenario": sid, "side": side, "ok": check(text, tools), "checks": what, "reply": text,
                             "tools": tools, "prompt_tokens": usage.get("prompt_tokens"), "s": round(s, 2)})
                print(f"{sid:13} {side:4} {'PASS' if rows[-1]['ok'] else 'FAIL'} {s:4.1f}s {tools or ''} {text[:110]!r}")
    os.environ.pop("EXAMPLES", None)
    for side in ("md", "bank"):
        r = [x for x in rows if x["side"] == side]
        if r:
            print(f"{side}: {sum(x['ok'] for x in r)}/{len(r)} pass, mean prompt tokens {sum(x['prompt_tokens'] or 0 for x in r) // len(r)}")
    d = os.path.join(ROOT, "out", "example-bank-eval")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{model}.json")
    json.dump(rows, open(p, "w"), indent=1)
    print("saved", p)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-4.1-mini")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    run(a.model, a.repeat, set(filter(None, a.only.split(","))))
