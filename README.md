# context-switcher

A minimal, zero-runtime-dependency CLI for managing versioned, switchable Claude Code environments inside `~/.claude/`.

`context-switcher` applies declarative profiles from `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/<name>/` into `~/.claude/` while keeping a SHA-256 manifest (`.ccenv-state.json`) so switching profiles removes every file and skill from the old profile **without touching** your unmanaged files (`history.jsonl`, `.credentials.json`, custom handwritten skills, etc.).

`context-switcher init` seeds `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles/` with starter `devops` and `frontend` profiles so `context-switcher` works from **any** project directory. The repository also includes `./profiles/` as browsable, secret-free reference examples that you can inspect or point at directly with `--profiles-dir ./profiles`.

## What It Manages (and What It Leaves Alone)

| Path inside `<target_dir>` (`~/.claude/`) | Managed by `context-switcher`? | Notes |
| --- | --- | --- |
| `CLAUDE.md` | Yes | Copied from `<profiles_dir>/<name>/CLAUDE.md` |
| `skills/<profile-skill>/` | Yes | Only skill directories declared in the active profile (each must include `SKILL.md` with `name`/`description` YAML frontmatter) |
| `mcp.json` | Yes | Rendered from `profile.toml` with `${SECRET:...}` resolved; written with mode `0600` |
| `.ccenv-state.json` | Yes | Ownership manifest (active profile, SHA-256 hashes, managed skills/MCP names — **zero secrets**) |
| `history.jsonl`, `.credentials.json`, `.ccenv-backup/`, `skills/<your-own>/`, etc. | **No** | Untouched across `apply`, `switch`, and `diff` |

## Prerequisites

- **Target OS:** Linux (built and tested on Arch Linux)
- **Python 3.15+**
- **[`uv`](https://docs.astral.sh/uv/)** (manages the virtualenv and CLI scripts; `context-switcher` itself uses **Python stdlib only** — zero third-party runtime dependencies; `pytest` and `ruff` are dev-only)
- **Secrets:** supplied through `CCENV_SECRET_<UPPER_NAME>` environment variables. No keyring, daemon, or extra package is required.

## 5-Minute Quickstart

### 1. Sync the project

```bash
uv sync
```

This installs the `context-switcher` command.

### 2. Try it in Safe Sandbox Mode first

Isolate both the XDG profile directory and the target Claude directory so you can test freely without touching your real `~/.config/ccenv/` or `~/.claude/`:

```bash
export XDG_CONFIG_HOME=./.sandbox_config
export CCENV_CLAUDE_DIR=./.sandbox_claude
uv run context-switcher init
```

Alternatively, point directly at the repo's browsable reference profiles with explicit flags (accepted before or after any subcommand):

```bash
uv run context-switcher --profiles-dir ./profiles --target-dir ./.sandbox_claude status
```

### 3. Provide secrets

The bundled `devops` profile requires `${SECRET:jenkins_api_token}` and `frontend` requires `${SECRET:figma_access_token}`. Never put real tokens in profile files. Export the matching environment variables in the shell that runs `context-switcher`:

```bash
export CCENV_SECRET_JENKINS_API_TOKEN="demo-jenkins-token"
export CCENV_SECRET_FIGMA_ACCESS_TOKEN="demo-figma-token"
```

For daily use, persist them in your shell startup file, `environment.d`, or a tool such as `direnv`. Avoid putting tokens directly on a command line, where they can end up in shell history.

Verify resolution (prints only whether each key is present, never the secret value):

```bash
uv run context-switcher secret check devops
uv run context-switcher secret check frontend
```

### 4. Preview, apply, inspect, and switch

```bash
uv run context-switcher diff devops
uv run context-switcher apply devops
uv run context-switcher status
uv run context-switcher diff frontend
uv run context-switcher switch frontend
uv run context-switcher status
```

### 5. Use with your real `~/.config/ccenv/` and `~/.claude/`

Once you're happy with the sandbox run, unset the sandbox variables (and remove `./.sandbox_config` and `./.sandbox_claude`), seed `~/.config/ccenv/profiles`, and apply:

```bash
unset XDG_CONFIG_HOME CCENV_CLAUDE_DIR
rm -rf ./.sandbox_config ./.sandbox_claude
uv run context-switcher init
uv run context-switcher diff devops
uv run context-switcher apply devops
```

> **First time on a real machine:** If you already have an unmanaged `~/.claude/CLAUDE.md` (or `mcp.json`), the first `context-switcher apply devops` will refuse so nothing is overwritten silently. Run `context-switcher diff devops` to inspect the conflict, then run `context-switcher apply devops --force` — originals are automatically copied to `~/.claude/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` (and printed via `Backed up <N> overwritten file(s) to <path>`) before anything is modified. `.ccenv-backup/` is never tracked or deleted by `context-switcher`.

To invoke `context-switcher` from **any** project directory without prefixing `uv run`:

```bash
uv tool install -e .
context-switcher status
context-switcher diff frontend
context-switcher --help
```

## CLI Reference

Global options work **before or after** any subcommand:

| Option | Env Fallback | Default | Description |
| --- | --- | --- | --- |
| `--target-dir <path>` | `CCENV_CLAUDE_DIR` | `~/.claude` | Target Claude Code directory |
| `--profiles-dir <path>` | `CCENV_PROFILES_DIR` | `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles` | Directory containing versioned profiles (seeded by `context-switcher init`) |

Commands:

| Command | Description |
| --- | --- |
| `context-switcher init [--force]` | Create `--profiles-dir` (default `${XDG_CONFIG_HOME:-~/.config}/ccenv/profiles`) and seed bundled `devops` and `frontend` profiles without overwriting existing profiles unless `--force` is passed |
| `context-switcher diff <profile>` | Read-only dry-run preview of applying `<profile>`: shows file add/modify/remove/unchanged counts, skill/MCP changes, unified diffs for `CLAUDE.md` and `skills/**` (redacting `mcp.json` secrets), and any drift/collision warnings without modifying disk |
| `context-switcher apply <profile> [--force]` | Validate profile, resolve secrets, check drift/collisions, and reconcile `<target_dir>` to `<profile>` (`--force` backs up conflicting/drifted originals to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` first) |
| `context-switcher switch <profile> [--force]` | Switch active profile to `<profile>`, explicitly reporting outgoing files/skills removed and incoming items installed (`--force` backs up conflicting/drifted originals to `<target_dir>/.ccenv-backup/<YYYYmmddTHHMMSSZ>/` first) |
| `context-switcher status` | Show active profile, applied timestamp, managed skills/MCPs, and per-file SHA-256 drift status (`clean` / `modified` / `missing`) |
| `context-switcher secret check <profile>` | Verify every `${SECRET:...}` key required by `<profile>` is present as `CCENV_SECRET_<UPPER_NAME>` (exits `0` if all resolve, `1` if any are missing) |

## Repository Layout & Profile Anatomy

```text
context_switcher/
├── pyproject.toml                  # Python >=3.15, zero runtime deps, single context-switcher script
├── profiles/                       # Browsable reference profiles (mirrored by `context-switcher init` into ~/.config/ccenv/profiles)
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
├── demo/demo.sh                    # Deterministic sandbox walkthrough for the 5-minute recording
├── DEMO.md                         # Storyboard + recording checklist
├── .github/workflows/ci.yml        # GitHub Actions CI (ruff + pytest + demo on push / PR)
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
uv run context-switcher secret check backend
uv run context-switcher diff backend --target-dir ./.sandbox_claude
uv run context-switcher switch backend --target-dir ./.sandbox_claude
```

## 5-Minute Live Demo / Walkthrough

A recorded 5-minute walkthrough is part of the assignment. We ship a deterministic, fully
sandboxed rehearsal script plus a storyboard:

```bash
./demo/demo.sh                 # non-interactive, safe to run in CI
DEMO_PAUSE=1 ./demo/demo.sh    # pause between steps while recording
KEEP=1 ./demo/demo.sh          # leave the sandbox for inspection
```

The script isolates `XDG_CONFIG_HOME` and `CCENV_CLAUDE_DIR` under a `mktemp -d`, uses **fake
demo tokens**, seeds unmanaged `history.jsonl` and a handwritten skill, and then runs:
`init -> diff -> apply devops -> status -> diff frontend -> switch frontend -> prove devops is
gone -> drift refusal + --force backup -> status`. It never touches your real
`~/.config/ccenv/` or `~/.claude/`.

See [DEMO.md](DEMO.md) for the timed storyboard, expected output, talking points, and a
recording checklist.

## Development, Tests & CI

Run the full test suite and linter locally:

```bash
uv run pytest -v
uv run ruff check .
```

The test suite is organized into focused modules targeting the tool's highest-risk guarantees (safety, isolation, and fail-closed switching) rather than trivial getters. CI also runs `./demo/demo.sh`, so the recorded walkthrough cannot silently rot.

**Guarantee -> test map**

| Guarantee | Tests |
| --- | --- |
| Mission acceptance: `init -> apply -> switch -> status`, no-leftovers round trip, active-only `mcp.json`, unmanaged preservation | `tests/test_mission_acceptance.py` |
| CLI contract: every subcommand `--help`, unknown command/args, exit `0/1`, missing profile/secret, drift refusal, actionable stderr | `tests/test_cli_contract.py` |
| End-to-end lifecycle, idempotency, global flags, shipped profiles | `tests/test_lifecycle.py` |
| Profile schema + `SKILL.md` frontmatter + safe state, path-traversal/symlink rejection | `tests/test_models_and_state.py` |
| Unmanaged preservation, drift, `--force` backups, symlink hardening, zero-skill pruning | `tests/test_preservation_and_drift.py` |
| Recovery: corrupt state + `--force`, `0700` backups, mode preservation, tampered state | `tests/test_recovery.py` |
| Fail-closed secrets, `0600`, zero leakage, env resolution, placeholder validation | `tests/test_secrets_and_security.py` |
| XDG discovery, CWD independence, read-only secret-redacting `diff` | `tests/test_xdg_diff.py` |

All tests run strictly against isolated `pytest` `tmp_path` directories (`HOME`, `XDG_CONFIG_HOME`, and `CCENV_SECRET_*` variables are isolated per test) — they never touch `~/.claude/` or `~/.config/ccenv/`. GitHub Actions runs `uv sync --locked`, `uv run ruff check .`, `uv run pytest -v`, and `./demo/demo.sh` on every push and pull request (see `.github/workflows/ci.yml`).

For the architecture, state model, failure modes, and trade-offs behind `context-switcher`, see [DESIGN.md](DESIGN.md).
