"""Profile loading and validation for context_switcher."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from context_switcher.models import (
    ProfileNotFoundError,
    ProfileSpec,
    ProfileValidationError,
    is_safe_name,
)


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
    for dirpath, dirnames, filenames in skill_dir.walk(follow_symlinks=False):
        for dirname in dirnames:
            sub = dirpath / dirname
            if sub.is_symlink():
                raise ProfileValidationError(
                    f"Profile {profile_name!r}: symlink not allowed inside skill "
                    f"{skill_name!r}: {sub}"
                )
        for filename in filenames:
            fpath = dirpath / filename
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
                "does not exist yet. Run 'context-switcher init' first (or pass --profiles-dir)."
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
