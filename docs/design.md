# dotfiles の設計と細かい動き

各モジュールの動き、設計の理由、同期の仕様。導入と使い方は [README](../README.md) を見る。

## Setup の動き

- 既存のファイルは `*.backup.<日時>` に退避してからリンクする
- 再実行すると、apt 管理のパッケージと Chrome / Slack / GitKraken / SolidCraft を最新版に更新する(sudo が必要)
- apt のリスト更新は、10 分以内に行われていれば省略する
- モジュールは `sh ~/dotfiles/modules/claude.sh` のように単体でも実行できる
- 失敗したモジュールがあっても残りは続行し、最後に一覧を表示する

## Layout

```
.
├── setup.sh                        # エントリポイント(ホームのリンク + モジュール実行、必要なら最後に再起動を案内)
├── lib/common.sh                   # 共通関数(ログ、バックアップ付き link、apt 導入 / 更新、GitHub リリースの版取得、.deb 導入、snap 削除、PATH)
├── lib/codex_sync.py               # Claude Code の設定を Codex に同期(codex.sh から実行)
├── lib/claude_migrate.py           # フォルダ別だった Claude Code の履歴とメモリを共通フォルダへ移行(claude.sh から実行)
├── lib/handoff_link.py             # 「作業中」の共有(claude-handoff-open と claude-handoff-notify が使う。置き場は ai-memory の refs/handoff/)
├── lib/tampermonkey.py             # userscript を自動で取り込ませる Chrome ポリシーを作る(claude-handoff.sh から実行)
├── lib/vscode_settings.py          # VS Code のリンクを既定のブラウザで開く設定を全プロファイルに入れる(vscode.sh から実行)
├── lib/memsync/                    # メモリと引き継ぎメモをマシン間、Claude Code と Codex の間で同期(.claude/hooks/memory_sync.py から実行)
├── tests/memsync/                  # lib/memsync のテスト(unittest)
├── modules/                        # 実行順に記載。すべて再実行可
│   ├── rtc.sh                      # RTC をローカル時刻に(Windows とのデュアルブート向け)
│   ├── grub.sh                     # GRUB の初期選択を前回起動したエントリに(Windows とのデュアルブート向け)
│   ├── network.sh                  # Wi-Fi の省電力を無効化(NetworkManager の conf.d にリンク)
│   ├── git.sh                      # git / git-lfs、.gitconfig と全リポ共通フックのリンク、SSH 鍵生成
│   ├── cli-tools.sh                # fzf、silversearcher-ag、htop、tmux、ifmetric、sshfs、nmap、arp-scan、avahi-utils、nbtscan
│   ├── terminator.sh               # Terminator と設定リンク
│   ├── chrome.sh                   # Google Chrome(公式 .deb、apt ソースは .deb が登録)
│   ├── vscode.sh                   # VS Code(Microsoft apt)、python3-venv、リンクを既定のブラウザで開く設定
│   ├── slack.sh                    # Slack(公式 .deb、snap は削除)
│   ├── gitkraken.sh                # GitKraken(公式 .deb、snap は削除)
│   ├── vlc.sh                      # VLC、ffmpeg、ffmpegthumbnailer
│   ├── simplescreenrecorder.sh     # SimpleScreenRecorder
│   ├── ros2.sh                     # ROS 2 導入
│   ├── japanese.sh                 # 日本語入力(ibus-mozc、Wayland / X11 両対応、入力中サジェスト無効)
│   ├── audio.sh                    # WirePlumber のルール(ga403wr の内蔵マイクを休止させない)
│   ├── systemd.sh                  # systemd ユーザーユニット(sshfs 自動マウント、Claude 設定リンク復元、vscode-pets パッチ)
│   ├── nodejs.sh                   # Node.js LTS(NodeSource apt、sudo)
│   ├── claude.sh                   # Claude Code CLI、設定リンク、メモリのリポジトリの clone、履歴とメモリの移行、プラグイン導入
│   ├── claude-handoff.sh           # 下書きの通知(ntfy)と GitHub 通知の札: 常駐の起動、ntfy のトピック、tmux、Tampermonkey と userscript の登録、PC 間の「作業中」の共有
│   ├── codex.sh                    # Codex CLI、Claude Code 設定の同期
│   └── solidcraft.sh               # SolidCraft(公式 AppImage を ~/.local/bin に配置、設定プロファイルの配布、デザインフォルダとエージェント接続の設定、アプリ内チャットのアダプタ、Claude Code と Codex に MCP 登録)
├── .bashrc
├── .gitconfig                      # git 設定(user、editor、lfs、hooksPath)
├── .git_template/hooks/            # 全リポ共通の git フック(pre-commit は origin の owner で実行を決める、ほかは git-lfs)
├── ros2_alias.sh                   # ROS 2 用シェル関数
├── cyclonedds.xml                  # CycloneDDS 設定
├── etc/NetworkManager/conf.d/wifi-powersave-off.conf
├── etc/sysctl.d/10-cyclone-max.conf
├── etc/apparmor.d/bwrap            # VS Code の外で Codex のサンドボックスを動かすための設定
├── etc/claude-code/                # Claude Code の PC 全体の既定(モデルなど)
├── userscripts/                    # Tampermonkey に取り込ませる userscript(GitHub 通知の札)
├── etc/solidcraft/profile.json     # SolidCraft の設定プロファイル(アプリから書き出したもの)
├── .config/
│   ├── environment.d/ime.conf      # IME 環境変数
│   ├── environment.d/claude.conf   # Claude Code の履歴とメモリを全フォルダ共通にする環境変数
│   ├── mozc/ibus_config.textproto  # Mozc エンジン宣言
│   ├── systemd/user/               # sshfs 自動マウント、Claude 設定リンク復元、vscode-pets パッチ
│   ├── terminator/config           # Terminator 設定(透過背景、無限スクロールバック)
│   └── wireplumber/main.lua.d/     # 内蔵マイクの休止を止めるルール(開いた直後の振り切れ対策)
├── .local/bin/                     # systemd ユニットから呼ぶスクリプト
└── .claude/                        # Claude Code 設定。全体の地図は .claude/README.md
    ├── CLAUDE.md
    ├── settings.json
    ├── agents/                     # Claude Code 専用サブエージェント(今は空)
    ├── hooks/                      # 安全のガード(bash_guard)、メモリと引き継ぎメモの同期、ステータス行と利用率、セッションタイトル、履歴の移行
    ├── rules/                      # Claude Code 専用ルール(Codex には渡さない)
    └── skills/                     # /commit, /pr, /issue, pr-review, codex-consult, patrol, away
```

## デスクトップアプリ

- `git.sh`: `~/.gitconfig` はこのリポジトリへのシンボリックリンクなので、`git config --global` での変更は `git diff` に現れる。`core.hooksPath` が `.git_template/hooks` を指すので、全リポが各自の `.git/hooks` の代わりにこのフックを使う(`pre-commit install` は不要で、拒否される)。pre-commit は origin が sbgisen か自分の時だけ走り、他人のリポとその fork では走らない。`~/.ssh/id_ed25519` が無ければ `ssh-keygen` を対話実行する(パスフレーズを聞かれる)。
- `chrome.sh`: 公式 .deb を導入する。.deb が `google-chrome.sources` と鍵を登録するので、以後はそのソースから最新版に更新する。
- `vscode.sh`: Microsoft の apt ソースを deb822 形式(`vscode.sources`)で登録し、ubuntu_setup が書いた旧 `vscode.list` があれば削除する。
- `slack.sh` / `gitkraken.sh`: 公式 .deb を導入する。Slack はダウンロードページ、GitKraken はダウンロードリンクのリダイレクト先から最新版の番号を読み、導入済みの版が古ければ更新する。Slack の apt ソース(packagecloud)はパッケージを配信しないため、`apt upgrade` では更新されない。
- `solidcraft.sh`: 公式の AppImage を `~/.local/bin/solidcraft` に置く。apt ソースがなく、.deb も登録しないため AppImage を使う。sudo は、必要なパッケージが欠けているときと、ポリシーファイルを書くときだけ使う。
  - 更新: 起動時に新しい版があるとタイトルバーに「Update to x.y.z」と出る。「Update now」を押すと、アプリが自分のファイルを差し替える。確認なしの自動更新はない。このモジュールを再実行しても最新の安定版になる。
  - メニュー登録: アプリ自身が起動のたびに、メニュー項目とアイコンを `~/.local/share` に、`solidcraft-cli` を `~/.local/bin` に書き込む。モジュールは `solidcraft --version` を 1 回実行して、これを済ませる。
  - 設定: 持ち運ぶ設定(言語、テーマ、ショートカット、ツールバー、マウス操作など)は、アプリが書き出す設定プロファイル `etc/solidcraft/profile.json` に置く。モジュールは `/etc/solidcraft/policy.json` を書き、このファイルの場所を SolidCraft に伝える。root 所有でないポリシーファイルは無視されるため、リンクではなく実ファイルを書く。設定が保存されていないアカウントで最初に画面を開いたとき、アプリがプロファイルを 1 回だけ適用する。それ以降は上書きしない。
  - ポリシーがある間、アプリの上部に「Managed by <ユーザー名>」と表示される。名前はモジュールを実行したユーザーのもの。
  - 設定を変えたら、Preferences › General › Settings profiles で Save し、Export… で `etc/solidcraft/profile.json` を上書きする。既に画面を開いたことのある PC には自動では反映されない。その PC では同じ画面の Import… で読み込み、Active profile で切り替える。
  - ウィンドウ位置、最近開いたファイル、グラフィックス、単位、AI のページなど PC ごとの設定はプロファイルに入らず、`~/.local/share/solidcraft/app.ron` に残る。
  - プロファイルに入らず、ポリシーにも項目がない設定が 2 つある。デザインフォルダ(Preferences の Designs folder。一度も保存していない設計を保存するとき、ダイアログが最初に開く場所)と、AI エージェントの接続(Preferences › Assistant › Agents through MCP の Let AI agents connect。Claude Code などのセッションが、見えない別の画面ではなく、開いている画面を操作する)。モジュールが `app.ron` のこの 2 つの値だけを書き換える(`~/Documents/SolidCraft` とオン)。フォルダも作る。値が同じなら何もしない。アプリが起動中だと、アプリが終了時に書き戻して変更が消えるため、書き換えずに警告を出す。`app.ron` がまだない PC では何もしない(モジュールが作ると、プロファイルが適用されなくなるため)。一度アプリを開いて閉じてから、モジュールを再実行する。
  - アプリ内チャット(Assistant パネル)は、Agent Client Protocol のアダプタを通して AI と話す。Claude Code 用の `@agentclientprotocol/claude-agent-acp` を npm で `~/.local` に入れる(npm のグローバルの場所が `/usr` で、sudo を避けるため)。再実行すると最新版に上げる。ログインは claude CLI と同じものを使う。npm が要るので、`nodejs.sh` の後に実行する。
  - MCP: `solidcraft-cli mcp` を Claude Code と Codex に `solidcraft` という名前で登録する。Codex はアプリ付属の `solidcraft-cli mcp setup --client codex`、Claude Code は `claude mcp add --scope user` を使う。Claude Code には `--allow-path ~/Documents/SolidCraft` を付け、デザインフォルダを直接読み書きできるようにする(付けないと、エージェントは一時フォルダしか使えない)。登録が既にあって引数が違うときは、登録し直す。アプリは `~/.claude.json` に書くが、`claude.conf` を使うこの構成の Claude Code は `~/.claude/.claude.json` を読むため。両方の CLI が要るので、`claude.sh` と `codex.sh` の後に実行する。
  - アプリは画面を開くたびに、見つけた AI クライアント(Codex、VS Code、Copilot CLI など)の設定へ同じ登録を自分で書き込む。止めるには、アプリの Settings › Assistant で「Make SolidCraft available to AI apps on this computer」を切る。

## ROS 2

`modules/ros2.sh` が以下を行う。distro は ROS の apt ソースにある `ros-<distro>-desktop` のうち、rolling を除いてアルファベット順で先頭のもの(その Ubuntu 向けの LTS。noble なら jazzy、resolute なら lyrical)を自動で選ぶ。`ROS_DISTRO=<name>` で上書きできる。

1. locale を en_US.UTF-8 にし、universe と ROS 2 の apt ソース(`ros2-apt-source`)を導入
2. `ros-<distro>-desktop`、`ros-dev-tools`、`rmw-cyclonedds-cpp`、colcon 拡張(clean / cd / argcomplete)、vcstool を導入
3. `rosdep init` と `rosdep update`(初回のみ)
4. ripvcs(`rv`)の最新リリースを `~/.local/bin/rv` に導入
5. CycloneDDS 用 sysctl 設定を `/etc/sysctl.d` にリンクして適用

`~/cyclonedds.xml` と `~/ros2_alias.sh` は `setup.sh` がリンクし、`.bashrc` が RMW と alias を読み込む。導入後は新しいシェルを開く。

## Claude Code

全体の構成(パトロール、フック、メモリ、Codex のつながり)は、図と表で [.claude/README.md](../.claude/README.md) にまとめてある。

`modules/claude.sh` が以下を行う。

1. 公式インストーラで CLI を `~/.local/bin/claude` に導入(導入済みなら更新)
2. `.claude/` を `~/.claude/` に、`.config/environment.d/claude.conf` を `~/.config/environment.d/` にリンク
3. メモリのリポジトリ `gakutasu/ai-memory` を `~/ai-memory` に clone(clone 済みなら何もしない。詳細は「メモリと引き継ぎメモの共有」)
4. 履歴とメモリの共通化の準備(設定ファイルのコピーと、再起動が必要かの判定。過去の履歴とメモリの移行は Claude Code の起動時フックが行う)
5. `settings.json` の `extraKnownMarketplaces` を `claude plugin marketplace add` で登録
6. `settings.json` の `enabledPlugins` を `claude plugin install` で導入

Claude Code は `enabledPlugins` を settings.json に書き込むが、新しい環境でそれを自動導入はしない。
5 と 6 がないと「有効なのに中身がない」状態になる。導入後は Claude Code を再起動するか `/reload-plugins` を実行する。

プラグインの hook は `node` を使うものがあるため、`nodejs.sh` を先に実行する。

### 履歴とメモリの共通化

`claude.conf` により、会話履歴と自動メモリは作業フォルダに関係なく `~/.claude/projects/all/` に保存される。
履歴の一覧でフォルダを見分けられるよう、`.claude/hooks/session_title_prefix.py` がタイトルの先頭に `【ホームからの相対パス】` を付ける。

環境変数はログイン時に読まれるため、共通化が有効になるのは再起動の後になる。
必要な場合は `setup.sh` が最後にその旨を表示し、端末から実行していれば再起動するかを尋ねる(デスクトップではダイアログ)。

共通化の前に `~/.claude/projects/<フォルダ別>/` へ保存されたものは、次の流れで共通フォルダへ移る。セットアップを流すのは 1 回でよい。

1. セットアップ時: `~/.claude.json` を `~/.claude/.claude.json` にコピーする(コピー先がない場合のみ。共通化後は後者が読まれる)。会話とメモリはまだ動かさない。共通化が有効になる前に動かすと、履歴の一覧から見えなくなるため
2. 再起動後: Claude Code を開くと、SessionStart フック(`.claude/hooks/migrate_history.sh`)が裏で移行(`lib/claude_migrate.py`)を実行し、結果をデスクトップ通知で知らせる。警告や失敗の内容は `~/.claude/migrate_history.log` に残る

移行を始めるのは、会話の保存先が共通フォルダになっている Claude Code のフックだけ。その Claude Code からは、移した後も履歴が見える。セットアップ自体は会話もメモリも動かさない。
共通フォルダの指定には Claude Code v2.1.234 以降が必要。

`environment.d` の変数が ssh のシェルに渡るとは限らない。変数を持たずに起動した Claude Code は旧フォルダを使い続け、移行もそこからは始まらない。
同じ PC でデスクトップと ssh の両方から Claude Code を使う場合、デスクトップ側が移行した後は、変数を持たない ssh 側から過去の履歴とメモリが見えなくなる。

移行の内容は次のとおり。

- メモリを `all/memory/`(`~/ai-memory` が clone 済みなら `~/ai-memory/memory/`)にコピーし、`MEMORY.md` の見出し「未分類」に追記(索引の見出しはプロジェクト別で、フォルダの場所はマシンごとに違うため)。元のフォルダは `memory.merged` に改名して残す
- 会話を `all/` に移動し、タイトルに元のフォルダ名を付ける

使用中の会話は移動せず、次に Claude Code を開いたときに回す。
メモリの統合は Claude Code を開いたままでも行う。統合の瞬間に Claude Code が `MEMORY.md` を書き換えると、その追記が失われることがある。
同名で内容が異なるメモリが `all/memory/` に既にある場合は上書きしない。別の旧フォルダにも同名のメモリがあれば番号付きの別名(`名前-2.md`)で取り込み、なければ統合後に編集されたものとみなして警告だけを出す。

### メモリと引き継ぎメモの共有

複数のマシンの Claude Code と Codex で、次の 2 つを共有する。保存先は GitHub の private リポジトリ `gakutasu/ai-memory`、手元の clone は `~/ai-memory`。中身は Markdown だけで、特定のツールに依存しない。

- `memory/`: メモリ。索引は `MEMORY.md`。Claude Code には `settings.json` の `autoMemoryDirectory` でここに保存させる
- `handoff/`: 引き継ぎメモ。タスクごとに、どこまでやったか、実装の意図、実機で確認したい点を書く。書き方は `.claude/rules/handoff.md`。終わったメモは `handoff/done/` に移る

同期はフック(`.claude/hooks/memory_sync.py`、処理は `lib/memsync/`)が行う。常駐するサービスは無い。利用者も AI も git コマンドを使わない。

| フック | 動き |
| --- | --- |
| SessionStart | 取り込む(最大 4 秒待つ)。未完了の引き継ぎメモの一覧と、取り込みで届いたメモを文脈に差し込む |
| UserPromptSubmit | 取り込む。前回の差し込みから増えた・変わったメモを 1 件 1 行(最大 10 行)で差し込む |
| PostToolUse(Write / Edit) | `~/ai-memory` への書き込みなら、裏で送り出す。それ以外は、編集したファイルを記録する(引き継ぎメモに書くリポジトリの割り出しに使う) |
| PostToolUse(Read) | 引き継ぎメモを読んだセッションを、そのメモに結び付ける |
| Stop | 引き継ぎメモの「機械が書く部分」(リポジトリ、ブランチ、直近のコミット、未コミットのファイル)を更新し、未送信の変更を裏で送り出す |
| Stop(`asyncRewake`) | 返答から 10 分、次の指示が無く、メモの更新後にファイルを編集していれば、Claude を起こして引き継ぎメモを書かせる |

取り込みと送り出しは 1 つの操作(commit → fetch → merge → push)で、切り離したプロセスが `flock` の下で行う。フック自体は約 0.05 秒で戻る。

- 指示を待たせない: 直前の取り込みから 60 秒以内は取り込まない。5 分以内は裏で取り込み、届いた分は次の指示で差し込む。5 分を超えていた時だけ、最大 4 秒待つ
- ssh の接続は使い回す(`GIT_SSH_COMMAND` に `ControlMaster`。このリポジトリの git 操作だけで、`~/.ssh/config` は変えない)。ssh のプロセスが 1 つ残る
- 衝突: `MEMORY.md` は `merge=union` で両側の行を残し、取り込みの後に重複と消えたファイルの行を片付ける。それ以外のファイルは、相手側の版を元の名前に置き、手元の版を `<名前>.conflict-<マシン名>.md` に残して、Claude に 1 つにまとめさせる
- 秘密の検査: commit するのは、ステージした内容に秘密鍵のブロックやトークン(GitHub、Anthropic、OpenAI、AWS、Slack)の形が無いファイルだけ。該当したファイルは送らず、デスクトップ通知と次の指示の文脈で知らせる。push の前にも、未送信のコミットをもう一度検査する
- 失敗(オフライン、認証失敗)しても指示は止まらない。3 回続けて失敗すると、次の指示の文脈に出る
- 自動追記は、対話セッション(端末、VS Code 拡張)だけで動く。`claude -p` とサブエージェントでは動かない。返答から 10 分以内にセッションを閉じた時は残らない(機械が書く部分は、直前の Stop の時点まで残る)

状態とログは `~/.claude/state/memory-sync/` にある(`sync.log`、`global.json`、`sessions/`)。手で同期するには `python3 ~/.claude/hooks/memory_sync.py sync` を実行する。

新しいマシンでは、SSH 鍵を GitHub に登録してから `sh setup.sh claude` を実行する。`~/ai-memory` が無いマシンでは、フックは何もしない。`~/ai-memory` が clone の前に作られていた場合(`autoMemoryDirectory` を見た Claude Code が作る)、中身を `~/ai-memory.pre-clone.<日時>` に退避して clone し、clone に無いファイルを戻す。

止めるには、`settings.json` から `autoMemoryDirectory` と `memory_sync.py` のフックを外す。

#### Codex

`lib/codex_sync.py` が同じフックを `--harness=codex` 付きで `~/.codex/hooks.json` に写す(`sh setup.sh codex`)。Claude Code との違いは次のとおり。

- Codex は索引も rule も自分では読まない。SessionStart のフックが、`MEMORY.md` の先頭(Claude Code が読むのと同じ 200 行または 25KB)と、メモリの書き方、引き継ぎメモの rule の場所を差し込む。全文を渡すため、このフックにだけ `additionalContextLimit: 0` を付ける
- Codex のサンドボックスは作業フォルダの外に書けない。`codex_sync.py` が `~/.codex/config.toml` に `[sandbox_workspace_write]` の `writable_roots` として `~/ai-memory` を足す(このテーブルが既にある時と、権限プロファイルを使っている時は変えずに警告を出す)。`.git` は読み取り専用のままで、git の操作はサンドボックスの外で動くフックが行う
- 書き込みの検出は `apply_patch` のパッチ本文から行う。シェル経由(`cat >`、`sed -i`)の書き込みはその場では分からず、ターンの終わり(Stop)に送り出す。この場合、書いたセッション自身に「変わったメモ」として 1 度差し込まれる
- 自動追記(`asyncRewake`)と、Read での結び付け(`if`)は Claude Code の仕組みなので写さない
- フックを写した後は、Codex の起動時の確認か `/hooks` で一度承認する。`hooks.json` の中の並びが変わるので、既存のフックも承認し直しになる

#### Web 版(claude.ai、ChatGPT)

ローカルのファイルは読めないので、GitHub のリポジトリを読ませる。claude.ai は GitHub 連携(チャットに添付するか、プロジェクトのナレッジに取り込む。更新は手動)、ChatGPT は GitHub アプリで読める。どちらも読み取りだけで、ここのフックは関係しない。リポジトリの `README.md` に読み方(索引は `memory/MEMORY.md`、引き継ぎメモは `handoff/`)を書いてある。

テスト: `python3 -m unittest discover -s tests/memsync -t .`(ネットワーク不要。bare リポジトリと 2 つの clone で、取り込み、送り出し、衝突、秘密の検査、オフラインを確かめる)

## Codex

`modules/codex.sh` が公式インストーラで CLI を `~/.local/bin/codex` に導入し、Claude Code の設定を Codex に一方向で同期する(Claude → Codex)。
`CLAUDE.md` は `~/.codex/AGENTS.md` にリンクし、残りは `lib/codex_sync.py` が Claude 側の現状から毎回作り直す。

- スキル: dotfiles の `skills/` と有効プラグインのスキルを `~/.agents/skills/` にリンク。プラグインのコマンドはスキルに変換して生成
- フック: `settings.json` と有効プラグインのフックを `~/.codex/hooks.json` に統合。変更後は Codex 内の `/hooks` で一度承認が必要。`~/.claude/hooks/` のフック(タイトルの接頭辞、履歴の移行)は Claude Code 専用なので除外。例外は `memory_sync.py` で、Codex でも使う(「メモリと引き継ぎメモの共有」)。`asyncRewake` か `if` を使うフックも、Claude Code の仕組みに頼るので除外
- メモリ: `~/ai-memory` が clone 済みなら、Codex が書けるよう `~/.codex/config.toml` の `writable_roots` に足す
- 権限: `permissions` の `Bash(xxx *)` を `~/.codex/rules/claude.rules` の `prefix_rule` に変換。完全一致(`Bash(python3)` など)は前方一致にすると許可範囲が広がるため変換しない
- プラグイン: Codex 公式版があるもの(`NATIVE_PLUGINS`、現状 superpowers)は Codex 側にネイティブ導入し、Claude 専用のもの(`EXCLUDED_PLUGINS`、codex プラグイン)は除外

作成物は `~/.codex/claude-sync.json` に記録し、Claude 側から消えたものは次回実行時に削除する。記録にないファイルには触れない。
プラグインの導入先を読むため、`claude.sh` の後に実行する。スキル・フック・プラグインを追加したら `sh setup.sh codex` で反映する。
未ログインなら `codex login` を案内する。
