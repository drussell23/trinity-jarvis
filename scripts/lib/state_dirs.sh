# shellcheck shell=bash
# JARVIS's folders for shell scripts, from the one resolver that decides them.
#
#   . "<path to>/scripts/lib/state_dirs.sh"
#   jarvis_state_dirs [--ensure] VAR...      e.g. jarvis_state_dirs --ensure JARVIS_DATA_DIR
#
# Where JARVIS keeps its state is decided in one place,
# backend/core/state_dirs.py: the explicit folders a user set, else the legacy
# single folder this machine already uses (adopted), else the platform's
# standard folders. A script must not decide it again -- a second copy of the
# rule drifts from the first, and its folders then differ from the ones the
# running assistant uses. So this helper asks the resolver (`--shell`) and
# exports what it answers: one variable per role (JARVIS_CONFIG_DIR,
# JARVIS_DATA_DIR, JARVIS_CACHE_DIR, JARVIS_MODELS_DIR, JARVIS_LOG_DIR,
# JARVIS_RUNTIME_DIR, as the resolver names them) and JARVIS_STATE_LAYOUT.
# Every value arrives shell-quoted, so paths with spaces reach the script intact.
#
# The VARs a script names are the ones it needs: each must come back set to an
# absolute path, or the call fails (returns 1, after saying why) rather than
# leaving the script to write under an empty prefix ("/voice_unlock/...").
#
# Without Python 3 (a machine being bootstrapped) the resolver cannot run. The
# only folders known without it are the ones a user named, so then each VAR
# must already be set; nothing is guessed. --ensure creates the folders first:
# through the resolver (0700, its own safety checks) when it runs, else each
# named folder, private to the user.
#
# Python: $JARVIS_PYTHON when set, else python3 on PATH. On macOS the
# /usr/bin/python3 placeholder, without the command-line tools installed,
# opens an installer window instead of running; it is treated as absent.
#
# Bash 3.2 (macOS's /bin/bash) or later. Safe under `set -euo pipefail`.

_jarvis_sd_root() {
    # The checkout this file is in: <root>/scripts/lib/state_dirs.sh, found
    # through any symlink that sourced it.
    local file=${BASH_SOURCE[0]} target here
    while [ -L "$file" ]; do
        target=$(readlink "$file") || return 1
        case $target in /*) file=$target ;; *) file=$(dirname "$file")/$target ;; esac
    done
    here=$(cd "$(dirname "$file")" && pwd -P) || return 1
    (cd "$here/../.." && pwd -P)
}

_jarvis_sd_python() {
    # Print a Python 3 that will run, or return 1.
    local py
    if [ -n "${JARVIS_PYTHON:-}" ]; then
        # A Python the user named that cannot run is a mistake to report, not
        # a reason to fall back to guessing.
        py=$JARVIS_PYTHON
        [ -x "$py" ] || { echo "jarvis_state_dirs: JARVIS_PYTHON ($py) is not an executable" >&2; return 2; }
    else
        py=$(command -v python3 2>/dev/null) || return 1
    fi
    [ -x "$py" ] || return 1
    if [ "$(uname -s)" = Darwin ] && [ "$py" = /usr/bin/python3 ]; then
        /usr/bin/xcode-select -p >/dev/null 2>&1 || return 1
    fi
    printf '%s\n' "$py"
}

_jarvis_sd_absolute() {
    # True when the variable named $1 holds an absolute path.
    local value
    eval "value=\${$1:-}"
    case $value in /*) return 0 ;; *) return 1 ;; esac
}

jarvis_state_dirs() {
    local ensure="" root py out line name missing=""
    if [ "${1:-}" = --ensure ]; then ensure=--ensure; shift; fi
    for name in "$@"; do
        case $name in
            JARVIS_*[!A-Z0-9_]*) echo "jarvis_state_dirs: '$name' is not a variable name" >&2; return 2 ;;
            JARVIS_?*) ;;
            *) echo "jarvis_state_dirs: '$name' is not a JARVIS folder variable" >&2; return 2 ;;
        esac
    done

    local found=0
    py=$(_jarvis_sd_python) || found=$?
    [ "$found" -eq 2 ] && return 1
    if [ "$found" -eq 0 ]; then
        root=$(_jarvis_sd_root) || { echo "jarvis_state_dirs: cannot find the checkout" >&2; return 1; }
        # -I: the resolver needs only the standard library; nothing from the
        # caller's PYTHONPATH or user site may stand in for it.
        out=$("$py" -I "$root/backend/core/state_dirs.py" --shell $ensure) || {
            echo "jarvis_state_dirs: backend/core/state_dirs.py could not decide the folders" >&2
            return 1
        }
        # Only the resolver's own lines are evaluated: export JARVIS_NAME=<quoted>.
        while IFS= read -r line; do
            case $line in
                "export JARVIS_"*=*)
                    name=${line#export }; name=${name%%=*}
                    case $name in *[!A-Z0-9_]*) echo "jarvis_state_dirs: unexpected line: $line" >&2; return 1 ;; esac
                    ;;
                "") ;;
                *) echo "jarvis_state_dirs: unexpected line: $line" >&2; return 1 ;;
            esac
        done <<EOF
$out
EOF
        eval "$out"
    else
        for name in "$@"; do
            if ! _jarvis_sd_absolute "$name"; then
                missing="$missing $name"
            elif [ -n "$ensure" ]; then
                eval "(umask 077 && mkdir -p -- \"\${$name}\")" || return 1
            fi
        done
        if [ -n "$missing" ]; then
            echo "jarvis_state_dirs: no Python 3 here to ask backend/core/state_dirs.py where JARVIS's" \
                 "folders are; install Python 3, or set:$missing" >&2
            return 1
        fi
        export JARVIS_STATE_LAYOUT=explicit
        return 0
    fi

    for name in "$@"; do
        if ! _jarvis_sd_absolute "$name"; then missing="$missing $name"; fi
    done
    if [ -n "$missing" ]; then
        echo "jarvis_state_dirs: the resolver did not answer:$missing" >&2
        return 1
    fi
}

# jarvis_workspace_dir [CHECKOUT] -- the workspace folder of CHECKOUT (default:
# the checkout this helper is in), as backend/core/state_dirs.py's
# workspace_dir() names it: there, unless JARVIS_OV_WORKSPACE_REDIRECT keeps that
# checkout's state elsewhere or JARVIS_OV_STATE_DIR is absolute. One answer for
# the shell and for Python; nothing is made. Returns 1 with no Python to ask.
jarvis_workspace_dir() {
    local py root found=0
    py=$(_jarvis_sd_python) || found=$?
    if [ "$found" -ne 0 ]; then
        [ "$found" -eq 1 ] && echo "jarvis_workspace_dir: no Python 3 here to ask backend/core/state_dirs.py where the workspace is" >&2
        return 1
    fi
    root=$(_jarvis_sd_root) || { echo "jarvis_workspace_dir: cannot find the checkout" >&2; return 1; }
    "$py" -I "$root/backend/core/state_dirs.py" --workspace "${1:-$root}"
}

# jarvis_checkout -- the checkout this helper (and so its caller) is in,
# resolved through symlinks. Independent of the working folder and of HOME,
# so a script started by wsl.exe, systemd or cron finds the same tree an
# interactive shell would.
jarvis_checkout() {
    _jarvis_sd_root
}

# jarvis_venv_python -- the interpreter of JARVIS's Python environment:
# OV_PYTHON when set (it must then be an executable), else bin/python3 (or
# bin/python) of the venv backend/core/state_dirs.py names (--venv:
# JARVIS_VENV_DIR, else <data folder>/venv). Without Python 3 to ask, only an
# absolute JARVIS_VENV_DIR is accepted. Says why and returns 1 otherwise.
jarvis_venv_python() {
    local found=0 py root venv name
    if [ -n "${OV_PYTHON:-}" ]; then
        if [ -x "$OV_PYTHON" ]; then printf '%s\n' "$OV_PYTHON"; return 0; fi
        echo "jarvis_venv_python: OV_PYTHON ($OV_PYTHON) is not an executable" >&2
        return 1
    fi
    py=$(_jarvis_sd_python) || found=$?
    [ "$found" -eq 2 ] && return 1
    if [ "$found" -eq 0 ]; then
        root=$(_jarvis_sd_root) || { echo "jarvis_venv_python: cannot find the checkout" >&2; return 1; }
        venv=$("$py" -I "$root/backend/core/state_dirs.py" --venv) || return 1
    else
        case ${JARVIS_VENV_DIR:-} in
            /*) venv=$JARVIS_VENV_DIR ;;
            *) echo "jarvis_venv_python: no Python 3 here to ask backend/core/state_dirs.py; set JARVIS_VENV_DIR" >&2
               return 1 ;;
        esac
    fi
    for name in python3 python; do
        if [ -x "$venv/bin/$name" ]; then printf '%s\n' "$venv/bin/$name"; return 0; fi
    done
    echo "jarvis_venv_python: no interpreter in $venv -- set JARVIS_VENV_DIR to the venv (or OV_PYTHON to its python)" >&2
    return 1
}

# jarvis_main_checkout -- the repository's MAIN working tree, whichever tree
# (the main checkout or a linked worktree) the caller runs from: the parent of
# git's common directory. Outside git (an unpacked copy), the checkout itself.
jarvis_main_checkout() {
    local here common
    here=$(jarvis_checkout) || return 1
    common=$(git -C "$here" rev-parse --git-common-dir 2>/dev/null) || { printf '%s\n' "$here"; return 0; }
    case $common in /*) ;; *) common="$here/$common" ;; esac
    (cd "$common/.." && pwd -P)
}

# jarvis_in_linked_worktree -- true when the caller's checkout is a linked
# worktree, not the main one (git keeps a separate git-dir for each).
jarvis_in_linked_worktree() {
    local here gd cd_
    here=$(jarvis_checkout) || return 1
    gd=$(cd "$here" && cd "$(git rev-parse --git-dir 2>/dev/null)" 2>/dev/null && pwd -P) || return 1
    cd_=$(cd "$here" && cd "$(git rev-parse --git-common-dir 2>/dev/null)" 2>/dev/null && pwd -P) || return 1
    [ "$gd" != "$cd_" ]
}
