# rtc

PC の時計（RTC）をローカル時刻で持つ。Windows とのデュアルブートで、時刻が 9 時間ずれるのを防ぐ。

- `timedatectl set-local-rtc 1` を設定し、`systemd-timesyncd` を再起動する
- 時計がずれていれば、NTP に合った時刻で書き直す
- NTP に合っていない時は、書き直さずに警告する

確認: `timedatectl` の `RTC in local TZ: yes`
