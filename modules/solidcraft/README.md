# solidcraft

3D CAD の SolidCraft。Claude Code と Codex から操作できるようにする。

| すること | 中身 |
|---|---|
| 本体 | 公式の AppImage を `~/.local/bin/solidcraft` に置く |
| 設定 | `etc/solidcraft/profile.json` を、初回の起動で 1 回だけ適用 |
| 初回の起動 | 設定ファイルを作るため、数秒だけ画面を開いて閉じる |
| 保存先とエージェント接続 | `~/Documents/SolidCraft`、オン |
| アプリ内のチャット | Claude Code 用のアダプタ（`claude-agent-acp`）を入れる |
| MCP | Claude Code と Codex に `solidcraft` を登録 |

- 更新: アプリの「Update now」か、`sh ~/dotfiles/setup.sh solidcraft`
- [nodejs](../nodejs/README.md)、[claude](../claude/README.md)、[codex](../codex/README.md) の後に実行する
- 上部の「Managed by <ユーザー名>」は、設定をポリシーで配っているため

## 設定を変えたら

1. Preferences › General › Settings profiles で Save
2. Export… で `etc/solidcraft/profile.json` を上書きし、コミットする
3. ほかの使用中の PC では、同じ画面の Import… で読み込み、Active profile で切り替える

- PC ごとの設定（ウィンドウの位置、単位、グラフィックス、AI）は入らない。`~/.local/share/solidcraft/app.ron` に残る

## MCP の登録

- Claude Code には `--allow-path ~/Documents/SolidCraft` を付ける。無いと、一時フォルダしか読み書きできない
- アプリも、画面を開くたびに見つけた AI クライアントへ登録を書く。止めるには Settings › Assistant の「Make SolidCraft available to AI apps on this computer」を切る
