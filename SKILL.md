---
name: podcastextract
version: 2.0.0
description: Turn a podcast episode URL or resource text file into a self-contained research package — verified transcript, sidecar with chapters and entity terminology, and two rendered HTML artifacts (a briefing and an annotated transcript). Use when the user invokes "/podcastextract <url-or-path>", asks in words to use the podcastextract skill on a podcast URL or file, drops a podcast resource file, or asks to "extract", "process", "build a briefing for", or "make HTML pages from" a podcast episode. Requires the sibling skill render-as-html, which renders the pages. Out of scope: transcribing raw audio (the user must supply a transcript or a publisher URL the pipeline can scrape), hand-authoring per-episode HTML (re-render via the pipeline), or publishing outputs to external services.
---

# podcastextract

Turn one supported episode URL or resource text file into a research package the user can read in five minutes and reference forever. The HTML pages are the artifact, not a preview of a different canonical document. Runs fully local via Ollama by default; Ollama Cloud and OpenRouter are opt-in by model name. The scripts are stdlib-only Python and run from any working directory.

This skill works in any agent that reads `SKILL.md` skills (Claude Code, Codex, Cursor, OpenCode, Antigravity and others). It does the content work and writes `episode.package.json`. The sibling skill [render-as-html](https://github.com/twidtwid/render-as-html) renders the two pages, the hero illustration and the social card, and lints the HTML. **render-as-html is required.**

## When to invoke

- User types `/podcastextract <url-or-path>`.
- User asks in words to use the `podcastextract` skill on a podcast URL or file path.
- User drops a path to a `.txt` containing a canonical URL + show notes + chapter timeline and asks to extract / process / build / render.
- User says "make a briefing for this podcast" / "build me HTML for the Eric Ries episode" / "run the podcast pipeline on this".

Do not invoke when:
- The user wants to transcribe raw audio. Ask them to drop a transcript first (or a publisher URL that has one).
- The user wants per-episode HTML hand-edits. The renderer is the source of truth — re-run instead.
- The user is asking general questions about an episode they want to discuss. This skill writes files; it doesn't summarize in chat.

## Input

Preferred input is a supported publisher episode URL:

- Lenny's Newsletter/Substack
- The New Yorker Radio Hour
- FoundMyFitness
- 99% Invisible
- The Tim Ferriss Show
- Conversations with Tyler
- Dwarkesh Podcast
- Ground Truths (Eric Topol)
- Omny-hosted shows (`omny.fm/shows/<show>/<episode>`) — the publisher's own transcript with speaker turns and timestamps
- Apple Podcasts episode URLs (`podcasts.apple.com/…?i=<episode id>`) — routed through the episode's audio enclosure to a supported host (today: Omny). Any other host fails with a message that names the host and asks for a transcript file. A show URL without `?i=` is rejected.
- NBIM's "In Good Company" — article page + YouTube auto-captions (`article_youtube_captions`)
- Generic YouTube fallback — any youtube.com / youtu.be URL routed through yt-dlp auto-captions (`youtube_captions`)

Supported providers are declared as one JSON file per host under `podcast-transformer/providers/`. Add a new host by contributing one small manifest file there, then add fixture coverage in `tests/fixtures/url_ingest/`.

Local resource files are still supported. The resource file should contain (in any order):

- A **canonical URL** for the episode.
- A **chapter timeline** — markdown bullets like `(00:00) Introduction` or `- [00:02:26] Topic`.
- A **show-notes link list** — `• Label: https://...` lines for canonical entity URLs (people, books, companies).
- Anything else is ignored.

If the transcript itself is pasted into the resource file, the pipeline detects it and skips the scrape. If URL ingest creates `source/transcript.turns.json`, the renderer uses those structured turns before falling back to text speaker-line parsing.

Machine transcripts (Omny, unnamed Substack) arrive as `Speaker 1:` / `Speaker 2:`. `resolve_speaker_aliases.py` maps those labels to the real names, folds stray one-word backchannels into the turn before them, and labels a leftover credits voice `Announcer`. Check the transcript's speaker list in the scorecard: a remaining `Speaker N` means a real voice was not identified.

## Prerequisites

Every command below uses the skill's own directory, so it works from any working directory. Set `PODCASTEXTRACT_DIR` to the directory this `SKILL.md` is in, or let the loop find it:

```bash
for d in "$PODCASTEXTRACT_DIR" ~/.agents/skills/podcastextract ~/.claude/skills/podcastextract \
         ~/.codex/skills/podcastextract ~/.gemini/config/skills/podcastextract; do
  [ -n "$d" ] && [ -f "$d/SKILL.md" ] && SKILL_DIR="$d" && break
done
PE="$SKILL_DIR/podcast-transformer/scripts"
```

Run the scripts with Python 3.10 or newer: `python3 "$PE/extract_one.py" …` or `uv run --python 3.12 python "$PE/extract_one.py" …`. Nothing needs to be installed with pip. Output goes to `$SKILL_DIR/podcast-output/` unless `PODCAST_OUTPUT_ROOT` or `--out-root` says otherwise.

Before running, confirm:

1. **Ollama is running** with the two default models pulled:
   ```bash
   ollama list | grep -E "gemma4:e4b-nvfp4|qwen3.6:35B-a3b-nvfp4"
   ```
   If either is missing, ask the user to `ollama pull <model>` and try again, or run on Ollama Cloud (see Configuration). Don't try to install for them.

2. **render-as-html is installed.** The build looks in `RENDER_AS_HTML_DIR` first, then `~/.agents/skills/render-as-html`, `~/.claude/skills/render-as-html`, `~/.codex/skills/render-as-html`, `~/.gemini/config/skills/render-as-html`, then a `render-as-html` directory beside this skill:
   ```bash
   for d in "$RENDER_AS_HTML_DIR" ~/.agents/skills/render-as-html ~/.claude/skills/render-as-html \
            ~/.codex/skills/render-as-html ~/.gemini/config/skills/render-as-html \
            "$SKILL_DIR/render-as-html" "$SKILL_DIR/../render-as-html"; do
     [ -n "$d" ] && [ -f "$d/bin/render-podcast" ] && echo "render-as-html: $d" && break
   done
   ```
   No output means it is missing. Ask the user to clone `https://github.com/twidtwid/render-as-html` beside this skill, or to set `RENDER_AS_HTML_DIR`. The pages need nothing more. The HTML lint needs Node.js 22 or newer; the social card needs Node.js and Chrome or Chromium. Without them the build skips that step and warns.

3. **The input is usable**:
   - URLs must be from a supported publisher page.
   - Local resource files must exist at the path the user gave.

If any check fails, surface the specific failure with the fix command. Do not proceed.

## Output

One episode directory at `podcast-output/<slug>/` containing:

```
final/
  podcast-at-a-glance.html       the briefing: thesis, takeaways, claims, entity inspector
  annotated-transcript.html      the transcript: chapter rail, in-text search, speaker filter
  podcast-at-a-glance.og.png     the social card (1200×630)
  episode.package.json           single source of truth for both pages
  metadata.sidecar.json          audit trail + verified terminology
  transcript.verified.md         markdown transcript
source/                          inputs + intermediate LLM drafts
working/                         scratch (timestamps, anchor logs)
```

The slug is derived automatically from the URL + guest name (e.g. `lenny-ries-incorruptible`). `podcast-output/index.html` is regenerated to list every episode in the library.

## The bar (run before reporting "done")

Every successful run must satisfy:

- All 6 deliverables present in `final/`. A missing social card with a `WARN: OG card skipped` line means Node.js or Chrome is absent: report it, don't hide it.
- All validators report no failures (warnings tolerated):
  - `sidecar.py validate --strict`
  - `transcript_lint.py`
  - `notes_lint.py`
  - `podcast_build.py validate` (which also runs render-as-html's `scripts/lint-artifact.mjs` on both pages; skipped with a warning when Node.js is absent)
- Any unclear transcript markers are either absent or matched by sidecar `verification.uncertain_spans` entries. Coverage is by marker text, not by count.
- `episode.notes.json` has **8 claims** and **8 takeaways** (8±1 acceptable; under 6 means the draft model regressed — re-run).
- Every chapter in the chapter rail anchors to a distinct turn, OR the duplicate-anchor warnings are accepted as "long-answer artifacts" (one Eric-Ries-style monologue covers 3+ chapters).
- Every entity in the inspector has a real category (`person | company | organization | product | book | concept | quote`). Anything stuck in `concept` with empty notes is a categorization failure — run `enrich_terminology.py` explicitly.
- Spot-check: open the briefing in a browser and look for slop. The validator catches the known patterns but a human read still wins.

## Pipeline

`extract_one.py` runs these steps as instrumented subprocess calls. Don't reimplement any of them in-loop. After step 5 the work splits into three chains that run side by side, because they write different files: notes (6-8), terminology (9-11, then entity link lookups) and a chapter draft (only when the publisher gave no chapter list). `--sequential` runs them one after another.

| # | Step                              | Kind   | What it does                                                          |
|--:|-----------------------------------|--------|-----------------------------------------------------------------------|
|  0 | `url_ingest.py`                   | code   | For supported URLs, fetch page/transcript and create the local source package. |
|  1 | `parse_source.py`                 | code   | URL ranking, chapter extraction, host/guest/title heuristics, link list. |
|  2 | `fetch_transcript` fallback       | code   | Advanced fallback only when no transcript was prepared. |
|  3 | `convert_transcript.py`           | code   | Substack timestamp+name+body blocks → `Speaker: text` canonical form. |
|  4 | `resolve_speakers.py`             | LLM    | Host + guests from the title and opening turns. Skipped when the source already names them. |
|  5 | `resolve_speaker_aliases.py`      | LLM    | Only for `Speaker N` / `SPEAKER_NN` transcripts: map labels to names, settle leftovers. |
|  6 | `sidecar.py init`, `sidecar_chapters.py` | code | Bootstrap `metadata.sidecar.json`; fill `episode.chapters` from the parsed timeline. |
|  7 | `draft_notes.py`                  | LLM    | Bulk draft of `episode.notes.json` (bottom_line, takeaways, claims). Retries once if takeaways < 6. |
|  8 | `sharpen_notes.py`                | LLM    | Per-item topic + takeaway rewrite, calls run concurrently. Each call sees one item only so it can't drift off-subject. |
|  9 | `anchor_chapters_proportional.py` | code   | `chapter_queries` via within-turn proportional offsets (no dup-collisions). |
| 10 | `populate_terminology.py`         | LLM    | Enumerate ~25-35 entities (people / orgs / books / concepts).         |
| 11 | `merge_terminology_urls.py`, `enrich_terminology.py`, `resolve_terminology_urls.py` | code + LLM | Attach show-notes URLs, describe bare entries, then resolve entity links: Exa search scored for Wikipedia, official and profile pages (news headlines rejected), X handles from Wikidata, or from Firecrawl Alexandria when it matches the person by name and current employer (`FIRECRAWL_API_KEY`); no confirmed handle means no X link. One-line bios for people. All of it is optional: without `EXA_API_KEY` it falls back to Wikipedia exact-title for people only, and the build warns that links are thin. |
| 12 | `generate_chapters.py`            | LLM    | Only when the publisher gave no chapters: 8-12 boundaries. Times come from the transcript's own timestamps when it has them. |
| 13 | `podcast_build.py all`            | code   | Merge generated uncertainty spans and write `episode.package.json`. Hand it to render-as-html: `bin/render-podcast` renders both pages and embeds the hero illo, `bin/og-card.mjs --inject` draws `podcast-at-a-glance.og.png` and adds the image tags to the briefing. Then run the validators, which include `scripts/lint-artifact.mjs` on both pages, and regenerate the library index. |

Measured wall-clock, one 57-minute episode (11,700 words, Omny transcript, three speakers), Mac Studio, 2026-12-03:

| Backend | Models | Time | Cost |
|---|---|--:|--:|
| Ollama Cloud | `gemma4:31b-cloud` for both roles | **11 s** (20 s with `--sequential`) | subscription |
| Ollama local, models loaded | `gemma4:e4b-nvfp4` + `qwen3.6:35B-a3b-nvfp4` (defaults) | **55 s** (about 80 s with `--sequential`) | free |
| Ollama local, cold start | same | about 90 s | free |
| OpenRouter | `deepseek/deepseek-v4.1-flash-1017` for both roles | 37 s | about $0.011 |

Time grows with transcript length; a 1h40m episode on local models takes roughly twice the local figures. The draft call dominates every run.

## Process

What the agent does when invoked:

1. **Resolve `$ARGUMENTS` to a URL or absolute path.** If empty, ask the user for the episode URL or resource file.
2. **Run prerequisite checks** (see Prerequisites above). Stop with a specific fix if anything fails.
3. **Run the pipeline:**
   ```bash
   python3 "$PE/extract_one.py" "$INPUT"
   ```
4. **Read the scorecard** from stderr (or `podcast-output/<slug>/working/_pipeline_metrics.jsonl` for the detailed split; `working/_llm_usage.jsonl` holds token counts and cost when a paid backend ran).
5. **Validate the bar** (see The bar above). If any check fails, report which step failed and stop. Don't paper over it.
6. **Report back briefly:**
   - Path to the briefing HTML (`podcast-output/<slug>/final/podcast-at-a-glance.html`)
   - Wall-clock total
   - Validator status (one line)
   - Counts: takeaways / claims / terminology entries

Keep the report short. The artifact is the deliverable, not the chat message.

## Add an illustration (illo) — standard finishing move

After the briefing builds, add one editorial illo illustration to it. This reliably makes the
briefing feel hand-made and is the default finish unless the user says no.

```bash
python3 "$PE/add_illo.py" <episode-dir> \
  --prompt-file scene.txt --caption "…" --credit "illo · riso"
# or use an image you already rendered:
python3 "$PE/add_illo.py" <episode-dir> --image scene.png --caption "…"
# take it out again:
python3 "$PE/add_illo.py" <episode-dir> --remove
```

- **Survives re-renders.** The image is saved as `source/illo-hero.jpg` with `source/illo.json`
  (caption, credit). Each build passes it to render-as-html, which embeds it as a data-URI
  image in the briefing and uses it on the social card. The briefing stays one portable file and
  every later `podcast_build.py all` keeps the picture. Run the
  script again only to replace the picture. (A full pipeline re-run wipes the episode
  directory unless you pass `--keep-existing`.)
- **Make the scene load-bearing and on-thesis** — the mascot *performs* the episode's core idea
  (e.g. Founder Mode → the mascot down inside the company's machine working the gears while a
  clipboard-manager stands disconnected outside).
- **Pick a character that fits the episode.** Blot (illo's default ink-drop mascot) is the neutral
  pick for business/tech/general episodes; topic packs when they fit; **Cadence is the
  fitness/health coach — only for wellness episodes.** When given `--prompt` or `--prompt-file`,
  `add_illo.py` invokes the sibling `illo` skill's engine to generate the art; with `--image`, it
  converts and attaches an existing file.

### Publish the bundle (report-portal, optional)

Only for users who have the separate `report-portal` skill. Set `RP` to its script:

```bash
RP="<skills dir>/report-portal/bin/report-portal.py"
"$RP" add <…/final> --symlink-dir <slug> --entry podcast-at-a-glance.html \
  --kind podcast --title "…" --overwrite
# The portal server refuses any path through a symlink, so swap the link
# for a real copy of the bundle before you share the internal URL:
unlink ~/Reports/<slug> && cp -R <…/final> ~/Reports/<slug>
"$RP" publish <slug>      # only when a public link is wanted
```

`add --symlink-dir … --entry …` registers the bundle (both tabs and the social card),
but it leaves a symlink under `~/Reports/`, and the portal server answers 404 for symlinked
directories. Replace the link with a real directory as shown. The copy does not follow later
edits: after a re-render, copy `final/` again (and re-run `publish` to refresh a public copy).
Publishing a single file breaks the transcript cross-link.

## Recovery

- **Draft has <6 takeaways or <6 claims** → re-run `draft_notes.py --force` once. The model is stochastic and occasionally produces thin output.
- **Draft step 500s at exactly `2m0s` / wedges on a long transcript** (check `~/.ollama/logs/server.log` for `500 | 2m0s | POST /api/chat` and `n_ctx_seq = 16384`) → **context-window starvation.** The transcript is ~25k tokens but the draft model was served from an instance another consumer already loaded at a *small* context (e.g. 16384); Ollama reuses that resident instance and ignores our `num_ctx: 65536`, so the prompt overflows. NOT a GPU/RAM problem (diagnose with the log, not by guessing), NOT the model/quant. **Fix → run the LLM steps on Ollama Cloud** (full context, no local contention, no Anthropic): `PODCAST_DRAFT_MODEL=gemma4:31b-cloud PODCAST_SHARPEN_MODEL=gemma4:31b-cloud`. Verify cloud signin with `ollama list | grep cloud`.
- **Cloud model returns empty content / "No JSON object found in model output"** → you picked a *reasoning* cloud model (e.g. `deepseek-v4-pro:cloud`, `deepseek-v4-flash:cloud`). They dump output into a `thinking` field and leave `content` empty under the grammar-constrained `format:"json"` step. **Use a non-reasoning model — `gemma4:31b-cloud` (the pipeline's native family) honors `format:"json"`.**
- **Ollama call timed out** → check `ollama ps` for stuck loads; restart `ollama serve` only if truly hung. Prefer the Ollama Cloud fallback above over a local restart. Never fail over to the Anthropic API.
- **"reply was cut off" / "transcript does not fit"** → the model's context or output budget is too small for this episode. Use a larger-context model (`gemma4:31b-cloud`). The step fails on purpose instead of writing half an answer.
- **Local run is slow or models keep reloading** → the three chains ask for two different local models at once. Pass `--sequential`, or set both model variables to the same model.
- **Apple Podcasts URL fails with "hosted on <host>"** → that publisher has no provider yet. Find the episode on the publisher's own site (a supported provider) or give a transcript file.
- **URL ingest reports unsupported domain** → ask the user for a local resource file or transcript and continue with the file-based workflow.
- **URL ingest found metadata but no transcript** → ask the user for the transcript text/file, or use a rendered-DOM fallback only if the user wants to debug that provider.
- **Direct HTTP misses rendered transcript content** → prefer a rendered-DOM fallback in this order: Chrome headless `--dump-dom`, local Playwright, Browserless `/smart-scrape` if `BROWSERLESS_TOKEN` is available, Browserless BrowserQL for selector or network-response capture, Firecrawl scrape if `FIRECRAWL_API_KEY` is available, Browser Use Cloud CDP if `BROWSER_USE_API_KEY` is available, then `browse-cli` for users who already have it configured.
- **`browse-cli` returned <1000 bytes** → the user probably isn't signed into the publisher site in their default browser. Tell them to open the URL in Chrome and confirm the transcript loads, then retry.
- **JSON parse error in a model output** → `draft_notes.extract_json` already attempts a repair for the common "missing `}` before `]`" case. If repair fails, the raw output is saved to `working/_*_draft_raw.txt` for inspection.
- **"render-as-html not found"** → clone it beside this skill or set `RENDER_AS_HTML_DIR` (see Prerequisites). The package is already written; `podcast_build.py all <episode-dir>` finishes the run once the renderer is there.
- **HTML lint fails** → `scripts/lint-artifact.mjs` in render-as-html names the rule. If the cause is the data (an empty field, a bad URL), fix the notes or sidecar and rebuild. If the cause is the page itself, fix it in render-as-html. Don't suppress the check.
- **Social card missing (`WARN: OG card skipped`)** → `bin/og-card.mjs` needs Node.js and Chrome or Chromium. Install them, or set `OG_CARD_CHROME` to the browser binary, and rebuild.

## Anti-patterns

- **Don't echo the transcript back through a `Write` call.** The user already has the bytes; URL ingest or local files should create `source/user-provided-transcript.txt`. Echoing a 100KB transcript through tool input takes minutes and bloats the conversation.
- **Don't hand-author per-episode HTML.** The pages come from render-as-html's `podcast` shape. Change the renderer there and re-run.
- **Don't add a renderer back into this repository.** No templates, CSS, page JavaScript or image drawing here. This skill ends at `episode.package.json`.
- **Don't second-guess user-provided inputs.** A user transcript means skip transcription. User-supplied speaker names mean don't re-verify against voice characteristics. User `episode.notes.json` means trust its claims.
- **⛔ Never fail over to the Anthropic API.** This pipeline is deliberately local/free and has no Anthropic backend (the old `--draft-backend api` flag was removed in 2026-12). When a local model fails, swap the *model* (or use **Ollama Cloud**, e.g. `gemma4:31b-cloud`). Do not even ask; cloud-Ollama is the sanctioned recovery.
- **Don't extend the pipeline in-loop.** New behavior belongs in a new script wired into `extract_one.py`, not in inline shell commands the user has to repeat next time.

## Configuration

Defaults work out of the box. Every knob is an environment variable.

| Env var                  | Default                     | Notes                                              |
|--------------------------|-----------------------------|----------------------------------------------------|
| `PODCAST_DRAFT_MODEL`    | `gemma4:e4b-nvfp4`          | Bulk drafting, entity enumeration, speakers, chapters. |
| `PODCAST_SHARPEN_MODEL`  | `qwen3.6:35B-a3b-nvfp4`     | Per-item rewrites + entity categorization.         |
| `PODCAST_OLLAMA_URL`     | `http://localhost:11434/api/chat` | Point at a remote Ollama if you don't want both models locally. |
| `PODCAST_LLM_CONCURRENCY` | `4`                        | Per-item sharpen/enrich calls that run at once.    |
| `PODCAST_OLLAMA_KEEP_ALIVE` | `30m`                    | How long Ollama keeps a model loaded after a call. |
| `PODCAST_SEQUENTIAL`     | unset                       | `1` = run the three chains one after another (same as `--sequential`). |
| `PODCAST_OUTPUT_ROOT`    | `<skill dir>/podcast-output` | Where episode packages and the library index go.  |
| `RENDER_AS_HTML_DIR`     | auto-discovered             | Path to the render-as-html checkout. Checked before the skills directories. |
| `EXA_API_KEY`            | unset                       | Optional. Richer entity links and bios. When set, the build fails below 75% link coverage (a broken lookup). Never write it into a file in this repo. |
| `FIRECRAWL_API_KEY`      | unset                       | Optional. Confirmed X handles for people via Alexandria (name + current employer). |
| `OPENROUTER_API_KEY`     | unset                       | Read only when a model name starts with `openrouter:`. Never write it into a file in this repo. |

Dump the active config any time:

```bash
python3 "$PE/extract_one.py" --show-config /dev/null
```

### Backends

The backend comes from the model name. All calls go through `llm_client.py`.

1. **Ollama local (default).** Free, private. Needs both models pulled.
2. **Ollama Cloud — the sanctioned fallback** when a local model fails (timeout, context starvation, thin output), and the fastest route:
   ```bash
   PODCAST_DRAFT_MODEL="gemma4:31b-cloud" PODCAST_SHARPEN_MODEL="gemma4:31b-cloud" \
     python3 "$PE/extract_one.py" "<url>"
   ```
   Cloud models route through the signed-in local daemon (`ollama list | grep cloud`), give full context, and cost nothing beyond the subscription. Use a **non-reasoning** model: `gemma4:31b-cloud` works; `deepseek-v4-*` reasoning models on Ollama Cloud return empty `content` under `format:"json"`.
3. **OpenRouter — opt-in, paid per token.** Write the model as `openrouter:<vendor>/<model>` with a dated id, and export `OPENROUTER_API_KEY` (`OPENROUTER_BASE_URL` is optional):
   ```bash
   PODCAST_DRAFT_MODEL="openrouter:deepseek/deepseek-v4.1-flash-1017" \
   PODCAST_SHARPEN_MODEL="openrouter:deepseek/deepseek-v4.1-flash-1017" \
     python3 "$PE/extract_one.py" "<url>"
   ```
   The run's token counts and cost land in `working/_llm_usage.jsonl`. On the test episode `deepseek-v4.1-flash-1017` wrote the most specific notes of any backend (evidence quotes the speakers directly, and the quotes checked out against the transcript) for about one cent, at three times the cloud-gemma time. `deepseek/deepseek-v4-pro-0813` does not work here: it keeps reasoning and the draft is cut off at the token cap.

Use OpenRouter only when the user asks for it or already runs with these variables set. To recover from a local failure, use Ollama Cloud. There is no Anthropic backend.

## Where to find code + design docs

- `podcast-transformer/scripts/` — every step in the pipeline as a standalone script
- `podcast-transformer/scripts/pipeline_config.py` — config knobs in one file
- `podcast-transformer/providers/` — one JSON manifest per supported host
- `podcast-transformer/references/` — design principles, schema contracts, the render-as-html handoff, verification workflow
- `AGENTS.md` — rules for changing this repository; `llms.txt` and `llms-full.txt` — generated maps for LLMs (`scripts/sync_docs.py`)
- render-as-html: `bin/render-podcast`, `bin/og-card.mjs`, `scripts/lint-artifact.mjs`, `references/shapes/podcast.md` — everything about the pages themselves
