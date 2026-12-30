"""The script as a Word file, and where it is saved."""

import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

from roughcut.config import Config, Project
from roughcut.plan.spans import plan_spans
from roughcut.schemas.edit_plan import EditPlan, Intro, Keep
from roughcut.video import Video, _write_script
from roughcut.word_file import MAIN, STYLES, write_word

W = f"{{{MAIN}}}"


def read_word(path: Path) -> list[tuple[str, str]]:
    """The style and text of each paragraph. Raises when a part is not valid XML."""
    with zipfile.ZipFile(path) as file:
        assert file.testzip() is None
        parts = {name: ElementTree.fromstring(file.read(name)) for name in file.namelist()}
    known = {style.get(f"{W}styleId") for style in parts["word/styles.xml"]}
    paragraphs = []
    for paragraph in parts["word/document.xml"].iter(f"{W}p"):
        style = paragraph.find(f"{W}pPr/{W}pStyle").get(f"{W}val")
        assert style in known
        paragraphs.append((style, "".join("\n" if item.tag == f"{W}br" else item.text or "" for item in paragraph.find(f"{W}r"))))
    return paragraphs


@pytest.mark.parametrize(("text", "expected"), [
    ("a < b & c > d \"e\" 'f'", None), ("</w:t> ]]> &amp; <!--", None), ("  two  spaces\tand a tab ", None),
    ("caf\u00e9 \U0001f3ae \u65e5\u672c \u05e9\u05dc\u05d5\u05dd", None),
    ("one\ntwo\r\nthree\rfour\u2028five", "one\ntwo\nthree\nfour\nfive"), ("one\n\ntwo", None),
    ("a\x00b\x07c\x0bd\x1be\ufffff\ud800g", "abcdefg"), ("", None), ("\x00", ""),
])
def test_text_arrives_as_written(tmp_path, text, expected):
    path = tmp_path / "caf\u00e9 script v001.docx"
    write_word(path, [(style[0], text) for style in STYLES])
    assert read_word(path) == [(style[0], text if expected is None else expected) for style in STYLES]
    assert list(tmp_path.iterdir()) == [path]


def test_existing_file_is_never_replaced(tmp_path):
    path = tmp_path / "script.docx"
    path.write_bytes(b"mine")
    with path.open("rb"), pytest.raises(FileExistsError):  # open in another program
        write_word(path, [("Script", "new")])
    assert (path.read_bytes(), list(tmp_path.iterdir())) == (b"mine", [path])


@pytest.fixture
def save(tmp_path, new_recording):
    """Save the script of a plan with this intro. Returns the answer and the workspace."""
    recording = new_recording()

    def run(text: str | None = "Hello there", video_dir: Path | None = None) -> tuple[str, Path]:
        folders = {f"{name}_dir": str(tmp_path / name) for name in ("sfx", "music", "memes")}
        context = {"base_dir": tmp_path}
        config = Config.model_validate({"library": folders, "workspace_dir": str(tmp_path / "work")}, context=context)
        settings = {"video_id": "one", "resolve_project_name": "One", "raw_footage_dir": str(tmp_path / "raw"), "video_dir": str(video_dir or "")}
        made = Video(config, Project.model_validate(settings, context=context))
        made.workspace.mkdir(parents=True, exist_ok=True)
        plan = EditPlan(
            video_id="one", planner={"name": "t"}, recordings=[recording], keep=[Keep(recording="rec01", start=0, end=5, reason="speech")],
            intro=Intro(text=text, seconds=2) if text else None,
        )
        path = made.plans / "edit_plan_v002.json"
        if not path.exists() or EditPlan.load(path) != plan:  # the same plan is saved only once
            plan.save(path)
        return _write_script(made, plan, path, plan_spans(plan, [recording])), made.workspace

    return run


def test_script_goes_to_the_folder_of_the_video(save, tmp_path):
    mine = tmp_path / "My Video"
    mine.mkdir()
    path = mine / "one script v002.docx"
    assert save(None, mine)[0] == "" and not path.exists()
    answer, workspace = save(video_dir=mine)
    assert answer == f"\nscript to record: {path}"
    assert ("Script", "Hello there") in read_word(path)
    path.write_bytes(b"changed by the user")
    assert "already there" in save(video_dir=mine)[0]
    assert path.read_bytes() == b"changed by the user" and not list(workspace.glob("*.docx"))


def missing(folder: Path):
    return folder


def a_file(folder: Path):
    folder.write_text("x", encoding="utf-8")
    return folder


@pytest.mark.parametrize("make", [missing, a_file])
def test_unusable_folder_falls_back_to_the_workspace(save, tmp_path, make):
    folder = make(tmp_path / "My Video")
    for _ in range(2):  # building the same plan again must work too
        answer, workspace = save(video_dir=folder)
        path = workspace / "one script v002.docx"
        assert f"warning: the script cannot be saved in {folder}" in answer and answer.endswith(f"script to record: {path}")
        assert ("Script", "Hello there") in read_word(path)
    assert not list(tmp_path.rglob("*.partial"))


def test_folder_without_permission_to_write(save, tmp_path):
    folder = tmp_path / "My Video"
    folder.mkdir()
    user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["icacls", str(folder), "/deny", f"{user}:(WD,AD)"], check=True, capture_output=True)
    try:
        answer, workspace = save(video_dir=folder)
    finally:
        subprocess.run(["icacls", str(folder), "/remove:d", user], check=True, capture_output=True)
    assert "cannot be saved" in answer and (workspace / "one script v002.docx").is_file()
    assert list(folder.iterdir()) == []


def test_script_of_a_deleted_video_is_not_taken_for_the_new_one(save, tmp_path):
    """Plan numbers start again when a video is deleted and made again, but the script in the user's folder stays."""
    mine = tmp_path / "My Video"
    mine.mkdir()
    save("The old script", mine)
    save("Something else entirely", mine)
    scripts = [read_word(path) for path in tmp_path.rglob("*.docx")]
    assert any(("Script", "The old script") in script for script in scripts)
    assert any(("Script", "Something else entirely") in script for script in scripts)


def test_script_beside_an_old_one_is_found_again(save, tmp_path):
    mine = tmp_path / "My Video"
    mine.mkdir()
    save("The old script", mine)
    save("The new script", mine)
    second = mine / "one script v002 (2).docx"
    # Word saves by putting a new file in the place of the old one.
    draft = mine / "draft.tmp"
    draft.write_bytes(b"changed by the user")
    draft.replace(second)
    answer, _ = save("The new script", mine)
    assert answer == f"\nscript to record: {second} (already there, so it was left as it is)"
    assert second.read_bytes() == b"changed by the user"
    save("The third script", mine)
    assert [("Script", f"The {name} script") in read_word(mine / f"one script v002{number}.docx") for name, number in (("old", ""), ("third", " (3)"))] == [True] * 2
    assert len(list(mine.iterdir())) == 3
