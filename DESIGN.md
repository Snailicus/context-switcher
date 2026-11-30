# Design Writeup — `context_switcher` (`ccenv`)

## Structural Choices Up Front

Before walking through the four core questions, three deliberate choices shape the rest of the tool:

- **Python 3.12+ stdlib only (`uv`, zero runtime dependencies):** `tomllib`, `argparse`, `json`, `hashlib`, `difflib`, `pathlib`, `shutil`, `subprocess`, `os`, and `tempfile` cover everything needed. Keeping runtime dependencies at zero makes startup fast, auditing trivial, and installs immune to dependency drift (`pytest` and `ruff` are dev-only).
- **XDG profile home (`${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/<name>/`) separating `profile.toml` from native Markdown:** Profiles default to `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles` (seeded by `ccenv init`, overridable via `--profiles-dir` or `CCENV_PROFILES_DIR`, with reference examples also browsable in `./profiles/` in Git) so `ccenv` works identically from any project directory. Keeping `CLAUDE.md` and `skills/<skill>/SKILL.md` as plain Markdown files and using `profile.toml` strictly for typed metadata (`[skills].enabled` and `[mcp_servers.*]`) preserves editor highlighting, linting, and clean diffs without a third-party YAML parser.
- **Atomic file copies + rendered `0600` `mcp.json` instead of symlinks:** Copying was chosen over symlinking because `mcp.json` requires secret substitution (symlinking into a versioned profiles directory would either leak live tokens into Git or force a mixed symlink/copy model), and because copying isolates `~/.claude/` so accidental live edits do not dirty the profiles directory. The cost of copying is explicit manifest tracking and drift detection, detailed below.

---

## 1. State: What to Write, What to Remove, and What to Leave Alone

`ccenv` stores an ownership manifest at `<target_dir>/.ccenv-state.json` (mode `0600`):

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

It records only relative POSIX paths, SHA-256 digests, and MCP server names — never secret values.

**Whole-file `mcp.json` vs. per-directory `skills/`:** `mcp.json` is managed as a single rendered file rather than key-merged because whole-file ownership guarantees a deterministic active MCP server set (no stale servers lingering across switches) and allows uniform SHA-256 drift verification. By contrast, `skills/` is managed strictly at the declared-subdirectory level (`skills/<profile-skill>/`), so unmanaged sibling folders (`skills/my-handwritten-skill/`) are never touched.

### Concrete Example: Switching `~/.claude/` from `devops` to `frontend`

Suppose `~/.claude/` currently has `devops` active alongside two unmanaged user items:
- `~/.claude/history.jsonl` (Claude Code session history)
- `~/.claude/skills/my-handwritten-skill/SKILL.md` (a personal skill not in any profile)

Before mutating disk, the user can run `ccenv diff frontend` to run the same preflight read-only: it reports planned file additions/modifications/removals, skill/MCP changes, any drift/collision conflicts, and unified text diffs for `CLAUDE.md` and `skills/**` while **redacting `mcp.json` from unified diffs** so resolved tokens never appear on stdout.

When the user runs `ccenv apply frontend` (or `ccenv switch frontend`), `ccenv` computes `planned_files` for `frontend` (`CLAUDE.md`, `mcp.json`, `skills/react-component/SKILL.md`, `skills/a11y-audit/SKILL.md`) and compares it against `old_state.managed_files`:

1. **Preflight & Safety Gate (0 disk writes):**
   - Loads `<profiles_dir>/frontend/profile.toml`, resolves `${SECRET:figma_access_token}`, renders `mcp.json`, and reads all incoming files into memory.
   - Verifies every path in `old_state.managed_files` still matches its recorded SHA-256 on disk, checks that no untracked files were dropped inside `skills/terraform-plan/` or `skills/jenkins-triage/`, and checks that none of `frontend`'s incoming paths collide with pre-existing unmanaged files. Any mismatch aborts with `DriftConflictError` unless `--force` is passed.
2. **What to Remove (`old_state.managed_files - planned_files`):**
   - Deletes `skills/terraform-plan/SKILL.md` and `skills/jenkins-triage/SKILL.md`.
   - Prunes the now-empty outgoing directories `skills/terraform-plan/` and `skills/jenkins-triage/` bottom-up.
   - Checks `skills/` itself — it is **not** empty (it still holds `my-handwritten-skill/` and will hold `frontend`'s skills), so `skills/` stays intact.
3. **What to Write (`planned_files` + manifest):**
   - Atomically writes `CLAUDE.md` (overwriting `devops`'s instructions), `skills/react-component/SKILL.md`, `skills/a11y-audit/SKILL.md`, and the newly rendered `mcp.json` (`0600`, containing `figma` and `web-docs`, with `jenkins` gone).
   - Atomically writes the new `.ccenv-state.json` (`0600`) recording `active_profile = "frontend"` and the SHA-256 hashes of the four newly written files.
4. **What to Leave Alone (everything outside `old_state.managed_files ∪ planned_files`):**
   - `history.jsonl` and `skills/my-handwritten-skill/SKILL.md` are never read, moved, or deleted.

**Clean teardown (`ccenv deactivate [--force]`):** Running `ccenv deactivate` applies the same manifest boundary with an empty desired set — it verifies there is no local drift (unless `--force`), deletes all `managed_files`, prunes empty `managed_skills` directories (and `skills/` only if completely empty), and unlinks `.ccenv-state.json`, leaving `history.jsonl` and `skills/my-handwritten-skill/` untouched.

---

## 2. Switching Cleanly: Strategy and What Could Go Wrong

### Strategy

There are two tempting shortcuts for switching, and both are bad:
- **`rm -rf ~/.claude/` then copy:** Destroys Claude Code's own auth, history, settings, and handwritten skills.
- **Symlinking `<profiles_dir>/<name>/...` into `~/.claude/`:** Breaks down on `mcp.json` (which must contain resolved tokens that cannot live in versioned profile files), breaks if the profiles directory moves, and lets edits inside `~/.claude/` silently dirty Git.

Instead, `ccenv` uses **manifest-driven reconciliation**: every file `ccenv` writes is recorded in `.ccenv-state.json` with its SHA-256 hash. On switch, `ccenv` removes the exact difference between the old manifest and the new plan, prunes empty outgoing skill directories bottom-up, and rejects symlinks inside profile source directories so a profile cannot trick the reconciler into escaping its tree.

### What Could Go Wrong (and How Each Case Is Handled)

- **Missing secret or broken profile mid-switch:** If `ccenv` deleted `devops` before resolving `frontend`'s `figma_access_token`, `~/.claude/` would end up half-wiped.
  - *Handling:* Fail-closed preflight. Profile validation, secret resolution, JSON rendering, and reading all source files into memory finish completely before a single file in `~/.claude/` is created or removed.
- **Manual edits in `~/.claude/`, unmanaged collisions, or untracked files inside a managed skill directory:** Overwriting a hand-edited `CLAUDE.md` silently loses work; leaving an untracked `skills/terraform-plan/scratch.md` behind blocks `rmdir` and leaves a half-deleted skill directory for Claude Code to load.
  - *Handling:* SHA-256 drift checks on outgoing files, collision checks on incoming paths/skills, and scanning outgoing managed skill folders for untracked files. `ccenv diff` surfaces these conflicts as warnings without touching disk; `apply`, `switch`, and `deactivate` refuse without touching disk unless `--force` is passed (which explicitly overwrites conflicts and clears leftovers inside removed outgoing skill dirs).
- **`SIGKILL`, power loss, or disk full mid-switch:** Writing directly to `mcp.json` or `CLAUDE.md` risks half-written truncated files.
  - *Handling:* Each file is written to a `NamedTemporaryFile` in `path.parent` (same filesystem as the target, avoiding cross-device `EXDEV` errors between `/tmp` tmpfs and `$HOME`), flushed + `os.fsync`ed, `chmod`ed before rename, and moved into place with `os.replace`.
  - *Honest gap:* Individual file writes are atomic, **but a multi-file switch is not a single filesystem transaction**. If the process receives `SIGKILL` after removing `devops` skills and writing `CLAUDE.md` but before writing `mcp.json` and `.ccenv-state.json`, `~/.claude/` will be in a mixed state. Because `.ccenv-state.json` is written last, the old manifest still reflects `devops`, so the next `ccenv status` flags the mismatch and `ccenv apply <profile> --force` recovers cleanly — workable, but not crash-atomic across the whole tree.
- **Corrupt or deleted `.ccenv-state.json`:** Without a trustworthy manifest, `ccenv` cannot distinguish its own files from user-created ones. It fails closed (`StateError` or collision refusal) and requires `--force` to re-establish ownership (or clear the corrupt state file) rather than guessing.

---

## 3. Secrets: Where They Live, Why It's Safer, and the Honest Threat Boundary

### Where Tokens Live and How They Resolve

Versioned profile files never contain real credentials — only `${SECRET:<key_name>}` placeholders (e.g., `${SECRET:jenkins_api_token}` in `devops/profile.toml`). At `diff` / `apply` / `switch` / `secret check` time, `ccenv` resolves each key in order:

1. **Primary (Linux desktop keyring):** `secret-tool lookup service context_switcher key <name>` backed by Freedesktop Secret Service (`gnome-keyring` on Arch Linux). Users store tokens via `ccenv secret set <name>`, which reads from a hidden TTY prompt (`getpass`), piped `stdin`, or `--value` without echoing the secret.
2. **Portable / CI fallback:** Environment variable `CCENV_SECRET_<UPPER_NAME>` (e.g., `CCENV_SECRET_JENKINS_API_TOKEN`) when `secret-tool` is unavailable or has no entry.

### Why This Is Safer Than Putting Tokens in Profile Files

Profiles are meant to be checked into Git, shared with teammates, and copied across machines. Keeping only `${SECRET:...}` placeholders in profile files closes the highest-probability leak path: committing credentials to version control or zipping up a repo containing live tokens. Meanwhile, `.ccenv-state.json` stores only MCP server names and file hashes (never secret values), `secret check` prints only the source (`keyring`, `env`, or `missing`), `ccenv diff` omits `mcp.json` from unified diffs so resolved values never hit terminal output or logs, and rendered `mcp.json` has `chmod 0600` applied to its temp file *before* `os.replace` so there is no world-readable race window on multi-user systems.

### Honest Threat-Model Boundary

This design does **not** eliminate plaintext secrets at rest on the local machine. Because Claude Code reads `mcp.json` directly, the rendered `~/.claude/mcp.json` still contains plaintext API tokens on disk (with mode `0600`) for as long as that profile is active. Any process running under the same user UID — or an unencrypted backup tool that archives `~/.claude/` — can read those tokens. The keyring protects version control, sharing, and cross-user permissions; it does not defend against same-UID compromise.

---

## 4. One Thing I'd Do Differently With More Time

If I had another day, I would build **an MCP process-launcher wrapper (`ccenv mcp-exec`) combined with generation-directory staging** — solving the two honest gaps above (plaintext tokens sitting in `mcp.json` and the non-atomic multi-file switch window).

How it would work:

1. **Zero plaintext tokens in `mcp.json` via `ccenv mcp-exec`:** Instead of substituting `${SECRET:jenkins_api_token}` into `~/.claude/mcp.json`, `ccenv` would render each secret-bearing MCP entry to launch through a thin wrapper subcommand:
   ```json
   {
     "command": "ccenv",
     "args": [
       "mcp-exec",
       "--secret", "JENKINS_API_TOKEN=jenkins_api_token",
       "--",
       "npx", "-y", "@example/jenkins-mcp-server"
     ]
   }
   ```
   When Claude Code starts the MCP server, `ccenv mcp-exec` fetches `jenkins_api_token` from `secret-tool`, injects `JENKINS_API_TOKEN` directly into the child environment, and replaces itself via `os.execvpe`. No secret is ever written to `~/.claude/mcp.json`, and rotating a token in the keyring takes effect immediately without re-running `ccenv apply` or causing file drift.
2. **Generation-directory staging (`.ccenv-generations/<hash>/`):** Before touching active paths, `ccenv` would stage the entire immutable snapshot (`CLAUDE.md`, `skills/`, and wrapper-based `mcp.json`) under `<target_dir>/.ccenv-generations/<hash>/`. Switching then reduces to pointing managed links (or replaying a small journal) from a complete, pre-verified generation directory, narrowing the crash window dramatically and making `ccenv rollback` near-instant.

I skipped this in v1 because wrapping MCP server execution adds debugging indirection for stdio servers and depends on how a given Claude Code build resolves symlinks inside `~/.claude/`. For a 12-hour scope, explicit manifest-tracked files and `0600` `mcp.json` are simpler, easier to inspect directly on disk, and straightforward to verify.
