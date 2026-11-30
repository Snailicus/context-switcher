"""Unit tests for profile validation and state file integrity."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from context_switcher.models import (
    ProfileNotFoundError,
    ProfileValidationError,
    StateError,
    list_profiles,
    load_profile,
)
from context_switcher.state import STATE_FILENAME, load_state, sha256_file


def test_list_profiles_missing_dir_returns_empty(tmp_path: Path) -> None:
    """Missing profiles directory yields an empty list rather than crashing."""
    assert list_profiles(tmp_path / "nonexistent") == []


def test_load_profile_rejects_invalid_names_and_missing(tmp_path: Path) -> None:
    """Invalid profile names raise ProfileValidationError; missing ones raise ProfileNotFoundError."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()

    for bad_name in ("../escape", "bad/name", ".hidden", "has space", ""):
        with pytest.raises(ProfileValidationError):
            load_profile(profiles_dir, bad_name)

    with pytest.raises(ProfileNotFoundError):
        load_profile(profiles_dir, "missing_profile")


def test_load_profile_rejects_symlinks_and_missing_assets(tmp_path: Path) -> None:
    """Profile loader rejects symlinked CLAUDE.md and missing or symlinked skill directories."""
    profiles_dir = tmp_path / "profiles"
    prof = profiles_dir / "broken"
    prof.mkdir(parents=True)

    external = tmp_path / "external.md"
    external.write_text("# external\n", encoding="utf-8")

    (prof / "profile.toml").write_text(
        'name = "broken"\ndescription = "test"\n[skills]\nenabled = ["s1"]\n',
        encoding="utf-8",
    )
    (prof / "CLAUDE.md").symlink_to(external)
    skill_dir = prof / "skills" / "s1"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# skill\n", encoding="utf-8")

    with pytest.raises(ProfileValidationError):
        load_profile(profiles_dir, "broken")

    # Replace CLAUDE.md with a regular file, then make skill file a symlink
    (prof / "CLAUDE.md").unlink()
    (prof / "CLAUDE.md").write_text("# regular\n", encoding="utf-8")
    (skill_dir / "SKILL.md").unlink()
    (skill_dir / "SKILL.md").symlink_to(external)

    with pytest.raises(ProfileValidationError):
        load_profile(profiles_dir, "broken")


def test_load_state_rejects_corrupt_json_and_unsafe_paths(tmp_path: Path) -> None:
    """Corrupt state JSON or path traversal entries raise StateError."""
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    assert load_state(target_dir) is None

    state_path = target_dir / STATE_FILENAME
    state_path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(StateError):
        load_state(target_dir)

    state_path.write_text(
        '{"schema_version": 1, "active_profile": "devops", "applied_at": "2026-01-01T00:00:00Z", '
        '"managed_files": {"../escape.txt": "deadbeef"}, "managed_skills": [], "managed_mcps": []}',
        encoding="utf-8",
    )
    with pytest.raises(StateError):
        load_state(target_dir)


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    """sha256_file computes exact lowercase hex SHA-256 digest."""
    sample = tmp_path / "sample.bin"
    payload = b"context_switcher integrity check\n"
    sample.write_bytes(payload)
    assert sha256_file(sample) == hashlib.sha256(payload).hexdigest()
