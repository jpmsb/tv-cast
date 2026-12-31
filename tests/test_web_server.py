"""Web server: downloads that can continue and connections closed openly."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import http.client, json, os, ssl, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from webcase import WebCase
import webui


class ServerTest(WebCase):
    def ask(self, method, path, body=None, conn=None, **h):
        c = conn or http.client.HTTPSConnection("127.0.0.1", self.web.sport, timeout=5, context=ssl._create_unverified_context())
        c.request(method, path, body, {"Authorization": "Bearer " + self.TOKEN, "X-TVCast": "1", **{k.replace("_", "-"): v for k, v in h.items()}}); r = c.getresponse(); return r, r.read()

    def test_download_continues_only_if_the_file_is_the_same(self):
        f = self.tmp / "a.bin"; f.write_bytes(b"0123456789"); self.core.files.redeem.return_value = str(f); url = "/api/files/get/" + "a" * 24 + "/a.bin"
        r, b = self.ask("GET", url); tag = r.getheader("ETag"); self.assertEqual((r.status, b), (200, b"0123456789")); self.assertRegex(tag, r'^".+"$'); self.assertTrue(r.getheader("Last-Modified"))
        r, b = self.ask("GET", url, Range="bytes=4-", If_Range=tag); self.assertEqual((r.status, b), (206, b"456789"))
        r, b = self.ask("GET", url, Range="bytes=4-"); self.assertEqual((r.status, b), (206, b"456789"))
        f.write_bytes(b"abcdefghij"); os.utime(f, (1, 1))
        r, b = self.ask("GET", url, Range="bytes=4-", If_Range=tag); self.assertEqual((r.status, b), (200, b"abcdefghij"))

    def test_upload_says_that_it_closes_the_connection(self):
        self.core.files.receive.side_effect = lambda d, n, size, read: {"name": read(size).decode()}
        r, b = self.ask("POST", "/api/files/put?dir=/x&name=a", b"hello"); self.assertEqual((r.status, r.getheader("Connection")), (200, "close")); self.assertIn(b"hello", b)

    def test_upload_with_an_invalid_length_gets_an_answer(self):
        r, b = self.ask("POST", "/api/files/put?dir=/x&name=a", Content_Length="abc"); self.assertEqual(r.status, 400); self.assertIn("invalid request", b.decode()); self.core.files.receive.assert_not_called()

    def test_ordinary_answers_keep_the_connection(self):
        c = http.client.HTTPSConnection("127.0.0.1", self.web.sport, timeout=5, context=ssl._create_unverified_context())
        for _ in range(2): r, _b = self.ask("GET", "/api/play", conn=c); self.assertEqual((r.status, r.getheader("Connection")), (200, None))

    def test_an_updated_page_has_another_code(self):
        web = self.tmp / "web"; web.mkdir(); (web / "index.html").write_text("<html><!--i18n--></html>"); p = mock.patch.object(webui, "WEB_DIR", web); p.start(); self.addCleanup(p.stop); code = lambda: json.loads(self.ask("GET", "/api/state")[1])["page"]
        was = code(); self.assertIn(f'window.PAGE="{was}"', self.ask("GET", "/")[1].decode()); self.assertEqual(code(), was); (web / "index.html").write_text("<html><!--i18n-->new</html>"); self.assertNotEqual(code(), was)

    def test_wrong_key_has_a_code(self):
        r, b = self.ask("GET", "/api/state", Authorization="Bearer x"); self.assertEqual((r.status, json.loads(b)["code"]), (401, "bad_key"))


if __name__ == "__main__": unittest.main()
