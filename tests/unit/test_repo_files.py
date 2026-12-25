"""Ignore rules, line ending rules and example settings files."""

import re

import pytest
import yaml


@pytest.fixture
def ignored_by(git, repo_root):
    """Return the ignore file that hides a path, or None when git would track it."""
    def lookup(path: str) -> str | None:
        # --no-index applies the rules even to files that are already tracked.
        result = git(repo_root, "check-ignore", "--no-index", "--verbose", path, check=False)
        assert result.returncode in (0, 1), result.stderr
        source, _, rule = result.stdout.partition(":")
        # A matching "!" rule is printed too, although it means the path is tracked.
        return source if rule and not rule.split(":", 1)[1].startswith("!") else None

    return lookup


@pytest.mark.parametrize("path", [
    "config.yaml",
    "projects/my-video.yaml",
    "projects/my video.yaml",
    "projects/caf\u00e9.yaml",
    "workspace/my-video/edit_plan.json",
    "spikes/m0_resolve_api/out/results.json",
    "spikes/m0_resolve_api/out/main.fcpxml/Info.fcpxml",
    ".venv/Scripts/python.exe",
    "clip.mkv",
    "CLIP.MKV",
    "deep folder/2026-01-01 10-00-00.mp4",
    "sound.wav",
    "backup.drp",
])
def test_private_and_generated_files_are_ignored(ignored_by, path):
    assert ignored_by(path) == ".gitignore"


@pytest.mark.parametrize("path", [
    "obs recording.flv",
    "backup.edl",
    "backup.otio",
    "backup.fcpxml/Info.fcpxml",
])
def test_other_obs_and_resolve_formats_are_ignored(ignored_by, path):
    """OBS can record .flv, and docs/m0_findings.md lists the other three as Resolve exports."""
    assert ignored_by(path) == ".gitignore"


@pytest.mark.parametrize("path", [
    "config.example.yaml",
    "projects/example.yaml",
    "docs/design.md",
    "spikes/m0_resolve_api/spike.py",
    "src/roughcut/config.py",
    "src/roughcut/media/recordings.py",
])
def test_source_and_example_files_are_not_ignored(ignored_by, path):
    assert ignored_by(path) is None


def test_hook_keeps_unix_line_endings(git, repo_root):
    hook = "scripts/hooks/pre-push"
    assert git(repo_root, "check-attr", "eol", hook).stdout.strip() == f"{hook}: eol: lf"
    assert b"\r" not in (repo_root / hook).read_bytes()


def flat_keys(settings: dict, prefix: str = "") -> list[str]:
    keys = []
    for name, value in settings.items():
        keys += flat_keys(value, f"{prefix}{name}.") if isinstance(value, dict) else [prefix + name]
    return keys


@pytest.mark.parametrize(("example", "design_name"), [
    ("config.example.yaml", "config.yaml"),
    ("projects/example.yaml", "projects/<video_id>.yaml"),
])
def test_example_has_exactly_the_keys_in_the_design(repo_root, example, design_name):
    design = (repo_root / "docs" / "design.md").read_text(encoding="utf-8")
    row = re.search(rf"^\| `{re.escape(design_name)}` \|(.+)\|$", design, re.MULTILINE)
    assert row, f"docs/design.md has no table row for {design_name}"
    settings = yaml.safe_load((repo_root / example).read_text(encoding="utf-8"))
    assert sorted(flat_keys(settings)) == sorted(re.findall(r"`([^`]+)`", row[1]))
