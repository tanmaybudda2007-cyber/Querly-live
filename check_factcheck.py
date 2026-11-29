#!/usr/bin/env python3
"""
Probe 3 of 4: is the fact-checking actually working?

Takes a few sentences, pulls the checkable claims out of them, searches the web, decides
which results are official, and prints the verdict for each claim - with the time every
stage took. This is the probe to run when you want to know whether a claim would be
caught, without talking into a microphone.

    python check_factcheck.py                     # the built-in sample conversation
    python check_factcheck.py --text "Students can work 40 hours a week in Canada"
    python check_factcheck.py --file transcript.txt
    python check_factcheck.py --mock              # no keys, no credits

Needs SARVAM_API_KEY (for the model) and TAVILY_API_KEY (for the search).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import diaglib
from diaglib import Report

SAMPLE = "\n".join([
    "sir main Canada jaana chahta hoon study ke liye",
    "Canada mein study permit pe 40 hours kaam kar sakte hain, yeh consultancy ne bataya",
    "Melbourne mein tuition fees 45,000 Australian dollars hai",
])


def run(report, transcript):
    import research

    checker = research.ClaimChecker()

    report.line("\n  transcript given to the checker:")
    for line in transcript.splitlines():
        report.line("    %s" % line)
    report.line("")

    started = time.time()
    try:
        claims = checker.extract(transcript)
    except Exception as exc:
        report.check("claims could be extracted", False, str(exc)[:200])
        return report
    took = time.time() - started
    report.check("checkable claims were found", len(claims) > 0,
                 "the model returned none - is the text specific enough?")
    report.note("%d claim(s) in %.2f s" % (len(claims), took))
    if not claims:
        return report

    verdicts = []
    for number, claim in enumerate(claims, start=1):
        report.line("\n  claim %d: %s" % (number, claim["claim"]))
        report.line("    type: %s   priority: %s   entity: %s" % (
            claim.get("type"), claim.get("priority"), claim["entity"] or "-"))
        if claim.get("evidence"):
            report.line("    said as: %s" % claim["evidence"])
        if claim.get("question"):
            report.line("    ask:     %s" % claim["question"])
        if claim.get("type") != "fact":
            # Same rule as the app: only public facts are searched.
            category = research.category_of({"type": claim.get("type")})
            report.line("    VERDICT: %s (not searched: %s)" % (
                research.CATEGORY_LABELS[category].upper(),
                research.WHY_NOT_SEARCHED.get(claim.get("type"), "")[:70]))
            verdicts.append(category)
            continue
        report.line("    query: %s" % claim["query"])

        started = time.time()
        try:
            results = research.search(claim["query"], max_results=5)
        except research.SearchError as exc:
            report.check("claim %d could be searched" % number, False, str(exc))
            continue
        took = time.time() - started
        report.note("%d results in %.2f s" % (len(results), took))

        ranked = []
        for result in results:
            tier = research.authority(result["url"], result["title"], result["content"])
            ranked.append(dict(result, tier=tier["tier"], reason=tier["reason"]))
        ranked.sort(key=lambda r: (research.TIER_ORDER.get(r["tier"], 9), -r["score"]))
        for result in ranked[:4]:
            report.line("      [%-10s] %-58s %s"
                        % (result["tier"], result["title"][:58],
                           research.host_of(result["url"])))

        official = next((r for r in ranked if research.is_official(r["tier"])), None)
        if official is None:
            report.line("    VERDICT: no official source found - nothing to judge against")
            verdicts.append("no_official_source")
            continue

        report.line("    official: %s (%s)" % (official["title"][:60], official["reason"]))
        started = time.time()
        judged = checker.judge(claim, official)
        took = time.time() - started
        report.note("judged in %.2f s" % took)
        report.line("    VERDICT: %s" % judged["verdict"].upper())
        report.line("    why:     %s" % judged["why"])
        if judged["quote"]:
            report.line("    quote:   \"%s\"" % judged["quote"][:150])
        report.line("    source:  %s" % official["url"][:95])
        verdicts.append(judged["verdict"])

    report.line("")
    report.check("every claim reached a verdict", len(verdicts) == len(claims),
                 "%d verdicts for %d claims" % (len(verdicts), len(claims)))
    judged = [v for v in verdicts if v in ("supported", "contradicted", "unclear")]
    facts = [c for c in claims if c.get("type") == "fact"]
    if facts:
        report.check("at least one claim was judged against an official source",
                     len(judged) > 0, "all were 'no official source' or errors")
    else:
        report.note("no public facts to search: every claim was the speaker's own, vague "
                    "or an opinion, so no search credit was spent")
    contradicted = verdicts.count("contradicted")
    if contradicted:
        report.note("%d claim(s) contradicted an official source - those are the ones "
                    "the panel would flag red" % contradicted)
    return report


async def main_async(args, report):
    transcript = args.text or SAMPLE
    if args.file:
        from pathlib import Path
        transcript = Path(args.file).read_text(encoding="utf-8", errors="replace")
    if args.mock:
        async with diaglib.FakeStack():
            report.note("--mock: using the local fake model and fake search")
            # run() blocks on HTTP; the fakes live in this loop, so keep it free
            return await asyncio.to_thread(run, report, transcript)
    return await asyncio.to_thread(run, report, transcript)


def main():
    parser = argparse.ArgumentParser(description="Check the fact-checking leg")
    parser.add_argument("--text", help="what was said (one line per utterance)")
    parser.add_argument("--file", help="a text file of the conversation")
    parser.add_argument("--mock", action="store_true", help="use local fakes, no keys")
    args = parser.parse_args()

    diaglib.load_env()
    report = Report("Querly Live - probe 3: fact checking")
    if not args.mock:
        keys = diaglib.keys_present()
        if not report.check("SARVAM_API_KEY is set", keys["sarvam"],
                            "put it in .env, or run with --mock"):
            return report.finish()
        if not report.check("TAVILY_API_KEY is set", keys["tavily"],
                            "put it in .env, or run with --mock"):
            return report.finish()
    asyncio.run(main_async(args, report))
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
