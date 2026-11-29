#!/usr/bin/env python3
"""
Probe 1 of 4: is the audio the right shape?

Checks the file you are about to feed the app (or generates one to use), because a
wrong sample rate, a stereo file or a 24-bit wav is the most common reason "nothing
transcribes" while everything else looks fine.

    python check_audio.py                       # generate samples/test-speech.wav and check it
    python check_audio.py --file my-recording.wav
    python check_audio.py --seconds 30          # longer generated sample

No keys, no network, no microphone.
"""

from __future__ import annotations

import argparse
import math
import sys
import wave
from pathlib import Path

import diaglib
from diaglib import Report


def make_sample(path, seconds, rate=16000, channels=1):
    """A wav with speech-like bursts, so the probes have something to stream."""
    path.parent.mkdir(parents=True, exist_ok=True)
    import random

    random.seed(5)
    total = int(rate * seconds)
    frames = bytearray()
    for index in range(total):
        envelope = 0.5 + 0.5 * math.sin(2 * math.pi * 0.6 * index / rate)
        tone = math.sin(2 * math.pi * 220 * index / rate) * 0.4
        noise = random.uniform(-0.15, 0.15)
        value = (tone + noise) * envelope * 0.5
        sample = int(max(-1.0, min(1.0, value)) * 32767)
        for _ in range(channels):
            frames += sample.to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))
    return path


def describe(path):
    with wave.open(str(path), "rb") as handle:
        return {
            "channels": handle.getnchannels(),
            "width": handle.getsampwidth(),
            "rate": handle.getframerate(),
            "frames": handle.getnframes(),
        }


def main():
    parser = argparse.ArgumentParser(description="Check an audio file")
    parser.add_argument("--file", help="wav to check; omit to generate a sample")
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--out", default=str(diaglib.HERE / "samples" / "test-speech.wav"))
    args = parser.parse_args()

    report = Report("Querly Live - probe 1: audio shape")

    if args.file:
        path = Path(args.file)
        if not path.is_file():
            report.check("the file exists", False, str(path))
            return report.finish()
        report.note("checking %s" % path)
    else:
        path = make_sample(Path(args.out), args.seconds)
        report.note("generated %s (%.0f s of speech-like audio)" % (path, args.seconds))

    info = describe(path)
    report.line("  file:     %s" % path)
    report.line("  format:   %d Hz, %d channel(s), %d-bit"
                % (info["rate"], info["channels"], info["width"] * 8))
    report.line("  length:   %.1f s" % (info["frames"] / float(info["rate"])))
    report.line("")

    report.check("it is a 16-bit wav (the only format the probes accept)",
                 info["width"] == 2, "found %d-bit" % (info["width"] * 8))
    report.check("it has audio in it", info["frames"] > info["rate"] // 2,
                 "%.2f s is too short to transcribe" % (info["frames"] / float(info["rate"])))

    try:
        pcm, seconds = diaglib.read_wav_pcm(path)
    except Exception as exc:
        report.check("it can be read as 16 kHz mono", False, str(exc))
        return report.finish()

    report.check("it converts to 16 kHz mono", True)
    report.note("converted: %d bytes = %.2f s at 16 kHz" % (len(pcm), seconds))
    report.check("the duration survives the conversion",
                 abs(seconds - info["frames"] / float(info["rate"])) < 0.25,
                 "%.2f s in, %.2f s out" % (info["frames"] / float(info["rate"]), seconds))

    # loudness: a silent or clipped file will transcribe badly and look like a bug
    samples = memoryview(pcm).cast("h")
    peak = max(abs(s) for s in samples[:diaglib.SAMPLE_RATE * 10]) or 1
    rms = math.sqrt(sum(s * s for s in samples[:diaglib.SAMPLE_RATE * 10]) /
                    max(1, len(samples[:diaglib.SAMPLE_RATE * 10])))
    report.line("  peak:     %d / 32767 (%.0f%%)" % (peak, 100.0 * peak / 32767))
    report.line("  rms:      %.0f" % rms)
    report.check("it is not silent", rms > 200, "rms %.0f is near-silent" % rms)
    report.check("it is not clipped", peak < 32700, "peak is at full scale")

    frame_sizes = {len(chunk) for chunk in diaglib.frames(pcm)}
    report.check("it splits into 50 ms frames (1600 bytes)",
                 frame_sizes == {diaglib.FRAME_BYTES}, frame_sizes)
    report.check("the frames cover the whole file",
                 len(list(diaglib.frames(pcm))) * diaglib.FRAME_BYTES >= len(pcm), "short")

    report.line("")
    report.note("use this file with the other probes: --file %s" % path)
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
