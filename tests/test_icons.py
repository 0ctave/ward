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
