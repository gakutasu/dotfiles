#!/bin/sh
# WirePlumber rules linked from this repo. The internal mic of ga403wr is kept
# open, because its codec clips the first second after every wake-up; the rule
# matches that node by name, so it does nothing on other machines. Safe to re-run.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

RULE="51-internal-mic-no-suspend.lua"
SRC="$DOTFILES_DIR/.config/wireplumber/main.lua.d/$RULE"
DEST="$HOME/.config/wireplumber/main.lua.d/$RULE"

# WirePlumber 0.5 dropped the lua config; the rule must be rewritten as .conf.
check_version() {
    command -v wireplumber >/dev/null 2>&1 || { log_skip "wireplumber not installed"; return 1; }
    version="$(wireplumber --version 2>/dev/null | sed -n 's/.*libwireplumber \([0-9.]*\).*/\1/p')"
    case "$version" in
        0.4.*) return 0 ;;
        *) log_warn "wireplumber $version does not read main.lua.d; rewrite $RULE as wireplumber.conf.d"; return 1 ;;
    esac
}

link_rule() {
    section "Linking WirePlumber rules"
    mkdir -p "$(dirname "$DEST")"
    changed=1
    [ -L "$DEST" ] && [ "$(readlink "$DEST")" = "$SRC" ] && changed=0
    link "$SRC" "$DEST"
    if [ "$changed" = 1 ] && systemctl --user is-active --quiet wireplumber 2>/dev/null; then
        systemctl --user restart wireplumber && log_ok "wireplumber restarted"
    fi
}

main() {
    check_version || return 0
    link_rule
}

main "$@"
