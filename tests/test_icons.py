"""Icons: found as root, and only names GNOME's own icon set still has."""
import glob
import os
import re
import tempfile
import unittest

from ward import display

WARD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ward")


class Icons(unittest.TestCase):
    def test_system_folder_is_added_when_the_environment_was_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "a", "icons")); os.makedirs(os.path.join(d, "b"))
            a, roots = os.path.join(d, "a", "icons"), [os.path.join(d, x) for x in "abc"]
            self.assertEqual(display.icon_dirs([], roots), [a])          # b has no icons, c does not exist
            self.assertEqual(display.icon_dirs([a], roots), [])          # already searched: not twice

    def test_a_theme_root_does_not_have_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("Adwaita", "Mine"):
                os.makedirs(os.path.join(d, n)); open(os.path.join(d, n, "index.theme"), "w").close()
            self.assertEqual(display.icon_theme("Papirus-Dark", ["/nowhere", d]), "Adwaita")
            self.assertEqual(display.icon_theme("Mine", [d]), "Mine")
            self.assertEqual(display.icon_theme("Papirus-Dark", ["/nowhere"]), "Papirus-Dark")    # nothing better to offer

    def test_the_session_is_set_before_gtk_is_imported(self):
        """Importing GTK opens the display: told later, a root window stays on X11."""
        src = open(os.path.join(WARD, "app.py"), encoding="utf-8").read(); main = src[src.index("def main("):]
        self.assertLess(main.index("use_user_session()\n"), main.index("import gi"))
        src = open(os.path.join(WARD, "display.py"), encoding="utf-8").read(); main = src[src.index("def open_display("):]
        self.assertLess(main.index("use_user_session()"), main.index("import appui"))

    def test_the_window_belongs_to_the_desktop_entry(self):
        """Otherwise the dock and Alt+Tab show a generic icon."""
        app_id = re.search(r'application_id="([^"]+)"', open(os.path.join(WARD, "app_window.py"), encoding="utf-8").read()).group(1)
        entry = open(os.path.join(os.path.dirname(WARD), "data", "ward.desktop"), encoding="utf-8").read()
        self.assertIn(f"StartupWMClass={app_id}\n", entry)

    def test_renderer_name_follows_gtk(self):
        from types import SimpleNamespace
        gtk = lambda minor: SimpleNamespace(get_major_version=lambda: 4, get_minor_version=lambda: minor)
        self.assertEqual([display.gl_renderer(gtk(m)) for m in (6, 13, 14, 24)], ["ngl", "ngl", "gl", "gl"])

    def test_every_icon_is_in_adwaita(self):
        """A personal icon theme hides a retired name; root and a plain GNOME show a broken picture."""
        have = {os.path.basename(f)[:-4] for d in display.icon_dirs() for f in glob.glob(os.path.join(d, "Adwaita", "symbolic", "*", "*.svg"))}
        if not have:
            self.skipTest("Adwaita icons are not installed")
        used = {n for f in glob.glob(os.path.join(WARD, "*.py")) for n in re.findall(r"[\"']([a-z0-9-]+-symbolic)[\"']", open(f, encoding="utf-8").read())}
        self.assertGreater(len(used), 20)
        self.assertEqual(sorted(used - have), [])


if __name__ == "__main__":
    unittest.main()
