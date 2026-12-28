"""Media server: long pauses, stuck sources and the position kept when players change."""
import http.client, os, socket, sys, threading, time, types, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import playto


class Shell(playto.FfmpegSource):
    """Runs a shell script in place of ffmpeg."""
    def __init__(self, script): super().__init__([("x", {})], []); self.script = script
    def cmd(self): return ["sh", "-c", "exec " + self.script]


def until(f, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if f(): return True
        time.sleep(.05)
    return False


class StreamTest(unittest.TestCase):
    def setUp(self): self.ms = playto.MediaServer(); self.ms.start(); self.addCleanup(self.ms.stop)

    def open(self, src):
        tok = self.ms.add(src); c = socket.create_connection(("127.0.0.1", self.ms.port), 5); self.addCleanup(c.close)
        c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 17); c.sendall(f"GET /{tok}.ts HTTP/1.0\r\n\r\n".encode()); return tok, c

    def read_all(self, c):
        b = b""
        while d := c.recv(1 << 16): b += d
        return b.partition(b"\r\n\r\n")[2]

    def test_whole_stream_is_delivered(self):
        _, c = self.open(Shell("head -c 3000000 /dev/zero")); self.assertEqual(len(self.read_all(c)), 3000000)
        self.assertTrue(until(lambda: not self.ms.procs, 3))

    def test_pause_longer_than_the_request_timeout(self):
        self.ms.srv.RequestHandlerClass.timeout = 1
        _, c = self.open(Shell("head -c 30000000 /dev/zero")); time.sleep(3)
        self.assertEqual(len(self.ms.procs), 1); self.assertEqual(len(self.read_all(c)), 30000000)

    def test_dropping_a_silent_source_ends_its_process(self):
        src = Shell("sleep 60"); tok, c = self.open(src); self.assertTrue(until(lambda: self.ms.procs, 3)); p = next(iter(self.ms.procs))
        self.ms.drop(tok); self.assertTrue(until(lambda: p.poll() is not None, 2)); self.assertTrue(until(lambda: not self.ms.procs and not src.live, 2))

    def test_dropping_a_paused_stream_ends_its_process(self):
        tok, c = self.open(Shell("cat /dev/zero")); self.assertTrue(until(lambda: self.ms.procs, 3)); time.sleep(.5); p = next(iter(self.ms.procs))
        self.ms.drop(tok); self.assertTrue(until(lambda: p.poll() is not None and not self.ms.procs, 3))

    def test_tv_hanging_up_on_a_silent_source_ends_its_process(self):
        _, c = self.open(Shell("sleep 60")); self.assertTrue(until(lambda: self.ms.procs, 3)); c.close()
        self.assertTrue(until(lambda: not self.ms.procs, 8))

    def test_source_can_be_offered_again_after_a_drop(self):
        src = Shell("head -c 1000 /dev/zero"); tok, c = self.open(src); self.read_all(c); self.ms.drop(tok)
        _, c = self.open(src); self.assertEqual(len(self.read_all(c)), 1000)


class GoneTest(unittest.TestCase):
    def test_expired_address_shows_a_page_only_to_the_browser(self):
        ms = playto.MediaServer(); ms.start(); self.addCleanup(ms.stop); out = []
        for method, accept in (("GET", "text/html,application/xhtml+xml"), ("GET", "*/*"), ("HEAD", "text/html"), ("POST", "text/html")):
            c = http.client.HTTPConnection("127.0.0.1", ms.port, timeout=5); c.request(method, "/" + "a" * 32, headers={"Accept": accept}); r = c.getresponse(); out.append((r.status, b"This video was closed" in r.read())); c.close()
        self.assertEqual(out, [(200, True), (404, False), (404, False), (404, False)])

    def test_stopped_before_the_tv_opens_the_page(self):
        for seen, wait in ((0.0, 30), (1.0, 4)):
            p = playto.Player(lambda: "10.0.0.9", lambda: "10.0.0.2", mock.Mock()); self.addCleanup(p.shutdown); src = playto.ProxySource("http://x/a", "video/mp4"); page = playto.PageSource([], "u"); page.seen = seen; src.sub_tok = p.srv.add(page); p.tok = p.srv.add(src); p.cur = ("web", src, page)
            with mock.patch.object(playto.threading, "Timer") as t: p.stop()
            self.assertEqual(t.call_args[0][0], wait); self.assertIn(src.sub_tok, p.srv.items); self.assertEqual(page.post({}), [("stop",)])


class FallbackTest(unittest.TestCase):
    def fallback(self, last, begin):
        p = playto.Player.__new__(playto.Player); src = playto.ProxySource("http://x/v.mkv", "video/x-matroska"); src.begin = begin; got = []
        page = types.SimpleNamespace(last=last); page.send = lambda c: page.last and page.last.update(pos=0.0)
        p.__dict__.update(gen=1, lock=threading.Lock(), cur=("web", src, page), tok=None, note="", srv=mock.Mock(), log=lambda m: None, _kill_sub=lambda: None, _dlna_play=lambda s, g: got.append(s))
        with mock.patch("time.sleep"): p._web_fallback(1, src, page, "test")
        return getattr(got[0], "start", 0.0)

    def test_keeps_the_current_position(self): self.assertEqual(self.fallback({"pos": 3600.0, "ready": 1.0}, 0.0), 3600.0)
    def test_page_that_never_played_uses_the_requested_position(self): self.assertEqual(self.fallback({"pos": 0.0, "ready": 0.0}, 900.0), 900.0)
    def test_page_that_never_answered(self): self.assertEqual(self.fallback(None, 900.0), 900.0)


class PauseTest(unittest.TestCase):
    BUSY = playto.PlayError("The TV is still loading: try again in a moment", "busy")

    def player(self, dl):
        p = playto.Player.__new__(playto.Player); src = playto.FfmpegSource([("/v.mkv", {})], []); self.states = []
        p.__dict__.update(gen=1, lock=threading.RLock(), cur=("dlna", src), tok="t", st={"pos": 31.0, "dur": 390.0}, srv=mock.Mock(), log=lambda m: None, paused_at=None,
                          held=lambda: False, _dl=lambda: dl, _carry=lambda a, b: None, _set=lambda *a, **k: self.states.append(k.get("state")))
        return p

    def test_pause_waits_for_the_tv_to_open_the_stream(self):
        dl = mock.Mock(); dl.pause.side_effect = [self.BUSY, self.BUSY, None]; p = self.player(dl)
        with mock.patch("time.sleep"): p.control("pause")
        self.assertEqual((dl.pause.call_count, dl.stop.call_count, p.paused_at, p.tok), (3, 0, None, "t"))

    def test_failed_resume_can_be_tried_again(self):
        p = self.player(mock.Mock()); p.paused_at = 31.0; starts = []

        def play(src, gen, jump=False):
            starts.append(src.start)
            if len(starts) == 1: raise self.BUSY
        p._dlna_play = play
        with self.assertRaises(playto.PlayError): p.control("play")
        self.assertEqual((p.paused_at, self.states[-1]), (31.0, "PAUSED")); p.control("play"); self.assertEqual((starts, p.paused_at), ([31.0, 31.0], None))


if __name__ == "__main__": unittest.main()
