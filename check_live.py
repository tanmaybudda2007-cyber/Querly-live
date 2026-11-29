#!/usr/bin/env python3
"""
Probe 4 of 4: the whole thing, live.

Starts the real app, streams audio into it exactly the way the browser does (50 ms
frames), and prints every event as it lands: partials, finals, notes, fact checks. Then
it prints a summary with the numbers that decide whether it feels live.

    python check_live.py                      # 20 s generated sample, everything on
    python check_live.py --file meeting.wav --speed 1
    python check_live.py --tts "haan bhai kal meeting hai, Canada ka study permit check karo"
    python check_live.py --mock               # no keys, no credits
    python check_live.py --no-checks          # transcription and notes only

Needs SARVAM_API_KEY, plus TAVILY_API_KEY for the fact checks (except with --mock).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

import diaglib
from diaglib import Report

FIRST_WORD_BUDGET = 2.5
FINAL_BUDGET = 3.0


def clock(seconds):
    return "%02d:%04.1f" % (int(seconds) // 60, seconds % 60)


async def run(report, pcm, seconds, speed, notes_on, checks_on):
    import websockets

    server, task, port = await diaglib.start_app()
    report.note("app started on port %d" % port)
    events = []
    try:
        async with websockets.connect("ws://127.0.0.1:%d/ws" % port,
                                      max_size=2 ** 22) as socket:
            await socket.send(json.dumps({
                "type": "start",
                "language_code": "hi-IN",
                "mode": "translit",
                "stream_type": "fast",
                "llm": {"enabled": notes_on, "update_every": 6},
                "web": {"enabled": checks_on, "check_every": 8},
            }))
            start = time.time()

            async def reader():
                try:
                    while True:
                        message = json.loads(await socket.recv())
                        events.append((time.time() - start, message))
                        show(message, time.time() - start)
                except Exception:
                    pass

            last_partial = {"at": -1.0}

            def show(message, at):
                kind = message.get("type")
                if kind == "partial":
                    text = (message.get("text") or "").strip()
                    # partials arrive many times a second: print about one a second
                    if text and at - last_partial["at"] > 1.0:
                        last_partial["at"] = at
                        report.line("  %s  ..    %s" % (clock(at), text[:72]))
                elif kind == "final":
                    report.line("  %s  LINE  %s" % (clock(at),
                                                    (message.get("text") or "")[:80]))
                elif kind == "notes":
                    body = message.get("notes") or {}
                    report.line("  %s  NOTES %s" % (clock(at), (body.get("topic") or "")[:70]))
                elif kind == "checks":
                    for item in message.get("items") or []:
                        report.line("  %s  CHECK %s -> %s"
                                    % (clock(at), (item.get("claim") or "")[:52],
                                       (item.get("category") or item.get("verdict")
                                        or "").upper()))
                elif kind in ("error", "notes_error", "lookup_error"):
                    report.line("  %s  !!    %s" % (clock(at),
                                                    (message.get("message") or "")[:80]))

            reader_task = asyncio.create_task(reader())
            while not any(m.get("type") in ("started", "error") for _, m in events):
                await asyncio.sleep(0.02)
            if events and events[-1][1].get("type") == "error":
                report.check("the session started", False, events[-1][1].get("message"))
                reader_task.cancel()
                return report
            started = events[-1][1]
            report.check("the session started", True)
            report.note("notes: %s   checks: %s"
                        % ("on" if started.get("notes") else "off",
                           "on" if started.get("checks") else "off"))
            if checks_on and not started.get("checks"):
                report.note("checks are off - is TAVILY_API_KEY set?")

            report.line("\n  streaming %.1f s at %.1fx speed\n" % (seconds, speed))
            audio_start = time.time() - start
            pause = diaglib.FRAME_BYTES / float(diaglib.BYTES_PER_SECOND) / max(0.1, speed)
            for chunk in diaglib.frames(pcm):
                await socket.send(chunk)
                await asyncio.sleep(pause)
            last_audio = time.time()
            audio_end = last_audio - start

            # give the tail (final line, notes, checks) time to land
            await asyncio.sleep(max(3.0, 6.0 / max(0.1, speed)))
            await socket.send(json.dumps({"type": "stop"}))
            stop_at = time.time() - start
            deadline = time.time() + 10
            extended = False
            while time.time() < deadline:
                closed = [m for _, m in events if m.get("type") == "closed"]
                if closed and not closed[0].get("final_checks"):
                    break
                if closed and not extended:
                    # what was said since the last cycle is checked after stop: wait
                    # for that too, once, for at most 20 s more
                    deadline, extended = time.time() + 20, True
                if any(m.get("type") == "final_checks_done" for _, m in events):
                    break
                await asyncio.sleep(0.05)
            reader_task.cancel()
    finally:
        await diaglib.stop_app(server, task)
    wall = time.time() - start

    partials = [m for _, m in events if m.get("type") == "partial" and m.get("text")]
    finals = [(t, m) for t, m in events if m.get("type") == "final" and m.get("text")]
    notes = [m for _, m in events if m.get("type") == "notes"]
    checks = [item for _, m in events if m.get("type") == "checks"
              for item in (m.get("items") or [])]
    errors = [m for _, m in events if m.get("type") in ("error", "notes_error")]

    report.line("\n  summary")
    report.line("  " + "-" * 66)
    report.check("transcription produced lines", len(finals) > 0, "no finals at all")
    report.check("partials arrived while streaming", len(partials) > 0,
                 "no partials - the socket is not streaming")
    if partials:
        first = min(t for t, m in events
                    if m.get("type") == "partial" and m.get("text")) - audio_start
        report.check("the first word appeared within %.1f s of audio" % FIRST_WORD_BUDGET,
                     first <= FIRST_WORD_BUDGET, "took %.2f s" % first)
        report.note("first partial %.2f s into the audio, %d partials total"
                    % (first, len(partials)))
    if finals:
        last_at = max(t for t, m in finals)
        # A line that finalises on its own is the number that matters. A line that only
        # closes because we stopped is measured from the stop instead, which is what
        # the user feels when they press the button.
        if last_at <= audio_end + FINAL_BUDGET:
            report.check("the last line finalised within %.0f s of the audio ending"
                         % FINAL_BUDGET, True)
            report.note("last line %.2f s after the audio ended" % (last_at - audio_end))
        else:
            after_stop = last_at - stop_at
            report.check("the last line arrived within 5 s of pressing stop",
                         after_stop <= 5.0, "took %.2f s" % after_stop)
            report.note("the last line was still open when the audio ended; it closed "
                        "%.2f s after stop" % after_stop)
    report.check("no errors were reported", not errors,
                 (errors[0].get("message") if errors else ""))
    if notes_on:
        if wall >= 9:
            report.check("the notes panel updated", len(notes) > 0,
                         "no notes - check SARVAM_API_KEY / LLM_MODEL")
        else:
            report.note("run for at least 10 s to see the notes fire (%.1f s run)" % wall)
        if notes:
            report.note("%d notes update(s); last topic: %s"
                        % (len(notes), (notes[-1].get("notes") or {}).get("topic", "")[:60]))
    if checks_on:
        if wall >= 12:
            report.check("the fact checker ran", len(checks) > 0,
                         "no claims checked - is TAVILY_API_KEY set?")
        else:
            report.note("run for at least 12 s to see a claim checked (%.1f s run)" % wall)
        if checks:
            counts = {}
            for item in checks:
                label = item.get("category") or item.get("verdict")
                counts[label] = counts.get(label, 0) + 1
            report.note("%d claim(s) checked: %s" % (len(checks), counts))
    return report


async def main_async(args, report):
    if args.mock:
        async with diaglib.FakeStack():
            pcm = diaglib.speechish_pcm(args.seconds)
            report.note("--mock: fake speech-to-text, fake model, fake search")
            return await run(report, pcm, args.seconds, args.speed,
                             args.notes, args.checks)
    if args.file:
        pcm, seconds = diaglib.read_wav_pcm(args.file)
    elif args.tts:
        report.note("generating speech with Sarvam TTS...")
        pcm, seconds = diaglib.tts_pcm(args.tts)
    else:
        report.note("no --file or --tts given, generating a sample")
        import check_audio
        path = check_audio.make_sample(diaglib.HERE / "samples" / "test-speech.wav",
                                       args.seconds)
        pcm, seconds = diaglib.read_wav_pcm(path)
    report.note("audio: %.1f s" % seconds)
    return await run(report, pcm, seconds, args.speed, args.notes, args.checks)


def main():
    parser = argparse.ArgumentParser(description="Live end-to-end probe")
    parser.add_argument("--file", help="wav to stream")
    parser.add_argument("--tts", help="text to speak with Sarvam TTS, then stream")
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--mock", action="store_true", help="use local fakes, no keys")
    parser.add_argument("--no-notes", dest="notes", action="store_false")
    parser.add_argument("--no-checks", dest="checks", action="store_false")
    args = parser.parse_args()

    diaglib.load_env()
    report = Report("Querly Live - probe 4: the whole pipeline, live")
    if not args.mock:
        keys = diaglib.keys_present()
        if not report.check("SARVAM_API_KEY is set", keys["sarvam"],
                            "put it in .env, or run with --mock"):
            return report.finish()
        if args.checks and not keys["tavily"]:
            report.note("TAVILY_API_KEY is missing, so fact checks will be skipped")
            args.checks = False
    asyncio.run(main_async(args, report))
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
