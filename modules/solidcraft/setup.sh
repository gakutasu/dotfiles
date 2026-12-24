#!/bin/sh
# SolidCraft (parametric 3D CAD) from the official AppImage, kept at
# ~/.local/bin/solidcraft. The project has no apt source and its .deb does not
# register one, so the AppImage is used: the app replaces that file itself
# when asked to (Update now), and re-running moves it to the latest stable
# release. It is then registered as an MCP server with Claude Code and Codex,
# so run this after the claude and codex modules. The settings come from the
# settings profile in etc/solidcraft. sudo is needed only when a package below
# is missing or the policy file changes. Safe to re-run.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

REPO="tangency-labs/solidcraft"
APPIMAGE="$HOME/.local/bin/solidcraft"
CLI="$HOME/.local/bin/solidcraft-cli"
POLICY=/etc/solidcraft/policy.json
PROFILE="$DOTFILES_DIR/etc/solidcraft/profile.json"
# curl fetches the release. The AppImage bundles no libraries: it mounts itself
# with FUSE and loads the host's windowing and GPU libraries (the list follows
# the Depends of the project's .deb).
PACKAGES="curl fuse3 libxkbcommon0 libxkbcommon-x11-0 libwayland-client0 libx11-6 libx11-xcb1 libxcb1 libxcursor1 libxi6 libvulkan1"

# apt runs only when a package is missing, so a normal re-run needs no sudo.
install_packages() {
    section "Checking SolidCraft prerequisites"
    missing=""
    for pkg in $PACKAGES; do
        [ -n "$(pkg_version "$pkg")" ] || missing="$missing $pkg"
    done
    if [ -z "$missing" ]; then
        log_ok "prerequisites (already installed)"
        return
    fi
    # shellcheck disable=SC2086
    ensure_apt_packages $missing
}

# The settings that travel (language, theme, shortcuts, toolbar, navigation)
# are a settings profile exported from the app into this repo. SolidCraft's
# policy file names it, and the app applies it once, at the first start of an
# account without saved settings. The app ignores a policy file that is not
# root-owned, so it is written, not linked. OrganizationName is the text of
# the "Managed by" badge that any policy brings: the user's name.
install_settings_policy() {
    section "Installing the SolidCraft settings policy"
    want="$(python3 -c 'import json, sys
print(json.dumps({"SettingsProfile": sys.argv[1], "OrganizationName": sys.argv[2]}, indent=2))' "$PROFILE" "$(id -un)")"
    if [ "$(cat "$POLICY" 2>/dev/null)" = "$want" ] &&
        [ "$(stat -c '%U %a' "$POLICY")" = "root 644" ]; then
        log_ok "$POLICY (already installed)"
        return
    fi
    printf '%s\n' "$want" | sudo install -D -m 644 /dev/stdin "$POLICY"
    log_ok "$POLICY names $PROFILE"
}

# Empty when the AppImage is missing or does not start.
installed_version() {
    [ -x "$APPIMAGE" ] || return 0
    "$APPIMAGE" --version 2>/dev/null | sed -n 's/^solidcraft \([0-9][0-9.]*\).*/\1/p'
}

install_appimage() {
    section "Installing SolidCraft"
    ensure_local_bin_in_path
    arch="$(uname -m)"
    case "$arch" in
        x86_64 | aarch64) ;;
        *)
            log_warn "no SolidCraft AppImage for $arch"
            return 1
            ;;
    esac
    latest="$(latest_release_tag "$REPO")"
    if [ -z "$latest" ]; then
        log_warn "could not query the latest SolidCraft release (offline?)"
        return 1
    fi
    version="${latest#v}"
    current="$(installed_version)"
    # ge, not eq: the app may already have updated itself past this release.
    if [ -n "$current" ] && dpkg --compare-versions "$current" ge "$version"; then
        log_ok "SolidCraft $current (already newest)"
        return
    fi
    asset="solidcraft-$version-linux-$arch.AppImage"
    base="https://github.com/$REPO/releases/download/$latest"
    tmp="$APPIMAGE.tmp"
    trap 'rm -f "$tmp"' EXIT
    # dash skips the EXIT trap when a signal ends it (Ctrl-C during the download).
    trap 'exit 1' HUP INT TERM
    curl -fsSL -o "$tmp" "$base/$asset"
    want="$(curl -fsSL "$base/SHA256SUMS.txt" | awk -v f="$asset" '$2 == f { print $1 }')"
    if [ -z "$want" ] || [ "$(sha256sum "$tmp" | cut -d' ' -f1)" != "$want" ]; then
        log_warn "$asset does not match SHA256SUMS.txt; nothing was installed"
        return 1
    fi
    chmod +x "$tmp"
    # Start it before the installed file goes, without a menu entry for the
    # temporary path.
    if ! SOLIDCRAFT_NO_DESKTOP_INTEGRATION=1 "$tmp" --version >/dev/null 2>&1; then
        log_warn "$asset does not start; nothing was installed"
        return 1
    fi
    # A rename leaves a running SolidCraft on the old file until it exits.
    mv "$tmp" "$APPIMAGE"
    log_ok "SolidCraft $version installed to ~/.local/bin/solidcraft${current:+ (was $current)}"
}

# Every start of the AppImage, --version included, runs its own desktop
# integration: the menu entry and icons under ~/.local/share and the
# ~/.local/bin/solidcraft-cli wrapper. Nothing of that is duplicated here.
register_with_desktop() {
    section "Registering SolidCraft with the desktop"
    if ! "$APPIMAGE" --version >/dev/null 2>&1; then
        log_warn "$APPIMAGE does not start; run it in a terminal to see why"
        return 1
    fi
    entry="${XDG_DATA_HOME:-$HOME/.local/share}/applications/io.tangencylabs.solidcraft.desktop"
    if [ -f "$entry" ]; then
        log_ok "$entry"
    else
        log_warn "no menu entry was written; start it from a terminal: solidcraft"
    fi
}

# The app adds a "solidcraft" MCP server to the AI clients it finds whenever
# its window opens. Two gaps are closed here: Codex is set up without waiting
# for a first window, and Claude Code is registered through its own CLI,
# because the app writes ~/.claude.json while claude.conf makes Claude Code
# read ~/.claude/.claude.json.
connect_ai_clients() {
    section "Connecting SolidCraft to Claude Code and Codex (MCP)"
    if out="$("$CLI" mcp setup --client codex 2>&1)"; then
        log_ok "$out"
    else
        log_warn "$out"
        return 1
    fi
    if ! command -v claude >/dev/null 2>&1; then
        log_skip "claude-code: not found on this machine"
        return
    fi
    # claude.conf is only read at login; a first setup run has not had one yet.
    CLAUDE_CONFIG_DIR="$HOME/.claude"
    export CLAUDE_CONFIG_DIR
    # The agent may read and write only allowed folders: the designs folder is
    # added, so designs and STEP files there need no copying.
    designs="$HOME/Documents/SolidCraft"
    # The user scope only: `claude mcp get` also answers for a project's entry.
    state="$(python3 -c 'import json, sys
entry = json.load(open(sys.argv[1])).get("mcpServers", {}).get("solidcraft")
want = {"command": sys.argv[2], "args": ["mcp", "--allow-path", sys.argv[3]]}
print("missing" if entry is None else "same" if all(entry.get(k) == v for k, v in want.items()) else "differs")' \
        "$CLAUDE_CONFIG_DIR/.claude.json" "$CLI" "$designs" 2>/dev/null || echo missing)"
    if [ "$state" = same ]; then
        log_ok "claude-code: no change needed (solidcraft already set up)"
        return
    fi
    if [ "$state" = differs ]; then
        claude mcp remove --scope user solidcraft >/dev/null
    fi
    claude mcp add --scope user solidcraft -- "$CLI" mcp --allow-path "$designs" >/dev/null
    log_ok "claude-code: $([ "$state" = differs ] && echo updated || echo added) solidcraft (allowed: $designs)"
}

# Two preferences the settings profile leaves out, with no policy key that
# fits: Designs folder (where Save opens for a design never saved) and Let AI
# agents connect (Preferences > Assistant > Agents through MCP: an agent such
# as a Claude Code session drives the open window instead of a hidden one).
# They are written into the app's own settings file. That file is left alone
# until the app has written it: one made here would count as saved settings
# and stop the policy's profile from being applied at the first start. A
# running app writes its settings back over the file, so it must be closed.
SETTINGS="${XDG_DATA_HOME:-$HOME/.local/share}/solidcraft/app.ron"

# The app writes app.ron when it exits, so a new account gets one short start.
# graphics.json is written once the window is up.
first_start() {
    [ ! -f "$SETTINGS" ] || return 0
    section "Starting SolidCraft once to create its settings"
    if [ -z "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
        request_todo "デスクトップの端末で、もう一度: sh ~/dotfiles/setup.sh solidcraft"
        return
    fi
    ready="$(dirname "$SETTINGS")/graphics.json"
    mark="$(mktemp)"
    "$APPIMAGE" >/dev/null 2>&1 &
    app=$!
    waited=0
    while [ "$waited" -lt 60 ] && kill -0 "$app" 2>/dev/null; do
        [ -z "$(find "$ready" -newer "$mark" 2>/dev/null)" ] || break
        sleep 1
        waited=$((waited + 1))
    done
    rm -f "$mark"
    sleep 3
    kill "$app" 2>/dev/null || true
    waited=0
    while [ "$waited" -lt 20 ] && kill -0 "$app" 2>/dev/null; do
        sleep 1
        waited=$((waited + 1))
    done
    kill -KILL "$app" 2>/dev/null || true
    wait "$app" 2>/dev/null || true
    if [ -f "$SETTINGS" ]; then
        log_ok "$SETTINGS"
    else
        request_todo "SolidCraft を一度開いて閉じ、もう一度: sh ~/dotfiles/setup.sh solidcraft"
    fi
}

set_preferences() {
    section "Setting SolidCraft preferences (designs folder, agent connection)"
    folder="$HOME/Documents/SolidCraft"
    settings="$SETTINGS"
    mkdir -p "$folder"
    if [ ! -f "$settings" ]; then
        log_skip "no $settings yet"
        return
    fi
    if ps -eo args= | grep -E '/usr/bin/solidcraft( |$)' | grep -qv -- '--cli'; then
        request_todo "SolidCraft を閉じて、もう一度: sh ~/dotfiles/setup.sh solidcraft"
        return
    fi
    # The preferences are a JSON text inside one string of the RON file, so a
    # key reads \"key\":value there, with the value's quotes escaped too.
    if ! result="$(python3 - "$settings" "$folder" <<'EOF'
import json, os, re, sys

path, folder = sys.argv[1], sys.argv[2]
wanted = {"designs_folder": folder, "agent_control": True}
text = open(path, encoding="utf-8").read()
changed = []
for key, want in wanted.items():
    pattern = re.compile(r'(\\"' + key + r'\\":)(\\"(?:[^"\\]|\\\\\\\\)*\\"|true|false)')
    found = pattern.findall(text)
    if len(found) != 1:
        sys.exit(f"{key} appears {len(found)} times in {path}; nothing was changed")
    value = json.dumps(want).replace("\\", "\\\\").replace('"', '\\"')
    if found[0][1] != value:
        text = pattern.sub(lambda m: m.group(1) + value, text)
        changed.append(key)
if changed:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
print(" ".join(changed))
EOF
)"; then
        log_warn "could not set the preferences in $settings"
        return 1
    fi
    log_ok "designs folder: $folder, agent connection: on${result:+ (changed: $result)}"
}

# The Assistant panel chats through an Agent Client Protocol adapter. For
# Claude Code that is claude-agent-acp, which signs in as the claude CLI does.
# npm's global prefix is /usr here, so it goes under ~/.local without sudo;
# like the AppImage, a re-run moves it to the latest release.
install_claude_acp() {
    section "Installing claude-agent-acp (Claude Code in the Assistant panel)"
    pkg="@agentclientprotocol/claude-agent-acp"
    if ! command -v npm >/dev/null 2>&1; then
        log_skip "npm not found: run the nodejs module first"
        return
    fi
    latest="$(npm view "$pkg" version 2>/dev/null || true)"
    current="$(node -p 'require(process.argv[1]).version' \
        "$HOME/.local/lib/node_modules/$pkg/package.json" 2>/dev/null || true)"
    if [ -z "$latest" ]; then
        log_warn "could not query $pkg (offline?)"
        return 1
    fi
    if [ "$current" = "$latest" ]; then
        log_ok "claude-agent-acp $current (already newest)"
        return
    fi
    npm install -g --prefix "$HOME/.local" --no-fund --no-audit --loglevel=error "$pkg@$latest" >/dev/null
    log_ok "claude-agent-acp $latest installed to ~/.local/bin${current:+ (was $current)}"
}

main() {
    install_packages
    install_settings_policy
    install_appimage
    register_with_desktop
    first_start
    set_preferences
    install_claude_acp
    connect_ai_clients
}

main "$@"
