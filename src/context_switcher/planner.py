"""File staging, conflict detection, backup, and cleanup helpers."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from context_switcher.constants import BACKUP_DIRNAME
from context_switcher.models import (
    ManagedState,
    ProfileSpec,
    ProfileValidationError,
    StateError,
)
from context_switcher.state import (
    has_symlink_component,
    has_symlink_parent,
    iter_parent_segments,
    sha256_file,
    validate_rel_path,
)

PlannedFiles = dict[str, tuple[bytes, int]]


def stage_profile_files(profile: ProfileSpec, mcp_json_text: str) -> PlannedFiles:
    """Read all files for `profile` into memory with their target modes."""
    planned: PlannedFiles = {
        "CLAUDE.md": (profile.claude_md_path.read_bytes(), 0o644),
        "mcp.json": (mcp_json_text.encode("utf-8"), 0o600),
    }

    skills_root = profile.root_dir / "skills"
    for skill in profile.enabled_skills:
        skill_dir = skills_root / skill
        for dirpath, dirnames, filenames in skill_dir.walk(follow_symlinks=False):
            dirnames.sort()
            filenames.sort()
            for dirname in dirnames:
                if (dirpath / dirname).is_symlink():
                    raise ProfileValidationError(
                        f"Profile {profile.name!r}: symlink not allowed inside skill "
                        f"{skill!r}: {dirpath / dirname}"
                    )
            for filename in filenames:
                src_file = dirpath / filename
                if src_file.is_symlink() or not src_file.is_file():
                    raise ProfileValidationError(
                        f"Profile {profile.name!r}: invalid file inside skill "
                        f"{skill!r}: {src_file}"
                    )
                rel_inside = src_file.relative_to(skill_dir).as_posix()
                rel_path = f"skills/{skill}/{rel_inside}"
                validate_rel_path(rel_path)
                mode = 0o755 if (src_file.stat().st_mode & 0o111) else 0o644
                planned[rel_path] = (src_file.read_bytes(), mode)

    return planned


def collect_conflicts(
    target_dir: Path,
    old_state: ManagedState | None,
    enabled_skills: list[str],
    planned_files: PlannedFiles,
) -> list[str]:
    """Detect local drift, untracked skill files, and unmanaged collisions."""
    conflicts: list[str] = []
    seen: set[str] = set()

    def add_conflict(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            conflicts.append(msg)

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    skills_dir = target_dir / "skills"

    # 1. Outgoing tracked files: present on disk (or symlink) must match expected SHA-256.
    for rel_path, expected_sha in sorted(old_managed_files.items()):
        disk_path = target_dir / rel_path
        if has_symlink_component(target_dir, rel_path):
            add_conflict(f"Managed file path contains a symlink: {rel_path}")
        elif disk_path.exists():
            if not disk_path.is_file():
                add_conflict(f"Managed file replaced by non-file: {rel_path}")
            elif sha256_file(disk_path) != expected_sha:
                add_conflict(f"Managed file modified locally: {rel_path}")

    # 2. Outgoing managed skill directories: must not contain untracked files or symlinks.
    if old_managed_skills and skills_dir.is_symlink():
        add_conflict("Managed skills root is a symlink: skills")
    elif old_managed_skills and skills_dir.exists() and not skills_dir.is_dir():
        add_conflict("Managed skills root is not a directory: skills")
    else:
        for old_skill in sorted(old_managed_skills):
            skill_dir = skills_dir / old_skill
            if skill_dir.is_symlink():
                add_conflict(f"Managed skill directory replaced by symlink: skills/{old_skill}")
            elif skill_dir.exists() and not skill_dir.is_dir():
                add_conflict(f"Managed skill directory replaced by file: skills/{old_skill}")
            elif skill_dir.is_dir():
                for dirpath, dirnames, filenames in skill_dir.walk(follow_symlinks=False):
                    dirnames.sort()
                    filenames.sort()
                    for dirname in dirnames:
                        if (dirpath / dirname).is_symlink():
                            rel = (dirpath / dirname).relative_to(target_dir).as_posix()
                            add_conflict(
                                f"Untracked symlink inside managed skill directory: {rel}"
                            )
                    for filename in filenames:
                        fpath = dirpath / filename
                        rel = fpath.relative_to(target_dir).as_posix()
                        if rel not in old_managed_files:
                            add_conflict(f"Untracked file inside managed skill directory: {rel}")

    # 3. Incoming planned files: parents must be real directories, leaves must not collide.
    for rel_path in sorted(planned_files):
        for segment in iter_parent_segments(target_dir, rel_path):
            rel_dir = segment.relative_to(target_dir).as_posix()
            if segment.is_symlink():
                add_conflict(f"Directory path is a symlink: {rel_dir}")
                break
            if segment.exists() and not segment.is_dir():
                add_conflict(f"Directory path is blocked by a non-directory: {rel_dir}")
                break
        disk_path = target_dir / rel_path
        if (disk_path.exists() or disk_path.is_symlink()) and rel_path not in old_managed_files:
            add_conflict(f"Unmanaged file would be overwritten: {rel_path}")

    # 4. Incoming enabled skill directories: must not collide with unmanaged skill directories.
    if enabled_skills:
        if skills_dir.is_symlink():
            add_conflict("Directory path is a symlink: skills")
        elif skills_dir.exists() and not skills_dir.is_dir():
            add_conflict("Directory path is blocked by a non-directory: skills")
        else:
            for skill in sorted(enabled_skills):
                skill_dir = skills_dir / skill
                if (
                    skill_dir.exists() or skill_dir.is_symlink()
                ) and skill not in old_managed_skills:
                    add_conflict(f"Unmanaged skill directory exists: skills/{skill}")

    return conflicts


def prune_empty_dirs(root: Path) -> None:
    """Remove empty subdirectories bottom-up and remove `root` itself if empty."""
    if root.is_symlink() or not root.is_dir():
        return
    for current, _dirnames, _filenames in root.walk(top_down=False, follow_symlinks=False):
        if current.is_symlink():
            continue
        try:
            if not any(current.iterdir()):
                current.rmdir()
        except OSError:
            pass


def remove_untracked_in_managed_skill(
    target_dir: Path,
    skill_dir: Path,
    keep_paths: set[str],
) -> None:
    """Remove files/symlinks inside a managed skill dir that are not in `keep_paths`."""
    if skill_dir.is_symlink() or skill_dir.is_file():
        skill_dir.unlink()
        return
    if not skill_dir.is_dir():
        return

    for current, dirnames, filenames in skill_dir.walk(top_down=False, follow_symlinks=False):
        for filename in filenames:
            fpath = current / filename
            rel = fpath.relative_to(target_dir).as_posix()
            if rel not in keep_paths or fpath.is_symlink():
                fpath.unlink(missing_ok=True)
        for dirname in dirnames:
            sub = current / dirname
            if sub.is_symlink():
                sub.unlink(missing_ok=True)
    prune_empty_dirs(skill_dir)


def _add_file_or_tree(target_dir: Path, rel_path: str, to_backup: set[str]) -> None:
    """Collect regular files at `rel_path` (recursively) without following symlinks."""
    if has_symlink_component(target_dir, rel_path):
        return
    disk_path = target_dir / rel_path
    if disk_path.is_file():
        to_backup.add(rel_path)
    elif disk_path.is_dir():
        for dirpath, dirnames, filenames in disk_path.walk(follow_symlinks=False):
            dirnames[:] = [d for d in sorted(dirnames) if not (dirpath / d).is_symlink()]
            for filename in sorted(filenames):
                fpath = dirpath / filename
                if not fpath.is_symlink() and fpath.is_file():
                    to_backup.add(fpath.relative_to(target_dir).as_posix())


def backup_conflicting_files(
    target_dir: Path,
    old_state: ManagedState | None,
    enabled_skills: list[str],
    planned_files: PlannedFiles,
) -> Path | None:
    """Copy existing regular files that a forced operation will overwrite or remove.

    Preserves relative paths and file mode bits under
    ``<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/``. Symlinks are never followed.
    Returns the created backup directory, or ``None`` if no regular files were backed up.
    """
    to_backup: set[str] = set()

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    new_skills = set(enabled_skills)
    skills_dir = target_dir / "skills"

    # 1. Drifted (or non-file-replaced) outgoing managed files.
    for rel_path, expected_sha in sorted(old_managed_files.items()):
        if has_symlink_component(target_dir, rel_path):
            continue
        disk_path = target_dir / rel_path
        if not disk_path.exists():
            continue
        if not disk_path.is_file() or sha256_file(disk_path) != expected_sha:
            _add_file_or_tree(target_dir, rel_path, to_backup)

    # 2. Untracked files inside outgoing managed skill directories.
    if old_managed_skills and not skills_dir.is_symlink():
        if skills_dir.is_file():
            to_backup.add("skills")
        elif skills_dir.is_dir():
            for old_skill in sorted(old_managed_skills):
                skill_dir = skills_dir / old_skill
                if skill_dir.is_symlink() or not skill_dir.exists():
                    continue
                if skill_dir.is_file():
                    to_backup.add(f"skills/{old_skill}")
                elif skill_dir.is_dir():
                    for dirpath, dirnames, filenames in skill_dir.walk(follow_symlinks=False):
                        dirnames[:] = [
                            d for d in sorted(dirnames) if not (dirpath / d).is_symlink()
                        ]
                        for filename in sorted(filenames):
                            fpath = dirpath / filename
                            if not fpath.is_symlink() and fpath.is_file():
                                rel = fpath.relative_to(target_dir).as_posix()
                                if rel not in old_managed_files:
                                    to_backup.add(rel)

    # 3. Unmanaged files/dirs colliding with incoming planned files (and blocking parent files).
    for rel_path in sorted(planned_files):
        for segment in iter_parent_segments(target_dir, rel_path):
            if segment.is_symlink():
                break
            if segment.exists() and not segment.is_dir():
                if segment.is_file():
                    to_backup.add(segment.relative_to(target_dir).as_posix())
                break
        if rel_path not in old_managed_files:
            _add_file_or_tree(target_dir, rel_path, to_backup)

    # 4. Unmanaged skill directories colliding with incoming enabled skills.
    if new_skills and not skills_dir.is_symlink():
        if skills_dir.is_file():
            to_backup.add("skills")
        elif skills_dir.is_dir():
            for incoming_skill in sorted(new_skills - old_managed_skills):
                _add_file_or_tree(target_dir, f"skills/{incoming_skill}", to_backup)

    if not to_backup:
        return None

    backup_root = target_dir / BACKUP_DIRNAME
    if backup_root.is_symlink() or (backup_root.exists() and not backup_root.is_dir()):
        raise StateError(f"Backup path exists and is not a directory: {backup_root}")

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = backup_root / stamp
    suffix = 1
    while backup_dir.exists() or backup_dir.is_symlink():
        backup_dir = backup_root / f"{stamp}-{suffix}"
        suffix += 1

    backup_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(backup_dir, 0o700)
    for rel_path in sorted(to_backup):
        src = target_dir / rel_path
        dst = backup_dir / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    return backup_dir


def clear_blocking_parents(target_dir: Path, rel_path: str) -> None:
    """When force=True, remove any symlink or file blocking a parent dir along `rel_path`."""
    for segment in iter_parent_segments(target_dir, rel_path):
        if segment.is_symlink() or (segment.exists() and not segment.is_dir()):
            segment.unlink()


def remove_outgoing_managed(
    target_dir: Path,
    old_managed_files: dict[str, str],
    old_managed_skills: set[str],
    *,
    keep_files: set[str],
    keep_skills: set[str],
    force: bool,
    clear_skills_root: bool,
) -> tuple[list[str], list[str]]:
    """Remove managed files and skills that are not in `keep_*`.

    Returns ``(files_removed, skills_removed)``. Managed skills are removed
    recursively only with ``force=True``; otherwise only empty directories are pruned.
    """
    files_removed: list[str] = []
    for rel_path in sorted(set(old_managed_files) - keep_files):
        if has_symlink_parent(target_dir, rel_path):
            continue
        disk_path = target_dir / rel_path
        if disk_path.is_symlink() or disk_path.is_file():
            disk_path.unlink()
            files_removed.append(rel_path)
        elif disk_path.is_dir() and force:
            shutil.rmtree(disk_path)
            files_removed.append(rel_path)

    skills_root = target_dir / "skills"
    if clear_skills_root and (
        skills_root.is_symlink() or (skills_root.exists() and not skills_root.is_dir())
    ):
        skills_root.unlink()

    skills_removed = sorted(old_managed_skills - keep_skills)
    for old_skill in skills_removed:
        skill_dir = skills_root / old_skill
        if force:
            if skill_dir.is_symlink() or skill_dir.is_file():
                skill_dir.unlink()
            elif skill_dir.is_dir():
                shutil.rmtree(skill_dir)
        else:
            prune_empty_dirs(skill_dir)

    return files_removed, skills_removed


def prune_skills_root(target_dir: Path) -> None:
    """Remove `target_dir/skills` if it is an empty real directory."""
    skills_root = target_dir / "skills"
    if (
        skills_root.exists()
        and not skills_root.is_symlink()
        and skills_root.is_dir()
        and not any(skills_root.iterdir())
    ):
        skills_root.rmdir()
