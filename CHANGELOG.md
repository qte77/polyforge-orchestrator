<!-- markdownlint-disable MD024 no-duplicate-heading -->

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

**Types of changes**: `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`

## [Unreleased]

### Added

- `.github/workflows/contact-data.yaml`: CI fails when a new commit holds an email address or
  phone number, in its author, message or added lines
- `scripts/merge_check.py`: a read-only, dry-run merge gate (part of #106). Per PR it answers
  `ready` (with the reviewed SHA to pin the merge to) or `owner` (with the reasons): head moved
  or in a fork, base moved during the run, required checks of the base branch absent, pending or failed, other checks not green, workflow runs
  without jobs, a non-default base, behind, not mergeable, protected paths (the list in
  `cc-parallel.sh`), ruleset bypass, extra approval for unattributed changes and negated closing
  keywords. A required check that names an app is met only by that app's check runs; a pending one
  shows its age and after 6 hours the owner action. Anything unreadable goes to the owner.
- `scripts/cc-parallel.sh`: an independent result check after each run. The script records each
  repo's HEAD and `git status` before the run, then writes `<repo>.check.json` with the changed
  files (tracked and non-ignored), insertions and deletions against the recorded HEAD (uncommitted
  edits from before the run included) and the protected paths hit (`PROTECTED_PATTERNS`: workflows,
  actions, settings, hooks, MCP config, license files, migrations, `CODEOWNERS`, makefiles,
  git attributes and modules, `CLAUDE.md`, `AGENTS.md` and the merge gate's own files, ignoring
  case). `--check-validate` also
  runs `make validate` in the repo afterwards, with an emptied environment and a time limit
  (`CHECK_VALIDATE_TIMEOUT`, 600 s); it is on by default for the `validate` preset only, refused
  for the security presets, and it runs repo code without a sandbox. Output goes to
  `<repo>.validate.log`. The security presets run no repo code and fail on any change to HEAD, the
  working tree or the list of ignored paths (not inside ignored directories that already existed),
  on a git failure and on a non-git target. All git calls of the
  check disable fsmonitor and hooks and refuse bare layouts. The summary table gains a check column
  (PASSED, FAILED, FLAGGED, UNVERIFIED, SKIPPED, ERROR); a run now also counts as failed when its
  check is FAILED, FLAGGED or ERROR. UNVERIFIED (files changed, no validation ran) is shown but not
  counted.

### Security

- `package-lock.json`: the dev-only `minimatch` (pulled in by `markdownlint-cli`) moves from 11.0.8 to
  11.0.10 for GHSA-3924-r96c-gp9w (Dependabot alert 19, low). The `package.json` override still reads
  `^11.0.8` (#130).
- `scripts/cc-parallel.sh`: bare runs (security presets and `--bare`) export
  `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` so `ANTHROPIC_API_KEY` is removed from the Bash tool's
  environment (env-vars docs; effect with `--bare` untested). The bypassPermissions guard no longer
  fails open: with jq missing or the user settings file unreadable or malformed it stops with the
  reason unless `--permission-mode` is given. A whitespace-only `ANTHROPIC_API_KEY` counts as unset.
  `docs/context-hygiene.md` and `README.md` state what bare mode leaves in place (project `env`
  block, settings helpers) and drops (user-level hooks). Tests for the validate preset and the
  override case now run in a temp dir and assert return codes (#121).

### Changed

- `docs/pat-scoping.md`: new "Least-privilege setup" section that owns the token setup: keep the
  Codespaces token and declare extra repos in `customizations.codespaces.repositories`, no
  `GH_TOKEN` mapping, replace the broad stored `gh` login, fine-grained PAT limits, read-only workflow
  tokens, per-run GitHub App tokens, secret scope. Each behaviour cites its GitHub doc; the Metadata
  note is marked unverified. `docs/cross-repo-setup.md` drops the
  PAT-in-`gh`-login and PAT-in-URL fallbacks; `docs/codespaces.md`, `AGENT_LEARNINGS.md` and `README.md`
  link to the new section.

### Removed

- `AGENT_REQUESTS.md`: escalation now goes through GitHub Issues, as the escalation
  table in qte77/qte77's `AGENTS.md` describes
- `make setup_repos` no longer falls back to the `onCreateCommand` and `postCreateCommand` of a
  repo's `.devcontainer/devcontainer.json`: every managed repo now has a `make setup` target. A repo
  without one gets a warning and is skipped. New `scripts/test_setup_repos.py` covers the recipe
  (#116).

### Fixed

- `.claude/settings.json` names the plugin marketplace `qte77-claude-code-plugins`, the `name` in
  qte77/claude-code-plugins' `marketplace.json`. The old name `qte77-claude-code-utils` no longer
  resolves on a fresh machine, so its 7 plugins did not install
- `Makefile`: recipes run with `.SHELLFLAGS := -ec`. Under `.ONESHELL` make checked only a recipe's last
  command, so an earlier failure went unnoticed; now the first failing command stops the recipe
  (qte77/qte77#262). `setup_gh_auth` keeps going when gh is installed but not logged in (`gh auth
  setup-git` exits 1 then): it warns and still writes the two signing settings, as before.
  `setup_claude_sandbox` runs `apt-get update` and `apt-get install` as separate lines, so a
  failed update stops the recipe too
- `scripts/cc-parallel.sh` follow-ups from the #120 review (#121):
  - `--help` and `-h` print the usage and exit 0.
  - `--output-dir` and `--preset` without a value print the `needs a value` message instead of
    dying with `$2: unbound variable`.
  - Two targets with the same folder name no longer share a result file; the later one is stored
    as `<name>-2`, and so on.
  - When every target directory is missing the script says so and exits 1 instead of dying with
    `PIDS: unbound variable`.
  - The exit status is the number of failed runs capped at 255; 256 failures no longer read as success.
  - A run whose cost cannot be read as one number (trailing text, two JSON documents, no field) is
    counted, and the total is shown as a lower bound with a warning.
  - The `security-pr` and `security-all` presets pass `--bare`, so a run does not load the hooks and
    MCP servers of the repo under review. Bare mode ignores the claude.ai login, the Console login and
    `CLAUDE_CODE_OAUTH_TOKEN`, so the script exits early with a message when `ANTHROPIC_API_KEY` is not
    set (also for an explicit `--bare`).
  - A run without a preset and without `--permission-mode` is refused when the user settings file sets
    `permissions.defaultMode` to `bypassPermissions`. The docs do not say whether that setting applies
    to `claude -p` (unverified), so the script does not rely on it. It reads the user file only: a
    guard-rail for the operator, not a boundary. Presets and `--permission-mode` pass a mode explicitly.

- `scripts/dependabot_fixed.py`: a range with an unknown clause after a clause the version already
  fails (`>= 1.0.0, ~> 2.0` for 0.5.0) was tagged `fixed-on-main`. Every clause is now parsed
  before any is decided, so such a range stays `open`, as the helper documents. Refs #103.
- `docs/codespaces.md`: the token precedence list matches `gh help environment` (`GH_TOKEN`, then
  `GITHUB_TOKEN`, then stored credentials) and says `git` follows it only through the `gh` credential
  helper; the Codespaces helper in `/etc/gitconfig` reads `GITHUB_TOKEN` alone. The signing note no
  longer credits `gh`'s order for the PAT in `GH_TOKEN` doing no harm: the signer reads `GITHUB_TOKEN`
  itself. The opt-in example adds a per-command `git push`, and the alias kept by a codespace built
  before #80 is marked untested. Closes #124.
- `docs/cross-repo-setup.md`, `docs/codespaces.md`: describe `containerEnv` as it is. It forwards
  `GH_PAT` and has not set `GH_TOKEN` since #80, so `gh` and `git push` use the PAT only where a shell
  or command sets `GH_TOKEN` from it; the docs show how. Closes #118. The precedence list that
  disagrees with `gh help environment` is #124.
- `scripts/cc-parallel.sh`: a failed run no longer stops the script before the remaining runs are
  collected (`((FAILURES++))` returned 1 under `set -e` on the first failure). `--max-turns` now
  applies to the security presets too, which overwrote it with 15. The run total adds costs with
  `jq` instead of `bc`, which the devcontainer lacks, so it no longer stays at 0. `--max-turns` is
  kept: it is in the CLI reference (print mode only), though not in `claude --help`. Refs #92.

- `scripts/cc-parallel.sh` reads the run cost from `.total_cost_usd`, the field `claude -p
  --output-format json` emits, so the per-repo cost and run total populate; the contributions schema
  description no longer mentions a `--resume` option the script doesn't have. Refs #92.

- `make contrib_setup`: the help text and the status message no longer claim a fork step. The target
  runs `scripts/clone-repos.sh`, which only clones the repos in `config/repos.conf`; it never forks or
  adds an `upstream` remote, and forking is out of scope. Closes #61.

- `docs/codespaces.md`: replaced the unverified 2026-05 `gh-gpgsign` caveat with the three
  confirmed causes of failed or unsigned Codespace commits (`GITHUB_TOKEN` stripped from the commit,
  a `user.name` that doesn't match the GitHub profile, a leftover local `commit.gpgsign false`) and
  the 2026-10-29 token A/B test; the `env -u` escape hatch now says never to use it for
  `git commit` (#64)

- `scripts/cc-parallel.sh`: gave the `validate`, `security-all`, and `security-pr` presets
  explicit, least-privilege permission flags for the spawned `claude -p` instead of relying on
  implicit Manual mode. Per Anthropic's headless docs, `claude -p` starts in Manual mode when no
  mode is set, and "a call that needs approval is denied unless something approves it" — so
  `validate`'s `make validate` call was denied outright in every unattended run. `validate` gets
  `--permission-mode dontAsk --allowedTools "Bash(make validate *)"`; `security-all` and
  `security-pr` (read-only static review) get `dontAsk` plus `Read,Grep,Glob` and, for
  `security-pr`, the exact read-only git commands its prompt names. The fallback the `validate`
  prompt allows ("closest equivalent: lint, type check, test") can't be allow-listed narrowly and
  is denied under `dontAsk` unless a repo defines `make validate` — a known, documented limit.
- `Makefile`: `make setup_lychee` extracts the release tarball to a tmpdir and installs the binary
  from its `lychee-<target>/` wrapper directory to `~/.local/bin` (`LYCHEE_BIN_DIR`), without sudo
  (#70, PR #95).

### Added

- `scripts/dependabot_fixed.py` also reads npm `package-lock.json` (lockfileVersion 2 or 3, its
  `packages` map), so `scripts/estate-status.sh` tags npm alerts `fixed-on-main` too. Every
  installed copy counts, nested ones included; an aliased install counts under its real package
  name; npm names are compared exactly; the root project and workspace folders don't count. A
  lockfileVersion 1 lock, `yarn.lock` and `pnpm-lock.yaml` stay `open`. New tests pin post-release,
  local, dev and epoch versions and a null range, and `scripts/test_estate_status.py` runs the
  sweep offline against a stub `gh` to check its fallback: when the helper fails or returns the
  wrong number of rows, every alert counts as open. Refs #103.

- `make setup_dotfiles` (`scripts/setup-dotfiles.sh`), run by `setup_all` right after
  `setup_uv`: clones or fast-forwards the dotfiles repo named by `DOTFILES_REPO` (`owner/name`,
  forwarded through `containerEnv`) to `../owner/name` and runs its `install.sh`, so a rebuilt
  codespace gets its dotfiles back. An existing checkout is used only when its `origin` is that
  repo. Unset, it prints one info line and does nothing; every failure warns and `setup_all`
  carries on.

- `scripts/actions_policy.py` with `config/actions-policy.json`: a read-only report of where public
  repos differ from the first-version Actions policy: `uses:` refs not pinned to a full commit SHA,
  `default_workflow_permissions` other than `read`, and policy-listed checks (`CodeFactor`) the
  default branch's rulesets don't require. A repo with no ruleset is reported as `not-checked`.
  Exit 0 clean, 1 findings, 2 usage or listing error. Refs #104.

- `scripts/cc-parallel.sh` options for unattended runs. `--max-budget-usd X` passes the CLI's
  spend cap to each run (defaults: `validate` 2, `security-pr` 5, `security-all` 10, no preset 5).
  `--jobs N` (default 2) runs at most N repos at once, so parallel installs can't fill a small disk.
  Without a preset, `--permission-mode` and `--allowed-tools` pass a permission setup through
  (`bypassPermissions` is refused; presets keep their own flags and reject both options). Every
  run gets `--permission-prompts none`, so a call that would prompt is denied unless a
  `PermissionRequest` hook allows it, and not retried;
  this needs Claude Code v2.1.259 or later. An option value that starts with `-` is refused, so
  it can't reach the CLI as a flag of its own. `scripts/test_cc_parallel.py` runs the script
  against a stub `claude`. Refs #92.

- `scripts/estate-status.sh` checks each open Dependabot alert against the default branch's
  `uv.lock` (new helper `scripts/dependabot_fixed.py`, stdlib only). An alert whose package the
  lockfile already resolves outside the vulnerable range is tagged `fixed-on-main`: it leaves the
  `dep_*` counts, `alerts.tsv` gains a `main_status` column, `repos.tsv` gains `dep_fixed_on_main`
  as its last column, and the summary counts these alerts on their own line until Dependabot's next
  scan closes them. Other manifests, unparseable versions and failed fetches stay `open`. Refs #103.

- `.github/dependabot.yml`: monthly Dependabot version updates for npm and GitHub Actions (one
  grouped PR per ecosystem) with a 7-day cooldown
- CodeQL workflow (`.github/workflows/codeql.yaml`) scanning `python` on every
  push, weekly and on demand; actions pinned to full commit SHAs.
- `scripts/estate-status.sh`, `scripts/codefactor-grade.py`: ported the local, unversioned
  estate sweep into the repo (open PRs/issues, Dependabot/CodeQL alerts, CodeFactor and
  default-branch CI state, open `TODO.md` items, notifications, across every source repo an
  owner has). `--scope public` (default), `private`, or `all` selects what gets scanned; private
  repos are only ever shown as masked `private-NN` labels, never by name, with their PR/issue
  titles masked too. Read-only against GitHub; run output goes to the gitignored `runs/`
  (override with `--out`). Fixes the false all-clear from the unversioned script's last real run,
  which reported "0 repos scanned" as a normal-looking, all-zero summary: that script never
  checked the exit status of its initial repo listing, so an upstream hiccup produced an empty
  scratch file it then happily summarized. The port exits non-zero with no summary written when
  the repo listing or notifications call fails, or when the scan (after the `--scope` filter)
  covers 0 repos, and claims a per-output-directory lock so a second concurrent run on the same
  day fails loudly instead of racing on the shared scratch files -- this estate's own concurrent
  agent sessions were observed actually running the unversioned script against each other, by
  coincidence, while this fix was being written; a losing race between them would reproduce
  exactly the false all-clear this fixes, though that race was not itself observed firing (#102).
- `scripts/scrub-titles.py`, `scripts/estate-status.sh`: closed two further gaps found while
  verifying #102's "private repos never named" requirement. First, a public repo's issue/PR title
  can incidentally name a private repo as free text (confirmed live: an old, pre-rename name of a
  still-private repo, via GitHub's rename redirect); `scrub-titles.py` now redacts every
  self-discovered private name from title columns, and `--redact-from FILE` adds names from an
  externally-maintained list for repos a run cannot discover on its own (renamed, deleted,
  transferred, archived, forked). Second, the output path was keyed only by date, so a run under
  a different `--owner` using the default `--out` could leave scratch files next to an unrelated
  owner's run in the same directory; the path now includes `--owner`, and the early-exit guards
  clean up their own scratch files instead of leaving them behind (#102).
- `scripts/verify-redaction.py`, `scripts/estate-status.sh`: closed a third gap, found by an
  independent re-check of the previous fix -- a public repo's title naming a private repo outside
  even the `--no-archived --source` scan listing entirely (archived or forked). Self-discovery now
  also runs a second, broader `gh repo list` (every archived/fork state) feeding only the
  redaction name set, never scan targets; `verify-redaction.py` is a hard backstop that re-checks
  every output file (not just the title columns `scrub-titles.py` rewrites) for any
  self-discovered name after scrubbing, and aborts the run -- no summary written -- if one
  survived (#102).
- `scripts/redact_names.py`, `scripts/test_redact_names.py`: extracted the `--redact-from`
  names-file line parser out of `estate-status.sh`'s inline loop into its own unit-tested module.
  The extraction surfaced a real parsing gap: a line with a trailing non-hash annotation (e.g.
  `owner/name (note)`) kept the annotation as part of the extracted name, which could then never
  match anything real -- the previous fix only stripped a trailing `# comment`, not this shape.
  Now only the first whitespace-delimited token after the last `/` is kept. Covered by 12 unit
  tests (synthetic names); this repo has no other test harness, so this is a minimal standalone
  `unittest` module next to the script it tests (#102).
- `config/contributions.schema.json`: optional `goal_id` on plans, linking a campaign to a
  `qte77/goals.json` goal by reference. Plans also accept `note`, which `contributions.json`
  already used (#79, PR #97).

### Removed

- `CLAUDE.md`: `AGENTS.md` is now the only project-instructions file (#89, PR #98).

- `Makefile`: removed the `contrib_triage`, `contrib_implement`, and `contrib_review` targets.
  Each called `scripts/cc-parallel.sh --preset contribute --mode <mode>`, but `cc-parallel.sh`
  only ever defined the `validate`, `security-all`, and `security-pr` presets and rejects
  `--mode` as an unknown option — all three targets always failed. No `contribute` preset is
  implemented; `config/contributions.json` stays hand-maintained.

### Changed

- `make setup_repos` runs `make -C <repo> setup` for each repo whose Makefile has a `setup` target.
  A repo without one falls back to the `onCreateCommand` and `postCreateCommand` of its
  `.devcontainer/devcontainer.json` until the per-repo devcontainers are retired; a repo with
  neither, or one that isn't cloned, now gets a warning instead of being skipped silently. The host
  devcontainer adds `UV_LINK_MODE=copy` and the `ms-python` extensions, `make setup_all` installs uv
  (pinned `UV_VERSION`) to `~/.local/bin` without sudo (`make setup_uv`), and the Makefile puts
  `~/.local/bin` on `PATH`. Refs #116.

- Devcontainer Node feature pinned to `"version": "24"` (was the feature default, `lts`), so the dev environment matches the Node 24 estate target.

- Claude Code `.claude/settings.json` sets `BASH_MAX_OUTPUT_LENGTH` to `15000` and
  `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` to `50` ([docs](https://code.claude.com/docs/en/env-vars))
- `docs/context-hygiene.md`, `docs/subagent-dispatch.md`: replaced their `--preset contribute` /
  `--mode triage` references with a one-line note that the preset isn't implemented yet.
- `scripts/load-workspace-repos.sh`, `config/repos.conf`, `docs/subagent-dispatch.md`: dropped the
  remaining mentions of the unimplemented `contribute` preset and the removed `contrib_triage` /
  `contrib_implement` / `contrib_review` targets.
- `README.md`: follows the qte77 doc-structure canon (License/Version/CodeFactor badges,
  What/How/Why/Refs/License sections) (#77, PR #96).

### Security

- `package.json`, `package-lock.json`: `markdownlint-cli` 0.49.0 → 0.50.0, which pins
  `js-yaml` `~5.5.0` instead of `~5.2.1` — Dependabot's security update was blocked
  (`security_update_not_possible`) because the pinned `markdownlint-cli@0.49.1` range never
  reached the fixed `js-yaml@5.4.1`. The bump also resolves the transitive `brace-expansion`,
  `markdown-it`, and `smol-toml` advisories pulled in by the same subtree; `npm audit` findings
  drop from 9 (2 high, 4 moderate, 3 low) to 5 (0 high, 2 moderate, 3 low) — the remaining ones
  (`minimatch`, `markdownlint`, `katex`, `micromark-extension-math`) are unrelated to this
  advisory and need a semver-major `markdownlint-cli` downgrade npm itself doesn't recommend.
- `package.json`: added an `overrides` block pinning `minimatch` to `^11.0.8` and `katex` to
  `^0.19.1`. `markdownlint-cli@0.50.0` (already latest) pins `minimatch` to `~10.2.6`, and
  `micromark-extension-math` (a `markdownlint` dependency) pins `katex` to `^0.16.0` even in its
  latest release — neither upstream range reaches the patched versions
  (`GHSA-g3hv-75wg-m249`, minimatch DoS via globparts amplification; `GHSA-238p-pmpm-9mq7`, KaTeX
  prototype pollution), so `npm audit fix` has no real fix and instead offers to downgrade
  `markdownlint-cli` to 0.33.0. The override forces both past their declared ranges; `npx
  markdownlint-cli "**/*.md" --ignore node_modules` produces byte-identical output before and
  after (214 lines), and `npm audit` now reports 0 vulnerabilities.

## [0.1.0] - 2026-09-23

### Changed

- `scripts/link-claude-home.sh`: replaced the hand-rolled `setup_claude_home` symlink logic with a
  vendored copy of `qte77/claude-code-plugins`' `workspace-setup` plugin script (1.5.1) — the plugin's
  own README documents "copy into your repo" as the intended distribution model, so this repo is now an
  actual consumer of that pattern instead of a second implementation to keep in sync by hand. Also
  picks up that version's target-verification fix (a stale symlink pointing elsewhere no longer reads
  as "already linked"). `docs/codespaces.md` updated: `qte77/dotfiles`'s own README confirms dotfiles
  installation only applies to new codespaces, not rebuilds of existing ones — `setup_claude_home` is
  the actual mechanism keeping `~/.claude` linked across a rebuild, not a backstop.

### Added

- `docs/codespaces.md`: "Contributing to external/untrusted repos" section — the two-layer
  credential-scoping model (Codespaces-secret `--repos` gates *injection*, the PAT's own
  repository-access list gates *reach*) and the safe pattern: a separate codespace with no secrets
  added, relying on GitHub's auto-injected `ghu_` token. Caveat on the "Escape hatch" section:
  unsetting `GH_TOKEN`/`GITHUB_TOKEN` is not privilege reduction or isolation — `hosts.yml` holds a
  second, equally broad `gho_` token. Matching `AGENT_LEARNINGS.md` entry (#86)
- `Makefile`: `setup_claude_home` target, run first in `setup_all` — idempotently re-links `~/.claude` to
  `/workspaces/.claude-files` on every container create/rebuild (the symlink itself lives outside
  `/workspaces` and is wiped on rebuild along with everything else there). `docs/codespaces.md`
  persistence-boundary section: what survives rebuild (`/workspaces`) vs. what doesn't (`$HOME`,
  including the symlink and `~/.claude.json`, which has no fix yet — see
  qte77/claude-code-plugins#199).

### Security

- `package-lock.json`: `smol-toml` 1.7.0 → 1.7.2 — fixes high-severity DoS via malformed TOML
  documents (Dependabot alert #7) (#85)
- `package-lock.json`: `js-yaml` 5.2.1 → 5.2.3 (advisory affecting the range left by the prior bump),
  `brace-expansion` 5.0.7 → 5.0.9 (newer advisory bypassing the prior 5.0.7 mitigation) — `npm audit`
  now reports 0 vulnerabilities.

### Fixed

- `clone-repos.sh`: seed `~/.wakatime.cfg` with tracking-safe defaults — `include_only_with_project_file` and `exclude_unknown_project` silently block all heartbeats when `true` (closes #30)

### Added

- `README.md`: "Engineering-practice baseline" Docs link → the qte77 estate note mapping the dev-loop presets (DevOps / testing / RCA) onto the Startup CTO Handbook
- `docs/codespaces.md`: token format prefix table (`ghu_` / `github_pat_` / etc., 1p-cited); GPG-signing diagnostics audit one-liner; reset/rebuild scope table; inherited-git-config subsection covering `commit.template` per-repo override; expanded References block with 1p `docs.github.com/en/codespaces/...` URLs. Absorbs research that was previously kept in `qte77/polyfetch-scrape/docs/codespaces-*.md` (now removed there in favour of this canonical home).
- `docs/codespaces.md` "Caveat: `GH_TOKEN=$GH_PAT` mapping may break `gh-gpgsign`" subsection — unverified hypothesis with side-by-side reproduction, confirming probe, and small fix path. Tracked under #64.
- `scripts/generate-workspace.sh`: generates `workspace.code-workspace` (folders only) from `repos.conf` for multi-root sidebar
- WakaTime API key non-interactive setup via `WAKATIME_API_KEY` Codespace secret
- tmux installed via `apt-get` in `onCreateCommand`; `cc-repos.sh` creates detached session with per-repo windows
- tmux auto-attach via `.bashrc` — every new terminal opens into the repos session

### Changed

- `scripts/repos.conf`: dynamic `POLYFORGE_ROOT` detection (works at any checkout path)
- `workspace.code-workspace` tracked in git (Codespaces auto-detects for multi-root sidebar)
- `onCreateCommand` uses `;` separators (each step runs independently)
- `cc-repos.sh`: creates detached session only (no `tmux attach` — `.bashrc` handles it)

### Removed

- `ghcr.io/devcontainers-contrib/features/tmux:1` — registry unavailable, crashes container build
- `code workspace.code-workspace` from `postAttachCommand` (spawned new VS Code instance)
- Workspace tasks (`runOn: folderOpen`) — do not fire in Codespaces
- tmux default terminal profile — crashes VS Code workbench if tmux not ready

### Fixed

- Sidebar folders not loading when polyforge is the main Codespace repo (path mismatch)
- Container recovery mode from `set -e` in `clone-repos.sh` and `&&` chain in `onCreateCommand`
- tmux auto-attach on every new terminal via `.bashrc` hook

## [0.0.1] - 2026-03-17

### Added

- `scripts/cc-repos.sh`: tmux session with one window per managed repo
- `scripts/cc-parallel.sh`: parallel `claude -p` across repos with presets (validate, status, security)
- `scripts/cc-credential-setup.sh`: unified git credential store, embedded PAT cleanup
- `scripts/cc-status.sh`: status dashboard (branch, dirty state, Ralph progress, last commit)
- `scripts/repos.conf`: single source of truth for managed repo list
- `config/env-loader.sh`: auth resolution (.env -> ~/.gh_pat -> env vars)
- `config/settings.user.json`: reference template for user-level CC settings
- `workspace.code-workspace`: VS Code multi-root workspace with all repos
- `.devcontainer/`: Codespace setup with repo cloning, dotfiles, tmux auto-start
- `docs/cross-repo-setup.md`: additionalDirectories + allowWrite pattern
- `docs/sandbox-friction.md`: 4 friction points with mitigations and research sources
- `docs/settings-consolidation.md`: DRY settings — user-level as single source of truth
