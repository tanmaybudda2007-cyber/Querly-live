#!/usr/bin/env python3
"""
A fake Tavily search endpoint, so the fact-checking path can be tested with no key and
no credits.

IT DOES NOT SEARCH. It pattern-matches the query and replays a canned result set in the
same shape api.tavily.com/search returns, including a government page, a university page
and a consultancy page, so the classifier and the verdict logic can be exercised.

    python mock_tavily.py                 # http://127.0.0.1:8795/search
    python mock_tavily.py --fail 401      # answer every call with that status

Then point the app at it:

    $env:TAVILY_BASE_URL="http://127.0.0.1:8795"
    $env:TAVILY_API_KEY="dummy"
"""

from __future__ import annotations

import argparse
import sys

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Mock Tavily search")

SETTINGS = {"fail": 0, "calls": 0}

GOV = {
    "title": "Work off campus as an international student - Canada.ca",
    "url": "https://www.canada.ca/en/immigration-refugees-citizenship/services/study-canada/work/work-off-campus.html",
    "content": ("If you're a full-time student at a designated learning institution, you "
                "can work up to 24 hours per week off campus during the academic session. "
                "You can work full-time during scheduled breaks."),
    "score": 0.81,
}
UNI = {
    "title": "Tuition fees for international students - The University of Melbourne",
    "url": "https://study.unimelb.edu.au/find/apply/international-students/tuition-fees",
    "content": ("International students in the Bachelor of Science pay an indicative annual "
                "tuition fee of AUD 51,904 for 2026. Fees are reviewed each year."),
    "score": 0.74,
}
UNI_ADMISSIONS = {
    "title": "English language requirements | MIT Admissions",
    "url": "https://mitadmissions.org/apply/firstyear/tests-scores/",
    "content": ("MIT Admissions is the official website of MIT's Office of Undergraduate "
                "Admissions. We require the SAT or ACT; we do not require IELTS or TOEFL."),
    "score": 0.69,
}
AGENT = {
    "title": "Study in Canada: work 40 hours a week - Free assessment",
    "url": "https://www.studyabroad-consultants.example/study-in-canada-work-hours",
    "content": ("Our counsellors can help you study in Canada. Students can work 40 hours "
                "per week while studying and get PR in two years. Book a free assessment."),
    "score": 0.88,
}
AGGREGATOR = {
    "title": "University of Melbourne tuition fees 2026 - Collegedunia",
    "url": "https://collegedunia.example/university-of-melbourne/tuition-fees",
    "content": ("Melbourne tuition starts from AUD 45,000 per year. Apply through us and get "
                "a scholarship of up to 30%."),
    "score": 0.79,
}
BLOG = {
    "title": "How to get PR in Canada after your studies - blog",
    "url": "https://random-overseas-blog.example/pr-canada-after-study",
    "content": "Here are ten tips to get permanent residency quickly after graduation.",
    "score": 0.55,
}


# Other industries, so the classifier can be exercised outside education.
PHARMA_FDA = {
    "title": "Metformin prescribing information - FDA",
    "url": "https://www.fda.gov/drugs/label/metformin-prescribing-information",
    "content": ("The usual starting dose is 500 mg twice daily with meals, increased "
                "gradually. Maximum 2550 mg per day. Contraindicated in severe renal "
                "impairment."),
    "score": 0.77,
}
PHARMA_WHO = {
    "title": "Metformin - WHO Model List of Essential Medicines",
    "url": "https://www.who.int/groups/expert-committee/essential-medicines/metformin",
    "content": ("Metformin is included in the WHO Model List of Essential Medicines. "
                "Dosing follows national guidance."),
    "score": 0.71,
}
PHARMA_BLOG = {
    "title": "10 things doctors never tell you about metformin",
    "url": "https://healthblog.example/metformin-secrets",
    "content": "Metformin can be taken at any dose you like, with no upper limit.",
    "score": 0.84,
}
BUILD_HSE = {
    "title": "Work at height - HSE",
    "url": "https://www.hse.gov.uk/work-at-height/index.htm",
    "content": ("Falls from height remain one of the biggest causes of workplace deaths. "
                "Work at height must be planned, supervised and carried out by competent "
                "people, and avoided where possible."),
    "score": 0.73,
}
BUILD_ISO = {
    "title": "Concrete specification - ISO",
    "url": "https://www.iso.org/standard/concrete-specification",
    "content": ("This document specifies requirements for concrete used in structures, "
                "including strength classes and curing."),
    "score": 0.68,
}
BUILD_CONTRACTOR = {
    "title": "Why you do not need scaffolding for a two storey house",
    "url": "https://quickbuild-contractors.example/no-scaffolding",
    "content": "You can work at any height without a permit, it is only advice.",
    "score": 0.9,
}


def pick(query):
    q = (query or "").lower()
    # Most specific first: "workplace" must not fall into the student-work branch.
    if any(word in q for word in ("dose", "dosage", "mg", "tablet", "drug", "metformin",
                                  "medicine", "pharma")):
        return [PHARMA_BLOG, PHARMA_WHO, PHARMA_FDA]
    if any(word in q for word in ("concrete", "cement", "height", "scaffold", "steel",
                                  "construction", "site", "workplace")):
        return [BUILD_CONTRACTOR, BUILD_ISO, BUILD_HSE]
    if any(word in q for word in ("ielts", "toefl", "english", "sat", "act")):
        return [AGENT, UNI_ADMISSIONS, BLOG]
    if any(word in q for word in ("fee", "tuition", "cost")):
        return [AGGREGATOR, UNI, BLOG]
    if any(word in q for word in ("study permit", "student", "hours", "visa", "permit",
                                  "pr", "residency")):
        return [AGENT, GOV, BLOG, AGGREGATOR]
    return [BLOG, AGGREGATOR]


@app.post("/search")
async def search(request: Request):
    if SETTINGS["fail"]:
        return JSONResponse({"detail": "mock failure"}, status_code=SETTINGS["fail"])
    SETTINGS["calls"] += 1
    try:
        body = await request.json()
    except Exception:
        body = {}
    query = str(body.get("query") or "")
    include = body.get("include_domains") or []
    mode = body.get("include_domains_mode") or "restrict"
    results = pick(query)
    if include:
        if mode == "restrict":
            # a hard filter, the way the real API behaves in restrict mode
            results = [r for r in results if any(d in r["url"] for d in include)]
        else:
            results = sorted(results, key=lambda r: not any(d in r["url"] for d in include))
    return JSONResponse({
        "query": query,
        "response_time": 0.21,
        "results": results[: int(body.get("max_results") or 5)],
    })


def main():
    parser = argparse.ArgumentParser(description="Fake Tavily search endpoint")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8795)
    parser.add_argument("--fail", type=int, default=0)
    args = parser.parse_args()
    SETTINGS["fail"] = args.fail
    print("mock Tavily search on http://%s:%d/search" % (args.host, args.port), flush=True)
    print("(this is a fake: it replays canned results)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="error")


if __name__ == "__main__":
    sys.exit(main())
