# dotfiles

Ubuntu の PC を、コマンド 1 つでいつもの環境にする。

<img src="docs/images/architecture.svg" alt="構成図。GitHub の dotfiles を PC に clone し、setup.sh が AI、アプリ、開発、本体の設定をまとめて入れる。ai-memory は AI と自動で同期し、スマホに通知し、ロボットを自動でマウントする" width="880">

## 導入

```sh
sudo apt install -y git
git clone https://github.com/gakutasu/dotfiles.git ~/dotfiles
sh ~/dotfiles/setup.sh
```

- 入力は最初だけ。sudo のパスワード、SSH 鍵、GitHub・Claude・Codex のログイン（済んだものは聞かない。Ctrl-C で飛ばせる）
- 手作業が残った時は、最後に表示される
- 何度実行してもよい。アプリの更新も同じコマンド
- 元の設定ファイルは `*.backup.<日時>` に残る

一部だけ入れる時は、名前を並べる。

```sh
sh ~/dotfiles/setup.sh vscode ros2
```

## モジュール

名前を押すと、詳しい説明に飛ぶ。

| 分類 | 名前 | 内容 |
|---|---|---|
| **デュアルブート** | [rtc](modules/rtc/README.md) | 時計を Windows に合わせる |
|  | [grub](modules/grub/README.md) | 前回の OS を、起動メニューの初期選択にする |
| **本体** | [network](modules/network/README.md) | Wi-Fi の省電力を切る |
|  | [audio](modules/audio/README.md) | 内蔵マイクの音割れを防ぐ（ノート PC） |
|  | [japanese](modules/japanese/README.md) | 日本語入力（ibus-mozc） |
|  | [systemd](modules/systemd/README.md) | sshfs の自動マウントなど、裏の自動処理 |
| **開発** | [git](modules/git/README.md) | git、GitHub CLI、SSH 鍵、フック |
|  | [cli-tools](modules/cli-tools/README.md) | fzf、ag、tmux、nmap など |
|  | [terminator](modules/terminator/README.md) | 端末 |
|  | [vscode](modules/vscode/README.md) | VS Code |
|  | [nodejs](modules/nodejs/README.md) | Node.js の LTS |
|  | [ros2](modules/ros2/README.md) | ROS 2 と、`cb` などのビルド用コマンド |
| **アプリ** | [chrome](modules/chrome/README.md) | Google Chrome |
|  | [slack](modules/slack/README.md) | Slack |
|  | [gitkraken](modules/gitkraken/README.md) | GitKraken |
|  | [vlc](modules/vlc/README.md) | VLC、ffmpeg |
|  | [simplescreenrecorder](modules/simplescreenrecorder/README.md) | 画面の録画 |
|  | [solidcraft](modules/solidcraft/README.md) | 3D CAD。AI から操作できる |
| **AI** | [claude](modules/claude/README.md) | Claude Code、プラグイン、メモリ |
|  | [claude-handoff](modules/claude-handoff/README.md) | 下書きの通知、GitHub の札 |
|  | [codex](modules/codex/README.md) | Codex。Claude Code の設定を写す |

## 仕組みを知りたい時

| 文書 | 中身 |
|---|---|
| [AI の構成](.claude/README.md) | Claude Code、Codex、パトロールのつながり |
| [メモリの共有](lib/memsync/README.md) | メモリと引き継ぎメモを、PC の間で同期する仕組み |
