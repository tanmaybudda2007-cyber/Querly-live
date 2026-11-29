# Querly Live

Realtime conversation assistant for Hindi, English and Hinglish. While you talk it shows the
transcript like lyrics, keeps running notes, and lists the claims you should not simply
accept: each one **Supported**, **Contradicted**, **Unverified**, **Needs context** or
**Opinion / prediction**, with a follow-up question to ask. Only official sources
(government, universities, regulators, standards bodies) can support or contradict a claim.

Built to help students and others hold consultancies, salespeople and agents to what they say.

## Install (Windows, once)

You need Python 3.10+ from [python.org](https://www.python.org/downloads/windows/) (tick
**Add python.exe to PATH**) and a [Sarvam API key](https://indus.sarvam.ai/key-management).
A [Tavily key](https://tavily.com) is optional and turns on web fact-checking.

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/tanmaybudda2007-cyber/Querly-live/main/install.ps1 | iex
```

That puts Querly in `C:\Users\<you>\querly-live`, adds a **Querly Live** icon to the desktop
and starts it. The first start opens a file for your keys.

## Every day

Double-click **Querly Live**. It checks GitHub for a newer version, updates itself (your keys
and recordings are never touched), and opens the app in your browser. No unzipping, no
PowerShell. No internet? It starts the version you have.

**Mac:** download the repo (Code → Download ZIP), unzip, double-click `Querly.command`
(first time: right-click → Open). Same self-updating behaviour.

## More

- [RUN_WINDOWS.md](RUN_WINDOWS.md): full guide, troubleshooting, what every setting does.
- [CHANGES_v11.md](CHANGES_v11.md): what changed most recently and why.
- [HANDOFF.md](HANDOFF.md): for anyone (or any AI) working on the code.
- `python selftest.py` checks everything with no keys; `python eval_claims.py` measures claim
  detection on the conversations in `fixtures/`.

Your keys live only in `.env` on your own computer. It is in `.gitignore` and is never
uploaded or overwritten.
