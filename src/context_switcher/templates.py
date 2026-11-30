"""Bundled example profiles and seeding helpers for context_switcher."""

from __future__ import annotations

import shutil
from pathlib import Path

from context_switcher.models import ContextSwitcherError

BUNDLED_PROFILE_NAMES = ("devops", "frontend")


def _bundled_profiles_root() -> Path:
    """Return the directory containing the shipped example profiles."""
    packaged = Path(__file__).resolve().parent / "bundled_profiles"
    if packaged.is_dir():
        return packaged

    repo_profiles = Path(__file__).resolve().parents[2] / "profiles"
    if repo_profiles.is_dir():
        return repo_profiles

    raise ContextSwitcherError(
        "Bundled example profiles were not found. Reinstall context-switcher or "
        "point --profiles-dir at an existing profiles directory."
    )


def _profile_source_dirs(root: Path) -> list[Path]:
    """Return the bundled profile directories under `root`."""
    source_dirs: list[Path] = []
    missing: list[str] = []
    for profile_name in BUNDLED_PROFILE_NAMES:
        entry = root / profile_name
        if entry.is_dir() and not entry.is_symlink() and (entry / "profile.toml").is_file():
            source_dirs.append(entry)
        else:
            missing.append(profile_name)

    if missing:
        raise ContextSwitcherError(
            f"Bundled profile files are missing for: {', '.join(missing)}."
        )

    return source_dirs


def seed_profiles(
    profiles_dir: Path,
    *,
    force: bool = False,
) -> tuple[list[str], list[str]]:
    """Seed bundled example profiles into ``profiles_dir``.

    Existing profile directories are preserved unless ``force=True``.
    Returns ``(created_profiles, skipped_profiles)``.
    """
    profiles_dir.mkdir(parents=True, exist_ok=True)
    source_root = _bundled_profiles_root()
    created: list[str] = []
    skipped: list[str] = []

    for source_dir in _profile_source_dirs(source_root):
        profile_name = source_dir.name
        dest_dir = profiles_dir / profile_name
        exists = dest_dir.exists() or dest_dir.is_symlink()

        # Never delete the source tree when --profiles-dir points at it directly.
        if dest_dir.resolve() == source_dir.resolve():
            skipped.append(profile_name)
            continue

        if exists and not force:
            skipped.append(profile_name)
            continue

        if exists:
            if dest_dir.is_symlink() or dest_dir.is_file():
                dest_dir.unlink()
            else:
                shutil.rmtree(dest_dir)

        shutil.copytree(source_dir, dest_dir)
        created.append(profile_name)

    return created, skipped
