# dotfiles

Ubuntu の PC を、コマンド 1 つでいつもの環境にする。

```mermaid
flowchart LR
  S(["setup.sh"]) --> L["設定ファイル<br>ホームにリンク"]
  S --> A["アプリ<br>Chrome・VS Code など"]
  S --> R["ROS 2<br>+ ビルド用コマンド"]
  S --> C["AI<br>Claude Code・Codex"]
```

## 導入

先に SSH 鍵を GitHub に登録しておく。

```sh
git clone git@github.com:gakutasu/dotfiles.git ~/dotfiles
sh ~/dotfiles/setup.sh                # 全部入れる
sh ~/dotfiles/setup.sh claude codex   # 選んだモジュールだけ
```

- 何度実行してもよい。アプリの更新も同じコマンド
- 元の設定ファイルは `*.backup.<日時>` に残る
- 途中で sudo のパスワードを聞かれる

## モジュール

| 分類 | 名前 | 内容 |
|---|---|---|
| デュアルブート | `rtc` `grub` | 時計を Windows に合わせる、前回の OS を起動メニューで選んでおく |
| 本体 | `network` `audio` `systemd` | Wi-Fi の省電力オフ、マイクの調整、sshfs の自動マウント |
| 日本語入力 | `japanese` | ibus-mozc |
| 開発 | `git` `cli-tools` `terminator` `vscode` `nodejs` | エディタ、端末、コマンド類 |
| ROS 2 | `ros2` | Ubuntu の版に合う LTS、CycloneDDS |
| アプリ | `chrome` `slack` `gitkraken` `vlc` `simplescreenrecorder` `solidcraft` | ブラウザ、チャット、Git、動画、録画、CAD |
| AI | `claude` `claude-handoff` `codex` | CLI、設定、プラグイン、通知 |

## 導入の後にすること

| いつ | すること |
|---|---|
| 再起動の案内が出た | 再起動する |
| ROS 2 を入れた | 新しい端末を開く |
| Codex を初めて使う | `codex login`、Codex の中で `/hooks` を承認 |
| SolidCraft を初めて使う | 一度開いて閉じ、`sh ~/dotfiles/setup.sh solidcraft` をもう一度 |
| スキル、フック、プラグインを足した | `sh ~/dotfiles/setup.sh codex` で Codex にも反映 |

## ROS 2 のコマンド

| コマンド | 動き |
|---|---|
| `cb` | ワークスペース全体をビルド |
| `cb <パッケージ>` | 指定したパッケージを、依存ごとビルド |
| `cbt` | 今いるパッケージを、依存ごとビルド |
| `rosclean [パッケージ]` | ビルド結果を消す |
| `rosdep install` | 足りない依存を入れる |
| `rossource` | ワークスペースを読み込む |
| `rtop` | ROS のノード名が出る htop |
| `roskill` | 名前に `ros` を含むプロセスをすべて強制終了（ROS 以外も止まる） |

## フォルダ

```
setup.sh       入口
modules/       モジュール（1 つ 1 ファイル）
lib/           共通の処理
.config/ etc/  アプリとシステムの設定
.claude/       Claude Code の設定
```

## もっと詳しく

| 文書 | 中身 |
|---|---|
| [.claude/README.md](.claude/README.md) | AI の構成の地図 |
| [docs/design.md](docs/design.md) | 各モジュールの細かい動き、設計の理由、メモリの同期 |
