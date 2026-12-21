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
```

`cc-parallel.sh` needs Claude Code v2.1.259 or later (every run passes
`--permission-prompts none`). The security presets (and `--bare`) run in bare mode: the repo's
hooks and MCP servers do not load (so neither do your own user-level hooks, and the project's `env`
block still applies), and it needs `ANTHROPIC_API_KEY` because bare mode ignores the claude.ai
login. The script exits early with a message when the key is missing or blank, and sets
`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` so the key is not passed to the Bash tool. See
[context hygiene](docs/context-hygiene.md#cc-parallelsh---bare-pass-through).

The script does not take a run's word for its result. After each run it checks the repo itself and
writes `<repo>.check.json` next to the run's `<repo>.json`: HEAD before and after, the changed files
(commits, staged, unstaged and untracked), insertions and deletions, and which changed paths are
protected (workflow files, `.claude/settings*.json`, `.mcp.json`, `LICENSE*`/`LICENCE*`,
`migrations/` directories, `CODEOWNERS`; the list is `PROTECTED_PATTERNS` in the script). Outside the
security presets it also runs `make validate` in the repo when the Makefile has that target and
records the exit code and the last 20 lines. The security presets run no repo code: the check only
confirms that the working tree and HEAD are unchanged. The summary table has an agent column (`OK` or
`FAILED`) and a check column: `PASSED`, `FAILED` (validate failed, or a security run changed the
tree), `FLAGGED` (a protected path changed) or `SKIPPED` (nothing to check, nothing changed, or the
target is not a git repo). The exit status is the number of failed runs, at most 255; a run failed
when the agent failed or its check is `FAILED` or `FLAGGED`.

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
