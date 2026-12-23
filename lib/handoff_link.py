"""State the PCs share about the Claude handoff sessions, over GitHub.

It lives in refs/handoff/ of a private repository, each ref pointing straight at a JSON blob.
Clones never fetch that namespace, so the memory sync that uses the same repository is not affected.

  refs/handoff/claim/<hash>  {target, host, at}: this PC works on the target. Creating a ref that exists
                             fails, so of two PCs that start at once only the first one gets it.
  refs/handoff/state/<host>  what the other PCs cannot see by themselves (claude-handoff-open publishes it)
  refs/handoff/req/<id>      {target, action, host, at}: a request to the development PC

The development PC is the one named DEV. The patrol runs there, and every other PC may ask it to run a draft.
"""
import base64
import hashlib
import json
import socket
import subprocess
import time

REPO = 'gakutasu/ai-memory'
DEV = 'main'
HOST = socket.gethostname().split('.')[0]
ROOT = 'handoff/'
# A PC that has shown no sign of life for this long no longer holds its targets.
CLAIM_MAX = 24 * 3600
TIMEOUT = 20
blobs: dict = {}


class UnreachableError(Exception):
    """GitHub did not answer, or not as expected."""


def is_dev() -> bool:
    return HOST == DEV


def pc_name(host: str) -> str:
    return '開発 PC' if host == DEV else host


def gh(method: str, path: str, body: dict | None = None) -> tuple[bool, object]:
    """Whether a REST call worked, and its JSON reply."""
    cmd = ['gh', 'api', '--method', method, path]
    if body is not None:
        cmd += ['--input', '-']
    try:
        out = subprocess.run(cmd,
                             input=json.dumps(body) if body is not None else '',
                             capture_output=True,
                             text=True,
                             timeout=TIMEOUT)
        return out.returncode == 0, json.loads(out.stdout or 'null')
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise UnreachableError(str(e)) from e


def api(method: str, path: str, body: dict | None = None) -> object:
    ok, reply = gh(method, f'repos/{REPO}/git/{path}', body)
    if not ok:
        raise UnreachableError(f"{method} {path}: {reply.get('message') if isinstance(reply, dict) else reply}")
    return reply


def refs() -> dict:
    """{name below refs/handoff/: sha}."""
    found = api('GET', f'matching-refs/{ROOT}')
    return {r['ref'].removeprefix(f'refs/{ROOT}'): r['object']['sha'] for r in found}


def read(sha: str) -> dict:
    if sha not in blobs:
        try:
            value = json.loads(base64.b64decode(api('GET', f'blobs/{sha}')['content']))
        except (ValueError, KeyError, TypeError) as e:
            raise UnreachableError(f'blob {sha}: {e}') from e
        blobs[sha] = value if isinstance(value, dict) else {}
    return blobs[sha]


def snapshot() -> dict:
    """{name: value} of everything shared."""
    found = refs()
    result = {name: read(sha) for name, sha in found.items()}
    for sha in set(blobs) - set(found.values()):
        blobs.pop(sha, None)
    return result


def blob(value: dict) -> str:
    return api('POST', 'blobs', {'content': json.dumps(value, ensure_ascii=False), 'encoding': 'utf-8'})['sha']


def create(name: str, value: dict) -> bool:
    """Create the ref. False when it exists already."""
    ok, reply = gh('POST', f'repos/{REPO}/git/refs', {'ref': f'refs/{ROOT}{name}', 'sha': blob(value)})
    if ok:
        return True
    message = str(reply.get('message') if isinstance(reply, dict) else reply)
    if 'already exists' in message:
        return False
    raise UnreachableError(message)


def put(name: str, value: dict) -> None:
    ok, _ = gh('PATCH', f'repos/{REPO}/git/refs/{ROOT}{name}', {'sha': blob(value), 'force': True})
    if not ok:
        create(name, value)


def drop(name: str) -> bool:
    """Delete the ref. False when it was gone already."""
    return gh('DELETE', f'repos/{REPO}/git/refs/{ROOT}{name}')[0]


def swap(name: str, old: str, value: dict) -> bool:
    """Replace the ref only while it still points at old."""
    ok, repo = gh('GET', f'repos/{REPO}')
    if not ok:
        raise UnreachableError(f'no access to {REPO}')
    update = {'name': f'refs/{ROOT}{name}', 'beforeOid': old, 'afterOid': blob(value), 'force': True}
    return gh(
        'POST', 'graphql', {
            'query': 'mutation($i: UpdateRefsInput!) { updateRefs(input: $i) { clientMutationId } }',
            'variables': {
                'i': {
                    'repositoryId': repo['node_id'],
                    'refUpdates': [update]
                }
            },
        })[0]


def claim_name(target: str) -> str:
    return 'claim/' + hashlib.sha256(target.lower().encode()).hexdigest()[:20]


def holds(value: dict, state: dict | None, now: float) -> bool:
    """Whether a claim still counts, by its own time or by the last sign of life of its PC."""
    return now - max(value.get('at') or 0, (state or {}).get('at') or 0) < CLAIM_MAX


def claim(target: str) -> str | None:
    """Take the target for this PC. Return the host that has it already, or None when it is ours."""
    name = claim_name(target)
    for _ in range(3):
        mine = {'target': target.lower(), 'host': HOST, 'at': time.time()}
        if create(name, mine):
            return None
        found = refs()
        if name not in found:
            continue
        value = read(found[name])
        host = value.get('host')
        if host == HOST:
            put(name, mine)
            return None
        state = found.get(f'state/{host}')
        if holds(value, read(state) if state else None, time.time()):
            return host
        if swap(name, found[name], mine):
            return None
    raise UnreachableError(f'could not claim {target}')


def release(target: str) -> None:
    """Give the target up, unless another PC has it."""
    name = claim_name(target)
    sha = refs().get(name)
    if sha and read(sha).get('host') == HOST:
        drop(name)
