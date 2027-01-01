"""Connection to the TV: a peer that hangs up must raise, never spin."""
import ast, http.server, inspect, os, re, socket, sys, threading, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import tv, tvcast
from tv.webos import WebOS
from tv.ws import WS


class HandshakeTest(unittest.TestCase):
    def connect(self, reply):
        s = socket.create_server(("127.0.0.1", 0)); self.addCleanup(s.close); out = []

        def serve(): c, _ = s.accept(); c.recv(4096); c.sendall(reply); c.close()

        def run():
            try: out.append(WS("127.0.0.1", s.getsockname()[1]).recv())
            except OSError as e: out.append(e)
        threading.Thread(target=serve, daemon=True).start(); t = threading.Thread(target=run, daemon=True); t.start(); t.join(3); self.assertFalse(t.is_alive(), "still running"); return out[0]

    def test_closed_during_handshake(self): self.assertIsInstance(self.connect(b""), OSError)
    def test_refused(self): self.assertIsInstance(self.connect(b"HTTP/1.1 403 Forbidden\r\n\r\n"), OSError)
    def test_endless_header(self): self.assertIsInstance(self.connect(b"x" * 40000), OSError)
    def test_frame_right_after_the_handshake_is_kept(self): self.assertEqual(self.connect(b'HTTP/1.1 101 OK\r\n\r\n\x81\x07{"a":1}'), {"a": 1})


class SilentStreamTest(unittest.TestCase):
    def page(self, audio):
        h = tvcast.make_handler(tvcast.Hub(), "k", audio); srv = http.server.HTTPServer(("127.0.0.1", 0), h); self.addCleanup(srv.server_close)
        threading.Thread(target=srv.handle_request, daemon=True).start(); c = socket.create_connection(srv.server_address, 5); c.sendall(b"GET /k/ HTTP/1.0\r\n\r\n"); return b"".join(iter(lambda: c.recv(9999), b""))

    def test_page_asks_for_sound_only_when_there_is_sound(self): self.assertIn(b"mp4a", self.page(True)); self.assertNotIn(b"mp4a", self.page(False))


class AirplayLineTest(unittest.TestCase):
    def test_lines_of_the_patch_are_recognised(self):
        """The formats come from the patch, so a change on one side only is noticed."""
        patch = (ROOT / "airplay" / "tvcast.patch").read_text(); found = re.findall(r'log\.Printf\("(\[(?:NET|ABR)\][^"]*)"', patch); self.assertEqual(len(found), 3)
        for f in found:
            line = f.replace("%d", "7").replace("%.1f", "5.0").replace("%v", "broken {pipe}")
            self.assertEqual(sum(bool(rx.search(line)) for rx, _ in tvcast.AIRPLAY_LINES), 1, line); self.assertTrue(tvcast.airplay_line("12:00 " + line).startswith("12:00 " + line[:5]))
        self.assertEqual(tvcast.airplay_line("12:00 [NET] sending stopped after 5.0 s: broken {pipe}"), "12:00 [NET] sending stopped after 5.0 s: broken {pipe}"); self.assertEqual(tvcast.airplay_line("other"), "other")
        self.assertIn(tvcast.NO_SOUND + ": libfdk-aac.so.2", patch.replace("%w", tvcast.NO_SOUND)); self.assertTrue(tvcast.airplay_line(f"12:00 warning: audio capture failed: {tvcast.NO_SOUND}: libfdk-aac.so.2 is missing").startswith("Casting without sound."))


class ReplyTest(unittest.TestCase):
    def setUp(self): self.tv = WebOS("127.0.0.1"); self.tv.ws = mock.Mock()

    def test_giving_up_drops_only_its_own_reply(self):
        """Another call gets in just before the message of the one that gives up."""
        for ask in (lambda: self.tv.call_sync("slow", timeout=.05), lambda: self.tv.capture(timeout=.05)):
            real, first = self.tv.call, [1]; other = lambda p, e: None; self.tv.cb.clear()

            def call(*a, **k):
                if first: first.clear(); real("audio/getVolume", None, other, sub=True)
                return real(*a, **k)
            with mock.patch.object(self.tv, "call", call):
                try: ask()
                except OSError: pass
            self.assertEqual([c for c, _ in self.tv.cb.values()], [other])

    def test_silent_tv_gives_a_timeout_error(self):
        p, e = self.tv.call_sync("slow", timeout=.05); self.assertIsNone(p); self.assertIsInstance(e, TimeoutError); self.assertEqual(str(e), "the TV did not answer")

    def test_failed_send_leaves_nothing_waiting(self):
        self.tv.ws.send.side_effect = OSError
        with self.assertRaises(OSError): self.tv.call("x", None, print)
        self.assertEqual(self.tv.cb, {})


class NoticeTest(unittest.TestCase):
    """What webOS sends becomes the same for every brand."""
    def setUp(self): self.tv = WebOS("127.0.0.1"); self.tv.ws = mock.Mock(); self.got = []

    def feed(self, watch, *payloads):
        self.got.clear(); getattr(self.tv, watch)(lambda *a: self.got.append(a if len(a) > 1 else a[0])); cb = list(self.tv.cb.values())[-1][0]
        for p in payloads: cb(p, None)
        cb(None, "500"); return self.got

    def test_power(self): self.assertEqual(self.feed("watch_power", {"state": "Active"}, {"state": "Active", "processing": "Request Power Off"}, {"state": "Suspend"}, {"state": "Screen Off"}, {"subscribed": True}), [("on", False), ("on", True), ("off", True), ("other", False), ("", False)])
    def test_volume(self): self.assertEqual(self.feed("watch_volume", {"volumeStatus": {"volume": 7, "muteStatus": True}}, {"volume": 8, "muted": False}, {"mute": True}), [(7, True), (8, False), (None, True)])
    def test_keyboard(self): self.assertEqual(self.feed("watch_keyboard", {"subscribed": True}, {"currentWidget": {"focus": True, "contentType": "text"}}, {"currentWidget": None}), [(True, "text"), (False, "")])
    def test_app(self): self.assertEqual(self.feed("watch_app", {"appId": ""}, {"appId": "netflix"}), ["netflix"])
    def test_lists(self):
        self.assertEqual(self.feed("inputs", {"devices": [{"id": "HDMI_1", "label": "PC", "port": 1}, {"id": "HDMI_2"}, {}]}), [[{"id": "HDMI_1", "label": "PC"}, {"id": "HDMI_2", "label": "HDMI_2"}]])
        self.assertEqual(self.feed("apps", {"launchPoints": [{"id": "a", "title": "A", "icon": "s", "largeIcon": "l"}, {"id": 3}, "x"]}), [[{"id": "a", "title": "A", "icon": "l"}]])

    def test_odd_answers_do_not_end_the_connection(self):
        for watch, p in (("watch_volume", {"volumeStatus": None}), ("inputs", {"devices": None}), ("apps", {"launchPoints": None}), ("watch_keyboard", {"currentWidget": 3})): self.assertEqual(self.feed(watch, p), [], watch)

    def test_kinds(self):
        self.assertEqual([WebOS.kind(a) for a in ("com.webos.app.home", "com.webos.app.screensaver", "com.webos.app.hdmi2", "com.webos.app.browser", "airplay", "youtube.leanback.v4", "netflix")], ["home", "home", "hdmi", "browser", "airplay", "youtube", "app"])
        self.assertEqual([WebOS.port_of(a) for a in ("com.webos.app.hdmi2", "netflix")], [2, 0]); self.assertEqual(WebOS.input_of(2), "HDMI_2")

    def test_errors(self): self.assertEqual(WebOS.explain(TimeoutError("x")), "The TV did not answer."); self.assertIn("external apps", WebOS.explain("401 insufficient permissions"))

    def test_what_an_app_plays(self):
        for l, want in (([{"appId": "a", "playState": "paused"}, {"appId": "b", "playState": "playing"}], "paused"), ([{"appId": "a", "playState": "starting"}], ""), ([], ""), (None, ""), ([3], "")):
            self.tv.call_sync = mock.Mock(return_value=({"foregroundAppInfo": l}, None)); self.assertEqual(self.tv.playing("a"), (want, ()))
        self.tv.call_sync = mock.Mock(return_value=({"foregroundAppInfo": [{"appId": "a", "playState": "playing", "mediaId": "x"}, {"appId": "a", "playState": "starting", "mediaId": "y"}]}, None)); self.assertEqual(self.tv.playing("a"), ("playing", ("x", "y")))
        self.tv.call_sync = mock.Mock(return_value=(None, "no")); self.assertRaises(OSError, self.tv.playing, "a")

    def test_icons_come_only_from_the_tv(self):
        for u in ("https://example.com/a.png", "file:///etc/passwd"): self.assertRaises(OSError, self.tv.icon, u)


class PictureTest(unittest.TestCase):
    def test_close_requests_share_one_capture_and_a_failure_is_not_repeated(self):
        t = WebOS("127.0.0.1"); t.capture = mock.Mock(return_value=b"jpg"); self.assertEqual([t.picture(5) for _ in range(3)], [b"jpg"] * 3); t.capture.assert_called_once()
        t.capture = mock.Mock(side_effect=OSError("no")); self.assertRaises(OSError, t.picture, 0); self.assertRaises(OSError, t.picture, 0); t.capture.assert_called_once()


class BrandTest(unittest.TestCase):
    def test_every_request_by_name_exists_and_takes_its_arguments(self):
        n = 0
        for f in ("tvcast_qt.py", "phone.py"):
            for c in ast.walk(ast.parse((ROOT / "app" / f).read_text())):
                if not isinstance(c, ast.Call) or getattr(c.func, "attr", "") != "ask_tv" or isinstance(c.args[0], ast.Starred): continue
                n += 1; name = c.args[0].value; self.assertIn(name, tv.TV.__abstractmethods__); inspect.signature(getattr(tv.TV, name)).bind(None, *c.args[1:], cb=None)
        self.assertGreater(n, 25)

if __name__ == "__main__": unittest.main()
