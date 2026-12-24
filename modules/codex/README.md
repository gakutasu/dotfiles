# codex

Codex CLI。Claude Code の設定を Codex に写す（Claude → Codex の一方向）。

| Claude Code | Codex |
|---|---|
| `CLAUDE.md` | `~/.codex/AGENTS.md`（リンク） |
| スキル、プラグインのコマンド | `~/.agents/skills/` |
| フック | `~/.codex/hooks.json` |
| 権限の `Bash(xxx *)` | `~/.codex/rules/claude.rules` |
| `~/ai-memory` | `config.toml` の `writable_roots` |

- [claude](../claude/README.md) の後に実行する（プラグインの場所を読む）
- スキル、フック、プラグインが変わると、[systemd](../systemd/README.md) の `codex-sync` が自動で写す
- 手で写すには `sh ~/dotfiles/setup.sh codex`
- フックが変わった時だけ、Codex の `/hooks` で承認が要る。Codex の安全の仕組みなので自動化しない

## 写さないもの

| もの | 理由 |
|---|---|
| `~/.claude/hooks/` のフック（`memory_sync.py` を除く） | Claude Code 専用 |
| `asyncRewake`、`if` を使うフック | Codex に同じ仕組みが無い |
| `Bash(python3)` のような完全一致の許可 | Codex では許可の範囲が広がる |
| codex プラグイン | Codex 自身を呼ぶもの |
| superpowers | Codex の公式版を入れる |

- 写したものは `~/.codex/claude-sync.json` に記録する。Claude 側で消えたら消し、記録に無いものには触らない
- VS Code の外でもサンドボックスが動くよう、AppArmor の設定（`etc/apparmor.d/bwrap`）を入れる
