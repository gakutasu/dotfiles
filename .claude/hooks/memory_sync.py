#!/usr/bin/env python3
"""Hooks that share memory and handoff notes across machines and harnesses.

They go through the git repository ~/ai-memory (see lib/memsync and docs/design.md).
Claude Code runs them from settings.json; lib/codex_sync.py mirrors them to
Codex with --harness=codex.

  memory_sync.py session-start|prompt|post-tool|stop|rewake   hook, input on stdin
  memory_sync.py sync                                         commit, fetch, merge, push
  memory_sync.py stop-worker <session id>                     background half of stop

A hook must never stop a prompt: every failure is logged and the exit status
is 0, except for rewake, which exits 2 to wake the model.
"""

import os
from pathlib import Path
import sys
import traceback

LIB = Path(__file__).resolve().parents[2] / 'lib'


def main() -> int:
    # Keep the bytecode out of the dotfiles repository.
    sys.pycache_prefix = os.path.expanduser('~/.cache/ai-memsync')
    sys.path.insert(0, str(LIB))
    try:
        from memsync import hooks

        return hooks.main(sys.argv[1:], sys.stdin.read, os.environ)
    except Exception:  # noqa: BLE001
        try:
            from memsync import state
            from memsync.config import Ctx

            state.log(Ctx.from_env(), 'hook failed: ' + traceback.format_exc())
        except Exception:  # noqa: BLE001
            pass
        return 0


if __name__ == '__main__':
    sys.exit(main())
