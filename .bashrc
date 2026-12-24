# ~/.bashrc: executed by bash(1) for non-login shells.
# see /usr/share/doc/bash/examples/startup-files (in the package bash-doc)
# for examples

# If not running interactively, don't do anything
case $- in
    *i*) ;;
      *) return;;
esac

# don't put duplicate lines or lines starting with space in the history.
# See bash(1) for more options
HISTCONTROL=ignoreboth

# append to the history file, don't overwrite it
shopt -s histappend

# for setting history length see HISTSIZE and HISTFILESIZE in bash(1)
HISTSIZE=1000
HISTFILESIZE=2000

# check the window size after each command and, if necessary,
# update the values of LINES and COLUMNS.
shopt -s checkwinsize

# If set, the pattern "**" used in a pathname expansion context will
# match all files and zero or more directories and subdirectories.
#shopt -s globstar

# make less more friendly for non-text input files, see lesspipe(1)
[ -x /usr/bin/lesspipe ] && eval "$(SHELL=/bin/sh lesspipe)"

# set variable identifying the chroot you work in (used in the prompt below)
if [ -z "${debian_chroot:-}" ] && [ -r /etc/debian_chroot ]; then
    debian_chroot=$(cat /etc/debian_chroot)
fi

# set a fancy prompt (non-color, unless we know we "want" color)
case "$TERM" in
    xterm-color|*-256color) color_prompt=yes;;
esac

# uncomment for a colored prompt, if the terminal has the capability; turned
# off by default to not distract the user: the focus in a terminal window
# should be on the output of commands, not on the prompt
#force_color_prompt=yes

if [ -n "$force_color_prompt" ]; then
    if [ -x /usr/bin/tput ] && tput setaf 1 >&/dev/null; then
	# We have color support; assume it's compliant with Ecma-48
	# (ISO/IEC-6429). (Lack of such support is extremely rare, and such
	# a case would tend to support setf rather than setaf.)
	color_prompt=yes
    else
	color_prompt=
    fi
fi

if [ "$color_prompt" = yes ]; then
    PS1='${debian_chroot:+($debian_chroot)}\[\033[01;32m\]\u@\h\[\033[00m\]:\[\033[01;34m\]\w\[\033[00m\]\$ '
else
    PS1='${debian_chroot:+($debian_chroot)}\u@\h:\w\$ '
fi
unset color_prompt force_color_prompt

# If this is an xterm set the title to user@host:dir
case "$TERM" in
xterm*|rxvt*)
    PS1="\[\e]0;${debian_chroot:+($debian_chroot)}\u@\h: \w\a\]$PS1"
    ;;
*)
    ;;
esac

# enable color support of ls and also add handy aliases
if [ -x /usr/bin/dircolors ]; then
    test -r ~/.dircolors && eval "$(dircolors -b ~/.dircolors)" || eval "$(dircolors -b)"
    alias ls='ls --color=auto'
    #alias dir='dir --color=auto'
    #alias vdir='vdir --color=auto'

    alias grep='grep --color=auto'
    alias fgrep='fgrep --color=auto'
    alias egrep='egrep --color=auto'
fi

# colored GCC warnings and errors
#export GCC_COLORS='error=01;31:warning=01;35:note=01;36:caret=01;32:locus=01:quote=01'

# some more ls aliases
alias ll='ls -alF'
alias la='ls -A'
alias l='ls -CF'

# Add an "alert" alias for long running commands.  Use like so:
#   sleep 10; alert
alias alert='notify-send --urgency=low -i "$([ $? = 0 ] && echo terminal || echo error)" "$(history|tail -n1|sed -e '\''s/^\s*[0-9]\+\s*//;s/[;&|]\s*alert$//'\'')"'

# Alias definitions.
# You may want to put all your additions into a separate file like
# ~/.bash_aliases, instead of adding them here directly.
# See /usr/share/doc/bash-doc/examples in the bash-doc package.

if [ -f ~/.bash_aliases ]; then
    . ~/.bash_aliases
fi

# enable programmable completion features (you don't need to enable
# this, if it's already enabled in /etc/bash.bashrc and /etc/profile
# sources /etc/bash.bashrc).
if ! shopt -oq posix; then
  if [ -f /usr/share/bash-completion/bash_completion ]; then
    . /usr/share/bash-completion/bash_completion
  elif [ -f /etc/bash_completion ]; then
    . /etc/bash_completion
  fi
fi

# USER SETTINGS

# editor
export EDITOR='nano'


# CUDA and cuDNN paths
export PATH="/usr/local/cuda/bin:${PATH}"
export LD_LIBRARY_PATH="/usr/local/cuda/lib64:${LD_LIBRARY_PATH}"


# fzf
source /usr/share/doc/fzf/examples/key-bindings.bash

# .mp4 to gif
togif() {
    local input="$1"
    local fps="${2:-7}"
    local width="${3:-640}"
    local output="${input%.mp4}.gif"
    ffmpeg -i "$input" -vf "fps=${fps},scale=${width}:-1:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=128[p];[s1][p]paletteuse=dither=bayer" -loop 0 "$output"
}
complete -f -o plusdirs -X '!*.mp4' togif

# _complete_lines <typed>: offer the lines of stdin as Tab completion. Not
# "compgen -W", which runs a $(command) that is part of a name.
_complete_lines() {
    local line
    COMPREPLY=()
    while IFS= read -r line; do
        [[ $line == "$1"* && $line != *[!A-Za-z0-9_.+-]* ]] && COMPREPLY+=("$line")
    done
}

# Tab completion that these tools can print themselves, loaded on the first Tab
# to keep the shell start fast. 124 makes bash look the completion up again.
_load_own_completion() {
    local name=${1##*/}
    complete -r "$name"
    case "$name" in
        npm) eval "$(npm completion 2>/dev/null)" ;;
        codex) eval "$(codex completion bash 2>/dev/null)" ;;
    esac
    return 124
}
complete -F _load_own_completion npm codex

# claude prints no completion, so take the names from its help.
_claude_complete() {
    [ "$COMP_CWORD" -eq 1 ] || [ "${2#-}" != "$2" ] || return
    _complete_lines "$2" < <(claude --help 2>/dev/null | awk '
        /^[A-Z][a-z]*:/ { commands = /^Commands/ }
        commands && /^  [a-z]/ { gsub(/\|/, "\n", $1); print $1 }
        /^  -/ { for (i = 1; $i ~ /^-/; i++) { sub(/,$/, "", $i); if ($i ~ /^--/) print $i } }')
}
complete -o default -F _claude_complete claude

# Module names after "./setup.sh" or "sh <dir>/setup.sh" of the dotfiles
_setup_sh_complete() {
    local i=0 script dir=. module
    [ "${1##*/}" = sh ] && i=1
    script=${COMP_WORDS[i]/#\~/$HOME}
    if [ "$COMP_CWORD" -gt "$i" ] && [ "${script##*/}" = setup.sh ]; then
        [[ $script == */* ]] && dir=${script%/*}
        _complete_lines "$2" < <(for module in "$dir"/modules/*/setup.sh; do
            module=${module%/setup.sh}
            echo "${module##*/}"
        done)
    elif [ "$i" -eq 1 ]; then
        # The file of bash-completion takes over "sh" when it is loaded.
        if ! declare -F _sh >/dev/null; then
            source /usr/share/bash-completion/completions/sh 2>/dev/null || return
            complete -o default -F _setup_sh_complete sh
        fi
        _sh "$@"
    fi
}
complete -o default -F _setup_sh_complete setup.sh sh

# ROS2
# The ROS and colcon setup files call this once per command, and each call starts
# Python. Keep the output until argcomplete changes; ctime, because apt keeps
# the old mtime of a file.
register-python-argcomplete() {
    local tool cache stamp saved out
    tool=$(type -P register-python-argcomplete) || return
    case "$tool" in
        /usr/bin/* | /bin/*) ;;
        *)
            # From a venv or pip: its library is somewhere else, so do not cache.
            "$tool" "$@"
            return
            ;;
    esac
    cache=~/.cache/argcomplete/${*//\//_}
    stamp="# $(stat -Lc %i.%.Z.%s "$tool" /usr/lib/python3/dist-packages/argcomplete/shell_integration.py 2>/dev/null | tr '\n' ' ')"
    if [ -f "$cache" ]; then
        saved=$(<"$cache")
        if [ "${saved%%$'\n'*}" = "$stamp" ]; then
            printf '%s\n' "$saved"
            return
        fi
    fi
    out=$("$tool" "$@") || return
    printf '%s\n' "$out"
    # Through a temporary file, for terminals that open at the same time.
    mkdir -p "${cache%/*}" && printf '%s\n' "$stamp" "$out" >"$cache.$$" && mv "$cache.$$" "$cache"
}
source /usr/share/vcstool-completion/vcs.bash
# BEGIN ANSIBLE MANAGED BLOCK FOR ROS2 ENV
export ROS_DOMAIN_ID=31
export RCUTILS_COLORIZED_OUTPUT=1
# END ANSIBLE MANAGED BLOCK FOR ROS2 ENV
# BEGIN ANSIBLE MANAGED BLOCK FOR COLCON ENV
source /usr/share/colcon_cd/function/colcon_cd.sh
source /usr/share/colcon_argcomplete/hook/colcon-argcomplete.bash
# END ANSIBLE MANAGED BLOCK FOR COLCON ENV

# DDS
# BEGIN ANSIBLE MANAGED BLOCK FOR DDS
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
export CYCLONEDDS_URI=file://$HOME/cyclonedds.xml
# END ANSIBLE MANAGED BLOCK FOR DDS

# myROS2
#export ROS_LOCALHOST_ONLY=1 # Enable only localhost
#export LIBGL_ALWAYS_SOFTWARE=1 # Disable hardware acceleration for GUI tools
export RCUTILS_CONSOLE_OUTPUT_FORMAT='[{function_name}():{line_number}]: {message}' # Simplify log output
# export RCUTILS_LOGGING_SEVERITY_THRESHOLD=DEBUG # Set default log level to DEBUG
source ~/ros2_alias.sh


# secrets
source ~/.secrets/.secrets

# machine-local overrides (untracked)
if [ -f ~/.bashrc.local ]; then
    source ~/.bashrc.local
fi
