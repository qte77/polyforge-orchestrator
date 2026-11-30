.SILENT:
.ONESHELL:
SHELL := /bin/bash
.PHONY: \
	help setup_all setup_repos setup_dotfiles setup_uv setup_vscode setup_gh_auth setup_claude_home \
	setup_claude_code setup_claude_sandbox setup_rtk setup_npm_tools setup_lychee \
	generate_tasks clone_repos \
	contrib_setup contrib_status contrib_cleanup estate_status
.DEFAULT_GOAL := help

# Source colors for all recipes
define _src_colors
source scripts/colors.sh
endef

# Pinned known-good versions (fallback when latest fails)
RTK_VERSION := 0.34.1
LYCHEE_VERSION := 0.23.0
LYCHEE_TARGET := x86_64-unknown-linux-gnu
LYCHEE_BIN_DIR ?= $(HOME)/.local/bin
UV_VERSION := 0.13.7
UV_INSTALL_DIR ?= $(HOME)/.local/bin
MARKDOWNLINT_VERSION := 0.48.0
JSCPD_VERSION := 4.0.8

# Tools installed without sudo land in ~/.local/bin, which a fresh container's
# lifecycle shell may not have on PATH; repos' `make setup` needs them (uv).
export PATH := $(HOME)/.local/bin:$(PATH)


# MARK: SETUP


setup_all:  ## Run all setup steps (non-fatal: failures warn, don't abort)
	$(_src_colors)
	for target in setup_claude_home setup_gh_auth clone_repos setup_dotfiles setup_uv setup_claude_code \
		setup_claude_sandbox setup_npm_tools setup_lychee setup_rtk generate_tasks; do \
		$(MAKE) $$target || warn "$$target failed, continuing..."; \
	done
	success "Setup complete"

setup_dotfiles:  ## Clone or update the dotfiles repo named by DOTFILES_REPO (owner/name), run its install.sh
	bash scripts/setup-dotfiles.sh

setup_claude_home:  ## Symlink ~/.claude to persisted /workspaces/.claude-files (survives container rebuilds)
	bash scripts/link-claude-home.sh

setup_gh_auth:  ## Configure gh as git credential helper + durable GPG signing config
	$(_src_colors)
	if command -v gh > /dev/null 2>&1; then gh auth setup-git; \
	else warn "gh cli not installed. skipping auth."; fi
	git config --global commit.gpgsign true
	git config --global gpg.format openpgp

setup_claude_code:  ## Setup claude code CLI
	$(_src_colors)
	if command -v claude > /dev/null 2>&1; then info "claude already installed: $$(claude --version)"; \
	else \
		info "Installing Claude Code CLI..."; \
		curl -fsSL https://claude.ai/install.sh | bash \
		|| warn "claude install failed, skipping"; \
	fi
	command -v claude > /dev/null 2>&1 && success "Claude Code CLI version: $$(claude --version)" || true

setup_claude_sandbox:  ## Install sandbox deps (bubblewrap, socat) for Linux/WSL2
	# Required for Claude Code sandboxing on Linux/WSL2:
	# - bubblewrap: Provides filesystem and process isolation
	# - socat: Handles network socket communication for sandbox proxy
	# Without these, sandbox falls back to unsandboxed execution (security risk)
	# https://code.claude.com/docs/en/sandboxing
	# https://code.claude.com/docs/en/settings#sandbox-settings
	# https://code.claude.com/docs/en/security
	$(_src_colors)
	info "Installing sandbox dependencies ..."
	if command -v apt-get > /dev/null; then
		sudo apt-get update -qq && sudo apt-get install -y bubblewrap socat
	elif command -v dnf > /dev/null; then
		sudo dnf install -y bubblewrap socat
	else
		error "Unsupported package manager. Install bubblewrap and socat manually."
		exit 1
	fi
	success "Sandbox dependencies installed."

setup_uv:  ## Install uv to ~/.local/bin, no sudo (repos' `make setup` uses it)
	$(_src_colors)
	set -o pipefail
	if command -v uv > /dev/null 2>&1; then info "uv already installed: $$(uv --version)"; \
	else \
		info "Installing uv v$(UV_VERSION) to $(UV_INSTALL_DIR)..."; \
		curl -LsSf "https://astral.sh/uv/$(UV_VERSION)/install.sh" | UV_INSTALL_DIR="$(UV_INSTALL_DIR)" sh \
			|| warn "uv install failed, skipping"; \
	fi
	command -v uv > /dev/null 2>&1 && success "uv version: $$(uv --version)" || true

setup_rtk:  ## Install RTK CLI for token-optimized LLM output
	$(_src_colors)
	if command -v rtk > /dev/null 2>&1; then info "rtk already installed: $$(rtk --version)"; \
	else \
		info "Installing rtk (trying latest, fallback to v$(RTK_VERSION))..."; \
		GITHUB_TOKEN= GH_TOKEN= curl -fsSL https://raw.githubusercontent.com/rtk-ai/rtk/refs/heads/master/install.sh | GITHUB_TOKEN= GH_TOKEN= sh \
		|| GITHUB_TOKEN= GH_TOKEN= curl -fsSL "https://raw.githubusercontent.com/rtk-ai/rtk/refs/heads/master/install.sh" | GITHUB_TOKEN= GH_TOKEN= RTK_VERSION=$(RTK_VERSION) sh \
		|| warn "rtk install failed, skipping"; \
	fi
	command -v rtk > /dev/null 2>&1 && rtk init -g --auto-patch || true

setup_npm_tools:  ## Setup npm-based dev tools (markdownlint, jscpd) locally
	$(_src_colors)
	info "Setting up npm dev tools (local)..."
	npm install --save-dev markdownlint-cli jscpd \
		|| (warn "latest npm install failed, trying pinned versions..." && \
			npm install --save-dev markdownlint-cli@$(MARKDOWNLINT_VERSION) jscpd@$(JSCPD_VERSION)) \
		|| warn "npm tools install failed, skipping"
	npx markdownlint --version > /dev/null 2>&1 && success "markdownlint version: $$(npx markdownlint --version)" || true
	npx jscpd --version > /dev/null 2>&1 && success "jscpd version: $$(npx jscpd --version)" || true

setup_lychee:  ## Install lychee link checker (Rust binary) to ~/.local/bin, no sudo
	# Release tarballs wrap the binary in a top-level dir (lychee-<target>/lychee),
	# so extract to a tmpdir and install the binary from there.
	$(_src_colors)
	if command -v lychee > /dev/null 2>&1; then info "lychee already installed: $$(lychee --version)"; \
	else \
		info "Installing lychee to $(LYCHEE_BIN_DIR) (trying latest, fallback to v$(LYCHEE_VERSION))..."; \
		tmp=$$(mktemp -d); \
		{ curl -sSfL "https://github.com/lycheeverse/lychee/releases/latest/download/lychee-$(LYCHEE_TARGET).tar.gz" | tar xz -C "$$tmp" \
			|| curl -sSfL "https://github.com/lycheeverse/lychee/releases/download/lychee-v$(LYCHEE_VERSION)/lychee-$(LYCHEE_TARGET).tar.gz" | tar xz -C "$$tmp"; } \
		&& bin=$$(find "$$tmp" -type f -name lychee -print -quit) && [[ -n "$$bin" ]] \
		&& mkdir -p "$(LYCHEE_BIN_DIR)" && install -m 755 "$$bin" "$(LYCHEE_BIN_DIR)/lychee" \
		|| warn "lychee install failed, skipping"; \
		rm -rf "$$tmp"; \
	fi
	if command -v lychee > /dev/null 2>&1; then success "lychee version: $$(lychee --version)"; \
	elif [[ -x "$(LYCHEE_BIN_DIR)/lychee" ]]; then \
		success "lychee version: $$("$(LYCHEE_BIN_DIR)/lychee" --version)"; \
		warn "$(LYCHEE_BIN_DIR) is not on PATH"; \
	fi


setup_repos:  ## Run each repo's `make setup` (devcontainer.json commands as fallback)
	# In a multi-root workspace only the host container's devcontainer lifecycle
	# runs. This recipe runs each repo's setup inside the host container:
	# `make -C <repo> setup` when the repo's Makefile has a `setup` target, else
	# (transition, #116) the onCreateCommand and postCreateCommand from its
	# .devcontainer/devcontainer.json. A repo with neither gets a warning.
	# Failures are non-fatal. The child is plain `make`, not the MAKE variable:
	# make runs any recipe line that references MAKE even under `-n`, and with
	# .ONESHELL that would run this whole loop, devcontainer commands included,
	# on a dry run. (Comment lines here are part of the recipe, so they count too.)
	$(_src_colors)
	source scripts/load-workspace-repos.sh
	for repo in "$${REPOS[@]:1}"; do \
		name=$$(basename "$$repo"); \
		if [[ ! -d "$$repo" ]]; then warn "$$name: not cloned, skipping"; continue; fi; \
		if grep -qE '^setup[[:space:]]*:([^=]|$$)' "$$repo/Makefile" 2>/dev/null; then \
			info "$$name: running make setup..."; \
			make --no-print-directory -C "$$repo" setup \
				&& success "$$name: setup complete" \
				|| warn "$$name: setup failed, continuing"; \
			continue; \
		fi; \
		dc="$$repo/.devcontainer/devcontainer.json"; \
		if [[ ! -f "$$dc" ]]; then warn "$$name: no setup entry point (no make setup target, no devcontainer.json)"; continue; fi; \
		oncreate=$$(jq -r '.onCreateCommand // empty' "$$dc" 2>/dev/null); \
		postcreate=$$(jq -r '.postCreateCommand // empty' "$$dc" 2>/dev/null); \
		if [[ -z "$$oncreate" && -z "$$postcreate" ]]; then \
			warn "$$name: no setup entry point (no make setup target; devcontainer.json has no setup commands)"; continue; \
		fi; \
		info "$$name: no make setup target, running devcontainer setup..."; \
		(cd "$$repo" && \
			{ [[ -z "$$oncreate" ]] || eval "$$oncreate"; } && \
			{ [[ -z "$$postcreate" ]] || eval "$$postcreate"; } && \
			success "$$name: setup complete" \
		) || warn "$$name: setup failed, continuing"; \
	done


# MARK: VSCODE


start_workspace:  ## Open workspace in current VS Code window (manual use only)
	$(_src_colors)
	if command -v code > /dev/null 2>&1; then code -r workspace.code-workspace && success "Workspace opened"; \
	else warn "code CLI not available"; fi

clone_repos:  ## Clone all managed repos from config/repos.conf
	$(_src_colors)
	info "Cloning repos..."
	bash scripts/clone-repos.sh

generate_tasks:  ## Generate workspace.code-workspace from config/repos.conf
	$(_src_colors)
	info "Generating vscode tasks..."
	bash scripts/generate-tasks.sh


# MARK: CONTRIB


contrib_setup:  ## Clone the managed repos (no fork step; forking is out of scope)
	$(_src_colors)
	info "Cloning managed repos (does not fork or add an upstream remote)..."
	bash scripts/clone-repos.sh
	success "Contribution repos ready"

contrib_status:  ## Show contribution dashboard (forks, branches, PRs)
	$(_src_colors)
	bash scripts/contrib-status.sh

contrib_cleanup:  ## Prune worktrees and stale contribution branches
	$(_src_colors)
	source scripts/load-workspace-repos.sh
	for i in $${!GH_REPOS[@]}; do \
		[[ "$${FORK_FLAGS[$$i]:-}" != "fork" ]] && continue; \
		path="$${REPOS[$$((i+1))]}"; \
		[[ -d "$$path/.git" ]] || continue; \
		name="$${REPO_NAMES[$$((i+1))]}"; \
		info "$$name: pruning worktrees..."; \
		git -C "$$path" worktree prune 2>/dev/null || true; \
		wt_dir="$${path}-worktrees"; \
		if [[ -d "$$wt_dir" ]] && [[ -z "$$(ls -A "$$wt_dir" 2>/dev/null)" ]]; then \
			rmdir "$$wt_dir" 2>/dev/null || true; \
		fi; \
	done
	success "Cleanup complete"


# MARK: ESTATE


estate_status:  ## Read-only GitHub estate sweep, public repos (scripts/estate-status.sh --help for scope/owner)
	$(_src_colors)
	bash scripts/estate-status.sh


# MARK: HELP


help:  ## Show available recipes grouped by section
	echo "Usage: make [recipe]"
	echo ""
	awk '/^# MARK:/ { \
		section = substr($$0, index($$0, ":")+2); \
		printf "\n\033[1m%s\033[0m\n", section \
	} \
	/^[a-zA-Z0-9_-]+:.*?##/ { \
		helpMessage = match($$0, /## (.*)/); \
		if (helpMessage) { \
			recipe = $$1; \
			sub(/:/, "", recipe); \
			printf "  \033[36m%-22s\033[0m %s\n", recipe, substr($$0, RSTART + 3, RLENGTH) \
		} \
	}' $(MAKEFILE_LIST)