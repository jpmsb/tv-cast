"""Password field detection, with a stand-in for the process that watches the focus."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import sys, threading, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import pwfocus


class WatchTest(unittest.TestCase):
    def watch(self, code): w = pwfocus.PasswordWatch([sys.executable, "-c", "import time\n" + code]); self.addCleanup(w.stop); w.start(); return w

    def test_waiting_phone_is_told_at_once(self):
        w = self.watch("time.sleep(.3);print(1,flush=True);time.sleep(.4);print(0,flush=True);time.sleep(9)"); t = time.time()
        self.assertEqual(w.wait(False, 5), {"ok": True, "on": True, "pw": True, "kind": 1}); self.assertFalse(w.wait(True, 5)["pw"]); self.assertLess(time.time() - t, 3)

    def test_ends_as_not_a_password_when_the_process_dies(self): w = self.watch("print(1,flush=True);time.sleep(.3)"); self.assertTrue(w.wait(False, 5)["pw"]); self.assertFalse(w.wait(True, 5)["pw"])

    def test_turning_off_releases_who_waits(self):
        w = self.watch("time.sleep(9)"); p = w.p; r = []; a = threading.Thread(target=lambda: r.append(w.wait(False, 8))); a.start(); time.sleep(.2); w.stop(); a.join(2); self.assertEqual(r, [{"ok": True, "on": False, "pw": False, "kind": 0}]); p.wait(3)

    def test_kinds_and_a_page_from_before_them(self):
        w = self.watch("print(2,flush=True);time.sleep(.8);print(1,flush=True);time.sleep(9)"); self.assertEqual(w.wait(kind=0, timeout=5)["kind"], 2); t = time.time(); self.assertEqual(w.wait(False, 5)["pw"], True); self.assertGreater(time.time() - t, .3)
        self.assertEqual(w.wait(kind=2, timeout=5)["kind"], 1); t = time.time(); w.wait(kind=-1); self.assertLess(time.time() - t, .5)

    def test_off_answers_at_once(self): t = time.time(); self.assertFalse(pwfocus.PasswordWatch().wait(False)["on"]); self.assertLess(time.time() - t, 1)


if __name__ == "__main__": unittest.main()
