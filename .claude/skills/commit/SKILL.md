---
name: commit
description: 現在のステージング済み・未コミットの変更で Git コミットを作成する。ユーザーが「コミットして」「commit して」と依頼した時、`/commit` と入力した時、または実装タスクの区切りで Claude が自分からコミットする時に使用する。
---

# コミット作成スキル

現在の変更を Conventional Commits 形式の英語メッセージでコミットする。コミットは承認なしで行う。`git push` はユーザーの許可を得た場合のみ行う。

## 1. コンテキスト収集

以下を Bash ツールで並列実行し、現在の状態を把握する。

- 現在のブランチ: `git branch --show-current`
- デフォルトブランチの確認: `git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|refs/remotes/origin/||'`
- ステージング済み・未コミット・未追跡ファイルの確認: `git status --short`
- ステージング済みの差分: `git diff --cached`
- 未ステージングの差分: `git diff`
- 直近のコミット履歴（メッセージのスタイル参考）: `git log --oneline -10`
- remote の URL: `git remote get-url origin` と `git remote get-url upstream 2>/dev/null`

以降の「owner」は remote URL のリポジトリ名の直前の部分を指す（`git@github.com:gakutasu/dotfiles.git` や `https://github.com/gakutasu/dotfiles.git` なら `gakutasu`）。

## 2. 前提確認

以下の条件を確認し、問題がある場合は**作業を中断してユーザーに報告**すること。

- **デフォルトブランチ（`main` / `master`）への直接コミットは、origin の owner が `gakutasu` の場合のみ許可**
  - origin の owner が `gakutasu` 以外で、現在のブランチがデフォルトブランチの場合は中断し、作業ブランチへの切り替えを案内する
- コミット対象の変更が存在しない場合は中断する
- `.env` や認証情報など、秘匿情報を含む可能性のあるファイルがステージングされている場合は警告し、明示的な承認を得る

## 3. コミット範囲の確認

- ステージング済みの変更がある場合: ステージング済みのもののみをコミット対象とする
  - その中に、このセッションで自分が変更しておらず、ユーザーの依頼にも含まれないファイルがある場合は、ユーザーに確認する
- ステージング済みの変更がない場合: このセッションで自分が変更したファイルだけを `git add <file>` でステージングする
  - 自分が変更していないファイルの変更（ユーザーや別のセッションの作業）は含めない
  - どれが対象か判断できない場合だけ、ユーザーに確認する
  - `git add -A` / `git add .` は使用しない（秘匿ファイルや意図しないファイルの混入を防ぐため）

## 4. フック

`--no-verify` は付けない。全リポ共通の pre-commit フック（`~/.git_template/hooks/pre-commit`、dotfiles で管理）が、remote の owner を見て自分で決める（2026-12-21 ユーザーの指示）。

| origin の owner | フックの動作 |
|---|---|
| `sbgisen`、`sbgisen-confidential` | 実行する |
| `gakutasu` | 実行する。リポジトリに独自の設定が無い時は、仕事用の設定から著作権表記の規則（ruff の CPY）だけを外す |
| 上の 2 つで、`upstream` remote の owner がそれ以外（fork） | スキップする |
| それ以外、remote 無し | スキップする |

- 個人のリポジトリでも、lint とフォーマッタの指摘は直す。著作権表記は足さない
- `~/.git_template` が dotfiles へのリンクでないマシンでは、この判定が効かない。その時はユーザーに伝える（`sh ~/dotfiles/modules/git.sh` でリンクされる）

## 5. コミットメッセージ作成

**形式: Conventional Commits（英語、subject のみの 1 行）**

```
<type>: <subject>
```

**body は一切書かない**。`-m` は 1 回のみ使用し、複数行メッセージにしない。

**type の選択肢:**

- `feat` — 新機能の追加
- `fix` — バグ修正
- `docs` — ドキュメントのみの変更
- `style` — コードの動作に影響しない変更（フォーマット等）
- `refactor` — 機能追加・バグ修正を伴わないコード変更
- `perf` — パフォーマンス改善
- `test` — テストの追加・修正
- `build` — ビルドシステムや依存関係の変更
- `ci` — CI 設定の変更
- `chore` — その他の雑多な変更

**メッセージ作成方針:**

- subject は英語の命令形・現在形で記述（例: `Add user authentication`, `Fix null pointer exception`）
- subject の末尾にピリオドを付けない
- subject は 30 文字以内を目安に、簡潔にまとめる
- body は書かない（背景・経緯は PR 本文や issue に記載する）

## 6. コミット実行

承認は取らずに実行する（2 の秘匿情報の警告に当たる場合を除く）。メッセージは 1 行のみ。

```
git commit -m "<type>: <subject>"
```

完了後に `git status` で結果を確認し、次の形式で 1 回だけ伝える。

```
コミット: <type>: <subject>（<ブランチ>、<ファイル数> ファイル、フック <実行 / スキップ>）
```

## 7. push

push はユーザーの許可を得た場合のみ実行する。依頼の時点で push を明示的に許可されている場合は、それを許可とみなす。

- 同じタスクで PR を作る場合は、ここでは聞かない。pr skill のプレビューで、push と投稿をまとめて 1 回で承認を得る
- それ以外は、タスクの最後にまとめて 1 回だけ聞く。コミットのたびには聞かない

## 注意事項

- **`git push` はユーザーの許可なしに行わない**。force push は行わない
- `--no-verify` などフックをスキップするオプションは、ユーザーが認めた時だけ使う
- `--amend` は使用しない（新しいコミットを作成する）
- フックを実行して pre-commit が失敗した場合は原因を調査・修正し、再ステージングして新しいコミットを作成する
