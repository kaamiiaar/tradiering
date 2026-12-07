"""Time to first token and token cost per request for text models, on Jessa's real prompt and tools (no call, no
voice): a few caller turns from a typical call, each sent N times, through providers.make_llm (the same path the
worker uses). Real API calls on your keys; a run of the defaults costs well under a cent.

  .venv/bin/python scripts/llm_bench.py gemini livekit            # providers (their default models), 3 rounds
  .venv/bin/python scripts/llm_bench.py openrouter --rounds 5
  .venv/bin/python scripts/llm_bench.py gemini:gemini-3.8-flash

Per request: seconds to the first text or tool call, prompt/cached/completion tokens and US$ (compare.LLM_PRICES).
The last case replays a save_job call another model wrote, which checks Gemini's placeholder thought signature.
"""
import argparse, asyncio, os, statistics, sys, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agent, businesses, compare, providers   # agent loads .env
from livekit.agents import APIConnectOptions, llm

BIZ = businesses.load_business("ridgeline-plumbing")
CASES = [
    ["Hi, yeah, my hot water system's stopped working, no hot water at all since this morning."],
    ["Hi, yeah, my hot water system's stopped working.", "Right, sorry to hear that. Can I grab your name?",
     "It's Sarah. How much is a call-out, roughly?"],
    ["G'day, burst pipe under the kitchen sink, water everywhere!", "Okay, turn the water off at the mains if you can. What's your name and suburb?",
     "Tom, Reservoir. My number's oh four nine one, five seven oh, one one one."],
]


def ctx_for(rec, turns, tool_history=False):
    c = llm.ChatContext.empty()
    c.add_message(role="system", content=rec.instructions)
    c.add_message(role="assistant", content="Ridgeline Plumbing, this is Jessa. How can I help?")
    for i, t in enumerate(turns):
        c.add_message(role="user" if i % 2 == 0 else "assistant", content=t)
    if tool_history:   # a save_job another model wrote (no Gemini thought signature), then the caller's next line
        c.items.append(llm.FunctionCall(call_id="call_x1", name="save_job", arguments=(
            '{"name": "Tom", "suburb": "Reservoir", "problem": "burst pipe under the kitchen sink", '
            '"urgency": "emergency", "callback_number": "0491 570 111"}')))
        c.items.append(llm.FunctionCallOutput(call_id="call_x1", name="save_job", output="Saved.", is_error=False))
        c.add_message(role="user", content="Great, how long till someone gets here?")
    return c


def price(model, usage):
    p = compare.LLM_PRICES.get(model)
    if not p or not usage:
        return None
    cached = usage.prompt_cached_tokens or 0
    return ((usage.prompt_tokens - cached) * p[0] + cached * p[1] + usage.completion_tokens * p[2]) / 1e6


async def one(model, chat_ctx, tools):
    t0, first, usage, text, calls = time.perf_counter(), None, None, "", []
    async with model.chat(chat_ctx=chat_ctx, tools=tools,
                          conn_options=APIConnectOptions(max_retry=0, timeout=10)) as s:
        async for ch in s:
            if ch.delta and (ch.delta.content or ch.delta.tool_calls) and first is None:
                first = time.perf_counter() - t0
            if ch.delta:
                text += ch.delta.content or ""
                calls += [t.name for t in ch.delta.tool_calls]
            if ch.usage:
                usage = ch.usage
    return first, usage, text, calls


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("specs", nargs="+", help="provider or provider:model (livekit, gemini, openrouter)")
    ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    rec = agent.Receptionist(BIZ)
    for spec in a.specs:
        p, m = providers.parse_spec(spec)
        model = providers.make_llm(f"{p}:{m}" if p != "livekit" else m)
        ttfts, costs, tokens = [], [], []
        print(f"\n== {p}:{m}")
        cases = [(t, False) for t in CASES] + [(CASES[2], True)]
        for r in range(a.rounds):
            for turns, hist in cases:
                try:
                    first, usage, text, calls = await one(model, ctx_for(rec, turns, hist), rec.tools)
                except Exception as e:
                    print(f"  FAILED ({'tool history' if hist else len(turns)}): {type(e).__name__}: {str(e)[:200]}")
                    continue
                c = price(m, usage)
                ttfts.append(first) if first is not None else None
                costs.append(c) if c is not None else None
                tokens.append((usage.prompt_tokens, usage.prompt_cached_tokens, usage.completion_tokens) if usage else None)
                if r == 0:
                    print(f"  {first or -1:.2f}s {('tools ' + ','.join(calls)) if calls else ''} {text.strip()[:110]!r}")
        if ttfts:
            print(f"  first token: median {statistics.median(ttfts):.2f}s, min {min(ttfts):.2f}, max {max(ttfts):.2f}"
                  f" over {len(ttfts)} requests")
        if costs:
            pt = statistics.median(t[0] for t in tokens if t)
            print(f"  per request: median {pt:.0f} prompt tokens, US${statistics.mean(costs):.5f} mean")
        await model.aclose()


if __name__ == "__main__":
    asyncio.run(main())
