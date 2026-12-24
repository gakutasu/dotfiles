# systemd

裏で動く小さな自動処理（systemd のユーザーユニット）。

| ユニット | 動き |
|---|---|
| `sshfs-auto` | つながるロボットを自動でマウントし、切れたら外す |
| `codex-sync` | スキル、フック、プラグインが変わったら [Codex](../codex/README.md) に写す |
| `claude-settings-relink` | `~/.claude/settings.json` のリンクが外れたら戻す |
| `vscode-pets-default-patch` | VS Code の拡張 vscode-pets の初期値を直す |

- `.config/systemd/user/` に `.timer` か `.path` を置けば、次の実行で有効になる
- `.service` だけのもの（`claude-patrol` など）は、リンクするだけで有効にしない
- ファイル監視の上限（inotify）を 524288 に上げる。足りないと、上の監視が止まったままになる

確認: `systemctl --user list-units --type=path,timer`
