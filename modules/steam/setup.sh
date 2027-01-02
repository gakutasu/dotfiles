#!/bin/sh
# Steam from the Ubuntu archive (steam-installer), with the i386 architecture
# and the 32-bit NVIDIA libraries it needs. Safe to re-run.

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

LAUNCHPAD_FILES="https://launchpad.net/ubuntu/+archive/primary/+files"

enable_i386() {
    if dpkg --print-foreign-architectures | grep -qx i386; then
        log_ok "i386 (already enabled)"
    else
        sudo dpkg --add-architecture i386
        log_ok "enabled i386"
    fi
    # apt_update skips recently fetched lists, even ones fetched without i386.
    if ls /var/lib/apt/lists/*_binary-i386_Packages* >/dev/null 2>&1; then
        apt_update
    else
        apt_get update
    fi
}

# Name of the package with the NVIDIA GL library, e.g. libnvidia-gl-620. Found
# by file, because transitional packages of older series can be installed too.
nvidia_gl_package() {
    dpkg -S /usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.0 2>/dev/null \
        | sed -n 's/^\([^ ]*\):amd64: .*/\1/p'
}

# Both architectures of the package must have the same version, so installing
# the newest i386 one would upgrade the whole driver. Take the version of the
# installed driver instead; the archive only keeps the newest version, and
# Launchpad has the older ones.
install_nvidia_i386() {
    gl_pkg="$(nvidia_gl_package)"
    if [ -z "$gl_pkg" ]; then
        log_skip "no NVIDIA driver from apt"
        return
    fi
    gl_version="$(pkg_version "$gl_pkg:amd64")"
    if [ "$(pkg_version "$gl_pkg:i386")" = "$gl_version" ]; then
        log_ok "$gl_pkg:i386 $gl_version (same as the driver)"
    elif apt-cache madison "$gl_pkg:i386" 2>/dev/null | grep -qF "| $gl_version |"; then
        apt_get install -y "$gl_pkg:i386=$gl_version"
        log_ok "$gl_pkg:i386 $gl_version"
    else
        install_deb_from_url "$gl_pkg:i386" "$LAUNCHPAD_FILES/${gl_pkg}_${gl_version}_i386.deb"
    fi
}

# The package stops at a dialog about nvidia-driver-libs:i386, a Debian name
# that Ubuntu does not have; install_nvidia_i386 covers it.
install_steam() {
    if [ -n "$(pkg_version steam-launcher)" ]; then
        log_skip "steam-launcher (Valve's .deb) is installed; it conflicts with steam-installer"
        return
    fi
    sudo env DEBIAN_FRONTEND=noninteractive apt-get -qq -o APT::Get::HideAutoRemove=true \
        install -y steam-installer
    log_ok "steam-installer $(pkg_version steam-installer)"
}

# Menu entry that starts the wrapper (see ./steam). Valve's entry appears with
# the first start of Steam, so the archive's entry is the base until then. Steam
# keeps an entry here that is not a symlink.
install_launcher() {
    section "Setting up the Steam launcher"
    mkdir -p "$HOME/.local/bin"
    link "$MODULE_DIR/steam" "$HOME/.local/bin/steam"

    base="$HOME/.steam/debian-installation/deb-installer/steam.desktop"
    [ -f "$base" ] || base=/usr/share/applications/steam.desktop
    if [ ! -f "$base" ]; then
        log_warn "no menu entry to start from: $base"
        return
    fi
    entry="${XDG_DATA_HOME:-$HOME/.local/share}/applications/steam.desktop"
    mkdir -p "${entry%/*}"
    tmp="$(mktemp "$entry.XXXXXX")"
    sed -e "s|^Exec=[^ ]*steam\b|Exec=$HOME/.local/bin/steam|" \
        -e 's/^Name=Install Steam$/Name=Steam/' \
        -e '/^PrefersNonDefaultGPU=/d' \
        -e '/^\[Desktop Entry\]/a PrefersNonDefaultGPU=true' "$base" >"$tmp"
    chmod 755 "$tmp"
    if [ ! -L "$entry" ] && cmp -s "$tmp" "$entry"; then
        rm -f "$tmp"
        log_ok "$entry"
    else
        if [ -f "$entry" ] && [ ! -L "$entry" ] && ! grep -q "^Exec=$HOME/.local/bin/steam" "$entry"; then
            ts="$(date +%Y%m%d-%H%M%S)"
            log_move "existing $entry => $entry.backup.$ts"
            mv "$entry" "$entry.backup.$ts"
        fi
        # A rename replaces a symlink itself, not the file of Steam it points to.
        mv -f "$tmp" "$entry"
        log_ok "wrote $entry"
    fi
}

main() {
    section "Installing Steam (requires sudo)"
    enable_i386
    install_nvidia_i386
    install_steam
    install_launcher
}

main "$@"
