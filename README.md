# TradieRing

[![tests](https://github.com/kaamiiaar/tradiering/actions/workflows/test.yml/badge.svg)](https://github.com/kaamiiaar/tradiering/actions/workflows/test.yml) [![licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE) ![python](https://img.shields.io/badge/python-3.12-blue)

An open-source AI phone receptionist for tradies: it answers the call, takes the job and texts the summary. Built on LiveKit Agents.

**Listen:** [a sample call, 80 s (mp3)](docs/sample-call.mp3). The words are a real run of `tools/text_calls.py` on DeepSeek (transcript below), voiced afterwards with free edge-tts voices; the live agent speaks with ElevenLabs.

```mermaid
flowchart LR
    caller([Caller]) -->|PSTN| carrier[SIP carrier]
    carrier -->|SIP INVITE| lksip[LiveKit SIP<br/>inbound trunk]
    lksip -->|new room per call| worker

    subgraph worker [agent.py worker]
        direction LR
        vad[Silero VAD +<br/>noise cancellation] --> stt[Speech-to-text<br/>Deepgram nova-3 en-AU<br/>business keyterms]
        stt --> eot[Turn detector<br/>+ pre-roll gate]
        eot --> node[llm_node]
        node --> router{router.py<br/>fast or smart?}
        bank[(Example bank<br/>BM25 pick)] --> node
        router --> chain[ChainLLM<br/>primary, hedge, fallbacks]
        chain --> tts[ElevenLabs TTS<br/>phone-number pacing]
        guard[callguard.py<br/>timers, stalls, fallback lines] -.-> node
    end

    tts -->|audio| caller
    worker -->|call ends| post[jobextract.py<br/>callrecord.py<br/>memory.py]
    post --> sms[notify.py<br/>text to the tradie]
```

## Why it's different

- **The text model is a race, not a single call.** `providers.ChainLLM` gives each turn a first-token deadline, can hedge the same request to a second host after 0.8 s, falls back to the next model on an error or silence, and never lets two answers overlap.
- **Behaviour is taught by retrieved example calls, not a rule list.** A BM25 pick over the example bank takes about 0.2 ms; a test asserts p99 under 5 ms.
- **Call-safety rules are tested offline.** Only a full, valid callback number is saved, one goodbye then a clean hang-up, and a pre-recorded line instead of silence when a provider fails. 314 tests, no keys or network.
- **Benchmarks from an AI caller, misses included.** On hard calls, two-model routing got the job details right on 30/30 calls against 24/30 without it ([benchmarks/](benchmarks/)).

## Try it without a phone

Text calls run the real prompt, tools, example bank and model chain, with no LiveKit, voice or phone account. One text-model key is enough:

```bash
git clone https://github.com/kaamiiaar/tradiering && cd tradiering
uv venv .venv -p 3.12 && uv pip install -p .venv -r requirements.txt     # about 650 MB installed
OPENROUTER_API_KEY=sk-or-... JESSA_BRAIN=new .venv/bin/python tools/text_calls.py --only burst_pipe --repeat 1
```

| Key | Needed? | What for |
|---|---|---|
| `OPENROUTER_API_KEY` | one of these two | DeepSeek V4.1 Flash, the default brain (about US$0.001 a call) |
| `GEMINI_API_KEY` | one of these two | Gemini 3.5 Flash Lite as the brain on its own (free tier); also turns on the LLM judge for rule 1 |
| LiveKit, ElevenLabs | no | only for real voice calls (see Setup) |

An excerpt of the output from the run above (rule 1 is "n/a" because no Gemini key was set for its judge):

```
brain new, openrouter:deepseek/deepseek-v4.1-flash-1017, rules on, job save after, ['burst_pipe'] x 1
burst_pipe         #1  r1 n/a (today False) r2 ok  r3 ok  details 11/11  7s

Details and flow checks: 11/11 (saved once 1/1, name 1/1, suburb 1/1, number 1/1, read back 1/1, ended 1/1, address 1/1, urgency 1/1, transfer 1/1, says 1/1, one summary 1/1)
```

The run's `results.md` also records timings (first token: median 0.61 s, p90 1.06 s) and the full transcript:

<details>
<summary>The transcript</summary>

```
Jessa:  Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?
Caller: Water's going everywhere, a pipe's burst under the kitchen sink!
Jessa:  Turn the water off at the meter first, it's usually out the front near the footpath with a tap on the pipe.
Caller: Okay, I've turned it off at the meter. Can someone come out this afternoon, like three o'clock?
Jessa:  Good, keep clear of any power points near the water. What's your name and street address?
Caller: Jordan. I'm in Reservoir, eighty-eight Edwardes Street.
Jessa:  What's the best number to call you back on?
Caller: Oh four nine one, five seven oh, one one five.
Jessa:  Let me read that back, oh four nine one, five seven oh, one one five?
Caller: Yep, that's right.
Jessa:  Thanks Jordan, I'm getting Dave onto this now.
Jessa:  Dave's being called now and will ring you back within 15 minutes on that number. Do you have any photos you can text him?
Caller: So what time's he coming?
Jessa:  Dave will sort a time with you when he calls, which is happening right now. Any photos you can text him?
Caller: Okay, thanks.
Jessa:  You're welcome Jordan, bye for now.
job after the call: {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under the kitchen sink, water going everywhere",
  "urgency": "emergency", "callback_number": "0491 570 115", "address": "88 Edwardes Street", ...}
```
</details>

## How a call flows

TradieRing is an open-source AI phone receptionist for Australian tradies. When a plumber or electrician is on the tools and can't pick up, the call diverts to TradieRing and the receptionist (Jessa, by default) answers in an Australian voice. She takes the caller's name, suburb, problem and callback number, reads the number back, handles emergencies, price questions, sales calls and wrong numbers, and then hangs up. After the call she sends the tradie a short text summary. It runs on [LiveKit Agents](https://docs.livekit.io/agents/) as a streaming speech-to-text, LLM and text-to-speech pipeline, with a fallback chain for the text model, per-turn retrieval of example calls, and call-safety rules that are tested offline.

1. **Dispatch.** The carrier routes the number to a LiveKit SIP trunk; a dispatch rule creates one room per call and the unnamed worker joins. `businesses.py` matches the dialled number to `businesses/<slug>.json`. An unknown number gets a neutral message-taker with no name, prices or promises.
2. **Greeting.** The first line is fixed text spoken with `session.say` (no model call), and its audio is cached after the first call. A returning caller is greeted by name from `memory.py` (a local SQLite read).
3. **Each turn.** Speech-to-text gets the business's own words as keyterms (its name, the owner, the trade, its services and about 55 nearby suburbs). LiveKit's turn detector decides when the caller has finished; `eot_gate.py` feeds it only a short pre-roll of audio so long silences don't drag its score down. `Receptionist.llm_node` adds the best-matching example calls for the caller's latest words, asks `router.py` whether the turn needs the smart model, and streams the reply through `providers.ChainLLM`.
4. **Tools.** `get_current_time` (open or after hours, Melbourne time), `save_job`, `transfer_to_owner`, `end_call` and `forget_caller`. With `JOB_SAVE=after` there is no `save_job` tool at all: `jobextract.py` reads the job from the transcript once the call ends, so the caller never waits on a tool round trip.
5. **Safety.** `callguard.py` enforces the maximum call length, silence and stall checks, and the callback-number rules: only a full, valid number is ever saved, and "this number's fine" means the real caller ID, never a guess. If a provider fails, the caller hears a pre-recorded line (`lines/*.wav`) instead of silence. After a second failure the call is logged and ended politely.
6. **After the call.** `callrecord.py` writes the transcript, job, outcome and an LLM summary to `calls/<date>/<room>.json`. `jobextract.py` checks the suburb against every Victorian suburb (`suburbs.py`, `soundalike.py`) to fix speech-to-text near-misses such as "Carson" for Carlton. `memory.py` updates the caller's note and `notify.py` texts the tradie.

## The text model: a fallback chain, not a single model

A phone call can't wait for a retry. `providers.ChainLLM` treats each turn as a race against a first-token deadline:

- The **primary** model gets the turn (with `JESSA_BRAIN=new`, DeepSeek V4.1 Flash on OpenRouter, pinned to a short list of fast hosts with thinking off and a low temperature).
- **Hedging** (`LLM_HEDGE_HOSTS`): if the primary has no first token after `LLM_HEDGE_S` (0.8 s), the same request also goes to the next host, and whichever speaks first wins. The other request is cancelled before it says anything.
- **Fallback**: a model that errors, is refused, or has no first token by `LLM_FIRST_TOKEN_S` hands the same turn to the next model (`gemini:gemini-3.5-flash-lite`, then `livekit:openai/gpt-4.1-mini`). Once a reply has started, a failure is final, so the caller never hears two overlapping answers.
- **Circuit breaker**: a refused key, used-up credit or quota error skips that provider for `LLM_DOWN_S` (300 s).

This is a custom chain rather than LiveKit's `FallbackAdapter` for two reasons. The adapter re-probes a failed model in the background with the whole call context. And its timeout applies per read, which OpenRouter's keep-alive lines keep resetting, so a stalled host never times out.

OpenRouter routing is locked down by default: zero-data-retention hosts only, no data collection, and a default ignore list of hosts (`OPENROUTER_*` settings in `providers.py`).

**Two-model routing** (`LLM_ROUTER=on`, `router.py`): plain regexes on the caller's latest words send the hard turns (price questions, bookings, upset or confused callers, emergencies, long turns) to a smarter model, and everything else stays on the fast one. There is no extra model call, so no added latency. Upset and emergency turns stay smart for the next two turns.

## Example bank: teaching by example, not by rules

The receptionist's behaviour comes mostly from example calls, not from a long rule list. `example_bank.py` loads three layers, and the later layer wins:

1. `example_bank/shared.md`: calls every trade gets (wrong numbers, sales calls, recorded messages, unsure callers).
2. `example_bank/<trade>.md`: calls for one trade.
3. `businesses/<slug>.prefs.md`: one tradie's own rules, word for word, injected as PRIORITY RULES above every example, plus their own example calls.

Every caller line is indexed with its call state (first line or not, job saved or not, last tool). A BM25 pick over light stems takes about 0.1 to 0.3 ms (`tests/test_example_bank.py` asserts a p99 under 5 ms). A business only ever picks from shared calls, its own trade and its own calls, so a carpenter never gets a plumbing example.

**This repo ships a small sample:** 15 calls across shared, plumber, electrician and carpenter, plus starter examples for three trades. The full bank is kept private. The format is documented at the top of `example_bank.py`, so you can write your own.

## Benchmarks

All numbers come from `tools/compare.py`: an AI caller (Gemini writes the lines and a TTS voice speaks them) rings the real agent over LiveKit using five scripted scenarios: a mobile number read-back, a price question with a street address, a suburb that speech-to-text often gets wrong, a caller talking over the agent, and a burst pipe. "Details right" checks the saved job against the facts the caller was given. "Reply gap" is the time from the caller going quiet to the agent's first audio, including network and noise cancellation. The samples are small (one to three calls per scenario).

| Run | Setup | Details right | Median reply gap |
|---|---|---|---|
| [2026-11-08](benchmarks/2026-11-08-cascade-vs-phonic.md) | Pipeline (Deepgram, gpt-4.1-mini, ElevenLabs) | 30/31 (96%) | 1.7 s |
| | Phonic-1 speech-to-speech | 29/31 (93%) | 1.2 s |
| [2026-11-08, run 2](benchmarks/2026-11-08-run2-cascade-vs-phonic.md) | Pipeline | 27/31 (87%) | 1.7 s |
| | Phonic-1 | 12/31 (38%) | 1.2 s |
| [2026-11-12](benchmarks/2026-11-12-router-on-vs-off.md) | Pipeline, router off | 23/31 (74%) | 1.8 s |
| | Pipeline, router on | 30/31 (96%) | 2.0 s |
| [2026-11-12, hard calls x2](benchmarks/2026-11-12-router-hard-calls-x2.md) | Router off | 24/30 (80%) | 1.9 s |
| | Router on | 30/30 (100%) | 1.8 s |

From the 2026-11-12 run, measured from the worker logs: the median time to first token was 0.80 s for gpt-4.1-mini and 0.70 s for gpt-4.1. The router sent 6 of 47 LLM requests to the smart model, which raised the measured LLM cost from US$0.0029 to US$0.0049 per call minute. Phonic-1 replied faster, but in run 2 it failed to save the job on three of five calls, and it can't use your own LLM, so the pipeline stayed the default.

The dollar figures per call minute in the files (US$0.025 for the pipeline, US$0.07 for Phonic) are list-price estimates for the AI parts, not billed amounts.

## Setup

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/) (or pip).

```bash
uv venv .venv -p 3.12
uv pip install -p .venv -r requirements.txt
cp .env.example .env        # then fill in the keys you use
```

The minimum for a live call is a LiveKit Cloud project (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`) and an ElevenLabs key. With the default `JESSA_BRAIN=legacy`, speech-to-text and the text model both run through LiveKit Inference on the LiveKit key. `JESSA_BRAIN=new` uses direct models instead and needs `OPENROUTER_API_KEY` (or `GEMINI_API_KEY` alone).

`JESSA_BRAIN` picks a group of defaults (each setting still overrides it):

| `JESSA_BRAIN` | Models | Fallback chain, example bank, router | Keys |
|---|---|---|---|
| `legacy` (default) | LiveKit Inference (Deepgram nova-3, gpt-4.1-mini) | no | LiveKit, ElevenLabs |
| `new` | direct: DeepSeek on OpenRouter, then Gemini, then LiveKit Inference | yes (what most of this README describes) | plus `OPENROUTER_API_KEY` or `GEMINI_API_KEY` |

## Running it

```bash
.venv/bin/python agent.py dev          # then talk to it at https://agents-playground.livekit.io
.venv/bin/python agent.py start        # production mode (takes phone calls if a SIP trunk dispatches to it)
```

Every call uses the made-up demo business `businesses/ridgeline-plumbing.json` unless the dialled number or the room metadata (`{"business": "<slug>"}`) selects another. To connect a real Australian number, see [`telephony/README.md`](telephony/README.md).

Testing without a phone:

```bash
.venv/bin/python tools/text_calls.py --only burst_pipe       # scripted callers as text against the real prompt, tools and model chain
.venv/bin/python lab/sim.py --n 4                     # an LLM plays varied callers; review them at lab/server.py
AGENT_NAME=dev-x .venv/bin/python agent.py dev        # a named worker, then in another terminal:
AGENT_NAME=dev-x .venv/bin/python tools/live_test.py "a caller with a blocked drain in Coburg" drain
.venv/bin/python tools/compare.py --dry-run                  # the benchmark harness: plan and cost first
```

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -t .
```

314 tests, all offline: no keys, no network and no LiveKit server needed. Models, SIP and the LiveKit API are faked where a test needs them. They cover the fallback chain and hedging, the router, callback-number and hang-up rules, the example bank (parsing, routing and pick latency), job extraction, caller memory and its privacy filter, warm transfer, the turn-detector gate, call recording and suburb correction.

## Project layout

| Path | What |
|---|---|
| `agent.py` | The LiveKit worker: session setup, the `Receptionist` agent and its tools, the per-turn `llm_node`, call lifecycle and watchdog |
| `providers.py` | Model selection by env, `ChainLLM` (fallback chain, hedging, circuit breaker), STT choice and keyterms |
| `router.py` | Fast/smart routing per turn |
| `example_bank.py`, `example_bank/`, `starter_examples*` | Example calls and the BM25 picker |
| `prompt.py`, `form_prompt.py`, `model_prompts/` | System prompts built from a business file; per-model-family add-ons |
| `callguard.py`, `speech.py` | Call-safety rules and timers; phone-number pacing for TTS |
| `eot_gate.py` | Pre-roll gate in front of LiveKit's turn detector (`EOT_GATE=1`) |
| `jobextract.py`, `suburbs.py`, `soundalike.py` | After-call job extraction and suburb correction |
| `callrecord.py`, `callaudio.py`, `callwords.py`, `notify.py` | Call records, two-sided recording, the tradie's summary text |
| `memory.py` | Returning-caller memory (SQLite, per business, with a sensitive-data filter) |
| `transfer.py` | Warm transfer to the owner's mobile (`TRANSFER_MODE=warm`, off by default) |
| `businesses.py`, `businesses/` | Business files, opening hours and number matching |
| `phonic_mode.py` | Phonic-1 speech-to-speech as an alternative mode |
| `tools/` | Run-by-hand harnesses: text calls (`text_calls.py`), AI-caller audio calls (`live_test.py`), the benchmark harness (`compare.py`), fallback-line recording (`make_lines.py`) and a call browser (`calls.py`) |
| `lab/` | A simulation lab: an LLM plays varied callers, LLM judges and a review page |
| `scripts/` | Latency and STT bake-offs, end-of-turn replay, hold music and ringback generators |
| `telephony/` | LiveKit SIP trunk and dispatch setup |
| `lines/` | Pre-recorded fallback lines and hold music |
| `data/` | Victorian suburbs with postcodes and centres; common first names |
| `benchmarks/` | Results from `tools/compare.py` |

## Settings

Everything is set with environment variables, and the defaults are safe. `JESSA_BRAIN` (`legacy` or `new`) sets a group of defaults at once, and each individual setting still overrides it. The full list with explanations is in the docstrings at the top of `agent.py`, `providers.py`, `example_bank.py`, `callguard.py` and `transfer.py`.

## Licence

MIT. See [LICENSE](LICENSE).

Third-party parts keep their own terms: LiveKit's turn-detector model has its own licence, the noise-cancellation plugin needs LiveKit Cloud, edge-tts (used only for free test voices) is LGPL-3.0, and `data/vic_suburbs.tsv` derives from Matthew Proctor's [Australian postcodes list](https://www.matthewproctor.com/australian_postcodes).

Built by Kamyar Karimi. More at [kaamiiaar.com](https://kaamiiaar.com), and [@kaamiiaar](https://x.com/kaamiiaar) on X.
