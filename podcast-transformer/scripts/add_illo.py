#!/usr/bin/env python3
"""Add an illo illustration to a podcast briefing (podcast-at-a-glance.html).

The image is saved in the episode's `source/` directory (`illo-hero.jpg` plus
`illo.json` with the caption) and the briefing is rendered again. The
renderer inlines it as a data URI under the thesis card, so:

- the briefing stays one portable file with no external asset;
- every later re-render (`podcast_build.py all`, a full pipeline re-run with
  `--keep-existing`) keeps the illustration without running this again;
- running this again replaces the illustration; `--remove` takes it out.

USAGE
  # generate the illustration with the illo skill (free Codex backend):
  add_illo.py <episode-dir> --prompt-file scene.txt --caption "…"
  add_illo.py <episode-dir> --prompt "a riso scene of …" --caption "…"

  # or use an image you already rendered:
  add_illo.py <episode-dir> --image scene.png --caption "…"

NOTES
  - Pick a character that fits the EPISODE. Blot (illo's default ink-drop
    mascot) is the safe neutral pick for business / tech / general episodes.
    Topic packs (mole=going-deep, boss=leadership, …) when they fit. Cadence
    is the fitness/health coach — only for fitness/wellness episodes.
  - The illo skill triggers only on explicit illo intent; this script calls
    its engine directly (illo.py generate), which is fine.
  - ILLO_SCRIPT overrides where illo.py lives.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pipeline_config import skill_roots

SCRIPTS = Path(__file__).resolve().parent
IMAGE_NAME = "illo-hero.jpg"
META_NAME = "illo.json"


def resolve_illo_script() -> Path:
    override = os.environ.get("ILLO_SCRIPT", "").strip()
    candidates = [Path(override).expanduser()] if override else []
    candidates.extend(root / "illo/scripts/illo.py" for root in skill_roots())
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    sys.exit("illo engine not found. Install the illo skill, set ILLO_SCRIPT or pass --image")


def sh(cmd: list[str], *, timeout: int) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        sys.exit(f"command timed out after {timeout}s: {cmd[0]}")
    if result.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{result.stderr or result.stdout}")
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    return result.stdout


def to_jpeg(raw: Path, out: Path, max_width: int, quality: int) -> None:
    """Scale down and convert to JPEG. Pillow when present, else macOS sips."""
    try:
        from PIL import Image
    except ImportError:
        if not shutil.which("sips"):
            sys.exit("need Pillow or macOS `sips` to convert the image "
                     "(run with: uv run --with pillow python add_illo.py …)")
        sh(["sips", "-Z", str(max_width), "-s", "format", "jpeg",
            "-s", "formatOptions", str(quality), str(raw), "--out", str(out)], timeout=120)
        return
    with Image.open(raw) as image:
        image = image.convert("RGB")
        if image.width > max_width:
            image = image.resize((max_width, round(image.height * max_width / image.width)))
        image.save(out, "JPEG", quality=quality, optimize=True, progressive=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Add an illo illustration to a podcast briefing.")
    ap.add_argument("episode_dir", help="podcast-output/<slug>  (or its final/ dir)")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="use an existing rendered image (png/jpg)")
    src.add_argument("--prompt", help="generate via illo from this prompt string")
    src.add_argument("--prompt-file", help="generate via illo from this prompt file")
    src.add_argument("--remove", action="store_true", help="remove the illustration")
    ap.add_argument("--caption", default="", help="figcaption text")
    ap.add_argument("--credit", default="illo", help="small muted credit tag (default: illo)")
    ap.add_argument("--aspect", default="16:9", help="illo aspect when generating (default 16:9)")
    ap.add_argument("--ref", help="illo --ref model sheet (locks a custom character)")
    ap.add_argument("--max-width", type=int, default=1400)
    ap.add_argument("--quality", type=int, default=82)
    args = ap.parse_args()

    ep = Path(args.episode_dir).expanduser().resolve()
    if ep.name == "final":
        ep = ep.parent
    if not (ep / "final" / "episode.package.json").is_file():
        sys.exit(f"not a built episode (no final/episode.package.json): {ep}")
    source = ep / "source"
    source.mkdir(exist_ok=True)

    if args.remove:
        for name in (IMAGE_NAME, META_NAME):
            (source / name).unlink(missing_ok=True)
    else:
        with tempfile.TemporaryDirectory(prefix="illo_") as tmp:
            if args.image:
                raw = Path(args.image).expanduser()
                if not raw.is_file():
                    sys.exit(f"image not found: {raw}")
            else:
                raw = Path(tmp) / "illo.png"
                cmd = [sys.executable, str(resolve_illo_script()), "generate", "--backend", "codex",
                       "--aspect", args.aspect, "--out", str(raw)]
                if args.ref:
                    cmd += ["--ref", args.ref]
                cmd += ["--prompt-file", args.prompt_file] if args.prompt_file else ["--prompt", args.prompt]
                print("rendering illo (codex backend)…", file=sys.stderr)
                sh(cmd, timeout=900)
                if not raw.is_file():
                    sys.exit("illo did not produce an image")
            to_jpeg(raw, source / IMAGE_NAME, args.max_width, args.quality)
        (source / META_NAME).write_text(
            json.dumps({"file": IMAGE_NAME, "caption": args.caption, "credit": args.credit},
                       indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    # Refresh both pages so their embedded episode packages agree.
    sh([sys.executable, str(SCRIPTS / "podcast_build.py"), "render", str(ep)],
       timeout=300)
    briefing = ep / "final" / "podcast-at-a-glance.html"
    state = "removed illo from" if args.remove else "embedded illo into"
    print(f"{state} {briefing.name} ({briefing.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
