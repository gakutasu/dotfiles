#!/bin/sh
# Claude handoff: the daemon that labels GitHub notifications and opens draft
# sessions (claude-handoff-open), the notifier (claude-handoff-notify), the
# ntfy topic, and Tampermonkey for the userscript. Safe to re-run. sudo is
# used only when tmux is missing or Chrome has neither Tampermonkey nor its
# install policy file.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

UNIT_SRC="$DOTFILES_DIR/.config/systemd/user"
UNIT_DEST="$HOME/.config/systemd/user"
TOPIC_FILE="$HOME/.config/claude-handoff/ntfy-topic"
PORT=47613
TAMPERMONKEY_ID=dhdgffkkebhmkfjojejmpbldmpobfkfo
CHROME_POLICY_DIR=/usr/share/google-chrome/extensions
CHROME_POLICY='{ "external_update_url": "https://clients2.google.com/service/update2/crx" }'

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

ensure_topic() {
    section "ntfy topic"
    if [ -s "$TOPIC_FILE" ]; then
        log_ok "$TOPIC_FILE (exists)"
        return
    fi
    mkdir -p "$(dirname "$TOPIC_FILE")"
    chmod 700 "$(dirname "$TOPIC_FILE")"
    (umask 077 && python3 -c 'import secrets; print("ch-" + secrets.token_urlsafe(18))' >"$TOPIC_FILE")
    log_ok "created $TOPIC_FILE"
    echo "  Subscribe to this topic in the ntfy app (server ntfy.sh): $(cat "$TOPIC_FILE")"
    echo "  To share one topic between PCs, copy the file from the other PC instead."
}

enable_units() {
    section "Enabling the Claude handoff daemon"
    for unit in claude-handoff-open.service; do
        if systemctl --user enable --now "$unit" >/dev/null 2>&1; then
            log_ok "enabled $unit"
        else
            log_warn "failed to enable $unit"
        fi
    done
    # Pick up script changes on re-runs.
    systemctl --user try-restart claude-handoff-open.service || true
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

show_userscript_steps() {
    section "Userscript (manual, once per Chrome profile)"
    echo "  1. Restart Chrome and enable Tampermonkey if Chrome asks"
    echo "  2. chrome://extensions > Tampermonkey > Details: turn on 'Allow User Scripts'"
    echo "  3. Open http://127.0.0.1:$PORT/claude-handoff-open.user.js and press Install"
    echo "  Tampermonkey then updates it from the same URL."
}

main() {
    install_tmux
    link_files
    ensure_topic
    enable_units
    ensure_tampermonkey
    show_userscript_steps
}

main "$@"
