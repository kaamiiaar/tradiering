"""TTS=edge: Microsoft Edge's free read-aloud voice as Jessa's voice, for test calls only (tools/live_test.py, tools/compare.py), so a
latency run costs no ElevenLabs credit. Not for real callers: no SLA, and it renders whole sentences (no word streaming),
so its time to first audio is not ElevenLabs'. Voice: EDGE_AGENT_VOICE (default en-AU-NatashaNeural)."""
import os

import edge_tts
from livekit.agents import APIConnectOptions, tts, utils
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

VOICE = os.environ.get("EDGE_AGENT_VOICE", "en-AU-NatashaNeural")


class EdgeTTS(tts.TTS):
    def __init__(self, voice: str = VOICE):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)
        self.voice = voice

    @property
    def model(self) -> str:
        return "edge-tts"

    @property
    def provider(self) -> str:
        return "microsoft-edge"

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> tts.ChunkedStream:
        return _Stream(tts=self, input_text=text, conn_options=conn_options)


class _Stream(tts.ChunkedStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=24000, num_channels=1, mime_type="audio/mpeg")
        async for chunk in edge_tts.Communicate(self._input_text, self._tts.voice).stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                output_emitter.push(chunk["data"])
        output_emitter.flush()
