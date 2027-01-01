"""Kodi add-on, with Kodi itself replaced by stubs."""
import io, json, os, re, sys, tempfile, threading, time, types, unittest, zipfile
from pathlib import Path
from unittest import mock

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
ADDON = Path(os.environ.get("ADDON_DIR", ROOT / "kodi/service.tvcast"))
sys.path[:0] = [str(ROOT / "app"), str(ADDON)]
for name in ("xbmc", "xbmcaddon", "xbmcgui", "xbmcvfs", "xbmcplugin"): sys.modules[name] = mock.MagicMock(name=name)
for mod, cls in (("xbmc", "Player"), ("xbmc", "Monitor"), ("xbmcgui", "WindowDialog")): setattr(sys.modules[mod], cls, type(cls, (), {}))
sys.modules["xbmcaddon"].Addon.return_value.getAddonInfo.return_value = "/x"
import covers, elementum_install, kodinav, nav, service, sources, trail

service.rpc = lambda *a, **k: {}
service.tr = str

xbmc, gui = sys.modules["xbmc"], sys.modules["xbmcgui"]
HTTP, FILE = "http://x/v.mkv", "/v.mkv"


class Base(unittest.TestCase):
    def setUp(self):
        xbmc.reset_mock(); gui.reset_mock(); xbmc.getCondVisibility.return_value = True; xbmc.PlayList.return_value.getposition.return_value = 0; xbmc.PlayList.return_value.size.return_value = 1; service.ADDON.getSettingBool.return_value = False; self.s = s = service.Service(); s.recent = service.recent.Recent(os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "a", "recent.json")); self.asked = []; self.hello = True; self.state = {}
        s.link = types.SimpleNamespace(ask=self.answer, close=lambda: None); s.pl = mock.Mock(q=[]); s.pl.isPlaying.return_value = True; s.pl.getTime.return_value = 0.0; s.mon = mock.Mock(); s.mon.waitForAbort.return_value = False
        s.panel = None; s.cover = lambda t: setattr(s, "panel", mock.Mock(keys=[])); s.wanted = lambda: True; s.save = mock.Mock(); s.playing_file = lambda: None; s.plugin_id = lambda: ""; s.media_kind = lambda: "video"; s.playlist_flags = lambda: (False, False); s.name_of = lambda *a: "A"; s.streams = lambda: {"audiostreams": [{}, {}]}; s.choice_label = lambda x, i: str(i)

    def answer(self, **d):
        self.asked.append(d)
        if d["do"] == "hello": return {"ok": self.hello}
        if d["do"] == "play": return {"ok": True, "sess": 2, "dur": 100}
        return {"ok": True, "sess": self.s.s["id"] if self.s.s else 0, "taken": False, "active": True, "state": "PLAYING", "pos": 50.0, "dur": 100.0, "note": "", "end": False, "error": "", **self.state} if d["do"] == "state" else {"ok": True}

    def on_tv(self, path=FILE, **k):
        self.s.send(path, "A", 0, 100, 0, {"on": False}, 0, {}, "video"); self.s.s.update(id=1, played=True, state="PLAYING", sub_poll=1e12, **k); self.s.cover("A"); self.asked.clear()

    def sent(self, what): return [d for d in self.asked if d["do"] == what]


class NextVideoTest(Base):
    def test_panel_leaves_when_the_next_video_is_refused(self):
        self.on_tv(); self.hello = False; self.s.playing_file = lambda: "/b.mkv"; self.s.started(); self.assertIsNone(self.s.panel); self.assertEqual(self.sent("stop")[0]["sess"], 1)

    def test_panel_leaves_when_refused_after_the_link_is_ready(self):
        self.on_tv(); self.s.late, self.s.s = self.s.s, None; self.hello = False; self.s.media_path = lambda: HTTP; self.s.media_kind = lambda: "video"; self.s.av(); self.assertIsNone(self.s.panel)

    def test_tv_stops_when_the_next_video_cannot_go_there(self):
        self.on_tv(); self.s.playing_file = lambda: "smb://x/b.mkv"; self.s.started(); self.assertTrue(self.s.panel); self.asked.clear(); self.s.media_path = lambda: None; self.s.av()
        self.assertIsNone(self.s.panel); self.assertEqual(self.sent("stop")[0]["sess"], 1)


class MenuTest(Base):
    def setUp(self):
        super().setUp(); self.on_tv(); self.pick = threading.Event(); self.choice = 1
        def dialog(*a, **k): self.pick.wait(3); return self.choice
        gui.Dialog.return_value.select.side_effect = dialog; gui.Dialog.return_value.contextmenu.side_effect = dialog

    def tearDown(self): self.pick.set()

    def close(self):
        self.pick.set()
        while self.s.asking: time.sleep(.01)

    def test_tv_is_followed_while_a_menu_is_open(self):
        t = time.time(); self.s.option("audio"); self.assertLess(time.time() - t, 1); self.s.s["poll"] = 0; self.s.step(); self.assertEqual(self.s.s["pos"], 50.0); self.s.menu(); self.assertEqual(gui.Dialog.return_value.contextmenu.call_count, 0)
        self.close(); self.s.step(); self.assertEqual(self.sent("play")[0]["audio"], 1)

    def test_choice_for_another_video_is_ignored(self): self.s.option("audio"); self.s.s["id"] = 9; self.close(); self.s.step(); self.assertEqual(self.sent("play"), [])

    def test_menu_closes_with_the_video(self): self.s.option("audio"); self.s.finish(); self.assertIn(mock.call("Dialog.Close(selectdialog)"), xbmc.executebuiltin.mock_calls)

    def test_audio_menu_of_music_keeps_its_actions(self): self.choice = 1; self.s.s["media"] = "music"; self.s.handoff = mock.Mock(); self.s.menu(); self.close(); self.s.step(); self.s.handoff.assert_called_once()


class FollowTest(Base):
    def seeks(self, path, state="PLAYING", **k):
        self.on_tv(path, **k); self.s.pl.seekTime.reset_mock(); self.s.sync_t = time.time() - 60; self.state = {"state": state}
        for _ in range(3): self.s.s["poll"] = 0; self.s.tick(); self.s.pl.getTime.return_value = 0.0
        return self.s.pl.seekTime.call_count

    def test_links_are_not_moved_all_the_time(self):
        self.assertEqual(self.seeks(HTTP), 0); self.assertEqual(self.seeks(HTTP, "PAUSED"), 1)

    def test_local_files_are_followed_as_before(self): self.assertEqual(self.seeks(FILE, local=True), 1)


class CoversTest(unittest.TestCase):
    def test_threads_end_when_idle_and_come_back(self):
        mon = mock.Mock(); mon.abortRequested.return_value = False; self.addCleanup(setattr, mon.abortRequested, "return_value", True); c = covers.Covers(mon); before = threading.active_count()

        def until(f):
            end = time.time() + 4
            while time.time() < end and not f(): time.sleep(.02)
            return f()
        with mock.patch.object(covers, "IDLE", .1, create=True), mock.patch.object(covers, "find", lambda u: "/" + u):
            for u in ("a", "b"):
                k = c.key(u); c.ask([k], False); self.assertTrue(until(lambda: k in c.path)); self.assertEqual(c.take(), {k: "/" + u})
                self.assertTrue(until(lambda: threading.active_count() == before), "threads still running")


class MirrorTest(unittest.TestCase):
    def test_messages_from_two_threads_do_not_mix(self):
        n = nav.Nav(mock.Mock()); got = []

        def slow(b):
            for i in range(0, len(b), 8): got.append(b[i:i + 8]); time.sleep(.001)
        n.c = mock.Mock(sendall=slow); ts = [threading.Thread(target=n.send, kwargs={"msg": c * 200}) for c in "ab"]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertEqual(sorted(json.loads(x)["msg"][0] for x in b"".join(got).splitlines()), ["a", "b"])


    def test_seconds_on_a_button_do_not_make_another_screen(self):
        n = nav.Nav(mock.Mock(panel=None)); n.rec_v = n.svc.recent.ver; n.play = n.search = lambda *a: None; n.send = mock.Mock(); shown = {"Control.GetLabel(1)": "Elementum", "Control.GetLabel(9)": "Keep?", "Control.GetLabel(10)": "No"}
        self.addCleanup(setattr, xbmc.getInfoLabel, "side_effect", None); self.addCleanup(setattr, xbmc.getCondVisibility, "side_effect", None); xbmc.getInfoLabel.side_effect = lambda k: shown.get(k, ""); xbmc.getCondVisibility.side_effect = lambda k: k.startswith("Control.IsVisible(1")
        gui.getCurrentWindowId.return_value, gui.getCurrentWindowDialogId.return_value = 10000, nav.CONFIRM; got = []
        for yes, text in (("Yes (15 s)", "Keep?"), ("Yes (14 s)", "Keep?"), ("Yes (14 s)", "Delete?")): shown["Control.GetLabel(11)"], shown["Control.GetLabel(9)"] = yes, text; n.look(); got.append((n.gen, n.state["buttons"][0]))
        self.assertEqual(got, [(1, [11, "Yes (15 s)"]), (1, [11, "Yes (14 s)"]), (2, [11, "Yes (14 s)"])]); self.assertEqual(n.send.call_count, 3)


class InstallElementumTest(unittest.TestCase):
    """Kodi here only installs after the question is answered, and only once it has read the repository."""
    def setUp(self):
        self.m = elementum_install; self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.has = {}; self.dlg = self.m.NONE; self.body = ""; self.said = []; self.clock = time.time(); self.asks = 0; self.refuse = False; self.ready_at = 2; self.fetched = []; self.slow = 0
        mon = mock.Mock(); mon.waitForAbort.side_effect = self.tick; self.i = self.m.Install(self.rpc, lambda **d: self.said.append(d), mon, lambda: self.playing); self.playing = self.gone = False
        for o, k, v in ((self.m, "fetch", lambda check: self.fetched.append(1) or self.zip()), (self.m.time, "time", lambda: self.clock), (self.i, "reach", lambda *a: self.up)): p = mock.patch.object(o, k, v); p.start(); self.addCleanup(p.stop)
        self.up = True; sys.modules["xbmcvfs"].translatePath.return_value = self.tmp.name; gui.getCurrentWindowDialogId.side_effect = lambda: self.dlg; xbmc.getInfoLabel.side_effect = lambda k: self.body; xbmc.executebuiltin.side_effect = self.builtin
        for f in (gui.getCurrentWindowDialogId, xbmc.getInfoLabel, xbmc.executebuiltin): self.addCleanup(setattr, f, "side_effect", None)

    def tick(self, s):
        self.clock += s
        if self.dlg == self.m.PROGRESS and self.slow and self.clock > self.until: self.dlg = self.m.NONE; self.has["plugin.video.elementum"] = True
        return self.gone

    def zip(self, name="repository.elementumorg/addon.xml", text='<addon id="repository.elementumorg">'):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z: z.writestr(name, text)
        return b.getvalue()

    def rpc(self, method, addonid, **k):
        if method == "Addons.SetAddonEnabled": self.has[addonid] = True; return "OK"
        return {"addon": {"enabled": self.has[addonid]}} if addonid in self.has else None

    def builtin(self, cmd):
        if cmd == "UpdateLocalAddons" and os.path.isfile(self.tmp.name + "/repository.elementumorg/addon.xml"): self.has["repository.elementumorg"] = False
        elif cmd.startswith("InstallAddon"):
            self.asks += 1
            if self.asks >= self.ready_at: self.dlg, self.body = self.m.CONFIRM, "To use this feature you must download an add-on:\nElementum\nWould you like to?"
        elif cmd.startswith("SendClick"):
            self.dlg = self.m.PROGRESS if self.slow else self.m.NONE; self.until = self.clock + self.slow
            if not self.refuse and not self.slow: self.has["plugin.video.elementum"] = True

    def test_installs_from_nothing_and_answers_only_its_own_question(self):
        self.i.run(); self.assertEqual(self.said, [{"step": "repo"}, {"step": "kodi"}, {"step": "start"}, {"step": "done"}]); self.assertEqual(self.has, {"repository.elementumorg": True, "plugin.video.elementum": True}); self.assertEqual((self.asks, os.listdir(self.tmp.name)), (2, ["repository.elementumorg"]))

    def test_slow_connection_is_waited_for(self):
        self.slow = 900; self.i.run(); self.assertEqual(self.said[-1], {"step": "done"}); self.assertGreater(self.said.count({"step": "kodi"}), 10)

    def test_damaged_copy_of_the_repository_is_replaced(self):
        os.mkdir(self.tmp.name + "/repository.elementumorg"); open(self.tmp.name + "/repository.elementumorg/junk", "w").close(); self.i.run(); self.assertEqual((self.said[-1], self.fetched, os.listdir(self.tmp.name + "/repository.elementumorg")), ({"step": "done"}, [1], ["addon.xml"]))

    def test_second_request_tells_where_the_first_one_is(self):
        n = object.__new__(nav.Nav); n.send = mock.Mock(); n.inst = mock.Mock(); n.goal = None; n.tell_install(step="kodi"); n.command({"install": "elementum"}); self.assertEqual(n.send.mock_calls, [mock.call(elem={"step": "kodi"})] * 2)

    def test_question_of_another_add_on_is_left_alone(self):
        self.ready_at = 99; self.has["repository.elementumorg"] = True; end = self.clock + 400
        def ask(cmd):
            if cmd.startswith("InstallAddon"): self.dlg, self.body = self.m.CONFIRM, "Would you like to enable this add-on?\nElementumOrg repository"
            self.assertFalse(cmd.startswith("SendClick"))
        xbmc.executebuiltin.side_effect = ask; self.i.run(); self.assertEqual(self.said[-1], {"err": "kodi"}); self.assertLess(self.clock, end)

    def test_reasons(self):
        for change, err in (({"playing": True}, "playing"), ({"dlg": 10101}, "dialog"), ({"up": False}, "busy"), ({"refuse": True}, "kodi"), ({"gone": True}, "closed")):
            with self.subTest(err):
                keep = {k: getattr(self, k) for k in change}; self.has = {}; self.said.clear(); self.asks = 0; vars(self).update(change); self.i.run(); vars(self).update(keep); self.dlg = self.m.NONE; self.assertEqual(self.said[-1], {"err": err})

    def test_only_turns_on_what_is_already_there(self): self.has["plugin.video.elementum"] = False; self.i.run(); self.assertEqual((self.said, self.asks), ([{"step": "start"}, {"step": "done"}], 0)); self.assertTrue(self.has["plugin.video.elementum"])

    def test_strange_file_leaves_nothing_behind(self):
        for name, text in (("../x", ""), ("repository.elementumorg/../../x", ""), ("other/addon.xml", ""), ("repository.elementumorg/addon.xml", '<addon id="other">')):
            with self.subTest(name), self.assertRaises(self.m.Stop): self.m.unpack(self.zip(name, text), self.tmp.name)
        with self.assertRaises(zipfile.BadZipFile): self.m.unpack(b"<html>", self.tmp.name)
        self.assertEqual(os.listdir(self.tmp.name), [])


def strings(lang):
    po = (ADDON / f"resources/language/resource.language.{lang}/strings.po").read_text(encoding="utf-8")
    return {int(i): b or a for i, a, b in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"\nmsgstr "(.*)"', po)}


class StringsTest(unittest.TestCase):
    LANGS = {x: strings(x) for x in ("en_gb", "pt_br")}

    def test_every_text_exists_in_both_languages_with_the_same_fields(self):
        en, pt = self.LANGS.values(); self.assertEqual(en.keys(), pt.keys()); fields = lambda t: re.findall(r"%[sd]", t)
        for i in en: self.assertEqual(fields(en[i]), fields(pt[i]), i)
        code = "".join(p.read_text(encoding="utf-8") for p in (*ADDON.glob("*.py"), ADDON / "resources/settings.xml")); self.assertEqual({int(x) for x in re.findall(r"\b32[01]\d\d\b", code)}, set(en))

    def test_app_reads_the_search_in_any_language(self):
        for t in self.LANGS.values():
            with tempfile.NamedTemporaryFile("w") as log, mock.patch.object(sources, "tr", t.get):
                log.write("[script.elementum.burst] Burstin' with a, b, c, d, e\n[script.elementum.burst] [x] >>  a returned  1 results in\n"); log.flush()
                h = sources.Search(log.name); h.poll(); pct, lines = h.text(); out = kodinav.progress("\n".join(lines), pct)
            self.assertEqual((out["pct"], out["label"], out["det"], out["note"]), (20, t[32044], (t[32050] % (1, 5)).split(" - ")[1], t[32051] % 1 + "\n" + t[32055] % ("b, c, d", 1)))

    def test_search_of_elementum_itself_is_followed_too(self):
        own = "2027-01-01 03:33:20.455 T:1 warning <general>: [plugin.video.elementum] INFO  burst        \u25b6 %s  \x1b[0m%s\n"; names = [{"id": "aa", "name": "Site A"}, {"id": "bb", "name": "Site B"}]; t = self.LANGS["en_gb"]
        with tempfile.NamedTemporaryFile("w") as log, mock.patch.object(sources, "tr", t.get), mock.patch.object(sources.threading, "Thread", lambda target, daemon: mock.Mock(start=target)):
            add = lambda *lines: (log.writelines(lines), log.flush(), h.poll()); h = sources.Search(log.name, lambda: names)
            add(own % ("Search", "Searching episode with aa, bb")); self.assertEqual((h.on, h.text()[0]), (True, 0))
            add(own % ("func1", "[aa] returned 7 results in 0.4 seconds")); self.assertEqual(h.text()[0], 50); self.assertIn("Site B", h.text()[1][-1])
            add(own % ("func1", "[bb] returned 2 results in 0.9 seconds")); self.assertFalse(h.on); self.assertEqual(h.found, 9)
            add(own % ("Search", "Searching movie with aa, bb"), own % ("func1", "[aa] returned 3 results in 1.0 seconds"), own % ("Search", "Search timed out after 30.0 seconds, some providers were too slow")); self.assertEqual((h.on, h.found), (False, 3))
            burst = "[script.elementum.burst] Burstin' with Site A\n"; add(own % ("Search", "Searching movie with aa"), burst, own % ("func1", "[aa] returned 3 results in 1.0 seconds")); self.assertTrue(h.on); self.assertEqual(len(h.names), 2)

    def test_names_follow_the_language_of_kodi(self):
        for t in self.LANGS.values():
            with mock.patch.object(trail, "tr", t.get), mock.patch.object(nav, "tr", t.get):
                self.assertEqual([n for _k, n in trail.Trail(lambda k: []).find("show/7/season/2", "X")], [t[32042], "X", t[32041] % 2]); self.assertEqual(nav.countries("USA / Brazil / Peru"), "%s, %s, Peru" % (t[32070], t[32072]))


class RecentTest(Base):
    V = {"id": "a" * 16, "title": "A", "sub": "", "art": "", "hash": "", "play": FILE}

    def ids(self): return [(e["id"], e["pos"]) for e in service.recent.Recent(self.s.recent.path).items]

    def test_point_is_kept_and_leaves_the_list_at_the_end(self):
        self.on_tv(); self.s.video = dict(self.V); self.s.s.update(pos=900, dur=6000); self.s.finish(); self.assertEqual(self.ids(), [("a" * 16, 900)])
        r = self.s.recent; r.note(self.V, 60, 6000); self.assertEqual(self.ids()[0][1], 900); r.note(self.V, 5600, 6000); self.assertEqual(self.ids(), [])
        r.note(self.V, 900, 6000); r.note(self.V, 300, 6000, end=True); self.assertEqual(self.ids(), []); r.note(self.V, 200, 250); self.assertEqual(self.ids(), [])

    def test_last_seen_comes_first_and_the_list_has_a_limit(self):
        for n in range(25): self.s.recent.note(dict(self.V, id=str(n)), 500, 6000)
        self.s.recent.note(dict(self.V, id="10"), 700, 6000); self.assertEqual(self.ids()[0], ("10", 700)); self.assertEqual(len(self.ids()), 20)

    def test_video_in_kodi_is_kept_too(self):
        self.s.video = dict(self.V); self.s.pl.isPlayingVideo.return_value = True; self.s.pl.getTime.return_value = 500.0; self.s.pl.getTotalTime.return_value = 6000.0; self.s.step(); self.assertEqual(self.ids(), [("a" * 16, 500)])
        self.s.pl.getTime.return_value = 510.0; self.s.video_t = 0; self.s.step(); self.assertEqual(self.ids()[0][1], 500); self.s.pl.q = [("stopped",)]; self.s.video_t = 0; self.s.step(); self.assertEqual(self.ids()[0][1], 510)

    def test_opens_at_the_point(self):
        self.s.pl.isPlayingVideo.return_value = False; f = Path(self.s.recent.path).parent / "v.mkv"; f.parent.mkdir(exist_ok=True); f.write_text("x"); self.s.mon.abortRequested.return_value = False; self.s.recent.note(dict(self.V, play=str(f)), 900, 6000); said = []; self.s.go_on("a" * 16, said.append); self.assertEqual(said, [])
        self.s.media_path = lambda: str(f); self.s.pl.isPlayingVideo.return_value = True; self.s.pl.getTotalTime.return_value = 6000.0; self.s.av(); self.assertEqual(self.sent("play")[0]["pos"], 900)

    def test_point_is_not_used_by_another_video(self): 
        P = "http://127.0.0.1:65220/files/Pack/"; e = dict(self.V, hash="h1", file="E1.mkv", pos=900, dur=6000); self.s.plugin_file = lambda: "plugin://x"
        def at(total, path, e=e): self.s.want = (e, time.time()); return self.s.start_at(0, total, path)
        self.assertEqual([at(6000, P + "E1.mkv"), at(6010, P + "E2.mkv"), at(0, P + "E2.mkv"), at(3000, P + "E1.mkv"), at(0, "http://live/x")], [900, 0, 0, 0, 0]); self.assertIsNone(self.s.want)
        o = dict(e, hash="", play="plugin://x"); self.assertEqual([at(6000, HTTP, o), at(6000, HTTP, dict(o, play="plugin://y"))], [900, 0])

    def test_opens_at_the_point_in_kodi_when_the_tv_is_away(self):
        self.hello = False; self.s.want = (dict(self.V, play=HTTP, pos=900, dur=6000), time.time()); self.s.plugin_file = lambda: ""; self.s.media_path = lambda: HTTP; self.s.pl.isPlayingVideo.return_value = True; self.s.pl.getTotalTime.return_value = 6000.0; self.s.av(); self.s.pl.seekTime.assert_called_once_with(900)

    def test_nothing_opens_over_another_video_or_without_the_file(self):
        self.s.recent.note(self.V, 900, 6000); said = []; self.s.pl.isPlayingVideo.return_value = True; self.s.go_on("a" * 16, said.append); self.s.pl.isPlayingVideo.return_value = False; self.s.go_on("a" * 16, said.append); self.assertEqual(said, ["32104", "32106"]); self.assertIsNone(self.s.want)

    def test_turning_off_writes_the_point_still_in_memory(self):
        r = self.s.recent; r.note(self.V, 500, 6000); r.note(self.V, 525, 6000); self.assertEqual(self.ids()[0][1], 500); self.s.pl.isPlayingVideo.return_value = False; self.s.mon.waitForAbort.return_value = True
        with mock.patch.object(service.nav, "Nav"): self.s.run()
        self.assertEqual(self.ids()[0][1], 525)

    def test_plugin_opens_without_waiting(self):
        self.s.pl.isPlayingVideo.return_value = False; self.s.mon.abortRequested.return_value = False; self.s.recent.note(dict(self.V, play='plugin://x/a,"b"'), 900, 6000); self.s.go_on("a" * 16, print)
        xbmc.executebuiltin.assert_called_with('PlayMedia("plugin://x/a,\\"b\\"",noresume)')

    def test_opens_a_torrent_of_the_list(self):
        self.s.pl.isPlayingVideo.return_value = False; self.s.mon.abortRequested.return_value = False; said = []; P = "plugin://plugin.video.elementum/play/x?resume=h1"
        for to in (P, "", "plugin://other/x"):
            with mock.patch.object(service.recent, "opener", return_value=to): self.s.open_torrent("h1", said.append)
        xbmc.executebuiltin.assert_called_once_with('PlayMedia("%s")' % P); self.assertEqual(said, ["32105", "32105"]); self.s.recent.note(dict(self.V, hash="h1"), 900, 6000)
        with mock.patch.object(self.s, "go_on") as g: self.s.open_torrent("h1", print); g.assert_called_once_with(self.V["id"], print)

    def test_elementum_address(self):
        P = "http://127.0.0.1:65220/files/Pack/E%201.mkv"; got = {"/torrents/list": [{"id": "h1", "name": "Pack"}], "/torrents/": {"items": [{"path": "plugin://e/play/x?resume=h1&type=movie"}]}}
        h, play = service.recent.source(P, got.get); self.assertEqual((h, play), ("h1", "plugin://e/play/x?resume=h1&type=movie")); e = {"hash": h, "play": play}
        self.assertEqual(service.recent.address(e, got.get), play + "&doresume=false"); self.assertIn("history?infohash=h1", service.recent.address(e, {"/torrents/list": []}.get)); self.assertIsNone(service.recent.source(P.replace("Pack", "Other"), got.get))

    def test_plugin_without_a_title_uses_the_name_of_the_file(self):
        P, F = "plugin://plugin.video.elementum/play/?resume=h1", "http://127.0.0.1:65220/files/Pack/Coyote.Vs..Acme.2026.2160p.x265-%5BYTS%5D.mkv"
        for title, address, path, want in (("play", P, F, "Coyote Vs Acme (2026)"), ("Play", P, F, "Play"), ("play", "/play.mkv", "/films/play.mkv", "play"), ("Coyote", P, F, "Coyote"), ("", P, "http://x/a/A.Show.S01E02.1080p.mkv", "A Show S01E02")):
            xbmc.getInfoLabel.side_effect = {"VideoPlayer.Title": title, "Player.Title": title, "Player.FilenameAndPath": address}.get; self.addCleanup(setattr, xbmc.getInfoLabel, "side_effect", None); self.assertEqual(service.Service.name_of("VideoPlayer.Title", path), want)
        xbmc.getInfoLabel.side_effect = lambda k: {"VideoPlayer.Title": "play", "Player.Title": "play", "Player.FilenameAndPath": P}.get(k, ""); self.s.name_of = service.Service.name_of; self.s.pl.getPlayingFile.return_value = F; self.s.pl.getTotalTime.return_value = 6000.0; self.s.playing_file = lambda: F
        n = nav.Nav.__new__(nav.Nav); n.svc = self.s; n.down = mock.Mock(); self.assertEqual(n.play()["title"], "Coyote Vs Acme (2026)")
        with mock.patch.object(service.recent, "source", return_value=("h1", P)), mock.patch.object(service.threading, "Thread", lambda target, daemon: types.SimpleNamespace(start=target)): self.s.meet(F)
        self.assertEqual((self.s.video["title"], self.s.video["guess"]), ("Coyote Vs Acme (2026)", True))

    def test_list_keeps_the_better_title_and_repairs_the_old_ones(self):
        r = self.s.recent; r.note(dict(self.V, title="Coyote", sub="2026", art="x"), 500, 6000); r.note(dict(self.V, title="File", guess=True), 700, 6000); e = r.get(self.V["id"]); self.assertEqual((e["title"], e["sub"], e["art"], e["pos"]), ("Coyote", "2026", "x", 700))
        r.note(dict(self.V, title="New"), 800, 6000); self.assertEqual(r.get(self.V["id"])["title"], "New")
        r.items = [dict(self.V, title="play", file="A.Film.2026.1080p.mkv", play="plugin://e/play/?resume=h", pos=1, dur=2)]; r._save(); self.assertEqual(service.recent.Recent(r.path).items[0]["title"], "A Film (2026)")

    def test_release_names_become_titles(self):
        for a, b in (("Coyote.Vs..Acme.2026.2160p.4K.BluRay.x265.10bit.AAC5.1-[YTS.GG - YTS.BZ]", "Coyote Vs Acme (2026)"), ("Send Help (2026) [2160p] [4K]", "Send Help (2026)"), ("2001 A Space Odyssey 1968 1080p", "2001 A Space Odyssey (1968)"), ("Holiday 2024 beach", "Holiday 2024 beach"), ("1917", "1917"), ("Blade.Runner.2049.2017.1080p.x264", "Blade Runner 2049 (2017)")): self.assertEqual(service.recent.tidy(a), b)

    def test_turning_off_saves_first_and_leaves_the_panel_to_kodi(self):
        self.on_tv(); self.s.video = dict(self.V); self.s.s.update(pos=900, dur=6000); p = self.s.panel; self.s.link.tell = mock.Mock(); self.s.mon.waitForAbort.return_value = True
        with mock.patch.object(service.nav, "Nav") as n: self.s.run()
        n.return_value.close.assert_called_once()
        p.close.assert_not_called(); xbmc.executebuiltin.assert_called_with("Dialog.Close(all,true)"); self.assertEqual(self.ids(), [("a" * 16, 900)]); self.s.link.tell.assert_called_once_with(do="stop", sess=1)


if __name__ == "__main__": unittest.main()
