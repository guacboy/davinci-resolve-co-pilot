"""Push from a temporary repository to a temporary remote through the real pre-push hook."""

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

MEDIA_MESSAGE = "pre-push: media files are tracked by git"
BROKEN = "def broken(:\n"
VALID = "VALUE = 1\n"


class Repo:
    def __init__(self, root: Path, git):
        self.root = root
        self.git = git

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def commit(self, files: dict[str, str]) -> None:
        self.write(files)
        # Forced, because the real .gitignore already hides media from a plain add.
        self.git(self.root, "add", "--force", "--", *files)
        self.git(self.root, "commit", "-m", "chore: test")

    def push(self) -> subprocess.CompletedProcess:
        site_packages = sysconfig.get_path("purelib")
        return self.git(self.root, "push", "origin", "main", check=False, PYTHONPATH=site_packages)

    def assert_blocked(self, message: str) -> None:
        result = self.push()
        output = result.stdout + result.stderr
        assert result.returncode != 0, f"the push went through:\n{output}"
        assert message in output
        assert self.pushed_commit() == ""

    def assert_pushed(self) -> None:
        result = self.push()
        assert result.returncode == 0, result.stdout + result.stderr
        assert self.pushed_commit() == self.git(self.root, "rev-parse", "main").stdout

    def pushed_commit(self) -> str:
        return self.git(self.root.parent / "remote.git", "for-each-ref", "--format=%(objectname)").stdout


@pytest.fixture
def repo(tmp_path, git, repo_root) -> Repo:
    root = tmp_path / "repo"
    git(tmp_path, "init", "--bare", "remote.git")
    git(tmp_path, "init", root)
    git(root, "remote", "add", "origin", tmp_path / "remote.git")
    git(root, "config", "core.hooksPath", (repo_root / "scripts" / "hooks").as_posix())

    # The launcher and its config are enough for a working virtual environment.
    scripts = root / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    shutil.copy(sys.executable, scripts / "python.exe")
    shutil.copy(Path(sys.prefix) / "pyvenv.cfg", root / ".venv")

    repo = Repo(root, git)
    repo.commit({".gitignore": (repo_root / ".gitignore").read_text(encoding="utf-8")})
    return repo


@pytest.mark.parametrize("files", [
    pytest.param({}, id="no python files"),
    pytest.param({"src/my module.py": VALID, "tests/test_ok.py": "def test_ok():\n    pass\n"}, id="valid code and tests"),
    pytest.param({"notes.mkv.txt": "", "mp4": "", "docs/wav.md": "", "src/mp3.py": VALID}, id="names that only look like media"),
])
def test_clean_repo_is_pushed(repo, files):
    repo.commit({"notes.md": "", **files})
    repo.assert_pushed()


@pytest.mark.parametrize("name", [
    "clip.mkv",
    "CLIP.MKV",
    "2026-01-01 10-00-00.Mp4",
    "deep folder/sub folder/backup.DRP",
    "caf\u00e9.mkv",
    "\u6620\u50cf/clip.wav",
    "obs recording.flv",
])
def test_tracked_media_blocks_push(repo, name):
    repo.commit({name: ""})
    repo.assert_blocked(MEDIA_MESSAGE)


def test_media_deleted_in_a_later_commit_blocks_push(repo):
    """The file is gone from the last commit, but the push still uploads it."""
    repo.commit({"clip.mkv": "video"})
    repo.git(repo.root, "rm", "clip.mkv")
    repo.git(repo.root, "commit", "-m", "chore: remove clip")
    repo.assert_blocked("clip.mkv")


@pytest.mark.parametrize("files", [
    pytest.param({"broken.py": BROKEN}, id="single file"),
    pytest.param({"a.py": VALID, "my module.py": BROKEN, "z.py": VALID}, id="one of several, with a space"),
    pytest.param({"caf\u00e9.py": BROKEN}, id="non-ascii name"),
])
def test_python_that_does_not_compile_blocks_push(repo, files):
    repo.commit(files)
    repo.assert_blocked("SyntaxError")


def test_broken_commit_blocks_push_when_only_the_working_copy_is_fixed(repo):
    repo.commit({"module.py": BROKEN})
    repo.write({"module.py": VALID})
    repo.assert_blocked("SyntaxError")


def test_uncommitted_deletion_does_not_block_a_valid_push(repo):
    repo.commit({"module.py": VALID})
    (repo.root / "module.py").unlink()
    repo.assert_pushed()


def test_missing_venv_blocks_push(repo):
    shutil.rmtree(repo.root / ".venv")
    repo.assert_blocked("pre-push: .venv is missing")


@pytest.mark.parametrize(("test_code", "message"), [
    pytest.param("def test_bad():\n    assert 1 == 2\n", "1 failed", id="failing test"),
    pytest.param("import module_that_does_not_exist\n", "ModuleNotFoundError", id="collection error"),
])
def test_failing_pytest_blocks_push(repo, test_code, message):
    repo.commit({"tests/test_bad.py": test_code})
    repo.assert_blocked(message)


@pytest.mark.parametrize(("test_code", "message"), [
    pytest.param("def test_bad():\n    assert 1 == 2\n", "1 failed", id="failing test"),
    pytest.param("import module_that_does_not_exist\n", "ModuleNotFoundError", id="collection error"),
    pytest.param("import os\n\n\ndef test_bad():\n    os._exit(3)\n", "failed to push", id="crash"),
])
def test_one_bad_file_among_good_unit_tests_blocks_push(repo, test_code, message):
    """These run next to each other, so the result of one must not hide the others."""
    good = {f"tests/unit/test_{name}.py": "def test_ok():\n    pass\n" for name in ("a", "z")}
    repo.commit(good | {"tests/unit/deep/test_my file.py": test_code, "tests/unit/test_none.py": ""})
    repo.assert_blocked(message)


def test_leftover_tests_folder_does_not_block_push(repo):
    """Switching to a branch without tests leaves tests/__pycache__ behind."""
    repo.write({"tests/__pycache__/test_old.cpython-312.pyc": ""})
    repo.assert_pushed()
