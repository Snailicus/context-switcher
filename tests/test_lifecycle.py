"""End-to-end lifecycle, switching, idempotency, and CLI flag tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.profiles import list_profiles, load_profile
from context_switcher.state import STATE_FILENAME, inspect_status, load_state


def test_full_lifecycle_and_idempotency(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """init -> apply devops -> switch frontend -> apply devops -> apply devops (idempotent)."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "test-jenkins-token-123")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "test-figma-token-456")

    # 1. Seed profiles
    rc = main(["init", "--profiles-dir", str(profiles_dir)])
    assert rc == 0
    assert (profiles_dir / "devops" / "profile.toml").is_file()
    assert (profiles_dir / "frontend" / "profile.toml").is_file()

    # 2. Apply devops
    rc = main(
        [
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
            "apply",
            "devops",
        ]
    )
    assert rc == 0

    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == (
        profiles_dir / "devops" / "CLAUDE.md"
    ).read_text(encoding="utf-8")
    assert (target_dir / "skills" / "terraform-plan" / "SKILL.md").is_file()
    assert (target_dir / "skills" / "jenkins-triage" / "SKILL.md").is_file()

    mcp_data = json.loads((target_dir / "mcp.json").read_text(encoding="utf-8"))
    assert "jenkins" in mcp_data["mcpServers"]
    assert "figma" not in mcp_data["mcpServers"]

    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "devops"
    assert sorted(state.managed_skills) == ["jenkins-triage", "terraform-plan"]
    assert state.managed_mcps == ["jenkins"]
    assert (target_dir / STATE_FILENAME).is_file()

    status = inspect_status(target_dir)
    assert status.active_profile == "devops"
    assert status.is_clean

    # 3. Switch to frontend and verify zero devops artifacts remain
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
    assert rc == 0

    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == (
        profiles_dir / "frontend" / "CLAUDE.md"
    ).read_text(encoding="utf-8")
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not (target_dir / "skills" / "jenkins-triage").exists()
    assert (target_dir / "skills" / "react-component" / "SKILL.md").is_file()
    assert (target_dir / "skills" / "a11y-audit" / "SKILL.md").is_file()

    frontend_mcp = json.loads((target_dir / "mcp.json").read_text(encoding="utf-8"))
    assert "jenkins" not in frontend_mcp["mcpServers"]
    assert "figma" in frontend_mcp["mcpServers"]
    assert "web-docs" in frontend_mcp["mcpServers"]

    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "frontend"
    assert sorted(state.managed_skills) == ["a11y-audit", "react-component"]
    assert sorted(state.managed_mcps) == ["figma", "web-docs"]
    assert inspect_status(target_dir).is_clean

    # 4. Apply devops again and repeat for idempotency
    for _ in range(2):
        rc = main(
            [
                "apply",
                "devops",
                "--profiles-dir",
                str(profiles_dir),
                "--target-dir",
                str(target_dir),
            ]
        )
        assert rc == 0

    assert not (target_dir / "skills" / "react-component").exists()
    assert not (target_dir / "skills" / "a11y-audit").exists()
    assert (target_dir / "skills" / "terraform-plan" / "SKILL.md").is_file()
    assert (target_dir / "skills" / "jenkins-triage" / "SKILL.md").is_file()

    capsys.readouterr()
    rc = main(
        [
            "status",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out.lower()
    assert "devops" in out
    assert "clean" in out
    assert inspect_status(target_dir).is_clean


def test_shipped_repo_profiles_validate_and_switch(
    tmp_path: Path,
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repo's shipped ./profiles/devops and ./profiles/frontend validate and switch cleanly."""
    repo_profiles = repo_root / "profiles"
    target_dir = tmp_path / "target"

    assert set(list_profiles(repo_profiles)) >= {"devops", "frontend"}

    devops = load_profile(repo_profiles, "devops")
    assert set(devops.enabled_skills) == {"terraform-plan", "jenkins-triage"}
    assert "jenkins" in devops.mcp_servers

    frontend = load_profile(repo_profiles, "frontend")
    assert set(frontend.enabled_skills) == {"react-component", "a11y-audit"}
    assert {"figma", "web-docs"} <= set(frontend.mcp_servers)

    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "shipped-jenkins-tok")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "shipped-figma-tok")

    assert (
        main(
            [
                "--profiles-dir",
                str(repo_profiles),
                "--target-dir",
                str(target_dir),
                "apply",
                "devops",
            ]
        )
        == 0
    )
    assert inspect_status(target_dir).is_clean

    assert (
        main(
            [
                "switch",
                "frontend",
                "--profiles-dir",
                str(repo_profiles),
                "--target-dir",
                str(target_dir),
            ]
        )
        == 0
    )
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not (target_dir / "skills" / "jenkins-triage").exists()
    assert (target_dir / "skills" / "react-component" / "SKILL.md").is_file()
    assert (target_dir / "skills" / "a11y-audit" / "SKILL.md").is_file()
    assert inspect_status(target_dir).is_clean


def test_init_is_non_clobbering_unless_forced(sandbox_dirs: tuple[Path, Path]) -> None:
    """Running init twice preserves customized profiles unless --force is passed."""
    profiles_dir, _ = sandbox_dirs

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    devops_claude = profiles_dir / "devops" / "CLAUDE.md"
    original_content = devops_claude.read_text(encoding="utf-8")
    custom_content = "# Custom DevOps Instructions\n"
    devops_claude.write_text(custom_content, encoding="utf-8")

    # Second init without --force must NOT overwrite custom edits
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert devops_claude.read_text(encoding="utf-8") == custom_content

    # init --force overwrites back to seeded template
    assert main(["init", "--force", "--profiles-dir", str(profiles_dir)]) == 0
    assert devops_claude.read_text(encoding="utf-8") == original_content


def test_global_flags_before_after_and_env_vars(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Global options work before/after subcommand and via CCENV_* env vars."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "env-jenkins-tok")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "env-figma-tok")

    # Flags before subcommand
    assert main(["--profiles-dir", str(profiles_dir), "init"]) == 0

    # Environment variables instead of flags
    monkeypatch.setenv("CCENV_PROFILES_DIR", str(profiles_dir))
    monkeypatch.setenv("CCENV_CLAUDE_DIR", str(target_dir))
    assert main(["apply", "devops"]) == 0
    assert load_state(target_dir) is not None
    assert load_state(target_dir).active_profile == "devops"  # type: ignore[union-attr]

    # Explicit flags after subcommand override env vars
    other_target = target_dir.parent / "override_target"
    assert main(["apply", "frontend", "--target-dir", str(other_target)]) == 0
    other_state = load_state(other_target)
    assert other_state is not None
    assert other_state.active_profile == "frontend"
    # Original env-var target remained on devops
    orig_state = load_state(target_dir)
    assert orig_state is not None
    assert orig_state.active_profile == "devops"


def test_cli_help_and_error_exit_codes(
    sandbox_dirs: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--help returns 0; missing profile and invalid arguments return non-zero ints."""
    profiles_dir, target_dir = sandbox_dirs
    assert main(["--help"]) == 0
    capsys.readouterr()

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    rc = main(
        [
            "apply",
            "does-not-exist",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc != 0
    assert "does-not-exist" in capsys.readouterr().err

    bad_rc = main(["unknown-subcommand"])
    assert isinstance(bad_rc, int) and bad_rc != 0
