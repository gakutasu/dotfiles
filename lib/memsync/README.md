# メモリと引き継ぎメモの共有

複数のマシンの Claude Code と Codex で、次の 2 つを共有する。保存先は GitHub の private リポジトリ `gakutasu/ai-memory`、手元の clone は `~/ai-memory`。中身は Markdown だけで、特定のツールに依存しない。

- `memory/`: メモリ。索引は `MEMORY.md`。Claude Code には `settings.json` の `autoMemoryDirectory` でここに保存させる
- `handoff/`: 引き継ぎメモ。タスクごとに、どこまでやったか、実装の意図、実機で確認したい点を書く。書き方は `.claude/rules/handoff.md`。終わったメモは `handoff/done/` に移る

同期はフック(`.claude/hooks/memory_sync.py`、処理は `lib/memsync/`)が行う。常駐するサービスは無い。利用者も AI も git コマンドを使わない。

| フック | 動き |
| --- | --- |
| SessionStart | 取り込む(最大 4 秒待つ)。未完了の引き継ぎメモの一覧と、取り込みで届いたメモを文脈に差し込む |
| UserPromptSubmit | 取り込む。前回の差し込みから増えた・変わったメモを 1 件 1 行(最大 10 行)で差し込む |
| PostToolUse(Write / Edit) | `~/ai-memory` への書き込みなら、裏で送り出す。それ以外は、編集したファイルを記録する(引き継ぎメモに書くリポジトリの割り出しに使う) |
| PostToolUse(Read) | 引き継ぎメモを読んだセッションを、そのメモに結び付ける |
| Stop | 引き継ぎメモの「機械が書く部分」(リポジトリ、ブランチ、直近のコミット、未コミットのファイル)を更新し、未送信の変更を裏で送り出す |
| Stop(`asyncRewake`) | 返答から 10 分、次の指示が無く、メモの更新後にファイルを編集していれば、Claude を起こして引き継ぎメモを書かせる |

取り込みと送り出しは 1 つの操作(commit → fetch → merge → push)で、切り離したプロセスが `flock` の下で行う。フック自体は約 0.05 秒で戻る。

- 指示を待たせない: 直前の取り込みから 60 秒以内は取り込まない。5 分以内は裏で取り込み、届いた分は次の指示で差し込む。5 分を超えていた時だけ、最大 4 秒待つ
- ssh の接続は使い回す(`GIT_SSH_COMMAND` に `ControlMaster`。このリポジトリの git 操作だけで、`~/.ssh/config` は変えない)。ssh のプロセスが 1 つ残る
- 衝突: `MEMORY.md` は `merge=union` で両側の行を残し、取り込みの後に重複と消えたファイルの行を片付ける。それ以外のファイルは、相手側の版を元の名前に置き、手元の版を `<名前>.conflict-<マシン名>.md` に残して、Claude に 1 つにまとめさせる
- 秘密の検査: commit するのは、ステージした内容に秘密鍵のブロックやトークン(GitHub、Anthropic、OpenAI、AWS、Slack)の形が無いファイルだけ。該当したファイルは送らず、デスクトップ通知と次の指示の文脈で知らせる。push の前にも、未送信のコミットをもう一度検査する
- 失敗(オフライン、認証失敗)しても指示は止まらない。3 回続けて失敗すると、次の指示の文脈に出る
- 自動追記は、対話セッション(端末、VS Code 拡張)だけで動く。`claude -p` とサブエージェントでは動かない。返答から 10 分以内にセッションを閉じた時は残らない(機械が書く部分は、直前の Stop の時点まで残る)

状態とログは `~/.claude/state/memory-sync/` にある(`sync.log`、`global.json`、`sessions/`)。手で同期するには `python3 ~/.claude/hooks/memory_sync.py sync` を実行する。

新しいマシンでは、`setup.sh` が GitHub へのログインの後に clone する。`~/ai-memory` が無いマシンでは、フックは何もしない。`~/ai-memory` が clone の前に作られていた場合(`autoMemoryDirectory` を見た Claude Code が作る)、中身を `~/ai-memory.pre-clone.<日時>` に退避して clone し、clone に無いファイルを戻す。

止めるには、`settings.json` から `autoMemoryDirectory` と `memory_sync.py` のフックを外す。

## Codex

`lib/codex_sync.py` が同じフックを `--harness=codex` 付きで `~/.codex/hooks.json` に写す(変更のたびに自動。手では `sh ~/dotfiles/setup.sh codex`)。Claude Code との違いは次のとおり。

- Codex は索引も rule も自分では読まない。SessionStart のフックが、`MEMORY.md` の先頭(Claude Code が読むのと同じ 200 行または 25KB)と、メモリの書き方、引き継ぎメモの rule の場所を差し込む。全文を渡すため、このフックにだけ `additionalContextLimit: 0` を付ける
- Codex のサンドボックスは作業フォルダの外に書けない。`codex_sync.py` が `~/.codex/config.toml` に `[sandbox_workspace_write]` の `writable_roots` として `~/ai-memory` を足す(このテーブルが既にある時と、権限プロファイルを使っている時は変えずに警告を出す)。`.git` は読み取り専用のままで、git の操作はサンドボックスの外で動くフックが行う
- 書き込みの検出は `apply_patch` のパッチ本文から行う。シェル経由(`cat >`、`sed -i`)の書き込みはその場では分からず、ターンの終わり(Stop)に送り出す。この場合、書いたセッション自身に「変わったメモ」として 1 度差し込まれる
- 自動追記(`asyncRewake`)と、Read での結び付け(`if`)は Claude Code の仕組みなので写さない
- フックを写した後は、Codex の起動時の確認か `/hooks` で一度承認する。`hooks.json` の中の並びが変わるので、既存のフックも承認し直しになる

## Web 版(claude.ai、ChatGPT)

ローカルのファイルは読めないので、GitHub のリポジトリを読ませる。claude.ai は GitHub 連携(チャットに添付するか、プロジェクトのナレッジに取り込む。更新は手動)、ChatGPT は GitHub アプリで読める。どちらも読み取りだけで、ここのフックは関係しない。リポジトリの `README.md` に読み方(索引は `memory/MEMORY.md`、引き継ぎメモは `handoff/`)を書いてある。

テスト: `python3 -m unittest discover -s tests/memsync -t .`(ネットワーク不要。bare リポジトリと 2 つの clone で、取り込み、送り出し、衝突、秘密の検査、オフラインを確かめる)
