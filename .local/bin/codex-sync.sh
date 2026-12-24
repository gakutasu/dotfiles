#!/bin/sh
# Mirror the Claude Code setup into Codex after a skill, hook or plugin
# changed. Notifies only about what is left to do by hand (approving hooks).
# Invoked by codex-sync.path (systemd user unit).
set -eu

PATH="$HOME/.local/bin:$PATH"
command -v codex >/dev/null 2>&1 || exit 0

out="$(python3 "$HOME/dotfiles/lib/codex_sync.py" "$HOME/dotfiles" --quick)"
printf '%s\n' "$out" | grep -vE '^(ok|skip)' || true
todo="$(printf '%s\n' "$out" | sed -n 's/^todo\t//p')"
[ -z "$todo" ] || notify-send "Codex に設定を反映しました" "$todo"
