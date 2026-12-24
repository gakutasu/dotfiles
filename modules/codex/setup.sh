#!/bin/sh
# Codex CLI: install the standalone binary (no Node.js needed) and mirror the
# Claude Code setup into it, one way (Claude -> Codex). ~/.codex/AGENTS.md links
# to the shared CLAUDE.md; lib/codex_sync.py regenerates skills, hooks,
# permission rules and native plugins from the current Claude state. Run after
# the claude module, whose installed plugins it reads. Safe to re-run;
# re-running updates the CLI and picks up skills, hooks or plugins added to
# Claude Code since the last run.
#
#   sh modules/codex/setup.sh login   # only the CLI and its login

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

CODEX_HOME="$HOME/.codex"

# Installs to ~/.local/bin/codex. The installer runs on every pass: it skips
# the download when the latest release is already in place and switches to the
# new release otherwise, so re-running also updates.
install_codex() {
    section "Installing Codex CLI"
    ensure_local_bin_in_path
    command -v curl >/dev/null 2>&1 || ensure_apt_packages curl
    before="$(codex --version 2>/dev/null || true)"
    # CODEX_NON_INTERACTIVE skips prompts. ~/.local/bin is already on PATH, so
    # the installer does not write a PATH block into ~/.bashrc.
    curl -fsSL https://chatgpt.com/codex/install.sh | CODEX_NON_INTERACTIVE=1 sh
    after="$(codex --version)"
    if [ "$before" = "$after" ]; then
        log_ok "$after (already newest)"
    else
        log_ok "$after${before:+ (was $before)}"
    fi
}

link_configs() {
    section "Linking Codex config"
    mkdir -p "$CODEX_HOME"
    link "$DOTFILES_DIR/.claude/CLAUDE.md" "$CODEX_HOME/AGENTS.md"
}

sync_from_claude() {
    section "Syncing Claude Code skills, hooks, rules and plugins"
    status=0
    out="$(python3 "$DOTFILES_DIR/lib/codex_sync.py" "$DOTFILES_DIR")" || status=$?
    printf '%s\n' "$out" | log_events
    return "$status"
}

login() {
    section "Codex login"
    # `codex login status` reports on stderr and exits non-zero when logged out.
    if status="$(codex login status 2>&1)"; then
        log_ok "$status"
    elif ! can_ask || ! codex login; then
        request_todo "Codex にログインする: codex login"
    fi
}

install_bwrap_profile() {
    section "Installing the AppArmor profile for bwrap (requires sudo)"
    src="$DOTFILES_DIR/etc/apparmor.d/bwrap"
    dest="/etc/apparmor.d/bwrap"
    if [ ! -x /usr/bin/bwrap ] || [ ! -d /etc/apparmor.d ]; then
        log_ok "no /usr/bin/bwrap or AppArmor; skipped"
        return
    fi
    if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
        log_ok "$dest (up to date)"
        return
    fi
    sudo install -m 644 "$src" "$dest"
    sudo apparmor_parser -r "$dest"
    log_ok "$dest installed and loaded"
}

main() {
    install_codex
    login
    [ "${1:-}" != login ] || return 0
    install_bwrap_profile
    link_configs
    sync_from_claude
}

main "$@"
