# Receptionist mode comparison, 2026-11-08 00:55

Same scripted AI-caller calls to each mode (business: made-up ridgeline-plumbing). Modes: cascade, phonic. Reply gap = seconds from the caller going quiet to the agent's first audio, median over the normal turns (max in brackets); it includes network and noise cancellation, same for both modes. Cost = call minutes x cascade US$0.025/min, phonic US$0.070/min (AI parts only).

| Scenario | Mode | Details right | Failed | Reply gap s | Stopped talking after cut-in | Minutes | Cost US$ |
|---|---|---|---|---|---|---|---|
| mobile_coburg | cascade | 5/5 | none | 1.6 (3.4) | - | 1.2 | 0.031 |
| mobile_coburg | phonic | 4/5 | number read back | 1.2 (2.1) | - | 1.1 | 0.079 |
| price_moonee_ponds | cascade | 7/7 | none | 1.8 (3.2) | - | 1.4 | 0.035 |
| price_moonee_ponds | phonic | 7/7 | none | 1.3 (2.0) | - | 1.5 | 0.107 |
| drain_craigieburn | cascade | 4/5 | number read back | 1.4 (3.5) | - | 0.9 | 0.022 |
| drain_craigieburn | phonic | 5/5 | none | 1.4 (1.8) | - | 1.1 | 0.080 |
| interrupt_preston | cascade | 6/6 | none | 1.6 (3.0) | 0.6 s | 1.2 | 0.030 |
| interrupt_preston | phonic | 6/6 | none | 1.1 (1.8) | 1.0 s | 1.3 | 0.094 |
| burst_pipe | cascade | 8/8 | none | 1.8 (3.8) | - | 0.9 | 0.024 |
| burst_pipe | phonic | 7/8 | put through | 0.9 (1.7) | - | 2.0 | 0.141 |

## Totals

| Mode | Calls | Details right | Median reply gap s | Minutes | Cost US$ | Cost per minute US$ |
|---|---|---|---|---|---|---|
| cascade | 5 | 30/31 (96%) | 1.7 | 5.7 | 0.14 | 0.025 |
| phonic | 5 | 29/31 (93%) | 1.2 | 7.2 | 0.50 | 0.070 |

## Per call

- **mobile_coburg / cascade**: outcome job_taken, ended by caller; job {"name": "Tom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "after three this afternoon", "address": "", "notes": "", "saved_at": "2026-11-07T13:42:41.648207+00:00"}; gaps [1.55, 1.57, 1.67, 3.37]; recording `out/compare/full-20261108/calls-audio/mobile_coburg-cascade.wav`
- **price_moonee_ponds / cascade**: outcome job_taken, ended by caller; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "hot water system acting up", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "43 Mount Alexander Road", "notes": "", "saved_at": "2026-11-07T13:44:09.761460+00:00"}; gaps [1.72, 1.79, 1.6, 3.19]; recording `out/compare/full-20261108/calls-audio/price_moonee_ponds-cascade.wav`
- **drain_craigieburn / cascade**: outcome job_taken, ended by receptionist; job {"name": "Declan", "suburb": "Craigieburn", "problem": "shower drain blocked", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "this arvo", "address": "", "notes": "", "saved_at": "2026-11-07T13:45:12.548425+00:00"}; gaps [1.42, 1.45, 3.48]; recording `out/compare/full-20261108/calls-audio/drain_craigieburn-cascade.wav`
- **interrupt_preston / cascade**: outcome job_taken, ended by caller; job {"name": "Shannon", "suburb": "Preston", "problem": "hot water system not working", "urgency": "routine", "callback_number": "0491 570 113", "callback_time": "around lunchtime", "address": "", "notes": "Gas Rinnai hot water system stopped working", "saved_at": "2026-11-07T13:46:29.659363+00:00"}; gaps [1.61, 1.36, 1.62, 1.49, 2.98]; recording `out/compare/full-20261108/calls-audio/interrupt_preston-cascade.wav`
- **burst_pipe / cascade**: outcome emergency_transfer_requested, ended by caller; job {"name": "Jordan", "suburb": "Reservoir", "problem": "burst pipe under kitchen sink", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "now", "address": "88 Edwards Street, Reservoir", "notes": "", "saved_at": "2026-11-07T13:47:30.619436+00:00"}; gaps [1.65, 1.76, 3.75]; recording `out/compare/full-20261108/calls-audio/burst_pipe-cascade.wav`
- **mobile_coburg / phonic**: outcome job_taken, ended by receptionist; job {"name": "Tom", "suburb": "Coburg", "problem": "dripping kitchen tap", "urgency": "routine", "callback_number": "0491 570 111", "callback_time": "after 3 this afternoon", "address": "", "notes": "", "saved_at": "2026-11-07T13:48:48.459638+00:00"}; gaps [1.26, 1.19, 1.24, 1.06, 1.68, 2.11, 0.94]; recording `out/compare/full-20261108/calls-audio/mobile_coburg-phonic.wav`
- **price_moonee_ponds / phonic**: outcome job_taken, ended by caller; job {"name": "Priya", "suburb": "Moonee Ponds", "problem": "Hot water system acting up", "urgency": "routine", "callback_number": "0491 570 112", "callback_time": "tomorrow morning", "address": "43 Mount Alexander Road, Moonee Ponds", "notes": "", "saved_at": "2026-11-07T13:50:12.085993+00:00"}; gaps [1.41, 1.51, 1.29, 1.06, 2.03, 1.12, 0.97]; recording `out/compare/full-20261108/calls-audio/price_moonee_ponds-phonic.wav`
- **drain_craigieburn / phonic**: outcome job_taken, ended by receptionist; job {"name": "Declan", "suburb": "Craigieburn", "problem": "blocked shower drain", "urgency": "routine", "callback_number": "0491 570 114", "callback_time": "anytime this afternoon", "address": "", "notes": "", "saved_at": "2026-11-07T13:51:33.685004+00:00"}; gaps [1.74, 1.38, 1.19, 1.81, 0.88]; recording `out/compare/full-20261108/calls-audio/drain_craigieburn-phonic.wav`
- **interrupt_preston / phonic**: outcome job_taken, ended by receptionist; job {"name": "Shannon", "suburb": "Preston", "problem": "Rinnai gas hot water system not working", "urgency": "urgent", "callback_number": "0491 570 113", "callback_time": "around lunchtime", "address": "", "notes": "Gas Rinnai unit, not electric. Stopped working this morning.", "saved_at": "2026-11-07T13:52:54.067456+00:00"}; gaps [1.16, 1.04, 1.01, 0.93, 1.8, 1.26, 0.86]; recording `out/compare/full-20261108/calls-audio/interrupt_preston-phonic.wav`
- **burst_pipe / phonic**: outcome job_taken, ended by caller; job {"name": "Jordan", "suburb": "Reservoir", "problem": "Burst pipe under kitchen sink, flooding", "urgency": "emergency", "callback_number": "0491 570 115", "callback_time": "within 15 minutes", "address": "88 Edward Street, Reservoir", "notes": "Caller has turned off water at the meter", "saved_at": "2026-11-07T13:54:39.052851+00:00"}; gaps [0.83, 1.03, 0.8, 0.85, 0.95, 1.69]; recording `out/compare/full-20261108/calls-audio/burst_pipe-phonic.wav`

Scenarios:

- `mobile_coburg`: Australian mobile read-back; suburb Coburg
- `price_moonee_ponds`: call-out price question, a street address, suburb Moonee Ponds
- `drain_craigieburn`: suburb Craigieburn; blocked drain
- `interrupt_preston`: caller talks over the agent mid-sentence
- `burst_pipe`: urgent job: burst pipe, address, emergency handling
