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
# No session runs from 01:00 to 07:01. Claude's 5-hour usage window opens at the
# first request after the last window ended; one that opens in this gap would
# still be open at 07:00, and the user's working day would not start with a new
# one. Drafts started before 01:00 have an hour to finish. The nightly end also
# keeps the session short: a long one rereads its history on every wake-up.
night() {
    now=$(date +%H%M)
    [ "$now" -ge 0100 ] && [ "$now" -lt 0701 ]
}
mkdir -p "$(dirname "$LOG")"
cd "$HOME/dotfiles" || exit 1

launcher=$$
(
    while sleep 20; do
        if night && pkill -TERM -P "$launcher" -x claude; then
            echo "$(date '+%F %T') stopped for the night" >>"$LOG"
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
    while night; do
        sleep 20
    done
    wait_for_network
    started=$(date +%s)
    echo "$(date '+%F %T') start" >>"$LOG"
    claude --model sonnet --permission-mode auto --name patrol "/patrol"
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
