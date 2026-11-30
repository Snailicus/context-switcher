"""Shared fixtures and host-isolation safeguards for context_switcher tests."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from context_switcher.state import sha256_file

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate every test from the host's real HOME, XDG config, env vars, and keyring."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))

    for var in ("CCENV_CLAUDE_DIR", "CCENV_PROFILES_DIR"):
        monkeypatch.delenv(var, raising=False)

    for key in list(os.environ):
        if key.startswith("CCENV_SECRET_"):
            monkeypatch.delenv(key, raising=False)

    real_which = shutil.which

    def safe_which(cmd: str, *args: object, **kwargs: object) -> str | None:
        if cmd == "secret-tool":
            return None
        return real_which(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(shutil, "which", safe_which)
    return fake_home


@pytest.fixture
def sandbox_dirs(tmp_path: Path) -> tuple[Path, Path]:
    """Return isolated (profiles_dir, target_dir) inside tmp_path."""
    profiles_dir = tmp_path / "profiles"
    target_dir = tmp_path / "claude_target"
    return profiles_dir, target_dir


@pytest.fixture
def repo_root() -> Path:
    """Return the repository root path."""
    return REPO_ROOT


@pytest.fixture
def snapshot_hashes() -> Callable[[Path], dict[str, str]]:
    """Return a helper that hashes every regular file under a directory."""

    def _snapshot(root: Path) -> dict[str, str]:
        if not root.exists():
            return {}
        result: dict[str, str] = {}
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                rel = path.relative_to(root).as_posix()
                result[rel] = sha256_file(path)
        return result

    return _snapshot
