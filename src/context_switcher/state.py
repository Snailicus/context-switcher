"""State persistence, hashing, atomic file writes, and drift inspection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Literal

from context_switcher.constants import STATE_FILENAME
from context_switcher.models import (
    FileDriftEntry,
    ManagedState,
    StateError,
    StatusReport,
    is_safe_name,
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_HASH_CHUNK_SIZE = 65536


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of `data`."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of a file on disk."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def validate_rel_path(rel_path: str) -> PurePosixPath:
    """Validate that a tracked relative path is safe and stays within target_dir."""
    if not isinstance(rel_path, str) or not rel_path:
        raise StateError(f"Unsafe empty managed file path in state: {rel_path!r}")
    if "\x00" in rel_path or "\\" in rel_path:
        raise StateError(f"Unsafe characters in managed file path: {rel_path!r}")
    if rel_path.startswith("/"):
        raise StateError(f"Absolute path not allowed in state: {rel_path!r}")

    posix = PurePosixPath(rel_path)
    if posix.is_absolute() or not posix.parts:
        raise StateError(f"Unsafe managed file path in state: {rel_path!r}")
    for part in posix.parts:
        if part in ("", ".", ".."):
            raise StateError(f"Path traversal segment not allowed in state: {rel_path!r}")
    if posix.as_posix() != rel_path:
        raise StateError(f"Non-canonical managed file path in state: {rel_path!r}")
    if rel_path == STATE_FILENAME:
        raise StateError(f"State file itself must not appear in managed_files: {rel_path!r}")
    return posix


def iter_parent_segments(root: Path, rel_path: str) -> Iterator[Path]:
    """Yield each parent directory path under `root` along `rel_path`."""
    current = root
    for part in PurePosixPath(rel_path).parts[:-1]:
        current = current / part
        yield current


def has_symlink_parent(root: Path, rel_path: str) -> bool:
    """Return True if any parent directory along `rel_path` under `root` is a symlink."""
    return any(segment.is_symlink() for segment in iter_parent_segments(root, rel_path))


def has_symlink_component(root: Path, rel_path: str) -> bool:
    """Return True if any path segment under `root` along `rel_path` is a symlink."""
    return has_symlink_parent(root, rel_path) or (root / rel_path).is_symlink()


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Atomically write bytes to `path` using a sibling temp file with explicit mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.tmp-",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    """Atomically write UTF-8 text to `path` using a sibling temp file."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def load_state(target_dir: Path) -> ManagedState | None:
    """Load and validate `.ccenv-state.json` from `target_dir`, or return None if absent."""
    state_path = Path(target_dir) / STATE_FILENAME
    if not state_path.exists() and not state_path.is_symlink():
        return None
    if state_path.is_symlink() or not state_path.is_file():
        raise StateError(f"State path {state_path} must be a regular non-symlink file.")

    try:
        raw = state_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateError(f"Failed to read state file {state_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise StateError(f"State file {state_path} must contain a JSON object.")

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise StateError(
            f"Unsupported schema_version {schema_version!r} in {state_path}; expected 1."
        )

    active_profile = data.get("active_profile")
    if not isinstance(active_profile, str) or not is_safe_name(active_profile):
        raise StateError(f"Invalid active_profile {active_profile!r} in {state_path}.")

    applied_at = data.get("applied_at")
    if not isinstance(applied_at, str) or not applied_at:
        raise StateError(f"Invalid applied_at {applied_at!r} in {state_path}.")

    raw_managed_files = data.get("managed_files")
    if not isinstance(raw_managed_files, dict):
        raise StateError(f"Field 'managed_files' must be a JSON object in {state_path}.")
    managed_files: dict[str, str] = {}
    for rel_path, expected_sha in raw_managed_files.items():
        validate_rel_path(rel_path)
        if not isinstance(expected_sha, str) or not _SHA256_HEX_RE.fullmatch(expected_sha):
            raise StateError(
                f"Invalid SHA-256 digest for {rel_path!r} in {state_path}: {expected_sha!r}"
            )
        managed_files[rel_path] = expected_sha

    raw_managed_skills = data.get("managed_skills")
    if not isinstance(raw_managed_skills, list):
        raise StateError(f"Field 'managed_skills' must be a JSON array in {state_path}.")
    managed_skills: list[str] = []
    for skill in raw_managed_skills:
        if not isinstance(skill, str) or not is_safe_name(skill):
            raise StateError(f"Invalid skill name {skill!r} in {state_path}.")
        managed_skills.append(skill)

    raw_managed_mcps = data.get("managed_mcps")
    if not isinstance(raw_managed_mcps, list) or not all(
        isinstance(m, str) and bool(m) for m in raw_managed_mcps
    ):
        raise StateError(
            f"Field 'managed_mcps' must be a list of non-empty strings in {state_path}."
        )
    managed_mcps = list(raw_managed_mcps)

    return ManagedState(
        active_profile=active_profile,
        applied_at=applied_at,
        managed_files=managed_files,
        managed_skills=managed_skills,
        managed_mcps=managed_mcps,
        schema_version=schema_version,
    )


def save_state(target_dir: Path, state: ManagedState) -> None:
    """Persist `ManagedState` atomically to `<target_dir>/.ccenv-state.json` (0o600)."""
    for rel_path in state.managed_files:
        validate_rel_path(rel_path)

    payload = {
        "schema_version": state.schema_version,
        "active_profile": state.active_profile,
        "applied_at": state.applied_at,
        "managed_skills": list(state.managed_skills),
        "managed_mcps": list(state.managed_mcps),
        "managed_files": dict(sorted(state.managed_files.items())),
    }
    text = json.dumps(payload, indent=2) + "\n"
    atomic_write_text(Path(target_dir) / STATE_FILENAME, text, mode=0o600)


def inspect_status(target_dir: Path) -> StatusReport:
    """Inspect managed files in `target_dir` and report any drift or missing files."""
    root = Path(target_dir)
    state = load_state(root)
    if state is None:
        return StatusReport(
            target_dir=root,
            active_profile=None,
            applied_at=None,
            managed_skills=[],
            managed_mcps=[],
            file_statuses=[],
        )

    entries: list[FileDriftEntry] = []
    for rel_path, expected_sha in sorted(state.managed_files.items()):
        file_path = root / rel_path
        status: Literal["clean", "modified", "missing"]
        actual_sha: str | None = None

        if has_symlink_component(root, rel_path):
            status = "modified"
        elif not file_path.exists():
            status = "missing"
        elif not file_path.is_file():
            status = "modified"
        else:
            actual_sha = sha256_file(file_path)
            status = "clean" if actual_sha == expected_sha else "modified"

        entries.append(
            FileDriftEntry(
                rel_path=rel_path,
                status=status,
                expected_sha256=expected_sha,
                actual_sha256=actual_sha,
            )
        )

    return StatusReport(
        target_dir=root,
        active_profile=state.active_profile,
        applied_at=state.applied_at,
        managed_skills=list(state.managed_skills),
        managed_mcps=list(state.managed_mcps),
        file_statuses=entries,
    )
