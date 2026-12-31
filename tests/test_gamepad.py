"""The game controller as a remote: what each button means, who has the controller, and reading from pipes in place of the real one."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import sys, tempfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import gamepad
from gamepad import ABS, KEY, Decoder

STICK, TRIGGER = (0, 255), (0, 1023)
ALL = {c: STICK for c in (0, 1, 3, 4)}
KEYS = 1 << 304


def until(ok, s=4):
    end = time.monotonic() + s
    while not ok():
        if time.monotonic() > end: raise AssertionError("never true")
        time.sleep(.01)


class DecoderTest(unittest.TestCase):
    def test_buttons_and_pad(self):
        d = Decoder(KEYS, ALL); self.assertEqual(d.feed(KEY, 304, 1), [("ok", True)]); self.assertEqual(d.feed(KEY, 304, 0), [("ok", False)]); self.assertEqual(d.feed(KEY, 308, 1), [])
        self.assertEqual(d.feed(ABS, 17, -1), [("up", True)]); self.assertEqual(d.feed(ABS, 17, 1), [("up", False), ("down", True)]); self.assertEqual(d.feed(ABS, 16, -1), [("left", True)]); self.assertEqual(d.feed(ABS, 16, 1), [("left", False), ("right", True)])

    def test_stick_is_an_arrow_with_a_margin(self):
        d = Decoder(KEYS, ALL); self.assertEqual(d.feed(ABS, 0, 180), []); self.assertEqual(d.feed(ABS, 0, 230), [("right", True)]); self.assertEqual(d.feed(ABS, 0, 185), []); self.assertEqual(d.feed(ABS, 0, 150), [("right", False)])
        d.feed(ABS, 1, 0); self.assertEqual(d.stick, "up"); self.assertEqual(d.feed(ABS, 17, -1), [], "the pad and the stick count once"); self.assertEqual(d.feed(ABS, 1, 128), []); self.assertEqual(d.feed(ABS, 17, 0), [("up", False)])

    def test_triggers_and_right_stick_of_each_kind(self):
        for axes, left, aim in (({**ALL, 2: TRIGGER, 5: TRIGGER}, 2, 3), ({0: STICK, 1: STICK, 2: STICK, 5: STICK, 9: TRIGGER, 10: TRIGGER}, 10, 2)):
            with self.subTest(left):
                d = Decoder(KEYS, axes); self.assertEqual(d.feed(ABS, left, 700), [("rewind", True)]); self.assertEqual(d.feed(ABS, left, 400), []); self.assertEqual(d.feed(ABS, left, 0), [("rewind", False)])
                self.assertEqual(d.pull(), (0, 0)); d.feed(ABS, aim, 255); self.assertAlmostEqual(d.pull()[0], 1, 1); d.feed(ABS, aim, 175); self.assertTrue(0 < d.pull()[0] < .1)
        self.assertEqual(Decoder(KEYS | 1 << 312, {**ALL, 9: TRIGGER, 10: TRIGGER}).feed(ABS, 10, 1023), [("rewind", True)], "the key exists and is never sent"); d = Decoder(KEYS | 1 << 312, {**ALL, 2: TRIGGER, 5: TRIGGER}); self.assertEqual(d.feed(ABS, 2, 1023), []); self.assertEqual(d.feed(KEY, 312, 1), [("rewind", True)])

    def test_lost_events_release_everything(self):
        d = Decoder(KEYS, ALL); d.feed(ABS, 17, -1); d.feed(ABS, 3, 255); d.feed(ABS, 0, 255); self.assertIn(("up", False), d.feed(0, 3, 0)); self.assertEqual((d.held, d.pull(), d.at), ({}, (0, 0), {0: 0, 1: 0}))


class ReadTest(unittest.TestCase):
    """A folder in place of the system and a pipe in place of the controller."""
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory())); c = self.d / "sys/event7/device/capabilities"; c.mkdir(parents=True); (c / "key").write_text(f"{KEYS >> 256:x} 0 0 0 0\n"); (c / "abs").write_text("0\n"); (c.parent / "name").write_text("Pad\n"); (self.d / "dev/input").mkdir(parents=True)
        self.node = self.d / "dev/input/event7"; os.mkfifo(self.node); self.end = os.open(self.node, os.O_RDWR); self.addCleanup(os.close, self.end); self.role = "tv"; self.got = []; self.by = ""
        for n, v in (("SYS", self.d / "sys"), ("DEV", self.d / "dev"), ("find", lambda f=gamepad.find: f(self.d / "sys", self.d / "dev")), ("user_of", lambda files: self.by), ("FIRST", .15), ("NEXT", .05)): self.enterContext(mock.patch.object(gamepad, n, v))
        self.g = gamepad.Gamepad(lambda: self.role, lambda n, r: self.got.append((n, r)), lambda x, y: self.got.append((x, y)), lambda: None); self.addCleanup(self.g.stop)

    def send(self, *events): os.write(self.end, b"".join(gamepad.EVENT.pack(0, 0, *e) for e in events))

    def test_press_and_repeat(self):
        self.g.start(); until(lambda: self.g.shown["role"] == "tv"); self.send((KEY, 304, 1), (KEY, 304, 0), (KEY, 547, 1)); until(lambda: len(self.got) > 4); self.send((KEY, 547, 0)); self.assertEqual(self.got[:4], [("ok", "tv")] + [("right", "tv")] * 3); time.sleep(.1); n = len(self.got); time.sleep(.2); self.assertEqual(len(self.got), n)
        self.g.stop(); until(lambda: self.g.shown["name"] == ""); self.send((KEY, 304, 1)); time.sleep(.2); self.assertEqual(len(self.got), n)

    def test_belongs_to_whoever_opens_it(self):
        self.g.start(); until(lambda: self.g.shown["role"] == "tv"); self.by = "game"; os.close(os.open(self.node, os.O_RDWR)); until(lambda: self.g.shown["by"] == "game"); self.send((KEY, 304, 1)); time.sleep(.2); self.assertEqual(self.got, [])
        os.read(self.end, 999); self.by = ""; os.close(os.open(self.node, os.O_RDWR)); until(lambda: not self.g.shown["by"]); time.sleep(.1); self.send((KEY, 304, 1)); until(lambda: self.got); self.assertEqual(self.got, [("ok", "tv")])

    def hold(self):
        """The ioctl calls of a controller where `self.down` is held, and what was asked to take it."""
        self.down = 0; self.busy = False; self.said = []

        def ioctl(fd, n, v):
            if n == 0x80604518: return (self.down and 1 << self.down).to_bytes(96, "little")
            if n != 0x40044590: return bytes(24)
            if self.busy: raise OSError(16, "busy")
            self.said.append(v)
        self.enterContext(mock.patch.object(gamepad.fcntl, "ioctl", ioctl)); self.g.first = True; self.by = "game"

    def look(self): os.close(os.open(self.node, os.O_RDWR))

    def test_tv_first_takes_it_from_the_game_only_with_an_app(self):
        self.hold(); said = self.said; self.g.start(); until(lambda: self.g.shown["raw"]); self.assertEqual((said, self.g.shown["by"], self.g.shown["raw"]), ([1], "", "game")); self.send((KEY, 304, 1)); until(lambda: self.got)
        self.role = "pc"; until(lambda: self.g.shown["role"] == "pc"); self.assertEqual(self.g.shown["by"], "game"); time.sleep(.1); n = len(self.got); self.send((KEY, 305, 1)); time.sleep(.2); self.assertEqual(len(self.got), n); os.read(self.end, 999)
        for role in ("wake", "kodi"): self.role = role; until(lambda: self.g.shown["role"] == role); self.assertEqual(self.g.shown["by"], "game")
        self.g.app = lambda: False; self.role = "tv"; until(lambda: self.g.shown["role"] == "tv"); self.assertEqual((self.g.shown["by"], said), ("game", [1])); self.g.app = lambda: True; until(lambda: not self.g.shown["by"]); self.g.first = False; until(lambda: self.g.shown["by"])
        self.by = ""; self.look(); until(lambda: not self.g.shown["by"]); n = len(said); self.g.first = True; until(lambda: len(said) > n); self.g.first = False; until(lambda: len(said) > n + 1); self.assertEqual(said[n:], [1, 0])

    def test_waits_for_the_button_of_the_game_to_go_up(self):
        self.hold(); self.down = 304; self.g.start(); until(lambda: self.g.shown["role"] == "tv"); self.send((KEY, 305, 1), (KEY, 305, 0)); time.sleep(.6); self.assertEqual((self.said, self.got, self.g.shown["by"]), ([], [], "game")); self.down = 0; until(lambda: self.said); self.send((KEY, 304, 1)); until(lambda: self.got); self.assertEqual(self.got, [("ok", "tv")])

    def test_taken_by_another_program_first(self):
        self.hold(); self.busy = True; self.g.start(); until(lambda: self.g.shown["role"] == "tv"); time.sleep(.5); self.assertEqual((self.g.shown["by"], self.g.shown["raw"]), ("game", ""))

    def test_held_axes(self):
        p = gamepad.Pad("P", self.node, []); p.fd = 0; self.addCleanup(setattr, p, "fd", -1)
        for axes, now, want in (({}, {}, True), ({}, {0: 255}, False), ({}, {0: 100}, True), ({}, {4: 0}, False), ({}, {17: -1}, False), ({2: TRIGGER, 5: TRIGGER}, {2: 900}, False), ({2: TRIGGER, 5: TRIGGER}, {}, True), ({2: STICK, 5: STICK}, {}, True)):
            for keys in (KEYS, KEYS | 1 << 312):
                a = {0: STICK, 1: STICK, **({3: STICK, 4: STICK} if axes.get(2) != STICK else {}), **axes}; p.dec = Decoder(keys, a)
                def ioctl(fd, n, v):
                    c = n - 0x80184540; lo, hi = a.get(c, (-1, 1) if c > 15 else (0, 0)); return bytes(96) if n == 0x80604518 else gamepad.struct.pack("6i", now.get(c, 0 if a.get(c) == TRIGGER else (lo + hi) // 2), lo, hi, 0, 0, 0)
                with self.subTest(now, axes=axes, keys=keys), mock.patch.object(gamepad.fcntl, "ioctl", ioctl): self.assertEqual(p.calm(), want)

    def test_the_one_that_two_programs_receive_is_shown(self):
        a, b = (gamepad.Pad(n, self.node, []) for n in "AB"); a.alone = b.alone = True; b.by = b.raw = "steam"; self.g._show([a, b], "tv"); self.assertEqual((self.g.shown["name"], self.g.shown["raw"]), ("B", "steam"))

    def test_held_button_ends_with_the_controller(self):
        self.g.start(); until(lambda: self.g.shown["role"] == "tv"); self.send((KEY, 311, 1)); until(lambda: len(self.got) > 2); self.by = "game"; os.close(os.open(self.node, os.O_RDWR)); until(lambda: self.g.shown["by"]); time.sleep(.1); n = len(self.got); time.sleep(.3); self.assertEqual(len(self.got), n)

    def test_an_error_does_not_leave_it_stuck(self):
        self.g.start(); until(lambda: self.g.shown["role"] == "tv"); self.enterContext(mock.patch.object(threading, "excepthook", lambda a: None)); role, self.g.role = self.g.role, None; until(lambda: self.g.run is None); self.g.stop(); self.g.role = role; self.g.start(); self.send((KEY, 304, 1)); until(lambda: self.got)

    def test_left_alone_when_there_is_nothing_to_command(self):
        self.role = "pc"; self.g.start(); until(lambda: self.g.shown["role"] == "pc"); self.send((KEY, 304, 1)); time.sleep(.2); self.assertEqual(self.got, [])

    def test_real_owner_is_found(self):
        p = self.d / "proc/99/fd"; p.mkdir(parents=True); self.assertEqual(self.real([self.node], self.d / "proc"), ""); (p.parent / "comm").write_text("game\n"); (p / "3").symlink_to(self.node); self.assertEqual(self.real([self.node], self.d / "proc"), "game"); (p.parent / "comm").write_bytes("Baldurs Gate 3é".encode()[:15]); self.assertTrue(self.real([self.node], self.d / "proc").startswith("Baldurs")); (p.parent / "comm").write_text("kwin_wayland\n"); self.assertEqual(self.real([self.node], self.d / "proc"), "")
    real = staticmethod(gamepad.user_of)


class RemoteTest(unittest.TestCase):
    def setUp(self):
        self.sent = []; add = lambda n: lambda *a, **k: self.sent.append((n, *a, *k.values()))
        self.w = NS(tv=1, fg={"id": "netflix"}, brand=NS(kind=lambda i: {"cast": "airplay"}.get(i, "app")), wake=NS(standby=lambda: False, use=False), _auto=True, on_pc_screen=lambda: False, casting=lambda: False, klink=NS(nav=NS(conn=None, command=add("kodi"))),
                    key=add("key"), ask_tv=add("ask"), mouse_feed=add("mouse"), pad_wake=add("wake"), pad_changed=lambda: None)
        self.r = gamepad.Remote(self.w, lambda f, *a: f(*a)); self.r.on = True

    def test_role(self):
        w, r = self.w, self.r; self.assertEqual(r.role(), "tv"); w.casting = lambda: True; self.assertEqual(r.role(), "tv"); w.fg = {"id": "cast"}; self.assertEqual(r.role(), "pc"); w.casting = lambda: False; w.on_pc_screen = lambda: True; self.assertEqual(r.role(), "pc"); w.klink.nav.conn = 1; self.assertEqual(r.role(), "kodi")
        w.wake.standby = lambda: True; self.assertEqual(r.role(), "off"); w.wake.use = True; self.assertEqual(r.role(), "wake"); w.tv = None; w._auto = False; self.assertEqual(r.role(), "off")

    def test_priority_needs_a_known_app(self):
        self.assertTrue(self.r.pads.app()); self.w.brand.kind = lambda i: "hdmi" if i == "hdmi2" else "app"; self.w.fg = {"id": "hdmi2"}; self.assertFalse(self.r.pads.app()); self.w.fg = None; self.assertFalse(self.r.pads.app())

    def test_press(self):
        for name, role, want in (("ok", "tv", ("key", "ENTER")), ("forward", "tv", ("ask", "media", "fastForward")), ("click", "tv", ("mouse", "left")), ("ok", "kodi", ("kodi", {"cmd": "act", "name": "select"})), ("home", "kodi", ("kodi", {"cmd": "open", "name": "home"})), ("volup", "kodi", ("key", "VOLUMEUP")),
                                 ("click", "kodi", None), ("home", "wake", ("wake",)), ("ok", "wake", None)):
            with self.subTest(name, role=role): self.sent.clear(); self.r.press(name, role); self.assertEqual(self.sent, [want] if want else [])

    def test_text(self):
        for s, want in (({}, "No compatible game controller connected to the computer"), ({"name": "P", "by": "game"}, "P: in use by game. It comes back when that program closes"), ({"name": "P", "role": "tv"}, "P: controlling the TV"), ({"name": "P", "role": "tv", "raw": "steam"}, "P: controlling the TV. steam also receives the buttons, close it if it reacts"), ({"name": "P", "role": "off"}, "P: waiting for the TV")):
            self.r.pads.shown = {"name": "", "role": "", "by": "", "raw": "", "denied": False, **s}; self.assertEqual(self.r.text(), want)
        self.r.on = False; self.assertEqual(self.r.state(), {"on": False, "first": False, "text": ""})


if __name__ == "__main__": unittest.main()
