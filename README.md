<!-- markdownlint-disable MD033 -->
# polyforge-orchestrator

Orchestrate parallel AI coding agents across a polyrepo codebase from a single
devcontainer or vscode workspace.

[![License: Apache-2.0][license-badge]](LICENSE)
[![Version][version-badge]](CHANGELOG.md)
[![CodeFactor][codefactor-badge]][codefactor]

## What

- Run one Claude Code prompt across every repo in the workspace, in parallel
- Presets for repo-wide validation, a repo-wide security audit, and a
  diff-scoped review of untrusted PRs
- One multi-root VS Code workspace with a terminal task per repo, opened
  automatically
- Each sibling repo's `make setup` run inside the host container
- One repo list (`config/repos.conf`) drives cloning, workspace generation and
  runs
- A read-only GitHub-side estate sweep (`scripts/estate-status.sh`): open
  PRs/issues, Dependabot/CodeQL alerts, CodeFactor and CI state, across every
  repo an owner has, scoped to `--scope public` (default), `private`, or `all`
  — private repos are only ever shown as masked `private-NN` labels, and
  mentions of their names in other repos' titles are scrubbed too (add
  `--redact-from FILE` for repos a run can't discover on its own, e.g. a
  renamed or deleted private repo)
- A read-only Actions policy report (`scripts/actions_policy.py`): per public
  repo, `uses:` refs not pinned to a full commit SHA, a default workflow token
  that isn't read-only, and required checks from `config/actions-policy.json`
  missing on the default branch
- A read-only merge gate (`scripts/merge_check.py`): a dry-run verdict per PR,
  ready for the owner's merge or back to the owner with the reasons

<details>
  <summary>Workspace preview — multi-repo IDE layout with parallel terminals</summary>
  <img alt="polyforge-orchestrator workspace"
    src="assets/images/polyforge_screenshot.png"
    width="100%">
</details>

## How

```bash
./scripts/cc-parallel.sh --preset validate
./scripts/cc-parallel.sh --preset security-all  # repo-wide audit (all repos)
./scripts/cc-parallel.sh --preset security-pr   # diff-scoped, untrusted PRs
./scripts/cc-status.sh
./scripts/estate-status.sh --scope public       # GitHub-side estate sweep; private|all also available
python3 scripts/actions_policy.py               # Actions policy drift, public repos (exit 1 = findings)
python3 scripts/merge_check.py OWNER/REPO PR REVIEWED_SHA  # dry-run merge gate (exit 1 = owner)
```

`merge_check.py` merges, approves and writes nothing. `REVIEWED_SHA` is the full 40-character SHA
that was reviewed; pin the merge to it. Several PRs take one `OWNER/REPO PR SHA` triple each.
`--retry-delay SECONDS` (default 2) sets the wait between reads while GitHub has not yet computed
whether the PR is mergeable (3 retries at most). Exit codes: 0 every PR is `ready`, 1 at least one
goes to the owner, 2 usage error. It prints tab-separated rows (repo, pr, check, status, detail)
and a verdict row per PR. `ready` needs:
the head unchanged and not in a fork, the PR open and not a draft, every check that the base branch
requires green on that SHA, no other check failed or pending, no workflow run without jobs, the
default branch as base, not behind it and mergeable, no protected path (the `PROTECTED_PATTERNS`
list of `cc-parallel.sh`), no ruleset bypass, and no extra approval for unattributed changes. At the
end the head SHA, base branch, base SHA and base branch tip are read again and must not have moved.

A required check that names an app is met only by that app's check runs, not by a commit status or
another app's run of the same name. A pending required check shows its age; after 6 hours, or when
the age is unknown, the row also says what the owner can do. The PR author is listed. Issues the
merge would close are listed; a negated keyword (which still closes) sends the PR to the owner.
Anything it cannot read is `not-checked` and also goes to the owner; in particular GitHub returns a
ruleset's bypass list only to a token with write access to the ruleset.

The gate does not check approvals, code-owner review, signed commits, review thread resolution,
code scanning results or classic branch protection itself. They reach the verdict only through
`mergeable_state`, whose values GitHub does not document. The review itself is not checked either:
that is the job of the reviewer who hands over the SHA. Run the gate from a trusted checkout of the
default branch, never from the branch of the PR being judged: the script and its protected list are
read from the checkout. Part of #106.

`cc-parallel.sh` needs Claude Code v2.1.259 or later (every run passes
`--permission-prompts none`). The security presets (and `--bare`) run in bare mode: the repo's
hooks and MCP servers do not load (so neither do your own user-level hooks, and the project's `env`
block still applies), and it needs `ANTHROPIC_API_KEY` because bare mode ignores the claude.ai
login. The script exits early with a message when the key is missing or blank, and sets
`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` so the key is not passed to the Bash tool. See
[context hygiene](docs/context-hygiene.md#cc-parallelsh---bare-pass-through).

The script does not take a run's word for its result. After each run it checks the repo itself and
writes `<repo>.check.json` next to the run's `<repo>.json`: HEAD before and after, the changed files
(commits, staged, unstaged and untracked; tracked and non-ignored files only), insertions and
deletions against the recorded HEAD (edits that were uncommitted before the run are included), and
which changed paths are protected: workflow files, `.github/actions/`, `.github/dependabot.yml`,
`.claude/settings*.json`, `.claude/hooks/`, `.mcp.json`, `LICENSE*`/`LICENCE*`/`COPYING*`,
`migrations/` directories, `CODEOWNERS`, makefiles and `*.mk`, `.gitattributes`, `.gitmodules`,
`.githooks/`, `CLAUDE.md`, `AGENTS.md` and the merge gate's own files (`scripts/merge_check.py`,
`scripts/cc-parallel.sh`, their tests, `scripts/actions_policy.py`, `config/actions-policy.json`),
matched ignoring case; the list is `PROTECTED_PATTERNS` in the script. Every git call of the check runs with fsmonitor and hooks disabled and bare-repo layouts
refused. Filter drivers that you configured yourself may still run on paths that the repo's
`.gitattributes` selects.

**Warning: `--check-validate` runs the repo's code.** With it (on by default for the `validate`
preset only, refused for the security presets) the script runs `make validate` in the repo after the
run, with your user, an emptied environment (only `PATH` and `HOME` are kept), a time limit
(`CHECK_VALIDATE_TIMEOUT`, default 600 seconds) and no sandbox. The full output goes to
`<repo>.validate.log`; the evidence keeps the last 20 lines (at most 8 KB) and the exit code. The
target is looked up in `GNUmakefile`, `makefile` or `Makefile`, like make does; targets that exist
only in included files are not found. The security presets run no repo code: the check compares
HEAD, the working tree and the list of ignored paths with their state before the run, and any
change, git failure or non-git target fails it. A new ignored file or directory is caught, but
new or edited files inside an ignored directory that existed before the run (for example
`node_modules/` or `dist/`) are not.

The summary table has an agent column (`OK` or `FAILED`) and a check column:

- `PASSED`: validation passed, or a security run left the tree unchanged.
- `FAILED`: validation failed or timed out, git failed, or a security run changed the tree.
- `FLAGGED`: a protected path changed.
- `UNVERIFIED`: files changed and no validation ran. Shown, not counted as a failure.
- `SKIPPED`: nothing to check and nothing changed, or the target is not a git repo.
- `ERROR`: the evidence file was unreadable or held an unknown value. Counted as a failure.

The exit status is the number of failed runs, at most 255; a run failed when the agent failed or its
check is `FAILED`, `FLAGGED` or `ERROR`.

Repos: edit `config/repos.conf`. Credentials: set `GH_PAT` as Codespace secret.
Setup lifecycle (`make setup_all` on create, `make setup_repos` on attach): see
[Codespaces](docs/codespaces.md).

## Why

A VS Code multi-root workspace only runs the host container's devcontainer
lifecycle, and an agent session works one repo at a time. For teams running
Claude Code (or other AI agents) across many repos at once, polyforge runs
each repo's setup in one container and fans a prompt out to all of them.

## Refs

- [Codespaces](docs/codespaces.md) — rebuild, secrets, management
- [Cross-repo setup](docs/cross-repo-setup.md) — auth, sandbox, settings
- [Token setup and hardening](docs/pat-scoping.md) — least-privilege tokens, PAT scoping, rotation
- [Cloud workflows](docs/cc-web-cloud-workflows.md) — remote execution
- [Sandbox friction](docs/sandbox-friction.md) — known issues, mitigations
- [Engineering-practice baseline][cto-mapping] — dev-loop presets mapped to the
  Startup CTO Handbook

## License

[Apache-2.0](LICENSE)

[license-badge]: https://img.shields.io/badge/License-Apache--2.0-blue.svg
[version-badge]: https://img.shields.io/badge/Version-0.1.0-blue.svg
[codefactor-badge]: https://www.codefactor.io/repository/github/qte77/polyforge-orchestrator/badge
[codefactor]: https://www.codefactor.io/repository/github/qte77/polyforge-orchestrator
[cto-mapping]: https://github.com/qte77/qte77/blob/main/docs/cto-handbook-mapping.md
