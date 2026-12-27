"""Shared fixtures: a bare repository with two clones that stand for two machines."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

DOTFILES = Path(__file__).resolve().parents[2]
ENTRY = DOTFILES / '.claude' / 'hooks' / 'memory_sync.py'
sys.path.insert(0, str(DOTFILES / 'lib'))
os.environ['AI_MEMORY_NO_NOTIFY'] = '1'

from memsync.config import Ctx  # noqa: E402

GIT_ENV = {
    **os.environ,
    'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_CONFIG_SYSTEM': os.devnull,
    'GIT_AUTHOR_NAME': 't',
    'GIT_AUTHOR_EMAIL': 't@example.com',
    'GIT_COMMITTER_NAME': 't',
    'GIT_COMMITTER_EMAIL': 't@example.com',
}
# The code under test runs git itself: keep the user's config and hooks out.
os.environ.update({k: GIT_ENV[k] for k in GIT_ENV if k.startswith('GIT_')})


def git(cwd: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True, env=GIT_ENV)


def write(ctx: Ctx, rel: str, text: str) -> Path:
    path = ctx.repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def make_pair(tmp: Path) -> tuple[Ctx, Ctx, Path]:
    """Return (laptop ctx, desktop ctx, bare repository path)."""
    origin = tmp / 'origin.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(origin)], check=True, env=GIT_ENV)
    ctxs = []
    for host in ('laptop', 'desktop'):
        home = tmp / host
        home.mkdir()
        repo = home / 'ai-memory'
        subprocess.run(['git', 'clone', '-q', str(origin), str(repo)], check=True, capture_output=True, env=GIT_ENV)
        ctx = Ctx(repo=repo, state=home / 'state', host=host, home=home)
        ctx.state.mkdir()
        if not ctxs:
            git(repo, 'checkout', '-q', '-b', 'main')
            write(ctx, '.gitattributes', 'memory/MEMORY.md merge=union\nmemory/index-*.md merge=union\n')
            write(ctx, 'memory/MEMORY.md', 'note\n')
            write(ctx, 'handoff/done/.gitkeep', '')
            git(repo, 'add', '-A')
            git(repo, 'commit', '-q', '-m', 'init')
            git(repo, 'push', '-q', '-u', 'origin', 'main')
        ctxs.append(ctx)
    return ctxs[0], ctxs[1], origin


class TmpCase(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class PairCase(TmpCase):

    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.origin = make_pair(self.tmp)
