# HTML artifacts: the render-as-html handoff

podcastify does not render HTML. It writes `final/episode.package.json` and hands that file to the sibling skill [render-as-html](https://github.com/twidtwid/render-as-html), which owns the pages, the hero illustration, the social card and the HTML lint.

Companion docs:
- [design-principles.md](design-principles.md): the content rules this pipeline enforces, and the visual rules the renderer follows.
- [notes-schema.md](notes-schema.md): the data contract for the notes that feed the package.
- render-as-html `references/shapes/podcast.md`: the layout contract for both pages. That file wins on any layout question.

## Who does what

| Step | Owner | Tool |
|---|---|---|
| Ingest, transcript, notes, entities, chapters | podcastify | `scripts/extract_one.py` and the scripts it runs |
| Build and validate the package | podcastify | `scripts/podcast_build.py` |
| Render the two pages | render-as-html | `bin/render-podcast` |
| Embed the hero illustration | render-as-html | `bin/render-podcast`, from the package's `illo` field |
| Draw the social card | render-as-html | `bin/og-card.mjs` |
| Lint the HTML | render-as-html | `scripts/lint-artifact.mjs` |
| Library index, data validators | podcastify | `scripts/build_index.py`, `sidecar.py`, `transcript_lint.py`, `notes_lint.py` |

`podcast_build.py` runs the render-as-html tools as subprocesses, with `render-podcast --replace` so a rebuild overwrites the pages. Hand edits to a page do not survive a rebuild. Nothing in this repository writes HTML for an episode, draws an image, or carries CSS or page JavaScript.

## Finding render-as-html

`resolve_render_as_html()` in `scripts/pipeline_config.py` uses `RENDER_AS_HTML_DIR` when it is set. Otherwise it takes the first of these that holds `bin/render-podcast`:

1. `~/.agents/skills/render-as-html`
2. `~/.claude/skills/render-as-html`
3. `~/.codex/skills/render-as-html`
4. `~/.gemini/config/skills/render-as-html`
5. a `render-as-html` directory beside this checkout

If none exists, the build stops and prints the clone command.

| Tool | Needs | When it is missing |
|---|---|---|
| `bin/render-podcast` | the Python that runs the build | the build fails |
| `bin/og-card.mjs` | Node.js 22 or newer, Chrome or Chromium (`OG_CARD_CHROME` names the binary) | the card is skipped with a warning |
| `scripts/lint-artifact.mjs` | Node.js 22 or newer | the lint is skipped with a warning |

## The package

`final/episode.package.json` is the only thing the renderer reads. It declares `schema_version: "podcast-transformer/package-v1"`. The renderer uses these fields and ignores any it does not know:

- `episode.{title, short_title, podcast_title, episode_number, episode_url, description, published_at, duration_seconds, hosts, guests}`
- `bottom_line`, `built_for`, `takeaways[]`, `claims[]{topic, claim, evidence}`
- `terms[]{term, name, category, confidence, notes, url}`
- `chapters[]{anchor_id, timestamp, title, turn_index, turn_id}`
- `turns[]{speaker, text, id, timestamp, word_count}`
- `links[]` or `read_next[]` with `{url, label, note}`
- `illo{src, caption, credit}`, optional. `src` is an inline `data:image/jpeg`, `png` or `webp` URI. `add_illo.py` stores the picture in `source/`. The build adds it to the copy of the package it gives the renderer; `final/episode.package.json` on disk stays without it.

A term with no `url` renders as plain text. Never invent a URL to fill the field.

For the package alone, with no pages:

```bash
python3 podcast-transformer/scripts/podcast_build.py export-json podcast-output/<slug>
```

## What comes back

Three files in `final/`, beside the package:

| File | What it is |
|---|---|
| `podcast-at-a-glance.html` | The briefing. Replaces the podcast for a reader who will not listen. |
| `annotated-transcript.html` | The verbatim conversation with chapter navigation. |
| `podcast-at-a-glance.og.png` | The 1200×630 social card. `og-card.mjs --inject` adds the image tags to the briefing. |

Both pages are self-contained: styles and scripts are inline, and nothing loads from the network. Both embed the same package JSON in `<script type="application/json" id="episode-data">`. They link to each other through the folder tabs in the top bar, so keep the two files in one directory.

### Briefing

Three zones on a wide screen, one column on a phone:

- **Left:** the episode hero (title, one-sentence summary, date and length) and the host and guest cards.
- **Center:** the thesis from `bottom_line`, the numbered takeaways in one column, then one card per claim with its topic, body and evidence line. The hero illustration sits here when the package has one.
- **Right:** the entity inspector. Terms are grouped as People, Organizations, Concepts, Tools, and Books and articles, followed by the read-next links.

### Transcript

- A chapter rail on the left with a timestamp and a title per chapter. The current chapter is marked as the reader scrolls.
- The turns on the right. A speaker label shows only when the speaker changes.
- Search across turn text, with a match count and previous and next. Matches are marked in place; nothing is hidden.
- Speaker chips, when there are two or more speakers, to show one speaker's turns.

### Shared

- The same top bar on both pages: brand, folder tabs, a toggle that hides the side panel, and a theme switch (Auto, Light, Dark).
- Copy-as-prompt buttons on claims and turns.
- Print and reduced-motion rules, and visible keyboard focus.

## Strict monotonic chapter anchoring

`build_chapters()` in `scripts/podcast_build.py` makes each chapter anchor to a turn after the previous chapter's anchor. Two chapters cannot share a `turn_id`, because the second would have no content under it. If chapter queries give duplicate anchors, the cursor moves forward one turn. The better fix is more specific `chapter_queries`.

## Do not ask for these back

These were removed on purpose. Do not add package fields for them, and do not ask the renderer for them without a design discussion:

- **Topic lenses:** chips that did not filter anything.
- **Conversation arc or chapter map:** a plot of chapters over time. It decorated the page and repeated the listening experience.
- **Stat tiles:** counts of chapters, takeaways, claims and terms. They measure the artifact, not the episode.
- **Speaker share:** a bar chart of words per speaker. It is recording metadata.
- **A card of "open" buttons:** the folder tabs and the read-next list already do this.
- **Left-edge accent bars** on cards or quotes.
- **A "built for" callout card:** the field stays in the notes, but no page shows it.

## Changing the pages

A layout, style, theme, card or lint change is a render-as-html change. Make it there, in `bin/render-podcast`, `bin/og-card.mjs` or the `podcast` shape reference, and run that repository's checks. Then rebuild an episode here:

```bash
python3 podcast-transformer/scripts/podcast_build.py all podcast-output/<slug>
```

A content change (what a claim says, which entities appear, where a chapter starts) is a podcastify change. Fix the step that produced the data and rebuild.

## Provenance

The pages summarize sources, but `metadata.sidecar.json` is the audit trail. Put a short evidence label in `claims[].evidence` for a source-backed claim. Put a canonical URL in `verification.terminology[].url` and the inspector links the term's name.
