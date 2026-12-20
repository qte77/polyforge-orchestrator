# Context Hygiene

How to keep CC context clean when orchestrating across repos. Polyforge
ships the **mechanism** to isolate sessions (per-repo spawning, worktree
isolation); this doc covers **why** and **how** to use it.

## The cascade problem

CC auto-discovers `CLAUDE.md` (or `AGENTS.md` where a directory has no
`CLAUDE.md`, CC v2.1.277+) and every `.claude/rules/*.md` in any repo it
reads from. When a parent session reads a sibling repo's
file — even a single README via the `Read` tool — that sibling's full
rule set silently loads into the parent's context.

The fire path is **the `Read` tool**, not shell commands. `gh` and `git`
operations leave context untouched; opening a file with `Read` triggers
the cascade.

### Observed example (2026-04-26)

In the qte77 orchestrator session, a single `Read` of
`/workspaces/polyforge-orchestrator/config/contributions.json` was
enough to load polyforge's `CLAUDE.md` (now `AGENTS.md`) plus three `.claude/rules/*.md`
files into the parent's context. Pure verification of one config file's
existence pulled in ~140 lines of rule prose. The pollution was harmless
in that case (rules matched the parent's), but the mechanism is real
and load-bearing — exactly the failure mode this doc addresses.

## Rules of thumb

- **Plumbing** (PRs, merges, status checks) — CLI-only. Use `gh` and
  `git`. Never `Read` a sibling repo's files.
- **Content editing** — dedicated session per target, OR subagent
  delegation. Don't mix targets in one session unless you've explicitly
  taken steps below.
- **Never sacrifice rule enforcement for clean context.** If you need
  both, use separate sessions or subagent-in-nested-worktree. Don't
  reach for `--bare --add-dir` on mission-critical edits.

## Mitigation ladder — `--bare` is a dial, not a switch

`--bare` kills CLAUDE.md auto-discovery entirely. That's sometimes
right, often wrong — you usually *want* a target repo's rules loaded
(permissions, skills, hooks). Choose the rung that matches your
scenario:

| Scenario | Recommendation |
|---|---|
| **Single-repo work** | Open session inside the repo. Default cascade. Full context. |
| **Multi-repo plumbing** (PRs, merges, metadata) | `--bare` + `gh`/`git` only. No `Read`. |
| **Multi-repo targeted edits** (rules-light) | `--bare --add-dir /workspaces/A --add-dir /workspaces/B` — scope filesystem without auto-loading the whole tree. |
| **Multi-repo edits requiring rule enforcement** | Separate sessions per target repo (one per repo, parallel via `cc-parallel.sh`). The cleanest path when rules matter. |
| **One-off peek into a sibling** | Spawn a subagent — child's cascade stays in *its* context, not yours. |

**`--add-dir` and `AGENTS.md`:** with
`CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD` set, an added directory's
`CLAUDE.md` loads but its `AGENTS.md` does not
([memory docs](https://code.claude.com/docs/en/memory#where-agentsmd-differs-from-claudemd)).
Repos that ship only `AGENTS.md` (like this one) get filesystem reach via
`--add-dir`, not their instructions.

`--bare` is a floor, not a default. Combine with `--add-dir` when you
*do* want selective filesystem reach. For mission-critical edits where
both clean context and rule enforcement matter, prefer separate
sessions or the nested-worktree subagent pattern documented in
[`subagent-dispatch.md`](subagent-dispatch.md).

### CLI flags that affect context

| Flag | Helps with cascade? | Use case |
|---|---|---|
| `--bare` | ✅ Direct kill switch | Batch/CI, multi-repo orchestration |
| `--add-dir` | Partial (expands reach, doesn't stop auto-load) | Combine with `--bare` |
| `--agents` / `--agent` | Indirect (delegate to tight subagents) | Pre-wired read-only reporters |
| `--allowedTools` | Indirect (restrict `Read`, force `gh`/`git`) | Enforce CLI-only rule |
| `--append-system-prompt` | Weak (fires too late) | Reinforce only |

## Recipes

### Interactive multi-repo orchestration

Work from a parent that owns no child contents (e.g. `.github/` repo).
Add only the targets you intend to touch:

```bash
claude --bare \
  --add-dir /workspaces/.github \
  --add-dir /workspaces/<target>
```

### Batch operations

Use `cc-parallel.sh --bare` (the pass-through described below). Each
spawned `claude` runs without auto-loaded rules, suitable for plumbing
work like cross-repo PR triage.

### One-off peek

Spawn a `general-purpose` subagent with a narrow prompt asking it to
read or summarize a single sibling. The child's cascade stays in the
subagent's context — your parent stays clean.

## `cc-parallel.sh --bare` pass-through

`scripts/cc-parallel.sh` accepts an opt-in `--bare` flag that forwards
to every spawned `claude -p` invocation. The `validate` preset and ad-hoc
runs stay without it (they want each repo's rules loaded). The two
`security-*` presets always pass it: without `--bare`, `claude -p` runs the
hooks in a repo's `.claude/settings.json` and connects its `.mcp.json`
servers even in a folder never trusted, which is the wrong default for
untrusted branches.

What the docs say ([headless, bare mode](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode),
read 2026-12-20): bare mode skips hooks, skills, commands, subagents, MCP servers, auto memory and
CLAUDE.md, and still reads settings files and their permission rules. It does not use the claude.ai
login, the Console login or `CLAUDE_CODE_OAUTH_TOKEN`; the key comes from `ANTHROPIC_API_KEY` or an
`apiKeyHelper` in `--settings` JSON (the script passes no `--settings`, so only the variable counts).
Bedrock, Google Cloud's Agent Platform and Foundry keep reading their own credentials; the script does
not check for those and exits early when `ANTHROPIC_API_KEY` is unset.

```bash
ANTHROPIC_API_KEY=... ./scripts/cc-parallel.sh --bare --preset security-all
```

What bare mode leaves in place, and what it drops:

- The operator's own hooks in `~/.claude/settings.json` do not run
  ([headless](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode)), so a
  user-level guard hook does not apply to the security presets. Permission rules in settings files,
  deny rules included, are still read.
- Per the [permissions](https://code.claude.com/docs/en/permissions#what-runs-before-you-trust-a-folder)
  page, the reviewed project's `env` block and settings helpers such as `awsAuthRefresh` still apply
  under `--bare`. Which variables a project `env` block may set was not checked (unverified).
  `--setting-sources user` would stop the project's settings files being read; the script does not
  pass it, and whether it combines with `--bare` is untested.
- Credentials: bare runs export `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, which the
  [env-vars](https://code.claude.com/docs/en/env-vars) page says removes `ANTHROPIC_API_KEY` from
  Bash commands, hooks and stdio MCP servers while Claude Code keeps it for its own API calls. Other
  credentials such as GitHub tokens stay in the environment, and the scrub's effect together with
  `--bare` is untested on a real CLI.

Permission-bypass default: the docs do not say whether `permissions.defaultMode` in
`~/.claude/settings.json` applies to `claude -p` (unverified). The script therefore refuses a run
with neither a preset nor `--permission-mode` when the user settings file sets `bypassPermissions`.
This reads only that one file, so it is a guard-rail for the operator, not a boundary; managed
settings are not read. When jq is missing or the file is unreadable or malformed, the check cannot
run: the script prints the reason and stops, unless `--permission-mode` is given. A `--permission-mode` flag ranks above settings files
([permission modes](https://code.claude.com/docs/en/permission-modes)), and the presets pass one.

A `contribute` preset is not implemented yet; `config/contributions.json`
is maintained by hand.

## See also

- [`subagent-dispatch.md`](subagent-dispatch.md) — nested-worktree
  pattern for in-context dispatch
- [`codespaces.md`](codespaces.md) — devcontainer lifecycle and
  per-repo settings
- Original tracking issue: [polyforge#51](https://github.com/qte77/polyforge-orchestrator/issues/51)
