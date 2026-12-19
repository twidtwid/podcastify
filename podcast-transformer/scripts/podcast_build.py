#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline_config import resolve_render_as_html

SKILL_ROOT = Path(__file__).resolve().parents[1]
BRIEFING = "podcast-at-a-glance.html"
TRANSCRIPT = "annotated-transcript.html"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    tmp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    )
    try:
        with tmp:
            json.dump(value, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        os.chmod(tmp.name, mode)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def seconds_to_timestamp(seconds: int | float | None) -> str:
    seconds = int(seconds or 0)
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", text))


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def resolve_sidecar_path(episode_dir: Path) -> Path:
    sidecar = episode_dir / "final" / "metadata.sidecar.json"
    if not sidecar.exists():
        raise FileNotFoundError(f"Missing sidecar: {sidecar}")
    return sidecar


def resolve_transcript_path(episode_dir: Path, sidecar: dict[str, Any]) -> Path:
    raw = sidecar.get("transcription", {}).get("raw_transcript_path") or ""
    candidates: list[Path] = []
    if raw:
        raw_path = Path(raw)
        if raw_path.is_absolute():
            candidates.append(raw_path)
        candidates.append((episode_dir / "final" / raw_path).resolve())
        candidates.append((episode_dir / raw_path).resolve())
    candidates.extend([
        episode_dir / "source" / "user-provided-transcript.txt",
        episode_dir / "final" / "transcript.verified.md",
    ])
    derived_output = (episode_dir / "final" / "transcript.verified.md").resolve()
    for candidate in candidates:
        if candidate.exists():
            if candidate.resolve() == derived_output:
                print(
                    f"WARN: transcript input fell back to the build's own prior output "
                    f"{candidate} — raw transcript not found; the rebuilt package will be "
                    f"a lossy second generation (structured turns lost). Restore the raw "
                    f"transcript or re-run from source.",
                    file=sys.stderr,
                )
            return candidate
    raise FileNotFoundError("Could not find transcript input from sidecar or standard episode paths")


# 1-5 tokens, each ALL-CAPS, TitleCase or a number: "HOST", "Tim Ferriss",
# "SPEAKER_01", "Speaker 2", "Dr. Rhonda Patrick".
SPEAKER_LABEL_RE = re.compile(
    r"^(?:[A-Z][A-Za-z0-9_.'’-]*)(?:[ \t]+(?:[A-Z][A-Za-z0-9_.'’-]*|\d{1,3})){0,4}$"
)


def parse_speaker_turns(text: str) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    speaker = ""
    chunks: list[str] = []
    speaker_re = re.compile(r"^(?:\*\*)?([^:\n]{2,60})(?:\*\*)?:\s*(.*)$")
    # A label must look like a name and either recur or be more than one bare
    # TitleCase word. Otherwise "Note: we fixed it" inside a turn would start
    # a speaker called "Note".
    label_counts: dict[str, int] = {}
    for raw_line in text.splitlines():
        candidate = speaker_re.match(raw_line.strip())
        if candidate:
            label = candidate.group(1).strip("* ")
            label_counts[label] = label_counts.get(label, 0) + 1

    def is_speaker_label(label: str) -> bool:
        if not SPEAKER_LABEL_RE.match(label):
            return False
        return label_counts.get(label, 0) >= 2 or " " in label or label.isupper()

    timestamp_re = re.compile(r"^\[?\d{2}:\d{2}:\d{2}\]?\s*$")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or timestamp_re.match(line) or line.startswith("#"):
            continue
        match = speaker_re.match(line)
        if match and not is_speaker_label(match.group(1).strip("* ")):
            match = None
        if match:
            if speaker and chunks:
                turns.append({"speaker": speaker, "text": normalize_space(" ".join(chunks))})
            speaker = match.group(1).strip("* ")
            chunks = [match.group(2).strip()]
        elif speaker:
            chunks.append(line)
    if speaker and chunks:
        turns.append({"speaker": speaker, "text": normalize_space(" ".join(chunks))})
    for i, turn in enumerate(turns):
        turn["id"] = f"t{i}"
        turn["word_count"] = word_count(turn["text"])
    return turns


def resolve_structured_turns_path(episode_dir: Path, transcript_path: Path) -> Path | None:
    candidates = [
        transcript_path.with_suffix(".turns.json"),
        transcript_path.parent / "transcript.turns.json",
        episode_dir / "source" / "transcript.turns.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def read_structured_turns(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"WARN: ignoring invalid structured turns {path}: {exc}", file=sys.stderr)
        return []
    if isinstance(raw, dict):
        raw = raw.get("turns") or []
    if not isinstance(raw, list):
        return []
    turns: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        speaker = normalize_space(str(item.get("speaker") or ""))
        text = normalize_space(str(item.get("text") or ""))
        if not speaker or not text:
            continue
        turn = dict(item)
        turn["speaker"] = speaker
        turn["text"] = text
        turns.append(turn)
    for i, turn in enumerate(turns):
        turn["id"] = f"t{i}"
        turn["word_count"] = int(turn.get("word_count") or word_count(turn["text"]))
    return turns


def annotate_speaker_visibility(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark speaker labels for display only when the speaker changes."""
    previous = None
    for turn in turns:
        speaker = turn.get("speaker") or ""
        turn["show_speaker"] = speaker != previous
        previous = speaker
    return turns


def find_turn(turns: list[dict[str, Any]], query: str, start: int = 0, allow_wrap: bool = True) -> int | None:
    if not query:
        return None
    needle = query.lower()
    haystacks = [f"{turn['speaker']} {turn['text']}".lower() for turn in turns]
    for i in range(max(0, start), len(haystacks)):
        if needle in haystacks[i]:
            return i
    if allow_wrap:
        for i, haystack in enumerate(haystacks):
            if needle in haystack:
                return i
    words = [word for word in re.findall(r"[a-zA-Z0-9']+", needle) if len(word) > 3]
    if not words:
        return None
    best: tuple[int, int] | None = None
    fuzzy_range = range(0, len(haystacks)) if allow_wrap else range(max(0, start), len(haystacks))
    for i in fuzzy_range:
        haystack = haystacks[i]
        score = sum(1 for word in words if word in haystack)
        if score and (best is None or score > best[0]):
            best = (score, i)
    return best[1] if best and best[0] >= max(2, min(4, len(words))) else None


def estimate_turn_for_time(turns: list[dict[str, Any]], start: int, duration: int) -> int:
    if not turns:
        return 0
    if duration <= 0:
        return 0
    total_words = sum(turn["word_count"] for turn in turns) or 1
    target_words = total_words * min(max(start / duration, 0), 1)
    running = 0
    for i, turn in enumerate(turns):
        running += turn["word_count"]
        if running >= target_words:
            return i
    return len(turns) - 1


def build_chapters(
    sidecar: dict[str, Any],
    notes: dict[str, Any],
    turns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    raw_chapters = sidecar.get("episode", {}).get("chapters", [])
    queries = notes.get("chapter_queries") or []
    duration = int(sidecar.get("episode", {}).get("duration_seconds") or 0)
    chapters: list[dict[str, Any]] = []
    cursor = 0
    for i, chapter in enumerate(raw_chapters):
        start = int(chapter.get("start") or 0)
        query = queries[i] if i < len(queries) else ""
        turn_index = find_turn(turns, query, cursor, allow_wrap=False)
        if turn_index is None:
            turn_index = estimate_turn_for_time(turns, start, duration)
        # Enforce strict monotonic anchoring: each chapter must land on a turn
        # AFTER the previous chapter's turn, so no two chapters share an anchor.
        turn_index = min(max(turn_index, cursor), len(turns) - 1)
        cursor = turn_index + 1
        chapters.append({
            "id": f"c{i}",
            "anchor_id": f"chapter-{i}",
            "turn_id": turns[turn_index]["id"] if turns else "t0",
            "turn_index": turn_index,
            "start": start,
            "timestamp": chapter.get("timestamp") or seconds_to_timestamp(start),
            "title": chapter.get("title") or f"Chapter {i + 1}",
            "summary": chapter.get("summary") or "",
            "tags": chapter.get("tags") or [],
            "query": query,
        })
    return chapters


def build_keywords(
    notes: dict[str, Any],
    chapters: list[dict[str, Any]],
    turns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    keywords: list[dict[str, Any]] = []
    seen: set[str] = set()
    for label, query in (notes.get("keyword_queries") or {}).items():
        turn_index = find_turn(turns, query)
        if turn_index is not None:
            keywords.append({"label": label, "target_id": turns[turn_index]["id"], "query": query})
            seen.add(label.lower())
    for chapter in chapters:
        for tag in chapter.get("tags", []):
            if tag.lower() not in seen:
                keywords.append({"label": tag, "target_id": chapter["anchor_id"], "query": tag})
                seen.add(tag.lower())
    return keywords


def source_links(sidecar: dict[str, Any], notes: dict[str, Any]) -> list[dict[str, str]]:
    links = notes.get("links") or []
    if links:
        return links
    sources = sidecar.get("verification", {}).get("sources", [])
    return [
        {
            "label": source.get("title") or source.get("url") or "Source",
            "url": source.get("url") or "",
            "kind": "source",
            "note": ", ".join(source.get("used_for") or []),
        }
        for source in sources if source.get("url")
    ]


def build_package(episode_dir: Path) -> dict[str, Any]:
    sidecar_path = resolve_sidecar_path(episode_dir)
    sidecar = read_json(sidecar_path)
    notes_path = episode_dir / "source" / "episode.notes.json"
    notes = read_json(notes_path) if notes_path.exists() else {}
    transcript_path = resolve_transcript_path(episode_dir, sidecar)
    structured_turns_path = resolve_structured_turns_path(episode_dir, transcript_path)
    turns = read_structured_turns(structured_turns_path) if structured_turns_path else []
    if not turns:
        turns = parse_speaker_turns(transcript_path.read_text(encoding="utf-8", errors="replace"))
    turns = annotate_speaker_visibility(turns)
    chapters = build_chapters(sidecar, notes, turns)
    keywords = build_keywords(notes, chapters, turns)
    terms = sidecar.get("verification", {}).get("terminology", [])
    speakers: dict[str, int] = {}
    for turn in turns:
        speakers[turn["speaker"]] = speakers.get(turn["speaker"], 0) + turn["word_count"]
    episode = sidecar.get("episode", {})
    package = {
        "schema_version": "podcast-transformer/package-v1",
        "generated_at": utc_now(),
        # Slug only, never the absolute path — this value is embedded verbatim in
        # the package JSON and both HTML pages, so an absolute home path here
        # leaks the home directory + install layout the moment a page is published.
        "episode_dir": episode_dir.name,
        "episode": {
            "title": episode.get("title") or "",
            "short_title": notes.get("short_title") or episode.get("title") or "",
            "podcast_title": episode.get("podcast_title") or "",
            "episode_number": episode.get("episode_number") or "",
            "episode_url": episode.get("episode_url") or "",
            "description": notes.get("description") or episode.get("description") or "",
            "published_at": episode.get("published_at") or "",
            "duration_seconds": episode.get("duration_seconds") or 0,
            "hosts": episode.get("hosts") or [],
            "guests": episode.get("guests") or [],
            "language": episode.get("language") or "en",
        },
        "bottom_line": notes.get("bottom_line") or episode.get("description") or "",
        "built_for": notes.get("built_for") or "",
        "takeaways": notes.get("takeaways") or [],
        "claims": notes.get("claims") or [],
        "links": source_links(sidecar, notes),
        "terms": terms,
        "link_resolution": sidecar.get("verification", {}).get("link_resolution"),
        "chapters": chapters,
        "keywords": keywords,
        "turns": turns,
        "stats": {
            "word_count": sum(turn["word_count"] for turn in turns),
            "turn_count": len(turns),
            "chapter_count": len(chapters),
            "term_count": len(terms),
            "speaker_word_counts": speakers,
        },
        "provenance": {
            "sidecar_path": str(sidecar_path.relative_to(episode_dir)),
            "transcript_path": str(transcript_path.relative_to(episode_dir)) if transcript_path.is_relative_to(episode_dir) else str(transcript_path),
            "notes_path": str(notes_path.relative_to(episode_dir)) if notes_path.exists() else "",
        },
        "outputs": {
            "verified_transcript_md": "transcript.verified.md",
            "metadata_sidecar": "metadata.sidecar.json",
            "annotated_transcript_html": "annotated-transcript.html",
            "summary_html": "podcast-at-a-glance.html",
            "package_json": "episode.package.json",
        },
    }
    return package


def write_verified_transcript(package: dict[str, Any], final_dir: Path) -> None:
    chapter_by_turn: dict[str, list[dict[str, Any]]] = {}
    for chapter in package["chapters"]:
        chapter_by_turn.setdefault(chapter["turn_id"], []).append(chapter)
    lines = [
        f"# {package['episode']['short_title'] or package['episode']['title']}",
        "",
        f"Podcast - {package['episode']['podcast_title']} #{package['episode']['episode_number']}",
        "Generated by podcast-transformer.",
        "",
    ]
    for turn in package["turns"]:
        for chapter in chapter_by_turn.get(turn["id"], []):
            lines.extend([
                f"## [{chapter['timestamp']}] {chapter['title']}",
                "",
                chapter["summary"],
                "",
            ])
        wrapped = textwrap.wrap(turn["text"], width=104, break_long_words=False, break_on_hyphens=False)
        if wrapped:
            lines.append(f"{turn['speaker']}: {wrapped[0]}")
            lines.extend(wrapped[1:])
        else:
            lines.append(f"{turn['speaker']}:")
        lines.append("")
    (final_dir / "transcript.verified.md").write_text("\n".join(lines), encoding="utf-8")


UNCLEAR_RE = re.compile(
    r"\[[^\]]*\b(?:inaudible|unintelligible|unclear)\b[^\]]*\]|\b(?:inaudible|unintelligible)\b|\[\s*\?\s*\]|\?\?\?",
    re.IGNORECASE,
)


def sync_uncertain_spans(episode_dir: Path, package: dict[str, Any]) -> None:
    sidecar_path = episode_dir / "final" / "metadata.sidecar.json"
    if not sidecar_path.exists():
        return
    sidecar = read_json(sidecar_path)
    verification = sidecar.setdefault("verification", {})
    existing = verification.get("uncertain_spans")
    if not isinstance(existing, list):
        existing = []
    existing_keys = {
        (
            normalize_space(str(span.get("speaker") or "")),
            normalize_space(str(span.get("text") or "")),
        )
        for span in existing
        if isinstance(span, dict)
    }
    spans: list[dict[str, str]] = []
    for turn in package.get("turns", []):
        text = str(turn.get("text") or "")
        for match in UNCLEAR_RE.finditer(text):
            speaker = str(turn.get("speaker") or "")
            span_text = match.group(0)
            key = (normalize_space(speaker), normalize_space(span_text))
            if key in existing_keys:
                continue
            existing_keys.add(key)
            spans.append({
                "timestamp": "",
                "speaker": speaker,
                "text": span_text,
                "reason": "Transcript contains unclear or inaudible marker.",
                "resolution_needed": "Review the publisher transcript or source audio if the span is material.",
            })
    if spans:
        verification["uncertain_spans"] = existing + spans
        write_json(sidecar_path, sidecar)


ILLO_MAX_BYTES = 1_500_000
ILLO_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def load_illo(episode_dir: Path) -> dict[str, str] | None:
    """The hero illustration registered by add_illo.py, as a data URI.

    Both HTML islands receive the same illustration. The saved package stays lean.
    """
    meta_path = episode_dir / "source" / "illo.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError("expected an illustration object")
        image_path = episode_dir / "source" / Path(str(meta.get("file") or "")).name
        mime = ILLO_MIME.get(image_path.suffix.lower())
        if not mime or not image_path.is_file() or image_path.stat().st_size > ILLO_MAX_BYTES:
            print(f"WARN: illo skipped (missing, too large or not an image): {image_path.name}",
                  file=sys.stderr)
            return None
        encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    except (OSError, ValueError) as exc:
        print(f"WARN: illo skipped ({exc})", file=sys.stderr)
        return None
    return {
        "src": f"data:{mime};base64,{encoded}",
        "caption": str(meta.get("caption") or ""),
        "credit": str(meta.get("credit") or ""),
    }


def _render_card(rah: Path, briefing: Path) -> None:
    stale_card = briefing.with_name(f"{briefing.stem}.og.png")
    node = shutil.which("node")
    if not node:
        stale_card.unlink(missing_ok=True)
        print("WARN: OG card skipped (Node.js is unavailable)", file=sys.stderr)
        return
    # The sibling CLI owns Chrome discovery (including OG_CARD_CHROME).
    try:
        result = subprocess.run(
            [node, str(rah / "bin/og-card.mjs"), str(briefing), "--inject"],
            capture_output=True, text=True, timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        stale_card.unlink(missing_ok=True)
        print(f"WARN: OG card skipped ({exc})", file=sys.stderr)
        return
    if result.returncode:
        stale_card.unlink(missing_ok=True)
        reason = result.stderr.strip().splitlines()
        print(f"WARN: OG card skipped ({reason[0] if reason else result.returncode})", file=sys.stderr)


def render_artifacts(
    episode_dir: Path, package: dict[str, Any], only: str = "all", *, skip_card: bool = False
) -> None:
    """Accept legacy --only values, but always render a matching pair."""
    if only != "all":
        print(
            f"NOTE: --only {only} is deprecated; rendering both briefing and transcript to keep the pair in sync.",
            file=sys.stderr,
        )
    final_dir = episode_dir / "final"
    package_path = final_dir / "episode.package.json"
    package = {k: v for k, v in package.items() if k != "illo"}
    if isinstance(package.get("episode_dir"), str) and package["episode_dir"]:
        package["episode_dir"] = Path(package["episode_dir"]).name
    write_json(package_path, package)
    write_verified_transcript(package, final_dir)
    rah = resolve_render_as_html()
    illo = load_illo(episode_dir)
    with tempfile.TemporaryDirectory(prefix="podcast-render-") as scratch:
        if illo:
            package_path = Path(scratch) / "episode.package.json"
            write_json(package_path, {**package, "illo": illo})
        subprocess.run(
            [sys.executable, str(rah / "bin/render-podcast"), str(package_path),
             "-o", str(final_dir), "--replace"],
            env={**os.environ, "RENDER_AS_HTML_REPO": str(rah)},
            check=True, timeout=300, stdout=subprocess.DEVNULL,
        )
    if not skip_card:
        _render_card(rah, final_dir / BRIEFING)


# Patterns that indicate AI-slop regression in the rendered HTML.
# Each is a string that should never appear in a clean briefing or transcript.
# See references/design-principles.md for the rationale behind each removal.
BANNED_RENDER_PATTERNS = (
    # Old transcript patterns that were deliberately removed.
    "Copy turn",
    "audio navigation",
    "overflow: auto",
    "max-height: 360px",
    # Briefing slop patterns we explicitly removed.
    "TOPIC LENSES",
    "Topic Lenses",
    "Conversation arc",
    "CONVERSATION ARC",
    "Who's talking",
    "WHO'S TALKING",
    "AT A GLANCE",
    "Speaker share",
    "Built for",  # the BUILT FOR card was removed; field stays in notes.json but should not render
)

EXTERNAL_RESOURCE_RES = (
    re.compile(r"""<(?:script|link|img|image|source|iframe|video|audio|embed|object|use)\b[^>]*?\s"""
               r"""(?:src|href|data|poster|srcset)\s*=\s*['"]?\s*(?:https?:)?//""", re.I),
    re.compile(r"""(?:@import\s+|(?:url|fetch)\(\s*)['"]?\s*(?:https?:)?//""", re.I),
)
EPISODE_DATA = re.compile(
    r"""<script\s+type=["']application/json["']\s+id=["']episode-data["']\s*>(.*?)</script>""",
    re.I | re.S,
)

REQUIRED_HTML_PRIMITIVES = {
    BRIEFING: ("folder-tabs", "inspector-toggle", "takeaway-tile", "claim-card"),
    TRANSCRIPT: ("folder-tabs", "t-search", "copy-quote", "chapter-rail"),
}


LINKED_CATEGORIES = ("person", "company", "organization", "product", "book")
MIN_LINK_COVERAGE = 0.75


def link_coverage_findings(
    terms: list[dict[str, Any]], link_resolution: dict[str, Any] | None, warnings: list[str]
) -> list[str]:
    """People, companies, products and books in the inspector should link
    somewhere. With Exa enrichment on, a briefing where most of them are
    plain text means a broken lookup: fail the build instead of shipping
    it. Without enrichment keys, only warn. Each unlinked name is listed."""
    linkable = [t for t in terms if (t.get("category") or "") in LINKED_CATEGORIES]
    if not linkable:
        return []
    unlinked = [t.get("term", "?") for t in linkable if not (t.get("url") or "").strip()]
    if unlinked:
        warnings.append(f"unlinked entities ({len(unlinked)}): {', '.join(unlinked)}")
    coverage = 1 - len(unlinked) / len(linkable)
    if not link_resolution:
        return []  # a hand-built or fixture package that never ran the resolver
    if link_resolution.get("backend") != "exa":
        # Enrichment keys are optional: without them the briefing still
        # builds, with fewer links.
        warnings.append(
            "entity links came from the Wikipedia fallback only; set EXA_API_KEY "
            "(and FIRECRAWL_API_KEY for X handles) for richer links"
        )
        return []
    if coverage < MIN_LINK_COVERAGE:
        return [
            f"entity link coverage {coverage:.0%} is below {MIN_LINK_COVERAGE:.0%} "
            f"({len(linkable) - len(unlinked)} of {len(linkable)} linked); "
            "run resolve_terminology_urls.py with EXA_API_KEY set"
        ]
    return []


def _load_package(path: Path) -> dict[str, Any]:
    data = read_json(path)
    if (not isinstance(data, dict) or data.get("schema_version") != "podcast-transformer/package-v1"
            or not isinstance(data.get("episode"), dict)):
        raise ValueError("expected podcast-transformer/package-v1 with episode metadata")
    for key, required in (("chapters", ("anchor_id", "turn_id")), ("turns", ("id", "speaker", "text")), ("terms", ())):
        rows = data.get(key, [] if key == "terms" else None)
        if not isinstance(rows, list) or (key == "turns" and not rows):
            raise ValueError(f"missing or invalid {key}")
        for row in rows:
            if not isinstance(row, dict) or any(
                not isinstance(row.get(field), str) or not row[field].strip() for field in required
            ):
                raise ValueError(f"invalid row in {key}")
    if any(not isinstance(t.get("url") or "", str) for t in data.get("terms", [])):
        raise ValueError("invalid term URL")
    for key in ("claims", "takeaways"):
        if not isinstance(data.get(key, []), list):
            raise ValueError(f"invalid {key}")
    if data.get("link_resolution") is not None and not isinstance(data["link_resolution"], dict):
        raise ValueError("invalid link resolution")
    return data


def _lint_pair(final_dir: Path, failures: list[str], warnings: list[str]) -> None:
    node = shutil.which("node")
    if not node:
        warnings.append("Node.js unavailable, skipping render-as-html lint")
        return
    try:
        rah = resolve_render_as_html()
    except RuntimeError as exc:
        warnings.append(f"Skipping artifact lint. {exc}")
        return
    try:
        lint = subprocess.run(
            [node, str(rah / "scripts/lint-artifact.mjs"), str(final_dir / BRIEFING), str(final_dir / TRANSCRIPT)],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        failures.append(f"render-as-html lint failed: {exc}")
        return
    if lint.returncode:
        failures.append(f"render-as-html lint failed (exit {lint.returncode})\n{lint.stdout}{lint.stderr}")


PROSE_CONTAINER_CLASSES = frozenset({
    "brand",
    "episode-hero",
    "thesis-quote",
    "hero-illo",
    "takeaway-tile",
    "claim-card",
    "term-row",
    "chapter-break",
    "ch-title",
    "turn",
    "sr-only",
    "role",
    "name",
    "next-note",
})
VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


class _ChromeInspector(HTMLParser):
    """Collect page chrome text/CSS/JS while skipping rendered episode prose."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_tab_role = False
        self.chrome_chunks: list[str] = []
        self._stack: list[tuple[str, bool, bool]] = []  # (tag, is_prose, is_button)
        self._prose_depth = 0
        self._button_depth = 0
        self._in_episode_data = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        role = attr_map.get("role", "").strip().lower()
        if role in ("tab", "tablist") or "aria-selected" in attr_map:
            self.has_tab_role = True
        style_attr = attr_map.get("style", "")
        if style_attr:
            self.chrome_chunks.append(style_attr)
        if tag_l == "script" and attr_map.get("id") == "episode-data":
            self._in_episode_data = True
            return
        if tag_l in VOID_HTML_TAGS:
            return
        classes = set(attr_map.get("class", "").split())
        is_prose = tag_l == "title" or bool(classes & PROSE_CONTAINER_CLASSES)
        is_button = tag_l == "button"
        self._stack.append((tag_l, is_prose, is_button))
        if is_prose:
            self._prose_depth += 1
        if is_button:
            self._button_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "script" and self._in_episode_data:
            self._in_episode_data = False
            return
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag_l:
                for _, is_prose, is_button in self._stack[idx:]:
                    if is_prose:
                        self._prose_depth -= 1
                    if is_button:
                        self._button_depth -= 1
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_episode_data:
            return
        if self._prose_depth == 0 or self._button_depth > 0:
            self.chrome_chunks.append(data)


def _inspect_chrome(html_text: str) -> tuple[bool, str]:
    inspector = _ChromeInspector()
    inspector.feed(html_text)
    inspector.close()
    return inspector.has_tab_role, "\n".join(inspector.chrome_chunks)


def validate_artifacts(episode_dir: Path) -> int:
    final_dir = episode_dir / "final"
    failures: list[str] = []
    warnings: list[str] = []
    package_path = final_dir / "episode.package.json"
    package = None
    try:
        package = _load_package(package_path)
    except (OSError, ValueError) as exc:
        failures.append(f"missing or invalid {package_path.name}: {exc}")
    else:
        chapters = package.get("chapters", [])
        anchors = [c["anchor_id"] for c in chapters]
        if len(anchors) != len(set(anchors)):
            failures.append("chapter anchor ids are not unique")
        turn_ids = {turn["id"] for turn in package["turns"]}
        if len(turn_ids) != len(package["turns"]):
            failures.append("turn ids are not unique")
        missing = [c["turn_id"] for c in chapters if c["turn_id"] not in turn_ids]
        if missing:
            failures.append(f"chapter turn targets missing: {missing[:5]}")
        # Each chapter should anchor to a DISTINCT turn. Duplicates render as
        # stacked headers with no content under all but the last — a content
        # issue, not a build failure. Surface as a warning so the user can fix
        # chapter_queries in notes.json.
        turn_assignments = [c["turn_id"] for c in chapters]
        seen: dict[str, int] = {}
        for i, tid in enumerate(turn_assignments):
            if tid in seen:
                warnings.append(
                    f"chapter[{i}] ({chapters[i].get('title','?')!r}) shares anchor turn {tid} "
                    f"with chapter[{seen[tid]}] ({chapters[seen[tid]].get('title','?')!r}); "
                    "make chapter_queries more distinctive."
                )
            else:
                seen[tid] = i
        failures.extend(link_coverage_findings(package.get("terms", []), package.get("link_resolution"), warnings))
    for name in (TRANSCRIPT, BRIEFING, "transcript.verified.md", "metadata.sidecar.json"):
        if not (final_dir / name).is_file():
            failures.append(f"missing final/{name}")

    islands = []
    for name, markers in REQUIRED_HTML_PRIMITIVES.items():
        page = final_dir / name
        if not page.is_file():
            continue
        text = page.read_text(encoding="utf-8")
        matches = EPISODE_DATA.findall(text)
        if len(matches) != 1:
            failures.append(f"{name} must contain exactly one episode-data JSON island")
        else:
            try:
                island = json.loads(matches[0])
                if not isinstance(island, dict) or not isinstance(island.get("episode"), dict):
                    raise ValueError("missing episode metadata")
                islands.append(island)
            except ValueError as exc:
                failures.append(f"{name} invalid episode-data: {exc}")

        # Never interpret quoted transcript or episode prose as page chrome or ARIA navigation.
        visible = EPISODE_DATA.sub("", text)
        has_tab_role, chrome_text = _inspect_chrome(text)
        if not re.search(r"""<html\b[^>]*\sdata-shape=["']podcast["']""", visible, re.I):
            failures.append(f'{name} missing data-shape="podcast"')
        if not re.search(r"""<link\b[^>]*\brel=["']icon["'][^>]*\bhref=["']data:,["']""", visible, re.I):
            failures.append(f"{name} missing blank data favicon")
        if EXTERNAL_RESOURCE_RES[0].search(visible) or EXTERNAL_RESOURCE_RES[1].search(chrome_text):
            failures.append(f"{name} contains external resource reference")
        if has_tab_role:
            failures.append(f"{name} uses ARIA tab roles for folder navigation")
        if not re.search(r"""<a\b[^>]*\bfolder-tab\b[^>]*aria-current=["']page["']""", visible, re.I):
            failures.append(f"{name} folder tabs missing aria-current on active page")
        for marker in markers:
            # An empty episode notes section has no cards. Its stylesheet still
            # carries the marker, but a populated section needs actual markup.
            section = {"takeaway-tile": "takeaways", "claim-card": "claims"}.get(marker)
            if section and package and not package.get(section) and marker in visible:
                continue
            if f'class="{marker}"' not in visible and f'id="{marker}"' not in visible:
                failures.append(f"{name} missing required primitive marker: {marker}")
        for banned in BANNED_RENDER_PATTERNS:
            if banned in chrome_text:
                failures.append(f"banned slop pattern found in {name}: {banned!r}")

    if len(islands) == 2:
        if islands[0] != islands[1]:
            failures.append("episode-data islands differ between briefing and transcript")
        if package is not None:
            # render-podcast normalizes the episode directory on older packages.
            if isinstance(package.get("episode_dir"), str):
                package["episode_dir"] = Path(package["episode_dir"]).name
            if {k: v for k, v in islands[0].items() if k != "illo"} != package:
                failures.append("episode-data does not match episode.package.json")
    if all((final_dir / name).is_file() for name in REQUIRED_HTML_PRIMITIVES):
        _lint_pair(final_dir, failures, warnings)
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    for warning in warnings:
        print(f"WARN: {warning}", file=sys.stderr)
    if failures:
        return 1
    print("Podcast package artifacts are valid")
    return 0


def run_existing_validators(episode_dir: Path) -> int:
    sidecar_script = SKILL_ROOT / "scripts" / "sidecar.py"
    transcript_lint = SKILL_ROOT / "scripts" / "transcript_lint.py"
    notes_lint = SKILL_ROOT / "scripts" / "notes_lint.py"
    final_dir = episode_dir / "final"
    notes_path = episode_dir / "source" / "episode.notes.json"
    commands = [
        [sys.executable, str(sidecar_script), "validate", str(final_dir / "metadata.sidecar.json"), "--strict"],
        [
            sys.executable, str(transcript_lint), str(final_dir / "transcript.verified.md"),
            "--sidecar", str(final_dir / "metadata.sidecar.json"),
        ],
    ]
    if notes_path.exists():
        commands.append([sys.executable, str(notes_lint), str(notes_path)])
    result = 0
    for command in commands:
        try:
            completed = subprocess.run(command, check=False, timeout=300)
        except subprocess.TimeoutExpired:
            print(f"ERROR: validator timed out: {Path(command[1]).name}", file=sys.stderr)
            result = result or 1
            continue
        result = result or completed.returncode
    return result


def regenerate_library_index(episode_dir: Path) -> None:
    """Rebuild the library index at podcast-output/index.html so the parent directory has a real landing page."""
    library_root = episode_dir.parent
    index_script = SKILL_ROOT / "scripts" / "build_index.py"
    if not index_script.exists() or not library_root.is_dir():
        return
    try:
        completed = subprocess.run(
            [sys.executable, str(index_script), str(library_root)], check=False, timeout=300
        )
    except subprocess.TimeoutExpired:
        print("WARN: library index rebuild timed out; index.html is stale", file=sys.stderr)
        return
    if completed.returncode != 0:
        print(f"WARN: library index rebuild failed (exit {completed.returncode}); "
              "index.html is stale", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build podcast transcript packages and HTML artifacts.")
    sub = parser.add_subparsers(dest="command", required=True)
    # `export-json` writes only `episode.package.json` and prints its path
    # — the JSON-only handoff for an external renderer. HTML artifacts come
    # from `render` / `all`. A previous revision shipped both `build` and
    # `export-json` as aliases for the same code path; one canonical name
    # is plenty.
    for name in ["export-json", "render", "all", "validate"]:
        p = sub.add_parser(name)
        p.add_argument("episode_dir", type=Path)
    sub.choices["render"].add_argument("--only", choices=["all", "transcript", "glance"], default="all")
    args = parser.parse_args(argv)
    episode_dir = args.episode_dir.resolve()
    try:
        return _run_command(args, episode_dir)
    except (RuntimeError, subprocess.SubprocessError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _run_command(args: argparse.Namespace, episode_dir: Path) -> int:
    if args.command == "export-json":
        package = build_package(episode_dir)
        write_json(episode_dir / "final" / "episode.package.json", package)
        print(episode_dir / "final" / "episode.package.json")
        return 0
    if args.command == "render":
        package_path = episode_dir / "final" / "episode.package.json"
        package = read_json(package_path) if package_path.exists() else build_package(episode_dir)
        render_artifacts(episode_dir, package, args.only)
        regenerate_library_index(episode_dir)
        return 0
    if args.command == "all":
        package = build_package(episode_dir)
        sync_uncertain_spans(episode_dir, package)
        render_artifacts(episode_dir, package, "all")
        regenerate_library_index(episode_dir)
        return validate_artifacts(episode_dir) or run_existing_validators(episode_dir)
    if args.command == "validate":
        return validate_artifacts(episode_dir) or run_existing_validators(episode_dir)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
