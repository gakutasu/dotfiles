# メモリの共有の仕様

使い方は [README](README.md)。値は `config.py` にある。

## フック

入口は `.claude/hooks/memory_sync.py`。フック自体は約 0.05 秒で戻り、git は切り離したプロセスで動く。

| フック | 動き |
|---|---|
| SessionStart | 取り込む。未完了の引き継ぎメモの一覧と、届いたメモを文脈に差し込む |
| UserPromptSubmit | 取り込む。増えた・変わったメモを 1 件 1 行、最大 10 行で差し込む |
| PostToolUse（書き込み） | `~/ai-memory` の中なら送り出す。外なら、編集したファイルを記録する（メモに書くリポジトリを割り出すため） |
| PostToolUse（Read） | 読んだ引き継ぎメモと、セッションを結び付ける |
| Stop | メモの「機械が書く部分」を更新し、未送信の変更を送り出す |
| Stop（`asyncRewake`） | 10 分後に Claude を起こし、引き継ぎメモを書かせる |

## 同期

取り込みと送り出しは 1 つの操作（commit → fetch → merge → push）。`flock` で 1 つずつ動く。

| 直前の取り込みから | 指示を出した時の動き |
|---|---|
| 60 秒以内 | 取り込まない |
| 5 分以内 | 裏で取り込み、次の指示で差し込む |
| 5 分より後 | 最大 4 秒待つ |

- ssh の接続を使い回すため、ssh のプロセスが 1 つ残る。`~/.ssh/config` は変えない
- 失敗しても指示は止まらない。3 回続くと、次の指示の文脈に出る

## プロジェクトごとの索引

- `memory/index-<プロジェクト>.md` の 1 行目に `<!-- paths: albion, albion_robot -->` と書く。ホームからの相対パス
- 作業フォルダがそのパスの中か親にある時、SessionStart で中身を差し込む。ホームで始めた時は差し込まない
- 目安は 6,500 文字まで。超えると警告が出る
- Claude Code は、フックの出力が 10,000 文字を超えると先頭の 2KB しか見せない。合計が 9,500 文字を超える時は、長い行を縮め、索引の後ろから省く。警告、変わったメモ、引き継ぎメモは先に置く
- 衝突は git の union マージで両方の行を残す。`~/ai-memory/.gitattributes` に `memory/index-*.md merge=union` が要る
- サブエージェントには入らない。依頼文で索引のパスを渡す

## 衝突

| ファイル | 直し方 |
|---|---|
| `MEMORY.md`、`index-*.md` | 両方の行を残し、重複と、消えたファイルの行を片付ける |
| それ以外 | 相手の版を元の名前に置き、手元の版を `<名前>.conflict-<PC 名>.md` に残す。AI が 1 つにまとめる |

## 秘密の検査

- 秘密鍵と、GitHub、Anthropic、OpenAI、AWS、Slack のトークンの形を探す
- 見つかったファイルは commit せず、デスクトップ通知と文脈で知らせる
- push の前に、未送信のコミットをもう一度検査する

## 引き継ぎメモの自動追記

- 動くのは、端末と VS Code の対話セッションだけ。`claude -p` とサブエージェントでは動かない
- メモの更新より後に、ファイルを編集していた時だけ書く
- 10 分以内にセッションを閉じると書かれない。機械が書く部分は、最後の返答の時点まで残る

## 新しい PC

- `setup.sh` が、GitHub へのログインの後に clone する
- `~/ai-memory` の clone が無い間、フックは何もしない
- clone の前に Claude Code がフォルダを作っていたら、`~/ai-memory.pre-clone.<日時>` に退避して clone し、clone に無いファイルを戻す

## Codex との違い

`lib/codex_sync.py` が、同じフックを `--harness=codex` 付きで `~/.codex/hooks.json` に写す。

| 項目 | Codex での動き |
|---|---|
| 索引とルール | 自分では読まないので、SessionStart で差し込む（`MEMORY.md` の先頭 200 行か 25KB、書き方、ルールの場所）。全文を渡すため `additionalContextLimit: 0` を付ける |
| 書き込みの許可 | `config.toml` の `writable_roots` に `~/ai-memory` を足す。同じテーブルか権限プロファイルが既にあれば、変えずに警告する |
| git | サンドボックスの外のフックが行う。`.git` は読み取り専用のまま |
| 書き込みの検出 | `apply_patch` から読む。シェルでの書き込みは、返答の終わりに送る。この時は、書いた本人にも 1 度「変わったメモ」と出る |
| 自動追記、Read の結び付け | 無い（Claude Code だけの仕組み） |
| フックの承認 | フックが変わったら `/hooks` で承認する。並びが変わると、前からあるフックも承認し直し |

## Web 版

GitHub のリポジトリを読ませる。書き込みはできず、フックも動かない。

| サービス | 読ませ方 |
|---|---|
| claude.ai | GitHub 連携でチャットに添付するか、プロジェクトのナレッジに入れる。更新は手動 |
| ChatGPT | GitHub アプリ |

## ファイル

| 場所 | 中身 |
|---|---|
| `~/.claude/state/memory-sync/` | 状態とログ（`sync.log`、`global.json`、`sessions/`） |
| `tests/memsync/` | テスト。`python3 -m unittest discover -s tests/memsync -t .`（ネットワーク不要） |
