#!/usr/bin/env python3
"""Resolve terminology URLs still missing after show-note matching.

Exa ranks profile, publisher and encyclopedia results when configured.
Single-word products require supporting context. For people, Wikipedia's
summary API can supply a fallback or verify an encyclopedia hit. Reject
disambiguations and historical namesakes of speakers and modern figures.
An unresolved lookup leaves the previous link and notes intact.

Usage:

    python3 scripts/resolve_terminology_urls.py <episode_dir>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


WIKIPEDIA_SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/"
USER_AGENT = "podcastextract-resolve-terminology-urls/1.0 (https://github.com/twidtwid/podcastify)"
RESOLVABLE_CATEGORIES = {"person", "company", "organization", "book", "podcast"}
REQUEST_TIMEOUT_SECONDS = 4.0
INTER_REQUEST_DELAY_SECONDS = 0.1


def _normalize(text: str) -> str:
    """Lowercase, strip accents and non-alphanumeric chars for loose matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", ascii_text.lower())


_PAREN_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _looks_like_match(query: str, title: str) -> bool:
    """Decide whether the Wikipedia page title corresponds to the query.

    Wikipedia titles for ambiguous entities use a parenthetical disambig
    suffix — "Anthropic (company)", "Spotify (company)". Strip it before
    comparing and require strict normalized equality so partial-name
    queries ("Sam" → "Samuel L. Jackson") never accidentally match. The
    normalization step lowercases, drops accents, and discards
    non-alphanumerics so "Éric Ries" and "Eric Ries" compare equal.
    """
    title_base = _PAREN_SUFFIX_RE.sub("", title).strip()
    q = _normalize(query)
    t = _normalize(title_base)
    if not q or not t:
        return False
    return q == t


_HISTORICAL = re.compile(
    r"\bdied\s+(?:in\s+)?\d{4}\b|\b\d{4}\s*[–—-]\s*\d{4}\b|"
    r"\bwas an?\b[^.]*\bwho died\b|\bhas no current role\b", re.I,
)
_MODERN_ROLE = re.compile(
    r"\b(?:currently|today|works|leads|runs|heads|serves|researcher|engineer|scientist|"
    r"ceo|cto|cfo|vp|founder|director|manager|executive|lead|head|president|host|guest|professor)\b", re.I,
)
_UNHELPFUL = re.compile(
    r"\b(?:doesn['’]t|does not|did not)\s+(?:specify|mention|provide|state|say|include)|"
    r"\b(?:no current role|died in|not specified|insufficient information)\b", re.I,
)


def _reject_identity(url: str, data: dict, *, living: bool) -> bool:
    description = " ".join(data.get(k) or "" for k in ("title", "summary", "extract", "description"))
    target = urllib.parse.unquote(url).replace("_", " ")
    if re.search(r"\(disambiguation\)|\bmay refer to\b", target + " " + description, re.I):
        return True
    return living and bool(_HISTORICAL.search(description))


def lookup_wikipedia(term: str, *, living: bool = False) -> str:
    """Return the canonical Wikipedia page URL for `term`, or "" if no match."""
    quoted = urllib.parse.quote(term.replace(" ", "_"), safe="")
    req = urllib.request.Request(
        WIKIPEDIA_SUMMARY + quoted,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
        return ""
    if data.get("type") != "standard":
        return ""
    title = data.get("title", "")
    if not _looks_like_match(term, title):
        return ""
    content_urls = data.get("content_urls") or {}
    desktop = content_urls.get("desktop") or {}
    url = desktop.get("page", "") or ""
    return "" if _reject_identity(url, data, living=living) else url


EXA_SEARCH = "https://api.exa.ai/search"
EXA_TIMEOUT_SECONDS = 20.0
EXA_WORKERS = 8
EXA_ATTEMPTS = 3
EXA_RESOLVABLE = RESOLVABLE_CATEGORIES | {"product"}
NAME_TOKEN_RATIO = 0.84
PROFILE_HOSTS = {"x.com", "twitter.com"}
RESOLVER_SOURCES = {"exa", "wikipedia"}


def _tokens(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text or "")
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return [t for t in re.split(r"[^a-z0-9]+", ascii_text.lower()) if t]


def _name_match(term: str, text: str) -> bool:
    """Every token of `term` appears in `text`, allowing a near-miss spelling
    ("Alexander" vs "Alexandr") for tokens of 5+ letters. Short tokens must
    match exactly so "Meta" never matches "metal"."""
    from difflib import SequenceMatcher
    have = _tokens(text)
    if not have:
        return False
    for want in _tokens(term):
        if want in have:
            continue
        if len(want) >= 5 and any(
            SequenceMatcher(None, want, h).ratio() >= NAME_TOKEN_RATIO for h in have if len(h) >= 4
        ):
            continue
        return False
    return True


def _host(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _path_parts(url: str) -> list[str]:
    return [p for p in urllib.parse.urlparse(url).path.split("/") if p]


_CONTEXT_NOISE = frozenset("""
    the and for with from that this its have has was are how what why about which their
    our into new first one part more used use using also product tool platform model
    models podcast episode show official company version release www com org https
""".split())


def _product_context_matches(term: str, context: str, result: dict) -> bool:
    # A matching name alone says little for a single-word model or product.
    # Exclude the name itself, generic labels and URL boilerplate from evidence.
    words = set(_tokens(context)) - set(_tokens(term)) - _CONTEXT_NOISE
    text = " ".join(result.get(k) or "" for k in ("title", "url", "summary", "extract"))
    text = urllib.parse.unquote(text).replace("_", " ")
    for topic in ("programming language", "chemical element", "atomic number"):
        if topic in text.casefold() and topic not in context.casefold():
            return False
    return any(len(word) >= 3 or word in {"ai", "ml"} for word in words.intersection(_tokens(text)))


def score_result(term: str, category: str, result: dict, context: str = "", *, living: bool = False) -> int:
    """Rank one Exa hit as an entity link for `term`. 0 means reject.

    Encyclopedia and profile pages beat official pages; official pages beat
    pages that only mention the entity. News articles that merely name the
    entity are rejected: they are coverage, not the entity."""
    url = (result.get("url") or "").strip()
    title = result.get("title") or ""
    if not url.startswith(("http://", "https://")):
        return 0
    if _reject_identity(url, result, living=living):
        return 0
    if category == "product" and len(_tokens(term)) == 1 and not _product_context_matches(term, context, result):
        return 0
    host = _host(url)
    parts = _path_parts(url)
    if host == "wikipedia.org" or host.endswith(".wikipedia.org"):
        page = urllib.parse.unquote(parts[-1]).replace("_", " ") if parts else ""
        if not _name_match(term, _PAREN_SUFFIX_RE.sub("", page)):
            return 0
        return 55 if living else 100  # a matching profile outranks a bare namesake
    if category == "person":
        if host in PROFILE_HOSTS and len(parts) == 1 and _name_match(term, title):
            return 90
        if host.endswith("linkedin.com") and parts[:1] == ["in"] and _name_match(term, title):
            return 80
    term_compact = _normalize(term)
    host_root = host.split(".")[-2] if host.count(".") >= 1 else host
    if term_compact and term_compact == _normalize(host_root) and len(parts) <= 1:
        return 85  # the entity's own home page (meta.com for Meta)
    last = _tokens(urllib.parse.unquote(parts[-1])) if parts else []
    if last and _name_match(term, " ".join(last)) and len(last) <= len(_tokens(term)) + 2 and _name_match(term, title):
        # A page about the entity: the last path segment is the entity's
        # name, not a headline that merely contains it (a leadership bio
        # /alexandr-wang/ passes; /power-on-podcast-meta-s-andrew-... fails).
        return 60
    return 0


def _exa_post(api_key: str, body: dict) -> list[dict]:
    req = urllib.request.Request(
        EXA_SEARCH,
        data=json.dumps(body).encode("utf-8"),
        headers={"x-api-key": api_key, "content-type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    for attempt in range(EXA_ATTEMPTS):
        try:
            with urllib.request.urlopen(req, timeout=EXA_TIMEOUT_SECONDS) as resp:
                return json.loads(resp.read().decode("utf-8")).get("results") or []
        except urllib.error.HTTPError as exc:
            reason = f"HTTP {exc.code}"
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            reason = type(exc).__name__
        time.sleep(1.5 * (attempt + 1))
    print(f"  exa lookup failed ({reason}): {body.get('query', '')[:60]!r}", file=sys.stderr)
    return []


def lookup_exa(term: str, category: str, context: str, api_key: str, *,
               notes: str = "", living: bool = False) -> dict:
    """Return {"url", "x_url", "summary"} for one entity; empty strings on miss."""
    kind = {"person": "person", "product": "product", "book": "book", "podcast": "podcast"}.get(category, "company or organization")
    body = {
        "query": f"Wikipedia article or official page for {term}, the {kind} (context: {context})",
        "type": "auto",
        "numResults": 10,
    }
    if category == "person":
        body["contents"] = {"summary": {"query": f"In one sentence: who is {term}, and what is their current role?"}}
    results = _exa_post(api_key, body)
    best, best_score, summary = "", 0, ""
    for r in results:
        sc = score_result(term, category, r, context + " " + notes, living=living)
        if sc > best_score:
            best, best_score = r.get("url", ""), sc
            summary = (r.get("summary") or "").strip()
    out = {"url": best, "x_url": best if _host(best) in PROFILE_HOSTS else "", "summary": summary if category == "person" and best_score >= 60 else ""}
    return out


WIKIDATA_ENTITY = "https://www.wikidata.org/wiki/Special:EntityData/{}.json"
X_USERNAME_PROPERTY = "P2002"


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {}


def x_profile_from_wikipedia(wiki_url: str) -> str:
    """Return https://x.com/<handle> from Wikidata's X username (P2002) for
    the entity behind a Wikipedia page, or "".

    Web search can't be trusted for handles (one name returns several
    unrelated accounts), so only the encyclopedia's own record counts."""
    if "wikipedia.org/wiki/" not in wiki_url:
        return ""
    title = wiki_url.rsplit("/wiki/", 1)[-1]
    qid = _get_json(WIKIPEDIA_SUMMARY + title).get("wikibase_item", "")
    if not re.fullmatch(r"Q\d+", qid or ""):
        return ""
    entity = (_get_json(WIKIDATA_ENTITY.format(qid)).get("entities") or {}).get(qid) or {}
    for claim in (entity.get("claims") or {}).get(X_USERNAME_PROPERTY, []):
        if claim.get("rank") == "deprecated":
            continue
        handle = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value", "")
        if re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle or ""):
            return f"https://x.com/{handle}"
    return ""


FIRECRAWL_SCRAPE = "https://api.firecrawl.dev/v2/scrape"
EMPLOYER_CATEGORIES = {"company", "organization"}


def alexandria_person(term: str, employer: str, api_key: str) -> dict:
    """Look a person up by name + employer in Firecrawl Alexandria (Data
    Legion). Returns {"x_url", "linkedin_url"} only for a match whose current
    employer is `employer`; the employer match is what makes the identity
    safe to link. Misses cost nothing."""
    body = {"alexandria": {
        "provider": "datalegion",
        "capability": "people/enrich-base-no-contact",
        "options": {"full_name": term, "company": employer, "min_confidence": "moderate",
                    "include_fields": "full_name,company_name,linkedin_url,socials"},
    }}
    req = urllib.request.Request(
        FIRECRAWL_SCRAPE,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "content-type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=EXA_TIMEOUT_SECONDS) as resp:
            runs = (json.loads(resp.read().decode("utf-8")).get("data") or {}).get("alexandria") or []
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {}
    for run in runs:
        for match in ((run.get("data") or {}).get("matches") or []):
            person = match.get("person") or {}
            if not (_name_match(term, person.get("full_name", "")) and _name_match(employer, person.get("company_name", ""))):
                continue
            out = {"x_url": "", "linkedin_url": person.get("linkedin_url") or ""}
            for social in person.get("socials") or []:
                handle = social.get("username") or ""
                if social.get("network") == "x" and social.get("current", True) and re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
                    # A company account is not the person's (Data Legion can
                    # attach the employer's handle).
                    if _normalize(handle) != _normalize(employer):
                        out["x_url"] = f"https://x.com/{handle}"
                        break
            return out
    return {}


def employers_for(entry: dict, terminology: list[dict]) -> list[str]:
    """Companies from this episode's own terminology that the person's bio
    names, e.g. "CTO of Meta Platforms" -> ["Meta"]. Bounded to two."""
    notes = entry.get("notes") or ""
    names = [t.get("term", "") for t in terminology if (t.get("category") or "") in EMPLOYER_CATEGORIES]
    return [n for n in names if n and re.search(rf"\b{re.escape(n)}\b", notes)][:2]


def _first_sentence(text: str) -> str:
    text = re.sub(r"^summary:\s*", "", text.strip(), flags=re.I)
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    return (m.group(1) if m else text)[:280]


def _needs_resolution(entry: dict, refresh: bool) -> bool:
    if not (entry.get("url") or "").strip():
        return True
    if not refresh:
        return False
    # Re-resolve links this script wrote before (marked, or the bare
    # Wikipedia exact-title guesses older runs left unmarked). Show-notes
    # URLs from the publisher are never touched.
    return entry.get("url_source") in RESOLVER_SOURCES or "wikipedia.org/wiki/" in entry.get("url", "")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("episode_dir", type=Path)
    p.add_argument("--dry-run", action="store_true",
                   help="report what would change without writing the sidecar")
    p.add_argument("--refresh", action="store_true",
                   help="re-resolve links an earlier run of this script wrote")
    args = p.parse_args(argv)

    sidecar_path = args.episode_dir / "final" / "metadata.sidecar.json"
    if not sidecar_path.is_file():
        print(f"ERROR: sidecar not found: {sidecar_path}", file=sys.stderr)
        return 2

    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    terminology = sidecar.get("verification", {}).get("terminology", []) or []
    ep = sidecar.get("episode") or {}
    speakers = {_normalize(name) for name in (ep.get("hosts") or []) + (ep.get("guests") or [])}

    def living_person(entry: dict) -> bool:
        name = entry.get("term") or entry.get("name") or ""
        notes = entry.get("notes") or ""
        return entry.get("category") == "person" and (
            _normalize(name) in speakers or bool(_MODERN_ROLE.search(notes) and not _HISTORICAL.search(notes))
        )

    def fallback(entry: dict, term: str) -> str:
        if living_person(entry):
            if entry.get("url") and "wikipedia.org/wiki/" not in entry["url"]:
                return ""  # a refresh miss must not replace a known profile
            return lookup_wikipedia(term, living=True)
        return lookup_wikipedia(term)

    api_key = (os.environ.get("EXA_API_KEY") or "").strip()
    categories = EXA_RESOLVABLE if api_key else RESOLVABLE_CATEGORIES

    candidates = [
        t for t in terminology
        if (t.get("category") or "") in categories and _needs_resolution(t, args.refresh)
    ]
    backend = "exa" if api_key else "wikipedia"
    if not candidates:
        print("resolve_terminology_urls: no entries need a link lookup")

    resolved = 0
    if not candidates:
        pass
    elif api_key:
        context = f'{ep.get("title", "")}, {ep.get("podcast_title", "")}'
        from concurrent.futures import ThreadPoolExecutor
        def work(entry: dict) -> tuple[dict, dict]:
            term = (entry.get("term") or entry.get("name") or "").strip()
            if not term:
                return entry, {}
            living = living_person(entry)
            hit = lookup_exa(term, entry.get("category", ""), context, api_key,
                             notes=entry.get("notes") or "", living=living)
            if entry.get("category") == "person":
                if not (hit.get("url") or hit.get("x_url")):
                    hit["url"] = fallback(entry, term)
                    hit["source"] = "wikipedia"
                elif living and "wikipedia.org/wiki/" in hit.get("url", ""):
                    # Exa may omit a biography. Verify the encyclopedia extract
                    # before trusting a name-only result for a living speaker.
                    if fallback(entry, term) != hit["url"]:
                        return entry, {}
                hit["x_url"] = x_profile_from_wikipedia(hit.get("url", "")) or hit.get("x_url", "")
            return entry, hit
        with ThreadPoolExecutor(max_workers=EXA_WORKERS) as pool:
            for entry, hit in pool.map(work, candidates):
                if not hit.get("url") and not hit.get("x_url"):
                    continue  # a miss keeps whatever link the entry had
                url = hit.get("url") or hit.get("x_url")
                entry["url"] = url
                entry["url_source"] = hit.get("source", "exa")
                if hit.get("x_url") and hit["x_url"] != url:
                    entry["x_url"] = hit["x_url"]
                if hit.get("summary") and not (_UNHELPFUL.search(hit["summary"]) or _HISTORICAL.search(hit["summary"])):
                    entry["notes"] = _first_sentence(hit["summary"])
                    entry["notes_source"] = "exa"
                # Correct a transcript misspelling from the encyclopedia title
                # (Alexander Wang -> Alexandr Wang), but never rename a speaker:
                # the host/guest cards look terms up by their exact name.
                if "wikipedia.org/wiki/" in url and _normalize(entry.get("term") or "") not in speakers:
                    page = urllib.parse.unquote(url.rsplit("/", 1)[-1]).replace("_", " ")
                    page = _PAREN_SUFFIX_RE.sub("", page).strip()
                    if entry.get("category") == "person" and page and page != entry.get("term"):
                        entry.setdefault("aliases", []).append(entry["term"])
                        entry["term"] = page
                resolved += 1
                print(f"  {entry['term']!r} -> {url}" + (f" + {hit['x_url']}" if hit.get("x_url") and hit["x_url"] != url else ""))
    else:
        print("resolve_terminology_urls: EXA_API_KEY not set; Wikipedia exact-title fallback for people only", file=sys.stderr)
        # Exact-title is only trusted for people: for companies and products
        # it maps "Apple" to the fruit and "Portal" to a disambiguation.
        for idx, entry in enumerate(c for c in candidates if c.get("category") == "person"):
            term = (entry.get("term") or entry.get("name") or "").strip()
            if not term:
                continue
            if idx > 0:
                time.sleep(INTER_REQUEST_DELAY_SECONDS)
            url = fallback(entry, term)
            if not url:
                continue
            entry["url"] = url
            entry["url_source"] = "wikipedia"
            resolved += 1
            print(f"  [{resolved}/{len(candidates)}] {term!r} -> {url}")

    print(f"resolve_terminology_urls: matched {resolved} of {len(candidates)} candidates")

    firecrawl_key = (os.environ.get("FIRECRAWL_API_KEY") or "").strip()
    if firecrawl_key:
        people = [t for t in terminology if t.get("category") == "person" and not t.get("x_url")]
        def enrich(entry: dict) -> tuple[dict, dict]:
            for employer in employers_for(entry, terminology):
                hit = alexandria_person(entry.get("term", ""), employer, firecrawl_key)
                if hit:
                    return entry, hit
            return entry, {}
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=EXA_WORKERS) as pool:
            for entry, hit in pool.map(enrich, people):
                if hit.get("x_url"):
                    entry["x_url"] = hit["x_url"]
                    print(f"  {entry['term']!r} + {hit['x_url']} (alexandria)")
                if hit.get("linkedin_url") and not (entry.get("url") or "").strip():
                    entry["url"] = hit["linkedin_url"]
                    entry["url_source"] = "exa"

    if not args.dry_run:
        _record_backend(sidecar, sidecar_path, backend)
    return 0


def _record_backend(sidecar: dict, sidecar_path: Path, backend: str) -> None:
    """Write the sidecar, noting which resolver ran. The build's link gate
    fails a briefing whose links came from the Wikipedia exact-title
    fallback alone: that path misses most people and links "Apple" to the
    fruit."""
    sidecar.setdefault("verification", {})["link_resolution"] = {"backend": backend}
    tmp = sidecar_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(sidecar_path)


if __name__ == "__main__":
    sys.exit(main())
