# ros2

ROS 2 と、ビルド用のコマンド。

## 入るもの

- `ros-<distro>-desktop`、`ros-dev-tools`、CycloneDDS、colcon の拡張、vcstool、`rosdep`
- ripvcs（`rv`）: `~/.local/bin/rv`
- 設定: `cyclonedds.xml`、`ros2_alias.sh`、CycloneDDS 用の sysctl

- システムの言語（`LANG`）が `en_US.UTF-8` になる
- 入れた後は、新しい端末を開くと使える

distro は、その Ubuntu 向けの LTS を自動で選ぶ（24.04 なら jazzy）。変えるには:

```sh
ROS_DISTRO=<名前> sh ~/dotfiles/setup.sh ros2
```

## コマンド

ワークスペースの中なら、どこからでも使える。

| コマンド | 動き |
|---|---|
| `cb` | ワークスペース全体をビルド |
| `cb <パッケージ>` | 指定したパッケージを、依存ごとビルド |
| `cbt` | 今いるパッケージを、依存ごとビルド（`package.xml` のある場所で） |
| `rosclean [パッケージ]` | ビルド結果を消す |
| `rosdep install` | 足りない依存を入れる |
| `rossource` | ワークスペースを読み込む |
| `rtop` | ROS のノード名が出る htop |
| `roskill` | 自分の ROS と Gazebo のプロセスをすべて止める。3 秒待っても残るものは強制終了 |

新しい端末は、最後に `cb`、`cbt`、`rossource` を使ったワークスペースを読み込む（記録は `~/.local/state/ros_ws`。無ければ `~/ros`）。実機を sshfs でマウントした場所は記録しない。

パッケージ名は Tab で補完できる（`cb`、`rosclean`、`colcon_cd`、`rosdep keys`）。
