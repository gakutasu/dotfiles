#!/usr/bin/env python3
"""PreToolUse hook of Skill: name the skill to use instead of superpowers:brainstorming.

A plain deny rule only says "blocked", and the model then went on without asking anything. Nobody can answer in away
mode or in a subagent, so no interview skill is named there.
"""
import json
import sys

import bash_guard

DENIED = 'superpowers:brainstorming'
INSTEAD = ('brainstorming は使わない。ユーザーが決めることが 2 つ以上ある設計、実験の準備、運用の相談なら、'
           '今すぐ Skill で mattpocock-skills:grilling を呼び、その手順で進める。'
           '数行の修正や、やり方が決まっている作業なら、どちらも使わずに続ける（rules/grilling.md）。')
UNATTENDED = ('brainstorming は使わない。答える人がいないので、グリリングも使わない。'
              '妥当な方を選んで作業を続け、報告に「自分で決めたこと」として書く。')


def reason(data: dict) -> str | None:
    """Return why the call is denied, or None to let it through."""
    skill = str((data.get('tool_input') or {}).get('skill') or '').lstrip('/')
    if skill not in (DENIED, DENIED.split(':')[1]):
        return None
    unattended = data.get('agent_id') or bash_guard.night_mode(data.get('session_id') or '',
                                                               transcript=data.get('transcript_path'))
    return UNATTENDED if unattended else INSTEAD


def main() -> None:
    text = reason(json.load(sys.stdin))
    if text:
        output = {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': text}
        print(json.dumps({'hookSpecificOutput': output}, ensure_ascii=False))


if __name__ == '__main__':
    main()
