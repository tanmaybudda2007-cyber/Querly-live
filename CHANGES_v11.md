# Querly Live v11: what changed and why

For Tanmay and Vignesh. Built on v10 (Indus's v9 plus the Devanagari word fix). It covers
the brief in Vignesh's prompt (five categories, follow-up questions, prioritisation,
evidence that addresses the exact claim) and the failures in the three test conversations.

Vignesh's own changes were never shared: `querly-live-new.zip` is byte-for-byte identical
to the original `querly-live.zip`. So this is a fresh implementation of the same brief on
the newest code we have, not a merge of his version.

## Why claims were missed (found in the code, not guessed)

| Cause | Effect in the tests | Fix |
|---|---|---|
| The prompt said "extract ONLY claims a reliable outside source could settle… ignore anything about one specific person" | The 42% result, "completely safe, no side effects", partnerships, "doctors recommend it" were excluded **by design**: no website can settle them | Claims are typed `fact / own / vague / opinion` and all are listed; only `fact` is searched |
| On stop, anything said since the last 20 s cycle was **never checked** (notes got a final pass, claims did not) | The tail of every short test was lost | `app.py` runs one last check pass after stop; the page keeps listening for it |
| Each cycle extracted up to 3 claims, checked 2 and **silently discarded the third** | Hard ceiling of 2 claims per 20 s | Every claim is shown; facts beyond the search budget are listed as "not searched" |
| The model could take a number from another sentence | "replace 50%" appeared as "replace 60%" | Mechanical number guard: every number in a claim must be in the line it came from |
| The judge accepted a page about the same topic as support | A general Vitamin D3 page "supported" one supplement | Product claims are never searched; "supported" needs the claim's number in the quote |
| Two results from one site were shown as separate sources | ResearchNester twice | One link per site |
| The gate only opened on numbers and rule words | "the traction has been phenomenal" alone never reached the model | Gate also opens on claim words (safe, guaranteed, partnered, improved, market, …) |
| The prompts showed the model `{{ }}` instead of `{ }` (plain text substitution, not `str.format`) | Harder for the model to copy the JSON shape | Fixed in both prompts |

## What the panel shows now

Each claim gets one of five categories (Supported, Contradicted, Unverified, Needs context,
Opinion / prediction), a priority (critical / high / medium / low, with health and safety
absolutes forced to critical), and an **Ask:** line, a follow-up question in the speaker's
own words and numbers. The most urgent claim is at the top. "Unverified" is explained on
every card as "not evidence that it is wrong".

## How it is measured now

`fixtures/` has the three conversations, and `fixtures/expected.json` lists, for each, what
must be caught, which categories are acceptable, what must be urgent, and which lines are
the listener's questions. `python eval_claims.py` replays them through the real model and
prints recall, category accuracy, priority and precision. That replaces the 6.9/10 scores
out of 10 with numbers that can be compared run to run.

## Verified, and not verified

Verified in the sandbox:
- Notes, file-search, fact-check, claim-engine, industry and fixture sections of `selftest.py`:
  every check passes (the last two with the fake model run in-process).
- With the fake model's known-good answers, all three fixtures reach 20/20 recall and 21/21
  categories. The 60% claim is dropped and "completely safe" becomes critical.
- The new checks fail on v10.
- The panel and the stop flow, in a real browser with a faked socket: cards, the priority
  tag, the question, line flags, the final pass after stop, and the socket closing.

**Not run here (please run on Windows):**
- The full `selftest.py`. The sandbox has no FastAPI or websockets and no network to install
  them, so the socket scenarios, including the new stop-flush one, have not been run.
  Expected: `ALL 197 CHECKS PASSED`.
- `python eval_claims.py` against the **real** Sarvam model. That is the number that matters;
  the fake model only proves the plumbing.

## v11.1: after the first real-model run

First real-model run (`eval_claims.py`, Sarvam, no search): recall 20/20, categories
23/23, priority 5/5, **precision 89%**. The 3 bad flags were all the *listener's* lines:
"70% deficiency ka source kya hai?", "do you have clinical trial data ...?", and the CTO
echoing "60% productivity increase sounds impressive". Two mechanical guards were added:

- **Asked, not claimed:** if the words a claim came from sit in a sentence ending in "?",
  it is dropped.
- **Echo:** a claim with the same numbers and a shared content word as an earlier claim is
  dropped as a repeat.

Replaying that run's own model answers through v11.1 gives recall 20/20, precision 100%
(the three listener lines dropped, no real claim lost). Six self-test checks were added;
four of them fail on v11.

## v11.2: install once, update automatically

- `install.ps1`: one PowerShell line installs Querly and puts a **Querly Live** icon on the
  desktop.
- `Querly.bat` / `Querly.command` → `launcher.py`: every start checks GitHub, applies only the
  changed files (never `.env` or `sessions/`), installs new libraries when needed, and opens
  the app. If GitHub can't be reached, the current version starts.
- 12 self-test checks run the updater against a fake GitHub (keys untouched, recordings
  untouched, unchanged files not rewritten, zip paths outside the folder ignored, offline
  start). `install.ps1` and `Querly.bat` could not be run in the sandbox, which has no
  Windows; they need one real install to confirm.

## v11.3: the mic works again after stop, without reloading

Reported by Vignesh: after stopping, clicking the mic did nothing until the page was
reloaded. Two bugs, both present since the original version:

- `stop()` set `state.stopping = true` and never set it back, and the mic button's click
  handler ignores clicks while stopping. So every click after the first stop was ignored.
- The server numbers lines `1:0, 1:1, ...` from scratch in every session, so once the
  button worked, session 2's first line would have **overwritten** session 1's first line,
  and session 1's late checks would have flagged session 2's lines. Every message is now
  tagged with the page's own session number.

Tests: `tests/page_restart.js` runs three sessions in a row on the real page in a browser
(the server is faked inside the browser): 5/5 pass, 3 fail on v11.2. Two `selftest.py`
checks guard the same thing without a browser; both fail on v11.2.

## Not changed

Transcription (Sarvam ASR) is untouched. "Are our honestly" for "Aur honestly" comes from the
speech model, not this code. The notes summary still doesn't list which claims were
verified; that's the next small step if the claim engine holds up. The audio path, the
`/ws` message shapes (new fields only added) and the official-source rules are unchanged.
