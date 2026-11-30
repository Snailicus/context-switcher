# Design Writeup — `context-switcher`

## Up-Front Choices & Scope Assumptions

I built `context-switcher` in Python 3.15 using only the standard library (`tomllib`, `argparse`, `json`, `hashlib`, `difflib`, `tempfile`, `pathlib`, `os`) because it is what I write fastest and avoids runtime dependency drift.

The module map is small and each module has one job:

- `models.py` — exceptions, report dataclasses, safe-name validation.
- `profiles.py` — `profile.toml` loading, schema checks, `SKILL.md` frontmatter, `list_profiles`.
- `secrets.py` — `${SECRET:...}` scanning, env resolution, `mcp.json` rendering.
- `planner.py` — file staging, drift/collision detection, `--force` backups, removal helpers.
- `reconciler.py` — shared preflight `_prepare`, `apply_profile`, `diff_profile`.
- `state.py` — `.ccenv-state.json` schema, atomic writes, SHA-256, `status`, symlink checks.
- `templates.py` — `init` seeding of bundled `profiles/`.
- `cli.py` — argparse, output formatting, exit codes.
- `constants.py` — `STATE_FILENAME` (`.ccenv-state.json`), `BACKUP_DIRNAME` (`.ccenv-backup`).

Profiles live in `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/<name>/` (seeded by `context-switcher init`) so `context-switcher` works from any working directory. Each profile splits typed metadata (`profile.toml`) from plain Markdown (`CLAUDE.md` and `skills/<name>/SKILL.md`, where each skill requires `SKILL.md` with `name`/`description` YAML frontmatter so Claude Code can discover it). I chose file copies over symlinks because `mcp.json` needs resolved tokens that cannot sit in versioned profiles, and copying prevents edits inside `~/.claude/` from dirtying Git.

**Scope assumption:** Real Claude Code reads user MCP servers from `~/.claude.json` and project servers from `.mcp.json`, not `~/.claude/mcp.json`. This tool follows the exercise's simplified `~/.claude/mcp.json` path while rendering the real `{"mcpServers": ...}` schema.

## 1. State: What to Write, Remove, and Leave Alone

`context-switcher` tracks ownership in `<target_dir>/.ccenv-state.json` (mode `0600`), storing only relative paths, SHA-256 digests, and skill/MCP names — never secret values:

```json
{
  "schema_version": 1,
  "active_profile": "devops",
  "applied_at": "2026-11-30T17:00:00+00:00",
  "managed_files": {
    "CLAUDE.md": "<sha256>",
    "mcp.json": "<sha256>",
    "skills/jenkins-triage/SKILL.md": "<sha256>",
    "skills/terraform-plan/SKILL.md": "<sha256>"
  },
  "managed_skills": ["jenkins-triage", "terraform-plan"],
  "managed_mcps": ["jenkins"]
}
```

I manage `mcp.json` as a whole file rather than key-merging so switches never leave stale servers behind, while `skills/` is managed strictly per declared subfolder (`skills/<skill>/`).

**Concrete walkthrough (`devops` → `frontend`):** Suppose `~/.claude/` has `devops` active plus unmanaged `history.jsonl` and `skills/my-handwritten-skill/SKILL.md`. When `context-switcher apply frontend` (or `switch frontend`; `switch` calls the same `apply_profile` engine) runs:

1. **Preflight (zero disk writes):** Load `frontend/profile.toml`, validate its `SKILL.md` files, resolve `${SECRET:figma_access_token}`, render `mcp.json`, and read incoming files into memory. Verify every file in `old_state.managed_files` still matches its SHA-256 on disk, no untracked files sit inside outgoing skill folders, and no incoming path collides with an unmanaged file. (`context-switcher diff frontend` runs this same check read-only.)
2. **Remove (`old_managed - planned`):** Delete `skills/terraform-plan/SKILL.md` and `skills/jenkins-triage/SKILL.md`, then `rmdir` those empty subfolders. `skills/` is non-empty, so it stays.
3. **Write (`planned` + state):** Atomically replace `CLAUDE.md`, `mcp.json` (`0600`, now with `figma` and `web-docs`), `skills/react-component/SKILL.md`, `skills/a11y-audit/SKILL.md`, and finally `.ccenv-state.json` (`0600`).
4. **Leave alone:** Everything outside `old_managed ∪ planned` — `history.jsonl` and `skills/my-handwritten-skill/SKILL.md` — is untouched.

## 2. Switching Cleanly: Strategy and What Could Go Wrong

Wiping `~/.claude/` would destroy session history and custom skills; symlinking breaks on secret-rendered `mcp.json` and lets edits in `~/.claude/` dirty Git. Instead, I use manifest-driven reconciliation: delete the set difference against `.ccenv-state.json`, prune empty outgoing skill folders bottom-up, and reject symlinks inside profile directories so a profile cannot escape its tree.

What could go wrong:

- **Missing secret or invalid profile mid-switch:** Prevented by fail-closed preflight — validation, secret lookup, and file reads finish in memory before touching disk.
- **Local edits, unmanaged collisions, or extra files in a managed skill folder:** Caught by SHA-256 drift checks and directory scans; `apply` and `switch` abort unless `--force` is passed. Because a real `~/.claude/CLAUDE.md` usually pre-exists before first run, `--force` backs up conflicting or drifted files to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` before overwriting or deleting them.
- **Crash (`SIGKILL` / power loss) mid-switch:** Each file is written to a temp file in the same directory, `fsync`ed, `chmod`ed, and swapped via `os.replace`, preventing truncated files. Honestly, though, a multi-file switch is not a single filesystem transaction: a crash mid-switch leaves a mixed tree. Because `.ccenv-state.json` is written last, `context-switcher status` flags the mismatch and `context-switcher apply <profile> --force` recovers.
- **Corrupt or deleted `.ccenv-state.json`:** `context-switcher` fails closed rather than guessing ownership; `--force` re-establishes state after backing up collisions.

## 3. Secrets: Where They Live, Why It's Safer, and the Honest Boundary

Profiles store only `${SECRET:<key>}` placeholders (e.g., `${SECRET:jenkins_api_token}`), never live credentials. At apply/diff time, `context-switcher` resolves each key from `CCENV_SECRET_<UPPER_NAME>` and fails closed before touching disk if any are missing.

This is safer than putting tokens in profile files because profiles are checked into Git and shared across machines; keeping secrets out of them closes accidental commits and repo leaks. State files never store values, `context-switcher diff` omits `mcp.json` from unified diffs so tokens never hit stdout, and `mcp.json` is `chmod 0600` before `os.replace` so there is no world-readable race window. The resolver is deliberately a plain environment lookup: no keyring daemon, no subprocess, and the tool keeps its zero-runtime-dependency property.

**Honest boundary:** Because Claude Code reads `mcp.json` directly, plaintext tokens still sit in `~/.claude/mcp.json` (`0600`) while that profile is active. Any process running as the same user — or an unencrypted backup of `$HOME` — can read them. Environment variables protect version control and cross-user permissions, not same-UID compromise, and exported tokens are inherited by every process started from that shell. A desktop keyring would keep the canonical copy out of shell config, but it would not protect the rendered file; I removed it because the daemon/subprocess dependency and test surface outweighed that narrow benefit. The `mcp-exec` idea in section 4 is the real fix for keeping plaintext off disk.

## 4. One Thing I'd Do Differently With More Time

In hindsight, I would replace direct token substitution in `mcp.json` with a thin launcher subcommand (`context-switcher mcp-exec`) paired with staged generation directories. Each secret-bearing MCP entry would invoke `context-switcher mcp-exec` to fetch its token from the environment, inject the env var into memory, and `os.execvpe` the real server — keeping plaintext tokens off disk and making rotations take effect without re-running `apply`. Staging each complete profile snapshot under `.ccenv-generations/<hash>/` before switching would also shrink the mid-switch crash window and make rollback immediate. I skipped both in v1 to avoid stdio wrapper debugging and keep on-disk files easy to inspect directly.


**What was deliberately cut.** `deactivate` was removed: the assignment only requires `init`, `apply`, `switch`, and `status`, and a correct switch already removes everything the old profile managed, so a separate teardown command was extra surface without extra safety. `diff` and `secret check` remain because they are explicit stretch goals and make the recorded demo and secrets story clearer. No templating engine, plugin system, runtime dependency, keyring, or daemon was added; the win is smaller code, not more features.

**Testing strategy.** Fail-closed preflight is tested by asserting the target tree is byte-identical before and after a refused operation; drift and backup behavior by planting local edits, extra files, and symlink escapes; recovery by corrupting state; and the mission session by `test_mission_acceptance.py`. See the guarantee -> test table in `README.md`. `demo/demo.sh` runs in CI, and `DEMO.md` holds the 5-minute recording storyboard.

**Recorded demo.** `DEMO.md` documents the exact sandboxed commands, expected output, talking points, fake-token safety, and recording checklist.