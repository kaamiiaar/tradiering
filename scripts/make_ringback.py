"""lines/ringback_au.wav: the Australian ringback tone the caller hears while Jessa rings the owner for a transfer
(2026-11-26: a normal phone ring instead of hold music for a short transfer; Retell's default is a ringtone too).
400 Hz + 450 Hz together (the standard Australian ring tone), cadence 0.4 s on, 0.2 s off, 0.4 s on, 2.0 s off, one 3 s
cycle that loops. Generated here, so no licence is needed. 16 kHz mono 16-bit, each tone about -19 dBFS, 5 ms ramps."""
import os
import numpy as np
import wave

SR = 16000


def burst(seconds: float) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    x = 0.11 * np.sin(2 * np.pi * 400 * t) + 0.11 * np.sin(2 * np.pi * 450 * t)
    ramp = int(SR * 0.005)
    env = np.ones_like(x)
    env[:ramp] = np.linspace(0, 1, ramp)
    env[-ramp:] = np.linspace(1, 0, ramp)
    return x * env


def gap(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds))


cycle = np.concatenate([burst(0.4), gap(0.2), burst(0.4), gap(2.0)])
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lines", "ringback_au.wav")
with wave.open(out, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes((np.clip(cycle, -1, 1) * 32767).astype("<i2").tobytes())
print(out, f"{len(cycle) / SR:.1f}s")
