#!/usr/bin/env python3
"""Generate llms.txt and llms-full.txt from the repository's own docs.

    python3 podcast-transformer/scripts/sync_docs.py --write   # regenerate both
    python3 podcast-transformer/scripts/sync_docs.py --check   # exit 1 on drift

llms.txt follows https://llmstxt.org: an H1, a blockquote summary, a short
note, then H2 sections of `- [name](url): description` links, with an
`## Optional` section last. Every repository link is a raw GitHub URL, so it
returns plain UTF-8 text or JSON.

llms-full.txt is SKILL.md, AGENTS.md, README.md and every reference doc in one
file, each under a `<!-- source: <path> -->` marker.

The output depends only on the files in the repository: no dates, no network.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = "twidtwid/podcastify"
BRANCH = "public-main"
RAW = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"
RENDERER = "https://github.com/twidtwid/render-as-html"
RENDERER_SITE = "https://twidtwid.github.io/render-as-html/"

PROVIDERS = "podcast-transformer/providers"
REFERENCES = "podcast-transformer/references"
CORE = ("SKILL.md", "AGENTS.md", "README.md")
OUTPUTS = ("llms.txt", "llms-full.txt")

# How each provider kind gets its transcript. A kind that is not listed still
# renders, with the kind name alone.
KINDS = {
    "substack": "Substack post with the publisher's transcript",
    "direct_transcript_link": "episode page that links to a transcript page",
    "article_with_transcript": "episode page with the transcript inline",
    "article_youtube_captions": "article page for metadata, YouTube auto-captions for the transcript",
    "youtube_captions": "YouTube auto-captions through yt-dlp",
    "omny": "Omny clip with the publisher's speaker turns and timestamps",
    "apple_podcasts": "Apple Podcasts episode URL, routed to the episode's real host",
}

REFERENCE_NOTES = {
    "html-artifacts.md": "The render-as-html handoff: who owns what, the package fields the renderer reads, and the files that come back.",
    "design-principles.md": "Content rules this pipeline enforces and the visual rules the renderer follows.",
    "notes-schema.md": "Schema for `episode.notes.json`: bottom line, takeaways and claims.",
    "sidecar-schema.md": "Schema for `metadata.sidecar.json`: audit trail, chapters, terminology and uncertain spans.",
    "transcript-verification.md": "How a transcript is checked and how unclear passages are recorded.",
}


def raw(path: str) -> str:
    return RAW + path


def read(root: Path, path: str) -> str:
    return (root / path).read_text(encoding="utf-8")


def version(root: Path) -> str:
    match = re.search(r"^## (\d+\.\d+(?:\.\d+)?)\b", read(root, "CHANGELOG.md"), re.M)
    if not match:
        raise SystemExit("sync_docs: CHANGELOG.md has no '## <version>' heading")
    return match.group(1)


def heading(text: str, fallback: str) -> str:
    match = re.search(r"^# (.+)$", text, re.M)
    return match.group(1).strip() if match else fallback


def providers(root: Path) -> list[dict]:
    found = []
    for path in sorted((root / PROVIDERS).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        found.append({
            "file": f"{PROVIDERS}/{path.name}",
            "id": str(data.get("id") or path.stem),
            "kind": str(data.get("kind") or ""),
            "domains": [str(d) for d in data.get("domains") or []],
            "show": str(data.get("podcast_title") or ""),
            "host": str(data.get("host") or ""),
        })
    if not found:
        raise SystemExit(f"sync_docs: no provider manifests under {PROVIDERS}/")
    return found


def provider_line(p: dict) -> str:
    who = p["show"] or "Any show on this host"
    if p["host"]:
        who += f" (host {p['host']})"
    how = KINDS.get(p["kind"], "")
    kind = f"kind `{p['kind']}`" + (f", {how}" if how else "")
    domains = ", ".join(f"`{d}`" for d in p["domains"])
    return f"- [{p['id']}]({raw(p['file'])}): {who}. Domains: {domains}. Transcript: {kind}."


def references(root: Path) -> list[str]:
    return [f"{REFERENCES}/{p.name}" for p in sorted((root / REFERENCES).glob("*.md"))]


def build_llms(root: Path) -> str:
    provs = providers(root)
    refs = references(root)
    lines = [
        "# podcastify",
        "",
        f"> Agent skill `podcastextract` (v{version(root)}). It turns a podcast episode URL or transcript file into "
        "`episode.package.json`, then hands that package to the required sibling skill render-as-html, which renders "
        "a briefing page, an annotated transcript page and a social card. Local models through Ollama by default. "
        "Python standard library only.",
        "",
        "Agents running the skill should read `SKILL.md` first. Agents changing this repository should read "
        "`AGENTS.md`. podcastify delegates all episode HTML to render-as-html (`podcast_build.py` calls "
        "`bin/render-podcast`, `bin/og-card.mjs` and `scripts/lint-artifact.mjs`; only `build_index.py` writes "
        "the small library `index.html`). There is no Anthropic model backend. Every raw link in this file "
        "returns plain text or JSON.",
        "",
        "## Core Entry Points",
        "",
        f"- [SKILL.md]({raw('SKILL.md')}): The runtime contract. Triggers, input formats, prerequisites, the pipeline "
        "step table, the quality bar, recovery steps and configuration.",
        f"- [AGENTS.md]({raw('AGENTS.md')}): Rules for agents that change this repository. Repo map, the "
        "render-as-html boundary, single sources of truth, test commands, invariants and privacy rules.",
        f"- [README.md]({raw('README.md')}): Human overview. Install paths for each agent, requirements, usage, "
        "supported publishers and environment variables.",
        f"- [llms-full.txt]({raw('llms-full.txt')}): SKILL.md, AGENTS.md, README.md and every reference doc in one "
        "Markdown file, for a single fetch.",
        "",
        "## Required Dependency: render-as-html",
        "",
        "podcastify stops if render-as-html is not installed. It uses `RENDER_AS_HTML_DIR` when set, then the first "
        "of `~/.agents/skills/render-as-html`, `~/.claude/skills/render-as-html`, `~/.codex/skills/render-as-html` "
        "and `~/.gemini/config/skills/render-as-html`, then a `render-as-html` directory beside this checkout.",
        "",
        f"- [render-as-html repository]({RENDERER}): Source for the renderer. Clone it beside this skill.",
        f"- [render-as-html llms.txt]({RENDERER_SITE}llms.txt): Map of the renderer's own docs and contracts.",
        f"- [podcast shape contract]({RENDERER_SITE}references/shapes/podcast.md): Layout contract for the two pages "
        "and the package fields the renderer reads.",
        f"- [podcast public allow-list]({RENDERER_SITE}contracts/podcast-public.json): Package fields that "
        "`bin/render-podcast --public` keeps.",
        "",
        f"## Provider Manifests ({len(provs)})",
        "",
        "One JSON file per supported host. `url_ingest.py` matches an episode URL to a manifest by domain.",
        "",
        *[provider_line(p) for p in provs],
        "",
        "## Reference Schemas",
        "",
    ]
    for path in refs:
        name = Path(path).name
        note = REFERENCE_NOTES.get(name) or heading(read(root, path), name) + "."
        lines.append(f"- [{name}]({raw(path)}): {note}")
    library = f"{REFERENCES}/terminology_library.json"
    if (root / library).is_file():
        lines.append(f"- [terminology_library.json]({raw(library)}): Entities seen in earlier episodes, with category, "
                     "notes and URL. Built by `build_terminology_library.py`.")
    lines += [
        "",
        "## Optional",
        "",
        f"- [CHANGELOG.md]({raw('CHANGELOG.md')}): Release notes, newest first.",
        f"- [pipeline_config.py]({raw('podcast-transformer/scripts/pipeline_config.py')}): Every environment variable "
        "and its default, in code.",
        f"- [extract_one.py]({raw('podcast-transformer/scripts/extract_one.py')}): The orchestrator. Read it for the "
        "exact step order and flags.",
        f"- [requirements-audio.txt]({raw('requirements-audio.txt')}): Experimental raw-audio extras. Not used by the "
        "main pipeline.",
        f"- [LICENSE]({raw('LICENSE')}): MIT.",
        "",
    ]
    return "\n".join(lines)


def build_full(root: Path) -> str:
    sources = [*CORE, *references(root)]
    parts = [
        "# podcastify: full documentation",
        "",
        f"> Generated by `podcast-transformer/scripts/sync_docs.py` (v{version(root)}). Do not edit. "
        f"{len(sources)} source files, each under a `<!-- source: <path> -->` marker. "
        f"Short map: {raw('llms.txt')}",
        "",
        "Sources, in order:",
        "",
        *[f"- `{path}`" for path in sources],
        "",
    ]
    for path in sources:
        parts += ["---", "", f"<!-- source: {path} -->", "", read(root, path).strip(), ""]
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="regenerate llms.txt and llms-full.txt")
    mode.add_argument("--check", action="store_true", help="exit 1 if either file is missing or out of date")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2],
                        help="repository root (default: the checkout this script is in)")
    args = parser.parse_args(argv)
    root = args.root.resolve()

    built = dict(zip(OUTPUTS, (build_llms(root), build_full(root))))
    stale = []
    for name, text in built.items():
        path = root / name
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current == text:
            continue
        if args.write:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {name}")
        else:
            stale.append(name)
    if stale:
        print("sync_docs: out of date: " + ", ".join(stale) +
              "\nRun: python3 podcast-transformer/scripts/sync_docs.py --write", file=sys.stderr)
        return 1
    if args.check:
        print("sync_docs: llms.txt and llms-full.txt are current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
