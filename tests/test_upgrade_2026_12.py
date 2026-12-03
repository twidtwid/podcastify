"""Behaviours added or fixed in the 2026-12 upgrade. One test per behaviour."""
from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "podcast-transformer" / "scripts"
ASSETS_DIR = REPO_ROOT / "podcast-transformer" / "assets" / "podcast-html"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def load(name: str):
    return importlib.import_module(name)


class LlmClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.llm = load("llm_client")

    def test_backend_is_picked_from_the_model_name(self) -> None:
        self.assertEqual(self.llm.backend_for("gemma4:31b-cloud"), "ollama")
        self.assertEqual(self.llm.backend_for("openrouter:deepseek/deepseek-v4.1-flash-1017"), "openrouter")
        self.assertTrue(self.llm.is_local("gemma4:e4b-nvfp4"))
        self.assertFalse(self.llm.is_local("gemma4:31b-cloud"))
        self.assertFalse(self.llm.is_local("glm-5.3-flash:cloud"))

    def test_code_fence_is_stripped_from_a_reply(self) -> None:
        # gemma4 on Ollama Cloud fences its JSON even under format=json.
        with mock.patch.object(self.llm, "_post_json",
                               return_value={"message": {"content": '```json\n{"a": 1}\n```'}}):
            self.assertEqual(json.loads(self.llm.chat_json("gemma4:31b-cloud", "s", "u")), {"a": 1})

    def test_truncated_ollama_reply_raises(self) -> None:
        with mock.patch.object(self.llm, "_post_json",
                               return_value={"done_reason": "length", "message": {"content": '{"a":'}}):
            with self.assertRaises(self.llm.LLMError):
                self.llm.chat_json("gemma4:e4b-nvfp4", "s", "u", retries=0)

    def test_empty_reply_raises_after_retries(self) -> None:
        with mock.patch.object(self.llm, "_post_json", return_value={"message": {"content": ""}}), \
                mock.patch.object(self.llm.time, "sleep"):
            with self.assertRaises(self.llm.LLMError):
                self.llm.chat_json("gemma4:e4b-nvfp4", "s", "u", retries=1)

    def test_openrouter_request_asks_for_json_without_reasoning(self) -> None:
        seen: dict = {}

        def fake_post(url, body, headers, timeout):
            seen.update(url=url, body=body, headers=headers)
            return {"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "cost": 0.0001}}

        with tempfile.TemporaryDirectory() as tmp:
            usage_log = Path(tmp) / "usage.jsonl"
            env = {"OPENROUTER_API_KEY": "test-key", "OPENROUTER_BASE_URL": "https://example.invalid/api/v1",
                   "PODCAST_LLM_USAGE_LOG": str(usage_log)}
            with mock.patch.dict(os.environ, env), mock.patch.object(self.llm, "_post_json", fake_post):
                reply = self.llm.chat_json("openrouter:deepseek/deepseek-v4.1-flash-1017", "s", "u",
                                           num_predict=800)
            row = json.loads(usage_log.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(reply), {"ok": True})
        self.assertEqual(seen["url"], "https://example.invalid/api/v1/chat/completions")
        self.assertEqual(seen["body"]["model"], "deepseek/deepseek-v4.1-flash-1017")
        self.assertEqual(seen["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(seen["body"]["reasoning"], {"enabled": False})
        self.assertGreaterEqual(seen["body"]["max_tokens"], 8000)
        self.assertEqual(seen["headers"]["authorization"], "Bearer test-key")
        self.assertEqual(row["cost"], 0.0001)

    def test_openrouter_without_a_key_fails_clearly(self) -> None:
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            with self.assertRaises(self.llm.LLMError) as ctx:
                self.llm.chat_json("openrouter:deepseek/deepseek-v4.1-flash-1017", "s", "u", retries=0)
        self.assertIn("OPENROUTER_API_KEY", str(ctx.exception))

    def test_map_concurrent_keeps_order_and_returns_failures_in_place(self) -> None:
        def work(n: int) -> int:
            if n == 2:
                raise ValueError("boom")
            return n * 10

        results = self.llm.map_concurrent(work, [1, 2, 3], workers=3)
        self.assertEqual(results[0], 10)
        self.assertIsInstance(results[1], ValueError)
        self.assertEqual(results[2], 30)


class NoAnthropicBackendTests(unittest.TestCase):
    def test_pipeline_scripts_never_call_the_anthropic_api(self) -> None:
        # The pipeline is local/free by design (Ollama, Ollama Cloud,
        # OpenRouter by explicit choice). A paid Anthropic fallback must not
        # come back.
        pattern = re.compile(r"api\.anthropic\.com|ANTHROPIC_API_KEY|anthropic-version|claude-(haiku|sonnet|opus)", re.I)
        hits = [
            f"{path.name}:{number}"
            for path in sorted(SCRIPTS_DIR.glob("*.py"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if pattern.search(line)
        ]
        self.assertEqual(hits, [])


class SpeakerLabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.aliases = load("resolve_speaker_aliases")

    def test_minor_leftover_label_becomes_announcer_and_backchannels_fold(self) -> None:
        body = "word " * 200
        turns = [
            {"speaker": "Mark Gurman", "text": body},
            {"speaker": "Speaker 3", "text": "Right."},
            {"speaker": "Andrew Bosworth", "text": body},
            {"speaker": "Speaker 3", "text": "This episode was produced by the example network team."},
        ]
        settled = self.aliases.settle_leftover_labels(turns)
        self.assertEqual([t["speaker"] for t in settled],
                         ["Mark Gurman", "Andrew Bosworth", "Announcer"])

    def test_leftover_label_that_talks_a_lot_is_left_alone(self) -> None:
        body = "word " * 200
        turns = [{"speaker": "Mark Gurman", "text": body}, {"speaker": "Speaker 2", "text": body}]
        self.assertEqual([t["speaker"] for t in self.aliases.settle_leftover_labels(turns)],
                         ["Mark Gurman", "Speaker 2"])

    def test_transcript_lint_accepts_numbered_speaker_labels(self) -> None:
        lint = load("transcript_lint")
        self.assertTrue(lint.SPEAKER_RE.match("Speaker 1: hello there"))


class ChapterTimeTests(unittest.TestCase):
    def test_chapter_times_come_from_the_transcript_timestamps(self) -> None:
        chapters_mod = load("generate_chapters")
        turns = [
            {"speaker": "A", "text": "Welcome to the show, today we talk hinges.", "start": 9},
            {"speaker": "B", "text": "The hinge was the hard part of the whole build. " + "filler " * 40
                                     + "Then the battery question came up late.", "start": 400},
            {"speaker": "A", "text": "Let's turn to pricing and what it costs.", "start": 1200},
        ]
        chapters = [
            {"start": 0, "timestamp": "00:00", "title": "Open", "query": "Welcome to the show"},
            {"start": 300, "timestamp": "05:00", "title": "Hinge", "query": "the hinge was the hard part"},
            {"start": 600, "timestamp": "10:00", "title": "Lost", "query": "a phrase nobody said here"},
            {"start": 900, "timestamp": "15:00", "title": "Battery", "query": "the battery question came up"},
            {"start": 1500, "timestamp": "25:00", "title": "Price", "query": "turn to pricing and what it costs"},
        ]
        snapped = chapters_mod.snap_to_turn_starts(chapters, turns)
        self.assertEqual(snapped, 4)
        starts = [c["start"] for c in chapters]
        self.assertEqual(starts[0], 9)
        self.assertEqual(starts[1], 400)
        # Second chapter inside the same long turn lands late in that turn.
        self.assertTrue(1000 < starts[3] < 1200)
        # The unmatched chapter sits between its matched neighbours.
        self.assertTrue(starts[1] < starts[2] < starts[3])
        self.assertEqual(starts[4], 1200)
        self.assertEqual(chapters[1]["timestamp"], "06:40")

    def test_chapter_times_are_untouched_without_transcript_timestamps(self) -> None:
        chapters_mod = load("generate_chapters")
        chapters = [{"start": 300, "timestamp": "05:00", "title": "Hinge", "query": "the hinge was the hard part"}]
        turns = [{"speaker": "B", "text": "The hinge was the hard part."}]
        self.assertEqual(chapters_mod.snap_to_turn_starts(chapters, turns), 0)
        self.assertEqual(chapters[0]["start"], 300)


class SidecarAndIndexTests(unittest.TestCase):
    def test_sidecar_never_records_an_absolute_input_path(self) -> None:
        sidecar = load("sidecar")
        with tempfile.TemporaryDirectory() as tmp:
            episode = Path(tmp) / "ep"
            (episode / "final").mkdir(parents=True)
            (episode / "source").mkdir()
            inside = episode / "source" / "transcript.txt"
            inside.write_text("x", encoding="utf-8")
            outside = Path(tmp) / "elsewhere.txt"
            outside.write_text("x", encoding="utf-8")
            self.assertEqual(sidecar.rel_or_abs(inside, episode / "final"), "source/transcript.txt")
            self.assertEqual(sidecar.rel_or_abs(outside, episode / "final"), "elsewhere.txt")


class IlloSlotTests(unittest.TestCase):
    def test_illo_in_source_dir_is_inlined_into_the_briefing_payload(self) -> None:
        build = load("podcast_build")
        with tempfile.TemporaryDirectory() as tmp:
            episode = Path(tmp)
            (episode / "source").mkdir()
            self.assertIsNone(build.load_illo(episode))
            (episode / "source" / "illo-hero.jpg").write_bytes(b"\xff\xd8\xff\xe0fake")
            (episode / "source" / "illo.json").write_text(
                json.dumps({"file": "illo-hero.jpg", "caption": "A caption", "credit": "illo"}),
                encoding="utf-8",
            )
            illo = build.load_illo(episode)
        self.assertTrue(illo["src"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(illo["caption"], "A caption")

    def test_page_script_only_links_http_urls_and_renders_the_illo(self) -> None:
        script = (ASSETS_DIR / "artifact.js").read_text(encoding="utf-8")
        self.assertIn("const safeUrl", script)
        self.assertIn("illo-hero", script)


if __name__ == "__main__":
    unittest.main()
