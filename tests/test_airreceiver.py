"""AirPlay receiver: the last request wins, also during an automatic restart."""
import os, socket, sys, time, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import airrecv


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.cmd = ["sleep", "30"]; self.used = []
        for p in (mock.patch.object(airrecv, "find_bin", lambda: "/bin/true"), mock.patch.object(airrecv, "audio_sinks", lambda: [("present", "Present")]),
                  mock.patch.object(airrecv, "build_cmd", lambda b, o: self.used.append(o) or self.cmd)): p.start(); self.addCleanup(p.stop)
        self.r = airrecv.AirReceiver(); self.addCleanup(lambda: self.r.stop(wait=True))

    def until(self, f, s=4):
        end = time.time() + s
        while time.time() < end:
            if f(): return True
            time.sleep(.02)
        return False

    def test_turning_off_during_an_automatic_restart_stays_off(self):
        self.cmd = ["false"]; self.r.restart({"on": True}); self.assertTrue(self.until(lambda: "restarting" in self.r.state()["error"]))
        self.cmd = ["sleep", "30"]; self.r.stop(wait=True); time.sleep(1.8); self.assertFalse(self.r.state()["running"]); self.assertIsNone(self.r.proc)

    def test_restarts_by_itself_after_a_crash(self):
        self.cmd = ["false"]; self.r.restart({"on": True}); self.assertTrue(self.until(lambda: "restarting" in self.r.state()["error"]))
        self.cmd = ["sleep", "30"]; self.assertTrue(self.until(lambda: self.r.state()["running"]))

    def test_requests_do_not_block_and_the_last_one_wins(self):
        self.cmd = ["sh", "-c", "trap '' TERM; sleep 1 & wait; sleep 1"]; self.r.restart({"on": True}, wait=True); time.sleep(.2); self.cmd = ["sleep", "30"]; t = time.time()
        self.r.restart({"name": "a"}); self.r.stop(); self.r.restart({"name": "b"}); self.assertLess(time.time() - t, .2)
        self.assertTrue(self.until(lambda: self.used[-1]["name"] == "b" and self.r.state()["running"], 8))

    def test_missing_output_falls_back_without_forgetting_the_choice(self):
        self.r.restart({"audio": "bluez"}, wait=True); self.assertEqual((self.used[-1]["audio"], self.r.opts["audio"]), ("", "bluez"))
        self.r.restart({"audio": "present"}, wait=True); self.assertEqual(self.used[-1]["audio"], "present")


    def test_only_visible_changes_are_told(self):
        told = []; self.r.on_change = lambda: told.append(self.r.state())
        self.cmd = ["sh", "-c", "echo noise; echo noise 2; echo 'Open connections: 1'; echo 'Open connections: 1'; echo last one; exec sleep 30"]
        self.r.restart({}, wait=True); self.assertTrue(self.until(lambda: self.r.state()["last"] == "last one")); self.assertEqual([(s["running"], s["clients"]) for s in told], [(False, 0), (True, 0), (True, 1)])
        self.r.stop(wait=True); n = len(told); self.r.stop(wait=True); self.assertEqual(len(told), n + 1)

class CommandTest(unittest.TestCase):
    def test_known_ports_when_they_are_free(self):
        with mock.patch.object(airrecv, "free", return_value=True): self.assertIn("-p 7100", " ".join(airrecv.build_cmd("x", {})))
        with mock.patch.object(airrecv, "free", return_value=False): self.assertNotIn("-p", airrecv.build_cmd("x", {}))

    def test_connection_just_closed_does_not_count(self):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 0)); s.listen(); port = s.getsockname()[1]; c = socket.create_connection(("127.0.0.1", port)); a, _ = s.accept(); a.close(); c.recv(1); c.close()
        self.assertTrue(airrecv.free(port, 1))

    def test_busy_port(self):
        with socket.socket() as s: s.bind(("", 0)); s.listen(); self.assertFalse(airrecv.free(s.getsockname()[1], 1))


if __name__ == "__main__": unittest.main()
