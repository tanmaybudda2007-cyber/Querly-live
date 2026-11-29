"""LLM notes for a live transcript.

This is the part of the old backend/live.py worth keeping, lifted out of its audio
code: a running summary for everything older than a window, the recent transcript
word for word, and only the part that is new since the last update. That keeps every
call small and bounded, so a 40-minute meeting costs the same per call as a 4-minute
one.

The model is asked for a small JSON object (topic / points / questions / lookup) so
the page can lay it out in fixed sections instead of dumping prose. If the model
answers in prose anyway, `parse_notes` falls back to using the text as-is rather
than losing the update.

Everything here is synchronous and touches no event loop; app.py runs it in a worker
thread so a slow model can never hold up the transcript.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time

import requests

DEFAULT_BASE_URL = "https://api.sarvam.ai/v1"
DEFAULT_MODEL = "sarvam-105b-conversations"

NOTES_PROMPT = """You are taking notes on a live conversation, from an automatic transcript \
in {language}. The transcript may mix Hindi and English and contain recognition mistakes; \
read past them using the context.

Running summary of the earlier part:
{summary}

Recent transcript, word for word:
{recent}

New since your previous notes:
{new}

Your previous notes:
{previous}

Update the notes. Reply with ONLY a JSON object, no other text, in exactly this shape:
{{
  "topic": "one short line: what is being discussed right now",
  "points": ["3 to 6 bullets, the most important things said, in the order they came up"],
  "questions": ["0 to 3 open questions or decisions still pending"],
  "lookup": "one thing worth looking up to help this conversation, or null"
}}
Keep whatever is still true from your previous notes and fold in the new material. \
Write in English. Keep every bullet under 18 words. No markdown, no asterisks."""

COMPRESS_PROMPT = """You are maintaining a running summary of a long conversation, from an \
automatic transcript in {language}. It may mix Hindi and English and contain recognition \
mistakes.

Running summary so far:
{summary}

Next part of the transcript:
{transcript}

Rewrite the summary so it also covers the next part. Keep every fact, name, number, date \
and decision. Drop filler and repetition. Output only the summary, in English."""

QUESTION_PROMPT = """You are answering a question about a live conversation, from an \
automatic transcript in {language}.

Summary of the earlier part:
{summary}

Transcript:
{transcript}

Question: {question}

Answer in English, in at most three sentences, using only what the conversation says. \
If it does not cover the question, say so plainly."""


class LLMError(RuntimeError):
    """A readable failure from the model provider."""


def base_url():
    return (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def model_name():
    return os.environ.get("LLM_MODEL") or DEFAULT_MODEL


def api_key():
    return (os.environ.get("SARVAM_API_KEY") or "").strip()


def reasoning_effort(model=None):
    """Only the reasoning model needs this.

    sarvam-105b thinks before it writes: on the notes prompt it can spend 2-3k tokens
    reasoning and, on a small budget, return nothing at all or half-written JSON.
    sarvam-105b-conversations does not reason, answers the same prompt in under a
    second, and is the default for that reason. 'low' is only sent when the reasoning
    model is actually in use; LLM_REASONING_EFFORT overrides either way.
    """
    value = os.environ.get("LLM_REASONING_EFFORT")
    if value is not None:
        return value.strip() or None
    chosen = model or model_name()
    if "sarvam" in base_url() and chosen == "sarvam-105b":
        return "low"
    return None


def max_tokens_for(kind):
    default = {"notes": 4000, "ask": 3000, "compress": 3000}[kind]
    try:
        return int(os.environ.get("LLM_MAX_TOKENS") or default)
    except (TypeError, ValueError):
        return default


def describe_llm_error(exc):
    """Turn a provider failure into something worth showing on screen."""
    text = str(exc) or exc.__class__.__name__
    status = getattr(exc, "status_code", None)
    if status is None:
        match = re.search(r"\b(401|402|403|404|422|429|500|502|503)\b", text)
        status = int(match.group(1)) if match else None
    if status in (401, 403):
        return ("The notes model rejected the API key (HTTP %s). Check SARVAM_API_KEY."
                % status)
    if status == 402:
        return "The notes model says the account is out of credits (HTTP 402)."
    if status == 429:
        return "The notes model is rate limiting (HTTP 429). Notes will catch up."
    if status == 404:
        return ("The notes model endpoint was not found (HTTP 404). Check LLM_BASE_URL "
                "and LLM_MODEL.")
    if "timed out" in text.lower() or "timeout" in text.lower():
        return "The notes model took too long to answer. Transcription was not affected."
    if text.startswith("The notes model") or text.startswith("Could not reach"):
        return text[:250]
    return "Notes are unavailable: " + text[:200]


def _post(url, key, body, timeout):
    """One HTTP call. Returns (content, finish_reason). Raises LLMError."""
    try:
        response = requests.post(
            url,
            headers={"api-subscription-key": key, "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise LLMError("Could not reach the notes model at %s - %s" % (url, exc)) from None
    if response.status_code != 200:
        raise LLMError("HTTP %d from %s: %s"
                       % (response.status_code, url, response.text[:300]))
    try:
        payload = response.json()
    except ValueError:
        raise LLMError("The notes model did not return JSON: %s"
                       % response.text[:300]) from None
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choice = choices[0] if choices else None
    if not isinstance(choice, dict):
        raise LLMError("The notes model returned no answer: %s" % str(payload)[:250])
    message = choice.get("message") or {}
    return (message.get("content") or "").strip(), choice.get("finish_reason")


def chat(messages, model=None, temperature=0.3, max_tokens=None, timeout=120):
    """One completion, with one retry if the model ran out of room.

    sarvam-105b thinks before it answers, and how much it thinks varies a lot: the
    same prompt can finish in 1.4k tokens one minute and get cut off at 3k the next.
    A truncated reply is worse than a slow one (the JSON is half-written), so we ask
    again with double the room before giving up.
    """
    key = api_key()
    if not key:
        raise LLMError("SARVAM_API_KEY is not set, so notes are unavailable.")
    url = base_url() + "/chat/completions"
    budget = max_tokens or max_tokens_for("notes")
    effort = reasoning_effort(model)

    for attempt in (1, 2):
        body = {
            "model": model or model_name(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": budget,
        }
        if effort:
            body["reasoning_effort"] = effort
        content, finish = _post(url, key, body, timeout)
        if finish == "length":
            if attempt == 1:
                budget = min(budget * 2, 8000)
                continue
            raise LLMError(
                "The notes model kept running out of tokens before finishing (it "
                "spends tokens thinking first). Raise LLM_MAX_TOKENS, or set "
                "LLM_REASONING_EFFORT=low.")
        if not content:
            raise LLMError("The notes model returned an empty answer.")
        return content
    raise LLMError("The notes model could not finish an answer.")


def parse_notes(text):
    """Pull the JSON object out of a reply, however chatty the model was.

    Falls back to treating the whole reply as a paragraph, so an update is never
    lost just because the model ignored the format.
    """
    notes = {"topic": "", "points": [], "questions": [], "lookup": "", "raw": ""}
    if not text:
        return notes
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned, flags=re.MULTILINE).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(cleaned[start:end + 1])
        except ValueError:
            data = None
        if isinstance(data, dict):
            topic = data.get("topic")
            notes["topic"] = topic.strip() if isinstance(topic, str) else ""
            for key in ("points", "questions"):
                value = data.get(key)
                if isinstance(value, list):
                    notes[key] = [str(v).strip() for v in value
                                  if str(v).strip() and str(v).strip().lower() != "null"][:6]
                elif isinstance(value, str) and value.strip():
                    notes[key] = [value.strip()]
            lookup = data.get("lookup")
            if isinstance(lookup, str) and lookup.strip().lower() not in ("null", "none", ""):
                notes["lookup"] = lookup.strip()
            if notes["topic"] or notes["points"]:
                return notes
    notes["raw"] = cleaned[:1200]
    return notes


def _stamp(entry):
    start = entry.get("start")
    if isinstance(start, (int, float)) and start >= 0:
        total = int(start)
        return "[%02d:%02d] " % (total // 60, total % 60)
    return ""


def _as_text(entries):
    return "\n".join(_stamp(e) + e["text"] for e in entries)


def _fill(template, values):
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


class Notes:
    """Holds the conversation so far and asks the model for structured notes."""

    def __init__(self, update_every=45.0, recent_chars=3000, min_chars=120, model=None):
        self.update_every = float(update_every)
        self.recent_chars = int(recent_chars)
        self.min_chars = int(min_chars)
        self.model = model
        self.lock = threading.Lock()
        self.entries = []
        self.summary = ""
        self.summarized_upto = 0
        self.updated_upto = 0
        self.previous = {}
        self.last_update_at = 0.0
        self.last_notes = None
        self.updates = 0

    # ---------------------------------------------------------------- input
    def add_line(self, text, start=None, end=None):
        if not text or not text.strip():
            return
        with self.lock:
            self.entries.append({"text": text.strip(), "start": start, "end": end,
                                 "at": time.time()})

    def unseen_chars(self):
        with self.lock:
            return sum(len(e["text"]) for e in self.entries[self.updated_upto:])

    def should_update(self):
        """True when there is enough new material and enough time has passed."""
        with self.lock:
            if self.updated_upto >= len(self.entries):
                return False
            new_chars = sum(len(e["text"]) for e in self.entries[self.updated_upto:])
        if new_chars < self.min_chars:
            return False
        return (time.time() - self.last_update_at) >= self.update_every

    # ------------------------------------------------------------- internals
    def _language(self):
        return "Hindi or English (mixed)"

    def _compress(self, entries):
        """Fold the oldest entries into the running summary, one window at a time."""
        while True:
            with self.lock:
                first = self.summarized_upto
                if first >= len(entries) - 1:
                    return
                tail_chars = sum(len(e["text"]) for e in entries[first:])
                if tail_chars <= self.recent_chars:
                    return
                summary = self.summary
            # Take entries until the rest fits in the window, but never more than
            # one window's worth in a single call.
            k = first + 1
            folded = 0
            while k < len(entries) - 1:
                folded += len(entries[k - 1]["text"])
                remaining = sum(len(e["text"]) for e in entries[k:])
                if remaining <= self.recent_chars or folded >= self.recent_chars:
                    break
                k += 1
            part = entries[first:k]
            if not part:
                return
            prompt = _fill(COMPRESS_PROMPT, {
                "language": self._language(),
                "summary": summary or "(empty)",
                "transcript": _as_text(part),
            })
            self.summary = chat([{"role": "user", "content": prompt}], model=self.model,
                                max_tokens=max_tokens_for("compress")).strip()
            with self.lock:
                self.summarized_upto = k

    def _window(self, entries):
        """Split entries into (already seen word for word, new since last notes)."""
        with self.lock:
            seen_from = max(self.summarized_upto, min(self.updated_upto, len(entries)))
            recent = entries[self.summarized_upto:seen_from]
            new = entries[seen_from:]
        return recent, new

    # ---------------------------------------------------------------- public
    def update(self, force=False):
        """Ask for fresh notes. Returns the message body sent to the page."""
        with self.lock:
            entries = list(self.entries)
        if not entries:
            raise LLMError("Nothing has been transcribed yet.")
        if not force and not self.should_update():
            return None

        self._compress(entries)
        recent, new = self._window(entries)
        if not new and not recent:
            return None

        with self.lock:
            summary = self.summary
            previous = self.previous
        prompt = _fill(NOTES_PROMPT, {
            "language": self._language(),
            "summary": summary or "(nothing yet; the conversation has just started)",
            "recent": _as_text(recent) or "(none)",
            "new": _as_text(new) or "(nothing new)",
            "previous": json.dumps(previous, ensure_ascii=False)[:1200] if previous else "(none)",
        })
        reply = chat([{"role": "user", "content": prompt}], model=self.model,
                     max_tokens=max_tokens_for("notes"))
        notes = parse_notes(reply)

        with self.lock:
            self.previous = {k: v for k, v in notes.items() if k != "raw"}
            self.updated_upto = len(entries)
            self.last_update_at = time.time()
            self.last_notes = notes
            self.updates += 1
            count = self.updates
            audio_end = entries[-1].get("end") if entries else None

        return {"type": "notes", "notes": notes, "updated_at": time.time(),
                "updates": count, "lines": len(entries), "audio_s": audio_end}

    def ask(self, question):
        """Answer a question about the conversation so far."""
        question = (question or "").strip()
        if not question:
            raise LLMError("Empty question.")
        with self.lock:
            entries = list(self.entries)
            summary = self.summary
            summarized = self.summarized_upto
        if not entries:
            raise LLMError("Nothing has been transcribed yet.")
        transcript = _as_text(entries[summarized:])
        prompt = _fill(QUESTION_PROMPT, {
            "language": self._language(),
            "summary": summary or "(nothing yet)",
            "transcript": transcript[-6000:] or "(none)",
            "question": question,
        })
        answer = chat([{"role": "user", "content": prompt}], model=self.model,
                      max_tokens=max_tokens_for("ask")).strip()
        return {"type": "answer", "question": question, "text": answer}

    def final_update(self):
        """Last pass over anything not yet covered. Returns notes or None."""
        with self.lock:
            pending = self.updated_upto < len(self.entries)
        if not pending:
            return None
        return self.update(force=True)

    def render_markdown(self):
        """A plain-text copy of the latest notes, for the session folder."""
        with self.lock:
            notes = self.last_notes
            summary = self.summary
        if not notes and not summary:
            return ""
        out = ["# Live notes", ""]
        if notes:
            if notes.get("topic"):
                out += ["## Now", "", notes["topic"], ""]
            if notes.get("points"):
                out += ["## Key points", ""] + ["- " + p for p in notes["points"]] + [""]
            if notes.get("questions"):
                out += ["## Open questions", ""] + ["- " + q for q in notes["questions"]] + [""]
            if notes.get("lookup"):
                out += ["## Worth looking up", "", notes["lookup"], ""]
            if notes.get("raw"):
                out += ["## Notes", "", notes["raw"], ""]
        if summary:
            out += ["## Running summary of the earlier part", "", summary, ""]
        return "\n".join(out)
