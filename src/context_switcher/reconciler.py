"""Declarative, fail-closed profile reconciliation engine."""

from __future__ import annotations

import difflib
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from context_switcher.constants import STATE_FILENAME
from context_switcher.models import (
    DiffReport,
    DriftConflictError,
    ManagedState,
    ProfileSpec,
    ReconcileReport,
    StateError,
)
from context_switcher.planner import (
    PlannedFiles,
    backup_conflicting_files,
    clear_blocking_parents,
    collect_conflicts,
    prune_empty_dirs,
    prune_skills_root,
    remove_outgoing_managed,
    remove_untracked_in_managed_skill,
    stage_profile_files,
)
from context_switcher.profiles import load_profile
from context_switcher.secrets import (
    extract_secret_keys,
    render_mcp_config,
    resolve_all_secrets,
)
from context_switcher.state import (
    atomic_write_bytes,
    has_symlink_component,
    load_state,
    save_state,
    sha256_bytes,
    sha256_file,
)


@dataclass(frozen=True, slots=True)
class _Plan:
    """Everything needed to apply or diff a profile, computed read-only."""

    profile: ProfileSpec
    planned_files: PlannedFiles
    old_state: ManagedState | None
    conflicts: list[str]
    corrupt_state_note: str | None


def _prepare(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
    *,
    force: bool,
) -> _Plan:
    """Load the profile, resolve secrets, stage files, and detect conflicts."""
    target_root = Path(target_dir)
    if (target_root.exists() or target_root.is_symlink()) and not target_root.is_dir():
        raise StateError(f"Target path exists and is not a directory: {target_root}")

    profile = load_profile(Path(profiles_dir), profile_name)
    secret_keys = extract_secret_keys(profile.mcp_servers)
    resolved_secrets = resolve_all_secrets(secret_keys)
    mcp_json_text = render_mcp_config(profile.mcp_servers, resolved_secrets)
    planned_files = stage_profile_files(profile, mcp_json_text)

    corrupt_state_note: str | None = None
    try:
        old_state = load_state(target_root)
    except StateError:
        if not force:
            raise
        old_state = None
        corrupt_state_note = f"Corrupt state file overwritten: {STATE_FILENAME}"

    conflicts = collect_conflicts(
        target_root, old_state, profile.enabled_skills, planned_files
    )
    return _Plan(profile, planned_files, old_state, conflicts, corrupt_state_note)


def apply_profile(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
    *,
    force: bool = False,
) -> ReconcileReport:
    """Apply a profile declaratively and atomically to `target_dir`."""
    target_root = Path(target_dir)
    plan = _prepare(profiles_dir, target_root, profile_name, force=force)
    profile = plan.profile
    old_state = plan.old_state

    if plan.conflicts and not force:
        raise DriftConflictError(conflicts=plan.conflicts, target_dir=target_root)

    forced_overwrites: list[str] = []
    if force:
        if plan.corrupt_state_note is not None:
            forced_overwrites.append(plan.corrupt_state_note)
        forced_overwrites.extend(plan.conflicts)

    # Back up conflicting regular files before mutating target_dir.
    backup_dir = (
        backup_conflicting_files(
            target_root, old_state, profile.enabled_skills, plan.planned_files
        )
        if force and plan.conflicts
        else None
    )

    # Clean removal of outgoing managed files & atomic apply of incoming files.
    target_root.mkdir(parents=True, exist_ok=True)

    old_managed_files = old_state.managed_files if old_state is not None else {}
    old_managed_skills = set(old_state.managed_skills) if old_state is not None else set()
    new_skills = set(profile.enabled_skills)

    files_removed, removed_skills = remove_outgoing_managed(
        target_root,
        old_managed_files,
        old_managed_skills,
        keep_files=set(plan.planned_files),
        keep_skills=new_skills,
        force=force,
        clear_skills_root=force,
    )

    skills_root = target_root / "skills"

    # Clean empty subdirs (and untracked files when force=True) inside retained managed skills.
    for kept_skill in sorted(old_managed_skills & new_skills):
        skill_dir = skills_root / kept_skill
        if force:
            remove_untracked_in_managed_skill(
                target_root, skill_dir, set(plan.planned_files)
            )
        else:
            prune_empty_dirs(skill_dir)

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
    for rel_path in sorted(plan.planned_files):
        content_bytes, mode = plan.planned_files[rel_path]
        disk_path = target_root / rel_path
        if force:
            clear_blocking_parents(target_root, rel_path)
            if disk_path.is_dir() and not disk_path.is_symlink():
                shutil.rmtree(disk_path)
        atomic_write_bytes(disk_path, content_bytes, mode=mode)
        new_managed_files[rel_path] = sha256_bytes(content_bytes)
        files_written.append(rel_path)

    prune_skills_root(target_root)

    # Atomically write `.ccenv-state.json` (contains zero secret values).
    new_state = ManagedState(
        active_profile=profile.name,
        applied_at=datetime.now(UTC).isoformat(),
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
        difflib.unified_diff(old_lines, new_lines, fromfile=fromfile, tofile=tofile)
    )
    if not diff_lines:
        return None
    return "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in diff_lines
    )


def _diff_file(
    target_dir: Path,
    rel_path: str,
    old_bytes: bytes | None,
    new_bytes: bytes | None,
) -> str | None:
    """Build a unified diff for a file, skipping secrets, symlinks, and binary data."""
    if has_symlink_component(target_dir, rel_path):
        return None
    return _make_unified_diff(rel_path, old_bytes, new_bytes)


def diff_profile(
    profiles_dir: Path,
    target_dir: Path,
    profile_name: str,
) -> DiffReport:
    """Compare `target_dir` against `profile_name` without mutating `target_dir`."""
    target_root = Path(target_dir)
    plan = _prepare(profiles_dir, target_root, profile_name, force=False)
    profile = plan.profile
    old_state = plan.old_state
    planned_files = plan.planned_files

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
        diff_text = _diff_file(target_root, rel_path, None, planned_files[rel_path][0])
        if diff_text is not None:
            unified_diffs[rel_path] = diff_text

    for rel_path in files_to_modify:
        if rel_path in _SECRET_DIFF_EXCLUDED:
            continue
        disk_path = target_root / rel_path
        if disk_path.exists() and disk_path.is_file():
            try:
                old_bytes = disk_path.read_bytes()
            except OSError:
                continue
            diff_text = _diff_file(
                target_root, rel_path, old_bytes, planned_files[rel_path][0]
            )
            if diff_text is not None:
                unified_diffs[rel_path] = diff_text

    for rel_path in files_to_remove:
        if rel_path in _SECRET_DIFF_EXCLUDED:
            continue
        disk_path = target_root / rel_path
        if disk_path.exists() and disk_path.is_file():
            try:
                old_bytes = disk_path.read_bytes()
            except OSError:
                continue
            diff_text = _diff_file(target_root, rel_path, old_bytes, None)
            if diff_text is not None:
                unified_diffs[rel_path] = diff_text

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
        conflicts=plan.conflicts,
        unified_diffs=dict(sorted(unified_diffs.items())),
    )
