"""Find the files on this machine that the conversation is talking about.

Deliberately dependency-free: no embeddings, no vector store, no model. A meeting
produces short, concrete lookups ("Sarvam realtime pricing", "the Q3 deck"), and for
that a keyword score over filenames and file text beats anything heavier — it is
instant, it explains itself, and it cannot hallucinate a file that does not exist.

Folders come from FILES_DIRS, a semicolon-separated list:

    FILES_DIRS=C:\\Users\\tanma\\Documents;C:\\Users\\tanma\\Desktop

Only text-ish files are read (markdown, text, code, csv, json, docx). Everything else
is indexed by name only. The index is rebuilt lazily, at most once a minute.
"""

from __future__ import annotations

import os
import re
import threading
import time
import zipfile
from pathlib import Path

# Read as text for scoring. Anything else is still searchable by filename.
TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".text", ".rst", ".log",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".h", ".cpp", ".cs", ".go",
    ".rs", ".rb", ".php", ".sh", ".ps1", ".bat", ".sql", ".html", ".htm", ".css",
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env", ".csv", ".tsv",
}
DOCX_SUFFIXES = {".docx"}

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    ".idea", ".vscode", "dist", "build", ".next", ".cache", "site-packages",
    "AppData", "Windows", "Program Files", "Program Files (x86)", "$Recycle.Bin",
}

MAX_FILES = 4000
MAX_FILE_BYTES = 400_000
MAX_TEXT_CHARS = 20_000
INDEX_TTL_SECONDS = 60

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "what", "when", "where", "who",
    "how", "why", "are", "was", "were", "will", "would", "should", "could", "about",
    "into", "than", "then", "them", "they", "there", "here", "have", "has", "had", "not",
    "you", "your", "our", "their", "his", "her", "its", "but", "all", "any", "can",
    "does", "did", "doing", "get", "got", "just", "like", "more", "most", "some", "such",
    "very", "want", "need", "make", "made", "also", "one", "two", "new", "now", "look",
    "looking", "worth", "check", "checking", "find", "search", "info", "information",
}


def configured_folders():
    """Folders from FILES_DIRS, existing ones only."""
    raw = os.environ.get("FILES_DIRS") or ""
    parts = [p.strip().strip('"').strip("'") for p in re.split(r"[;,]", raw)]
    folders = []
    for part in parts:
        if not part:
            continue
        path = Path(os.path.expandvars(os.path.expanduser(part)))
        if path.is_dir():
            folders.append(path)
    return folders


def tokenize(text):
    """Lowercase words, numbers kept, stopwords and 1-2 letter noise dropped."""
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9+#._-]{2,}|\d{2,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


def read_docx(path):
    """Text out of a .docx without python-docx: it is a zip full of XML."""
    try:
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", "replace")
    except Exception:
        return ""
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", " ", xml)


def read_text(path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")[:MAX_TEXT_CHARS]
    except Exception:
        return ""


class LocalFiles:
    """A keyword index over a few folders. Thread-safe enough for one search at a time."""

    def __init__(self, folders):
        self.folders = list(folders)
        self.lock = threading.Lock()
        self.entries = []
        self.built_at = 0.0
        self.skipped = 0

    # ------------------------------------------------------------------ index
    def _walk(self):
        entries, skipped = [], 0
        stopped = False
        for folder in self.folders:
            if stopped:
                break
            for root, dirs, files in os.walk(folder):
                if stopped:
                    break
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
                for name in files:
                    if name.startswith(".") or name.startswith("~$"):
                        continue
                    if len(entries) >= MAX_FILES:
                        stopped = True   # stop walking: a big tree must not stall the page
                        break
                    path = Path(root) / name
                    suffix = path.suffix.lower()
                    if suffix in TEXT_SUFFIXES:
                        text = read_text(path)
                    elif suffix in DOCX_SUFFIXES:
                        text = read_docx(path)[:MAX_TEXT_CHARS]
                    else:
                        text = ""  # searchable by name only
                    entries.append({
                        "path": str(path),
                        "name": name,
                        "stem": path.stem.lower(),
                        "raw": text[:3000],          # original casing, for snippets
                        "text": text.lower(),
                        "tokens": set(tokenize(path.stem + " " + text[:4000])),
                        "modified": path.stat().st_mtime if path.exists() else 0,
                    })
        return entries, skipped

    def ensure_index(self, force=False):
        with self.lock:
            if not force and self.entries and (time.time() - self.built_at) < INDEX_TTL_SECONDS:
                return
            entries, skipped = self._walk()
            self.entries = entries
            self.skipped = skipped
            self.built_at = time.time()

    # ----------------------------------------------------------------- search
    def search(self, query, limit=5):
        terms = tokenize(query)
        if not terms:
            return []
        self.ensure_index()
        scored = []
        for entry in self.entries:
            score = 0.0
            hits = 0
            for term in terms:
                in_name = term in entry["stem"]
                count = entry["text"].count(term)
                if not in_name and not count:
                    continue
                hits += 1
                score += 6.0 if in_name else 0.0
                score += min(count, 6) * 1.0
                if term in entry["tokens"]:
                    score += 1.0
            if not hits:
                continue
            # matching more of the query beats matching one word, but not overwhelmingly
            if len(terms) > 1:
                score *= 1.0 + 0.5 * (hits - 1) / (len(terms) - 1)
            scored.append((score, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["name"].lower()))
        return [self._result(entry, score, terms) for score, entry in scored[:limit]]

    def _result(self, entry, score, terms):
        return {
            "source": "files",
            "name": entry["name"],
            "path": entry["path"],
            "snippet": self._snippet(entry.get("raw", ""), terms),
            "score": round(score, 1),
        }

    @staticmethod
    def _snippet(text, terms, width=110):
        if not text:
            return ""
        lowered = text.lower()
        best_at = -1
        for term in terms:
            at = lowered.find(term)
            if at >= 0 and (best_at < 0 or at < best_at):
                best_at = at
        if best_at < 0:
            return re.sub(r"\s+", " ", text[:width * 2]).strip()
        # find the match in the lowercased copy, cut it out of the original, so the
        # snippet reads like the file does
        start = max(0, best_at - width // 2)
        piece = re.sub(r"\s+", " ", text[start:start + width * 2]).strip()
        return ("…" if start > 0 else "") + piece + \
               ("…" if start + width * 2 < len(text) else "")


_cache = {"key": None, "index": None}
_cache_lock = threading.Lock()


def get_index():
    """Build (or reuse) the index for the folders currently configured."""
    folders = configured_folders()
    key = tuple(str(f) for f in folders)
    if not folders:
        return None
    with _cache_lock:
        if _cache["key"] != key or _cache["index"] is None:
            _cache["index"] = LocalFiles(folders)
            _cache["key"] = key
        return _cache["index"]


def status():
    folders = configured_folders()
    index = get_index()
    if index is not None:
        index.ensure_index()   # one walk, then cached for INDEX_TTL_SECONDS
    return {
        "enabled": bool(folders),
        "folders": [str(f) for f in folders],
        "files": len(index.entries) if index and index.entries else 0,
        "configured": bool(os.environ.get("FILES_DIRS")),
    }


def search(query, limit=5):
    """Search the configured folders. Raises RuntimeError with a readable message."""
    index = get_index()
    if index is None:
        raise RuntimeError("No folders to search. Set FILES_DIRS in .env, for example "
                           r"FILES_DIRS=C:\Users\you\Documents, then restart the app.")
    return index.search(query, limit)
