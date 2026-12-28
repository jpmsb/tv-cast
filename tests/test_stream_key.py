"""Screen streams must be reachable only through the random key."""
import http.client, http.server, os, socket, subprocess, sys, threading, time, unittest
from pathlib import Path

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import tvcast

KEY = "k" * 22
RTC = ROOT / "rtc" / "tvcast-rtc"


def ask(port, path, method="GET", body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5); c.request(method, path, body); r = c.getresponse()
    try: return r.status, r.read(4)
    finally: c.close()


def free(kind):
    with socket.socket(socket.AF_INET, kind) as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


class Fmp4Test(unittest.TestCase):
    def test_key_is_required(self):
        hub = tvcast.Hub(); hub.init = b"ftyp"; srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), tvcast.make_handler(hub, KEY)); srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown); p = srv.server_port
        for path in ("/", "/stream", "/wrong/stream", f"/{KEY}", f"/{KEY}/other"): self.assertEqual(ask(p, path)[0], 404, path)
        self.assertEqual(ask(p, f"/{KEY}/")[0], 200); self.assertEqual(ask(p, f"/{KEY}/stream"), (200, b"ftyp"))


@unittest.skipUnless(RTC.exists(), "rtc/tvcast-rtc is not built")
class RtcTest(unittest.TestCase):
    def test_refuses_to_run_without_a_key(self):
        env = {k: v for k, v in os.environ.items() if k != "TVCAST_KEY"}
        self.assertNotEqual(subprocess.run([RTC, "-port", "0"], env=env, stderr=subprocess.DEVNULL, timeout=10).returncode, 0)

    def test_key_is_required(self):
        p = free(socket.SOCK_STREAM); v, a = (free(socket.SOCK_DGRAM) for _ in range(2))
        pr = subprocess.Popen([RTC, "-port", str(p), "-vport", str(v), "-aport", str(a)], env={**os.environ, "TVCAST_KEY": KEY}, stderr=subprocess.DEVNULL)
        self.addCleanup(pr.wait); self.addCleanup(pr.kill)
        for _ in range(100):
            try: ask(p, "/"); break
            except OSError: time.sleep(.05)
        for path in ("/", "/log", "/offer", f"/{KEY}/other"): self.assertEqual(ask(p, path)[0], 404, path)
        self.assertEqual(ask(p, "/offer", "POST", "{}")[0], 404); self.assertEqual(ask(p, f"/{KEY}/")[0], 200)
        self.assertEqual(ask(p, f"/{KEY}/offer", "POST", "x" * 100000)[0], 400); self.assertEqual(ask(p, f"/{KEY}/offer", "POST", '{"type":"offer","sdp":"x"}')[0], 400)


if __name__ == "__main__": unittest.main()
