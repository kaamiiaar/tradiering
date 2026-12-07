#!/usr/bin/env python
"""Make lines/hold_music.wav: our own on-hold loop for the warm transfer (transfer.py). Original, generated here from
code (no samples, no recordings, nothing downloaded), so the project owns it outright: no APRA AMCOS on-hold licence needed.

  .venv/bin/python scripts/make_hold_music.py            # writes lines/hold_music.wav and prints its loudness

What it is (2026-11-26: "industry standard" hold music): a calm instrumental, no vocals: a soft electric-piano
arpeggio over a slow pad, F - Dm - Bb - C at 72 bpm, 4 bars of 3.3 s = a 13.3 s loop. Phone lines carry about 300 to
3,400 Hz, so everything is band-limited to 280-3,300 Hz (no heavy bass, no sharp highs). Built circularly (every note's
tail wraps to the start, and the filters work on the whole loop as one cycle), so it loops with no seam. Normalised to
-20 LUFS (ITU-R BS.1770 K-weighting, gated), true peaks well under clipping, and saved as 16 kHz mono 16-bit (all the
phone needs; LiveKit resamples it to the call's rate). The fade-in and fade-out happen at play time (transfer.Hold).
"""
import os, sys, wave
import numpy as np

SR = 48000                # synthesis and loudness measurement rate
OUT_SR = 16000
BPM, BARS, BEATS = 72, 4, 4
TARGET_LUFS = -20.0
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "lines", "hold_music.wav")


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


# F major: F - Dm - Bb - C (I vi IV V), voiced in the phone's sweet spot (C4 to G5)
CHORDS = [(53, [65, 69, 72, 77]),     # F:  F4 A4 C5 F5 (root F3 for the pad)
          (50, [62, 65, 69, 74]),     # Dm: D4 F4 A4 D5
          (58, [62, 65, 70, 74]),     # Bb: D4 F4 Bb4 D5 (root Bb3)
          (48, [64, 67, 72, 76])]     # C:  E4 G4 C5 E5


def render() -> np.ndarray:
    beat = 60 / BPM
    bar = beat * BEATS
    n = int(round(bar * BARS * SR))
    out = np.zeros(n)

    def add(start_s: float, x: np.ndarray) -> None:      # circular: a tail past the end wraps to the start
        i = int(round(start_s * SR)) % n
        idx = (np.arange(len(x)) + i) % n
        np.add.at(out, idx, x)

    for b, (root, notes) in enumerate(CHORDS):
        t0 = b * bar
        # pad: the chord tones, slow swell in and out across the bar (overlapping the next bar a little)
        d = bar * 1.25
        t = np.arange(int(d * SR)) / SR
        env = np.sin(np.pi * np.clip(t / d, 0, 1)) ** 2
        for m in [root + 12] + notes[:3]:
            f = hz(m)
            add(t0, 0.06 * env * (np.sin(2 * np.pi * f * t) + 0.25 * np.sin(2 * np.pi * 2 * f * t + 0.3)))
        # electric piano: eighth-note arpeggio up and down the chord, gentle exponential decay
        pattern = [0, 1, 2, 3, 2, 1, 2, 1]
        for k, p in enumerate(pattern):
            f = hz(notes[p])
            d = 1.6
            t = np.arange(int(d * SR)) / SR
            env = (1 - np.exp(-t / 0.004)) * np.exp(-t / 0.45)
            tone = (np.sin(2 * np.pi * f * t) + 0.35 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t / 0.2)
                    + 0.08 * np.sin(2 * np.pi * 3 * f * t) * np.exp(-t / 0.1))
            vel = 0.16 if k % 2 == 0 else 0.12
            add(t0 + k * beat / 2, vel * env * tone)
    return out


def band_limit(x: np.ndarray, lo: float = 280, hi: float = 3300) -> np.ndarray:
    """Circular (FFT) band-pass with smooth edges: the phone band only, and the loop stays seamless."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    mask = 1 / (1 + (lo / np.maximum(f, 1e-9)) ** 8) / (1 + (f / hi) ** 8)
    return np.fft.irfft(X * mask, len(x))


def k_weight(x: np.ndarray) -> np.ndarray:
    """ITU-R BS.1770 K-weighting at 48 kHz (its two published biquads), applied circularly by frequency response."""
    stages = [([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585]),
              ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])]
    w = 2 * np.pi * np.fft.rfftfreq(len(x), 1 / SR) / SR
    z = np.exp(-1j * w)
    H = np.ones_like(z)
    for b, a in stages:
        H *= (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
    return np.fft.irfft(np.fft.rfft(x) * H, len(x))


def lufs(x: np.ndarray) -> float:
    """Integrated loudness (BS.1770-4): 400 ms blocks, 75% overlap, -70 LUFS absolute and -10 LU relative gates."""
    y = k_weight(x)
    blk, hop = int(0.4 * SR), int(0.1 * SR)
    ms = np.array([np.mean(y[i:i + blk] ** 2) for i in range(0, len(y) - blk + 1, hop)])
    lk = -0.691 + 10 * np.log10(np.maximum(ms, 1e-12))
    ms = ms[lk > -70]
    rel = -0.691 + 10 * np.log10(np.mean(ms)) - 10
    ms = ms[(-0.691 + 10 * np.log10(ms)) > rel]
    return float(-0.691 + 10 * np.log10(np.mean(ms)))


def resample(x: np.ndarray, sr_out: int) -> np.ndarray:
    """Band-limited (FFT) resample of a periodic signal: exact for a loop, no aliasing (content is under 3.4 kHz)."""
    n_out = int(round(len(x) * sr_out / SR))
    X = np.fft.rfft(x)
    return np.fft.irfft(X[: n_out // 2 + 1], n_out) * (n_out / len(x))


def main() -> None:
    x = band_limit(render())
    x *= 10 ** ((TARGET_LUFS - lufs(x)) / 20)
    y = resample(x, OUT_SR)
    peak = float(np.max(np.abs(np.concatenate([y, resample(x, OUT_SR * 4)]))))    # 4x oversampled, near the true peak
    if peak > 0.5:
        sys.exit(f"peak {20 * np.log10(peak):.1f} dBFS is too hot")
    pcm = np.clip(np.round(y * 32767), -32768, 32767).astype("<i2")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with wave.open(OUT, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(OUT_SR); w.writeframes(pcm.tobytes())
    seam = abs(float(y[0]) - float(y[-1]))
    print(f"{OUT}: {len(y) / OUT_SR:.1f} s loop, {lufs(x):.1f} LUFS, peak {20 * np.log10(peak):.1f} dBFS, "
          f"seam step {seam:.4f}")


if __name__ == "__main__":
    main()
