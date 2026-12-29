"""The People page's words and picks (ward/peopleview.py)."""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ward import peopleview as pv

NOW = datetime(2026, 12, 29, 12, 0)
ALEX = {"identity": "", "name": "Alex", "owner": True, "models": {"ir": 8, "rgb": 8}, "learned": 5, "conditions": ["glasses"],
        "enrolled": "2026-11-12", "accepts": 1, "last_seen": ""}
SAM = dict(ALEX, identity="Sam", name="Sam", owner=False, learned=0, conditions=[], models={"ir": 8})


class Words(unittest.TestCase):
    def test_when(self):
        for t, want in (("2026-12-29T08:41:07", "today at 08:41"), ("2026-12-28T23:59:00", "yesterday at 23:59"), ("2026-12-27T19:12:40", "Sunday at 19:12"),
                        ("2026-12-22T07:05:00", "22 December at 07:05"), ("2025-12-29T07:05:00", "29 December 2025 at 07:05"), ("", ""), ("junk", "")):
            self.assertEqual(pv.when(t, NOW), want)
        self.assertEqual(pv.day("2026-11-12"), "12 November 2026"); self.assertEqual(pv.day(""), "")

    def test_unlocks_per_person_ignore_other_logins(self):
        def row(t, who="", ok=True, user="alex"):
            return {"time": t, "who": who, "accepted": ok, "user": user}
        rows = [row("2026-12-01T10:00:00"), row("2026-12-02T10:00:00", "Sam"), row("2026-12-03T10:00:00", ok=False), row("2026-12-04T10:00:00", user="other")]
        self.assertEqual(pv.unlocks(rows, "", "alex"), {"n": 1, "last": "2026-12-01T10:00:00", "since": "2026-12-01T10:00:00"})
        self.assertEqual(pv.unlocks(rows, "Sam", "alex")["n"], 1); self.assertEqual(pv.unlocks([], "", "alex")["n"], 0)
        self.assertEqual(pv.unlock_text(pv.unlocks(rows, "", "alex"), NOW), "1 in the log since 1 December 2026, the last one 1 December at 10:00")
        self.assertEqual(pv.unlock_text(pv.unlocks([], "")), "None in the log yet")

    def test_register_again_says_what_goes(self):
        self.assertIn("also clears the added looks and the learned views", pv.usual_look(ALEX))
        self.assertEqual(pv.usual_look(SAM), "Registered 12 November 2026 with the infrared camera.")
        body = pv.again_question(ALEX)[1]
        self.assertIn("glasses", body); self.assertIn("5 views learned", body); self.assertEqual(pv.also_cleared(SAM), "")

    def test_matching_is_shared(self):
        self.assertIn("One limit for everyone", pv.matching(SAM, "Alex", "2026-11-12")); self.assertIn("standard limit", pv.matching(ALEX, "Alex", ""))

    def test_delete(self):
        self.assertEqual(pv.delete_text(ALEX, [ALEX, SAM]), "Alex uses the password until registered again. Sam is not affected.")
        self.assertEqual(pv.delete_text(ALEX, [ALEX]), "Alex uses the password until registered again.")

    def test_look_names(self):
        self.assertEqual(pv.look_problem("Mask"), ""); self.assertTrue(pv.look_problem("two words")); self.assertTrue(pv.look_problem("--x"))


class Picks(unittest.TestCase):
    def test_learned_views_alone_still_unlock_so_say_so(self):
        left = dict(SAM, models={}, conditions=[], learned=2)
        self.assertNotEqual(pv.tile(left, pv.unlocks([], "Sam"), NOW)[1], "Not registered")
        self.assertIn("still unlock", pv.usual_look(left)); self.assertIn("Sam is not affected", pv.delete_text(ALEX, [ALEX, left]))

    def test_pick_survives_a_deletion(self):
        self.assertIs(pv.pick([ALEX, SAM], "Sam"), SAM); self.assertIs(pv.pick([ALEX], "Sam"), ALEX); self.assertIsNone(pv.pick([], "Sam"))

    def test_owner_always_has_a_place(self):
        r = pv.roster([SAM], "Alex")
        self.assertEqual([p["name"] for p in r], ["Alex", "Sam"]); self.assertEqual(pv.tile(r[0], pv.unlocks([], ""), NOW)[1], "Not registered")
        self.assertEqual(pv.roster([], "Alex"), []); self.assertEqual(len(pv.roster([ALEX, SAM], "Alex")), 2)

    def test_without_mirrors_the_commands(self):
        self.assertEqual(pv.without([ALEX, SAM], ["models", "--remove-identity", ""]), [SAM])
        self.assertEqual(pv.without([ALEX, SAM], ["models", "--remove-condition", "glasses", "--identity", ""])[0]["conditions"], [])
        both = pv.without([ALEX, dict(SAM, learned=2)], ["models", "--forget-learned", "--identity", ""])
        self.assertEqual([p["learned"] for p in both], [0, 2]); self.assertEqual(ALEX["learned"], 5)


if __name__ == "__main__":
    unittest.main()
