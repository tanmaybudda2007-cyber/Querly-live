# Querly Live — handoff brief

You are picking up an existing, working project. Read this whole file before changing
anything. It is written so you can be useful in the first ten minutes without breaking
things that took a long time to get right.

---

## 1. What this is

**Querly Live** is a realtime conversation assistant for Indian students dealing with
overseas-education consultancies. The user talks; three things happen live:

1. **Transcription** — their speech appears on screen as text, like song lyrics, in
   Hinglish (Hindi + English mixed), Latin or Devanagari script.
2. **Notes** — a side panel keeps a running summary: current topic, key points, open
   questions, one thing worth looking up.
3. **Fact checking** — claims that can be verified (fees, deadlines, test scores, visa
   rules, dosages, standards, prices) are checked against official sources, and the
   verdict is shown both in the panel and as a flag on the transcript line that said it.

The motivating problem: consultancies routinely give students wrong information about
fees, work-hour limits, PR timelines and eligibility. The tool's value is that it
distinguishes an *official* source (university, government, regulator, standards body)
from a *consultancy or aggregator* page, and never lets the latter count as evidence.

The user is a student in India (Windows 11). Their earlier project, `backend/live.py` in
the `querly-stt` repo, did chunked-Whisper live transcription plus LLM summaries. It was
superseded: chunked Whisper had a 12–25 s latency floor. This app replaces it with a
streaming ASR service.

---

## 2. Architecture (one process, deliberately)

```
browser mic
  └─ AudioWorklet (16 kHz mono, 50 ms frames, linear16)
       └─ WebSocket /ws ─────────────► app.py (FastAPI, one process)
                                         ├─ Sarvam realtime STT  (wss://)
                                         ├─ notes.py    → Sarvam chat model
                                         ├─ research.py → Tavily search + authority rules
                                         └─ retrieval.py → local file search
                                              └─ WebSocket back to the page
```

There is **one server, one `.env`, one port**. Do not split this into two services or add
a second config file; an earlier design with two live modes, two keys and clashing ports
was explicitly rejected.

**The audio path and the panel are independent.** Every LLM/search call runs in a worker
thread (`asyncio.to_thread`) or its own task, so a slow or dead model can never delay or
drop a word of transcription. This is a hard requirement, not a preference.

---

## 3. File map

| File | What it does |
|---|---|
| `app.py` | FastAPI app. Serves the page, runs the `/ws` endpoint, owns the session folder, wires the three subsystems. All client/server message shapes live here. |
| `static/index.html` | The whole UI in one file: layout, CSS, AudioWorklet (as an inline string), all client JS. |
| `notes.py` | LLM notes: rolling summary + compress + recent window, so prompt size stays flat however long the meeting runs. Also owns `chat()` and `max_tokens_for()`, used by research. |
| `research.py` | The fact-checking engine: claim extraction, Tavily search client, **authority classifier**, judge, and the quote guard. This is the most important file to understand. |
| `retrieval.py` | Local file search over `FILES_DIRS` (keyword scoring, no embeddings). |
| `diaglib.py` | Shared helpers for the probes (env, wav reading, fake-server stack, PASS/FAIL reporting). |
| `check_audio.py` | Probe: is the audio the right shape? No keys needed. |
| `check_transcription.py` | Probe: is transcription fast, does text appear while speaking? |
| `check_factcheck.py` | Probe: is a claim extracted, searched and judged? Prints the whole chain. |
| `check_live.py` | Probe: the whole app, live, with a timeline and latency summary. |
| `check_web.py` | One real Tavily call, to prove the key works on this machine. |
| `selftest.py` | 197 checks. Starts fake services in-process; needs no keys. |
| `eval_claims.py` | Scores the claim engine on `fixtures/` against `fixtures/expected.json`: recall, category, priority, precision. Real model by default, no search credits unless `--search`. |
| `tests/page_restart.js` | Browser test of the page itself: three sessions in a row, server faked in the browser. Needs Node + Playwright (`node tests/page_restart.js`). Run it after any change to `static/index.html`: `selftest.py` never clicks the page. |
| `fixtures/` | Real test conversations (one utterance per line), `expected.json`, and the tester's notes. |
| `CHANGES_v11.md` | What v11 changed and why, for the team. |
| `mock_sarvam.py`, `mock_llm.py`, `mock_tavily.py` | Fakes that speak the real wire protocols, so everything can be tested with no keys and no credits. |
| `RUN_WINDOWS.md` | The user-facing setup guide. Keep it accurate. |

---

## 4. The rules that make this trustworthy — do not break these

These are the product. If you change behaviour, preserve them or ask first.

1. **Only an official source can support or contradict a claim.** A consultancy or
   aggregator page may be *shown* as context but never as evidence. `research.TIER_ORDER`
   and `is_official()` enforce this.
2. **A verdict must carry a quote, and the quote must appear in the retrieved text.**
   If the model answers from memory, the quote will not match and `judge()` downgrades the
   verdict to `unclear`. This catches a confident model that invents a contradiction.
3. **"Official" is decided mechanically, never by asking the model.** Government domains,
   university domains, a named list of regulators/standards bodies, or a site that
   describes itself as the official one. **MIT's admissions site is `mitadmissions.org`,
   not `mit.edu`** — MIT says so on its own about page — so a naive `.edu` filter would
   throw away the best source on the topic. That case is why rule 3 exists.
4. **No flag is better than a wrong flag.** A claim is only attached to a transcript line
   when its `evidence` (words the model copied verbatim from the transcript) actually
   appears in that line, at ≥50% token-run match (`research.locate`). Otherwise the claim
   is still checked and shown in the panel, just not pinned to a line.
5. **The panel never blocks the transcript.** See §2.
6. **Only `fact` claims are searched.** A claim is typed `fact / own / vague / opinion` by
   the model; the speaker's own claims, vague claims and opinions are listed with a
   follow-up question but never searched, because no web page can confirm them and a
   same-topic page was being read as support.
7. **Every number in a claim must have been said** in the line it was pinned to (or the
   batch, if unpinned). `research.numbers_said` drops it otherwise. A `supported` verdict
   also needs the claim's number in the quote. Mechanical, never the model.
8. **"Unverified" is never "false".** Five categories: supported, contradicted,
   unverified, needs_context, opinion. Only an official source quote can produce the first
   two.
9. **Never ship a key.** `.env` is not in the zip on purpose; re-extracting must not
   overwrite the user's key. Keys live only in `.env` and are read via `os.environ`.

---

## 5. Current state — verified

**Version:** v11. `selftest.py`: **197 checks**. In the v11 sandbox only the sections that
do not need FastAPI/websockets could be run (notes, retrieval, research, claim engine,
industry, fixtures: all passing, the last two via an in-process stand-in for the fakes).
The socket scenarios, including the new stop-flush one, must be confirmed on Windows.

Measured against the **real** services (not the fakes):

| What | Measured |
|---|---|
| Connect to Sarvam realtime | 0.05–0.11 s |
| First word after you start speaking | **0.34 s** (Hindi pinned) / 0.73 s (auto-detect) |
| Line finalises after you stop | **0.58–0.61 s** |
| Notes update round trip | 0.1–0.6 s |
| Answer to a question | 0.2–0.3 s |

Two hard-won facts, both encoded in the code and in tests:

- **`sarvam-105b` is a reasoning model and silently breaks the panel.** It spends
  2,000–3,000 tokens thinking, so on a small budget it returns `content: null`, and on a
  slightly larger one half-written JSON — both with HTTP 200. The default is
  `sarvam-105b-conversations` (non-reasoning, 0.4 s). If the reasoning model is used,
  `notes.reasoning_effort()` sends `low` and `chat()` retries once at double the budget.
- **`auto` language detection costs accuracy on short utterances.** With
  `language_code=auto`, the first ~0.7 s of every utterance comes back as English guesses
  (`", How are you?"` for Hindi speech) before it settles. The page defaults to `hi-IN`
  for that reason.

---

## 6. Current state — NOT verified, and known gaps

Be honest with the user about these; do not claim more than this.

- **The Tavily search leg has never run against the real API from my sandbox** — the
  egress allowlist blocks `api.tavily.com`. Everything is tested against `mock_tavily.py`,
  which mirrors the documented response shape. `python check_web.py` exists precisely so
  the user can prove the real call works on their machine (costs 1 credit).
- **The microphone and the browser permission prompt** have not been exercised; only
  synthetic 16 kHz audio through the same WebSocket.
- **Industry and language coverage in the wild is weak.** The user ran 8–9 conversations
  across industries and reported: better in pure English than mixed; better for
  technology than pharma, construction or education; sometimes picking up the wrong
  information and not flagging claims. Three systemic causes were found and fixed in v9
  (§7), but the user's actual transcripts were never received, so **there may be a fourth
  cause nobody has seen yet.**
- **PDFs and JS-only pages are not read.** Admissions pages are often PDFs, so those come
  back as links, not verdicts.
- **University domains outside `.edu`/`.ac.xx`** (Germany's `tum.de`, Canada's
  `utoronto.ca`) are classified third-party unless the page calls itself official.
  Conservative, and a real limitation.

---

## 7b. Distribution (v11.2)

The code lives in a public GitHub repo (see `update.json`). Users install once with
`install.ps1` (`irm .../install.ps1 | iex`) and then start Querly from a desktop icon
(`Querly.bat` → `launcher.py`). `launcher.py` asks the GitHub API for the branch head, and
if it differs from `.querly_version` it downloads that commit's zip and copies in changed
files only, never `.env`, `sessions/` or local-only files. **So every push to `main`
reaches every user on their next start.** Push only what passes `selftest.py`, and say in
the commit message what changed: the launcher shows the user its first line.
No more hand-delivered zips; that is how versions got lost before.

## 7a. What changed in v11

See `CHANGES_v11.md`. In short: five categories, priority, a follow-up question per claim;
only public facts searched; the last ~20 s before stop are now checked (they were dropped);
the third claim of a cycle is no longer discarded; number guard; same-site sources merged;
prompts no longer show the model `{{ }}`; `fixtures/` + `eval_claims.py` for measurement.
v10 fixed Devanagari tokenising (`\w` excluded vowel signs, fragmenting words).

**Lineage, because it confused everyone once:** `querly-live.zip` (original) =
`querly-live-new.zip` (identical, Vignesh's changes were never in it) → v9 (Indus) → v10 →
v11. Vignesh's five-category version was never recovered; v11 reimplements his brief.

## 7. What changed in v9 (the fixes for the industry/language report)

1. **The claim-extraction prompt was written for education.** It said "the speakers may be
   a student and an education consultancy" and asked for "tuition, IELTS, visa rules". In
   a pharma or construction conversation that returned nothing (nothing flagged) or bent
   the speech into education-shaped claims (wrong information flagged). It is now
   industry-neutral, and each claim carries a `domain` that is passed to the judge.
2. **The official-source list was education-only.** `who.int`, `iso.org`, `ice.org.uk`,
   `nice.org.uk`, `astm.org`, `fidic.org` were all "third-party", so a pharma claim found
   the WHO page and was reported as "no official source". Added `OFFICIAL_BODIES` (health,
   standards/engineering/safety, education/testing, finance) plus `.int`.
3. **The matcher was ASCII-only.** `[^a-z0-9]` normalisation turned Devanagari evidence
   into an empty string, so `locate()` returned `None` and the claim was never pinned to a
   line — no flag, no error, nothing in any log. Now Unicode (`\w`), and the
   `CHECKABLE` gate covers Hinglish and Devanagari trigger words.
4. Added: when a verdict is `unclear` and the excerpt is under 800 characters, re-search
   that one official site (`include_domains`, restrict mode) and judge again. A nav page
   reading as "could not confirm" is indistinguishable from "not flagging" to a user.

---

## 8. How to run and test (Windows 11, PowerShell)

```powershell
cd C:\Users\<you>\querly-live
python -m pip install -r requirements.txt

python selftest.py              # 124 checks, no keys needed
python check_audio.py           # no keys
python check_transcription.py --mock
python check_factcheck.py --mock
python check_live.py --mock     # watch the whole pipeline with a timeline

python check_web.py             # ONE real Tavily call, needs the key
python app.py                   # the real thing, then open the printed URL
```

`--mock` runs any probe against the local fakes: no keys, no credits, no microphone. Use
it constantly while developing; it is the fastest feedback loop in the project.

Keys live in `.env` next to `app.py`:

```
SARVAM_API_KEY=...     # speech-to-text, chat model, TTS
TAVILY_API_KEY=...     # web search
FILES_DIRS=C:\Users\<you>\Documents    # optional, enables the local file lookup
```

`LLM_MODEL`, `LLM_REASONING_EFFORT`, `LLM_MAX_TOKENS`, `TAVILY_DEPTH`, `LLM_DISABLED`,
`SARVAM_WS_URL`, `TAVILY_BASE_URL` are documented in `RUN_WINDOWS.md`.

---

## 9. What to do next, in priority order

0. **Run `python eval_claims.py` with the real key** and read the numbers per fixture. The
   fake model reaches 100% by construction; only the real model's recall and precision
   mean anything. Tune the prompt against these numbers, not by impression.

1. **Get the user's real failing conversations.** Three are now in `fixtures/` (edtech
   pitch, supplement sales, enterprise SaaS) with expected answers. Add the rest. They have 8–9 transcripts across
   industries. Ask for them as plain `.txt` (one conversation per file, one utterance per
   line) and add them to `fixtures/`. Then run
   `python check_factcheck.py --file fixtures/<name>.txt` and look at what is missed.
   **Every bug you fix should get a fixture and a `selftest.py` check**, so it cannot
   silently regress. This is the highest-value work available.
2. **Improve Hinglish handling.** Specifically: does the extractor return claims for a
   transcript in Devanagari? Does `locate()` pin them? Is the `CHECKABLE` gate too narrow
   for code-mixed speech? Add Hinglish fixtures as you go.
3. **Watch for over-triggering and under-triggering.** `check_every` (default 20 s),
   `max_per_cycle` (2), `max_per_session` (30) and `min_chars` are the knobs. More checks
   means more credits and more noise; the user cares about precision more than volume.
4. **Only then** consider new features (web-search-driven "look this up" for arbitrary
   topics, Drive/tabs integration, PDF extraction). Do not start these before the
   precision work in 1–3 is done.

---

## 10. How to work on this without breaking it

- **Run `python selftest.py` before and after every change.** If a check fails, fix the
  code, not the check — unless the check itself is wrong, in which case say so explicitly
  and explain why.
- **Do not rewrite the audio path, the WebSocket message shapes, or the `/ws` contract.**
  They are verified against the live service. If you must change a message, change both
  sides and add a check.
- **Add a test for every bug**, ideally one that fails before your fix. Several checks in
  `selftest.py` exist because a bug was found: the last utterance's final being lost on
  stop, `mitadmissions.org` being classified as an agent site, a truncated JSON reply
  looking like an empty panel, a Devanagari claim never being pinned to a line.
- **Prefer mechanical checks over model judgement** wherever a decision matters
  (authority, quote verification, attribution). The model is the least reliable component.
- **Never paste a key into a file, a commit, or a chat.** If you need one for a test, the
  fakes exist so you don't.
- **Be honest in your summaries.** Say what you verified and how, and say plainly what you
  did not run. The user has been burned by changes that were described but not in the zip
  they received — if you deliver a zip, verify its contents and say what changed in it.

---

## 11. The user

Tanmay, a student in India, on Windows 11. He is building this to help students avoid
consultancy scams. He cares most about: claims being flagged correctly for non-education
industries and Hinglish, not too many false flags, and it staying fast. He tests by having
real conversations and reading the panel.

He responds well to: concrete numbers, an honest account of what failed, and fixes that
come with a test proving them. He does not want a rewrite; he wants the existing thing to
get more accurate.
