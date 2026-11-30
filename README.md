# `context_switcher` (`ccenv`)

A minimal, zero-runtime-dependency CLI for managing versioned, switchable Claude Code environments inside `~/.claude/`.

`ccenv` applies declarative profiles from `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/<name>/` into `~/.claude/` while keeping a SHA-256 manifest (`.ccenv-state.json`) so switching or deactivating profiles removes every file and skill from the old profile **without touching** your unmanaged files (`history.jsonl`, `.credentials.json`, custom handwritten skills, etc.).

`ccenv init` seeds `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/` with starter `devops` and `frontend` profiles so `ccenv` works from **any** project directory. The repository also includes `./profiles/` as browsable, secret-free reference examples that you can inspect or point at directly with `--profiles-dir ./profiles`.

## What It Manages (and What It Leaves Alone)

| Path inside `<target_dir>` (`~/.claude/`) | Managed by `ccenv`? | Notes |
| --- | --- | --- |
| `CLAUDE.md` | Yes | Copied from `<profiles_dir>/<name>/CLAUDE.md` |
| `skills/<profile-skill>/` | Yes | Only skill directories declared in the active profile (each must include `SKILL.md` with `name`/`description` YAML frontmatter) |
| `mcp.json` | Yes | Rendered from `profile.toml` with `${SECRET:...}` resolved; written with mode `0600` |
| `.ccenv-state.json` | Yes | Ownership manifest (active profile, SHA-256 hashes, managed skills/MCP names — **zero secrets**) |
| `history.jsonl`, `.credentials.json`, `.ccenv-backup/`, `skills/<your-own>/`, etc. | **No** | Untouched across `apply`, `switch`, `diff`, and `deactivate` |

## Prerequisites

- **Target OS:** Linux (built and tested on Arch Linux)
- **Python 3.12+**
- **[`uv`](https://docs.astral.sh/uv/)** (manages the virtualenv and CLI scripts; `ccenv` itself uses **Python stdlib only** — zero third-party runtime dependencies; `pytest` and `ruff` are dev-only)
- **Optional (Linux Keyring):** `libsecret` (`secret-tool`) with an active Freedesktop Secret Service daemon (e.g., `gnome-keyring` on Arch Linux). If `secret-tool` is unavailable or you are in CI/headless mode, `ccenv` automatically falls back to `CCENV_SECRET_<UPPER_NAME>` environment variables.

## 5-Minute Quickstart

### 1. Sync the project

```bash
uv sync
```

This exposes two equivalent entrypoints: `ccenv` and `context-switcher`.

### 2. Try it in Safe Sandbox Mode first

Isolate both the XDG profile directory and the target Claude directory so you can test freely without touching your real `~/.config/ccenv/` or `~/.claude/`:

```bash
export XDG_CONFIG_HOME=./.sandbox_config
export CCENV_CLAUDE_DIR=./.sandbox_claude
uv run ccenv init
```

Alternatively, point directly at the repo's browsable reference profiles with explicit flags (accepted before or after any subcommand):

```bash
uv run ccenv --profiles-dir ./profiles --target-dir ./.sandbox_claude status
```

### 3. Provide secrets (pick either method)

The bundled `devops` profile requires `${SECRET:jenkins_api_token}` and `frontend` requires `${SECRET:figma_access_token}`. Never put real tokens in profile files.

**Option A — Portable environment variables (fastest for sandbox, CI, or headless shells):**

```bash
export CCENV_SECRET_JENKINS_API_TOKEN="demo-jenkins-token"
export CCENV_SECRET_FIGMA_ACCESS_TOKEN="demo-figma-token"
```

**Option B — Linux Keyring via `secret-tool` (recommended for daily local use):**

```bash
uv run ccenv secret set jenkins_api_token
uv run ccenv secret set figma_access_token
```

`secret set` prompts securely via hidden input (`getpass`) on a TTY, reads from piped `stdin`, or accepts `--value <secret>`, storing entries via `secret-tool store --label context_switcher:<name> service context_switcher key <name>`.

Verify secret resolution (prints only the source — `keyring`, `env`, or `missing` — never the secret value):

```bash
uv run ccenv secret check devops
uv run ccenv secret check frontend
```

### 4. Preview, apply, inspect, switch, and deactivate

```bash
uv run ccenv diff devops
uv run ccenv apply devops
uv run ccenv status
uv run ccenv diff frontend
uv run ccenv switch frontend
uv run ccenv status
uv run ccenv deactivate
```

### 5. Use with your real `~/.config/ccenv/` and `~/.claude/`

Once you're happy with the sandbox run, unset the sandbox variables (and remove `./.sandbox_config` and `./.sandbox_claude`), seed `~/.config/ccenv/profiles`, and apply:

```bash
unset XDG_CONFIG_HOME CCENV_CLAUDE_DIR
rm -rf ./.sandbox_config ./.sandbox_claude
uv run ccenv init
uv run ccenv diff devops
uv run ccenv apply devops
```

> **First time on a real machine:** If you already have an unmanaged `~/.claude/CLAUDE.md` (or `mcp.json`), the first `ccenv apply devops` will refuse so nothing is overwritten silently. Run `ccenv diff devops` to inspect the conflict, then run `ccenv apply devops --force` — originals are automatically copied to `~/.claude/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` (and printed via `Backed up <N> overwritten file(s) to <path>`) before anything is modified. `.ccenv-backup/` is never tracked or deleted by `ccenv`.

To invoke `ccenv` (or `context-switcher`) from **any** project directory without prefixing `uv run`:

```bash
uv tool install -e .
ccenv status
ccenv diff frontend
context-switcher --help
```

## CLI Reference

Global options work **before or after** any subcommand:

| Option | Env Fallback | Default | Description |
| --- | --- | --- | --- |
| `--target-dir <path>` | `CCENV_CLAUDE_DIR` | `~/.claude` | Target Claude Code directory |
| `--profiles-dir <path>` | `CCENV_PROFILES_DIR` | `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles` | Directory containing versioned profiles (seeded by `ccenv init`) |

Commands:

| Command | Description |
| --- | --- |
| `ccenv init [--force]` | Create `--profiles-dir` (default `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles`) and seed bundled `devops` and `frontend` profiles without overwriting existing profiles unless `--force` is passed |
| `ccenv diff <profile>` | Read-only dry-run preview of applying `<profile>`: shows file add/modify/remove/unchanged counts, skill/MCP changes, unified diffs for `CLAUDE.md` and `skills/**` (redacting `mcp.json` secrets), and any drift/collision warnings without modifying disk |
| `ccenv apply <profile> [--force]` | Validate profile, resolve secrets, check drift/collisions, and reconcile `<target_dir>` to `<profile>` (`--force` backs up conflicting/drifted originals to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` first) |
| `ccenv switch <profile> [--force]` | Switch active profile to `<profile>`, explicitly reporting outgoing files/skills removed and incoming items installed (`--force` backs up conflicting/drifted originals to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` first) |
| `ccenv deactivate [--force]` | Cleanly remove all managed files, empty managed skill directories, and `.ccenv-state.json` from `<target_dir>` while preserving unmanaged files (blocks on drift unless `--force`, which backs up drifted/untracked files to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/`; no-op if unmanaged) |
| `ccenv status` | Show active profile, applied timestamp, managed skills/MCPs, and per-file SHA-256 drift status (`clean` / `modified` / `missing`) |
| `ccenv secret set <name> [--value <secret>]` | Store a secret in the Linux keyring (`secret-tool`) from `--value`, piped `stdin`, or hidden TTY prompt |
| `ccenv secret check <profile>` | Verify every `${SECRET:...}` key required by `<profile>` is resolvable via keyring or `CCENV_SECRET_<UPPER_NAME>` (exits `0` if all resolve, `1` if any are missing) |

## Repository Layout & Profile Anatomy

```text
context_switcher/
├── pyproject.toml                  # Python >=3.12, zero runtime deps, ccenv + context-switcher scripts
├── profiles/                       # Browsable reference profiles (mirrored by `ccenv init` into ~/.config/ccenv/profiles)
│   ├── devops/
│   │   ├── profile.toml            # Skills + jenkins MCP (${SECRET:jenkins_api_token})
│   │   ├── CLAUDE.md
│   │   └── skills/
│   │       ├── terraform-plan/SKILL.md
│   │       └── jenkins-triage/SKILL.md
│   └── frontend/
│       ├── profile.toml            # Skills + figma MCP (${SECRET:figma_access_token}) + web-docs MCP
│       ├── CLAUDE.md
│       └── skills/
│           ├── react-component/SKILL.md
│           └── a11y-audit/SKILL.md
├── src/context_switcher/           # Core engine, secret resolver, state manifest, reconciler, CLI
├── tests/                          # Automated pytest suite (isolated tmp_path fixtures)
├── .github/workflows/ci.yml        # GitHub Actions CI (ruff + pytest on push / PR)
├── README.md
└── DESIGN.md                       # Architecture & trade-off writeup
```

### Creating a New Profile

Each profile is a directory under `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/<name>/` (or any custom `--profiles-dir`) containing `profile.toml`, `CLAUDE.md`, and one subfolder per declared skill under `skills/`:

```toml
# ~/.config/ccenv/profiles/backend/profile.toml
name = "backend"
description = "Backend API development with Postgres and observability"

[skills]
enabled = ["sql-review"]

[mcp_servers.postgres]
command = "npx"
args = ["-y", "@example/postgres-mcp-server"]

[mcp_servers.postgres.env]
DATABASE_URL = "${SECRET:backend_database_url}"
```

Add `CLAUDE.md` and `skills/sql-review/SKILL.md` in that profile directory. Every declared skill must provide a regular `SKILL.md` starting with YAML frontmatter containing non-empty `name` and `description` fields (which Claude Code reads to discover and trigger the skill):

```markdown
---
name: sql-review
description: Review SQL migrations and queries for index usage, lock risk, and rollback safety. Use when the user asks to review SQL or database migrations.
---

# Skill: SQL Review

Check query plans, missing indexes, and lock duration before approving schema changes.
```

Then verify, preview, and switch:

```bash
export CCENV_SECRET_BACKEND_DATABASE_URL="postgres://readonly@localhost:5432/app"
uv run ccenv secret check backend
uv run ccenv diff backend --target-dir ./.sandbox_claude
uv run ccenv switch backend --target-dir ./.sandbox_claude
```

## 5-Minute Live Demo / Walkthrough Script

Run these steps sequentially to verify every core behavior on disk inside isolated `./.sandbox_config` and `./.sandbox_claude` directories (leaving your real `~/.config/ccenv/` and `~/.claude/` completely untouched):

```bash
# 1. Start clean in a sandbox and seed unmanaged user files
rm -rf ./.sandbox_config ./.sandbox_claude
export XDG_CONFIG_HOME=./.sandbox_config
export CCENV_CLAUDE_DIR=./.sandbox_claude
mkdir -p ./.sandbox_claude/skills/my-handwritten-skill
printf '{"session": 1}\n' > ./.sandbox_claude/history.jsonl
printf '# My Local Skill\nAlways keep this file.\n' > ./.sandbox_claude/skills/my-handwritten-skill/SKILL.md

# 2. Seed XDG profiles (and verify init is idempotent on a second run)
uv run ccenv init
uv run ccenv init

# 3. Check missing secret detection (exits 1 when neither keyring nor env provides the key)
unset CCENV_SECRET_JENKINS_API_TOKEN CCENV_SECRET_FIGMA_ACCESS_TOKEN
uv run ccenv secret check devops || echo "Expected exit 1: jenkins_api_token missing"

# 4. Provide devops secret, preview with diff (zero disk mutations, secrets redacted), then apply
export CCENV_SECRET_JENKINS_API_TOKEN="demo-jenkins-token-123"
uv run ccenv secret check devops
uv run ccenv diff devops
uv run ccenv apply devops

# 5. Inspect disk state: files, 0600 permissions on mcp.json, and secret-free manifest
ls -la ./.sandbox_claude
ls -la ./.sandbox_claude/skills
stat -c '%a %n' ./.sandbox_claude/mcp.json ./.sandbox_claude/.ccenv-state.json
cat ./.sandbox_claude/.ccenv-state.json
uv run ccenv status

# 6. Fail-closed switch: frontend secret is missing -> devops stays 100% intact
uv run ccenv switch frontend || echo "Expected fail-closed refusal"
uv run ccenv status
ls -la ./.sandbox_claude/skills

# 7. Provide frontend secret, preview the transition with diff, and switch cleanly
export CCENV_SECRET_FIGMA_ACCESS_TOKEN="demo-figma-token-456"
uv run ccenv diff frontend
uv run ccenv switch frontend

# 8. Prove devops artifacts are completely gone while unmanaged files survived untouched
ls -la ./.sandbox_claude/skills
cat ./.sandbox_claude/mcp.json
cat ./.sandbox_claude/history.jsonl
cat ./.sandbox_claude/skills/my-handwritten-skill/SKILL.md

# 9. Drift protection: manual edit flags diff/status and blocks overwrite until --force
printf '\n<!-- local manual tweak -->\n' >> ./.sandbox_claude/CLAUDE.md
uv run ccenv status
uv run ccenv diff devops
uv run ccenv switch devops || echo "Expected drift conflict refusal"
uv run ccenv switch devops --force
uv run ccenv status

# 10. Clean teardown with deactivate: removes managed files, preserves unmanaged files
uv run ccenv deactivate
ls -la ./.sandbox_claude
ls -la ./.sandbox_claude/skills
cat ./.sandbox_claude/history.jsonl
cat ./.sandbox_claude/skills/my-handwritten-skill/SKILL.md

# 11. Clean up the sandbox and temporary env vars
rm -rf ./.sandbox_config ./.sandbox_claude
unset XDG_CONFIG_HOME CCENV_CLAUDE_DIR CCENV_SECRET_JENKINS_API_TOKEN CCENV_SECRET_FIGMA_ACCESS_TOKEN
```

What you should observe on disk:
- **Step 4:** `ccenv diff devops` shows planned additions and a unified diff for `CLAUDE.md` while keeping `mcp.json` secrets redacted and making zero disk writes.
- **Step 5:** `mcp.json` and `.ccenv-state.json` have permissions `600`; `.ccenv-state.json` lists SHA-256 hashes and `"managed_mcps": ["jenkins"]` with zero token strings.
- **Step 6:** Missing `figma_access_token` aborts during preflight; `devops` skills and `CLAUDE.md` remain untouched and `clean`.
- **Step 7–8:** `diff frontend` previews `CLAUDE.md` changes without leaking tokens; after `switch frontend`, `skills/terraform-plan/` and `skills/jenkins-triage/` are completely gone, `mcp.json` contains only `figma` and `web-docs` (no `jenkins`), and `history.jsonl` + `skills/my-handwritten-skill/SKILL.md` are untouched.
- **Step 9:** `status` flags `CLAUDE.md` as `modified`, `diff devops` surfaces the drift conflict warning without modifying disk, `switch devops` refuses without `--force` (hinting that `--force` backs up originals to `.ccenv-backup/`), and `switch devops --force` backs up the drifted `CLAUDE.md` under `./.sandbox_claude/.ccenv-backup/<YYYYmmddTHHMMSSZ>/CLAUDE.md` (`Backed up 1 overwritten file(s) to ...`) before switching cleanly.
- **Step 10:** `deactivate` deletes `CLAUDE.md`, `mcp.json`, managed skill directories, and `.ccenv-state.json` while leaving `history.jsonl`, `skills/my-handwritten-skill/SKILL.md`, and `.ccenv-backup/` intact.

## Development, Tests & CI

Run the full test suite and linter locally:

```bash
uv run pytest -v
uv run ruff check .
```

The test suite is organized into five focused modules targeting the tool's highest-risk guarantees (safety, isolation, and fail-closed switching) rather than trivial getters:

- `tests/test_lifecycle.py` — End-to-end `init`, `apply`, `switch`, `status`, idempotency, global flag/env precedence, and shipped `./profiles/` validation.
- `tests/test_models_and_state.py` — Profile schema validation, `SKILL.md` frontmatter and template parity checks, path-traversal and symlink rejection, corrupt state handling, and SHA-256 digest helpers.
- `tests/test_preservation_and_drift.py` — Unmanaged file and handwritten skill preservation, collision/drift refusal vs. `--force` (including `.ccenv-backup/` snapshots and no-backup clean switches), parent-symlink escape prevention, broken-symlink target handling, and zero-skill/empty-MCP directory pruning.
- `tests/test_secrets_and_security.py` — Fail-closed missing-secret abort (zero disk mutations), `0600` file permissions, zero secret leakage to state/profiles/stdout, and `secret-tool` keyring + env fallback resolution.
- `tests/test_xdg_diff_deactivate.py` — XDG default profile discovery and CWD independence, read-only `ccenv diff` with `mcp.json` secret redaction, and `ccenv deactivate` teardown and drift safety.

All tests run strictly against isolated `pytest` `tmp_path` directories (`HOME`, `XDG_CONFIG_HOME`, env vars, and `secret-tool` are mocked per test) — they never touch `~/.claude/`, `~/.config/ccenv/`, or your real system keyring. GitHub Actions runs `uv sync`, `uv run ruff check .`, and `uv run pytest -v` on every push and pull request (see `.github/workflows/ci.yml`).

For the architecture, state model, failure modes, and trade-offs behind `ccenv`, see [DESIGN.md](DESIGN.md).
