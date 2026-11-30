"""Acceptance tests for the mission's required init/apply/switch/status session."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.state import STATE_FILENAME, inspect_status, load_state

DEVOPS_FILES = {
    "CLAUDE.md",
    "mcp.json",
    "skills/jenkins-triage/SKILL.md",
    "skills/terraform-plan/SKILL.md",
}
FRONTEND_FILES = {
    "CLAUDE.md",
    "mcp.json",
    "skills/a11y-audit/SKILL.md",
    "skills/react-component/SKILL.md",
}


@pytest.fixture(autouse=True)
def secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide demo secrets for both bundled profiles."""
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "demo-jenkins-token")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "demo-figma-token")


def _base(profiles_dir: Path, target_dir: Path) -> list[str]:
    return ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]


def _files(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


def _profile_files(root: Path) -> dict[str, str]:
    return {
        rel: path.read_text(encoding="utf-8")
        for rel, path in (
            (path.relative_to(root).as_posix(), path)
            for path in sorted(root.rglob("*"))
            if path.is_file() and not path.is_symlink()
        )
        if rel != STATE_FILENAME
    }


def test_required_cli_session_applies_and_switches_cleanly(
    sandbox_dirs: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """init -> apply devops -> apply frontend -> status leaves one clean profile."""
    profiles_dir, target_dir = sandbox_dirs
    base = _base(profiles_dir, target_dir)

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0
    assert _files(target_dir) == DEVOPS_FILES | {STATE_FILENAME}

    assert main(["apply", "frontend", *base]) == 0
    assert _files(target_dir) == FRONTEND_FILES | {STATE_FILENAME}

    capsys.readouterr()
    assert main(["status", *base]) == 0
    out = capsys.readouterr().out
    assert "Active profile: frontend" in out
    assert "Status: clean" in out

    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "frontend"
    assert set(state.managed_files) == FRONTEND_FILES

    mcp = json.loads((target_dir / "mcp.json").read_text(encoding="utf-8"))
    assert set(mcp["mcpServers"]) == {"figma", "web-docs"}
    assert "demo-figma-token" in (target_dir / "mcp.json").read_text(encoding="utf-8")
    assert "jenkins" not in (target_dir / "mcp.json").read_text(encoding="utf-8")


def test_switch_round_trip_matches_fresh_apply(
    sandbox_dirs: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    """devops -> frontend -> devops produces exactly the same tree as a fresh devops apply."""
    profiles_dir, target_dir = sandbox_dirs
    fresh_target = tmp_path / "fresh_target"
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    fresh_base = _base(profiles_dir, fresh_target)
    live_base = _base(profiles_dir, target_dir)
    assert main(["apply", "devops", *fresh_base]) == 0
    fresh = _profile_files(fresh_target)

    assert main(["apply", "devops", *live_base]) == 0
    assert main(["switch", "frontend", *live_base]) == 0
    assert main(["switch", "devops", *live_base]) == 0

    assert _profile_files(target_dir) == fresh
    assert not (target_dir / "skills" / "react-component").exists()
    assert not (target_dir / "skills" / "a11y-audit").exists()
    assert inspect_status(target_dir).is_clean


def test_unmanaged_history_and_handwritten_skills_survive_every_switch(
    sandbox_dirs: tuple[Path, Path],
) -> None:
    """Unmanaged files never collide with managed files and survive repeated switching."""
    profiles_dir, target_dir = sandbox_dirs
    target_dir.mkdir()
    history = target_dir / "history.jsonl"
    history.write_bytes(b'{"session": "keep"}\n')
    handwritten = target_dir / "skills" / "my-skill" / "SKILL.md"
    handwritten.parent.mkdir(parents=True)
    handwritten.write_bytes(b"# My Handwritten Skill\n")
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]

    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    for command, profile in (
        ("apply", "devops"),
        ("switch", "frontend"),
        ("switch", "devops"),
    ):
        assert main([command, profile, *base]) == 0

    assert history.read_bytes() == b'{"session": "keep"}\n'
    assert handwritten.read_bytes() == b"# My Handwritten Skill\n"
    assert inspect_status(target_dir).is_clean


def test_active_profile_owns_mcp_json_and_skills(
    sandbox_dirs: tuple[Path, Path],
) -> None:
    """mcp.json and skills/ contain only the active profile's managed entries."""
    profiles_dir, target_dir = sandbox_dirs
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0

    mcp_text = (target_dir / "mcp.json").read_text(encoding="utf-8")
    assert set(json.loads(mcp_text)["mcpServers"]) == {"jenkins"}
    assert "demo-figma-token" not in mcp_text

    assert main(["switch", "frontend", *base]) == 0
    mcp_text = (target_dir / "mcp.json").read_text(encoding="utf-8")
    assert set(json.loads(mcp_text)["mcpServers"]) == {"figma", "web-docs"}
    assert "demo-jenkins-token" not in mcp_text
    assert {p.name for p in (target_dir / "skills").iterdir()} == {
        "a11y-audit",
        "react-component",
    }


def test_status_reports_drift_and_missing_files(
    sandbox_dirs: tuple[Path, Path],
    snapshot_hashes: Callable[[Path], dict[str, str]],
) -> None:
    """status detects locally modified and deleted managed files."""
    profiles_dir, target_dir = sandbox_dirs
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0

    (target_dir / "CLAUDE.md").write_text("# locally edited\n", encoding="utf-8")
    (target_dir / "mcp.json").unlink()

    status = inspect_status(target_dir)
    assert not status.is_clean
    by_path = {entry.rel_path: entry.status for entry in status.file_statuses}
    assert by_path["CLAUDE.md"] == "modified"
    assert by_path["mcp.json"] == "missing"
    assert by_path["skills/terraform-plan/SKILL.md"] == "clean"

    # Status never mutates the target.
    before = snapshot_hashes(target_dir)
    assert main(["status", *base]) == 0
    assert snapshot_hashes(target_dir) == before
