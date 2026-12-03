from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
URL_INGEST = REPO_ROOT / "podcast-transformer" / "scripts" / "url_ingest.py"


def load_url_ingest():
    spec = importlib.util.spec_from_file_location("url_ingest", URL_INGEST)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {URL_INGEST}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class UrlIngestOmnyAndAppleProviderTests(unittest.TestCase):
    ORG = "11111111-2222-4333-8444-555555555555"
    CLIP = "99999999-8888-4777-8666-555555555555"
    OMNY_URL = "https://omny.fm/shows/example-show/the-example-device-with-ada-park-and-sam-rivera"
    APPLE_URL = "https://podcasts.apple.com/us/podcast/the-example-device/id1234567890?i=1000800000001"

    def setUp(self) -> None:
        self.url_ingest = load_url_ingest()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out_root = Path(self.tmp.name) / "out"
        self.fixtures = REPO_ROOT / "tests" / "fixtures" / "url_ingest"
        self.transcript_url = (
            f"https://api.omny.fm/orgs/{self.ORG}/clips/{self.CLIP}/transcript?format=TextWithTimestamps"
        )
        self.clip_url = f"https://api.omny.fm/orgs/{self.ORG}/clips/{self.CLIP}"

    def fixture_fetcher(self, mapping: dict[str, Path]):
        def fetcher(url: str) -> tuple[int, str, bytes]:
            if url not in mapping:
                self.fail(f"unexpected fetch URL: {url}")
            return 200, "text/html; charset=utf-8", mapping[url].read_bytes()
        return fetcher

    def test_omny_page_writes_bundle_with_timestamped_turns(self) -> None:
        episode_dir = self.url_ingest.ingest_url(
            self.OMNY_URL,
            self.out_root,
            fetcher=self.fixture_fetcher({
                self.OMNY_URL: self.fixtures / "omny" / "page.html",
                self.transcript_url: self.fixtures / "omny" / "transcript.txt",
            }),
        )
        self.assertEqual(episode_dir.name, "the-example-device-with-ada-park-and-sam-rivera")
        turns = json.loads((episode_dir / "source" / "transcript.turns.json").read_text(encoding="utf-8"))
        # The three-turn network ident is dropped; the host's two consecutive
        # blocks merge into one turn that keeps the first block's start time.
        self.assertEqual(turns[0]["speaker"], "Speaker 4")
        self.assertEqual(turns[0]["start"], 9)
        self.assertTrue(turns[0]["text"].endswith("Ada, why build it at all?"))
        self.assertEqual(
            [t["speaker"] for t in turns],
            ["Speaker 4", "Speaker 1", "Speaker 2", "Speaker 4", "Speaker 2", "Speaker 3"],
        )
        # A colon inside speech must not start a new speaker.
        self.assertEqual(turns[4]["text"], "The hinge. Note: we fixed it in the second run.")
        source = (episode_dir / "source" / "_source_input.txt").read_text(encoding="utf-8")
        self.assertIn("Podcast: Example Show", source)
        self.assertIn("Date: 2026-11-20", source)
        self.assertIn("Duration seconds: 1803", source)
        self.assertIn("https://example.com/newsletter", source)
        provenance = json.loads((episode_dir / "working" / "_url_ingest.json").read_text(encoding="utf-8"))
        self.assertEqual(provenance["provider_id"], "omny")
        self.assertTrue(any("network-ident" in w for w in provenance["warnings"]))
        self.assertTrue(any("machine-generated" in w for w in provenance["warnings"]))

    def test_apple_podcasts_url_routes_to_omny_through_the_enclosure(self) -> None:
        episode_dir = self.url_ingest.ingest_url(
            self.APPLE_URL,
            self.out_root,
            fetcher=self.fixture_fetcher({
                self.APPLE_URL: self.fixtures / "apple_podcasts" / "page_omny.html",
                self.clip_url: self.fixtures / "apple_podcasts" / "clip.json",
                self.transcript_url: self.fixtures / "omny" / "transcript.txt",
            }),
        )
        self.assertEqual(episode_dir.name, "the-example-device-with-ada-park-and-sam-rivera")
        # One episode directory only: the Apple page must not leave a stray
        # scratch folder in the library.
        self.assertEqual([p.name for p in self.out_root.iterdir()], [episode_dir.name])
        provenance = json.loads((episode_dir / "working" / "_url_ingest.json").read_text(encoding="utf-8"))
        self.assertEqual(provenance["provider_id"], "omny")
        self.assertEqual(provenance["input_url"], self.APPLE_URL)
        self.assertEqual(provenance["canonical_url"], self.OMNY_URL)
        source = (episode_dir / "source" / "_source_input.txt").read_text(encoding="utf-8")
        self.assertIn("Podcast: Example Show (Apple title)", source)
        self.assertTrue((episode_dir / "working" / "fetches" / "apple-page.html").is_file())

    def test_apple_podcasts_url_on_an_unsupported_host_fails_clearly(self) -> None:
        with self.assertRaises(self.url_ingest.UrlIngestError) as ctx:
            self.url_ingest.ingest_url(
                self.APPLE_URL,
                self.out_root,
                fetcher=self.fixture_fetcher({
                    self.APPLE_URL: self.fixtures / "apple_podcasts" / "page_other_host.html",
                }),
            )
        message = str(ctx.exception)
        self.assertIn("media.example-cdn.com", message)
        self.assertIn("transcript file", message)
        self.assertFalse(self.out_root.exists() and any(self.out_root.iterdir()))

    def test_apple_podcasts_show_url_is_rejected_before_any_fetch(self) -> None:
        with self.assertRaises(self.url_ingest.UrlIngestError) as ctx:
            self.url_ingest.ingest_url(
                "https://podcasts.apple.com/us/podcast/example-show/id1234567890",
                self.out_root,
                fetcher=self.fixture_fetcher({}),
            )
        self.assertIn("show page", str(ctx.exception))

    def test_omny_without_a_published_transcript_fails_clearly(self) -> None:
        clip = json.loads((self.fixtures / "apple_podcasts" / "clip.json").read_text(encoding="utf-8"))
        clip["HasPublishedTranscript"] = False
        with self.assertRaises(self.url_ingest.UrlIngestError) as ctx:
            self.url_ingest._bundle_from_omny_clip(
                clip, {"id": "omny"}, self.out_root,
                input_url=self.OMNY_URL, slug=None, fetcher=self.fixture_fetcher({}),
            )
        self.assertIn("no published transcript", str(ctx.exception))

    def test_drop_leading_stingers_keeps_a_normal_opening(self) -> None:
        turns = [
            {"speaker": "Speaker 1", "text": "Welcome back to the show, I am your host.", "start": 0},
            {"speaker": "Speaker 2", "text": "Thanks.", "start": 5},
        ]
        kept, dropped = self.url_ingest.drop_leading_stingers(turns)
        self.assertEqual((kept, dropped), (turns, 0))


if __name__ == "__main__":
    unittest.main()
