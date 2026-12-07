"""Call safety rules, kept apart from agent.py so they can be tested offline (tests/test_callguard.py):

- Callback numbers: only a full, valid number is ever saved. "This number's fine" means the real caller ID (SIP
  `sip.phoneNumber`), never a guess; a partial or garbled number ("0412") is refused, and with no valid number the
  record says no number was given.
- CallTimers: the maximum call length (polite wrap-up, then a hang-up), the silence cutoff (one "are you still
  there?", then a hang-up) and a stall check (the caller spoke and nothing came back).
- Fallback lines: short pre-recorded clips (lines/*.wav, made by make_lines.py) for when a provider fails, so the
  caller hears something even if text-to-speech itself is down.
"""
import os, re, wave
import memory

# ---- callback numbers ------------------------------------------------------------------------------------------

CALLER_ID = "caller ID"     # what save_job's callback_number says when the caller is happy with the number they rang from

_SAME = re.compile(r"\b(caller ?id|this (?:number|one|phone)|same (?:number|one)|(?:the )?number (?:i'?m|they'?re|he'?s|she'?s|"
                   r"you'?re) calling (?:from|on)|calling from|the one (?:i'?m|they'?re) on|(?:that|this)'?s fine|"
                   r"current number|mobile (?:i'?m|they'?re) on)\b", re.I)


def au_number(n: str) -> str:
    """A full Australian number, formatted ('0412 345 678', '03 9123 4567', '1300 123 456', '13 12 34'), or '' if it isn't one.
    Accepts +61 / 61 / 0011 61 prefixes and spaces, dashes, dots and brackets; nothing partial or too long."""
    s = (n or "").strip()
    if not s or re.search(r"[A-Za-z]", re.sub(r"^(tel:|sip:)", "", s, flags=re.I).split("@")[0]):
        return ""
    d = "".join(c for c in s.split("@")[0] if c.isdigit())
    if d.startswith("001161"):
        d = d[4:]
    if d.startswith("61") and len(d) == 11:
        d = "0" + d[2:]
    elif len(d) == 9 and d[0] in "23478":
        d = "0" + d
    if len(d) == 10 and d.startswith("04"):
        return f"{d[:4]} {d[4:7]} {d[7:]}"
    if len(d) == 10 and d[:2] in ("02", "03", "07", "08") and d[2] != "0":
        return f"{d[:2]} {d[2:6]} {d[6:]}"
    if len(d) == 10 and d[:4] in ("1300", "1800"):
        return f"{d[:4]} {d[4:7]} {d[7:]}"
    if len(d) == 6 and d.startswith("13"):
        return f"{d[:2]} {d[2:4]} {d[4:]}"
    return ""


def caller_id(raw: str) -> str:
    """The caller's real number from SIP caller ID, formatted, or '' when withheld, private or junk.
    Australian numbers come out like '0412 345 678'; other countries stay in E.164 ('+44...')."""
    e = memory.e164(raw)
    if not e:
        return ""
    if e.startswith("+61"):
        return au_number(e)
    return e


def digits(n: str) -> str:
    return "".join(c for c in (n or "") if c.isdigit())


def last3(n: str) -> str:
    return digits(n)[-3:]


_WORDS = "oh one two three four five six seven eight nine".split()


def spoken(ds: str) -> str:
    """'678' -> 'six seven eight' (how Jessa says digits)."""
    return " ".join(_WORDS[int(c)] for c in ds if c.isdigit())


def resolve_callback(said: str, cid: str) -> tuple[str, str]:
    """(number to save, where it came from) for what the model passed as callback_number.
    source: 'said' (a full valid number the caller gave), 'caller_id' (they're happy with the number they rang from, or
    gave part of it), 'none' (nothing usable and no caller ID), 'invalid' (a partial or garbled number, no caller ID to match)."""
    said = (said or "").strip()
    full = au_number(said)
    if full:
        return full, "said"
    if said.startswith("+") and memory.e164(said) and not memory.e164(said).startswith("+61"):
        return memory.e164(said), "said"        # an overseas number, given in full
    d = digits(said)
    if cid:
        if not d or _SAME.search(said) or said.lower() in ("yes", "yep", "yeah", "same", "fine", "ok", "okay"):
            return cid, "caller_id"
        cd = digits(cid)
        # part of the caller ID (the last three digits Jessa read back, or the first few): it's the same number
        if len(d) >= 3 and (cd.endswith(d) or cd.startswith(d)):
            return cid, "caller_id"
        return "", "invalid"
    return "", ("invalid" if d else "none")


def callback_line(job: dict | None, caller_number: str = "") -> str:
    """The 'Call back:' text for the tradie: the saved number, or says plainly that none was given."""
    n = (job or {}).get("callback_number") or ""
    if n:
        return n
    cid = caller_id(caller_number)
    return f"no number given (called from {cid})" if cid else "no number given"


# ---- a goodbye with no end_call (JOB_SAVE=after) ---------------------------------------------------------------
# Without save_job's "...and call end_call in that same reply" nudge, text calls (2026-11-26) had 5 in 30 calls end on
# "Thanks Declan, bye." with no end_call. A reply that ends on a goodbye (not a question) hangs up after BYE_WAIT_S, unless
# the caller speaks first (agent.py on_agent_state / on_user_state).
GOODBYE = re.compile(r"\b(?:bye(?: now| for now)?|goodbye|have a (?:good|lovely|nice|great) (?:night|day|one|weekend|evening|arvo)|take care|talk soon|"
                     r"thanks? (?:you )?for (?:calling|the call|your call))\W*$", re.I)   # "thanks for calling": form_prompt's own goodbye (2026-12-05)
BYE_WAIT_S = float(os.environ.get("BYE_WAIT_S", 2.5) or 2.5)


def is_goodbye(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and not t.endswith("?") and bool(GOODBYE.search(t))


# ---- call length, silence and stalls ---------------------------------------------------------------------------

def _env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


MAX_CALL_S = _env("MAX_CALL_S", 15 * 60)       # hard cap on one call
WRAP_UP_BEFORE_S = _env("WRAP_UP_BEFORE_S", 60)  # ask Jessa to wrap up this long before the cap
SILENCE_CHECK_S = _env("SILENCE_CHECK_S", 15)  # nobody speaking for this long: "are you still there?"
SILENCE_HANGUP_S = _env("SILENCE_HANGUP_S", 30)  # ...and still nothing by this long: say bye and hang up
STALL_S = _env("STALL_S", 8)                   # the caller finished speaking and nothing came back (no reply started)
THINK_STALL_S = _env("THINK_STALL_S", 10)      # Jessa has been "thinking" this long without speaking


class CallTimers:
    """Decides, once a second, whether the call needs a nudge. Pure logic (time is passed in), so it's testable.

    Feed it the session's events: user(state, now) for the caller's VAD state ('speaking' / 'listening' / 'away') and
    agent(state, now) for Jessa's ('listening' / 'thinking' / 'speaking'). tick(now) returns one action or None:
      'wrap_up'   the call is near the cap: ask Jessa to wrap up politely (once)
      'max_end'   the cap is reached: say a fixed goodbye and hang up (once)
      'still_there'  nobody has spoken for SILENCE_CHECK_S: ask once
      'silence_end'  still nobody: say a fixed goodbye and hang up (once)
      'stall'     the caller spoke and nothing came back, or Jessa is stuck thinking: say a short fixed line (once per turn)
    """

    def __init__(self, started: float, *, max_s: float = None, wrap_before_s: float = None, check_s: float = None,
                 hangup_s: float = None, stall_s: float = None, think_stall_s: float = None, need_words: bool = False):
        self.started = started
        # need_words: the "caller spoke and nothing came back" stall needs words heard (heard()), not just the voice detector.
        # Noise, a breath or the line's echo of the greeting trips the detector with no transcript, so no reply ever comes;
        # without this, 8 s later she said "Sorry, I didn't catch that" before the caller had said a word (2026-11-26).
        self.need_words = need_words
        self.words = False                  # words heard from the caller since Jessa last started a reply
        self.max_s = MAX_CALL_S if max_s is None else max_s
        self.wrap_before_s = WRAP_UP_BEFORE_S if wrap_before_s is None else wrap_before_s
        self.check_s = SILENCE_CHECK_S if check_s is None else check_s
        self.hangup_s = SILENCE_HANGUP_S if hangup_s is None else hangup_s
        self.stall_s = STALL_S if stall_s is None else stall_s
        self.think_stall_s = THINK_STALL_S if think_stall_s is None else think_stall_s
        self.user_state = "listening"
        self.agent_state = "listening"
        self.quiet_since = started          # last moment anyone was speaking (or Jessa was busy)
        self.checked_in = False
        self.wrapped = self.ended = False
        self.unanswered_since: float | None = None   # the caller stopped speaking and Jessa hasn't started a reply
        self.thinking_since: float | None = None
        self.stall_fired = False

    def user(self, state: str, now: float) -> None:
        if state == "speaking":
            self.checked_in = False             # the caller is there
            self.unanswered_since = None
            self.stall_fired = False
        elif self.user_state == "speaking":
            self.unanswered_since = now
        if self.user_state == "speaking" or state == "speaking":
            self.quiet_since = now
        self.user_state = state

    def heard(self, now: float) -> None:
        """Speech-to-text gave words from the caller (an interim or final transcript)."""
        self.words = True

    def agent(self, state: str, now: float) -> None:
        if state == "thinking":
            self.words = False                  # a reply to what they said is on its way
        if state in ("thinking", "speaking"):
            self.unanswered_since = None
        if state == "thinking" and self.agent_state != "thinking":
            self.thinking_since = now
        elif state != "thinking":
            self.thinking_since = None
        if self.agent_state in ("thinking", "speaking") or state in ("thinking", "speaking"):
            self.quiet_since = now
        self.agent_state = state

    def resume(self, now: float) -> None:
        """After a pause the watchdog sat out (a warm transfer that rang and didn't connect): count from now, so the hold
        isn't taken for silence or a stuck reply."""
        self.quiet_since = now
        self.unanswered_since = None
        self.thinking_since = now if self.agent_state == "thinking" else None
        self.stall_fired = False

    @property
    def busy(self) -> bool:
        return self.user_state == "speaking" or self.agent_state in ("thinking", "speaking")

    def tick(self, now: float) -> str | None:
        if self.ended:
            return None
        elapsed = now - self.started
        if elapsed >= self.max_s:
            self.ended = True
            return "max_end"
        if not self.wrapped and elapsed >= self.max_s - self.wrap_before_s:
            self.wrapped = True
            return "wrap_up"
        if self.agent_state == "thinking" and self.thinking_since is not None and not self.stall_fired \
                and now - self.thinking_since >= self.think_stall_s:
            self.stall_fired = True
            return "stall"
        if self.unanswered_since is not None and not self.stall_fired and self.agent_state == "listening" \
                and self.user_state != "speaking" and now - self.unanswered_since >= self.stall_s \
                and (self.words or not self.need_words):
            self.stall_fired = True
            self.unanswered_since = None
            return "stall"
        if self.busy:
            return None
        quiet = now - self.quiet_since
        if not self.checked_in and quiet >= self.check_s:
            self.checked_in = True
            self.quiet_since = now          # the wait after asking starts now (and again when the question finishes playing)
            return "still_there"
        if self.checked_in and quiet >= self.hangup_s - self.check_s:
            # quiet_since moved to the end of the "are you still there?", so this is the wait after asking
            self.ended = True
            return "silence_end"
        return None


# ---- fallback lines (pre-recorded, so they play even with text-to-speech down) -----------------------------------

LINES_DIR = os.path.join(os.path.dirname(__file__), "lines")
LINES = {
    # the greeting, if text-to-speech fails before Jessa has said anything (no business name: it's shared by every business)
    "hello": "Hi, thanks for calling. How can I help?",
    # said when one turn failed (speech-to-text, the model or text-to-speech errored or stalled)
    "say_again": "Sorry, I didn't catch that. Could you say that again?",
    # said when the call can't go on (a provider keeps failing): the record is still written
    "tech_problem": "Sorry, I'm having a technical problem on this line. Your call's been logged, and someone will get back to you as soon as they can. Bye for now.",
    # silence cutoff
    "still_there": "Are you still there?",
    "silence_end": "I can't hear anyone, so I'll hang up now. Bye for now.",
    # the maximum call length
    "max_end": "Sorry, I have to let you go now. You'll get a call back to sort out the rest. Bye for now.",
}


def line_path(key: str, model: str | None = None) -> str:
    """lines/<key>.wav (Flash), or lines/<model>/<key>.wav for a v3/v4 voice model (make_lines.py with ELEVEN_MODEL set)."""
    return os.path.join(LINES_DIR, model, f"{key}.wav") if model else os.path.join(LINES_DIR, f"{key}.wav")


def load_line(key: str, model: str | None = None) -> tuple[bytes, int] | None:
    """(16-bit mono PCM, sample rate) of a pre-recorded line, or None if the file is missing."""
    p = line_path(key, model)
    if not os.path.exists(p):
        return None
    with wave.open(p, "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            return None
        return w.readframes(w.getnframes()), w.getframerate()


def load_lines(model: str | None = None) -> dict[str, tuple[bytes, int]]:
    return {k: v for k in LINES if (v := load_line(k, model))}
