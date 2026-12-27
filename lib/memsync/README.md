# メモリの共有

どの PC の Claude Code と Codex でも、同じメモリと引き継ぎメモを使えるようにする。

<img src="../../docs/images/memory-sync.svg" alt="構成図。PC の Claude Code と Codex が ~/ai-memory を読み書きし、GitHub の非公開リポジトリ ai-memory を通して、ほかの PC と自動で同期する。Web 版は読むだけ" width="880">

- 同期は全部自動。人も AI も git コマンドを使わない
- 裏で動き続けるサービスは無い。Claude Code と Codex のフックが動かす

## 共有するもの

| フォルダ | 中身 |
|---|---|
| `memory/` | 長く効く事実（好み、過去の指摘、機材の情報）。索引は `MEMORY.md`（毎回読む）と `index-<プロジェクト>.md`（そのフォルダで始めた時だけ読む） |
| `handoff/` | タスクごとの引き継ぎメモ。終わると `done/` に移る |

## いつ、何が起きるか

| いつ | 起きること |
|---|---|
| セッションを始めた時 | 最新を取り込み、未完了の引き継ぎメモの一覧を AI に見せる |
| 指示を出した時 | ほかの PC で増えた、変わったメモを AI に知らせる |
| メモを書いた時 | すぐに GitHub へ送る |
| 返答が終わった時 | 引き継ぎメモに、ブランチや未コミットのファイルを書き足す |
| 返答から 10 分、指示が無い時 | 作業が進んでいれば、AI が引き継ぎメモを書く（Claude Code だけ） |

## 困った時

| 症状 | すること |
|---|---|
| メモが届かない | ログ `~/.claude/state/memory-sync/sync.log` を見る |
| 今すぐ同期したい | `python3 ~/.claude/hooks/memory_sync.py sync` |
| `.conflict-<PC 名>.md` ができた | 2 台で同じメモを書き換えた。AI が次の指示の時に 1 つにまとめる |
| 「秘密らしき文字列」と出た | そのメモは送られていない。鍵やトークンを消して書き直す |
| オフライン | 何もしなくてよい。つながった後、次に使った時に送られる |

## 始める、止める

- 始める: `sh ~/dotfiles/setup.sh claude codex`
- 止める: `settings.json` から `autoMemoryDirectory` と `memory_sync.py` のフックを外す

細かい仕様は [design.md](design.md)。
