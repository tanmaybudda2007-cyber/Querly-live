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


def distinct_sites(results, exclude=""):
    """One link per site. Two pages from the same aggregator are one source, not two:
    showing researchnester twice made it look like independent confirmation."""
    out, seen = [], {exclude} if exclude else set()
    for r in results:
        host = host_of(r.get("url", ""))
        if not host or host in seen:
            continue
        seen.add(host)
        out.append({"title": r.get("title", ""), "url": r["url"],
                    "tier": r.get("tier"), "reason": r.get("reason")})
    return out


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
    # sales, pitch and performance claims: the speaker's own results, absolutes and
    # comparisons. Without these, "the traction has been phenomenal" or "completely
    # safe" never reached the model unless a number happened to be said nearby.
    r"\bsafe|proven|recommend|partner|guarantee|replace|\bbest\b|biggest|largest|"
    r"fastest|cheapest|leading|completely|totally|increase|reduc|improv|growth|"
    r"double|market|revenue|customer|client|traction|research|studies|study\b|"
    r"\bdata\b|doctor|approved|certified|accredited|autonom|benchmark|"
    # Hinglish, as it comes out in translit mode
    r"kitna|kitne|kharcha|paisa|paise|rupaye|zaroori|jaruri|chahiye|milega|hoga|"
    r"mahina|mahine|saal|\bdin\b|ghanta|hafte|sasta|mehnga|zyada|kam\b|"
    r"sabse|pakka|"
    # Devanagari, for native-script mode
    r"फीस|खर्च|पैसा|पैसे|कितना|कितने|ज़रूरी|जरूरी|चाहिए|मिलेगा|होगा|महीना|महीने|"
    r"साल|दिन|घंटा|हफ्ते|प्रतिशत|लाख|करोड़|कीमत|दाम|तारीख|समय|मान्य|अनुमति|"
    r"सुरक्षा|मानक|कानून|नियम",
    re.IGNORECASE)

CLAIM_PROMPT = """You help someone listen critically to a live conversation. The \
transcript comes from automatic speech recognition, in {language}, and may contain small \
recognition errors. It can be about anything: a sales pitch, an investor meeting, a student \
and an education agent, a pharma rep, a contractor, a software vendor.

Earlier in the conversation (context only, do NOT list claims from it):
{context}

Claims already listed (do NOT repeat them):
{already}

New transcript:
{transcript}

List the claims in the NEW transcript that the listener should not simply accept. If one \
sentence makes two claims, list them separately. Give each a type:
- "fact": about the outside world, and a public official source could confirm or refute \
it (a market size, a national statistic, a fee, a rule or law, a dosage, a standard).
- "own": about the speaker's own product, company, results, internal data, customers, \
partners or users. No website can confirm these; the speaker has to show the evidence.
- "vague": sounds impressive but gives nothing to check ("significantly better", \
"phenomenal traction", "thousands of requests", "biggest institutions").
- "opinion": a belief, prediction or forecast ("I think", "will replace", "is going to", \
"expected to by 2030").
Do NOT list: questions, greetings, small talk, what a listener asks or doubts, or textbook \
facts nobody disputes (but DO list what the speaker claims their product does with them).

priority: "critical" for health or safety claims and absolute promises (completely safe, \
no side effects, guaranteed, 100%); "high" for specific numbers or results a decision may \
rest on; "medium" for vague or general claims; "low" for opinions and predictions.

question: one short follow-up the listener could ask out loud, using the speaker's own \
number or words, that asks for the missing data, method, sample, baseline or source.

Reply with ONLY a JSON array, most important first, at most 8 items, like:
[{"claim": "one sentence in English, keeping the speaker's exact numbers", \
"type": "fact|own|vague|opinion", "priority": "critical|high|medium|low", \
"question": "the follow-up question", \
"domain": "the industry or field, e.g. edtech, pharma, construction, software", \
"entity": "the organisation, product, standard or place it is about", \
"query": "for type fact only: a short web search that would find the official page", \
"evidence": "the exact words from the NEW transcript that state this claim, copied \
verbatim, 5-20 words"}]
Copy the evidence character for character, in the language it was said. Keep every number \
exactly as it was spoken, and never take a number from a different sentence. \
Reply with [] if there is nothing worth listing."""

JUDGE_PROMPT = """Check one claim against an official source.

Claim: {claim}
Industry context: {domain_context}

Official source: {title} ({domain})
Text from that page:
{content}

Decide using ONLY the text above. Say "supported" or "contradicted" only if the text \
is about this same claim: the same subject and, where the claim has a number, that number. \
A page that is only about the same topic in general is "unclear".
Reply with ONLY a JSON object:
{"verdict": "supported" | "contradicted" | "unclear",
 "why": "one short sentence",
 "quote": "the exact words from the text above that decide it, or empty string"}"""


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


# ------------------------------------------------------------ classification
# What the model says a claim is. Only "fact" is ever searched: a website cannot
# confirm "our internal data shows 42%", and searching for it is how a general page
# about Vitamin D3 ended up "supporting" one salesman's product.
CLAIM_TYPES = ("fact", "own", "vague", "opinion")
_TYPE_ALIASES = {
    "speaker": "own", "self": "own", "own_claim": "own", "company": "own",
    "product": "own", "internal": "own", "anecdote": "own",
    "prediction": "opinion", "forecast": "opinion", "belief": "opinion",
    "subjective": "opinion",
    "unclear": "vague", "ambiguous": "vague", "needs_context": "vague",
    "statistic": "fact", "public": "fact", "number": "fact",
}
PRIORITIES = {"critical": 0, "high": 1, "medium": 2, "low": 3}

# The five categories the panel shows. "Unverified" never means "false".
CATEGORY_LABELS = {
    "supported": "Supported",
    "contradicted": "Contradicted",
    "unverified": "Unverified",
    "needs_context": "Needs context",
    "opinion": "Opinion / prediction",
}

WHY_NOT_SEARCHED = {
    "own": ("The speaker's own claim about their product, company or data. No public "
            "source can confirm it, so ask for the evidence. That is not evidence that "
            "it is wrong."),
    "vague": "Too vague to check: no number, method, sample or source was given.",
    "opinion": "An opinion or forecast, not a fact. Treat it as the speaker's view.",
}


def claim_type(value):
    """Normalise the model's type label. Anything unknown is a checkable fact, which
    is how every claim was treated before types existed."""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in CLAIM_TYPES:
        return text
    return _TYPE_ALIASES.get(text, "fact")


def claim_priority(value, claim_text="", kind=""):
    text = str(value or "").strip().lower()
    priority = text if text in PRIORITIES else ("low" if kind == "opinion" else "medium")
    # A health or safety absolute is critical whatever the model said: "completely
    # safe, no side effects" was the most serious miss in the pharma test.
    if SAFETY_ABSOLUTE.search(claim_text or ""):
        priority = "critical"
    return priority


SAFETY_ABSOLUTE = re.compile(
    r"(complete(ly)?|totally|100\s?%|absolutely|perfectly|fully)\s+(safe|harmless)|"
    r"no\s+(known\s+)?side[\s-]?effects?|without\s+(any\s+)?side[\s-]?effects?|"
    r"zero\s+side[\s-]?effects?|practically\s+no\s+side|no\s+risk|risk[\s-]free|"
    r"guaranteed\s+(cure|results?|safe)|\bcures?\b",
    re.IGNORECASE)


def category_of(item):
    """The panel category for a finished item, from its verdict and type."""
    verdict = item.get("verdict")
    if verdict in ("supported", "contradicted"):
        return verdict
    kind = item.get("type")
    if kind == "opinion":
        return "opinion"
    if kind == "vague":
        return "needs_context"
    return "unverified"


# ------------------------------------------------------------- number guard
_NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11",
    "twelve": "12", "fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40",
    "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90",
    "hundred": "100",
    # Hinglish, as transliterated
    "ek": "1", "do": "2", "teen": "3", "char": "4", "chaar": "4", "paanch": "5",
    "panch": "5", "chhe": "6", "saat": "7", "aath": "8", "nau": "9", "das": "10",
    "bees": "20", "pachas": "50", "sau": "100",
}


def numbers_in(text, words=False):
    """The numbers written in a text, normalised: "45,000" -> "45000", "2.5" stays.
    With words=True, spelled-out numbers count too ("three months")."""
    found = set()
    for raw in re.findall(r"\d+(?:[.,]\d+)*", text or ""):
        value = raw.replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".") or "0"
        found.add(value.lstrip("0") or "0")
    if words:
        for token in _tokens(text):
            if token in _NUMBER_WORDS:
                found.add(_NUMBER_WORDS[token])
    return found


def numbers_said(claim_text, said_text):
    """Every number in the claim must have been said. Returns the ones that were not.

    The model rewrites what was said into an English claim, and in doing so it can take
    a number from the wrong sentence: "replace 50% of workflows" came back as "replace
    60%", because 60% was said two lines earlier. This is checked mechanically against
    the transcript, never by asking the model again.
    """
    return sorted(numbers_in(claim_text) - numbers_in(said_text, words=True))


_SENTENCE = re.compile(r"[^.?!\u0964]+[.?!\u0964]*")


def asked_as_question(evidence, line_text):
    """True when the words the claim was taken from were asked, not asserted.

    In the first real-model run the listener's questions ("70% deficiency ka source kya
    hai?", "do you have clinical trial data ...?") came back as claims, despite the prompt.
    Decided from the punctuation of the transcript, not by asking the model again.
    """
    if "?" in (evidence or ""):
        return True
    needle = _tokens(evidence)
    if not needle or not line_text:
        return False
    best, best_score = None, 0
    for sentence in _SENTENCE.findall(line_text):
        score = _longest_run(needle, _tokens(sentence))
        if score > best_score:
            best, best_score = sentence, score
    return bool(best) and best.strip().endswith("?")


def _stems(text):
    return {t[:6] for t in _tokens(text) if len(t) >= 5 and not t.isdigit()}


def restates(claim_text, earlier_texts):
    """The earlier claim this one repeats, if any: same numbers and a shared content
    word. Catches a listener echoing a figure back ("60% productivity increase sounds
    impressive") after the speaker's original "productivity increased by almost 60%"."""
    numbers = numbers_in(claim_text)
    if not numbers:
        return None
    stems = _stems(claim_text)
    for earlier in earlier_texts:
        if numbers_in(earlier) == numbers and stems & _stems(earlier):
            return earlier
    return None


class ClaimChecker:
    """Collects transcript lines, pulls out checkable claims, verifies them."""

    def __init__(self, check_every=20.0, max_per_session=30, max_per_cycle=2,
                 min_chars=40, model=None, max_items=60, max_shown_per_cycle=8,
                 search_enabled=True):
        self.check_every = float(check_every)
        self.max_per_session = int(max_per_session)   # web searches per session
        self.max_per_cycle = int(max_per_cycle)       # web searches per cycle
        self.min_chars = int(min_chars)
        self.model = model
        self.max_items = int(max_items)               # claims shown per session
        self.max_shown_per_cycle = int(max_shown_per_cycle)
        self.search_enabled = bool(search_enabled)
        self.pending = []
        self.history = []       # lines already processed, for context
        self.seen = {}          # normalized claim -> item
        self.items = []         # in the order they were checked
        self.dropped = []       # claims rejected by a mechanical guard, with the reason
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
        if len(self.items) >= self.max_items:
            return False
        text = " ".join(entry["text"] for entry in self.pending[-8:])
        if len(text) < self.min_chars:
            return False
        if not CHECKABLE.search(text):
            return False   # cheap gate: no numbers or rule words, no model call
        return (time.time() - self.last_check_at) >= self.check_every

    def has_pending_claims(self):
        """True when stopping now would leave something unchecked. Used on stop: the
        last ~20 s of a conversation used to be dropped without ever being checked."""
        if not self.pending or len(self.items) >= self.max_items:
            return False
        return bool(CHECKABLE.search(" ".join(e["text"] for e in self.pending)))

    # ----------------------------------------------------------------- claims
    def extract(self, transcript, context="", already=""):
        prompt = notes._fill(CLAIM_PROMPT, {
            "language": "Hindi or English (mixed)",
            "context": (context or "(start of the conversation)")[-1500:],
            "already": (already or "(none yet)")[-1200:],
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
            kind = claim_type(claim.get("type"))
            out.append({
                "claim": text,
                "type": kind,
                "kind": str(claim.get("kind") or kind)[:20],
                "priority": claim_priority(claim.get("priority"), text, kind),
                "question": str(claim.get("question") or "").strip()[:300],
                "entity": str(claim.get("entity") or "")[:120],
                "query": (str(claim.get("query") or "") or text)[:200],
                "domain": str(claim.get("domain") or "")[:60],
                "evidence": str(claim.get("evidence") or "")[:300],
            })
        return out[:self.max_shown_per_cycle]

    def unsearched(self, claim, why=None):
        """An item for a claim that is listed without a web search."""
        kind = claim.get("type") or "fact"
        return {"claim": claim["claim"], "kind": claim.get("kind") or kind,
                "key": claim.get("key"),
                "verdict": "not_searched",
                "why": why or WHY_NOT_SEARCHED.get(kind) or
                "Not searched. Unverified, which is not the same as wrong.",
                "quote": "", "source": None, "others": []}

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

        best = next((r for r in ranked if is_official(r["tier"])), None)
        others = distinct_sites(
            [r for r in ranked if not is_official(r["tier"])],
            exclude=host_of(best["url"]) if best else "")[:3]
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

        # A page about the same topic is not support for this claim. If the claim
        # has a number, "supported" needs a quote that contains that number: a page
        # that says Vitamin D3 helps calcium absorption does not support "improves
        # immunity within 2 weeks".
        wanted = numbers_in(claim.get("claim"))
        if verdict == "supported" and wanted and not (wanted & numbers_in(quote)):
            verdict = "unclear"
            why = ("The page is on the same topic but its quote does not state this "
                   "claim's number, so this is unverified. " + why)[:300]
        return {"verdict": verdict, "why": why, "quote": quote}

    # ------------------------------------------------------------------- cycle
    def run_cycle(self, force=False):
        """One round: list the claims in what is pending, search the important facts.

        Every claim that survives the guards is shown. Only type "fact" claims are
        searched, highest priority first, at most `max_per_cycle` per round; a fact
        that misses the search budget is still shown, marked as not searched. Earlier
        versions extracted up to 3 claims, searched 2 and silently threw the third away.
        """
        if not self.pending:
            return None
        if not force and not self.should_check():
            return None
        lines = list(self.pending)
        transcript = "\n".join(entry["text"] for entry in lines)
        self.pending = []
        self.last_check_at = time.time()
        self.cycles += 1
        context = "\n".join(entry["text"] for entry in self.history[-8:])
        already = "\n".join("- " + item["claim"] for item in self.items[-15:])
        self.history = (self.history + lines)[-60:]

        try:
            claims = self.extract(transcript, context=context, already=already)
        except Exception as exc:
            return {"type": "checks", "items": [],
                    "error": notes.describe_llm_error(exc), "searches": self.searches}

        fresh, dropped = [], []
        for claim in claims:
            key = normalize_claim(claim["claim"])
            if not key or key in self.seen:
                continue
            claim["key"] = locate(claim.get("evidence"), lines)
            said = next((e["text"] for e in lines if e["key"] == claim["key"]), None) \
                if claim["key"] is not None else None
            if asked_as_question(claim.get("evidence"), said):
                dropped.append({"claim": claim["claim"], "evidence": claim.get("evidence"),
                                "reason": "it was asked as a question, not claimed"})
                continue
            echo = restates(claim["claim"], [i["claim"] for i in self.items]
                            + [c["claim"] for c in fresh])
            if echo:
                dropped.append({"claim": claim["claim"], "evidence": claim.get("evidence"),
                                "reason": "it repeats an earlier claim: %s" % echo[:80]})
                continue
            missing = numbers_said(claim["claim"], said if said is not None else transcript)
            if missing:
                dropped.append({"claim": claim["claim"], "evidence": claim.get("evidence"),
                                "reason": "number(s) %s were not said %s" % (
                                    ", ".join(missing),
                                    "in that line" if said is not None else "at all")})
                continue
            self.seen[key] = None        # reserve, so a duplicate in this batch is skipped
            fresh.append(claim)
        self.dropped.extend(dropped)
        fresh.sort(key=lambda c: PRIORITIES.get(c.get("priority"), 2))

        items = []
        budget = self.max_per_cycle if self.search_enabled else 0
        for claim in fresh:
            if len(self.items) >= self.max_items:
                break
            if claim["type"] != "fact":
                item = self.unsearched(claim)
            elif not self.search_enabled:
                item = self.unsearched(claim, "Web search is off, so this fact was not "
                                              "checked. Unverified, not wrong.")
            elif budget <= 0 or self.searches >= self.max_per_session:
                item = self.unsearched(claim, "Not searched: the search limit for this "
                                              "round or session was reached. Unverified, "
                                              "not wrong.")
            else:
                item = self.check(claim)
                budget -= 1
            item.update({
                "type": claim["type"],
                "priority": claim["priority"],
                "question": claim.get("question") or "",
                "domain": claim.get("domain") or "",
            })
            item["category"] = category_of(item)
            item["label"] = CATEGORY_LABELS[item["category"]]
            self.seen[normalize_claim(claim["claim"])] = item
            self.items.append(item)
            items.append(item)
        result = {"type": "checks", "items": items, "searches": self.searches,
                  "checked": len(self.items)}
        if dropped:
            result["dropped"] = dropped
        return result

    def status(self):
        return {"searches": self.searches, "checked": len(self.items),
                "max_searches": self.max_per_session, "enabled": bool(tavily_key())}
