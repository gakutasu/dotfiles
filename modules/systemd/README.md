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
- ノート PC だけ: 電源につないで蓋を閉じると、画面をロックするだけで動き続ける。電池の時はスリープする
- ノート PC だけ: スリープの直前に sshfs を終了させる（`sshfs-stop-before-sleep`）。残っているとスリープに失敗する

確認: `systemctl --user list-units --type=path,timer`
