"""Player: requests that overlap, connection drops and choice of source."""
import http.client, io, json, os, subprocess, sys, tempfile, threading, time, unittest, urllib.error
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import i18n, playto


class Tv:
    """Native player that accepts everything."""
    def __init__(self): self.fail = False; self.loads = []
    def check(self):
        if self.fail: raise playto.PlayError("offline")
    def status(self): self.check(); return "PLAYING", 5.0, 100.0
    def load(self, url, *a): self.check(); self.loads.append(url)
    def play(self): self.check()
    def stop(self): self.check()
    pause = play


def player(ip="10.0.0.9"):
    p = playto.Player(lambda: ip, lambda: "10.0.0.2", mock.Mock()); p.tv = Tv(); p._dl = lambda: p.tv; return p


def source(name):
    s = playto.ProxySource("http://x/" + name, "video/mp4"); s.kind = "direct"; s.title = name; return s


class RequestTest(unittest.TestCase):
    def setUp(self):
        self.p = player(); self.addCleanup(self.p.shutdown); self.go = threading.Event(); self.slow = threading.Event()

        def resolve(target, local=False):
            if "slow" in target: self.slow.set(); self.go.wait(5)
            if "bad" in target: raise playto.PlayError("bad link")
            return source(target)
        self.p._source = resolve

    def slow_start(self, name="slow"):
        self.err = []

        def run():
            try: self.p.start("http://x/" + name)
            except playto.PlayError as e: self.err.append(e)
        t = threading.Thread(target=run); t.start(); self.slow.wait(5); return t

    def test_slow_link_does_not_replace_a_newer_video(self):
        t = self.slow_start(); self.p.start("http://x/new"); self.go.set(); t.join(5)
        self.assertEqual(self.p.state()["title"], "http://x/new"); self.assertEqual(len(self.p.tv.loads), 1); self.assertEqual(self.p.state()["error"], "")

    def test_slow_link_does_not_start_after_stop(self):
        t = self.slow_start(); self.p.stop(); self.go.set(); t.join(5); self.assertEqual(self.p.tv.loads, []); self.assertFalse(self.p.state()["active"])

    def test_late_failure_is_not_shown_over_a_newer_video(self):
        t = self.slow_start("slow-bad"); self.p.start("http://x/new"); self.go.set(); t.join(5); self.assertEqual(self.p.state()["error"], "")

    def test_bad_link_keeps_the_current_video_and_reports(self):
        self.p.start("http://x/good")
        with self.assertRaises(playto.PlayError): self.p.start("http://x/bad")
        self.assertTrue(self.p.state()["active"]); self.assertEqual(self.p.state()["error"], "bad link")


class DropTest(unittest.TestCase):
    def setUp(self): self.p = player(); self.addCleanup(self.p.shutdown); self.p._source = lambda t, l=False: source(t); self.p.start("http://x/a")

    def test_short_drop_keeps_the_native_video(self):
        self.p.reset(); self.assertTrue(self.p.state()["active"]); self.assertIn(self.p.tok, self.p.srv.items)

    def test_disconnecting_on_purpose_forgets_it(self):
        self.p.reset(True); self.assertFalse(self.p.state()["active"]); self.assertEqual(self.p.srv.items, {})

    def test_tv_that_does_not_come_back_ends_the_session(self):
        real = time.sleep; self.p.tv.fail = True; self.p.reset()
        with mock.patch("time.sleep", lambda s: real(.01)): real(2)
        self.assertFalse(self.p.state()["active"]); self.assertEqual(self.p.srv.items, {})

    def test_failed_seek_keeps_the_video(self):
        self.p.st.update(state="PLAYING", dur=100.0); self.p.tv.load = mock.Mock(side_effect=playto.PlayError("offline"))
        with self.assertRaises(playto.PlayError): self.p.control("seek", 50)
        self.assertTrue(self.p.state()["active"]); self.assertIn(self.p.tok, self.p.srv.items)


class DlnaTest(unittest.TestCase):
    def test_network_errors_become_player_errors(self):
        for e in (urllib.error.URLError("refused"), TimeoutError(), http.client.BadStatusLine("x")):
            d = playto.Dlna("10.0.0.9"); s = mock.Mock(); s.recvfrom.return_value = (b"X\r\nLOCATION: http://10.0.0.9:1/d.xml\r\n", ("10.0.0.9", 1900))
            with mock.patch("socket.socket", return_value=s), mock.patch("urllib.request.urlopen", side_effect=e), self.assertRaises(playto.PlayError): d.status()


class SubtitleSourceTest(unittest.TestCase):
    def pick(self, codec, ext=".mkv"):
        with tempfile.TemporaryDirectory() as d:
            v = Path(d) / ("film" + ext); v.write_bytes(b"x"); (Path(d) / "film.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
            p = player(); p.tvkey = lambda k: None; got = []; src = playto.FileSource(str(v), "video/x-matroska"); src.kind = "direct"; p._source = lambda t, l: src
            p._web_play = lambda s, g, c: got.append((s, c)); i = {"dur": 60.0, "t0": 0.0, "v": "h264", "a": [{"codec": codec, "default": True, "ch": 6}], "s": []}
            with mock.patch.object(playto, "probe", return_value=i): p.start(str(v), local=True)
            return got[0]

    def test_sound_the_browser_plays_goes_as_is(self): self.assertIs(type(self.pick("ac3")[0]), playto.FileSource)

    def test_dts_is_converted(self):
        s, cues = self.pick("dts"); self.assertIsInstance(s, playto.RemuxSource); self.assertIn("ac3", s.args); self.assertEqual((s.duration, s.title, len(cues)), (60.0, "film", 1))

    def test_container_the_browser_rejects_is_remuxed(self): self.assertIsInstance(self.pick("ac3", ".avi")[0], playto.RemuxSource)


class SubtitleTextTest(unittest.TestCase):
    TEXT = "1\n00:00:01,000 --> 00:00:02,000\nA\n\n \t\nB\n\n2\n00:00:03,000 --> 00:00:04,000\nC\n"

    def test_blank_line_inside_a_cue_does_not_cut_it(self):
        self.assertEqual(playto.srt_cues(self.TEXT), [[1.0, 2.0, "A\nB"], [3.0, 4.0, "C"]])

    def test_native_player_gets_no_blank_line_inside_a_cue(self): self.assertIn("A\nB\n\n2\n", playto.shift_srt(self.TEXT, 0.0))

    def test_files_without_numbers(self):
        self.assertEqual([c[2] for c in playto.srt_cues("00:00:01,000 --> 00:00:02,000\nA\n\nB\n\n00:00:03,000 --> 00:00:04,000\nC\n")], ["A\nB", "C"])


class PageLinkTest(unittest.TestCase):
    INFO = {"title": "t", "duration": 9, "url": "http://cdn/x.mp4", "ext": "mp4", "vcodec": "h264", "acodec": "aac", "formats": []}

    def resolve(self, method, url, found=(), ct="text/html"):
        with mock.patch.dict(playto._found, {u: (0, "") for u in found}, clear=True), mock.patch.object(playto, "_head_info", return_value=(ct, None, False)) as head, \
             mock.patch.object(playto, "_ytdlp", return_value=self.INFO) as ytdlp, mock.patch.object(playto, "_pick", side_effect=lambda i: playto.ProxySource(i["url"], "video/mp4")):
            p = player(); src = p._source(url, False) if method == "app" else p._kodi_source(url); return src, head.call_count, ytdlp.call_count

    def test_youtube_links_go_straight_to_ytdlp(self):
        for m in ("app", "kodi"):
            for u in ("https://www.youtube.com/watch?v=abcdefghijk", "https://youtu.be/abcdefghijk"):
                with self.subTest(m, url=u): src, head, ytdlp = self.resolve(m, u); self.assertEqual((src.title, head, ytdlp), ("t", 0, 1))

    def test_remembered_pages_are_not_asked_again(self):
        for m in ("app", "kodi"):
            with self.subTest(m): self.assertEqual(self.resolve(m, "http://site/page", ["http://site/page"])[1:], (0, 1))

    def test_unknown_links_are_still_checked(self):
        for m in ("app", "kodi"):
            with self.subTest(m): self.assertEqual(self.resolve(m, "http://site/page")[1:], (1, 1)); self.assertEqual(self.resolve(m, "http://site/file", ct="video/mp4")[1:], (1, 0))


class NoticeTest(unittest.TestCase):
    """The interface is told about changes, not about every look at the TV."""
    def setUp(self):
        self.p = player(); self.p.tvkey = mock.Mock(); self.addCleanup(self.p.shutdown); self.p.on_change = mock.Mock(); real = time.sleep; self.wait = real
        m = mock.patch("time.sleep", lambda s: real(min(s, .01))); m.start(); self.addCleanup(m.stop)

    def told(self, wait=.3): self.p.on_change.reset_mock(); self.wait(wait); return self.p.on_change.call_count

    def page(self):
        page = mock.Mock(held=False, lost=0.0, grace=0.0, logs=[], away=False); page.seen = time.time() + 60
        page.last = {"noaud": False, "err": "", "end": False, "ready": 4, "dur": 100.0, "pos": 5.0, "full": True, "paused": True, "load": False}
        self.p.st.update(active=True); self.p.sess = 1; self.p.cur = ("web", source("v"), page); self.p.gen = 1
        threading.Thread(target=self.p._web_poll, args=(1, self.p.cur[1], page), daemon=True).start(); self.wait(.3); return page

    def test_paused_page_is_quiet_until_something_changes(self):
        page = self.page(); self.assertEqual(self.p.state()["state"], "PAUSED"); self.assertLessEqual(self.told(), 1)
        page.last = {**page.last, "pos": 7.0}; self.assertIn(self.told(), (1, 2)); self.assertEqual(self.p.state()["pos"], 7.0)

    def test_subtitle_changes_from_kodi_and_the_phone_are_told_while_paused(self):
        self.page(); self.p.TELL_EVERY = 60
        for change in (lambda: self.p.set_kodi_meta([{"index": 0, "name": "a"}], {"on": True, "index": 0}), lambda: self.p.set_sub_delay(1.5), lambda: self.p.set_sub_scale(1.2)):
            self.p.on_change.reset_mock(); change(); self.wait(.3); self.assertEqual(self.p.on_change.call_count, 1)

    def test_paused_native_video_is_quiet_but_still_followed(self):
        tv = self.p.tv; tv.status = mock.Mock(return_value=("PAUSED_PLAYBACK", 5.0, 100.0)); self.p._source = lambda t, l=False: source(t); self.p.start("http://x/a"); self.wait(.3)
        self.assertLessEqual(self.told(), 1); tv.status.return_value = ("PLAYING", 6.0, 100.0); self.assertGreaterEqual(self.told(), 1); self.assertEqual(self.p.state()["state"], "PLAYING")

    def test_a_reminder_still_goes_out(self): self.p.TELL_EVERY = .05; self.page(); self.assertGreater(self.told(), 1)


class DamagedFileTest(unittest.TestCase):
    def test_warnings_do_not_multiply_the_reads(self):
        with tempfile.TemporaryDirectory() as d:
            srt = Path(d) / "a.srt"; t = lambda s: f"00:{s // 60:02d}:{s % 60:02d},000"
            srt.write_text("\n".join(f"{i}\n{t(i * 20)} --> {t(i * 20 + 2)}\nline {i}\n" for i in range(1, 60))); v = Path(d) / "v.mkv"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=1200", "-i", srt, "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:s", "srt", v], check=True)
            b = v.read_bytes(); v.write_bytes(b[:int(len(b) * .8)]); reads = []; p = player(); p.tvkey = None; page = mock.Mock(); page.last = None
            parts = playto.SubParts(str(v), 0, 1200.0, 0.0); real = parts.cmd; parts.cmd = lambda a, b: reads.append(a) or real(a, b); cur = ("web", source("v"), page); p.cur = cur; p.gen = 1; p.sub_n = 1; sl = time.sleep
            with mock.patch("time.sleep", lambda s: sl(min(s, .05))): p._sub_parts(cur, 1, 1, parts)
            self.assertGreater(len(parts.cues()), 30); self.assertLessEqual(len(reads), len(set(reads)) + 1)


class TextTest(unittest.TestCase):
    DOWN = {"p": 12.5, "size": 2.5e9, "rate": 1.5e6, "up": 3000, "seeds": 1, "eta": 7500}
    INFO = {"formats": [{"url": "http://x/" + k, "protocol": "https", "vcodec": "none", "acodec": "mp4a", "language": k, "language_preference": p} for k, p in (("pt-BR", 0), ("en-desc", 0), ("fr", 10))]}
    SCRIPT = "import sys, json; sys.path.insert(0, '.'); import playto; print(json.dumps([playto.down_lines(json.loads(sys.argv[1])), [x['name'] for x in playto.audio_tracks(json.loads(sys.argv[2]))], playto.PageSource([], '').data.decode()]))"

    def texts(self, lang):
        return json.loads(subprocess.run([sys.executable, "-c", self.SCRIPT, json.dumps(self.DOWN), json.dumps(self.INFO)], cwd=ROOT / "app", env={**os.environ, "TVCAST_LANG": lang}, capture_output=True, text=True, check=True).stdout)

    def test_english(self):
        down, names, page = self.texts("en"); self.assertEqual(down, [12.5, "1.5 MB/s of 2.5 GB (12.5%)", "Time left: 2 h 05 min · Uploading 3 kB/s · 1 source"])
        self.assertEqual(names, ["French · original", "English · audio description", "Portuguese (Brazil)"]); self.assertIn("<small>Current time</small>", page); self.assertIn('"ends": "Ends at {time}"', page)

    def test_translated(self):
        down, names, page = self.texts("pt-BR"); t = i18n.texts("pt-BR", "player"); left = t["Time left: {time}"].format(time="2 h 05 min"); up = t["Uploading {rate}/s"].format(rate="3 kB")
        self.assertEqual(down, [12.5, t["{rate}/s of {size} ({pct}%)"].format(rate="1,5 MB", size="2,5 GB", pct="12,5"), " · ".join((left, up, t["{n} source"].format(n=1)))])
        self.assertEqual(len(names), 3); self.assertTrue(names[1].endswith("(" + t[next(k for k in t if k.startswith("BR: "))].split(", ")[0][4:] + ")")); self.assertIn("<small>" + t["Current time"] + "</small>", page); self.assertIn(json.dumps(t["Ends at {time}"]), page); self.assertNotRegex(page, "@[A-Z]+@")

    def test_subtitles_in_the_language_of_the_app_come_first(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("film.mkv", "film.srt", "film.en.srt", "film.pt-br.srt"): (Path(d) / n).touch()
            self.assertEqual(Path(playto.find_srt(d + "/film.mkv")).name, "film.en.srt")
            with mock.patch.object(playto, "SUB_TAG", "pt|pb|por|bra"): self.assertEqual(Path(playto.find_srt(d + "/film.mkv")).name, "film.pt-br.srt")

    def test_protected_video_has_a_code(self):
        r = mock.Mock(returncode=1, stderr="ERROR: This video is DRM protected", stdout="")
        with mock.patch("shutil.which", return_value="/x"), mock.patch("subprocess.run", return_value=r), mock.patch.dict(playto._found, clear=True), self.assertRaises(playto.PlayError) as e: playto._ytdlp("http://x/v")
        self.assertEqual(e.exception.code, "drm")

    def test_tv_error_701_is_busy(self):
        d = playto.Dlna("10.0.0.9"); d.ctl = "http://10.0.0.9/c"
        for n, code in ((701, "busy"), (716, "")):
            err = urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b"<errorCode>%d</errorCode>" % n))
            with mock.patch("urllib.request.urlopen", side_effect=err), self.assertRaises(playto.PlayError) as e: d.pause()
            self.assertEqual(e.exception.code, code)


if __name__ == "__main__": unittest.main()
