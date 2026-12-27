# Claude と Codex のレビューを比べて記録する

実装の後にレビューをする時は、毎回行う（`rules/implementation.md`。2026-12-23 ユーザーの指示「今後も重要な評価の指標になるので、継続的にデータを取ってほしい」）。

- Codex は codex-consult スキルの `--tier deep`。依頼文は Claude のレビュアーと同じにし、Claude の結論を入れない
- 1 回ごとに JSON を 1 つ書き、`~/.claude/skills/codex-consult/compare.py add <ファイル>` で保存する。書式はスクリプトの冒頭。集計は `compare.py summary`
- モデルは版まで書く（`claude-opus-5-6` など）。理由: 版ごとに性能が違う。サブエージェントの版は、会話記録の `message.model` で分かる
- 正誤は、動かすか、該当のコードを読んで決める。採らなかった指摘は、どのモデルのものかと理由を `note` に書く。理由: 判定するのも Claude なので、Claude に寄りやすい
- `note` には、片方だけが見つけた正しい指摘も書く
- Codex が使えない時は Claude だけで行い、比較の記録は作らず、その旨を報告に書く
