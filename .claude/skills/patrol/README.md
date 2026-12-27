# パトロールの起動と停止

- 仕組み: `claude-patrol.service`（systemd の user unit）が、tmux の中で `claude` を起動し、`/patrol` を実行させる。開発 PC は自動ログインなので、再起動の後も立ち上がる。`claude` が終了した時は起動し直す（すぐ終了することが続くと、間隔を 30 分まで延ばす。経過は `~/.claude/patrol/launcher.log`）。毎日 1 時に `claude` を終わらせ、7:01 に新しく起動する（理由は「既定のパラメータ」の「休む時間」）。再起動の後、キーリングが開くまで `gh` が使えないことがある。その時は、タスクボードと通知で知らせる
- 有効にする（開発 PC だけ。1 回）: `systemctl --user enable --now claude-patrol.service`
- 様子を見る: `tmux -L patrol attach`（離れる時は Ctrl-b のあと d）。claude.ai/code とスマホの Claude アプリにも、`patrol` という名前で出る
- 止める: `systemctl --user stop claude-patrol.service`。自動起動もやめる時は `disable`
- ノート PC では有効にしない。スリープで止まり、2 台で動かすと同じ下書きを 2 回作る
