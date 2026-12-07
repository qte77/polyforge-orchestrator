# Cross-Repo Setup

## User-Level Settings

Use `additionalDirectories` + `allowWrite` in
`~/.claude/settings.json` to give any CC session cross-repo
access without per-project config.

```json
{
  "permissions": {
    "additionalDirectories": ["/workspaces"]
  },
  "sandbox": {
    "filesystem": {
      "allowWrite": ["/workspaces"]
    }
  }
}
```

- **additionalDirectories**: Expands Read/Write/Edit
  tool scope beyond CWD
- **allowWrite**: Expands Bash sandbox write access
  (additive across scopes)

Since `allowWrite` merges across scopes, project-level
`sandbox.filesystem` is redundant. User-level is the
single source of truth for sandbox config.

## Credentials

### Primary: `containerEnv` + `gh auth setup-git`

1. Set `GH_PAT` as a Codespace encrypted secret, a fine-grained PAT scoped per
   [Token Setup and Hardening](pat-scoping.md)
2. `devcontainer.json` forwards it as `GH_PAT` via
   `containerEnv`. It does not set `GH_TOKEN`: that alias
   was dropped in [#80](https://github.com/qte77/polyforge-orchestrator/pull/80)
   (see [Codespaces](codespaces.md#convention-gh_pat-as-the-named-override))
3. `make setup_all` runs `gh auth setup-git`, configuring
   `gh` as the git credential helper
4. `gh` and `git push` use the PAT only in a shell or
   command that sets `GH_TOKEN` from it (see Fallbacks).
   Otherwise they use `GITHUB_TOKEN`, or the stored
   credentials when it is unset

### Fallbacks

**`source` + `export`** — this shell only, without rebuild; never persist it (see [least-privilege setup](pat-scoping.md#least-privilege-setup)):
```bash
source ~/.gh_pat && export GH_TOKEN="$GH_PAT"
```

Do not store the PAT in the `gh` login (`gh auth login --with-token` expects a classic token and
recommends `GH_TOKEN` for fine-grained ones) or in a remote URL (it lands in `.git/config`). The
least-privilege setup, including replacing a broad stored login, is in
[Token Setup and Hardening](pat-scoping.md#least-privilege-setup).

### Token precedence and storage

`gh` CLI resolves auth in this order:
1. `GH_TOKEN` env var (highest)
2. `GITHUB_TOKEN` env var
3. Stored credentials in `~/.config/gh/hosts.yml`

`gh auth login` and `gh auth setup-git` persist the
token to `~/.config/gh/hosts.yml`. This file is the
credential store for both `gh` commands and `git`
operations when `gh` is configured as credential helper.

`GITHUB_TOKEN` is auto-injected by Codespaces.
`GH_TOKEN` takes precedence, so setting it from `GH_PAT`
makes `gh` and the `gh` credential helper use the PAT.
`containerEnv` no longer does that for every shell
([#80](https://github.com/qte77/polyforge-orchestrator/pull/80));
set it per shell or per command.
