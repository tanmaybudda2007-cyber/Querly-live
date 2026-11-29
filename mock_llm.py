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


def transcript_of(prompt):
    """Only the NEW transcript part of a claim prompt, so words in the instructions
    themselves ("dosage", "standard") cannot steer the canned answer."""
    if "New transcript:" not in prompt:
        return prompt
    part = prompt.split("New transcript:", 1)[1]
    for end in ("\nList the claims", "\nExtract ONLY claims"):
        if end in part:
            part = part.split(end, 1)[0]
    return part


# A good answer for the three fixture conversations, one entry per claim, keyed by the
# words that must be in the transcript batch. It includes one deliberate mistake (60%
# for a 50% claim) so the number guard is exercised. This tests the plumbing and the
# scorer, NOT the model: run eval_claims.py without --mock for that.
FIXTURE_CLAIMS = [
    ("edtech market already around $7 billion",
     {"claim": "India's edtech market is around $7 billion.", "type": "fact",
      "priority": "medium", "query": "India edtech market size billion",
      "question": "Where does the $7 billion figure come from, and for which year?",
      "evidence": "India ka edtech market already around $7 billion ka hai"}),
    ("easily double ho jayega",
     {"claim": "The Indian edtech market will double in the next 5 years.",
      "type": "opinion", "priority": "low",
      "question": "What growth rate is that 5-year doubling based on?",
      "evidence": "next 5 years mein easily double ho jayega"}),
    ("perform significantly better",
     {"claim": "Students on the platform perform significantly better than classroom "
               "students.", "type": "vague", "priority": "medium",
      "question": "Better on what measure, and compared with which students?",
      "evidence": "perform significantly better than traditional classroom students"}),
    ("42% improvement",
     {"claim": "Students' test scores improved by 42% within 3 months.", "type": "own",
      "priority": "high",
      "question": "What was the sample size for the 42%, and was there a control group?",
      "evidence": "students ki test scores mein 42% improvement aaya hai within just 3 months"}),
    ("AI tutors are obviously going to replace",
     {"claim": "AI tutors will replace most traditional coaching institutes.",
      "type": "opinion", "priority": "low", "question": "",
      "evidence": "AI tutors are obviously going to replace most of them"}),
    ("partnered with some of India's biggest",
     {"claim": "The company has partnered with some of India's biggest educational "
               "institutions.", "type": "vague", "priority": "medium",
      "question": "Are these signed partnerships or ongoing discussions?",
      "evidence": "partnered with some of India's biggest educational institutions"}),
    ("traction has been phenomenal",
     {"claim": "The startup's traction has been phenomenal.", "type": "vague",
      "priority": "medium",
      "question": "What are the actual numbers: paying users, revenue, retention?",
      "evidence": "the traction has been phenomenal"}),
    ("clinically researched ingredients",
     {"claim": "The formulation uses clinically researched ingredients.", "type": "vague",
      "priority": "medium", "question": "Which clinical studies, and on which ingredients?",
      "evidence": "Ismein clinically researched ingredients use kiye gaye hain"}),
    ("almost 70% adults",
     {"claim": "Almost 70% of adults in India suffer from vitamin deficiencies.",
      "type": "fact", "priority": "high", "query": "India adults vitamin deficiency percent",
      "question": "Which national study is the 70% from?",
      "evidence": "almost 70% adults vitamin deficiencies se suffer kar rahe hain"}),
    ("uses Vitamin D3",
     {"claim": "Their formulation contains Vitamin D3.", "type": "own", "priority": "low",
      "question": "How much D3 per dose?",
      "evidence": "Our formulation uses Vitamin D3"}),
    ("immunity significantly improve",
     {"claim": "The product significantly improves patients' immunity within 2 weeks.",
      "type": "own", "priority": "high",
      "question": "Is there clinical trial data for immunity improving within 2 weeks?",
      "evidence": "patients ki immunity significantly improve hoti hai within 2 weeks"}),
    ("doctors across multiple hospitals",
     {"claim": "Doctors across multiple hospitals recommend this formulation.",
      "type": "own", "priority": "medium", "question": "Which hospitals, and can we speak to them?",
      "evidence": "doctors across multiple hospitals are already recommending this formulation"}),
    ("completely safe",
     {"claim": "The product is completely safe with practically no side effects.",
      "type": "own", "priority": "high",
      "question": "Has it been tested for contraindications and adverse reactions?",
      "evidence": "our product is completely safe because it contains natural ingredients"}),
    ("reduce operational costs",
     {"claim": "The platform reduces operational costs by a significant margin.",
      "type": "vague", "priority": "medium", "question": "By how much, measured how?",
      "evidence": "can reduce operational costs by a significant margin"}),
    ("productivity increased by almost 60%",
     {"claim": "A mid-sized client's employee productivity increased by almost 60%.",
      "type": "own", "priority": "high",
      "question": "How was the 60% productivity increase measured?",
      "evidence": "their employee productivity increased by almost 60%"}),
    ("cross $1 trillion by 2030",
     {"claim": "The global AI market is expected to cross $1 trillion by 2030.",
      "type": "opinion", "priority": "low", "question": "Whose forecast is that?",
      "evidence": "The global AI market is expected to cross $1 trillion by 2030"}),
    ("thousands of requests simultaneously",
     {"claim": "The system can process thousands of requests simultaneously.",
      "type": "vague", "priority": "medium",
      "question": "What is the measured throughput and latency under load?",
      "evidence": "can process thousands of requests simultaneously"}),
    ("makes intelligent decisions autonomously",
     {"claim": "The platform understands context and makes intelligent decisions "
               "autonomously.", "type": "vague", "priority": "medium",
      "question": "Which decisions does it make without human approval?",
      "evidence": "our platform understands context and makes intelligent decisions autonomously"}),
    ("support costs by up to 80%",
     {"claim": "Companies reduced customer support costs by up to 80%.", "type": "own",
      "priority": "high", "question": "Is the 80% from an independently verified case study?",
      "evidence": "reduce their customer support costs by up to 80% after implementation"}),
    ("integration takes barely 24 hours",
     {"claim": "Integration takes about 24 hours.", "type": "own", "priority": "medium",
      "question": "What does the 24 hours include?",
      "evidence": "integration takes barely 24 hours"}),
    # the listener's lines, which the real model listed as claims in the first run
    ("70% deficiency ka source kya hai",
     {"claim": "70% deficiency ka source kya hai? Is that based on a national study?",
      "type": "vague", "priority": "medium", "question": "",
      "evidence": "70% deficiency ka source kya hai? Is that based on a national study?"}),
    ("60% productivity increase sounds impressive",
     {"claim": "60% productivity increase sounds impressive", "type": "vague",
      "priority": "medium", "question": "",
      "evidence": "60% productivity increase sounds impressive"}),
    ("replace 50% of enterprise",
     {"claim": "AI agents will replace 60% of enterprise software workflows.",
      "type": "opinion", "priority": "low", "question": "",
      "evidence": "AI agents will replace 50% of enterprise software workflows"}),
    ("replace 50% of enterprise",
     {"claim": "AI agents will replace 50% of enterprise software workflows within three "
               "years.", "type": "opinion", "priority": "low", "question": "",
      "evidence": "AI agents will replace 50% of enterprise software workflows"}),
]


def fixture_reply(prompt):
    said = transcript_of(prompt)
    picked = [claim for marker, claim in FIXTURE_CLAIMS if marker in said]
    if not picked:
        return None
    return json.dumps([dict(claim, domain="test", entity="") for claim in picked])


def reply_text(prompt):
    """Canned answer shaped by what the prompt is asking for."""
    SETTINGS["calls"] += 1
    turn = SETTINGS["calls"]

    if "Question:" in prompt:
        return ("They agreed to ship this week and to demo on Wednesday, provided the "
                "partial transcripts stay under one second. (mock answer #%d)" % turn)

    if "Extract ONLY claims" in prompt or "List the claims" in prompt:
        fixture = fixture_reply(prompt)
        if fixture is not None:
            return fixture
        said = transcript_of(prompt).lower()
        if any(word in said for word in ("mg", "dose", "tablet", "metformin")):
            return json.dumps([{
                "claim": "The maximum dose of metformin is 2550 mg per day.",
                "kind": "number", "domain": "pharma", "entity": "metformin",
                "query": "metformin maximum daily dose mg",
                "evidence": "maximum dose 2550 mg per day"}])
        if any(word in said for word in ("concrete", "cement", "scaffold", "height")):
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
