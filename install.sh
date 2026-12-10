#!/usr/bin/env bash
# Install ward system-wide using the distro Python (the one Howdy, dlib and OpenCV live in).
#   sudo ./install.sh              install / upgrade
#   sudo ./install.sh --uninstall  remove (keeps /etc/ward; disable PAM first: sudo ward pam disable)
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
LIB=/usr/local/lib/ward
BIN=/usr/local/bin/ward
AUTH=/usr/local/bin/ward-auth
if [[ "${1:-}" == "--uninstall" ]]; then
  # every PAM file, not just common-auth (Fedora/Arch: system-auth; hand edits: sudo, gdm-password…)
  refs=$(grep -lE 'ward-auth|pam_ward\.so' /etc/pam.d/* 2>/dev/null | grep -v '\.ward-bak$' || true)
  if [[ -n "$refs" ]]; then
    echo "ward is still referenced in: $refs — run 'sudo ward pam disable' (and edit any hand-made lines) first"; exit 1
  fi
  systemctl disable --now ward.service 2>/dev/null || true
  rm -rf "$LIB" "$BIN" "$AUTH" /etc/systemd/system/ward.service /usr/local/lib/security/pam_ward.so /usr/share/applications/ward.desktop /usr/share/polkit-1/actions/org.ward.policy \
         /usr/share/icons/hicolor/scalable/apps/ward.svg /usr/share/icons/hicolor/symbolic/apps/ward-symbolic.svg
  command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q /usr/share/icons/hicolor || true
  echo "ward removed (config/models kept in /etc/ward)"; exit 0
fi
here=$(cd "$(dirname "$0")" && pwd)
hint() { PYTHONPATH="$here" /usr/bin/python3 -m ward.distro "$@" 2>/dev/null || echo "$*"; }
/usr/bin/python3 -c 'import cv2, numpy' 2>/dev/null || echo "warning: OpenCV/numpy missing for /usr/bin/python3 — $(hint opencv)"
/usr/bin/python3 -c 'import dlib' 2>/dev/null || echo "note: dlib missing (the ArcFace recogniser works without it) — $(hint dlib dlib-models)"
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1")' 2>/dev/null \
  || echo "note: GTK 4 + libadwaita bindings missing: windows fall back to text — $(hint gtk)"
first=0; [[ -e /etc/systemd/system/ward.service ]] || first=1
# the file layout is shared with the distro packages (packaging/): package, launchers, PAM module,
# desktop entry, polkit action, icons, unit
"$here/packaging/stage.sh" / /usr/local /etc/systemd/system
[[ -e /usr/local/lib/security/pam_ward.so ]] || echo "note: no native PAM module (keyring unlock) — $(hint gcc) and re-run"
# byte-compile now so the first ward-auth on the PAM path doesn't pay for it
/usr/bin/python3 -m compileall -q -j0 "$LIB" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q /usr/share/icons/hicolor || true
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
mkdir -p /etc/ward/models; chmod 700 /etc/ward/models
touch /var/log/ward.log; chmod 640 /var/log/ward.log; chgrp adm /var/log/ward.log 2>/dev/null || chgrp wheel /var/log/ward.log 2>/dev/null || true
# SELinux (Fedora/RHEL): files copied from a home directory keep user_home_t, which confined
# PAM callers (gdm, polkit) may not load or execute — give them the default system labels
if command -v selinuxenabled >/dev/null 2>&1 && selinuxenabled && command -v restorecon >/dev/null 2>&1; then
  restorecon -RF "$LIB" /usr/local/lib/security "$BIN" "$AUTH" /etc/ward /var/log/ward.log 2>/dev/null || true
  echo "SELinux: restored default labels"
fi
# resident engine (ward/daemon.py): models stay loaded, an unlock skips ~1 s of start-up.
# On by default on first install; `sudo ward daemon disable` turns it off and stays off.
if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  systemctl daemon-reload
  systemd-analyze verify /etc/systemd/system/ward.service 2>&1 | grep -v '^$' || true
  # Type=notify: start/restart return only once the models are warm (READY=1), so a sandbox the
  # engine cannot run in shows up here. Unlock never depends on it (the client falls back).
  daemon_fail="  ! resident engine did not start — unlock still works (in-process). See: journalctl -u ward -n 30"
  if [[ $first == 1 ]]; then
    if systemctl enable --now ward.service; then echo "resident engine enabled (fast unlock)"; else echo "$daemon_fail"; fi
  elif systemctl is-enabled --quiet ward.service; then
    if systemctl restart ward.service; then echo "resident engine restarted"; else echo "$daemon_fail"; fi
  fi
fi
# The PAM auth path runs as root, but `ward doctor` and the app's camera preview run as the user and
# need read access to /dev/video* — i.e. membership in the `video` group. Offer to add the invoking
# user (a re-login applies it). Never forced: skipped when already a member or not run via sudo.
if [[ -n "${SUDO_USER:-}" ]] && getent group video >/dev/null 2>&1; then
  if ! id -nG "$SUDO_USER" 2>/dev/null | tr ' ' '\n' | grep -qx video; then
    read -r -p "Add $SUDO_USER to the 'video' group so 'ward doctor'/the app can see the camera? [Y/n] " ans || ans=n
    if [[ ! $ans =~ ^[Nn] ]]; then
      usermod -aG video "$SUDO_USER" && echo "added $SUDO_USER to 'video' — log out and back in for it to apply"
    fi
  fi
fi
echo "installed: $BIN, $AUTH  (package in $LIB)"
echo "next:  open \"Ward\" from your applications (or run: ward) — it sets everything up."
echo "       headless / SSH?  sudo ward setup"
