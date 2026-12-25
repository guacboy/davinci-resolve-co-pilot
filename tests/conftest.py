"""Fixtures shared by every test folder."""

import os
import subprocess
from pathlib import Path

import pytest

GIT_CONFIG = """[user]
    name = Test
    email = test@example.invalid
[init]
    defaultBranch = main
"""


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def git(tmp_path_factory):
    """Run git without the user's settings.

    GIT_* variables are dropped because git sets them while the pre-push hook runs this suite, and
    they would point the temporary repositories back at the real one.
    """
    config = tmp_path_factory.mktemp("git") / "gitconfig"
    config.write_text(GIT_CONFIG, encoding="utf-8")
    base_env = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "PYTEST_"))}
    base_env |= {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}

    def run(cwd: Path, *args, check: bool = True, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *map(str, args)], cwd=cwd, env=base_env | env, check=check,
            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        )

    return run
