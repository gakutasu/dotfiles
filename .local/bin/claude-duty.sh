#!/bin/sh
# Keep one Claude Code duty session running; start it again if it exits.
# Started inside tmux by claude-duty.service. The session keeps its state in
# files (see .claude/skills/duty), so a fresh start picks up where it left off.
set -u

export LANG="${LANG:-C.UTF-8}"
export PATH="$HOME/.local/bin:$PATH"
cd "$HOME/dotfiles" || exit 1

while :; do
    claude --model sonnet --permission-mode auto --name duty "/duty"
    sleep 120
done
