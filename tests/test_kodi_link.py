"""Channel between the Kodi add-on and the app."""
import os, sys, threading, time, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import eleminstall, kodilink, kodinav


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


class InstallElementumTest(unittest.TestCase):
    def setUp(self):
        self.hub = kodinav.NavHub(); self.hub.conn = object(); self.sent = []; self.hub.tell = lambda **d: self.sent.append(d) or True; self.news = []; self.ok = True
        p = mock.patch.object(kodilink, "installed", lambda: self.ok); p.start(); self.addCleanup(p.stop); self.i = eleminstall.Install(self.hub, lambda new, err: self.news.append(err or new))

    def until(self, f):
        end = time.time() + 4
        while time.time() < end and not f(): time.sleep(.01)
        self.assertTrue(f())

    def tell(self, **d): self.hub._take({"elem": d}, self.hub.conn)

    def test_steps_reach_the_screens_and_the_end_is_announced_once(self):
        self.assertEqual(self.i.state()["can"], ["install"]); self.assertEqual(self.i.start(), ""); self.assertEqual(self.i.start(), ""); self.until(lambda: self.sent); self.assertEqual(self.sent, [{"install": "elementum"}])
        for s, text in (("repo", "Getting"), ("kodi", "installing"), ("start", "first time")): self.tell(step=s); self.assertIn(text, self.i.state()["step"]); self.assertEqual(self.i.state()["can"], [])
        self.tell(step="done"); self.until(lambda: self.news[-1]); self.assertEqual((self.news.count(True), self.i.step, self.i.err), (1, "", "")); self.tell(step="repo"); self.assertEqual(self.i.step, "")

    def test_reason_is_shown_and_it_can_be_tried_again(self):
        self.i.start(); self.until(lambda: self.sent); self.tell(err="busy"); self.until(lambda: not self.i.step); self.assertIn("GitHub", self.i.state()["why"]); self.assertEqual(self.i.state()["can"], ["install"]); self.assertNotIn(True, self.news); self.i.start(); self.assertEqual(self.i.state()["why"], "")
        self.until(lambda: len(self.sent) == 2); self.hub.conn = None
        with mock.patch.object(eleminstall.koditv, "age", lambda: None): self.until(lambda: not self.i.step)
        self.assertIn("closed", self.i.err); self.assertEqual(self.news[-1], self.i.err)

    def test_follows_again_after_the_connection_drops(self):
        self.i.start(); self.until(lambda: self.sent); self.tell(step="kodi"); self.hub.conn = object(); self.until(lambda: len(self.sent) == 2); self.assertIn("installing", self.i.state()["step"]); self.tell(step="done"); self.until(lambda: True in self.news)

    def test_kodi_that_does_not_open(self):
        self.hub.conn = None; self.hub.command = lambda d: {"ok": True}
        with mock.patch.object(eleminstall.koditv, "age", lambda: None): self.i.start(); self.until(lambda: not self.i.step)
        self.assertEqual(self.i.err, "Kodi did not open")

    def test_add_on_that_does_not_know_the_request(self):
        with mock.patch.object(eleminstall, "ANSWER", 0): self.i.start(); self.until(lambda: not self.i.step)
        self.assertIn("Restart Kodi", self.i.err)

    def test_without_the_current_add_on_nothing_starts(self): self.ok = False; self.assertIn("add-on", self.i.start()); self.assertEqual((self.i.state()["can"], self.sent), ([], []))

    def test_opens_kodi_first(self):
        conn, self.hub.conn = self.hub.conn, None; asked = []; self.hub.command = lambda d: asked.append(d["cmd"]) or setattr(self.hub, "want", ("opening", 0)) or {"ok": True}
        with mock.patch.object(eleminstall.koditv, "age", lambda: None): self.i.start(); self.until(lambda: asked); self.hub.conn = conn; self.until(lambda: self.sent)
        self.assertEqual(asked, ["launch"]); self.tell(step="done"); self.until(lambda: True in self.news)


class DownloadsTest(unittest.TestCase):
    H = "a" * 40

    def make(self, *ts):
        import json, kodidown
        self.asked = []; self.ts = list(ts); return kodidown.Downloads(get=lambda w: self.asked.append(w) or json.dumps(self.ts).encode())

    def t(self, **k): return {"id": self.H, "name": "A.Show.S01E02.2160p.WEB.mkv", "progress": 40, "status_code": 3, "download_rate": 1000, "size_bytes": 10**9, **k}

    def setUp(self): p = mock.patch("kodidown.free", return_value=10**9); p.start(); self.addCleanup(p.stop)

    def ids(self, *c): return [x * 40 for x in c]

    def test_what_the_list_says(self):
        d = self.make(self.t(), self.t(progress=100, status_code=4), self.t(progress=100, status_code=5), self.t(status_code=1), self.t(id="../x")); d.read()
        self.assertEqual([(x["name"], x["kind"], x["p"], x["rate"], x["eta"], x["off"]) for x in d.out][0], ("A Show S01E02", "down", 40.0, 1024000, 585, False)); self.assertEqual([x["kind"] for x in d.out], ["down", "done", "seed", "check"]); self.assertEqual(d.free, 10**9)

    def test_paused_from_here_stays_on_the_line_until_resumed(self):
        d = self.make(self.t()); get = d.get

        def server(w):
            if "/pause/" in w: self.ts[0]["status_code"] = 8
            if "/resume/" in w: self.ts[0]["status_code"] = 3
            return get(w)
        d.get = server; self.assertEqual(d.act([self.H], "pause"), 1); self.assertEqual((d.out[0]["off"], d.out[0]["held"], d.out[0]["rate"]), (True, True, 0)); self.assertIn("/torrents/pause/" + self.H, self.asked)
        self.assertEqual(d.act([self.H], "resume"), 1); self.assertFalse(d.out[0]["held"]); self.assertNotIn("/torrents/resume", self.asked)

    def test_resuming_one_with_the_whole_elementum_paused_keeps_the_others_paused(self):
        d = self.make(self.t(status_code=8), self.t(id="b" * 40, status_code=8), self.t(id="c" * 40, progress=100, status_code=8)); d.act([self.H], "resume")
        self.assertEqual([w for w in self.asked if w != "/torrents/list"], ["/torrents/resume/" + self.H, "/torrents/pause/" + "b" * 40, "/torrents/resume"])

    def test_resumed_one_still_waiting_does_not_stop_the_others(self):
        d = self.make(self.t(status_code=8), self.t(id="b" * 40)); d.act([self.H], "resume"); self.assertEqual([w for w in self.asked if w != "/torrents/list"], ["/torrents/resume/" + self.H])

    def test_same_files_are_only_deleted_together(self):
        two = [self.H, "b" * 40]; d = self.make(self.t(), self.t(id=two[1])); self.assertEqual(d.act([self.H], "kill"), 0); self.assertFalse(any("delete" in w for w in self.asked)); d.act(two, "kill"); self.assertEqual(sum("delete" in w for w in self.asked), 2)
        self.asked.clear(); self.ts[0]["status_code"] = 9; self.assertEqual(d.act(two, "kill"), 0); self.assertFalse(any("delete" in w for w in self.asked))

    def test_local_file_in_use_and_what_starts_in_the_middle(self):
        d = self.make(self.t(name="Film"), self.t(id="b" * 40, name="B")); d.read(); self.assertEqual([x["use"] for x in d.shown(["/home/x/Film/a.mkv", ""])], [True, False])
        d.act([self.H, "b" * 40], "kill", mock.Mock(side_effect=[[], ["file:///x/B/b%20c.mkv"]])); self.assertEqual([w for w in self.asked if "delete" in w], [f"/torrents/delete/{self.H}?torrent=true&files=true"])

    def test_deletion_is_only_counted_when_confirmed(self):
        d = self.make(self.t()); self.assertEqual(d.act([self.H], "kill"), 0); d.get = mock.Mock(side_effect=[d.get("x"), b"", OSError]); self.assertRaises(OSError, d.act, [self.H], "kill")

    def test_deletes_only_what_was_asked_and_is_not_in_use(self):
        a, b, c, e = self.ids("a", "b", "c", "e"); d = self.make(self.t(), self.t(id=b, name="Pack"), self.t(id=c, name="C.mkv", status_code=9), self.t(id=e, name="E")); get = d.get

        def server(w):
            if "/delete/" in w: self.ts = [t for t in self.ts if t["id"] not in w]
            return get(w)
        d.get = server; self.assertEqual(d.act([a, b, c, "f" * 40, "../../x"], "kill", lambda: ["http://127.0.0.1:65220/files/Pack/E%201.mkv"]), 1); self.assertEqual([w for w in self.asked if w != "/torrents/list"], [f"/torrents/delete/{a}?torrent=true&files=true"]); self.assertEqual([x["id"] for x in d.out], [b, c, e])

    def test_requests_from_the_phone(self):
        h = kodinav.NavHub(); h.conn = object(); d = h.down = self.make(self.t(), self.t(id="b" * 40, name="Pack")); d.read(); sent = []; h.tell = lambda **k: sent.append(k) or True; ask = lambda **k: h.command({"cmd": "tor", **k})
        h.st = {"kind": "play", "gen": 1, "play": {"src": "http://127.0.0.1:65220/files/Pack/a.mkv", "title": "x"}}; self.assertEqual([x["use"] for x in h.delta()[1]["down"]], [False, True]); self.assertNotIn("raw", h.delta()[1]["down"][0])
        self.assertFalse(ask(ids=["b" * 40], then="kill")["ok"]); self.assertTrue(ask(id=self.H, then="play")["ok"]); self.assertEqual(sent, [{"torrent": self.H}])
        for bad in ({"ids": self.H, "then": "kill"}, {"ids": [1], "then": "kill"}, {"ids": [self.H], "then": "x"}, {"ids": [], "then": "kill"}, {"id": "c" * 40, "then": "play"}, {"then": "kill"}): self.assertFalse(ask(**bad)["ok"], bad)
        del h.st["play"]["src"]; self.assertFalse(ask(ids=[self.H], then="kill")["ok"]); self.assertFalse(any("delete" in w for w in self.asked)); h.st["play"] = None; h.casting = lambda: ["/v/A.Show.S01E02.2160p.WEB.mkv"]; self.assertFalse(ask(ids=[self.H], then="kill")["ok"]); h.casting = lambda: (); h.st, st = None, h.st; self.assertFalse(ask(ids=[self.H], then="kill")["ok"]); h.st = st; self.assertFalse(any("delete" in w for w in self.asked)); d.get = mock.Mock(side_effect=OSError); self.assertFalse(ask(ids=[self.H], then="kill")["ok"])

    def test_silent_elementum_empties_the_list(self):
        d = self.make(self.t()); d.read()
        def off(w): raise OSError
        d.get = off; d.read(); self.assertEqual(len(d.out), 1); d.read(); d.read(); self.assertEqual((d.out, d.free), ([], None))

    def test_titles(self):
        import kodidown
        for a, b in (("Coyote Vs. Acme (2026) [2160p] [4K]", "Coyote Vs. Acme (2026)"), ("A.Film.2026.2160p.x265", "A Film (2026)"), ("A.Show.S01.1080p", "A Show S01"), ("holiday.mkv", "holiday")): self.assertEqual(kodidown.title(a), b)


if __name__ == "__main__": unittest.main()
