"""Shared helpers for the check_*.py probes.

Each probe checks one leg of the pipeline and prints PASS/FAIL lines, so a failure
tells you which leg broke instead of "something went wrong". Nothing here is imported
by the app itself.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import socket
import sys
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE_RATE = 16000
FRAME_BYTES = 1600          # 50 ms of 16 kHz mono linear16
BYTES_PER_SECOND = SAMPLE_RATE * 2


# --------------------------------------------------------------------- output
class Report:
    """Collects PASS/FAIL lines and decides the exit code."""

    def __init__(self, title):
        self.title = title
        self.rows = []
        print("=" * 70)
        print(title)
        print("=" * 70)

    def line(self, message):
        print(message, flush=True)

    def check(self, name, ok, detail=""):
        self.rows.append((name, bool(ok)))
        mark = "PASS" if ok else "FAIL"
        text = "  [%s] %s" % (mark, name)
        if detail and not ok:
            text += "\n         -> %s" % (detail,)
        print(text, flush=True)
        return bool(ok)

    def note(self, message):
        print("  ...  %s" % message, flush=True)

    def finish(self):
        failed = [name for name, ok in self.rows if not ok]
        print("\n" + "=" * 70)
        if failed:
            print("%d of %d checks FAILED:" % (len(failed), len(self.rows)))
            for name in failed:
                print("  - " + name)
            print("=" * 70)
            return 1
        print("ALL %d CHECKS PASSED" % len(self.rows))
        print("=" * 70)
        return 0


# ------------------------------------------------------------------------ env
def load_env():
    """Read .env next to the app, without overriding anything already set."""
    path = HERE / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------------- audio
def read_wav_pcm(path, target_rate=SAMPLE_RATE):
    """Read a PCM wav as 16 kHz mono linear16 bytes. Returns (pcm, seconds).

    Only 16-bit PCM is supported; that is what Sarvam's TTS and every recorder this
    project touches produces. Anything else gets a clear message rather than silence.
    """
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if width != 2:
        raise ValueError("only 16-bit PCM wav is supported (this file is %d-bit)"
                         % (width * 8))
    samples = memoryview(frames).cast("h")
    if channels > 1:
        mono = [sum(samples[i:i + channels]) / channels
                for i in range(0, len(samples), channels)]
    else:
        mono = list(samples)
    if rate != target_rate:
        ratio = rate / float(target_rate)
        count = int(len(mono) / ratio)
        resampled = []
        for index in range(count):
            position = index * ratio
            left = int(position)
            right = min(left + 1, len(mono) - 1)
            frac = position - left
            resampled.append(mono[left] * (1 - frac) + mono[right] * frac)
        mono = resampled
    pcm = bytearray()
    for value in mono:
        sample = int(max(-32768, min(32767, value)))
        pcm += sample.to_bytes(2, "little", signed=True)
    return bytes(pcm), len(pcm) / float(BYTES_PER_SECOND)


def speechish_pcm(seconds):
    """Synthetic 'speech' for --mock runs: bursty noise the fakes accept as audio.

    The fake speech-to-text socket ignores content, so this only needs to look like
    something a microphone would send.
    """
    random.seed(11)
    total = int(SAMPLE_RATE * seconds)
    out = bytearray()
    for index in range(total):
        envelope = 0.5 + 0.5 * math.sin(2 * math.pi * 0.7 * index / SAMPLE_RATE)
        value = random.uniform(-1, 1) * 0.18 * envelope
        out += int(max(-1.0, min(1.0, value)) * 32767).to_bytes(2, "little", signed=True)
    return bytes(out)


def tts_pcm(text, language="hi-IN"):
    """Generate speech with Sarvam TTS, so a probe can run with no audio file."""
    import requests

    key = (os.environ.get("SARVAM_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("SARVAM_API_KEY is not set, so --tts cannot run")
    response = requests.post(
        "https://api.sarvam.ai/text-to-speech",
        headers={"api-subscription-key": key, "Content-Type": "application/json"},
        json={"text": text, "language_code": language, "model": "bulbul:v3",
              "speaker": "shubh", "speech_sample_rate": "16000"},
        timeout=120,
    )
    if response.status_code != 200:
        raise RuntimeError("TTS failed (HTTP %d): %s"
                           % (response.status_code, response.text[:200]))
    import base64

    data = base64.b64decode(response.json()["audios"][0])
    temp = HERE / "sessions" / "_tts.wav"
    temp.parent.mkdir(parents=True, exist_ok=True)
    temp.write_bytes(data)
    pcm, seconds = read_wav_pcm(temp)
    temp.unlink(missing_ok=True)
    return pcm, seconds


def frames(pcm, size=FRAME_BYTES):
    for offset in range(0, len(pcm), size):
        chunk = pcm[offset:offset + size]
        if len(chunk) < size:
            chunk = chunk + b"\x00" * (size - len(chunk))
        yield chunk


# ------------------------------------------------------------------ fake stack
class FakeStack:
    """Starts mock_sarvam, mock_llm and mock_tavily and points the app at them.

    Used by --mock, so every probe can be run without keys, credits or a microphone.
    """

    def __init__(self):
        self.servers = []
        self.tasks = []
        self.ports = {}
        self.saved = {}

    async def __aenter__(self):
        import uvicorn

        import mock_llm
        import mock_sarvam
        import mock_tavily

        async def start(name, app):
            port = free_port()
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                   log_level="error"))
            self.servers.append(server)
            self.tasks.append(asyncio.create_task(server.serve()))
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.05)
            self.ports[name] = port
            return port

        llm_port = await start("llm", mock_llm.app)
        tavily_port = await start("tavily", mock_tavily.app)
        sarvam_port = free_port()
        import websockets

        handler_args = type("Args", (), {"host": "127.0.0.1", "port": sarvam_port,
                                         "drop_after": 0.0, "fail": 0})()
        self.sarvam = await websockets.serve(
            mock_sarvam.make_handler(handler_args), "127.0.0.1", sarvam_port)
        self.ports["sarvam"] = sarvam_port

        self.saved = {k: os.environ.get(k) for k in
                      ("SARVAM_API_KEY", "SARVAM_WS_URL", "LLM_BASE_URL",
                       "TAVILY_API_KEY", "TAVILY_BASE_URL")}
        os.environ["SARVAM_API_KEY"] = "mock-key"
        os.environ["SARVAM_WS_URL"] = ("ws://127.0.0.1:%d/speech-to-text-realtime/ws"
                                       % sarvam_port)
        os.environ["LLM_BASE_URL"] = "http://127.0.0.1:%d/v1" % llm_port
        os.environ["TAVILY_API_KEY"] = "mock-key"
        os.environ["TAVILY_BASE_URL"] = "http://127.0.0.1:%d" % tavily_port
        return self

    async def __aexit__(self, *exc):
        for server in self.servers:
            server.should_exit = True
        for task in self.tasks:
            try:
                await asyncio.wait_for(task, timeout=5)
            except Exception:
                pass
        try:
            self.sarvam.close()
            await self.sarvam.wait_closed()
        except Exception:
            pass
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


async def start_app(port=None):
    """Start the real app in this process. Returns (server, task, port)."""
    import uvicorn

    import app as app_module

    port = port or free_port()
    server = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port,
                                           log_level="error"))
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    if not server.started:
        raise RuntimeError("the app did not start on port %d" % port)
    return server, task, port


async def stop_app(server, task):
    server.should_exit = True
    try:
        await asyncio.wait_for(task, timeout=10)
    except Exception:
        pass


def keys_present():
    return {
        "sarvam": bool((os.environ.get("SARVAM_API_KEY") or "").strip()),
        "tavily": bool((os.environ.get("TAVILY_API_KEY") or "").strip()),
        "llm": bool((os.environ.get("SARVAM_API_KEY") or "").strip()),
    }
