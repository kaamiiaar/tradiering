"""Two (or more) simulated calls at the same time against a NAMED test worker, then a check that every call was answered,
saved a job with a full callback number, hung up by itself after one goodbye, and wrote its call record.

  # terminal 1: a named worker with its own call records (never an unnamed worker on a machine shared with a live deployment: it would take real calls)
  AGENT_NAME=dev-x CALLS_DIR=/tmp/cc-calls .venv/bin/python agent.py start
  # terminal 2:
  AGENT_NAME=dev-x CALLS_DIR=/tmp/cc-calls .venv/bin/python tools/live_concurrency_test.py [--calls 2]

Exit code 0 when every call passes. Costs about two short calls (AI caller and agent).
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import argparse, asyncio, glob, json, os, sys, time
import live_test

PERSONA = ("You are {name}, ringing a plumber about a leaking hot water system in {suburb}, not an emergency. Your mobile is "
           "0412 345 678; if asked for it, say it exactly like that, and confirm a read-back only if it matches. Mornings suit. "
           "Reply with ONLY your next spoken line, short, natural Australian speech. When the receptionist has wrapped up or "
           "said goodbye, reply with exactly END.")
CALLERS = [("Priya", "Coburg"), ("Tom", "Reservoir"), ("Sue", "Bundoora"), ("Ben", "Ivanhoe")]


def record_for(room: str, calls_dir: str, wait_s: float = 20) -> dict | None:
    end = time.time() + wait_s
    while time.time() < end:
        for p in glob.glob(os.path.join(calls_dir, "*", f"{room}.json")):
            try:
                return json.load(open(p))
            except ValueError:
                pass
        time.sleep(0.5)
    return None


def check(res: dict, rec: dict | None) -> list[str]:
    bad = []
    if not res.get("first_word_s"):
        bad.append("never answered")
    if rec is None:
        return bad + ["no call record"]
    job = rec.get("job") or {}
    if "".join(c for c in job.get("callback_number", "") if c.isdigit()) != "0412345678":
        bad.append(f"callback number {job.get('callback_number')!r}")
    if rec.get("ended_by") != "receptionist" or rec.get("ended_reason") != "goodbye":
        bad.append(f"ended by {rec.get('ended_by')} ({rec.get('ended_reason')})")
    goodbyes = [t for t in rec.get("transcript", []) if t["role"] == "receptionist" and "thanks for calling" in t["text"].lower()]
    if len(goodbyes) > 1:
        bad.append(f"{len(goodbyes)} goodbyes")
    if rec.get("errors"):
        bad.append(f"errors: {[e['kind'] for e in rec['errors']]}")
    return bad


async def main(n: int) -> int:
    if not os.environ.get("AGENT_NAME"):
        sys.exit("set AGENT_NAME to your named test worker (never test against the unnamed production worker)")
    calls_dir = os.environ.get("CALLS_DIR") or os.path.join(ROOT, "calls")
    out = os.path.join("out", "concurrency", time.strftime("%Y%m%d-%H%M%S"))
    os.environ.setdefault("BUSINESS_META", json.dumps({"business": "ridgeline-plumbing"}))
    people = [CALLERS[i % len(CALLERS)] for i in range(n)]
    results = await asyncio.gather(*[
        live_test.run_call("hot water", f"cc{i}", persona=PERSONA.format(name=nm, suburb=sb), out_dir=out, room_prefix="test")
        for i, (nm, sb) in enumerate(people)])
    failed = 0
    for res in results:
        bad = check(res, record_for(res["room"], calls_dir))
        failed += bool(bad)
        print(f"{res['room']}: first word {res.get('first_word_s')}s, gaps {res['gaps']} -> {'PASS' if not bad else 'FAIL ' + '; '.join(bad)}")
    print(f"{n - failed}/{n} calls passed")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, default=2)
    sys.exit(asyncio.run(main(ap.parse_args().calls)))
