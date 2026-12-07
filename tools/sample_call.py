"""Make a sample call recording without a phone line.

A text model plays the caller (ElevenLabs "Steve" voice). The receptionist is either
  - pipeline (default): Gemini text model thinks, ElevenLabs "Vivian" (Australian) speaks
  - realtime (--realtime): Gemini Live speaks directly with a stock Google voice
Output: out/<name>.wav plus a transcript.

  .venv/bin/python tools/sample_call.py "<what the caller wants>" <name> [--realtime --voice Kore]
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import asyncio, os, wave, json, argparse, urllib.request, base64
from google import genai
from google.genai import types
from prompt import DEMO_BUSINESS, build_prompt

LIVE_MODEL = os.environ.get("LIVE_MODEL", "gemini-3.8-live")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemini-3.8-flash")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-realtime-2.1")
CALLER_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"]
CALLER_VOICE = "aGkVQvWUZi16EH8aZJvT"        # ElevenLabs "Steve - Australian Male"
RECEPTIONIST_VOICE = os.environ.get("RECEPTIONIST_VOICE", "luVEyhT3CocLZaLBps8v")  # ElevenLabs "Vivian" (Australian)
RATE = 24000
OPEN = "(The phone rings and you pick up. Greet the caller.)"


def env():
    import envfile; envfile.load()


# Calmer delivery for the receptionist: higher stability, no style exaggeration.
CALM = {"stability": 0.7, "similarity_boost": 0.75, "style": 0.0, "use_speaker_boost": True}


def eleven(text: str, voice: str, settings: dict | None = None) -> bytes:
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_24000",
        data=json.dumps({"text": text, "model_id": "eleven_flash_v2_5", **({"voice_settings": settings} if settings else {})}).encode(),
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"], "content-type": "application/json"})
    return urllib.request.urlopen(req).read()


def silence(sec: float) -> bytes:
    return b"\0\0" * int(RATE * sec)


async def ask(client, models, contents, system) -> str:
    """Try each model in turn (the free tier often answers 429/503)."""
    for i, m in enumerate(models):
        try:
            r = await client.aio.models.generate_content(model=m, contents=contents,
                                                         config=types.GenerateContentConfig(system_instruction=system))
            return (r.text or "").strip()
        except Exception as e:
            if i == len(models) - 1: raise
            print(f"  ({m} failed: {str(e)[:60]}; trying next)", flush=True)
            await asyncio.sleep(2)


class Pipeline:
    """Text model + ElevenLabs voice: the receptionist as a chat."""
    def __init__(self, client):
        self.client, self.history = client, []

    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass

    async def reply(self, caller_line: str) -> tuple[str, bytes]:
        self.history.append(types.Content(role="user", parts=[types.Part(text=caller_line)]))
        said = await ask(self.client, [LLM_MODEL] + [m for m in CALLER_MODELS if m != LLM_MODEL],
                         self.history, build_prompt(DEMO_BUSINESS))
        self.history.append(types.Content(role="model", parts=[types.Part(text=said)]))
        return said, eleven(said, RECEPTIONIST_VOICE, CALM)


class OpenAIRealtime:
    """OpenAI's speech-to-speech model (gpt-realtime) speaking directly."""
    def __init__(self, voice, eleven_voice=None):
        """voice: an OpenAI voice name, or with eleven_voice set, OpenAI replies in text and ElevenLabs speaks."""
        from openai import AsyncOpenAI
        self.client, self.voice, self.eleven_voice = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"]), voice, eleven_voice

    async def __aenter__(self):
        self.cm = self.client.realtime.connect(model=OPENAI_MODEL)
        self.s = await self.cm.__aenter__()
        if self.eleven_voice:
            sess = {"type": "realtime", "instructions": build_prompt(DEMO_BUSINESS), "output_modalities": ["text"]}
        else:
            sess = {"type": "realtime", "instructions": build_prompt(DEMO_BUSINESS), "output_modalities": ["audio"],
                    "audio": {"output": {"voice": self.voice, "format": {"type": "audio/pcm", "rate": 24000}}}}
        await self.s.session.update(session=sess)
        return self

    async def __aexit__(self, *a): await self.cm.__aexit__(*a)

    async def reply(self, caller_line: str) -> tuple[str, bytes]:
        await self.s.conversation.item.create(item={"type": "message", "role": "user",
                                                    "content": [{"type": "input_text", "text": caller_line}]})
        await self.s.response.create()
        said, chunk = "", bytearray()
        async for ev in self.s:
            t = ev.type
            if t in ("response.output_audio.delta", "response.audio.delta"):
                chunk += base64.b64decode(ev.delta)
            elif t in ("response.output_audio_transcript.delta", "response.audio_transcript.delta",
                       "response.output_text.delta", "response.text.delta"):
                said += ev.delta
            elif t == "error":
                raise RuntimeError(str(ev.error))
            elif t == "response.done":
                break
        if self.eleven_voice:
            chunk = bytearray(eleven(said.strip(), self.eleven_voice, CALM))
        return said.strip(), bytes(chunk)


class Realtime:
    """Gemini Live speaking directly."""
    def __init__(self, client, voice):
        self.client, self.voice = client, voice

    async def __aenter__(self):
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"], system_instruction=build_prompt(DEMO_BUSINESS),
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))),
            output_audio_transcription=types.AudioTranscriptionConfig())
        self.cm = self.client.aio.live.connect(model=LIVE_MODEL, config=cfg)
        self.s = await self.cm.__aenter__()
        return self

    async def __aexit__(self, *a): await self.cm.__aexit__(*a)

    async def reply(self, caller_line: str) -> tuple[str, bytes]:
        await self.s.send_realtime_input(text=caller_line)
        said, chunk = "", bytearray()
        async for m in self.s.receive():
            sc = m.server_content
            if sc and sc.model_turn:
                for p in sc.model_turn.parts:
                    if p.inline_data: chunk += p.inline_data.data
            if sc and sc.output_transcription and sc.output_transcription.text:
                said += sc.output_transcription.text
            if sc and sc.turn_complete: break
        return said.strip(), bytes(chunk)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario"); ap.add_argument("name")
    ap.add_argument("--realtime", action="store_true"); ap.add_argument("--voice", default="Kore")
    ap.add_argument("--openai", metavar="VOICE", help="OpenAI gpt-realtime with this voice (e.g. marin, cedar)")
    ap.add_argument("--openai-eleven", metavar="VOICE_ID", help="OpenAI gpt-realtime thinks in text, this ElevenLabs voice speaks")
    a = ap.parse_args()
    env()
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    caller_sys = (f"You are a caller ringing a plumber. Situation: {a.scenario}. Reply with ONLY your next spoken line, "
                  "short and natural Australian speech. Give details when asked (you are a man: make up a plausible male first name, never Dave; a suburb in "
                  "Melbourne; and mobile 0412 345 678). When the receptionist has said goodbye or everything is sorted, reply with exactly END.")
    audio, transcript = bytearray(), []
    agent = OpenAIRealtime(None, a.openai_eleven) if a.openai_eleven else OpenAIRealtime(a.openai) if a.openai else Realtime(client, a.voice) if a.realtime else Pipeline(client)
    async with agent:
        line = OPEN
        for turn in range(14):
            said, chunk = await agent.reply(line)
            audio += chunk + silence(0.4)
            transcript.append(("Receptionist", said))
            print("R:", said, flush=True)
            hist = "\n".join(f"{w}: {t}" for w, t in transcript)
            line = await ask(client, CALLER_MODELS, hist, caller_sys)
            if line.startswith("END"): break
            print("C:", line, flush=True)
            transcript.append(("Caller", line))
            audio += eleven(line, CALLER_VOICE) + silence(0.4)
    os.makedirs("out", exist_ok=True)
    with wave.open(f"out/{a.name}.wav", "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(audio))
    open(f"out/{a.name}.txt", "w").write("\n".join(f"{w}: {t}" for w, t in transcript) + "\n")
    print("saved", f"out/{a.name}.wav")


asyncio.run(main())
