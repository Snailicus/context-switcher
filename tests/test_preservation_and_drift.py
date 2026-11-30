"""Tests for unmanaged file preservation, collision safety, and drift protection."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.models import DriftConflictError, StateError
from context_switcher.reconciler import (
    apply_profile,
    deactivate_profile,
    diff_profile,
    switch_profile,
)
from context_switcher.state import inspect_status, load_state


def test_unmanaged_files_and_handwritten_skills_survive_switches(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unmanaged auth, history, and handwritten skills survive byte-for-byte across switches."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    target_dir.mkdir(parents=True)
    history_file = target_dir / "history.jsonl"
    creds_file = target_dir / ".credentials.json"
    handwritten_skill = target_dir / "skills" / "my-handwritten-skill" / "SKILL.md"
    handwritten_skill.parent.mkdir(parents=True)

    history_bytes = b'{"ts": 1, "prompt": "keep me"}\n'
    creds_bytes = b'{"oauth_token": "do-not-touch"}\n'
    handwritten_bytes = b"# My Handwritten Skill\nNever remove this.\n"

    history_file.write_bytes(history_bytes)
    creds_file.write_bytes(creds_bytes)
    handwritten_skill.write_bytes(handwritten_bytes)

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
    assert (
        main(
            [
                "switch",
                "frontend",
                "--profiles-dir",
                str(profiles_dir),
                "--target-dir",
                str(target_dir),
            ]
        )
        == 0
    )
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

    assert history_file.read_bytes() == history_bytes
    assert creds_file.read_bytes() == creds_bytes
    assert handwritten_skill.read_bytes() == handwritten_bytes


def test_preexisting_unmanaged_claude_md_requires_force(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-existing unmanaged CLAUDE.md is refused without --force and overwritten with --force."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    target_dir.mkdir(parents=True)
    preexisting = "# User's hand-edited CLAUDE.md\n"
    (target_dir / "CLAUDE.md").write_text(preexisting, encoding="utf-8")

    # API refuses with DriftConflictError
    with pytest.raises(DriftConflictError) as exc_info:
        apply_profile(profiles_dir, target_dir, "devops", force=False)
    assert any("CLAUDE.md" in c for c in exc_info.value.conflicts)
    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == preexisting
    assert load_state(target_dir) is None

    # CLI refuses with non-zero exit
    rc = main(
        ["apply", "devops", "--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    )
    assert rc != 0
    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == preexisting

    # With --force, overwrites and tracks cleanly
    rc = main(
        [
            "apply",
            "devops",
            "--force",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == (
        profiles_dir / "devops" / "CLAUDE.md"
    ).read_text(encoding="utf-8")
    assert inspect_status(target_dir).is_clean


def test_preexisting_unmanaged_skill_collision_requires_force(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-existing unmanaged skills/terraform-plan/SKILL.md blocks apply without --force."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    collision_file = target_dir / "skills" / "terraform-plan" / "SKILL.md"
    collision_file.parent.mkdir(parents=True)
    collision_file.write_text("# Unmanaged colliding skill\n", encoding="utf-8")

    with pytest.raises(DriftConflictError):
        apply_profile(profiles_dir, target_dir, "devops", force=False)
    assert collision_file.read_text(encoding="utf-8") == "# Unmanaged colliding skill\n"

    report = apply_profile(profiles_dir, target_dir, "devops", force=True)
    assert report.active_profile == "devops"
    assert collision_file.read_text(encoding="utf-8") == (
        profiles_dir / "devops" / "skills" / "terraform-plan" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert inspect_status(target_dir).is_clean


def test_manual_drift_and_missing_file_detection(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Editing CLAUDE.md, skill files, or mcp.json, or deleting a managed file is detected."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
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

    # 1. Edit CLAUDE.md manually
    claude_path = target_dir / "CLAUDE.md"
    edited_claude = claude_path.read_text(encoding="utf-8") + "\n<!-- manual edit -->\n"
    claude_path.write_text(edited_claude, encoding="utf-8")

    status = inspect_status(target_dir)
    assert not status.is_clean
    claude_entry = next(e for e in status.file_statuses if e.rel_path == "CLAUDE.md")
    assert claude_entry.status == "modified"

    capsys.readouterr()
    assert (
        main(
            ["status", "--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
        )
        == 0
    )
    assert "modified" in capsys.readouterr().out.lower()

    # Switch without --force refuses and preserves manual edit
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
    assert claude_path.read_text(encoding="utf-8") == edited_claude

    # 2. Also test skill file drift, mcp.json drift, and missing managed file detection
    skill_path = target_dir / "skills" / "terraform-plan" / "SKILL.md"
    skill_path.write_text("# drifted skill\n", encoding="utf-8")
    mcp_path = target_dir / "mcp.json"
    mcp_path.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    missing_skill = target_dir / "skills" / "jenkins-triage" / "SKILL.md"
    missing_skill.unlink()

    status2 = inspect_status(target_dir)
    by_path = {e.rel_path: e.status for e in status2.file_statuses}
    assert by_path["CLAUDE.md"] == "modified"
    assert by_path["skills/terraform-plan/SKILL.md"] == "modified"
    assert by_path["mcp.json"] == "modified"
    assert by_path["skills/jenkins-triage/SKILL.md"] == "missing"

    capsys.readouterr()
    assert (
        main(
            ["status", "--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
        )
        == 0
    )
    status_out = capsys.readouterr().out.lower()
    assert "modified" in status_out
    assert "missing" in status_out

    # 3. Switch with --force succeeds and leaves target clean
    rc = main(
        [
            "switch",
            "frontend",
            "--force",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    assert inspect_status(target_dir).is_clean
    assert not (target_dir / "skills" / "terraform-plan").exists()


def test_untracked_file_inside_managed_skill_dir_blocks_switch(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An untracked file inside a managed skill dir blocks switch without --force."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    extra_file = target_dir / "skills" / "terraform-plan" / "extra.md"
    extra_file.write_text("# Untracked notes\n", encoding="utf-8")

    # Without --force: refused and extra.md preserved
    with pytest.raises(DriftConflictError):
        switch_profile(profiles_dir, target_dir, "frontend", force=False)
    assert extra_file.is_file()
    assert (target_dir / "skills" / "terraform-plan" / "SKILL.md").is_file()

    # With --force: succeeds and cleans up the removed skill directory completely
    report = switch_profile(profiles_dir, target_dir, "frontend", force=True)
    assert report.active_profile == "frontend"
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not extra_file.exists()
    assert inspect_status(target_dir).is_clean


def test_force_switch_with_symlinked_skill_dir_preserves_external_files(
    sandbox_dirs: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replacing a managed skill dir with an external symlink never deletes external files on --force."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    external_dir = tmp_path / "external_skill_target"
    external_dir.mkdir()
    external_skill_file = external_dir / "SKILL.md"
    external_content = "# External file outside target_dir — must never be deleted!\n"
    external_skill_file.write_text(external_content, encoding="utf-8")

    managed_skill_dir = target_dir / "skills" / "terraform-plan"
    shutil.rmtree(managed_skill_dir)
    managed_skill_dir.symlink_to(external_dir)

    report = apply_profile(profiles_dir, target_dir, "frontend", force=True)
    assert report.active_profile == "frontend"
    assert report.backup_dir is None
    assert not (target_dir / ".ccenv-backup").exists()
    assert not managed_skill_dir.exists()
    assert not managed_skill_dir.is_symlink()
    assert external_skill_file.read_text(encoding="utf-8") == external_content
    assert inspect_status(target_dir).is_clean


def test_broken_symlink_target_dir_raises_state_error_and_exits_cleanly(
    sandbox_dirs: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A broken symlink target_dir raises StateError cleanly across apply/diff/deactivate."""
    profiles_dir, _ = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    broken_target = tmp_path / "broken_claude_symlink"
    broken_target.symlink_to(tmp_path / "nonexistent_destination")
    assert broken_target.is_symlink()
    assert not broken_target.exists()

    with pytest.raises(StateError):
        apply_profile(profiles_dir, broken_target, "devops")
    with pytest.raises(StateError):
        diff_profile(profiles_dir, broken_target, "devops")
    with pytest.raises(StateError):
        deactivate_profile(broken_target)

    for argv in (
        ["apply", "devops", "--profiles-dir", str(profiles_dir), "--target-dir", str(broken_target)],
        ["diff", "devops", "--profiles-dir", str(profiles_dir), "--target-dir", str(broken_target)],
        ["deactivate", "--target-dir", str(broken_target)],
    ):
        capsys.readouterr()
        rc = main(argv)
        assert rc == 1
        err = capsys.readouterr().err
        assert "Traceback" not in err


def test_zero_skill_and_empty_mcp_profile_switch_pruning_behavior(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching to a zero-skill/empty-MCP profile prunes empty skills/ or keeps unmanaged skills."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    minimal_dir = profiles_dir / "minimal"
    minimal_dir.mkdir(parents=True)
    (minimal_dir / "profile.toml").write_text(
        'name = "minimal"\n'
        'description = "Zero skills and zero MCP servers"\n\n'
        "[skills]\n"
        "enabled = []\n\n"
        "[mcp_servers]\n",
        encoding="utf-8",
    )
    (minimal_dir / "CLAUDE.md").write_text("# Minimal Profile\n", encoding="utf-8")

    # Case 1: No unmanaged skills -> skills/ itself is pruned completely
    apply_profile(profiles_dir, target_dir, "devops")
    switch_profile(profiles_dir, target_dir, "minimal")
    assert not (target_dir / "skills").exists()
    assert json.loads((target_dir / "mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {}}
    assert inspect_status(target_dir).is_clean

    # Case 2: Unmanaged skill exists -> devops skills removed, skills/ & unmanaged skill preserved
    handwritten = target_dir / "skills" / "my-handwritten-skill" / "SKILL.md"
    handwritten.parent.mkdir(parents=True)
    handwritten_bytes = b"# Unmanaged personal skill\n"
    handwritten.write_bytes(handwritten_bytes)

    apply_profile(profiles_dir, target_dir, "devops")
    switch_profile(profiles_dir, target_dir, "minimal")
    assert not (target_dir / "skills" / "terraform-plan").exists()
    assert not (target_dir / "skills" / "jenkins-triage").exists()
    assert (target_dir / "skills").is_dir()
    assert handwritten.read_bytes() == handwritten_bytes
    assert inspect_status(target_dir).is_clean


def test_force_apply_backs_up_preexisting_unmanaged_claude_md(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Pre-existing unmanaged CLAUDE.md is backed up byte-for-byte on --force apply."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    target_dir.mkdir(parents=True)
    original_bytes = b"# My Personal CLAUDE.md\nDo not lose these notes!\n"
    claude_md = target_dir / "CLAUDE.md"
    claude_md.write_bytes(original_bytes)
    os.chmod(claude_md, 0o640)

    # Without --force: DriftConflictError includes backup hint
    with pytest.raises(DriftConflictError) as exc_info:
        apply_profile(profiles_dir, target_dir, "devops", force=False)
    expected_hint = (
        f"Re-run with --force to overwrite (originals are backed up to {target_dir}/.ccenv-backup/)."
    )
    assert expected_hint in str(exc_info.value)
    assert not (target_dir / ".ccenv-backup").exists()

    # With --force via API: backs up byte-for-byte with mode bits preserved
    report = apply_profile(profiles_dir, target_dir, "devops", force=True)
    assert report.backup_dir is not None
    assert report.backup_dir.parent == target_dir / ".ccenv-backup"
    assert re.fullmatch(r"\d{8}T\d{6}Z", report.backup_dir.name)
    backed_up_claude = report.backup_dir / "CLAUDE.md"
    assert backed_up_claude.read_bytes() == original_bytes
    assert (backed_up_claude.stat().st_mode & 0o777) == 0o640

    # Backups are never tracked in state and survive switches and deactivate
    state = load_state(target_dir)
    assert state is not None
    assert all(".ccenv-backup" not in p for p in state.managed_files)
    assert switch_profile(profiles_dir, target_dir, "frontend").backup_dir is None
    assert backed_up_claude.read_bytes() == original_bytes
    assert deactivate_profile(target_dir).backup_dir is None
    assert backed_up_claude.read_bytes() == original_bytes

    # CLI prints backup notice for apply --force
    second_bytes = b"# Second unmanaged file\n"
    claude_md.write_bytes(second_bytes)
    capsys.readouterr()
    rc = main(
        [
            "apply",
            "devops",
            "--force",
            "--profiles-dir",
            str(profiles_dir),
            "--target-dir",
            str(target_dir),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert f"Backed up 1 overwritten file(s) to {target_dir}/.ccenv-backup/" in out


def test_force_switch_and_deactivate_back_up_drifted_files(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Drifted managed files and untracked skill files are backed up on --force switch/deactivate."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    apply_profile(profiles_dir, target_dir, "devops")

    drifted_claude = b"# Drifted CLAUDE.md content\n"
    (target_dir / "CLAUDE.md").write_bytes(drifted_claude)
    untracked_skill_note = b"# Untracked skill note\n"
    (target_dir / "skills" / "terraform-plan" / "notes.md").write_bytes(untracked_skill_note)

    # switch --force backs up both conflicted files
    report = switch_profile(profiles_dir, target_dir, "frontend", force=True)
    assert report.backup_dir is not None
    assert (report.backup_dir / "CLAUDE.md").read_bytes() == drifted_claude
    assert (
        report.backup_dir / "skills" / "terraform-plan" / "notes.md"
    ).read_bytes() == untracked_skill_note
    # Unmodified files are not backed up
    assert not (report.backup_dir / "mcp.json").exists()

    # deactivate --force backs up drifted CLAUDE.md and prints CLI notice
    drifted_frontend = b"# Drifted frontend CLAUDE.md\n"
    (target_dir / "CLAUDE.md").write_bytes(drifted_frontend)
    capsys.readouterr()
    rc = main(["deactivate", "--force", "--target-dir", str(target_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"Backed up 1 overwritten file(s) to {target_dir}/.ccenv-backup/" in out
    backups = sorted((target_dir / ".ccenv-backup").iterdir())
    assert len(backups) == 2
    assert (backups[-1] / "CLAUDE.md").read_bytes() == drifted_frontend


def test_clean_switch_creates_no_backup_dir(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clean apply and switch operations with no conflicts never create .ccenv-backup."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "tok-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "tok-figma")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    r1 = apply_profile(profiles_dir, target_dir, "devops")
    assert r1.backup_dir is None
    assert not (target_dir / ".ccenv-backup").exists()

    r2 = switch_profile(profiles_dir, target_dir, "frontend")
    assert r2.backup_dir is None
    assert not (target_dir / ".ccenv-backup").exists()

    # Even with force=True when there are zero conflicts, no backup dir is created
    r3 = switch_profile(profiles_dir, target_dir, "devops", force=True)
    assert r3.backup_dir is None
    assert not (target_dir / ".ccenv-backup").exists()
