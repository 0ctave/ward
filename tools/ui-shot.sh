#!/usr/bin/env bash
# Render a ward GTK4/libadwaita widget or window to a PNG headlessly, so UI changes can be seen
# without a desktop session (GNOME 46 blocks D-Bus screenshots). Thin launcher over tools/ui_shot.py:
# it finds a GTK-capable Python + the GI typelib env, then runs under a virtual display if needed.
#
#   tools/ui-shot.sh --out /tmp/x.png --build tools.ui_gallery:cards --size 900x620 --theme dark
#   tools/ui-shot.sh --out /tmp/x.png            # self-test window (no ward import)
#
# On most distros the system python3 already has PyGObject + the GTK/Adw typelibs, so this just adds
# a virtual display. On NixOS the typelibs are not on the ambient env, so it reuses the installed
# `ward` wrapper's environment and its bundled Python automatically.
set -euo pipefail
here=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
py=${WARD_GTK_PYTHON:-python3}

# NixOS (or any wrapped install): borrow the GI env + Python from the installed `ward` wrapper.
if [ -z "${GI_TYPELIB_PATH:-}" ] && command -v ward >/dev/null 2>&1; then
  wrapper=$(readlink -f "$(command -v ward)")
  env_src=$(mktemp)
  grep -v '^exec ' "$wrapper" > "$env_src" 2>/dev/null || true
  # shellcheck disable=SC1090
  source "$env_src"; rm -f "$env_src"
  wrapped="${wrapper%/*}/.ward-wrapped"
  if [ "$py" = python3 ] && [ -r "$wrapped" ]; then
    found=$(grep -oE '/nix/store/[^ ]*/bin/python3' "$wrapped" | head -1 || true)
    [ -n "$found" ] && py=$found
  fi
fi

export GSK_RENDERER=${GSK_RENDERER:-cairo}   # the GL renderer needs a GPU the virtual display lacks
export GTK_A11Y=${GTK_A11Y:-none}
export PYTHONPATH="$here/..:${PYTHONPATH:-}"

if [ -n "${WAYLAND_DISPLAY:-}" ] || [ -n "${DISPLAY:-}" ]; then
  exec "$py" "$here/ui_shot.py" "$@"               # a display exists — use it
fi
# headless: run under Xvfb (pulled via nix-shell when not installed)
run_xvfb() { exec xvfb-run -a -s "-screen 0 1600x1000x24" "$py" "$here/ui_shot.py" "$@"; }
if command -v xvfb-run >/dev/null 2>&1; then
  run_xvfb "$@"
elif command -v nix-shell >/dev/null 2>&1; then
  exec nix-shell -p xvfb-run --run "GDK_BACKEND=x11 xvfb-run -a -s '-screen 0 1600x1000x24' '$py' '$here/ui_shot.py' $*"
else
  echo "ui-shot: no display and no xvfb-run/nix-shell to make one" >&2; exit 1
fi
