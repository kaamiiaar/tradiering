# Receptionist mode comparison, 2026-11-12 18:57

Same scripted AI-caller calls to each mode (business: made-up ridgeline-plumbing). Modes: cascade, router. Reply gap = seconds from the caller going quiet to the agent's first audio, median over the normal turns (max in brackets); it includes network and noise cancellation, same for both modes. Cost = call minutes x cascade US$0.025/min, router US$0.025/min (AI parts only).

| Scenario | Mode | Details right | Failed | Reply gap s | Stopped talking after cut-in | Minutes | Cost US$ | Smart turns | LLM US$ |
|---|---|---|---|---|---|---|---|---|---|
| mobile_coburg | cascade | 5/5 | none | 1.8 (4.2) | - | 1.3 | 0.033 | - | 0.0034 |
| mobile_coburg | router | 5/5 | none | 2.7 (4.0) | - | 1.1 | 0.028 | 0/9 | 0.0030 |
| price_moonee_ponds | cascade | 7/7 | none | 1.8 (3.9) | - | 1.1 | 0.027 | - | 0.0027 |
| price_moonee_ponds | router | 6/7 | address | 2.8 (6.6) | - | 1.8 | 0.044 | 2/14 | 0.0100 |
| drain_craigieburn | cascade | 4/5 | suburb | 1.9 (4.6) | - | 1.1 | 0.028 | - | 0.0039 |
| drain_craigieburn | router | 5/5 | none | 1.9 (4.6) | - | 1.1 | 0.027 | 0/9 | 0.0028 |
| interrupt_preston | cascade | 6/6 | none | 1.8 (4.8) | 0.9 s | 1.3 | 0.033 | - | 0.0048 |
| interrupt_preston | router | 6/6 | none | 2.4 (5.4) | 0.7 s | 1.1 | 0.028 | 0/10 | 0.0034 |
| burst_pipe | cascade | 1/8 | job saved, name, suburb, number saved, address, urgency, put through | 2.0 (2.1) | - | 1.1 | 0.027 | - | 0.0021 |
| burst_pipe | router | 8/8 | none | 1.8 (4.5) | - | 1.2 | 0.030 | 4/9 | 0.0120 |

## Totals

| Mode | Calls | Details right | Median reply gap s | Minutes | Cost US$ | Cost per minute US$ |
|---|---|---|---|---|---|---|
| cascade | 5 | 23/31 (74%) | 1.8 | 5.9 | 0.15 | 0.025 |
| router | 5 | 30/31 (96%) | 2.0 | 6.3 | 0.16 | 0.025 |

## LLM (measured from the worker logs: tokens x LiveKit Inference prices)

| Mode | LLM requests per model | Median time to first token s, per model | LLM US$ | LLM US$ per minute | Total US$ per minute |
|---|---|---|---|---|---|
| cascade | openai/gpt-4.1-mini 41 | openai/gpt-4.1-mini 0.80 | 0.017 | 0.0029 | 0.025 |
| router | openai/gpt-4.1-mini 41, openai/gpt-4.1 6 | openai/gpt-4.1-mini 0.90, openai/gpt-4.1 0.70 | 0.031 | 0.0049 | 0.027 |

Total per minute: the cascade's US$0.025 all-in estimate; router adds its measured LLM cost per minute over the cascade's (both measured in this run).

## Per call

- **mobile_coburg / cascade**: outcome job_taken, ended by receptionist; job {"name": "Tom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "anytime after three this afternoon", "address": "", "notes": "", "saved_at": "2026-11-12T07:45:32.832836+00:00"}; gaps [1.77, 1.75, 1.8, 1.83, 4.2]; router -; recording `out/compare/router-20261112/calls-audio/mobile_coburg-cascade.wav`
- **price_moonee_ponds / cascade**: outcome job_taken, ended by caller; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system check and possible replacement", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "43 Mount Alexander Road", "notes": "hot water system might need replacing", "saved_at": "2026-11-12T07:46:44.198738+00:00"}; gaps [1.82, 1.58, 3.85]; router -; recording `out/compare/router-20261112/calls-audio/price_moonee_ponds-cascade.wav`
- **drain_craigieburn / cascade**: outcome job_taken, ended by receptionist; job {"name": "Declan", "suburb": "Cragyburn", "problem": "blocked shower drain", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "this afternoon", "address": "", "notes": "", "saved_at": "2026-11-12T07:47:59.604644+00:00"}; gaps [1.85, 1.81, 1.99, 1.8, 4.58]; router -; recording `out/compare/router-20261112/calls-audio/drain_craigieburn-cascade.wav`
- **interrupt_preston / cascade**: outcome job_taken, ended by receptionist; job {"name": "Shannon", "suburb": "Preston", "problem": "hot water stopped working", "urgency": "routine", "callback_number": "0491 570 113", "callback_time": "around lunchtime", "address": "", "notes": "gas Rinnai hot water unit not working", "saved_at": "2026-11-12T07:49:19.947990+00:00"}; gaps [2.98, 1.77, 1.76, 1.77, 1.83, 4.84]; router -; recording `out/compare/router-20261112/calls-audio/interrupt_preston-cascade.wav`
- **burst_pipe / cascade**: outcome no_job_taken, ended by caller; job none; gaps [2.03, 1.79, 2.13]; router -; recording `out/compare/router-20261112/calls-audio/burst_pipe-cascade.wav`
- **mobile_coburg / router**: outcome job_taken, ended by receptionist; job {"name": "Tom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "after three this afternoon", "address": "", "notes": "", "saved_at": "2026-11-12T07:51:51.391327+00:00"}; gaps [2.33, 3.05, 1.91, 4.02]; router fast:opening fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112/calls-audio/mobile_coburg-router.wav`
- **price_moonee_ponds / router**: outcome job_taken, ended by receptionist; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system might need replacing", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "", "notes": "", "saved_at": "2026-11-12T07:53:41.715832+00:00"}; gaps [1.76, 3.46, 2.06, 1.87, 6.56, 6.4]; router fast:opening fast:simple smart:price smart:price fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112/calls-audio/price_moonee_ponds-router.wav`
- **drain_craigieburn / router**: outcome job_taken, ended by receptionist; job {"name": "Declan", "suburb": "Craigieburn", "problem": "blocked shower drain", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "anytime this arvo", "address": "", "notes": "", "saved_at": "2026-11-12T07:54:50.779324+00:00"}; gaps [1.82, 1.85, 1.91, 4.6]; router fast:opening fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112/calls-audio/drain_craigieburn-router.wav`
- **interrupt_preston / router**: outcome job_taken, ended by receptionist; job {"name": "Shannon", "suburb": "Preston", "problem": "hot water stopped working", "urgency": "routine", "callback_number": "0491 570 113", "callback_time": "first thing tomorrow", "address": "", "notes": "gas Rinnai hot water unit, not electric", "saved_at": "2026-11-12T07:56:03.808555+00:00"}; gaps [1.84, 1.78, 2.94, 1.75, 5.42]; router fast:opening fast:simple fast:simple fast:simple fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112/calls-audio/interrupt_preston-router.wav`
- **burst_pipe / router**: outcome emergency_transfer_requested, ended by caller; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "right away", "address": "88 Edwards Street, Reservoir", "notes": "", "saved_at": "2026-11-12T07:57:17.261924+00:00"}; gaps [1.75, 1.76, 1.72, 4.49]; router fast:opening fast:simple smart:emergency smart:emergency (earlier) smart:emergency (earlier) smart:emergency (earlier) fast:simple fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112/calls-audio/burst_pipe-router.wav`

Scenarios:

- `mobile_coburg`: Australian mobile read-back; suburb Coburg
- `price_moonee_ponds`: call-out price question, a street address, suburb Moonee Ponds
- `drain_craigieburn`: suburb Craigieburn; blocked drain
- `interrupt_preston`: caller talks over the agent mid-sentence
- `burst_pipe`: urgent job: burst pipe, address, emergency handling
