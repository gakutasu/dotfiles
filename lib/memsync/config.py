"""Paths and tunables of the memory sync (docs: lib/memsync/README.md)."""

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import socket

# Wait for the pull only when the last one is older than this.
WAIT_AFTER = 300
WAIT_CAP = 4.0
SKIP_WITHIN = 60
REWAKE_AFTER = float(os.environ.get('AI_MEMORY_REWAKE_AFTER', 600))
REWAKE_STEP = float(os.environ.get('AI_MEMORY_REWAKE_STEP', 15))
# Work repos may sit on sshfs, where git can hang.
REPO_GIT_CAP = 2.0
MAX_LINES = 10
GIT_TIMEOUT = 20
FAIL_NOTICE_FROM = 3
FAIL_NOTICE_EVERY = 1800
# Claude Code reads the first 200 lines or 25KB of MEMORY.md; Codex gets the same part from the hook.
INDEX_READ_BYTES = 25000
INDEX_READ_LINES = 200
INDEX_WARN_BYTES = 22000
INDEX_WARN_LINES = 180
# Claude Code shows only the first 2KB of a hook output over 10,000 characters.
HOOK_OUTPUT_CHARS = 9500
HOOK_LINE_CHARS = 160
PROJECT_INDEX_WARN_BYTES = 15000
BRANCH = 'main'


@dataclass(frozen=True)
class Ctx:
    repo: Path
    state: Path
    host: str
    home: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> 'Ctx':
        home = Path.home()
        return cls(
            repo=Path(env.get('AI_MEMORY_REPO') or home / 'ai-memory'),
            state=Path(env.get('AI_MEMORY_STATE') or home / '.claude' / 'state' / 'memory-sync'),
            host=env.get('AI_MEMORY_HOST') or socket.gethostname().split('.')[0],
            home=home,
        )

    @property
    def memory(self) -> Path:
        return self.repo / 'memory'

    @property
    def handoff(self) -> Path:
        return self.repo / 'handoff'

    @property
    def done(self) -> Path:
        return self.handoff / 'done'

    def ready(self) -> bool:
        return (self.repo / '.git').exists()
