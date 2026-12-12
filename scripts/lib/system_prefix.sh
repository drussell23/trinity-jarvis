# shellcheck shell=bash
# Where system-wide software is installed on this machine, for installers.
#
#   . "<path to>/scripts/lib/system_prefix.sh"
#   prefix=$(jarvis_system_prefix) || exit 1        # e.g. "$prefix/bin/<tool>"
#
# The prefix is backend/core/host_tools.py's answer (system_prefix:
# JARVIS_SYSTEM_PREFIX when it is absolute, else DEFAULT_SYSTEM_PREFIX). It is
# written there and nowhere else, so an installer cannot drift from the code
# that looks for what it installed. This helper asks it through the same
# Python lookup scripts/lib/state_dirs.sh uses.
#
# Without Python 3 the only prefix known is one the user named: then
# JARVIS_SYSTEM_PREFIX must be set to an absolute path; nothing is guessed.
#
# Not for security roots: the voice-unlock helpers live at fixed, root-owned
# paths (backend/voice_unlock/authplugin/install/common.sh) no variable moves.
#
# Bash 3.2 or later. Safe under `set -euo pipefail`.

# Beside this file; found with the shell's own expansion (no dirname, which a
# bootstrapping machine's PATH may lack).
case ${BASH_SOURCE[0]} in */*) _jarvis_sp_dir=${BASH_SOURCE[0]%/*} ;; *) _jarvis_sp_dir=. ;; esac
# shellcheck source=state_dirs.sh
. "$_jarvis_sp_dir/state_dirs.sh"

jarvis_system_prefix() {
    local found=0 py root
    py=$(_jarvis_sd_python) || found=$?
    [ "$found" -eq 2 ] && return 1                 # JARVIS_PYTHON named and broken: already said why
    if [ "$found" -eq 0 ]; then
        root=$(_jarvis_sd_root) || { echo "jarvis_system_prefix: cannot find the checkout" >&2; return 1; }
        "$py" -I "$root/backend/core/host_tools.py" --system-prefix
        return
    fi
    case ${JARVIS_SYSTEM_PREFIX:-} in
        /*) printf '%s\n' "$JARVIS_SYSTEM_PREFIX" ;;
        *)  echo "jarvis_system_prefix: no Python 3 here to ask backend/core/host_tools.py; set JARVIS_SYSTEM_PREFIX" >&2
            return 1 ;;
    esac
}
