#!/usr/bin/env bash
# Run ward (and its tests) from THIS working tree instead of the installed package — the way to try
# the latest code on real hardware WITHOUT a tag, a PR merge, or a nixos rebuild.
#
#   tools/dev.sh test                 # full unit suite (camera-free, no GTK)
#   tools/dev.sh test test_lab        # one test module
#   tools/dev.sh doctor               # any ward subcommand runs from the working tree
#   sudo tools/dev.sh lab --text      # run the working-tree lab in the terminal (needs cameras → root)
#   sudo tools/dev.sh lab             # the GTK lab window
#   sudo tools/dev.sh enroll --fresh  # register against the working-tree enrol/calibrate
#   sudo tools/dev.sh app             # the manager window
#   tools/dev.sh ring-lab             # try the enrolment ring with your own head (no root; enrols nothing)
#   tools/dev.sh ring-lab --demo      # the same without a camera
#   tools/dev.sh pose-record          # save how your landmarks move (positions, no pictures) to fix head-pose reading
#
#   sudo tools/dev.sh daemon          # ★ serve REAL unlocks (sudo / polkit / lock screen) from this
#                                     #   working tree: stops the installed ward.service, runs this
#                                     #   daemon on the same socket so pam_ward.so routes to it, and
#                                     #   restarts the installed service when you Ctrl+C. The quickest
#                                     #   way to feel an engine/daemon change in the actual login flow.
#
# It reuses the installed `ward` wrapper's env (GTK typelibs + WARD_DLIB_DIR + bundled python) so the
# engine and GUI work on NixOS; on other distros it falls back to the system python3.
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

if command -v ward >/dev/null 2>&1; then
  wrapper=$(readlink -f "$(command -v ward)")
  wrapped="${wrapper%/*}/.ward-wrapped"
  # ALWAYS adopt the bundled python + WARD_DLIB_DIR from the inner wrapper: the engine (numpy/cv2/
  # dlib) and the dlib models live there, the system python3 can't see them, and this must not hinge
  # on whether the shell already carries a GTK typelib path (if it does, the old gate skipped the
  # whole borrow and `tools/dev.sh test` ran on a bare python → mass import errors).
  if [ -r "$wrapped" ]; then
    inner=$(mktemp)
    grep -v '^exec ' "$wrapped" > "$inner" 2>/dev/null || true
    # shellcheck disable=SC1090
    source "$inner"; rm -f "$inner"      # sets WARD_DLIB_DIR (dlib models); no GTK vars — checked
    [ -z "$py" ] && py=$(grep -oE '/nix/store/[^ ]*/bin/python3' "$wrapped" | head -1 || true)
  fi
  # Borrow the GTK typelib env (GI_TYPELIB_PATH, GDK, XDG…) only when the shell doesn't already have
  # one, so GUI commands find Adw on NixOS without clobbering a working system env elsewhere. Under
  # sudo the shell's GI_TYPELIB_PATH is stripped, so this runs and the GUI works as root.
  if ! has_gtk; then
    env_src=$(mktemp)
    grep -v '^exec ' "$wrapper" > "$env_src" 2>/dev/null || true
    # shellcheck disable=SC1090
    source "$env_src"; rm -f "$env_src"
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
  daemon)
    sub=${1:-run}
    if [ "$sub" != run ]; then exec "$py" -m ward daemon "$sub" "$@"; fi   # daemon state, etc. → pass through
    # Serve REAL unlocks from this working tree: stop the installed ward.service, run this daemon on
    # the same socket (pam_ward.so / ward-auth route to it), and restart the installed one on exit so
    # you never walk away with face unlock down.
    if [ "$(id -u)" != 0 ]; then echo "run as root: sudo tools/dev.sh daemon"; exit 1; fi
    was_active=no
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet ward.service; then
      was_active=yes
      echo "dev.sh: stopping the installed ward.service (restarts on exit)…"
      systemctl stop ward.service
    fi
    # shellcheck disable=SC2329  # invoked indirectly via the trap below
    restore() { [ "$was_active" = yes ] && { echo; echo "dev.sh: restarting the installed ward.service…"; systemctl start ward.service; }; }
    trap restore EXIT INT TERM
    echo "dev.sh: serving real unlocks from $repo — Ctrl+C to stop and restore"
    "$py" -m ward daemon run
    exit 0 ;;
  ring-lab)
    exec "$py" "$repo/tools/ring_lab.py" "$@" ;;
  pose-record)
    exec "$py" "$repo/tools/pose_record.py" "$@" ;;
  "" | -h | --help)
    echo "usage: tools/dev.sh {test [module] | daemon | ring-lab [--demo] | pose-record | <ward subcommand> [args]}"
    echo "  tools/dev.sh test            # run the suite from this working tree"
    echo "  sudo tools/dev.sh lab --text # run the working-tree lab (cameras → root)"
    echo "  sudo tools/dev.sh daemon     # serve REAL unlocks from this working tree"
    exit 0 ;;
  *)
    exec "$py" -m ward "$cmd" "$@" ;;   # the working-tree ward CLI
esac
