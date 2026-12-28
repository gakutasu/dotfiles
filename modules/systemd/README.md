# systemd

裏で動く小さな自動処理（systemd のユーザーユニット）。

| ユニット | 動き |
|---|---|
| `sshfs-auto` | つながるロボットを自動でマウントし、切れたら外す |
| `claude-usage-merge` | 開発 PC につながる時に、ノート PC の Claude Code と Codex のログの増えた分を 1 時間に 1 回送る。開発 PC では自分のログも同じ場所にまとめる |
| `share-page` | 開発 PC に置いた HTML を、職場のネットワークの中で見せる |
| `codex-sync` | スキル、フック、プラグインが変わったら [Codex](../codex/README.md) に写す |
| `claude-settings-relink` | `~/.claude/settings.json` のリンクが外れたら戻す |
| `vscode-pets-default-patch` | VS Code の拡張 vscode-pets の初期値を直す |

## ページをリンクで見せる（`share-page`）

```bash
share-page put 資料.html my-deck   # 置く、差し替える。リンクが出る
share-page list                    # 置いてあるページ
share-page rm my-deck              # 下ろす
```

- ページは 1 ファイルにまとめた HTML。どちらの PC からでも置ける
- 差し替えると、開いている画面も数秒で新しくなる
- 合言葉は無い。リンクを知っていて、職場のネットワークか VPN につながっている人は誰でも見られる
- 開発 PC だけで動かす: `systemctl --user enable --now share-page`
- ログインしている間だけ動く。開発 PC は自動ログインなので、再起動の後もそのまま始まる

## そのほか

- `.config/systemd/user/` に `.timer` か `.path` を置けば、次の実行で有効になる
- `.service` だけのもの（`claude-patrol`、`share-page` など）は、リンクするだけで有効にしない
- `claude-usage-merge` の置き場は `~/.local/share/claude-usage-merged`。Claude Code Usage は開発 PC のここを読み、2 台の合計でバッジを決める
  - 元のログが約 30 日で消えても、開発 PC のここには残る。つながらない間の分は、ノート PC に残しておき、つながった時に送る
  - 両方の PC にある同じセッションは 1 回だけ数える
  - すぐに送る: `claude-usage-merge --now`
- ファイル監視の上限（inotify）を 524288 に上げる。足りないと、上の監視が止まったままになる
- ノート PC だけ: 電源につないで蓋を閉じると、画面をロックするだけで動き続ける。電池の時はスリープする
- ノート PC だけ: スリープの直前に sshfs を終了させる（`sshfs-stop-before-sleep`）。残っているとスリープに失敗する

確認: `systemctl --user list-units --type=path,timer`
