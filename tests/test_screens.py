"""How the screens of the computer are arranged. The system is a stand-in that understands the settings of kscreen-doctor."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import copy, json, socketserver, sys, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import koditv, pcscreen as ps

TV, PC = "HDMI-A-1", "eDP-1"


def out(name, w, h, x, y, order, scale=1, on=True): return {"name": name, "id": abs(hash(name)), "replicationSource": 0, "enabled": on, "connected": True, "priority": order, "pos": {"x": x, "y": y}, "size": {"width": w, "height": h}, "scale": scale, "rotation": 1, "currentModeId": "1", "modes": [{"id": "1", "size": {"width": w, "height": h}}]}


def desk(*more): return {o["name"]: o for o in (out(TV, 1920, 1080, 0, 0, 1, 1.35), out(PC, 1366, 768, 1423, 32, 2), *more)}


class System:
    """Applies the settings to `outs`, or ignores them when `deaf`."""
    def __init__(self, outs): self.outs = outs; self.deaf = False; self.calls = 0
    def read(self): return copy.deepcopy(self.outs)
    def apply(self, args):
        self.calls += 1
        if any(a.split(".")[0] not in self.outs for a in args): return False          # as the real one, it does nothing if one is unknown
        for a in [] if self.deaf else args:
            n, k, *v = a.split(".", 2); o = self.outs[n]
            if k in ("enable", "disable"): o["enabled"] = k == "enable"
            elif k == "mirror": o["replicationSource"] = 0 if v[0] == "none" else self.outs[v[0]]["id"]
            elif k == "scale": o["scale"] = float(v[0])
            elif k == "position": o["pos"] = dict(zip("xy", map(int, v[0].split(","))))
            elif k == "priority":
                for x in self.outs.values(): x["priority"] = 2 if x["priority"] == int(v[0]) else x["priority"]
                o["priority"] = int(v[0])
        return True


class LayoutTest(unittest.TestCase):
    def test_reading(self):
        d = ps.layout(desk(), TV); self.assertEqual([d[k] for k in ps.CHOICES], ["both", "left", "tv", "normal"]); self.assertEqual(d["rects"], {"tv": (0, 0, 1423, 800), "pc": (1423, 32, 1366, 768)})
        o = desk(); o[PC]["enabled"] = False; self.assertEqual([ps.layout(o, TV)[k] for k in ps.CHOICES], ["tv", "", "", "normal"]); o = desk(); o[TV]["enabled"] = False; self.assertEqual(ps.layout(o, TV)["use"], "pc")
        o = desk(); o[TV]["scale"] = 1.2; self.assertEqual(ps.layout(o, TV)["size"], ""); o[TV]["rotation"] = 2; self.assertEqual(ps.area(o[TV])[2:], (900, 1600)); o = desk(); o[PC]["pos"] = {"x": 0, "y": 0}; self.assertEqual(ps.layout(o, TV)["side"], "", "one over the other")

    def test_every_choice_takes_effect_and_starts_at_zero(self):
        third = out("DP-1", 1920, 1080, 2789, 0, 3)
        for more in ((), (third,), (out("Virtual-x", 1280, 720, 5000, 0, 4),)):
            for what, values in ps.CHOICES.items():
                for v in values:
                    with self.subTest(what, value=v, more=len(more)):
                        s = System(desk(*copy.deepcopy(more))); n = ps.layout(s.outs, TV); w = {**n, what: v}; s.apply(ps.plan(s.outs, TV, w["use"], w["side"], w["main"], v if what == "size" else "")); r = ps.layout(s.outs, TV); self.assertEqual(r[what], v); on = [ps.area(o) for o in s.outs.values() if o["enabled"] and not o["name"].startswith("Virtual-")]
                        self.assertEqual(ps.around(on)[:2], (0, 0)); self.assertFalse(any(a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3] for i, a in enumerate(on) for b in on[:i]), "one over the other")
                        if what == "side": self.assertEqual((r["main"], r["size"]), ("tv", "normal"))

    def test_restore(self):
        s = System(desk()); was = s.read(); s.apply(ps.plan(s.outs, TV, "tv", "left", "tv", "large")); self.assertNotEqual(s.outs, was); s.apply(ps.restore(was, s.outs)); self.assertEqual(s.outs, was)
        s.apply(ps.plan(s.outs, TV, "same", "left", "tv", "")); self.assertEqual(s.outs[PC]["replicationSource"], s.outs[TV]["id"]); s.apply(ps.restore(was, s.outs)); self.assertEqual(s.outs, was); self.assertFalse(any("mirror" in x for x in ps.restore(was, was)), "an older tool may not know it")

    def test_same_picture_chosen_in_the_system(self):
        s = System(desk()); s.apply([f"{TV}.mirror.{PC}"]); was = s.read(); self.assertEqual([ps.layout(s.outs, TV)[k] for k in ("use", "size")], ["same", ""]); s.apply(ps.plan(s.outs, TV, "both", "right", "pc", "")); self.assertEqual([ps.layout(s.outs, TV)[k] for k in ps.CHOICES], ["both", "right", "pc", "normal"]); s.apply(ps.restore(was, s.outs)); self.assertEqual(s.outs[TV]["replicationSource"], s.outs[PC]["id"])
        s.apply(ps.plan(s.outs, TV, "same", "left", "tv", "large")); self.assertEqual([ps.layout(s.outs, TV)[k] for k in ("use", "size")], ["same", "large"])

    def test_sizes_follow_the_lines_of_the_tv(self): self.assertEqual([ps.scale_of(out(TV, w, h, 0, 0, 1), "normal") for w, h in ((1920, 1080), (3840, 2160), (1280, 720))], [1.35, 2.7, 1.0])


class ScreensTest(unittest.TestCase):
    def setUp(self):
        self.sys = System(desk()); self.tv = TV; self.kodi = False; self.told = 0
        for n, f in (("_outputs", self.sys.read), ("apply", self.sys.apply)): self.enterContext(mock.patch.object(ps, n, f))
        def changed(apart): self.told += 1; self.apart = apart
        self.s = ps.Screens(lambda: self.tv, lambda: self.kodi, changed, threading.Lock()); self.addCleanup(self.s._stop); self.was = self.sys.read()

    def test_goes_back_by_itself(self):
        self.s.HOLD = .2; r = self.s.set("side", "above"); self.assertEqual((r["side"], self.s.state()["side"]), ("above", "above")); time.sleep(.4); self.assertEqual(self.sys.outs, self.was); self.assertEqual(self.told, 2); self.assertEqual(self.s.state()["left"], 0)

    def test_keep_and_undo(self):
        self.assertEqual(self.s.set("use", "tv")["left"], 15); self.assertEqual(self.s.keep()["left"], 0); self.s.undo(); self.assertEqual(self.s.state()["use"], "tv"); r = self.s.set("use", "both"); self.assertEqual(r["side"], "left", "comes back to the side it had")
        self.s.keep(); a = self.sys.read(); self.s.set("size", "large"); self.s.set("side", "below"); self.s.undo(); self.assertEqual(self.sys.outs, a, "two changes without an answer go back together")

    def test_same_picture_and_back(self):
        r = self.s.set("use", "same"); self.assertEqual((r["use"], r["size"], r["rects"]), ("same", "normal", {})); self.assertIn("error", self.s.set("side", "above")); self.assertEqual(self.s.set("size", "large")["use"], "same"); self.s.undo(); self.assertEqual(self.sys.outs, self.was)
        for use in ("tv", "pc", "both"):
            self.s.set("use", "same"); self.s.keep(); self.assertEqual(self.s.set("use", use)["use"], use); self.assertFalse(any(o["replicationSource"] for o in self.sys.outs.values())); self.s.keep()
        self.assertEqual({k: self.sys.outs[k] for k in self.was}, self.was); self.s.set("use", "tv"); self.s.keep(); self.assertEqual(self.s.set("use", "same")["use"], "same"); self.assertTrue(self.sys.outs[PC]["enabled"])

    def test_tells_when_the_screens_part(self):
        said = []
        for go in (lambda: self.s.set("use", "same"), lambda: self.s.set("size", "large"), self.s.keep, lambda: self.s.set("use", "both"), self.s.keep, lambda: self.s.set("side", "above"), self.s.undo, lambda: self.s.set("use", "same"), self.s.undo): go(); said.append(self.apart)
        self.assertEqual(said, [False, False, False, True, False, False, False, False, True])

    def test_mirror_without_the_tv_is_left_alone(self):
        self.sys.outs["DP-1"] = {**out("DP-1", 1366, 768, 1423, 32, 3), "replicationSource": self.sys.outs[PC]["id"]}; was = self.sys.read(); self.assertIn("error", self.s.set("size", "large")); self.assertEqual(self.sys.outs, was)

    def test_taskbar_when_the_tv_joins_with_the_same_picture(self):
        import tvcast_qt as qt
        w = SimpleNamespace(pc=SimpleNamespace(ready=False), screens=self.s, _desk=False, _desk_prev="", _scr_lock=self.s.lock, on_pc_screen=lambda: False); self.sys.outs[TV]["priority"], self.sys.outs[PC]["priority"] = 2, 1; first = lambda: min(self.sys.outs, key=lambda n: self.sys.outs[n]["priority"])
        with mock.patch.object(qt.koditv, "available", lambda: False), mock.patch.object(qt.tvcast, "save_cfg"), mock.patch.object(ps, "set_primary", lambda n: self.sys.apply([f"{n}.priority.1"])):
            for end in (self.s.undo, lambda: (self.s.keep(), self.s.set("use", "both"))):
                self.s.set("use", "same"); qt.Win._desk_on(w, TV); end(); self.assertEqual(first(), TV); qt.Win._desk_off(w); self.assertEqual(first(), PC); self.s.keep()

    def test_waits_for_the_tv_to_come_back(self):
        self.s.HOLD = self.s.AGAIN = .1; self.s.set("use", "tv"); tv = self.sys.outs.pop(TV); self.tv = ""; time.sleep(.35); self.assertTrue(self.s.before); self.sys.outs[TV] = tv; self.tv = TV; time.sleep(.3); self.assertEqual({k: self.sys.outs[k] for k in self.was}, self.was); self.assertIsNone(self.s.before)

    def test_main_screen_moved_by_the_app_stays(self):
        self.s.set("side", "above"); self.sys.apply([f"{PC}.priority.1"]); self.s.main_is(PC); self.s.undo(); r = self.s.state(); self.assertEqual((r["side"], r["main"]), ("left", "pc"))
        self.s.set("use", "pc"); self.s.keep(); self.assertEqual(self.s.set("use", "both")["main"], "pc")

    def test_every_monitor_comes_back(self):
        self.sys.outs["DP-1"] = out("DP-1", 1920, 1080, 2789, 0, 3); was = self.sys.read(); self.s.set("use", "tv"); self.s.keep(); self.sys.outs["DP-1"]["pos"] = {"x": 0, "y": 0}; self.s.set("use", "both"); self.assertEqual({n: (o["enabled"], o["pos"]) for n, o in self.sys.outs.items() if n != TV}, {n: (o["enabled"], o["pos"]) for n, o in was.items() if n != TV})

    def test_small_tv_has_equal_sizes(self): self.sys.outs[TV] = out(TV, 1366, 768, 57, 0, 1, 1.75); self.assertNotIn("error", self.s.set("size", "normal")); self.assertEqual(self.sys.outs[TV]["scale"], 1)

    def test_state_is_the_old_one_only_after_going_back(self):
        self.s.HOLD = .1; self.s.set("side", "above"); go = threading.Event(); real = self.sys.apply
        with mock.patch.object(ps, "apply", lambda a: (go.wait(3), real(a))[1]): time.sleep(.3); self.assertEqual(self.s.state()["left"], 1); go.set(); time.sleep(.2); r = self.s.state(); self.assertEqual((r["left"], r["side"]), (0, "left"))

    def test_timer_that_was_late_changes_nothing(self): self.s.set("side", "right"); old = self.s.timer; self.s.set("side", "below"); self.s.undo(old); self.assertEqual(self.s.state()["side"], "below")

    def test_refusals(self):
        err = lambda *a: self.s.set(*a).get("error"); self.assertEqual(err("side", "up"), "invalid request"); self.assertEqual(err("x", "tv"), "invalid request"); self.kodi = True; self.assertIn("Kodi", err("use", "tv")); self.kodi = False; self.assertEqual(self.sys.calls, 0); self.assertIsNone(err("side", "left")); self.assertEqual(self.sys.calls, 0)
        self.sys.deaf = True; self.assertEqual(err("side", "right"), "The system did not accept this change"); self.assertEqual(self.s.state()["left"], 0); self.sys.deaf = False; self.s.set("use", "pc"); self.assertEqual(err("size", "large"), "Use both screens first"); self.s.undo()
        del self.sys.outs[PC]; self.assertEqual(err("use", "pc"), "The TV is the only screen of the computer"); self.tv = ""; self.assertIn("HDMI", err("side", "right")); self.assertFalse(self.s.state()["tv"])


class KodiPictureTest(unittest.TestCase):
    """A stand-in for Kodi that answers what the real one does when a screen comes back."""
    FULL, LOST, WINDOW = "1366x768 @ 60.01 Hz - Tela Cheia", "1280x720 @ 0.00 Hz - Tela Cheia", "1366x696 - Janela"

    def setUp(self):
        self.now, self.media, self.deaf, self.late, self.toggles = self.LOST, False, False, False, 0; test = self
        class Kodi(socketserver.BaseRequestHandler):
            def handle(self): d = json.loads(self.request.recv(8192)); self.request.sendall(json.dumps({"id": 1, "result": test.answer(d["method"])}).encode())
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Kodi); self.srv.daemon_threads = True; threading.Thread(target=self.srv.serve_forever, args=(.05,), daemon=True).start(); self.port = self.srv.server_address[1]
        self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown); p = mock.patch.object(koditv, "age", lambda: 9.0); p.start(); self.addCleanup(p.stop)

    def answer(self, method):
        if method == "XBMC.GetInfoLabels": return {"System.ScreenResolution": self.now}
        if method == "XBMC.GetInfoBooleans": return {"Player.HasMedia": self.media}
        self.toggles += 1
        if self.late: threading.Timer(.05, lambda: setattr(self, "now", self.WINDOW)).start(); self.late = False; self.now = self.FULL; return "OK"
        if not self.deaf: self.now = self.FULL if self.now == self.WINDOW else self.WINDOW
        return "OK"

    def keep(self, live=lambda: True, playing=lambda: False): return koditv.keep_picture(live, playing, self.port, .02, .1)

    def test_lost_picture_comes_back(self): self.assertTrue(self.keep()); self.assertEqual((self.now, self.toggles), (self.FULL, 2))

    def test_does_not_trust_a_change_in_progress(self): self.late = True; self.assertTrue(self.keep()); self.assertEqual((self.now, self.toggles), (self.FULL, 2))

    def test_good_picture_is_left_alone(self):
        for self.now in (self.FULL, self.WINDOW, "", "1366x768 @ 59,94 Hz - Tela Cheia"): self.assertFalse(self.keep())
        self.assertEqual(self.toggles, 0); self.now = "1280x720 @ 0,00 Hz - Tela Cheia"; self.assertEqual(koditv.picture(self.port), "lost")

    def test_waits_while_something_plays(self):
        tv = [True, True, False]; self.media = True; t = threading.Timer(.3, lambda: setattr(self, "media", False)); t.start(); self.addCleanup(t.cancel)
        start = time.monotonic(); self.assertTrue(self.keep()); self.assertGreater(time.monotonic() - start, .25); self.assertEqual(self.toggles, 2)
        self.now = self.LOST; self.assertTrue(self.keep(playing=lambda: tv.pop(0))); self.assertEqual((tv, self.toggles), ([], 4))

    def test_does_nothing_without_kodi_or_after_another_change(self):
        self.assertFalse(self.keep(live=lambda: False))
        with mock.patch.object(koditv, "age", lambda: None): self.assertFalse(self.keep())
        self.assertEqual(self.toggles, 0); self.srv.shutdown(); self.srv.server_close(); self.assertFalse(self.keep())

    def test_gives_up_if_kodi_does_not_obey(self): self.deaf = True; self.assertFalse(koditv.redraw(self.port, .2, .1)); self.assertEqual(self.toggles, 1)


if __name__ == "__main__": unittest.main()
