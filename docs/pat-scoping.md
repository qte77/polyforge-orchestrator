# Token Setup and Hardening

Least-privilege setup for the GitHub credentials agent sessions use, plus a manual hardening
checklist. It pairs with the [`GH_PAT` precedence
convention](codespaces.md#token-precedence--what-wins-when-multiple-are-set). This file owns the
setup; the other docs link here. Every step is a GitHub UI action or a `gh` login change: credentials
and protection rules are operator-controlled by design, so the owner rotates and revokes tokens in
GitHub settings.

## Least-privilege setup

Four credentials can be present in a codespace. Keep the first, scope the second, remove the rest.

| Credential | Where it lives | Rule |
|---|---|---|
| Codespace token (`ghu_*` in `GITHUB_TOKEN`) | injected by Codespaces | Keep. `git`'s Codespaces helper and the commit signer use it (see [signing](codespaces.md#commit-signing-what-breaks-gh-gpgsign-verified-2026-10-25-and-2026-10-29)). Declare any extra repo it needs, nothing more |
| Fine-grained PAT (`GH_PAT`) | Codespaces user secret | One resource owner, only the repos agents work in, minimum permissions, an expiry. Opt in per command with `GH_TOKEN="$GH_PAT"` |
| Stored `gh` login | `~/.config/gh/hosts.yml` | Do not keep a broad OAuth login there. Log out; do not store a PAT there |
| `GH_TOKEN` in the environment | devcontainer or shell rc | Do not set it persistently. It wins over everything else |

1. **Codespace token: declare only what the session needs.** By default a codespace token reaches only
   the repo it was created from. Extra repos and permissions are requested under
   `customizations.codespaces.repositories` in `devcontainer.json`, per repo with a `permissions`
   object. The user is prompted to authorize them and can decline; only permissions the account
   already has can be authorized; editing the file does not change existing codespaces. Declare
   permissions per repo, not `write-all`. Source:
   [Managing repository access for your codespaces](https://docs.github.com/en/codespaces/managing-your-codespaces/managing-repository-access-for-your-codespaces).
2. **No `GH_TOKEN` mapping.** Do not map a secret (such as `GH_PAT`) onto `GH_TOKEN` in any devcontainer
   or rc file. `GH_TOKEN` takes precedence over `GITHUB_TOKEN` and over stored credentials, so a stale
   or over-broad value silently overrides the rest (`gh help environment`,
   [manual](https://cli.github.com/manual/gh_help_environment)). This repo's `devcontainer.json`
   forwards `GH_PAT` only. Delete a Codespaces user secret that has expired.
3. **Replace the broad stored login.** A stored classic OAuth login holds scopes such as `repo` and
   `workflow` for every repo the account reaches. `gh auth logout` revokes the OAuth token and removes it
   locally
   ([manual](https://cli.github.com/manual/gh_auth_logout)). Do not put a fine-grained PAT into the
   stored login with `gh auth login --with-token`: that command expects a classic token, warns that
   fine-grained tokens can behave confusingly because of their resource scoping, and recommends
   `GH_TOKEN` for them ([manual](https://cli.github.com/manual/gh_auth_login)). Use the PAT through
   `GH_TOKEN`, per command.
4. **Fine-grained PAT:** see [Per-repo fine-grained PAT](#per-repo-fine-grained-pat). Limits that matter:
   a token has a single resource owner, so one token cannot span two organizations; it cannot be used
   to contribute to public repos where you are not a member or to repos where you are an outside
   collaborator; Packages, the Checks API and user-owned Projects are not covered; an organization
   can require approval, and the token is read-only on public resources until approved. Source:
   [Managing your personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).
5. **CI: declare `permissions:` in every workflow at the minimum**, per job where jobs differ
   ([workflow tokens](https://docs.github.com/en/actions/security-for-github-actions/security-guides/automatic-token-authentication)),
   and set the repo's default workflow token to read-only (option "read access for the `contents` and
   `packages` permissions": Settings, Actions, General, Workflow permissions;
   [docs](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository)).
   An organization can enforce the stricter default.
6. **Cross-repo writes or PRs whose CI must run unattended: a GitHub App installation token minted per
   run.** Events triggered by the workflow `GITHUB_TOKEN` do not create new workflow runs, except
   `workflow_dispatch` and `repository_dispatch`; the `pull_request` runs of a PR it opens, reopens or
   updates start in an approval-required state
   ([docs](https://docs.github.com/en/actions/concepts/security/github_token)). With
   [`actions/create-github-app-token`](https://github.com/actions/create-github-app-token): install the
   App only on the repos that need it; pass `client-id` (the README recommends it over the legacy
   `app-id`) and `private-key`; with no `owner` or `repositories` input the token is scoped to the
   current repo, so list `repositories` for others; request only the `permission-<name>` inputs the step
   needs (by default the token inherits all of the installation's permissions); the token expires after
   1 hour and is revoked when the job ends unless `skip-token-revoke` is set. Estate precedent:
   `qte77/.github` `bump-version.yml` (`app_client_id` input, `app_private_key` secret).
7. **A PAT in CI is a last resort:** fine-grained, one repo, minimum permissions, an expiry, stored as a
   repository secret.
8. **Secrets:** repository secret by default. Share one across repos as an organization secret with
   access limited to selected repositories
   ([docs](https://docs.github.com/en/actions/security-guides/using-secrets-in-github-actions)). The App
   private key is a secret; the client ID goes in a repository variable (the
   [`create-github-app-token` README](https://github.com/actions/create-github-app-token) stores it there).

**Usage rules:** never print, commit or paste a token value; rotate before expiry; keep privileged
steps out of repo files.

## Per-repo fine-grained PAT

Use one fine-grained PAT per logical scope (per-repo or per-org), not
one classic PAT for everything. Classic PATs grant broad scopes;
fine-grained PATs scope to specific repositories with minimum
permissions.

**When to create:**
- Cross-repo automation (e.g. `cc-parallel.sh` write operations)
- CI jobs that push or open PRs
- Anything that needs scopes the Codespaces-injected `GITHUB_TOKEN`
  doesn't carry (see `codespaces.md` token-scopes table)

**Where to create:**
GitHub → Settings → Developer settings → Personal access tokens →
**Fine-grained tokens** → Generate new token.

**Minimum recommended permissions:**

| Permission | Access | Why |
|---|---|---|
| Contents | Read & write | `git push`, `git pull` |
| Pull requests | Read & write | `gh pr create`, review/merge |
| Issues | Read & write | issue creation, labels, comments |
| Metadata | Read | listed as read-only; GitHub's pages do not state it is added automatically (unverified), so confirm it is selected |
| Actions | Read | only if agents read workflow runs |
| Workflows | Read & write | only if the PAT touches `.github/workflows/*` |

**Repo selection:** specific repos only. Never "All repositories" or
"Public repositories."

**Expiration:** always set one; 90 days max by this repo's policy (GitHub allows 1 to 366 days or none, and an organization can cap the lifetime). Rotation policy below.

**Storage:** the PAT goes into `gh secret set GH_PAT --user --repos
<owner>/<repo>` (per `codespaces.md`). It is never committed.

## Branch protection on `main`

For every repo that receives PR-bot writes, enable branch protection
on the default branch:

GitHub → Settings → Branches → Add rule (target: `main`):

- [ ] **Require a pull request before merging** — direct pushes blocked
- [ ] **Require linear history** — no merge commits, squash or rebase only
- [ ] **Require signed commits** — ties into the GPG signing policy
      (qte77/qte77/docs/gpg-signing.md); the PR can't merge without
      verified signatures on every commit
- [ ] **Block force pushes** — keep history immutable
- [ ] **Block deletions** — `main` can't be deleted via API
- [ ] **Do not allow bypassing the above settings** — applies to admins
      too; prevents accidental override

## Secret-scanning push protection

GitHub → Settings → Code security and analysis:

- [ ] **Secret scanning** — On
- [ ] **Push protection** — On (blocks pushes that contain detected
      secrets before they hit the remote)

This catches the most common credential-leak failure mode: an agent
or human accidentally pasting a token into a commit. Free for public
repos; included with GitHub Advanced Security for private.

## Rotation cadence

- **Quarterly review** — list all fine-grained PATs (Settings →
  Developer settings → Personal access tokens → Fine-grained tokens),
  prune unused ones, regenerate any that are over 60 days old
- **Immediate rotation** on any of:
  - Suspected compromise (logs show unauthorized actions)
  - Codespace recovered from a public branch
  - Departure of any operator who held the PAT
- **Document rotations** in the repo's CHANGELOG or a private notes
  channel — not in a commit, never in code

## See also

- [`codespaces.md`](codespaces.md) — token precedence, scopes, secrets
- [`cross-repo-setup.md`](cross-repo-setup.md) — auth details across
  multi-repo workflows
- `qte77/qte77/docs/gpg-signing.md` — signed-commit policy that
  branch protection's "require signed commits" rule enforces
