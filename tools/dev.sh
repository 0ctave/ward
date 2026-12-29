#!/usr/bin/env bash
# Run ward (and its tests) from THIS working tree instead of the installed package — the easy way to
# try a branch without a nixos rebuild / reinstall.
#
#   tools/dev.sh test                 # full unit suite (camera-free, no GTK)
#   tools/dev.sh test test_lab        # one test module
#   sudo tools/dev.sh lab --text      # run the working-tree lab in the terminal (needs cameras → root)
#   sudo tools/dev.sh lab             # the GTK lab window
#   sudo tools/dev.sh app             # the manager window
#   tools/dev.sh ring-lab             # try the enrolment ring with your own head (no root; enrols nothing)
#   tools/dev.sh ring-lab --demo      # the same without a camera
#   tools/dev.sh pose-record          # save how your landmarks move (positions, no pictures) to fix head-pose reading
#   ward … equivalents: any subcommand works, e.g. tools/dev.sh doctor
#
# It reuses the installed `ward` wrapper's GTK typelib env (so GUI commands work on NixOS); on other
# distros it falls back to the system python3, which already has the typelibs.
set -euo pipefail
here=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
repo=$(dirname "$here")
py=${WARD_GTK_PYTHON:-}

# A GNOME session exports a GI_TYPELIB_PATH of its own that has no GTK in it: look for GTK, not for the variable.
has_gtk() {
  local d; local IFS=:
  for d in ${GI_TYPELIB_PATH:-}; do [ -e "$d/Gtk-4.0.typelib" ] && return 0; done
  return 1
}

if ! has_gtk && command -v ward >/dev/null 2>&1; then
  wrapper=$(readlink -f "$(command -v ward)")
  env_src=$(mktemp)
  grep -v '^exec ' "$wrapper" > "$env_src" 2>/dev/null || true
  # shellcheck disable=SC1090
  source "$env_src"; rm -f "$env_src"
  wrapped="${wrapper%/*}/.ward-wrapped"
  if [ -r "$wrapped" ]; then
    # the inner wrapper sets WARD_DLIB_DIR (dlib models) and names the bundled python
    inner=$(mktemp)
    grep -v '^exec ' "$wrapped" > "$inner" 2>/dev/null || true
    # shellcheck disable=SC1090
    source "$inner"; rm -f "$inner"
    [ -z "$py" ] && py=$(grep -oE '/nix/store/[^ ]*/bin/python3' "$wrapped" | head -1 || true)
  fi
fi
py=${py:-python3}
export PYTHONPATH="$repo:${PYTHONPATH:-}"

cmd=${1:-}
[ $# -gt 0 ] && shift || true
case "$cmd" in
  test)
    if [ $# -gt 0 ]; then exec "$py" -m unittest discover -s "$repo/tests" -p "$1.py"; fi
    exec "$py" -m unittest discover -s "$repo/tests" ;;
  ring-lab)
    exec "$py" "$repo/tools/ring_lab.py" "$@" ;;
  pose-record)
    exec "$py" "$repo/tools/pose_record.py" "$@" ;;
  "" | -h | --help)
    echo "usage: tools/dev.sh {test [module] | ring-lab [--demo] | pose-record | <ward subcommand> [args]}"
    echo "  tools/dev.sh test            # run the suite from this working tree"
    echo "  sudo tools/dev.sh lab --text # run the working-tree lab (cameras → root)"
    exit 0 ;;
  *)
    exec "$py" -m ward "$cmd" "$@" ;;   # the working-tree ward CLI
esac
