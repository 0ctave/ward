"""history.py: the log shaped for the manager's Overview and Reliability pages (no GTK, no camera)."""
import copy
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from ward import attempts, health, history
from ward.engine import config

NOW = datetime(2026, 12, 29, 14, 40)
CFG = copy.deepcopy(config.DEFAULTS)
CFG["cameras"].update(ir="a", rgb="b")


def row(t="29T14:33", svc="sudo", why=None, dark=False, ms=1200, user="alex", who=""):
    t = t if len(t) > 8 else f"2026-12-{t}:00"
    w = f" who={who}" if who else ""
    return attempts.parse(f"{t} user={user} result={why or 'accept'}{w} frames=3 t={ms}ms detail='via {svc}{'; ir-only (dark)' if dark else ''}'")


def cfg(**security):
    c = copy.deepcopy(CFG); c["security"].update(security); return c


class Times(unittest.TestCase):
    def test_today_yesterday_date_and_year(self):
        self.assertEqual(history.when(row("29T08:12"), NOW), "today at 08:12")
        self.assertEqual(history.when(row("28T22:15"), NOW), "yesterday at 22:15")
        self.assertEqual(history.when(row("24T20:48"), NOW), "24 December at 20:48")
        self.assertEqual(history.when(row("2025-03-02T09:05:00"), NOW), "2 March 2025 at 09:05")

    def test_ago_within_the_hour(self):
        self.assertEqual(history.ago(row("29T14:39"), NOW), "1 minute ago")
        self.assertEqual(history.ago(row("29T14:40"), NOW), "just now")
        self.assertEqual(history.ago(row("29T13:41"), NOW), "59 minutes ago")
        self.assertEqual(history.ago(row("29T13:40"), NOW), "today at 13:40")
        self.assertEqual(history.ago(row("29T15:00"), NOW), "today at 15:00")       # the clock went back: no negative minutes

    def test_a_torn_time_does_not_crash(self):
        r = row(); r["time"] = "2026-12-2"
        self.assertEqual(history.when(r, NOW), "at an unknown time")
        self.assertEqual(history.attempt_text(r)[1], "1.2 seconds")
        self.assertEqual(len(history.by_day([r], NOW)), 1)


class Places(unittest.TestCase):
    def cards(self, rows, c=CFG, screens=(history.SCREENS[0],)):
        return {x.place.key: x for x in history.place_cards(rows, c, list(screens), NOW)}

    def test_counts_last_unlock_and_last_failure(self):
        c = self.cards([row("28T10:00", why="liveness"), row(), row("29T13:05", "gdm-password")])
        self.assertEqual(c["sudo"].lines, ["Last unlocked 7 minutes ago", "Last failed yesterday at 10:00: not sure it was a real face"])
        self.assertEqual((c["sudo"].accepted, c["sudo"].attempts), (1, 2))
        self.assertEqual(c["gdm"].lines, ["Last unlocked today at 13:05"])
        self.assertEqual(c["polkit"].lines, ["No attempts yet"])
        self.assertEqual(list(c), ["gdm", "sudo", "polkit"])                        # and never "test"

    def test_failures_only(self):
        c = self.cards([row(why="no-face")])
        self.assertEqual(c["sudo"].lines[0], "Not unlocked with your face yet")

    def test_bars_are_the_last_ten(self):
        c = self.cards([row(why="no-match")] * 5 + [row()] * 10)["sudo"]
        self.assertEqual((len(c.recent), sum(r["accepted"] for r in c.recent), c.accepted, c.attempts), (10, 10, 10, 15))

    def test_a_rarely_used_place_keeps_its_last_unlock(self):
        c = self.cards([row("02T09:00", "polkit-1")] + [row()] * 60)
        self.assertEqual(c["polkit"].lines, ["Last unlocked 2 December at 09:00"]); self.assertEqual(c["polkit"].attempts, 0)

    def test_test_unlocks_are_not_in_the_counts(self):
        c = self.cards([row("28T09:00")] * 3 + [row(svc="")] * 60)
        self.assertEqual((c["sudo"].attempts, c["sudo"].accepted), (3, 3)); self.assertNotIn("test", c)
        self.assertEqual(history.visits([row(svc=""), row(why="ssh"), row()])[0]["service"], "sudo")

    def test_strict_place_without_a_colour_camera(self):
        c = copy.deepcopy(CFG); c["cameras"]["rgb"] = ""
        cards = self.cards([row(why="no-match")], c)
        self.assertEqual(cards["sudo"].lines, ["Only your password works: the strict level needs a colour camera."])
        self.assertTrue(cards["polkit"].password_only); self.assertFalse(cards["gdm"].password_only)
        c["cameras"].update(ir="", rgb="b"); self.assertFalse(self.cards([], c)["sudo"].password_only)

    def test_password_only_place(self):
        c = self.cards([row(why="policy")] * 3, cfg(policy_sudo="off"))["sudo"]
        self.assertTrue(c.password_only); self.assertEqual(c.attempts, 0)            # not three failures

    def test_other_services_show_up_once_used(self):
        c = self.cards([row(svc="login"), row(svc="xscreensaver"), row(svc="su")])
        self.assertEqual(c["console"].place.title, "Text console login")
        self.assertEqual(c["xscreensaver"].place.phrase, "for xscreensaver")
        self.assertEqual(c["sudo"].attempts, 1)                                      # su counts with sudo

    def test_display_managers(self):
        d = Path(tempfile.mkdtemp())
        for s in ("gdm-password", "sddm", "kde"):
            (d / s).touch()
        link = d / "display-manager.service"

        def here():
            return [p.key for p in history.screens_here(d, link)]
        self.assertEqual(here(), ["gdm", "sddm", "kde"])                             # no telling unit: what is installed
        link.symlink_to("/usr/lib/systemd/system/sddm.service"); self.assertEqual(here(), ["sddm", "kde"])
        link.unlink(); link.symlink_to("/usr/lib/systemd/system/gdm3.service"); self.assertEqual(here(), ["gdm"])
        self.assertEqual(history.screens_here(d / "missing", d / "missing"), [])


class State(unittest.TestCase):
    def rep(self, *items, identities=()):
        return {"identities": list(identities), "sections": [health.Section("faces", "Faces", list(items))]}

    def test_registered(self):
        I, me = health.Item, {"owner": True, "models": {"ir": 4}}
        closed = I("info", "Registered faces can only be read with the admin password")
        self.assertTrue(history.registered(self.rep(closed), [me], []))
        self.assertTrue(history.registered(self.rep(closed), [{"owner": False, "models": {"ir": 4}}], []))   # only Sam: still not "nobody"
        self.assertFalse(history.registered(self.rep(closed), [], [row()]))          # the store beats the log
        self.assertFalse(history.registered(self.rep(I("fail", "x", ["enroll"])), None, []))
        self.assertTrue(history.registered(self.rep(closed), None, [row()]))
        self.assertFalse(history.registered(self.rep(closed), None, [row(), row(why="no-models")]))
        self.assertIsNone(history.registered(self.rep(closed), None, [row(why="no-face")]))

    def test_saved_for_another_recogniser(self):
        why = "model store was written with recogniser {}, config now uses {}; re-enroll (`sudo ward enroll --fresh`)"
        bad = dict(row(why="store"), detail="via gdm-password; " + why.format("dlib_face_recognition_resnet_model_v1", "arcface:mbf"))
        rep = lambda rk, **k: {**self.rep(), "recogniser": rk, **k}
        f = history.saved_for
        self.assertEqual(f(rep("arcface", saved_for="dlib_face_recognition_resnet_model_v1"), None, []), "dlib")   # root reads the store
        self.assertEqual(f(rep("arcface"), None, [row(), bad]), "dlib")                    # not root: the newest attempt says it
        self.assertEqual(f(rep("arcface"), None, [bad, row()]), "")                        # it has worked since
        self.assertEqual(f(rep("dlib"), None, [bad]), "")                                  # already switched back
        self.assertEqual(f(rep("arcface"), [{"owner": True, "models": {"ir": 4}}], [bad]), "")   # registered again
        self.assertEqual(f(rep("sface", saved_for="sface"), None, []), "sface")            # same recogniser, older version
        self.assertEqual(f(rep("dlib", saved_for="arcface:mbf"), None, []), "arcface")
        self.assertEqual(history.saved_store(rep("dlib", saved_for="arcface:mbf"), None, []), "arcface:mbf")

    def test_log_problem(self):
        p = Path(tempfile.mkdtemp()) / "log"
        self.assertEqual(history.log_problem(p), "")                                 # never written: no attempts, not a problem
        p.write_text(""); self.assertEqual(history.log_problem(p), "")
        with mock.patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(history.log_problem(p), "unreadable")

    def test_only_this_login_and_only_real_attempts(self):
        rows = [row(), row(user="sam"), row(why="ssh"), row(why="login"), row(why="policy"), row(why="spoof:cnn")]
        self.assertEqual([r["reason"] for r in history.tried(history.of_user(rows, "alex"))], ["accept", "spoof"])


class Reliability(unittest.TestCase):
    def test_causes_most_common_first_with_advice_per_level(self):
        rows = [row("25T08:00", why="no-face"), row("26T08:00", why="liveness"), row("27T08:00", "gdm-password", why="liveness"), row()]
        found = history.causes(rows, CFG, NOW)
        self.assertEqual([c.reason for c in found], ["liveness", "no-face"])
        self.assertEqual(found[0].subtitle, "Twice, last 27 December at 08:00")
        self.assertIn("At the login or lock screen, moving your head slightly helps too.", found[0].advice)
        self.assertEqual(found[0].rows[0]["service"], "gdm-password")
        self.assertEqual(history.causes([row()], CFG, NOW), [])
        # the level in force now decides, not the one at the time of the attempt
        relaxed = history.causes(rows[1:2], cfg(policy_sudo="balanced"), NOW)[0]
        self.assertTrue(relaxed.advice.startswith("Move your head"))

    def test_no_register_again_for_a_dark_room_at_the_strict_level(self):
        c = history.causes([row(why="no-match", dark=True)] * 2, CFG, NOW)[0]
        self.assertIn("turn on a light", c.advice); self.assertEqual(c.fixes, [])
        self.assertTrue(history.causes([row(why="no-match")], CFG, NOW)[0].fixes)
        self.assertFalse(c.hopeless); self.assertTrue(history.causes([row(why="no-face")], cfg(policy_sudo="off"), NOW)[0].hopeless)

    def test_when_it_happened_is_capped(self):
        text = history.happened([row("28T08:00", why="dark")] * 9, NOW)
        self.assertEqual(text.splitlines()[0], "Yesterday at 08:00, for sudo, in the dark")
        self.assertEqual(text.splitlines()[-1], "and 3 more, listed in All attempts")

    def test_headline(self):
        bad = row(why="no-face")
        self.assertEqual(history.headline([])[0], "No attempts yet")
        title, text = history.headline([row()] * 44 + [bad] * 6)
        self.assertEqual(title, "44 of 50 attempts unlocked with your face")
        self.assertEqual(text, "The other 6 times it asked for your password. A normal unlock takes 1.2 seconds.")
        self.assertIn("The other time it", history.headline([row()] * 9 + [bad])[1])
        self.assertIn("Each time it", history.headline([bad] * 9)[1])
        self.assertEqual(history.headline([bad]), ("0 of 1 attempt unlocked with your face",
                                                   "It asked for your password instead. That is too few attempts to judge yet."))
        self.assertNotIn("password", history.headline([row()] * 9)[1])

    def test_rates(self):
        rows = [row()] * 3 + [row(why="no-match", dark=True), row(svc="gdm-password", dark=True), row(svc="")]
        r = {x.title: x for x in history.rates(rows, CFG)}
        self.assertEqual(list(r), ["With light", "In the dark", "Login and lock screen", "sudo in a terminal", "Test unlocks"])
        self.assertEqual(r["sudo in a terminal"].text, "3 of 4"); self.assertEqual(r["sudo in a terminal"].fraction, 0.75)
        self.assertIn("For sudo, turn on a light", r["In the dark"].note)              # strict needs the colour camera
        self.assertEqual([x.note for x in history.rates(rows, cfg(policy_sudo="balanced"))][1], "")
        self.assertEqual(history.rates([], CFG), [])

    def test_notes(self):
        night = [row(svc="gdm-password", why="no-match", dark=True)] * 4 + [row(svc="gdm-password")] * 6
        self.assertEqual([n[2].argv for n in history.notes(night, CFG)], [("emitter", "probe")])
        strict = [row(why="no-match", dark=True)] * 4 + [row()] * 6                     # by design, not a broken light
        self.assertEqual(history.notes(strict, CFG), [])
        self.assertEqual(history.notes([row(ms=2600)] * 3, CFG)[0][0], "Unlocking is slow")

    def test_strip_text_describes_the_bars(self):
        self.assertEqual(history.strip_text([], NOW), "No attempts yet")
        self.assertEqual(history.strip_text([row()], NOW), "1 of the last 1 attempt unlocked.")
        t = history.strip_text([row()] + [row("28T08:00", why="no-face")] * 7, NOW)
        self.assertTrue(t.startswith("1 of the last 8 attempts unlocked. Failed yesterday at 08:00")); self.assertTrue(t.endswith("and 2 more."))


class AllAttempts(unittest.TestCase):
    def test_grouped_by_day_newest_first(self):
        days = history.by_day([row("24T08:00"), row("28T08:00"), row("28T09:00"), row()], NOW)
        self.assertEqual([(d, len(r)) for d, r in days], [("Today", 1), ("Yesterday", 2), ("24 December", 1)])
        self.assertIn("T09:00", days[1][1][0]["time"])
        back = history.by_day([row("28T08:00"), row(), row("28T23:59"), row()], NOW)             # the clock went back a day and on again
        self.assertEqual([(d, len(r)) for d, r in back], [("Today", 2), ("Yesterday", 2)])

    def test_text(self):
        self.assertEqual(history.attempt_text(row(who="Sam", svc="gdm-password", dark=True)),
                         ("Unlocked at the login or lock screen as Sam", "14:33, 1.2 seconds, in the dark"))
        self.assertEqual(history.attempt_text(row(why="no-face"))[0], "Failed for sudo: no face seen")
        self.assertEqual(history.attempt_text(row(why="policy")), ("Not tried for sudo: face unlock is off here", "14:33"))

    def test_readings(self):
        r = attempts.parse("2026-12-29T14:33:00 user=alex result=liveness ir=0.21 votes=cross:PASS,cnn:ABSTAIN frames=3 t=9ms detail='via sudo'")
        self.assertEqual(history.readings(r).splitlines(), ["Face match (lower is closer): infrared 0.21",
                                                            "Infrared and colour pictures agree: yes", "Photo check: could not tell"])


class Cli(unittest.TestCase):
    def test_summary_gives_the_same_advice(self):
        import contextlib
        import io
        from ward import cli
        p = Path(tempfile.mkdtemp()) / "log"
        p.write_text("2026-12-29T14:33:00 user=alex result=liveness frames=3 t=4000ms detail='via sudo'\n")
        out = io.StringIO()
        with mock.patch.object(config, "LOG_PATH", p), mock.patch.object(config, "load", lambda *a, **k: copy.deepcopy(CFG)), \
             contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["log", "--summary"]), 0)
        self.assertIn("not sure it was a real face", out.getvalue()); self.assertIn("Look straight at the camera", out.getvalue())
        self.assertNotIn("Move your head", out.getvalue()); self.assertIn("sudo ward emitter probe", out.getvalue())


if __name__ == "__main__":
    unittest.main()
