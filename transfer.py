"""Warm transfer: Jessa puts the caller through to the owner's own mobile. OFF unless TRANSFER_MODE=warm.

Built 2026-11-26 ("let's build the call forwarding too just in case for later ... we won't use it in our MVP").
With TRANSFER_MODE unset or "off", transfer_to_owner behaves exactly as before (take the details, the owner calls back).

How it works (LiveKit's warm-transfer pattern, livekit.agents.beta.workflows.WarmTransferTask in 1.8.13, minus the LLM):
  1. The caller hears "Putting you through to {owner} now, one moment." then quiet hold music (our own loop,
     lines/hold_music.wav, see Hold) until the owner answers or the leg fails. Jessa stops listening to them.
  2. We join a private consult room (<caller room>-owner) with a small speech session (the call's own speech-to-text,
     voice and VAD; no model), and LiveKit dials the owner's mobile into it through the outbound SIP trunk
     (create_sip_participant, wait_until_answered, ringing timeout TRANSFER_RING_S, default 20 s). Caller ID is the
     business's own number. No SIP REFER: the carrier only ever sees two ordinary calls.
  3. When the owner answers, Jessa whispers one line (who, what for) and asks them to say yes or press 1.
  4. Yes or 1: the owner's leg is moved into the caller's room (move_participant), Jessa goes quiet and stays only to
     hang up the call when either side leaves. Anything else (busy, no answer, declined, voicemail, no reply within
     TRANSFER_CONFIRM_S, forwarded back to us, an error): the owner's leg is hung up, Jessa says one closing line
     ("{owner} can't pick up right now, I've sent your details through marked urgent, and {owner} will call you straight back.") and ends
     the call; the job is marked urgent and goes to the owner by the usual after-call text.

Voicemail: LiveKit has no voicemail detection for an outbound SIP leg (its WarmTransferTask asks an LLM to spot the
greeting). Ours needs a human yes: an Australian mobile's voicemail answers the call (it looks "answered"), but it never
says yes or presses 1, so it ends as voicemail (greeting words heard) or not_confirmed (silence), and the caller is
never put through to a voicemail box. Spoken yes is only counted after the whisper has finished, so the owner's own
"Yeah, Dave here" on picking up isn't taken as a yes.

Safe list: the only number ever dialled is the business file's owner_mobile (an Australian mobile or landline); the
tool has no number argument, so nothing said on the call can change where it rings.
"""
import asyncio, datetime, logging, os, re, time
from dataclasses import dataclass

import memory

log = logging.getLogger("receptionist")

OWNER_IDENTITY = "owner-transfer"       # the owner's SIP leg, in the consult room and then in the caller's room
CONSULT_SUFFIX = "-owner"


def mode() -> str:
    return os.environ.get("TRANSFER_MODE", "off").strip().lower()


def enabled() -> bool:
    return mode() == "warm"


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def ring_s() -> float:
    return _f("TRANSFER_RING_S", 20)


def confirm_s() -> float:
    return _f("TRANSFER_CONFIRM_S", 10)


def hold_music() -> bool:
    return os.environ.get("TRANSFER_HOLD_MUSIC", "on").strip().lower() not in ("off", "0", "false", "no")


def hold_volume() -> float:
    # the file is already mastered for the phone (-20 LUFS); TRANSFER_HOLD_VOLUME only turns it down further
    return max(0.0, min(1.0, _f("TRANSFER_HOLD_VOLUME", 1.0)))


_LINES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lines")
RING_FILE = os.path.join(_LINES, "ringback_au.wav")     # scripts/make_ringback.py: the Australian ring tone
MUSIC_FILE = os.path.join(_LINES, "hold_music.wav")     # music, for a longer hold if we ever have one


def hold_sound() -> str:
    """TRANSFER_HOLD_SOUND: ring (default, 2026-11-26: a normal Australian phone ring for a short transfer) or music."""
    return "music" if os.environ.get("TRANSFER_HOLD_SOUND", "ring").strip().lower() == "music" else "ring"


def hold_file() -> str:
    return MUSIC_FILE if hold_sound() == "music" else RING_FILE


HOLD_FILE = RING_FILE      # kept for callers that read it; hold_file() picks per call
HOLD_FADE_IN_S, HOLD_FADE_OUT_S = 0.8, 0.4


def trunk_id() -> str:
    return os.environ.get("LIVEKIT_SIP_OUTBOUND_TRUNK", "").strip()


AU_NUMBER = re.compile(r"\+61(4\d{8}|[2378]\d{8})")


def destination(business: dict) -> str:
    """The one number a transfer may ring: the business file's owner_mobile in E.164, or '' if it isn't a real
    Australian mobile or landline (placeholders such as +61400000000 included)."""
    e = memory.e164(str(business.get("owner_mobile") or ""))
    if not AU_NUMBER.fullmatch(e) or not e[5:].strip("0"):
        return ""
    return e


def from_number(business: dict) -> str:
    """Caller ID on the owner's leg: the business's own TradieRing number (the trunk's verified DID), else LIVEKIT_SIP_NUMBER."""
    return memory.e164(str(business.get("phone_number") or "")) or memory.e164(os.environ.get("LIVEKIT_SIP_NUMBER", ""))


def failure_reason(exc: BaseException) -> str:
    """busy | no_answer | declined | bad_number | sip_<code> | error, from a failed create_sip_participant."""
    if isinstance(exc, asyncio.TimeoutError):
        return "no_answer"
    code = getattr(exc, "sip_status_code", None)
    if code is None:
        try:
            code = int((getattr(exc, "metadata", None) or {}).get("sip_status_code"))
        except (TypeError, ValueError):
            code = None
    if code in (486, 600):
        return "busy"
    if code == 603:
        return "declined"
    if code in (408, 480, 487):
        return "no_answer"
    if code in (404, 410, 484, 485):
        return "bad_number"
    if code:
        return f"sip_{code}"
    text = f"{getattr(exc, 'code', '')} {exc}".lower()
    if "deadline" in text or "timeout" in text or "timed out" in text:
        return "no_answer"
    return "error"


VOICEMAIL = re.compile(r"leave (a|your) (message|name|number)|after the (tone|beep)|voice ?mail|message ?bank|mailbox|"
                       r"not available|unavailable|can'?t take your call|cannot take your call|can'?t come to the phone|"
                       r"the (person|number|customer) you (are|have) (calling|called|dialled|dialed)|switched off|"
                       r"out of range|record your message|isn'?t available", re.I)
NO = re.compile(r"\b(nah|no|nope|not now|can'?t|cannot|busy|take a message|call (them|him|her) back|later)\b", re.I)
YES = re.compile(r"\b(yes|yeah|yep|yup|yea|sure|ok|okay|go ahead|put (them|him|her|it|'?em) through|put through|"
                 r"connect|righto|sweet|go on|no worries|no problem)\b", re.I)


def classify(text: str) -> str:
    """What the owner's side said: voicemail | no | yes | '' (nothing decisive). Voicemail first ("Leave a message"),
    then the Australian "yeah nah", then no, then yes ("no worries" is a yes)."""
    t = (text or "").strip()
    if not t:
        return ""
    if VOICEMAIL.search(t):
        return "voicemail"
    if re.search(r"\byeah,? nah\b", t, re.I):
        return "no"
    if NO.search(re.sub(r"\bno (worries|problem|dramas)\b", "", t, flags=re.I)):
        return "no"
    if YES.search(t):
        return "yes"
    return ""


def whisper(business: dict, job: dict | None, caller_id: str, reason: str) -> str:
    """The one line the owner hears before the caller is put through."""
    me = business.get("receptionist_name") or "Jessa"
    job = job or {}
    name, suburb = (job.get("name") or "").strip(), (job.get("suburb") or "").strip()
    who = name or (f"a caller on {caller_id}" if caller_id else "a caller")
    where = f" in {suburb}" if suburb else ""
    about = (reason or job.get("problem") or "they asked for you").strip().rstrip(".")
    return (f"Hi {business['owner']}, it's {me} with a call. {who[0].upper() + who[1:]}{where}: {about}. "
            "Say yes or press 1 to take it, or say no and I'll take a message.")


@dataclass
class Result:
    answered: bool
    reason: str               # answered | busy | no_answer | declined | voicemail | not_confirmed | hung_up | bad_number | error | ...
    detail: str = ""
    answer_s: float | None = None    # seconds from dialling to the owner picking up (None: never picked up)


class Consult:
    """The owner's side before the merge: a private room, one spoken line, and listening for yes, no, 1 or voicemail.
    The interface attempt() needs (tests use a fake): open(room), whisper_and_wait(text, timeout) -> verdict, close()."""

    def __init__(self, *, stt, vad, tts, url: str = ""):
        self.stt, self.vad, self.tts, self.url = stt, vad, tts, url
        self.room = self.session = None
        self._q: asyncio.Queue = asyncio.Queue()
        self._spoken_from: float | None = None     # spoken yes only counts after the whisper has played

    async def open(self, room_name: str) -> None:
        from livekit import api, rtc
        from livekit.agents import Agent, AgentSession, StopResponse
        from livekit.agents.voice import room_io

        class Quiet(Agent):
            async def on_user_turn_completed(self, turn_ctx, new_message):
                raise StopResponse()          # this session never replies; it only says the whisper

        url = self.url or os.environ.get("LIVEKIT_URL", "")
        token = (api.AccessToken().with_identity("jessa-transfer").with_kind("agent")
                 .with_grants(api.VideoGrants(room_join=True, room=room_name, can_publish=True, can_subscribe=True))).to_jwt()
        self.room = rtc.Room()
        self.room.on("sip_dtmf_received", self._on_dtmf)
        self.room.on("participant_disconnected", self._on_gone)
        await self.room.connect(url, token)
        self.session = AgentSession(stt=self.stt, vad=self.vad, tts=self.tts,
                                    turn_handling={"turn_detection": "vad", "interruption": {"enabled": False},
                                                   "preemptive_generation": {"enabled": False}})
        self.session.on("user_input_transcribed", self._on_words)
        await self.session.start(agent=Quiet(instructions="Say only the line you are given."), room=self.room,
                                 room_options=room_io.RoomOptions(participant_identity=OWNER_IDENTITY, close_on_disconnect=False,
                                                                  text_input=False),
                                 record=False)

    def _on_words(self, ev) -> None:
        if not getattr(ev, "is_final", False):
            return
        v = classify(ev.transcript)
        if v == "voicemail" or (v and self._spoken_from is not None):
            self._q.put_nowait(v)
        log.info("transfer: owner side said %r -> %s", (ev.transcript or "")[:80], v or "-")

    def _on_dtmf(self, ev) -> None:
        d = getattr(ev, "digit", "")
        if d in ("1", "2"):
            self._q.put_nowait("yes" if d == "1" else "no")

    def _on_gone(self, p) -> None:
        if getattr(p, "identity", "") == OWNER_IDENTITY:
            self._q.put_nowait("hung_up")

    async def whisper_and_wait(self, text: str, timeout: float) -> str:
        return await wait_verdict(self._q, self.session.say(text, allow_interruptions=False).wait_for_playout(),
                                  timeout, self._mark_spoken)

    def _mark_spoken(self) -> None:
        self._spoken_from = time.monotonic()

    async def close(self) -> None:
        if self.session is not None:
            try:
                await asyncio.wait_for(self.session.aclose(), 3)
            except Exception:
                pass
        if self.room is not None:
            try:
                await self.room.disconnect()
            except Exception:
                pass


async def wait_verdict(q: asyncio.Queue, playout, timeout: float, on_played=None) -> str:
    """While the whisper plays, voicemail, a hang-up or a key press end it at once; then wait `timeout` for an answer.
    Returns yes | no | voicemail | hung_up | '' (nothing in time)."""
    play = asyncio.ensure_future(playout)
    get = asyncio.ensure_future(q.get())
    try:
        done, _ = await asyncio.wait({play, get}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        if get in done:
            return get.result()
        if on_played:
            on_played()
        try:
            return await asyncio.wait_for(asyncio.shield(get), timeout)
        except asyncio.TimeoutError:
            return ""
    finally:
        for f in (play, get):
            if not f.done():
                f.cancel()


VERDICT_REASON = {"no": "declined", "voicemail": "voicemail", "hung_up": "hung_up", "": "not_confirmed"}
FAILED = {"busy", "no_answer", "declined", "voicemail", "not_confirmed", "hung_up", "bad_number", "forwarded_to_jessa", "error"}


async def attempt(lk, consult, *, caller_room: str, dest: str, caller_id: str, trunk: str, line: str,
                  ring: float | None = None, confirm: float | None = None, on_answered=None) -> Result:
    """Ring the owner, whisper, and put them through on a yes. lk: a LiveKitAPI (job_ctx.api). Never raises except on
    cancel; whatever happens, the owner's leg is hung up unless it was put through."""
    from livekit import api
    ring = ring_s() if ring is None else ring
    confirm = confirm_s() if confirm is None else confirm
    room = caller_room + CONSULT_SUFFIX
    t0 = time.monotonic()
    merged, answer_s = False, None
    try:
        try:
            await consult.open(room)
        except Exception as e:
            log.error("transfer: consult room failed: %s", e)
            return Result(False, "error", f"consult: {e}"[:200])
        req = api.CreateSIPParticipantRequest(sip_trunk_id=trunk, sip_call_to=dest, sip_number=caller_id, room_name=room,
                                              participant_identity=OWNER_IDENTITY, participant_name="Owner",
                                              wait_until_answered=True)
        req.ringing_timeout.FromSeconds(int(ring))
        log.info("transfer: ringing the owner (ring %ds, caller id %s)", int(ring), caller_id)
        try:
            await asyncio.wait_for(lk.sip.create_sip_participant(req), ring + 10)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            why = failure_reason(e)
            log.warning("transfer: owner's leg failed (%s): %s", why, str(e)[:200])
            return Result(False, why, str(e)[:200])
        answer_s = round(time.monotonic() - t0, 1)
        log.info("transfer: owner picked up after %.1fs", answer_s)
        if on_answered:                       # the caller's hold music stops before the whisper
            try:
                await on_answered()
            except Exception as e:
                log.warning("transfer: on_answered: %s", e)
        if answer_s < min_answer_s() or loop_seen_since(caller_id, t0):
            # forwarding loop: the owner's mobile forwarded our leg back to a Jessa number (see is_loop_call)
            log.warning("transfer: leg 'answered' after %.1fs%s: treated as no answer (forwarded back to us)", answer_s,
                        " by our own number" if loop_seen_since(caller_id, t0) else "")
            return Result(False, "forwarded_to_jessa", "", answer_s)
        try:
            verdict = await consult.whisper_and_wait(line, confirm)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("transfer: whisper failed: %s", e)
            return Result(False, "error", f"whisper: {e}"[:200], answer_s)
        if verdict != "yes" and loop_seen_since(caller_id, t0):
            return Result(False, "forwarded_to_jessa", "", answer_s)
        if verdict != "yes":
            log.info("transfer: not put through (%s)", VERDICT_REASON.get(verdict, verdict))
            return Result(False, VERDICT_REASON.get(verdict, "not_confirmed"), "", answer_s)
        try:
            await lk.room.move_participant(api.MoveParticipantRequest(room=room, identity=OWNER_IDENTITY,
                                                                      destination_room=caller_room))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("transfer: putting the owner through failed: %s", e)
            return Result(False, "error", f"merge: {e}"[:200], answer_s)
        merged = True
        log.info("transfer: owner put through to the caller")
        return Result(True, "answered", "", answer_s)
    finally:
        # hangs up the owner's leg unless they were put through (also when the caller hung up mid-transfer: cancelled)
        await asyncio.shield(_cleanup(lk, consult, room))


async def _cleanup(lk, consult, room: str) -> None:
    from livekit import api
    try:
        await consult.close()
    except Exception:
        pass
    try:
        await lk.room.delete_room(api.DeleteRoomRequest(room=room))
    except Exception as e:
        log.debug("transfer: consult room delete: %s", e)


class Hold:
    """Hold music for the caller only (it plays in the caller's room; the owner is in the consult room) while the owner's
    phone rings: our own loop, lines/hold_music.wav (scripts/make_hold_music.py: original, generated, -20 LUFS, phone
    band), faded in and out. Best effort: no music is never a failure. stop() is safe to call twice."""

    def __init__(self):
        self.player = self.handle = None

    async def start(self, room, session) -> None:
        if not hold_music():
            return
        path = hold_file()
        if not os.path.exists(path):
            log.warning("transfer: no hold sound (%s missing)", path)
            return
        try:
            from livekit.agents.voice.background_audio import AudioConfig, BackgroundAudioPlayer
            self.player = BackgroundAudioPlayer()
            await self.player.start(room=room, agent_session=session)
            ring = hold_sound() == "ring"           # a ring starts and stops like a real one: no fades
            self.handle = self.player.play(AudioConfig(path, volume=hold_volume(), fade_in=0 if ring else HOLD_FADE_IN_S,
                                                       fade_out=0 if ring else HOLD_FADE_OUT_S), loop=True)
            log.info("transfer: hold %s on", hold_sound())
        except Exception as e:
            log.warning("transfer: no hold music (%s)", e)

    async def stop(self) -> None:
        if not (self.player or self.handle):
            return
        player, handle, self.player, self.handle = self.player, self.handle, None, None
        try:
            if handle:
                handle.stop()                       # starts the fade-out (none for the ring)
                if hold_sound() == "music":
                    await asyncio.sleep(HOLD_FADE_OUT_S)
            if player:
                await asyncio.wait_for(player.aclose(), 3)
            log.info("transfer: hold music off")
        except Exception:
            pass


# ---- forwarding loop ---------------------------------------------------------------------------------------------
# Tradies forward unanswered calls on their mobile to their Jessa number. So the owner's leg (caller ID = the business's
# own number) can ring out on the mobile and come straight back into our inbound trunk, and Jessa would answer herself.
# Inbound: a call whose caller ID is one of our own numbers is never answered by Jessa (is_loop_call; the entrypoint
# hangs it up and writes a marker). Outbound: an "answer" faster than TRANSFER_MIN_ANSWER_S, or with a marker for our
# caller ID since we dialled, is no answer. The confirm step is the last guard: nothing is put through without a yes or a 1.
# A custom SIP header on our leg would not survive the mobile network's forward, so the caller ID is the marker.

def min_answer_s() -> float:
    return _f("TRANSFER_MIN_ANSWER_S", 1.0)


def own_numbers() -> set[str]:
    """Our own numbers in E.164 besides the business files' phone_number: LIVEKIT_SIP_NUMBER and TRANSFER_OWN_NUMBERS (comma list)."""
    raw = [os.environ.get("LIVEKIT_SIP_NUMBER", "")] + os.environ.get("TRANSFER_OWN_NUMBERS", "").split(",")
    return {e for e in (memory.e164(n) for n in raw) if e}


def is_loop_call(caller_number: str) -> bool:
    """An inbound call from one of our own numbers: our transfer leg forwarded back to us. Never a real caller."""
    e = memory.e164(caller_number or "")
    if not e:
        return False
    if e in own_numbers():
        return True
    import businesses
    return businesses.by_number(e) is not None


def _loop_dir() -> str:
    import callrecord
    return os.environ.get("TRANSFER_LOOP_DIR") or os.path.join(callrecord.CALLS, "transfer-loops")


def mark_loop(caller_number: str) -> None:
    """Inbound side: note that a looped-back call from this number was refused (the outbound side reads it)."""
    e = memory.e164(caller_number or "")
    if not e:
        return
    try:
        os.makedirs(_loop_dir(), exist_ok=True)
        with open(os.path.join(_loop_dir(), e.lstrip("+")), "w") as f:
            f.write(str(time.time()))
    except OSError as err:
        log.warning("transfer: loop marker not written: %s", err)


def loop_seen_since(caller_id: str, t0_monotonic: float) -> bool:
    """Outbound side: has a looped-back call from our caller ID been refused since we dialled?"""
    e = memory.e164(caller_id or "")
    if not e:
        return False
    try:
        with open(os.path.join(_loop_dir(), e.lstrip("+"))) as f:
            at = float(f.read().strip() or 0)
    except (OSError, ValueError):
        return False
    return at >= time.time() - (time.monotonic() - t0_monotonic) - 1


def finalise(t: dict | None, ended: datetime.datetime) -> None:
    """At the end of the call: how long the owner and caller talked, for the call log."""
    if not t or not t.get("answered_at") or t.get("duration_s") is not None:
        return
    try:
        start = datetime.datetime.fromisoformat(t["answered_at"])
        t["ended_at"] = ended.isoformat()
        t["duration_s"] = round((ended - start).total_seconds(), 1)
    except (TypeError, ValueError):
        pass
