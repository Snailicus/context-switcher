"""Tests for XDG default profile discovery, diff, and deactivate."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from context_switcher.cli import default_profiles_dir, main
from context_switcher.models import DriftConflictError, ProfileNotFoundError, load_profile
from context_switcher.reconciler import apply_profile, deactivate_profile, diff_profile
from context_switcher.state import STATE_FILENAME, load_state


def test_xdg_default_profiles_dir_and_cwd_independence(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Default profiles dir uses $XDG_CONFIG_HOME/ccenv/profiles and works from any CWD."""
    expected_profiles = isolated_env / ".config" / "ccenv" / "profiles"
    assert default_profiles_dir() == expected_profiles

    unrelated_cwd = tmp_path / "some_unrelated_empty_dir"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    target_dir = tmp_path / "target_claude"
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "xdg-jenkins-token")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "xdg-figma-token")

    # Applying before init fails with a helpful "context-switcher init" hint
    capsys.readouterr()
    rc = main(["apply", "devops", "--target-dir", str(target_dir)])
    assert rc != 0
    err = capsys.readouterr().err
    assert "context-switcher init" in err

    # init seeds $XDG_CONFIG_HOME/ccenv/profiles/{devops,frontend}
    assert main(["init"]) == 0
    assert (expected_profiles / "devops" / "profile.toml").is_file()
    assert (expected_profiles / "frontend" / "profile.toml").is_file()

    # apply devops and switch frontend work from unrelated CWD without --profiles-dir
    assert main(["apply", "devops", "--target-dir", str(target_dir)]) == 0
    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "devops"

    assert main(["switch", "frontend", "--target-dir", str(target_dir)]) == 0
    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "frontend"


def test_xdg_default_falls_back_to_home_config_when_unset(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When XDG_CONFIG_HOME is unset, default profiles dir falls back to $HOME/.config/ccenv/profiles."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    expected = isolated_env / ".config" / "ccenv" / "profiles"
    assert default_profiles_dir() == expected

    assert main(["init"]) == 0
    assert (expected / "devops" / "profile.toml").is_file()
    assert (expected / "frontend" / "profile.toml").is_file()


def test_load_profile_missing_profiles_dir_hints_init(tmp_path: Path) -> None:
    """load_profile includes a 'context-switcher init' hint when profiles_dir is absent."""
    missing_dir = tmp_path / "no_such_profiles_dir"
    with pytest.raises(ProfileNotFoundError) as exc_info:
        load_profile(missing_dir, "devops")
    assert "context-switcher init" in str(exc_info.value)


def test_diff_before_first_apply_is_read_only_and_redacts_secrets(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """diff before first apply lists additions, never creates target_dir, and never leaks secrets."""
    profiles_dir, target_dir = sandbox_dirs
    jenkins_secret = "ultra-secret-jenkins-diff-001"
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", jenkins_secret)
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    assert not target_dir.exists()
    report = diff_profile(profiles_dir, target_dir, "devops")

    assert not target_dir.exists()
    assert report.previous_profile is None
    assert report.target_profile == "devops"
    assert report.has_changes is True
    assert set(report.files_to_add) == {
        "CLAUDE.md",
        "mcp.json",
        "skills/jenkins-triage/SKILL.md",
        "skills/terraform-plan/SKILL.md",
    }
    assert report.files_to_modify == []
    assert report.files_to_remove == []
    assert report.files_unchanged == []
    assert set(report.skills_to_install) == {"terraform-plan", "jenkins-triage"}
    assert report.skills_to_remove == []
    assert report.mcps_to_configure == ["jenkins"]
    assert report.mcps_to_remove == []
    assert report.conflicts == []
    assert "CLAUDE.md" in report.unified_diffs
    assert "mcp.json" not in report.unified_diffs
    for diff_text in report.unified_diffs.values():
        assert jenkins_secret not in diff_text

    # CLI diff also leaves target_dir uncreated and never prints resolved secrets
    capsys.readouterr()
    rc = main(
        [
            "diff",
            "devops",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    assert not target_dir.exists()
    captured = capsys.readouterr()
    assert jenkins_secret not in captured.out
    assert jenkins_secret not in captured.err
    assert "CLAUDE.md" in captured.out


def test_diff_between_devops_and_frontend_never_leaks_secrets(
    sandbox_dirs: tuple[Path, Path],
    snapshot_hashes: Callable[[Path], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """diff from active devops to frontend categorizes add/modify/remove and hides mcp.json diff."""
    profiles_dir, target_dir = sandbox_dirs
    jenkins_secret = "super-secret-jenkins-diff-abc"
    figma_secret = "super-secret-figma-diff-xyz"
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", jenkins_secret)
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", figma_secret)
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    before_hashes = snapshot_hashes(target_dir)
    report = diff_profile(profiles_dir, target_dir, "frontend")

    assert snapshot_hashes(target_dir) == before_hashes
    assert report.previous_profile == "devops"
    assert report.target_profile == "frontend"
    assert report.has_changes is True
    assert set(report.files_to_modify) == {"CLAUDE.md", "mcp.json"}
    assert set(report.files_to_remove) == {
        "skills/jenkins-triage/SKILL.md",
        "skills/terraform-plan/SKILL.md",
    }
    assert set(report.files_to_add) == {
        "skills/a11y-audit/SKILL.md",
        "skills/react-component/SKILL.md",
    }
    assert report.files_unchanged == []
    assert set(report.skills_to_remove) == {"jenkins-triage", "terraform-plan"}
    assert set(report.skills_to_install) == {"a11y-audit", "react-component"}
    assert report.mcps_to_remove == ["jenkins"]
    assert report.mcps_to_configure == ["figma", "web-docs"]
    assert report.conflicts == []
    assert "CLAUDE.md" in report.unified_diffs
    assert "mcp.json" not in report.unified_diffs

    capsys.readouterr()
    rc = main(
        [
            "diff",
            "frontend",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    assert snapshot_hashes(target_dir) == before_hashes
    captured = capsys.readouterr()
    for secret in (jenkins_secret, figma_secret):
        assert secret not in captured.out
        assert secret not in captured.err


def test_diff_active_clean_profile_shows_unchanged_and_no_changes(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """diff against the already-active clean profile reports has_changes=False."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "clean-jenkins-token")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    report = diff_profile(profiles_dir, target_dir, "devops")
    assert report.previous_profile == "devops"
    assert report.target_profile == "devops"
    assert report.has_changes is False
    assert report.files_to_add == []
    assert report.files_to_modify == []
    assert report.files_to_remove == []
    assert set(report.files_unchanged) == {
        "CLAUDE.md",
        "mcp.json",
        "skills/jenkins-triage/SKILL.md",
        "skills/terraform-plan/SKILL.md",
    }
    assert report.conflicts == []
    assert report.unified_diffs == {}


def test_diff_with_manual_drift_reports_conflicts_without_mutating_disk(
    sandbox_dirs: tuple[Path, Path],
    snapshot_hashes: Callable[[Path], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Manual drift on CLAUDE.md populates report.conflicts without crashing or mutating disk."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "drift-jenkins-tok")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "drift-figma-tok")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    claude_md = target_dir / "CLAUDE.md"
    claude_md.write_text(
        claude_md.read_text(encoding="utf-8") + "\n<!-- local drift -->\n",
        encoding="utf-8",
    )
    before_hashes = snapshot_hashes(target_dir)

    report = diff_profile(profiles_dir, target_dir, "frontend")
    assert report.conflicts
    assert any("CLAUDE.md" in c for c in report.conflicts)
    assert snapshot_hashes(target_dir) == before_hashes

    capsys.readouterr()
    rc = main(
        [
            "diff",
            "frontend",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    assert snapshot_hashes(target_dir) == before_hashes
    captured = capsys.readouterr()
    assert "--force" in captured.out or "conflict" in captured.out.lower()
    assert "drift-jenkins-tok" not in captured.out
    assert "drift-figma-tok" not in captured.out


def test_deactivate_removes_managed_artifacts_and_preserves_unmanaged(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deactivate removes managed files, managed skills, and state while preserving user files."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "deact-jenkins-tok")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    target_dir.mkdir(parents=True)
    history_file = target_dir / "history.jsonl"
    handwritten = target_dir / "skills" / "my-handwritten-skill" / "SKILL.md"
    handwritten.parent.mkdir(parents=True)
    history_bytes = b'{"session": "keep"}\n'
    handwritten_bytes = b"# Keep My Skill\n"
    history_file.write_bytes(history_bytes)
    handwritten.write_bytes(handwritten_bytes)

    apply_profile(profiles_dir, target_dir, "devops")

    rc = main(["deactivate", "--target-dir", str(target_dir)])
    assert rc == 0

    # Managed files, managed skill dirs, and state file are gone
    assert not (target_dir / "CLAUDE.md").exists()
    assert not (target_dir / "mcp.json").exists()
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not (target_dir / "skills" / "jenkins-triage").exists()
    assert not (target_dir / STATE_FILENAME).exists()

    # Unmanaged files and skills directory survive untouched
    assert history_file.read_bytes() == history_bytes
    assert handwritten.read_bytes() == handwritten_bytes


def test_deactivate_prunes_empty_skills_dir_when_no_unmanaged_skills(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deactivate prunes skills/ itself when no unmanaged sibling skills remain."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "deact-prune-tok")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    report = deactivate_profile(target_dir)
    assert report.deactivated_profile == "devops"
    assert set(report.skills_removed) == {"jenkins-triage", "terraform-plan"}
    assert not (target_dir / "skills").exists()
    assert not (target_dir / STATE_FILENAME).exists()


def test_deactivate_blocks_on_drift_without_force_and_succeeds_with_force(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual drift on CLAUDE.md or untracked files in managed skill dirs requires --force."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "deact-drift-tok")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    claude_md = target_dir / "CLAUDE.md"
    edited = claude_md.read_text(encoding="utf-8") + "\n<!-- edited locally -->\n"
    claude_md.write_text(edited, encoding="utf-8")
    extra_file = target_dir / "skills" / "terraform-plan" / "scratch.md"
    extra_file.write_text("# scratch\n", encoding="utf-8")

    # API refuses without force
    with pytest.raises(DriftConflictError) as exc_info:
        deactivate_profile(target_dir, force=False)
    assert any("CLAUDE.md" in c for c in exc_info.value.conflicts)

    # CLI refuses with exit code 1 and leaves files intact
    rc = main(["deactivate", "--target-dir", str(target_dir)])
    assert rc == 1
    assert claude_md.read_text(encoding="utf-8") == edited
    assert extra_file.is_file()
    assert (target_dir / STATE_FILENAME).is_file()

    # CLI succeeds with --force (exit code 0) and cleans everything managed
    rc = main(["deactivate", "--force", "--target-dir", str(target_dir)])
    assert rc == 0
    assert not claude_md.exists()
    assert not (target_dir / "mcp.json").exists()
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not (target_dir / STATE_FILENAME).exists()


def test_deactivate_on_unmanaged_target_is_clean_noop(
    tmp_path: Path,
) -> None:
    """Running deactivate on a missing or already-unmanaged target is a clean exit-0 no-op."""
    nonexistent = tmp_path / "never_managed"
    report = deactivate_profile(nonexistent)
    assert report.deactivated_profile is None
    assert report.files_removed == []
    assert report.skills_removed == []
    assert not nonexistent.exists()

    assert main(["deactivate", "--target-dir", str(nonexistent)]) == 0
    assert not nonexistent.exists()

    # Existing directory with only unmanaged files is also a clean no-op
    unmanaged_dir = tmp_path / "only_unmanaged"
    unmanaged_dir.mkdir()
    keep = unmanaged_dir / "history.jsonl"
    keep.write_text('{"ok": true}\n', encoding="utf-8")

    assert main(["deactivate", "--target-dir", str(unmanaged_dir)]) == 0
    assert keep.read_text(encoding="utf-8") == '{"ok": true}\n'
