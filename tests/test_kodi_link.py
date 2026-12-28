"""Channel between the Kodi add-on and the app."""
import os, sys, threading, time, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import kodilink, kodinav


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.go = threading.Event(); self.done = []; self.sess = 1; self.p = mock.Mock(); self.p.file_state = lambda: {"sess": self.sess, "taken": False, "active": True}
        self.p.control = lambda cmd, pos=None: (self.go.wait(3), self.done.append((cmd, pos))); self.k = kodilink.KodiLink(self.p, lambda: ""); self.addCleanup(self.go.set)

    def ask(self, do, **d): return self.k.do({"do": do, "sess": 1, **d})

    def settle(self): self.go.set(); time.sleep(.2)

    def test_answers_at_once_and_joins_seeks(self):
        t = time.time(); r = self.ask("pause"); time.sleep(.05)
        for n in (10, 20, 30): self.ask("seek", pos=n)
        self.ask("resume"); self.assertLess(time.time() - t, 2); self.assertTrue(r["ok"]); self.settle(); self.assertEqual(self.done, [("pause", None), ("seek", 30.0), ("play", None)])

    def test_stop_discards_what_was_waiting(self): self.ask("pause"); time.sleep(.05); self.ask("seek", pos=9); self.ask("stop"); self.p.stop.assert_called_once(); self.settle(); self.assertEqual(self.done, [("pause", None)])

    def test_late_request_does_not_reach_the_next_video(self): self.ask("pause"); time.sleep(.05); self.ask("seek", pos=9); self.sess = 2; self.settle(); self.assertEqual(self.done, [("pause", None)])


class WatchTest(unittest.TestCase):
    def test_last_message_matches_who_is_watching(self):
        h = kodinav.NavHub(); sent = []; h._monitor = lambda: None

        def tell(**d):
            if d["watch"] is False: time.sleep(.1)
            sent.append(d["watch"])
        h.tell = tell; h.watch(); a = threading.Thread(target=h.unwatch); a.start(); time.sleep(.03); h.watch(); a.join(); self.assertEqual(h.watchers, 1); self.assertTrue(sent[-1])


class RecentTest(unittest.TestCase):
    def test_list_goes_to_the_phone_and_only_valid_requests_go_to_kodi(self):
        h = kodinav.NavHub(); h.conn = c = object(); h._take({"recent": [["a" * 16, "A", "S01E02", "k1", 900, 6000]]}, c); self.assertEqual(h.delta()[1]["recent"], [["a" * 16, "A", "S01E02", "?", 900, 6000]])
        h._take({"arts": {"k1": "/x.jpg"}}, c); self.assertEqual(h.delta()[1]["recent"][0][3], "k1"); sent = []; h.tell = lambda **d: sent.append(d) or True
        self.assertTrue(h.command({"cmd": "recent", "id": "a" * 16, "then": "play"})["ok"]); self.assertFalse(h.command({"cmd": "recent", "id": "../x", "then": "play"})["ok"]); self.assertFalse(h.command({"cmd": "recent", "id": "a" * 16})["ok"]); self.assertEqual(sent, [{"recent": "a" * 16, "then": "play"}])


class DownloadsTest(unittest.TestCase):
    H = "a" * 40

    def make(self, *ts):
        import json, kodidown
        self.asked = []; self.ts = list(ts); return kodidown.Downloads(get=lambda w: self.asked.append(w) or json.dumps(self.ts).encode())

    def t(self, **k): return {"id": self.H, "name": "A.Show.S01E02.2160p.WEB.mkv", "progress": 40, "status_code": 3, "download_rate": 1000, "size_bytes": 10**9, **k}

    def test_only_what_is_unfinished(self):
        d = self.make(self.t(), self.t(progress=100), self.t(status_code=5), self.t(id="../x")); d.read(); self.assertEqual([(x["name"], x["p"], x["rate"], x["eta"], x["off"]) for x in d.out], [("A Show S01E02", 40.0, 1024000, 585, False)])

    def test_paused_from_here_stays_on_the_line_until_resumed(self):
        d = self.make(self.t()); d.read(); self.ts[0]["status_code"] = 8; self.assertTrue(d.switch(self.H, False)); self.assertEqual((d.out[0]["off"], d.out[0]["held"], d.out[0]["rate"]), (True, True, 0)); self.assertIn("/torrents/pause/" + self.H, self.asked)
        self.ts[0]["status_code"] = 3; d.switch(self.H, True); self.assertFalse(d.out[0]["held"]); self.assertIn("/torrents/resume/" + self.H, self.asked)

    def test_unknown_download_is_never_sent(self): d = self.make(self.t()); d.read(); self.assertFalse(d.switch("b" * 40, False)); self.assertFalse(d.switch("../../x", False)); self.assertEqual(self.asked, ["/torrents/list"])

    def test_silent_elementum_empties_the_list(self):
        d = self.make(self.t()); d.read()
        def off(w): raise OSError
        d.get = off; d.read(); self.assertEqual(d.out, [])

    def test_titles(self):
        import kodidown
        for a, b in (("Coyote Vs. Acme (2026) [2160p] [4K]", "Coyote Vs. Acme (2026)"), ("A.Film.2026.2160p.x265", "A Film (2026)"), ("A.Show.S01.1080p", "A Show S01"), ("holiday.mkv", "holiday")): self.assertEqual(kodidown.title(a), b)


if __name__ == "__main__": unittest.main()
