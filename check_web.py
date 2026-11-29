#!/usr/bin/env python3
"""
One real web search, to prove your Tavily key works on this machine.

This is the check I could not run for you: the sandbox I build in blocks the Tavily
API, so the fact-check path was tested against a local fake. This script hits the real
service once, prints the latency, and shows how each result gets classified.

    python check_web.py
    python check_web.py --query "UK student visa work hours"

Costs 1 credit. Exits 0 if everything works, 1 with a readable reason if not.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def load_dotenv(path):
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


load_dotenv(HERE / ".env")

import research  # noqa: E402  (after .env is loaded)


def main():
    parser = argparse.ArgumentParser(description="One real web search")
    parser.add_argument("--query", default="Canada study permit work hours international "
                                          "students")
    args = parser.parse_args()

    key = research.tavily_key()
    if not key:
        print("No TAVILY_API_KEY found.")
        print("Put it in .env next to app.py:  TAVILY_API_KEY=tvly-...")
        print("Get one free (no card) at https://tavily.com")
        return 1

    print("searching: %s" % args.query)
    print("endpoint:  %s" % research.tavily_url())
    print("depth:     %s\n" % research.tavily_depth())

    started = time.time()
    try:
        results = research.search(args.query, max_results=5)
    except research.SearchError as exc:
        print("FAILED: %s" % exc)
        print("\nIf this says the key was rejected, re-paste it into .env and restart.")
        return 1
    took = time.time() - started

    if not results:
        print("The search returned no results (%.2fs). The key works, the query found "
              "nothing." % took)
        return 0

    print("%d results in %.2fs\n" % (len(results), took))
    for item in results:
        tier = research.authority(item["url"], item["title"], item["content"])
        print("  [%-10s] %s" % (tier["tier"], item["title"][:70]))
        print("               %s" % item["url"][:95])
        print("               %s" % tier["reason"])
        print("               score %.2f  %s" % (item["score"],
                                                 (item["content"] or "")[:90].replace("\n", " ")))
        print()

    official = [r for r in results
                if research.is_official(research.authority(r["url"], r["title"],
                                                           r["content"])["tier"])]
    if official:
        print("OK: %d official source(s) found, so a claim like this can be judged."
              % len(official))
        return 0
    print("Note: no official source in these results, so a claim would be reported as "
          "'no official source found' rather than judged. That is the honest outcome, "
          "not a bug.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
