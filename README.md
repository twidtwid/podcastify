# podcastify

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Platform: macOS](https://img.shields.io/badge/platform-macOS-lightgrey.svg)](#install)
[![Release: 2.0.0](https://img.shields.io/badge/release-2.0.0-brightgreen.svg)](CHANGELOG.md)

Turn a podcast episode into two HTML pages you can keep: a one-page **briefing** for a reader who is not going to listen, and an **annotated transcript** with a chapter rail and in-text search.

One command. One to two minutes for an hour-long episode on local models. Local by default, with no cloud API cost.

```
/podcastextract https://www.lennysnewsletter.com/p/how-to-build-a-company-that-withstands
```

podcastify is an agent skill named `podcastextract`. It works with any agent that reads `SKILL.md` skills: Claude Code, Codex, Cursor, OpenCode, Antigravity and others. You can also run it as a plain command-line tool.

## What you get

Two self-contained HTML files per episode. They need no build step and load nothing from the network.

| File | Purpose |
|---|---|
| `podcast-at-a-glance.html` | The briefing: episode hero, thesis, 8 takeaways, 8 claims with evidence, and an entity inspector with canonical links |
| `annotated-transcript.html` | The reading view: chapter rail, search with previous and next, speaker filter |
| `podcast-at-a-glance.og.png` | A 1200×630 social card for link previews |

Episode packages land under `podcast-output/`. That directory is not committed, because transcripts and show artifacts may not be redistributable.

## What changed in 2.0

podcastify 2.0 does the content work and hands the pages to a sibling skill, [render-as-html](https://github.com/twidtwid/render-as-html). **render-as-html is now required.**

- podcastify ingests the episode, drafts and sharpens the notes, resolves entities and writes `episode.package.json`.
- render-as-html renders both pages from that package (`bin/render-podcast`), embeds the hero illustration, draws the social card (`bin/og-card.mjs`) and lints the result (`scripts/lint-artifact.mjs`).

The bundled HTML templates, CSS, JavaScript and the Pillow card drawer are gone. The core pipeline is Python standard library, Ollama and render-as-html. See [`CHANGELOG.md`](CHANGELOG.md) for the full list.

## Known limitations

- **URL ingest is publisher-specific.** Supported publisher pages can be passed directly. For other publishers, use a local resource file with a transcript, or put the transcript at `source/user-provided-transcript.txt` and run with `--skip-fetch`.
- **Raw audio is not part of `/podcastextract`.** The optional audio requirements file lists the pieces for local transcription and diarization, but the main pipeline expects text.
- **The default local models are large.** The two Ollama pulls are about 30 GB combined. Point `PODCAST_OLLAMA_URL` at a remote Ollama host, or use Ollama Cloud, if you do not want them on your laptop.

## How it works

1. **Ingest** a supported episode URL, or parse a resource file (canonical URL, chapter timeline, show-notes links).
2. **Fetch or use** the transcript: provider pages, transcript links, inline transcript sections, structured turn bundles, or a file you supply.
3. **Draft** the bottom line, takeaways and claims with a local Ollama call.
4. **Sharpen** each claim topic and takeaway with a second local call on a larger model.
5. **Enumerate and enrich** the entities (people, companies, books, concepts) with a category and a one-line note.
6. **Package** everything as `final/episode.package.json` and validate the data.
7. **Render** through render-as-html: both pages, the hero illustration, the social card and the HTML lint.

The skill contract (when it triggers, input format, output, the quality bar) is in [`SKILL.md`](SKILL.md).

## Install

Clone both skills into the same skills directory. The directory name must be `podcastextract` for the skill to register.

```bash
# Universal location, read by most agents
mkdir -p ~/.agents/skills
git clone https://github.com/twidtwid/podcastify ~/.agents/skills/podcastextract
git clone https://github.com/twidtwid/render-as-html ~/.agents/skills/render-as-html
```

If your agent reads its own directory, use that path for both clones:

| Agent | Skills directory |
|---|---|
| Any `SKILL.md` agent (Cursor, OpenCode and others) | `~/.agents/skills/` |
| Claude Code | `~/.claude/skills/` |
| Codex | `~/.codex/skills/` |
| Antigravity | `~/.gemini/config/skills/` |

### Requirements

- **Python 3.10 or newer.** The core pipeline uses the standard library only (no `pip install` required; `add_illo.py --image` uses `sips` on macOS or optional `pillow` on Linux).
- **[Ollama](https://ollama.com)** with two models pulled (about 30 GB combined):
  ```bash
  brew install ollama && ollama serve     # leave running in a separate terminal
  ollama pull gemma4:e4b-nvfp4
  ollama pull qwen3.6:35B-a3b-nvfp4
  ```
- **[render-as-html](https://github.com/twidtwid/render-as-html)** 3.0 or newer. The pages need nothing more. The HTML lint needs Node.js 22 or newer, and the social card needs Node.js plus Chrome or Chromium. Without them the build still finishes: it skips that step and prints a warning.

podcastify finds render-as-html in this order:

1. `RENDER_AS_HTML_DIR`, when set. Use it for a checkout in any other place.
2. `~/.agents/skills/render-as-html`
3. `~/.claude/skills/render-as-html`
4. `~/.codex/skills/render-as-html`
5. `~/.gemini/config/skills/render-as-html`
6. A `render-as-html` directory beside this checkout

If none exists, the build stops and prints the clone command.

`yt-dlp` is needed only for the YouTube caption providers. `pytest` is needed only to run the tests:

```bash
RENDER_AS_HTML_DIR=~/.agents/skills/render-as-html \
  uv run --isolated --python 3.12 --with pytest==9.2.0 python -m pytest tests/ -q
```

### Optional: raw-audio dependencies (experimental)

The core pipeline expects a transcript on disk. To experiment with local transcription and diarization outside the main path, install the audio extras:

```bash
brew install ffmpeg
pip install -r requirements-audio.txt
```

That gives you `mlx-whisper` for transcription and `pyannote.audio` for diarization. See [`requirements-audio.txt`](requirements-audio.txt) for HuggingFace auth setup and known limits.

## Use

In an agent with slash commands:

```
/podcastextract https://www.lennysnewsletter.com/p/how-to-build-a-company-that-withstands
```

In any other agent, ask in words:

```
Use the podcastextract skill on https://www.lennysnewsletter.com/p/how-to-build-a-company-that-withstands
```

From a terminal, run the orchestrator from the directory you cloned into:

```bash
python3 ~/.agents/skills/podcastextract/podcast-transformer/scripts/extract_one.py \
    "https://www.lennysnewsletter.com/p/how-to-build-a-company-that-withstands"
```

Output lands in `podcast-output/<slug>/final/`:

| File | Purpose |
|---|---|
| `podcast-at-a-glance.html` | Reader-facing briefing |
| `annotated-transcript.html` | Reader-facing transcript |
| `podcast-at-a-glance.og.png` | Social card |
| `episode.package.json` | The data both pages are rendered from |
| `metadata.sidecar.json` | Audit trail, chapters, terminology, uncertainty notes |
| `transcript.verified.md` | Markdown transcript used by the validators |

### Supported publishers

Pass the episode URL directly for these:

- Lenny's Newsletter and other Substack shows
- The New Yorker Radio Hour
- FoundMyFitness
- 99% Invisible
- The Tim Ferriss Show
- Conversations with Tyler
- Dwarkesh Podcast
- Ground Truths (Eric Topol)
- Omny-hosted shows (`omny.fm/shows/…`), with the publisher's speaker turns and timestamps
- Apple Podcasts episode URLs (`podcasts.apple.com/…?i=…`), routed to the episode's real host when that host is supported (today: Omny)
- NBIM's "In Good Company": article page plus YouTube auto-captions
- Any `youtube.com` or `youtu.be` URL, through yt-dlp auto-captions

Each provider is one JSON file under [`podcast-transformer/providers/`](podcast-transformer/providers/). A new site is usually one small manifest plus fixture coverage.

Local files still work when a page cannot be fetched, or when you want to supply a hand-checked transcript. The resource file holds the episode's canonical URL and its show notes (chapter timeline and link list). If the transcript is pasted into the same file, the pipeline finds it and skips the fetch.

### Metadata overrides

When the pipeline cannot work out the metadata (an unsupported publisher, no host or guest in the show notes), pass it:

```bash
python3 ... extract_one.py /path/to/resource.txt \
    --slug new-yorker-altman-trust \
    --title "Sam Altman's Trust Issues at OpenAI" \
    --published-at 2026-04-10 \
    --duration-seconds 3257 \
    --host "David Remnick" \
    --guest "Ronan Farrow" --guest "Andrew Marantz"
```

### Package only

To stop before rendering and hand the data to another tool:

```bash
python3 podcast-transformer/scripts/podcast_build.py export-json podcast-output/<slug>
```

This writes `final/episode.package.json` and prints its path. The package carries `schema_version: "podcast-transformer/package-v1"`. render-as-html reads the same file.

### Hero illustration

`add_illo.py` attaches one editorial illustration to an episode. The image is stored in `source/`. On each build it is passed to render-as-html, which embeds it in the briefing as a data URI and uses it on the social card. See [`SKILL.md`](SKILL.md) for the commands.

### Performance harness

A repeatable speed and contract check that does not call Ollama:

```bash
uv run python podcast-transformer/scripts/perf_harness.py --check
```

### Rendered page fallback

URL ingest does not need a browser. If a supported page builds its transcript with JavaScript or blocks direct HTTP, use a rendered-DOM fallback:

1. Chrome headless `--dump-dom`, when Chrome is installed.
2. Local Playwright DOM capture, when more page control is needed.
3. Browserless `/smart-scrape`, when `BROWSERLESS_TOKEN` is set.
4. Firecrawl scrape, when `FIRECRAWL_API_KEY` is set.
5. Browser Use Cloud CDP, when `BROWSER_USE_API_KEY` is set.
6. `browse-cli`, if you already have it configured.

These are fallbacks, not install requirements.

## Configure

Defaults work out of the box. Every knob is an environment variable.

| Env var | Default | Used by |
|---|---|---|
| `RENDER_AS_HTML_DIR` | auto-discovered | path to the render-as-html checkout (see [Requirements](#requirements)) |
| `PODCAST_DRAFT_MODEL` | `gemma4:e4b-nvfp4` | bulk drafting and entity enumeration |
| `PODCAST_SHARPEN_MODEL` | `qwen3.6:35B-a3b-nvfp4` | per-item rewrites and entity categorization |
| `PODCAST_OLLAMA_URL` | `http://localhost:11434/api/chat` | Ollama endpoint; point it at another host if you do not want both models locally |
| `PODCAST_OUTPUT_ROOT` | `<repo>/podcast-output` | where episode packages and the library `index.html` are written (`--out-root` overrides it) |
| `PODCAST_LLM_CONCURRENCY` | `4` | how many per-item model calls (sharpen, enrich) run at once |
| `PODCAST_OLLAMA_KEEP_ALIVE` | `30m` | how long Ollama keeps a model loaded after a call |
| `PODCAST_SEQUENTIAL` | unset | `1` runs the notes, terminology and chapter chains one after another (same as `--sequential`) |
| `OPENROUTER_API_KEY` | unset | read only when a model name starts with `openrouter:` |
| `EXA_API_KEY` | unset | optional: richer entity links (see below) |
| `FIRECRAWL_API_KEY` | unset | optional: confirmed X handles for people (see below); also a rendered-page fallback |

Print the active configuration at any time:

```bash
python3 podcast-transformer/scripts/extract_one.py --show-config /dev/null
```

### Optional: richer entity links

People, companies, products and books in the briefing link out when a source confirms who they are. With no keys, that source is Wikipedia, for people only. An exact-title guess is not safe for companies ("Apple" is the fruit). Add one or both keys for more:

- **`EXA_API_KEY`** ([exa.ai](https://exa.ai)): finds the Wikipedia, official or profile page for every person, company, product and book, adds a one-line bio for each person, and fixes transcript misspellings ("Alexander Wang" becomes Alexandr Wang). A news article that only mentions a name is never used as its link.
- **`FIRECRAWL_API_KEY`** ([Firecrawl Alexandria](https://alexandria.firecrawl.dev)): finds a person's X handle by matching name and current employer. A company's account is never taken as the person's.

X handles also come from Wikidata, free, for anyone with a Wikipedia page. No confirmed handle means no X link, because a guessed one is worse than none. Without the keys the build still succeeds and warns that links are thin. With `EXA_API_KEY` set, the build fails if fewer than 75% of these entities get a link, because that means a lookup broke. A typical episode costs a few cents in Exa searches. Alexandria misses are free.

### Other model backends

No local GPU, or a local model that fails on a long episode: run the model steps on Ollama Cloud (`PODCAST_DRAFT_MODEL=gemma4:31b-cloud PODCAST_SHARPEN_MODEL=gemma4:31b-cloud`, needs `ollama signin`) or on OpenRouter (`openrouter:<vendor>/<model>` with `OPENROUTER_API_KEY` set). [`SKILL.md`](SKILL.md) has measured times, cost and the trade-offs. There is no Anthropic backend, and a test keeps it that way.

## For agents & LLMs

Start with the file that matches your job. Every link below is plain text or JSON.

| File | Read it when |
|---|---|
| [`llms.txt`](llms.txt) | You want a short map of the repository with direct links to every source file below |
| [`llms-full.txt`](llms-full.txt) | You want everything in one fetch: `SKILL.md`, `AGENTS.md`, this README and all reference docs |
| [`SKILL.md`](SKILL.md) | You are running the skill: triggers, prerequisites, pipeline, quality bar, recovery |
| [`AGENTS.md`](AGENTS.md) | You are changing this repository: map, test commands, invariants, privacy rules |
| [`podcast-transformer/providers/*.json`](podcast-transformer/providers/) | You need the supported hosts, or you are adding one |

`llms.txt` and `llms-full.txt` are generated. After you edit a source doc or a provider manifest, run:

```bash
python3 podcast-transformer/scripts/sync_docs.py --write
```

`sync_docs.py --check` fails when the generated files are out of date, and the test suite runs it.

## Get help

- Bugs, feature requests, install problems: [open an issue](https://github.com/twidtwid/podcastify/issues)
- Page layout, theme or social card: those belong to [render-as-html](https://github.com/twidtwid/render-as-html/issues)
- Data contracts and design rules: [`SKILL.md`](SKILL.md) and the docs under [`podcast-transformer/references/`](podcast-transformer/references/)

Maintained by Todd. Contributions and worked-example reports are welcome.

## Contributing

PRs welcome. The pipeline is a chain of small scripts under [`podcast-transformer/scripts/`](podcast-transformer/scripts/). Each one is standard-library Python with a clear input and output. Read [`AGENTS.md`](AGENTS.md) first. Useful additions, most wanted first:

1. **More publisher providers.** Add one JSON file under [`podcast-transformer/providers/`](podcast-transformer/providers/) for each new host. Use the smallest provider kind and hints that work for that site, and add a fixture.
2. **Publisher coverage reports.** Notes from episodes on other publishers show the pipeline new edge cases, without committing transcripts.
3. **Page improvements.** Layout, accessibility and print changes go to render-as-html's `podcast` shape.

## Credits

- Editorial mascot illustrations & character system: [illo](https://github.com/tmchow/illo-skill) ([illo-skill.com](https://illo-skill.com)) by Trevin Chow
- Briefing, transcript, and social card rendering: [render-as-html](https://github.com/twidtwid/render-as-html)

## License

[MIT](LICENSE).
