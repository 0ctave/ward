#!/usr/bin/env python3
"""Design options for the Overview and Reliability pages (mock data, for tools/ui-shot.sh).

    tools/ui-shot.sh --out X.png --build tools.design_home:overview_a --theme dark --size 1040x780

Six builders: {overview,reliability}_{now,a,b}. All of them run inside the real manager shell
(ward.app_window.App) with a mock report. "now" calls the shipping page methods unchanged; A and B
fill the same Adw.PreferencesPage through the same _group/_row/_button helpers, so an option that is
picked can move into app_window.py almost as it stands. Nothing here reads the log, the config or a
camera, and no button does anything.

Widgets are libadwaita 1.1 safe: ActionRow, ExpanderRow, PreferencesGroup.set_header_suffix.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from ward import __version__, appdata, attempts, health, reasons  # noqa: E402
from ward.app_window import App, level_icon  # noqa: E402
from ward.engine import config as cfgmod, policy  # noqa: E402

NOW = datetime(2026, 12, 29, 14, 40)
BENCH = ["emitter", "toggle-bench"]

CSS = b"""
.dh-card { padding: 18px; }
.dh-tick { min-width: 4px; border-radius: 3px; background: alpha(currentColor, 0.50); }
.dh-tick.failed { background: @error_color; }
.dh-key { min-width: 6px; min-height: 12px; }
.dh-key.failed { min-height: 18px; }
.dh-bar trough, .dh-bar progress { min-height: 6px; border-radius: 3px; }
.dh-ok { color: @success_color; }
.dh-warn { color: @warning_color; }
.dh-bad { color: @error_color; }
"""


# ---- mock data -------------------------------------------------------------------------------

def _rows():
    """50 attempts over six days, written as real log lines and read back by ward's own parser.

    Only outcomes the default policy can produce: sudo and admin prompts are strict (they need the photo
    check or the infrared light check to pass, and a colour match), so none of them unlocks in the dark."""
    day = [("07:58", "gdm-password", 0), ("08:20", "sudo", 0), ("09:41", "sudo", 0), ("11:05", "polkit-1", 0),
           ("13:12", "gdm-password", 0), ("14:37", "sudo", 0), ("17:02", "sudo", 0),
           ("20:48", "gdm-password", 1), ("22:15", "gdm-password", 1)]
    today = [("07:56", "gdm-password", 0), ("08:12", "sudo", 0), ("10:26", "polkit-1", 0),
             ("13:05", "gdm-password", 0), ("14:32", "sudo", 0)]
    failed = {"24T20:48": "no-match", "25T08:20": "liveness", "26T11:05": "no-face", "26T13:12": "no-match",
              "27T22:15": "liveness", "29T08:12": "liveness"}
    out = []
    for d in range(24, 30):
        for i, (hm, svc, dark) in enumerate(today if d == 29 else day):
            why = failed.get(f"{d}T{hm}")
            ir, rgb = 0.21 + 0.01 * ((d + i) % 7), 0.27 + 0.01 * ((d * 3 + i) % 6)
            if why == "no-match":
                ir, rgb = 0.49, 0.53
            ms = {None: 1080 + 70 * ((d + 2 * i) % 8), "liveness": 4100, "no-match": 4020, "no-face": 4000}[why]
            s = f"2026-12-{d}T{hm}:07 user=alex result={why or 'accept'}"
            if why != "no-face":
                s += f" ir={ir:.2f}" + ("" if dark else f" rgb={rgb:.2f}")
                if why != "no-match":           # the checks only run once the face is recognised
                    s += " votes=" + ("" if dark else "cross:PASS,") + ("cnn:ABSTAIN" if dark or why else "cnn:PASS")
                    s += ",motion:PASS" if dark and not why else ",motion:ABSTAIN"
            if d in (25, 28) and hm == "13:12":
                s += " who=Sam"
            if svc != "gdm-password":
                s += " policy=strict"
            s += f" frames=3 t={ms}ms detail='via {svc}{'; ir-only (dark)' if dark else ''}'"
            out.append(attempts.parse(s))
    return out


def _report():
    It, rows = health.Item, _rows()
    sm = attempts.summary(rows[-20:]); rec = cfgmod.DEFAULTS["recognition"]

    def sec(key, title, *items):
        return health.Section(key, title, list(items))
    return {
        "user": "Alex", "profile": "A", "policy": "balanced", "calibrated": None, "attempts": sm, "root": False,
        "identities": [], "conditions": [], "pam": True, "rows": rows, "cfg": copy.deepcopy(cfgmod.DEFAULTS),
        "daemon": {"installed": True, "active": True},
        "sections": [
            sec("cameras", "Cameras", It("ok", "/dev/video2  infrared 640x360"), It("info", "/dev/video0  colour 1280x720"),
                It("ok", "profile A: ir = usb:0000:0000:02 → /dev/video2, rgb = usb:0000:0000:00 → /dev/video0")),
            sec("emitter", "IR emitter", It("ok", "LED control known (unit 5 selector 2)"),
                It("warn", "switch speed not benchmarked — the shadow-test liveness voter is off", BENCH, "Benchmark")),
            sec("engine", "Engine", It("info", "recogniser: dlib ResNet (128-d)"),
                It("info", f"detector {rec['detector']} · gate {rec['certainty']} (rgb {rec['rgb_certainty']}) · fusion {rec['fusion_frames']}"),
                It("info", f"policy balanced — {policy.describe('balanced')}"),
                It("ok", "liveness for a still face: cross-spectrum, anti-spoof CNN")),
            sec("faces", "Faces", It("info", "model store needs root to read")),
            sec("access", "Login, sudo, keyring", It("ok", "face unlock enabled for login, sudo and polkit (native module)"),
                It("warn", "after a face login the keyring stays locked until first use", ["keyring", "enable"], "Unlock keyring by face"),
                It("ok", "resident engine running: unlocks skip start-up and model loading")),
            sec("attempts", "Attempts", It("ok", f"last 20: {sm['accepted']} accepted" + "".join(f", {k} {v}" for k, v in sm["reasons"].items())),
                It("info", f"median time to accept {sm['median_accept_ms']} ms")),
            sec("updates", "Updates", It("info", f"Ward {__version__} · run `ward update` to check for a newer release")),
            sec("compat", "Compatibility", It("info", "python 3.13.0 · opencv 4.12.0 (YuNet yes) · dlib yes"),
                It("ok", "GTK 4 + libadwaita available"), It("info", "gcc yes · TPM yes · encrypted root yes")),
        ]}


# ---- shell -----------------------------------------------------------------------------------

class _Mock(App):
    def refresh(self, people=False):        # never touch the real system
        pass

    def run_cmd(self, *a, **k):
        pass

    def load_people(self):
        pass


_keep = []


def _page(key, fill=None):
    """The real manager window on page `key`; `fill(app, page, report)` replaces the shipping content."""
    app = _Mock()
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.on_activate()
    prov = Gtk.CssProvider(); prov.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    rep = app.report = _report()
    if fill:
        fill(app, app.pages[key], rep)
    else:
        getattr(app, f"_{key}")(rep)
    app.stack.set_transition_duration(0)
    app.stack.set_visible_child_name(key)
    app.side.grab_focus()                   # no stray text selection or focus ring in the shots
    app.win.set_focus(None)
    _keep.append(app)
    return app.win


# ---- words -----------------------------------------------------------------------------------

PLACE = {"sudo": "for sudo", "gdm-password": "at the login or lock screen", "polkit-1": "at an admin prompt"}
# proposed plainer wording for ward/reasons.py LABEL (shared with `ward log --summary`); "now" keeps the shipping text
PLAIN = {"liveness": "not sure it was a real face"}
VOTER = {"cross": "infrared and colour pictures", "motion": "movement", "shadow": "infrared light check", "cnn": "photo check"}


def _place(r):
    return PLACE.get(r["service"], f"for {r['service'] or 'a test'}")


def _cap(s):
    return s[:1].upper() + s[1:]


def _time(r):
    return datetime.fromisoformat(r["time"])


def _day(r):
    n = (NOW.date() - _time(r).date()).days
    return "today" if n == 0 else "yesterday" if n == 1 else f"{_time(r).day} {_time(r):%B}"


def _when(r):
    return f"{_day(r)} at {_time(r):%H:%M}"


def _ago(r):
    m = int((NOW - _time(r)) / timedelta(minutes=1))
    return "just now" if m < 1 else f"{m} minute{'s' * (m != 1)} ago" if m < 60 else _when(r)


def _times(n):
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _reason(r):
    return PLAIN.get(r["reason"]) or reasons.label(r["reason"])


def _tip(*rows):
    """What helps with these failures (all the same reason). reasons.tip() says "move your head" for every
    liveness failure, but sudo and admin prompts are strict by default and do not count movement."""
    if rows[0]["reason"] != "liveness":
        return _cap(reasons.tip(rows[0]["reason"])) + "."
    strict = {policy.level_for(cfgmod.DEFAULTS, r["service"]) == "strict" for r in rows}
    if strict == {False}:
        return "Move your head slightly during the attempt."
    text = "Face the camera, with good light on your face."
    return text + (" At the login or lock screen, moving your head slightly helps too." if False in strict else "")


def _why(r):
    return _cap(_reason(r))


# ---- small widgets ---------------------------------------------------------------------------

def _label(text, *classes, wrap=True):
    lb = Gtk.Label(label=text, xalign=0, wrap=wrap)
    for c in classes:
        lb.add_css_class(c)
    return lb


def _icon(name, cls="", size=16):
    im = Gtk.Image.new_from_icon_name(name); im.set_pixel_size(size)
    if cls:
        im.add_css_class(cls)
    return im


def _strip(rows, height=30, grow=True):
    """One tick per attempt, oldest first. A failure is taller as well as red, so colour is not the only cue."""
    box = Gtk.Box(spacing=2, homogeneous=grow)
    box.set_valign(Gtk.Align.CENTER)
    for r in rows:
        t = Gtk.Box(); t.add_css_class("dh-tick"); t.set_valign(Gtk.Align.END)
        t.set_size_request(-1 if grow else 6, int(height * 0.55) if r["accepted"] else height)
        if not r["accepted"]:
            t.add_css_class("failed")
        t.set_tooltip_text(f"{_cap(_when(r))}: " + ("unlocked" if r["accepted"] else _reason(r)))
        box.append(t)
    n = sum(r["accepted"] for r in rows)
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"{n} of the last {len(rows)} attempts unlocked"])
    return box


def _key(text, failed=False):
    b = Gtk.Box(spacing=6)
    t = Gtk.Box(); t.set_valign(Gtk.Align.CENTER)
    for c in ("dh-tick", "dh-key") + (("failed",) if failed else ()):
        t.add_css_class(c)
    b.append(t); b.append(_label(text, "caption", "dim-label", wrap=False))
    return b


def _card(spacing=12):
    b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing); b.add_css_class("card"); b.add_css_class("dh-card")
    return b


def _hbox(*ws, spacing=12):
    b = Gtk.Box(spacing=spacing)
    for w in ws:
        b.append(w)
    return b


def _sub(title, subtitle="", icon=None, suffix=None):
    r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle))
    if hasattr(r, "set_subtitle_lines"):
        r.set_subtitle_lines(3)
    if icon:
        r.add_prefix(_icon(icon))
    if suffix is not None:
        r.add_suffix(suffix)
    return r


def _switch():
    s = Gtk.Switch(active=True); s.set_valign(Gtk.Align.CENTER); return s


def _checks(app, g, rep):
    """The shipping 'All checks' expander."""
    items = [(s, it) for s in rep["sections"] for it in s.items]
    ex = Adw.ExpanderRow(title="All checks", subtitle=f"{len(items)} items, {health.problems(rep)} need attention")
    for s, it in items:
        ex.add_row(_sub(it.text, s.title, level_icon(it.level)))
    g.add(ex)


LIGHT = ("Set up the infrared light check", "Ward times the infrared light once. After that it can confirm a real face without you moving.")
KEYRING = ("Unlock the keyring by face", "After a face login, the keyring still asks for your password the first time an app needs it.")


def _help(app, ex, *rows):
    """The advice rows inside a failure: what to do now, and the button that fixes it when there is one."""
    why = rows[0]["reason"]
    again = app._button("Register again", lambda: None, style="") if why == "no-match" else None
    ex.add_row(_sub("What helps right away", _tip(*rows), "dialog-information-symbolic", again))
    if why == "liveness":
        ex.add_row(_sub(*LIGHT, "emblem-system-symbolic", app._button("Set up", lambda: None)))


# ---- Overview --------------------------------------------------------------------------------

def overview_now():
    return _page("overview")


def overview_a():
    """The answer first: one sentence, the last failure, one thing to do."""
    def fill(app, p, rep):
        rows = rep["rows"]; rel = appdata.reliability(rows)
        last_ok = next(r for r in reversed(rows) if r["accepted"])
        bad = next(r for r in reversed(rows) if not r["accepted"])
        n = rel["reasons"][bad["reason"]]

        g = app._group(p, "")
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); words.set_hexpand(True)
        words.set_valign(Gtk.Align.CENTER)
        words.append(_label("Face unlock works most of the time", "title-2"))
        words.append(_label(f"Last unlocked {_ago(last_ok)}, {_place(last_ok)}. "
                            f"{rel['overall']['accepted']} of the last {rel['overall']['attempts']} attempts worked."))
        card = _card()
        card.append(_hbox(_icon("dialog-warning-symbolic", "dh-warn", 36), words,
                          app._button("Test unlock", lambda: None, style=""), spacing=18))
        g.add(card)

        g = app._group(p, "")
        app._row(g, "Use face unlock", "Your password always works too.", "system-lock-screen-symbolic", suffix=_switch())

        g = app._group(p, "Last time it failed")
        app._row(g, _why(bad), f"{_cap(_when(bad))}, {_place(bad)}. It then asked for your password.",
                 "dialog-error-symbolic", "See all failures", lambda: None)
        app._row(g, "What helps right away", _tip(bad), "dialog-information-symbolic")
        app._row(g, LIGHT[0], f"It failed this way {_times(n)}. {LIGHT[1]}",
                 "emblem-system-symbolic", "Set up", lambda: None, style="suggested-action")

        g = app._group(p, "Also useful")
        app._row(g, *KEYRING, "dialog-password-symbolic", "Turn on", lambda: None)
        _checks(app, g, rep)
    return _page("overview", fill)


def overview_b():
    """By place: is it working where I use it?"""
    def fill(app, p, rep):
        rows = rep["rows"][-50:]
        g = app._group(p, "")
        app._row(g, "Face unlock is on", "Your password always works too.", "avatar-default-symbolic", suffix=_switch())

        g = app._group(p, "Where you use it", "Counts are from your last 50 attempts. Bars show the last 10 in each place; a tall red bar is a failure.")
        for svc, title, icon in (("gdm-password", "Login and lock screen", "system-lock-screen-symbolic"),
                                 ("sudo", "sudo in a terminal", "utilities-terminal-symbolic"),
                                 ("polkit-1", "Admin prompts", "security-high-symbolic")):
            mine = [r for r in rows if r["service"] == svc]
            ok = [r for r in mine if r["accepted"]]; bad = [r for r in mine if not r["accepted"]]
            sub = f"Last unlocked {_ago(ok[-1])}"
            if bad:
                sub += f"\nLast failed {_when(bad[-1])}: {_reason(bad[-1])}"
            count = _label(f"{len(ok)} of {len(mine)}", "numeric", wrap=False); count.set_width_chars(8); count.set_xalign(1)
            app._row(g, title, sub, icon, suffix=_hbox(_strip(mine[-10:], 24, grow=False), count, spacing=12))
        if hasattr(g, "set_header_suffix"):          # libadwaita 1.1
            test = app._button("Test unlock", lambda: None, style=""); test.set_margin_start(12)
            g.set_header_suffix(test)

        g = app._group(p, "Make it better")
        app._row(g, *LIGHT, "emblem-system-symbolic", "Set up", lambda: None, style="suggested-action")
        app._row(g, *KEYRING, "dialog-password-symbolic", "Turn on", lambda: None)
        g = app._group(p, "")
        _checks(app, g, rep)
    return _page("overview", fill)


# ---- Reliability -----------------------------------------------------------------------------

def reliability_now():
    return _page("reliability")


def reliability_a():
    """Causes first: how often it fails, then each cause with its fix."""
    def fill(app, p, rep):
        rows = rep["rows"][-50:]; rel = appdata.reliability(rows); o = rel["overall"]
        g = app._group(p, "")
        card = _card()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); head.set_hexpand(True)
        head.append(_label(f"{o['accepted']} of {o['attempts']} attempts unlocked with your face", "title-2"))
        head.append(_label(f"The other {o['attempts'] - o['accepted']} times it asked for your password. "
                           f"A normal unlock takes {o['median_ms'] / 1000:.1f} seconds."))
        test = app._button("Test unlock", lambda: None, style="")
        card.append(_hbox(head, test))
        card.append(_strip(rows, 36))
        foot = Gtk.CenterBox()
        foot.set_start_widget(_label(_cap(_day(rows[0])), "caption", "dim-label", wrap=False))
        foot.set_center_widget(_hbox(_key("Unlocked"), _key("Failed", True), spacing=18))
        foot.set_end_widget(_label("Today", "caption", "dim-label", wrap=False))
        card.append(foot)
        g.add(card)

        g = app._group(p, "Why it failed", "Most common first.")
        for i, (why, n) in enumerate(rel["reasons"].items()):
            mine = [r for r in reversed(rows) if r["reason"] == why]
            ex = Adw.ExpanderRow(title=_why(mine[0]), subtitle=f"{_cap(_times(n))}, last {_when(mine[0])}")
            ex.add_prefix(_icon("dialog-error-symbolic"))
            _help(app, ex, *mine)
            ex.add_row(_sub("When it happened", "\n".join(f"{_cap(_when(r))}, {_place(r)}{', in the dark' if r['dark'] else ''}" for r in mine),
                            "x-office-calendar-symbolic"))
            ex.set_expanded(i == 0)
            g.add(ex)

        g = app._group(p, "Where it works", "Attempts that unlocked, by light and by place.")
        for title, icon, s in (("In daylight", "weather-clear-symbolic", rel["day"]), ("In the dark", "weather-clear-night-symbolic", rel["night"]),
                               ("Login and lock screen", "system-lock-screen-symbolic", rel["services"]["gdm-password"]),
                               ("sudo in a terminal", "utilities-terminal-symbolic", rel["services"]["sudo"]),
                               ("Admin prompts", "security-high-symbolic", rel["services"]["polkit-1"])):
            bar = Gtk.ProgressBar(fraction=s["rate"]); bar.add_css_class("dh-bar"); bar.set_size_request(160, -1); bar.set_valign(Gtk.Align.CENTER)
            count = _label(f"{s['accepted']} of {s['attempts']}", "numeric", wrap=False); count.set_width_chars(8); count.set_xalign(1)
            app._row(g, title, "", icon, suffix=_hbox(bar, count))
        g = app._group(p, "")
        app._row(g, "All attempts", "Every attempt with its time and place.", "document-open-recent-symbolic", "Show", lambda: None)
    return _page("reliability", fill)


def _readings(r):
    m = [f"{n} {r[k]:.2f}" for k, n in (("ir", "infrared"), ("rgb", "colour")) if r.get(k) is not None]
    v = [x.split(":") for x in r["votes"]]
    passed = [VOTER.get(a, a) for a, b in v if b == "PASS"]; none = [VOTER.get(a, a) for a, b in v if b == "ABSTAIN"]
    out = ["Face match: " + ", ".join(m) + " (lower is closer)"] if m else []
    out += ["Passed: " + ", ".join(passed)] if passed else []
    out += ["No answer: " + ", ".join(none)] if none else []
    return "\n".join(out)


def reliability_b():
    """History first: a diary of attempts, failures standing out, quiet unlocks folded together."""
    def fill(app, p, rep):
        rows = rep["rows"][-50:]; o = appdata.reliability(rows)["overall"]; nbad = o["attempts"] - o["accepted"]
        g = app._group(p, "")
        app._row(g, f"{o['accepted']} of the last {o['attempts']} attempts worked",
                 f"A normal unlock takes {o['median_ms'] / 1000:.1f} seconds. If it fails, use your password.",
                 "dialog-warning-symbolic", "Test unlock", lambda: None, style="")
        both = Gtk.ToggleButton(label="All attempts", active=True); only = Gtk.ToggleButton(label=f"Only failures ({nbad})", group=both)
        seg = _hbox(both, only, spacing=0); seg.add_css_class("linked"); seg.set_halign(Gtk.Align.CENTER)
        g = app._group(p, ""); g.add(seg)

        newest = next(r for r in reversed(rows) if not r["accepted"])
        days = {}
        for r in reversed(rows):
            days.setdefault(_day(r), []).append(r)
        for day, rs in days.items():
            g = app._group(p, _cap(day))
            i = 0
            while i < len(rs):
                r = rs[i]
                if r["accepted"]:
                    run = []
                    while i < len(rs) and rs[i]["accepted"]:
                        run.append(rs[i]); i += 1
                    if len(run) == 1:
                        g.add(_sub(f"Unlocked {_place(r)}" + (f" as {r['who']}" if r.get("who") else ""), f"{_time(r):%H:%M}", "emblem-ok-symbolic"))
                        continue
                    ex = Adw.ExpanderRow(title=f"{len(run)} unlocks", subtitle=f"{_time(run[-1]):%H:%M} to {_time(run[0]):%H:%M}")
                    ex.add_prefix(_icon("emblem-ok-symbolic"))
                    for x in run:
                        ex.add_row(_sub(f"Unlocked {_place(x)}" + (f" as {x['who']}" if x.get("who") else ""),
                                        f"{_time(x):%H:%M}, {x['ms'] / 1000:.1f} seconds{', in the dark' if x['dark'] else ''}"))
                    g.add(ex); continue
                i += 1
                ex = Adw.ExpanderRow(title=f"Failed: {_reason(r)}",
                                     subtitle=f"{_time(r):%H:%M}, {_place(r)}{', in the dark' if r['dark'] else ''}")
                ex.add_prefix(_icon("dialog-error-symbolic", "dh-bad"))
                _help(app, ex, r)
                detail = _readings(r)
                if detail:
                    ex.add_row(_sub("What the cameras measured", detail, "camera-web-symbolic"))
                ex.set_expanded(r is newest)
                g.add(ex)
    return _page("reliability", fill)
