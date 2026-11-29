#!/usr/bin/env python3
"""
Start Querly Live, updating it first if there is a newer version on GitHub.

Double-click Querly.bat (Windows) or Querly.command (Mac); both just run this file.

    1. Ask GitHub for the latest commit. If it is newer than this copy, download it and
       copy the changed files in. Your .env (your keys) and sessions\\ are never touched.
    2. If requirements.txt changed, install the libraries.
    3. If there is no .env yet, create it from .env.example and open it for your key.
    4. Start app.py, which opens the browser.

No internet, or GitHub unreachable: it says so and starts the version you have.
Standard library only, so it works before anything is installed.

    python launcher.py                 # update, then start
    python launcher.py --no-update     # just start
    python launcher.py --check         # update only, do not start
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# In HERE: update.json says where updates come from ({"repo": "owner/name", "branch":
# "main"}), .querly_version is the commit this copy was updated to, and
# .querly_requirements the hash of the requirements last installed.

# Never overwritten or created by an update: the user's keys and recordings.
PROTECTED = {".env", "sessions", ".querly_version", ".querly_requirements", ".git",
             "__pycache__", ".venv", "venv"}

TIMEOUT = 10


def say(text=""):
    print(text, flush=True)


def source():
    try:
        data = json.loads((HERE / "update.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    repo = str(data.get("repo") or "").strip()
    if "/" not in repo or "OWNER" in repo:
        return None
    return {"repo": repo, "branch": str(data.get("branch") or "main")}


def _get(url, accept="application/json"):
    request = urllib.request.Request(url, headers={
        "User-Agent": "querly-live-launcher", "Accept": accept})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def latest_commit(src):
    """(sha, first line of the commit message) of the branch head on GitHub."""
    base = os.environ.get("QUERLY_UPDATE_API", "https://api.github.com")
    data = json.loads(_get("%s/repos/%s/commits/%s" % (base, src["repo"], src["branch"])))
    message = ((data.get("commit") or {}).get("message") or "").splitlines()
    return data["sha"], (message[0] if message else "")


def download(src, sha):
    base = os.environ.get("QUERLY_UPDATE_ZIP", "https://codeload.github.com")
    return _get("%s/%s/zip/%s" % (base, src["repo"], sha), accept="application/zip")


def apply_zip(blob, target=None):
    """Copy the files in a GitHub zip over `target`. Returns the paths that changed.

    Only files whose bytes differ are written, so a running Querly.bat is not
    rewritten under cmd.exe's feet, and an update that changes nothing writes nothing.
    Files that exist only locally (your own fixtures, recordings) are left alone.
    """
    target = Path(target or HERE)
    changed = []
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = [n for n in archive.namelist() if not n.endswith("/")]
        if not names:
            return changed
        root = names[0].split("/", 1)[0] + "/"      # GitHub wraps it in "<repo>-<sha>/"
        for info in archive.infolist():
            name = info.filename
            if name.endswith("/") or not name.startswith(root):
                continue
            relative = name[len(root):]
            parts = Path(relative).parts
            if not parts or parts[0] in PROTECTED or ".." in parts:
                continue
            data = archive.read(name)
            path = target.joinpath(*parts)
            if path.exists() and path.read_bytes() == data:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".querly-new")
            temp.write_bytes(data)
            mode = (info.external_attr >> 16) & 0o777
            if mode & 0o111:                    # keep Querly.command executable on a Mac
                os.chmod(temp, mode)
            os.replace(temp, path)
            changed.append(relative)
    return changed


def update():
    """Bring this copy up to date. Never raises: a failed update must not stop the app."""
    src = source()
    if src is None:
        say("  Updates: not configured (update.json has no repo), starting this copy.")
        return False
    try:
        sha, message = latest_commit(src)
    except Exception as exc:
        say("  Updates: could not reach GitHub (%s). Starting the version you have."
            % type(exc).__name__)
        return False
    current = (HERE / ".querly_version").read_text(encoding="utf-8").strip() \
        if (HERE / ".querly_version").exists() else ""
    if sha == current:
        say("  Up to date (%s)." % sha[:7])
        return False
    say("  New version found: %s" % (message or sha[:7]))
    try:
        changed = apply_zip(download(src, sha), HERE)
    except Exception as exc:
        say("  Update failed (%s: %s). Starting the version you have."
            % (type(exc).__name__, exc))
        return False
    (HERE / ".querly_version").write_text(sha + "\n", encoding="utf-8")
    say("  Updated %d file(s) to %s." % (len(changed), sha[:7]))
    return True


def requirements():
    """Install the libraries when requirements.txt has changed since the last install."""
    reqs = HERE / "requirements.txt"
    if not reqs.exists():
        return True
    digest = hashlib.sha256(reqs.read_bytes()).hexdigest()
    stamp = HERE / ".querly_requirements"
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == digest:
        return True
    say("  Installing the libraries (first run, or they changed)...")
    code = subprocess.call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                            "-q", "-r", str(reqs)])
    if code != 0:
        say("  pip failed. Try: %s -m pip install -r requirements.txt" % sys.executable)
        return False
    stamp.write_text(digest + "\n", encoding="utf-8")
    return True


def ensure_env():
    env, example = HERE / ".env", HERE / ".env.example"
    if env.exists() or not example.exists():
        return
    shutil.copyfile(example, env)
    say("")
    say("  First run: created .env for your keys. Paste your Sarvam key after")
    say("  SARVAM_API_KEY=  (and Tavily after TAVILY_API_KEY= if you have one),")
    say("  save, close the editor, then press Enter here.")
    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(["notepad.exe", str(env)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-e", str(env)])
    except Exception:
        say("  (Open %s in any text editor.)" % env)
    try:
        input()
    except EOFError:
        pass


def main(argv):
    say("Querly Live")
    if "--no-update" not in argv and not os.environ.get("QUERLY_NO_UPDATE"):
        update()
    if "--check" in argv:
        return 0
    if not requirements():
        return 1
    ensure_env()
    passthrough = [a for a in argv if a not in ("--no-update", "--check")]
    say("  Starting... (close this window, or press Ctrl+C, to stop Querly)")
    try:
        return subprocess.call([sys.executable, str(HERE / "app.py")] + passthrough,
                               cwd=str(HERE))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
