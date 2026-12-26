#!/bin/sh
# Git with LFS, the GitHub CLI, ~/.gitconfig and the global hooks linked from
# this repo, and an ed25519 SSH key registered with GitHub.
# Because ~/.gitconfig is a symlink into the repo, later `git config --global`
# changes show up in `git diff` here. Safe to re-run.
#
#   sh modules/git/setup.sh login   # only the steps that ask something

set -eu

MODULE_DIR="$(cd "$(dirname "$0")" && pwd)"
DOTFILES_DIR="$(cd "$MODULE_DIR/../.." && pwd)"

. "$DOTFILES_DIR/lib/common.sh"

SSH_KEY="$HOME/.ssh/id_ed25519"
GH_KEYRING="/etc/apt/keyrings/githubcli-archive-keyring.gpg"
GH_SOURCES="/etc/apt/sources.list.d/github-cli.sources"

# Ubuntu 24.04 ships gh 2.45; attaching images (--attach) needs 2.99.
add_gh_repo() {
    section "Adding GitHub CLI apt repository (requires sudo)"
    if [ -f "$GH_KEYRING" ] && [ -f "$GH_SOURCES" ]; then
        log_ok "$GH_SOURCES (already exists)"
        return
    fi
    ensure_apt_packages ca-certificates curl
    key="$(mktemp)"
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o "$key"
    sudo install -D -m 644 "$key" "$GH_KEYRING"
    rm -f "$key"
    sudo tee "$GH_SOURCES" >/dev/null <<SRC
Types: deb
URIs: https://cli.github.com/packages
Suites: stable
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: $GH_KEYRING
SRC
    apt_get update
    log_ok "$GH_SOURCES"
}

install_packages() {
    section "Installing git"
    ensure_apt_packages git git-lfs gh curl
}

link_gitconfig() {
    section "Linking ~/.gitconfig"
    link "$DOTFILES_DIR/.gitconfig" "$HOME/.gitconfig"
}

# core.hooksPath in .gitconfig points at the hooks in this repo, so every repo
# on the machine runs them instead of its own .git/hooks. The link is for repos
# whose own config still names ~/.git_template/hooks.
link_hooks() {
    section "Linking ~/.git_template"
    link "$DOTFILES_DIR/.git_template" "$HOME/.git_template"
}

# Writes the lfs filter into ~/.gitconfig with the values the repo already
# tracks, so the repo stays clean. --skip-repo keeps it from touching the hooks
# of whatever repo the shell happens to be in.
setup_lfs() {
    section "Enabling git-lfs"
    git lfs install --skip-repo
    log_ok "git-lfs filters registered"
}

generate_ssh_key() {
    section "Generating SSH key"
    if [ -f "$SSH_KEY" ] && [ -f "$SSH_KEY.pub" ]; then
        log_ok "$SSH_KEY (already exists)"
        return
    fi
    if ! can_ask; then
        request_todo "SSH 鍵を作って GitHub に登録する: sh ~/dotfiles/setup.sh git"
        return
    fi
    if [ -f "$SSH_KEY" ]; then
        ssh-keygen -y -f "$SSH_KEY" > "$SSH_KEY.pub.tmp"
        mv "$SSH_KEY.pub.tmp" "$SSH_KEY.pub"
        log_ok "restored $SSH_KEY.pub from the private key"
        return
    fi
    install -d -m 700 "$HOME/.ssh"
    ssh-keygen -t ed25519 -C "$(git config --global user.email)" -f "$SSH_KEY"
    log_ok "generated $SSH_KEY"
}

# The claude module clones ~/ai-memory later, when nobody is there to type the
# passphrase.
unlock_ssh_key() {
    can_ask && [ -f "$SSH_KEY" ] && [ -n "${SSH_AUTH_SOCK:-}" ] || return 0
    [ ! -e "${AI_MEMORY_REPO:-$HOME/ai-memory}/.git" ] || return 0
    ! ssh-keygen -y -P "" -f "$SSH_KEY" >/dev/null 2>&1 || return 0
    ssh-add -T "$SSH_KEY.pub" >/dev/null 2>&1 || ssh-add "$SSH_KEY" || true
}

# GitHub's host keys from its HTTPS API, so the first ssh connection neither
# asks nor trusts whatever answers.
trust_github_host() {
    section "Trusting GitHub's SSH host keys"
    if ssh-keygen -F github.com >/dev/null 2>&1; then
        log_ok "github.com (already known)"
        return
    fi
    if ! keys="$(curl -fsSL --max-time 20 https://api.github.com/meta | python3 -c 'import json, sys
for key in json.load(sys.stdin)["ssh_keys"]:
    print("github.com", key)')"; then
        log_warn "could not read GitHub's host keys (offline?)"
        return
    fi
    install -d -m 700 "$HOME/.ssh"
    printf '%s\n' "$keys" >> "$HOME/.ssh/known_hosts"
    log_ok "added github.com to ~/.ssh/known_hosts"
}

# users/<name>/keys is public, so this needs no extra token scope.
ssh_key_registered() {
    gh_user="$(gh api user --jq .login 2>/dev/null)" || return 1
    gh api --paginate "users/$gh_user/keys" --jq '.[].key' 2>/dev/null |
        grep -qF "$(cut -d' ' -f2 "$SSH_KEY.pub")"
}

# admin:public_key is what gh itself asks for when it uploads a key.
register_ssh_key() {
    section "Registering the SSH key with GitHub"
    [ -f "$SSH_KEY.pub" ] || { log_skip "no $SSH_KEY.pub"; return 1; }
    if ssh_key_registered; then
        log_ok "$SSH_KEY.pub (already registered)"
        return
    fi
    if ! can_ask; then
        request_todo "GitHub にログインして SSH 鍵を登録する: sh ~/dotfiles/setup.sh git"
        return 1
    fi
    if gh auth status --hostname github.com >/dev/null 2>&1; then
        gh auth refresh --hostname github.com --scopes admin:public_key || return 1
    else
        gh auth login --hostname github.com --git-protocol ssh --web --scopes admin:public_key || return 1
    fi
    if ! ssh_key_registered; then
        gh ssh-key add "$SSH_KEY.pub" --title "$(hostname)" || return 1
    fi
    log_ok "registered $SSH_KEY.pub"
}

# A new machine clones this repo over HTTPS, which needs no key.
use_ssh_remote() {
    url="$(git -C "$DOTFILES_DIR" remote get-url origin 2>/dev/null || true)"
    case "$url" in
        https://github.com/*)
            git -C "$DOTFILES_DIR" remote set-url origin "git@github.com:${url#https://github.com/}"
            log_ok "the dotfiles remote now uses SSH"
            ;;
    esac
}

login() {
    generate_ssh_key
    unlock_ssh_key
    trust_github_host
    if register_ssh_key; then
        use_ssh_remote
    fi
}

main() {
    add_gh_repo
    install_packages
    if [ "${1:-}" = login ]; then
        login
        return
    fi
    link_gitconfig
    link_hooks
    setup_lfs
    login
}

main "$@"
