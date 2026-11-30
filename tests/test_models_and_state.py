"""Unit tests for profile validation and state file integrity."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from context_switcher.models import (
    ProfileNotFoundError,
    ProfileValidationError,
    StateError,
)
from context_switcher.profiles import list_profiles, load_profile
from context_switcher.state import STATE_FILENAME, load_state, sha256_file
from context_switcher.templates import seed_profiles


def test_list_profiles_missing_dir_returns_empty(tmp_path: Path) -> None:
    """Missing profiles directory yields an empty list rather than crashing."""
    assert list_profiles(tmp_path / "nonexistent") == []


def test_load_profile_rejects_invalid_names_and_missing(tmp_path: Path) -> None:
    """Invalid profile names raise validation errors; missing ones are not found."""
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
    (skill_dir / "SKILL.md").write_text(
        "---\nname: s1\ndescription: Test skill.\n---\n\n# skill\n",
        encoding="utf-8",
    )

    with pytest.raises(ProfileValidationError):
        load_profile(profiles_dir, "broken")

    # Replace CLAUDE.md with a regular file, then make skill file a symlink
    (prof / "CLAUDE.md").unlink()
    (prof / "CLAUDE.md").write_text("# regular\n", encoding="utf-8")
    (skill_dir / "SKILL.md").unlink()
    (skill_dir / "SKILL.md").symlink_to(external)

    with pytest.raises(ProfileValidationError):
        load_profile(profiles_dir, "broken")


def test_load_profile_requires_skill_md_and_frontmatter(tmp_path: Path) -> None:
    """Skills must contain SKILL.md with YAML frontmatter defining name and description."""
    profiles_dir = tmp_path / "profiles"
    prof = profiles_dir / "sample"
    skill_dir = prof / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)

    (prof / "profile.toml").write_text(
        'name = "sample"\ndescription = "test"\n[skills]\nenabled = ["demo-skill"]\n',
        encoding="utf-8",
    )
    (prof / "CLAUDE.md").write_text("# Sample\n", encoding="utf-8")

    # 1. Missing SKILL.md (even if another regular file exists)
    (skill_dir / "README.md").write_text("# Not a SKILL.md\n", encoding="utf-8")
    with pytest.raises(ProfileValidationError, match="demo-skill.*SKILL\\.md"):
        load_profile(profiles_dir, "sample")

    # 2. SKILL.md without frontmatter
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("# Skill: Demo\nNo frontmatter here.\n", encoding="utf-8")
    with pytest.raises(ProfileValidationError, match="frontmatter"):
        load_profile(profiles_dir, "sample")

    # 3. Unclosed frontmatter
    skill_md.write_text("---\nname: demo-skill\ndescription: Missing close.\n", encoding="utf-8")
    with pytest.raises(ProfileValidationError, match="unclosed"):
        load_profile(profiles_dir, "sample")

    # 4. Frontmatter missing description
    skill_md.write_text("---\nname: demo-skill\n---\n\n# Demo\n", encoding="utf-8")
    with pytest.raises(ProfileValidationError, match="description:"):
        load_profile(profiles_dir, "sample")

    # 5. Frontmatter missing name
    skill_md.write_text(
        "---\ndescription: Has description only.\n---\n\n# Demo\n", encoding="utf-8"
    )
    with pytest.raises(ProfileValidationError, match="name:"):
        load_profile(profiles_dir, "sample")

    # 6. Valid frontmatter succeeds
    skill_md.write_text(
        "---\nname: demo-skill\ndescription: Demo skill. Use when testing.\n---\n\n# Demo\n",
        encoding="utf-8",
    )
    loaded = load_profile(profiles_dir, "sample")
    assert loaded.enabled_skills == ["demo-skill"]


def test_shipped_profiles_have_valid_skill_frontmatter(repo_root: Path) -> None:
    """Shipped profiles/ all load and every skill declares matching name/description."""
    repo_profiles = repo_root / "profiles"
    frontmatter_re = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)

    names = list_profiles(repo_profiles)
    assert set(names) >= {"devops", "frontend"}

    for profile_name in names:
        profile = load_profile(repo_profiles, profile_name)
        for skill_name in profile.enabled_skills:
            rel_path = f"skills/{skill_name}/SKILL.md"
            disk_path = repo_profiles / profile_name / rel_path
            assert disk_path.is_file(), f"Missing shipped file: {disk_path}"
            disk_text = disk_path.read_text(encoding="utf-8")

            match = frontmatter_re.match(disk_text)
            assert match is not None, f"{rel_path} missing YAML frontmatter"
            fields: dict[str, str] = {}
            for line in match.group(1).splitlines():
                key, _, value = line.partition(":")
                fields[key.strip()] = value.strip()
            assert fields.get("name") == skill_name
            assert fields.get("description"), f"{rel_path} has empty description"


def test_seed_profiles_copies_shipped_examples(tmp_path: Path, repo_root: Path) -> None:
    """init seeds byte-identical copies of the shipped profiles and is idempotent."""
    profiles_dir = tmp_path / "seeded"
    created, skipped = seed_profiles(profiles_dir)
    assert created == ["devops", "frontend"]
    assert skipped == []

    for profile_name in created:
        source_root = repo_root / "profiles" / profile_name
        for source_file in source_root.rglob("*"):
            if not source_file.is_file():
                continue
            rel_path = source_file.relative_to(source_root)
            seeded_file = profiles_dir / profile_name / rel_path
            assert seeded_file.read_bytes() == source_file.read_bytes()

    created_again, skipped_again = seed_profiles(profiles_dir)
    assert created_again == []
    assert skipped_again == ["devops", "frontend"]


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


def test_load_profile_rejects_invalid_manifest_fields(tmp_path: Path) -> None:
    """Malformed TOML types, duplicate skills, and name mismatches are rejected."""
    profiles_dir = tmp_path / "profiles"
    prof = profiles_dir / "sample"
    prof.mkdir(parents=True)
    (prof / "CLAUDE.md").write_text("# Sample\n", encoding="utf-8")

    cases = [
        ("not valid toml [", "parse"),
        ('name = "sample"\ndescription = 7\n', "description"),
        ('name = "other"\ndescription = "x"\n', "does not match"),
        ('name = "sample"\ndescription = "x"\nskills = []\n', "must be a table"),
        (
            'name = "sample"\ndescription = "x"\n[skills]\nenabled = "skill"\n',
            "list",
        ),
        (
            'name = "sample"\ndescription = "x"\n[skills]\nenabled = ["a", "a"]\n',
            "duplicate",
        ),
        (
            'name = "sample"\ndescription = "x"\nmcp_servers = "bad"\n',
            "must be a table",
        ),
    ]

    for manifest, message in cases:
        (prof / "profile.toml").write_text(manifest, encoding="utf-8")
        with pytest.raises(ProfileValidationError, match=message):
            load_profile(profiles_dir, "sample")

    # A missing CLAUDE.md is caught after the manifest parses.
    (prof / "profile.toml").write_text(
        'name = "sample"\ndescription = "x"\n', encoding="utf-8"
    )
    (prof / "CLAUDE.md").unlink()
    with pytest.raises(ProfileValidationError, match="CLAUDE.md"):
        load_profile(profiles_dir, "sample")


def test_load_state_rejects_invalid_schema_and_entries(tmp_path: Path) -> None:
    """Unsupported schema versions and malformed state fields raise StateError."""
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    state_path = target_dir / STATE_FILENAME
    base = {
        "schema_version": 1,
        "active_profile": "devops",
        "applied_at": "2026-01-01T00:00:00Z",
        "managed_files": {},
        "managed_skills": [],
        "managed_mcps": [],
    }

    import json

    def write(**overrides: object) -> None:
        payload = base | overrides
        state_path.write_text(json.dumps(payload), encoding="utf-8")

    for overrides in (
        {"schema_version": 2},
        {"schema_version": True},
        {"active_profile": "../escape"},
        {"applied_at": ""},
        {"managed_files": []},
        {"managed_files": {"ok.txt": "not-a-digest"}},
        {"managed_skills": "skill"},
        {"managed_skills": ["bad/name"]},
        {"managed_mcps": [1]},
    ):
        write(**overrides)
        with pytest.raises(StateError):
            load_state(target_dir)
