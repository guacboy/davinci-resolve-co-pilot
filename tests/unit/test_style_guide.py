"""The local copy of the style guide."""

import pytest

from roughcut.errors import StyleGuideError
from roughcut.style_guide import load_style_guide, save_style_guide, style_guide_version

TEXT = "# Taste\n\nCut boring parts.\nKeep jokes \u2764.\n"


@pytest.fixture
def snapshot(tmp_path):
    return tmp_path / "style_guide" / "style_guide_snapshot.md"


@pytest.mark.parametrize("text", [
    TEXT, "one line", "\n\nspace around\n\n", "a\r\nb\r\n", "a\x0bb\u2028c\x85d",
    "<!-- style guide of 2020-01-01, version 000000000000 -->\nnot the header\n",
])
def test_text_comes_back_as_it_was(tmp_path, text):
    save_style_guide(tmp_path, text)
    guide = load_style_guide(tmp_path)
    assert (guide.text, guide.is_as_synced) == (text.replace("\r\n", "\n"), True)
    assert style_guide_version(tmp_path) == guide.version


def test_answer_shows_what_the_user_has_to_compare(tmp_path):
    first = save_style_guide(tmp_path, TEXT)
    assert f"{len(TEXT)} characters\nfirst line: # Taste\nlast line: Keep jokes \u2764." in first
    assert "this is the first version" in first
    assert "nothing changed" in save_style_guide(tmp_path, TEXT.replace("\n", "\r\n"))
    second = save_style_guide(tmp_path, TEXT.replace("Cut boring parts.", "Cut less.\nZoom in."))
    assert "1 lines removed, 2 lines added" in second
    assert "warning" not in second
    assert "much shorter" in save_style_guide(tmp_path, "# Taste\n")


def test_every_version_stays(tmp_path):
    versions = []
    for text in (TEXT, "other\n", TEXT):
        save_style_guide(tmp_path, text)
        versions.append(style_guide_version(tmp_path))
    assert versions[0] == versions[2] != versions[1]
    kept = {path.stem: path.read_text(encoding="utf-8").partition("\n")[2] for path in (tmp_path / "style_guide" / "versions").iterdir()}
    assert kept == {versions[0]: TEXT, versions[1]: "other\n"}


@pytest.mark.parametrize("text", ["", " \n\t\n", "x" * 200_001])
def test_refused_text_changes_nothing(tmp_path, snapshot, text):
    save_style_guide(tmp_path, TEXT)
    before = snapshot.read_bytes()
    with pytest.raises(StyleGuideError, match="othing was saved"):
        save_style_guide(tmp_path, text)
    assert snapshot.read_bytes() == before


def test_edit_by_hand_gets_its_own_version(tmp_path, snapshot):
    save_style_guide(tmp_path, TEXT)
    synced = style_guide_version(tmp_path)
    snapshot.write_bytes(snapshot.read_bytes().replace(b"\n", b"\r\n"))
    assert load_style_guide(tmp_path).is_as_synced  # an editor that only changes line ends
    snapshot.write_bytes(snapshot.read_bytes() + b"Use fewer memes.\r\n")
    guide = load_style_guide(tmp_path)
    assert guide.version != synced
    assert "edited by hand" in guide.describe()
    assert save_style_guide(tmp_path, TEXT).startswith("saved version")
    assert style_guide_version(tmp_path) == synced


@pytest.mark.parametrize("content", [b"", b"no header\n", b"\xff\xfe\x00", b"<!-- style guide of today, version x -->\nhi"])
def test_damaged_copy_is_reported_and_repaired(tmp_path, snapshot, content):
    save_style_guide(tmp_path, TEXT)
    snapshot.write_bytes(content)
    with pytest.raises(StyleGuideError, match="sync the style guide again"):
        load_style_guide(tmp_path)
    assert style_guide_version(tmp_path) is None
    assert save_style_guide(tmp_path, TEXT).startswith("saved version")
    assert load_style_guide(tmp_path).text == TEXT


def test_before_the_first_sync(tmp_path):
    assert load_style_guide(tmp_path) is None
    assert style_guide_version(tmp_path) is None
