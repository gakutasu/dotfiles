# grub

GRUB の初期選択を、前回起動した OS にする。Windows とのデュアルブート向け。

| 設定（`/etc/default/grub`） | 値 |
|---|---|
| `GRUB_DEFAULT` | `saved` |
| `GRUB_SAVEDEFAULT` | `true` |

- 値が変わった時だけ `update-grub` を実行する
