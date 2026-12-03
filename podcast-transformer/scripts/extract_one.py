#!/usr/bin/env python3
"""End-to-end orchestrator for the /podcastextract pipeline.

Takes a dropped source/resource file and produces a fully-built episode
package: verified transcript, sidecar with chapters + terminology URLs,
authored notes.json, rendered HTML artifacts, validators all green.

Every step is instrumented with `pipeline_log.py` so the harness can score
total wall-clock plus the script-vs-LLM split.

Pipeline (each step is timed in working/_pipeline_metrics.jsonl):

   0. url_ingest                for supported URLs, assemble source package
   1. parse_source              derive metadata, chapters, links, slug
   2. fetch_transcript          advanced browse-cli fallback (skip if prepared)
      capture_article_title, trim_substack_article_body, convert_transcript
   3. resolve_speakers          LLM call (skipped when host + guest are known)
      resolve_speaker_aliases   LLM call (only for "Speaker N" transcripts)
      sidecar_init              bootstrap metadata.sidecar.json
   4. sidecar_chapters          populate episode.chapters from parsed JSON
   5. extract_entity_links      harvest show-notes URLs from source file

  Then three chains run side by side (`--sequential` runs them in turn):

   notes        draft_notes → promote_notes → sharpen_notes (per-item calls,
                run concurrently) → anchor_chapters → splice_chapter_queries
   terminology  populate_terminology → merge_terminology_urls →
                enrich_terminology → resolve_terminology_urls (Exa + Wikidata)
   chapters     generate_chapters --draft-only (only when the publisher
                gave no chapter list)

   6. apply_generated_chapters  write drafted chapters to sidecar + notes
   7. podcast_build all         render HTML + run the four validators

Models and backends: pipeline_config.py and llm_client.py. Ollama local by
default; Ollama Cloud or OpenRouter by model name. No Anthropic backend.

Usage (any working directory; stdlib only, Python 3.10+):
  extract_one.py <url-or-source-file> [--out-root DIR] [--slug SLUG]
                                      [--skip-fetch] [--keep-existing]
                                      [--sequential] [--show-config]

Defaults:
  --out-root  podcast-output
  --slug      derived from parse_source.py
  --skip-fetch  if source/transcript_raw.txt already exists, don't refetch
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "podcast-transformer" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import llm_client  # noqa: E402
import pipeline_log  # noqa: E402
from pipeline_config import (  # noqa: E402
    DRAFT_MODEL,
    DRAFT_NUM_CTX,
    SHARPEN_MODEL,
    SHARPEN_NUM_CTX,
)
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
GENERIC_LABEL_RE = re.compile(r"^SPEAKER(?:[ _-]?\d+)?$", re.IGNORECASE)


class StepError(RuntimeError):
    pass


def validate_slug(slug: str) -> str:
    """Return a safe episode slug or raise ValueError.

    Slugs become directory names that may be deleted on re-run, so they must
    not contain path separators, parent-directory components, or shell-ish
    punctuation.
    """
    if not SLUG_RE.fullmatch(slug or ""):
        raise ValueError(
            "Invalid slug. Use lowercase letters, numbers, and hyphens only "
            "(max 81 chars)."
        )
    return slug


def resolve_episode_dir(out_root: Path, slug: str) -> Path:
    root = out_root.resolve()
    episode_dir = (root / validate_slug(slug)).resolve()
    if not episode_dir.is_relative_to(root):
        raise ValueError(f"Episode dir escaped output root: {episode_dir}")
    return episode_dir


def is_http_url(value: str) -> bool:
    parsed = urllib.parse.urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def prepare_source_input(args: argparse.Namespace) -> tuple[Path, Path | None]:
    source_value = str(args.source_file)
    if not is_http_url(source_value):
        return Path(source_value), None
    cmd = [
        sys.executable,
        str(SCRIPTS / "url_ingest.py"),
        source_value,
        "--out-root",
        str(args.out_root),
    ]
    if args.slug:
        cmd.extend(["--slug", args.slug])
    result = run(cmd)
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    episode_dir = (
        Path(stdout.splitlines()[-1]).resolve()
        if stdout
        else resolve_episode_dir(args.out_root, args.slug)
    )
    source_input = episode_dir / "source" / "_source_input.txt"
    if not source_input.exists():
        raise StepError(f"URL ingest did not create expected source file: {source_input}")
    return source_input, episode_dir


def has_prepared_transcript(episode_dir: Path) -> bool:
    transcript = episode_dir / "source" / "user-provided-transcript.txt"
    return transcript.exists() and transcript.stat().st_size > 0


def _drop_if_generic(name: str) -> str:
    return "" if GENERIC_LABEL_RE.match((name or "").strip()) else (name or "")


def resolved_participants(
    args: argparse.Namespace,
    parsed: dict,
    speakers: dict | None = None,
) -> tuple[str, list[str]]:
    """Resolve host/guests using the pipeline's precedence rules.

    Precedence is CLI override > resolve_speakers (transcript) > parse byline.
    The transcript is ground truth for who actually speaks: the host opens with
    "I'm <Name>, welcome to <show>". The publisher byline is only a fallback —
    on networks (e.g. Lenny's Newsletter hosting "How I AI") the byline names the
    *publication owner*, not the episode host, so trusting it over the transcript
    mislabels the host. CLI flags still win for explicit manual override.
    """
    speakers = speakers or {}
    host = _drop_if_generic(
        args.host or speakers.get("host", "") or parsed.get("host_guess", "")
    )
    guest_values = (
        args.guest
        or [g for g in speakers.get("guests", []) if g]
        or ([parsed["guest_guess"]] if parsed.get("guest_guess") else [])
    )
    guests = [
        g for g in guest_values
        if g and not GENERIC_LABEL_RE.match((g or "").strip())
    ]
    return host, guests


def can_skip_resolve_speakers(args: argparse.Namespace, parsed: dict) -> bool:
    # Only a full manual CLI override (--host plus at least one --guest) lets us
    # skip the transcript model. The parse byline is a fallback, never a reason to
    # skip — otherwise a network byline (publication owner) would pre-empt the
    # transcript and the model would never get to correct it.
    return bool(args.host and args.guest)


# One lock keeps a finished subprocess's output in one block when the model
# chains run side by side.
_OUTPUT_LOCK = threading.Lock()
# No step should run longer than this; a hung subprocess must not hang the run.
STEP_TIMEOUT_SECONDS = 1800


def run(cmd: list[str], *, stdout_path: Optional[Path] = None,
        timeout: float = STEP_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    """Subprocess wrapper that relays output and raises on non-zero exit."""
    try:
        if stdout_path is not None:
            with stdout_path.open("wb") as fh:
                result = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE, timeout=timeout)
            output = result.stderr
        else:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout)
            output = (result.stdout or b"") + (result.stderr or b"")
    except subprocess.TimeoutExpired as exc:
        raise StepError(f"{Path(cmd[1]).name if len(cmd) > 1 else cmd[0]} timed out after {timeout:.0f}s") from exc
    with _OUTPUT_LOCK:
        print(f"  $ {' '.join(cmd)}", file=sys.stderr)
        if output:
            sys.stderr.write(output.decode("utf-8", errors="replace"))
    if result.returncode != 0:
        name = Path(cmd[1]).name if len(cmd) > 1 else cmd[0]
        raise StepError(f"{name} exited {result.returncode}")
    return result


def _log_event(episode_dir: Path, record: dict) -> None:
    """Append one metrics record. Logging must never break a step."""
    try:
        with _OUTPUT_LOCK:
            pipeline_log._append(pipeline_log._metrics_path(episode_dir), {
                **record,
                "ts": time.time(),
                "iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
            })
    except OSError as exc:
        print(f"  (metrics log write failed: {exc})", file=sys.stderr)


def step(name: str, kind: str, episode_dir: Path, fn, *, note: str = ""):
    """Run `fn` and record its start, end, status and duration in
    working/_pipeline_metrics.jsonl. fn takes no args."""
    _log_event(episode_dir, {"event": "start", "step": name, "kind": kind, "note": note})
    t0 = time.time()
    try:
        fn()
    except Exception as e:
        _log_event(episode_dir, {"event": "end", "step": name,
                                 "status": f"fail: {type(e).__name__}: {e}", "note": ""})
        raise
    _log_event(episode_dir, {"event": "end", "step": name, "status": "ok",
                             "note": f"{time.time() - t0:.1f}s"})


def fetch_transcript(canonical_url: str, raw_path: Path) -> None:
    """browse-cli the canonical URL. Lenny's Substack needs ?showTranscript=true."""
    url = canonical_url
    if "lennysnewsletter.com" in url and "showTranscript=true" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}showTranscript=true"
    browse_cli = shutil.which("browse")
    if not browse_cli:
        raise StepError(
            "browse-cli not found on PATH; install with: "
            "brew install pepijnsenders/tap/browse && browse init"
        )
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [browse_cli, "--wait", "5000", url]
    print(f"  $ {' '.join(cmd)}", file=sys.stderr)
    with raw_path.open("wb") as fh:
        result = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE, timeout=180)
    if result.stderr:
        sys.stderr.write(result.stderr.decode("utf-8", errors="replace"))
    if result.returncode != 0:
        raise StepError(f"browse exited {result.returncode}")
    if raw_path.stat().st_size < 1000:
        raise StepError(f"browse output too small ({raw_path.stat().st_size} bytes); transcript probably didn't load")


def extract_article_title(raw_path: Path, podcast_title: str) -> str:
    """Pick the article title out of the browse-cli scrape's preamble.

    Browse-cli emits the article header as plain markdown, e.g.:

        Lenny's Podcast: Product \\| Career \\| Growth

        How to build a company that withstands any era \\| Eric Ries, Lean Startup author

        0:00

    The episode title is the longest meaningful line before the first
    transcript timestamp, excluding the podcast title and image/audio UI.
    Returns empty string if it can't find one."""
    text = raw_path.read_text(encoding="utf-8", errors="replace")
    import re as _re
    ts_re = _re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
    podcast_norm = podcast_title.lower().strip() if podcast_title else ""
    candidates: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if ts_re.match(s):
            break
        # Skip markdown links/images and audio-player UI
        if s.startswith("[!") or s.startswith("![") or s.startswith("["):
            continue
        if "audio playback" in s.lower():
            continue
        if "subscribe" in s.lower() and len(s) < 50:
            continue
        if podcast_norm and s.lower() == podcast_norm:
            continue
        # Markdown escapes the `|` separator; unescape so we can split on it.
        s = s.replace(r"\|", "|").replace("\\|", "|")
        candidates.append(s)
    if not candidates:
        return ""
    title = max(candidates, key=len)
    # Strip the publisher's byline suffix — Substack's H1 commonly reads
    # "How to build a company that withstands any era | Eric Ries, Lean Startup author".
    # The reader's canonical title is the part BEFORE the separator.
    for sep in (" | ", " — ", " – ", " - "):
        if sep in title:
            title = title.split(sep, 1)[0].strip()
            break
    return title


def extract_substack_section(raw_path: Path) -> None:
    """The browse-cli output of a Substack `?showTranscript=true` page
    contains the article body THEN the transcript section. We want just the
    transcript portion (everything after the first `0:00` / `0:0X` /
    `MM:SS` line followed by an ALL-CAPS speaker line) so the converter
    doesn't trip on article prose.

    If the raw file already starts with the timestamp pattern, leave it alone.
    """
    text = raw_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    # Find the first "<ts> … <NAME> … text" sequence (NAME = ALL CAPS or
    # Title Case, 2-4 words). Browse-cli inserts blank lines between fields.
    import re as _re
    ts_re = _re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
    allcaps_re = _re.compile(r"^[A-Z][A-Z .'-]{2,}[A-Z]$")
    titlecase_re = _re.compile(
        r"^[A-Z][a-zA-Z'’\-]+(?:\s+[A-Z][a-zA-Z'’\-]+){1,3}$"
    )

    def _is_speaker(s: str) -> bool:
        s = s.strip()
        if not s or len(s) > 60:
            return False
        return bool(allcaps_re.match(s) or titlecase_re.match(s))

    start = None
    for i, ln in enumerate(lines[:-4]):
        if ts_re.match(ln.strip()):
            # Look up to 4 non-blank lines forward for a speaker name
            j = i + 1
            checked = 0
            while j < len(lines) and checked < 4:
                cand = lines[j].strip()
                if cand:
                    if _is_speaker(cand):
                        start = i
                        break
                    # Non-blank, non-speaker → this timestamp is UI, not transcript
                    break
                j += 1
            if start is not None:
                break
    if start is None:
        return  # No transcript markers found; downstream will fail loudly
    if start == 0:
        return
    new_text = "\n".join(lines[start:]) + "\n"
    raw_path.write_text(new_text, encoding="utf-8")
    print(f"  trimmed {start} leading lines (article body)", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source_file")
    p.add_argument(
        "--out-root",
        type=Path,
        default=Path(os.environ.get("PODCAST_OUTPUT_ROOT", REPO_ROOT / "podcast-output")),
        help="where rendered episode packages + index.html go "
             "(env: PODCAST_OUTPUT_ROOT; flag overrides env)",
    )
    p.add_argument("--slug", default=None)
    p.add_argument("--skip-fetch", action="store_true",
                   help="if source/transcript_raw.txt already exists, don't refetch")
    p.add_argument("--keep-existing", action="store_true",
                   help="don't wipe existing episode dir (default: wipe so the run is reproducible)")
    p.add_argument("--title", default=None,
                   help="explicit episode title — needed for the inline-transcript path "
                        "where there's no browse-cli scrape to capture it from")
    p.add_argument("--published-at", default=None,
                   help="explicit publish date (YYYY-MM-DD) — surfaces in the library index kicker")
    p.add_argument("--duration-seconds", type=int, default=None,
                   help="explicit episode duration in seconds — surfaces in the kicker")
    p.add_argument("--host", default=None,
                   help="explicit host name (drives the 'about the host' sidebar card)")
    p.add_argument("--guest", action="append", default=[],
                   help="explicit guest name; repeatable (first guest is the headline guest)")
    p.add_argument("--draft-model", default=None,
                   help="model alias for draft_notes. Default: $PODCAST_DRAFT_MODEL (gemma4:e4b-nvfp4).")
    p.add_argument("--sequential", action="store_true",
                   help="run the notes, terminology and chapter model calls one after another "
                        "instead of side by side (also: PODCAST_SEQUENTIAL=1)")
    p.add_argument("--show-config", action="store_true",
                   help="dump the active pipeline configuration and exit")
    args = p.parse_args(argv)
    if args.show_config:
        from pipeline_config import print_config
        print_config()
        return 0

    source_file, prepared_episode_dir = prepare_source_input(args)
    if prepared_episode_dir is None and not source_file.is_file():
        print(f"ERROR: source file not found: {source_file}", file=sys.stderr)
        return 2

    # 1. Slug derivation (fast, runs outside the instrumented pipeline)
    slug = args.slug
    if prepared_episode_dir is not None and not slug:
        slug = prepared_episode_dir.name
    if not slug:
        with tempfile.TemporaryDirectory(prefix="slug-probe-") as probe_dir:
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "parse_source.py"),
                 str(source_file), probe_dir, "--print-slug"],
                capture_output=True, text=True, timeout=60,
            )
        if result.returncode != 0:
            print(f"ERROR: slug derivation failed:\n{result.stderr}", file=sys.stderr)
            return 2
        slug = result.stdout.strip() or "episode"

    try:
        episode_dir = resolve_episode_dir(args.out_root, slug)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if episode_dir.exists() and not args.keep_existing and episode_dir != prepared_episode_dir:
        shutil.rmtree(episode_dir)
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "source").mkdir(exist_ok=True)
    (episode_dir / "working").mkdir(exist_ok=True)
    (episode_dir / "final").mkdir(exist_ok=True)

    # Reset metrics so each run is clean
    run([sys.executable, str(SCRIPTS / "pipeline_log.py"), "reset", str(episode_dir)])
    usage_log = episode_dir / "working" / "_llm_usage.jsonl"
    usage_log.unlink(missing_ok=True)
    os.environ["PODCAST_LLM_USAGE_LOG"] = str(usage_log)

    # Load the local models now, behind the cheap parsing steps, so the first
    # real call does not pay a cold load. No-op for cloud backends.
    warm_models = {args.draft_model or DRAFT_MODEL: DRAFT_NUM_CTX, SHARPEN_MODEL: SHARPEN_NUM_CTX}
    warmer = threading.Thread(
        target=llm_client.warm, args=(list(warm_models),),
        kwargs={"num_ctx_by_model": warm_models}, daemon=True,
    )
    warmer.start()

    print(f"Episode dir: {episode_dir}", file=sys.stderr)
    print(f"Slug:        {slug}", file=sys.stderr)
    print(f"Source:      {source_file}", file=sys.stderr)
    print("-" * 60, file=sys.stderr)

    # ── 1. parse_source ───────────────────────────────────────────────
    step("parse_source", "script", episode_dir, lambda: run(
        [sys.executable, str(SCRIPTS / "parse_source.py"),
         str(source_file), str(episode_dir)],
    ))

    parsed = json.loads((episode_dir / "working" / "_parsed.json").read_text(encoding="utf-8"))
    canonical_url = parsed["canonical_url"]

    # ── 2. fetch transcript (skip if inline transcript present) ───────
    transcript_md = episode_dir / "source" / "user-provided-transcript.txt"
    raw_path = episode_dir / "source" / "transcript_raw.txt"

    # Holder for the canonical article title — captured from the un-trimmed
    # browse-cli scrape, used downstream by sidecar_init.
    captured_title = {"value": ""}

    if parsed.get("inline_transcript") or has_prepared_transcript(episode_dir):
        # ingest_combined-style inline transcript already extracted
        pass
    else:
        if args.skip_fetch and raw_path.exists():
            print("(skip-fetch: using existing transcript_raw.txt)", file=sys.stderr)
        else:
            step("fetch_transcript", "script", episode_dir,
                 lambda: fetch_transcript(canonical_url, raw_path),
                 note=canonical_url)
        # Capture the article title BEFORE the preamble is trimmed away.
        def _capture_title() -> None:
            captured_title["value"] = extract_article_title(
                raw_path, parsed.get("podcast_title", "")
            )
            print(f"  article title: {captured_title['value']!r}", file=sys.stderr)

        step("capture_article_title", "script", episode_dir, _capture_title)
        # Trim leading article body, then convert
        step("trim_substack_article_body", "script", episode_dir,
             lambda: extract_substack_section(raw_path))
        step("convert_transcript", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "convert_transcript.py"),
             str(episode_dir)],
        ))

    # ── 3. sidecar init ───────────────────────────────────────────────
    # Title precedence: CLI flag > captured-from-scrape > URL-slug guess.
    title = args.title or captured_title["value"] or parsed.get("episode_title_guess", "")

    # ── 3a. resolve_speakers ─────────────────────────────────────────
    # Tiny Ollama call that reads the episode title + opening turns of the
    # transcript and returns {host, guests}. Replaces the prose-mining regex
    # heuristics that used to live in parse_source — those overfit one
    # publisher's voice and broke everywhere else. The model is asked to
    # return empty values when uncertain, so a wrong identity never poisons
    # the briefing.
    if can_skip_resolve_speakers(args, parsed):
        def _write_known_speakers() -> None:
            host, guests = resolved_participants(args, parsed)
            out = episode_dir / "working" / "_speakers.json"
            out.write_text(
                json.dumps({"host": host, "guests": guests}, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(
                f"  resolve_speakers skipped: host={host!r}, guests={guests}",
                file=sys.stderr,
            )

        step(
            "resolve_speakers", "script", episode_dir, _write_known_speakers,
            note="skip LLM: host + guest supplied by metadata/CLI",
        )
    else:
        step(
            "resolve_speakers", "script", episode_dir,
            lambda: run([
                sys.executable, str(SCRIPTS / "resolve_speakers.py"),
                str(episode_dir),
                "--title", title or "",
                "--podcast-title", parsed.get("podcast_title", "") or "",
                "--episode-url", canonical_url or "",
            ]),
            note="LLM call: identify host + guests from title + opening transcript",
        )
    speakers_path = episode_dir / "working" / "_speakers.json"
    speakers = {"host": "", "guests": []}
    if speakers_path.is_file():
        try:
            speakers = json.loads(speakers_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    # Resolved identities, single source of truth for both sidecar_init and
    # the speaker-alias step below. Host precedence: CLI flag > bundle
    # declaration > LLM resolver. Guests: same order. Diarization-shape
    # placeholders that slip through a non-compliant resolve_speakers run
    # (e.g. `host: "SPEAKER_00"`) are filtered out — passing them through
    # would pollute the alias-step participant list and degrade the LLM map.
    resolved_host, resolved_guests = resolved_participants(args, parsed, speakers)

    # ── 3b. resolve_speaker_aliases ──────────────────────────────────
    # Map anonymous diarization labels (SPEAKER_00, SPEAKER_01, ...) to real
    # names. A no-op for every provider whose transcript already carries
    # named speakers — only Substack posts the publisher never named in
    # their editor (so `speaker_map` is null) land generic labels here.
    def _resolve_aliases() -> None:
        cmd = [
            sys.executable, str(SCRIPTS / "resolve_speaker_aliases.py"),
            str(episode_dir),
        ]
        if resolved_host:
            cmd += ["--host", resolved_host]
        for g in resolved_guests:
            cmd += ["--guest", g]
        run(cmd)

    step(
        "resolve_speaker_aliases", "script", episode_dir, _resolve_aliases,
        note="LLM call (conditional): map SPEAKER_NN diarization labels to names",
    )

    def _init_sidecar() -> None:
        cmd = [
            sys.executable, str(SCRIPTS / "sidecar.py"), "init",
            "--output", str(episode_dir / "final" / "metadata.sidecar.json"),
            "--existing-transcript", str(transcript_md),
            "--force",
        ]
        if title:
            cmd += ["--title", title]
        if parsed.get("podcast_title"):
            cmd += ["--podcast-title", parsed["podcast_title"]]
        if canonical_url:
            cmd += ["--episode-url", canonical_url]
        # Host / guests resolved once above (CLI flag > bundle > LLM resolver).
        if resolved_host:
            cmd += ["--host", resolved_host]
        for g in resolved_guests:
            cmd += ["--guest", g]
        # Fall back to whatever url_ingest captured (Substack transcription.json
        # ends → duration, page's `<time datetime>` → published_at). Without
        # this, sidecar.episode.duration_seconds is `null` and the library
        # index card renders "0M"; published_at is "" and the hero loses its
        # date stamp. Both signals are already present in `_source_input.txt`
        # — we just need to forward them through.
        published_at = args.published_at or parsed.get("published_at_guess", "")
        if published_at:
            cmd += ["--published-at", published_at]
        duration_seconds = args.duration_seconds or parsed.get("duration_seconds_guess") or 0
        if not duration_seconds and transcript_md.exists():
            # Last-resort estimate so the library index doesn't render "0M".
            # 150 words/minute is the conventional podcast pace; the value is
            # explicitly approximate (rounded to nearest minute) and gets
            # overwritten if the user later supplies a precise duration via
            # --duration-seconds.
            words = len(transcript_md.read_text(encoding="utf-8").split())
            if words:
                duration_seconds = max(60, round(words / 150) * 60)
        if duration_seconds:
            cmd += ["--duration-seconds", str(duration_seconds)]
        run(cmd)

    step("sidecar_init", "script", episode_dir, _init_sidecar)

    # ── 4. populate chapters ──────────────────────────────────────────
    step("sidecar_chapters", "script", episode_dir, lambda: run(
        [sys.executable, str(SCRIPTS / "sidecar_chapters.py"), str(episode_dir)],
    ))

    # ── 5. extract show-notes link list ───────────────────────────────
    step("extract_entity_links", "script", episode_dir, lambda: run(
        [sys.executable, str(SCRIPTS / "extract_entity_links.py"),
         str(episode_dir),
         "--source", str(episode_dir / "source" / "_source_input.txt")],
    ))

    # ── 6. draft notes ────────────────────────────────────────────────
    def _draft_notes() -> None:
        cmd = [sys.executable, str(SCRIPTS / "draft_notes.py"),
               str(episode_dir), "--force"]
        if args.draft_model:
            cmd += ["--model", args.draft_model]
        run(cmd)

    # ── 7. promote draft → final, with a length-aware short_title ──────
    # The model drafts a punchy `short_title`. Normally we override it with
    # the publisher's canonical so the briefing matches what the publisher
    # actually shipped. BUT Tim Ferriss-style SEO titles run ~200 chars
    # ("Elad Gil, Consigliere to Empire Builders — How to Spot Billion-Dollar
    # Companies Before Everyone Else, The Misty AI Frontier, How Coke Beat
    # Pepsi, When Consensus Pays, and Much More (#863)") — far too long for
    # the briefing's top bar / library card chip. When the canonical is
    # genuinely long, prefer the publisher's own pre-em-dash chunk, then
    # fall back to the LLM draft. Keep the FULL title in `episode.title`
    # (the hero block can wrap it); only override `short_title` here.
    SHORT_TITLE_CHAR_LIMIT = 80

    def _shorten_for_chrome(canonical: str, draft_short: str) -> str:
        canonical = canonical.strip()
        if not canonical:
            return draft_short or canonical
        if len(canonical) <= SHORT_TITLE_CHAR_LIMIT:
            return canonical
        # Tim Ferriss / Sam Harris convention: "<Guest Headline> — <topic list>".
        # The first em-dash chunk is the real headline, the rest is SEO bait.
        for sep in (" — ", " – ", ": "):
            head = canonical.split(sep, 1)[0].strip()
            if head and len(head) <= SHORT_TITLE_CHAR_LIMIT:
                return head
        # Fall back to whatever the LLM drafted, then to a hard truncation.
        if draft_short and len(draft_short) <= SHORT_TITLE_CHAR_LIMIT:
            return draft_short
        return canonical[: SHORT_TITLE_CHAR_LIMIT - 1].rstrip() + "…"

    def _promote() -> None:
        draft = episode_dir / "source" / "episode.notes.draft.json"
        final = episode_dir / "source" / "episode.notes.json"
        if not draft.exists():
            raise StepError(f"draft missing: {draft}")
        notes = json.loads(draft.read_text(encoding="utf-8"))
        sidecar = json.loads((episode_dir / "final" / "metadata.sidecar.json").read_text(encoding="utf-8"))
        canonical_title = (sidecar.get("episode", {}).get("title") or "").strip()
        draft_short = (notes.get("short_title") or "").strip()
        notes["short_title"] = _shorten_for_chrome(canonical_title, draft_short)
        _final_tmp = final.with_name(final.name + ".tmp")
        _final_tmp.write_text(json.dumps(notes, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(_final_tmp, final)

    # ── 8. anchor chapters (proportional — eliminates duplicate queries) ─
    # Skipped when there are no chapters or no per-turn timestamps
    # (the inline-transcript path doesn't produce _turn_timestamps.json).
    def _anchor() -> None:
        chapters_json = episode_dir / "working" / "_chapters.json"
        _chapters_tmp = chapters_json.with_name(chapters_json.name + ".tmp")
        _chapters_tmp.write_text(
            json.dumps(parsed["chapters"], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(_chapters_tmp, chapters_json)
        turns_json = episode_dir / "working" / "_turn_timestamps.json"
        out_path = episode_dir / "working" / "_chapter_queries.json"
        if not parsed["chapters"] or not turns_json.exists():
            print(f"  no chapters / no turn timestamps — writing empty chapter_queries",
                  file=sys.stderr)
            out_path.write_text("[]\n", encoding="utf-8")
            return
        sidecar = json.loads((episode_dir / "final" / "metadata.sidecar.json").read_text(encoding="utf-8"))
        duration = int(sidecar.get("episode", {}).get("duration_seconds") or 0)
        run(
            [sys.executable, str(SCRIPTS / "anchor_chapters_proportional.py"),
             "--transcript", str(transcript_md),
             "--turns", str(turns_json),
             "--chapters", str(chapters_json),
             "--duration-seconds", str(duration)],
            stdout_path=out_path,
        )

    # ── 9. splice chapter_queries into notes.json ─────────────────────
    def _splice() -> None:
        notes_path = episode_dir / "source" / "episode.notes.json"
        queries_path = episode_dir / "working" / "_chapter_queries.json"
        notes = json.loads(notes_path.read_text(encoding="utf-8"))
        queries = json.loads(queries_path.read_text(encoding="utf-8"))
        notes["chapter_queries"] = queries
        notes_path.write_text(
            json.dumps(notes, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    # ── 6-10. the three model-heavy chains ────────────────────────────
    # They touch disjoint files, so they run side by side:
    #   notes        draft → promote → sharpen → anchor → splice   (source/episode.notes*.json)
    #   terminology  populate → merge URLs → enrich → Wikipedia    (sidecar verification.terminology)
    #   chapters     draft chapter boundaries when the publisher has none
    #                (working/_generated_chapters.json only)
    # The chapter draft is applied to the sidecar and notes after the join,
    # so no two chains ever rewrite the same file. Against a cloud backend
    # this cuts wall-clock to the slowest chain; a local Ollama runs as many
    # at once as OLLAMA_NUM_PARALLEL allows and queues the rest.
    draft_model = args.draft_model or DRAFT_MODEL

    def _notes_chain() -> None:
        step("draft_notes", "script", episode_dir, _draft_notes,
             note=f"draft via {llm_client.describe(draft_model)}")
        step("promote_notes", "script", episode_dir, _promote)
        # A fast small model drafts from the bulky transcript
        # (PODCAST_DRAFT_MODEL); a larger editorial model polishes one item
        # per call (PODCAST_SHARPEN_MODEL). Defaults live in pipeline_config.
        step("sharpen_notes", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "sharpen_notes.py"), str(episode_dir)],
        ), note="LLM calls: per-item punchy-rewrite second pass")
        step("anchor_chapters", "script", episode_dir, _anchor)
        step("splice_chapter_queries", "script", episode_dir, _splice)

    def _terminology_chain() -> None:
        step("populate_terminology", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "populate_terminology.py"),
             str(episode_dir)],
        ), note="LLM call: enumerate people/orgs/books/concepts")
        # `--add-missing` is deliberately NOT passed. populate_terminology
        # already enumerated the real entities from the transcript; the merge
        # only ATTACHES show-notes URLs to those. Otherwise publisher chrome
        # links (privacy, terms, email-protection rewrites) get promoted to
        # "concept" entries and enrich_terminology invents descriptions.
        step("merge_terminology_urls", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "merge_terminology_urls.py"),
             str(episode_dir)],
        ))
        step("enrich_terminology", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "enrich_terminology.py"),
             str(episode_dir)],
        ), note="LLM calls: categorize + describe bare entries")
        # Bounded network step — failures (404, disambiguation, name
        # mismatch) just leave the URL empty and the renderer shows text.
        step("resolve_terminology_urls", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "resolve_terminology_urls.py"),
             str(episode_dir)],
        ), note="HTTP: Exa entity links + Wikidata X handles (Wikipedia fallback)")

    def _chapters_chain() -> None:
        # Most publisher pages carry no `(00:00) Title` timeline, so the
        # transcript rail would collapse to a search box. Ask the draft model
        # for 8-12 boundaries with verbatim anchor phrases. A no-op when the
        # sidecar already has chapters.
        step("generate_chapters", "script", episode_dir, lambda: run(
            [sys.executable, str(SCRIPTS / "generate_chapters.py"),
             str(episode_dir), "--draft-only"],
        ), note="LLM call: 8-12 chapter boundaries + verbatim anchor queries")

    chains = [_notes_chain, _terminology_chain, _chapters_chain]
    if args.sequential or os.environ.get("PODCAST_SEQUENTIAL") == "1":
        for chain in chains:
            chain()
    else:
        with ThreadPoolExecutor(max_workers=len(chains)) as pool:
            futures = [pool.submit(chain) for chain in chains]
            errors = []
            for future in futures:
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 - re-raised below
                    errors.append(exc)
            if errors:
                raise errors[0]

    step("apply_generated_chapters", "script", episode_dir, lambda: run(
        [sys.executable, str(SCRIPTS / "generate_chapters.py"),
         str(episode_dir), "--apply"],
    ))

    # ── 11. podcast_build all ─────────────────────────────────────────
    step("podcast_build_all", "script", episode_dir, lambda: run(
        [sys.executable, str(SCRIPTS / "podcast_build.py"), "all",
         str(episode_dir)],
    ))

    print("-" * 60, file=sys.stderr)
    print(f"DONE. Episode: {episode_dir}", file=sys.stderr)
    # Print summary inline so a human can eyeball it
    run([sys.executable, str(SCRIPTS / "pipeline_log.py"), "summary",
         str(episode_dir)])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StepError as e:
        print(f"\nPIPELINE FAILED: {e}", file=sys.stderr)
        sys.exit(2)
