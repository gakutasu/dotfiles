# claude-handoff

Claude の下書きができたことをスマホに知らせ、GitHub の通知ページに状態の札を出す。

| 部品 | 役割 |
|---|---|
| `claude-handoff-notify` | 裏のセッションを起動し、結果を ntfy で送る |
| `claude-handoff-open`（常駐） | 札の中身を返し、押すとセッションを開く |
| userscript（`userscripts/`） | Chrome の Tampermonkey で、GitHub に札を描く |
| `~/.config/claude-handoff/ntfy-topic` | ntfy のトピック。人に見せない |

## 初めての PC で手ですること

`setup.sh` の最後に、残っているものだけが表示される。

1. スマホの ntfy アプリで、トピックを購読する
2. Chrome を再起動し、Tampermonkey を有効にする
3. `chrome://extensions` の Tampermonkey の「詳細」で、「ユーザー スクリプトを許可する」をオンにする

- ポリシーを使うため、Chrome に「組織によって管理されています」と出る
