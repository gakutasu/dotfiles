#!/bin/sh
# Entry point: link home dotfiles, then run the setup modules under modules/.
# Every module is standalone (sh modules/<name>/setup.sh) and safe to re-run.
#
#   sh setup.sh              # run everything
#   sh setup.sh claude codex # run only the named modules

DOTFILES_DIR="$(cd "$(dirname "$0")" && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

# Modules do not depend on each other at setup time; the order only follows
# runtime needs: the systemd relink unit guards ~/.claude/settings.json before
# claude links it, plugin hooks run node, and the Claude Code codex plugin
# calls the codex binary. solidcraft comes last: it registers its MCP server
# with the claude and codex CLIs.
DEFAULT_MODULES="rtc grub network git cli-tools terminator chrome vscode slack gitkraken vlc simplescreenrecorder steam ros2 japanese audio systemd nodejs claude claude-handoff codex solidcraft"
# Modules with a "login" step, which holds everything they ask for.
LOGIN_MODULES="git claude codex"

symlink_dotfiles() {
    section "Linking home dotfiles"
    for fname in .bashrc .gitconfig cyclonedds.xml ros2_alias.sh; do
        link "$DOTFILES_DIR/$fname" "$HOME/$fname"
    done
}

# Everything that needs someone at the terminal happens here, before the long
# installs. A failed login only warns: the module lists it again at the end.
ask_first() {
    [ -t 0 ] || return 0
    if may_need_sudo "$@"; then
        section "最初にまとめて入力してください(パスワード、ログイン)"
        if ! sudo -v; then
            if [ "$ALL_MODULES" = yes ]; then
                log_warn "sudo が使えないので中止しました"
                exit 1
            fi
            log_warn "sudo なしで続けます"
        fi
        keep_sudo_alive
    fi
    # Ctrl-C reaches this shell too; with a handler it only ends the login.
    trap : INT
    for name in "$@"; do
        case " $LOGIN_MODULES " in
            *" $name "*) sh "$DOTFILES_DIR/modules/$name/setup.sh" login || log_warn "$name: ログインを終えられませんでした" ;;
        esac
    done
    trap - INT
    [ "$ALL_MODULES" = yes ] && section "入力はここまでです。あとは最後まで自動で進みます"
    return 0
}

# "." and ".." would find this very script.
is_module() {
    [ "${1#.}" = "$1" ] && [ -f "$DOTFILES_DIR/modules/$1/setup.sh" ]
}

may_need_sudo() {
    for name in "$@"; do
        is_module "$name" && grep -qE 'sudo |ensure_apt_packages|install_deb_from_url' "$DOTFILES_DIR/modules/$name/setup.sh" && return 0
    done
    return 1
}

# sudo forgets the password after 15 minutes, less than the installs take.
# Until a password was given once, -n makes this do nothing.
keep_sudo_alive() {
    while kill -0 "$$" 2>/dev/null; do
        sudo -n -v 2>/dev/null
        sleep 60
    done >/dev/null 2>&1 &
    SUDO_LOOP=$!
}

stop_sudo_loop() {
    [ -n "$SUDO_LOOP" ] || return 0
    kill "$SUDO_LOOP" 2>/dev/null
    SUDO_LOOP=
}

# Run each module in its own shell so one failure (e.g. no sudo, offline)
# does not stop the rest. Failed modules are listed at the end.
run_modules() {
    failed=""
    for name in "$@"; do
        if ! is_module "$name"; then
            log_warn "unknown module: $name"
            failed="$failed $name"
            continue
        fi
        DOTFILES_UNATTENDED=1 sh "$DOTFILES_DIR/modules/$name/setup.sh" || failed="$failed $name"
    done
    section "Done"
    if [ -n "$failed" ]; then
        log_warn "failed modules:$failed (retry with: sh setup.sh <name>)"
        return 1
    fi
}

show_todo() {
    [ -s "$DOTFILES_TODO_FILE" ] || return 0
    section "手作業が残っています"
    awk '!seen[$0]++ { print "- " $0 }' "$DOTFILES_TODO_FILE"
}

# Shown last so it is not lost in the module output. Asks only when someone is
# at the terminal, and never reboots without a yes.
offer_reboot() {
    [ -s "$DOTFILES_RELOGIN_FILE" ] || return 0
    reasons="$(sort -u "$DOTFILES_RELOGIN_FILE" | sed 's/^/- /')"
    section "再起動が必要です"
    echo "次の変更は、再起動の後に有効になります。"
    echo "$reasons"
    [ -t 0 ] || return 0
    answer=n
    if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
        if zenity --question --title="セットアップ完了" --width=480 \
            --text="次の変更は、再起動の後に有効になります。\n\n$reasons\n\n今すぐ再起動しますか？\n保存していない作業は失われます。" \
            --ok-label="今すぐ再起動" --cancel-label="あとで" --default-cancel 2>/dev/null; then
            answer=y
        fi
    else
        printf '今すぐ再起動しますか？ 保存していない作業は失われます。 [y/N] '
        read -r answer || answer=n
    fi
    case "$answer" in
        y | Y | yes) systemctl reboot || log_warn "再起動できませんでした。手動で再起動してください" ;;
        *) log_ok "あとで再起動してください" ;;
    esac
}

main() {
    DOTFILES_RELOGIN_FILE="$(mktemp)"
    DOTFILES_TODO_FILE="$(mktemp)"
    export DOTFILES_RELOGIN_FILE DOTFILES_TODO_FILE
    SUDO_LOOP=
    trap 'rm -f "$DOTFILES_RELOGIN_FILE" "$DOTFILES_TODO_FILE"; stop_sudo_loop' EXIT
    status=0
    ALL_MODULES=no
    if [ $# -eq 0 ]; then
        ALL_MODULES=yes
        # shellcheck disable=SC2086
        set -- $DEFAULT_MODULES
    fi
    # First, because the login steps read ~/.gitconfig.
    symlink_dotfiles
    ask_first "$@"
    run_modules "$@" || status=$?
    # Before the reboot question, which may wait for hours.
    stop_sudo_loop
    show_todo
    offer_reboot
    return "$status"
}

main "$@"
