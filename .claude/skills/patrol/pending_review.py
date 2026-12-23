#!/usr/bin/env python3
"""Create, replace, show or delete the patrol session's pending PR review.

A pending review is visible only to its author. The user reads it on GitHub,
edits or deletes comments, and submits it; this script never submits.

  pending_review.py create <owner/repo> <number> <review.json> [--replace]
  pending_review.py show   <owner/repo> <number>
  pending_review.py delete <owner/repo> <number>

Exit codes: 0 done, 1 gh failed (try again later), 2 usage, 3 refused.
"""
from collections.abc import Iterator
import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

STATE = os.path.expanduser('~/.claude/patrol/pending.json')
REVIEW_KEYS = {'commit_id', 'body', 'comments'}
COMMENT_KEYS = {'path', 'line', 'side', 'start_line', 'start_side', 'body'}
REPO = re.compile(r'^[\w.-]+/[\w.-]+$')
NUMBER = re.compile(r'^[0-9]+$')


class RefusedError(Exception):
    pass


def gh(*args, payload: dict | None = None) -> dict | list | None:
    if payload is None:
        out = subprocess.run(['gh', 'api', *args], check=True, capture_output=True, text=True).stdout
    else:
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(payload, f)
        try:
            out = subprocess.run(['gh', 'api', *args, '--input', f.name], check=True, capture_output=True,
                                 text=True).stdout
        finally:
            os.unlink(f.name)
    return json.loads(out) if out.strip() else None


def gh_list(path: str) -> list[dict]:
    """All pages of a list endpoint; gh 2.45 prints one JSON array per page."""
    out = subprocess.run(['gh', 'api', '--paginate', path], check=True, capture_output=True, text=True).stdout
    items, decoder, i = [], json.JSONDecoder(), 0
    while i < len(out):
        if out[i].isspace():
            i += 1
            continue
        page, i = decoder.raw_decode(out, i)
        items.extend(page)
    return items


def not_found(error: subprocess.CalledProcessError) -> bool:
    return '(HTTP 404)' in (error.stderr or '')


def load_state(path: str = STATE) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state: dict, path: str = STATE) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.pending-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(state, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(path: str = STATE) -> Iterator[None]:
    """Hold an exclusive lock from reading the state until writing it back."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def validate(review: object) -> dict:
    if not isinstance(review, dict):
        raise RefusedError('review must be a JSON object')
    extra = set(review) - REVIEW_KEYS
    if extra:
        raise RefusedError('only commit_id, body and comments are allowed (the user submits): %s' %
                           ', '.join(sorted(extra)))
    if not isinstance(review.get('commit_id'), str) or not re.fullmatch(r'[0-9a-f]{40}', review['commit_id']):
        raise RefusedError('commit_id must be the full head sha')
    comments = review.get('comments', [])
    if not isinstance(comments, list):
        raise RefusedError('comments must be a list')
    for i, c in enumerate(comments):
        if not isinstance(c, dict) or set(c) - COMMENT_KEYS:
            raise RefusedError('comment %d has unknown keys' % i)
        if not (c.get('path') and isinstance(c.get('line'), int) and c.get('body')):
            raise RefusedError('comment %d needs path, line and body' % i)
    return {k: review[k] for k in REVIEW_KEYS if k in review}


def comments_of(repo: str, number: str, review_id: int) -> list[dict]:
    return gh_list('repos/%s/pulls/%s/reviews/%s/comments?per_page=100' % (repo, number, review_id))


def digest(text: str | None) -> str:
    return hashlib.sha256((text or '').encode()).hexdigest()[:16]


def snapshot(comments: list[dict]) -> list[str]:
    """Return what the user may have changed: which comments exist and their text."""
    return sorted('%s:%s' % (c['id'], digest(c.get('body'))) for c in comments)


def unchanged(record: dict, comments: list[dict], body: str | None) -> bool:
    """Whether the review is as recorded; a record made before the body was tracked never counts as unchanged."""
    return 'body' in record and digest(body) == record['body'] and snapshot(comments) == record.get('snapshot')


def my_pending(repo: str, number: str, me: str) -> list[dict]:
    reviews = gh_list('repos/%s/pulls/%s/reviews?per_page=100' % (repo, number))
    return [r for r in reviews if r.get('state') == 'PENDING' and (r.get('user') or {}).get('login') == me]


def untouched(repo: str, number: str, review: dict, record: dict | None) -> bool:
    """Whether `review` is the one patrol made and nobody has edited it since."""
    if not record or review['id'] != record.get('id') or 'body' not in record:
        return False
    current = gh('repos/%s/pulls/%s/reviews/%s' % (repo, number, review['id']))
    return unchanged(record, comments_of(repo, number, review['id']), current.get('body'))


def create(repo: str, number: str, review: dict, replace: bool = False, state_path: str = STATE) -> dict:
    review = validate(review)
    key = '%s#%s' % (repo, number)
    pr = gh('repos/%s/pulls/%s' % (repo, number))
    if pr.get('state') != 'open':
        raise RefusedError('%s is not open' % key)
    if pr['head']['sha'] != review['commit_id']:
        raise RefusedError('head moved: draft %s, now %s' % (review['commit_id'][:7], pr['head']['sha'][:7]))
    me = gh('user')['login']
    with locked(state_path):
        state = load_state(state_path)
        for r in my_pending(repo, number, me):
            if not replace:
                raise RefusedError('a pending review %s already exists' % r['id'])
            if not untouched(repo, number, r, state.get(key)):
                raise RefusedError('pending review %s was made or edited by the user; leaving it alone' % r['id'])
            gh('repos/%s/pulls/%s/reviews/%s' % (repo, number, r['id']), '--method', 'DELETE')
            state.pop(key, None)
            save_state(state, state_path)
        made = gh('repos/%s/pulls/%s/reviews' % (repo, number), '--method', 'POST', payload=review)
        if made.get('state') != 'PENDING':
            raise RefusedError('GitHub returned state %s for review %s; check it now' %
                               (made.get('state'), made.get('id')))
        state[key] = {
            'id': made['id'],
            'body': digest(made.get('body')),
            'snapshot': snapshot(comments_of(repo, number, made['id'])),
        }
        save_state(state, state_path)
    return {'id': made['id'], 'url': made.get('html_url'), 'comments': len(review.get('comments', []))}


def show(repo: str, number: str, state_path: str = STATE) -> dict:
    record = load_state(state_path).get('%s#%s' % (repo, number))
    if not record:
        return {'state': 'NO_RECORD'}
    review_id = record['id']
    try:
        r = gh('repos/%s/pulls/%s/reviews/%s' % (repo, number, review_id))
    except subprocess.CalledProcessError as e:
        if not_found(e):
            return {'id': review_id, 'state': 'GONE'}
        raise
    comments = comments_of(repo, number, review_id)
    return {
        'id': review_id,
        'state': r.get('state'),
        'submitted_at': r.get('submitted_at'),
        'body': r.get('body'),
        'edited': not unchanged(record, comments, r.get('body')),
        'comments': [{
            k: c.get(k) for k in ('path', 'line', 'original_line', 'side', 'body')
        } for c in comments],
    }


def delete(repo: str, number: str, state_path: str = STATE) -> dict:
    key = '%s#%s' % (repo, number)
    me = gh('user')['login']
    with locked(state_path):
        state = load_state(state_path)
        mine = [r for r in my_pending(repo, number, me) if untouched(repo, number, r, state.get(key))]
        if not mine:
            raise RefusedError('no untouched pending review made by patrol on %s' % key)
        gh('repos/%s/pulls/%s/reviews/%s' % (repo, number, mine[0]['id']), '--method', 'DELETE')
        state.pop(key, None)
        save_state(state, state_path)
    return {'deleted': mine[0]['id']}


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[0] not in ('create', 'show',
                                        'delete') or not REPO.match(argv[1]) or not NUMBER.match(argv[2]):
        print(__doc__, file=sys.stderr)
        return 2
    action, repo, number = argv[:3]
    try:
        if action == 'create':
            if len(argv) < 4:
                print(__doc__, file=sys.stderr)
                return 2
            try:
                with open(argv[3]) as f:
                    review = json.load(f)
            except (OSError, ValueError) as e:
                print('refused: cannot read %s: %s' % (argv[3], e), file=sys.stderr)
                return 3
            result = create(repo, number, review, replace='--replace' in argv[4:])
        elif action == 'show':
            result = show(repo, number)
        else:
            result = delete(repo, number)
    except RefusedError as e:
        print('refused: %s' % e, file=sys.stderr)
        return 3
    except subprocess.CalledProcessError as e:
        print('gh failed: %s' % (e.stderr or e).strip(), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
