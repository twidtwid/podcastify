# Changelog

## 1.1.0 - 2026-12-03

Entity links

- Optional enrichment keys: `EXA_API_KEY` finds the Wikipedia, official or profile page for people, companies, products and books, with a one-line bio per person; `FIRECRAWL_API_KEY` adds X handles that Firecrawl Alexandria confirms by name and current employer. Wikidata supplies X handles for anyone with a Wikipedia page. No confirmed handle, no X link.
- Fixes "Apple" linking to the fruit: the keyless Wikipedia exact-title fallback now runs for people only.
- Entity names are corrected from their encyclopedia title ("Alexander Wang" becomes Alexandr Wang); speakers are never renamed.
- The build warns when links are thin, and fails below 75% coverage when Exa is configured.

New inputs

- Adds the `omny` provider: any `omny.fm/shows/<show>/<episode>` page. Uses the publisher's own transcript with speaker turns and per-turn timestamps, the clip's title, date, duration and show notes. A leading run of network-ident stingers is dropped.
- Adds the `apple_podcasts` provider: an Apple Podcasts episode URL (`…?i=<episode id>`) is routed through the episode's audio enclosure to a supported host (today: Omny). An unsupported host fails with a message that names it. A show URL without `?i=` is rejected before any fetch.
- Adds the Ground Truths (Eric Topol) provider.
- Machine transcripts with `Speaker 1:` labels: after the real names are mapped, one-word backchannels from an unmapped label fold into the turn before them, and a leftover credits voice is labelled `Announcer`. `transcript_lint` accepts numbered labels.

Models

- One client for every model call (`llm_client.py`): Ollama local, Ollama Cloud, and OpenRouter by model name (`openrouter:<vendor>/<model>`, needs `OPENROUTER_API_KEY`). Token counts and cost for paid calls go to `working/_llm_usage.jsonl`.
- **Removes the Anthropic API path** (`--draft-backend api`, `--use-api`, the `claude-haiku-4-5` default fallback). The pipeline is local/free by design; a test fails if an Anthropic call comes back.
- Fixes sharpening silently doing nothing on Ollama Cloud: `gemma4:31b-cloud` wraps its JSON in a code fence, every rewrite was rejected and the draft text shipped unsharpened. Fences are now stripped in the client.
- Thinking is switched off for every step. `gemma4:e4b-nvfp4` thinks by default and could spend a whole output budget before writing any JSON.
- A truncated reply or an empty reply now fails the step with a clear message instead of writing half an answer. The draft step checks that the transcript fits the local context before it calls the model.

Speed

- After the cheap parsing steps, the notes, terminology and chapter work run side by side, and per-item sharpen/enrich calls run concurrently (`PODCAST_LLM_CONCURRENCY`, default 4). `--sequential` restores one-at-a-time.
- Local models are warmed during parsing and kept loaded between steps (`PODCAST_OLLAMA_KEEP_ALIVE`); steps that share a model now share its context size, so Ollama does not reload it.
- Step timing is logged in-process (two fewer subprocesses per step).

Pages

- Phone layout: the briefing leads with the thesis and takeaways, with host/guest cards after them; the transcript's chapter list is a closed drawer above the text instead of a full screen of links; the top bar no longer overlaps its tabs.
- Readability: darker secondary text in both themes, balanced headings, a calmer title size, larger evidence text, visible keyboard focus.
- Generated chapters take their times from the transcript's own timestamps when it has them, instead of the model's guessed minute marks.
- `add_illo.py` stores the picture in `source/` and the renderer inlines it, so it survives every re-render. `--remove` takes it out.
- Links are rendered only for `http(s)` URLs. The sidecar never records an absolute input path. With no `PODCAST_PUBLIC_BASE_URL`, pages carry no `localhost` URL.
- `?theme=dark` / `?theme=light` on either page sets the theme for that view.

Housekeeping

- `requirements-dev.txt` pins Pillow and pytest. `extract_one.py` runs from any working directory; SKILL.md shows the path-robust invocation.
- Library index: fixes double-escaped titles, an unescaped date line, and a crash on numeric episode numbers.

## 1.0.4 - 2026-05-24

- Adds the `youtube_captions` provider — yt-dlp-powered fallback for episodes whose publisher isn't directly supported and for fresh tim.blog episodes before the transcript page is posted. Includes anonymous SPEAKER_NN turns so `resolve_speaker_aliases` can map participants downstream, HH:MM:SS chapter formatting past the one-hour mark, fallbacks across `/opt/homebrew/bin`, `/usr/local/bin`, `~/homebrew/bin`, and `~/.local/bin` when yt-dlp isn't on PATH, and a `_clean_youtube_vtt` that preserves non-adjacent repeated utterances instead of globally deduping.
- Adds the `article_youtube_captions` provider kind — an article page (canonical URL, title, metadata) routed through YouTube auto-captions for the transcript. First implementation: NBIM's "In Good Company" series.
- Hardens `url_ingest`: `select_transcript_link` now returns `None` when the best candidate's score is negative (fail-loud for fresh tim.blog episodes), and `title_strip_prefix` is symmetric to the existing `title_strip_suffix` so per-episode transcript pages with prepended boilerplate strip cleanly.
- Hardens `resolve_speaker_aliases`: pre-alias originals are snapshotted under `working/_pre_alias/` so a re-run with `--skip-fetch` can recover from a wrong first mapping. Generic-shape labels (`SPEAKER_00`, etc.) returned by a non-compliant `resolve_speakers` are filtered out before reaching the alias step.
- Hardens `populate_terminology`: `_cap_terms` now enforces `MAX_TERMS=35` even when url-bearing entries alone exceed the cap.
- Adds a one-shot `python3 podcast-transformer/scripts/podcast_build.py export-json <slug>` for JSON-only handoff to an external renderer.
- Adds `transcript.turns.json` to YouTube-ingested bundles so downstream speaker resolution actually has structured turns to relabel.

## 1.0.3 - 2026-05-21

- Adds direct URL-ingest support for the Dwarkesh Podcast (dwarkesh.com), which runs on Substack under a custom domain and routes through the shared `substack` provider kind.
- Adds `resolve_speaker_aliases.py`: maps anonymous `SPEAKER_NN` diarization labels to real participant names when a Substack post ships without a `speaker_map`. A no-op for providers whose transcripts already carry named speakers.
- Hardens `populate_terminology.py`: caps the entity list at 35, salvages a truncated terminology array instead of hard-failing, and never drops publisher-linked entries when trimming.
- The briefing's right-hand sidebar can now be collapsed via a topbar toggle; the preference persists per reader.

## 1.0.2 - 2026-05-14

- Adds direct URL-ingest support for Conversations with Tyler.
- Preserves publisher canonical URLs from URL-ingest bundles when platform links such as YouTube or Apple Podcasts are also present.
- Allows normal WordPress pages with form-related JavaScript noscript warnings through the fetch guard.

## 1.0.1 - 2026-05-14

Patch release for the main library index.

- Extracts FoundMyFitness publish dates from `episode_date` blocks such as `Posted on March 24th 2026`.
- Also recognizes common meta and JSON-LD publish-date fields during URL ingest.
- Ensures FoundMyFitness dates flow into `_source_input.txt`, sidecar metadata, package JSON, and `podcast-output/index.html`.

## 1.0 - 2026-05-14

First stable release of the URL-first podcast artifact pipeline.

- Supports direct ingest for Lenny's Newsletter/Substack, The New Yorker Radio Hour, FoundMyFitness, 99% Invisible, and The Tim Ferriss Show.
- Produces a self-contained briefing, annotated transcript, renderer package JSON, verified transcript Markdown, and metadata sidecar for each episode.
- Uses structured transcript turns when provider ingest can produce them, with text parsing fallback for local transcripts.
- Renders transcript speaker labels only on speaker change.
- Validates rendered artifacts, notes, transcript shape, sidecar metadata, chapter anchors, and known renderer regressions.
- Tracks unclear transcript markers through `verification.uncertain_spans` with marker-text coverage checks.
- Retains local Ollama as the default drafting and enrichment backend, with API fallback available by flag.
