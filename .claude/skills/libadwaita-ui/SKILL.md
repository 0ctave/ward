---
name: libadwaita-ui
description: Design and review ward's GTK4/libadwaita UI — the manager window (ward/app_window.py), the guided camera flows (ward/appui.py), and the pure-Cairo coach (ward/coach.py). Covers GNOME HIG essentials, the Adw widget vocabulary and when to use each, named style classes vs hand-rolled CSS, libadwaita version-gating with a graceful fallback, ward's own UI house rules, and the headless screenshot harness (tools/ui-shot.sh) to actually SEE a change. Load whenever editing or reviewing any GTK/libadwaita window, widget, CSS, layout, accessibility, or animation in ward.
---

# Designing ward's GTK4 + libadwaita UI

ward's GUI is GTK4 + libadwaita (PyGObject), native Wayland, GNOME 46 on the reference machine — but it MUST still start on libadwaita 1.1/1.2 (Ubuntu 22.04, Debian 12). Two surfaces: the **manager window** (`app_window.py` — a settings/management app built from `Adw.PreferencesPage`) and the **guided camera flows** (`appui.py` enrol/calibrate/lab/emitter windows + the pure-Cairo `coach.py`). Keep both feeling like a modern GNOME 46 app while degrading gracefully on old libadwaita.

## See your change (do this — don't design blind)

GNOME 46 blocks D-Bus screenshots, so CI can't render GTK. Use the headless harness to render a widget/window to a PNG and then **read the PNG** to actually look at it:

```
tools/ui-shot.sh --out /tmp/x.png --build tools.ui_gallery:cards --size 900x620 --theme dark
tools/ui-shot.sh --out /tmp/x.png --build tools.ui_gallery:empty_state --theme light
tools/ui-shot.sh --out /tmp/x.png                 # self-test (no ward import), proves the pipeline
```

`--build module:function` names a no-arg builder returning a `Gtk.Widget` or window; add builders to `tools/ui_gallery.py` (they call `ward.appui._load_css()`, so the snapshot uses ward's REAL styles). It runs under a virtual display with the Cairo renderer and captures via GTK's own GSK renderer — no desktop session needed. Iterate: edit → `ui-shot.sh` → Read the PNG → adjust. Capture BOTH `--theme dark` and `--theme light`; a change that looks right in one often breaks in the other.

## 1. GNOME HIG essentials (that matter here)

- **Spacing rhythm is 6 / 12 / 18 / 24.** Use only these for margins and inter-widget spacing; never 10/15/20. Window content margins 24 (18/20 for dense instrument windows); card interiors 12; tight clusters 6–8. A consistent rhythm is most of what makes a window read as GNOME-native vs. hand-assembled.
- **One HeaderBar per window, always `Adw.HeaderBar`.** It carries the title (via `Adw.WindowTitle` for title+subtitle) and the window actions (`pack_start`/`pack_end`). Never a `Gtk.HeaderBar` or a hand-rolled top bar — libadwaita styles it and makes it adaptive.
- **Title in the header, not the body.** Don't repeat the window/page name as a big label inside the content.
- **Visual hierarchy = grouping + weight, not rules and boxes.** Group settings into `Adw.PreferencesGroup`s with a title/description; let whitespace separate them. Avoid frames/borders around everything — boxed-list grouping is the idiom; drawn borders look dated.
- **Typography comes from named style classes, never font sizes.** `.title-1`…`.title-4`, `.heading`, `.caption`, `.dim-label`, `.numeric` for tabular figures. Set a size in CSS only for genuinely custom chrome.
- **Sentence case everywhere** — "Set up Ward", "Turn face unlock off?", "Unlock the keyring by face". Titles, buttons, rows, group headers. ALL-CAPS is reserved for tiny eyebrow labels with letter-spacing.
- **Buttons/actions are verb-first** — "Register", "Calibrate", "Forget", "Remove this person", not "OK"/"Submit". A destructive confirm's action label restates the verb ("Remove", "Delete", "Turn off"), never "Yes".
- **Dialogs: affirmative on the right, destructive styled red, Esc cancels, Enter confirms** (`set_default_response`/`set_close_response`).
- **Keyboard:** every control Tab-reachable and keyboard-operable; don't trap the keyboard (only claim a keystroke when it's a real window shortcut AND focus isn't in a text field); Esc always cancels.
- **Accessible names on anything a screen reader can't infer** — icon-only buttons and lone suffix controls: `update_property([Gtk.AccessibleProperty.LABEL], ["…"])`. For pixel-drawn UI (the coach), announce live state via `announce()` (GTK 4.14+) with an accessible DESCRIPTION fallback.
- **Reduce-motion is mandatory.** Read `Gtk.Settings.get_default().get_property("gtk-enable-animations")`; when off, freeze time-driven motion and snap animations to the end state. Prefer `Adw.TimedAnimation` (it snaps when animations are disabled).
- **Empty states get an `Adw.StatusPage`** (icon + title + description + one action), not a lonely label.

## 2. libadwaita widget vocabulary (what to use when)

Purpose + the mistake each fixes; version in parens (see §4 for gating).

- **`Adw.ApplicationWindow`** (1.0) — app top-level; `set_content()` once. **`Adw.Window`** (1.0) — secondary/tool windows (ward's enrol/lab/emitter/calibrate).
- **`Adw.ToolbarView`** (1.4) — wraps content with top/bottom bars that get adaptive styling; use per pane. Fixes a manual `[headerbar, content]` Box.
- **`Adw.NavigationSplitView`** (1.4) — sidebar + content, auto-collapses on narrow widths (with a breakpoint). ward's adaptive shell. **`Adw.OverlaySplitView`** (1.4) — sidebar OVERLAYS content; pick this for a collapsible inspector/tool panel, NavigationSplitView for primary navigation.
- **`Adw.ViewStack` + `Adw.ViewSwitcher`** (1.0) — ~2–5 peer views with an adaptive switcher. Use a split view instead when the sidebar lists more items or shows per-row icons.
- **`Adw.PreferencesPage` / `Adw.PreferencesGroup`** (1.0) — backbone of any settings/management surface: scrollable page of titled groups, clamped and spaced for you. **`Adw.ActionRow`** (1.0) — titled/subtitled row with prefix/suffix slots; `set_activatable_widget()`. **`Adw.ExpanderRow`** (1.0) — row revealing sub-rows (`add_row`).
- **`Adw.ComboRow`** (1.0); **`Adw.EntryRow`/`PasswordEntryRow`** (1.2); **`Adw.SwitchRow`/`SpinRow`** (1.4) — rows embedding a control with correct labelling. **NOTE:** ward deliberately uses `Adw.ActionRow` + a raw `Gtk.Switch`/`Gtk.DropDown` suffix (hand-labelled) because it targets 1.1 — keep that pattern; don't introduce a lone SwitchRow next to the hand-rolled ones unless the floor rises.
- **`Adw.StatusPage`** (1.0) — empty/first-run/error states. **`Adw.Banner`** (1.3) — full-width persistent in-window notice with an optional action ("Face unlock is off"); not for transient feedback. **`Adw.Toast` + `Adw.ToastOverlay`** (1.0) — transient, self-dismissing message that survives page changes; ward wraps its shell in a ToastOverlay (`self.toast`).
- **`Adw.Breakpoint`** (1.4) — declarative "when narrower than N, set these properties"; ward collapses at 550px. **`Adw.Clamp`** (1.0) — max-width + center for custom wide pages.
- **`Adw.Dialog`/`PreferencesDialog`/`AlertDialog`** (1.5) — adaptive dialogs. **NOTE:** ward can't use these yet (min 1.1) — it hand-builds `_Dialog` (`Gtk.Window`) and uses `Adw.MessageDialog` (1.2+, itself deprecated at 1.5) behind a gate.
- **`Adw.StyleManager`** (1.0) — the one source of truth for dark mode (`get_dark()`) and, at 1.6+, the system accent. No hardcoded palettes.

## 3. Styling the right way

- **Reach for a named style class before writing CSS:** `.suggested-action` / `.destructive-action`, `.flat`, `.pill`, `.card`, `.boxed-list`, `.linked`, `.toolbar`, `.osd`, `.title-1`…`.title-4`, `.heading`, `.caption`, `.numeric`, `.dim-label`. ward already uses most of these.
- **Color comes from the theme, never hex.** Use libadwaita named colors in CSS: `@accent_bg_color`/`@accent_fg_color`, `@success_bg_color`, `@warning_*`, `@error_*`, and `alpha(currentColor, 0.08)` for subtle fills. ward's whole CSS block does this. A fixed hex breaks in dark mode.
- **Custom Cairo drawing reads the live accent from the widget**, not a constant: ward keeps a hidden `.accent`-classed `Gtk.Label` and reads its colour at `realize` (`_rgba()`), then passes rgb into the coach/preview/metric-bar. Reserve semantic colours (green=held/done, red=dark/reject, amber=overshoot) and never let them track the accent. Dark mode from `Adw.StyleManager.get_default().get_dark()`.
- **Custom CSS only for chrome libadwaita doesn't provide** (eyebrow label, cue-word chip, kbd hint, thinned progress bar, card). Keep it in the single `CSS` byte-string, namespace classes `fu-`, load once via `_load_css()` at `STYLE_PROVIDER_PRIORITY_APPLICATION`, use `@define-color`/named colors so it stays theme-aware.

## 4. Version-gating

Floor is libadwaita 1.1 (Ubuntu 22.04 / Debian 12). Requirements: 1.0 — ApplicationWindow/Window/HeaderBar/PreferencesPage+Group/ActionRow/ExpanderRow/ComboRow/ViewStack+ViewSwitcher/StatusPage/Toast+ToastOverlay/Clamp/StyleManager(+get_dark). 1.2 — MessageDialog, EntryRow, PasswordEntryRow, ResponseAppearance. 1.3 — Banner. 1.4 — NavigationSplitView, OverlaySplitView, ToolbarView, Breakpoint, SwitchRow, SpinRow. 1.5 — Dialog, PreferencesDialog, AlertDialog. 1.6 — StyleManager accent-color API. GTK 4.14 — `Gtk.Widget.announce()`; GSK renderer `ngl`→`gl`.

The idiomatic check (ward's `adw_at_least`):
```python
def adw_at_least(minor: int) -> bool:
    return Adw.get_major_version() > 1 or Adw.get_minor_version() >= minor
```
Graceful fallback — build the modern widget when available, a plain-GTK equivalent otherwise, behind the same method boundary:
```python
root = self._adaptive_shell(body) if adw_at_least(4) else self._legacy_shell(body)
```
For a maybe-absent class, guard with `hasattr` and alias a stand-in (ward does this for `Adw.ResponseAppearance` and the dialog factory). Rules: (1) gate per feature with `adw_at_least`/`hasattr`, never on distro name; (2) keep the fallback behind the same signature so callers don't branch; (3) `try/except` around GTK-4.14-only calls; (4) a 1.4+ symbol must never be a hard import at module top without a guard — the app must still START on the floor version.

## 5. Pre-finish checklist

1. Spacing/margins use only 6/12/18/24.
2. New top-level content lives in a `PreferencesGroup`/`ActionRow` (manager) or the existing card/overlay pattern (camera windows) — not a bespoke layout.
3. Buttons/rows verb-first and sentence case; destructive → `.destructive-action` + confirm dialog; primary → `.suggested-action`.
4. User-facing strings in rows pass through `GLib.markup_escape_text()`.
5. Colors are named libadwaita colors / `alpha(currentColor,…)` — zero new hex; custom drawing reads the accent via `_rgba()` and dark via `StyleManager.get_dark()`.
6. New libadwaita widget (≥1.3) behind `adw_at_least(...)` with a 1.1 fallback; app still starts on the floor version.
7. Icon-only buttons and lone suffix controls have an accessible LABEL; activating rows set `set_activatable_widget`.
8. Keyboard: everything Tab-reachable; Esc cancels; no unconditional key-claiming.
9. Reduce-motion honored for any new animation (freeze/snap when disabled); prefer `Adw.TimedAnimation`.
10. Transient feedback → `Adw.Toast`; persistent condition → `Adw.Banner` (≥1.3) or the existing banner; never a lingering label.
11. Long-running / privileged work stays OFF the GTK thread (worker thread → `GLib.idle_add`); camera-window updates go through the snapshot-dict `_apply`.
12. No blocking calls in signal handlers (no sync `subprocess`, no camera open on the main loop).
13. `ui.py` (terminal helpers) untouched; GTK code only in `appui.py`/`app_window.py`/`coach.py`.
14. Custom-drawn UI is pure-Cairo and renders to a PNG.
15. **Rendered it with `tools/ui-shot.sh` and looked at the PNG** (dark AND light); window still opens as root over the user's Wayland socket.

## ward house rules (from the current code)

1. **Never merge `ui.py` and `appui.py`** (CLAUDE.md rule 4). `ui.py` = terminal helpers; GTK lives only in `appui.py`/`app_window.py`/`coach.py`. There's a regression test.
2. **GTK is imported lazily.** `app.py` stays GTK-free (testable without a display); only `app.main()` imports `app_window`. `appui.py` does `gi.require_version(...)` first. Don't add a top-level `from gi.repository import …` to a module tests import without a display.
3. **Version-gate with `adw_at_least(minor)`** (app_window.py:29); adaptive vs legacy shell split at app_window.py:236 (`_adaptive_shell`/`_legacy_shell`). The `Gtk.Stack` pages are shared by both shells.
4. **Dialogs go through the `message_dialog()` factory** (app_window.py:92); `_Dialog` mimics `Adw.MessageDialog` for <1.2; `RA` aliases `ResponseAppearance` with a `hasattr` guard. Don't call `Adw.MessageDialog`/`AlertDialog` directly.
5. **One CSS byte-string, namespaced `fu-`, loaded once via `_load_css()`** (appui.py:39), named theme colors only. Add classes there; don't spin up extra providers.
6. **Read the accent from a hidden `.accent` probe label at `realize`** via `_rgba()` (appui.py:81); dark from `StyleManager.get_dark()`. Pass rgb into Cairo; green/red/amber stay semantic, never the accent (coach.py:14).
7. **Root-over-user-Wayland env is set in `_Shell.__init__`** (appui.py:565): invoking user's Wayland env, `GSK_RENDERER` gl/ngl by version, `GTK_A11Y=none` when root. Don't touch it when subclassing `_Shell`.
8. **Camera windows use the snapshot-dict protocol** (`_Shell.run`/worker, appui.py:640): a worker thread calls `step()`→snapshot dict → `GLib.idle_add(self._apply, snap, PRIORITY_HIGH_IDLE)` with a single-flight guard; each window overrides `_apply`. Never touch widgets from the worker thread. Same for subprocess output in the manager (`Runner.reader`).
9. **Custom visuals are pure Cairo, split from GTK, so they render to PNG.** `coach.py` is GTK-free (`import cairo` only); `CoachView` is a thin `Gtk.DrawingArea`. DrawingAreas `queue_draw()` only when data changed. Verify coach/pose changes by rendering to PNG and against `WARD_UI_RECORD` recordings, not synthetic unit tests.
10. **Accessibility is explicit** — the manager auto-labels a suffix from its row title (app_window.py:216); DrawingAreas set `accessible_role=IMG` + LABEL; live guidance via `_say()`→`announce()` with a DESCRIPTION fallback.
11. **Don't trap the keyboard.** `_Shell._on_key` claims Enter/Q only when focus isn't editable; Esc always cancels; else return False (appui.py:603). A past version returned True unconditionally and froze keyboard nav.
12. **Reduce-motion is wired, keep it wired** (CoachView reads `gtk-enable-animations`; `coach.draw` zeroes blink/bob/pulse under `reduce_motion`; the manager fade uses `Adw.TimedAnimation`).
13. **Batch privileged work; don't fire a `pkexec` per toggle.** Settings changes collect into `self._pending` and apply as one `ward tune a=1 b=2 …` (app_window.py:887) so the admin prompt appears once.
14. **Full-window flows lock the chrome** — when the stack shows `camera`/`setup`, the sidebar/Refresh are disabled so a stray click can't abandon a half-done wizard (app_window.py:299). The `Gtk.Stack` is the single source of truth.
15. **Display-space rule (golden rule 5):** coach, coverage map, cue words and arrows are all DISPLAY space already (`gui.to_display` applied the mirror sign once). Direction is decided only in `cue_direction()` (appui.py:506); drawing routines add no sign. Never a second sign flip.
