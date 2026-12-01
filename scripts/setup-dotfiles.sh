#!/bin/bash
# Clone or fast-forward the dotfiles repo named by DOTFILES_REPO (owner/name on
# GitHub), then run its install.sh. The checkout lands where the managed repos
# do, ../owner/name from the polyforge root (see load-workspace-repos.sh).
# Unset or empty DOTFILES_REPO: one info line, nothing else. Every failure is a
# warning and the exit status is always 0, so setup_all carries on.
# Usage: DOTFILES_REPO=owner/name bash scripts/setup-dotfiles.sh

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
POLYFORGE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
source "${SCRIPT_DIR}/colors.sh"

repo="${DOTFILES_REPO:-}"
if [[ -z "$repo" ]]; then
  info "DOTFILES_REPO not set; skipping dotfiles"
  exit 0
fi
# Reason: the value builds a URL and a path, so allow only ASCII owner/name with
# no segment starting with "." or "-" (no "..", no option-like names). The C
# locale keeps [A-Za-z] to ASCII; a UTF-8 locale would let letters like "ä" in.
is_owner_name() {
  local LC_ALL=C
  [[ "$1" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]]
}
if ! is_owner_name "$repo"; then
  warn "DOTFILES_REPO must be owner/name, got '${repo}'; skipping dotfiles"
  exit 0
fi

url="https://github.com/${repo}.git"
dir="$(realpath -m "${POLYFORGE_ROOT}/../${repo}")" || exit 0
if [[ -d "${dir}/.git" ]]; then
  # Reason: only run an install.sh from the repo DOTFILES_REPO names.
  origin="$(git -C "$dir" remote get-url origin 2>/dev/null)"
  if [[ "$origin" != "$url" ]]; then
    warn "dotfiles: ${dir} has origin '${origin}', not ${url}; skipping dotfiles"
    exit 0
  fi
  info "dotfiles: fast-forwarding ${dir}..."
  git -C "$dir" pull --ff-only --quiet \
    || warn "dotfiles: fast-forward failed (local changes or diverged); using the checkout as it is"
elif [[ -e "$dir" ]]; then
  warn "dotfiles: ${dir} exists but is not a git checkout; skipping dotfiles"
  exit 0
else
  info "dotfiles: cloning ${repo}..."
  parent="$(dirname "$dir")"
  made_parent=""
  [[ -d "$parent" ]] || made_parent=1
  mkdir -p "$parent"
  if ! git clone --quiet -- "$url" "$dir"; then
    # Both were absent before this run: drop the partial checkout, and the
    # owner directory only if this run made it.
    rm -rf -- "$dir"
    [[ -z "$made_parent" ]] || rmdir -- "$parent" 2>/dev/null
    warn "dotfiles: cloning ${repo} failed; skipping dotfiles"
    exit 0
  fi
fi

if [[ ! -f "${dir}/install.sh" ]]; then
  warn "dotfiles: ${repo} has no install.sh; nothing to run"
  exit 0
fi
if (cd "$dir" && bash install.sh); then
  success "dotfiles: ${repo} installed"
else
  warn "dotfiles: ${repo} install.sh failed, continuing"
fi
exit 0
