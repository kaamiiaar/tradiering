"""Turn detector pre-roll gate (2026-11-26, EOT_GATE=1; off by default).

Why: LiveKit's cloud turn detector (inference.TurnDetector v1) is sent ALL the caller's audio since its last flush, and the
flush only happens when a turn is committed. On a phone call that stretch also holds everything while Jessa thinks and
talks and the caller waits, 4 to 13 s (median about 7 s on the 2026-11-26 calls), and the detector scores the turn's end
much lower when a long quiet stretch sits in front of it: the same clips scored 0.93 median with nothing in front, 0.70 with
5 s of silence, lower with more. turn_samples (the turn length the client sends)
doesn't help: the model reads the audio itself. Low scores push most live turns to the 2.5 s max wait.

What: the detector stream is held closed between turns. While closed, the caller's frames go into a short ring (the last
EOT_GATE_PREROLL_S seconds, default 0.5) instead of to the detector. When the user turn starts (LiveKit's on_start_of_turn,
from the VAD's start of speech, already back-dated to the first word) or a prediction is asked for, the ring is sent first
and the gate opens, so the detector sees the caller's turn with a short lead-in, as in LiveKit's own replay. The gate
closes again at every flush (turn committed, turn cleared). STT, VAD and the interruption detector are untouched: only the
turn detector's copy of the audio is gated.

Edge: when a turn is committed while the caller is still mid-speech and no new VAD start comes, the ring gives the detector
only the last pre-roll of that speech (today it gets all of it). The ring is long enough for the VAD's start-of-speech
delay (about 0.1 to 0.3 s), so a turn's first word is never cut.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import os

from livekit import rtc
from livekit.agents import inference

log = logging.getLogger("receptionist.eot_gate")


def on() -> bool:
    return os.environ.get("EOT_GATE", "").strip().lower() in ("1", "on", "true", "yes")


def preroll_s() -> float:
    try:
        return max(0.1, float(os.environ.get("EOT_GATE_PREROLL_S", "") or 0.5))
    except ValueError:
        return 0.5


class GatedStream:
    """Wraps a turn detector stream (LiveKit's _StreamingTurnDetectorStream protocol); everything but the audio passes
    straight through. The protocol is checked with isinstance on its members, so each is spelled out here."""

    def __init__(self, inner, preroll: float):
        self._inner = inner
        self._preroll = preroll
        self._open = False
        self._ring: collections.deque[rtc.AudioFrame] = collections.deque()
        self._ring_s = 0.0

    # ---- the audio gate
    def push_audio(self, frame: rtc.AudioFrame) -> None:
        if self._open:
            self._inner.push_audio(frame)
            return
        self._ring.append(frame)
        self._ring_s += frame.samples_per_channel / frame.sample_rate
        while self._ring and self._ring_s - self._ring[0].samples_per_channel / self._ring[0].sample_rate >= self._preroll - 1e-6:
            old = self._ring.popleft()
            self._ring_s -= old.samples_per_channel / old.sample_rate

    def _release(self, why: str) -> None:
        if self._open:
            return
        log.debug("eot gate open (%s, %.2f s pre-roll)", why, self._ring_s)
        self._open = True
        while self._ring:
            self._inner.push_audio(self._ring.popleft())
        self._ring_s = 0.0

    def on_start_of_turn(self, started_at: float) -> None:
        self._release("turn start")           # the pre-roll first, so the turn length counts it
        self._inner.on_start_of_turn(started_at)

    def predict(self, chat_ctx=None) -> asyncio.Future:
        self._release("prediction")           # a turn that opened without a VAD start still gets its audio
        return self._inner.predict(chat_ctx)

    def flush(self, reason: str | None = None) -> None:
        log.debug("eot gate closed (%s)", reason)
        self._inner.flush(reason)
        self._open = False
        self._ring.clear()
        self._ring_s = 0.0

    # ---- passed through
    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def provider(self) -> str:
        return self._inner.provider

    @property
    def is_fallback(self) -> bool:
        return self._inner.is_fallback

    @property
    def is_degraded(self) -> bool:
        return getattr(self._inner, "is_degraded", False)

    @property
    def prediction_timeout(self) -> float:
        return self._inner.prediction_timeout

    async def unlikely_threshold(self, language):
        return await self._inner.unlikely_threshold(language)

    async def backchannel_threshold(self, language):
        return await self._inner.backchannel_threshold(language)

    async def supports_language(self, language) -> bool:
        return await self._inner.supports_language(language)

    def cancel_inference(self, *, timed_out: bool = False) -> None:
        self._inner.cancel_inference(timed_out=timed_out)

    def end_input(self) -> None:
        self._inner.end_input()

    async def aclose(self) -> None:
        self._ring.clear()
        await self._inner.aclose()


class GatedTurnDetector(inference.TurnDetector):
    """inference.TurnDetector whose streams are gated (GatedStream)."""

    def __init__(self, *args, preroll: float | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._preroll = preroll if preroll is not None else preroll_s()

    def stream(self, **kwargs):
        return GatedStream(super().stream(**kwargs), self._preroll)
