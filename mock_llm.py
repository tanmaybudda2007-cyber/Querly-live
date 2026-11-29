#!/usr/bin/env python3
"""
A fake chat-completions server, so the notes panel can be tested without spending
credits or needing a second key.

IT DOES NOT THINK. It pattern-matches the prompt and replays a canned reply in the
same shape Sarvam's /v1/chat/completions returns, which is enough to prove the panel,
the prompt building, the JSON parsing and the error paths all work.

    python mock_llm.py                       # http://127.0.0.1:8790/v1
    python mock_llm.py --fail 429            # answer every call with that HTTP status
    python mock_llm.py --prose               # ignore the JSON format, reply in prose

Then point the app at it (PowerShell):

    $env:LLM_BASE_URL="http://127.0.0.1:8790/v1"
    python app.py
"""

from __future__ import annotations

import argparse
import json
import sys

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Mock chat completions")

SETTINGS = {"fail": 0, "prose": False, "calls": 0}

TOPICS = [
    "Whether to ship realtime transcription this week",
    "How much latency the investor demo can tolerate",
    "Which model to use for the archive re-transcription",
]

POINTS = [
    "The team wants to ship the realtime path before Friday.",
    "Partials arrive in under a second, so the latency worry is resolved.",
    "Wednesday was proposed for the investor demo.",
    "Someone still has to re-transcribe the archive with a bigger model.",
]

QUESTIONS = [
    "What latency does the demo actually need?",
    "Who owns the archive re-transcription?",
]


def reply_text(prompt):
    """Canned answer shaped by what the prompt is asking for."""
    SETTINGS["calls"] += 1
    turn = SETTINGS["calls"]

    if "Question:" in prompt:
        return ("They agreed to ship this week and to demo on Wednesday, provided the "
                "partial transcripts stay under one second. (mock answer #%d)" % turn)

    if "Extract ONLY claims" in prompt:
        if any(word in prompt.lower() for word in ("mg", "dose", "tablet", "metformin")):
            return json.dumps([{
                "claim": "The maximum dose of metformin is 2550 mg per day.",
                "kind": "number", "domain": "pharma", "entity": "metformin",
                "query": "metformin maximum daily dose mg",
                "evidence": "maximum dose 2550 mg per day"}])
        if any(word in prompt.lower() for word in ("concrete", "cement", "scaffold",
                                                   "height")):
            return json.dumps([{
                "claim": "Falls from height are one of the biggest causes of workplace deaths.",
                "kind": "regulation", "domain": "construction", "entity": "HSE",
                "query": "falls from height workplace deaths HSE",
                "evidence": "falls from height sabse bada risk hai site pe"}])
        return json.dumps([
            {"claim": "Students on a Canadian study permit can work 40 hours a week.",
             "kind": "visa", "entity": "Canada",
             "query": "Canada study permit work hours per week",
             "evidence": "study permit pe 40 hours kaam kar sakte hain"},
            {"claim": "Melbourne tuition for international students is AUD 45,000 a year.",
             "kind": "fee", "entity": "University of Melbourne",
             "query": "University of Melbourne international tuition fees",
             "evidence": "Melbourne mein tuition fees 45,000 Australian dollars hai"},
        ])

    if "Check one claim" in prompt:
        if "metformin" in prompt.lower():
            return json.dumps({
                "verdict": "supported",
                "why": "The FDA label states the same maximum.",
                "quote": "Maximum 2550 mg per day",
            })
        if "falls from height" in prompt.lower():
            return json.dumps({
                "verdict": "supported",
                "why": "HSE says the same thing.",
                "quote": "Falls from height remain one of the biggest causes of workplace deaths",
            })
        if "40 hours" in prompt:
            return json.dumps({
                "verdict": "contradicted",
                "why": "The official page says 24 hours per week, not 40.",
                "quote": "up to 24 hours per week off campus",
            })
        return json.dumps({
            "verdict": "supported",
            "why": "A figure was mentioned on the page.",
            "quote": "a sentence that is definitely not on the retrieved page",
        })

    if '"topic"' in prompt:
        if SETTINGS["prose"]:
            return ("The conversation is about shipping realtime transcription this week. "
                    "They discussed latency and picked Wednesday for the demo.")
        return json.dumps({
            "topic": TOPICS[(turn - 1) % len(TOPICS)],
            "points": POINTS[: 2 + (turn % 3)],
            "questions": QUESTIONS[: 1 + (turn % 2)],
            "lookup": "Sarvam realtime speech-to-text pricing per minute" if turn % 2 else None,
        })

    # compress prompt
    return "Earlier in the conversation: %s" % (
        "the team discussed shipping realtime transcription and its latency.")


@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def completions(request: Request):
    if SETTINGS["fail"]:
        return JSONResponse(
            {"error": {"message": "mock failure", "type": "mock"}},
            status_code=SETTINGS["fail"],
        )
    try:
        body = await request.json()
    except Exception:
        body = {}
    messages = body.get("messages") or []
    prompt = ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("content"):
            prompt = str(message["content"])
            break
    return JSONResponse({
        "id": "mock-%d" % SETTINGS["calls"],
        "object": "chat.completion",
        "model": body.get("model", "mock-model"),
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": reply_text(prompt)},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": len(prompt) // 4, "completion_tokens": 60},
    })


def main():
    parser = argparse.ArgumentParser(description="Fake chat completions server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--fail", type=int, default=0,
                        help="reply to every call with this HTTP status")
    parser.add_argument("--prose", action="store_true",
                        help="answer the notes prompt in prose instead of JSON")
    args = parser.parse_args()
    SETTINGS["fail"] = args.fail
    SETTINGS["prose"] = args.prose
    print("mock chat completions on http://%s:%d/v1" % (args.host, args.port), flush=True)
    print("(this is a fake: it replays canned replies)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="error")


if __name__ == "__main__":
    sys.exit(main())
