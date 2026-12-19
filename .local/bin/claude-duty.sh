#!/bin/sh
# Keep one Claude Code duty session running; start it again if it exits.
# Started inside tmux by claude-duty.service. The session keeps its state in
# files (see .claude/skills/duty), so a fresh start picks up where it left off.
set -u

export LANG="${LANG:-C.UTF-8}"
export PATH="$HOME/.local/bin:$PATH"
# An unattended session must not hold Slack, mail or Drive tools.
export ENABLE_CLAUDEAI_MCP_SERVERS=false
# Keep bash_guard in night mode for the whole session; `: bash_guard night-off`
# is refused.
export BASH_GUARD_NIGHT=locked
# git must fail instead of waiting for a password nobody will type.
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes"

LOG="$HOME/.claude/duty/launcher.log"
mkdir -p "$(dirname "$LOG")"
cd "$HOME/dotfiles" || exit 1

delay=120
while :; do
    started=$(date +%s)
    echo "$(date '+%F %T') start" >>"$LOG"
    claude --model sonnet --permission-mode auto --name duty "/duty"
    ran=$(($(date +%s) - started))
    echo "$(date '+%F %T') exit after ${ran}s" >>"$LOG"
    # Back off while claude keeps exiting right away (expired login, bad flag).
    if [ "$ran" -lt 300 ]; then
        delay=$((delay * 2))
        [ "$delay" -gt 1800 ] && delay=1800
    else
        delay=120
    fi
    sleep "$delay"
done
