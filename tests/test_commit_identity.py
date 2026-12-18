"""The identity guard: the pre-commit hook and the CI range check.

Each test builds a throwaway git repo under pytest's tmp_path, isolated from
the user's global and system git config.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GOOD = "62353121+azlarry@users.noreply.github.com"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    empty = tmp_path / "empty-gitconfig"
    empty.touch()
    env["GIT_CONFIG_GLOBAL"] = str(empty)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _git(repo: Path, env: dict[str, str], *args: str, check: bool = True):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, text=True, capture_output=True, check=check
    )


@pytest.fixture()
def repo(tmp_path: Path):
    env = _env(tmp_path)
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, env, "init", "-q", "-b", "main")
    _git(path, env, "config", "user.name", "Larry Stallman")
    _git(path, env, "config", "user.email", GOOD)
    _git(path, env, "config", "commit.gpgsign", "false")
    return path, env


def _commit(path: Path, env: dict[str, str], name: str, extra_env=None):
    (path / name).write_text(name)
    _git(path, env, "add", name)
    return _git(path, {**env, **(extra_env or {})}, "commit", "-q", "-m", name, check=False)


def _install_hook(path: Path, env: dict[str, str]) -> None:
    hooks = path / ".githooks"
    hooks.mkdir()
    shutil.copy2(REPO / ".githooks" / "pre-commit", hooks / "pre-commit")
    _git(path, env, "config", "core.hooksPath", ".githooks")


def test_hook_is_executable():
    assert os.access(REPO / ".githooks" / "pre-commit", os.X_OK)


def test_hook_allows_noreply_identity(repo):
    path, env = repo
    _install_hook(path, env)
    assert _commit(path, env, "a.txt").returncode == 0


def test_hook_blocks_wrong_config_email(repo):
    path, env = repo
    _install_hook(path, env)
    _git(path, env, "config", "user.email", "someone@example.com")
    result = _commit(path, env, "a.txt")
    assert result.returncode != 0
    assert "Commit blocked" in result.stderr


@pytest.mark.parametrize("var", ["GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"])
def test_hook_blocks_env_override(repo, var):
    path, env = repo
    _install_hook(path, env)
    result = _commit(path, env, "a.txt", {var: "someone@example.com"})
    assert result.returncode != 0
    assert "Commit blocked" in result.stderr


def test_ci_check_passes_and_fails_on_range(repo):
    path, env = repo  # no hook here, so a bad commit can be created
    script = str(REPO / "scripts" / "check-commit-identity.sh")
    assert _commit(path, env, "a.txt").returncode == 0
    base = _git(path, env, "rev-parse", "HEAD").stdout.strip()
    assert _commit(path, env, "b.txt").returncode == 0

    ok = subprocess.run([script, f"{base}..HEAD"], cwd=path, env=env,
                        text=True, capture_output=True)
    assert ok.returncode == 0, ok.stderr
    assert "checked 1 commit(s), 0" in ok.stdout

    bad_env = {"GIT_COMMITTER_EMAIL": "someone@example.com"}
    assert _commit(path, env, "c.txt", bad_env).returncode == 0
    bad = subprocess.run([script, f"{base}..HEAD"], cwd=path, env=env,
                         text=True, capture_output=True)
    assert bad.returncode == 1
    assert "committer=someone@example.com" in bad.stderr
