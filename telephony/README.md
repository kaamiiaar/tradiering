# Telephony: a phone number into the voice agent

## What is here

| File | What |
|---|---|
| `livekit_sip.py` | `status`, `inbound`, `outbound`, `delete` against your LiveKit project. Idempotent (looks trunks up by name), never prints the SIP password. `.venv/bin/python telephony/livekit_sip.py -h`. |

## How a call flows

carrier number -> `sip:+613...@<your project>.sip.livekit.cloud` -> LiveKit **inbound trunk** (matches the number, optional digest login, 10 s ring timeout, 30 min cap) -> **dispatch rule** "individual": a new room `call-<caller>_<random>` per call -> the unnamed `agent.py` worker joins (LiveKit's automatic dispatch sends every new room to an unnamed worker; named test workers such as `dev-*` never get phone calls) -> `agent.py` reads `sip.trunkPhoneNumber` (the number dialled) and matches its last 9 digits to `businesses/<slug>.json` `phone_number`, and `sip.phoneNumber` is the caller.

The trunk accepts the number written `+61399999999`, `61399999999` or `0399999999`, because carriers differ.

A call to a number no business owns gets the neutral "unmatched" receptionist: no business name, prices or promises, it only takes a message, and an alert is written to `calls/outbox/`.

## Connecting a number

1. **Get an Australian number** from a SIP carrier that can route a number to a SIP URI (most AU wholesale VoIP carriers can).
2. **Find your LiveKit SIP host** in LiveKit Cloud (Settings, Project, "SIP URI"). It is `<project id>.sip.livekit.cloud`, not the subdomain of `LIVEKIT_URL`. Put it in `.env` as `LIVEKIT_SIP_HOST`.
3. **Create the inbound trunk and dispatch rule:**
   ```bash
   .venv/bin/python telephony/livekit_sip.py inbound --number +61399999999 --dry-run
   .venv/bin/python telephony/livekit_sip.py inbound --number +61399999999            # add --user/--password if your carrier can send digest auth
   ```
4. **Route the number at the carrier** to `sip:+61399999999@<LIVEKIT_SIP_HOST>`. A backup route (forward to the owner's mobile after about 15 s) covers the case where no worker answers.
5. **Give the number to a business:** set `"phone_number": "+61399999999"` in its `businesses/<slug>.json`. The folder is read on every call, so no restart.
6. **Ring it** with `agent.py start` (or `dev`) running. The log shows `call for <slug> (room call-..., caller +614..., caller id shown, ...)`.

## Warm transfer (off by default)

Code: `transfer.py` (all the logic and its notes) and `agent.py` `transfer_to_owner`; tests: `tests/test_transfer.py`. With `TRANSFER_MODE` unset or `off`, the tool takes the details and the owner calls back.

**What happens with `TRANSFER_MODE=warm`.** No SIP REFER (many AU carriers don't support it): two ordinary calls, bridged in LiveKit.
1. Jessa says "Putting you through to {owner} now, one moment." (skipped if she just said "putting you through"), stops listening to the caller, and quiet hold music plays to the caller only.
2. A private consult room `<call room>-owner` gets a small speech session (the call's own STT, voice and VAD, no model), and LiveKit dials the business file's `owner_mobile` into it through the outbound trunk (`create_sip_participant`, `wait_until_answered`, ring timeout `TRANSFER_RING_S`, default 20 s). Caller ID on that leg is the business's own `phone_number` (else `LIVEKIT_SIP_NUMBER`).
3. Owner picks up: the music stops, Jessa whispers one line ("Hi Dave, it's Jessa with a call. Tom in Preston: burst pipe, kitchen flooding. Say yes or press 1 to take it, or say no and I'll take a message.").
4. "Yes" (or yeah, yep, righto, no worries, put them through) or key 1, within `TRANSFER_CONFIRM_S` (10 s): the owner's leg is moved into the caller's room (`move_participant`), Jessa goes silent and only hangs the call up when either side leaves (`ended_reason` "transferred").
5. Anything else (busy 486/600, no answer 408/480/487 or the 20 s timeout, declined 603 or "no"/key 2, voicemail, no reply, hung up, forwarded back to us, any error): the owner's leg is hung up, the music stops, and Jessa says one closing line, "{owner} can't pick up right now, I've sent him your details marked urgent, he'll call you straight back.", then ends the call (`ended_reason` "transfer_failed"). The job is made urgent (a routine one becomes urgent) and goes out by the usual after-call text, which now reads "URGENT, you missed the transfer: ...". Name and address are already taken before the transfer (form_prompt.py EMERGENCY rule). One attempt per call.

**Voicemail.** LiveKit 1.8.13 has no voicemail detection for an outbound leg (its own WarmTransferTask asks an LLM to spot the greeting). An Australian mobile's voicemail answers the call, so it looks answered. Ours never bridges without a human yes or key 1: voicemail greeting words ("leave a message", "after the tone", "MessageBank", "not available") end it as `voicemail`, silence ends it as `not_confirmed`. A spoken yes only counts after the whisper has played, so "Yeah, Dave here" on picking up isn't a yes.

**Safe list.** The only number ever rung is the business file's `owner_mobile`, and only if it is a real Australian mobile or landline (placeholders like +61400000000 are refused). The tool has no number argument, so nothing said on the call can change where it rings.

**Forwarding loop (the risk).** Tradies conditionally forward unanswered mobile calls to their Jessa number. So our leg to the owner's mobile can ring out there and be forwarded straight back into our inbound trunk, where Jessa would answer herself and the caller would be "put through" to Jessa. Handled three ways:
- **Inbound:** with `TRANSFER_MODE=warm`, a phone call whose caller ID is one of our own numbers (any business file's `phone_number`, `LIVEKIT_SIP_NUMBER`, or `TRANSFER_OWN_NUMBERS`, a comma list) is never answered by Jessa: the entrypoint deletes the room at once, writes no call record, and leaves a marker in `calls/transfer-loops/` (`TRANSFER_LOOP_DIR`). Forwarding on Australian mobile networks normally keeps the original caller ID (our DID), so this is the marker. A custom SIP header on our leg would not survive the mobile network's forward, so we don't rely on one. Check on the first real test that the forwarded call shows our DID as the caller (if your carrier shows the owner's mobile instead, add the owner mobiles to the check).
- **Outbound:** an "answer" faster than `TRANSFER_MIN_ANSWER_S` (1.0 s) or a loop marker for our caller ID since we dialled is treated as no answer (`forwarded_to_jessa`).
- **Last guard:** nothing is bridged without a human yes or key 1, and Jessa never says yes to a whisper.

**Hold music.** `lines/hold_music.wav`, our own: generated from code by `scripts/make_hold_music.py` (no samples, recordings or downloads), so the project owns it and no APRA AMCOS on-hold licence is needed. LiveKit's built-in `hold_music.ogg` was not used: its package NOTICE gives a source and licence for the keyboard clips only, none for the hold clip. The track: calm instrumental, no vocals, a soft electric-piano arpeggio over a pad (F, Dm, Bb, C at 72 bpm), band-limited to 280 to 3,300 Hz for the phone, a seamless 13.3 s loop, normalised to -20 LUFS (BS.1770, gated), peak -6.4 dBFS, 16 kHz mono (LiveKit resamples it to the call). It fades in over 0.8 s and out over 0.4 s, plays only in the caller's room, and stops when the owner picks up, before the whisper, so during the whisper (about 5 to 10 s) the caller hears quiet. No spoken messages. `TRANSFER_HOLD_MUSIC=off` turns it off; `TRANSFER_HOLD_VOLUME` (0 to 1, default 1) only turns it down.

**Call record.** `transfer`: `reason`, `owner_mobile`, `at`, plus `mode` "warm", `attempted`, `dialled_at`, `answered`, `answer_s` (seconds to pick up), `result` (answered | busy | no_answer | declined | voicemail | not_confirmed | hung_up | bad_number | forwarded_to_jessa | error | no_destination | no_trunk | no_caller_id | unsupported_mode), `detail` (the error), `urgent`, and when put through `answered_at`, `ended_at`, `duration_s` (how long owner and caller talked). `outcome` stays "emergency_transfer_requested", as before. While they are bridged Jessa isn't listening, so that part isn't recorded or transcribed.

### Switching it on

1. Create the outbound trunk with your carrier's SIP domain, username and password (the password from `SIP_PASSWORD` keeps it out of shell history):
   ```bash
   SIP_PASSWORD=... .venv/bin/python telephony/livekit_sip.py outbound --address sip.example-carrier.com.au --user USER --number +61399999999
   ```
2. On a named test worker first: `TRANSFER_MODE=warm`, `LIVEKIT_SIP_OUTBOUND_TRUNK=ST_...`. Optional: `TRANSFER_RING_S` (20), `TRANSFER_CONFIRM_S` (10), `TRANSFER_MIN_ANSWER_S` (1.0), `TRANSFER_HOLD_MUSIC` (on).
3. Three test calls from a second phone, saying it's an emergency ("burst pipe, water everywhere"), with your own mobile as the owner: answer and say yes; answer and say no; let it ring out. Check the call records' `transfer` block each time.

## Undoing it

`.venv/bin/python telephony/livekit_sip.py status`, then `delete --trunk ST_... --rule SDR_...`, and point the number elsewhere at the carrier.
