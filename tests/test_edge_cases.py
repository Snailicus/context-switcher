"""Edge cases for clean switching that the other test files do not cover.

Each test sets up a real profiles folder and a fake ~/.claude/ inside tmp_path,
runs the CLI through main(), and checks what is left on disk.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from context_switcher.cli import main
from context_switcher.state import STATE_FILENAME, load_state

JENKINS_TOKEN = "edge-jenkins-token"
FIGMA_TOKEN = "edge-figma-token"


@pytest.fixture
def env(
    sandbox_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, list[str]]:
    """Seed the example profiles, set fake tokens, and return (profiles, target, flags)."""
    profiles_dir, target_dir = sandbox_dirs
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", JENKINS_TOKEN)
    monkeypatch.setenv("CCENV_SECRET_FIGMA_ACCESS_TOKEN", FIGMA_TOKEN)
    assert main(["init", "--profiles-dir", str(profiles_dir)]) == 0
    flags = ["--profiles-dir", str(profiles_dir), "--target-dir", str(target_dir)]
    return profiles_dir, target_dir, flags


def _files(root: Path) -> set[str]:
    """Every regular file under root, as relative paths (backups excluded)."""
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and ".ccenv-backup" not in p.parts
    }


def _enable_skills(profile_dir: Path, skills: list[str]) -> None:
    """Rewrite the [skills].enabled line of a profile.toml."""
    toml = profile_dir / "profile.toml"
    lines = toml.read_text(encoding="utf-8").splitlines()
    new = [f"enabled = {json.dumps(skills)}" if ln.startswith("enabled =") else ln for ln in lines]
    toml.write_text("\n".join(new) + "\n", encoding="utf-8")


# --- Skills ---------------------------------------------------------------


def test_skill_shared_by_both_profiles_survives_switch(env) -> None:
    """A skill used by both profiles stays installed; only devops-only skills go."""
    profiles_dir, target_dir, flags = env
    shutil.copytree(
        profiles_dir / "devops" / "skills" / "jenkins-triage",
        profiles_dir / "frontend" / "skills" / "jenkins-triage",
    )
    _enable_skills(profiles_dir / "frontend", ["react-component", "a11y-audit", "jenkins-triage"])

    assert main(["apply", "devops", *flags]) == 0
    assert main(["switch", "frontend", *flags]) == 0

    skills = {p.name for p in (target_dir / "skills").iterdir()}
    assert skills == {"react-component", "a11y-audit", "jenkins-triage"}

    # And back again: the shared skill must not be deleted on the way.
    assert main(["switch", "devops", *flags]) == 0
    assert {p.name for p in (target_dir / "skills").iterdir()} == {
        "terraform-plan",
        "jenkins-triage",
    }


def test_skill_with_nested_files_is_copied_and_fully_removed(env) -> None:
    """Extra files and sub-folders inside a skill are installed, keep their mode, and go away."""
    profiles_dir, target_dir, flags = env
    skill = profiles_dir / "devops" / "skills" / "terraform-plan"
    (skill / "scripts").mkdir()
    script = skill / "scripts" / "plan.sh"
    script.write_text("#!/bin/sh\necho plan\n", encoding="utf-8")
    script.chmod(0o755)
    (skill / "reference.md").write_text("notes\n", encoding="utf-8")

    assert main(["apply", "devops", *flags]) == 0
    installed = target_dir / "skills" / "terraform-plan" / "scripts" / "plan.sh"
    assert installed.is_file()
    assert installed.stat().st_mode & stat.S_IXUSR, "executable bit was lost"
    assert (target_dir / "skills" / "terraform-plan" / "reference.md").is_file()

    assert main(["switch", "frontend", *flags]) == 0
    assert not (target_dir / "skills" / "terraform-plan").exists()


def test_switch_after_user_deleted_a_managed_file(env) -> None:
    """If the user deleted a managed file by hand, switching still works and leaves no junk."""
    _, target_dir, flags = env
    assert main(["apply", "devops", *flags]) == 0
    (target_dir / "skills" / "jenkins-triage" / "SKILL.md").unlink()

    assert main(["switch", "frontend", *flags]) == 0
    assert not (target_dir / "skills" / "jenkins-triage").exists()
    assert not (target_dir / "skills" / "terraform-plan").exists()


# --- Repeated runs ----------------------------------------------------------


def test_many_switches_end_in_same_state_as_one_apply(
    env, tmp_path: Path, snapshot_hashes: Callable[[Path], dict[str, str]]
) -> None:
    """devops -> frontend -> devops -> frontend leaves exactly what a single apply would."""
    profiles_dir, target_dir, flags = env
    for name in ["devops", "frontend", "devops", "frontend"]:
        assert main(["switch", name, *flags]) == 0

    fresh = tmp_path / "fresh_target"
    assert (
        main(["apply", "frontend", "--profiles-dir", str(profiles_dir), "--target-dir", str(fresh)])
        == 0
    )

    after_many = snapshot_hashes(target_dir)
    after_one = snapshot_hashes(fresh)
    after_many.pop(STATE_FILENAME)  # contains a timestamp
    after_one.pop(STATE_FILENAME)
    assert after_many == after_one


def test_apply_same_profile_twice_changes_nothing(
    env, snapshot_hashes: Callable[[Path], dict[str, str]]
) -> None:
    """Re-applying the active profile leaves every file byte-identical."""
    _, target_dir, flags = env
    assert main(["apply", "devops", *flags]) == 0
    before = snapshot_hashes(target_dir)
    before.pop(STATE_FILENAME)

    assert main(["apply", "devops", *flags]) == 0
    after = snapshot_hashes(target_dir)
    after.pop(STATE_FILENAME)
    assert before == after


# --- Crash in the middle of a switch ----------------------------------------


def test_crash_mid_switch_is_reported_and_force_recovers(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash halfway through a switch leaves a mixed tree; --force brings it back to clean."""
    _, target_dir, flags = env
    assert main(["apply", "devops", *flags]) == 0

    real_replace = os.replace
    calls = {"n": 0}

    def crash_on_third_write(src, dst, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("simulated crash")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", crash_on_third_write)
    try:
        rc = main(["switch", "frontend", *flags])
    except OSError:
        rc = 1
    monkeypatch.setattr(os, "replace", real_replace)
    assert rc != 0

    # State was not updated, so the tool still thinks devops is active
    # and must refuse a normal switch instead of guessing.
    assert load_state(target_dir).active_profile == "devops"
    assert main(["switch", "frontend", *flags]) == 1

    # --force recovers to a clean frontend setup with no devops leftovers.
    assert main(["switch", "frontend", "--force", *flags]) == 0
    assert _files(target_dir) == {
        STATE_FILENAME,
        "CLAUDE.md",
        "mcp.json",
        "skills/react-component/SKILL.md",
        "skills/a11y-audit/SKILL.md",
    }
    # No temp files left behind from the interrupted write.
    assert not [p for p in target_dir.rglob("*") if "tmp" in p.name.lower()]


# --- Secrets ---------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    ['has"quote', "back\\slash", "new\nline", "unicode-ש-✓", "  spaces  "],
)
def test_tokens_with_special_characters_produce_valid_json(
    env, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    """Whatever the token contains, mcp.json is valid JSON and holds it exactly."""
    _, target_dir, flags = env
    monkeypatch.setenv("CCENV_SECRET_JENKINS_API_TOKEN", token)
    assert main(["apply", "devops", *flags]) == 0

    data = json.loads((target_dir / "mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["jenkins"]["env"]["JENKINS_API_TOKEN"] == token


def test_token_is_never_written_into_profiles_dir(env) -> None:
    """After apply and switch, no file in the versioned profiles folder contains a token."""
    profiles_dir, _, flags = env
    assert main(["apply", "devops", *flags]) == 0
    assert main(["switch", "frontend", *flags]) == 0

    for path in profiles_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert JENKINS_TOKEN not in text, path
            assert FIGMA_TOKEN not in text, path


def test_old_token_is_gone_after_switch(env) -> None:
    """After switching away from devops, its token is no longer anywhere in mcp.json."""
    _, target_dir, flags = env
    assert main(["apply", "devops", *flags]) == 0
    assert main(["switch", "frontend", *flags]) == 0
    assert JENKINS_TOKEN not in (target_dir / "mcp.json").read_text(encoding="utf-8")


def test_force_backup_of_mcp_json_is_private(env) -> None:
    """A --force backup of mcp.json holds a token, so it must be readable only by the user."""
    _, target_dir, flags = env
    assert main(["apply", "devops", *flags]) == 0
    with (target_dir / "mcp.json").open("a", encoding="utf-8") as f:
        f.write(" ")  # local edit -> drift -> needs --force

    assert main(["switch", "frontend", "--force", *flags]) == 0
    backups = list((target_dir / ".ccenv-backup").rglob("mcp.json"))
    assert backups, "expected mcp.json to be backed up"
    for backup in backups:
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
