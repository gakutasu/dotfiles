"""State the PCs share about the Claude handoff sessions, over GitHub.

It lives in refs/handoff/ of a private repository, each ref pointing at JSON: a blob, or for a claim the
message of an empty commit, because GitHub replaces and deletes a ref on condition only for commits.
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
# After this long the user may take them over by hand. A PC with a claim reports every 10 minutes.
SILENT = 30 * 60
# git's own name of the empty tree, the same in every repository.
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'  # pragma: allowlist secret
NO_OBJECT = '0' * 40
TIMEOUT = 20
values: dict = {}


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
    found = api('GET', f'matching-refs/{ROOT}?per_page=100')
    return {r['ref'].removeprefix(f'refs/{ROOT}'): r['object']['sha'] for r in found}


def read(name: str, sha: str) -> dict:
    if sha not in values:
        try:
            if name.startswith('claim/'):
                text = api('GET', f'commits/{sha}')['message']
            else:
                text = base64.b64decode(api('GET', f'blobs/{sha}')['content'])
            value = json.loads(text)
        except (ValueError, KeyError, TypeError) as e:
            raise UnreachableError(f'{name} {sha}: {e}') from e
        values[sha] = value if isinstance(value, dict) else {}
    return values[sha]


def snapshot() -> dict:
    """{name: value} of everything shared."""
    found = refs()
    result = {name: read(name, sha) for name, sha in found.items()}
    for sha in set(values) - set(found.values()):
        values.pop(sha, None)
    return result


def store(name: str, value: dict) -> str:
    text = json.dumps(value, ensure_ascii=False)
    if name.startswith('claim/'):
        return api('POST', 'commits', {'message': text, 'tree': EMPTY_TREE, 'parents': []})['sha']
    return api('POST', 'blobs', {'content': text, 'encoding': 'utf-8'})['sha']


def create(name: str, value: dict) -> bool:
    """Create the ref. False when it exists already."""
    ok, reply = gh('POST', f'repos/{REPO}/git/refs', {'ref': f'refs/{ROOT}{name}', 'sha': store(name, value)})
    if ok:
        return True
    message = str(reply.get('message') if isinstance(reply, dict) else reply)
    if 'already exists' in message:
        return False
    raise UnreachableError(message)


def put(name: str, value: dict) -> None:
    ok, _ = gh('PATCH', f'repos/{REPO}/git/refs/{ROOT}{name}', {'sha': store(name, value), 'force': True})
    if not ok and not create(name, value):
        raise UnreachableError(f'could not update {name}')


def drop(name: str) -> bool:
    """Delete the ref. False when it was gone already."""
    return gh('DELETE', f'repos/{REPO}/git/refs/{ROOT}{name}')[0]


def swap(name: str, old: str, value: dict | None) -> bool:
    """Replace the claim, or delete it for None, only while it still points at old."""
    ok, repo = gh('GET', f'repos/{REPO}')
    if not ok:
        raise UnreachableError(f'no access to {REPO}')
    new = NO_OBJECT if value is None else store(name, value)
    update = {'name': f'refs/{ROOT}{name}', 'beforeOid': old, 'afterOid': new, 'force': True}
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


def quiet(value: dict, state: dict | None, now: float) -> float:
    """Seconds since the claim was made or its PC last showed a sign of life."""
    return now - max(value.get('at') or 0, (state or {}).get('at') or 0)


def claim(target: str, take: bool = False) -> tuple[str | None, bool]:
    """Take the target for this PC.

    Return the host that has it already, or None when it is ours, and whether it became ours just now.
    take: the user wants it even from a PC that has only been SILENT.
    """
    name = claim_name(target)
    for _ in range(3):
        mine = {'target': target.lower(), 'host': HOST, 'at': time.time()}
        if create(name, mine):
            return None, True
        found = refs()
        if name not in found:
            continue
        value = read(name, found[name])
        host = value.get('host')
        if host != HOST:
            state = f'state/{host}'
            silence = quiet(value, read(state, found[state]) if state in found else None, time.time())
            if silence < (SILENT if take else CLAIM_MAX):
                return host, False
        if swap(name, found[name], mine):
            return None, host != HOST
    raise UnreachableError(f'could not claim {target}')


def release(target: str) -> None:
    """Give the target up, unless another PC has it."""
    name = claim_name(target)
    sha = refs().get(name)
    if sha and read(name, sha).get('host') == HOST:
        swap(name, sha, None)
