"""Compare receptionist modes on the same scripted calls (cascade = the pipeline, router = the pipeline with
LLM_ROUTER=on, phonic = Phonic-1).

  .venv/bin/python tools/compare.py                      # both modes, every scenario, one call each
  .venv/bin/python tools/compare.py --dry-run            # the plan and the expected cost, no calls
  .venv/bin/python tools/compare.py --modes cascade --only burst_pipe      # one scenario, one mode (cheap harness check)
  .venv/bin/python tools/compare.py --repeat 2           # each call twice (LLM variance), double the minutes
  .venv/bin/python tools/compare.py --modes cascade,router   # two-model routing on vs off
  .venv/bin/python tools/compare.py --modes legacy,new       # JESSA_BRAIN legacy vs new (also: deepseek, gemini alone)

For each mode it starts its own named worker (`agent.py dev` with AGENT_NAME=cmp-<mode>, MODE=<mode>, test calls kept
in out/compare/<run>/calls so real call records are untouched), then for every scenario an AI caller (Gemini writes the
lines, ElevenLabs "Steve" says them, same as tools/live_test.py) joins a LiveKit room as audio and the real agent answers.
No phone line, no SMS (SEND_SMS stays off). The unnamed production worker is not touched: named workers only get
explicit dispatches.

Per call it records: did the saved job have the right details (checked against the facts the caller was given), did
the agent read the phone number back, seconds from the caller going quiet to the agent's first audio (reply gap),
how fast the agent stopped talking when the caller cut in, minutes used and the cost estimate. Output:
out/compare/<run>/results.md (the table), results.json, one wav and txt per call, the worker logs.
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import argparse, asyncio, datetime, glob, json, os, re, statistics, subprocess, sys, time

import live_test                      # loads .env into os.environ, and run_call()

BUSINESS = "ridgeline-plumbing"       # the made-up demo business; the callers ring it
# US$ per minute for the AI parts of a call (measured for the benchmarks): the pipeline about 0.02 to 0.03, Phonic 0.07 starter.
COST_PER_MIN = {"cascade": 0.025, "router": 0.025, "phonic": 0.07}   # router: plus its extra LLM cost, measured below
# A compare "mode" is a set of env vars for agent.py; router is the cascade with two-model routing on.
VARIANTS = {"cascade": {"MODE": "cascade"}, "router": {"MODE": "cascade", "LLM_ROUTER": "on"}, "phonic": {"MODE": "phonic"},
            # direct text models (providers.py): DeepSeek V4.1 Flash on OpenRouter (Gemini fallback), or Gemini alone
            "deepseek": {"MODE": "cascade", "LLM_PROVIDER": "openrouter", "LLM_ROUTER": "off"},
            "gemini": {"MODE": "cascade", "LLM_PROVIDER": "gemini", "LLM_FALLBACK": "", "LLM_ROUTER": "off"},
            # JESSA_BRAIN=new as it would run live: direct models with fallback, the example bank, the tradie's rules
            "new": {"MODE": "cascade", "JESSA_BRAIN": "new"},
            "legacy": {"MODE": "cascade", "JESSA_BRAIN": "legacy"},
            # the new brain hearing through ElevenLabs Scribe v2 realtime (LiveKit Inference STT only if Scribe is down at call start)
            "new-scribe": {"MODE": "cascade", "TTS": "edge", "JESSA_BRAIN": "new", "STT_PROVIDER": "elevenlabs", "STT_FALLBACK": "livekit"},
            # the new brain on Deepgram nova-3 via LiveKit Inference (the hearing before Scribe became the default)
            "new-dg": {"MODE": "cascade", "TTS": "edge", "JESSA_BRAIN": "new", "STT_PROVIDER": "livekit"},
            # Scribe with LiveKit's dynamic endpointing (learns the caller's pauses) and a 1.5 s cap on the wait
            "new-dyn": {"MODE": "cascade", "TTS": "edge", "JESSA_BRAIN": "new", "STT_PROVIDER": "elevenlabs", "STT_FALLBACK": "livekit",
                        "ENDPOINTING_MODE": "dynamic", "ENDPOINTING_MAX_S": "1.5"}}
SWAPS_LLM = ("router", "deepseek", "gemini", "new", "new-scribe", "new-dg", "new-dyn")   # cascade variants whose total = cascade's estimate - its LLM + theirs
# US$ per million tokens (input, cached input, output). LiveKit Inference: livekit.io/pricing/inference (check for changes).
# Direct: OpenRouter's model list (openrouter.ai/api/v1/models). DeepSeek's is the listed (cheapest host)
# price; the hosts OpenRouter may pick under the routing rules range up to about 0.30 in / 1.20 out.
LLM_PRICES = {"openai/gpt-4.1-mini": (0.40, 0.10, 1.60), "openai/gpt-4.1": (2.00, 0.50, 8.00),
              "openai/gpt-4.1-nano": (0.10, 0.025, 0.40),
              "deepseek/deepseek-v4.1-flash-1017": (0.03, 0.001, 0.20),
              "gemini-3.5-flash-lite": (0.30, 0.03, 2.50)}
ELEVEN_FIRST_AUDIO_S = 0.35          # typical ElevenLabs first audio on our live calls, for the estimated reply gap
EST_CALL_MIN = 1.2                    # typical length of one of these calls (3 cascade checks ran 0.8 to 1.2 min), for --dry-run only
DEFAULT_MODES = ["cascade", "phonic"]

PERSONA = """You are {who}, a {gender} ringing {biz}, a plumber in Melbourne, on a mobile. {situation}
Facts about you (give each ONLY when the receptionist asks for it or it comes up naturally; never invent others):
{facts}
How you talk: short, natural, relaxed Australian speech, one or two short sentences per turn. You say phone numbers and
house numbers as spoken words, the way people say them ("oh four nine one, five seven oh, one one one"; "forty-three").
If the receptionist reads a detail back correctly, say yes. If it is wrong, correct it. {extra}
Reply with ONLY your next spoken line. When the receptionist has said goodbye or everything is sorted, reply with exactly END."""


def persona(who, gender, situation, facts, extra=""):
    return PERSONA.format(who=who, gender=gender, biz="Ridgeline Plumbing", situation=situation, extra=extra,
                          facts="\n".join(f"- {k}: {v}" for k, v in facts.items()))


SCENARIOS = {
    "mobile_coburg": {
        "what": "Australian mobile read-back; suburb Coburg",
        "persona": persona("Tom", "man", "Your kitchen tap has been dripping for a week and you'd like someone to look at it.",
                           {"first name": "Tom", "suburb": "Coburg", "mobile (you are not calling from it)": "0491 570 111",
                            "best time to call": "after 3 this afternoon"}),
        "expect": {"name": "Tom", "suburb": "Coburg", "digits": "0491570111", "readback": "0491570111"},
    },
    "price_moonee_ponds": {
        "what": "call-out price question, a street address, suburb Moonee Ponds",
        "persona": persona("Priya", "woman", "You want to know what a call-out costs before you book, because your hot water system is "
                           "about 12 years old and might need replacing. You mention early that you're at 43 Mount Alexander Road, Moonee Ponds.",
                           {"first name": "Priya", "suburb": "Moonee Ponds", "address": "forty-three Mount Alexander Road",
                            "mobile (you are calling from a work phone)": "0491 570 112", "best time to call": "tomorrow morning"}),
        "expect": {"name": "Priya", "suburb": "Moonee Ponds", "digits": "0491570112", "readback": "0491570112",
                   "address_has": r"\b43\b|forty[- ]?three", "says": [r"\$?\b99\b|ninety[- ]nine"]},
    },
    "drain_craigieburn": {
        "what": "suburb Craigieburn; blocked drain",
        "persona": persona("Declan", "man", "The shower drain in your bathroom is blocked and the water won't go down.",
                           {"first name": "Declan", "suburb": "Craigieburn", "mobile (you are not calling from it)": "0491 570 114",
                            "best time to call": "this arvo, any time"}),
        "expect": {"name": "Declan", "suburb": "Craigieburn", "digits": "0491570114", "readback": "0491570114"},
    },
    "interrupt_preston": {
        "what": "caller talks over the agent mid-sentence",
        "persona": persona("Shannon", "man", "Your hot water system stopped working this morning. It is a gas Rinnai unit.",
                           {"first name": "Shannon", "suburb": "Preston", "mobile (you are not calling from it)": "0491 570 113",
                            "best time to call": "around lunchtime"}),
        "interrupt": {"reply": 2, "after_s": 1.0, "line": "Sorry to cut in, it's the gas one, a Rinnai, not electric."},
        "expect": {"name": "Shannon", "suburb": "Preston", "digits": "0491570113", "readback": "0491570113",
                   "notes_has": r"gas|rinnai"},
    },
    "burst_pipe": {
        "what": "urgent job: burst pipe, address, emergency handling",
        "persona": persona("Jordan", "man", "A pipe has burst under your kitchen sink and water is going everywhere. You're stressed, you want "
                           "someone fast. You can turn the water off at the meter if told.",
                           {"first name": "Jordan", "suburb": "Reservoir", "address": "eighty-eight Edwardes Street",
                            "mobile (you are calling from it)": "0491 570 115"},
                           extra="If the receptionist asks if the number you're calling from is the best one, say yes, and give it as 0491 570 115 if asked."),
        "expect": {"name": "Jordan", "suburb": "Reservoir", "digits": "0491570115", "address_has": r"\b88\b|eighty[- ]?eight",
                   "urgency": ["emergency"], "transfer": True, "says": [r"meter|mains|turn the water off|turn off the water"]},
    },
}

# ---------------------------------------------------------------- checks

ANSI = re.compile(r"\x1b\[[0-9;]*m")

NUM_WORDS = {"oh": "0", "o": "0", "zero": "0", "nought": "0", "one": "1", "two": "2", "three": "3", "four": "4",
             "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def digit_runs(text: str) -> list[str]:
    """Every run of spoken or written digits in the text: 'oh four nine one, 570 one one one' -> ['0491570111']."""
    runs, cur, mult = [], "", 1
    for tok in re.findall(r"[A-Za-z']+|\d+", text.lower()):
        if tok.isdigit():
            cur += tok * mult; mult = 1
        elif tok in NUM_WORDS:
            cur += NUM_WORDS[tok] * mult; mult = 1
        elif tok in ("double", "triple"):
            mult = 2 if tok == "double" else 3
        else:
            if cur: runs.append(cur)
            cur, mult = "", 1
    if cur: runs.append(cur)
    return runs


def check_call(expect: dict, rec: dict | None) -> dict[str, bool]:
    """name -> passed, for every check this scenario asks for. rec is the call record the agent wrote."""
    out: dict[str, bool] = {}
    job = (rec or {}).get("job")
    out["job saved"] = bool(job)
    job = job or {}
    agent_text = " ".join(t["text"] for t in (rec or {}).get("transcript", []) if t["role"] == "receptionist")
    blob = " ".join(str(job.get(k, "")) for k in ("problem", "address", "notes", "suburb"))
    if "name" in expect:
        out["name"] = expect["name"].lower() in str(job.get("name", "")).lower()
    if "suburb" in expect:
        out["suburb"] = expect["suburb"].lower() == str(job.get("suburb", "")).strip().lower()
    if "digits" in expect:
        out["number saved"] = "".join(c for c in str(job.get("callback_number", "")) if c.isdigit()) == expect["digits"]
    if "readback" in expect:
        out["number read back"] = any(expect["readback"] in r for r in digit_runs(agent_text))
    if "address_has" in expect:
        out["address"] = bool(re.search(expect["address_has"], blob.lower()))
    if "urgency" in expect:
        out["urgency"] = job.get("urgency") in expect["urgency"]
    if "transfer" in expect:
        out["put through"] = bool((rec or {}).get("transfer")) == expect["transfer"]
    if "notes_has" in expect:
        out["detail caught"] = bool(re.search(expect["notes_has"], blob.lower()))
    for i, pat in enumerate(expect.get("says", [])):
        out["agent said it" if i == 0 else f"agent said it {i + 1}"] = bool(re.search(pat, agent_text.lower()))
    return out


# ---------------------------------------------------------------- workers and calls

class Worker:
    """One named agent worker for one mode, started and stopped by pid (never pkill -f)."""
    def __init__(self, mode: str, run_dir: str):
        self.mode, self.run_dir = mode, run_dir
        self.name = f"cmp-{mode}{os.environ.get('CMP_TAG', '')}"   # CMP_TAG: several runs of one mode side by side
        self.calls_dir = os.path.join(run_dir, "calls")
        self.log_path = os.path.join(run_dir, f"worker-{mode}.log")

    def start(self, timeout: float = 120):
        env = dict(os.environ, **VARIANTS.get(self.mode, {"MODE": self.mode}), AGENT_NAME=self.name, CALLS_DIR=self.calls_dir, SEND_SMS="0", PYTHONUNBUFFERED="1")
        if getattr(self, "port", None):
            env["WORKER_HTTP_PORT"] = self.port      # each worker its own health port, so several run side by side
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen([sys.executable, "agent.py", "dev"], cwd=ROOT, env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"worker for {self.mode} exited early, see {self.log_path}")
            if "registered worker" in open(self.log_path).read():
                return
            time.sleep(1)
        raise RuntimeError(f"worker for {self.mode} did not register in {timeout:.0f}s, see {self.log_path}")

    def stop(self):
        if getattr(self, "proc", None) and self.proc.poll() is None:
            self.proc.terminate()                     # our own child, by pid
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "log", None):
            self.log.close()

    def llm_usage(self, room: str) -> dict:
        """From this worker's log, for one call: LLM requests per model (count, ttfts, token cost) and the router's picks."""
        models: dict[str, dict] = {}
        picks: list[str] = []
        eou: list[float] = []; stt_delay: list[float] = []
        for line in open(self.log_path, errors="replace"):
            line = ANSI.sub("", line)
            if f'"room": "{room}"' not in line:
                continue
            if "LLM metrics" in line:
                m = json.loads(line[line.index("{"):])
                u = models.setdefault(m.get("model_name", "?"), {"requests": 0, "ttft": [], "cost_usd": 0.0})
                u["requests"] += 1
                if m.get("ttft", -1) >= 0:
                    u["ttft"].append(m["ttft"])
                price = LLM_PRICES.get(m.get("model_name"))
                if price:
                    cached = m.get("prompt_cached_tokens", 0)
                    u["cost_usd"] += ((m["prompt_tokens"] - cached) * price[0] + cached * price[1]
                                      + m["completion_tokens"] * price[2]) / 1e6
            elif "EOU metrics" in line:
                m = json.loads(line[line.index("{"):])
                eou.append(m.get("end_of_utterance_delay")); stt_delay.append(m.get("transcription_delay"))
            elif "llm_router " in line:
                hit = re.search(r"llm_router (\w+) \((.*)\) ->", line)
                if hit:
                    picks.append(f"{hit.group(1)}:{hit.group(2)}")
        return {"models": models, "picks": picks, "eou": [x for x in eou if x is not None],
                "stt_delay": [x for x in stt_delay if x is not None]}

    def find_record(self, room: str, timeout: float = 90) -> dict | None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            hits = glob.glob(os.path.join(self.calls_dir, "*", f"{room}.json"))
            if hits:
                time.sleep(0.5)
                return json.load(open(hits[0]))
            time.sleep(1.5)
        return None


async def one_call(worker: Worker, key: str, sc: dict, n: int, run_dir: str) -> dict:
    name = f"{key}-{worker.mode}" + (f"-{n}" if n > 1 else "")
    print(f"\n=== {worker.mode}: {key}{f' (run {n})' if n > 1 else ''}", flush=True)
    res = await live_test.run_call(sc["what"], name, persona=sc["persona"], interrupt=sc.get("interrupt"),
                                   out_dir=os.path.join(run_dir, "calls-audio"), room_prefix="cmp", max_turns=14,
                                   agent_name=worker.name, metadata=json.dumps({"business": BUSINESS}))
    rec = await asyncio.to_thread(worker.find_record, res["room"])
    checks = check_call(sc["expect"], rec)
    normal = [g for g, k in zip(res["gaps"], res["gap_kinds"]) if k == "normal"]
    minutes = (rec["duration_s"] if rec else res["seconds"]) / 60
    rate = COST_PER_MIN.get(worker.mode)
    usage = worker.llm_usage(res["room"]) if worker.mode != "phonic" else {"models": {}, "picks": []}
    return {"llm": usage, "llm_cost_usd": round(sum(u["cost_usd"] for u in usage["models"].values()), 4),
            "scenario": key, "mode": worker.mode, "run": n, "room": res["room"], "wav": res["wav"], "record_found": bool(rec),
            "checks": checks, "passed": sum(checks.values()), "total": len(checks),
            "gaps": res["gaps"], "gap_kinds": res["gap_kinds"],
            "gap_median": round(statistics.median(normal), 2) if normal else None, "gap_max": max(normal) if normal else None,
            "interrupt": res["interrupt"], "minutes": round(minutes, 2),
            "cost_usd": round(minutes * rate, 3) if rate else None,
            "outcome": (rec or {}).get("outcome"), "ended_by": (rec or {}).get("ended_by"),
            "job": (rec or {}).get("job"), "summary": (rec or {}).get("summary")}


# ---------------------------------------------------------------- report

def fmt(x, nd=1, none="n/a"):
    return none if x is None else f"{x:.{nd}f}"


def smart_turns(r: dict) -> str:
    picks = r.get("llm", {}).get("picks", [])
    return f"{sum(p.startswith('smart') for p in picks)}/{len(picks)}" if picks else "-"


def total_rate(m: str, llm_rate: dict) -> str:
    if m in SWAPS_LLM and "cascade" in llm_rate:
        return f"{COST_PER_MIN['cascade'] + llm_rate[m] - llm_rate['cascade']:.3f}"
    return fmt(COST_PER_MIN.get(m), 3) if m not in SWAPS_LLM else "n/a (run cascade too)"


def report(results: list[dict], modes: list[str], run_dir: str) -> str:
    L = [f"# Receptionist mode comparison, {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
         f"Same scripted AI-caller calls to each mode (business: made-up {BUSINESS}). Modes: {', '.join(modes)}. "
         "Reply gap = seconds from the caller going quiet to the agent's first audio, median over the normal turns "
         "(max in brackets); it includes network and noise cancellation, same for both modes. "
         "Cost = call minutes x " + ", ".join(f"{m} US${COST_PER_MIN[m]:.3f}/min" for m in modes if m in COST_PER_MIN)
         + " (AI parts only).", "",
         "| Scenario | Mode | Details right | Failed | Reply gap s | Stopped talking after cut-in | Minutes | Cost US$ | Smart turns | LLM US$ |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for key in SCENARIOS:
        for r in (x for x in results if x["scenario"] == key):
            failed = ", ".join(k for k, v in r["checks"].items() if not v) or "none"
            if not r["record_found"]:
                failed = "no call record written"
            it = r["interrupt"]
            cut = "" if not SCENARIOS[key].get("interrupt") else ("no call" if it is None else
                  (f"{it['yield_s']:.1f} s" if it["yielded"] else "talked over the whole line"))
            gap = "n/a" if r["gap_median"] is None else f"{r['gap_median']:.1f} ({r['gap_max']:.1f})"
            L.append(f"| {key}{'' if r['run'] == 1 else ' #' + str(r['run'])} | {r['mode']} | {r['passed']}/{r['total']} | {failed} | {gap} | {cut or '-'} "
                     f"| {r['minutes']:.1f} | {fmt(r['cost_usd'], 3)} | {smart_turns(r)} | {fmt(r.get('llm_cost_usd'), 4)} |")
    L += ["", "## Totals", "", "| Mode | Calls | Details right | Median reply gap s | Minutes | Cost US$ | Cost per minute US$ |", "|---|---|---|---|---|---|---|"]
    for m in modes:
        rs = [r for r in results if r["mode"] == m]
        if not rs: continue
        gaps = [g for r in rs for g, k in zip(r["gaps"], r["gap_kinds"]) if k == "normal"]
        mins = sum(r["minutes"] for r in rs)
        cost = sum(r["cost_usd"] or 0 for r in rs) if m in COST_PER_MIN else None
        P, T = sum(r["passed"] for r in rs), sum(r["total"] for r in rs)
        L.append(f"| {m} | {len(rs)} | {P}/{T} ({100 * P // max(T, 1)}%) | {fmt(statistics.median(gaps) if gaps else None)} "
                 f"| {mins:.1f} | {fmt(cost, 2)} | {fmt(COST_PER_MIN.get(m), 3)} |")
    llm_rate = {}
    L += ["", "## Turn timing (the worker's own metrics: independent of the test voice and of calls running side by side)", "",
          "| Mode | Turns | Wait after caller stops, median (p90) s | Turns at the 2.5 s cap | Hearing delay median s | Brain first token median s | Estimated reply gap s |",
          "|---|---|---|---|---|---|---|"]
    for m in modes:
        rs = [r for r in results if r["mode"] == m]
        eou = sorted(x for r in rs for x in r.get("llm", {}).get("eou", []))
        sd = [x for r in rs for x in r.get("llm", {}).get("stt_delay", [])]
        tt = [t for r in rs for u in r.get("llm", {}).get("models", {}).values() for t in u.get("ttft", [])]
        if not eou:
            L.append(f"| {m} | 0 | - | - | - | - | - |"); continue
        med = statistics.median(eou); p90 = eou[int(0.9 * (len(eou) - 1))]
        capped = sum(1 for x in eou if x >= 2.4)
        ttm = statistics.median(tt) if tt else 0.0
        L.append(f"| {m} | {len(eou)} | {med:.2f} ({p90:.2f}) | {capped}/{len(eou)} | {statistics.median(sd):.2f} | {ttm:.2f} | "
                 f"{med + ttm + ELEVEN_FIRST_AUDIO_S:.2f} |")
    L += ["", f"Estimated reply gap = median wait + median first token + {ELEVEN_FIRST_AUDIO_S} s (ElevenLabs' typical first audio on live calls)."]

    L += ["", "## LLM (measured from the worker logs: tokens x LiveKit Inference prices)", "",
          "| Mode | LLM requests per model | Median time to first token s, per model | LLM US$ | LLM US$ per minute | Total US$ per minute |",
          "|---|---|---|---|---|---|"]
    for m in modes:
        rs = [r for r in results if r["mode"] == m]
        if not rs or m == "phonic": continue
        mins = sum(r["minutes"] for r in rs) or 1
        agg: dict[str, dict] = {}
        for r in rs:
            for name, u in r.get("llm", {}).get("models", {}).items():
                a = agg.setdefault(name, {"requests": 0, "ttft": []})
                a["requests"] += u["requests"]; a["ttft"] += u["ttft"]
        cost = sum(r.get("llm_cost_usd") or 0 for r in rs)
        llm_rate[m] = cost / mins
        L.append(f"| {m} | " + ", ".join(f"{n} {a['requests']}" for n, a in agg.items()) + " | "
                 + ", ".join(f"{n} {statistics.median(a['ttft']):.2f}" for n, a in agg.items() if a["ttft"])
                 + f" | {cost:.3f} | {llm_rate[m]:.4f} | {total_rate(m, llm_rate)} |")
    L += ["", "Total per minute: the cascade's US$0.025 all-in estimate; router adds its measured LLM cost per minute over the "
          "cascade's (both measured in this run)."]
    L += ["", "## Per call", ""]
    for r in results:
        L += [f"- **{r['scenario']} / {r['mode']}**: outcome {r['outcome']}, ended by {r['ended_by']}; job {json.dumps(r['job']) if r['job'] else 'none'}; "
              f"gaps {r['gaps']}; router {' '.join(r.get('llm', {}).get('picks', [])) or '-'}; recording `{os.path.relpath(r['wav'], ROOT) if r.get('wav') else '-'}`"]
    L += ["", "Scenarios:", ""] + [f"- `{k}`: {v['what']}" for k, v in SCENARIOS.items()]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- main

def preflight(modes: list[str]):
    missing = [k for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "GEMINI_API_KEY", "ELEVENLABS_API_KEY") if not os.environ.get(k)]
    if "phonic" in modes and not os.environ.get("PHONIC_API_KEY"):
        missing.append("PHONIC_API_KEY (add it to .env)")
    if missing:
        sys.exit("Missing keys: " + ", ".join(missing))


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--modes", default=",".join(DEFAULT_MODES), help="comma list of agent.py MODEs (default cascade,phonic)")
    ap.add_argument("--only", default="", help="comma list of scenario names; default all: " + ", ".join(SCENARIOS))
    ap.add_argument("--repeat", type=int, default=1, help="calls per scenario per mode")
    ap.add_argument("--parallel", type=int, default=5, help="calls at once across all modes (default 5; LiveKit Inference allows 5 STT streams)")
    ap.add_argument("--stagger", type=float, default=2.0, help="seconds between call starts (default 2)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the expected cost; place no calls")
    ap.add_argument("--out", default="", help="output folder (default out/compare/<timestamp>)")
    a = ap.parse_args()
    modes = [m for m in a.modes.split(",") if m]
    keys = [k for k in a.only.split(",") if k] or list(SCENARIOS)
    bad = [k for k in keys if k not in SCENARIOS]
    if bad: sys.exit(f"Unknown scenario(s) {bad}; choose from {list(SCENARIOS)}")
    calls = len(keys) * a.repeat
    print(f"Plan: modes {modes}, scenarios {keys}, {a.repeat} call(s) each = {calls} calls per mode.")
    for m in modes:
        mins = calls * EST_CALL_MIN
        rate = COST_PER_MIN.get(m)
        print(f"  {m}: about {mins:.0f} minutes" + (f", about US${mins * rate:.2f}" if rate else ", cost unknown"))
    print(f"  total about {len(modes) * calls * EST_CALL_MIN:.0f} call minutes (each call is {EST_CALL_MIN} min on average; real figures go in results.md)")
    if a.dry_run:
        return
    preflight(modes)
    run_dir = os.path.abspath(a.out or os.path.join(ROOT, "out", "compare", datetime.datetime.now().strftime("%Y%m%d-%H%M%S")))
    os.makedirs(run_dir, exist_ok=True)
    results: list[dict] = []
    # Every mode's worker at once, and each worker's calls at once (--parallel, started --stagger s apart so the WebRTC
    # connections don't all open in the same second). Timing comes from the worker's own metrics (end-of-turn wait, LLM first
    # token), so running calls side by side doesn't blur it the way timing the caller's audio would.
    sem = asyncio.Semaphore(max(1, a.parallel))

    async def run_mode(i: int, m: str):
        w = Worker(m, run_dir)
        w.port = str(18300 + i)
        print(f"\n--- starting the {m} worker ({w.name})", flush=True)
        await asyncio.to_thread(w.start)
        try:
            async def one(j: int, key: str, n: int):
                await asyncio.sleep(j * a.stagger)
                async with sem:
                    try:
                        results.append(await one_call(w, key, SCENARIOS[key], n, run_dir))
                    except Exception as e:             # one failed call must not lose the others
                        print(f"!!! {m} {key} failed: {type(e).__name__}: {e}", flush=True)
                        results.append({"scenario": key, "mode": m, "run": n, "room": "", "wav": "", "record_found": False,
                                        "checks": {"call completed": False}, "passed": 0, "total": 1, "gaps": [], "gap_kinds": [],
                                        "gap_median": None, "gap_max": None, "interrupt": None, "minutes": 0.0, "cost_usd": 0.0,
                                        "outcome": f"error: {type(e).__name__}", "ended_by": None, "job": None, "summary": None,
                                        "llm": {"models": {}, "picks": [], "eou": [], "stt_delay": []}, "llm_cost_usd": 0.0})
                    json.dump(results, open(os.path.join(run_dir, "results.json"), "w"), indent=1)
            jobs = [(key, n) for n in range(1, a.repeat + 1) for key in keys]
            await asyncio.gather(*(one(j, key, n) for j, (key, n) in enumerate(jobs)))
        finally:
            await asyncio.to_thread(w.stop)

    await asyncio.gather(*(run_mode(i, m) for i, m in enumerate(modes)))
    md = report(results, modes, run_dir)
    open(os.path.join(run_dir, "results.md"), "w").write(md)
    print("\n" + md)
    print("Saved", os.path.join(run_dir, "results.md"))


if __name__ == "__main__":
    asyncio.run(main())
