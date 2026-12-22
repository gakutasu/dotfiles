#!/bin/sh
# Keep one Claude Code patrol session running; start it again if it exits.
# Started inside tmux by claude-patrol.service. The session keeps its state in
# files (see .claude/skills/patrol), so a fresh start picks up where it left off.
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

LOG="$HOME/.claude/patrol/launcher.log"
# The session asks for a fresh start (once a day, while idle) by creating this
# file; a long session rereads its whole history on every wake-up.
FRESH="$HOME/.claude/patrol/restart-requested"
mkdir -p "$(dirname "$LOG")"
cd "$HOME/dotfiles" || exit 1

launcher=$$
(
    while sleep 20; do
        [ -e "$FRESH" ] || continue
        # Let the turn that asked for the restart finish. The session removes
        # the file again when a new turn starts in the meantime.
        sleep 15
        mv "$FRESH" "$FRESH.done" 2>/dev/null || continue
        if pkill -TERM -P "$launcher" -x claude; then
            echo "$(date '+%F %T') fresh start requested" >>"$LOG"
        else
            rm -f "$FRESH.done"
        fi
    done
) &
helper=$!
trap 'kill $helper 2>/dev/null' EXIT

# Right after boot the network may not be up yet; a session that starts
# offline stops at its first API error and never schedules its rounds.
wait_for_network() {
    waited=0
    until curl -sS -o /dev/null --max-time 5 https://api.anthropic.com &&
        curl -sS -o /dev/null --max-time 5 https://api.github.com; do
        if [ "$waited" -ge 600 ]; then
            echo "$(date '+%F %T') network still down after ${waited}s, starting anyway" >>"$LOG"
            return
        fi
        sleep 10
        waited=$((waited + 10))
    done
    if [ "$waited" -gt 0 ]; then
        echo "$(date '+%F %T') network up after ${waited}s" >>"$LOG"
    fi
}

delay=120
while :; do
    wait_for_network
    started=$(date +%s)
    rm -f "$FRESH"
    date '+%F %T' >"$HOME/.claude/patrol/session-started"
    echo "$(date '+%F %T') start" >>"$LOG"
    claude --model sonnet --permission-mode auto --name patrol "/patrol"
    ran=$(($(date +%s) - started))
    echo "$(date '+%F %T') exit after ${ran}s" >>"$LOG"
    if [ -e "$FRESH.done" ]; then
        rm -f "$FRESH.done"
        sleep 10
        continue
    fi
    # Back off while claude keeps exiting right away (expired login, bad flag).
    if [ "$ran" -lt 300 ]; then
        delay=$((delay * 2))
        [ "$delay" -gt 1800 ] && delay=1800
    else
        delay=120
    fi
    sleep "$delay"
done
