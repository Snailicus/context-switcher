# Design

Main choices, each with its reason:

- **Python, standard library only.** It's the language I'm fastest in, and the tool needs no extra packages.
- **TOML for profiles.** Python reads it with the standard library (`tomllib`), so the tool needs no extra package. YAML would need PyYAML.
- **Copy, not symlink.** `mcp.json` must contain the real token, so it has to be generated anyway. Copying also means editing a file in `~/.claude/` can't accidentally change the profile in Git.

Note: real Claude Code reads MCP servers from `~/.claude.json`. I followed the exercise and used `~/.claude/mcp.json`.

## 1. State: what to write, remove and leave alone

After every `apply`, the tool saves `~/.claude/.ccenv-state.json`. It lists every file the tool wrote, with a hash of its content. It holds no tokens.

**The rule:** the tool removes only files listed in this state file. Anything not listed belongs to the user and is never touched.

**Example: switching from `devops` to `frontend`**

```text
Before                              After
~/.claude/                          ~/.claude/
├── CLAUDE.md          (devops)     ├── CLAUDE.md          (frontend)
├── mcp.json           (jenkins)    ├── mcp.json           (figma, web-docs)
├── history.jsonl      (user's)     ├── history.jsonl      (untouched)
└── skills/                         └── skills/
    ├── terraform-plan/ (devops)        ├── react-component/ (frontend)
    ├── jenkins-triage/ (devops)        ├── a11y-audit/      (frontend)
    └── my-skill/       (user's)        └── my-skill/        (untouched)
```

Steps:

1. **Check, without writing anything:** read the new profile, find all the tokens, and make sure none of the old files were edited by hand.
2. **Remove** old files that the new profile doesn't need (the two devops skills).
3. **Write** the new files, then update the state file last.

## 2. Switching cleanly

**Strategy:** delete exactly what the state file lists and nothing else. I didn't wipe the whole `~/.claude/` folder because it also holds the user's history and their own skills.

What could go wrong:

- **A token is missing or the profile is broken.** All checks run before the first write, so nothing changes.
- **The user edited a file the tool manages.** The hash no longer matches, so the tool refuses to continue. With `--force`, it backs up the file first and then continues.
- **The user already has a `CLAUDE.md` before the first run.** Same as above: refuse, or back it up with `--force`.
- **Crash in the middle of a switch.** Each file is written safely on its own, but the switch as a whole is not one atomic step. A crash can leave a mix of the two profiles. `status` shows this as "modified" files, which is misleading. Running `apply --force` fixes it. A better fix would be to write the new profile to a temporary folder first and swap it in at the end.

## 3. Secrets

**Where they live:** in environment variables (`CCENV_SECRET_<NAME>`). The profile holds only a placeholder, for example `${SECRET:jenkins_api_token}`.

**Why this is safer than the profile file:** profiles go into Git and get shared. A token in a profile can leak through a commit. An environment variable stays on my machine.

**What this doesn't protect, honestly:**

- Claude Code needs the real token, so it sits in `~/.claude/mcp.json` as plain text. I set that file's permissions to `600`, so only my user can read it.
- Backups made with `--force` can also contain an old `mcp.json` with a token. They are `600` too, but they are never deleted automatically.
- Any program running as my user can read these files.

I considered the system keyring and chose not to use it: it adds a dependency, and it still wouldn't keep the token out of `mcp.json`.

## 4. What I'd do differently with more time

I'd stop writing tokens to disk at all. Each MCP entry in `mcp.json` would start a small command, `context-switcher mcp-exec jenkins`. That command reads the token from the environment and passes it only to the server process it starts. The token would never be in `mcp.json` or in the backups, and changing a token wouldn't require running `apply` again.

## Tests

I focused the tests on what the exercise says must not fail: **clean switching**. The tests check that:

- after `devops → frontend`, no devops file is left behind
- the user's own files survive every switch
- when something fails (missing token, edited file), the folder stays exactly as it was
- tokens never appear in the profiles, the state file, or `diff` output

I didn't test simple helper functions. A bug there would show up in these tests anyway.
