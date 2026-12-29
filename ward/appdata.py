"""The data behind the ward manager app: the people on this login.

No GTK here, nothing prints. `people()` turns a model store plus the attempt log into one record
per identity. `ward models --json` emits it for the app, which runs unprivileged and cannot read the
0600 store itself. How reliably face unlock works is shaped in history.py.
"""
from __future__ import annotations

import os
import re

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}")


def invoking_user() -> str:
    """The human behind this process: sudo's or pkexec's caller, else the kernel login user.

    SUDO_USER first (this runs in the actual sudo/pkexec shell, where it is reliable) — the auth
    path's client._human_user prefers the login uid instead, because there PAM_USER can be the root
    target and SUDO_USER may be absent in the root child. The two resolvers stay separate on
    purpose; the shared piece is the login-uid fallback (client._loginuid)."""
    if os.environ.get("SUDO_USER"):
        return os.environ["SUDO_USER"]
    from .client import _loginuid                      # one definition of the /proc/self/loginuid read
    import pwd
    for uid in (os.environ.get("PKEXEC_UID"), _loginuid()):
        try:
            u = int(uid)                               # PKEXEC_UID is a string; _loginuid an int or None
        except (TypeError, ValueError):
            continue
        if u not in (0, 0xffffffff):
            try:
                return pwd.getpwuid(u).pw_name
            except KeyError:
                pass
    return os.environ.get("USER") or "root"


def valid_name(name: str, owner: str = "") -> str:
    """'' when `name` can be a new identity, else why not (shown to the user)."""
    name = name.strip()
    if not NAME.fullmatch(name):
        return "use 1–32 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit"
    if owner and name == owner:
        return f"{owner} is the account owner — re-enrol instead"
    return ""


def people(st, owner: str, rows: list[dict] | None = None) -> list[dict]:
    """One record per identity in the store (owner first): models per camera, conditions,
    enrolled date, learned count, and its accepts from the log (`who=` names the matched identity;
    accepts without it are the owner's)."""
    rows = rows or []
    ids = st.identities()
    if "" in ids:
        ids.remove(""); ids.insert(0, "")
    out = []
    for ident in ids:
        ms = [m for m in st.models if m.identity == ident]
        spectra: dict[str, int] = {}
        for m in ms:
            if not m.learned:
                spectra[m.spectrum] = spectra.get(m.spectrum, 0) + 1
        mine = [r for r in rows if r["accepted"] and (r.get("who") or "") == ident]
        times = sorted(m.time for m in ms if m.time and not m.learned)
        out.append({
            "identity": ident, "name": ident or owner, "owner": ident == "",
            "models": spectra, "learned": sum(1 for m in ms if m.learned),
            "conditions": st.conditions(ident), "enrolled": times[0][:10] if times else "",
            "accepts": len(mine), "last_seen": mine[-1]["time"] if mine else "",
        })
    return out
