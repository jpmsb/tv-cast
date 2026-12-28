"""Global shortcuts, typing on the TV keyboard and the Kodi tab, without the desktop bus, the TV or Kodi."""
import os, sys, threading, time, types, unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication
import gshort, kodiwidget, ytkb

app = QApplication.instance() or QApplication([])


class Loop:
    def __init__(self): self.end = threading.Event()
    def run(self): self.end.clear(); self.end.wait(5)
    def quit(self): self.end.set()


class ShortcutsTest(unittest.TestCase):
    def setUp(self):
        self.bus = mock.Mock(); self.bus.get_unique_name.return_value = ":1.2"; self.portal = mock.Mock(); self.gate = threading.Event(); self.gate.set(); self.idle = []; self.asked = threading.Event()
        dbus = mock.MagicMock(); dbus.SessionBus.side_effect = lambda **k: (self.asked.set(), self.gate.wait(3), self.bus)[2]; dbus.Interface.return_value = self.portal
        self.glib = types.SimpleNamespace(MainLoop=Loop, idle_add=lambda f: self.idle.append(f), timeout_add=self.repeat)
        repo = types.SimpleNamespace(GLib=self.glib)
        p = mock.patch.dict(sys.modules, {"dbus": dbus, "dbus.mainloop": mock.MagicMock(), "dbus.mainloop.glib": mock.MagicMock(), "gi": types.SimpleNamespace(repository=repo), "gi.repository": repo}); p.start(); self.addCleanup(p.stop)
        self.used = []; self.g = gshort.GlobalShortcuts([("mute", "Mute", "")], self.used.append); self.before = set(threading.enumerate())

    def repeat(self, ms, f):
        def run():
            while True:
                time.sleep(ms / 1000)
                if not f(): return
        threading.Thread(target=run, daemon=True, name="timer").start()

    def alive(self): return [t for t in threading.enumerate() if t not in self.before]

    def ended(self):
        end = time.time() + 2
        while self.alive() and time.time() < end: time.sleep(.02)
        return not self.alive()

    def closed(self): return [c for c in self.bus.call_async.mock_calls if "Close" in c.args]

    def test_stop_while_connecting(self):
        self.gate.clear(); self.g.start(); self.asked.wait(2); self.g.stop(); self.gate.set(); self.assertTrue(self.ended()); self.assertEqual(self.idle, [])

    def test_stop_just_before_the_loop_runs(self):
        go = threading.Event(); real = Loop.run

        def late(loop): go.wait(2); real(loop)
        with mock.patch.object(Loop, "run", late):
            self.g.start()
            while not self.idle: time.sleep(.01)
            self.g.stop(); go.set(); self.assertTrue(self.ended())

    def test_session_that_arrives_after_stop_is_closed(self):
        self.g.start()
        while not self.idle: time.sleep(.01)
        self.g.stop(); self.idle[0](); self.portal.CreateSession.assert_not_called()
        self.g._on_resp("CreateSession", 0, {"session_handle": "/s"}); self.assertEqual(len(self.closed()), 1); self.portal.BindShortcuts.assert_not_called()

    def test_works_while_on_and_not_after(self):
        self.g.start()
        while not self.idle: time.sleep(.01)
        self.idle[0](); self.portal.CreateSession.assert_called_once(); self.g._on_resp("CreateSession", 0, {"session_handle": "/s"}); self.portal.BindShortcuts.assert_called_once()
        self.g._activated("/s", "mute", 0, {}); self.assertEqual(self.used, ["mute"]); self.g.stop(); self.assertEqual(len(self.closed()), 1); self.g._activated("/s", "mute", 0, {}); self.assertEqual(self.used, ["mute"]); self.assertTrue(self.ended())


class Keyboard:
    """The keyboard that YouTube draws on the TV. It ignores the arrows whose number is in `lost`."""
    def __init__(self, lost=()): self.pos, self.mem, self.layer, self.text, self.lost, self.n, self.keys, self.done = (0, 0), None, "abc", "", lost, 0, [], False

    def button(self, k):
        self.keys.append(k)
        if k == "ENTER":
            if self.pos == ytkb.BACK: self.text = self.text[:-1]
            elif self.pos == ytkb.TOGGLE: self.layer = "sym" if self.layer == "abc" else "abc"
            elif self.pos == ytkb.SPACE: self.text += " "
            elif self.pos == ytkb.SEARCH: self.done = True
            else: self.text += ytkb.LAYERS[self.layer][self.pos[0]][self.pos[1]]
            return
        self.n += 1; r = None if self.n in self.lost else ytkb.step(self.pos, k, self.layer, self.mem)
        if r: self.pos, self.mem = r


class TypingTest(unittest.TestCase):
    def write(self, tv, *a):
        with mock.patch.object(ytkb, "locate", lambda img: tv.pos): return ytkb.Typist(tv, lambda: None, delay=0, settle=0).run(*a)

    def test_text_is_right_even_with_lost_arrows(self):
        for lost in ((), (2,), (3, 4, 9, 17), range(5, 60, 6)):
            tv = Keyboard(lost); tv.text = "XY"; self.assertEqual(self.write(tv, 2, "Café v2 no-go 100% ç€", True), 1); self.assertEqual((tv.text, tv.layer, tv.done), ("CAFE V2 NO-GO 100% C", "abc", True))


class CoverTest(unittest.TestCase):
    def setUp(self):
        self.reads = []; self.image = None; self.now = 1000.0; nav = mock.MagicMock(listeners=[]); nav.art.side_effect = lambda k: "/" + k
        win = mock.Mock(kodi_image=lambda p, h: (self.reads.append(p), self.image)[1]); self.w = kodiwidget.KodiWidget(win, nav); self.addCleanup(self.w.deleteLater)
        p = mock.patch.object(kodiwidget, "time", types.SimpleNamespace(monotonic=lambda: self.now), create=True); p.start(); self.addCleanup(p.stop)

    def load(self):
        self.w._load("cover"); end = time.time() + 2
        while self.w.loading and time.time() < end: app.processEvents(); time.sleep(.005)
        return len(self.reads)

    def test_unreadable_cover_waits_before_another_try(self):
        self.assertEqual([self.load() for _ in range(4)], [1] * 4); self.now += 31; self.image = QImage(20, 30, QImage.Format.Format_RGB32); self.assertEqual(self.load(), 2); self.assertIn("cover", self.w.pix)

    def test_another_screen_tries_at_once(self):
        self.load(); st = {"kind": "focus", "head": "", "title": "t", "path": "", "body": "", "focus": "", "busy": False, "play": None, "dlg": 0, "cur": 0}
        self.w.nav.delta.side_effect = lambda *a: (1, {"msg": (0, ""), "g": 5, "on": True, "app": "on", "items": {}, "st": st}); self.w._pull(); self.assertEqual(self.load(), 2)

    def test_seconds_on_a_button(self):
        st = {"kind": "buttons", "head": "Elementum", "title": "t", "path": "", "body": "Keep?", "focus": "", "busy": False, "play": None, "dlg": 1, "cur": 11}; seen = []
        for t in ("Yes (15 s)", "Yes (14 s)"):
            self.w.nav.delta.side_effect = lambda *a: (1, {"msg": (0, ""), "g": 5, "on": True, "app": "on", "items": {}, "st": {**st, "buttons": [[11, t], [10, "No"]]}}); self.w._pull(); seen.append(([self.w.list.item(i).text() for i in range(self.w.list.count())], id(self.w.list.item(0))))
        self.assertEqual([s[0] for s in seen], [["Yes (15 s)", "No"], ["Yes (14 s)", "No"]]); self.assertEqual(seen[0][1], seen[1][1])


if __name__ == "__main__": unittest.main()
