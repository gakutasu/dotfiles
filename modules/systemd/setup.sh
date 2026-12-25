#!/bin/sh
# systemd user units: link the units under .config/systemd/user/ and the
# scripts they run under .local/bin/, then enable timers and path units.
# Any *.service/*.timer/*.path added there is picked up automatically; timers
# and path units are enabled, plain services are only linked. Safe to re-run.
# Path units with PathChanged= only fire on later changes, so the vscode-pets
# patch is also applied once here for extensions installed before this runs.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

UNIT_SRC="$DOTFILES_DIR/.config/systemd/user"
UNIT_DEST="$HOME/.config/systemd/user"

link_scripts() {
    section "Linking unit scripts"
    mkdir -p "$HOME/.local/bin"
    for script in "$DOTFILES_DIR/.local/bin"/*; do
        [ -f "$script" ] || continue
        link "$script" "$HOME/.local/bin/$(basename "$script")"
    done
}

link_units() {
    section "Linking systemd user units"
    mkdir -p "$UNIT_DEST"
    for unit in "$UNIT_SRC"/*.service "$UNIT_SRC"/*.timer "$UNIT_SRC"/*.path; do
        [ -f "$unit" ] || continue
        link "$unit" "$UNIT_DEST/$(basename "$unit")"
    done
    systemctl --user daemon-reload
}

# Editors and the many Claude Code sessions use up the default 65536 watches,
# and a path unit that cannot get one fails for good.
raise_inotify_watches() {
    section "Raising the inotify watch limit (requires sudo)"
    src="$DOTFILES_DIR/etc/sysctl.d/60-inotify-watches.conf"
    dest="/etc/sysctl.d/60-inotify-watches.conf"
    if cmp -s "$src" "$dest"; then
        log_ok "$dest (up to date)"
        return
    fi
    # Copied, not linked, so that only root can change a kernel setting.
    if sudo install -m 644 "$src" "$dest" && sudo sysctl -q -p "$dest"; then
        log_ok "$dest installed"
    else
        log_warn "the inotify limit stays at $(sysctl -n fs.inotify.max_user_watches)"
    fi
}

# Laptops only: a PC without a lid does not suspend here.
install_sleep_settings() {
    section "Installing lid and sleep settings (requires sudo)"
    if [ ! -d /proc/acpi/button/lid ]; then
        log_ok "no lid; skipped"
        return
    fi
    lid="systemd/logind.conf.d/50-lid.conf"
    sshfs="systemd/system/sshfs-stop-before-sleep.service"
    if cmp -s "$DOTFILES_DIR/etc/$lid" "/etc/$lid" && cmp -s "$DOTFILES_DIR/etc/$sshfs" "/etc/$sshfs" &&
        systemctl is-enabled --quiet sshfs-stop-before-sleep.service; then
        log_ok "lid and sleep settings (up to date)"
        return
    fi
    # Reload, not restart: restarting logind can end the desktop session.
    if sudo install -D -m 644 "$DOTFILES_DIR/etc/$lid" "/etc/$lid" &&
        sudo install -D -m 644 "$DOTFILES_DIR/etc/$sshfs" "/etc/$sshfs" &&
        sudo systemctl daemon-reload &&
        sudo systemctl enable --quiet sshfs-stop-before-sleep.service &&
        sudo systemctl reload systemd-logind; then
        log_ok "lid and sleep settings installed"
    else
        log_warn "lid and sleep settings not installed"
    fi
}

enable_units() {
    section "Enabling timers and path units"
    for unit in "$UNIT_SRC"/*.timer "$UNIT_SRC"/*.path; do
        [ -f "$unit" ] || continue
        name="$(basename "$unit")"
        if systemctl --user enable --now "$name"; then
            log_ok "enabled $name"
        else
            log_warn "failed to enable $name"
        fi
    done
}

apply_vscode_pets_patch() {
    section "Applying vscode-pets defaults patch"
    if "$DOTFILES_DIR/.local/bin/vscode-pets-default-patch.sh"; then
        log_ok "vscode-pets defaults patch"
    else
        log_warn "vscode-pets defaults patch failed"
    fi
}

main() {
    link_scripts
    link_units
    raise_inotify_watches
    install_sleep_settings
    enable_units
    apply_vscode_pets_patch
}

main "$@"
