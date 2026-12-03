from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "podcast-transformer" / "scripts"
RESOLVE = SCRIPTS_DIR / "resolve_terminology_urls.py"


def load_resolver():
    scripts_path = str(SCRIPTS_DIR)
    if scripts_path not in sys.path:
        sys.path.insert(0, scripts_path)
    spec = importlib.util.spec_from_file_location("resolve_terminology_urls", RESOLVE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {RESOLVE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class LooksLikeMatchTests(unittest.TestCase):
    def test_identical_terms_match(self) -> None:
        resolver = load_resolver()
        self.assertTrue(resolver._looks_like_match("Eric Ries", "Eric Ries"))

    def test_company_disambiguation_suffix_matches(self) -> None:
        resolver = load_resolver()
        self.assertTrue(resolver._looks_like_match("Anthropic", "Anthropic (company)"))

    def test_first_name_does_not_match_full_other_name(self) -> None:
        # Guard against accepting "Sam" → "Samuel L. Jackson".
        resolver = load_resolver()
        self.assertFalse(resolver._looks_like_match("Sam", "Samuel L. Jackson"))

    def test_accent_insensitive_on_identical_name(self) -> None:
        # Wikipedia returns ASCII titles for diacritic queries; the diacritic
        # form of the same name must still compare equal.
        resolver = load_resolver()
        self.assertTrue(resolver._looks_like_match("Éric Ries", "Eric Ries"))


class ResolveSidecarFlowTests(unittest.TestCase):
    """End-to-end against a synthetic sidecar with a mocked Wikipedia API."""

    def _make_sidecar(self, ep_dir: Path) -> Path:
        sidecar = {
            "verification": {
                "terminology": [
                    {"term": "Eric Ries", "category": "person", "url": ""},
                    {"term": "Anthropic", "category": "company", "url": ""},
                    {"term": "Spotify", "category": "company", "url": "https://open.spotify.com/"},
                    {"term": "AGI elicitation", "category": "concept", "url": ""},
                    {"term": "Disambiguation Person", "category": "person", "url": ""},
                ]
            }
        }
        (ep_dir / "final").mkdir(parents=True, exist_ok=True)
        path = ep_dir / "final" / "metadata.sidecar.json"
        path.write_text(json.dumps(sidecar), encoding="utf-8")
        return path

    def test_resolver_fills_missing_urls_and_skips_already_set(self) -> None:
        resolver = load_resolver()
        with tempfile.TemporaryDirectory() as tmp:
            ep_dir = Path(tmp)
            sidecar_path = self._make_sidecar(ep_dir)

            def fake_lookup(term: str) -> str:
                return {
                    "Eric Ries": "https://en.wikipedia.org/wiki/Eric_Ries",
                    "Anthropic": "https://en.wikipedia.org/wiki/Anthropic",
                    "Disambiguation Person": "",
                }.get(term, "")

            with mock.patch.object(resolver, "lookup_wikipedia", side_effect=fake_lookup), \
                    mock.patch.dict("os.environ", {"EXA_API_KEY": ""}):
                self.assertEqual(resolver.main([str(ep_dir)]), 0)

            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
            terminology = sidecar["verification"]["terminology"]
            by_term = {t["term"]: t for t in terminology}
            self.assertEqual(
                by_term["Eric Ries"]["url"], "https://en.wikipedia.org/wiki/Eric_Ries"
            )
            # Without Exa, companies are not guessed by exact title ("Apple"
            # would become the fruit), so the company stays unlinked.
            self.assertEqual(by_term["Anthropic"]["url"], "")
            # Already-set URL must be preserved untouched.
            self.assertEqual(by_term["Spotify"]["url"], "https://open.spotify.com/")
            # Concept categories are skipped — only person/company/book/org/podcast.
            self.assertEqual(by_term["AGI elicitation"]["url"], "")
            # A disambiguation / no-match leaves the URL empty.
            self.assertEqual(by_term["Disambiguation Person"]["url"], "")


class ExaResolverTests(unittest.TestCase):
    def test_near_miss_spelling_matches_but_short_tokens_must_be_exact(self) -> None:
        resolver = load_resolver()
        self.assertTrue(resolver._name_match("Alexander Wang", "Alexandr Wang"))
        self.assertFalse(resolver._name_match("Meta", "Metal Gear"))

    def test_wikipedia_and_entity_pages_score_but_news_headlines_do_not(self) -> None:
        resolver = load_resolver()
        score = lambda url, title, cat="company": resolver.score_result("Meta", cat, {"url": url, "title": title})
        self.assertEqual(score("https://en.wikipedia.org/wiki/Meta_(company)", "Meta (company)"), 100)
        self.assertEqual(score("https://www.meta.com/", "Meta"), 85)
        self.assertEqual(
            score("https://www.bloomberg.com/news/audio/2026-12-03/power-on-podcast-meta-s-andrew-bosworth", "Power On: Meta"),
            0,
        )
        self.assertEqual(
            resolver.score_result("Alexandr Wang", "person", {
                "url": "https://www.meta.com/about/leadership/alexandr-wang/",
                "title": "Alexandr Wang, Chief AI Officer | Meta",
            }),
            60,
        )

    def test_x_profile_comes_from_wikidata_username(self) -> None:
        resolver = load_resolver()
        responses = {
            resolver.WIKIPEDIA_SUMMARY + "Alexandr_Wang": {"wikibase_item": "Q112629173"},
            resolver.WIKIDATA_ENTITY.format("Q112629173"): {"entities": {"Q112629173": {"claims": {"P2002": [
                {"rank": "normal", "mainsnak": {"datavalue": {"value": "alexandr_wang"}}},
            ]}}}},
        }
        with mock.patch.object(resolver, "_get_json", side_effect=lambda url: responses.get(url, {})):
            self.assertEqual(
                resolver.x_profile_from_wikipedia("https://en.wikipedia.org/wiki/Alexandr_Wang"),
                "https://x.com/alexandr_wang",
            )


class LinkCoverageGateTests(unittest.TestCase):
    def _gate(self, terms, resolution):
        if str(SCRIPTS_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPTS_DIR))
        import podcast_build
        warnings: list[str] = []
        return podcast_build.link_coverage_findings(terms, resolution, warnings), warnings

    def test_wikipedia_only_resolution_warns_but_builds(self) -> None:
        failures, warnings = self._gate([{"term": "Eric Ries", "category": "person", "url": "https://en.wikipedia.org/wiki/Eric_Ries"}], {"backend": "wikipedia"})
        self.assertEqual(failures, [])
        self.assertIn("EXA_API_KEY", warnings[-1])

    def test_low_coverage_fails_and_names_the_gaps(self) -> None:
        terms = [{"term": f"P{i}", "category": "person", "url": ""} for i in range(3)] + [
            {"term": "Q", "category": "person", "url": "https://en.wikipedia.org/wiki/Q"}
        ]
        failures, warnings = self._gate(terms, {"backend": "exa"})
        self.assertEqual(len(failures), 1)
        self.assertIn("P0", warnings[0])


class AlexandriaTests(unittest.TestCase):
    def _run(self, resolver, payload):
        class Resp:
            def __enter__(self_inner): return self_inner
            def __exit__(self_inner, *a): return False
            def read(self_inner): return json.dumps(payload).encode()
        with mock.patch.object(resolver.urllib.request, "urlopen", return_value=Resp()):
            return resolver.alexandria_person("Andrew Bosworth", "Meta", "k")

    def test_employer_match_gives_handle_but_company_account_is_rejected(self) -> None:
        resolver = load_resolver()
        person = {"full_name": "andrew bosworth", "company_name": "meta", "linkedin_url": "https://www.linkedin.com/in/ab",
                  "socials": [{"network": "x", "username": "boztank", "current": True}]}
        hit = self._run(resolver, {"data": {"alexandria": [{"data": {"matches": [{"person": person}]}}]}})
        self.assertEqual(hit["x_url"], "https://x.com/boztank")
        person["socials"] = [{"network": "x", "username": "meta", "current": True}]
        hit = self._run(resolver, {"data": {"alexandria": [{"data": {"matches": [{"person": person}]}}]}})
        self.assertEqual(hit["x_url"], "")

    def test_other_employer_is_not_a_match(self) -> None:
        resolver = load_resolver()
        person = {"full_name": "andrew bosworth", "company_name": "acme plumbing",
                  "socials": [{"network": "x", "username": "abplumber", "current": True}]}
        self.assertEqual(self._run(resolver, {"data": {"alexandria": [{"data": {"matches": [{"person": person}]}}]}}), {})


if __name__ == "__main__":
    unittest.main()
