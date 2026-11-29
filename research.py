"""Live fact-checking against official sources.

The question this answers is not "what is this conversation about" but "did somebody
just say something that is checkable, and is it true according to the institution or
the government". The people in these conversations are often students and education
consultancies, and the expensive mistakes are concrete: a fee, a deadline, a test
score, a work-hour limit, an eligibility rule.

Three rules keep it honest:

1. Only an official source may support or contradict a claim. A consultancy or
   aggregator page is shown as context, never as a verdict.
2. A verdict must carry a quote from the source. If the quote is not in the text we
   actually retrieved, the verdict is downgraded to "unclear" - that catches a model
   that answers from memory instead of from the page.
3. "Official" is decided mechanically (domain, then self-description), never by asking
   the model to judge authority.

MIT is the reason rule 3 is not a simple .edu check: MIT's own admissions site lives on
mitadmissions.org, not mit.edu, and says so on its about page.
"""

from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import urlparse

import requests

import notes

DEFAULT_BASE_URL = "https://api.tavily.com"

# ----------------------------------------------------------------- authority
# Government domains are patterns, so they keep working as countries are added.
GOV_SUFFIXES = (
    ".gov", ".gov.uk", ".gov.au", ".govt.nz", ".gc.ca", ".gov.de", ".gov.ie", ".gov.sg",
    ".go.jp", ".gov.in", ".govt.wales", ".gov.scot", ".gov.nl", ".gov.se", ".gov.no",
    ".gov.dk", ".gov.fi", ".gov.pl", ".gov.cy", ".gov.mt", ".gov.hu", ".gov.pt",
    ".gouv.fr", ".gv.at", ".europa.eu", ".govt.nz", ".gov.bd", ".gov.pk", ".gov.lk",
)
GOV_HOSTS = {
    "canada.ca", "cic.gc.ca", "ircc.canada.ca", "homeaffairs.gov.au",
    "immi.homeaffairs.gov.au", "gov.uk", "uscis.gov", "travel.state.gov",
    "educationusa.state.gov", "study-in-germany.de", "daad.de", "universityadmissions.se",
    "studyinnl.org", "nuffic.nl", "dfat.gov.au", "isec.gov.ie",
}

# University domains: patterns for the systems that use them. Germany and Canada use
# plain country domains (tum.de, utoronto.ca), so those are caught by the
# self-description check below instead.
UNI_SUFFIXES = (
    ".edu", ".edu.au", ".ac.uk", ".ac.nz", ".edu.sg", ".ac.in", ".edu.my", ".ac.za",
    ".edu.hk", ".ac.jp", ".edu.pk", ".edu.bd", ".ac.lk", ".edu.np", ".ac.at", ".edu.tr",
    ".ac.kr", ".edu.mx", ".edu.br", ".ac.th", ".ac.id", ".edu.ph", ".edu.vn",
)

# Consultancies, agents and aggregators: the sources most likely to be wrong about
# rules, and the ones a student most needs to see labelled. Matched as substrings of
# the host, so "study-abroad-x.com" and "studyabroad.example" both hit.
AGENT_HINTS = (
    "consult", "immigra", "visa", "studyabroad", "study-abroad", "studyin", "overseas",
    "abroad", "yatra", "applyboard", "idp", "shiksha", "collegedunia", "yocket",
    "leverageedu", "upgrad", "aecc", "edwise", "chopras", "kanan", "globalopportunit",
    "global-opportunit", "studygroup", "eduglobal", "career",
)

SELF_DECLARED = ("official website", "official site", "official web site",
                 "official portal", "the official")

TIER_ORDER = {"government": 0, "official": 1, "agent": 2, "other": 3}


def host_of(url):
    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


# Regulators and standards bodies that are authoritative for an industry but do not
# live on a .gov domain. Without these, a pharma or construction claim finds the real
# authority (who.int, iso.org, ice.org.uk) and the classifier calls it third-party,
# so the claim is reported as "no official source" and never flagged.
OFFICIAL_BODIES = {
    # health and medicines
    "who.int", "iarc.who.int", "ema.europa.eu", "ich.org", "usp.org", "nice.org.uk",
    "mhra.gov.uk", "cdsco.gov.in", "fda.gov", "nih.gov", "cdc.gov", "icmr.gov.in",
    # standards, engineering, safety
    "iso.org", "iec.ch", "ieee.org", "ietf.org", "w3.org", "astm.org", "nfpa.org",
    "asme.org", "ashrae.org", "aci-int.org", "fidic.org", "ice.org.uk", "nist.gov",
    "bis.gov.in", "osha.gov", "hse.gov.uk", "ilo.org",
    # education and testing
    "ucas.com", "collegeboard.org", "ets.org", "britishcouncil.org", "ielts.org",
    "cambridgeenglish.org",
    # finance and tax
    "rbi.org.in", "sebi.gov.in", "irdai.gov.in", "incometax.gov.in",
}


def authority(url, title="", content="", entity=""):
    """Decide how much this source can be trusted, mechanically.

    Returns {"tier": government|official|agent|other, "reason": "..."}.
    """
    host = host_of(url)
    if not host:
        return {"tier": "other", "reason": "unparseable URL"}
    if host in GOV_HOSTS or host.endswith(GOV_SUFFIXES):
        return {"tier": "government", "reason": "government domain (%s)" % host}
    if host in OFFICIAL_BODIES or host.endswith(".int"):
        return {"tier": "official",
                "reason": "regulator or standards body (%s)" % host}
    if host.endswith(UNI_SUFFIXES):
        return {"tier": "official", "reason": "university domain (%s)" % host}
    if any(hint in host for hint in AGENT_HINTS):
        return {"tier": "agent", "reason": "consultancy or aggregator (%s)" % host}
    text = (title + " " + content).lower()
    if any(phrase in text for phrase in SELF_DECLARED):
        return {"tier": "official",
                "reason": "%s describes itself as the official site" % host}
    return {"tier": "other", "reason": "third-party site (%s)" % host}


def is_official(tier):
    return tier in ("government", "official")


# -------------------------------------------------------------------- search
def tavily_key():
    return (os.environ.get("TAVILY_API_KEY") or "").strip()


def tavily_url():
    return (os.environ.get("TAVILY_BASE_URL") or DEFAULT_BASE_URL).rstrip("/") + "/search"


def tavily_depth():
    return os.environ.get("TAVILY_DEPTH") or "fast"


class SearchError(RuntimeError):
    pass


_depth_fallback = {"used": None}


def search(query, max_results=5, include_domains=None, timeout=25, restrict=False):
    """One Tavily search. Returns a list of {title, url, content, score}."""
    key = tavily_key()
    if not key:
        raise SearchError("TAVILY_API_KEY is not set, so the web cannot be searched.")
    body = {
        "query": query,
        "search_depth": _depth_fallback["used"] or tavily_depth(),
        "max_results": max(1, min(10, max_results)),
        "include_answer": False,
        "include_raw_content": False,
        "api_key": key,
    }
    if include_domains:
        body["include_domains"] = list(include_domains)[:20]
        # "prefer" keeps the wider web in play; "restrict" is for hunting a specific
        # page on one official site when the first excerpt was too thin to judge.
        body["include_domains_mode"] = "restrict" if restrict else "prefer"

    try:
        response = requests.post(
            tavily_url(), json=body, timeout=timeout,
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
    except requests.RequestException as exc:
        raise SearchError("Could not reach the search API - %s" % exc) from None

    # `fast`/`ultra-fast` are newer depths; if this account does not know them, fall
    # back to `basic` once and remember it for the rest of the session.
    if response.status_code in (400, 422) and body["search_depth"] != "basic" \
            and "search_depth" in response.text.lower():
        _depth_fallback["used"] = "basic"
        body["search_depth"] = "basic"
        try:
            response = requests.post(
                tavily_url(), json=body, timeout=timeout,
                headers={"Authorization": "Bearer " + key,
                         "Content-Type": "application/json"})
        except requests.RequestException as exc:
            raise SearchError("Could not reach the search API - %s" % exc) from None

    if response.status_code != 200:
        raise SearchError(describe_search_error(response.status_code, response.text))

    try:
        payload = response.json()
    except ValueError:
        raise SearchError("The search API returned something that is not JSON.") from None
    results = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        results.append({
            "title": (item.get("title") or "").strip(),
            "url": item["url"],
            "content": (item.get("content") or "").strip(),
            "score": float(item.get("score") or 0),
        })
    return results


def describe_search_error(status, text):
    if status in (401, 403):
        return ("The search API rejected the key (HTTP %d). Check TAVILY_API_KEY." % status)
    if status == 429:
        return "The search API is rate limiting (HTTP 429). Checks will catch up."
    if status == 432 or "credit" in (text or "").lower():
        return "The search API is out of credits for this month."
    return "The search API failed (HTTP %d): %s" % (status, (text or "")[:200])


# --------------------------------------------------------------------- claims
# Industry-neutral triggers. The earlier list was education-only, so a pharma or
# construction sentence with no digits in it never reached the model at all.
CHECKABLE = re.compile(
    r"\d|"
    # education
    r"ielts|toefl|pte|duolingo|gpa|cgpa|fee|tuition|intake|visa|permit|scholarship|"
    r"backlog|sop|lor|eligibility|eligible|residency|score|band|university|college|"
    # money, dates, quantities in general
    r"cost|price|rate|charge|budget|quote|deadline|last date|valid|expiry|expire|"
    r"duration|warranty|guarantee|percent|rupee|dollar|lakh|crore|month|year|week|"
    # pharma and health
    r"dose|dosage|mg\b|ml\b|tablet|capsule|side effect|contraindicat|prescription|"
    r"fda|ema|cdsco|approval|clinical|trial|batch|shelf life|storage|"
    # construction, engineering, safety
    r"sq\.?\s?ft|square feet|sqm|grade|concrete|cement|steel|load|capacity|span|"
    r"safety|hazard|standard|code|is code|bis|astm|iso|cement|asbestos|permit to work|"
    # general compliance
    r"law|legal|regulation|licen[cs]e|tax|gst|insurance|contract|clause|penalty|"
    # Hinglish, as it comes out in translit mode
    r"kitna|kitne|kharcha|paisa|paise|rupaye|zaroori|jaruri|chahiye|milega|hoga|"
    r"mahina|mahine|saal|din|ghanta|hafte|sasta|mehnga|zyada|kam\b|"
    # Devanagari, for native-script mode
    r"फीस|खर्च|पैसा|पैसे|कितना|कितने|ज़रूरी|जरूरी|चाहिए|मिलेगा|होगा|महीना|महीने|"
    r"साल|दिन|घंटा|हफ्ते|प्रतिशत|लाख|करोड़|कीमत|दाम|तारीख|समय|मान्य|अनुमति|"
    r"सुरक्षा|मानक|कानून|नियम",
    re.IGNORECASE)

CLAIM_PROMPT = """You are fact-checking a live conversation, from an automatic transcript \
in {language}. The conversation could be about anything: a student and an education \
agent, a pharma salesperson, a construction contractor, a software team. Treat every \
industry the same way. The people talking may be wrong, or may be repeating something \
a salesperson told them.

New transcript:
{transcript}

Extract ONLY claims that a reliable outside source could settle, in any industry. A \
checkable claim is a specific fact: a price or fee, a deadline or date, a number or \
measurement, a requirement or eligibility rule, a regulation or approval, a specification \
or standard, a dosage or limit, a warranty or contract term, a legal obligation.
Ignore opinions, plans, guesses, small talk, and anything about one specific person.
Do NOT force the conversation into education topics: if it is about medicine, building \
sites or software, extract those claims.

Reply with ONLY a JSON array, at most 3 items, like:
[{{"claim": "the claim in one sentence, in English", \
"kind": "price|deadline|number|requirement|regulation|specification|legal|other", \
"domain": "the industry or field, e.g. education, pharma, construction, software", \
"entity": "the organisation, product, standard or place it is about", \
"query": "a short web search that would find the authoritative page for this", \
"evidence": "the exact words from the transcript above that state this claim, copied \
verbatim, 5-20 words"}}]
Copy the evidence character for character from the transcript, in the language it was said. \
Reply with [] if there is nothing checkable."""

JUDGE_PROMPT = """Check one claim against an official source.

Claim: {claim}
Industry context: {domain_context}

Official source: {title} ({domain})
Text from that page:
{content}

Decide using ONLY the text above. Reply with ONLY a JSON object:
{{"verdict": "supported" | "contradicted" | "unclear",
 "why": "one short sentence",
 "quote": "the exact words from the text above that decide it, or empty string"}}"""


def parse_json(text, expect):
    """Pull the first JSON array/object out of a chatty reply."""
    if not text:
        return None
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    open_char, close_char = ("[", "]") if expect == "list" else ("{", "}")
    start, end = cleaned.find(open_char), cleaned.rfind(close_char)
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(cleaned[start:end + 1])
    except ValueError:
        return None


# A word is word characters plus combining marks. Python's \w alone does NOT include
# Indic vowel signs, anusvara, virama or nukta (they are category Mn/Mc), so with \w+
# "कनाडा" split into ["कन", "ड"] and "काम" (work) and "कम" (less) normalised to the
# same thing. Ranges: Latin combining accents, then the Indic blocks Devanagari ..
# Sinhala minus the danda/double danda (U+0964/5, sentence punctuation), plus ZWJ/ZWNJ.
_WORD = re.compile(r"[\w\u0300-\u036f\u0900-\u0963\u0966-\u0dff\u200c\u200d]+")


def _tokens(text):
    # Unicode words, so Devanagari and Hinglish evidence is not stripped to nothing or
    # broken into consonant fragments. The old ASCII-only version made every
    # native-script claim unlocatable; the \w-only version fragmented it.
    return _WORD.findall((text or "").lower())


def _longest_run(needle, haystack):
    """Length of the longest run of needle tokens that appears contiguously."""
    if not needle or not haystack:
        return 0
    best = 0
    previous = [0] * (len(haystack) + 1)
    for token in needle:
        current = [0] * (len(haystack) + 1)
        for index, other in enumerate(haystack, start=1):
            if token == other:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def locate(evidence, lines, threshold=0.5):
    """Which transcript line stated this claim? Returns that line's key, or None.

    The model is asked to copy the evidence verbatim, but it may still trim or
    paraphrase it, so this compares token runs rather than exact strings. Below half
    the evidence words matching contiguously, we return None: flagging the wrong line
    is worse than flagging nothing.
    """
    needle = _tokens(evidence)
    if not needle:
        return None
    best_key, best_score = None, 0.0
    for entry in lines:
        score = _longest_run(needle, _tokens(entry["text"])) / len(needle)
        if score > best_score:
            best_key, best_score = entry.get("key"), score
    return best_key if best_score >= threshold else None


def normalize_claim(text):
    # Same word definition as _tokens, so dedup never merges two different Hindi words
    # that differ only in a vowel sign.
    return " ".join(_tokens(text))


class ClaimChecker:
    """Collects transcript lines, pulls out checkable claims, verifies them."""

    def __init__(self, check_every=20.0, max_per_session=30, max_per_cycle=2,
                 min_chars=40, model=None):
        self.check_every = float(check_every)
        self.max_per_session = int(max_per_session)
        self.max_per_cycle = int(max_per_cycle)
        self.min_chars = int(min_chars)
        self.model = model
        self.pending = []
        self.seen = {}          # normalized claim -> item
        self.items = []         # in the order they were checked
        self.searches = 0
        self.last_check_at = time.time()   # the first check waits for context
        self.cycles = 0

    # ------------------------------------------------------------------ input
    def add_line(self, text, key=None):
        """`key` identifies the transcript line, so the page can flag that line."""
        if text and text.strip():
            self.pending.append({"text": text.strip(), "key": key})

    def should_check(self):
        if not self.pending:
            return False
        if self.searches >= self.max_per_session:
            return False
        text = " ".join(entry["text"] for entry in self.pending[-8:])
        if len(text) < self.min_chars:
            return False
        if not CHECKABLE.search(text):
            return False   # cheap gate: no numbers or rule words, no model call
        return (time.time() - self.last_check_at) >= self.check_every

    # ----------------------------------------------------------------- claims
    def extract(self, transcript):
        prompt = notes._fill(CLAIM_PROMPT, {
            "language": "Hindi or English (mixed)",
            "transcript": transcript[-4000:],
        })
        reply = notes.chat([{"role": "user", "content": prompt}], model=self.model,
                           max_tokens=notes.max_tokens_for("ask"))
        claims = parse_json(reply, "list")
        if not isinstance(claims, list):
            return []
        out = []
        for claim in claims:
            if not isinstance(claim, dict):
                continue
            text = str(claim.get("claim") or "").strip()
            if len(text) < 8:
                continue
            out.append({
                "claim": text,
                "kind": str(claim.get("kind") or "other")[:20],
                "entity": str(claim.get("entity") or "")[:120],
                "query": (str(claim.get("query") or "") or text)[:200],
                "domain": str(claim.get("domain") or "")[:60],
                "evidence": str(claim.get("evidence") or "")[:300],
            })
        return out[:3]

    # ------------------------------------------------------------- verify one
    def check(self, claim):
        """Search, classify, judge. Returns the item shown in the panel."""
        try:
            results = search(claim["query"], max_results=6)
            self.searches += 1
        except SearchError as exc:
            return {"claim": claim["claim"], "kind": claim["kind"],
                    "key": claim.get("key"),
                    "verdict": "error", "why": str(exc), "quote": "",
                    "source": None, "others": []}

        ranked = []
        for result in results:
            tier = authority(result["url"], result["title"], result["content"],
                             claim.get("entity", ""))
            ranked.append(dict(result, tier=tier["tier"], reason=tier["reason"]))
        ranked.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 9), -r["score"]))

        others = [{"title": r["title"], "url": r["url"], "tier": r["tier"],
                   "reason": r["reason"]} for r in ranked
                  if not is_official(r["tier"])][:3]

        best = next((r for r in ranked if is_official(r["tier"])), None)
        if best is None:
            return {"claim": claim["claim"], "kind": claim["kind"],
                    "key": claim.get("key"),
                    "verdict": "no_official_source",
                    "why": "No official page found for this. Third-party links below are "
                           "not evidence.",
                    "quote": "", "source": None, "others": others}

        judged = self.judge(claim, best)

        # A short excerpt often means "could not confirm" for the wrong reason: the
        # search returned a nav page, not the page that answers the claim. Ask again,
        # restricted to that one official site, and keep the better answer.
        if judged["verdict"] == "unclear" and len(best.get("content") or "") < 800 \
                and self.searches < self.max_per_session:
            deeper = self.deepen(claim, best)
            if deeper is not None:
                again = self.judge(claim, deeper)
                if again["verdict"] != "unclear":
                    judged = again
                    best = deeper
        return {
            "claim": claim["claim"],
            "kind": claim["kind"],
            "key": claim.get("key"),
            "verdict": judged["verdict"],
            "why": judged["why"],
            "quote": judged["quote"],
            "source": {"title": best["title"], "url": best["url"],
                       "domain": host_of(best["url"]), "tier": best["tier"],
                       "reason": best["reason"]},
            "others": others,
        }

    def deepen(self, claim, source):
        """Re-search one official site for a fuller excerpt. Costs one more search."""
        host = host_of(source["url"])
        if not host:
            return None
        try:
            results = search(claim.get("query") or claim["claim"], max_results=3,
                             include_domains=[host], restrict=True)
        except SearchError:
            return None
        self.searches += 1
        best = None
        for result in results:
            tier = authority(result["url"], result["title"], result["content"])
            if not is_official(tier["tier"]):
                continue
            if best is None or len(result.get("content") or "") > \
                    len(best.get("content") or ""):
                best = dict(result, tier=tier["tier"], reason=tier["reason"])
        return best

    def judge(self, claim, source):
        prompt = notes._fill(JUDGE_PROMPT, {
            "claim": claim["claim"],
            "domain_context": claim.get("domain") or "not stated",
            "title": source["title"] or source["url"],
            "domain": host_of(source["url"]),
            "content": (source["content"] or "")[:2500],
        })
        try:
            reply = notes.chat([{"role": "user", "content": prompt}], model=self.model,
                               max_tokens=notes.max_tokens_for("ask"))
        except Exception as exc:
            return {"verdict": "unclear", "why": "Could not check: %s" % str(exc)[:150],
                    "quote": ""}
        data = parse_json(reply, "dict") or {}
        verdict = str(data.get("verdict") or "unclear").lower()
        if verdict not in ("supported", "contradicted", "unclear"):
            verdict = "unclear"
        why = str(data.get("why") or "")[:300]
        quote = str(data.get("quote") or "").strip()[:400]

        # The guard: a verdict must be backed by words that are really on the page.
        if verdict in ("supported", "contradicted") and quote:
            haystack = re.sub(r"\s+", " ", (source["content"] or "")).lower()
            needle = re.sub(r"\s+", " ", quote).lower()
            if needle and needle not in haystack:
                verdict = "unclear"
                why = ("The model's quote is not on the page, so this is unverified. "
                       + why)[:300]
                quote = ""
        elif verdict in ("supported", "contradicted") and not quote:
            verdict = "unclear"
            why = ("The model gave no quote from the page, so this is unverified. "
                   + why)[:300]
        return {"verdict": verdict, "why": why, "quote": quote}

    # ------------------------------------------------------------------- cycle
    def run_cycle(self, force=False):
        """One round: extract claims from what is pending, check a couple of them."""
        if not self.pending:
            return None
        if not force and not self.should_check():
            return None
        lines = list(self.pending)
        transcript = "\n".join(entry["text"] for entry in lines)
        self.pending = []
        self.last_check_at = time.time()
        self.cycles += 1

        try:
            claims = self.extract(transcript)
        except Exception as exc:
            return {"type": "checks", "items": [],
                    "error": notes.describe_llm_error(exc), "searches": self.searches}

        fresh = []
        for claim in claims:
            key = normalize_claim(claim["claim"])
            if key and key not in self.seen:
                claim["key"] = locate(claim.get("evidence"), lines)
                fresh.append(claim)
        if not fresh:
            return {"type": "checks", "items": [], "searches": self.searches,
                    "checked": len(self.items)}

        room = self.max_per_session - self.searches
        items = []
        for claim in fresh[:max(0, min(self.max_per_cycle, room))]:
            item = self.check(claim)
            self.seen[normalize_claim(claim["claim"])] = item
            self.items.append(item)
            items.append(item)
        return {"type": "checks", "items": items, "searches": self.searches,
                "checked": len(self.items)}

    def status(self):
        return {"searches": self.searches, "checked": len(self.items),
                "max_searches": self.max_per_session, "enabled": bool(tavily_key())}
