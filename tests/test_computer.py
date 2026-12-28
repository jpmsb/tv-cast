"""Status, Bluetooth and terminal of the computer for the phone. Bluetooth is a fake helper: nothing here touches the real one."""
import base64, http.client, json, os, re, shutil, ssl, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from webcase import WebCase
import pcbt, pcremote, pcstat, pcterm

SHELL = ["setsid", "--ctty", "sh", "-c", "PS1='$ ' exec sh -i"]


def until(ok, s=6):
    end = time.monotonic() + s
    while not (r := ok()):
        if time.monotonic() > end: raise AssertionError("never true")
        time.sleep(.03)
    return r


class StatsTest(unittest.TestCase):
    def test_reading(self):
        s = pcstat.Stats(); r = s.read(); self.assertTrue(0 <= r["cpu"] <= 100 and len(r["cores"]) == os.cpu_count()); self.assertTrue(0 < r["mem"]["used"] < r["mem"]["total"]); self.assertGreater(r["disks"][0]["total"], r["disks"][0]["used"]); self.assertEqual(len(r["net"]), 2); json.dumps(r)
        self.assertIs(s.read(), r)          # another phone within a second gets the same answer

    def test_rates(self):
        s = pcstat.Stats(); at = lambda t, busy, net, ticks: (time.monotonic() - t, [(busy, 1000 + busy * 2), (busy, 1000 + busy * 2)], net, {1: ("a", ticks, 5), 2: ("a", ticks, 5), 3: ("b", 0, 1)})
        s.last = at(4, 0, (0, 0), 0); s._sample = lambda: at(2, 100, (2000, 400), pcstat.HZ // 2); r = s.read(); self.assertEqual((r["cpu"], r["cores"], r["net"]), (50, [50], [1000, 200])); self.assertEqual(r["top"][0], {"name": "a", "cpu": 50.0, "mem": 10})

    def test_battery_of_a_gamepad_is_not_the_one_of_the_computer(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for n, files in {"a-pad": {"type": "Battery", "scope": "Device", "capacity": "80", "status": "Discharging"}, "b": {"type": "Battery", "capacity": "41", "status": "Discharging"}}.items():
            (d / n).mkdir()
            for k, v in files.items(): (d / n / k).write_text(v + "\n")
        with mock.patch.object(pcstat.glob, "glob", lambda p: [str(x) for x in d.iterdir()]): self.assertEqual(pcstat.battery(), {"pct": 41, "charging": False})


class TerminalTest(unittest.TestCase):
    def setUp(self): self.t = pcterm.Terminal(SHELL); self.addCleanup(self.t.close); self.text = lambda: self.t.buf.decode()

    def test_shell(self):
        t = self.t; self.assertFalse(t.write("x")); self.assertTrue(t.open(70, 20)); self.assertFalse(t.open(60, 21)); until(t.idle); t.write("stty size; echo a$((1+1)); sleep 5\r"); until(lambda: "a2" in self.text()); self.assertIn("21 60", self.text()); until(lambda: not t.idle()); t.write("\x03"); until(t.idle)
        r = t.wait(0, 0); self.assertTrue(r["reset"] and r["on"]); self.assertEqual(base64.b64decode(r["data"]).decode(), self.text()); self.assertIsNone(t.wait(r["g"], r["pos"], .1))
        t.write("exit\r"); until(lambda: not t.on); self.assertFalse(t.wait(r["g"], r["pos"], 1)["on"]); t.open(); until(t.idle); self.assertTrue(t.wait(r["g"], r["pos"], 1)["reset"])

    def test_only_the_recent_output_is_kept(self):
        with mock.patch.object(pcterm, "KEEP", 1000):
            self.t.open(); until(self.t.idle); self.t.write("seq 2000\r"); until(lambda: "2000\r" in self.text()); until(self.t.idle); self.assertLessEqual(len(self.t.buf), 1000); r = self.t.wait(self.t.gen, 5); self.assertTrue(r["reset"]); self.assertLessEqual(len(base64.b64decode(r["data"])), 1000)

    def test_closing_ends_a_program_that_ignores_it(self):
        t = self.t; t.open(); until(t.idle); t.write("sh -c 'trap \"\" HUP; echo re''ady; sleep 60'\r"); until(lambda: "ready" in self.text()); front = os.tcgetpgrp(t.fd); t.close(); self.assertFalse(t.on); until(lambda: not pcterm._alive(front))

    def test_closing_keeps_the_windows_and_ends_with_a_noisy_program(self):
        t = self.t; t.cmd = ["setsid", "--ctty", "bash", "--norc", "-i"]; t.open(); until(t.idle); t.write("sleep 9 & echo p$!; (trap '' HUP; while sleep .1; do echo x; done) & echo q$!\r"); m = until(lambda: re.search(r"p(\d+)", self.text())); q = until(lambda: re.search(r"q(\d+)", self.text())); until(t.idle)
        try: t.close(); self.assertFalse(t.on); os.kill(int(m[1]), 0); self.assertTrue(t.open()); until(t.idle); t.write("exit\r"); until(lambda: not t.on)
        finally: os.kill(int(m[1]), 15); os.killpg(int(q[1]), 9)

    def test_a_window_left_open_does_not_hold_the_terminal(self):
        t = self.t; t.open(); until(t.idle); t.write("sh -c 'trap \"\" HUP; echo p$$; exec sleep 8' &\r"); m = until(lambda: re.search(r"p(\d+)", self.text())); until(t.idle); t.write("exit\r"); until(lambda: not t.on); os.kill(int(m[1]), 0); os.kill(int(m[1]), 15)


FAKE = """import json, sys
say = lambda **k: print(json.dumps({"adapter": True, "on": True, **k}), flush=True)
say(got=None)
for line in sys.stdin: say(got=json.loads(line))
"""


class BluetoothTest(unittest.TestCase):
    ID = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
    def setUp(self): self.b = pcbt.Bluetooth([sys.executable, "-c", FAKE]); self.addCleanup(self.b.stop)

    def test_requests_and_state(self):
        r = self.b.wait(); self.assertIsNone(r["got"]); self.assertTrue(self.b.send({"cmd": "pair", "id": self.ID, "x": 1})); r = self.b.wait(r["ver"]); self.assertEqual(r["got"], {"cmd": "pair", "id": self.ID})
        self.b.send({"cmd": "answer", "n": 2, "on": True, "pin": "0000"}); self.assertEqual(self.b.wait(r["ver"])["got"], {"cmd": "answer", "on": True, "n": 2, "pin": "0000"})
        for bad in ({"cmd": "x"}, {"cmd": "power"}, {"cmd": "power", "on": 1}, {"cmd": "pair", "id": "/org/bluez/hci0"}, {"cmd": "remove", "id": self.ID + "/x"}, {"cmd": "answer", "on": True, "n": "1"}, {"cmd": "answer", "on": True, "n": 1, "pin": "1" * 17}):
            with self.subTest(bad), self.assertRaises(ValueError): self.b.send(bad)

    def test_helper_ends_and_comes_back(self):
        self.b.wait(); p = self.b.p; self.b.stop(); self.assertIsNotNone(p.wait(3)); self.assertIsNotNone(self.b.wait()); self.assertIsNot(self.b.p, p)
        self.b.cmd = [sys.executable, "-c", ""]; self.b.stop(); self.assertIsNone(self.b.wait())


BLUEZ = """import dbus, dbus.service, sys
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib
DBusGMainLoop(set_as_default=True); bus = dbus.SystemBus(); name = dbus.service.BusName("org.bluez", bus); A, D = "org.bluez.Adapter1", "org.bluez.Device1"
P1, P2 = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01", "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_02"; agent = []
class Failed(dbus.DBusException): _dbus_error_name = "org.bluez.Error.Failed"
class Obj(dbus.service.Object):
    def __init__(self, path, iface, props): super().__init__(bus, path); self.path, self.iface, self.props = path, iface, props
    @dbus.service.signal("org.freedesktop.DBus.Properties", signature="sa{sv}as")
    def PropertiesChanged(self, i, new, gone): pass
    def put(self, **k): self.props.update(k); self.PropertiesChanged(self.iface, k, [])
    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ssv")
    def Set(self, i, k, v):
        if v.variant_level != 1: raise Failed("not a variant")
        self.put(**{str(k): dbus.Boolean(v)})
class Adapter(Obj):
    @dbus.service.method(A, in_signature="")
    def StartDiscovery(self): self.put(Discovering=True)
    @dbus.service.method(A, in_signature="")
    def StopDiscovery(self): self.put(Discovering=False)
    @dbus.service.method(A, in_signature="o")
    def RemoveDevice(self, p): devs.pop(str(p)); root.InterfacesRemoved(p, [D])
class Device(Obj):
    @dbus.service.method(D, in_signature="", async_callbacks=("yes", "no"))
    def Pair(self, yes, no):
        def ok(): self.put(Paired=True); yes()
        dbus.Interface(bus.get_object(*agent, introspect=False), "org.bluez.Agent1").RequestConfirmation(dbus.ObjectPath(self.path), dbus.UInt32(1234), reply_handler=ok, error_handler=lambda e: no(Failed(str(e))), timeout=20)
    @dbus.service.method(D, in_signature="")
    def Connect(self):
        if self.path == P2: raise Failed("off")
        self.put(Connected=True)
    @dbus.service.method(D, in_signature="")
    def Disconnect(self): self.put(Connected=False)
class Root(dbus.service.Object):
    @dbus.service.method("org.freedesktop.DBus.ObjectManager", out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self): return {o.path: {o.iface: o.props} for o in [ad, *devs.values()]}
    @dbus.service.signal("org.freedesktop.DBus.ObjectManager", signature="oas")
    def InterfacesRemoved(self, p, i): pass
class Manager(dbus.service.Object):
    @dbus.service.method("org.bluez.AgentManager1", in_signature="os", sender_keyword="who")
    def RegisterAgent(self, p, cap, who=None):
        if not isinstance(p, dbus.ObjectPath): raise Failed("not a path")
        agent[:] = [who, p]
no = dbus.Boolean(False); ad = Adapter("/org/bluez/hci0", A, {"Powered": dbus.Boolean(True), "Discovering": no}); root = Root(bus, "/"); man = Manager(bus, "/org/bluez")
devs = {P1: Device(P1, D, {"Name": "New", "Alias": "New", "Paired": no, "Connected": no}), P2: Device(P2, D, {"Name": "Old", "Alias": "Old", "Paired": dbus.Boolean(True), "Connected": no})}
print("ready", flush=True); GLib.MainLoop().run()
"""


@unittest.skipUnless(shutil.which("dbus-daemon"), "no dbus-daemon")
class PairingTest(unittest.TestCase):
    """The real helper with a fake BlueZ in a bus of its own."""
    NEW, OLD = (f"/org/bluez/hci0/dev_AA_BB_CC_DD_EE_0{n}" for n in (1, 2))

    def setUp(self):
        run = lambda *a, **k: subprocess.Popen(a, stdout=subprocess.PIPE, text=True, **k); end = lambda p: (p.kill(), p.wait(), p.stdout.close())
        d = run("dbus-daemon", "--session", "--nofork", "--print-address"); self.addCleanup(end, d); env = mock.patch.dict(os.environ, {"DBUS_SYSTEM_BUS_ADDRESS": d.stdout.readline().strip()}); env.start(); self.addCleanup(env.stop)
        z = run(sys.executable, "-c", BLUEZ); self.addCleanup(end, z); self.assertEqual(z.stdout.readline(), "ready\n"); self.b = pcbt.Bluetooth(); self.addCleanup(self.b.stop); self.ver = None; self.s = {}
        self.dev = lambda i: next((x for x in self.s["devs"] if x["id"] == i), None)

    def see(self, ok):
        def look():
            r = self.b.wait(self.ver, 1)
            if r: self.s, self.ver = r, r["ver"]
            return self.s and ok(self.s)
        return until(look)

    def test_pairing_connects_and_another_failure_does_not_cancel_it(self):
        self.see(lambda s: len(s["devs"]) == 2); n = self.s["err"]["n"]; self.b.send({"cmd": "pair", "id": self.NEW}); a = self.see(lambda s: s["ask"]); self.assertEqual((a["kind"], a["code"], a["id"]), ("confirm", "001234", self.NEW))
        self.b.send({"cmd": "connect", "id": self.OLD}); self.see(lambda s: s["err"]["n"] == n + 1); self.assertEqual((self.s["err"]["op"], self.s["ask"]["n"]), ("connect", a["n"])); self.b.send({"cmd": "answer", "n": a["n"], "on": True}); self.see(lambda s: self.dev(self.NEW)["on"] and not s["busy"]); self.assertTrue(self.dev(self.NEW)["paired"]); self.assertEqual(self.s["err"]["n"], n + 1)
        self.b.send({"cmd": "disconnect", "id": self.NEW}); self.see(lambda s: not self.dev(self.NEW)["on"]); self.b.send({"cmd": "remove", "id": self.NEW}); self.see(lambda s: not self.dev(self.NEW))

    def test_refused_power_and_search(self):
        self.b.send({"cmd": "pair", "id": self.NEW}); a = self.see(lambda s: s["ask"]); self.b.send({"cmd": "answer", "n": a["n"], "on": False}); self.see(lambda s: not s["ask"] and not s["busy"]); self.assertFalse(self.dev(self.NEW)["paired"])
        self.b.send({"cmd": "scan", "on": True}); self.see(lambda s: s["scan"]); n = self.s["err"]["n"]; self.b.send({"cmd": "power", "on": False}); self.see(lambda s: not s["on"]); self.assertEqual(self.s["err"]["n"], n); self.assertFalse(self.s["scan"])


class FollowTest(unittest.TestCase):
    def test_new_windows_go_to_the_tv(self):
        pc = pcremote.PcControl(); wins = [{"id": "1", "tv": False}]; brought = []; pc.ready = True; pc.tv_out = lambda: "HDMI-A-1"
        pc.screen = lambda op, **k: {"ok": True, "wins": list(wins)} if op == "list" else brought.append(k["id"]) or {"ok": True}
        pc.follow(2); time.sleep(.2); wins.extend([{"id": "2", "tv": False}, {"id": "3", "tv": True}]); until(lambda: brought); until(lambda: not pc.f_on); self.assertEqual(brought, ["2"])
        pc.tv_on = lambda: False; pc.follow(2); self.assertFalse(pc.f_on)


class ServerTest(WebCase):
    def setUp(self): super().setUp(); self.core.term = pcterm.Terminal(SHELL); self.addCleanup(self.core.term.close); self.allowed = True; self.core.term_on = lambda: self.allowed

    def get(self, path, tls=True, **h):
        c = http.client.HTTPSConnection("127.0.0.1", self.web.sport, timeout=5, context=ssl._create_unverified_context()) if tls else http.client.HTTPConnection("127.0.0.1", self.web.port, timeout=5); self.addCleanup(c.close); c.request("GET", path, headers={"Authorization": "Bearer " + self.TOKEN, **h}); return c.getresponse()

    def test_output_needs_the_permission_https_and_the_key(self):
        key = {"X-TVCast-PC": self.core.pc_key}; self.core.term.open(); self.assertEqual(self.get("/api/pc/term").status, 403); self.assertEqual(self.get("/api/pc/term", tls=False, **key).status, 403); self.allowed = False; self.assertEqual(self.get("/api/pc/term", **key).status, 403)

    def test_output_goes_on_from_where_the_phone_stopped(self):
        key = {"X-TVCast-PC": self.core.pc_key}; t = self.core.term; t.open(); until(t.idle); t.write("echo o''ne\r"); until(lambda: b"one" in t.buf); until(t.idle)
        def event(r):
            d = {}
            while (line := r.fp.readline().decode().rstrip("\n")) or not d: k, _, v = line.partition(": "); d[k] = v
            return d
        e = event(self.get("/api/pc/term", **key)); self.assertIn(b"one", base64.b64decode(json.loads(e["data"])["data"])); t.write("echo t''wo\r"); until(lambda: b"two" in t.buf)
        r = self.get("/api/pc/term?at=" + e["id"], **key); d = json.loads(event(r)["data"]); self.assertFalse(d["reset"]); self.assertNotIn(b"one", base64.b64decode(d["data"])); t.close(); self.assertFalse(json.loads(r.read().decode().strip().split("data: ")[-1])["on"])

    def test_files_of_the_terminal(self):
        for f, kind in (("xterm.js", "text/javascript"), ("xterm.css", "text/css"), ("addon-fit.js", "text/javascript")): r = self.get("/xterm/" + f); self.assertEqual((r.status, r.headers["Content-Type"]), (200, kind))
        self.assertEqual(self.get("/xterm/LICENSE").status, 404); self.assertEqual(self.get("/xterm/../index.html").status, 404)


if __name__ == "__main__": unittest.main()
