# Shared helpers for dotfiles setup scripts.
# Source this file: . "<dotfiles>/lib/common.sh"

# --- Colored logging --------------------------------------------------------
# Colors only when stdout is a terminal and NO_COLOR is unset.
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RESET=$(printf '\033[0m')
    C_BOLD=$(printf '\033[1m')
    C_GREEN=$(printf '\033[32m')
    C_CYAN=$(printf '\033[36m')
    C_YELLOW=$(printf '\033[33m')
    C_DIM=$(printf '\033[2m')
else
    C_RESET= C_BOLD= C_GREEN= C_CYAN= C_YELLOW= C_DIM=
fi

section()  { echo; echo "${C_BOLD}${C_CYAN}==> $1${C_RESET}"; }
log_ok()   { echo "${C_GREEN}ok:${C_RESET}   $1"; }
log_link() { echo "${C_CYAN}link:${C_RESET} $1"; }
log_move() { echo "${C_YELLOW}move:${C_RESET} $1"; }
log_skip() { echo "${C_DIM}skip: $1${C_RESET}"; }
log_warn() { echo "${C_YELLOW}warn:${C_RESET} $1"; }

# --- Re-login notice --------------------------------------------------------
# For a change that only a new login picks up. setup.sh collects the reasons
# in DOTFILES_RELOGIN_FILE and asks about a reboot once, at the very end; a
# module run on its own just says so.
request_relogin() {
    if [ -n "${DOTFILES_RELOGIN_FILE:-}" ]; then
        printf '%s\n' "$1" >> "$DOTFILES_RELOGIN_FILE"
    else
        log_warn "$1 -- 再起動の後に有効になります"
    fi
}

# --- Left to the user -------------------------------------------------------
# For a step no script can do. setup.sh collects them in DOTFILES_TODO_FILE
# and lists them once, at the very end.
request_todo() {
    if [ -n "${DOTFILES_TODO_FILE:-}" ]; then
        printf '%s\n' "$1" >> "$DOTFILES_TODO_FILE"
    else
        log_warn "$1"
    fi
}

# Whether to prompt now. setup.sh asks everything before the long installs and
# sets DOTFILES_UNATTENDED for the rest, so a skipped login never stops it.
can_ask() {
    [ -t 0 ] && [ -z "${DOTFILES_UNATTENDED:-}" ]
}

# Render the "<level>\t<message>" lines printed by the lib/*.py helpers.
log_events() {
    tab="$(printf '\t')"
    while IFS="$tab" read -r level msg; do
        [ -n "$level" ] || continue
        case "$level" in
            ok) log_ok "$msg" ;;
            link) log_link "$msg" ;;
            move) log_move "$msg" ;;
            skip) log_skip "$msg" ;;
            relogin) request_relogin "$msg" ;;
            todo) request_todo "$msg" ;;
            *) log_warn "$msg" ;;
        esac
    done
}

# --- Symlinking -------------------------------------------------------------
# Create a symlink dest -> src, backing up any existing target first.
link() {
    src="$1"
    dest="$2"

    if [ ! -e "$src" ]; then
        log_skip "$src does not exist in dotfiles"
        return
    fi

    if [ -L "$dest" ]; then
        current="$(readlink "$dest")"
        if [ "$current" = "$src" ]; then
            log_ok "$dest -> $src (already linked)"
            return
        fi
        ts="$(date +%Y%m%d-%H%M%S)"
        log_move "existing symlink $dest -> $current => $dest.backup.$ts"
        mv "$dest" "$dest.backup.$ts"
    elif [ -e "$dest" ]; then
        ts="$(date +%Y%m%d-%H%M%S)"
        log_move "existing $dest => $dest.backup.$ts"
        mv "$dest" "$dest.backup.$ts"
    fi

    ln -s "$src" "$dest"
    log_link "$dest -> $src"
}

# --- Packages ---------------------------------------------------------------
# apt-get with only errors printed: -qq drops the package lists, progress and
# summaries (dpkg's own unpack/setup lines still show), and HideAutoRemove
# drops the "no longer required" list. Callers log what changed themselves.
apt_get() {
    sudo apt-get -qq -o APT::Get::HideAutoRemove=true "$@"
}

# Version of an installed package; empty when it is not installed, including
# when only its config files remain (where dpkg -s still succeeds).
pkg_version() {
    dpkg-query -W -f='${db:Status-Status} ${Version}' "$1" 2>/dev/null \
        | sed -n 's/^installed //p'
}

# Refresh the apt lists unless they were refreshed in the last 10 minutes, so
# a full setup run does not repeat this for every module (needs sudo). The
# stamp is touched after every successful apt-get update (15update-stamp);
# pkgcache.bin is not used because installing a package also rewrites it.
APT_UPDATE_STAMP=/var/lib/apt/periodic/update-success-stamp
apt_update() {
    if [ -n "$(find "$APT_UPDATE_STAMP" -mmin -10 2>/dev/null)" ]; then
        return
    fi
    apt_get update
}

apt_versions() {
    for pkg in "$@"; do
        printf '%s=%s ' "$pkg" "$(pkg_version "$pkg")"
    done
}

# Install the given apt packages and move the installed ones to the newest
# version in the apt sources (needs sudo).
ensure_apt_packages() {
    apt_update
    before="$(apt_versions "$@")"
    apt_get install -y "$@"
    after="$(apt_versions "$@")"
    if [ "$before" = "$after" ]; then
        log_ok "$* (already newest)"
    else
        log_ok "now ${after% }"
    fi
}

# --- PATH -------------------------------------------------------------------
# Make sure ~/.local/bin exists and is on PATH for this process. CLI installers
# check PATH and otherwise append their own export lines to ~/.bashrc, which is
# a symlink into this repo. ~/.profile already adds ~/.local/bin at login.
ensure_local_bin_in_path() {
    mkdir -p "$HOME/.local/bin"
    case ":$PATH:" in
        *":$HOME/.local/bin:"*) ;;
        *) PATH="$HOME/.local/bin:$PATH"; export PATH ;;
    esac
}

# --- GitHub releases --------------------------------------------------------
# "tag_name" of the latest GitHub release of owner/repo (pre-releases are not
# counted); empty when offline.
latest_release_tag() {
    curl -fsSL "https://api.github.com/repos/$1/releases/latest" 2>/dev/null |
        sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p'
}

# --- Debian packages --------------------------------------------------------
# Install pkg from the .deb at url with apt (which resolves dependencies).
# With latest given, an installed pkg is upgraded when it is older than that;
# without it, an installed pkg is left alone. The download is made
# world-readable so apt's sandboxed _apt user can open it.
install_deb_from_url() {
    deb_pkg="$1"
    deb_url="$2"
    deb_latest="${3:-}"
    deb_installed="$(pkg_version "$deb_pkg")"
    if [ -n "$deb_installed" ]; then
        if [ -z "$deb_latest" ]; then
            log_ok "$deb_pkg $deb_installed (already installed)"
            return
        fi
        if dpkg --compare-versions "$deb_installed" ge "$deb_latest"; then
            log_ok "$deb_pkg $deb_installed (already newest)"
            return
        fi
    fi
    # ensure_apt_packages reuses the global pkg variable, hence deb_* names.
    ensure_apt_packages ca-certificates curl
    tmpdir="$(mktemp -d)"
    chmod 755 "$tmpdir"
    # apt silently ignores a path with a colon, as in pkg:i386.
    deb_file="$tmpdir/${deb_pkg%%:*}.deb"
    curl -fsSL "$deb_url" -o "$deb_file"
    chmod 644 "$deb_file"
    apt_get install -y "$deb_file"
    rm -rf "$tmpdir"
    if [ -z "$(pkg_version "$deb_pkg")" ]; then
        log_warn "$deb_pkg was not installed from $deb_url"
        return 1
    fi
    log_ok "$deb_pkg $(pkg_version "$deb_pkg")${deb_installed:+ (was $deb_installed)}"
}

# --- Snaps ------------------------------------------------------------------
# Remove the snap of an app that is installed from a .deb instead.
remove_snap() {
    name="$1"
    if ! command -v snap >/dev/null 2>&1 || ! snap list "$name" >/dev/null 2>&1; then
        log_skip "snap $name not installed"
        return
    fi
    sudo snap remove "$name"
    log_ok "removed snap $name"
}
