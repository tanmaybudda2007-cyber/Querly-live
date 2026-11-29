#!/usr/bin/env python3
"""
Score the claim engine against the fixture conversations.

Replays each conversation in fixtures/ through the real ClaimChecker the way the app
does (a check every few lines, plus the final check on stop), then compares what the
panel would show against fixtures/expected.json:

    recall      how many of the claims that must be caught were caught
    category    of the claims caught, how many got an acceptable category
    priority    of the claims with a minimum urgency, how many reached it
    false flags claims pinned to a listener's question line
    extras      claims not in the expected list (read them: some may be fine)
    dropped     claims the number guard rejected (a number that was never said)

    python eval_claims.py                 # all fixtures, real model, NO web search
    python eval_claims.py --search        # also search the web (uses Tavily credits)
    python eval_claims.py --mock          # local fakes: tests the plumbing, not the model
    python eval_claims.py --file fixtures/conv02_healthcare_supplement_sales.txt

Without --search no Tavily credit is spent; each conversation costs a few model calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
PRIORITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SPEAKER = re.compile(r"^\s*[A-Z][\w .'-]{0,40}:\s+")


def read_lines(path, keep_speakers=False):
    lines = []
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        text = raw.strip()
        if not text:
            continue
        # The live transcript has no "Founder:" labels, so by default neither does this.
        lines.append(text if keep_speakers else SPEAKER.sub("", text))
    return lines


def replay(lines, batch=3, search=False, model=None):
    """Feed lines to a ClaimChecker like the app does. Returns (items, dropped)."""
    import research

    checker = research.ClaimChecker(check_every=0, model=model, search_enabled=search)
    items, dropped, errors = [], [], []
    for number, text in enumerate(lines, start=1):
        checker.add_line(text, key=str(number))
        if number % batch == 0:
            result = checker.run_cycle(force=True)
            if result:
                items += result.get("items") or []
                dropped += result.get("dropped") or []
                if result.get("error"):
                    errors.append(result["error"])
    if checker.has_pending_claims():          # what the app now does on stop
        result = checker.run_cycle(force=True)
        if result:
            items += result.get("items") or []
            dropped += result.get("dropped") or []
            if result.get("error"):
                errors.append(result["error"])
    return items, dropped, errors


def score(items, expected, dropped=()):
    """Compare panel items with the expected claims. Pure function, no I/O."""
    entries = expected.get("claims") or []
    silent = set(expected.get("silent_lines") or [])
    matched = {}          # entry id -> item
    extras, false_flags, problems = [], [], []

    for item in items:
        text = (item.get("claim") or "").lower()
        line = int(item["key"]) if str(item.get("key") or "").isdigit() else None
        if line in silent:
            false_flags.append(item)
            continue
        hit = None
        for entry in entries:
            if entry["line"] != line and line is not None:
                continue
            if any(word.lower() in text for word in entry["find"]):
                if entry["id"] not in matched:
                    hit = entry
                    break
                hit = hit or entry      # a second claim for an already matched entry
        if hit is None:
            extras.append(item)
        elif hit["id"] not in matched:
            matched[hit["id"]] = item

    must = [e for e in entries if e.get("must")]
    caught = [e for e in must if e["id"] in matched]
    category_ok, priority_ok, priority_total = 0, 0, 0
    for entry in entries:
        item = matched.get(entry["id"])
        if item is None:
            continue
        category = item.get("category")
        if category in entry["allowed"]:
            category_ok += 1
        else:
            problems.append("%s: category %s, expected %s" % (
                entry["id"], category, "/".join(entry["allowed"])))
        if entry.get("min_priority"):
            priority_total += 1
            got = PRIORITY_RANK.get(item.get("priority"), 9)
            if got <= PRIORITY_RANK[entry["min_priority"]]:
                priority_ok += 1
            else:
                problems.append("%s: priority %s, expected at least %s" % (
                    entry["id"], item.get("priority"), entry["min_priority"]))
        for number in entry.get("never_numbers") or []:
            if re.search(r"(?<!\d)%s(?!\d)" % re.escape(number), item.get("claim") or ""):
                problems.append("%s: says %s, which was never said for this claim" % (
                    entry["id"], number))
    shown = len(items)
    return {
        "must": len(must), "caught": len(caught),
        "missed": [e["id"] for e in must if e["id"] not in matched],
        "recall": len(caught) / len(must) if must else 1.0,
        "matched": len(matched),
        "category_ok": category_ok,
        "category": category_ok / len(matched) if matched else 0.0,
        "priority_ok": priority_ok, "priority_total": priority_total,
        "false_flags": false_flags, "extras": extras, "problems": problems,
        "shown": shown, "dropped": list(dropped),
        "precision": (shown - len(false_flags) - len(extras)) / shown if shown else 1.0,
    }


def report(name, lines, items, result, errors, out=print):
    out("\n" + "=" * 72)
    out(name)
    out("=" * 72)
    for item in sorted(items, key=lambda i: PRIORITY_RANK.get(i.get("priority"), 9)):
        out("  [%-13s %-8s] line %-4s %s" % (
            item.get("category"), item.get("priority"), item.get("key") or "-",
            (item.get("claim") or "")[:80]))
        if item.get("question"):
            out("  %27s ask: %s" % ("", item["question"][:90]))
    for drop in result["dropped"]:
        out("  [dropped] %s  (%s)" % (drop["claim"][:70], drop["reason"]))
    for error in errors:
        out("  [error] %s" % error)
    out("  " + "-" * 70)
    out("  recall    %d/%d must-catch claims caught%s" % (
        result["caught"], result["must"],
        ("   missed: " + ", ".join(result["missed"])) if result["missed"] else ""))
    out("  category  %d/%d caught claims in an acceptable category" % (
        result["category_ok"], result["matched"]))
    if result["priority_total"]:
        out("  priority  %d/%d urgent claims marked urgent enough" % (
            result["priority_ok"], result["priority_total"]))
    out("  precision %.0f%%  (%d shown, %d pinned to a question line, %d not in the "
        "expected list)" % (100 * result["precision"], result["shown"],
                            len(result["false_flags"]), len(result["extras"])))
    for problem in result["problems"]:
        out("  ! " + problem)
    for item in result["false_flags"]:
        out("  ! pinned to a question line: %s" % item.get("claim"))
    for item in result["extras"]:
        out("  ? not expected (read it): %s" % item.get("claim"))


def run_all(args):
    expected = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
    names = [Path(args.file).name] if args.file else \
        [k for k in expected if not k.startswith("_")]
    totals = {"must": 0, "caught": 0, "matched": 0, "category_ok": 0, "shown": 0,
              "bad": 0, "priority_ok": 0, "priority_total": 0, "dropped": 0}
    for name in names:
        path = Path(args.file) if args.file else FIXTURES / name
        lines = read_lines(path, keep_speakers=args.keep_speakers)
        items, dropped, errors = replay(lines, batch=args.batch, search=args.search,
                                        model=args.model)
        result = score(items, expected.get(name) or {"claims": []}, dropped)
        report(name, lines, items, result, errors)
        for key in ("must", "caught", "matched", "category_ok", "shown",
                    "priority_ok", "priority_total"):
            totals[key] += result[key]
        totals["bad"] += len(result["false_flags"]) + len(result["extras"])
        totals["dropped"] += len(result["dropped"])
    print("\n" + "=" * 72)
    print("TOTAL  recall %d/%d (%.0f%%)   category %d/%d   priority %d/%d   "
          "precision %.0f%%   dropped by number guard %d" % (
              totals["caught"], totals["must"],
              100 * totals["caught"] / max(1, totals["must"]),
              totals["category_ok"], totals["matched"],
              totals["priority_ok"], totals["priority_total"],
              100 * (totals["shown"] - totals["bad"]) / max(1, totals["shown"]),
              totals["dropped"]))
    print("=" * 72)
    return 0


async def main_async(args):
    if args.mock:
        import diaglib
        async with diaglib.FakeStack():
            return await asyncio.to_thread(run_all, args)
    return await asyncio.to_thread(run_all, args)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("--file", help="one fixture .txt (must be in expected.json to score)")
    parser.add_argument("--search", action="store_true",
                        help="search the web for 'fact' claims (spends Tavily credits)")
    parser.add_argument("--mock", action="store_true", help="local fakes, no keys")
    parser.add_argument("--batch", type=int, default=3,
                        help="lines per check cycle (3 is roughly the app's 20 s)")
    parser.add_argument("--keep-speakers", action="store_true",
                        help="keep 'Founder:' labels (the live transcript has none)")
    parser.add_argument("--model", default=None, help="override LLM_MODEL")
    args = parser.parse_args()
    try:
        import diaglib
        diaglib.load_env()
    except Exception:
        pass
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
