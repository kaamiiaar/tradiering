"""Pre-record the fallback lines (callguard.LINES) in Jessa's voice into lines/<key>.wav (24 kHz mono, 16-bit).

  .venv/bin/python tools/make_lines.py            # only the missing ones
  .venv/bin/python tools/make_lines.py --all      # re-record every line (after changing the wording or the voice)
  ELEVEN_MODEL=eleven_v4_turbo .venv/bin/python tools/make_lines.py   # the same lines in the v4 voice, into lines/eleven_v4_turbo/

They're committed, so a call can still say "sorry, technical problem" when text-to-speech itself is down. Uses
ELEVENLABS_API_KEY (env or .env) and the agent's voice (RECEPTIONIST_VOICE, default Vivian).
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import json, os, sys, urllib.request, wave
import callguard

import envfile; envfile.load()

VOICE = os.environ.get("RECEPTIONIST_VOICE", "luVEyhT3CocLZaLBps8v")
MODEL = os.environ.get("ELEVEN_MODEL", "eleven_flash_v2_5")
RATE = 24000


DIALOGUE = MODEL.startswith(("eleven_v3", "eleven_v4"))   # v3/v4: text-to-dialogue, saved to lines/<model>/


def render(text: str) -> bytes:
    if DIALOGUE:
        url = f"https://api.elevenlabs.io/v1/text-to-dialogue?output_format=pcm_{RATE}"
        body = {"model_id": MODEL, "inputs": [{"text": text, "voice_id": VOICE}], "language_code": "en"}
    else:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{VOICE}?output_format=pcm_{RATE}"
        body = {"text": text, "model_id": MODEL}
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"], "content-type": "application/json"})
    return urllib.request.urlopen(req, timeout=30).read()


def main(all_: bool):
    sub = MODEL if DIALOGUE else None
    os.makedirs(os.path.dirname(callguard.line_path("x", sub)), exist_ok=True)
    for key, text in callguard.LINES.items():
        path = callguard.line_path(key, sub)
        if os.path.exists(path) and not all_:
            continue
        pcm = render(text)
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)
        print(f"{key}: {len(pcm) / 2 / RATE:.1f}s -> {path}")


if __name__ == "__main__":
    main("--all" in sys.argv)
