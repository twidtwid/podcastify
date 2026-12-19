from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "podcast-transformer" / "scripts"
PODCAST_BUILD = SCRIPTS_DIR / "podcast_build.py"


def load_podcast_build():
    spec = importlib.util.spec_from_file_location("podcast_build", PODCAST_BUILD)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {PODCAST_BUILD}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SpeakerVisibilityTests(unittest.TestCase):
    def _write_minimal_sidecar(self, ep: Path) -> None:
        (ep / "source").mkdir(parents=True, exist_ok=True)
        (ep / "final").mkdir(parents=True, exist_ok=True)
        (ep / "source" / "episode.notes.json").write_text("{}\n", encoding="utf-8")
        sidecar = {
            "episode": {
                "title": "How to build a company",
                "podcast_title": "Lenny's Podcast",
                "hosts": ["Lenny Rachitsky"],
                "guests": ["Eric Ries"],
                "duration_seconds": 300,
                "chapters": [],
            },
            "verification": {"terminology": []},
        }
        (ep / "final" / "metadata.sidecar.json").write_text(
            json.dumps(sidecar),
            encoding="utf-8",
        )

    def test_package_marks_speaker_label_only_on_speaker_change(self) -> None:
        podcast_build = load_podcast_build()
        transcript = (
            "Lenny Rachitsky: Eric, welcome.\n"
            "Lenny Rachitsky: I want to start with the long arc.\n"
            "Eric Ries: Thanks for having me.\n"
            "Eric Ries: The first thing I learned was patience.\n"
            "Lenny Rachitsky: That connects to durable companies.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_sidecar(ep)
            (ep / "source" / "user-provided-transcript.txt").write_text(
                transcript,
                encoding="utf-8",
            )

            package = podcast_build.build_package(ep)

        self.assertEqual(
            [(t["speaker"], t["show_speaker"]) for t in package["turns"]],
            [
                ("Lenny Rachitsky", True),
                ("Lenny Rachitsky", False),
                ("Eric Ries", True),
                ("Eric Ries", False),
                ("Lenny Rachitsky", True),
            ],
        )

    def test_package_prefers_structured_turns_over_text_regex_parsing(self) -> None:
        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_sidecar(ep)
            (ep / "source" / "user-provided-transcript.txt").write_text(
                "Reference Title: This line looks like a speaker but is not dialogue.\n"
                "Lenny Rachitsky: Text fallback should not be used.\n",
                encoding="utf-8",
            )
            (ep / "source" / "transcript.turns.json").write_text(
                json.dumps(
                    [
                        {"speaker": "Lenny Rachitsky", "text": "Eric, welcome."},
                        {"speaker": "Eric Ries", "text": "Thanks for having me."},
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            package = podcast_build.build_package(ep)

        self.assertEqual(
            [(t["speaker"], t["text"]) for t in package["turns"]],
            [
                ("Lenny Rachitsky", "Eric, welcome."),
                ("Eric Ries", "Thanks for having me."),
            ],
        )

    def test_malformed_structured_turns_fall_back_to_text_transcript(self) -> None:
        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_sidecar(ep)
            (ep / "source" / "user-provided-transcript.txt").write_text(
                "Lenny Rachitsky: Text fallback should be used.\n"
                "Eric Ries: The structured turns file is corrupt.\n",
                encoding="utf-8",
            )
            (ep / "source" / "transcript.turns.json").write_text(
                "{not valid json",
                encoding="utf-8",
            )

            package = podcast_build.build_package(ep)

        self.assertEqual(
            [(t["speaker"], t["text"]) for t in package["turns"]],
            [
                ("Lenny Rachitsky", "Text fallback should be used."),
                ("Eric Ries", "The structured turns file is corrupt."),
            ],
        )

    def test_sync_uncertain_spans_merges_with_existing_manual_spans(self) -> None:
        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_sidecar(ep)
            sidecar_path = ep / "final" / "metadata.sidecar.json"
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
            sidecar["verification"]["uncertain_spans"] = [
                {
                    "timestamp": "00:01:00",
                    "speaker": "Lenny Rachitsky",
                    "text": "[unclear company name]",
                    "reason": "Manual review note.",
                    "resolution_needed": "Check audio.",
                }
            ]
            sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
            package = {
                "turns": [
                    {
                        "speaker": "Lenny Rachitsky",
                        "text": "This already has [unclear company name].",
                    },
                    {
                        "speaker": "Eric Ries",
                        "text": "This adds [inaudible 00:03:14] from the transcript.",
                    },
                ]
            }

            podcast_build.sync_uncertain_spans(ep, package)

            updated = json.loads(sidecar_path.read_text(encoding="utf-8"))
        spans = updated["verification"]["uncertain_spans"]
        self.assertEqual([span["text"] for span in spans], ["[unclear company name]", "[inaudible 00:03:14]"])

    def test_transcript_renderer_suppresses_repeated_speaker_labels(self) -> None:
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build.shutil, "which", return_value=None):
            ep = Path(tmp)
            self._write_minimal_sidecar(ep)
            (ep / "source/user-provided-transcript.txt").write_text(
                "Lenny Rachitsky: Welcome.\nLenny Rachitsky: One more thing.\n"
            )
            build.render_artifacts(ep, build.build_package(ep))
            page = (ep / "final/annotated-transcript.html").read_text()
            self.assertIn('<div class="speaker continued">Lenny Rachitsky</div>', page)
            self.assertIn(".speaker.continued { display: none;", page)


class TemplateHardeningTests(unittest.TestCase):
    def test_delegate_escapes_title_and_preserves_literal_tokens(self):
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build.shutil, "which", return_value=None):
            ep = Path(tmp)
            JsonExportTests()._write_minimal_episode(ep)
            package = build.build_package(ep)
            title = "</title><script>alert(1)</script>{{DATA_JSON}}"
            package["episode"].update(title=title, short_title=title, marker="UNIQUE_DATA_MARKER")
            build.render_artifacts(ep, package)
            for name in build.REQUIRED_HTML_PRIMITIVES:
                text = (ep / "final" / name).read_text()
                self.assertNotIn("<script>alert(1)</script>", text)
                self.assertIn("&lt;script&gt;", text)
                self.assertEqual(text.count("UNIQUE_DATA_MARKER"), 1)
                self.assertIn("{{DATA_JSON}}", text)

    def test_parallel_json_writes_and_failed_swap(self):
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "package.json"
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda n: build.write_json(target, {"n": n}), range(40)))
            before = target.read_bytes()
            self.assertIn(json.loads(before)["n"], range(40))
            with mock.patch.object(build.os, "replace", side_effect=OSError("test failure")):
                with self.assertRaises(OSError):
                    build.write_json(target, {"n": 42})
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_write_json_is_atomic_and_leaves_no_tmp(self) -> None:
        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "out.json"
            podcast_build.write_json(target, {"a": 1})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": 1})
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

    def test_resolve_transcript_path_warns_on_derived_output_fallback(self) -> None:
        import io
        import contextlib

        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            (ep / "final").mkdir(parents=True, exist_ok=True)
            (ep / "final" / "transcript.verified.md").write_text("x", encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                resolved = podcast_build.resolve_transcript_path(ep, {})
            self.assertEqual(resolved, ep / "final" / "transcript.verified.md")
            self.assertIn("WARN", stderr.getvalue())
            self.assertIn("prior output", stderr.getvalue())


class JsonExportTests(unittest.TestCase):
    def _write_minimal_episode(self, ep: Path) -> None:
        SpeakerVisibilityTests()._write_minimal_sidecar(ep)
        (ep / "source" / "user-provided-transcript.txt").write_text(
            "Lenny Rachitsky: Eric, welcome.\n"
            "Eric Ries: Thanks for having me.\n",
            encoding="utf-8",
        )

    def test_export_json_writes_package_and_skips_html_render(self) -> None:
        import contextlib
        import io

        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_episode(ep)
            stdout = io.StringIO()

            with contextlib.redirect_stdout(stdout):
                rc = podcast_build.main(["export-json", str(ep)])

            package_path = ep / "final" / "episode.package.json"
            self.assertEqual(rc, 0)
            self.assertEqual(Path(stdout.getvalue().strip()).resolve(), package_path.resolve())
            self.assertTrue(package_path.is_file())
            self.assertFalse((ep / "final" / "podcast-at-a-glance.html").exists())
            self.assertFalse((ep / "final" / "annotated-transcript.html").exists())
            package = json.loads(package_path.read_text(encoding="utf-8"))
            self.assertEqual(package["schema_version"], "podcast-transformer/package-v1")

    def test_rendered_artifacts_follow_html_source_document_contract(self) -> None:
        podcast_build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp)
            self._write_minimal_episode(ep)
            package = podcast_build.build_package(ep)

            podcast_build.render_artifacts(ep, package)

            self.assertEqual(podcast_build.validate_artifacts(ep), 0)
            for name in ("podcast-at-a-glance.html", "annotated-transcript.html"):
                html = (ep / "final" / name).read_text(encoding="utf-8")
                self.assertIn('data-shape="podcast"', html)
                self.assertEqual(json.loads(podcast_build.EPISODE_DATA.search(html)[1]), package)
                self.assertIn('<link rel="icon" href="data:,">', html)
                self.assertIn('type="application/json" id="episode-data"', html)
                self.assertIn('aria-current="page"', html)
                self.assertNotIn('role="tablist"', html)
                self.assertNotIn('role="tab"', html)
                self.assertNotIn("aria-selected", html)

    def test_missing_renderer_has_install_hint_and_export_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ep = root / "episode"
            self._write_minimal_episode(ep)
            scripts = root / "repo/podcast-transformer/scripts"
            scripts.mkdir(parents=True)
            for name in ("pipeline_config.py", "podcast_build.py"):
                shutil.copyfile(SCRIPTS_DIR / name, scripts / name)
            env = dict(os.environ, HOME=str(root), RENDER_AS_HTML_DIR=str(root / "missing"))
            cli = [sys.executable, str(scripts / "podcast_build.py")]
            subprocess.run([*cli, "export-json", ep], env=env, check=True)
            result = subprocess.run([*cli, "render", ep], env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("git clone https://github.com/twidtwid/render-as-html ~/.agents/skills/render-as-html",
                          result.stderr)
            self.assertIn("RENDER_AS_HTML_DIR", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse((ep / "final/podcast-at-a-glance.html").exists())

    def test_resolution_order(self):
        load_podcast_build()
        import pipeline_config as cfg
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "repo/podcast-transformer/scripts/pipeline_config.py"
            with mock.patch.object(cfg, "__file__", str(script)), mock.patch.dict(
                os.environ, HOME=str(root), RENDER_AS_HTML_DIR=str(root / "override")
            ):
                explicit = root / "explicit"
                candidates = [explicit, root / "override",
                              *(root / host / "render-as-html" for host in (
                                  ".agents/skills", ".claude/skills", ".codex/skills", ".gemini/config/skills")),
                              root / "repo/render-as-html", root / "render-as-html"]
                for path in reversed(candidates):
                    (path / "bin").mkdir(parents=True)
                    (path / "bin/render-podcast").touch()
                    self.assertEqual(cfg.resolve_render_as_html(explicit), path.resolve())

    def test_bad_package_or_changed_page_fails_validation_without_node(self):
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build.shutil, "which", return_value=None):
            ep = Path(tmp)
            self._write_minimal_episode(ep)
            pkg = build.build_package(ep)
            build.render_artifacts(ep, pkg)
            self.assertEqual(build.validate_artifacts(ep), 0)
            target = ep / "final/episode.package.json"
            chapter = {"anchor_id": "a", "turn_id": pkg["turns"][0]["id"]}
            for invalid in ({}, {"turns": []}, {"chapters": [chapter, chapter]},
                            {"chapters": [dict(chapter, turn_id="absent")]}, {"terms": [None]}):
                build.write_json(target, {**pkg, **invalid} if invalid else {})
                self.assertEqual(build.validate_artifacts(ep), 1)
            build.write_json(target, pkg)
            page = ep / "final/annotated-transcript.html"
            before = page.read_text()
            for old, new in [('data-shape="podcast"', ''), ('id="t-search"', ''),
                             ('aria-current="page"', 'role="tab"'), ('id="episode-data"', 'id="other"'),
                             ('</body>', '<img src="//example.org/pixel"></body>'),
                             ('</body>', 'Topic Lenses</body>'),
                             ('"episode_dir":', '"changed":')]:
                page.write_text(before.replace(old, new))
                self.assertEqual(build.validate_artifacts(ep), 1, old)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for delegated lint")
    def test_missing_chrome_is_optional_but_node_lint_failure_is_fatal(self):
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp) / "episode"
            self._write_minimal_episode(ep)
            run = subprocess.run([sys.executable, PODCAST_BUILD, "render", ep, "--only", "transcript"],
                                 env=dict(os.environ, OG_CARD_CHROME=str(ep / "absent")),
                                 text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("OG card skipped", run.stderr)
            self.assertIn("Chrome", run.stderr)
            self.assertEqual(build.validate_artifacts(ep), 0)
            page = ep / "final/podcast-at-a-glance.html"
            page.write_text(page.read_text().replace("</body>", '<a href="#no-such-anchor">bad</a></body>'))
            self.assertEqual(build.validate_artifacts(ep), 1)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for OG injection")
    def test_og_cli_injects_the_briefing_card(self):
        # Exercise the real sibling CLI with just the browser capture replaced.
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp) / "episode"
            self._write_minimal_episode(ep)
            browser = ep / "test-browser"
            browser.write_text(
                "#!/usr/bin/env node\n"
                "const dst = process.argv.find(a => a.startsWith('--screenshot=')).slice(13);\n"
                "const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';\n"
                "require('node:fs').writeFileSync(dst, Buffer.from(png, 'base64'));\n"
            )
            browser.chmod(0o700)
            with mock.patch.dict(os.environ, OG_CARD_CHROME=str(browser)):
                build.render_artifacts(ep, build.build_package(ep))
            card = ep / "final/podcast-at-a-glance.og.png"
            self.assertTrue(card.read_bytes().startswith(b"\x89PNG"))
            html = (ep / "final/podcast-at-a-glance.html").read_text()
            self.assertIn(f'property="og:image" content="{card.name}"', html)
            self.assertIn('name="og-card-source" content="sha256:', html)
            self.assertEqual(build.validate_artifacts(ep), 0)

            # A subsequent render where OG capture is skipped must clear the stale card.
            with mock.patch.dict(os.environ, OG_CARD_CHROME=str(ep / "absent")):
                build.render_artifacts(ep, build.build_package(ep))
            self.assertFalse(card.exists())

    def test_prose_with_banned_words_or_aria_text_and_solo_episode_pass_validation(self) -> None:
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp) / "solo-ep"
            self._write_minimal_episode(ep)
            pkg = build.build_package(ep)
            # Solo episode: one speaker only + prose quoting CSS/ARIA/banned labels.
            pkg["episode"]["title"] = "Built for speed: CSS overflow: auto"
            pkg["episode"]["guests"] = []
            for turn in pkg["turns"]:
                turn["speaker"] = "Solo Host"
            pkg["turns"][0]["text"] = (
                'We fixed the bug where overflow: auto broke layout, and discussed Built for speed '
                'plus role="tab" and aria-selected= in ARIA.'
            )
            pkg["takeaways"] = [{"takeaway": "Built for resilience even when overflow: auto appears."}]
            pkg["claims"] = [{"topic": "Layout", "claim": "Built for modern CSS.", "evidence": "overflow: auto"}]

            build.render_artifacts(ep, pkg)
            self.assertEqual(build.validate_artifacts(ep), 0)

            # Real chrome regressions (style rule or button label) must still fail.
            transcript = ep / "final/annotated-transcript.html"
            original = transcript.read_text(encoding="utf-8")
            transcript.write_text(original.replace("</style>", "\n.bad { overflow: auto; }\n</style>", 1), encoding="utf-8")
            self.assertEqual(build.validate_artifacts(ep), 1)
            transcript.write_text(original.replace("</body>", "<button>Copy turn</button></body>", 1), encoding="utf-8")
            self.assertEqual(build.validate_artifacts(ep), 1)

    def test_render_normalizes_legacy_episode_dir_and_preserves_file_mode(self) -> None:
        build = load_podcast_build()
        with tempfile.TemporaryDirectory() as tmp:
            ep = Path(tmp) / "legacy-ep"
            self._write_minimal_episode(ep)
            pkg = build.build_package(ep)
            pkg["episode_dir"] = "/" + "Users/someone/private/legacy-ep"
            pkg_path = ep / "final/episode.package.json"
            pkg_path.parent.mkdir(parents=True, exist_ok=True)
            pkg_path.write_text(json.dumps(pkg), encoding="utf-8")
            pkg_path.chmod(0o644)

            build.render_artifacts(ep, build.read_json(pkg_path))

            saved = json.loads(pkg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["episode_dir"], "legacy-ep")
            self.assertEqual(pkg_path.stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()
