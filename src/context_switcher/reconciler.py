"""Declarative, fail-closed profile reconciliation engine."""

from __future__ import annotations

import difflib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from context_switcher.models import (
    DeactivateReport,
    DiffReport,
    DriftConflictError,
    ManagedState,
    ProfileSpec,
    ProfileValidationError,
    ReconcileReport,
    StateError,
    load_profile,
)
from context_switcher.secrets import (
    SecretResolver,
    extract_secret_keys,
    render_mcp_config,
    resolve_all_secrets,
)
from context_switcher.state import (
    STATE_FILENAME,
    atomic_write_bytes,
    has_symlink_component,
    load_state,
    save_state,
    sha256_bytes,
    sha256_file,
    validate_rel_path,
)


def _stage_profile_files(
    profile: ProfileSpec,
    mcp_json_text: str,
) -> dict[str, tuple[bytes, int]]:
    """Read all files for `profile` into memory with their target modes."""
    planned: dict[str, tuple[bytes, int]] = {}
    planned["CLAUDE.md"] = (profile.claude_md_path.read_bytes(), 0o644)
    planned["mcp.json"] = (mcp_json_text.encode("utf-8"), 0o600)

    skills_root = profile.root_dir / "skills"
    for skill in profile.enabled_skills:
        skill_dir = skills_root / skill
        for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
            dirnames.sort()
            filenames.sort()
            current = Path(dirpath)
            for dirname in dirnames:
                if (current / dirname).is_symlink():
                    raise ProfileValidationError(
                        f"Profile {profile.name!r}: symlink not allowed inside skill "
                        f"{skill!r}: {current / dirname}"
                    )
            for filename in filenames:
                src_file = current / filename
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


def _check_parent_components(
    target_dir: Path,
    rel_path: str,
    conflicts: list[str],
    seen: set[str],
) -> None:
    """Flag any intermediate parent segment along `rel_path` that is a symlink or non-dir."""
    parts = PurePosixPath(rel_path).parts[:-1]
    current = target_dir
    rel_parts: list[str] = []
    for part in parts:
        current = current / part
        rel_parts.append(part)
        rel_dir = "/".join(rel_parts)
        if current.is_symlink():
            msg = f"Directory path is a symlink: {rel_dir}"
            if msg not in seen:
                seen.add(msg)
                conflicts.append(msg)
            return
        if current.exists() and not current.is_dir():
            msg = f"Directory path is blocked by a non-directory: {rel_dir}"
            if msg not in seen:
                seen.add(msg)
                conflicts.append(msg)
            return


def _collect_conflicts(
    target_dir: Path,
    old_state: ManagedState | None,
    profile: ProfileSpec,
    planned_files: dict[str, tuple[bytes, int]],
) -> list[str]:
    """Detect all local drift, untracked skill files, and unmanaged collisions."""
    conflicts: list[str] = []
    seen: set[str] = set()

    def add_conflict(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            conflicts.append(msg)

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()

    # 1. Outgoing tracked files: present on disk (or symlink) must match expected SHA-256.
    for rel_path, expected_sha in sorted(old_managed_files.items()):
        disk_path = target_dir / rel_path
        if has_symlink_component(target_dir, rel_path):
            add_conflict(f"Managed file path contains a symlink: {rel_path}")
        elif disk_path.exists():
            if not disk_path.is_file():
                add_conflict(f"Managed file replaced by non-file: {rel_path}")
            else:
                actual_sha = sha256_file(disk_path)
                if actual_sha != expected_sha:
                    add_conflict(f"Managed file modified locally: {rel_path}")

    # 2. Outgoing managed skill directories: must not contain untracked files or symlinks.
    skills_dir = target_dir / "skills"
    if old_managed_skills and skills_dir.is_symlink():
        add_conflict("Managed skills root is a symlink: skills")
    elif old_managed_skills and skills_dir.exists() and not skills_dir.is_dir():
        add_conflict("Managed skills root is not a directory: skills")
    else:
        for old_skill in sorted(old_managed_skills):
            skill_dir = skills_dir / old_skill
            if skill_dir.is_symlink():
                add_conflict(f"Managed skill directory replaced by symlink: skills/{old_skill}")
            elif skill_dir.exists():
                if not skill_dir.is_dir():
                    add_conflict(f"Managed skill directory replaced by file: skills/{old_skill}")
                else:
                    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
                        dirnames.sort()
                        filenames.sort()
                        current = Path(dirpath)
                        for dirname in dirnames:
                            sub = current / dirname
                            if sub.is_symlink():
                                rel = sub.relative_to(target_dir).as_posix()
                                add_conflict(
                                    f"Untracked symlink inside managed skill directory: {rel}"
                                )
                        for filename in filenames:
                            fpath = current / filename
                            rel = fpath.relative_to(target_dir).as_posix()
                            if rel not in old_managed_files:
                                add_conflict(
                                    f"Untracked file inside managed skill directory: {rel}"
                                )

    # 3. Incoming planned files: must not collide with unmanaged existing files/dirs/symlinks.
    for rel_path in sorted(planned_files):
        _check_parent_components(target_dir, rel_path, conflicts, seen)
        disk_path = target_dir / rel_path
        if (disk_path.exists() or disk_path.is_symlink()) and rel_path not in old_managed_files:
            add_conflict(f"Unmanaged file would be overwritten: {rel_path}")

    # 4. Incoming enabled skill directories: must not collide with unmanaged skill directories.
    if profile.enabled_skills:
        if skills_dir.is_symlink():
            add_conflict("Directory path is a symlink: skills")
        elif skills_dir.exists() and not skills_dir.is_dir():
            add_conflict("Directory path is blocked by a non-directory: skills")
        else:
            for skill in sorted(profile.enabled_skills):
                skill_dir = skills_dir / skill
                if (
                    skill_dir.exists() or skill_dir.is_symlink()
                ) and skill not in old_managed_skills:
                    add_conflict(f"Unmanaged skill directory exists: skills/{skill}")

    return conflicts


def _prune_empty_dirs_bottom_up(root: Path) -> None:
    """Remove empty subdirectories bottom-up and remove `root` itself if empty."""
    if root.is_symlink() or not root.exists() or not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
        current = Path(dirpath)
        if current.is_symlink():
            continue
        try:
            if not any(current.iterdir()):
                current.rmdir()
        except OSError:
            pass


def _remove_untracked_in_managed_skill(
    target_dir: Path,
    skill_dir: Path,
    keep_paths: set[str],
) -> None:
    """Remove files/symlinks inside a managed skill dir that are not in `keep_paths`."""
    if skill_dir.is_symlink() or skill_dir.is_file():
        skill_dir.unlink()
        return
    if not skill_dir.exists() or not skill_dir.is_dir():
        return

    for dirpath, dirnames, filenames in os.walk(skill_dir, topdown=False, followlinks=False):
        current = Path(dirpath)
        for filename in filenames:
            fpath = current / filename
            rel = fpath.relative_to(target_dir).as_posix()
            if rel not in keep_paths or fpath.is_symlink():
                fpath.unlink(missing_ok=True)
        for dirname in dirnames:
            sub = current / dirname
            if sub.is_symlink():
                sub.unlink(missing_ok=True)
    _prune_empty_dirs_bottom_up(skill_dir)


BACKUP_DIRNAME = ".ccenv-backup"


def _backup_conflicting_files(
    target_dir: Path,
    old_state: ManagedState | None,
    profile: ProfileSpec,
    planned_files: dict[str, tuple[bytes, int]],
) -> Path | None:
    """Copy existing regular files that a forced operation will overwrite or remove.

    Preserves relative paths and file mode bits under
    ``<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/``. Symlinks are never followed.
    Returns the created backup directory, or ``None`` if no regular files were backed up.
    """
    to_backup: set[str] = set()

    def add_file_or_tree(rel_path: str) -> None:
        if has_symlink_component(target_dir, rel_path):
            return
        disk_path = target_dir / rel_path
        if disk_path.is_file():
            to_backup.add(rel_path)
        elif disk_path.is_dir():
            for dirpath, dirnames, filenames in os.walk(disk_path, followlinks=False):
                current = Path(dirpath)
                dirnames[:] = [d for d in sorted(dirnames) if not (current / d).is_symlink()]
                for filename in sorted(filenames):
                    fpath = current / filename
                    if not fpath.is_symlink() and fpath.is_file():
                        to_backup.add(fpath.relative_to(target_dir).as_posix())

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    new_skills = set(profile.enabled_skills)

    # 1. Drifted (or non-file-replaced) outgoing managed files.
    for rel_path, expected_sha in sorted(old_managed_files.items()):
        if has_symlink_component(target_dir, rel_path):
            continue
        disk_path = target_dir / rel_path
        if not disk_path.exists():
            continue
        if not disk_path.is_file() or sha256_file(disk_path) != expected_sha:
            add_file_or_tree(rel_path)

    # 2. Untracked files inside outgoing managed skill directories.
    skills_dir = target_dir / "skills"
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
                    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
                        current = Path(dirpath)
                        dirnames[:] = [
                            d for d in sorted(dirnames) if not (current / d).is_symlink()
                        ]
                        for filename in sorted(filenames):
                            fpath = current / filename
                            if not fpath.is_symlink() and fpath.is_file():
                                rel = fpath.relative_to(target_dir).as_posix()
                                if rel not in old_managed_files:
                                    to_backup.add(rel)

    # 3. Unmanaged files/dirs colliding with incoming planned files (and blocking parent files).
    for rel_path in sorted(planned_files):
        current = target_dir
        rel_parts: list[str] = []
        for part in PurePosixPath(rel_path).parts[:-1]:
            current = current / part
            rel_parts.append(part)
            if current.is_symlink():
                break
            if current.exists() and not current.is_dir():
                if current.is_file():
                    to_backup.add("/".join(rel_parts))
                break
        if rel_path not in old_managed_files:
            add_file_or_tree(rel_path)

    # 4. Unmanaged skill directories colliding with incoming enabled skills.
    if new_skills and not skills_dir.is_symlink():
        if skills_dir.is_file():
            to_backup.add("skills")
        elif skills_dir.is_dir():
            for incoming_skill in sorted(new_skills - old_managed_skills):
                add_file_or_tree(f"skills/{incoming_skill}")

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


def _clear_blocking_parents(target_dir: Path, rel_path: str) -> None:
    """When force=True, remove any symlink or file blocking a parent dir along `rel_path`."""
    current = target_dir
    for part in PurePosixPath(rel_path).parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            current.unlink()


def apply_profile(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
    *,
    force: bool = False,
    resolver: SecretResolver | None = None,
) -> ReconcileReport:
    """Apply a profile declaratively and atomically to `target_dir`."""
    profiles_root = Path(profiles_dir)
    target_root = Path(target_dir)

    # Step 1: Preflight (fail-closed, zero disk mutations in target_dir).
    if (target_root.exists() or target_root.is_symlink()) and not target_root.is_dir():
        raise StateError(f"Target path exists and is not a directory: {target_root}")

    profile = load_profile(profiles_root, profile_name)
    secret_keys = extract_secret_keys(profile.mcp_servers)
    resolved_secrets = resolve_all_secrets(secret_keys, resolver=resolver)
    mcp_json_text = render_mcp_config(profile.mcp_servers, resolved_secrets)
    planned_files = _stage_profile_files(profile, mcp_json_text)

    corrupt_state_note: str | None = None
    try:
        old_state = load_state(target_root)
    except StateError:
        if not force:
            raise
        old_state = None
        corrupt_state_note = f"Corrupt state file overwritten: {STATE_FILENAME}"

    # Step 2: Drift & collision check (still zero disk mutations in target_dir).
    conflicts = _collect_conflicts(target_root, old_state, profile, planned_files)
    if conflicts and not force:
        raise DriftConflictError(conflicts=conflicts, target_dir=target_root)

    forced_overwrites: list[str] = []
    if force:
        if corrupt_state_note is not None:
            forced_overwrites.append(corrupt_state_note)
        forced_overwrites.extend(conflicts)

    # Step 3: Back up conflicting regular files before mutating target_dir.
    backup_dir = (
        _backup_conflicting_files(target_root, old_state, profile, planned_files)
        if force and conflicts
        else None
    )

    # Step 4: Clean removal of outgoing managed files & atomic apply of incoming files.
    target_root.mkdir(parents=True, exist_ok=True)

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    new_skills = set(profile.enabled_skills)
    removed_skills = sorted(old_managed_skills - new_skills)

    files_removed: list[str] = []
    outgoing_only_files = sorted(set(old_managed_files) - set(planned_files))
    for rel_path in outgoing_only_files:
        if _has_parent_symlink(target_root, rel_path):
            continue
        disk_path = target_root / rel_path
        if disk_path.is_symlink() or disk_path.is_file():
            disk_path.unlink()
            files_removed.append(rel_path)
        elif disk_path.is_dir() and force:
            shutil.rmtree(disk_path)
            files_removed.append(rel_path)

    skills_root = target_root / "skills"
    if force and (skills_root.is_symlink() or (skills_root.exists() and not skills_root.is_dir())):
        skills_root.unlink()

    # Clean removed outgoing skill directories.
    for old_skill in removed_skills:
        skill_dir = skills_root / old_skill
        if force:
            if skill_dir.is_symlink() or skill_dir.is_file():
                skill_dir.unlink()
            elif skill_dir.is_dir():
                shutil.rmtree(skill_dir)
        else:
            _prune_empty_dirs_bottom_up(skill_dir)

    # Clean empty subdirs (and untracked files when force=True) inside retained managed skills.
    for kept_skill in sorted(old_managed_skills & new_skills):
        skill_dir = skills_root / kept_skill
        if force:
            _remove_untracked_in_managed_skill(target_root, skill_dir, set(planned_files))
        else:
            _prune_empty_dirs_bottom_up(skill_dir)

    # When force=True, clear any pre-existing unmanaged directory for an incoming skill
    # so no stale unmanaged files linger inside the newly managed skill directory.
    if force:
        for incoming_skill in sorted(new_skills - old_managed_skills):
            skill_dir = skills_root / incoming_skill
            if skill_dir.is_symlink() or skill_dir.is_file():
                skill_dir.unlink()
            elif skill_dir.is_dir():
                shutil.rmtree(skill_dir)

    # Write all incoming planned files atomically.
    files_written: list[str] = []
    new_managed_files: dict[str, str] = {}
    for rel_path in sorted(planned_files):
        content_bytes, mode = planned_files[rel_path]
        disk_path = target_root / rel_path
        if force:
            _clear_blocking_parents(target_root, rel_path)
            if disk_path.is_dir() and not disk_path.is_symlink():
                shutil.rmtree(disk_path)
        atomic_write_bytes(disk_path, content_bytes, mode=mode)
        new_managed_files[rel_path] = sha256_bytes(content_bytes)
        files_written.append(rel_path)

    # Prune `target_dir / "skills"` ONLY if it exists as a regular dir and is completely empty.
    if (
        skills_root.exists()
        and not skills_root.is_symlink()
        and skills_root.is_dir()
        and not any(skills_root.iterdir())
    ):
        skills_root.rmdir()

    # Atomically write `.ccenv-state.json` (contains zero secret values).
    applied_at = datetime.now(UTC).isoformat()
    new_state = ManagedState(
        active_profile=profile.name,
        applied_at=applied_at,
        managed_files=new_managed_files,
        managed_skills=list(profile.enabled_skills),
        managed_mcps=sorted(profile.mcp_servers.keys()),
        schema_version=1,
    )
    save_state(target_root, new_state)

    return ReconcileReport(
        previous_profile=old_state.active_profile if old_state is not None else None,
        active_profile=profile.name,
        target_dir=target_root,
        files_written=files_written,
        files_removed=sorted(files_removed),
        skills_installed=list(profile.enabled_skills),
        skills_removed=removed_skills,
        mcps_configured=sorted(profile.mcp_servers.keys()),
        forced_overwrites=forced_overwrites,
        backup_dir=backup_dir,
    )


_SECRET_DIFF_EXCLUDED = frozenset({"mcp.json"})


def _has_parent_symlink(root: Path, rel_path: str) -> bool:
    """Return True if any parent directory along `rel_path` under `root` is a symlink."""
    current = root
    for part in PurePosixPath(rel_path).parts[:-1]:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _make_unified_diff(
    rel_path: str,
    old_bytes: bytes | None,
    new_bytes: bytes | None,
) -> str | None:
    """Return a unified diff string for non-secret UTF-8 files, or None if skipped."""
    if rel_path in _SECRET_DIFF_EXCLUDED:
        return None
    try:
        old_text = old_bytes.decode("utf-8") if old_bytes is not None else None
        new_text = new_bytes.decode("utf-8") if new_bytes is not None else None
    except UnicodeDecodeError:
        return None

    if (old_text is not None and "\x00" in old_text) or (
        new_text is not None and "\x00" in new_text
    ):
        return None

    old_lines = old_text.splitlines(keepends=True) if old_text is not None else []
    new_lines = new_text.splitlines(keepends=True) if new_text is not None else []
    fromfile = f"a/{rel_path}" if old_bytes is not None else "/dev/null"
    tofile = f"b/{rel_path}" if new_bytes is not None else "/dev/null"

    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=fromfile,
            tofile=tofile,
        )
    )
    if not diff_lines:
        return None
    return "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in diff_lines
    )


def diff_profile(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
    *,
    resolver: SecretResolver | None = None,
) -> DiffReport:
    """Compare `target_dir` against `profile_name` without mutating `target_dir`."""
    profiles_root = Path(profiles_dir)
    target_root = Path(target_dir)

    if (target_root.exists() or target_root.is_symlink()) and not target_root.is_dir():
        raise StateError(f"Target path exists and is not a directory: {target_root}")

    profile = load_profile(profiles_root, profile_name)
    secret_keys = extract_secret_keys(profile.mcp_servers)
    resolved_secrets = resolve_all_secrets(secret_keys, resolver=resolver)
    mcp_json_text = render_mcp_config(profile.mcp_servers, resolved_secrets)
    planned_files = _stage_profile_files(profile, mcp_json_text)

    old_state = load_state(target_root)
    conflicts = _collect_conflicts(target_root, old_state, profile, planned_files)

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    old_managed_mcps = set(old_state.managed_mcps) if old_state is not None else set()

    files_to_add: list[str] = []
    files_to_modify: list[str] = []
    files_unchanged: list[str] = []

    for rel_path in sorted(planned_files):
        planned_bytes, _mode = planned_files[rel_path]
        disk_path = target_root / rel_path
        if has_symlink_component(target_root, rel_path):
            if disk_path.is_symlink() or disk_path.exists():
                files_to_modify.append(rel_path)
            else:
                files_to_add.append(rel_path)
        elif not disk_path.exists():
            files_to_add.append(rel_path)
        elif not disk_path.is_file() or sha256_file(disk_path) != sha256_bytes(planned_bytes):
            files_to_modify.append(rel_path)
        else:
            files_unchanged.append(rel_path)

    files_to_remove = sorted(set(old_managed_files) - set(planned_files))

    unified_diffs: dict[str, str] = {}
    for rel_path in files_to_add:
        diff_text = _make_unified_diff(rel_path, None, planned_files[rel_path][0])
        if diff_text is not None:
            unified_diffs[rel_path] = diff_text

    for rel_path in files_to_modify:
        if rel_path in _SECRET_DIFF_EXCLUDED:
            continue
        disk_path = target_root / rel_path
        if (
            not has_symlink_component(target_root, rel_path)
            and disk_path.exists()
            and disk_path.is_file()
        ):
            try:
                old_bytes = disk_path.read_bytes()
            except OSError:
                continue
            diff_text = _make_unified_diff(rel_path, old_bytes, planned_files[rel_path][0])
            if diff_text is not None:
                unified_diffs[rel_path] = diff_text

    for rel_path in files_to_remove:
        if rel_path in _SECRET_DIFF_EXCLUDED:
            continue
        disk_path = target_root / rel_path
        if (
            not has_symlink_component(target_root, rel_path)
            and disk_path.exists()
            and disk_path.is_file()
        ):
            try:
                old_bytes = disk_path.read_bytes()
            except OSError:
                continue
            diff_text = _make_unified_diff(rel_path, old_bytes, None)
            if diff_text is not None:
                unified_diffs[rel_path] = diff_text

    unified_diffs = dict(sorted(unified_diffs.items()))

    return DiffReport(
        previous_profile=old_state.active_profile if old_state is not None else None,
        target_profile=profile.name,
        target_dir=target_root,
        files_to_add=files_to_add,
        files_to_modify=files_to_modify,
        files_to_remove=files_to_remove,
        files_unchanged=files_unchanged,
        skills_to_install=list(profile.enabled_skills),
        skills_to_remove=sorted(old_managed_skills - set(profile.enabled_skills)),
        mcps_to_configure=sorted(profile.mcp_servers.keys()),
        mcps_to_remove=sorted(old_managed_mcps - set(profile.mcp_servers.keys())),
        conflicts=conflicts,
        unified_diffs=unified_diffs,
    )


def deactivate_profile(
    target_dir: Path,
    *,
    force: bool = False,
) -> DeactivateReport:
    """Cleanly remove all ccenv-managed files, skills, and state from `target_dir`."""
    target_root = Path(target_dir)

    if (target_root.exists() or target_root.is_symlink()) and not target_root.is_dir():
        raise StateError(f"Target path exists and is not a directory: {target_root}")

    try:
        old_state = load_state(target_root)
    except StateError:
        if not force:
            raise
        state_path = target_root / STATE_FILENAME
        if state_path.is_symlink() or state_path.is_file():
            state_path.unlink(missing_ok=True)
        elif state_path.is_dir():
            shutil.rmtree(state_path)
        return DeactivateReport(
            deactivated_profile=None,
            target_dir=target_root,
            files_removed=[],
            skills_removed=[],
            forced_overwrites=[f"Corrupt state file removed: {STATE_FILENAME}"],
        )

    if old_state is None:
        return DeactivateReport(
            deactivated_profile=None,
            target_dir=target_root,
            files_removed=[],
            skills_removed=[],
            forced_overwrites=[],
        )

    empty_profile = ProfileSpec(
        name="_deactivate",
        description="",
        root_dir=target_root,
        claude_md_path=target_root / "CLAUDE.md",
        enabled_skills=[],
        mcp_servers={},
    )
    conflicts = _collect_conflicts(target_root, old_state, empty_profile, {})
    if conflicts and not force:
        raise DriftConflictError(conflicts=conflicts, target_dir=target_root)

    forced_overwrites = list(conflicts) if force else []
    backup_dir = (
        _backup_conflicting_files(target_root, old_state, empty_profile, {})
        if force and conflicts
        else None
    )

    files_removed: list[str] = []
    for rel_path in sorted(old_state.managed_files):
        if _has_parent_symlink(target_root, rel_path):
            continue
        disk_path = target_root / rel_path
        if disk_path.is_symlink() or disk_path.is_file():
            disk_path.unlink()
            files_removed.append(rel_path)
        elif disk_path.is_dir() and force:
            shutil.rmtree(disk_path)
            files_removed.append(rel_path)

    skills_removed = sorted(set(old_state.managed_skills))
    skills_root = target_root / "skills"
    if (
        force
        and skills_removed
        and (skills_root.is_symlink() or (skills_root.exists() and not skills_root.is_dir()))
    ):
        skills_root.unlink()
    else:
        for old_skill in skills_removed:
            skill_dir = skills_root / old_skill
            if force:
                if skill_dir.is_symlink() or skill_dir.is_file():
                    skill_dir.unlink()
                elif skill_dir.is_dir():
                    shutil.rmtree(skill_dir)
            else:
                _prune_empty_dirs_bottom_up(skill_dir)

    if (
        skills_root.exists()
        and not skills_root.is_symlink()
        and skills_root.is_dir()
        and not any(skills_root.iterdir())
    ):
        skills_root.rmdir()

    (target_root / STATE_FILENAME).unlink(missing_ok=True)

    return DeactivateReport(
        deactivated_profile=old_state.active_profile,
        target_dir=target_root,
        files_removed=sorted(files_removed),
        skills_removed=skills_removed,
        forced_overwrites=forced_overwrites,
        backup_dir=backup_dir,
    )


def switch_profile(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
    *,
    force: bool = False,
    resolver: SecretResolver | None = None,
) -> ReconcileReport:
    """Switch the active profile in `target_dir` cleanly and atomically."""
    return apply_profile(
        profiles_dir=profiles_dir,
        target_dir=target_dir,
        profile_name=profile_name,
        force=force,
        resolver=resolver,
    )
