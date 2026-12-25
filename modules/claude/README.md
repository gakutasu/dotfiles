# claude

Claude Code。AI の構成の全体は [.claude/README.md](../../.claude/README.md)。

| 順 | すること |
|---|---|
| 1 | CLI を入れる（入っていれば更新）。未ログインならログイン |
| 2 | `.claude/` の設定を `~/.claude/` に、`claude-root-run`（root の承認ダイアログ）を `~/.local/bin/` にリンク |
| 3 | PC 全体の既定（モデルなど）を `/etc/claude-code/` に置く |
| 4 | メモリのリポジトリを `~/ai-memory` に clone（[仕組み](../../lib/memsync/README.md)） |
| 5 | 履歴とメモリの共通化を準備 |
| 6 | `settings.json` にあるプラグインを導入、更新 |

- 一部だけ入れる時は、[nodejs](../nodejs/README.md) も入れる（プラグインが使う）
- プラグインの変更は、Claude Code の再起動か `/reload-plugins` で効く

## 履歴とメモリの共通化

どのフォルダで開いても、同じ履歴とメモリを使う（保存先は `~/.claude/projects/all/`）。

```
setup.sh ─▶ 再起動 ─▶ Claude Code を開く ─▶ 古い履歴とメモリが裏で移る ─▶ 通知
```

- 履歴のタイトルには、作業フォルダが `【フォルダ】` の形で付く
- Claude Code v2.1.234 以降が要る
- 使用中の会話は動かさず、次に開いた時に移す
- 元のメモリは `memory.merged` という名前で残る。同じ名前で中身が違うメモリは上書きしない
- 移行中に `MEMORY.md` を書き換えると、その追記が消えることがある
- ssh のシェルには設定が渡らないことがある。その Claude Code からは、移した後の履歴が見えない

ログ: `~/.claude/migrate_history.log`
