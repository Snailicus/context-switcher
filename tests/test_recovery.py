"""Recovery tests for corrupt state and forced backup behavior."""

from __future__ import annotations

from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.state import STATE_FILENAME, load_state


def test_corrupt_state_blocks_apply_until_force_recovers_it(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Corrupt state fails closed; --force replaces it with a valid state file."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "recover-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "recover-figma")
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0

    state_path = target_dir / STATE_FILENAME
    state_path.write_text("{definitely not json", encoding="utf-8")
    capsys.readouterr()

    assert main(["apply", "frontend", *base]) == 1
    err = capsys.readouterr().err
    assert STATE_FILENAME in err
    assert state_path.read_text(encoding="utf-8") == "{definitely not json"

    assert main(["apply", "frontend", "--force", *base]) == 0
    out = capsys.readouterr().out
    assert "Corrupt state file overwritten" in out

    state = load_state(target_dir)
    assert state is not None
    assert state.active_profile == "frontend"
    assert (target_dir / "CLAUDE.md").is_file()
    assert not (target_dir / "CLAUDE.md").is_symlink()


def test_forced_backup_directory_is_private_and_preserves_modes(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backup directory is 0700 and copied files retain their original mode bits."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "backup-jenkins")
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    target_dir.mkdir()
    original = target_dir / "CLAUDE.md"
    original.write_text("# handwritten notes\n", encoding="utf-8")
    original.chmod(0o640)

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

    backup_root = target_dir / ".ccenv-backup"
    backup_dirs = sorted(backup_root.iterdir())
    assert len(backup_dirs) == 1
    assert (backup_dirs[0].stat().st_mode & 0o777) == 0o700
    copied = backup_dirs[0] / "CLAUDE.md"
    assert copied.read_text(encoding="utf-8") == "# handwritten notes\n"
    assert (copied.stat().st_mode & 0o777) == 0o640


def test_status_flags_a_tampered_state_file(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """status refuses to guess when the state file is unsafe or corrupt."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "state-jenkins")
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0

    (target_dir / STATE_FILENAME).write_text("{broken", encoding="utf-8")
    capsys.readouterr()
    assert main(["status", *base]) == 1
    err = capsys.readouterr().err
    assert STATE_FILENAME in err
    assert "Traceback" not in err
