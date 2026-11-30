"""Security, fail-closed secret resolution, permissions, and keyring tests."""

from __future__ import annotations

import io
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.models import (
    ProfileValidationError,
    SecretResolutionError,
    SecretStoreError,
    load_profile,
)
from context_switcher.reconciler import switch_profile
from context_switcher.secrets import (
    DefaultSecretResolver,
    check_profile_secrets,
    extract_secret_keys,
    render_mcp_config,
    store_secret_in_keyring,
)
from context_switcher.state import STATE_FILENAME


def _fake_which_secret_tool(cmd: str) -> str | None:
    return "/usr/bin/secret-tool" if cmd == "secret-tool" else None


def test_fail_closed_switch_when_secret_missing(
    sandbox_dirs: tuple[Path, Path],
    snapshot_hashes: Callable[[Path], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing secret aborts switch before ANY disk mutation; all devops hashes stay identical."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "jenkins-secret-value")
    monkeypatch.delenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", raising=False)

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert (
        main(
            [
                "apply",
                "devops",
                "--profiles-dir",
                str(profiles_dir),
                "--target-dir",
                str(target_dir),
            ]
        )
        == 0
    )

    before_hashes = snapshot_hashes(target_dir)
    assert {
        "CLAUDE.md",
        "mcp.json",
        "skills/terraform-plan/SKILL.md",
        "skills/jenkins-triage/SKILL.md",
        STATE_FILENAME,
    } <= set(before_hashes)

    # Case 1: secret-tool unavailable (default autouse fixture) & env var unset
    rc = main(
        [
            "switch",
            "frontend",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc != 0
    assert snapshot_hashes(target_dir) == before_hashes

    # Case 2: secret-tool available on PATH but returns miss (exit code 1)
    monkeypatch.setattr(shutil, "which", _fake_which_secret_tool)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], returncode=1, stdout="", stderr=""
        ),
    )

    with pytest.raises(SecretResolutionError) as exc_info:
        switch_profile(profiles_dir, target_dir, "frontend")
    assert "figma_access_token" in exc_info.value.missing_secrets
    assert snapshot_hashes(target_dir) == before_hashes


def test_permissions_and_no_secret_leakage(
    sandbox_dirs: tuple[Path, Path],
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """mcp.json and state file are 0o600; resolved secrets never leak to state or stdout."""
    profiles_dir, target_dir = sandbox_dirs
    jenkins_secret = "super-sensitive-jenkins-token-xyz987"
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", jenkins_secret)

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    capsys.readouterr()

    assert (
        main(
            [
                "apply",
                "devops",
                "--profiles-dir",
                str(profiles_dir),
                "--target-dir",
                str(target_dir),
            ]
        )
        == 0
    )
    apply_out = capsys.readouterr()
    assert jenkins_secret not in apply_out.out
    assert jenkins_secret not in apply_out.err

    # Strict 0600 permissions on rendered mcp.json and state file
    assert ((target_dir / "mcp.json").stat().st_mode & 0o777) == 0o600
    assert ((target_dir / STATE_FILENAME).stat().st_mode & 0o777) == 0o600

    # Secret must appear in rendered mcp.json, NEVER in .ccenv-state.json
    assert jenkins_secret in (target_dir / "mcp.json").read_text(encoding="utf-8")
    assert jenkins_secret not in (target_dir / STATE_FILENAME).read_text(encoding="utf-8")

    # Secret must NEVER appear anywhere in profiles/ (seeded or repo-shipped)
    for prof_root in (profiles_dir, repo_root / "profiles"):
        for file_path in prof_root.rglob("*"):
            if file_path.is_file():
                text = file_path.read_text(encoding="utf-8")
                assert jenkins_secret not in text

    # secret check stdout/stderr must never leak the secret value
    capsys.readouterr()
    rc = main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)])
    assert rc == 0
    check_out = capsys.readouterr()
    assert jenkins_secret not in check_out.out
    assert jenkins_secret not in check_out.err


def test_secret_check_keyring_env_and_missing(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """secret check reports keyring hit, env fallback hit, and exits non-zero when missing."""
    profiles_dir, _ = sandbox_dirs
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    devops = load_profile(profiles_dir, "devops")

    # 1. Missing secret -> non-zero exit
    capsys.readouterr()
    assert check_profile_secrets(devops) == {"jenkins_api_token": None}
    rc = main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)])
    assert rc != 0
    assert "jenkins_api_token" in capsys.readouterr().out

    # 2. Env fallback hit -> exit 0, source == "env"
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "env-secret-val")
    assert check_profile_secrets(devops) == {"jenkins_api_token": "env"}
    capsys.readouterr()
    rc = main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "env" in out.lower()
    assert "env-secret-val" not in out

    # 3. Keyring hit takes precedence over env -> exit 0, source == "keyring"
    monkeypatch.setattr(shutil, "which", _fake_which_secret_tool)

    def fake_lookup(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd == [
            "secret-tool",
            "lookup",
            "service",
            "context_switcher",
            "key",
            "jenkins_api_token",
        ]
        return subprocess.CompletedProcess(
            cmd, returncode=0, stdout="keyring-secret-val\n", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_lookup)
    assert check_profile_secrets(devops) == {"jenkins_api_token": "keyring"}
    resolved = DefaultSecretResolver().resolve_with_source("jenkins_api_token")
    assert resolved == ("keyring-secret-val", "keyring")

    capsys.readouterr()
    rc = main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "keyring" in out.lower()
    assert "keyring-secret-val" not in out


def test_secret_set_cli_and_store_helper(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """secret set invokes secret-tool store cleanly via --value and stdin without leaking."""
    calls: list[tuple[list[str], str | None]] = []

    monkeypatch.setattr(shutil, "which", _fake_which_secret_tool)

    def fake_store(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), kwargs.get("input")))  # type: ignore[arg-type]
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_store)

    # 1. Via --value flag
    secret_val = "top-secret-from-flag"
    rc = main(["secret", "set", "jenkins_api_token", "--value", secret_val])
    assert rc == 0
    captured = capsys.readouterr()
    assert secret_val not in captured.out
    assert secret_val not in captured.err
    assert calls[-1] == (
        [
            "secret-tool",
            "store",
            "--label",
            "context_switcher:jenkins_api_token",
            "service",
            "context_switcher",
            "key",
            "jenkins_api_token",
        ],
        secret_val,
    )

    # 2. Via piped stdin
    stdin_secret = "top-secret-from-stdin"
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{stdin_secret}\n"))
    rc = main(["secret", "set", "figma_access_token"])
    assert rc == 0
    captured = capsys.readouterr()
    assert stdin_secret not in captured.out
    assert stdin_secret not in captured.err
    assert calls[-1][0][-1] == "figma_access_token"
    assert calls[-1][1] == stdin_secret

    # 3. secret-tool missing -> SecretStoreError
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    with pytest.raises(SecretStoreError):
        store_secret_in_keyring("jenkins_api_token", "val")

    # 4. secret-tool non-zero exit -> SecretStoreError
    monkeypatch.setattr(shutil, "which", _fake_which_secret_tool)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd, returncode=1, stdout="", stderr="locked"
        ),
    )
    with pytest.raises(SecretStoreError):
        store_secret_in_keyring("jenkins_api_token", "val")


def test_secret_placeholder_extraction_rendering_and_validation() -> None:
    """Placeholder extraction, rendering, and malformed placeholder rejection."""
    servers = {
        "svc": {
            "command": "npx",
            "args": ["--token", "${SECRET:alpha_token}"],
            "env": {"API_KEY": "Bearer ${SECRET:beta_key}", "PLAIN": "ok"},
        }
    }
    assert extract_secret_keys(servers) == ["alpha_token", "beta_key"]

    rendered = render_mcp_config(servers, {"alpha_token": "AAA", "beta_key": "BBB"})
    assert '"--token"' in rendered
    assert '"AAA"' in rendered
    assert '"Bearer BBB"' in rendered
    assert rendered.endswith("\n")

    # Malformed placeholder must raise ProfileValidationError
    bad_servers = {"svc": {"env": {"BAD": "${SECRET:not-valid-key!}"}}}
    with pytest.raises(ProfileValidationError):
        extract_secret_keys(bad_servers)
