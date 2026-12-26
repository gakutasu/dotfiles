#!/usr/bin/env python3
"""Push a fix and open its draft pull request, or remove finished workspaces.

claude-handoff-notify makes a workspace per issue, ~/work/auto/<repo>-<N> with the clone in
src/<repo>. This script is the only way an unattended session pushes from there or opens a pull
request (bash_guard denies `git push` and `gh pr create`). It never forces a push, and never marks
ready, asks for a review, comments or merges.

  fix_ws.py pr --title <title> --body-file <file>
      In the clone: push the current branch, <prefix>/<N>-<name>, and open a draft on the default
      branch. With a pull request open already, only push. The READMEs are compared with the diff first
      (hooks/readme_check.py, up to 150 s); what it finds refuses the same content once.
  fix_ws.py clean [--dry-run]
      Remove the workspaces that are done and hold nothing unsaved; say why the others stay.

Exit codes: 0 done, 1 git or gh failed, 2 usage, 3 refused.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import NamedTuple

AUTO = Path.home() / 'work' / 'auto'
README_CHECK = Path(__file__).resolve().parents[2] / 'hooks' / 'readme_check.py'
OWNERS = ('gakutasu', 'sbgisen', 'sbgisen-confidential')
WS_NAME = re.compile(r'([\w.-]+)-(\d+)')
WS_ENTRIES = {'src', 'build', 'install', 'log'}
BRANCH = r'(feature|bugfix|hotfix|fix|docs|chore|ci|refactor|test)/%s-[\w.-]*\w'
GITHUB = re.compile(r'(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)([\w-]+)/([\w.-]+?)(?:\.git)?')
# Settings that send a push somewhere other than the named branch of origin.
PUSH_CONFIG = r'^(remote\.origin\.(push|pushurl|mirror)|push\.(recursesubmodules|followtags|pushoption))$'


class RefusedError(Exception):
    pass


class Workspace(NamedTuple):
    path: Path
    clone: Path
    number: str
    repo: str


def run(*cmd: str, cwd: Path, ok: tuple[int, ...] = (0,)) -> str:
    """Run git or gh without the variables that point them at another repository or host."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') and k not in ('GH_REPO', 'GH_HOST')}
    done = subprocess.run(cmd,
                          cwd=cwd,
                          capture_output=True,
                          text=True,
                          stdin=subprocess.DEVNULL,
                          env=dict(env, GIT_TERMINAL_PROMPT='0'))
    if done.returncode not in ok:
        raise subprocess.CalledProcessError(done.returncode, cmd, done.stdout, done.stderr)
    return done.stdout.strip()


def origin_of(clone: Path) -> str:
    """Return owner/repo when origin's fetch and push URLs all name one repository of OWNERS."""
    names = set()
    for which in ((), ('--push',)):
        for url in run('git', 'remote', 'get-url', *which, '--all', 'origin', cwd=clone).splitlines():
            m = GITHUB.fullmatch(url)
            names.add('/'.join(m.groups()) if m else None)
    repo = names.pop() if len(names) == 1 else None
    if not repo or repo.split('/')[0].lower() not in OWNERS:
        raise RefusedError(f'origin is not one repository of {", ".join(OWNERS)}')
    return repo


def workspace(path: Path) -> Workspace:
    """Return the workspace at path, checked to be a real folder in AUTO holding the clone its name says."""
    m = WS_NAME.fullmatch(path.name)
    if path.parent != AUTO or not m:
        raise RefusedError(f'not a workspace of {AUTO}: {path}')
    clone = path / 'src' / m[1]
    if clone.resolve() != AUTO.resolve() / path.name / 'src' / m[1] or not (clone / '.git').is_dir():
        raise RefusedError(f'no clone at {clone}, or a link leads out of {AUTO}')
    repo = origin_of(clone)
    if repo.split('/')[1].lower() != m[1]:
        raise RefusedError(f'{clone} is a clone of {repo}')
    return Workspace(path, clone, m[2], repo)


def remote_sha(clone: Path, branch: str) -> str:
    return run('git', 'ls-remote', '--heads', 'origin', f'refs/heads/{branch}', cwd=clone).split('\t')[0]


def pull_requests(ws: Workspace, branch: str) -> list[dict]:
    """Pull requests from the branch of the repository itself, in any state."""
    found = json.loads(
        run('gh',
            'pr',
            'list',
            '--repo',
            ws.repo,
            '--head',
            branch,
            '--state',
            'all',
            '--json',
            'number,url,state,isCrossRepository',
            cwd=ws.clone))
    return [p for p in found if not p['isCrossRepository']]


def open_draft(cwd: Path, title: str, body_file: Path) -> str:
    """Push the current branch and return the URL of its pull request, opening a draft when it has none."""
    if os.environ.get('BASH_GUARD_NIGHT') == 'locked':
        raise RefusedError('the patrol session does not open pull requests; a session it starts does')
    top = Path(run('git', 'rev-parse', '--show-toplevel', cwd=cwd))
    try:
        ws = workspace(AUTO / top.relative_to(AUTO.resolve()).parts[0])
    except (ValueError, IndexError):
        raise RefusedError(f'{top} is not under {AUTO}') from None
    if top != ws.clone.resolve():
        raise RefusedError(f'{top} is not the clone of the workspace')
    if not title.strip() or not body_file.is_file() or not body_file.read_text().strip():
        raise RefusedError('the title or the body is empty')
    branch = run('git', 'branch', '--show-current', cwd=top)
    if not re.fullmatch(BRANCH % ws.number, branch):
        raise RefusedError(f'the branch is "{branch}", not <prefix>/{ws.number}-<name>')
    if run('git', 'config', '--get-regexp', PUSH_CONFIG, cwd=top, ok=(0, 1)):
        raise RefusedError('the clone has settings that redirect a push')
    if run('git', 'status', '--porcelain', '--untracked-files=all', cwd=top):
        raise RefusedError('there are uncommitted changes')
    base = json.loads(run('gh', 'repo', 'view', ws.repo, '--json', 'defaultBranchRef', cwd=top))
    base = base['defaultBranchRef']['name']
    if run('git', 'rev-list', '--count', f'origin/{base}..HEAD', cwd=top) == '0':
        raise RefusedError(f'no commits on top of origin/{base}')
    ours = f'branch.{branch}.fixws'
    if remote_sha(top, branch) and not run('git', 'config', ours, cwd=top, ok=(0, 1)):
        raise RefusedError(f'origin already has {branch}, not pushed from here; use another name')
    found = pull_requests(ws, branch)
    if found and not any(p['state'] == 'OPEN' for p in found):
        raise RefusedError(f'the pull request of {branch} is closed: {found[0]["url"]}')
    readme = run(sys.executable, str(README_CHECK), str(top), branch, cwd=top)
    if readme != 'OK':
        raise RefusedError(readme)
    run('git', 'push', '-u', 'origin', f'refs/heads/{branch}:refs/heads/{branch}', cwd=top)
    run('git', 'config', ours, 'pushed', cwd=top)
    if remote_sha(top, branch) != run('git', 'rev-parse', 'HEAD', cwd=top):
        raise RefusedError(f'origin does not have this commit on {branch} after the push')
    if found:
        return next(p['url'] for p in found if p['state'] == 'OPEN')
    return run('gh',
               'pr',
               'create',
               '--draft',
               '--repo',
               ws.repo,
               '--head',
               branch,
               '--base',
               base,
               '--title',
               title,
               '--body-file',
               str(body_file.resolve()),
               cwd=top)


def in_use(path: Path) -> bool:
    """Whether a process runs in the folder."""
    for link in Path('/proc').glob('[0-9]*/cwd'):
        try:
            if link.resolve().is_relative_to(path.resolve()):
                return True
        except OSError:
            continue
    return False


def keep_reason(path: Path) -> str | None:
    """Why the workspace has to stay, or None when it is done and holds nothing that is not on GitHub."""
    ws = workspace(path)
    extra = {p.name for p in path.iterdir()} - WS_ENTRIES
    extra |= {p.name for p in ws.clone.parent.iterdir()} - {ws.clone.name}
    if extra:
        return f'other files: {", ".join(sorted(extra))}'
    if in_use(path):
        return 'a process runs there'
    if run('git', 'status', '--porcelain', '--untracked-files=all', cwd=ws.clone):
        return 'uncommitted changes'
    if run('git', 'stash', 'list', cwd=ws.clone) or not run('git', 'branch', '--show-current', cwd=ws.clone):
        return 'a stash or a detached HEAD'
    if run('git', 'log', '--branches', '--not', '--remotes', '--oneline', cwd=ws.clone):
        return 'commits not pushed'
    branches = run('git', 'for-each-ref', '--format=%(refname:short)', 'refs/heads', cwd=ws.clone).splitlines()
    states = [p['state'] for b in branches if re.fullmatch(BRANCH % ws.number, b) for p in pull_requests(ws, b)]
    if 'OPEN' in states:
        return 'the pull request is open'
    issue = json.loads(run('gh', 'api', f'repos/{ws.repo}/issues/{ws.number}', cwd=ws.clone))
    if not states and issue['state'] != 'closed':
        return 'the issue is open'
    return None


def clean(dry_run: bool) -> list[str]:
    lines = []
    for path in sorted(AUTO.iterdir()) if AUTO.is_dir() else []:
        try:
            why = keep_reason(path)
        except (RefusedError, OSError, ValueError, subprocess.CalledProcessError) as e:
            why = f'could not check: {getattr(e, "stderr", None) or e}'.strip()
        if why is None and not dry_run:
            shutil.rmtree(path)
        lines.append(f'kept {path}: {why}' if why else f'{"would remove" if dry_run else "removed"} {path}')
    return lines


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='command', required=True)
    pr = sub.add_parser('pr')
    pr.add_argument('--title', required=True)
    pr.add_argument('--body-file', required=True, type=Path)
    sub.add_parser('clean').add_argument('--dry-run', action='store_true')
    args = ap.parse_args(argv)
    try:
        if args.command == 'pr':
            print(open_draft(Path.cwd(), args.title, args.body_file))
        else:
            print('\n'.join(clean(args.dry_run)))
    except RefusedError as e:
        print(f'fix_ws: refused: {e}', file=sys.stderr)
        return 3
    except subprocess.CalledProcessError as e:
        print(f'fix_ws: {" ".join(e.cmd[:3])} failed: {(e.stderr or "").strip()[-500:]}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
