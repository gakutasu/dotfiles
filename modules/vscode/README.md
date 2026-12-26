# vscode

VS Code と `python3-venv`。Microsoft の apt ソースから入れて更新する。

- リンクを VS Code の中ではなく、既定のブラウザで開く設定を、全プロファイルに入れる（`lib/vscode_settings.py`）
- Claude Code の会話は、作業の記録を折りたたんで表示する（同上）。`Ctrl+Alt+F` で切り替える
- 開発 PC だけ: Claude Code Usage に、2 台分のログを集めた場所を読ませる（同上。集めるのは [`claude-usage-merge`](../systemd/README.md)）
- ubuntu_setup が書いた古い `vscode.list` があれば消す
