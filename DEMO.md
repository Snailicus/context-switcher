# Five-Minute Demo Storyboard

This is the recording script for the assignment walkthrough. It should feel like a short
engineering demo, not a feature tour: show the required `init → apply → switch` flow, prove
that switching leaves nothing behind, and explain the safety decisions that make that true.

Run `./demo/demo.sh` to rehearse. Use `DEMO_PAUSE=1 ./demo/demo.sh` while recording so you
control the pace, and `KEEP=1` if you want to inspect the sandbox afterwards.

## Before Recording

- Terminal: 16–18 pt font, dark theme, window at least 100 columns wide.
- Clear the screen and close unrelated windows.
- Use only the fake demo tokens in `demo/demo.sh`; never record real credentials.
- The script uses a temporary `XDG_CONFIG_HOME` and `CCENV_CLAUDE_DIR`, so your real
  `~/.config/ccenv/` and `~/.claude/` are never touched.
- If you record with `KEEP=1`, remove the printed sandbox path when you are done.

## Storyboard

| Time | Command / screen | What to say |
| --- | --- | --- |
| 0:00 | Title + repo tree | "I'm building `context-switcher`, a small CLI that swaps Claude Code profiles without wiping user state. The assignment asks for `init`, `apply`, `switch`, `status`, tests, CI, and a design writeup." |
| 0:25 | `./demo/demo.sh` starts, step 1 | "`init` seeds two versioned profiles: devops and frontend. Profiles are plain files — TOML metadata, `CLAUDE.md`, and skills — so they can be reviewed and committed." |
| 0:50 | Step 2: `diff devops` | "Before writing anything, `diff` resolves the profile and previews file, skill, and MCP changes. `mcp.json` is redacted because it contains rendered secrets." |
| 1:20 | Step 3: `apply devops` | "`apply` validates the profile, resolves secrets from `CCENV_SECRET_*`, stages every file in memory, and only then touches disk." |
| 1:50 | Step 4: tree, `stat`, `status` | "`mcp.json` and the manifest are `0600`. The manifest stores only hashes and managed names — zero tokens. `status` re-hashes every managed file, so local drift is visible immediately." |
| 2:30 | Step 5: `diff frontend` | "Switching is not a wipe. The diff shows exactly which files and skills will be added, modified, and removed." |
| 2:55 | Step 6: `switch frontend` | "`switch` uses the same reconciliation engine as `apply`: remove the outgoing managed set, write the incoming set, then atomically update state." |
| 3:25 | Step 7: tree, `mcp.json`, history, handwritten skill | "The devops skills are gone, `mcp.json` contains only frontend servers, and the unmanaged history and handwritten skill are byte-for-byte untouched." |
| 4:00 | Step 8: drift + refusal + `--force` | "If I edit `CLAUDE.md` by hand, the tool refuses to overwrite it. `--force` backs up the original under `.ccenv-backup/` first, then proceeds. That is the honest trade-off: safe by default, recoverable when you opt in." |
| 4:40 | Step 9: final `status` | "Everything is clean and the active profile matches disk. The test suite covers the full acceptance flow, fail-closed secrets, drift, symlink escapes, and recovery." |
| 5:00 | `DESIGN.md` / close | "The writeup covers the state model, why copying beats symlinking, secret boundaries, and what I would do differently with more time." |

## Key Talking Points

- **Clean switching:** managed files are reconciled from a SHA-256 manifest; unmanaged files
  are never in the removal set.
- **Fail closed:** a missing secret, invalid profile, local drift, or unmanaged collision stops
  before the first write.
- **Secret boundary:** versioned profiles contain `${SECRET:...}` placeholders only; resolved
  values exist only in `mcp.json` (`0600`) and never in state, diffs, or logs.
- **Recovery:** atomic per-file writes plus a state file written last; `--force` backs up before
  overwriting and repairs corrupt state.
- **Scope discipline:** `deactivate` was cut because the mission requires `init`, `apply`,
  `switch`, and `status`; `diff` and `secret check` stay because they directly support the demo
  and secrets story.

## Rehearsal Checklist

- [ ] `uv sync` is already done.
- [ ] `uv run pytest -q` and `uv run ruff check .` pass.
- [ ] `./demo/demo.sh` completes without manual input.
- [ ] No real tokens appear on screen or in shell history.
- [ ] The recording fits in five minutes; trim the `diff` narration first if needed.
