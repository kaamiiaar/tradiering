"""Two simulated calls from the same number (returning-caller memory): call 2 should greet Sarah by name, not re-ask her name or
address, confirm the address and use her "after 5pm" preference. Starts its own named worker (mem-test) with its own calls folder
under out/memory-test/<run>/, so the production worker and real call records are untouched. About US$0.05 to 0.10 a run.

  .venv/bin/python tools/memory_live_test.py
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import asyncio, json, os, sys, time
RUN = os.path.join(ROOT, "out", "memory-test", time.strftime("%Y%m%d-%H%M%S"))
os.makedirs(RUN, exist_ok=True)
os.environ.update(CALLER_MEMORY_TEST="1", JESSA_DATA_DIR=os.path.join(RUN, "jessa-data"))
import compare, live_test, memory
NUMBER = "+61491571266"   # ACMA fiction range
BASE = ("You are Sarah, ringing a plumber's office. Reply with ONLY your next spoken line, short, natural Australian English. "
        "Your mobile is 0491 571 266 and it's the number you're calling from. ")
P1 = BASE + ("Your hot water system is leaking from the bottom, a slow drip, not an emergency. You live at 12 Gilbert Road, Preston. "
             "You're only free after 5pm on weekdays, and mention you have a dog so they should knock loudly. Give details when asked. "
             "When the call is wrapped up, say bye.")
P2 = BASE + ("You rang last week about your hot water system leaking. The plumber hasn't come yet and it's now leaking more. "
             "Don't volunteer your name, suburb or address unless asked: wait to see if they remember you. If asked, you're Sarah at 12 Gilbert Road, Preston. If they ask whether you're still "
             "at the same address, say yes. When the call is wrapped up, say bye.")

async def main():
    w = compare.Worker("cascade", RUN); w.name = "mem-test"
    w.start()
    os.environ["AGENT_NAME"] = w.name
    os.environ["BUSINESS_META"] = json.dumps({"business": "ridgeline-plumbing", "caller_number": NUMBER})
    os.environ["CALLER_MEMORY_DB"] = os.path.join(w.calls_dir, "memory.db")
    out = {}
    try:
        for i, p in ((1, P1), (2, P2)):
            res = await live_test.run_call("hot water", f"mem-call{i}", persona=p, out_dir=RUN, room_prefix="mem", max_turns=14)
            rec = await asyncio.to_thread(w.find_record, res["room"])
            out[i] = {"transcript": res.get("transcript"), "record_memory": rec and rec.get("memory"), "job": rec and rec.get("job"),
                      "summary": rec and rec.get("summary"), "note_after": memory.get("ridgeline-plumbing", NUMBER), "wav": res["wav"],
                      "seconds": res.get("seconds")}
            print(json.dumps(out[i], indent=1, default=str), flush=True)
    finally:
        w.stop()
        json.dump(out, open(os.path.join(RUN, "results.json"), "w"), indent=1, default=str)
        print("RUN", RUN)

asyncio.run(main())
