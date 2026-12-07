"""Small audio helpers shared by the offline simulations and tests: read and write 16-bit mono wav, decode an mp3 to PCM,
slice PCM into 20 ms LiveKit frames, and find the edge-tts binary (the free voice the AI test caller uses)."""
import os, shutil, wave


def edge_bin() -> str:
    import sys
    for p in (os.environ.get("EDGE_TTS_BIN", ""), os.path.join(os.path.dirname(sys.executable), "edge-tts"),   # the venv's (requirements.txt)
              shutil.which("edge-tts") or "", os.path.expanduser("~/.local/bin/edge-tts")):
        if p and os.path.exists(p):
            return p
    return ""


def decode(mp3: str, rate: int) -> bytes:
    import av
    out = bytearray()
    with av.open(mp3) as f:
        rs = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in f.decode(audio=0):
            for r in rs.resample(frame):
                out += bytes(r.planes[0])[: r.samples * 2]
        for r in rs.resample(None):
            out += bytes(r.planes[0])[: r.samples * 2]
    return bytes(out)


def write_wav(path: str, pcm: bytes, rate: int) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    os.replace(tmp, path)


def read_wav(path: str) -> tuple[bytes, int]:
    with wave.open(path, "rb") as w:
        return w.readframes(w.getnframes()), w.getframerate()



def frames(pcm: bytes, rate: int, ms: int = 20):
    from livekit import rtc
    n = rate * ms // 1000
    step = n * 2
    for i in range(0, len(pcm), step):
        chunk = pcm[i:i + step]
        if len(chunk) < step:
            chunk += b"\0" * (step - len(chunk))
        yield rtc.AudioFrame(chunk, rate, 1, n)

