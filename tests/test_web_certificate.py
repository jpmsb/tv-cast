"""HTTPS certificate: follows the network without restarting the server."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import socket, ssl, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import webui


class CertificateTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); p = mock.patch.object(webui, "TLS_DIR", Path(d.name) / "tls"); p.start(); self.addCleanup(p.stop); p = mock.patch.object(webui, "TLS_PORT", 18890); p.start(); self.addCleanup(p.stop)

    def names(self, port):
        pem = ssl.get_server_certificate(("127.0.0.1", port), timeout=5); return subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName"], input=pem, capture_output=True, text=True).stdout

    def test_new_address_reaches_the_running_server(self):
        w = webui.WebUI(mock.Mock(), "t", 18780, webui.ensure_cert([])); w.start(); self.addCleanup(w.stop); self.assertNotIn("192.168.7.7", self.names(w.sport))
        w.use_cert(webui.ensure_cert(["192.168.7.7"])); self.assertIn("192.168.7.7", self.names(w.sport))

    def test_going_back_to_a_known_network_reuses_the_certificate(self):
        webui.ensure_cert(["192.168.7.7"]); c, _ = webui.ensure_cert(["10.0.0.5"]); a = Path(c).read_bytes(); webui.ensure_cert(["192.168.7.7"]); self.assertEqual(Path(c).read_bytes(), a)

    def test_the_list_of_addresses_is_limited(self):
        for i in range(12): webui.ensure_cert([f"10.0.0.{i + 1}"])
        t = (webui.TLS_DIR / "san.txt").read_text(); self.assertIn("10.0.0.12", t); self.assertLessEqual(t.count("IP:10."), 8)


    def test_strange_names_do_not_reach_openssl(self):
        with mock.patch.object(webui, "_make_ca", wraps=webui._make_ca) as m: self.assertTrue(webui.ensure_cert([], ["my-pc", "a,b", "pc_x", "", "x.local", "localhost"]))
        self.assertEqual(m.call_args[0][0], ["my-pc"]); t = (webui.TLS_DIR / "san.txt").read_text(); self.assertIn("DNS:my-pc,DNS:x.local", t); self.assertNotIn("a,b", t)


if __name__ == "__main__": unittest.main()
