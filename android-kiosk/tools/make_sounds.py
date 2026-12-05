"""Synthesise the kiosk's alert sounds (and the desktop's help ring) as small WAV files.

Run from the repository root:  python android-kiosk/tools/make_sounds.py
No samples are used: every sound is a few decaying sine partials, so the
files are ours to ship. Sites replace any of them on the kiosk (setup -> Voice
and sounds -> Import) without rebuilding the app.
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

RATE = 22050
ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "android-kiosk" / "app" / "src" / "main" / "res" / "raw"
DESKTOP = ROOT / "app" / "assets"


def note(freq: float, length: float, *, decay: float = 6.0, partials=((1, 1.0), (2, 0.35), (3, 0.12)), attack=0.006):
    n = int(RATE * length)
    out = []
    for i in range(n):
        t = i / RATE
        env = min(1.0, t / attack) * math.exp(-decay * t)
        out.append(env * sum(a * math.sin(2 * math.pi * freq * k * t) for k, a in partials))
    return out


def silence(length: float):
    return [0.0] * int(RATE * length)


def mix(*parts):
    """Lay parts end to end, each as (start_seconds, samples)."""
    end = max(int(start * RATE) + len(s) for start, s in parts)
    buf = [0.0] * end
    for start, samples in parts:
        offset = int(start * RATE)
        for i, v in enumerate(samples):
            buf[offset + i] += v
    return buf


def write(path: Path, samples, volume=0.6):
    peak = max(abs(v) for v in samples) or 1.0
    scale = volume * 32767 / peak
    fade = int(0.01 * RATE)
    for i in range(1, fade + 1):          # no click at the end
        samples[-i] *= i / fade
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(v * scale)) for v in samples))
    print(f"{path.relative_to(ROOT)}  {path.stat().st_size:,} bytes")


C5, E5, G5, A5, C6, E6, G4, D5, A4 = 523.25, 659.25, 783.99, 880.0, 1046.5, 1318.5, 392.0, 587.33, 440.0
BELL = ((1, 1.0), (2.76, 0.25), (5.4, 0.08))


def main():
    # A soft tick for every press.
    write(RAW / "tap.wav", note(1800, 0.05, decay=90, partials=((1, 1.0),)), volume=0.35)
    # A note was taken into the box: bright and short.
    write(RAW / "note.wav", mix((0, note(E6, 0.18, decay=18)), (0.07, note(G5 * 2, 0.25, decay=14))), volume=0.5)
    # Paid: a rising arpeggio.
    write(RAW / "success.wav", mix((0, note(C5, 0.5, decay=6)), (0.11, note(E5, 0.5, decay=6)),
                                   (0.22, note(G5, 0.5, decay=6)), (0.33, note(C6, 0.8, decay=4))), volume=0.55)
    # Something needs attention: two falling low tones, not alarming.
    write(RAW / "error.wav", mix((0, note(A4, 0.3, decay=8, partials=((1, 1.0), (3, 0.2)))),
                                 (0.22, note(G4 * 0.9, 0.45, decay=7, partials=((1, 1.0), (3, 0.2))))), volume=0.55)
    # A ticket was found / please look at the screen.
    write(RAW / "attention.wav", mix((0, note(G5, 0.35, decay=9, partials=BELL)), (0.13, note(C6, 0.5, decay=7, partials=BELL))), volume=0.5)
    # Help was sent.
    write(RAW / "help.wav", mix((0, note(E5, 0.6, decay=5, partials=BELL)), (0.3, note(C5, 0.9, decay=4, partials=BELL))), volume=0.55)
    # The desktop's ring for a kiosk help call: ding-dong twice.
    ring = mix((0, note(E5, 0.6, decay=4, partials=BELL)), (0.32, note(C5, 0.8, decay=3.5, partials=BELL)),
               (1.1, note(E5, 0.6, decay=4, partials=BELL)), (1.42, note(C5, 1.0, decay=3, partials=BELL)))
    write(DESKTOP / "kiosk-help.wav", ring, volume=0.7)


if __name__ == "__main__":
    main()
