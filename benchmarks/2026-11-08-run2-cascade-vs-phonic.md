# Receptionist mode comparison, 2026-11-08 01:21

Same scripted AI-caller calls to each mode (business: made-up ridgeline-plumbing). Modes: cascade, phonic. Reply gap = seconds from the caller going quiet to the agent's first audio, median over the normal turns (max in brackets); it includes network and noise cancellation, same for both modes. Cost = call minutes x cascade US$0.025/min, phonic US$0.070/min (AI parts only).

| Scenario | Mode | Details right | Failed | Reply gap s | Stopped talking after cut-in | Minutes | Cost US$ |
|---|---|---|---|---|---|---|---|
| mobile_coburg | cascade | 5/5 | none | 1.7 (3.4) | - | 1.2 | 0.031 |
| mobile_coburg | phonic | 4/5 | name | 1.1 (4.7) | - | 1.5 | 0.103 |
| price_moonee_ponds | cascade | 5/7 | number read back, address | 2.9 (3.6) | - | 1.2 | 0.029 |
| price_moonee_ponds | phonic | 1/7 | job saved, name, suburb, number saved, number read back, address | 1.3 (1.5) | - | 1.8 | 0.127 |
| drain_craigieburn | cascade | 3/5 | suburb, number read back | 2.9 (3.6) | - | 1.0 | 0.025 |
| drain_craigieburn | phonic | 5/5 | none | 1.1 (1.7) | - | 1.4 | 0.094 |
| interrupt_preston | cascade | 6/6 | none | 1.8 (3.5) | 0.4 s | 1.4 | 0.034 |
| interrupt_preston | phonic | 1/6 | job saved, name, suburb, number saved, detail caught | 1.3 (1.3) | 0.9 s | 1.7 | 0.120 |
| burst_pipe | cascade | 8/8 | none | 1.6 (3.9) | - | 1.3 | 0.033 |
| burst_pipe | phonic | 1/8 | job saved, name, suburb, number saved, address, urgency, put through | 1.2 (1.6) | - | 1.9 | 0.133 |

## Totals

| Mode | Calls | Details right | Median reply gap s | Minutes | Cost US$ | Cost per minute US$ |
|---|---|---|---|---|---|---|
| cascade | 5 | 27/31 (87%) | 1.7 | 6.1 | 0.15 | 0.025 |
| phonic | 5 | 12/31 (38%) | 1.2 | 8.2 | 0.58 | 0.070 |

## Per call

- **mobile_coburg / cascade**: outcome job_taken, ended by caller; job {"name": "Tom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "after three this afternoon", "address": "", "notes": "", "saved_at": "2026-11-07T14:07:32.735164+00:00"}; gaps [1.54, 1.68, 1.72, 3.37]; recording `out/compare/run2-20261108/calls-audio/mobile_coburg-cascade.wav`
- **price_moonee_ponds / cascade**: outcome job_taken, ended by receptionist; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system playing up", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "", "notes": "", "saved_at": "2026-11-07T14:08:50.988382+00:00"}; gaps [2.93, 1.52, 3.62]; recording `out/compare/run2-20261108/calls-audio/price_moonee_ponds-cascade.wav`
- **drain_craigieburn / cascade**: outcome job_taken, ended by receptionist; job {"name": "Declan", "suburb": "Cragyburn", "problem": "blocked shower drain", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "anytime this arvo", "address": "", "notes": "", "saved_at": "2026-11-07T14:09:54.834065+00:00"}; gaps [2.89, 1.71, 3.57]; recording `out/compare/run2-20261108/calls-audio/drain_craigieburn-cascade.wav`
- **interrupt_preston / cascade**: outcome job_taken, ended by receptionist; job {"name": "Shannon", "suburb": "Preston", "problem": "hot water system not working", "urgency": "routine", "callback_number": "0491 570 113", "callback_time": "around lunchtime", "address": "", "notes": "gas Rinnai hot water system not working", "saved_at": "2026-11-07T14:11:20.933941+00:00"}; gaps [2.9, 1.42, 1.75, 1.7, 1.47, 3.48]; recording `out/compare/run2-20261108/calls-audio/interrupt_preston-cascade.wav`
- **burst_pipe / cascade**: outcome emergency_transfer_requested, ended by receptionist; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "now", "address": "88 Edwards Street, Reservoir", "notes": "", "saved_at": "2026-11-07T14:12:43.864912+00:00"}; gaps [1.65, 1.56, 2.92, 1.58, 3.94]; recording `out/compare/run2-20261108/calls-audio/burst_pipe-cascade.wav`
- **mobile_coburg / phonic**: outcome job_taken, ended by receptionist; job {"name": "Thom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "after 3 today", "address": "", "notes": "Caller said after 3 this afternoon, but it's currently Sunday early morning. Dave should call Monday after 3 or first thing Monday to arrange.", "saved_at": "2026-11-07T14:14:15.533588+00:00"}; gaps [1.01, 0.88, 1.08, 0.68, 1.17, 4.7, 1.03, 1.13]; recording `out/compare/run2-20261108/calls-audio/mobile_coburg-phonic.wav`
- **price_moonee_ponds / phonic**: outcome no_job_taken, ended by caller; job none; gaps [1.46, 1.16, 1.21, 1.52, 1.11, 1.38, 1.43, 1.03, 1.33, 0.96]; recording `out/compare/run2-20261108/calls-audio/price_moonee_ponds-phonic.wav`
- **drain_craigieburn / phonic**: outcome job_taken, ended by caller; job {"name": "Declan", "suburb": "Craigieburn", "problem": "Blocked shower drain, water won't go down", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "first thing Monday morning", "address": "", "notes": "", "saved_at": "2026-11-07T14:17:37.948552+00:00"}; gaps [1.09, 0.99, 1.68, 1.04, 1.18, 1.04]; recording `out/compare/run2-20261108/calls-audio/drain_craigieburn-phonic.wav`
- **interrupt_preston / phonic**: outcome no_job_taken, ended by caller; job none; gaps [1.32, 0.98, 1.27, 1.16]; recording `out/compare/run2-20261108/calls-audio/interrupt_preston-phonic.wav`
- **burst_pipe / phonic**: outcome no_job_taken, ended by caller; job none; gaps [1.11, 1.2, 1.24, 1.03, 1.56]; recording `out/compare/run2-20261108/calls-audio/burst_pipe-phonic.wav`

Scenarios:

- `mobile_coburg`: Australian mobile read-back; suburb Coburg
- `price_moonee_ponds`: call-out price question, a street address, suburb Moonee Ponds
- `drain_craigieburn`: suburb Craigieburn; blocked drain
- `interrupt_preston`: caller talks over the agent mid-sentence
- `burst_pipe`: urgent job: burst pipe, address, emergency handling

Note (run 2): in the three Phonic calls marked "job saved" failed, Phonic wrote its tool calls out as spoken text (the transcript shows "(save_job) (Jordan) (Reservoir) ...") instead of running them, so nothing was saved. Run 1 (2026-11-08-cascade-vs-phonic.md) had no such failures; its recordings were lost when the temporary worktree was removed. Run 2 recordings: out/compare/run2-20261108/calls-audio/ (gitignored).
