#!/bin/sh
# Claude handoff: the daemon that labels GitHub notifications and opens draft
# sessions (claude-handoff-open), the notifier (claude-handoff-notify), the
# ntfy topic, Tampermonkey and the userscript in it. Safe to re-run. sudo is
# used only when tmux is missing, Chrome has neither Tampermonkey nor its
# install policy file, or the policy that imports the userscript is missing.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

UNIT_SRC="$DOTFILES_DIR/.config/systemd/user"
UNIT_DEST="$HOME/.config/systemd/user"
TOPIC_FILE="$HOME/.config/claude-handoff/ntfy-topic"
TAMPERMONKEY_ID=dhdgffkkebhmkfjojejmpbldmpobfkfo
CHROME_POLICY_DIR=/usr/share/google-chrome/extensions
CHROME_POLICY='{ "external_update_url": "https://clients2.google.com/service/update2/crx" }'
IMPORT_POLICY=/etc/opt/chrome/policies/managed/claude-handoff.json

install_tmux() {
    section "tmux"
    if [ -n "$(pkg_version tmux)" ]; then
        log_ok "tmux (installed)"
    else
        ensure_apt_packages tmux
    fi
}

link_files() {
    section "Linking Claude handoff scripts and units"
    mkdir -p "$HOME/.local/bin" "$UNIT_DEST"
    for name in claude-handoff-open claude-handoff-notify; do
        link "$DOTFILES_DIR/.local/bin/$name" "$HOME/.local/bin/$name"
    done
    for unit in claude-handoff-open.service; do
        link "$UNIT_SRC/$unit" "$UNIT_DEST/$unit"
    done
    systemctl --user daemon-reload
}

# Problems that make the module fail at the end; the rest still runs.
PROBLEMS=""
problem() {
    log_warn "$1"
    PROBLEMS="$PROBLEMS
  - $1"
}

ensure_topic() {
    section "ntfy topic"
    dir="$(dirname "$TOPIC_FILE")"
    mkdir -p "$dir"
    chmod 700 "$dir"
    if [ -s "$TOPIC_FILE" ]; then
        chmod 600 "$TOPIC_FILE"
        log_ok "$TOPIC_FILE (exists)"
        return
    fi
    (umask 077 && python3 -c 'import secrets; print("ch-" + secrets.token_urlsafe(18))' >"$TOPIC_FILE")
    chmod 600 "$TOPIC_FILE"
    log_ok "created $TOPIC_FILE"
    # The topic is a secret: show where it is, not what it is.
    echo "  Subscribe to the topic in this file in the ntfy app (server ntfy.sh): $TOPIC_FILE"
    echo "  To share one topic between PCs, copy the file from the other PC instead."
}

enable_units() {
    section "Enabling the Claude handoff daemon"
    for unit in claude-handoff-open.service; do
        if systemctl --user enable --now "$unit" >/dev/null 2>&1; then
            log_ok "enabled $unit"
        else
            problem "failed to enable $unit"
        fi
        # Pick up script changes on re-runs.
        systemctl --user try-restart "$unit" >/dev/null 2>&1 || problem "failed to restart $unit"
        if systemctl --user is-active --quiet "$unit"; then
            log_ok "$unit is active"
        else
            problem "$unit is not active (journalctl --user -u $unit)"
        fi
    done
}

check_commands() {
    section "Commands the handoff sessions need"
    for cmd in claude gh code tmux python3; do
        if command -v "$cmd" >/dev/null 2>&1; then
            log_ok "$cmd"
        else
            problem "$cmd is not on PATH"
        fi
    done
}

ensure_tampermonkey() {
    section "Tampermonkey for Chrome"
    if ! command -v google-chrome >/dev/null 2>&1; then
        log_skip "google-chrome is not installed"
        return
    fi
    if ls -d "$HOME"/.config/google-chrome/*/Extensions/"$TAMPERMONKEY_ID" >/dev/null 2>&1; then
        log_ok "Tampermonkey (installed)"
        return
    fi
    policy="$CHROME_POLICY_DIR/$TAMPERMONKEY_ID.json"
    if [ "$(cat "$policy" 2>/dev/null)" = "$CHROME_POLICY" ]; then
        log_ok "$policy (exists)"
    else
        # Chrome offers to enable the extension the next time it starts.
        sudo mkdir -p "$CHROME_POLICY_DIR"
        echo "$CHROME_POLICY" | sudo tee "$policy" >/dev/null
        log_ok "wrote $policy"
    fi
}

# Chrome has Tampermonkey import the userscript, which loads its code from the
# daemon on every page. Chrome shows "Managed by your organization" because of the policy.
ensure_userscript() {
    section "Userscript in Tampermonkey"
    command -v google-chrome >/dev/null 2>&1 || return 0
    if ! wanted="$(python3 "$DOTFILES_DIR/lib/tampermonkey.py" policy)"; then
        problem "could not make the Chrome policy for the userscript"
        return
    fi
    if [ "$(cat "$IMPORT_POLICY" 2>/dev/null)" = "$wanted" ]; then
        log_ok "$IMPORT_POLICY (exists)"
    else
        sudo mkdir -p "$(dirname "$IMPORT_POLICY")"
        echo "$wanted" | sudo tee "$IMPORT_POLICY" >/dev/null
        log_ok "wrote $IMPORT_POLICY"
    fi
    if ! ls -d "$HOME"/.config/google-chrome/*/Extensions/"$TAMPERMONKEY_ID" >/dev/null 2>&1; then
        problem "restart Chrome, enable Tampermonkey when it asks, then run: sh setup.sh claude-handoff"
    elif ! off="$(python3 "$DOTFILES_DIR/lib/tampermonkey.py" toggle)"; then
        # Chrome has no policy for this switch.
        problem "chrome://extensions > Tampermonkey > Details: turn on 'Allow User Scripts' (profile: $off)"
    fi
}

main() {
    install_tmux
    link_files
    ensure_topic
    enable_units
    ensure_tampermonkey
    ensure_userscript
    check_commands
    if [ -n "$PROBLEMS" ]; then
        section "Claude handoff is not ready"
        echo "$PROBLEMS" | sed '/^$/d'
        exit 1
    fi
}

main "$@"
