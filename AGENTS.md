# AGENTS.md

Rules for coding agents that change this repository. To *run* the skill, read [`SKILL.md`](SKILL.md) instead.

podcastify (skill name `podcastextract`) turns a podcast episode into `episode.package.json`. The sibling skill [render-as-html](https://github.com/twidtwid/render-as-html) turns that package into the pages.

## Repo map

| Path | What it holds |
|---|---|
| `SKILL.md` | The runtime contract: triggers, prerequisites, pipeline, quality bar, recovery |
| `README.md`, `CHANGELOG.md` | Human overview and release notes |
| `llms.txt`, `llms-full.txt` | **Generated.** Maps for LLMs. Never edit by hand |
| `podcast-transformer/scripts/` | One standard-library Python script per pipeline step. `extract_one.py` runs them in order |
| `podcast-transformer/scripts/podcast_build.py` | Builds and validates the package, then calls render-as-html |
| `podcast-transformer/scripts/llm_client.py` | The only place a model is called |
| `podcast-transformer/scripts/sync_docs.py` | Generates `llms.txt` and `llms-full.txt` |
| `podcast-transformer/providers/*.json` | One manifest per supported host |
| `podcast-transformer/references/` | Schemas and design rules |
| `tests/`, `tests/fixtures/url_ingest/` | pytest suite and one fixture directory per provider |
| `podcast-output/` | Generated episodes. Git-ignored. Never commit it |

## The render-as-html boundary

This repository ends at `final/episode.package.json` (`schema_version: "podcast-transformer/package-v1"`).

- render-as-html owns everything a reader sees: `bin/render-podcast` (both pages and the embedded hero illo), `bin/og-card.mjs` (`podcast-at-a-glance.og.png`) and `scripts/lint-artifact.mjs` (HTML lint).
- `podcast_build.py` calls those tools as subprocesses. `resolve_render_as_html()` in `pipeline_config.py` finds the checkout: `RENDER_AS_HTML_DIR`, then `~/.agents/skills`, `~/.claude/skills`, `~/.codex/skills`, `~/.gemini/config/skills`, then beside this checkout.
- Do not add templates, CSS, page JavaScript, image drawing or Pillow here. A page change is a pull request to render-as-html.
- A new package field is a contract change. Update `references/html-artifacts.md`, and get the renderer and its public allow-list (`contracts/podcast-public.json`) changed in render-as-html.

## Single sources of truth

| Fact | Lives in | Derived copies |
|---|---|---|
| Supported hosts | `podcast-transformer/providers/*.json` | provider lists in `llms.txt`; the prose lists in README and SKILL.md (update by hand) |
| How to run the skill | `SKILL.md` | `llms-full.txt` |
| Config defaults | `podcast-transformer/scripts/pipeline_config.py` | tables in README and SKILL.md |
| Package and notes shape | `podcast-transformer/references/*.md` | `llms-full.txt` |
| LLM maps | `sync_docs.py` | `llms.txt`, `llms-full.txt` |

After you edit SKILL.md, AGENTS.md, README.md, a reference doc or a provider manifest:

```bash
python3 podcast-transformer/scripts/sync_docs.py --write
```

## Test commands

Run the full suite before every commit. Point it at a render-as-html checkout:

```bash
RENDER_AS_HTML_DIR=<path to render-as-html> \
  uv run --isolated --python 3.12 --with pytest==9.2.0 python -m pytest tests/ -q
```

Docs only:

```bash
python3 podcast-transformer/scripts/sync_docs.py --check
uv run --isolated --python 3.12 --with pytest==9.2.0 python -m pytest tests/test_llms_docs.py -q
```

Speed and contract check with no model calls:

```bash
uv run python podcast-transformer/scripts/perf_harness.py --check
```

Tests never call a model or the network. Provider tests read `tests/fixtures/url_ingest/<provider>/`.

## Invariants

- **No Anthropic backend.** Model calls go to Ollama (local or Cloud) or, by explicit model name, OpenRouter. Do not add an Anthropic SDK, endpoint, key or fallback. A test fails if one appears.
- **Standard library only** in `podcast-transformer/scripts/`. `pytest` is the single dev dependency. `yt-dlp` is an optional external binary.
- **All model calls go through `llm_client.py`.** Thinking is off. A truncated or empty reply fails the step.
- **New behavior is a new script** wired into `extract_one.py`, with a test. Do not hide steps in shell snippets.
- **A new provider** is one manifest, one fixture directory and one test. Use the smallest existing `kind`.
- **Never invent a link.** An entity with no confirmed URL or X handle gets none.
- **Validators fail loudly.** Do not weaken `sidecar.py validate`, `transcript_lint.py`, `notes_lint.py`, `podcast_build.py validate` or the HTML lint to make a run pass.

## Public-repo privacy rules

This repository is public. Before every commit, check the diff for:

- **Personal paths:** no absolute home-directory path that names a user. Write `~/…`, `<skill dir>` or a variable.
- **Hostnames and networks:** no machine names, `.local` or tailnet names, private IP addresses or internal URLs. `localhost` in a documented default is fine.
- **Secrets:** no API keys, tokens or cookies, real or sample. Name the environment variable (`EXA_API_KEY`) and stop. Never write a key into a file.
- **Publisher content:** no transcripts or generated episodes. Fixtures hold the smallest page fragment that tests a parser.
- **People:** no private details about the maintainer or users.

The docs test scans the generated files for absolute user paths and secret-shaped strings. It does not scan your other changes; you do.

## Style

Plain, short sentences. Say what a thing does. No marketing words. Keep `AGENTS.md` under 1,500 tokens.
