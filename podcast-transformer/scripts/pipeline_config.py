"""Pipeline configuration — a few knobs, sensible defaults.

The pipeline uses two model roles. Each is an Ollama model name (local, or
Ollama Cloud such as `gemma4:31b-cloud`) or an OpenRouter model written as
`openrouter:<vendor>/<model>` (see `llm_client.py`):

- `PODCAST_DRAFT_MODEL`   — bulk content generation. Used by `draft_notes.py`
                             and `populate_terminology.py`. Default: a fast
                             small model that handles long transcripts.
- `PODCAST_SHARPEN_MODEL` — editorial polish, per-item rewrites and
                             categorization. Used by `sharpen_notes.py` and
                             `enrich_terminology.py`. Default: a larger model
                             with `think=False` for short, sharp outputs.

And one endpoint:

- `PODCAST_OLLAMA_URL`    — the Ollama HTTP endpoint. Point at a remote
                             Ollama on your LAN if you don't want the heavy
                             models locally.

Two speed knobs:

- `PODCAST_LLM_CONCURRENCY` — how many per-item calls (sharpen, enrich) run
                             at once. Default 4. Local Ollama only runs as
                             many as `OLLAMA_NUM_PARALLEL` allows and queues
                             the rest, so a higher number is harmless there.
- `PODCAST_OLLAMA_KEEP_ALIVE` — how long Ollama keeps a model loaded after a
                             call. Default 30m, so no step pays a cold load.

Override via env vars. Context-window numbers are plain Python constants
below — edit if you swap models. There is no Anthropic backend by design.

Precedence: CLI flag > env var > constant default.
"""
from __future__ import annotations

import os
from pathlib import Path


def skill_roots() -> tuple[Path, ...]:
    home = Path.home()
    return tuple(home / root for root in (
        ".agents/skills", ".claude/skills", ".codex/skills", ".gemini/config/skills",
    ))


def resolve_render_as_html(explicit: Path | None = None) -> Path:
    """Locate the delegated renderer for installed skills and sibling checkouts."""
    skill = Path(__file__).resolve().parents[1]
    override = os.environ.get("RENDER_AS_HTML_DIR", "").strip()
    candidates = [explicit, Path(override) if override else None]
    candidates.extend(root / "render-as-html" for root in (*skill_roots(), skill.parent, skill.parent.parent))
    for candidate in candidates:
        if candidate is not None:
            path = candidate.expanduser()
            if (path / "bin" / "render-podcast").is_file():
                return path.resolve()
    raise RuntimeError(
        "render-as-html is required. Set RENDER_AS_HTML_DIR to its checkout or install it with:\n"
        "git clone https://github.com/twidtwid/render-as-html ~/.agents/skills/render-as-html"
    )


def _env_str(key: str, default: str) -> str:
    return (os.environ.get(key) or "").strip() or default


def _env_int(key: str, default: int) -> int:
    try:
        return max(1, int((os.environ.get(key) or "").strip()))
    except ValueError:
        return default


# ── User-facing knobs (env-overridable) ───────────────────────────────
OLLAMA_URL: str = _env_str("PODCAST_OLLAMA_URL", "http://localhost:11434/api/chat")
DRAFT_MODEL: str = _env_str("PODCAST_DRAFT_MODEL", "gemma4:e4b-nvfp4")
SHARPEN_MODEL: str = _env_str("PODCAST_SHARPEN_MODEL", "qwen3.6:35B-a3b-nvfp4")
LLM_CONCURRENCY: int = _env_int("PODCAST_LLM_CONCURRENCY", 4)
OLLAMA_KEEP_ALIVE: str = _env_str("PODCAST_OLLAMA_KEEP_ALIVE", "30m")


# ── Sub-stages share models with their parent role ─────────────────────
TERMINOLOGY_MODEL: str = DRAFT_MODEL       # bulk enumeration
ENRICH_MODEL: str = SHARPEN_MODEL          # per-item categorization


# ── Context windows — tuned to the default models. Edit if you swap. ──
DRAFT_NUM_CTX: int = 65536
TERMINOLOGY_NUM_CTX: int = 65536
SHARPEN_NUM_CTX: int = 8192
# Kept equal to SHARPEN_NUM_CTX: both steps use the sharpen model, and Ollama
# reloads a model whenever num_ctx changes between calls.
ENRICH_NUM_CTX: int = SHARPEN_NUM_CTX


def print_config() -> None:
    print("podcast-transformer pipeline configuration")
    print(f"  PODCAST_OLLAMA_URL    = {OLLAMA_URL}")
    print(f"  PODCAST_DRAFT_MODEL   = {DRAFT_MODEL}        (used by draft + terminology)")
    print(f"  PODCAST_SHARPEN_MODEL = {SHARPEN_MODEL}  (used by sharpen + enrich)")
    print(f"  PODCAST_LLM_CONCURRENCY   = {LLM_CONCURRENCY}")
    print(f"  PODCAST_OLLAMA_KEEP_ALIVE = {OLLAMA_KEEP_ALIVE}")


if __name__ == "__main__":
    print_config()
