# steam

Steam。Ubuntu の apt（`steam-installer`）で入れる。本体は、初回の起動で Steam が自分でダウンロードし、以後も自分で更新する。

| 入れるもの | 用途 |
|---|---|
| i386 アーキテクチャ | Steam と一部のゲームは 32 bit |
| `steam-installer` | 起動用のプログラム |
| `libnvidia-gl-<系列>:i386` | NVIDIA の 32 bit ライブラリ。NVIDIA のドライバがある PC だけ |

- NVIDIA のライブラリは、今のドライバと同じ版を入れる。ドライバの版は変えない
- Valve の .deb（`steam-launcher`）が入っている PC では、`steam-installer` を入れない
- Windows 用のゲームは、Steam の設定の「互換性」で Proton を有効にする
- GPU が 2 つある PC では、2 回目の起動から自動で NVIDIA を使う。初回は、本体のダウンロードが終わったら Steam を一度終了し、アプリ一覧から開き直す
- 消す時は `sudo apt remove steam-installer`。ゲームとセーブデータは `~/.steam` と `~/.local/share/Steam` に残る
