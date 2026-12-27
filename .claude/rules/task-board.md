# タスクボード

ユーザーのタスクは Artifact「毎朝タスクボード」で管理する。ユーザーは仕事始めにこれを見て、その日にやることを決める。

- URL: https://claude.ai/artifact/FCjrSV3hjR6bHcWjCwkCQ5
- データは Artifact のデータベースにあり、`ArtifactData`（`ToolSearch` で `select:ArtifactData`）で読み書きする。ページの再発行は不要
- フィールドの形は既存のタスクに合わせる。同期の規則は routine のプロンプトにある

## 更新するとき

セッション中の作業でタスクの状態が変わったら、区切りのよいところでボードを更新する。更新したことは一言伝える。

- タスクが終わった（PR を作成した、レビューを投稿した、実機確認が済んだ、文書を提出した）: `status` を `done`、`done_at` を現在時刻、`today` を `false` にする
- 途中まで進んだ、相手待ちになった: `status`、`next`、`waiting_on` を書き直す
- 新しい作業が生まれた（あとでやると決めたこと、頼まれたこと、見つけた不具合）: タスクを追加する
- ユーザーが優先度や期限を口にした: その通りに直す

## 守ること

- 書く前に対象の文書を読み、`if_version` を付ける。ユーザーの編集を上書きしない
- `updated_at` に現在時刻（UTC の ISO 8601）、`updated_by` に `claude` を入れる
- `updated_by` が `me` のタスクの `priority`、`today`、`title` は、ユーザーに言われたとき以外は変えない。例外: Claude が下書きを作り、ユーザーの確認を待つタスクは、`today` を true にしてよい（朝に最初に見てもらうため。patrol スキル）
- `status` が `dropped` のタスクはユーザーが削除したもの。復活させない
- 数回のツール呼び出しで済むので、サブエージェントには委譲しない

## GitHub との同期

クラウドの routine「タスクボード同期」が、平日 8:00〜22:00 の毎時に行う（GitHub の変化と、Slack の未返信の依頼）。土日は動かない。検索に出ないリポジトリ（メモリ `task-board-artifact`）のタスクは、手で更新する。ローカルの常駐サービスは使わない。

「今日のタスク」「ボードを同期して」と言われた時と、同期の規則を変える時は、`~/dotfiles/.claude/reference/task-board-sync.md` を読む。
