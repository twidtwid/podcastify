"""Offline regressions for the show-notes → terminology → resolution pipeline."""
import io
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "podcast-transformer/scripts"))
import extract_entity_links as extract
import merge_terminology_urls as merge
import parse_source
import resolve_terminology_urls as resolve


def sidecar(ep, terms, **episode):
    path = ep / "final/metadata.sidecar.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"episode": episode, "verification": {"terminology": terms}}))
    return path


def read_terms(path):
    return {t["term"]: t for t in json.loads(path.read_text())["verification"]["terminology"]}


def test_bundle_to_entity_file(tmp_path, capsys):
    keep = ["https://melvin.app", "https://x.com/JeffDean", "https://www.linkedin.com/in/melvinjosej",
            "https://aistudio.google.com/models/neon",
            "https://cloud.google.com/blog/products/ai-machine-learning/gemini-4-argon-available-on-google-cloud"]
    drop = ["https://open.spotify.com/episode/abc", "https://podcasts.apple.com/us/podcast/test",
            "https://pca.st/some-show", "https://youtube.com/@channel", "https://www.youtube.com/c/channel",
            "https://substack.com/@author", "https://substack.com/get-started", "https://substack.com/podcasts",
            "https://open.substack.com/pub/show", "https://x.com/JeffDean/status/123"]
    video = "https://youtu.be/sample"
    src = tmp_path / "bundle.txt"
    src.write_text("\n".join(f"- {url}: {url}" for url in [video, *keep, *drop, *keep]))
    ep = tmp_path / "ep"
    assert parse_source.main([str(src), str(ep)]) == 0
    assert video + ":" not in capsys.readouterr().out
    parsed = json.loads((ep / "working/_parsed.json").read_text())
    assert parsed["youtube_url"] == video
    assert set(keep) <= {link["url"] for link in parsed["links"]}
    assert extract.main([str(ep), "--source", str(src)]) == 0
    pairs = json.loads((ep / "working/_entity_links.json").read_text())
    for url in keep:
        assert pairs.count({"label": url, "url": url}) == 1
    assert not set(drop).intersection(link["url"] for link in pairs)
    assert not extract.extract("- A post: https://twitter.com/name/status/123\n- Apple: https://podcasts.apple.com/x")


def test_tracking_only_suffix_on_repeated_url():
    url = "https://deepmind.google/models/gemma/"
    line = f"- {url}: {url}?utm_source=publisher&utm_campaign=notes"
    expected = [{"label": url, "url": url}]
    assert parse_source.extract_links(line) == extract.extract(line) == expected
    assert not extract.extract(line + "&id=123")
    assert not extract.extract(line.replace(url, "https://example.org/", 1))
    assert not extract.extract(line, sponsors={"deepmind"})


def merge_links(ep, terms, urls, monkeypatch, dead=()):
    path = sidecar(ep, terms)
    (ep / "working").mkdir()
    links = [{"label": u, "url": u} for u in urls]
    (ep / "working/_entity_links.json").write_text(json.dumps(links))
    probe = Mock(side_effect=lambda url: url not in dead)
    monkeypatch.setattr(merge, "url_is_live", probe)
    assert merge.main([str(ep)]) == 0
    return read_terms(path), probe


@pytest.mark.parametrize("name", ["Neon", "Gemini Neon"])
def test_model_slug_wins_over_host_and_shared_family(tmp_path, monkeypatch, name):
    expected = {
        name: "https://aistudio.google.com/models/neon",
        "Argon": "https://cloud.google.com/blog/products/ai-machine-learning/gemini-4-argon-available-on-google-cloud",
        "Carbon": "https://blog.google/innovation-and-ai/models-and-research/introducing-gemini-4-carbon",
        "Hydrogen": "https://aistudio.google.com/models/hydrogen",
        "FelonyBench": "https://www.felonybench.com",
        "Google AI Studio": "https://aistudio.google.com",
    }
    terms = [{"term": n, "category": "product"} for n in ["Google", "Gemini", *expected]]
    rows, probe = merge_links(tmp_path, terms, list(expected.values()), monkeypatch)
    assert {k: v["url"] for k, v in rows.items() if v.get("url")} == expected
    assert probe.call_count == len(expected)


@pytest.mark.parametrize("url", ["https://melvin.app", "https://www.linkedin.com/in/melvinjosej",
                                  "https://x.com/melvinjohnsonp"])
def test_guest_aliases(tmp_path, monkeypatch, url):
    terms = [{"term": "Melvin Johnson", "category": "person"}]
    rows, _ = merge_links(tmp_path, terms, [url], monkeypatch)
    assert rows["Melvin Johnson"]["url"] == url
    if "x.com/" in url:
        assert rows["Melvin Johnson"]["x_url"] == url


def test_keep_live_profiles_and_skip_dead_and_ambiguous_links(tmp_path, monkeypatch):
    names = ["Jeff Dean", "Anca Dragan", "Melvin Johnson", "Melvin Lee", "Pat Smith"]
    terms = [{"term": n, "category": "person"} for n in names]
    terms[0]["url"] = "https://example.org/jeff"
    urls = ["https://x.com/JeffDean", "https://www.linkedin.com/in/ancadianadragan",
            "https://x.com/melvinjohnsonp", "https://melvin.app", "https://x.com/PatSmith",
            "https://x.com/PatSmith/status/123"]
    rows, probe = merge_links(tmp_path, terms, urls, monkeypatch, dead=[urls[4]])
    assert rows["Jeff Dean"]["url"] == terms[0]["url"]
    assert rows["Jeff Dean"]["x_url"] == urls[0]
    assert rows["Anca Dragan"]["url"] == urls[1]
    assert rows["Melvin Johnson"]["x_url"] == urls[2]
    assert not rows["Melvin Lee"].get("url")
    assert not rows["Pat Smith"].get("url")
    probe.assert_any_call(urls[4])


def test_similar_surnames_are_not_handle_matches():
    assert not merge._url_match("https://x.com/JeffDeansmith", [{"term": "Jeff Dean", "category": "person"}])
    assert not merge._url_match("https://linkedin.com/in/melvinjones", [PERSON])


def mock_wiki(monkeypatch, title, url, extract):
    data = {"type": "standard", "title": title, "extract": extract, "content_urls": {"desktop": {"page": url}}}
    monkeypatch.setattr(resolve.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(data).encode()))


@pytest.mark.parametrize("slug,title,summary", [
    ("Neon_%28disambiguation%29", "Neon", ""),
    ("Neon", "Neon (disambiguation)", ""),
    ("Neon", "Neon", "Neon may refer to several things."),
])
def test_disambiguation_is_rejected_in_both_backends(monkeypatch, slug, title, summary):
    url = "https://en.wikipedia.org/wiki/" + slug
    mock_wiki(monkeypatch, title, url, summary)
    assert not resolve.lookup_wikipedia("Neon")
    assert resolve.score_result("Neon", "company", dict(url=url, title=title, summary=summary)) == 0


def resolve_one(tmp_path, monkeypatch, entry, results, *, guest=True, exa=True):
    path = sidecar(tmp_path, [entry], guests=["Melvin Johnson"] if guest else [], title="Google Gemini AI models")
    monkeypatch.setenv("EXA_API_KEY", "enabled" if exa else "")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setattr(resolve, "_exa_post", lambda *_: results)
    monkeypatch.setattr(resolve, "x_profile_from_wikipedia", lambda *_: "")
    assert resolve.main([str(tmp_path)]) == 0
    return read_terms(path)[entry["term"]]


WIKI = "https://en.wikipedia.org/wiki/Melvin_Johnson"
PERSON = {"term": "Melvin Johnson", "category": "person"}
PROFILE = "https://www.linkedin.com/in/melvinjosej"


@pytest.mark.parametrize("summary", [
    "A firearms designer who died in 1965.", "Melvin Johnson (1909–1965) designed firearms.",
    "Melvin Johnson was an inventor who died young.", "He has no current role.",
])
@pytest.mark.parametrize("exa", [True, False])
def test_guest_rejects_historical_namesake(tmp_path, monkeypatch, summary, exa):
    mock_wiki(monkeypatch, "Melvin Johnson", WIKI, summary)
    result = dict(url=WIKI, title="Melvin Johnson", summary=summary)
    row = resolve_one(tmp_path, monkeypatch, PERSON, [result], exa=exa)
    assert not row.get("url") and not row.get("notes")


def test_modern_role_also_rejects_historical_namesake(tmp_path, monkeypatch):
    mock_wiki(monkeypatch, "Melvin Johnson", WIKI, "Firearms designer, 1909 - 1965.")
    entry = dict(PERSON, notes="Research lead at Google DeepMind.")
    row = resolve_one(tmp_path, monkeypatch, entry, [], guest=False, exa=False)
    assert not row.get("url")


def test_refresh_preserves_existing_host_profile_on_exa_miss(tmp_path, monkeypatch):
    entry = dict(PERSON, url=PROFILE, url_source="exa")
    path = sidecar(tmp_path, [entry], hosts=["Melvin Johnson"])
    monkeypatch.setenv("EXA_API_KEY", "enabled")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setattr(resolve, "_exa_post", lambda *_: [])
    monkeypatch.setattr(resolve, "lookup_wikipedia", Mock(return_value=WIKI))
    assert resolve.main([str(tmp_path), "--refresh"]) == 0
    assert read_terms(path)[entry["term"]] == entry
    resolve.lookup_wikipedia.assert_not_called()


@pytest.mark.parametrize("bio,expected", [
    ("A firearms designer who died in 1965.", ""),
    ("Research lead at Google DeepMind.", WIKI),
])
def test_speaker_wiki_hit_without_exa_summary_checks_extract(tmp_path, monkeypatch, bio, expected):
    mock_wiki(monkeypatch, "Melvin Johnson", WIKI, bio)
    row = resolve_one(tmp_path, monkeypatch, PERSON, [dict(url=WIKI, title="Melvin Johnson")])
    assert row.get("url", "") == expected


def test_exa_profile_beats_bare_name_and_preserves_bio(tmp_path, monkeypatch):
    entry = dict(PERSON, notes="Research lead at Google DeepMind.")
    monkeypatch.setattr(resolve, "lookup_wikipedia", Mock(return_value=WIKI))
    results = [dict(url=WIKI, title="Melvin Johnson", summary="A firearms designer who died in 1965."),
               dict(url=PROFILE, title="Melvin Johnson — Google", summary="The page doesn’t specify a role.")]
    row = resolve_one(tmp_path, monkeypatch, entry, results)
    assert row["url"] == PROFILE
    assert row["notes"] == entry["notes"] and "notes_source" not in row
    resolve.lookup_wikipedia.assert_not_called()


@pytest.mark.parametrize("term,other", [("Carbon", "programming language by Google"),
                                         ("Neon", "chemical element"), ("Argon", "gas")])
def test_product_needs_specific_context(tmp_path, monkeypatch, term, other):
    entry = {"term": term, "category": "product", "notes": "Gemini model from DeepMind."}
    results = [dict(url=f"https://en.wikipedia.org/wiki/{term}", title=f"{term} — {other}")]
    row = resolve_one(tmp_path, monkeypatch, entry, results)
    assert not row.get("url")


def test_product_context_can_come_from_notes(tmp_path, monkeypatch):
    url = "https://example.org/models/neon"
    entry = {"term": "Neon", "category": "product", "notes": "A Lumina model."}
    row = resolve_one(tmp_path, monkeypatch, entry, [dict(url=url, title="Neon", summary="Built by Lumina.")])
    assert row["url"] == url
