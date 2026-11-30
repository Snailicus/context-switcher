"""Data models, exceptions, and shared validation primitives for context_switcher."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from context_switcher.constants import BACKUP_DIRNAME

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


class ContextSwitcherError(Exception):
    """Base exception for all context_switcher errors."""


class ProfileNotFoundError(ContextSwitcherError):
    """Raised when a requested profile directory or manifest does not exist."""


class ProfileValidationError(ContextSwitcherError):
    """Raised when a profile manifest, layout, or placeholder is invalid."""


class SecretResolutionError(ContextSwitcherError):
    """Raised when one or more required secrets cannot be resolved."""

    def __init__(
        self,
        message: str | None = None,
        *,
        missing_secrets: Sequence[str] = (),
    ) -> None:
        self.missing_secrets: list[str] = list(missing_secrets)
        if message is None:
            keys = ", ".join(self.missing_secrets)
            message = f"Missing required secrets: {keys}" if keys else "Secret resolution failed."
        super().__init__(message)


class DriftConflictError(ContextSwitcherError):
    """Raised when target directory files have local drift or unmanaged collisions."""

    def __init__(
        self,
        message: str | None = None,
        *,
        conflicts: Sequence[str] = (),
        target_dir: Path | None = None,
    ) -> None:
        self.conflicts: list[str] = list(conflicts)
        self.target_dir: Path | None = Path(target_dir) if target_dir is not None else None
        if message is None:
            backup_path = (
                f"{self.target_dir}/{BACKUP_DIRNAME}/"
                if self.target_dir is not None
                else f"{BACKUP_DIRNAME}/"
            )
            hint = (
                f"Re-run with --force to overwrite (originals are backed up to {backup_path})."
            )
            if self.conflicts:
                details = "; ".join(self.conflicts)
                message = (
                    f"Refusing to overwrite modified or unmanaged files: {details}. {hint}"
                )
            else:
                message = f"Drift or collision conflict detected. {hint}"
        super().__init__(message)


class StateError(ContextSwitcherError):
    """Raised when the managed state file is corrupt, unreadable, or unsafe."""


@dataclass(frozen=True, slots=True)
class ProfileSpec:
    """Validated declarative specification for a Claude Code profile."""

    name: str
    description: str
    root_dir: Path
    claude_md_path: Path
    enabled_skills: list[str]
    mcp_servers: dict[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ManagedState:
    """Persisted state of files, skills, and MCP servers managed by context-switcher."""

    active_profile: str
    applied_at: str
    managed_files: dict[str, str]
    managed_skills: list[str]
    managed_mcps: list[str]
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """Summary returned by apply_profile."""

    previous_profile: str | None
    active_profile: str
    target_dir: Path
    files_written: list[str]
    files_removed: list[str]
    skills_installed: list[str]
    skills_removed: list[str]
    mcps_configured: list[str]
    forced_overwrites: list[str]
    backup_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class DiffReport:
    """Dry-run comparison of a target directory against a target profile."""

    previous_profile: str | None
    target_profile: str
    target_dir: Path
    files_to_add: list[str]
    files_to_modify: list[str]
    files_to_remove: list[str]
    files_unchanged: list[str]
    skills_to_install: list[str]
    skills_to_remove: list[str]
    mcps_to_configure: list[str]
    mcps_to_remove: list[str]
    conflicts: list[str]
    unified_diffs: dict[str, str]

    @property
    def has_changes(self) -> bool:
        """Return True iff applying the target profile would change files or active profile."""
        return bool(
            self.files_to_add
            or self.files_to_modify
            or self.files_to_remove
            or self.previous_profile != self.target_profile
        )


@dataclass(frozen=True, slots=True)
class FileDriftEntry:
    """Integrity status for a single managed file."""

    rel_path: str
    status: Literal["clean", "modified", "missing"]
    expected_sha256: str
    actual_sha256: str | None


@dataclass(frozen=True, slots=True)
class StatusReport:
    """Current managed state and drift inspection report for a target directory."""

    target_dir: Path
    active_profile: str | None
    applied_at: str | None
    managed_skills: list[str]
    managed_mcps: list[str]
    file_statuses: list[FileDriftEntry]

    @property
    def is_clean(self) -> bool:
        """Return True iff a profile is active and all managed files are clean."""
        return self.active_profile is not None and all(
            entry.status == "clean" for entry in self.file_statuses
        )


def is_safe_name(name: str) -> bool:
    """Return True if name matches the safe profile/skill identifier regex."""
    return isinstance(name, str) and bool(SAFE_NAME_RE.fullmatch(name))
