# context-switcher

Switch your Claude Code setup (`~/.claude/`) between profiles, such as `devops` and `frontend`, with one command.

```bash
context-switcher init              # create example profiles
context-switcher apply devops      # ~/.claude/ now has the devops setup
context-switcher switch frontend   # frontend setup, devops removed
context-switcher status            # which profile is active
```

Switching removes only the files the tool wrote itself. Your other files in `~/.claude/` (history, your own skills) are never touched.

## Requirements

- Linux
- Python 3.15+ and [uv](https://docs.astral.sh/uv/)

## Quickstart (5 minutes, safe sandbox)

These steps use temporary folders, so your real `~/.claude/` is not touched.

```bash
git clone https://github.com/Snailicus/context-switcher
cd context-switcher
uv sync

# 1. Sandbox folders
export XDG_CONFIG_HOME=./.sandbox_config
export CCENV_CLAUDE_DIR=./.sandbox_claude

# 2. Fake tokens for the example profiles
export CCENV_SECRET_JENKINS_API_TOKEN="demo-jenkins-token"
export CCENV_SECRET_FIGMA_ACCESS_TOKEN="demo-figma-token"

# 3. Run it
uv run context-switcher init
uv run context-switcher apply devops
uv run context-switcher switch frontend
uv run context-switcher status
```

Look inside `./.sandbox_claude/`: the devops skills are gone and `mcp.json` lists only the frontend servers.

To use it for real, open a new shell (so the sandbox variables are gone), export your real tokens, and run the same commands. If you already have a `~/.claude/CLAUDE.md`, the first `apply` refuses to overwrite it. Add `--force` to back it up and continue.

## Commands

| Command | What it does |
| --- | --- |
| `init` | Creates the profiles folder with two example profiles |
| `apply <profile>` | Makes `~/.claude/` match the profile |
| `switch <profile>` | Same as `apply`, and reports what was removed |
| `status` | Shows the active profile and whether files were edited by hand |
| `diff <profile>` | Shows what `apply` would change, without changing anything |
| `secret check <profile>` | Checks that every token the profile needs is set |

`--force` on `apply` or `switch`: overwrite files the tool would otherwise refuse to touch. The old versions are backed up first to `~/.claude/.ccenv-backup/`.

## Profiles

Profiles live in `~/.config/ccenv/profiles/<name>/`:

```text
devops/
├── profile.toml        # which skills and MCP servers to install
├── CLAUDE.md
└── skills/
    ├── terraform-plan/SKILL.md
    └── jenkins-triage/SKILL.md
```

Example `profile.toml`:

```toml
name = "devops"
description = "Terraform and Jenkins"

[skills]
enabled = ["terraform-plan", "jenkins-triage"]

[mcp_servers.jenkins]
command = "npx"
args = ["-y", "@example/jenkins-mcp-server"]

[mcp_servers.jenkins.env]
JENKINS_API_TOKEN = "${SECRET:jenkins_api_token}"
```

## Secrets

Profiles never contain real tokens, only a placeholder such as `${SECRET:jenkins_api_token}`. When you run `apply`, the tool reads the value from the environment variable `CCENV_SECRET_JENKINS_API_TOKEN`. If a token is missing, nothing is changed.

## Tests

```bash
uv run pytest
```

CI (`.github/workflows/ci.yml`) runs the linter, the tests, and `demo/demo.sh` on every push.

## More

- [DESIGN.md](DESIGN.md): design decisions and trade-offs
- [DEMO.md](DEMO.md): script for the 5-minute walkthrough
