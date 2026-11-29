#!/usr/bin/env python3
"""
Probe 2 of 4: is transcription fast enough, and does text appear while speaking?

Talks to Sarvam directly, without the app and without a browser, so a bad result here
points at the speech-to-text leg only. It streams at real-time speed and prints each
partial as it lands, with how many seconds of audio had been sent when it arrived.

    python check_transcription.py                     # generate speech, then transcribe it
    python check_transcription.py --file meeting.wav
    python check_transcription.py --tts "haan bhai kal meeting hai"
    python check_transcription.py --mock              # no key, no credits
    python check_transcription.py --speed 4           # faster than real time

Needs SARVAM_API_KEY in .env (except with --mock).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time

import diaglib
from diaglib import Report

FIRST_WORD_BUDGET = 2.0      # seconds of audio before the first partial is late
FINAL_BUDGET = 3.0           # seconds after the last audio before the final is late


async def run(report, pcm, seconds, speed, show_partials):
    import app as app_module
    import websockets

    cfg = {"language_code": "hi-IN", "model": "saaras:v3-realtime",
           "stream_type": "fast", "mode": "translit", "threshold": 0.3,
           "silence_ms": 400}
    url = app_module.build_url(cfg)
    report.note("connecting to %s" % url.split("?")[0])
    started = time.time()
    socket = await app_module.open_socket(url, (diaglib.os.environ.get("SARVAM_API_KEY")
                                                or "").strip())
    report.check("connected to the speech-to-text service", True)
    report.note("handshake %.0f ms" % ((time.time() - started) * 1000))

    events = []
    finished = asyncio.Event()

    async def reader():
        try:
            async for raw in socket:
                event = json.loads(raw)
                events.append((time.time(), event))
                kind = event.get("event")
                if kind == "transcript.partial" and show_partials:
                    sent = time.time() - send_start[0]
                    print("    [%5.2fs] %s" % (sent, (event.get("text") or "")[:70]),
                          flush=True)
                elif kind == "transcript.final":
                    sent = time.time() - send_start[0]
                    print("    [%5.2fs] FINAL: %s"
                          % (sent, (event.get("text") or "")[:90]), flush=True)
                elif kind == "error":
                    print("    ERROR: %s" % event.get("message"), flush=True)
                    finished.set()
        except Exception:
            pass

    send_start = [0.0]
    reader_task = asyncio.create_task(reader())
    await asyncio.sleep(0.2)

    report.line("\n  streaming %.1f s at %.1fx speed" % (seconds, speed))
    send_start[0] = time.time()
    delay = 1.0 / max(0.1, speed)
    for chunk in diaglib.frames(pcm):
        await socket.send(json.dumps({"event": "audio_input",
                                      "audio": base64.b64encode(chunk).decode()}))
        await asyncio.sleep(delay * diaglib.FRAME_BYTES / diaglib.BYTES_PER_SECOND)
    last_audio = time.time()
    sent_seconds = seconds

    await socket.send(json.dumps({"event": "end"}))
    deadline = time.time() + 8
    while time.time() < deadline:
        if any(e.get("event") == "transcript.final" for _, e in events):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    reader_task.cancel()
    try:
        await socket.close()
    except Exception:
        pass

    partials = [(t, e) for t, e in events if e.get("event") == "transcript.partial"
                and e.get("text")]
    finals = [(t, e) for t, e in events if e.get("event") == "transcript.final"
              and e.get("text")]

    report.line("")
    report.check("partial transcripts arrived", len(partials) > 0,
                 "got none - check the key and the audio")
    report.check("final transcripts arrived", len(finals) > 0, "got none")

    if partials:
        first_at = partials[0][0] - send_start[0]
        report.check("the first word appeared within %.0f s of audio" % FIRST_WORD_BUDGET,
                     first_at <= FIRST_WORD_BUDGET,
                     "took %.2f s of audio" % first_at)
        report.note("first partial after %.2f s of audio (%d partials total)"
                    % (first_at, len(partials)))
    if finals:
        final_at = finals[-1][0] - last_audio
        report.check("the last line finalised within %.0f s of you stopping"
                     % FINAL_BUDGET, final_at <= FINAL_BUDGET,
                     "took %.2f s" % final_at)
        report.note("final %.2f s after the last audio" % final_at)
        report.line("\n  transcript:")
        for _, event in finals:
            report.line("    %s" % (event.get("text") or ""))
        report.check("the transcript has real words in it",
                     len(" ".join(e.get("text") or "" for _, e in finals).split()) >= 3,
                     "too few words - is the audio silent?")
    return report


async def main_async(args, report):
    if args.mock:
        async with diaglib.FakeStack():
            pcm = diaglib.speechish_pcm(min(args.seconds, 9))
            report.note("--mock: using the local fake service, no key needed")
            return await run(report, pcm, len(pcm) / float(diaglib.BYTES_PER_SECOND),
                             args.speed, args.partials)

    if args.file:
        pcm, seconds = diaglib.read_wav_pcm(args.file)
    elif args.tts:
        report.note("generating speech with Sarvam TTS...")
        pcm, seconds = diaglib.tts_pcm(args.tts)
    else:
        report.note("no --file or --tts given, generating a sample with check_audio.py")
        import check_audio
        path = check_audio.make_sample(diaglib.HERE / "samples" / "test-speech.wav",
                                       args.seconds)
        pcm, seconds = diaglib.read_wav_pcm(path)
    report.note("audio: %.1f s" % seconds)
    return await run(report, pcm, seconds, args.speed, args.partials)


def main():
    parser = argparse.ArgumentParser(description="Check the transcription leg")
    parser.add_argument("--file", help="wav to stream")
    parser.add_argument("--tts", help="text to speak with Sarvam TTS, then transcribe")
    parser.add_argument("--seconds", type=float, default=10.0,
                        help="length of the generated sample when no file is given")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="streaming speed (1 = real time)")
    parser.add_argument("--mock", action="store_true", help="use local fakes, no key")
    parser.add_argument("--no-partials", dest="partials", action="store_false",
                        help="do not print every partial")
    args = parser.parse_args()

    diaglib.load_env()
    report = Report("Querly Live - probe 2: transcription")
    if not args.mock:
        keys = diaglib.keys_present()
        if not keys["sarvam"]:
            report.check("SARVAM_API_KEY is set", False,
                         "put it in .env, or run with --mock")
            return report.finish()
        report.check("SARVAM_API_KEY is set", True)
    asyncio.run(main_async(args, report))
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
