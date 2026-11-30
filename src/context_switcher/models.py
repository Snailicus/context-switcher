"""Data models, exceptions, and profile loading for context_switcher."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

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


class SecretStoreError(ContextSwitcherError):
    """Raised when storing a secret in the system keyring fails."""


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
                f"{self.target_dir}/.ccenv-backup/"
                if self.target_dir is not None
                else ".ccenv-backup/"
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
    """Persisted state of files, skills, and MCP servers managed by ccenv."""

    active_profile: str
    applied_at: str
    managed_files: dict[str, str]
    managed_skills: list[str]
    managed_mcps: list[str]
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """Summary returned by apply_profile and switch_profile."""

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
class DeactivateReport:
    """Summary returned by deactivate_profile."""

    deactivated_profile: str | None
    target_dir: Path
    files_removed: list[str]
    skills_removed: list[str]
    forced_overwrites: list[str]
    backup_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class FileDriftEntry:
    """Integrity status for a single ccenv-managed file."""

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


def _validate_skill_directory(skills_root: Path, skill_name: str, profile_name: str) -> None:
    """Verify a skill directory exists, contains regular files, and has no symlinks."""
    if skills_root.is_symlink():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skills directory must not be a symlink: {skills_root}"
        )

    skill_dir = skills_root / skill_name
    if skill_dir.is_symlink():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill directory {skill_name!r} must not be a symlink."
        )
    if not skill_dir.exists() or not skill_dir.is_dir():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: enabled skill {skill_name!r} is missing directory "
            f"{skill_dir}."
        )

    regular_file_count = 0
    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
        current = Path(dirpath)
        for dirname in dirnames:
            sub = current / dirname
            if sub.is_symlink():
                raise ProfileValidationError(
                    f"Profile {profile_name!r}: symlink not allowed inside skill "
                    f"{skill_name!r}: {sub}"
                )
        for filename in filenames:
            fpath = current / filename
            if fpath.is_symlink():
                raise ProfileValidationError(
                    f"Profile {profile_name!r}: symlink not allowed inside skill "
                    f"{skill_name!r}: {fpath}"
                )
            if not fpath.is_file():
                raise ProfileValidationError(
                    f"Profile {profile_name!r}: non-regular file not allowed inside skill "
                    f"{skill_name!r}: {fpath}"
                )
            regular_file_count += 1

    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_symlink() or not skill_md.is_file():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill {skill_name!r} is missing SKILL.md "
            "(Claude Code requires SKILL.md to discover skills)."
        )

    try:
        skill_text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileValidationError(
            f"Profile {profile_name!r}: failed to read {skill_md}: {exc}"
        ) from exc

    normalized = skill_text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill {skill_name!r} SKILL.md must start with "
            "YAML frontmatter ('---') containing 'name:' and 'description:'."
        )

    header_lines: list[str] = []
    closed = False
    for line in normalized[4:].splitlines():
        if line.rstrip() == "---":
            closed = True
            break
        header_lines.append(line)

    if not closed:
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill {skill_name!r} SKILL.md has unclosed "
            "YAML frontmatter (missing closing '---')."
        )

    has_name = any(
        line.startswith("name:") and bool(line[len("name:") :].strip()) for line in header_lines
    )
    has_description = any(
        line.startswith("description:") and bool(line[len("description:") :].strip())
        for line in header_lines
    )
    if not (has_name and has_description):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill {skill_name!r} SKILL.md frontmatter must "
            "include non-empty 'name:' and 'description:' lines."
        )

    if regular_file_count == 0:
        raise ProfileValidationError(
            f"Profile {profile_name!r}: skill directory {skill_name!r} must contain at least "
            "one regular file."
        )


def load_profile(profiles_dir: Path, profile_name: str) -> ProfileSpec:
    """Load and validate a profile definition from `<profiles_dir>/<profile_name>`."""
    if not is_safe_name(profile_name):
        raise ProfileValidationError(
            f"Invalid profile name {profile_name!r}: must match ^[a-zA-Z0-9][a-zA-Z0-9_-]*$."
        )

    profile_dir = Path(profiles_dir) / profile_name
    if profile_dir.is_symlink():
        raise ProfileValidationError(
            f"Profile directory {profile_dir} must not be a symlink."
        )

    manifest_path = profile_dir / "profile.toml"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        if not Path(profiles_dir).exists():
            raise ProfileNotFoundError(
                f"Profile {profile_name!r} not found because profiles directory {profiles_dir} "
                "does not exist yet. Run 'ccenv init' first (or pass --profiles-dir)."
            )
        raise ProfileNotFoundError(
            f"Profile {profile_name!r} not found (missing {manifest_path})."
        )
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: manifest {manifest_path} must be a regular non-symlink "
            "file."
        )

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        data = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ProfileValidationError(
            f"Profile {profile_name!r}: failed to parse {manifest_path}: {exc}"
        ) from exc

    if "name" in data:
        manifest_name = data["name"]
        if not isinstance(manifest_name, str) or manifest_name != profile_name:
            raise ProfileValidationError(
                f"Profile {profile_name!r}: manifest name {manifest_name!r} does not match "
                f"directory name {profile_name!r}."
            )

    description = data.get("description", "")
    if not isinstance(description, str):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: 'description' must be a string."
        )

    skills_section = data.get("skills", {})
    if not isinstance(skills_section, dict):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: '[skills]' must be a table."
        )
    raw_enabled = skills_section.get("enabled", [])
    if not isinstance(raw_enabled, list):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: '[skills].enabled' must be a list of skill names."
        )

    enabled_skills: list[str] = []
    seen_skills: set[str] = set()
    for item in raw_enabled:
        if not isinstance(item, str) or not is_safe_name(item):
            raise ProfileValidationError(
                f"Profile {profile_name!r}: invalid skill name {item!r} in [skills].enabled."
            )
        if item in seen_skills:
            raise ProfileValidationError(
                f"Profile {profile_name!r}: duplicate skill name {item!r} in [skills].enabled."
            )
        seen_skills.add(item)
        enabled_skills.append(item)

    raw_mcps = data.get("mcp_servers", {})
    if not isinstance(raw_mcps, dict):
        raise ProfileValidationError(
            f"Profile {profile_name!r}: '[mcp_servers]' must be a table."
        )
    mcp_servers: dict[str, dict[str, Any]] = {}
    for server_name, server_cfg in raw_mcps.items():
        if not isinstance(server_name, str) or not server_name:
            raise ProfileValidationError(
                f"Profile {profile_name!r}: MCP server names must be non-empty strings."
            )
        if not isinstance(server_cfg, dict):
            raise ProfileValidationError(
                f"Profile {profile_name!r}: MCP server {server_name!r} configuration must be "
                "a table."
            )
        mcp_servers[server_name] = dict(server_cfg)

    claude_md_path = profile_dir / "CLAUDE.md"
    if claude_md_path.is_symlink() or not claude_md_path.is_file():
        raise ProfileValidationError(
            f"Profile {profile_name!r}: {claude_md_path} must exist as a regular non-symlink "
            "file."
        )

    skills_root = profile_dir / "skills"
    for skill_name in enabled_skills:
        _validate_skill_directory(skills_root, skill_name, profile_name)

    return ProfileSpec(
        name=profile_name,
        description=description,
        root_dir=profile_dir,
        claude_md_path=claude_md_path,
        enabled_skills=enabled_skills,
        mcp_servers=mcp_servers,
    )


def list_profiles(profiles_dir: Path) -> list[str]:
    """Return a sorted list of valid profile directory names containing profile.toml."""
    root = Path(profiles_dir)
    if not root.exists() or not root.is_dir():
        return []

    names: list[str] = []
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not is_safe_name(entry.name):
            continue
        manifest = entry / "profile.toml"
        if manifest.is_symlink() or not manifest.is_file():
            continue
        names.append(entry.name)
    return sorted(names)
