"""Waiting for the TV to turn on: when it goes on, when it gives up and who gives way."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import sys, threading, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import wake


class Win:
    def __init__(self): self.tv = None; self._tv_power = None; self._tv_was_off = False; self._auto = True; self.sent = 0; self.err = ""
    def call_ui(self, f): return f()
    def send_wol(self): self.sent += 1; return self.err
    def reconnect_soon(self): pass
    def wake_shown(self): pass
    def just_lost(self): return False


class WakeTest(unittest.TestCase):
    def setUp(self):
        self.w = Win(); self.k = wake.Waker(self.w); self.k.use = self.k.open = True
        for n, v in (("MAX", 1.2), ("SETTLE", .3), ("AGAIN", .3)): p = mock.patch.object(wake, n, v); p.start(); self.addCleanup(p.stop)

    def turn_on(self): self.w.tv = object(); self.k.connected(); self.w._tv_power = "on"; self.k.power(True, "on", False)

    def test_waits_until_the_tv_settles(self):
        threading.Timer(.4, self.turn_on).start(); t = time.monotonic(); self.assertIsNone(self.k.need()); self.assertGreater(time.monotonic() - t, .65); self.assertTrue(self.k.for_someone())

    def test_gives_up_and_insists_meanwhile(self): self.assertIn("did not turn on", self.k.need()["error"]); self.assertGreater(self.w.sent, 2)

    def test_the_newest_request_wins(self):
        r = []; t = threading.Thread(target=lambda: r.append(self.k.need())); t.start(); time.sleep(.1); threading.Timer(.2, self.turn_on).start()
        self.assertIsNone(self.k.need()); t.join(); self.assertEqual(r, [{"ok": False, "error": ""}])

    def test_no_wait_without_a_way_to_turn_on(self): self.w.err = "no MAC"; self.assertEqual(self.k.need(), {"ok": False, "error": "no MAC"})

    def test_a_connected_tv_may_be_in_standby(self):
        self.turn_on(); self.w._tv_power = "off"; self.assertFalse(self.k.on()); self.w._tv_power = "other"; self.assertTrue(self.k.on()); self.k.power(False, "on", True); self.assertFalse(self.k.on())

    def test_standby_is_only_for_a_connected_tv(self):
        self.assertFalse(self.k.standby()); self.turn_on(); self.assertFalse(self.k.standby()); self.k.power(False, "on", True); self.assertTrue(self.k.standby()); self.k.power(False, "on", False); self.assertFalse(self.k.standby())
        self.w._tv_power = "off"; self.assertTrue(self.k.standby()); self.w.tv = None; self.assertFalse(self.k.standby())

    def test_the_button_shows_what_happens(self):
        self.k.use = False; self.assertEqual((self.k.asked_on(), self.k.stage()), ("", "on")); time.sleep(.4); self.assertTrue(self.k.tick()); self.assertEqual(self.w.sent, 2)
        time.sleep(1); self.assertFalse(self.k.tick()); self.assertEqual(self.k.stage(), "failed"); self.k.asked_on(); self.assertEqual(self.k.stage(), "on"); self.turn_on(); self.assertFalse(self.k.tick()); self.assertEqual(self.k.stage(), "")
        self.k.power(False, "on", True); self.w.err = "no MAC"; self.assertEqual((self.k.asked_on(), self.k.stage()), ("no MAC", ""))

    def test_opening_the_remote(self):
        self.assertTrue(self.k.opened()); self.k.turned_off(); self.assertFalse(self.k.opened()); self.k.off_at = -1e9; self.w._auto = False; self.assertFalse(self.k.opened())
        self.w._auto = True; self.turn_on(); self.assertFalse(self.k.opened())


if __name__ == "__main__": unittest.main()
