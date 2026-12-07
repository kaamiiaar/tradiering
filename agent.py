"""The live receptionist: a LiveKit agent that answers calls (browser now, phone via SIP later).

  .venv/bin/python agent.py dev     # connects to the LiveKit project in .env
Talk to it at https://agents-playground.livekit.io (same project).

MODE=cascade (default): LiveKit's own reference setup (examples/hotel_receptionist, expressive_agent, 2026):
  speech-to-text (Deepgram) -> fast text LLM -> TTS, with LiveKit's turn detector, adaptive interruption,
  preemptive generation and phone noise cancellation. STT/LLM and non-ElevenLabs voices run through
  LiveKit Inference (one LiveKit key, billed by LiveKit) by default; providers.py moves them to direct calls on our own
  keys by env (LLM_PROVIDER=openrouter: DeepSeek V4.1 Flash, Gemini fallback; STT_PROVIDER=deepgram|elevenlabs).
  Default voice: ElevenLabs "Vivian" (our key).
  TTS=cartesia|inworld|fish|rime swaps the voice for a listening test; EXPRESSIVE=1 turns on expressive mode.
MODE=openai: OpenAI gpt-realtime hears and thinks in text, ElevenLabs "Vivian" speaks.
MODE=realtime: Gemini Live hears and speaks in one model.
MODE=phonic: Phonic-1 (speech-to-speech) hears and speaks; same prompt and tools; a test mode, see phonic_mode.py.
LLM_ROUTER=on (cascade only): two-model routing, fast LLM_MODEL for simple turns, LLM_MODEL_SMART for hard ones; router.py.
"""
import asyncio, datetime, hashlib, json, logging, os, re, time
from dataclasses import dataclass, field
from typing import Literal
from livekit import agents, rtc
from livekit.agents import Agent, AgentSession, APIConnectOptions, RunContext, function_tool, inference, llm, metrics
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.agents.voice.events import CloseReason
from livekit.agents.voice import room_io
from livekit.plugins import google, elevenlabs, silero, openai, noise_cancellation
from livekit.agents.types import NOT_GIVEN
import businesses, callaudio, callguard, callrecord, example_bank, memory, phonic_mode, providers, router, speech, transfer
from prompt import build_prompt, _extras
import form_prompt
import eot_gate

log = logging.getLogger("receptionist")

import envfile; envfile.load()
os.environ.setdefault("GOOGLE_API_KEY", os.environ.get("GEMINI_API_KEY", ""))
os.environ.setdefault("ELEVEN_API_KEY", os.environ.get("ELEVENLABS_API_KEY", ""))

# JESSA_BRAIN=legacy (default: the live version of 2026-11-24) | new (direct models with fallback, the example bank, the
# tradie's own rules): fills in defaults for the settings below, each of which still overrides it (providers.py).
BRAIN, BRAIN_FILLED = providers.brain(), providers.apply_brain()
MODE = os.environ.get("MODE", "cascade")
STT_MODEL = os.environ.get("STT_MODEL", "deepgram/nova-3")   # LiveKit Inference speech-to-text (STT_PROVIDER=livekit, the default)
# The text model: LLM_PROVIDER / LLM_MODEL / LLM_FALLBACK (providers.py). Default openai/gpt-4.1-mini on LiveKit Inference
# (fast, non-reasoning); LLM_PROVIDER=openrouter makes DeepSeek V4.1 Flash the main model, with Gemini as the fallback.
LLM_PROVIDER, LLM_MODEL = providers.llm_primary()
LLM_LABEL = providers.llm_label()
JOB_AFTER = providers.job_save() == "after"   # no save_job tool; the job is read from the transcript after the call (jobextract.py)
# Two-model routing (router.py), off by default: when on, hard turns (price, bookings, upset or confused callers,
# emergencies, long turns) go to LLM_MODEL_SMART and the rest stay on LLM_MODEL.
LLM_ROUTER = os.environ.get("LLM_ROUTER", "off").strip().lower() in ("on", "1", "true", "yes")
# Default openai/gpt-4.1 when the main model is LiveKit's; with a direct main model, none unless set (router off).
LLM_MODEL_SMART = providers.smart_spec()
PIPELINE = MODE not in ("phonic", "openai", "realtime")   # the cascade (STT -> LLM -> TTS); only it has an llm_node
TTS_CHOICE = os.environ.get("TTS", "eleven")
VOICE_ID = os.environ.get("RECEPTIONIST_VOICE", "luVEyhT3CocLZaLBps8v")  # ElevenLabs "Vivian" (Australian; picked 2026-10-26)
ELEVEN_MODEL = os.environ.get("ELEVEN_MODEL", "eleven_flash_v2_5")
# Eleven v3/v4 (ELEVEN_MODEL=eleven_v4_turbo on the phone line, 2026-11-24) go over text-to-dialogue (the plugin does it).
# At call start a short test render picks the model for the whole call; if it fails, the call uses ELEVEN_FALLBACK_MODEL.
ELEVEN_FALLBACK_MODEL = os.environ.get("ELEVEN_FALLBACK_MODEL", "eleven_flash_v2_5")
TTS_PROBE_S = float(os.environ.get("TTS_PROBE_S", 2.5))
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-realtime-2.1")
LIVE_MODEL = os.environ.get("LIVE_MODEL", "gemini-3.8-live")

# Other voices for a blind listening test, all through LiveKit Inference (voice ids to pick by ear).
INFERENCE_VOICES = {
    "cartesia": ("cartesia/sonic-3.5", os.environ.get("CARTESIA_VOICE", "")),
    "inworld": ("inworld/inworld-tts-2", os.environ.get("INWORLD_VOICE", "Ashley")),
    "fish": ("fishaudio/s2.1-pro", os.environ.get("FISH_VOICE", "")),
    "rime": ("rime/mistv3", os.environ.get("RIME_VOICE", "")),
}


# Provider timeouts: a stalled model or voice errors out in seconds (and the caller hears a fallback line), instead of
# LiveKit's default 3 retries x 10 s of silence.
CONN_OPTIONS = SessionConnectOptions(
    stt_conn_options=APIConnectOptions(max_retry=2, retry_interval=1.0, timeout=8.0),
    llm_conn_options=APIConnectOptions(max_retry=1, retry_interval=0.5, timeout=float(os.environ.get("LLM_TIMEOUT_S", 6))),
    tts_conn_options=APIConnectOptions(max_retry=1, retry_interval=0.5, timeout=float(os.environ.get("TTS_TIMEOUT_S", 6))),
)
TTS_CACHE = os.environ.get("TTS_CACHE_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "tts")


@dataclass
class CallState:
    """Everything the tools record during one call; written into the call record at the end."""
    started: datetime.datetime = field(default_factory=lambda: datetime.datetime.now(datetime.timezone.utc))
    caller_number: str = ""
    dialled_number: str = ""
    job: dict | None = None
    transfer: dict | None = None
    transferring: bool = False        # TRANSFER_MODE=warm: the owner's phone is ringing (caller on hold; the watchdog waits)
    bridged: bool = False             # ...and the owner was put through: Jessa is quiet until either side hangs up
    agent_hung_up: bool = False
    last_tool_at: float = 0.0     # monotonic time of the last save_job / transfer_to_owner
    caller_note: dict | None = None   # returning-caller memory (memory.py), looked up at call start
    linked_note: dict | None = None   # form mode: a past customer found by name and suburb (lookup_customer), calling from a new number
    forget_caller: bool = False       # the caller asked to be forgotten (memory.forget_caller tool)
    bad_number_tries: int = 0         # save_job calls refused for a partial or missing number
    save_refused: bool = False        # ...and that refusal hasn't been followed by an end_call yet
    ended_reason: str = ""            # goodbye | silence | max_duration | provider_failure, when Jessa hung up
    hanging_up: bool = False
    ending: bool = False              # a final line (technical problem) is playing: nothing else may talk or act
    tech_line: bool = False           # the technical-problem line has been played (never twice)
    hangup_pending: bool = False      # end_call came before any goodbye was said: hang up after the next reply
    bye_mark: int = 0                 # JOB_SAVE=after: bumped by a goodbye with no end_call, and by the caller speaking
    errors: list = field(default_factory=list)   # provider failures and stalls: {"kind", "detail", "at"}
    failures: int = 0                 # turns lost to a provider failure or a stuck model (2 = give up politely)
    first_word_s: float | None = None
    caller_words: bool = False        # speech-to-text has heard words from the caller (not just noise on the line)

    @property
    def caller_id(self) -> str:
        """The caller's real number when it shows (validated, formatted), else ''."""
        return callguard.caller_id(self.caller_number)


def soundalike_on() -> bool:
    return os.environ.get("SUBURB_HINT", "0").strip().lower() in ("1", "on", "true", "yes")


def suburb_tail(business: dict, chat_ctx) -> str:
    """SUBURB_HINT=1: right after the caller answers "which suburb?" (or says "in <place>"), when what speech-to-text heard
    isn't a Victorian suburb but clearly sounds like one, a one-line note for this reply only (soundalike.py), e.g.
    (Heard "Highville Bridge": not a Victorian suburb. Most likely Heidelberg. Check with them: "Heidelberg, is that right?")
    Otherwise ''. Local and about a millisecond: no tool round, no extra model call."""
    if not soundalike_on():
        return ""
    import soundalike
    try:
        h = soundalike.hint_for(chat_ctx, business)
    except Exception as e:
        log.warning("suburb hint skipped: %s", type(e).__name__)
        return ""
    if h:
        log.info("suburb hint: %s", h)
    return h


class Receptionist(Agent):
    def __init__(self, business: dict, state: CallState | None = None):
        state = state or CallState()
        if form_prompt.on():    # JESSA_PROMPT=form: a short form prompt, no example bank (form_prompt.py)
            instructions = form_prompt.prompt(business, state.caller_id, known_note(state.caller_note, business))
            extra = [] if known_note(state.caller_note, business) else form_prompt.tools(business, state)
        else:
            instructions = memory.instructions(build_prompt(business, state.caller_id), state.caller_note, business)   # unchanged for a new or withheld caller
            extra = []
        super().__init__(instructions=phonic_mode.instructions(instructions) if MODE == "phonic" else instructions,
                         tools=memory.tools(state) + extra)
        self.business, self.state = business, state
        self._smart_llm = None
        self.pick = example_bank.CallPick(business, state.caller_id)    # this call's example pick, made once (EXAMPLES=bank)
        if soundalike_on():                 # SUBURB_HINT=1: this business's nearby suburbs (prewarm built the rest)
            import soundalike
            soundalike.local(business)
        if example_bank.now_line_on():      # the time is in each reply's tail note (now_line): no get_current_time round
            self._tools = [t for t in self._tools if getattr(t, "id", "") != "get_current_time"]
        if providers.job_save() == "after":  # the job is read from the transcript after the call (jobextract.py): no save round
            self._tools = [t for t in self._tools if getattr(t, "id", "") != "save_job"]

    @property
    def routing(self) -> bool:
        return LLM_ROUTER and PIPELINE and bool(LLM_MODEL_SMART)

    def smart_llm(self):
        if self._smart_llm is None:      # made on first use, so a call with no hard turn never opens a second connection
            self._smart_llm = make_llm(LLM_MODEL_SMART)
            self._smart_llm.on("metrics_collected", lambda m: metrics.log_metrics(m))   # same log line as the fast model
        return self._smart_llm

    async def llm_node(self, chat_ctx, tools, model_settings):
        """Per-turn model choice when LLM_ROUTER=on; otherwise exactly LiveKit's default (the session's LLM_MODEL)."""
        tier, reason = router.decide(chat_ctx) if self.routing else ("fast", "router off")
        if self.routing:
            log.info("llm_router %s (%s) -> %s", tier, reason, LLM_MODEL_SMART if tier == "smart" else LLM_MODEL)
        now = now_line(self.business, note=True) if example_bank.now_line_on() else ""
        if example_bank.per_turn() and not self.business.get("unmatched") and not form_prompt.on():     # EXAMPLES=bank only
            chat_ctx = self.pick.context(chat_ctx, now)   # the call's one pick (cached prefix) + the time and rules at the end
        elif now:
            chat_ctx = example_bank.with_tail(chat_ctx, "# Right now\n" + now)
        chat_ctx = example_bank.with_tail(chat_ctx, suburb_tail(self.business, chat_ctx))   # SUBURB_HINT=1, this turn only
        if tier == "smart":
            sent = False
            try:
                async with self.smart_llm().chat(
                        chat_ctx=chat_ctx, tools=tools, conn_options=self.session.conn_options.llm_conn_options,
                        tool_choice=model_settings.tool_choice if model_settings else NOT_GIVEN) as stream:
                    async for chunk in stream:
                        sent = True
                        yield chunk
                return
            except Exception as e:
                if sent:
                    raise
                log.warning("llm_router: %s failed before replying (%s); using %s for this turn", LLM_MODEL_SMART, e, LLM_MODEL)
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            yield chunk

    @function_tool
    async def get_current_time(self) -> str:
        """The current day and time in Melbourne, and whether the business is open now or it is after hours
        (and when the owner will call back). Use it before telling a caller when to expect the call back."""
        return now_line(self.business)

    @function_tool
    async def save_job(self, name: str, suburb: str, problem: str,
                       urgency: Literal["emergency", "urgent", "routine"], callback_number: str,
                       callback_time: str, address: str = "", notes: str = "") -> str:
        """Record the job once you have the caller's name, suburb, problem and callback number and the number is settled.
        Call it once, before the final summary and goodbye.

        Args:
            name: caller's first name
            suburb: suburb the job is in
            problem: the problem in a few plain words
            urgency: emergency (burst pipe, flooding, gas smell, no water), urgent (same day) or routine
            callback_number: the full number they gave, digits only if possible; or "caller ID" if they're happy with the number
                they're calling from (only when the prompt says their number shows). Never a partial number.
            callback_time: when they want the call, in their words (e.g. "this afternoon", "after 3")
            address: street address, only if they gave it (emergencies)
            notes: anything else useful, e.g. a follow-up on an earlier job
        """
        number, source = callguard.resolve_callback(callback_number, self.state.caller_id)
        if source in ("invalid", "none") and self.state.bad_number_tries < 1:
            self.state.bad_number_tries += 1      # ask once more, then save without a number rather than loop
            self.state.save_refused = True        # an end_call in this same step must not hang up on the question
            log.warning("save_job: callback number %r not usable (%s); asking the caller again", callback_number, source)
            return ("Not saved yet. " + ("That isn't a full number: an Australian mobile or landline has ten digits. " if source == "invalid"
                                         else "There's no callback number yet. ")
                    + "Ask once for their full number and read it back in groups, then call save_job again. "
                      "If they can't or won't give one, call save_job with callback_number empty.")
        if source == "invalid":
            log.warning("save_job: callback number %r still not usable; saving with no number", callback_number)
        self.state.last_tool_at = time.monotonic()
        if urgency == "routine" and (self.state.transfer or {}).get("urgent"):
            urgency = "urgent"            # TRANSFER_MODE=warm: the owner couldn't be put through, so it's urgent
        self.state.job = {"name": name, "suburb": suburb, "problem": problem, "urgency": urgency,
                          "callback_number": number, "callback_source": source if number else "none",
                          "callback_time": callback_time, "address": address or "", "notes": notes or "",
                          "saved_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        log.info("save_job %s", json.dumps(self.state.job))
        tail = ("If you haven't yet, give the one-line summary; then a short goodbye, and call end_call in that same reply. "
                "Don't repeat anything you've already said.")
        if source == "caller_id":
            return "Saved, with the number they're calling from." + self._number_hint() + " " + tail
        if not number:
            return "Saved without a callback number. Don't promise a call back on any number. " + tail
        return "Saved. " + tail

    def _number_hint(self) -> str:
        j = self.state.job or {}
        if j.get("callback_source") == "caller_id":
            return (f" In your summary, say {self.business['owner']} will call them on the number ending "
                    f"{callguard.spoken(callguard.last3(j['callback_number']))}.")
        return ""

    @function_tool
    async def transfer_to_owner(self, ctx: RunContext, reason: str) -> str | None:
        """Put the caller through to the owner right now. Only for an emergency, or when the caller insists on
        speaking to the owner and won't leave details."""
        o = self.business["owner"]
        self.state.last_tool_at = time.monotonic()
        if transfer.enabled() and self.state.transfer and self.state.transfer.get("mode") == "warm":
            return None                 # one attempt per call (the call is ending or put through already)
        self.state.transfer = {"reason": reason, "owner_mobile": self.business.get("owner_mobile", ""),
                               "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        log.info("transfer_to_owner %s", reason)
        if transfer.enabled():          # TRANSFER_MODE=warm (off by default): ring the owner's mobile (transfer.py)
            return await self._warm_transfer(ctx, reason)
        return (f"Noted. Tell the caller once that you're calling {o} now and he'll call them back within 15 minutes "
                "(don't repeat it if you've already said it), then say goodbye and call end_call.")

    async def _warm_transfer(self, ctx: RunContext, reason: str) -> None:
        """Ring the owner's own mobile, whisper, put the caller through on a yes. Otherwise one closing line and the call
        ends, the job marked urgent. The caller is never left in silence: the holding line, hold
        music while it rings, then either the owner or Jessa's closing line."""
        t, o = self.state.transfer, self.business["owner"]
        t.update(mode="warm", attempted=False, answered=False, result="", urgent=False)
        dest, trunk, cid = transfer.destination(self.business), transfer.trunk_id(), transfer.from_number(self.business)
        why = ("no_destination" if not dest else "no_trunk" if not trunk else "no_caller_id" if not cid
               else "unsupported_mode" if not PIPELINE else "")
        await ctx.wait_for_playout()        # her own "I'm putting you through" (if she said it) plays first
        session, job = self.session, agents.get_job_context()
        if why:
            log.warning("transfer: not dialling (%s)", why)
            return await self._transfer_failed(why)
        said = " ".join((it.text_content or "") for it in ctx.speech_handle.chat_items
                        if getattr(it, "type", "") == "message" and it.role == "assistant")
        hold, res = transfer.Hold(), None
        self.state.transferring = True
        try:
            if not re.search(r"put(ting)? you through|connect(ing)? you", said, re.I):
                await session.say(f"Putting you through to {o} now, one moment.", allow_interruptions=False).wait_for_playout()
            session.input.set_audio_enabled(False)     # Jessa stops listening to the caller while it rings
            await hold.start(job.room, session)
            t.update(attempted=True, dialled_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            res = await transfer.attempt(
                job.api, transfer.Consult(stt=session.stt, vad=session.vad, tts=session.tts, url=getattr(job._info, "url", "")),
                caller_room=job.room.name, dest=dest, caller_id=cid, trunk=trunk,
                line=transfer.whisper(self.business, self.state.job, self.state.caller_id, reason),
                on_answered=hold.stop)               # the music stops when the owner picks up, before the whisper
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("transfer: failed (%s: %s)", type(e).__name__, e)
            res = transfer.Result(False, "error", str(e)[:200])
        finally:
            await hold.stop()
        t.update(answered=res.answered, result=res.reason, answer_s=res.answer_s)
        if res.detail:
            t["detail"] = res.detail
        if not res.answered:
            return await self._transfer_failed(res.reason)
        t["answered_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.state.bridged, self.state.transferring = True, False
        try:
            session.output.set_audio_enabled(False)      # Jessa steps back: caller and owner talk directly
        except Exception:
            pass
        state = self.state

        def gone(p):
            log.info("transfer: %s left the call: hanging up", getattr(p, "identity", "?"))
            asyncio.ensure_future(hang_up(state, "transferred", delay=0))
        job.room.on("participant_disconnected", gone)
        return None                                      # no tool output: no reply

    async def _transfer_failed(self, why: str) -> None:
        """The owner couldn't be put through: one closing line, then the call ends (2026-11-26: don't reopen the
        conversation). The job is marked urgent (save_job and callrecord) and reaches the owner by the after-call text."""
        o, t = self.business["owner"], self.state.transfer
        t["urgent"] = True
        if self.state.job and self.state.job.get("urgency") == "routine":
            self.state.job["urgency"] = "urgent"
        log.info("transfer: not put through (%s): closing line and hang up", why)
        line = f"{o} can't pick up right now, I've sent your details through marked urgent, and {o} will call you straight back."
        try:
            h = self.session.say(line, allow_interruptions=False)
            await asyncio.wait_for(h.wait_for_playout(), 15)
        except Exception as e:
            log.error("transfer: closing line failed: %s", e)
        self.state.transferring = False
        await hang_up(self.state, "transfer_failed")
        return None

    @function_tool
    async def end_call(self, ctx: RunContext) -> str | None:
        """Hang up. Only after you have said goodbye and the caller has nothing more to add."""
        if self.state.hanging_up:
            return None
        await ctx.wait_for_playout()   # let this reply (the summary and goodbye) finish first
        if self.state.save_refused and self.state.job is None:
            # save_job was just refused for a missing or partial number: the call goes on (this happens once at most)
            self.state.save_refused = False
            log.info("end_call: job not saved yet (number missing), not hanging up")
            return "Not hanging up yet: the job isn't saved. Ask for their number as save_job said."
        said = " ".join((it.text_content or "").strip() for it in ctx.speech_handle.chat_items
                        if getattr(it, "type", "") == "message" and it.role == "assistant").strip()
        spoke = bool(said)
        if said.endswith("?"):
            # this reply asked the caller something (a number read back, "when's good?"): they get to answer. Text calls,
            # 2026-11-26: with no save_job round, 1 in 2 night calls read the number back and hung up in the same reply.
            log.info("end_call: the reply was a question, not hanging up")
            return None                # no tool output, so no extra reply: the caller answers the question
        if not spoke and not self.state.hangup_pending:
            # end_call with nothing said in this reply: let her say one goodbye, then hang up after it (agent_state hook
            # in entrypoint, with a timer in case the reply never comes). No refusal loop.
            self.state.hangup_pending = True
            log.info("end_call: no goodbye yet; hanging up after the next reply")
            return ("You haven't said anything in this reply. Say a short goodbye now, with the one-line summary only if you "
                    "haven't given it yet (never twice)." + self._number_hint() + " The call ends straight after it; don't call any tool.")
        await hang_up(self.state, "goodbye")
        return None


def now_line(business: dict, now: datetime.datetime | None = None, note: bool = False) -> str:
    """The day, time and open or after-hours line: get_current_time's answer, and (JESSA_NOW_LINE, note=True) the note at the
    end of every reply's request instead of the tool. The note states the opening time as a fact and no callback promise of its
    own (a real call, 2026-11-26 2:54 am: the note's "will call first thing this morning" beat the caller's "anytime today"),
    so the promise follows the caller's words, as the examples show. The tool's wording (legacy brain) is unchanged."""
    n = businesses.now_local(business, now)
    when = n.strftime("%A %-d %B, %-I:%M %p").replace("AM", "am").replace("PM", "pm")
    if business.get("unmatched"):
        return f"It's {when} Melbourne time. You don't know this business's hours: say the team will call back as soon as they can."
    st = businesses.open_status(business, n)
    if st["open"]:
        return f"It's {when} Melbourne time. The business is open, so {business['owner']} can call back today."
    if note:
        return f"It's {when} Melbourne time. It's after hours; the business opens {st['next_open']}."
    return (f"It's {when} Melbourne time. It's after hours (opens {st['next_open']}). "
            f"For a non-urgent job {business['owner']} will call {st['callback']}.")


async def hang_up(state: CallState, reason: str, delay: float = 0.4) -> None:
    """End the call once: deletes the room, which hangs up a SIP caller and closes the session (the record is written
    from the session's close)."""
    if state.hanging_up:
        return
    state.hanging_up = True
    state.agent_hung_up = True
    state.ended_reason = reason
    await asyncio.sleep(delay)
    log.info("hanging up (%s)", reason)
    try:
        await agents.get_job_context().delete_room()
    except Exception as e:
        log.error("hang up failed (%s): %s", reason, e)


# ---- pre-built audio: the greeting (cached per text and voice) and the fallback lines (lines/*.wav) ---------------

def _frames(pcm: bytes, rate: int, ms: int = 20) -> list[rtc.AudioFrame]:
    n = rate * ms // 1000
    step = n * 2
    out = []
    for i in range(0, len(pcm), step):
        chunk = pcm[i:i + step]
        if len(chunk) < step:
            chunk += b"\0" * (step - len(chunk))
        out.append(rtc.AudioFrame(chunk, rate, 1, n))
    return out


async def _aiter(frames):
    for f in frames:
        yield f


def _cache_file(text: str, model: str | None = None) -> str:
    key = hashlib.sha1(f"{TTS_CHOICE}|{VOICE_ID}|{model or ELEVEN_MODEL}|{text}".encode()).hexdigest()[:20]
    return os.path.join(TTS_CACHE, key)


def cached_audio(text: str, model: str | None = None) -> list[rtc.AudioFrame] | None:
    """The greeting's audio from an earlier call (so the caller hears it with no text-to-speech round trip)."""
    p = _cache_file(text, model)
    try:
        rate = int(open(p + ".rate").read())
        return _frames(open(p + ".pcm", "rb").read(), rate)
    except (OSError, ValueError):
        return None


async def cache_audio(tts, text: str, model: str | None = None) -> None:
    """Render text once and keep it for the next call (background, after the greeting was spoken live)."""
    p = _cache_file(text, model)
    try:
        pcm, rate = bytearray(), None
        async with tts.synthesize(text) as stream:
            async for ev in stream:
                rate = ev.frame.sample_rate
                pcm += bytes(ev.frame.data)
        if rate and len(pcm) > rate:          # at least half a second: a real line, not an error blip
            os.makedirs(TTS_CACHE, exist_ok=True)
            open(p + ".pcm.tmp", "wb").write(bytes(pcm)); os.replace(p + ".pcm.tmp", p + ".pcm")
            open(p + ".rate", "w").write(str(rate))
            log.info("greeting audio cached (%.1fs)", len(pcm) / 2 / rate)
    except Exception as e:
        log.warning("greeting audio not cached: %s", e)


LINES: dict[str, tuple[bytes, int]] = {}       # loaded once per process (prewarm)
MODEL_LINES: dict[str, dict[str, tuple[bytes, int]]] = {}   # the same lines in a v3/v4 voice (lines/<model>/), if recorded


def line_frames(key: str, model: str | None = None) -> list[rtc.AudioFrame] | None:
    if not LINES:
        LINES.update(callguard.load_lines())
    if model and is_dialogue_model(model):
        if model not in MODEL_LINES:
            MODEL_LINES[model] = callguard.load_lines(model)
        v = MODEL_LINES[model].get(key) or LINES.get(key)
    else:
        v = LINES.get(key)
    return _frames(*v) if v else None


async def play_direct(room: rtc.Room, frames: list[rtc.AudioFrame], rec: "callaudio.CallAudio | None" = None) -> None:
    """Play audio on our own track, for when the session itself is gone (closed on an error). rec: the call recording, if any."""
    if not frames:
        return
    if rec:
        rec.add_frames(rec.JESSA, frames)
    rate = frames[0].sample_rate
    src = rtc.AudioSource(rate, 1)
    track = rtc.LocalAudioTrack.create_audio_track("fallback", src)
    pub = await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    try:
        for f in frames:
            await src.capture_frame(f)
        await src.wait_for_playout()
    finally:
        try:
            await room.local_participant.unpublish_track(pub.sid)
        except Exception:
            pass


def known_note(note: dict | None, business: dict) -> dict | None:
    """The caller's memory note when they're a known contact (remembered, with a name), else None."""
    return note if note and memory.prompt_block(note, business) and form_prompt.contact_name(note) else None


def opening_line(business: dict, note: dict | None) -> str:
    """The fixed greeting (the prompt's "# Opening line"): a returning caller's greeting by name, else the business's own."""
    if form_prompt.on():
        return form_prompt.greeting(business, known_note(note, business))
    if note and memory.prompt_block(note, business):
        return memory.greeting(note, business)
    return _extras(business)["opening"]


def is_dialogue_model(model: str) -> bool:
    return model.startswith(("eleven_v3", "eleven_v4"))


def make_tts(model: str | None = None):
    if TTS_CHOICE == "edge":       # free test voice for test calls only (testvoice.py)
        import testvoice
        return testvoice.EdgeTTS()
    if TTS_CHOICE == "eleven":
        model = model or ELEVEN_MODEL
        # ELEVEN_STABILITY: higher is calmer, less dramatic (2026-11-27: "lovely" and "I'm sorry" too expressive);
        # unset: the voice's own setting on ElevenLabs (0.5)
        st = os.environ.get("ELEVEN_STABILITY", "").strip()
        vs = elevenlabs.VoiceSettings(stability=float(st), similarity_boost=0.75) if st else NOT_GIVEN
        if is_dialogue_model(model):    # text-to-dialogue: no SSML (numbers paused with "..." instead), English for the accent
            return elevenlabs.TTS(voice_id=VOICE_ID, model=model, language="en", voice_settings=vs)
        return elevenlabs.TTS(voice_id=VOICE_ID, model=model, enable_ssml_parsing=True, voice_settings=vs)   # for the number pauses
    model, voice = INFERENCE_VOICES[TTS_CHOICE]
    return inference.TTS(model, voice=voice) if voice else inference.TTS(model)


_PREWARMED_LLM: dict[str, object] = {}   # built in prewarm(), before any call: model spec ("" = the session's) -> LLM, used once


def make_llm(model: str | None = None):
    """model None: the session's text model from env (providers.make_llm: LLM_PROVIDER, LLM_MODEL, LLM_FALLBACK).
    Else one model, no fallback chain: a LiveKit Inference id, "google-direct:<gemini>" or "provider:model".
    Takes the one prewarm() built when there is one: building a model client makes its SSL context (loading the CA
    certificates), which blocked the call's event loop for 170-370 ms at call start on prod (2026-11-25 logs)."""
    pre = _PREWARMED_LLM.pop(model or "", None)
    return pre if pre is not None else providers.make_llm(model)


async def pick_tts_model() -> str:
    """The voice model for this call: ELEVEN_MODEL, unless it's a v3/v4 model whose short test render fails or stalls
    (then ELEVEN_FALLBACK_MODEL, so the whole call keeps one voice). Flash and other voices are used as they are."""
    if TTS_CHOICE != "eleven" or not is_dialogue_model(ELEVEN_MODEL):
        return ELEVEN_MODEL

    async def probe():
        tts = make_tts(ELEVEN_MODEL)
        try:
            async with tts.synthesize("Okay.") as stream:
                async for _ in stream:
                    return
            raise RuntimeError("no audio")
        finally:
            await tts.aclose()
    t = time.monotonic()
    try:
        await asyncio.wait_for(probe(), TTS_PROBE_S)
        log.info("tts %s ok (test render %.2fs)", ELEVEN_MODEL, time.monotonic() - t)
        return ELEVEN_MODEL
    except Exception as e:
        log.warning("tts %s failed at call start (%s: %s); this call uses %s", ELEVEN_MODEL, type(e).__name__,
                    str(e)[:150], ELEVEN_FALLBACK_MODEL)
        return ELEVEN_FALLBACK_MODEL


def make_turn_detection():
    """TURN_DETECTION: v1 (default) is LiveKit's cloud turn detector; on livekit-agents 1.8.12+ it gets the agent's last
    line and the turn length, which is Turn Detector v1.1 (2026-11-20). The SDK's own default on a self-hosted worker
    is the local v1-mini, so the version stays explicit. stt: the speech-to-text's own end of turn (Deepgram Flux,
    STT_MODEL=deepgram/flux-general-en). v1-mini: the local model."""
    mode = os.environ.get("TURN_DETECTION", "v1").strip().lower()
    if mode == "stt":
        return "stt"
    kw = {}
    try:
        t = float(os.environ.get("TURN_UNLIKELY", "") or 0)
        if t > 0:      # TURN_UNLIKELY: below this end-of-turn score the wait is max_delay (LiveKit's en-AU default 0.36)
            kw["unlikely_threshold"] = {"en": t, "en-AU": t, "en-US": t, "en-GB": t}
    except ValueError:
        log.warning("bad TURN_UNLIKELY %r", os.environ.get("TURN_UNLIKELY"))
    if mode != "v1-mini" and eot_gate.on():   # EOT_GATE=1: the detector hears only the caller's turn, not the wait before it
        return eot_gate.GatedTurnDetector(version="v1", **kw)
    return inference.TurnDetector(version="v1-mini" if mode == "v1-mini" else "v1", **kw)


# While Jessa asks for or reads back a number or an address, callers pause mid-answer ("oh four one two... five five
# five"): a longer max wait for that one answer, then back to the normal one.
DIGITS_ASK = re.compile(r"\b(number|address|street|digits?)\b", re.I)


def slow_answer_max() -> float:
    try:
        return float(os.environ.get("ENDPOINTING_SLOW_MAX_S", "2.0") or 0)
    except ValueError:
        return 0.0


def endpointing() -> dict:
    """How long LiveKit waits after the caller stops before Jessa answers. Unset: LiveKit's streaming defaults (0.3 s when
    the turn detector is sure they're done, up to 2.5 s when it isn't; 5 of 11 turns of the 2026-11-26 2:53 am call
    waited the full 2.5 s). ENDPOINTING_MODE=dynamic learns this caller's own pauses; ENDPOINTING_MIN_S / _MAX_S set the bounds."""
    ep: dict = {}
    # default (2026-11-26): dynamic (learns the caller's own pauses), capped at 2.5 s. A 1.5 s cap cut the caller off mid-
    # sentence on a live call ("It is a..." then "Sorry, missed that"). ENDPOINTING_MODE=fixed goes back to LiveKit's fixed wait.
    mode = os.environ.get("ENDPOINTING_MODE", "dynamic").strip().lower()
    if mode in ("fixed", "dynamic"):
        ep["mode"] = mode
    for key, name, default in (("min_delay", "ENDPOINTING_MIN_S", ""), ("max_delay", "ENDPOINTING_MAX_S", "2.5")):
        try:
            if os.environ.get(name, default):
                ep[key] = float(os.environ.get(name, default))
        except ValueError:
            log.warning("bad %s %r: LiveKit's default", name, os.environ[name])
    return {"endpointing": ep} if ep else {}


def make_session(business: dict | None = None, vad=None, stt_provider: str | None = None,
                 tts_model: str | None = None) -> AgentSession:
    if MODE == "phonic":     # Phonic-1 hears and speaks in one model; no separate STT/LLM/TTS, no SSML number pauses
        return AgentSession(llm=phonic_mode.make_model(business or businesses.load_business("ridgeline-plumbing")))
    if MODE == "openai":
        return AgentSession(
            llm=openai.realtime.RealtimeModel(model=OPENAI_MODEL, modalities=["text"]),
            tts=make_tts(),
        )
    if MODE == "realtime":
        return AgentSession(llm=google.realtime.RealtimeModel(model=LIVE_MODEL, voice=os.environ.get("VOICE", "Kore")))
    return AgentSession(
        vad=vad or silero.VAD.load(),       # the worker's prewarmed VAD (prewarm below); loading it per call cost ~0.2-0.5 s
        stt=providers.make_stt(business, stt_provider),   # one provider per call; unset env: inference.STT as before
        llm=make_llm(),
        tts=make_tts(tts_model),
        tts_text_transforms=["filter_markdown", "filter_emoji",
                             speech.phone_numbers_plain if TTS_CHOICE == "eleven" and is_dialogue_model(tts_model or ELEVEN_MODEL)
                             else speech.phone_numbers_slowly],
        turn_handling={
            "turn_detection": make_turn_detection(),
            **endpointing(),
            "interruption": {"mode": "adaptive"},
            "preemptive_generation": {"enabled": True},
        },
        expressive=os.environ.get("EXPRESSIVE") == "1",
        conn_options=CONN_OPTIONS,
    )


def prewarm(proc: agents.JobProcess) -> None:
    """Once per job process, before any call: load the VAD model and the fallback lines, so a call doesn't wait on them."""
    if PIPELINE:
        proc.userdata["vad"] = silero.VAD.load()
        if soundalike_on():             # SUBURB_HINT=1: the 3,327 suburbs' sound keys (about 0.1 s), once per process
            import soundalike
            soundalike.pool(); soundalike.known()
        try:        # the model clients too (their SSL contexts), off the call's event loop; a failure just builds them per call
            _PREWARMED_LLM[""] = providers.make_llm(None)
            if LLM_ROUTER and LLM_MODEL_SMART:
                _PREWARMED_LLM[LLM_MODEL_SMART] = providers.make_llm(LLM_MODEL_SMART)
        except Exception as e:
            log.warning("LLM prewarm failed (%s): built at call start instead", type(e).__name__)
    LINES.update(callguard.load_lines())


def log_eot_scores() -> None:
    """Log LiveKit's per-turn end-of-turn score (its debug "eot prediction" line, with probability, unlikely_threshold and
    endpointing_delay) at INFO, nothing else from debug (2026-11-26: most turns waited the full max delay; why?)."""
    lk = logging.getLogger("livekit.agents")
    if getattr(lk, "_eot_filter", False):
        return
    def keep(r):
        if r.levelno < logging.INFO and r.getMessage() == "eot prediction":
            r.levelno, r.levelname = logging.INFO, "INFO"
            return True
        return r.levelno >= logging.INFO
    lk.addFilter(keep)
    lk.setLevel(logging.DEBUG)
    lk._eot_filter = True


async def entrypoint(ctx: agents.JobContext):
    log_eot_scores()
    t0 = time.monotonic()
    await ctx.connect()
    stt_pick = asyncio.ensure_future(providers.pick_stt()) if PIPELINE else None  # checked while we wait for the caller
    tts_pick = asyncio.ensure_future(pick_tts_model()) if PIPELINE else None     # the voice model, likewise
    # which business: job/room metadata, else the dialled number (SIP), else the default (web) or a neutral one (phone)
    meta = ctx.job.metadata or ctx.room.metadata or ""
    sip = None
    try:
        sip = await asyncio.wait_for(ctx.wait_for_participant(), 10)
    except asyncio.TimeoutError:
        pass
    attrs = sip.attributes if sip else {}
    is_phone = bool(sip and sip.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
    dialled = attrs.get("sip.trunkPhoneNumber", "") or memory.test_caller(ctx.job.metadata, "dialled_number")
    business = businesses.pick_business(meta, dialled, is_phone=is_phone)
    state = CallState(caller_number=attrs.get("sip.phoneNumber", "") or memory.test_caller(ctx.job.metadata),
                      dialled_number=dialled)
    if is_phone and transfer.enabled() and transfer.is_loop_call(state.caller_number):
        # our own warm-transfer leg, forwarded back to a Jessa number by the owner's unanswered mobile: never answer it
        log.warning("transfer loop: call from our own number %s refused (room %s)", state.caller_number, ctx.room.name)
        transfer.mark_loop(state.caller_number)
        for f in (stt_pick, tts_pick):
            if f:
                f.cancel()
        try:
            await ctx.delete_room()
        except Exception as e:
            log.error("transfer loop: hang up failed: %s", e)
        ctx.shutdown()
        return
    if not business.get("unmatched"):
        state.caller_note = memory.get(business["slug"], state.caller_number)   # local SQLite read, no model call before the greeting
    stt_provider = await stt_pick if stt_pick else None
    tts_model = await tts_pick if tts_pick else ELEVEN_MODEL
    log.info("call for %s (room %s, caller %s, caller id %s, brain %s, llm %s, stt %s, tts %s)", business["slug"], ctx.room.name,
             state.caller_number or "web", "shown" if state.caller_id else "none", BRAIN, LLM_LABEL,
             stt_provider or providers.stt_chain()[0], tts_model if TTS_CHOICE == "eleven" else TTS_CHOICE)
    session = make_session(business, vad=ctx.proc.userdata.get("vad"), stt_provider=stt_provider, tts_model=tts_model)
    session.on("metrics_collected", lambda ev: metrics.log_metrics(ev.metrics))  # latency per step in the log
    timers = callguard.CallTimers(time.monotonic(), need_words=PIPELINE)   # the cascade's STT says when words came, not just noise
    callrec = callaudio.CallAudio() if callaudio.wanted(is_phone) else None   # both sides of the call, saved after it ends
    task: list[asyncio.Future] = []
    bg: set[asyncio.Future] = set()

    def spawn(coro):
        f = asyncio.ensure_future(coro)
        bg.add(f); f.add_done_callback(bg.discard)
        return f

    async def say_line(key: str, *, interruptible: bool = True, wait: bool = True) -> None:
        """A fixed line from lines/*.wav (no text-to-speech needed); straight onto our own track if the session is gone."""
        frames = line_frames(key, tts_model)
        try:
            h = session.say(callguard.LINES[key], audio=_aiter(frames) if frames else NOT_GIVEN, allow_interruptions=interruptible)
            if wait:
                await asyncio.wait_for(h.wait_for_playout(), timeout=15)
        except Exception as e:
            log.warning("say_line %s through the session failed (%s); playing it directly", key, e)
            try:
                await asyncio.wait_for(play_direct(ctx.room, frames, callrec), timeout=15)
            except Exception as e2:
                log.error("fallback line %s could not be played: %s", key, e2)

    async def interrupt() -> None:
        try:
            await asyncio.wait_for(session.interrupt(force=True), timeout=2)
        except Exception:
            pass

    async def give_up(why: str) -> None:
        """The call can't go on: say so (pre-recorded), hang up. The record is still written (session close)."""
        if state.hanging_up or state.ending:
            return
        log.error("CALL FAILED (%s): playing the technical-problem line and hanging up (room %s)", why, ctx.room.name)
        state.ending = True            # stop everything else from talking
        await interrupt()
        state.tech_line = True
        await say_line("tech_problem", interruptible=False)
        await hang_up(state, "provider_failure", delay=0.2)

    rounds = [0, -1]     # [times Jessa has started speaking, the round of the last counted failure]

    async def on_failure(kind: str, detail: str) -> None:
        # failures between two of Jessa's replies are one lost turn (a preemptive generation and the real one can both fail)
        state.errors.append({"kind": kind, "detail": detail[:300], "at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
        same_turn = rounds[1] == rounds[0]
        rounds[1] = rounds[0]
        if not same_turn:
            state.failures += 1
        log.error("PROVIDER FAILURE %s on room %s (%d this call%s): %s", kind, ctx.room.name, state.failures,
                  ", same turn" if same_turn else "", detail[:300])
        if same_turn or state.hanging_up or state.ending:
            return
        mine = rounds[0]
        for _ in range(100):                   # let the caller finish (a failure can come mid-sentence), up to 10 s
            if timers.user_state != "speaking":
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.3)
        if state.failures >= 2:
            await give_up(kind)
            return
        if rounds[0] != mine or state.hanging_up or state.ending:
            return                             # she has spoken since (it recovered) or the call is ending
        if state.first_word_s is None:
            await say_line("hello")
        elif state.caller_words:           # they said something and lost it: ask again
            await say_line("say_again")
        # else: the greeting has played and the caller hasn't said a word yet: nothing to "catch", keep listening

    def on_error(ev):
        err = ev.error
        if getattr(err, "recoverable", True):
            return
        kind = getattr(err, "type", "") or type(err).__name__
        spawn(on_failure(kind, str(getattr(err, "error", err))))

    def last_reply() -> str:
        for it in reversed(session.history.items):
            if getattr(it, "type", "") == "message" and it.role == "assistant":
                return it.text_content or ""
        return ""

    def on_agent_state(ev):
        now = time.monotonic()
        timers.agent(ev.new_state, now)
        if ev.new_state == "speaking":
            rounds[0] += 1
        if ev.new_state == "speaking" and state.first_word_s is None:
            state.first_word_s = round(now - t0, 2)
            log.info("first word %.2fs after the job started", state.first_word_s)
        if state.hangup_pending and ev.old_state == "speaking" and ev.new_state != "speaking":
            if last_reply().rstrip().endswith("?"):
                state.hangup_pending = False       # she asked something: the caller gets to answer
                log.info("end_call: the reply was a question, hang-up cancelled")
            else:
                spawn(hang_up(state, "goodbye"))   # the goodbye asked for by end_call has been said
        elif (JOB_AFTER and ev.old_state == "speaking" and ev.new_state != "speaking" and not state.hanging_up
              and callguard.is_goodbye(last_reply())):
            state.bye_mark += 1                    # she said bye but didn't call end_call: hang up unless the caller speaks
            spawn(hang_up_after_bye(state.bye_mark))

    async def hang_up_after_bye(mark: int):
        await asyncio.sleep(callguard.BYE_WAIT_S)
        if state.bye_mark == mark and not state.hanging_up:
            log.info("goodbye said with no end_call: hanging up")
            await hang_up(state, "goodbye", delay=0)

    def on_transcript(ev):
        if (ev.transcript or "").strip():
            state.caller_words = True
            timers.heard(time.monotonic())

    def on_user_state(ev):
        timers.user(ev.new_state, time.monotonic())
        if ev.new_state == "speaking":
            state.bye_mark += 1                    # a goodbye's pending hang-up waits for the caller
        if ev.new_state == "speaking" and state.hangup_pending and not state.hanging_up:
            state.hangup_pending = False           # they've got more to say: don't hang up on them
            log.info("end_call: caller spoke again, hang-up cancelled")

    async def watchdog():
        """Once a second: the maximum call length, the silence cutoff, stalls, and a pending hang-up that never came."""
        pending_since, paused = None, False
        while not state.hanging_up:
            await asyncio.sleep(1)
            if state.hanging_up:
                break
            if state.ending:
                continue
            now = time.monotonic()
            if state.transferring or state.bridged:    # the owner's phone is ringing, or they're talking: no nudges
                paused = True
                continue
            if paused:                                 # back from a transfer that didn't connect: the timers start again
                timers.resume(now)
                paused = False
            if state.hangup_pending:
                pending_since = pending_since or now
                if now - pending_since > 8 and session.agent_state != "speaking":
                    await hang_up(state, "goodbye")
                    break
            else:
                pending_since = None
            act = timers.tick(now)
            if act == "wrap_up":
                log.info("call near the %ds cap: asking Jessa to wrap up", callguard.MAX_CALL_S)
                try:
                    session.generate_reply(instructions=(
                        "The call has gone on a long time and must end within a minute. Wrap up politely now: if you haven't "
                        "saved the job yet, save what you have (if you still have no full number, save with callback_number empty); "
                        f"say {business['owner']} will call back to sort out the rest; say goodbye and call end_call."))
                except Exception as e:
                    log.warning("wrap-up reply failed: %s", e)
            elif act == "max_end":
                log.warning("call reached the %ds cap: hanging up", callguard.MAX_CALL_S)
                state.ending = True
                await interrupt()
                await say_line("max_end", interruptible=False)
                await hang_up(state, "max_duration", delay=0.2)
            elif act == "still_there":
                log.info("silence: asking if the caller is still there")
                await say_line("still_there", wait=False)
            elif act == "silence_end":
                log.info("silence: nobody there, hanging up")
                state.ending = True
                await say_line("silence_end", interruptible=False)
                await hang_up(state, "silence", delay=0.2)
            elif act == "stall":
                if timers.agent_state == "thinking":       # the model (or a tool) is stuck: count it as a failure
                    await interrupt()
                    spawn(on_failure("stall", f"no reply after {callguard.THINK_STALL_S:.0f}s thinking"))
                else:                                      # caller spoke, nothing came back (often noise): just ask
                    log.warning("no reply %.0fs after the caller spoke: asking them to say it again", callguard.STALL_S)
                    await say_line("say_again", wait=False)

    async def save_audio():
        """The call recording (callaudio.py): mixed and encoded in a thread, alongside the record. Never fails the call."""
        if not callrec:
            return
        try:
            day = businesses.now_local(business, state.started).strftime("%Y-%m-%d")
            path = os.path.join(callrecord.CALLS, day, ctx.room.name + callaudio.EXT)
            await asyncio.to_thread(callrec.save, path)
        except Exception:
            log.exception("CALL RECORDING FAILED for room %s", ctx.room.name)

    async def write_and_close():
        audio = asyncio.ensure_future(save_audio())
        try:
            rec = await callrecord.write_record(business, state, session.history, ctx.room.name,
                                               mode=MODE + ("+router" if LLM_ROUTER and PIPELINE and LLM_MODEL_SMART else "")
                                                    + ("+new" if BRAIN == "new" else ""))
            log.info("call record written: %s outcome=%s ended=%s first_word=%s", rec["room"], rec["outcome"],
                     rec.get("ended_reason"), rec.get("first_word_s"))
        except Exception as e:
            log.exception("CALL RECORD FAILED for room %s: %s", ctx.room.name, e)
        try:
            await asyncio.wait_for(audio, 120)
        except Exception as e:
            log.error("call recording didn't finish for room %s: %s", ctx.room.name, e)
        ctx.shutdown()   # the call is over: end the job now instead of waiting for the room to time out

    async def finish():
        # runs from "session closed" and again as a shutdown callback: write once, but the second caller waits for the
        # first (returning early let the job process exit while the record and summary were still being written)
        if not task:
            task.append(asyncio.ensure_future(write_and_close()))
        await asyncio.shield(task[0])

    async def on_close(ev):
        if getattr(ev, "reason", None) == CloseReason.ERROR and not state.hanging_up:
            # the session gave up on a provider: the caller must not be left in silence
            err = getattr(ev, "error", None)
            state.errors.append({"kind": "session_closed", "detail": str(getattr(err, "error", err))[:300],
                                 "at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
            log.error("SESSION CLOSED ON ERROR in room %s: playing the technical-problem line directly", ctx.room.name)
            state.ending = True
            if not state.tech_line:
                state.tech_line = True
                try:
                    await asyncio.wait_for(play_direct(ctx.room, line_frames("tech_problem", tts_model), callrec), timeout=15)
                except Exception as e:
                    log.error("fallback line failed: %s", e)
            state.hanging_up = state.agent_hung_up = True
            state.ended_reason = "provider_failure"
            try:
                await ctx.delete_room()
            except Exception:
                pass
            await finish()
            return
        await finish()

    session.on("close", lambda ev: spawn(on_close(ev)))
    session.on("error", on_error)
    session.on("agent_state_changed", on_agent_state)
    base_max = (endpointing().get("endpointing") or {}).get("max_delay")

    def on_item(ev):
        """A longer max wait after Jessa asks for a number or an address; the normal one after anything else."""
        item = getattr(ev, "item", None)
        if getattr(item, "role", "") != "assistant" or not base_max or not slow_answer_max():
            return
        text = getattr(item, "text_content", "") or ""
        want = max(base_max, slow_answer_max()) if text.rstrip().endswith("?") and DIGITS_ASK.search(text) else base_max
        try:
            session.update_options(endpointing_opts={"max_delay": want})
            log.info("endpointing max %.1fs", want)
        except Exception as e:
            log.warning("endpointing update failed: %s", e)
    session.on("conversation_item_added", on_item)
    session.on("user_state_changed", on_user_state)
    session.on("user_input_transcribed", on_transcript)
    ctx.add_shutdown_callback(finish)
    receptionist = Receptionist(business, state)
    await session.start(
        room=ctx.room, agent=receptionist,
        # phone calls get noise cancellation tuned for 8 kHz phone audio; browser callers the normal one
        room_options=room_io.RoomOptions(audio_input=room_io.AudioInputOptions(noise_cancellation=lambda p: (
            noise_cancellation.BVCTelephony() if p.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP else noise_cancellation.BVC()))),
    )
    if callrec and not callrec.attach(session):          # before the greeting, so it's in the recording
        callrec = None
    if PIPELINE or MODE == "openai":
        # the fixed greeting, spoken straight away (no model call): from the audio cache if an earlier call rendered it
        opening = opening_line(business, state.caller_note)
        audio = cached_audio(opening, tts_model)
        if PIPELINE and hasattr(session.llm, "warm"):   # while the greeting plays: open the connection, cache the prefix
            warm_ctx = llm.ChatContext.empty()
            warm_ctx.add_message(role="system", content=receptionist.instructions)
            warm_ctx.add_message(role="assistant", content=opening)
            spawn(session.llm.warm(warm_ctx, receptionist.tools))
        session.say(opening, audio=_aiter(audio) if audio else NOT_GIVEN)
        if not audio and session.tts is not None:
            spawn(cache_audio(session.tts, opening, tts_model))
    else:   # speech-to-speech modes have no separate voice to say a fixed line with
        await session.generate_reply(instructions="The phone rings and you pick up. Say the opening line.")
    spawn(watchdog())


if __name__ == "__main__":
    # WORKER_HTTP_PORT: the worker's health port on 127.0.0.1 (production runs two workers on one server; LiveKit's default is 8081 on all interfaces)
    http = {"host": "127.0.0.1", "port": int(os.environ["WORKER_HTTP_PORT"])} if os.environ.get("WORKER_HTTP_PORT") else {}
    agents.cli.run_app(agents.WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm,
                                            agent_name=os.environ.get("AGENT_NAME", ""), **http))
