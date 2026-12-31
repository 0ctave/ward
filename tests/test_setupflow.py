"""The setup wizard's decisions and the Advanced page's states (ward/setupflow.py, no GTK)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("WARD_ETC", tempfile.mkdtemp(prefix="ward-test-"))

from ward import setupflow as sf
from ward.health import Item, Section

KNOWN = {"unit": 5, "selector": 2, "on": "25", "off": "0"}
ALEX = {"owner": True, "name": "Alex", "models": {"ir": 11, "rgb": 11}}
SAM = {"owner": False, "name": "Sam", "models": {"ir": 11, "rgb": 11}}


def rep(profile="A", ms=133, antispoof=True, **over):
    return {"profile": profile, "embedder_ok": True, "sections": [],
            "cfg": {"liveness": {"antispoof_cnn": antispoof, "shadow_toggle_ms": ms}, "emitter": KNOWN if ms >= 0 else {},
                    "recognition": {"recogniser": "dlib"}}, **over}


def ids(v, side="end"):
    return [b[0] for b in v[side]]


def rows(v):
    return {r[0]: r for r in v["rows"]}


class Prepare(unittest.TestCase):
    def test_runs_by_itself_in_order(self):
        f = sf.SetupFlow(rep("-", ms=-1))
        self.assertEqual(f.next_check(), "cameras")
        f.begin("cameras")
        self.assertIn("keep still", f.view()["title"]); self.assertTrue(f.view()["busy"])     # buttons say why they wait
        f.finish("cameras", 0); f.rep.update(rep("A", ms=-1))
        self.assertEqual(f.next_check(), "emitter"); self.assertFalse(f.prepared())
        self.assertEqual(f.commands("emitter"), [["emitter", "probe"], ["emitter", "toggle-bench"]])
        f.finish("emitter", 0)
        self.assertEqual(f.next_check(), ""); self.assertTrue(f.prepared())

    def test_infrared_never_stops_setup(self):
        for rc, out, state in ((2, "", "none"), (1, "no face in the IR view", "failed"), (1, "IR mean: on 20, off 19", "none")):
            f = sf.SetupFlow(rep(ms=-1), [])
            self.assertFalse(f.finish("emitter", rc, out))                       # a known reason keeps the output closed
            self.assertEqual(f.state("emitter"), state); self.assertTrue(f.prepared())
            self.assertEqual(ids(f.view()), ["next"])
            self.assertEqual(rows(f.view())["Infrared light"][4], "retry:emitter" if state == "failed" else "")

    def test_no_camera_and_other_failures(self):
        f = sf.SetupFlow(rep("-", ms=-1))
        self.assertFalse(f.finish("cameras", 1, "✘ no camera found"))
        self.assertEqual(f.view()["title"], "No camera found"); self.assertEqual(ids(f.view()), ["prepare"])
        self.assertEqual(f.next_check(), "")                                     # nothing retries on its own
        self.assertTrue(f.finish("cameras", 1, "Traceback"))                     # unknown reason: open the output

    def test_closed_admin_prompt_stops_and_offers_retry(self):
        f = sf.SetupFlow(rep("-", ms=-1))
        f.finish("cameras", 126)
        self.assertEqual(f.next_check(), ""); self.assertFalse(f.prompted)
        self.assertIn("permission", f.view()["title"]); self.assertEqual(ids(f.view()), ["prepare"])
        f = sf.SetupFlow(rep(ms=-1)); f.finish("emitter", 127)                   # optional, but still no second prompt
        self.assertEqual(f.next_check(), ""); self.assertFalse(f.prepared())

    def test_asks_before_downloading_arcface(self):
        f = sf.SetupFlow(rep(embedder_ok=False))
        self.assertEqual(f.next_check(), "")
        v = f.view()
        self.assertEqual(ids(v), ["download"]); self.assertIn("non-commercial", v["body"])
        f.consent = True
        self.assertEqual(f.next_check(), "recogniser")
        f.finish("recogniser", 1, "install failed")
        self.assertEqual(f.next_check(), ""); self.assertEqual(ids(f.view()), ["download"])

    def test_a_missing_sface_is_put_back(self):
        v = sf.SetupFlow(rep(embedder_ok=False, recogniser="sface")).view()
        self.assertEqual(v["end"][0][1], "Download SFace"); self.assertNotIn("ArcFace", v["body"]); self.assertNotIn("link", v)

    def test_photo_check_is_offered_never_forced(self):
        f = sf.SetupFlow(rep("C", antispoof=False), [])
        self.assertEqual(f.next_check(), ""); self.assertTrue(f.prepared())
        self.assertEqual(rows(f.view())["Extra check against photos"][4], "antispoof")
        f.finish("antispoof", 126)                                               # a closed prompt does not block the page
        self.assertEqual(ids(f.view()), ["next"]); self.assertEqual(rows(f.view())["Extra check against photos"][4], "antispoof")

    def test_machines_with_one_camera(self):
        self.assertNotIn("Infrared light", rows(sf.SetupFlow(rep("C"), []).view()))
        self.assertIn("infrared", sf.SetupFlow(rep("C"), []).view()["body"])
        self.assertNotIn("Extra check against photos", rows(sf.SetupFlow(rep("B"), []).view()))


class Rerun(unittest.TestCase):
    def test_everything_in_place_runs_nothing(self):
        f = sf.SetupFlow(rep(pam=True), [ALEX, SAM])
        self.assertEqual(f.next_check(), "")
        self.assertIn("again", ids(f.view(), "start")); f.check_again()
        self.assertEqual(f.next_check(), "cameras"); f.finish("cameras", 0); self.assertEqual(f.next_check(), "emitter")
        f.finish("emitter", 0); self.assertEqual(f.next_check(), "")
        f.stage = 1
        self.assertEqual(ids(f.view()), ["keep"]); self.assertEqual(rows(f.view())["Register again"][4], "register")
        f.stage = 2
        self.assertEqual(ids(f.view()), ["end"]); self.assertIn("already on", f.view()["title"])

    def test_leave_and_come_back(self):
        f = sf.SetupFlow(rep(ms=-1), [])
        f.finish("emitter", 2); f.finish("register", 0); self.assertEqual(f.stage, 2)
        f.finish("pam", 126); f.resume(rep(ms=-1), None)
        self.assertEqual(f.stage, 2); self.assertEqual(f.next_check(), ""); self.assertEqual(f.state("pam"), "")
        f.resume(rep(ms=-1), [SAM])                                              # the face was deleted meanwhile
        self.assertEqual(f.stage, 1); self.assertEqual(f.face(), "none")
        f = sf.SetupFlow(rep("-", ms=-1)); f.finish("cameras", 1, "no camera found"); f.resume(rep("-", ms=-1), None)
        self.assertEqual(f.next_check(), "cameras")                              # a failure is tried again


    def test_switching_recogniser_meanwhile_drops_the_face(self):
        f = sf.SetupFlow(rep(), [ALEX]); f.finish("register", 0)
        other = rep(); other["cfg"]["recognition"]["recogniser"] = "arcface"
        f.resume(other, None)
        self.assertEqual(f.face(), "unknown"); self.assertEqual(f.stage, 1); self.assertEqual(ids(f.view()), ["people"])

    def test_words_fit_the_step(self):
        """A download that times out is not a camera problem; "busy" in a log line is not one either."""
        self.assertIn("internet", sf.problem("recogniser", 1, "install failed: <urlopen error timed out>"))
        self.assertIn("damaged", sf.problem("recogniser", 1, "install failed: checksum mismatch for the download"))
        self.assertEqual(sf.problem("recogniser", 1, "install failed: No space left on device"), sf.SEE_OUTPUT)
        self.assertIn("did not answer", sf.problem("emitter", 1, "camera open timed out"))
        self.assertEqual(sf.problem("pam", 1, "Device or resource busy"), sf.SEE_OUTPUT)


class Face(unittest.TestCase):
    def test_owner_face(self):
        self.assertEqual(sf.owner_face(None, "A"), "unknown")
        self.assertEqual(sf.owner_face([], "A"), "none"); self.assertEqual(sf.owner_face([SAM], "A"), "none")
        self.assertEqual(sf.owner_face([ALEX], "A"), "ok")
        self.assertEqual(sf.owner_face([{**ALEX, "models": {"ir": 4}}], "A"), "partial")
        self.assertEqual(sf.owner_face([{**ALEX, "models": {"ir": 4}}], "B"), "ok")

    def test_unknown_people_never_lead_to_a_wipe(self):
        """`enroll --fresh` replaces a face: it is not offered until the list has been read."""
        f = sf.SetupFlow(rep()); f.stage = 1
        for rc in (126, 0):
            f.got_people(rc, None)
            self.assertEqual(ids(f.view()), ["people"]); self.assertEqual(f.view()["rows"], [])
        for out in ("ward is not installed: run sudo ./install.sh first", "Traceback (most recent call last)", ""):
            f.got_people(1, None, out)                                           # exit 1 alone says nothing about the faces
            self.assertEqual(ids(f.view()), ["people"]); self.assertEqual(f.view()["rows"], [])
        self.assertTrue(f.view()["body"])
        f.got_people(1, None, "✘ model store was written with recogniser dlib, config now uses arcface; re-enroll")
        self.assertEqual(ids(f.view()), ["register"]); self.assertIn("replaces all", f.view()["body"])

    def test_registration_results(self):
        f = sf.SetupFlow(rep(), []); f.stage = 1
        self.assertFalse(f.finish("register", 1, "cancelled — nothing changed")); self.assertEqual(f.stage, 1)
        self.assertIn("nothing was saved", f.view()["body"])
        self.assertTrue(f.finish("register", 1, "8 models added\nTraceback"))    # it broke after saving: no claim about what is left
        self.assertNotIn("nothing was saved", f.view()["body"])
        self.assertFalse(f.finish("register", 1, "no pose produced a model — nothing changed")); self.assertIn("more light", f.view()["body"])
        f.finish("register", 1, "cannot open ir camera /dev/video2 (busy?)"); self.assertIn("Another app", f.view()["body"])
        f.finish("register", 0); self.assertEqual(f.stage, 2); self.assertEqual(f.face(), "ok")


class TurnOn(unittest.TestCase):
    def flow(self, **over):
        f = sf.SetupFlow(rep(**over), [ALEX]); f.stage = 2; return f

    def test_keyring_is_optional(self):
        f = self.flow()
        self.assertEqual(ids(f.view()), ["turn_on"])
        self.assertFalse(f.finish("keyring", 1, "that is not the current login password"))
        self.assertIn("not your login password", rows(f.view())["Unlock your keyring by face"][1])
        self.assertEqual(ids(f.view()), ["turn_on"])
        item = [Section("access", "", [Item("ok", "a face login unlocks the keyring", state="keyring:on")])]
        self.assertEqual(rows(self.flow(sections=item, pam=True).view())["Unlock your keyring by face"][3], "On")
        self.assertEqual(rows(self.flow(sections=item, pam=False).view())["Unlock your keyring by face"][3], "Ready")   # needs face unlock
        r = rows(self.flow(native=False).view())["Unlock your keyring by face"]                    # it would never reach the keyring
        self.assertEqual((r[3], r[4]), ("Not available", ""))

    def test_switch(self):
        f = self.flow(); f.finish("pam", 1, "a second-factor auth module (x) sits after")
        self.assertFalse(f.finished); self.assertIn("second factor", f.view()["body"])
        f.finish("pam", 0)
        self.assertTrue(f.finished); self.assertEqual(f.view()["title"], "Face unlock is on")
        self.assertEqual(rows(f.view())["Test unlock"][4], "test")
        self.assertFalse(f.finish("test", 1)); self.assertIn("did not unlock", rows(f.view())["Test unlock"][1])

    def test_never_on_when_the_login_files_say_otherwise(self):
        f = self.flow(pam=False)
        self.assertTrue(f.finish("pam", 0)); self.assertFalse(f.finished)        # exit 0, but nothing is wired in
        self.assertIn("could not be turned on", f.view()["title"]); self.assertEqual(ids(f.view()), ["turn_on"])
        f.rep["pam"] = True; self.assertFalse(f.finish("pam", 0)); self.assertIn("is on", f.view()["title"])
        f.rep["pam"] = False; f.finish("test", 1)                                # switched off elsewhere meanwhile
        self.assertNotIn("is on", f.view()["title"]); self.assertEqual(f.view()["stage"], 2)

    def test_every_path_tells_the_truth(self):
        """Every sequence of three results at the last stage: "on" is said only when it is."""
        import itertools
        for pam, seq in itertools.product((False, True), itertools.product(
                [(k, rc) for k in ("keyring", "pam", "test") for rc in (0, 1, 126, 137)], repeat=3)):
            f = self.flow(pam=pam)
            for key, rc in seq:
                f.finish(key, rc)
                v = f.view()
                self.assertEqual(any(w in v["title"] for w in ("is on", "already on")) and not pam, False, (pam, seq))
                self.assertTrue([b for b in v["end"] if b[2]])                   # there is always a way on

    def test_declared_by_the_system(self):
        f = self.flow(shared_stack=False)
        self.assertEqual(ids(f.view()), ["end"]); f.finished = True
        self.assertNotEqual(f.view()["title"], "Face unlock is on")              # never claim what is not true
        self.assertEqual(self.flow(shared_stack=False, pam=True).power(), "on")
        self.assertEqual(self.flow(pam=True, pam_current=False).power(), "old")


class Advanced(unittest.TestCase):
    def parts(self, report, **kw):
        return {p["key"]: p for p in sf.advanced_parts(report, **kw)}

    def test_states(self):
        p = self.parts(rep())
        self.assertEqual(p["emitter"]["state"], "Working, switches in 133 ms"); self.assertEqual(p["antispoof"]["state"], "On")
        self.assertIn("too slow", self.parts(rep(ms=400))["emitter"]["state"])
        self.assertEqual(self.parts(rep("C"))["emitter"]["rows"], []); self.assertEqual(self.parts(rep("B"))["antispoof"]["rows"], [])
        self.assertEqual(self.parts({})["cameras"]["state"], "Not set up yet")
        gone = [Section("cameras", "", [Item("fail", "no /dev/video* device")])]
        self.assertEqual(self.parts(rep(sections=gone))["cameras"]["state"], "No camera found")
        broken = [Section("engine", "", [Item("fail", "missing", ["antispoof", "status"])])]
        self.assertEqual(self.parts(rep(sections=broken))["antispoof"]["rows"], [])

    def test_recogniser_choices(self):
        r = rep(); self.assertEqual([x["id"] for x in self.parts(r)["recogniser"]["rows"]], ["sface", "arcface"])
        r["cfg"]["recognition"]["recogniser"] = "arcface"
        _sface, row = self.parts(r, arcface=True, dlib=False)["recogniser"]["rows"]
        self.assertEqual(row["id"], "dlib"); self.assertTrue(row["off"])         # cannot switch to what is not installed
        r["embedder_ok"] = False
        self.assertEqual([x["id"] for x in self.parts(r)["recogniser"]["rows"]], ["install", "sface", "dlib"])
        r["cfg"]["recognition"]["recogniser"] = "sface"
        self.assertEqual([x["id"] for x in self.parts(r)["recogniser"]["rows"]], ["install-sface", "arcface", "dlib"])
        from ward.engine import recognise
        self.assertEqual(sf.SFACE_MB, recognise.SFACE_SIZE_MB)

    def test_photo_check_warning_names_what_it_exposes(self):
        self.assertIn("picture of you", sf.photo_check_warning(rep()))
        self.assertIn("no infrared camera", sf.photo_check_warning(rep("C")))
        slow = rep(ms=-1); slow["cfg"]["security"] = {"policy": "balanced", "policy_sudo": "strict"}
        self.assertIn("for sudo relies", sf.photo_check_warning(slow))
        slow["cfg"]["liveness"]["shadow_toggle_ms"] = 133                        # the light test is a strong check too
        self.assertNotIn("relies", sf.photo_check_warning(slow))

    def test_daemon_note(self):
        self.assertIsNone(sf.daemon_note(None)); self.assertIsNone(sf.daemon_note({"installed": True, "active": True}))
        self.assertIn("label", sf.daemon_note({"installed": True, "active": False}))
        self.assertNotIn("label", sf.daemon_note({"installed": False, "active": False}))

    def test_no_gtk(self):
        import subprocess
        code = "import sys; sys.modules['gi'] = None; import ward.setupflow"
        r = subprocess.run([sys.executable, "-c", code], cwd=os.path.join(os.path.dirname(__file__), ".."), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
