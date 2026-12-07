# Codespaces

## Devcontainer Lifecycle

polyforge uses two lifecycle hooks in `devcontainer.json`:

- **`onCreateCommand`** (`make setup_all`) — installs shared
  tooling, clones repos, sets up the dotfiles repo named by
  `DOTFILES_REPO` (see [Dotfiles](#dotfiles)), generates
  workspace file. Runs once on container creation.
- **`postAttachCommand`** (`make setup_repos`) — runs
  `make setup` in each repo of `config/repos.conf`, inside the
  host container. This is needed because multi-root workspaces
  only execute the host container's devcontainer lifecycle, not
  the workspace folders'. While repos move off their own
  devcontainers (#116), a repo without a `setup` target falls
  back to the `onCreateCommand` + `postCreateCommand` of its
  `devcontainer.json`; a repo with neither gets a warning.

A repo's `setup` target runs on every attach, so it must be
idempotent, non-interactive and need no sudo; large optional
installs (browsers, OCR, models) stay in their own targets. A
failing `setup` warns and the next repo runs. Declare it
`.PHONY: setup`, so a file or directory named `setup` in the repo
can't make it look up to date and skip it.

`make setup_uv` runs from `onCreateCommand` only, so an existing
container gets uv by a rebuild (which also applies
`UV_LINK_MODE=copy` from `containerEnv`) or by running
`make setup_uv` by hand.

Terminal tasks (`runOn: folderOpen`) in `workspace.code-workspace`
auto-open a shell per repo. Controlled by the
`task.allowAutomaticTasks: "on"` setting.

## Rebuild

After changing `devcontainer.json`, rebuild to apply:

```bash
gh codespace rebuild                # rebuild current
gh codespace rebuild --full         # clean rebuild (no cache)
gh codespace rebuild -c <name>      # rebuild specific codespace
```

Or via VS Code command palette:
**Ctrl+Shift+P** → `Codespaces: Rebuild Container`

Note: `Dev Containers: Rebuild Container` works for
local devcontainers, not Codespaces.

## Persistence across rebuild

Per [GitHub's Codespaces docs](https://docs.github.com/en/codespaces/setting-up-your-project-for-codespaces/adding-a-dev-container-configuration/introduction-to-dev-containers): rebuilding a container clears everything **outside** `/workspaces`; everything inside it survives. That boundary is absolute — it includes `$HOME` (`/home/vscode`), so anything living there needs an explicit plan.

`~/.claude` is symlinked to `/workspaces/.claude-files` (this predates this repo — set up by `qte77/dotfiles`'s Codespaces-aware `install.sh`, which is account-level dotfiles config, not anything in this repo's `devcontainer.json`). The symlink itself is a file under `$HOME`, so it's wiped on rebuild same as everything else there — only the *target* (`/workspaces/.claude-files`) survives.

Per [`qte77/dotfiles`'s own README](https://github.com/qte77/dotfiles#codespaces-dotfiles-behavior), dotfiles installation "only applies to **new** codespaces, not existing ones" — so `install.sh` does **not** re-run on a rebuild of an *existing* codespace, and can't re-create the symlink there. `setup_claude_home` (run first in `setup_all`, via vendored `scripts/link-claude-home.sh`) is what actually re-links it on every `onCreateCommand` of an existing codespace's rebuild — not a defense-in-depth backstop, the load-bearing mechanism for that case. Dotfiles' `install.sh` remains the mechanism for a *brand-new* codespace's first creation.

### Dotfiles

GitHub's own dotfiles setting runs `install.sh` only when a codespace is created. `make setup_dotfiles` (run by `setup_all` right after `setup_uv`, so on every `onCreateCommand`, rebuilds included) covers the rebuild case:

- It reads `DOTFILES_REPO`, a repo on GitHub written as `owner/name`. Set it as a Codespaces user secret, like `GH_PAT` under [Secrets](#secrets); `containerEnv` forwards it. Unset or empty, the target prints one info line and does nothing.
- Unverified: whether a user secret is already visible while `onCreateCommand` runs. If it isn't, the creation log shows the info line instead of the cloning line; run `make setup_dotfiles` after the first attach.
- It clones that repo to `../owner/name` from the polyforge checkout, where the managed repos live, or fast-forwards an existing checkout. An existing checkout is used only when its `origin` is `https://github.com/owner/name.git`; any other is left alone with a warning. A checkout that can't fast-forward is used as it is.
- It then runs the repo's `install.sh`, which therefore has to be idempotent.
- Every failure is a warning; the target never fails `setup_all`. Run `make setup_dotfiles` by hand to repeat it.

Not covered: `~/.claude.json` (a sibling file next to `~/.claude/`, holding per-project trust approvals and marketplace/onboarding state) has no persistence mechanism here. Symlinking it like a directory is a known-risky pattern — Claude Code's config writes aren't verified atomic-rename-safe on every path, which silently breaks a *file* symlink (unlike a directory symlink, which isn't affected). Tracked at [qte77/claude-code-plugins#199](https://github.com/qte77/claude-code-plugins/issues/199).

## Management

Manage any Codespace from within polyforge-orchestrator using `-c`:

```bash
gh codespace list
gh codespace stop  -c <name>
gh codespace start -c <name>    # (re-)start a stopped codespace
gh codespace ssh   -c <name>
gh codespace delete -c <name>
gh codespace logs  -c <name>
```

## Secrets

Secrets are set at user level and scoped to repos:

```bash
gh secret set GH_PAT --user --repos qte77/polyforge-orchestrator
gh secret list --user
```

Secrets are injected as env vars. Map them in
`devcontainer.json` via `containerEnv`:

```json
"containerEnv": {
    "GH_PAT": "${localEnv:GH_PAT}"
}
```

`GH_TOKEN` is not set from it; see
[the `GH_PAT` convention](#convention-gh_pat-as-the-named-override).

`DOTFILES_REPO` (see [Dotfiles](#dotfiles)) is set and forwarded the same way.

See `docs/cross-repo-setup.md` for auth details and
[Token Setup and Hardening](pat-scoping.md#least-privilege-setup) for the least-privilege setup.

## Token format prefixes

Per [GitHub's auth-token reference](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github), each token kind has a distinct prefix:

| Prefix | Meaning |
|---|---|
| `ghp_` | Personal access token (classic) |
| `github_pat_` | Fine-grained personal access token |
| `gho_` | OAuth access token |
| `ghu_` | User access token for a GitHub App |
| `ghs_` | Installation access token for a GitHub App |
| `ghr_` | Refresh token for a GitHub App |

Codespaces auto-injects a `ghu_*` (user access token for the Codespaces GitHub App, scoped to the codespace's repo) as `GITHUB_TOKEN`. This is **not documented explicitly** by GitHub but is empirically observable. The token rotates periodically; per the [security docs](https://docs.github.com/en/codespaces/reference/security-in-github-codespaces): *"Every time a codespace is created or restarted, it's assigned a new GitHub token with an automatic expiry period."*

`GH_PAT` (Codespaces user secret) is `github_pat_*` (fine-grained PAT). The two token kinds are not interchangeable — see the caveat below.

## Token scopes

The Codespaces-injected `GITHUB_TOKEN` and fine-grained
PATs (`GH_PAT`) have different scope coverage:

| Operation | `GITHUB_TOKEN` | `GH_PAT` (fine-grained) |
|-----------|:-:|:-:|
| `gh codespace list/rebuild/stop` | Yes | Needs `codespace` scope |
| `gh pr create` | No | Needs `pull_requests:write` |
| `git push` | Scoped to current repo | Needs `contents:write` |
| `git push` (protected branch) | No | Needs `administration:write` |

Set `GH_PAT` scopes to cover `gh` and `git` operations, and no more: see
[Token Setup and Hardening](pat-scoping.md#least-privilege-setup).
Codespace management (`rebuild`, `stop`, etc.) uses the
default `GITHUB_TOKEN` unless `GH_PAT` includes `codespace`.

## Token precedence — what wins when multiple are set

When more than one credential source is present, `gh` uses this order (`gh help environment`, gh 2.89.0:
"`GH_TOKEN`, `GITHUB_TOKEN` (in order of precedence)", and both take "precedence over previously stored
credentials"):

1. **`GH_TOKEN`** env var — wins if set
2. **`GITHUB_TOKEN`** env var — used when `GH_TOKEN` is unset
3. **hosts.yml OAuth token** — used only when neither env var is set

`git` follows the same order only when it gets its credentials from the `gh` helper. In this codespace
`~/.gitconfig` sets `!/usr/bin/gh auth git-credential` for `https://github.com` (the form
`gh auth setup-git` writes), and the helper runs under `git`'s environment. Without that entry, `git`
falls back to the Codespaces helper set in `/etc/gitconfig` (`/.codespaces/bin/gitcredential_github.sh`),
which reads only `GITHUB_TOKEN`. Checked 2026-12-03 by reading both config files and the script.

The trap: `GITHUB_TOKEN` or `GH_TOKEN` set in your environment
**silently shadows** the hosts.yml OAuth token. If the env-var token has
narrower scope than the OAuth one, cross-repo writes can fail with `403`
even though `gh auth status` looks healthy.

### Convention: `GH_PAT` as the named override

Standardize on a single named env var, `GH_PAT`, as the *intentional*
override. `containerEnv` in `.devcontainer/devcontainer.json` forwards
it as `GH_PAT` only:

```json
"containerEnv": {
    "GH_PAT": "${localEnv:GH_PAT}"
}
```

It does not alias `GH_TOKEN` to it. The alias was dropped in
[#80](https://github.com/qte77/polyforge-orchestrator/pull/80) (2026-07-22): a stale `GH_PAT`
put an invalid `GH_TOKEN` into every shell, which shadowed the working stored `gh` credentials and
broke `gh` writes and `git push`. A codespace built before that change presumably keeps the alias
until it is rebuilt, since `containerEnv` is applied when the container is created (not tested).

When you want write access through the fine-grained PAT, set `GH_PAT` as the secret and opt in where
you need it:

```bash
GH_TOKEN="$GH_PAT" gh pr create ...   # one command
GH_TOKEN="$GH_PAT" git push           # one command, through the gh helper
export GH_TOKEN="$GH_PAT"             # this shell only
```

The `git push` line uses the PAT only when `git` takes its credentials from the `gh` helper (see
[Token precedence](#token-precedence--what-wins-when-multiple-are-set)); with the Codespaces helper alone it
still pushes with `GITHUB_TOKEN`.

### Commit signing: what breaks `gh-gpgsign` (verified 2026-10-25 and 2026-10-29)

`/.codespaces/bin/gh-gpgsign` signs through the Codespaces identity service using the auto-injected
`ghu_*` token in `GITHUB_TOKEN`. Three causes of failed or unsigned commits were confirmed in this
codespace; each was fixed by removing the cause, not by turning signing off.

| Cause | Symptom |
| --- | --- |
| `GITHUB_TOKEN` unset for the commit (e.g. `env -u GH_TOKEN -u GITHUB_TOKEN git commit`, or a whole agent process started under `env -u GITHUB_TOKEN`) | `gpg: skipped "GitHub <noreply@github.com>": No secret key` |
| A `user.name` in `~/.gitconfig` that doesn't match the GitHub profile name, or a commit authored as someone else (e.g. `git am` of a patch written by another identity) | the signer answers `403 Author is invalid` |
| A repo-local `commit.gpgsign false` left behind by an old workaround | the commit succeeds but is unsigned |

A/B test of the token cause (2026-10-29, same shell, the probe below reported `GH_TOKEN: github_pat_`
and `GITHUB_TOKEN: ghu_`):

| Shell | Result |
| --- | --- |
| both tokens set | signed |
| `GH_TOKEN` unset, `GITHUB_TOKEN` set | signed |
| `GITHUB_TOKEN` unset, `GH_TOKEN` (the PAT) set | "No secret key" |

So the 2026-05 hypothesis holds in a narrower form: the PAT in `GH_TOKEN` does no harm while
`GITHUB_TOKEN` is set; signing fails only once `GITHUB_TOKEN` is gone and the PAT is all that is left.
That is not `gh`'s precedence at work, which puts `GH_TOKEN` first: the signer takes the token from
`GITHUB_TOKEN` itself. The signer binary names `GITHUB_TOKEN` and not `GH_TOKEN` among its strings
(checked 2026-12-03), which fits the table. Whether it ever sends the PAT, or simply has no token once
`GITHUB_TOKEN` is unset, was not tested.

Rule: prefix `gh` calls and git network calls (`fetch`, `push`, `ls-remote`) with
`env -u GH_TOKEN -u GITHUB_TOKEN`; never strip `GITHUB_TOKEN` from `git commit` or from a whole agent
process. Don't fix signing with `--no-gpg-sign`, `-c commit.gpgsign=false` or a local
`commit.gpgsign false`.

Token-type probe (prints only the type, never the value):

```bash
for v in GH_PAT GH_TOKEN GITHUB_TOKEN; do
  case "${!v}" in
    "")            echo "$v: <unset>" ;;
    ghu_*)         echo "$v: ghu_ (auto-injected, short-lived)" ;;
    github_pat_*)  echo "$v: github_pat_ (user fine-grained PAT)" ;;
    *)             echo "$v: other" ;;
  esac
done
```

Signing does not depend on a `GH_TOKEN` mapping as long as `GITHUB_TOKEN` stays set.
`containerEnv` dropped the mapping for another reason, in
[#80](https://github.com/qte77/polyforge-orchestrator/pull/80); see the convention above. The
signing failure was tracked in [#64](https://github.com/qte77/polyforge-orchestrator/issues/64),
closed 2026-10-31.

### Escape hatch: explicitly drop env precedence

When env-var precedence must be dropped (e.g. third-party install
scripts that fight your token), prefix the command with explicit
clearing:

```bash
GITHUB_TOKEN= GH_TOKEN= some-command
```

Or, to genuinely unset rather than set-empty (some tools check env-var
*presence*, not just value):

```bash
env -u GH_TOKEN -u GITHUB_TOKEN some-command
```

This is already the canonical pattern in `Makefile`'s `setup_rtk`
target — see lines around the `curl … rtk install.sh` invocation. Use
it as the example when documenting any new automation that must run
under a different token (or no token at all).

**Exception — never for `git commit`.** The signer needs `GITHUB_TOKEN`; a commit run under
`env -u GITHUB_TOKEN` fails with "No secret key" (see "Commit signing" above).

**Caveat — this is not a privilege-reduction mechanism.** Dropping
`GH_TOKEN`/`GITHUB_TOKEN` only changes which *already-present*
credential `gh`/`git` pick up next; it does not remove access.
Verified 2026-09-04: this codespace's `~/.config/gh/hosts.yml` holds a
stored classic OAuth token (`gho_*`, scopes `gist, read:org, repo,
workflow`) used deliberately for cross-org pushes, and — separately —
`gh auth status` reported the `GH_TOKEN` env var (mapped from `GH_PAT`,
presumably because this codespace was built before #80) as *invalid* at the time of checking,
meaning this `gho_` token may already be doing all the actual
pushing here, not just serving as a fallback. Classic tokens can't be repo-scoped, so it reaches every
repo the account can touch — as broad as, or broader than, `GH_PAT`.
Unsetting the env vars falls through to *that* token, not to nothing.
It's also not a container
isolation boundary: the credential still sits on disk regardless of
what's unset for one command, so any code executing in this same
container (e.g. a repo's `make setup` target, run by `make setup_repos`,
from untrusted repo content pulled into this workspace) can read it
directly. Use this escape
hatch only to dodge third-party tooling conflicts, never to get a
lower-privilege credential — for that, see "Contributing to
external/untrusted repos" below.

## Contributing to external/untrusted repos

Two independent things scope a GitHub credential, and only one is
narrow by default here:

- **Which codespaces receive a secret** — `gh secret set GH_PAT --user
  --repos <list>` controls *injection*: which codespaces get `GH_PAT`
  at all.
- **What the token can reach once injected** — set when the
  fine-grained PAT itself was created (github.com/settings/personal-access-tokens),
  independent of the line above. `GH_PAT` presumably needs write
  access spanning every repo this orchestrator manages
  (`config/repos.conf`) for its own job to work, but its actual
  repository-access list is **not verifiable from inside a
  codespace** (an API read attempt got `401 Bad credentials`) — check
  it directly at github.com/settings/personal-access-tokens. Either
  way, "created on a repo we own" was never a scope limiter — the
  `--repos` allow-list only ever gated injection, not reach.

For work on a repo you don't own or fully trust, don't reuse this
codespace's credentials at all (see the caveat above — env-var
unsetting doesn't isolate you from them). Use a separate codespace
instead:

1. Fork the external repo to your own account.
2. Don't add the fork to `GH_PAT`'s Codespaces-secret `--repos`
   allow-list.
3. Create a fresh codespace on the fork. Don't manually run `gh auth
   login`, `source ~/.gh_pat`, or any of this repo's own
   credential-setup patterns there. If account-level dotfiles
   auto-install is enabled (github.com/settings/codespaces — not
   checked here) `qte77/dotfiles`'s `install.sh` will run there too;
   its content is verified (2026-09-04, `main` branch) to never touch
   `gh auth` — it only symlinks editor/config files — so it isn't a
   source of broad credentials either way. A fresh codespace should
   therefore start with nothing but GitHub's own auto-injected `ghu_`
   token (env-var `GITHUB_TOKEN`, scoped to that one repo) and an
   empty `hosts.yml` — confirm this with step 4 rather than assuming it.
4. Verify before doing anything else: `gh auth status` should show
   only the `GITHUB_TOKEN`-sourced auth, `ghu_*` prefix, and no
   `hosts.yml` entry. If anything else appears, stop and investigate
   before touching git.
5. Skim the fork's `make setup` target and any
   `.devcontainer/devcontainer.json` lifecycle commands before letting
   them run — it's still untrusted code with a real (if narrow)
   token available to it.
6. Push to the fork with the default token — that works. Open the PR
   against upstream **via the browser**, not `gh pr create`: the
   default token can't create PRs cross-repo (needs
   `pull_requests:write` on upstream, which a fork-scoped token
   doesn't have — see the [Token scopes](#token-scopes) table above).
   This also means the whole flow needs zero extra tokens minted.
7. Only if upstream write access is genuinely required, mint a
   purpose-built fine-grained PAT whose own repository-access list
   (set at PAT creation, independent of any secret's `--repos`
   allow-list) is restricted to exactly that repo pair. Never reuse
   `GH_PAT` or the `hosts.yml` OAuth token for this.

## Diagnostics

When something auth- or signing-related goes sideways, run the audit one-liner first to capture the **real** state of git config across all four scopes (system / global / local / worktree). The labelled output makes dotfiles overrides obvious:

```bash
for k in commit.gpgsign gpg.program gpg.format user.signingkey credential.helper user.name user.email; do
  printf '%-22s %s\n' "$k" "$(git config --show-origin --get "$k" 2>/dev/null || echo '<unset>')"
done
```

Healthy Codespaces output looks like:

```
commit.gpgsign         file:/home/vscode/.gitconfig    true
gpg.program            file:/etc/gitconfig             /.codespaces/bin/gh-gpgsign
gpg.format             file:/home/vscode/.gitconfig    openpgp
user.signingkey        <unset>
credential.helper      file:/etc/gitconfig             /.codespaces/bin/gitcredential_github.sh
user.name              file:/etc/gitconfig             qte77
user.email             file:/etc/gitconfig             ...@users.noreply.github.com
```

What to look for:

- `gpg.program` and `credential.helper` **must** come from `/etc/gitconfig` (system-level, set by Codespaces). If they come from `~/.gitconfig` or `.git/config` instead, your dotfiles are clobbering them — that's [GitHub's documented cause #2](https://docs.github.com/en/codespaces/troubleshooting/troubleshooting-gpg-verification-for-github-codespaces) for `gpg failed to sign`.
- `user.signingkey` should be `<unset>` — `gh-gpgsign` signs via the Codespaces identity, not a local GPG key.
- `commit.gpgsign` can come from any scope; only its value matters.

## Inherited git config defaults (and per-repo overrides)

Codespaces also bakes some non-auth git config defaults into `~/.gitconfig` that you may want to override per-repo.

`commit.template=/home/vscode/.gitmessage` is set globally so every repo gets a default commit-message scaffold. Repos that ship their own `.gitmessage` at the root **don't get it used automatically** until they opt in:

```bash
git config --local commit.template .gitmessage      # use this repo's template
git config --local commit.template ""               # disable template for this repo
```

Setting local to empty string is required to actually disable; plain `--unset` only removes the local key, which causes the global value to resurface.

A repo's `setup` target (run by `make setup_repos` on every attach) is the natural place for repos that want this automatic:

```make
setup: ; [ -f .gitmessage ] && git config --local commit.template .gitmessage || true
```

## Reset / rebuild scope

| Goal | Operation | Effect |
|---|---|---|
| Clear `GH_TOKEN` in current shell only | `unset GH_TOKEN` | One-shell scope; subsequent commands in *this* shell only |
| Pick up newly added Codespaces user secrets | Stop + start codespace | Per [secrets docs](https://docs.github.com/en/codespaces/managing-your-codespaces/managing-secrets-for-your-codespaces) — restart re-injects current secret values |
| Regenerate auto-injected `GITHUB_TOKEN` | Stop + start codespace | Per [security docs](https://docs.github.com/en/codespaces/reference/security-in-github-codespaces): *"a new GitHub token … each time a codespace is created or restarted"* |
| Apply changes to `.devcontainer/devcontainer.json` | **Rebuild container** (`gh codespace rebuild` or *Codespaces: Rebuild Container*) | Stop+start alone is **not** enough; rebuild re-runs `containerEnv`, `onCreateCommand`, `postCreateCommand` |

Stop+start is cheap and rotates the auto-injected token. Rebuild is heavier and required for any devcontainer change.

## Ports and Forwarding

```bash
gh codespace ports
gh codespace ports forward 8080:8080
```

## References

- [Codespaces docs](https://docs.github.com/en/codespaces) — overview
- [Security in Codespaces](https://docs.github.com/en/codespaces/reference/security-in-github-codespaces) — auto-injected token lifecycle
- [Managing GPG verification](https://docs.github.com/en/codespaces/managing-your-codespaces/managing-gpg-verification-for-github-codespaces) — enabling and trusted-repo list
- [Troubleshooting GPG verification](https://docs.github.com/en/codespaces/troubleshooting/troubleshooting-gpg-verification-for-github-codespaces) — three documented `gpg failed to sign` causes
- [Org/repo Codespaces secrets](https://docs.github.com/en/codespaces/managing-codespaces-for-your-organization/managing-development-environment-secrets-for-your-repository-or-organization) — libsodium sealed-box encryption
- [Token format prefixes](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github) — `ghu_` / `ghp_` / `github_pat_` / etc.
- [`gh codespace` CLI](https://cli.github.com/manual/gh_codespace)
- [Introduction to dev containers](https://docs.github.com/en/codespaces/setting-up-your-project-for-codespaces/adding-a-dev-container-configuration/introduction-to-dev-containers) — `/workspaces` vs. everything-else rebuild persistence boundary
