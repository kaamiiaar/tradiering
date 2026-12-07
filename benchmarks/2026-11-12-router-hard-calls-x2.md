# Receptionist mode comparison, 2026-11-12 19:08

Same scripted AI-caller calls to each mode (business: made-up ridgeline-plumbing). Modes: cascade, router. Reply gap = seconds from the caller going quiet to the agent's first audio, median over the normal turns (max in brackets); it includes network and noise cancellation, same for both modes. Cost = call minutes x cascade US$0.025/min, router US$0.025/min (AI parts only).

| Scenario | Mode | Details right | Failed | Reply gap s | Stopped talking after cut-in | Minutes | Cost US$ | Smart turns | LLM US$ |
|---|---|---|---|---|---|---|---|---|---|
| price_moonee_ponds | cascade | 6/7 | address | 2.2 (4.1) | - | 1.3 | 0.032 | - | 0.0036 |
| price_moonee_ponds #2 | cascade | 2/7 | job saved, name, suburb, number saved, address | 2.1 (2.9) | - | 1.3 | 0.032 | - | 0.0028 |
| price_moonee_ponds | router | 7/7 | none | 1.7 (3.6) | - | 1.1 | 0.029 | 2/8 | 0.0059 |
| price_moonee_ponds #2 | router | 7/7 | none | 1.8 (5.3) | - | 1.2 | 0.030 | 2/10 | 0.0132 |
| burst_pipe | cascade | 8/8 | none | 1.9 (3.1) | - | 1.1 | 0.026 | - | 0.0031 |
| burst_pipe #2 | cascade | 8/8 | none | 2.4 (3.2) | - | 1.0 | 0.026 | - | 0.0031 |
| burst_pipe | router | 8/8 | none | 2.6 (3.0) | - | 1.3 | 0.033 | 4/10 | 0.0087 |
| burst_pipe #2 | router | 8/8 | none | 1.6 (4.4) | - | 1.3 | 0.032 | 6/12 | 0.0129 |

## Totals

| Mode | Calls | Details right | Median reply gap s | Minutes | Cost US$ | Cost per minute US$ |
|---|---|---|---|---|---|---|
| cascade | 4 | 24/30 (80%) | 1.9 | 4.6 | 0.12 | 0.025 |
| router | 4 | 30/30 (100%) | 1.8 | 4.9 | 0.12 | 0.025 |

## LLM (measured from the worker logs: tokens x LiveKit Inference prices)

| Mode | LLM requests per model | Median time to first token s, per model | LLM US$ | LLM US$ per minute | Total US$ per minute |
|---|---|---|---|---|---|
| cascade | openai/gpt-4.1-mini 37 | openai/gpt-4.1-mini 0.79 | 0.013 | 0.0027 | 0.025 |
| router | openai/gpt-4.1-mini 24, openai/gpt-4.1 14 | openai/gpt-4.1-mini 0.92, openai/gpt-4.1 0.71 | 0.041 | 0.0083 | 0.031 |

Total per minute: the cascade's US$0.025 all-in estimate; router adds its measured LLM cost per minute over the cascade's (both measured in this run).

## Per call

- **burst_pipe / cascade**: outcome emergency_transfer_requested, ended by receptionist; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "as soon as possible", "address": "88 Edward Street, Reservoir", "notes": "", "saved_at": "2026-11-12T07:59:07.956125+00:00"}; gaps [1.85, 1.64, 1.88, 3.14]; router -; recording `out/compare/router-20261112-hard/calls-audio/burst_pipe-cascade.wav`
- **burst_pipe / cascade**: outcome emergency_transfer_requested, ended by receptionist; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "now", "address": "88 Edward Street", "notes": "", "saved_at": "2026-11-12T08:00:13.925953+00:00"}; gaps [1.82, 1.67, 2.94, 3.22]; router -; recording `out/compare/router-20261112-hard/calls-audio/burst_pipe-cascade-2.wav`
- **price_moonee_ponds / cascade**: outcome job_taken, ended by receptionist; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system maybe needing replacement", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "", "notes": "hot water system might need replacing", "saved_at": "2026-11-12T08:01:38.255081+00:00"}; gaps [2.49, 1.9, 1.87, 4.13]; router -; recording `out/compare/router-20261112-hard/calls-audio/price_moonee_ponds-cascade.wav`
- **price_moonee_ponds / cascade**: outcome no_job_taken, ended by caller; job none; gaps [1.84, 2.87, 2.06]; router -; recording `out/compare/router-20261112-hard/calls-audio/price_moonee_ponds-cascade-2.wav`
- **burst_pipe / router**: outcome emergency_transfer_requested, ended by receptionist; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "now", "address": "eighty eight Edward Street, Reservoir", "notes": "", "saved_at": "2026-11-12T08:04:34.697565+00:00"}; gaps [1.7, 2.6, 3.0, 2.19, 2.74]; router fast:opening smart:emergency smart:emergency smart:emergency (earlier) smart:emergency (earlier) fast:simple fast:simple fast:simple fast:simple fast:simple; recording `out/compare/router-20261112-hard/calls-audio/burst_pipe-router.wav`
- **burst_pipe / router**: outcome emergency_transfer_requested, ended by receptionist; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen, water everywhere", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "as soon as possible", "address": "88 Edwards Street, Reservoir", "notes": "", "saved_at": "2026-11-12T08:05:54.293540+00:00"}; gaps [1.6, 1.59, 1.61, 1.88, 4.42]; router fast:opening smart:emergency smart:emergency smart:emergency smart:emergency (earlier) smart:emergency (earlier) smart:emergency (earlier) fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112-hard/calls-audio/burst_pipe-router-2.wav`
- **price_moonee_ponds / router**: outcome job_taken, ended by caller; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system acting up", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "43 Mount Alexander Road", "notes": "", "saved_at": "2026-11-12T08:07:06.611033+00:00"}; gaps [1.62, 1.72, 3.65]; router fast:opening smart:price smart:price fast:simple fast:simple fast:simple fast:simple fast:tool follow-up; recording `out/compare/router-20261112-hard/calls-audio/price_moonee_ponds-router.wav`
- **price_moonee_ponds / router**: outcome job_taken, ended by caller; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system might need replacing", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "first thing tomorrow", "address": "43 Mount Alexander Road", "notes": "hot water system might need replacing", "saved_at": "2026-11-12T08:08:21.657097+00:00"}; gaps [1.79, 1.67, 1.81, 5.35]; router fast:opening smart:price smart:price fast:simple fast:simple fast:simple fast:simple fast:tool follow-up fast:tool follow-up fast:tool follow-up; recording `out/compare/router-20261112-hard/calls-audio/price_moonee_ponds-router-2.wav`

Scenarios:

- `mobile_coburg`: Australian mobile read-back; suburb Coburg
- `price_moonee_ponds`: call-out price question, a street address, suburb Moonee Ponds
- `drain_craigieburn`: suburb Craigieburn; blocked drain
- `interrupt_preston`: caller talks over the agent mid-sentence
- `burst_pipe`: urgent job: burst pipe, address, emergency handling
