"""Command-line interface for context_switcher (ccenv)."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from context_switcher.models import (
    ContextSwitcherError,
    DeactivateReport,
    DiffReport,
    DriftConflictError,
    ReconcileReport,
    SecretResolutionError,
    StatusReport,
    list_profiles,
    load_profile,
)
from context_switcher.reconciler import (
    apply_profile,
    deactivate_profile,
    diff_profile,
    switch_profile,
)
from context_switcher.secrets import (
    check_profile_secrets,
    env_var_name_for_secret,
    store_secret_in_keyring,
)
from context_switcher.state import inspect_status
from context_switcher.templates import seed_profiles


def _resolve_target_dir(args: argparse.Namespace) -> Path:
    """Resolve the target Claude directory from CLI flag, env var, or default."""
    raw = getattr(args, "target_dir", None)
    if raw is not None:
        return Path(raw).expanduser()
    env_val = os.environ.get("CCENV_CLAUDE_DIR")
    if env_val:
        return Path(env_val).expanduser()
    return (Path.home() / ".claude").expanduser()


def default_profiles_dir() -> Path:
    """Return the XDG-compliant default profiles directory."""
    xdg_config_home = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config_home:
        return Path(xdg_config_home).expanduser() / "ccenv" / "profiles"
    return (Path.home() / ".config" / "ccenv" / "profiles").expanduser()


def _resolve_profiles_dir(args: argparse.Namespace) -> Path:
    """Resolve the profiles directory from CLI flag, env var, or XDG default."""
    raw = getattr(args, "profiles_dir", None)
    if raw is not None:
        return Path(raw).expanduser()
    env_val = os.environ.get("CCENV_PROFILES_DIR")
    if env_val:
        return Path(env_val).expanduser()
    return default_profiles_dir()


def _format_list(items: Sequence[str]) -> str:
    return ", ".join(items) if items else "none"


def _print_path_section(label: str, items: Sequence[str]) -> None:
    if not items:
        print(f"{label} (0): none")
        return
    print(f"{label} ({len(items)}):")
    for item in items:
        print(f"  - {item}")


def _print_backup_notice(backup_dir: Path | None) -> None:
    if backup_dir is None:
        return
    count = sum(1 for p in backup_dir.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"Backed up {count} overwritten file(s) to {backup_dir}")


def _print_apply_report(report: ReconcileReport) -> None:
    print(f"Applied profile: {report.active_profile}")
    print(f"Target directory: {report.target_dir}")
    print(f"Previous profile: {report.previous_profile or 'none'}")
    print(f"Skills installed: {_format_list(report.skills_installed)}")
    if report.skills_removed:
        print(f"Skills removed: {_format_list(report.skills_removed)}")
    print(f"MCP servers configured: {_format_list(report.mcps_configured)}")
    _print_path_section("Files written", report.files_written)
    _print_path_section("Files removed", report.files_removed)
    if report.forced_overwrites:
        _print_path_section("Forced overwrites", report.forced_overwrites)
    _print_backup_notice(report.backup_dir)


def _print_switch_report(report: ReconcileReport) -> None:
    previous = report.previous_profile or "none"
    print(f"Switched profile: {previous} -> {report.active_profile}")
    print(f"Target directory: {report.target_dir}")
    print(f"Outgoing profile: {previous}")
    print(f"Skills removed: {_format_list(report.skills_removed)}")
    _print_path_section("Files removed", report.files_removed)
    print(f"Skills installed: {_format_list(report.skills_installed)}")
    print(f"MCP servers configured: {_format_list(report.mcps_configured)}")
    _print_path_section("Files written", report.files_written)
    if report.forced_overwrites:
        _print_path_section("Forced overwrites", report.forced_overwrites)
    _print_backup_notice(report.backup_dir)


def _print_status_report(
    status: StatusReport,
    profiles_dir: Path,
    available_profiles: Sequence[str],
) -> None:
    if status.active_profile is None:
        overall = "unmanaged"
    elif status.is_clean:
        overall = "clean"
    else:
        overall = "drifted"

    print(f"Target directory: {status.target_dir}")
    print(f"Active profile: {status.active_profile or 'none'}")
    print(f"Applied at: {status.applied_at or 'n/a'}")
    print(f"Status: {overall}")
    print(f"Managed skills: {_format_list(status.managed_skills)}")
    print(f"Managed MCP servers: {_format_list(status.managed_mcps)}")
    print(f"Available profiles ({profiles_dir}): {_format_list(available_profiles)}")

    if not status.file_statuses:
        print("Managed files: none")
        return

    print("Managed files:")
    for entry in status.file_statuses:
        expected_short = entry.expected_sha256[:12]
        if entry.status == "clean":
            print(f"  [clean] {entry.rel_path} (sha256={expected_short})")
        elif entry.status == "modified":
            actual_short = entry.actual_sha256[:12] if entry.actual_sha256 else "none"
            print(
                f"  [modified] {entry.rel_path} "
                f"(expected={expected_short}, actual={actual_short})"
            )
        else:
            print(f"  [missing] {entry.rel_path} (expected={expected_short})")


def _print_diff_report(report: DiffReport) -> None:
    previous = report.previous_profile or "none"
    print(f"Profile diff: {previous} -> {report.target_profile}")
    print(f"Target directory: {report.target_dir}")
    print(f"Skills to install: {_format_list(report.skills_to_install)}")
    if report.skills_to_remove:
        print(f"Skills to remove: {_format_list(report.skills_to_remove)}")
    print(f"MCP servers to configure: {_format_list(report.mcps_to_configure)}")
    if report.mcps_to_remove:
        print(f"MCP servers to remove: {_format_list(report.mcps_to_remove)}")

    print("File changes:")
    if not (
        report.files_to_add
        or report.files_to_modify
        or report.files_to_remove
        or report.files_unchanged
    ):
        print("  none")
    else:
        for rel_path in report.files_to_add:
            suffix = " (secrets redacted)" if rel_path == "mcp.json" else ""
            print(f"  + {rel_path}{suffix}")
        for rel_path in report.files_to_modify:
            suffix = " (secrets redacted)" if rel_path == "mcp.json" else ""
            print(f"  ~ {rel_path}{suffix}")
        for rel_path in report.files_to_remove:
            suffix = " (secrets redacted)" if rel_path == "mcp.json" else ""
            print(f"  - {rel_path}{suffix}")
        for rel_path in report.files_unchanged:
            print(f"  = {rel_path}")

    if not report.has_changes:
        print("No changes.")

    if report.unified_diffs:
        print("Unified diffs:")
        for diff_text in report.unified_diffs.values():
            print(diff_text, end="" if diff_text.endswith("\n") else "\n")

    if report.conflicts:
        _print_path_section("Conflicts", report.conflicts)
        print(
            "Note: apply/switch will require --force due to conflicts "
            f"(originals are backed up to {report.target_dir}/.ccenv-backup/)."
        )


def _print_deactivate_report(report: DeactivateReport) -> None:
    if report.deactivated_profile is None and not report.forced_overwrites:
        print(f"No active profile in {report.target_dir}; nothing to deactivate.")
        return

    print(f"Deactivated profile: {report.deactivated_profile or 'none'}")
    print(f"Target directory: {report.target_dir}")
    print(f"Skills removed: {_format_list(report.skills_removed)}")
    _print_path_section("Files removed", report.files_removed)
    if report.forced_overwrites:
        _print_path_section("Forced overwrites", report.forced_overwrites)
    _print_backup_notice(report.backup_dir)


def _cmd_init(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    created, skipped = seed_profiles(profiles_dir, force=args.force)
    print(f"Profiles directory: {profiles_dir}")
    print(f"Created profiles: {_format_list(created)}")
    print(f"Skipped profiles: {_format_list(skipped)}")
    if skipped and not args.force:
        print("Existing profiles were preserved. Re-run with --force to overwrite them.")
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    target_dir = _resolve_target_dir(args)
    report = apply_profile(profiles_dir, target_dir, args.profile, force=args.force)
    _print_apply_report(report)
    return 0


def _cmd_switch(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    target_dir = _resolve_target_dir(args)
    report = switch_profile(profiles_dir, target_dir, args.profile, force=args.force)
    _print_switch_report(report)
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    target_dir = _resolve_target_dir(args)
    status = inspect_status(target_dir)
    available = list_profiles(profiles_dir)
    _print_status_report(status, profiles_dir, available)
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    target_dir = _resolve_target_dir(args)
    report = diff_profile(profiles_dir, target_dir, args.profile)
    _print_diff_report(report)
    return 0


def _cmd_deactivate(args: argparse.Namespace) -> int:
    target_dir = _resolve_target_dir(args)
    report = deactivate_profile(target_dir, force=args.force)
    _print_deactivate_report(report)
    return 0


def _cmd_secret_set(args: argparse.Namespace) -> int:
    if args.value is not None:
        secret_value = args.value
    elif not sys.stdin.isatty():
        secret_value = sys.stdin.read().rstrip("\r\n")
    else:
        secret_value = getpass.getpass(f"Enter secret value for '{args.name}': ")

    store_secret_in_keyring(args.name, secret_value)
    print(f"Stored secret '{args.name}' in keyring (service=context_switcher, key={args.name}).")
    return 0


def _cmd_secret_check(args: argparse.Namespace) -> int:
    profiles_dir = _resolve_profiles_dir(args)
    profile = load_profile(profiles_dir, args.profile)
    results = check_profile_secrets(profile)

    print(f"Profile: {profile.name}")
    if not results:
        print("Required secrets: none")
        return 0

    print("Required secrets:")
    missing: list[str] = []
    for key, source in results.items():
        env_var = env_var_name_for_secret(key)
        if source == "keyring":
            print(f"  [ok] {key}: keyring")
        elif source == "env":
            print(f"  [ok] {key}: env ({env_var})")
        else:
            missing.append(key)
            print(f"  [missing] {key}: missing (set via 'ccenv secret set {key}' or {env_var})")

    return 1 if missing else 0


def _build_parser() -> argparse.ArgumentParser:
    global_parser = argparse.ArgumentParser(add_help=False)
    global_parser.add_argument(
        "--target-dir",
        default=argparse.SUPPRESS,
        metavar="PATH",
        help="Target Claude config directory (overrides CCENV_CLAUDE_DIR; default: ~/.claude).",
    )
    global_parser.add_argument(
        "--profiles-dir",
        default=argparse.SUPPRESS,
        metavar="PATH",
        help=(
            "Profiles repository directory (overrides CCENV_PROFILES_DIR; "
            "default: ${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles)."
        ),
    )

    parser = argparse.ArgumentParser(
        prog="ccenv",
        description="Switch Claude Code context profiles cleanly and safely.",
        parents=[global_parser],
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init",
        help="Seed bundled example profiles (devops, frontend) into the profiles directory.",
        parents=[global_parser],
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing bundled profile directories.",
    )
    init_parser.set_defaults(handler=_cmd_init)

    apply_parser = subparsers.add_parser(
        "apply",
        help="Apply a profile to the target Claude directory.",
        parents=[global_parser],
    )
    apply_parser.add_argument("profile", help="Name of the profile to apply.")
    apply_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite drifted, conflicting, or corrupt managed targets.",
    )
    apply_parser.set_defaults(handler=_cmd_apply)

    switch_parser = subparsers.add_parser(
        "switch",
        help="Switch cleanly from the active profile to another profile.",
        parents=[global_parser],
    )
    switch_parser.add_argument("profile", help="Name of the profile to switch to.")
    switch_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite drifted, conflicting, or corrupt managed targets.",
    )
    switch_parser.set_defaults(handler=_cmd_switch)

    status_parser = subparsers.add_parser(
        "status",
        help="Inspect active profile, managed files, and SHA-256 drift status.",
        parents=[global_parser],
    )
    status_parser.set_defaults(handler=_cmd_status)

    diff_parser = subparsers.add_parser(
        "diff",
        help="Preview file, skill, MCP, and conflict changes for a profile without writing.",
        parents=[global_parser],
    )
    diff_parser.add_argument("profile", help="Name of the profile to diff against target.")
    diff_parser.set_defaults(handler=_cmd_diff)

    deactivate_parser = subparsers.add_parser(
        "deactivate",
        help="Remove all ccenv-managed files, skills, and state from the target directory.",
        parents=[global_parser],
    )
    deactivate_parser.add_argument(
        "--force",
        action="store_true",
        help="Force removal even if managed files are drifted, corrupt, or contain untracked files.",
    )
    deactivate_parser.set_defaults(handler=_cmd_deactivate)

    secret_parser = subparsers.add_parser(
        "secret",
        help="Manage and verify profile secrets.",
        parents=[global_parser],
    )
    secret_subparsers = secret_parser.add_subparsers(dest="secret_command", required=True)

    secret_set_parser = secret_subparsers.add_parser(
        "set",
        help="Store a secret in the system keyring via secret-tool.",
        parents=[global_parser],
    )
    secret_set_parser.add_argument("name", help="Secret key name (e.g. jenkins_api_token).")
    secret_set_parser.add_argument(
        "--value",
        default=None,
        help="Secret value (if omitted, reads from stdin when piped or hidden TTY prompt).",
    )
    secret_set_parser.set_defaults(handler=_cmd_secret_set)

    secret_check_parser = secret_subparsers.add_parser(
        "check",
        help="Check whether all secrets required by a profile are resolvable.",
        parents=[global_parser],
    )
    secret_check_parser.add_argument("profile", help="Name of the profile to check.")
    secret_check_parser.set_defaults(handler=_cmd_secret_check)

    return parser


def _print_error(exc: ContextSwitcherError) -> None:
    message = str(exc)
    print(f"Error: {message}", file=sys.stderr)

    if isinstance(exc, DriftConflictError) and exc.conflicts:
        if not all(conflict in message for conflict in exc.conflicts):
            print("Conflicts:", file=sys.stderr)
            for conflict in exc.conflicts:
                print(f"  - {conflict}", file=sys.stderr)
        if "--force" not in message:
            backup_path = (
                f"{exc.target_dir}/.ccenv-backup/"
                if exc.target_dir is not None
                else ".ccenv-backup/"
            )
            print(
                f"Re-run with --force to overwrite (originals are backed up to {backup_path}).",
                file=sys.stderr,
            )
    elif (
        isinstance(exc, SecretResolutionError)
        and exc.missing_secrets
        and not all(key in message for key in exc.missing_secrets)
    ):
        print("Missing secrets:", file=sys.stderr)
        for key in exc.missing_secrets:
            env_var = env_var_name_for_secret(key)
            print(
                f"  - {key} (run 'ccenv secret set {key}' or set {env_var})",
                file=sys.stderr,
            )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``ccenv`` and ``context-switcher`` CLIs."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        return 1

    try:
        return int(args.handler(args))
    except ContextSwitcherError as exc:
        _print_error(exc)
        return 1
    except KeyboardInterrupt:
        print("\nAborted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
