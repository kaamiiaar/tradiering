"""Slow phone-number read-backs down for the voice.

A LiveKit `tts_text_transforms` step: any phone number in the receptionist's reply (spoken words like
"oh four one two, three four five, six seven eight", or digits like "0412 345 678") becomes one digit at a
time with a short pause between groups, ElevenLabs SSML style:
    oh, four, one, two <break time="0.35s"/> three, four, five <break time="0.35s"/> six, seven, eight
It only changes what goes to the TTS; the transcript and call record keep the model's original text.
Needs `enable_ssml_parsing=True` on elevenlabs.TTS. Eleven v3/v4 (text-to-dialogue) take no SSML, so for them the groups are
split by "..." instead (phone_numbers_plain; Jessa on eleven_v4_turbo, 2026-11-24). Runs of fewer than MIN_DIGITS digits are left alone
("one sec", "two o'clock").
"""
import re
from collections.abc import AsyncIterable

BREAK = '<break time="0.35s"/>'
PLAIN_BREAK = "..."      # v3/v4: no SSML; an ellipsis gives the pause between groups
MIN_DIGITS = 6
WORDS = {"oh": "0", "zero": "0", "nought": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4",
         "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
SPOKEN = ["oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
MULT = {"double": 2, "triple": 3}
_SENTENCE_END = ".?!"


def _digits_of(word: str):
    """Digits a token stands for, or None if it isn't part of a number. Token has no outer punctuation."""
    w = word.lower()
    if re.fullmatch(r"\d+", w):
        return w
    if w in WORDS:
        return WORDS[w]
    return None


def _group(digits: str) -> list[str]:
    n = len(digits)
    if n == 10 and digits.startswith("04"):
        sizes = [4, 3, 3]
    elif n == 10 and digits[:2] in ("02", "03", "07", "08"):
        sizes = [2, 4, 4]
    elif n == 8:
        sizes = [4, 4]
    else:
        sizes = [3] * (n // 3) + ([n % 3] if n % 3 else [])
    out, i = [], 0
    for s in sizes:
        out.append(digits[i:i + s]); i += s
    return out


def say_number(digits: str, brk: str = BREAK) -> str:
    if len(digits) == 9 and digits[0] == "4":      # a mobile read without its leading zero: always say the "oh"
        digits = "0" + digits
    groups = [", ".join(SPOKEN[int(d)] for d in g) for g in _group(digits)]
    return (f" {brk} " if brk == BREAK else f"{brk} ").join(groups)


def transform_text(text: str, brk: str = BREAK) -> str:
    """Whole-string version (also used by the stream transform on complete runs)."""
    out = _Machine(brk)
    return out.feed(text) + out.flush()


class _Machine:
    """Streaming: pass words straight through, hold back only while inside a possible number."""

    def __init__(self, brk: str = BREAK):
        self.brk = brk
        self.buf = ""      # text not yet processed (always ends in an incomplete word, or is empty)
        self.run = []      # held tokens: (leading_space, word, trailing_punct)
        self.digits = ""
        self.mult = 1

    def _emit_run(self, end_punct: str = "") -> str:
        run, digits = self.run, self.digits
        self.run, self.digits, self.mult = [], "", 1
        if not run:
            return end_punct
        if len(digits) >= MIN_DIGITS:
            return run[0][0] + say_number(digits, self.brk) + (end_punct or run[-1][2])
        if len(run) == 1 and run[0][1] == "000":   # the emergency number, said the Australian way
            return run[0][0] + "triple zero" + run[0][2] + end_punct
        return "".join(sp + w + p for sp, w, p in run) + end_punct

    def _word(self, space: str, raw: str) -> str:
        m = re.fullmatch(r"([^\w']*)(.*?)([^\w']*)", raw)
        pre, core, post = m.group(1), m.group(2), m.group(3)
        lc = core.lower()
        if lc == "triplezero":
            return self._emit_run() + space + pre + "triple zero" + post
        if pre or not core:
            return self._emit_run() + space + raw
        if lc in MULT:
            self.run.append((space, core, ""))
            self.mult = MULT[lc]
            return ""
        if re.fullmatch(r"[\d-]+", core) and re.search(r"\d", core):
            d = re.sub(r"\D", "", core)
        else:
            d = _digits_of(core)
        if d is None or (lc == "o" and not self.run):
            return self._emit_run() + space + raw
        self.digits += d * self.mult
        self.mult = 1
        ends = any(c in post for c in _SENTENCE_END)
        self.run.append((space, core, "" if ends else post))
        return self._emit_run(post) if ends else ""

    def _drain(self, final: bool) -> str:
        out, pos = "", 0
        for m in re.finditer(r"(\s*)(\S+)", self.buf):
            if m.end() == len(self.buf) and not final:
                break   # last word may be incomplete
            out += self._word(m.group(1), m.group(2))
            pos = m.end()
        self.buf = self.buf[pos:]
        return out

    def feed(self, chunk: str) -> str:
        self.buf += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        out = self._drain(final=True)
        return out + self._emit_run() + self.buf   # buf is only trailing whitespace here


async def phone_numbers_slowly(text: AsyncIterable[str], brk: str = BREAK) -> AsyncIterable[str]:
    """The `tts_text_transforms` entry."""
    mach = _Machine(brk)
    async for chunk in text:
        out = mach.feed(chunk)
        if out:
            yield out
    out = mach.flush()
    if out:
        yield out


async def phone_numbers_plain(text: AsyncIterable[str]) -> AsyncIterable[str]:
    """The same for Eleven v3/v4 (no SSML): groups split by "..."."""
    async for out in phone_numbers_slowly(text, PLAIN_BREAK):
        yield out
