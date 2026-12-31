"""What plays on the TV as a media player of the desktop, on a bus of its own and without the TV."""
import os, shutil, subprocess, sys, time, types, unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import kodinav, mpris
from gi.repository import Gio, GLib

VIDEO = {"title": "Film", "by": "Kodi", "art": "/tmp/a cover.jpg", "playing": True, "pos": 10.0, "dur": 100.0, "vol": 20, "next": True, "prev": False, "seek": True}


@unittest.skipUnless(shutil.which("dbus-daemon"), "no dbus-daemon")
class BusTest(unittest.TestCase):
    def setUp(self):
        self.d = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True); self.addCleanup(self.d.stdout.close); self.addCleanup(self.d.wait); self.addCleanup(self.d.terminate)
        addr = self.d.stdout.readline().strip(); F = Gio.DBusConnectionFlags; self.c = Gio.DBusConnection.new_for_address_sync(addr, F.AUTHENTICATION_CLIENT | F.MESSAGE_BUS_CONNECTION, None, None); self.c.set_exit_on_close(False); self.addCleanup(self.c.close_sync, None)
        self.asked = []
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": addr}): self.m = mpris.Mpris(lambda *a: self.asked.append(a)); self.m.start(); self.until(lambda: self.m.ctx)
        self.addCleanup(self.m.stop); self.got = []
        self.c.signal_subscribe(None, None, None, mpris.PATH, None, 0, lambda c, s, p, i, n, v: self.got.append((n, v.unpack())))

    def until(self, f, wait=5):
        end = time.monotonic() + wait
        while not (r := f()) and time.monotonic() < end: GLib.MainContext.default().iteration(False); time.sleep(.005)
        self.assertTrue(r); return r

    def call(self, dest, path, iface, method, v=None): return self.c.call_sync(dest, path, iface, method, v, None, 0, 3000, None).unpack()
    def there(self): return self.call("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", (mpris.NAME,)))[0]
    def play(self, method, v=None): return self.call(mpris.NAME, mpris.PATH, mpris.PLAYER, method, v)
    def get(self, name, iface=mpris.PLAYER): return self.call(mpris.NAME, mpris.PATH, mpris.PROPS, "Get", GLib.Variant("(ss)", (iface, name)))[0]

    def test_it_is_on_the_bus_only_while_something_plays(self):
        self.assertFalse(self.there()); self.m.show(dict(VIDEO)); self.until(self.there); self.m.show(None); self.until(lambda: not self.there()); self.m.show(dict(VIDEO)); self.until(self.there); self.m.stop(); self.until(lambda: not self.there())

    def test_what_the_desktop_reads(self):
        self.m.show(dict(VIDEO)); self.until(self.there); m = self.get("Metadata"); self.assertEqual((m["xesam:title"], m["xesam:artist"], m["mpris:length"], m["mpris:artUrl"]), ("Film", ["Kodi"], 100_000_000, "file:///tmp/a%20cover.jpg"))
        every = self.call(mpris.NAME, mpris.PATH, mpris.PROPS, "GetAll", GLib.Variant("(s)", (mpris.PLAYER,)))[0]
        self.assertEqual([every[k] for k in ("PlaybackStatus", "Volume", "CanGoNext", "CanGoPrevious", "CanSeek", "CanPlay", "CanPause", "CanControl", "Rate")], ["Playing", .2, True, False, True, True, True, True, 1.0])
        self.assertGreaterEqual(self.get("Position"), 10_000_000); self.assertEqual([self.get(k, mpris.ROOT) for k in ("Identity", "DesktopEntry", "CanRaise", "CanQuit")], ["TV Cast", "local.tvcast", True, False])

    def test_only_what_changed_is_told(self):
        self.m.show(dict(VIDEO)); self.until(self.there); self.m.show({**VIDEO, "pos": 10.5}); self.m.show({**VIDEO, "playing": False, "pos": 11.0}); self.until(lambda: self.got); self.assertEqual(self.got, [("PropertiesChanged", (mpris.PLAYER, {"PlaybackStatus": "Paused"}, []))])
        first = self.get("Metadata")["mpris:trackid"]; self.got.clear(); self.m.show({**VIDEO, "playing": False, "pos": 60.0}); self.until(lambda: self.got); self.assertEqual(self.got, [("Seeked", (60_000_000,))])
        self.m.show({**VIDEO, "title": "Other", "pos": 0.0}); self.until(lambda: self.get("Metadata")["mpris:trackid"] != first)

    def test_a_name_that_is_not_valid_text_does_not_end_it(self):
        self.m.show(dict(VIDEO)); self.until(self.there); self.m.show({**VIDEO, "title": "Caf\udce9", "art": "not/absolute\udce9.jpg"}); self.until(lambda: self.get("Metadata")["xesam:title"] == "Caf?"); self.assertTrue(self.m.th.is_alive())
        with mock.patch.object(self.m, "_props", side_effect=ValueError): self.m.show({**VIDEO, "vol": 1}); time.sleep(.1)
        self.m.show(None); self.until(lambda: not self.there())

    def test_a_name_in_use_is_asked_again(self):
        ask = lambda m: self.call("org.freedesktop.DBus", "/", "org.freedesktop.DBus", m, GLib.Variant("(su)", (mpris.NAME, 4)) if m == "RequestName" else GLib.Variant("(s)", (mpris.NAME,)))
        ask("RequestName"); self.m.show(dict(VIDEO)); time.sleep(.2); self.assertFalse(self.m.owned); ask("ReleaseName"); self.m.show(dict(VIDEO)); self.until(lambda: self.m.owned)

    def test_an_app_has_no_position(self):
        app = {**VIDEO, "pos": 0.0, "dur": 0.0, "seek": False}; self.m.show(app); self.until(self.there); self.m.at -= 60; self.assertEqual(self.get("Position"), 0); self.m.show(dict(app)); self.m.show({**app, "playing": False}); self.until(lambda: self.got); self.assertEqual([n for n, _ in self.got], ["PropertiesChanged"])

    def test_what_other_programs_ask(self):
        self.m.show(dict(VIDEO)); self.until(self.there); t = self.get("Metadata")["mpris:trackid"]
        for a in (("PlayPause",), ("Play",), ("Pause",), ("Stop",), ("Next",), ("Previous",), ("SetPosition", GLib.Variant("(ox)", (t, 50_000_000))), ("SetPosition", GLib.Variant("(ox)", ("/old", 60_000_000))), ("SetPosition", GLib.Variant("(ox)", (t, 500_000_000)))): self.play(*a)
        self.call(mpris.NAME, mpris.PATH, mpris.PROPS, "Set", GLib.Variant("(ssv)", (mpris.PLAYER, "Volume", GLib.Variant("d", 3.0)))); self.call(mpris.NAME, mpris.PATH, mpris.ROOT, "Raise")
        self.until(lambda: len(self.asked) > 7); self.assertEqual(self.asked, [("pause", None), ("play", None), ("pause", None), ("stop", None), ("next", None), ("seek", 50.0), ("volume", 100), ("raise", None)])
        self.asked.clear(); self.play("Seek", GLib.Variant("(x)", (-60_000_000,))); self.play("Seek", GLib.Variant("(x)", (900_000_000,))); self.until(lambda: len(self.asked) > 1); self.assertEqual(self.asked, [("seek", 0.0), ("next", None)])


class WithoutBusTest(unittest.TestCase):
    def test_a_desktop_without_the_bus_goes_on(self):
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/none"}): m = mpris.Mpris(mock.Mock()); m.start(); m.th.join(5)
        self.assertFalse(m.th.is_alive()); m.show(dict(VIDEO)); m.stop()


class WindowTest(unittest.TestCase):
    """What the window says that plays, and what it does with each request."""
    @classmethod
    def setUpClass(cls):
        import tvcast_qt
        cls.qt = tvcast_qt

    def setUp(self):
        q = self.qt; self.st = {"active": False, "kind": "", "title": "", "origin": "", "state": "IDLE", "pos": 0.0, "dur": 0.0, "has_next": False, "has_prev": False}; self.held = False
        kind = lambda i: {"home": "home", "hdmi1": "hdmi", "airplay": "airplay"}.get(i, "app")
        w = self.w = types.SimpleNamespace(tv=object(), state="ok", fg={"id": "s", "title": "Stream"}, casting=lambda: False, wake=types.SimpleNamespace(standby=lambda: False), brand=types.SimpleNamespace(kind=kind), vol=types.SimpleNamespace(value=lambda: 30), _icons={"s": "/i.png"},
            player=types.SimpleNamespace(st=self.st, state=lambda: dict(self.st), held=lambda: self.held), phone=mock.Mock(), ask_tv=mock.Mock(), set_volume=mock.Mock(), show_front=mock.Mock(), say_toast=mock.Mock(), mpris=mock.Mock(), _web_changed=mock.Mock(), _tv_app={"id": "", "play": "", "air": "", "t": 0.0, "hold": 0.0})
        self.w.player.paused_at = None
        for n in ("_tv_there", "_left_video", "_own_video", "_mpris_app", "_mpris_told", "now_playing", "_mpris_show", "_mpris_do"): setattr(w, n, types.MethodType(getattr(q.Win, n), w))
        w.phone.kodi_cover.return_value = ""
        for n, f in (("bg", lambda f, *a: f(*a)), ("ui", lambda f, *a: f(*a))): p = mock.patch.object(q, n, f); p.start(); self.addCleanup(p.stop)

    def told(self, play, app="s", air=""): self.w._mpris_told({"app": app, "play": play, "air": air})

    def test_an_app_shows_while_the_tv_says_that_it_plays(self):
        self.assertIsNone(self.w.now_playing()); self.told("playing"); n = self.w.now_playing(); self.assertEqual((n["title"], n["playing"], n["art"], n["vol"], n["seek"], n["dur"]), ("Stream", True, "/i.png", 30, False, 0.0))
        self.told(""); self.assertTrue(self.w.now_playing()); self.w._tv_app["t"] -= 20; self.told(""); self.assertIsNone(self.w.now_playing())
        self.told("paused"); self.assertFalse(self.w.now_playing()["playing"])
        for app in ("home", "hdmi1", "other"): self.w.fg = {"id": app, "title": app}; self.assertIsNone(self.w.now_playing(), app)

    def test_a_mirrored_screen_is_not_a_video(self):
        self.w.fg = {"id": "airplay", "title": "AirPlay"}; [(self.told("playing", "airplay", x), self.assertIsNone(self.w.now_playing(), x)) for x in ("", "screen")]; self.told("playing", "airplay", "video"); self.assertEqual(self.w.now_playing()["title"], "Video via AirPlay")

    def test_the_video_of_this_computer_comes_first(self):
        self.told("playing"); self.st.update(active=True, kind="video", title="Film", origin="Kodi", state="PAUSED", pos=5.0, dur=60.0, has_next=True); n = self.w.now_playing()
        self.assertEqual((n["title"], n["by"], n["playing"], n["pos"], n["dur"], n["next"], n["prev"], n["seek"]), ("Film", "Kodi", False, 5.0, 60.0, True, False, True))
        self.w.phone.play_action.return_value = {"ok": False, "error": "no"}; self.w._mpris_do("seek", 9.0); self.w.phone.play_action.assert_called_once_with({"do": "playctl", "cmd": "seek", "pos": 9.0}); self.w.say_toast.assert_called_once_with("no"); self.w.ask_tv.assert_not_called()
        self.held = True; self.assertIsNone(self.w.now_playing()); self.held = False; self.st["kind"] = "image"; self.assertIsNone(self.w.now_playing())

    def test_nothing_shows_without_the_tv(self):
        self.st.update(active=True, kind="video", title="Film", state="PAUSED", dur=60.0); self.assertTrue(self.w.now_playing()); self.w.phone.kodi_cover.assert_not_called(); self.w.state = "err"; self.assertIsNone(self.w.now_playing()); self.w.state = "ok"; self.w.wake.standby = lambda: True; self.assertIsNone(self.w.now_playing())

    def test_a_video_stopped_by_the_pause_gives_way_to_an_app(self):
        self.st.update(active=True, kind="video", title="Film", state="PAUSED", dur=60.0); self.w.player.paused_at = 5.0; self.assertEqual(self.w.now_playing()["title"], "Film"); self.told("playing"); self.assertEqual(self.w.now_playing()["title"], "Stream"); self.w._mpris_do("pause", None); self.w.ask_tv.assert_called_once_with("media", "pause"); self.w.phone.play_action.assert_not_called()

    def test_what_the_app_did_before_is_forgotten(self):
        self.told("playing"); self.w.fg = {"id": "home", "title": ""}; self.w._mpris_show(); self.w.fg = {"id": "s", "title": "Stream"}; self.w._mpris_show(); self.assertIsNone(self.w.mpris.show.call_args.args[0])
        self.told("playing"); self.w._mpris_do("stop", None); self.told("playing"); self.assertIsNone(self.w.now_playing())

    def test_requests_reach_the_app_of_the_tv(self):
        self.told("playing")
        for what in ("pause", "play", "next", "prev", "stop", "seek"): self.w._mpris_do(what, None)
        self.assertEqual([c.args for c in self.w.ask_tv.call_args_list], [("media", x) for x in ("pause", "play", "fastForward", "rewind", "stop")])
        self.w._mpris_do("pause", None); self.told("playing"); self.assertFalse(self.w.now_playing()["playing"])          # an old answer of the TV does not undo the command
        self.w.ask_tv.reset_mock(); self.w.fg = {"id": "home", "title": ""}; self.w._mpris_do("play", None); self.w.ask_tv.assert_not_called(); self.w._mpris_do("volume", 40); self.w.set_volume.assert_called_once_with(40)
        self.w.tv = None; self.w._mpris_do("volume", 50); self.w._mpris_do("raise", None); self.w.set_volume.assert_called_once(); self.w.show_front.assert_called_once()


class CoverTest(unittest.TestCase):
    def test_cover_of_what_plays(self):
        n = kodinav.NavHub(); n.arts = {"a": "/a.jpg", "b": "/b.jpg", "c": "?"}; n.st = {"play": {"title": "The Film"}}; n.last = ["The Film", "", "a", 0, {"t": "movie"}]; n.recent = [["i", "Series", "", "b", 0, 0], ["i", "Late", "", "c", 0, 0]]
        self.assertEqual([n.cover(t) for t in ("The Film", "Series 1x02", "Series - S01E02", "Series Two", "Late", "Else")], ["/a.jpg", "/b.jpg", "/b.jpg", "", "", ""])


if __name__ == "__main__": unittest.main()
