#!/bin/sh
# Start one unattended Claude Code worker session for a single task, outside
# VS Code, locked in away mode. Used by the away skill to run work in parallel
# when each worker needs its own copy of a per-session tool (an MCP server such
# as SolidCraft runs once per session).
#
#   claude-away-worker.sh NAME WORKDIR PROMPT_FILE [MEMORY_MAX]
#
# NAME: [a-z0-9-]+, used for the systemd unit (claude-worker-NAME) and the log.
# The worker's final message goes to ~/.claude/away/workers/NAME.out, stderr to
# NAME.err, and NAME.done holds the exit code when it ends.
#
# The script waits until the worker ends. Start it from Claude Code as a
# background Bash task (run_in_background, description "worker: NAME"): the task
# shows in the /tasks agent map while the worker runs, and its end notifies the
# session. systemd-run prints the unit result (e.g. oom-kill) when it ends.
# Killing the script leaves the worker running.
set -eu

name=${1:?name}
workdir=${2:?workdir}
prompt=${3:?prompt file}
memory=${4:-6G}

case "$name" in
    *[!a-z0-9-]* | "") echo "bad name: $name" >&2; exit 2 ;;
esac
[ -d "$workdir" ] || { echo "no such dir: $workdir" >&2; exit 2; }
[ -f "$prompt" ] || { echo "no such file: $prompt" >&2; exit 2; }

# Empty when the rules cannot be read: the worker then runs at the default effort.
effort=$(python3 "$(dirname "$(readlink -f "$0")")/../../lib/model_routing.py" work || true)

dir="$HOME/.claude/away/workers"
mkdir -p "$dir"
rm -f "$dir/$name.done"
cp "$prompt" "$dir/$name.prompt"

# BASH_GUARD_NIGHT=locked keeps the worker in away mode for good: it cannot
# push, post or switch the guard off. No Slack, mail or Drive tools.
systemd-run --user --collect --wait --unit="claude-worker-$name" \
    -p MemoryMax="$memory" -p MemorySwapMax=0 \
    --working-directory="$workdir" \
    --setenv=BASH_GUARD_NIGHT=locked \
    --setenv=ENABLE_CLAUDEAI_MCP_SERVERS=false \
    --setenv=GIT_TERMINAL_PROMPT=0 \
    --setenv=LANG="${LANG:-C.UTF-8}" \
    --setenv=PATH="$HOME/.local/bin:$PATH" \
    /bin/sh -c 'claude -p --model opus ${3:+--effort "$3"} --permission-mode auto --name "worker-$0" <"$1" >"$2.out" 2>"$2.err"; echo $? >"$2.done"' \
    "$name" "$dir/$name.prompt" "$dir/$name" "$effort" || echo "systemd-run failed: $?"
echo "worker $name ended: exit $(cat "$dir/$name.done" 2>/dev/null || echo unknown)"
echo "report: $dir/$name.out"
