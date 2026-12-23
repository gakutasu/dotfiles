#!/usr/bin/env python3
"""Records of reviews that several models did on the same diff, and totals per model.

  compare.py add <record.json>   check a record and store it in ~/ai-memory/review-compare/
  compare.py summary             totals per model as a Markdown table

A record is one review. null means "not recorded":
  {"date": "2026-12-23", "target": "dotfiles 82ad015", "kind": "python", "author": "claude-opus-5-6",
   "judge": "claude-opus-5-6", "overlap": 7, "rejected_unattributed": 0, "note": "...",
   "reviews": [{"model": "claude-opus-5-6", "effort": "high", "findings": 7, "must": 1,
                "rejected": 0, "decisive": false, "seconds": 202, "ktokens": 155}, ...]}
overlap: findings of the first two reviews that are the same problem.
rejected: findings that were wrong, overstated or not taken. The reasons go in the note.
decisive: this model alone found the most important problem of the review.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys

STORE = Path(os.environ.get('REVIEW_COMPARE_DIR', '~/ai-memory/review-compare')).expanduser()
TEXT = ('date', 'target', 'kind', 'author', 'judge', 'note')
COUNTS = ('findings', 'must', 'rejected', 'seconds', 'ktokens')


def is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def problems(rec: object) -> list[str]:
    if not isinstance(rec, dict):
        return ['the record is not an object']
    out = [f'{k}: missing or not text' for k in TEXT if not isinstance(rec.get(k), str) or not rec[k].strip()]
    if not re.fullmatch(r'\d{4}-\d\d-\d\d', str(rec.get('date'))):
        out.append('date: not YYYY-MM-DD')
    out += [f'{k}: not a count' for k in ('overlap', 'rejected_unattributed') if not is_count(rec.get(k))]
    reviews = rec.get('reviews')
    if not isinstance(reviews, list) or len(reviews) < 2 or not all(isinstance(r, dict) for r in reviews):
        return out + ['reviews: needs two or more objects']
    for i, r in enumerate(reviews):
        # A family name such as "opus" cannot be compared once a new version is out.
        if not re.search(r'\d', str(r.get('model'))):
            out.append(f'reviews[{i}].model: needs the full id with its version')
        if 'effort' not in r:
            out.append(f'reviews[{i}].effort: missing (null if unknown)')
        if not isinstance(r.get('decisive'), bool):
            out.append(f'reviews[{i}].decisive: not true or false')
        out += [
            f'reviews[{i}].{k}: not a count or null' for k in COUNTS
            if r.get(k, '') is not None and not is_count(r.get(k))
        ]
        out += [f'reviews[{i}].{k}: cannot be null' for k in ('findings', 'rejected') if r.get(k, '') is None]
    if not out and rec['overlap'] > min(r['findings'] for r in reviews[:2]):
        out.append('overlap: larger than the findings of a review')
    return out


def add(path: str) -> int:
    rec = json.loads(Path(path).read_text(encoding='utf-8'))
    bad = problems(rec)
    if bad:
        print('\n'.join(bad), file=sys.stderr)
        return 1
    STORE.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r'[^A-Za-z0-9]+', '-', rec['target']).strip('-').lower()[:60]
    out = STORE / f'{rec["date"]}-{slug}.json'
    try:
        with out.open('x', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False, indent=2) + '\n')
    except FileExistsError:
        print(f'already recorded: {out}', file=sys.stderr)
        return 1
    print(out)
    return 0


def mean(values: list, digits: int = 1) -> str:
    known = [v for v in values if v is not None]
    return f'{sum(known) / len(known):.{digits}f} ({len(known)})' if known else '-'


def summary() -> int:
    by_model: dict[str, list[dict]] = {}
    records, loose = 0, 0
    for path in sorted(STORE.glob('*.json')):
        rec = json.loads(path.read_text(encoding='utf-8'))
        if problems(rec):
            print(f'skipped, not a valid record: {path}', file=sys.stderr)
            continue
        records += 1
        loose += rec['rejected_unattributed']
        for i, r in enumerate(rec['reviews']):
            alone = r['findings'] - rec['overlap'] if len(rec['reviews']) == 2 else None
            by_model.setdefault(r['model'], []).append({**r, 'alone': alone})
    print('| model | reviews | findings | taken | alone per review | must per review | decisive | minutes |')
    print('|---|---|---|---|---|---|---|---|')
    for model, rs in sorted(by_model.items()):
        found, rejected = sum(r['findings'] for r in rs), sum(r['rejected'] for r in rs)
        taken = f'{100 * (found - rejected) / found:.0f}%' if found else '-'
        minutes = [None if r['seconds'] is None else r['seconds'] / 60 for r in rs]
        print(f'| {model} | {len(rs)} | {found} | {taken} | {mean([r["alone"] for r in rs])} '
              f'| {mean([r["must"] for r in rs])} | {sum(r["decisive"] for r in rs)} | {mean(minutes)} |')
    print(f'\n{records} records. (n): reviews with a known value. '
          f'{loose} more rejected findings are not attributed to a model, so "taken" is an upper bound.')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('add').add_argument('record')
    sub.add_parser('summary')
    args = parser.parse_args()
    return add(args.record) if args.command == 'add' else summary()


if __name__ == '__main__':
    sys.exit(main())
