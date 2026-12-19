"""llms.txt, llms-full.txt and AGENTS.md: shape, size, links, drift and privacy."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SYNC = "podcast-transformer/scripts/sync_docs.py"
RAW = "https://raw.githubusercontent.com/twidtwid/podcastify/public-main/"
PROVIDERS = sorted((ROOT / "podcast-transformer/providers").glob("*.json"))
REFERENCES = sorted((ROOT / "podcast-transformer/references").glob("*.md"))
CORE = ["SKILL.md", "AGENTS.md", "README.md"]
GENERATED = ["llms.txt", "llms-full.txt"]


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def tokens(value: str) -> int:
    # A deliberately high estimate: prose is about 4 characters per token,
    # URLs and tables closer to 3.
    return len(value) // 3


def sync(*args: str, root: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / SYNC), *args], capture_output=True, text=True)


def test_llms_txt_follows_the_spec_anatomy():
    lines = text("llms.txt").splitlines()
    assert lines[0] == "# podcastify"
    assert sum(line.startswith("# ") for line in lines) == 1
    assert lines[1] == "" and lines[2].startswith("> ")
    sections = [line[3:] for line in lines if line.startswith("## ")]
    assert sections[0] == "Core Entry Points"
    assert sections[-1] == "Optional"
    assert any(name.startswith("Required Dependency") for name in sections)
    assert any(name.startswith("Provider Manifests") for name in sections)
    assert "Reference Schemas" in sections
    # Under a section, every list item is a described link.
    first = lines.index("## Core Entry Points")
    items = [line for line in lines[first:] if line.startswith("- ")]
    assert items
    for item in items:
        assert re.fullmatch(r"- \[[^\]]+\]\(https://[^)\s]+\): \S.*", item), item


def test_llms_txt_is_small_and_names_the_entry_points():
    body = text("llms.txt")
    assert tokens(body) < 8000
    for name in [*CORE, "llms-full.txt"]:
        assert f"]({RAW}{name})" in body
    assert "render-as-html" in body and "RENDER_AS_HTML_DIR" in body


def test_every_provider_manifest_is_listed():
    body = text("llms.txt")
    assert len(PROVIDERS) == 12
    assert f"## Provider Manifests ({len(PROVIDERS)})" in body
    for path in PROVIDERS:
        assert f"]({RAW}podcast-transformer/providers/{path.name})" in body, path.name


def test_every_raw_url_is_a_real_file():
    for name in GENERATED:
        urls = set(re.findall(re.escape(RAW) + r"[^\s)>`]+", text(name)))
        assert urls
        for url in urls:
            path = ROOT / url[len(RAW):]
            assert path.is_file(), url
            path.read_bytes().decode("utf-8")  # served as plain text or JSON


def test_llms_full_holds_every_canonical_source():
    body = text("llms-full.txt")
    sources = [*CORE, *(f"podcast-transformer/references/{p.name}" for p in REFERENCES)]
    assert re.findall(r"^<!-- source: (.+) -->$", body, re.M) == sources
    for source in sources:
        assert text(source).strip() in body, source


def test_agents_md_is_short_and_covers_the_rules():
    body = text("AGENTS.md")
    assert tokens(body) < 2000
    for needle in ["render-as-html", "RENDER_AS_HTML_DIR", "sync_docs.py", "providers/*.json",
                   "--with pytest==9.2.0 python -m pytest tests/ -q", "No Anthropic backend", "privacy"]:
        assert needle in body, needle


def test_sync_docs_check_passes_on_the_repo():
    result = sync("--check")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("target", ["SKILL.md", "podcast-transformer/providers/omny.json", "llms.txt"])
def test_sync_docs_check_fails_on_drift(tmp_path, target):
    copy = tmp_path / "repo"
    for name in [*CORE, *GENERATED, "CHANGELOG.md"]:
        shutil.copy(ROOT / name, copy.mkdir(exist_ok=True) or copy / name)
    for folder in ["podcast-transformer/providers", "podcast-transformer/references"]:
        shutil.copytree(ROOT / folder, copy / folder)
    (copy / "podcast-transformer/scripts").mkdir()
    shutil.copy(ROOT / SYNC, copy / SYNC)
    assert sync("--check", root=copy).returncode == 0

    path = copy / target
    if target.endswith(".json"):
        path.write_text(path.read_text().replace('"omny.fm"', '"omny.fm", "example.org"', 1))
    else:
        path.write_text(path.read_text() + "\nA line that was not there before.\n")
    stale = sync("--check", root=copy)
    assert stale.returncode == 1 and "out of date" in stale.stderr

    assert sync("--write", root=copy).returncode == 0
    assert sync("--check", root=copy).returncode == 0
    assert "example.org" in (copy / "llms.txt").read_text() or not target.endswith(".json")


# Built by concatenation so that this file never holds a string a secret
# scanner would report.
SECRET_SHAPES = [
    "sk" + r"-[A-Za-z0-9_-]{20,}",
    "gh" + r"[pousr]_[A-Za-z0-9]{30,}",
    "github" + r"_pat_[A-Za-z0-9_]{20,}",
    "AK" + r"IA[0-9A-Z]{16}",
    "xox" + r"[baprs]-[A-Za-z0-9-]{10,}",
    "AIza" + r"[0-9A-Za-z_-]{30,}",
    "fc" + r"-[a-f0-9]{24,}",
    "-----BEGIN [A-Z ]*PRIVATE" + " KEY-----",
    r"(?i)\b[A-Z_]*(?:API_KEY|TOKEN|SECRET)\s*=\s*[\"']?[A-Za-z0-9_\-]{16,}",
    r"(?i)bearer\s+[A-Za-z0-9._\-]{20,}",
]
PRIVATE_SHAPES = [
    "/" + "Users/",
    "/" + "home/[a-z]",
    r"\b[a-z0-9-]+\.ts\.net\b",
    r"\b[a-z0-9-]+\.local\b(?!/)",
    r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b",
]


@pytest.mark.parametrize("name", [*GENERATED, "AGENTS.md"])
def test_generated_docs_hold_no_private_paths_or_secrets(name):
    body = text(name)
    for pattern in [*SECRET_SHAPES, *PRIVATE_SHAPES]:
        hit = re.search(pattern, body)
        assert not hit, f"{name}: matches {pattern!r} near {body[max(0, hit.start() - 30):hit.start() + 10]!r}"
