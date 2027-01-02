# steam

Steam。Ubuntu の apt（`steam-installer`）で入れる。本体は、初回の起動で Steam が自分でダウンロードし、以後も自分で更新する。

| 入れるもの | 用途 |
|---|---|
| i386 アーキテクチャ | Steam と一部のゲームは 32 bit |
| `steam-installer` | 起動用のプログラム |
| `libnvidia-gl-<系列>:i386` | NVIDIA の 32 bit ライブラリ。NVIDIA のドライバがある PC だけ |
| `~/.local/bin/steam` と、アプリ一覧の Steam | 下の 2 つの不具合を避けて起動する |

| Steam の不具合 | 避け方 |
|---|---|
| [日本語を入力できない](https://github.com/ValveSoftware/steam-for-linux/issues/781) | 入力の方式を `xim` にする |
| [NVIDIA の GPU が休止していると、起動せずに終わる](https://github.com/ValveSoftware/steam-for-linux/issues/13893) | 先に GPU を起こす |

- NVIDIA のライブラリは、今のドライバと同じ版を入れる。ドライバの版は変えない
- Valve の .deb（`steam-launcher`）が入っている PC では、`steam-installer` を入れない
- Windows 用のゲームは、Steam の設定の「互換性」で Proton を有効にする
- GPU が 2 つある PC では、アプリ一覧から開くと NVIDIA を使う
- 消す時は `sudo apt remove steam-installer` と、`~/.local/bin/steam`、`~/.local/share/applications/steam.desktop` の削除。ゲームとセーブデータは `~/.steam` と `~/.local/share/Steam` に残る
