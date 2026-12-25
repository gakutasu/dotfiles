#!/bin/sh
# Claude Code: install the native CLI, link .claude/ into ~/.claude/, clone the
# memory repo, move per-folder history and memory into the shared project
# folder, then register the marketplaces and install the plugins declared in
# settings.json.
# Claude Code records enabledPlugins / extraKnownMarketplaces in settings.json
# but does not install them on a new machine by itself, so without this step
# the plugins are enabled yet silently missing. Safe to re-run; re-running
# updates the CLI, the marketplaces and the installed plugins.
#
#   sh modules/claude/setup.sh login   # only the CLI and its login

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

CLAUDE_DOTFILES_DIR="$DOTFILES_DIR/.claude"
CLAUDE_HOME="$HOME/.claude"
SETTINGS="$CLAUDE_DOTFILES_DIR/settings.json"
MEMORY_REPO_URL="${AI_MEMORY_REPO_URL:-git@github.com:gakutasu/ai-memory.git}"
MEMORY_REPO_DIR="${AI_MEMORY_REPO:-$HOME/ai-memory}"

# Native installer: ~/.local/bin/claude -> ~/.local/share/claude/versions/*.
# It auto-updates in the background; `claude update` forces a check now.
install_claude() {
    section "Installing Claude Code"
    ensure_local_bin_in_path
    if command -v claude >/dev/null 2>&1; then
        if out="$(claude update 2>&1)"; then
            log_cli_result "$out"
        else
            log_cli_failure "claude update" "$out"
        fi
        log_ok "$(claude --version)"
        return
    fi
    ensure_apt_packages curl
    curl -fsSL https://claude.ai/install.sh | bash
    log_ok "$(claude --version)"
}

login() {
    section "Claude Code login"
    if claude auth status >/dev/null 2>&1; then
        log_ok "logged in"
    elif ! can_ask || ! claude auth login; then
        request_todo "Claude Code にログインする: claude auth login"
    fi
}

link_configs() {
    section "Linking Claude Code config"
    mkdir -p "$CLAUDE_HOME"
    for item in CLAUDE.md settings.json skills rules agents hooks; do
        link "$CLAUDE_DOTFILES_DIR/$item" "$CLAUDE_HOME/$item"
    done
    mkdir -p "$HOME/.local/bin"
    link "$DOTFILES_DIR/.local/bin/claude-root-run" "$HOME/.local/bin/claude-root-run"
    # Read at login, so it takes effect from the next session.
    mkdir -p "$HOME/.config/environment.d"
    link "$DOTFILES_DIR/.config/environment.d/claude.conf" "$HOME/.config/environment.d/claude.conf"
}

# Memory and handoff notes shared between machines; the memory_sync.py hooks do
# nothing until this clone exists. Claude Code may have created the folder
# first (autoMemoryDirectory points into it), so its contents are set aside
# and the files the clone lacks are put back. A failed clone (a new machine
# whose SSH key GitHub does not know yet) only warns.
setup_memory_repo() {
    section "Cloning the Claude Code memory repo"
    if [ -e "$MEMORY_REPO_DIR/.git" ]; then
        log_ok "$MEMORY_REPO_DIR (already cloned)"
        return 0
    fi
    aside=
    if [ -d "$MEMORY_REPO_DIR" ] && [ -n "$(ls -A "$MEMORY_REPO_DIR")" ]; then
        aside="$MEMORY_REPO_DIR.pre-clone.$(date +%Y%m%d-%H%M%S)"
        log_move "existing $MEMORY_REPO_DIR => $aside"
        mv "$MEMORY_REPO_DIR" "$aside"
    fi
    # BatchMode: fail rather than wait for a passphrase in an unattended run.
    if [ -n "${DOTFILES_UNATTENDED:-}" ]; then
        GIT_SSH_COMMAND="ssh -o BatchMode=yes"
        export GIT_SSH_COMMAND
    fi
    if ! out="$(git clone --quiet "$MEMORY_REPO_URL" "$MEMORY_REPO_DIR" 2>&1)"; then
        log_cli_failure "git clone $MEMORY_REPO_URL" "$out"
        request_todo "メモリの共有を始める(SSH 鍵を GitHub に登録してから): sh ~/dotfiles/setup.sh claude"
        if [ -n "$aside" ]; then
            rmdir "$MEMORY_REPO_DIR" 2>/dev/null || true
            if [ -e "$MEMORY_REPO_DIR" ]; then
                log_warn "$MEMORY_REPO_DIR is in the way, its contents stay in $aside"
            else
                mv "$aside" "$MEMORY_REPO_DIR"
                log_move "$aside => $MEMORY_REPO_DIR (put back)"
            fi
        fi
        return 0
    fi
    log_ok "cloned $MEMORY_REPO_URL to $MEMORY_REPO_DIR"
    [ -n "$aside" ] || return 0
    restored=0
    differ=0
    list="$(cd "$aside" && find . ! -type d)"
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        f="${f#./}"
        if [ -e "$MEMORY_REPO_DIR/$f" ] || [ -L "$MEMORY_REPO_DIR/$f" ]; then
            cmp -s "$aside/$f" "$MEMORY_REPO_DIR/$f" || differ=$((differ + 1))
        elif mkdir -p "$(dirname "$MEMORY_REPO_DIR/$f")" 2>/dev/null && cp -pP "$aside/$f" "$MEMORY_REPO_DIR/$f"; then
            restored=$((restored + 1))
        else
            differ=$((differ + 1))
        fi
    done <<EOF
$list
EOF
    log_ok "put back $restored files that the clone lacks; the old folder stays at $aside"
    if [ "$differ" -gt 0 ]; then
        log_warn "$differ files of $aside differ from the clone and were not put back"
    fi
}

# claude.conf moves every session into one project folder. History and memory
# written before that stay in the per-folder ones, out of sight. This copies
# the config and asks for a reboot if claude.conf is not in effect yet; the
# SessionStart hook in settings.json moves the rest when a Claude Code that
# uses the shared folder starts.
migrate_history() {
    section "Preparing the shared Claude Code history"
    status=0
    out="$("$CLAUDE_DOTFILES_DIR/hooks/migrate_history.sh")" || status=$?
    printf '%s\n' "$out" | log_events
    return "$status"
}

# One "name<TAB>source" line per extraKnownMarketplaces entry, where source is
# what `claude plugin marketplace add` accepts (owner/repo, git URL, or path).
marketplace_sources() {
    python3 - "$SETTINGS" <<'PY'
import json, sys
settings = json.load(open(sys.argv[1]))
for name, entry in settings.get("extraKnownMarketplaces", {}).items():
    src = entry.get("source", {})
    arg = {"github": "repo", "git": "url", "url": "url", "directory": "path"}.get(src.get("source"))
    if arg and src.get(arg):
        print(f"{name}\t{src[arg]}")
PY
}

# One "plugin@marketplace" line per enabled plugin.
enabled_plugins() {
    python3 - "$SETTINGS" <<'PY'
import json, sys
settings = json.load(open(sys.argv[1]))
for name, enabled in settings.get("enabledPlugins", {}).items():
    if enabled:
        print(name)
PY
}

# One "plugin@marketplace" line per plugin installed at user scope.
installed_plugins() {
    claude plugin list --json 2>/dev/null | python3 -c '
import json, sys
for plugin in json.load(sys.stdin):
    if plugin.get("scope") == "user":
        print(plugin["id"])
'
}

# Log the last line of CLI output, minus its "Doing X..." progress prefix.
log_cli_result() {
    log_ok "$(printf '%s\n' "$1" | tail -n 1 | sed 's/^.*…//; s/^.*\.\.\.//')"
}

log_cli_failure() {
    log_warn "$1"
    printf '%s\n' "$2" | sed 's/^/      /'
}

add_marketplaces() {
    section "Registering plugin marketplaces"
    tab="$(printf '\t')"
    marketplace_sources | while IFS="$tab" read -r name source; do
        if out="$(claude plugin marketplace add "$source" 2>&1)"; then
            log_cli_result "$out"
        else
            log_cli_failure "marketplace $name ($source)" "$out"
        fi
    done
}

update_marketplaces() {
    section "Updating plugin marketplaces"
    if out="$(claude plugin marketplace update 2>&1)"; then
        log_cli_result "$out"
    else
        log_cli_failure "marketplace update" "$out"
    fi
}

install_plugins() {
    section "Installing or updating enabled plugins"
    installed="$(installed_plugins || true)"
    for plugin in $(enabled_plugins); do
        if printf '%s\n' "$installed" | grep -qxF "$plugin"; then
            action=update
        else
            action=install
        fi
        if out="$(claude plugin "$action" --scope user "$plugin" 2>&1)"; then
            log_cli_result "$out"
        else
            log_cli_failure "plugin $action $plugin" "$out"
        fi
    done
    log_ok "restart Claude Code (or run /reload-plugins) to load new or updated plugins"
}

# Managed settings outrank ~/.claude/settings.json, which the model picker in
# VS Code rewrites. A model set here is a default: /model still switches a
# session. Copied rather than linked so that only root can change it.
install_managed_settings() {
    section "Installing Claude Code managed settings (requires sudo)"
    src="$DOTFILES_DIR/etc/claude-code/managed-settings.d/50-defaults.json"
    dest="/etc/claude-code/managed-settings.d/50-defaults.json"
    if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
        log_ok "$dest (up to date)"
        return
    fi
    sudo install -d -m 755 /etc/claude-code/managed-settings.d
    sudo install -m 644 "$src" "$dest"
    log_ok "$dest installed"
}

main() {
    install_claude
    login
    [ "${1:-}" != login ] || return 0
    link_configs
    install_managed_settings
    setup_memory_repo
    migrate_history
    add_marketplaces
    update_marketplaces
    install_plugins
}

# Lets a test source this file and call one function.
[ -n "${CLAUDE_SH_NO_MAIN:-}" ] || main "$@"
