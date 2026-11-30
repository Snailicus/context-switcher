#!/usr/bin/env bash
# Deterministic sandbox walkthrough for the 5-minute recorded demo.
# Usage: ./demo/demo.sh            (non-interactive, safe for CI)
#        DEMO_PAUSE=1 ./demo/demo.sh (pause between steps while recording)
#        KEEP=1 ./demo/demo.sh       (leave the sandbox for inspection)
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

sandbox="$(mktemp -d "${TMPDIR:-/tmp}/context-switcher-demo.XXXXXX")"
export XDG_CONFIG_HOME="$sandbox/config"
export CCENV_CLAUDE_DIR="$sandbox/claude"
export CCENV_SECRET_JENKINS_API_TOKEN="demo-jenkins-token"
export CCENV_SECRET_FIGMA_ACCESS_TOKEN="demo-figma-token"

cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then
    printf '\nSandbox kept at %s\n' "$sandbox"
  else
    rm -rf "$sandbox"
  fi
}
trap cleanup EXIT

cs() {
  uv run context-switcher "$@"
}

run() {
  local args=("$@")
  if [[ "${args[0]}" == "cs" ]]; then
    printf '\n$ context-switcher %s\n' "${args[*]:1}"
  else
    printf '\n$ %s\n' "${args[*]}"
  fi
  "$@"
}

step() {
  printf '\n\033[1m== %s ==\033[0m\n' "$*"
  if [[ "${DEMO_PAUSE:-0}" == "1" ]]; then
    printf '[press Enter to continue]\n'
    read -r _
  fi
}

# Start with unmanaged user data that must survive every operation.
mkdir -p "$CCENV_CLAUDE_DIR/skills/my-handwritten-skill"
printf '{"session": 1}\n' >"$CCENV_CLAUDE_DIR/history.jsonl"
printf '# My Handwritten Skill\nKeep me across every switch.\n' \
  >"$CCENV_CLAUDE_DIR/skills/my-handwritten-skill/SKILL.md"

step "1/9 Seed the devops and frontend profiles"
run cs init

step "2/9 Preview the first apply without touching disk"
run cs diff devops

step "3/9 Apply devops"
run cs apply devops

step "4/9 Inspect files, permissions, and the secret-free manifest"
run find "$CCENV_CLAUDE_DIR" -type f | sort
run stat -c '%a %n' "$CCENV_CLAUDE_DIR/mcp.json" "$CCENV_CLAUDE_DIR/.ccenv-state.json"
run cs status

step "5/9 Preview the switch to frontend"
run cs diff frontend

step "6/9 Switch to frontend"
run cs switch frontend

step "7/9 Prove devops is gone and unmanaged files survived"
run find "$CCENV_CLAUDE_DIR" -type f | sort
run cat "$CCENV_CLAUDE_DIR/mcp.json"
run cat "$CCENV_CLAUDE_DIR/history.jsonl"
run cat "$CCENV_CLAUDE_DIR/skills/my-handwritten-skill/SKILL.md"

step "8/9 Demonstrate drift protection and --force backups"
printf '\n<!-- local edit -->\n' >>"$CCENV_CLAUDE_DIR/CLAUDE.md"
run cs status
printf '\n$ context-switcher switch devops\n'
if cs switch devops; then
  printf 'ERROR: drift should have been refused\n' >&2
  exit 1
else
  printf '(expected refusal: local drift detected)\n'
fi
run cs switch devops --force
run find "$CCENV_CLAUDE_DIR/.ccenv-backup" -type f | sort

step "9/9 Final status"
run cs status
