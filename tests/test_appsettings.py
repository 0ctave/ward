"""The Settings page's logic (ward/appsettings.py): the words match engine/policy.py, clicks become
the right `ward tune`, and the queue of writes never loses, repeats or reorders a wish."""
import copy
import itertools
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))
os.environ.setdefault("WARD_LOG", os.path.join(os.environ["WARD_ETC"], "log"))

from ward import appsettings as s
from ward.engine import config as cfgmod, policy
from ward.engine.liveness import Result, Vote
from ward.health import Item


def cfg(ir=True, rgb=True, live=None, rec=None, beh=None, **sec):
    c = copy.deepcopy(cfgmod.DEFAULTS)
    c["cameras"].update(ir="usb:1:1:2" if ir else "", rgb="usb:1:1:0" if rgb else "")
    c["liveness"].update(live or {}); c["recognition"].update(rec or {}); c["behaviour"].update(beh or {}); c["security"].update(sec)
    return c


SHADOW = {"shadow_toggle_ms": 100}
NONE_ON = {"cross_spectrum": False, "antispoof_cnn": False, "shadow_test": False, "motion": False}


def decide(c, lvl, dark=False, votes=None, rgb_dist=0.2):
    """What the engine's shared decision says for a perfect face on this config's cameras."""
    knobs = policy.effective(dict(c, security={"policy": lvl}))
    knobs["require_liveness_when_available"] = c["liveness"]["require_liveness_when_available"]
    devs = [d for d in ("ir", "rgb") if c["cameras"][d]]
    seen = [d for d in devs if d == "ir" or not dark]
    if not seen:
        return False
    if votes is None:
        from ward.engine.auth import Engine
        lv, votes = c["liveness"], []
        if lv["cross_spectrum"] and len(seen) == 2:
            votes.append(Vote("cross", Result.PASS, ""))
        if lv["antispoof_cnn"] and "rgb" in seen:
            votes.append(Vote("cnn", Result.PASS, ""))
        if Engine._shadow_enabled(lv) and "ir" in seen:
            votes.append(Vote("shadow", Result.PASS, ""))
        if lv["motion"]:
            votes.append(Vote("motion", Result.PASS, ""))
    dists = {"ir": 0.2 if "ir" in seen else None, "rgb": rgb_dist if "rgb" in seen else None}
    prim = "ir" if "ir" in devs else "rgb"
    return policy.decide_from_signals(knobs, prim, devs, dists, {}, {}, votes, "rgb" in seen, False)[1]


class LevelsMatchThePolicy(unittest.TestCase):
    CASES = [(i, r, dict(li, **x), {"require_rgb_match": b}) for (i, r), li, x, b in itertools.product(
        ((1, 1), (1, 0), (0, 1)), ({}, SHADOW), ({}, {"antispoof_cnn": False}, NONE_ON), (False, True))]

    def test_can_unlock_is_what_the_engine_decides(self):
        for ir, rgb, live, rec in self.CASES:
            c = cfg(ir, rgb, live, rec); caps = s.capabilities(c)
            for lvl in ("convenience", "balanced", "strict"):
                self.assertEqual(s.can_unlock(lvl, caps), decide(c, lvl), (ir, rgb, live, rec, lvl))
                self.assertEqual("always type your password" in s.level_text(lvl, caps), not decide(c, lvl), (ir, rgb, live, rec, lvl))
        self.assertFalse(s.can_unlock("off", caps))

    def test_the_dark_is_described_right(self):
        for ir, rgb, live, rec in self.CASES:
            c = cfg(ir, rgb, live, rec); caps = s.capabilities(c)
            for lvl in ("balanced", "strict"):
                text = s.level_text(lvl, caps)
                if decide(c, lvl) and not decide(c, lvl, dark=True):
                    self.assertIn("In the dark, expect to type", text, (ir, rgb, live, rec, lvl))
                if decide(c, lvl, dark=True):
                    self.assertNotIn("expect to type", text)
        self.assertIn("Works in the dark", s.level_text("balanced", s.capabilities(cfg())))

    def test_one_camera_balanced_really_equals_convenience(self):
        votes = [[Vote("cross", a, ""), Vote("motion", b, "")] for a in Result for b in Result]
        for ir, rgb in ((1, 0), (0, 1)):
            c = cfg(ir, rgb)
            self.assertIn("same as Convenience", s.level_text("balanced", s.capabilities(c)))
            for v in votes:
                self.assertEqual(decide(c, "balanced", votes=v), decide(c, "convenience", votes=v))
        # with two cameras they differ exactly where the text says: the colour camera must agree
        self.assertTrue(decide(cfg(), "convenience", rgb_dist=0.9)); self.assertFalse(decide(cfg(), "balanced", rgb_dist=0.9))
        self.assertFalse(decide(cfg(), "strict", rgb_dist=0.9))

    def test_the_presence_check_wording(self):
        none = [Vote("motion", Result.ABSTAIN, "")]
        self.assertFalse(decide(cfg(), "convenience", votes=none)); self.assertIn("with one check", s.level_text("convenience", s.capabilities(cfg())))
        c = cfg(live={"require_liveness_when_available": False})
        self.assertTrue(decide(c, "convenience", votes=none)); self.assertIn("when one is possible", s.level_text("convenience", s.capabilities(c)))
        c = cfg(live=NONE_ON)
        self.assertTrue(decide(c, "convenience")); self.assertIn("No check", s.level_text("convenience", s.capabilities(c)))

    def test_no_cameras_yet_claims_nothing(self):
        caps = s.capabilities(cfg(0, 0))
        self.assertIsNone(caps["ir"]); self.assertNotIn("this computer", " ".join(s.level_text(x, caps) for x in ("convenience", "balanced", "strict")))


class Clicks(unittest.TestCase):
    def test_defaults(self):
        c = cfg()
        self.assertEqual([v["active"] for v in s.levels_view(c)], [False, True, False])
        self.assertEqual(s.admin_view(c), {"on": True, "sensitive": True, "text": "sudo and system prompts"})
        self.assertEqual(s.exceptions_text(c), "Text consoles are password only. Open to change any place.")
        self.assertEqual([r["id"] for r in s.places_view(c)], ["login", "sudo", "polkit", "tty"])

    def test_a_level_pick_never_touches_an_exception(self):
        for main, sudo, polkit, login, new in itertools.product(policy.LEVELS, *[("", *policy.LEVELS)] * 3, policy.LEVELS[:3]):
            c = cfg(policy=main, policy_sudo=sudo, policy_polkit=polkit, policy_login=login)
            ch = s.pick_level(c, new); after = s.overlay(c, ch)
            self.assertEqual(s.level(after), new); self.assertEqual(s.lowered(c, ch), {})      # so it never needs a question
            for k, v in ((s.SUDO, sudo), (s.POLKIT, polkit), (s.LOGIN, login)):
                if v:
                    self.assertNotIn(k, ch); self.assertEqual(s.level(after, k), v)

    def test_admin_switch_round_trip(self):
        for main, sudo, polkit in itertools.product(policy.LEVELS, *[("", *policy.LEVELS)] * 2):
            c = cfg(policy=main, policy_sudo=sudo, policy_polkit=polkit); v = s.admin_view(c)
            both = all(s.RANK[s.level(c, k)] >= 2 for k in s.ADMIN)
            self.assertEqual(v["on"], both, (main, sudo, polkit))
            if not v["sensitive"]:
                self.assertTrue(v["on"]); continue
            ch = s.admin_set(c, not v["on"]); after = s.overlay(c, ch)
            self.assertTrue(ch); self.assertEqual(s.admin_view(after)["on"], not v["on"], (main, sudo, polkit))   # the click always takes
            self.assertEqual(bool(s.lowered(c, ch)), v["on"])          # off always asks, on never does
            for k in s.ADMIN:
                if s.level(c, k) == "off":
                    self.assertEqual(s.level(after, k), "off")         # never opens a password-only place

    def test_mixed_state_names_both(self):
        v = s.admin_view(cfg(policy_sudo="balanced"))
        self.assertEqual((v["on"], v["text"]), (False, "sudo is balanced, system prompts are strict"))
        self.assertEqual(s.admin_set(cfg(policy_sudo="balanced"), True), {s.SUDO: "strict"})

    def test_question_names_what_is_exposed(self):
        c = cfg()
        h, b = s.lower_question(s.lowered(c, s.admin_set(c, False)), c)
        self.assertIn("printed photo", b); self.assertIn("run any command as administrator", b); self.assertIn("install software", b)
        _h, b = s.lower_question(s.lowered(c, {s.POLKIT: "convenience"}), c)
        self.assertNotIn("run any command", b); self.assertTrue(b.startswith("System prompts would be convenience instead of strict."))
        c = cfg(policy_sudo="off"); low = s.lowered(c, {s.SUDO: "balanced"})
        self.assertIn("Sudo would be balanced instead of password only.", s.lower_question(low, c)[1])      # it was not strict
        self.assertEqual(s.lowered(c, {s.SUDO: "off"}), {})

    def test_strict_that_cannot_work_is_said_on_the_switch(self):
        self.assertIn("always type your password", s.admin_view(cfg(rgb=False))["text"])

    def test_places(self):
        c = cfg(policy_login="strict", beh={"tty_login": True})
        self.assertEqual([r["id"] for r in s.places_view(c)], ["login", "unlock", "sudo", "polkit", "tty"])
        self.assertEqual(s.exceptions_text(c), "The login screen is strict. Open to change any place.")
        self.assertIn("Strict now", s.places_view(c)[-1]["text"])       # consoles use the login level
        self.assertEqual(s.exceptions_text(cfg(beh={"tty_login": True})), "No exceptions. Open to change any place.")
        c = cfg(policy_login="balanced", policy_unlock="balanced", policy_sudo="off")
        self.assertEqual(s.exceptions_text(c), "Login and lock screen stay balanced. Sudo is password only. "
                                               "System prompts are strict. Text consoles are password only. Open to change any place.")
        self.assertEqual(s.LEVEL_OPTIONS[s.places_view(cfg(policy_sudo="nonsense"))[1]["selected"]][0], "balanced")   # as level_for reads it

    def test_unreadable_config(self):
        self.assertFalse(s.readable({"security": {}, "behaviour": {}, "recognition": {}})); self.assertTrue(s.readable(cfg()))

    def test_keyring(self):
        k = lambda level, text: s.keyring_view([Item("fail", "keyring PAM lines were commented out by an earlier experiment"), Item(level, text)])["state"]
        self.assertEqual(k("ok", "a face login unlocks the keyring"), "on")
        self.assertEqual(k("warn", "keyring password sealed with the TPM: 2–4 s per unlock"), "on")
        self.assertEqual(k("info", "keyring credential: state needs root"), "unknown")
        self.assertEqual(k("warn", "after a face login the keyring stays locked until first use"), "off")
        self.assertEqual(s.keyring_view([])["state"], "unknown")

    def test_every_change_is_accepted_by_ward_tune(self):
        from ward.cli import doctor
        for ch in (s.pick_level(cfg(policy="strict", policy_sudo=""), "balanced"), s.admin_set(cfg(), False),
                   {s.TTY: "true", s.SKIP: "true", s.LEARN: "false", s.NOTIFY: "off"}):
            c = cfg()
            for k, v in ch.items():
                doctor._tune_one(c, policy, k, v)
            self.assertEqual({k: s.raw(c, k) for k in ch}, ch)

    def test_describe(self):
        c = cfg()
        self.assertEqual(s.describe(c, {s.NOTIFY: "off"}), "Desktop notification: never")
        self.assertEqual(s.describe(c, s.admin_set(c, False)), "Administrator actions: balanced, as picked above")
        self.assertEqual(s.describe(cfg(policy="strict", policy_sudo="", policy_polkit=""), {"policy": "balanced", s.SUDO: "strict", s.POLKIT: "strict"}),
                         "Main level: balanced; administrator actions stay strict")
        self.assertEqual(s.describe(c, {s.LOGIN: "strict", s.UNLOCK: "strict"}), "Login and lock screen: strict")
        for k in (s.SKIP, s.LEARN, s.TTY, s.DAEMON, s.SUDO):
            self.assertTrue(s.describe(c, {k: "off" if k == s.SUDO else "true"}))


class Queue(unittest.TestCase):
    def q(self, **k):
        q = s.Changes(); q.report(dict(cfg(**k), _daemon=True)); return q

    def test_save_then_undo(self):
        q = self.q(); q.want({s.NOTIFY: "off"}); j = q.next()
        self.assertEqual(j.argv, ["tune", "behaviour.notify=off"]); self.assertIsNone(q.next())
        self.assertIs(q.done(0), j); q.want(j.before, undo=True); u = q.next()
        self.assertEqual(u.argv, ["tune", "behaviour.notify=accept"]); self.assertTrue(u.undo)

    def test_undo_restores_a_pin_exactly(self):
        c = dict(policy="strict", policy_sudo="", policy_polkit="off")
        q = self.q(**c); q.want(s.pick_level(q.shown(), "balanced")); j = q.next(); q.done(0)
        self.assertEqual(j.before, {"policy": "strict", s.SUDO: ""}); q.want(j.before, undo=True)
        self.assertEqual(q.next().argv, ["tune", "policy=strict", "security.policy_sudo="])

    def test_back_and_forth(self):
        q = self.q()
        q.want({s.LEARN: "false"}); q.want({s.LEARN: "true"}); self.assertIsNone(q.next())     # ends where it began
        q.want({s.LEARN: "false"}); q.next(); q.want({s.LEARN: "true"})                        # but not while it is being written
        self.assertEqual(s.raw(q.shown(), s.LEARN), "true"); q.done(0)
        self.assertEqual(q.next().argv, ["tune", "behaviour.learn=true"])

    def test_merge_and_text(self):
        q = self.q(); q.want({s.SKIP: "true"}); q.next(); q.want({s.LEARN: "false"}); q.want({s.NOTIFY: "all"}); q.want({s.NOTIFY: "off"})
        q.done(0); j = q.next()
        self.assertEqual(j.argv, ["tune", "behaviour.learn=false", "behaviour.notify=off"]); self.assertEqual(j.text, "2 changes")

    def test_failure_drops_everything(self):
        q = self.q(); q.want({s.SKIP: "true"}); q.next(); q.want({s.LEARN: "false"}); q.add(["keyring", "disable"], "x")
        q.done(126)
        self.assertFalse(q.unsaved); self.assertIsNone(q.next()); self.assertEqual(q.shown(), q.cfg)

    def test_daemon_and_one_offs_take_turns(self):
        q = self.q(); q.add(["keyring", "enable"], "on", stdin="s3cret"); q.want({s.DAEMON: "false", s.LEARN: "false"})
        seen = []
        while (j := q.next()) is not None:
            seen.append(j.argv); self.assertNotIn("s3cret", repr(j)); q.done(0)
        self.assertEqual(seen, [["tune", "behaviour.learn=false"], ["daemon", "disable"], ["keyring", "enable"]])
        self.assertFalse(q.shown()["_daemon"])

    def test_a_late_reply_of_an_older_read_never_wins(self):
        """Lowering sudo, with a slow read from before it: the page must not go back to strict."""
        q = self.q(); old = dict(q.cfg); before = time.monotonic()
        q.want({s.SUDO: "balanced"}); q.next(); q.report(old, before); q.done(0)
        saved = dict(cfg(policy_sudo="balanced"), _daemon=True); after = time.monotonic()
        q.report(saved, after)                                                   # the read we started after saving…
        for _ in range(3):
            q.report(old, before)                                                # …and older ones that end later
            self.assertEqual(s.level(q.shown(), s.SUDO), "balanced")
        q.report(old, after + 1); self.assertEqual(s.level(q.shown(), s.SUDO), "strict")      # changed elsewhere: the file wins

    def test_a_half_written_file_is_not_taken_while_we_write_it(self):
        q = self.q(policy="convenience", policy_sudo="convenience"); q.want({s.LEARN: "false"}); q.next()
        q.report(cfg()); q.want({s.SUDO: "off"}); q.done(0)                      # an empty file reads as the defaults
        self.assertEqual(q.next().before, {s.SUDO: "convenience"})

    def test_a_question_answered_after_the_settings_moved(self):
        c = cfg(); off = s.admin_set(c, False); low = s.lowered(c, off)
        self.assertEqual(low, {s.SUDO: "balanced", s.POLKIT: "balanced"}); self.assertEqual(s.lower_again(c, off, low), {})
        moved = cfg(policy="convenience")                                        # the level above is lighter now
        self.assertEqual(s.lower_again(moved, off, low), {s.SUDO: "convenience", s.POLKIT: "convenience"})
        moved = cfg(policy="convenience", policy_sudo="", policy_polkit="strict")
        self.assertEqual(s.loosest(s.lower_again(moved, off, low)), "convenience")
        self.assertEqual(s.lower_again(cfg(policy="strict"), off, low), {})      # stricter than agreed: no need to ask
        self.assertIn("password only", s.lower_question({s.SUDO: "balanced"}, cfg(policy_sudo="off"))[1])


class RandomClicks(unittest.TestCase):
    """Random clicks, prompts refused, commands that fail after writing, undo, and reads that end in any
    order. The page must end up showing the file, and sudo/polkit never drop below strict unasked."""

    def test_the_page_ends_up_showing_the_file(self):
        import random
        from ward.cli import doctor
        for seed in range(400):
            r = random.Random(seed); main = r.choice(policy.LEVELS)
            file = [dict(cfg(policy=main, policy_sudo=r.choice(["strict", "off"]), policy_polkit="strict"), _daemon=True)]
            q = s.Changes(); q.report(copy.deepcopy(file[0])); reads, undo = [], None
            for _ in range(40):
                do = r.choice(["level", "level", "admin", "place", "learn", "next", "end", "end", "read", "deliver", "undo"])
                now, ch = q.shown(), None
                if do == "level":
                    ch = s.pick_level(now, r.choice(policy.LEVELS[:3]))
                elif do == "admin":
                    v = s.admin_view(now); ch = s.admin_set(now, not v["on"]) if v["sensitive"] else None
                elif do == "place":
                    ch = {r.choice([s.SUDO, s.POLKIT, s.LOGIN]): r.choice(["", *policy.LEVELS])}
                elif do == "learn":
                    ch = {s.LEARN: r.choice(["true", "false"])}
                elif do == "undo" and undo:
                    q.want(undo, undo=True); undo = None
                elif do == "next":
                    q.next()
                elif do == "end" and q.running:
                    rc, wrote = r.choice([(0, True), (0, True), (126, False), (1, False), (1, True)])
                    if wrote:
                        for k, v in q.running.changes.items():
                            doctor._tune_one(file[0], policy, k, v)
                    job = q.done(rc); undo = job.before if rc == 0 and not job.undo and not q.pending else None
                    reads.append((time.monotonic(), copy.deepcopy(file[0])))              # the page always reads again
                elif do == "read":
                    reads.append((time.monotonic(), copy.deepcopy(file[0])))
                elif do == "deliver" and reads:
                    began, c = reads.pop(r.randrange(len(reads))); q.report(c, began)
                if ch and not s.lowered(now, ch):                                         # every question is answered "Cancel"
                    q.want(ch); undo = None
                for k in s.ADMIN:
                    self.assertGreaterEqual(s.RANK[s.level(file[0], k)], s.RANK["strict"], (seed, k))
            while q.running or q.next():
                q.done(126); reads.append((time.monotonic(), copy.deepcopy(file[0])))
            r.shuffle(reads)
            for began, c in reads:
                q.report(c, began)
            if reads:
                self.assertEqual(q.shown(), file[0], seed)


class UnreadableFolder(unittest.TestCase):
    def test_a_store_we_may_not_read_is_not_an_empty_store(self):
        import pathlib
        from ward.engine import store
        with mock.patch.object(pathlib.Path, "exists", return_value=False), \
                mock.patch.object(pathlib.Path, "read_text", side_effect=PermissionError):      # Python 3.14
            self.assertRaises(PermissionError, store.load, "nobody-here")
        self.assertEqual(store.load("nobody-here").models, [])


class KeyringStatus(unittest.TestCase):
    def test_a_folder_we_may_not_read_is_unknown_not_off(self):
        from ward.engine import keyring
        with mock.patch.object(keyring.os, "stat", side_effect=PermissionError):
            self.assertIsNone(keyring.status("nobody-here")["enrolled"])
        self.assertIs(keyring.status("nobody-here")["enrolled"], False)


if __name__ == "__main__":
    unittest.main()
