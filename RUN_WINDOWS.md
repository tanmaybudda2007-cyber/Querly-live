# Querly Live — Windows 11 setup

Press a button, talk, and your words appear on screen as you speak, like lyrics.
Hindi, English and Hinglish (mixed), auto-detected.

You need one thing before this works: a Sarvam API key. Everything else is done.

## The easy way: install once, then double-click

Open PowerShell and paste this one line (it is also on the GitHub page):

```powershell
irm https://raw.githubusercontent.com/tanmaybudda2007-cyber/Querly-live/main/install.ps1 | iex
```

It downloads Querly to `C:\Users\<you>\querly-live`, puts a **Querly Live** icon on your
desktop, and starts it. The first start opens `.env` for your key (step 4 below explains it).

From then on, **double-click Querly Live**. Every start, it checks GitHub for a newer
version, copies in only the files that changed, installs new libraries if
`requirements.txt` changed, and opens the app. Your `.env` and `sessions\` are never
touched. With no internet it simply starts the version you have. To start without checking:
`python launcher.py --no-update`.

The manual steps below still work and explain what the installer does.

---

## 1. Get the API key (2 minutes)

1. Open <https://indus.sarvam.ai/key-management> and sign up (Google sign-in works).
2. Create an API key and copy it. It looks like a long random string.
3. Keep it somewhere private. Don't paste it into chat, a screenshot or a repo.

A new account gets ₹100 of free credits that never expire, which is a lot of talking
for testing. The realtime endpoint bills per second of audio sent, so a 10-minute
conversation is 600 billed seconds.

## 2. Put the files somewhere permanent

Unzip this folder to somewhere like `C:\Users\<you>\querly-live`.
Don't run it from inside the .zip — Windows treats that as a temp folder.

You should see:

```
querly-live\
  app.py               the server: browser <-> Sarvam
  static\index.html    the page you look at
  mock_sarvam.py       a fake Sarvam socket, for testing with no key
  selftest.py          checks the whole path works
  requirements.txt
  .env.example         copy this to .env
  RUN_WINDOWS.md       this file
```

## 3. Install Python and the libraries

Check Python first. Open **PowerShell** (press Win, type `powershell`) and run:

```powershell
python --version
```

You want 3.10 or newer. If you see nothing, or the Microsoft Store opens, install
Python from <https://www.python.org/downloads/windows/> and tick **"Add python.exe to
PATH"** during install. If `python` still doesn't work, use `py -3` instead of `python`
in every command below.

Then install the three libraries:

```powershell
cd C:\Users\<you>\querly-live
python -m pip install -r requirements.txt
```

That's it — no ffmpeg, no PortAudio, no sounddevice. The browser does the audio.

## 4. Add your key

**`.env` is not in the zip and never will be.** It is the file that holds your secret, and
shipping it would mean a re-extract silently overwrites your key. You create it once, by
copying `.env.example`. Don't use Explorer's "New file" or Notepad's Save dialog for this —
run these two lines instead, which guarantee the name is exactly `.env`:

```powershell
cd C:\Users\<you>\querly-live\querly-live
Copy-Item .env.example .env
notepad .env
```

Notepad opens the new file with `SARVAM_API_KEY=` already in it. Paste your key straight
after the `=` so the line reads:

```
SARVAM_API_KEY=sk_your_key_here
```

Save (Ctrl+S) and close Notepad.

Then check the server can see it:

```powershell
python app.py
```

The banner it prints must say `API key:  set (36 characters)`. If it says `MISSING`, the
file is not being read — see the traps below. Press Ctrl+C to stop the server; you'll
start it again in step 6.

Traps, all common on Windows:

- **`.env.txt`.** If you saved through Notepad's *Save as*, Windows may have added `.txt`.
  Explorer hides extensions by default, so the file looks right. Fix: delete it and use the
  two commands above. (To see extensions: Explorer → View → Show → File name extensions.)
- **No spaces around `=`**, and no quotes around the key. `SARVAM_API_KEY = "sk_..."` is wrong.
- **Wrong folder.** If you extracted the zip into a folder of the same name, the path ends
  up as `...\querly-live\querly-live`. That is fine — just make sure `app.py` and `.env`
  sit next to each other in the same folder.

If you would rather not create a file at all, you can set the key for one PowerShell window
instead — it lasts until you close that window:

```powershell
$env:SARVAM_API_KEY="sk_your_key_here"
python app.py
```

## 5. Check it works before spending anything

```powershell
python selftest.py
```

You should see `ALL 197 CHECKS PASSED`. This runs the whole pipeline against the fake
socket — it never contacts Sarvam, so it uses no credits and doesn't need a key yet.
If this passes, your install is good and any remaining problem is the key or the mic.

## 6. Run it

```powershell
python app.py
```

Your browser opens at <http://127.0.0.1:8000>. Click the round mic button (or press
**space**) and start talking. The first time, Chrome/Edge asks for microphone
permission — click **Allow**.

Use Chrome or Edge. Both handle the 16 kHz audio graph properly.

## 7. Using it

- **Space** or the round button starts and stops.
- **Language**: leave on *Hindi + Hinglish*. I measured this against the live service and
  it is not a close call — with *Auto-detect* the first ~0.7 s of every utterance comes
  back as English guesses (literally `, How are you?` for Hindi speech) before it settles,
  because the model has not heard enough audio to pick a language yet. Pinned to Hindi,
  the first partial arrives 0.34 s after you start speaking and is already correct. Switch
  to *Auto-detect* only if you are switching languages a lot mid-conversation.
- **Script**: *Hinglish — Latin* (the default) gives `Haan bhai, kal ki meeting mein hum
  real time transcription ship karenge`. *Devanagari* gives the same in native script.
  *Mixed script* turned out to transliterate English words into Devanagari for Hindi speech
  (`रियल टाइम ट्रांसक्रिप्शन`), so it is not the Hinglish you want. *English translation*
  translates instead of transcribing.
- **Partials always arrive in native script**, whichever Script you pick — that is how the
  service works ("partials are always plain transcription"). So while you are speaking you
  read Devanagari, and the line flips to Latin Hinglish the moment it finalises. If that
  flip bothers you, set Script to *Devanagari* and everything stays in one script.
- Partials (in-progress guesses) appear in bright white with a caret; each finished
  utterance replaces the guess with the final text and the line settles down.
- **Copy** / **Save .txt** take everything said so far.
- Every session is also saved on disk — see below.

---

## Testing with no key (or to check the page)

The fake socket replays a fixed list of Hinglish lines. **It does not listen to your
audio** — it exists to prove the page, the server and the audio path work.

Open a second PowerShell window:

```powershell
cd C:\Users\<you>\querly-live
python mock_sarvam.py
```

Then in the first window:

```powershell
$env:SARVAM_WS_URL="ws://127.0.0.1:8765/speech-to-text-realtime/ws"
$env:SARVAM_API_KEY="dummy"
python app.py
```

Talk (or just watch): the canned lines type themselves out. To preview the look with
no audio at all, open <http://127.0.0.1:8000/?demo=1>.

Close the second window to stop the fake socket, and start a fresh PowerShell window
before running the real thing again (that `$env:` line would otherwise still be set).

---

## Troubleshooting

| What you see | What it means |
|---|---|
| Red banner "No API key yet" | `.env` is missing, misnamed (`.env.txt`), or the server started before you saved it. Fix it, then restart `python app.py`. |
| "Sarvam rejected the API key (HTTP 403)" | The key is wrong, or has a stray space or quote in `.env`. Make a fresh key and paste it again. |
| "Sarvam refused the session (rate limit, quota exhausted, or invalid API key)" | You're out of credits, or the key was revoked. Check the dashboard billing page. |
| Nothing happens when you click | The browser blocked the mic. Click the padlock icon in the address bar → Microphone → Allow, then reload. Also check Windows Settings → Privacy & security → Microphone → "Let desktop apps access your microphone". |
| Status says "no key" but you set one | You edited `.env` while the server was running. Restart it. |
| "Address already in use" | Port 8000 is taken. Run `python app.py --port 8123` and open the URL it prints. |
| Text appears but is very late | Check the Speed selector is on *Fastest*. On a slow connection to Sarvam, partials back up. |
| Nothing in the transcript but the recording saved | The key or quota failed mid-session; the audio in `sessions\` can be re-transcribed later. |
| Microphone picks up your speakers | Use headphones, or in Windows Sound settings disable "listen to this device". Echo cancellation is on by default. |

## Where things are saved

Every session creates `sessions\YYYY-MM-DD_HHMMSS\` containing:

- `audio.wav` — the full recording, 16 kHz mono. This is your safety net: if the live
  transcript was rough, this file can be re-transcribed offline with a bigger model.
  Each line in `transcript.jsonl` also carries `offset_start_s` / `offset_end_s`, its
  position inside the recording, next to the wall-clock `time`.
- `transcript.txt` — the finished lines, one per line.
- `transcript.jsonl` — the same, with timestamps, detected language and session number.
- `notes.md` — the latest notes the panel showed, in readable form.
- `notes.jsonl` — every notes update, one line each, with the time it was made.

`transcript.jsonl`'s `session_gen` counts reconnects: if the connection dropped and came
back, the utterance numbering restarts, so the pair `(session_gen, utterance_idx)` is the
unique key.

## The notes panel

On the right there is a panel that reads along with you and writes notes: what is being
discussed now, the key points, what is still open, and one thing worth looking up. It
refreshes every ~45 seconds of speech, or immediately when you press **↻**. The **Ask**
box at the bottom answers questions about the conversation so far.

It runs on the same Sarvam key — no second account. It is completely separate from the
transcript: a slow or broken model can never delay or lose a word of what you said. If
the model is unreachable you get a red line in the panel and the transcript carries on.

**Why the default model is `sarvam-105b-conversations`.** Sarvam also serves
`sarvam-105b`, which is a *reasoning* model: it thinks before it answers, spending 2,000–
3,000 tokens on reasoning for the same prompt. On a small token budget it returns an
empty reply, and on a slightly larger one it returns half-written JSON — both of which
look like "the panel is broken". The conversations model answers the same prompt with the
same quality in a fraction of a second. If you want the reasoning model anyway:

```powershell
$env:LLM_MODEL="sarvam-105b"
python app.py
```

It is handled: the app sends `reasoning_effort=low` for that model automatically, and
retries once with double the token budget if a reply comes back truncated. Expect 10–20
seconds per update instead of under a second.

Measured with the default model: a notes update round-trips in 0.1–0.6 s, and an Ask
answer in 0.2–0.3 s.

To switch the panel off completely, set `LLM_DISABLED=1` before starting the app. The
transcript is unaffected either way.

## Live fact-checking

While you talk, the panel lists the claims you should not simply accept, in any industry,
and puts each one in one of five categories:

- **Supported · official source** — an official page states this same claim (quoted).
- **Contradicted · official source** — an official page says something different (quoted).
- **Unverified** — nobody has shown evidence yet. This never means "false". It covers the
  speaker's own claims ("our internal data shows 42%", "completely safe, no side
  effects") and public facts where no official page settled it.
- **Needs context** — sounds impressive but gives nothing to check ("phenomenal traction",
  "thousands of requests", "partnered with the biggest institutions").
- **Opinion / prediction** — a belief or a forecast ("AI tutors will replace coaching
  institutes", "$1 trillion by 2030"). Shown so you know it is a view, never flagged as
  misinformation.

Every claim comes with an **Ask:** line — a short follow-up question built from the
speaker's own words and numbers ("What was the sample size for the 42%, and was there a
control group?"). Claims are ordered by **priority**: health and safety absolutes ("no side
effects", "completely safe") are always **critical**, specific numbers a decision may rest
on are **high**, vague claims medium, opinions low.

**Only public facts are searched.** A website cannot confirm a salesman's own product
claim, and searching for one is how a general page about Vitamin D3 once "supported" a
specific supplement. So the speaker's own claims, vague claims and opinions are listed
without spending a search credit; only claims about the outside world (a market size, a
national statistic, a fee, a rule, a dosage) are searched.

**Nothing said just before you press stop is lost.** The checker runs every ~20 s; when you
stop, whatever was said since the last run is checked too. The button stops instantly and
the status reads *checking the last claims…* for a second or two while that happens.

**Only an official source can support or contradict a claim.** A consultancy or aggregator
page is never treated as evidence, however high it ranks. This is the whole point: the
expensive mistakes in this domain come from agents, not from the universities' own pages.

To switch it on, get a free Tavily key (no card, 1,000 searches a month at
<https://tavily.com>) and add it to `.env`:

```
TAVILY_API_KEY=tvly-your_key_here
```

Then check it works, which costs one search:

```powershell
python check_web.py
```

That prints the real latency, the results, and how each source was classified. If it says
the key was rejected, re-paste it and restart.

**Any industry, any language.** The claim extractor used to be written for education
conversations — it was literally told to look for tuition, IELTS scores and visa rules. In
a pharma or construction conversation that meant it either found nothing (so nothing was
flagged) or bent what was said into an education-shaped claim (so the wrong thing got
flagged). It now extracts claims in any industry, tags each one with its field, and passes
that context to the judge. The trigger words and the line matcher are Unicode, so Hinglish
and Devanagari both work: previously a Devanagari claim normalised to nothing, which
silently stopped it from ever being flagged.

**How "official" is decided.** Mechanically, never by asking the model: a government domain
(`.gov`, `.gov.uk`, `.gc.ca`, `canada.ca`, …), a university domain (`.edu`, `.ac.uk`,
`.edu.au`, …), or a site that describes itself as the official one. That last rule exists
because MIT's admissions site is on **mitadmissions.org, not mit.edu** — MIT says so on its
about page — so a plain `.edu` filter would have thrown away the best source on the topic.

**Flags in the transcript.** The line that made the claim gets a dot in its gutter: red
when an official source contradicts it, amber when it is unverified or needs context, grey
for an opinion or prediction, green when an official source supports it. Click the dot and the panel jumps to that check. A line is only flagged when the
claim can be traced back to it — the model is asked to copy the words that stated the claim,
and if those words do not appear in any line, nothing is flagged rather than guessing at the
wrong one.

Beyond governments and universities, there is a named list of regulators and standards
bodies — WHO, EMA, ICH, USP, FDA, CDSCO, NICE, MHRA for health; ISO, IEC, IEEE, ASTM, NFPA,
ASME, ASHRAE, FIDIC, ICE, HSE, OSHA for engineering and safety; UCAS, College Board, ETS,
British Council for education. Without them a pharma claim would find who.int, be filed as
"third-party", and never be flagged. Add your own to `OFFICIAL_BODIES` in `research.py`;
it is a plain set of domains, and the reason shown in the panel names it.

**When the excerpt is thin.** A search often returns a navigation page rather than the page
that answers the claim, which reads as "could not confirm" when the answer does exist. In
that case the checker searches that one official site again before giving up, and keeps the
better answer.

**Why you can trust a verdict.** A verdict must carry a quote, and that quote has to appear
in the text we actually retrieved. If the model answers from memory instead of the page, the
quote will not match and the verdict is downgraded to "could not confirm". A confident model
cannot produce a fake "contradicts".

**Numbers are checked mechanically.** The model rewrites what was said into a claim, and it
once took a number from the wrong sentence ("replace 50% of workflows" came back as "60%").
Every number in a claim must appear in the line it came from, or the claim is dropped. A
"supported" verdict also needs the claim's number in the quoted text, so a page that is only
about the same topic cannot support it. Two links from the same site count as one source.

**Cost and pace.** One search credit per *public fact*, at most two per ~20 s cycle and 30 per
session; everything else costs no search. Facts beyond the per-cycle limit are still listed,
marked "not searched". A model call happens only when the new speech contains a number, a
rule word or a claim word (safe, guaranteed, partnered, improved, market…), so small talk
costs nothing. A long meeting uses roughly 5–15 credits.

**Known limits.** PDFs are not read — admissions pages are often PDFs, so those come back as
links, not verdicts. Pages that only work with JavaScript are the same. University domains
that are not `.edu`/`.ac.xx` (Germany's `tum.de`, Canada's `utoronto.ca`) are treated as
third-party unless the page calls itself official, which is conservative but never flattering.

## Looking things up in your own files

When the model decides something is worth looking up, that line appears in the panel with a
**Search my files** button. Clicking it searches your folders and lists what matches: file
name, the line that matched, and the full path (click the path to copy it).

To switch it on, add your folders to `.env` — separated by semicolons:

```
FILES_DIRS=C:\Users\tanma\Documents;C:\Users\tanma\Desktop
```

Then restart `python app.py`. On the page, `/api/config` will report how many files it
found. Without `FILES_DIRS` the button never appears and the lookup line is shown as plain
text.

**What it reads.** Markdown, text, code, CSV, JSON, YAML and `.docx` are indexed by name
*and* contents. Everything else (PDFs, images, spreadsheets) is searchable by file name
only — reading those properly needs extra libraries, and this is meant to stay
dependency-free.

**How it ranks.** Keyword scoring: a match in the file name counts for more than a match in
the body, and matching more of the query beats matching one word. There is no embedding
model and no vector database — for a query like "Sarvam realtime pricing" that would be
slower, heavier and no more accurate, and this way you can always see *why* a file came
back.

**Limits, so a big folder can't stall the page.** At most 4,000 files, at most 400 KB read
per file, and it skips `node_modules`, `.git`, `__pycache__`, `AppData`, `Program Files`
and similar. The index is rebuilt at most once a minute, on first use.

**Privacy.** The search runs on your machine, in the same process as the app. Nothing about
your files is sent anywhere. The only thing that leaves the machine is the short "worth
looking up" phrase, and that is already part of the transcript the notes model sees.

Not built yet: web search (needs a search API key), Google Drive, and browser tabs. The
button and the result list are source-agnostic, so adding one is a matter of a second
provider.

## Checking that it is actually working

Four small probes, one per leg, so a failure tells you *which* leg broke instead of
"something is wrong". Each prints PASS/FAIL and exits non-zero if it fails.

| Run this | To answer | Needs |
|---|---|---|
| `python check_audio.py` | Is my audio the right shape? | nothing |
| `python check_transcription.py` | Does text appear while I am speaking, and how fast? | Sarvam key |
| `python check_factcheck.py` | Does a claim get pulled out, searched and judged? | Sarvam + Tavily |
| `python check_live.py` | Does the whole app work, live, end to end? | both |
| `python selftest.py` | Does all the internal logic still hold? | nothing |
| `python eval_claims.py` | How many of the claims in `fixtures\` does the real model catch? | Sarvam key |

**Add `--mock` to any probe to run it against local fakes** — no keys, no credits, no
microphone. That is how to see the shape of the output before spending anything:

```powershell
python check_transcription.py --mock
python check_factcheck.py --mock
python check_live.py --mock
```

`check_live.py` is the one to run when you want to watch it happen. It starts the app,
streams audio in exactly the way the browser does, and prints a timeline as events land:

```
  00:08.4  ..    Canada mein study permit pe 40 hours
  00:09.6  LINE  Canada mein study permit pe 40 hours kaam kar sakte hain, yeh humne ...
  00:09.7  CHECK Students on a Canadian study permit can work 40 hour -> CONTRADICTED
  00:09.7  NOTES A student planning Canada and Australia, through a consultancy
```

then a summary with the numbers that decide whether it feels live: time to first word
(should be under ~2 s), how the last line closed, whether notes updated, and how many
claims were checked with which verdicts.

Useful flags: `--file meeting.wav` to stream a recording, `--tts "some sentence"` to have
Sarvam speak a sentence and transcribe it (no audio file needed), `--speed 4` to run
faster than real time, `--no-checks` for transcription and notes only.

What good numbers look like, from measurements against the live services: first word
0.3–0.7 s after you start speaking, the last line 0.6 s after you stop, notes in
0.1–0.6 s, a fact-check verdict in 1–3 s.

## Measuring claim detection on real conversations

`fixtures\` holds conversations that were tested by hand, and `fixtures\expected.json`
lists what a good panel should show for each: which claims must be caught, which categories
are acceptable, which must be urgent, and which lines are just the listener asking questions.

```powershell
python eval_claims.py              # real model, no web search, no Tavily credits
python eval_claims.py --search     # also search the web for the public facts
python eval_claims.py --mock       # fakes only: tests the plumbing, not the model
```

It prints every claim with its category, priority and question, then **recall** (must-catch
claims caught), **category** (caught claims in an acceptable category), **priority**, and
**precision** (claims that were expected and not pinned to a question line). Claims "not in
the expected list" are printed for you to read: some will be fine and belong in
`expected.json`. To add a conversation: save it as one utterance per line in `fixtures\`,
add an entry to `expected.json`, and run it again.

## Latency you should expect

Measured on the live Sarvam service, streaming real Hinglish speech through this exact
app (16 kHz, 50 ms frames, `stream_type=fast`, `silence_duration_ms=400`):

| | Measured |
|---|---|
| Connect to Sarvam | 0.05–0.11 s |
| First word on screen, after you start speaking | **0.34 s** (Hindi pinned) / 0.73 s (auto-detect) |
| Line finalises, after you stop speaking | **0.58–0.61 s** |
| Notes update (round trip) | 0.1–0.6 s |
| Answer to a question | 0.2–0.3 s |
| File search across a folder | instant after the first index |
| Words recognised | accurate on the first pass, no cleanup needed |

For comparison, the old `live.py` chunked-Whisper pipeline showed text 12–25 seconds
late. This is the difference between reading along and reading a transcript.

## What has been tested, and what hasn't

Tested on the live Sarvam service with a real key: connection and authentication, the
exact query parameters (the service echoes them back in `session.begin`, and they match),
partial and final events, `vad.speech_start` / `vad.speech_end` timing, all four Script
modes, Hindi-pinned vs auto-detect, `fast` vs `balanced`, and the stop path. Transcription
accuracy was correct on every run.

Tested here, automatically (`selftest.py`, 197 checks): the browser protocol, ordering, the
50 ms audio frames, every byte of audio reaching `audio.wav`, reconnect after a dropped
socket, a refused session producing a readable error, parameter validation, and the stop
path (the last utterance's final is delivered before the page is closed). The audio
worklet's resampling is unit-tested at 48 kHz, 44.1 kHz and 16 kHz, including that tones
above 8 kHz are filtered out instead of aliasing.

Not tested: your microphone, the browser's permission prompt, and your own voice. If the
key is right and `selftest.py` passes, those are the only unknowns — and each of them
shows a clear message on screen rather than failing silently.

## Knobs, if you want them

- `--port 8123` — different port.
- `--no-browser` — don't open the browser automatically.
- `--host 0.0.0.0` — let other devices on your network open the page. Note the audio
  then crosses the network unencrypted; keep it to localhost unless you need it.
- Model: `saaras:v3-realtime` is the default. `saaras:v4` is also available on this
  endpoint and accepts the same protocol; to try it, add `"model": "saaras:v4"` to the
  `start` message in `static/index.html` (search for `stream_type`) — or ask me and I'll
  add a dropdown.
