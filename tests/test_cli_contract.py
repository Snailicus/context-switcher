"""CLI contract tests: help, exit codes, and actionable error messages."""

from __future__ import annotations

from pathlib import Path

import pytest

from context_switcher.cli import main


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["init", "--help"],
        ["apply", "--help"],
        ["switch", "--help"],
        ["status", "--help"],
        ["diff", "--help"],
        ["secret", "--help"],
        ["secret", "check", "--help"],
    ],
)
def test_every_command_has_help(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """Every command and subcommand documents itself and exits 0."""
    assert main(argv) == 0
    assert "usage:" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown-command"],
        ["apply"],
        ["switch"],
        ["diff"],
        ["secret"],
        ["secret", "unknown"],
    ],
)
def test_invalid_invocations_return_argparse_error(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing commands or arguments return a non-zero integer without a traceback."""
    rc = main(argv)
    assert isinstance(rc, int) and rc != 0
    err = capsys.readouterr().err
    assert "usage:" in err
    assert "Traceback" not in err


def test_missing_profile_reports_name_and_exit_1(
    sandbox_dirs: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """Applying an unknown profile explains what was missing and does not create the target."""
    profiles_dir, target_dir = sandbox_dirs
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
    assert rc == 1
    err = capsys.readouterr().err
    assert "does-not-exist" in err
    assert "not found" in err.lower()
    assert not target_dir.exists()


def test_missing_secret_fails_closed_before_any_write(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing secret names the env-var key and leaves the target untouched."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.delenv("CCENV_SECRET_JENKINS_API_TOKEN", raising=False)
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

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
    assert rc == 1
    err = capsys.readouterr().err
    assert "jenkins_api_token" in err
    assert "CCENV_SECRET_JENKINS_API_TOKEN" in err
    assert not target_dir.exists()


def test_drift_refusal_exit_code_and_force_recovery(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Local drift exits 1 with a --force hint; --force succeeds and creates a backup."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "contract-jenkins")
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", "contract-figma")
    base = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    assert main(["apply", "devops", *base]) == 0

    drifted = "# local edit\n"
    (target_dir / "CLAUDE.md").write_text(drifted, encoding="utf-8")
    capsys.readouterr()

    rc = main(["switch", "frontend", *base])
    assert rc == 1
    err = capsys.readouterr().err
    assert "CLAUDE.md" in err
    assert "--force" in err
    assert (target_dir / "CLAUDE.md").read_text(encoding="utf-8") == drifted

    assert main(["switch", "frontend", "--force", *base]) == 0
    backups = sorted((target_dir / ".ccenv-backup").iterdir())
    assert (backups[-1] / "CLAUDE.md").read_text(encoding="utf-8") == drifted


def test_status_is_a_clean_read_only_noop_for_unmanaged_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """status on a missing or unmanaged target exits 0 and reports no active profile."""
    target_dir = tmp_path / "never_managed"
    assert main(["status", "--target-dir", str(target_dir)]) == 0
    out = capsys.readouterr().out
    assert "Active profile: none" in out
    assert "Status: unmanaged" in out
    assert not target_dir.exists()


def test_secret_check_exit_codes(
    sandbox_dirs: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """secret check exits 1 for missing secrets and 0 when every value is present."""
    profiles_dir, _ = sandbox_dirs
    monkeypatch.delenv("CCENV_SECRET_JENKINS_API_TOKEN", raising=False)
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0

    assert main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)]) == 1
    assert "CCENV_SECRET_JENKINS_API_TOKEN" in capsys.readouterr().out

    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", "present")
    assert main(["secret", "check", "devops", "--profiles-dir", str(profiles_dir)]) == 0
    assert "present" not in capsys.readouterr().out
