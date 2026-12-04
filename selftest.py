#!/usr/bin/env python3
"""
End-to-end self-test. Proves the page's path works without a Sarvam key.

It starts the fake Sarvam socket (mock_sarvam.py) and the real app (app.py) in
one process, connects the way the browser does, streams PCM, and checks what
comes back - including that every byte of audio reached the saved .wav, that a
dropped socket reconnects, and that a refused session produces a clear message.

    python selftest.py

You should see PASS for every check and "ALL CHECKS PASSED" at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import websockets  # noqa: E402

import mock_sarvam  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    mark = "PASS" if ok else "FAIL"
    line = "  [%s] %s" % (mark, name)
    if detail and not ok:
        line += "\n         -> " + str(detail)
    print(line, flush=True)
    return bool(ok)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pcm_seconds(seconds, amplitude=0.15):
    """Speech-shaped noise: loud/quiet bursts, so it looks like talking."""
    import math
    import random

    total = int(16000 * seconds)
    frames = bytearray()
    random.seed(7)
    for i in range(total):
        envelope = 0.5 + 0.5 * math.sin(2 * math.pi * 0.7 * i / 16000.0)
        value = random.uniform(-1, 1) * amplitude * envelope
        sample = int(max(-1.0, min(1.0, value)) * 32767)
        frames += sample.to_bytes(2, "little", signed=True)
    return bytes(frames)


class Browser:
    """Mimics static/index.html: send start, then binary PCM frames."""

    def __init__(self, port):
        self.url = "ws://127.0.0.1:%d/ws" % port
        self.messages = []
        self.ws = None

    async def __aenter__(self):
        self.ws = await websockets.connect(self.url, max_size=2 ** 22)
        return self

    async def __aexit__(self, *exc):
        try:
            await self.ws.close()
        except Exception:
            pass

    async def send(self, payload):
        await self.ws.send(json.dumps(payload))

    async def collect(self, seconds, until=None):
        """Read messages for a while, optionally stopping on a message type."""
        end = time.time() + seconds
        while time.time() < end:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=max(0.01, end - time.time()))
            except asyncio.TimeoutError:
                break
            except websockets.ConnectionClosed:
                self.messages.append({"type": "__closed__"})
                break
            try:
                message = json.loads(raw)
            except (ValueError, TypeError):
                continue
            self.messages.append(message)
            if until and message.get("type") == until:
                break
        return self.messages

    def of(self, kind):
        return [m for m in self.messages if m.get("type") == kind]


async def stream(browser, pcm, frame_bytes=1600, realtime=False):
    for offset in range(0, len(pcm), frame_bytes):
        frame = pcm[offset:offset + frame_bytes]
        if len(frame) < frame_bytes:
            frame = frame + b"\x00" * (frame_bytes - len(frame))
        await browser.ws.send(frame)
        if realtime:
            await asyncio.sleep(frame_bytes / 32000.0)


async def scenario_happy(port):
    print("\n1. happy path: 9 s of audio, three utterances", flush=True)
    pcm = pcm_seconds(9.0)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "auto",
                            "mode": "codemix", "stream_type": "fast"})
        await browser.collect(3, until="started")
        started = browser.of("started")
        check("server answered 'started'", len(started) == 1,
              "got %d" % len(started))
        session_name = started[0].get("session") if started else None

        await stream(browser, pcm)
        await browser.collect(1.5)
        await browser.send({"type": "stop"})
        # Read until the server says it closed: the final line of a session
        # legitimately arrives together with the end of the session.
        await browser.collect(8, until="closed")
        partials = browser.of("partial")
        finals = browser.of("final")
        check("partial transcripts arrived", len(partials) >= 5, "got %d" % len(partials))
        check("final transcripts arrived", len(finals) >= 2, "got %d" % len(finals))
        if finals:
            idxs = [f.get("idx") for f in finals]
            check("utterance indexes increase", idxs == sorted(set(idxs)), idxs)
            check("final text is not empty", all(f.get("text") for f in finals),
                  [f.get("text") for f in finals])
        if partials:
            check("partials carry text", all(p.get("text") for p in partials),
                  "some partial had no text")
            first_idx = partials[0].get("idx")
            before = [p for p in partials if p.get("idx") == first_idx]
            growing = [len(p["text"]) for p in before]
            check("partial text grows within an utterance",
                  growing == sorted(growing) and len(set(growing)) > 1, growing)

        closed = browser.of("closed")
        check("server confirmed the session closed", len(closed) == 1,
              "got %d" % len(closed))

        if session_name:
            folder = HERE / "sessions" / session_name
            wav_path = folder / "audio.wav"
            check("session folder exists", folder.is_dir(), str(folder))
            if wav_path.is_file():
                with wave.open(str(wav_path), "rb") as handle:
                    frames = handle.getnframes()
                    rate = handle.getframerate()
                    channels = handle.getnchannels()
                    width = handle.getsampwidth()
                check("saved wav is 16 kHz mono 16-bit",
                      (rate, channels, width) == (16000, 1, 2),
                      (rate, channels, width))
                check("every byte of audio reached the wav",
                      frames * 2 == len(pcm),
                      "wav has %d bytes, sent %d" % (frames * 2, len(pcm)))
            else:
                check("saved wav exists", False, str(wav_path))
            text_path = folder / "transcript.txt"
            if text_path.is_file():
                saved = text_path.read_text(encoding="utf-8").strip().splitlines()
                check("transcript.txt matches the finals",
                      saved == [f["text"] for f in finals],
                      "%r vs %r" % (saved, [f["text"] for f in finals]))
            else:
                check("transcript.txt exists", False, str(text_path))
            check("transcript.jsonl exists",
                  (folder / "transcript.jsonl").is_file())


async def scenario_realtime(port):
    print("\n2. real-time pacing: does a partial arrive while still speaking?", flush=True)
    pcm = pcm_seconds(2.5)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "hi-IN",
                            "mode": "codemix", "stream_type": "fast"})
        await browser.collect(3, until="started")
        begin = time.time()
        await stream(browser, pcm, realtime=True)
        elapsed = time.time() - begin
        await browser.collect(1.5)
        partials = browser.of("partial")
        check("partial arrived during a 2.5 s utterance", len(partials) >= 2,
              "got %d in %.1f s" % (len(partials), elapsed))
        await browser.send({"type": "stop"})
        await browser.collect(5, until="closed")


async def scenario_reconnect(port):
    print("\n3. socket dropped mid-session: does it reconnect and continue?", flush=True)
    pcm = pcm_seconds(8.0)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "auto",
                            "mode": "codemix", "stream_type": "fast"})
        await browser.collect(3, until="started")
        await stream(browser, pcm, realtime=True)
        await browser.collect(4)
        statuses = [m.get("message", "") for m in browser.of("status")]
        finals = browser.of("final")
        check("reconnect was announced to the page",
              any("econnect" in s for s in statuses), statuses)
        check("transcript continued after the drop", len(finals) >= 2,
              "%d finals" % len(finals))
        await browser.send({"type": "stop"})
        await browser.collect(5, until="closed")


async def scenario_refused(port):
    print("\n4. Sarvam refuses the session: is the message clear?", flush=True)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "auto",
                            "mode": "codemix", "stream_type": "fast"})
        await browser.collect(6, until="error")
        errors = browser.of("error")
        check("an error reached the page", len(errors) >= 1, "got %d" % len(errors))
        if errors:
            message = errors[0].get("message", "")
            check("error text names the problem",
                  "1003" in message or "API key" in message or "quota" in message.lower(),
                  message)
            check("error is marked fatal", errors[0].get("fatal") is True, errors[0])



async def scenario_notes(port):
    print("\n5. notes panel: do the LLM notes arrive, and does asking work?", flush=True)
    pcm = pcm_seconds(9.0)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "hi-IN", "mode": "translit",
                            "stream_type": "fast", "llm": {"enabled": True, "update_every": 1}})
        await browser.collect(3, until="started")
        started = browser.of("started")
        session_name = started[0].get("session") if started else None
        check("session reports that notes are on",
              bool(started) and started[0].get("notes") is True,
              started[0] if started else None)

        await stream(browser, pcm)
        await browser.collect(3)
        auto_notes = browser.of("notes")
        check("notes arrived without being asked for", len(auto_notes) >= 1,
              "got %d" % len(auto_notes))

        await browser.send({"type": "notes_update"})
        await browser.collect(3)
        notes = browser.of("notes")
        check("a manual update produced notes", len(notes) >= 2, "got %d" % len(notes))
        if notes:
            body = notes[-1].get("notes") or {}
            check("notes have a topic", bool(body.get("topic")), body)
            check("notes have points", isinstance(body.get("points"), list)
                  and len(body["points"]) >= 1, body)
            check("notes carry an age stamp", isinstance(notes[-1].get("updated_at"), float),
                  notes[-1].get("updated_at"))
            check("notes report how many lines they cover",
                  notes[-1].get("lines", 0) >= 1, notes[-1].get("lines"))

        await browser.send({"type": "notes_ask", "question": "what did they decide?"})
        await browser.collect(3)
        answers = browser.of("answer")
        check("asking a question returns an answer", len(answers) == 1, "got %d" % len(answers))
        if answers:
            check("the answer is not empty", bool(answers[0].get("text")), answers[0])
            check("the answer echoes the question",
                  answers[0].get("question") == "what did they decide?", answers[0])

        check("no notes errors while the model is healthy",
              len(browser.of("notes_error")) == 0, browser.of("notes_error"))

        await browser.send({"type": "stop"})
        await browser.collect(8, until="closed")

        if session_name:
            folder = HERE / "sessions" / session_name
            check("notes.md was written to the session", (folder / "notes.md").is_file(),
                  str(folder / "notes.md"))
            check("notes.jsonl was written to the session",
                  (folder / "notes.jsonl").is_file(), str(folder / "notes.jsonl"))
            if (folder / "notes.md").is_file():
                body = (folder / "notes.md").read_text(encoding="utf-8")
                check("notes.md has the topic in it", "## Now" in body, body[:120])


async def scenario_notes_down(port):
    print("\n6. notes model unreachable: does transcription survive?", flush=True)
    dead = "http://127.0.0.1:%d/v1" % free_port()  # nothing is listening there
    saved = os.environ.get("LLM_BASE_URL")
    os.environ["LLM_BASE_URL"] = dead
    try:
        pcm = pcm_seconds(6.0)
        async with Browser(port) as browser:
            await browser.send({"type": "start", "language_code": "hi-IN",
                                "mode": "translit", "stream_type": "fast",
                                "llm": {"enabled": True, "update_every": 1}})
            await browser.collect(3, until="started")
            await stream(browser, pcm)
            await browser.collect(2)
            await browser.send({"type": "notes_update"})
            await browser.collect(4)
            errors = browser.of("notes_error")
            finals = browser.of("final")
            check("the page is told the notes model is unreachable", len(errors) >= 1,
                  "got %d" % len(errors))
            if errors:
                check("the error message is readable",
                      "notes" in errors[0].get("message", "").lower(),
                      errors[0].get("message"))
            check("transcription still worked with no notes model", len(finals) >= 1,
                  "%d finals" % len(finals))
            await browser.send({"type": "stop"})
            await browser.collect(5, until="closed")
    finally:
        if saved is None:
            os.environ.pop("LLM_BASE_URL", None)
        else:
            os.environ["LLM_BASE_URL"] = saved


def notes_unit_checks():
    print("\n7. notes unit checks", flush=True)
    import notes as notes_module

    parsed = notes_module.parse_notes(
        '{"topic": "Shipping", "points": ["a", "b"], "questions": ["q"], "lookup": "pricing"}')
    check("clean JSON is parsed",
          parsed["topic"] == "Shipping" and parsed["points"] == ["a", "b"]
          and parsed["questions"] == ["q"] and parsed["lookup"] == "pricing", parsed)

    parsed = notes_module.parse_notes('```json\n{"topic": "T", "points": ["x"]}\n```')
    check("a fenced JSON reply is parsed", parsed["topic"] == "T" and parsed["points"] == ["x"],
          parsed)

    parsed = notes_module.parse_notes(
        '{"topic": "T", "points": ["x"], "questions": [], "lookup": null}')
    check("a null lookup becomes an empty string", parsed["lookup"] == "", parsed)

    parsed = notes_module.parse_notes("The team discussed shipping realtime transcription.")
    check("a prose reply is kept instead of dropped",
          parsed["raw"].startswith("The team") and parsed["points"] == [], parsed)

    parsed = notes_module.parse_notes("")
    check("an empty reply is handled", parsed["topic"] == "" and parsed["raw"] == "", parsed)

    check("a 401 reads as a key problem",
          "API key" in notes_module.describe_llm_error(
              notes_module.LLMError("HTTP 401 from x: unauthorized")),
          notes_module.describe_llm_error(notes_module.LLMError("HTTP 401 from x")))
    check("a 429 reads as rate limiting",
          "rate" in notes_module.describe_llm_error(
              notes_module.LLMError("HTTP 429 from x")).lower(),
          notes_module.describe_llm_error(notes_module.LLMError("HTTP 429")))
    check("a timeout reads as a timeout",
          "too long" in notes_module.describe_llm_error(
              notes_module.LLMError("read timed out")),
          notes_module.describe_llm_error(notes_module.LLMError("read timed out")))

    holder = notes_module.Notes(update_every=0, min_chars=10)
    check("notes do not ask for an update with nothing new", not holder.should_update())
    holder.add_line("this is a line of speech")
    check("notes ask for an update once there is new material", holder.should_update())

    quiet = notes_module.Notes(update_every=3600, min_chars=1)
    quiet.add_line("some speech")
    check("the first update is allowed as soon as there is material",
          quiet.should_update())
    quiet.last_update_at = time.time()
    check("after an update, the interval is respected", not quiet.should_update())



def retrieval_unit_checks():
    print("\n8. file search unit checks", flush=True)
    import retrieval

    folder = Path(tempfile.mkdtemp(prefix="querly-files-"))
    (folder / "sarvam-pricing.md").write_text(
        "# Sarvam pricing\nRealtime speech to text is billed per second of audio. "
        "Credits never expire.", encoding="utf-8")
    (folder / "meeting-notes.txt").write_text(
        "Wednesday investor demo. Rahul handles the archive re-transcription.", encoding="utf-8")
    (folder / "unrelated.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    saved = os.environ.get("FILES_DIRS")
    os.environ["FILES_DIRS"] = str(folder)
    try:
        results = retrieval.search("Sarvam realtime pricing per minute", 3)
        check("search finds the pricing file", bool(results)
              and results[0]["name"] == "sarvam-pricing.md", results)
        check("the snippet keeps the original casing",
              bool(results) and "Sarvam" in results[0]["snippet"], results[0] if results else None)
        check("results carry a full path", bool(results) and results[0]["path"].endswith(
            "sarvam-pricing.md"), results[0].get("path") if results else None)

        results = retrieval.search("who handles the archive", 3)
        check("search matches on file contents", bool(results)
              and results[0]["name"] == "meeting-notes.txt", results)

        results = retrieval.search("kubernetes helm chart", 3)
        check("a query with no match returns nothing", results == [], results)

        check("searching nothing returns nothing", retrieval.search("the and of", 3) == [])

        status = retrieval.status()
        check("status reports the configured folder",
              status["enabled"] and status["files"] == 3, status)
    finally:
        if saved is None:
            os.environ.pop("FILES_DIRS", None)
        else:
            os.environ["FILES_DIRS"] = saved

    os.environ.pop("FILES_DIRS", None)
    try:
        retrieval.search("anything")
        check("search without folders raises", False, "no error raised")
    except RuntimeError as exc:
        check("search without folders explains what to set", "FILES_DIRS" in str(exc), str(exc))


async def scenario_lookup(port):
    print("\n9. lookup: does the panel's search reach the real folders?", flush=True)
    folder = Path(tempfile.mkdtemp(prefix="querly-lookup-"))
    (folder / "sarvam-pricing.md").write_text(
        "# Sarvam pricing\nRealtime speech to text is billed per second of audio.",
        encoding="utf-8")
    (folder / "demo-plan.txt").write_text(
        "Investor demo on Wednesday. Latency must stay under one second.",
        encoding="utf-8")
    saved = os.environ.get("FILES_DIRS")
    os.environ["FILES_DIRS"] = str(folder)
    try:
        async with Browser(port) as browser:
            await browser.send({"type": "start", "language_code": "hi-IN",
                                "mode": "translit", "stream_type": "fast",
                                "llm": {"enabled": False}})
            await browser.collect(3, until="started")
            await browser.send({"type": "lookup", "query": "Sarvam realtime pricing"})
            await browser.collect(3)
            found = browser.of("lookup_results")
            check("a lookup returns results", len(found) == 1, "got %d" % len(found))
            if found:
                results = found[0].get("results") or []
                check("the right file comes first", bool(results)
                      and results[0]["name"] == "sarvam-pricing.md", results[:1])
                check("the lookup echoes the query",
                      found[0].get("query") == "Sarvam realtime pricing", found[0].get("query"))

            await browser.send({"type": "lookup", "query": "kubernetes helm"})
            await browser.collect(2)
            found = browser.of("lookup_results")
            check("a miss returns an empty list, not an error",
                  len(found) == 2 and found[-1].get("results") == [], found[-1] if found else None)
            check("no lookup errors while folders are configured",
                  len(browser.of("lookup_error")) == 0, browser.of("lookup_error"))
            await browser.send({"type": "stop"})
            await browser.collect(5, until="closed")

        os.environ.pop("FILES_DIRS", None)
        async with Browser(port) as browser:
            await browser.send({"type": "start", "language_code": "hi-IN",
                                "mode": "translit", "stream_type": "fast",
                                "llm": {"enabled": False}})
            await browser.collect(3, until="started")
            await browser.send({"type": "lookup", "query": "anything"})
            await browser.collect(3)
            errors = browser.of("lookup_error")
            check("with no folders, the page is told what to set", len(errors) == 1,
                  "got %d" % len(errors))
            if errors:
                check("the message names FILES_DIRS", "FILES_DIRS" in errors[0].get("message", ""),
                      errors[0].get("message"))
            await browser.send({"type": "stop"})
            await browser.collect(5, until="closed")
    finally:
        if saved is None:
            os.environ.pop("FILES_DIRS", None)
        else:
            os.environ["FILES_DIRS"] = saved



def research_unit_checks():
    print("\n10. fact-check unit checks", flush=True)
    import research

    cases = [
        ("https://www.canada.ca/en/immigration/work.html", "", "", "government"),
        ("https://ircc.canada.ca/english/visit/index.asp", "", "", "government"),
        ("https://www.gov.uk/student-visa", "", "", "government"),
        ("https://study.unimelb.edu.au/find/tuition-fees", "", "", "official"),
        ("https://www.ox.ac.uk/admissions/undergraduate", "", "", "official"),
        ("https://mitadmissions.org/apply/", "", "MIT Admissions is the official website "
         "of MIT's Office of Undergraduate Admissions", "official"),
        ("https://mitadmissions.org/apply/", "", "", "other"),
        ("https://www.studyabroad-consultants.example/canada", "", "", "agent"),
        ("https://collegedunia.example/university/tuition", "", "", "agent"),
        ("https://tum.de/en/studies/application/", "", "", "other"),
        ("https://random-blog.example/pr-canada", "", "", "other"),
        ("https://www.who.int/news-room/fact-sheets/detail/x", "", "", "official"),
        ("https://www.iso.org/standard/1234.html", "", "", "official"),
        ("https://www.hse.gov.uk/work-at-height/index.htm", "", "", "government"),
        ("https://www.ice.org.uk/knowledge-and-resources/x", "", "", "official"),
        ("https://www.nice.org.uk/guidance/ng28", "", "", "official"),
        ("https://www.fda.gov/drugs/label/metformin", "", "", "government"),
        ("https://www.astm.org/standards/x", "", "", "official"),
        ("https://www.ieee.org/standards/x", "", "", "official"),
        ("https://quickbuild-contractors.example/no-scaffolding", "", "", "other"),
        ("https://www.ielts.org/for-test-takers/x", "", "", "official"),
    ]
    bad = []
    for url, title, content, expected in cases:
        got = research.authority(url, title, content)["tier"]
        if got != expected:
            bad.append((url, expected, got))
    check("every source is classified as expected", not bad, bad)
    check("an .org that calls itself official is accepted as official",
          research.authority("https://mitadmissions.org/apply/", "",
                             "the official website of MIT Admissions")["tier"] == "official")
    check("a plain .org with no such claim is not official",
          research.authority("https://mitadmissions.org/apply/")["tier"] == "other")
    check("a consultancy domain is never official",
          research.authority("https://www.idp.com/study-abroad/")["tier"] == "agent")

    # the quote guard: a verdict with a quote that is not on the page must be downgraded
    checker = research.ClaimChecker()
    saved_chat = research.notes.chat
    try:
        research.notes.chat = lambda *a, **k: (
            '{"verdict": "supported", "why": "looks right", '
            '"quote": "students may work forty hours"}')
        judged = checker.judge(
            {"claim": "Students can work 40 hours."},
            {"title": "Work off campus", "url": "https://www.canada.ca/x",
             "content": "You can work up to 24 hours per week off campus."})
        check("a quote that is not on the page is rejected",
              judged["verdict"] == "unclear" and "not on the page" in judged["why"], judged)

        research.notes.chat = lambda *a, **k: (
            '{"verdict": "contradicted", "why": "says 24", '
            '"quote": "up to 24 hours per week"}')
        judged = checker.judge(
            {"claim": "Students can work 40 hours."},
            {"title": "Work off campus", "url": "https://www.canada.ca/x",
             "content": "You can work up to 24 hours per week off campus."})
        check("a quote that is on the page is accepted",
              judged["verdict"] == "contradicted", judged)

        research.notes.chat = lambda *a, **k: '{"verdict": "supported", "why": "ok"}'
        judged = checker.judge(
            {"claim": "x"}, {"title": "t", "url": "https://www.canada.ca/x",
                             "content": "anything"})
        check("a verdict with no quote at all is rejected", judged["verdict"] == "unclear",
              judged)
    finally:
        research.notes.chat = saved_chat

    lines = [{"text": "Canada mein study permit pe 40 hours kaam kar sakte hain", "key": "1:0"},
             {"text": "Melbourne mein tuition fees 45,000 dollars hai", "key": "1:1"}]
    check("evidence maps back to the line that said it",
          research.locate("study permit pe 40 hours kaam kar sakte hain", lines) == "1:0")
    check("a paraphrase that does not match is not guessed",
          research.locate("students may work forty hours per week", lines) is None)
    check("empty evidence locates nothing", research.locate("", lines) is None)
    check("evidence from another language still matches its own line",
          research.locate("Melbourne mein tuition fees 45,000 dollars hai", lines) == "1:1")

    devanagari = [{"text": "मेटफॉर्मिन की अधिकतम खुराक 2550 mg प्रतिदिन है", "key": "2:0"},
                  {"text": "साइट पर सुरक्षा जरूरी है", "key": "2:1"}]
    check("Devanagari evidence locates its line",
          research.locate("मेटफॉर्मिन की अधिकतम खुराक 2550 mg", devanagari) == "2:0")
    check("Devanagari claims are not normalised to nothing",
          len(research.normalize_claim("मेटफॉर्मिन की खुराक 2550 mg")) > 5,
          research.normalize_claim("मेटफॉर्मिन की खुराक 2550 mg"))

    # Python's \w excludes Indic vowel signs, so \w+ broke words into consonant
    # fragments: both lines below then tokenised alike and a claim could pin to, or be
    # deduplicated against, a line that says something else.
    check("Devanagari words are kept whole, vowel signs included",
          research._tokens("कनाडा में काम, हज़ार") == ["कनाडा", "में", "काम", "हज़ार"],
          research._tokens("कनाडा में काम, हज़ार"))
    check("the danda separates words like a full stop",
          research._tokens("फीस है। वीज़ा") == ["फीस", "है", "वीज़ा"],
          research._tokens("फीस है। वीज़ा"))
    check("'काम' (work) and 'कम' (less) are different claims to dedup",
          research.normalize_claim("20 घंटे काम") != research.normalize_claim("20 घंटे कम"))
    check("dedup still ignores case and punctuation",
          research.normalize_claim("Fee is 20 lakh.") == research.normalize_claim("fee is 20 LAKH"))
    check("Devanagari evidence picks the line it came from, not a look-alike",
          research.locate("हफ्ते में 20 घंटे काम",
                          [{"text": "कम से कम 20 घंटे पढ़ाई", "key": "3:0"},
                           {"text": "हाँ, हफ्ते में 20 घंटे काम कर सकते हैं", "key": "3:1"}]) == "3:1")

    for phrase, expected in [("kitna kharcha aata hai", True),
                             ("site pe safety ka standard kya hai", True),
                             ("फीस कितनी है", True),
                             ("हम कल मिलेंगे", False),
                             ("nice to meet you", False)]:
        check("the gate %s '%s'" % ("opens on" if expected else "stays shut for", phrase),
              bool(research.CHECKABLE.search(phrase)) is expected, phrase)

    saved = {k: os.environ.get(k) for k in ("TAVILY_API_KEY", "TAVILY_BASE_URL")}
    try:
        os.environ.pop("TAVILY_API_KEY", None)
        try:
            research.search("anything")
            check("searching without a key raises", False, "no error")
        except research.SearchError as exc:
            check("searching without a key explains what to set",
                  "TAVILY_API_KEY" in str(exc), str(exc))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def claim_engine_checks():
    """v11: the five categories, the follow-up question, priority, and the guards.
    Pure: the model and the search are replaced by stubs, so no server is needed."""
    print("\n10b. claim engine: categories, questions, guards", flush=True)
    import research

    check("claim types are normalised",
          [research.claim_type(t) for t in ("own", "Prediction", "vague", "fact", "???")]
          == ["own", "opinion", "vague", "fact", "fact"])
    check("'completely safe, no side effects' is always critical",
          research.claim_priority("high", "The product is completely safe with "
                                  "practically no side effects.") == "critical")
    check("'secure' is not mistaken for 'cure'",
          research.claim_priority("medium", "Logins are secure.") == "medium")
    check("an opinion with no priority is low",
          research.claim_priority("", "AI will replace coaching", "opinion") == "low")

    check("a number from another sentence is caught (50% said, 60% claimed)",
          research.numbers_said("AI agents will replace 60% of enterprise workflows.",
                                "AI agents will replace 50% of enterprise software "
                                "workflows in the next three years") == ["60"])
    check("numbers that were said pass, including commas",
          research.numbers_said("Tuition is AUD 45,000 a year.",
                                "Melbourne mein tuition fees 45000 dollars hai") == [])
    check("a spelled-out number counts as said",
          research.numbers_said("Scores improved in 3 months.",
                                "improvement within just three months") == [])

    sites = research.distinct_sites([
        {"url": "https://www.researchnester.com/a", "title": "a"},
        {"url": "https://researchnester.com/b", "title": "b"},
        {"url": "https://blog.example/c", "title": "c"},
        {"url": "https://www.who.int/x", "title": "x"}], exclude="who.int")
    check("two links from one site count as one source",
          [research.host_of(s["url"]) for s in sites] == ["researchnester.com",
                                                          "blog.example"], sites)

    batch = [
        {"claim": "Students on the platform did significantly better.", "type": "vague",
         "priority": "medium", "question": "Better on what measure?",
         "evidence": "students perform significantly better"},
        {"claim": "Test scores improved by 42% within 3 months.", "type": "own",
         "priority": "high", "question": "What was the sample size for the 42%?",
         "evidence": "test scores mein 42% improvement aaya hai within just 3 months"},
        {"claim": "AI tutors will replace coaching institutes.", "type": "prediction",
         "priority": "low", "question": "", "evidence": "AI tutors are going to replace"},
        {"claim": "India's edtech market is $7 billion.", "type": "fact",
         "priority": "medium", "query": "India edtech market size", "question": "Source?",
         "evidence": "edtech market already around $7 billion"},
        {"claim": "Scores improved by 60% within 3 months.", "type": "own",
         "priority": "high", "question": "",
         "evidence": "test scores mein 42% improvement aaya hai within just 3 months"},
        {"claim": "The product is completely safe, no side effects.", "type": "own",
         "priority": "medium", "question": "Tested for adverse reactions?",
         "evidence": "completely safe, practically no side effects"},
    ]
    said = ["edtech market already around $7 billion ka hai",
            "students perform significantly better than classroom students",
            "test scores mein 42% improvement aaya hai within just 3 months",
            "AI tutors are going to replace most of them",
            "our product is completely safe, practically no side effects"]
    calls = {"search": 0, "prompts": []}
    saved_chat, saved_search = research.notes.chat, research.search

    def fake_chat(messages, **kwargs):
        calls["prompts"].append(messages[-1]["content"])
        return json.dumps(batch)

    def fake_search(query, **kwargs):
        calls["search"] += 1
        return [{"title": "Edtech report", "url": "https://www.researchnester.com/r",
                 "content": "India edtech market", "score": 0.9},
                {"title": "Edtech report 2", "url": "https://researchnester.com/r2",
                 "content": "India edtech", "score": 0.8}]
    try:
        research.notes.chat, research.search = fake_chat, fake_search
        checker = research.ClaimChecker(check_every=0)
        for number, text in enumerate(said, start=1):
            checker.add_line(text, key="1:%d" % number)
        check("unchecked speech is reported before stop", checker.has_pending_claims())
        result = checker.run_cycle(force=True) or {}
        items = result.get("items") or []
        by = {i["claim"][:12]: i for i in items}
        check("every surviving claim is shown, not just two",
              len(items) == 5, [i["claim"] for i in items])
        check("only the 'fact' claim was searched", calls["search"] == 1, calls["search"])
        check("the highest priority claim is listed first",
              items and items[0]["priority"] == "critical", [i["priority"] for i in items])
        cats = {i["claim"][:12]: i["category"] for i in items}
        check("the speaker's own number is 'unverified', never searched",
              cats.get("Test scores ") == "unverified"
              and by["Test scores "]["verdict"] == "not_searched", cats)
        check("a vague claim is 'needs context'", cats.get("Students on ") == "needs_context",
              cats)
        check("a prediction is 'opinion / prediction'",
              cats.get("AI tutors wi") == "opinion"
              and by["AI tutors wi"]["label"] == "Opinion / prediction", cats)
        check("a fact with no official source is 'unverified', not 'contradicted'",
              cats.get("India's edte") == "unverified", cats)
        check("each item carries its follow-up question",
              by["Test scores "]["question"] == "What was the sample size for the 42%?")
        check("the claim with a number nobody said is dropped",
              any("60" in d["claim"] for d in result.get("dropped") or [])
              and "Scores impro" not in by, result.get("dropped"))
        check("the same aggregator twice is listed once",
              len(by["India's edte"]["others"]) == 1, by["India's edte"]["others"])
        check("nothing is left pending after the cycle", not checker.has_pending_claims())

        checker.add_line("Plus hamare 3 naye clients hain, revenue double hua hai", key="1:9")
        checker.run_cycle(force=True)
        check("the next cycle sees the earlier lines as context",
              "students perform significantly better" in calls["prompts"][-1].split(
                  "New transcript:")[0], calls["prompts"][-1][:300])
        check("and is told which claims were already listed",
              "Test scores improved by 42%" in calls["prompts"][-1])

        many = [{"claim": "Fact number %d is true." % n, "type": "fact",
                 "priority": "high", "query": "q%d" % n, "evidence": "fact %d" % n}
                for n in range(1, 5)]
        research.notes.chat = lambda *a, **k: json.dumps(many)
        calls["search"] = 0
        checker = research.ClaimChecker(check_every=0, max_per_cycle=2)
        checker.add_line("fact 1 fact 2 fact 3 fact 4 are all said here", key="2:0")
        items = (checker.run_cycle(force=True) or {}).get("items") or []
        check("a third fact is shown as not searched, not thrown away",
              len(items) == 4 and calls["search"] == 2
              and sum(i["verdict"] == "not_searched" for i in items) == 2,
              [(i["claim"], i["verdict"]) for i in items])

        checker = research.ClaimChecker(check_every=0, search_enabled=False)
        checker.add_line("fact 1 is said", key="3:0")
        research.notes.chat = lambda *a, **k: json.dumps(many[:1])
        items = (checker.run_cycle(force=True) or {}).get("items") or []
        check("with search off, a fact is listed as unverified",
              len(items) == 1 and items[0]["category"] == "unverified", items)

        research.notes.chat = lambda *a, **k: (
            '{"verdict": "supported", "why": "same topic", '
            '"quote": "Vitamin D3 plays a role in calcium absorption"}')
        judged = research.ClaimChecker().judge(
            {"claim": "The product improves immunity within 2 weeks."},
            {"title": "D3", "url": "https://ods.od.nih.gov/x",
             "content": "Vitamin D3 plays a role in calcium absorption and bone health."})
        check("a same-topic page without the claim's number is not 'supported'",
              judged["verdict"] == "unclear", judged)
        research.notes.chat = lambda *a, **k: (
            '{"verdict": "supported", "why": "same", "quote": "up to 24 hours per week"}')
        judged = research.ClaimChecker().judge(
            {"claim": "Students can work 24 hours a week."},
            {"title": "w", "url": "https://www.canada.ca/x",
             "content": "You can work up to 24 hours per week off campus."})
        check("a quote with the claim's number still supports it",
              judged["verdict"] == "supported", judged)
    finally:
        research.notes.chat, research.search = saved_chat, saved_search

    line = "60% productivity increase sounds impressive. How are you measuring it?"
    check("words from a sentence ending in '?' are a question, not a claim",
          research.asked_as_question("Also, do you have clinical trial data",
                                     "Also, do you have clinical trial data for this?"))
    check("a claim followed by an unrelated question is still a claim",
          not research.asked_as_question(
              "our product is completely safe",
              "Plus, our product is completely safe. Any questions?"))
    check("a listener echoing a number back repeats the earlier claim",
          research.restates("60% productivity increase sounds impressive",
                            ["their employee productivity increased by almost 60%"])
          is not None and not research.asked_as_question(
              "60% productivity increase sounds impressive", line))
    check("a different number is not an echo",
          research.restates("support costs fell by 80%",
                            ["their employee productivity increased by almost 60%"]) is None)

    import eval_claims
    expected = {"silent_lines": [3], "claims": [
        {"id": "a", "line": 1, "find": ["42"], "allowed": ["unverified"], "must": True},
        {"id": "b", "line": 2, "find": ["safe"], "allowed": ["unverified"], "must": True,
         "min_priority": "critical"}]}
    scored = eval_claims.score([
        {"claim": "Scores rose 42%", "key": "1", "category": "opinion", "priority": "high"},
        {"claim": "Is that verified?", "key": "3", "category": "unverified"}], expected)
    check("the scorer counts a miss, a wrong category and a false flag",
          scored["caught"] == 1 and scored["missed"] == ["b"]
          and scored["category_ok"] == 0 and len(scored["false_flags"]) == 1, scored)
    check("the scorer strips speaker labels like the live transcript",
          eval_claims.SPEAKER.sub("", "Hospital Procurement Manager: 70% kahan se?")
          == "70% kahan se?")


def page_checks():
    """The page's own start/stop logic, read from static/index.html. The full browser
    test is tests/page_restart.js (needs Node + Playwright); these catch the regression
    without a browser."""
    print("\n10c. page: the mic works again after stop, sessions do not overwrite", flush=True)
    import re
    page = (HERE / "static" / "index.html").read_text(encoding="utf-8")
    stop = re.search(r"async function stop\(silent\) \{(.*?)\n\}\n", page, re.S)
    body = stop.group(1) if stop else ""
    sets = body.find("state.stopping = true")
    clears = body.rfind("state.stopping = false")
    check("stop() clears its 'stopping' flag when it finishes "
          "(else every later mic click is ignored until reload)",
          sets >= 0 and clears > sets and "await" not in body[clears:], body[-300:])
    check("every message is tagged with the page's session number "
          "(else session 2's line 1:0 overwrites session 1's)",
          "handle(tagSession(message, sessionNo))" in page
          and "const sessionNo = ++state.sessionNo" in page)


def launcher_checks():
    """The self-updater, against a fake GitHub on localhost. Stdlib only."""
    print("\n15. launcher: updates itself, never touches keys or recordings", flush=True)
    import http.server
    import io
    import tempfile
    import threading
    import zipfile
    import launcher

    def make_zip(files, root="querly-live-abc123/"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in files.items():
                info = zipfile.ZipInfo(root + name)
                info.external_attr = (0o755 if name.endswith(".command") else 0o644) << 16
                archive.writestr(info, data)
        return buffer.getvalue()

    served = {"sha": "1111111", "zip": b"", "hits": []}

    class FakeGitHub(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            served["hits"].append(self.path)
            if "/commits/" in self.path:
                body = json.dumps({"sha": served["sha"],
                                   "commit": {"message": "v11.2: test update\n\nmore"}})
                kind = "application/json"
            else:
                body, kind = served["zip"], "application/zip"
            data = body.encode() if isinstance(body, str) else body
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d" % server.server_address[1]
    saved_here = launcher.HERE
    saved_env = {k: os.environ.get(k) for k in ("QUERLY_UPDATE_API", "QUERLY_UPDATE_ZIP")}
    try:
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            launcher.HERE = home
            (home / "app.py").write_text("old app", encoding="utf-8")
            (home / "same.txt").write_text("unchanged", encoding="utf-8")
            (home / ".env").write_text("SARVAM_API_KEY=my-secret", encoding="utf-8")
            (home / "sessions").mkdir()
            (home / "sessions" / "audio.wav").write_bytes(b"RIFF")
            (home / "my_notes.txt").write_text("mine", encoding="utf-8")
            os.utime(home / "same.txt", (1_000_000, 1_000_000))

            check("no update source configured: starts without updating",
                  launcher.update() is False)
            (home / "update.json").write_text('{"repo": "tanmay/querly-live"}', "utf-8")
            os.environ["QUERLY_UPDATE_API"] = "http://127.0.0.1:9"   # nothing listens
            os.environ["QUERLY_UPDATE_ZIP"] = "http://127.0.0.1:9"
            check("GitHub unreachable: starts the version it has", launcher.update() is False)

            os.environ["QUERLY_UPDATE_API"] = url
            os.environ["QUERLY_UPDATE_ZIP"] = url
            served["zip"] = make_zip({
                "app.py": "new app", "same.txt": "unchanged", "static/index.html": "page",
                ".env": "SARVAM_API_KEY=overwritten", "sessions/audio.wav": "gone",
                "Querly.command": "#!/bin/bash", "../escape.txt": "outside"})
            check("a newer commit is downloaded and applied", launcher.update() is True)
            check("changed and new files are written",
                  (home / "app.py").read_text("utf-8") == "new app"
                  and (home / "static" / "index.html").read_text("utf-8") == "page")
            check("the user's .env (keys) is never overwritten",
                  (home / ".env").read_text("utf-8") == "SARVAM_API_KEY=my-secret")
            check("recordings in sessions/ are never touched",
                  (home / "sessions" / "audio.wav").read_bytes() == b"RIFF")
            check("files that exist only locally are kept",
                  (home / "my_notes.txt").exists())
            check("an unchanged file is not rewritten",
                  (home / "same.txt").stat().st_mtime == 1_000_000)
            check("a path outside the folder in the zip is ignored",
                  not (home.parent / "escape.txt").exists())
            check("Querly.command stays executable (Mac; always true on Windows)",
                  os.name == "nt" or os.access(home / "Querly.command", os.X_OK))
            check("the version it updated to is recorded",
                  (home / ".querly_version").read_text("utf-8").strip() == "1111111")
            served["hits"].clear()
            check("already up to date: nothing is downloaded",
                  launcher.update() is False
                  and not any("/zip/" in h for h in served["hits"]), served["hits"])
    finally:
        launcher.HERE = saved_here
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        server.shutdown()


def fixture_checks():
    """v11: the three conversations Tanmay tested, replayed through the engine with the
    fake model. This proves the plumbing (guards, categories, stop flush, scoring); the
    model's own quality is measured by `python eval_claims.py` with a real key."""
    print("\n14. fixture conversations (fake model): engine plumbing", flush=True)
    import eval_claims

    expected = json.loads((HERE / "fixtures" / "expected.json").read_text(encoding="utf-8"))
    for name in ("conv01_startup_edtech_pitch.txt", "conv02_healthcare_supplement_sales.txt",
                 "conv03_enterprise_ai_saas_sales.txt"):
        lines = eval_claims.read_lines(HERE / "fixtures" / name)
        items, dropped, errors = eval_claims.replay(lines, search=True)
        scored = eval_claims.score(items, expected[name], dropped)
        short = name.split("_")[0]
        check("%s: replayed without errors" % short, not errors, errors)
        check("%s: every must-catch claim reaches the panel" % short,
              scored["recall"] == 1.0, scored["missed"])
        check("%s: every caught claim is in an acceptable category" % short,
              scored["category_ok"] == scored["matched"], scored["problems"])
        check("%s: nothing is pinned to a listener's question" % short,
              not scored["false_flags"], [i["claim"] for i in scored["false_flags"]])
        if short == "conv02":
            safe = next((i for i in items if "safe" in i["claim"].lower()), {})
            check("conv02: 'completely safe, no side effects' is critical",
                  safe.get("priority") == "critical", safe)
            d3 = next((i for i in items if "d3" in i["claim"].lower()), {})
            check("conv02: the product's Vitamin D3 claim is not 'supported'",
                  d3.get("category") != "supported" and d3.get("verdict") == "not_searched",
                  d3)
        if short == "conv02":
            check("conv02: the listener's '70% ... kya hai?' is dropped as a question",
                  any("asked as a question" in d["reason"] and "70%" in d["claim"]
                      for d in dropped), dropped)
        if short == "conv03":
            check("conv03: the CTO echoing '60% productivity' is dropped as a repeat",
                  any("repeats an earlier claim" in d["reason"] for d in dropped), dropped)
            check("conv03: '60%' for the 50% claim is dropped by the number guard",
                  any("60%" in d["claim"] and "50%" in (d.get("evidence") or "")
                      for d in dropped), dropped)
            check("conv03: the 50% claim itself still reaches the panel",
                  any("50%" in i["claim"] for i in items), [i["claim"] for i in items])


async def scenario_checks(port):
    print("\n11. fact check: are claims checked against official sources?", flush=True)
    pcm = pcm_seconds(15.0)
    async with Browser(port) as browser:
        await browser.send({"type": "start", "language_code": "hi-IN", "mode": "translit",
                            "stream_type": "fast", "llm": {"enabled": True,
                                                           "update_every": 600},
                            "web": {"enabled": True, "check_every": 600}})
        await browser.collect(3, until="started")
        started = browser.of("started")
        check("session reports that checks are on",
              bool(started) and started[0].get("checks") is True,
              started[0] if started else None)

        await stream(browser, pcm)
        await browser.collect(2)
        await browser.send({"type": "check_now"})
        await browser.collect(6)
        messages = browser.of("checks")
        check("a check cycle came back", len(messages) >= 1, "got %d" % len(messages))
        if messages:
            last = messages[-1]
            check("no error in the check cycle", not last.get("error"), last.get("error"))
            items = last.get("items") or []
            check("two claims were checked", len(items) == 2, "got %d" % len(items))
            def find(word):
                return next((i for i in items if word in (i.get("claim") or "")), None)

            wrong = find("40 hours")
            if wrong:
                check("a wrong work-hour claim is contradicted",
                      wrong.get("verdict") == "contradicted", wrong.get("verdict"))
                check("it is contradicted by a government source",
                      (wrong.get("source") or {}).get("tier") == "government",
                      wrong.get("source"))
                check("the verdict carries a quote from the page",
                      bool(wrong.get("quote")), wrong.get("quote"))
                others = wrong.get("others") or []
                check("the consultancy page is kept out of the evidence",
                      all(o.get("tier") != "government" for o in others)
                      and any(o.get("tier") == "agent" for o in others), others)
            else:
                check("found the work-hours claim", False,
                      [i.get("claim") for i in items])

            fee = find("Melbourne")
            if fee:
                check("a fabricated quote is downgraded to unclear",
                      fee.get("verdict") == "unclear", fee.get("verdict"))
                check("the official page still beats the aggregator",
                      (fee.get("source") or {}).get("tier") == "official", fee.get("source"))
            else:
                check("found the tuition claim", False,
                      [i.get("claim") for i in items])
            check("the counter reports what was checked",
                  last.get("checked") == 2, last.get("checked"))
            check("each claim is traced back to a transcript line",
                  all(i.get("key") for i in items), [i.get("key") for i in items])
            if wrong:
                check("the work-hours claim points at the line that said it",
                      str(wrong.get("key", "")).endswith(":1"), wrong.get("key"))
            if fee:
                check("the tuition claim points at its own line",
                      str(fee.get("key", "")).endswith(":3"), fee.get("key"))
        await browser.send({"type": "stop"})
        await browser.collect(6, until="closed")



async def scenario_final_checks(port):
    print("\n11b. stop: what was said since the last check is still checked", flush=True)
    pcm = pcm_seconds(15.0)
    async with Browser(port) as browser:
        # check_every 600: no cycle runs during the session, so everything is pending
        await browser.send({"type": "start", "language_code": "hi-IN", "mode": "translit",
                            "stream_type": "fast", "llm": {"enabled": True,
                                                           "update_every": 600},
                            "web": {"enabled": True, "check_every": 600}})
        await browser.collect(3, until="started")
        await stream(browser, pcm)
        await browser.collect(2)
        check("no check ran during the session", not browser.of("checks"),
              browser.of("checks"))
        await browser.send({"type": "stop"})
        await browser.collect(8, until="closed")
        closed = browser.of("closed")
        check("'closed' says final checks are coming",
              bool(closed) and closed[0].get("final_checks") is True,
              closed[0] if closed else None)
        await browser.collect(10, until="final_checks_done")
        after = browser.messages[browser.messages.index(closed[0]) + 1:] if closed else []
        items = [i for m in after if m.get("type") == "checks" for i in m.get("items") or []]
        check("the pending claims were checked after stop", len(items) >= 1,
              [m.get("type") for m in after])
        check("the final pass reports that it is done",
              any(m.get("type") == "final_checks_done" for m in after),
              [m.get("type") for m in after])


def probe_checks():
    """The four check_*.py probes are part of the deliverable, so run them."""
    print("\n12. the four probe scripts", flush=True)
    import subprocess

    probes = [
        ("check_audio.py", []),
        ("check_transcription.py", ["--mock", "--seconds", "3", "--speed", "2"]),
        ("check_factcheck.py", ["--mock"]),
        ("check_live.py", ["--mock", "--seconds", "11", "--speed", "1"]),
    ]
    for name, extra in probes:
        try:
            result = subprocess.run([sys.executable, name] + extra, cwd=str(HERE),
                                    capture_output=True, text=True, timeout=180)
            output = (result.stdout or "") + (result.stderr or "")
            check("%s runs and passes" % name,
                  result.returncode == 0 and "ALL" in output, output[-500:])
        except Exception as exc:
            check("%s runs and passes" % name, False, repr(exc))




def industry_checks():
    """The same pipeline on conversations that are not about education."""
    print("\n13. other industries: pharma and construction", flush=True)
    import research

    checker = research.ClaimChecker()
    cases = [
        ("pharma", "doctor ne bola metformin ka maximum dose 2550 mg per day hai",
         "metformin"),
        ("construction", "site pe falls from height sabse bada risk hai",
         "height"),
    ]
    for label, text, _ in cases:
        claims = checker.extract(text)
        if not check("%s: a claim was extracted" % label, len(claims) == 1, claims):
            continue
        claim = claims[0]
        claim["key"] = research.locate(claim["evidence"], [{"text": text, "key": "1:0"}])
        check("%s: the claim is tagged with its industry" % label,
              bool(claim.get("domain")), claim.get("domain"))
        check("%s: the claim is traced to the line that said it" % label,
              claim.get("key") == "1:0", claim.get("key"))
        item = checker.check(claim)
        check("%s: a real verdict was reached, not 'unclear'" % label,
              item["verdict"] in ("supported", "contradicted"), item["verdict"])
        check("%s: judged against an official source" % label,
              bool(item.get("source")) and research.is_official(item["source"]["tier"]),
              item.get("source"))
        check("%s: the verdict quotes the page" % label, bool(item.get("quote")),
              item.get("quote"))


def unit_checks():
    print("\n5. unit checks", flush=True)
    import app as app_module

    saved = os.environ.get("SARVAM_WS_URL")
    os.environ["SARVAM_WS_URL"] = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
    try:
        url = app_module.build_url({
            "language_code": "hi-IN", "model": "saaras:v3-realtime", "stream_type": "fast",
            "mode": "codemix", "threshold": 0.3, "silence_ms": 400,
        })
    finally:
        if saved is None:
            os.environ.pop("SARVAM_WS_URL", None)
        else:
            os.environ["SARVAM_WS_URL"] = saved
    check("url uses the realtime endpoint",
          url.startswith("wss://api.sarvam.ai/speech-to-text-realtime/ws?"), url)
    check("url asks for 16 kHz linear16",
          "sample_rate=16000" in url and "encoding=linear16" in url, url)
    check("url asks for codemix + fast",
          "mode=codemix" in url and "stream_type=fast" in url, url)
    check("url sets silence_duration_ms",
          "silence_duration_ms=400" in url, url)

    cfg = app_module.client_config({"language_code": "klingon", "mode": "nope",
                                    "stream_type": "turbo", "model": "evil"})
    check("bad settings fall back to safe defaults",
          (cfg["language_code"], cfg["mode"], cfg["stream_type"], cfg["model"]) ==
          ("auto", "codemix", "fast", "saaras:v3-realtime"), cfg)
    cfg = app_module.client_config({"silence_ms": 99999})
    check("silence_ms is clamped", cfg["silence_ms"] == 2000, cfg["silence_ms"])

    event = app_module.map_event({"event": "transcript.final", "utterance_idx": 3,
                                 "text": "haan", "language": "hi-IN"})
    check("final event maps to the page protocol",
          event["type"] == "final" and event["idx"] == 3 and event["text"] == "haan", event)
    check("session.end maps to 'ended'",
          app_module.map_event({"event": "session.end", "audio_duration_s": "3.2"})["type"]
          == "ended")
    check("unknown events are ignored",
          app_module.map_event({"event": "pong"}) is None)

    class FakeStatusError(Exception):
        status_code = 403

    message = app_module.describe_connect_error(FakeStatusError("boom"))
    check("HTTP 403 is explained as a bad key",
          "API key" in message and "403" in message, message)
    message = app_module.describe_connect_error(ConnectionRefusedError("timed out"))
    check("other connect failures are still readable",
          "Sarvam" in message and "timed out" in message, message)

    check("close code 1003 has a human explanation",
          1003 in app_module.CLOSE_CODES and "API key" in app_module.CLOSE_CODES[1003],
          app_module.CLOSE_CODES.get(1003))


async def run(port, mock_port):
    import uvicorn

    import app as app_module

    os.environ["SARVAM_API_KEY"] = "test-key-not-real"
    os.environ["SARVAM_WS_URL"] = "ws://127.0.0.1:%d/speech-to-text-realtime/ws" % mock_port

    config = uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        print("could not start the web server", flush=True)
        return 1

    import mock_llm

    llm_port = free_port()
    os.environ["LLM_BASE_URL"] = "http://127.0.0.1:%d/v1" % llm_port
    llm_config = uvicorn.Config(mock_llm.app, host="127.0.0.1", port=llm_port,
                                log_level="error")
    llm_server = uvicorn.Server(llm_config)
    llm_task = asyncio.create_task(llm_server.serve())
    for _ in range(200):
        if llm_server.started:
            break
        await asyncio.sleep(0.05)
    if not llm_server.started:
        print("could not start the mock notes model", flush=True)
        return 1

    import mock_tavily

    tavily_port = free_port()
    os.environ["TAVILY_API_KEY"] = "test-key-not-real"
    os.environ["TAVILY_BASE_URL"] = "http://127.0.0.1:%d" % tavily_port
    tavily_config = uvicorn.Config(mock_tavily.app, host="127.0.0.1", port=tavily_port,
                                   log_level="error")
    tavily_server = uvicorn.Server(tavily_config)
    tavily_task = asyncio.create_task(tavily_server.serve())
    for _ in range(200):
        if tavily_server.started:
            break
        await asyncio.sleep(0.05)
    if not tavily_server.started:
        print("could not start the mock search API", flush=True)
        return 1

    unit_checks()
    notes_unit_checks()
    retrieval_unit_checks()
    research_unit_checks()
    claim_engine_checks()
    page_checks()
    launcher_checks()
    probe_checks()
    # blocking HTTP against the in-process fakes: keep the loop free
    await asyncio.to_thread(industry_checks)
    await asyncio.to_thread(fixture_checks)

    scenarios = [
        ("happy", scenario_happy, {"drop_after": 0.0, "fail": 0}),
        ("realtime", scenario_realtime, {"drop_after": 0.0, "fail": 0}),
        ("reconnect", scenario_reconnect, {"drop_after": 4.0, "fail": 0}),
        ("refused", scenario_refused, {"drop_after": 0.0, "fail": 1003}),
        ("notes", scenario_notes, {"drop_after": 0.0, "fail": 0}),
        ("notes down", scenario_notes_down, {"drop_after": 0.0, "fail": 0}),
        ("lookup", scenario_lookup, {"drop_after": 0.0, "fail": 0}),
        ("checks", scenario_checks, {"drop_after": 0.0, "fail": 0}),
        ("final checks", scenario_final_checks, {"drop_after": 0.0, "fail": 0}),
    ]
    for name, function, options in scenarios:
        args = argparse.Namespace(host="127.0.0.1", port=mock_port,
                                  drop_after=options["drop_after"],
                                  fail=options["fail"])
        mock_server = await websockets.serve(
            mock_sarvam.make_handler(args), "127.0.0.1", mock_port)
        try:
            await function(port)
        except Exception as exc:
            check("scenario '%s' ran without crashing" % name, False, repr(exc))
        finally:
            mock_server.close()
            await mock_server.wait_closed()
            await asyncio.sleep(0.2)

    tavily_server.should_exit = True
    try:
        await asyncio.wait_for(tavily_task, timeout=10)
    except (asyncio.TimeoutError, Exception):
        pass
    llm_server.should_exit = True
    try:
        await asyncio.wait_for(llm_task, timeout=10)
    except (asyncio.TimeoutError, Exception):
        pass
    server.should_exit = True
    try:
        await asyncio.wait_for(server_task, timeout=10)
    except (asyncio.TimeoutError, Exception):
        pass
    return 0


def main():
    port, mock_port = free_port(), free_port()
    print("=" * 68)
    print("Querly Live self-test (no API key needed - uses the fake Sarvam socket)")
    print("=" * 68)
    with tempfile.TemporaryDirectory() as temp:
        os.chdir(HERE)
        code = asyncio.run(run(port, mock_port))
    failed = [name for name, ok, _ in RESULTS if not ok]
    print("\n" + "=" * 68)
    if failed:
        print("%d of %d checks FAILED:" % (len(failed), len(RESULTS)))
        for name in failed:
            print("  - " + name)
        print("=" * 68)
        return 1
    print("ALL %d CHECKS PASSED" % len(RESULTS))
    print("=" * 68)
    return code


if __name__ == "__main__":
    sys.exit(main())
