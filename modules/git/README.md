# git

git、git-lfs、GitHub CLI（`gh`）と、SSH 鍵。

| すること | 中身 |
|---|---|
| `gh` の導入元 | GitHub 公式の apt リポジトリ（Ubuntu の版は古く、画像を添付できない） |
| 設定のリンク | `.gitconfig`、`.git_template` |
| SSH 鍵 | `~/.ssh/id_ed25519` が無ければ作る |
| GitHub | ログインし、鍵を登録する。ホスト鍵は GitHub の API から取る |
| このリポジトリの remote | HTTPS で clone していれば、SSH に変える |

## 知っておくこと

- `git config --global` の変更は、このリポジトリの `git diff` に出る
- 全リポジトリが `.git_template/hooks` のフックを使う。`pre-commit install` は不要（拒否される）
- pre-commit が走るのは、origin が sbgisen か自分の時だけ。fork と他人のリポジトリでは走らない
- 鍵の登録のため、`gh` に `admin:public_key` の権限が付く。外すには `gh auth refresh -r admin:public_key`
