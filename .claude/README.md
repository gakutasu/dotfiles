# AI の構成

Claude Code と Codex を、どう組み合わせて動かしているかの地図。細かい仕様は、表の「詳しく」の列のファイルにある。

このフォルダは `setup.sh claude` で `~/.claude/` にリンクされる（`CLAUDE.md`、`settings.json`、`skills`、`rules`、`agents`、`hooks`）。どの PC でも同じ設定になる。この README はリンクされない。

## 全体図

```mermaid
flowchart LR
  subgraph PC["各 PC（ノート PC、開発 PC）"]
    DOT["dotfiles/.claude<br>CLAUDE.md・rules・skills・hooks"] -- リンク --> HOME["~/.claude"]
    HOME --> CC["Claude Code<br>対話のセッション"]
    HOME -- "codex_sync.py で写す" --> CX["Codex"]
    MEM["~/ai-memory<br>メモリ・引き継ぎメモ"]
  end
  subgraph DEV["開発 PC だけ"]
    PATROL["パトロールのセッション<br>（常駐、見回りと割り振り）"]
    BG["裏のセッション<br>（下書きごと）"]
  end
  subgraph CLOUD["クラウド"]
    GH["GitHub"]
    AIM["ai-memory<br>（非公開リポジトリ）"]
    BOARD["毎朝タスクボード<br>（Artifact）"]
    RT["routine<br>タスクボード同期"]
  end
  CC -- 相談 --> CX
  CC -- フックが同期 --> MEM
  PATROL -- フックが同期 --> MEM
  MEM <-->|git| AIM
  PATROL -- 見回り --> GH
  PATROL -- 割り振り --> BG
  BG -- "下書き・保留中のレビュー" --> GH
  BG --> BOARD
  PATROL -- 朝のまとめ --> BOARD
  CC --> BOARD
  RT -- "毎時、GitHub と Slack を反映" --> BOARD
```

## 登場するもの

| もの | どこで動くか | 役割 | 詳しく |
|---|---|---|---|
| 対話のセッション | 各 PC の VS Code | ユーザーと一緒に作業する | `CLAUDE.md`、`rules/` |
| パトロール | 開発 PC（systemd → tmux） | GitHub を見回り、下書きを裏のセッションに割り振る。期日の来た作業も始める | `skills/patrol/` |
| 離席中の自走 | 対話のセッション | ユーザーがいない間、頼まれた作業を進める | `skills/away/` |
| ワーカー | VS Code の外（systemd） | 離席中の作業を別のセッションで並列に進める | `.local/bin/claude-away-worker.sh` |
| Codex | 各 PC | 相談役（読むだけ）。設定は Claude から写す | `skills/codex-consult/`、`lib/codex_sync.py` |
| ai-memory | GitHub と各 PC の `~/ai-memory` | メモリと引き継ぎメモを PC 間で共有する | [lib/memsync](../lib/memsync/README.md) |
| タスクボード | claude.ai の Artifact | ユーザーのタスクの一覧。朝に見る | `rules/task-board.md` |
| routine | claude.ai のクラウド | 平日 8〜22 時の毎時、GitHub と Slack の変化をボードに写す | `reference/task-board-sync.md` |

## パトロールの 1 日

```mermaid
flowchart TD
  S["systemd: claude-patrol.service"] --> T["tmux -L patrol"] --> L["claude-patrol.sh<br>落ちたら起動し直す"] --> C["claude /patrol<br>（sonnet、離席モード固定）"]
  C -- 起動 --> W["watch.py<br>LLM を使わない監視役"]
  W -- "通知 60 秒ごと<br>PR の head 10 分ごと" --> GH["GitHub"]
  W -- 変化か、枠を始める時刻で終わる --> C
  C -- "割り振り<br>claude-handoff-notify" --> N["裏のセッション<br>（Opus）"]
  N --> D["下書き<br>handoff/*-review.md<br>保留中のレビュー"]
  N --> B["タスクボード"]
  N -- ntfy --> P["スマホ"]
```

| いつ | すること |
|---|---|
| 変化があった時 | 監視役がパトロールを起こす。パトロールは裏のセッションに下書きを頼む |
| 毎時（既定は 13 分） | 予約の見回り。取りこぼしを拾う |
| 7 時、12 時、17 時 | 5 時間の利用枠を始める。7 時は新しいセッションで始まる |
| 平日 7:20 | 朝のまとめをボードに書く。期日（`patrol_due`）の来た作業をサブエージェントに任せ、結果を通知する |
| 月曜 7:40 | 週次の見直し（パラメータの調整、週報） |
| 1〜7 時 | 休み。セッションを終わらせる |

パトロールは、見回り、作業の割り振り、結果の記録（メモ、タスクボード）と通知を行う。期日の来た作業はサブエージェントに任せる。下書きと保留中のレビューは裏のセッション（`skills/patrol/draft-session.md`）。投稿（レビューの Submit、ドラフトでない PR の作成）は、ユーザーが見て決める。

- パラメータ（間隔、上限）と週報は、運用メモ `~/ai-memory/handoff/dotfiles-patrol.md` にある。パトロールの動きを追う時は、ここを最初に読む
- `claude-patrol.service` は `setup.sh` では有効にならない。常に電源の入っている 1 台（開発 PC）でだけ、手で `systemctl --user enable --now claude-patrol` する

## フック

フックは、モデルが規則を守るかに頼らずに効く部分。登録は `settings.json`。

| フック | いつ | すること |
|---|---|---|
| `bash_guard.py` | ツールを使う前 | 実機側でのビルドと worktree を常に拒否する。離席モードでは、さらに下の表のものを拒否する |
| `memory_sync.py` | 開始、指示、編集、終了 | `~/ai-memory` を取り込み、送り出す。増えたメモを文脈に差し込む |
| `readme_check.py` | `git push` の前 | Haiku が README と差分を見比べる（約 1 分）。食い違いと確認の失敗は 1 回だけ止め、元のセッションが確かめて直す。コミットと同じコマンドの push と、変数で場所を書いた push は、書き直すまで止める。パトロールの裏のセッションの push は、`fix_ws.py` が同じように確かめる |
| `skill_redirect.py` | スキルを呼ぶ前 | brainstorming を断り、設計の相談ならグリリングを呼ぶよう伝える（離席モードでは、どちらも使わない） |
| `reask_on_message.py` | 質問（AskUserQuestion）を出している間 | ほかのセッションから連絡が届いたら、質問を一度閉じる。セッションは連絡を読んで聞き直す |
| `handoff_reask.py` | 再開、終了 | 下書きのセッションが VS Code に移った時や、同じ対象の次の依頼が来た時に、セッションを起こして聞き直させる |
| `session_title_prefix.py` | 指示、終了 | セッション名の先頭に作業フォルダを付ける |
| `migrate_history.sh` | 開始 | 古いフォルダ別の履歴を共通フォルダへ移す |

### 離席モード

| | ふだん | 離席モード |
|---|---|---|
| 入り方 | — | `: bash_guard away-on`（パトロールは最初から固定） |
| push、書き込む `gh` | 承認して実行（例外は `CLAUDE.md`） | 拒否 |
| root（`claude-root-run`） | ダイアログで承認して実行 | 使わない（`sudo`、`pkexec` は拒否） |
| ssh | 自由 | 開発 PC、GitHub、localhost だけ |
| 実機側 | 読み書き（ビルドは不可） | 読むだけ |
| GET と HEAD 以外の curl / wget | 実行 | 拒否 |
| Claude 自身の設定の書き換え、入れ子の `claude` | 実行 | 拒否 |
| 読む以外の MCP | 実行 | 許可したものだけ |

## ルールとスキル

| ルール（`rules/`） | 中身 |
|---|---|
| `implementation.md` | 実装は最初に 1 回合意し、あとは止まらない。別の文脈でレビューする |
| `task-execution.md` | サブエージェントに任せる時と任せない時 |
| `model-routing.md` | どの作業にどのモデルを使うか |
| `codex-consult.md` | Codex に相談する場面 |
| `task-board.md` | タスクボードの更新の仕方 |
| `handoff.md` | 引き継ぎメモの書き方 |
| `growing-rules.md` | 直された進め方を、ルールに書き足す |
| `answer-format.md` | 返答は表と図を多めに、文は短く、原始人の口調で |
| `github-posts.md` | PR の書き方（試用中。`pr` スキルの代わり） |
| `grilling.md` | 設計や実験の前に、決めることを質問で詰める |
| `writing.md` | AI らしい言い回しを避ける |
| `readme.md` | README と、リポジトリの中の文書の書き方 |
| `sessions.md` | ほかのセッションとの相談、引き渡し |

`rules/` は、会話のたびに全部読まれる。いつも要らない手順は `reference/` に置き、使う前に読む。

| 手順（`reference/`） | 読む時 |
|---|---|
| `build.md` | ビルドの前 |
| `root.md` | root 権限のコマンドの前 |
| `usage-limits.md` | パトロール、離席中の自走、週次の見直し |
| `review-compare.md` | 実装の後、Claude と Codex のレビューを比べる時 |
| `handoff-due.md` | 先の日付の作業をパトロールに任せる時 |
| `task-board-sync.md` | タスクボードをすぐ同期する時、同期の規則を変える時 |

| スキル（`skills/`） | 使う時 |
|---|---|
| `patrol` | パトロールのセッション。朝（`morning.md`）、週次（`weekly.md`）、下書き（`draft-session.md`、`draft-fix.md`）の手順は、その時だけ読む |
| `away` | 「外出するから自走しといて」など |
| `pr-review` | ほかの人の PR のレビュー |
| `issue`、`commit` | issue、コミットを作る |
| `pr` | `/pr` と打った時と、パトロールの裏のセッションだけ（ふだんの PR は `rules/github-posts.md` で書く。試用中） |
| `codex-consult` | Codex に相談する |
| `doc-style` | 人に渡す PDF、スライド、Web を作り、渡す前に確かめる。HTML スライドのひな形（`slide/`）付き |
| `now` | 呼び出すものではない。作業中の内容を、会話の下に 1 行で出す部品 |

## モデルの使い分け

| モデル | 任せる作業 |
|---|---|
| `opus` | 実装、レビュー、調査、設計の判断（迷ったらこれ） |
| `sonnet` | 見回り、検索、要約、ボードの記入（パトロールのメインもこれ） |
| `haiku` | 一覧の取得、形式の変換 |

セッションの既定のモデルは、PC 全体の設定 `etc/claude-code/managed-settings.d/50-defaults.json`（`opus`）が `settings.json` より優先される。前者は `modules/claude/setup.sh` が root で入れる。

利用率は `python3 ~/.claude/hooks/usage.py --line` で読む。枠が埋まってくると、パトロールと離席中の自走は新しい作業を始めない（`reference/usage-limits.md`）。

## 自分で直す仕組み

| 仕組み | いつ | 何を直すか | 詳しく |
|---|---|---|---|
| ルールを育てる | 対話中、ユーザーに直された時、同じ失敗を 2 回した時 | CLAUDE.md、ルール、スキルにその場で書き足してコミットする | `rules/growing-rules.md` |
| パトロールの週次の見直し | 月曜 7:40 | 記録を数えて律速を 1 つ挙げ、パラメータを変える | `skills/patrol/` の 5 |
| 期限付きの試行 | 決めた期限まで | PR をルール 1 枚で書く形と、グリリング（2027-01-18 に決める） | `rules/github-posts.md`、`rules/grilling.md` |
| 先の日付の作業 | メモの `patrol_due` の日 | パトロールが朝に始め、結果を通知とタスクボードに出す | `reference/handoff-due.md` |

```
記録を数える ─▶ 律速を 1 つ挙げる ─▶ 変える ─▶ 1 週間試す ─▶ 次の週報で採るか戻すか
                                    ├─ 自分で変える: パラメータ、patrol と model-routing の文
                                    └─ ユーザーに聞く: フック、settings.json、常駐の追加、費用が増えること
```

Web で読んだ案は、パラメータで試せる範囲だけ試す。手順の文を変える案は、週報でユーザーに聞く（外の文章が、無人のセッションの決まりを書き換えないようにするため）。

## Codex

```
Claude の設定 ──codex_sync.py──▶ Codex（CLAUDE.md、skills、hooks、権限）   一方向
Claude ──run.py──▶ codex exec（読むだけ、サンドボックス）──▶ 回答のファイル
```

- 相談は必ず `skills/codex-consult/run.py` を通す。読むだけの設定とモデルの許可リストを強制する
- サンドボックスは bwrap を使う。VS Code の外（パトロールなど）で動かすには、AppArmor の設定 `etc/apparmor.d/bwrap` が要る（`modules/codex/setup.sh` が入れる）

## 困った時

| 症状 | 見る所 |
|---|---|
| パトロールが動いていない | `systemctl --user status claude-patrol`、`tmux -L patrol attach`、`~/.claude/patrol/launcher.log` |
| パトロールが何をしたか | `~/.claude/patrol/log.jsonl`、タスクボード |
| メモリが届かない | `~/.claude/state/memory-sync/sync.log`、`python3 ~/.claude/hooks/memory_sync.py sync` |
| フックが効いているか | `: bash_guard status` を単独で打つ（拒否されて状態が出れば効いている） |
| ワーカーの様子 | `claude-workers-status -v` |
| `settings.json` のリンクが外れた | `claude-settings-relink.path` が戻す。`systemctl --user status claude-settings-relink.path` |
| 利用率 | `python3 ~/.claude/hooks/usage.py --line` |
