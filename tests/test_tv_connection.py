"""Connection to the TV: a peer that hangs up must raise, never spin."""
import http.server, os, re, socket, sys, threading, unittest
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tvcast


class HandshakeTest(unittest.TestCase):
    def connect(self, reply):
        s = socket.create_server(("127.0.0.1", 0)); self.addCleanup(s.close); out = []

        def serve(): c, _ = s.accept(); c.recv(4096); c.sendall(reply); c.close()

        def run():
            try: out.append(tvcast.WS("127.0.0.1", s.getsockname()[1]).recv())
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


class ReplyTest(unittest.TestCase):
    def setUp(self): self.tv = tvcast.TV("127.0.0.1"); self.tv.ws = mock.Mock()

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

if __name__ == "__main__": unittest.main()
