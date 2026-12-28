#!/usr/bin/env python3
"""Bluetooth of this computer for the phone, through BlueZ.

Bluetooth, used by the app, starts a helper process, this same file, while a phone looks at the list. The helper answers the questions of a pairing, which BlueZ asks over D-Bus."""
import json, os, re, subprocess, sys, threading, time

DEV = re.compile(r"/org/bluez/hci\d+/dev_[0-9A-F_]{17}")
CMDS = ("power", "scan", "pair", "connect", "disconnect", "remove", "answer")


class Bluetooth:
    IDLE = 45           # seconds without a phone before the helper ends, which also ends the search

    def __init__(self, cmd=None): self.cmd = cmd or [sys.executable, os.path.abspath(__file__)]; self.cv = threading.Condition(); self.p = None; self.state = None; self.ver = 0; self.seen = 0.0

    def _start(self):
        self.seen = time.monotonic()
        if self.p: return
        self.state = None; self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
        for f in (self._read, self._watch): threading.Thread(target=f, args=(self.p,), daemon=True).start()

    def _read(self, p):
        for line in p.stdout:
            try: d = json.loads(line)
            except ValueError: continue
            with self.cv:
                if p is self.p: self.state = d; self.ver += 1; self.cv.notify_all()
        with self.cv:
            if p is self.p: self.p = None; self.ver += 1; self.cv.notify_all()
        p.wait()

    def _watch(self, p):
        while p is self.p:
            time.sleep(5)
            if time.monotonic() - self.seen > self.IDLE: self.stop(p)

    def stop(self, only=None):
        """Closing the input ends the helper."""
        with self.cv:
            p = self.p
            if not p or only and p is not only: return
            self.p = None; self.cv.notify_all()
        try: p.stdin.close()
        except OSError: pass
        try: p.wait(2)
        except subprocess.TimeoutExpired: p.terminate()

    def wait(self, ver=None, timeout=20):
        """The state, as soon as it is not the one the phone already has. None when Bluetooth does not answer."""
        with self.cv:
            self._start(); self.cv.wait_for(lambda: self.state is not None and self.ver != ver or not self.p, timeout if self.state else 6)
            self.seen = time.monotonic(); return {**self.state, "ver": self.ver} if self.state and self.p else None

    def send(self, d):
        """Checks a request from the network and passes it on. Raises ValueError."""
        c = {"cmd": d.get("cmd")}
        if c["cmd"] not in CMDS: raise ValueError("cmd")
        if c["cmd"] in ("power", "scan", "answer"):
            if not isinstance(d.get("on"), bool): raise ValueError("on")
            c["on"] = d["on"]
        else:
            if not isinstance(d.get("id"), str) or not DEV.fullmatch(d["id"]): raise ValueError("id")
            c["id"] = d["id"]
        if c["cmd"] == "answer":
            if type(d.get("n")) is not int or not isinstance(d.get("pin", ""), str) or len(d.get("pin", "")) > 16: raise ValueError("pin")
            c.update(n=d["n"], pin=d.get("pin", ""))
        with self.cv:
            self._start(); p = self.p
            try: p.stdin.write(json.dumps(c) + "\n"); p.stdin.flush()
            except (OSError, ValueError): return False
        return True


# ---------- helper process ----------
def helper():
    import dbus, dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    DBusGMainLoop(set_as_default=True); bus = dbus.SystemBus(); loop = GLib.MainLoop()
    A, D, B, PROPS, OM = "org.bluez.Adapter1", "org.bluez.Device1", "org.bluez.Battery1", "org.freedesktop.DBus.Properties", "org.freedesktop.DBus.ObjectManager"
    objs = {}; st = {"busy": {}, "ask": None, "err": {"n": int(time.time()), "why": "", "id": ""}, "scan": False}; ask = {"n": 0, "yes": None, "no": None}; sent = [None, 0, 0]
    obj = lambda path, iface: dbus.Interface(bus.get_object("org.bluez", path, introspect=False), iface)
    adapter = lambda: next((p for p in sorted(objs) if A in objs[p]), None)

    class Refused(dbus.DBusException): _dbus_error_name = "org.bluez.Error.Rejected"
    class Canceled(dbus.DBusException): _dbus_error_name = "org.bluez.Error.Canceled"

    def show():
        sent[1] = 0; a = adapter(); ad = objs[a][A] if a else {}; devs = []
        for p, i in objs.items():
            d = i.get(D)
            if not d or not a or not p.startswith(a + "/"): continue
            paired = bool(d.get("Paired")); name = str(d.get("Name") or "")
            if not paired and not name: continue            # an address alone says nothing to a person
            devs.append({"id": p, "name": str(d.get("Alias") or name), "icon": str(d.get("Icon") or ""), "paired": paired, "on": bool(d.get("Connected")), "near": "RSSI" in d, "rssi": int(d.get("RSSI", -200)) // 8, "bat": int(i[B]["Percentage"]) if B in i and "Percentage" in i[B] else None})
        devs.sort(key=lambda x: (not x["on"], not x["paired"], x["name"].lower()))
        o = json.dumps({"adapter": bool(a), "on": bool(ad.get("Powered")), "scan": bool(st["scan"] and ad.get("Discovering")), "devs": [{k: v for k, v in x.items() if k != "rssi"} for x in devs], "busy": st["busy"], "ask": st["ask"], "err": st["err"]}, ensure_ascii=False)
        if o != sent[0]: sent[0] = o; print(o, flush=True)
        return False

    def soon():
        if not sent[1]: sent[1] = GLib.timeout_add(150, show)           # the signal of each device changes all the time

    def failed(path, op):
        def f(e):
            st["busy"].pop(path, None); n = (e.get_dbus_name() or "").split(".")[-1]
            if not (op == "pair" and n in ("AuthenticationCanceled", "AuthenticationRejected") and st.pop("mine", None)): st["err"] = {"n": st["err"]["n"] + 1, "why": n, "id": path, "op": op}
            drop(path); soon()
        return f

    def drop(path=None):
        """The question, or only the one of this device, is over: whoever still waits for the answer is told no."""
        if path and (not st["ask"] or st["ask"]["id"] != path): return
        no, ask["yes"], ask["no"], st["ask"] = ask["no"], None, None, None
        if no: no(Canceled())
        soon()

    def question(path, kind, code, yes, no):
        drop(); ask["n"] += 1; ask.update(yes=yes, no=no); st["ask"] = {"n": ask["n"], "id": str(path), "kind": kind, "code": code}; soon()

    class Agent(dbus.service.Object):
        IFACE = "org.bluez.Agent1"
        def _mine(self, d, no):
            """Only the pairing that a phone started here gets an answer."""
            if st["busy"].get(str(d)) == "pair": return True
            no(Refused()); return False
        @dbus.service.method(IFACE, in_signature="", out_signature="")
        def Release(self): pass
        @dbus.service.method(IFACE, in_signature="", out_signature="")
        def Cancel(self): ask.update(yes=None, no=None); drop()
        @dbus.service.method(IFACE, in_signature="o", out_signature="s", async_callbacks=("yes", "no"))
        def RequestPinCode(self, d, yes, no):
            if self._mine(d, no): question(d, "pin", "0000", lambda v: yes(v or "0000"), no)
        @dbus.service.method(IFACE, in_signature="o", out_signature="u", async_callbacks=("yes", "no"))
        def RequestPasskey(self, d, yes, no):
            if self._mine(d, no): question(d, "pin", "", lambda v: yes(dbus.UInt32(int(v))) if v.isdigit() and len(v) <= 6 else no(Refused()), no)
        @dbus.service.method(IFACE, in_signature="ou", out_signature="", async_callbacks=("yes", "no"))
        def RequestConfirmation(self, d, code, yes, no):
            if self._mine(d, no): question(d, "confirm", f"{int(code):06d}", lambda v: yes(), no)
        @dbus.service.method(IFACE, in_signature="o", out_signature="", async_callbacks=("yes", "no"))
        def RequestAuthorization(self, d, yes, no):
            if self._mine(d, no): yes()             # the pairing itself was asked on the phone
        @dbus.service.method(IFACE, in_signature="os", out_signature="", async_callbacks=("yes", "no"))
        def AuthorizeService(self, d, uuid, yes, no):
            if self._mine(d, no): yes()
        @dbus.service.method(IFACE, in_signature="os", out_signature="")
        def DisplayPinCode(self, d, code): question(d, "show", str(code), None, None)
        @dbus.service.method(IFACE, in_signature="ouq", out_signature="")
        def DisplayPasskey(self, d, code, entered):
            if not st["ask"] or st["ask"]["code"] != f"{int(code):06d}": question(d, "show", f"{int(code):06d}", None, None)

    def scan(on):
        a = adapter(); st["scan"] = on
        if a: obj(a, A).get_dbus_method("StartDiscovery" if on else "StopDiscovery")(reply_handler=soon, error_handler=lambda e: soon())

    def run(c):
        op, path, a = c["cmd"], c.get("id"), adapter()
        if op == "answer":
            if not st["ask"] or c["n"] != st["ask"]["n"]: return
            yes, no, path = ask["yes"], ask["no"], st["ask"]["id"]; ask.update(yes=None, no=None); st["ask"] = None
            if c["on"] and yes: yes(c["pin"])
            elif not c["on"]:
                st["mine"] = True
                if no: no(Refused())
                else: obj(path, D).CancelPairing(reply_handler=lambda: None, error_handler=lambda e: None)
        elif not a: return
        elif op == "power":
            if st["busy"].get(a): return
            st["busy"][a] = op; st["scan"] = st["scan"] and c["on"]
            def done(): st["busy"].pop(a, None); soon()
            obj(a, PROPS).Set(A, "Powered", dbus.Boolean(c["on"], variant_level=1), reply_handler=done, error_handler=failed(a, op), timeout=15)
        elif op == "scan":
            scan(c["on"])
            if st.get("t"): GLib.source_remove(st.pop("t"))
            if c["on"]: st["t"] = GLib.timeout_add_seconds(60, lambda: (st.pop("t", None), scan(False)) and False)
        elif path not in objs or D not in objs[path] or path in st["busy"]: return
        elif op == "remove":
            st["busy"][path] = op; obj(a, A).RemoveDevice(dbus.ObjectPath(path), reply_handler=lambda: (st["busy"].pop(path, None), soon()), error_handler=failed(path, op))
        elif op == "disconnect":
            st["busy"][path] = op; obj(path, D).Disconnect(reply_handler=lambda: (st["busy"].pop(path, None), soon()), error_handler=failed(path, op), timeout=20)
        else:
            def connected(): st["busy"].pop(path, None); soon()
            def connect(): st["busy"][path] = "connect"; soon(); obj(path, D).Connect(reply_handler=connected, error_handler=failed(path, "connect"), timeout=40)
            def paired():
                drop(path); obj(path, PROPS).Set(D, "Trusted", dbus.Boolean(True, variant_level=1), reply_handler=lambda: None, error_handler=lambda e: None); connect()       # trusted devices connect again on their own
            if op == "connect": connect()
            else: st.pop("mine", None); st["busy"][path] = op; obj(path, D).Pair(reply_handler=paired, error_handler=failed(path, op), timeout=70)
        soon()

    def added(p, i): objs.setdefault(str(p), {}).update({str(k): dict(v) for k, v in i.items()}); soon()
    def removed(p, names):
        for n in names: objs.get(str(p), {}).pop(str(n), None)
        if not objs.get(str(p)): objs.pop(str(p), None); st["busy"].pop(str(p), None)
        soon()
    def changed(iface, new, gone, path=None):
        o = objs.setdefault(str(path), {}).setdefault(str(iface), {}); o.update(new)
        for k in gone: o.pop(k, None)
        soon()
    def load():
        try: found = obj("/", OM).GetManagedObjects(timeout=5)
        except dbus.DBusException: found = {}
        objs.clear()
        for p, i in found.items(): added(p, i)
        if found:
            try: obj("/org/bluez", "org.bluez.AgentManager1").RegisterAgent(dbus.ObjectPath("/tvcast/bt"), "KeyboardDisplay")
            except dbus.DBusException as e:
                if not (e.get_dbus_name() or "").endswith("AlreadyExists"): print(e, file=sys.stderr)
        show()
    first = [True]
    def owner(name):               # the service stopped or came back. The first call only tells what load already found
        if first.pop() if first else False:
            if objs or not name: return
        st["busy"].clear(); drop()
        if name: load()
        else: objs.clear(); show()
    agent = Agent(bus, "/tvcast/bt")
    bus.add_signal_receiver(added, "InterfacesAdded", OM, "org.bluez"); bus.add_signal_receiver(removed, "InterfacesRemoved", OM, "org.bluez")
    bus.add_signal_receiver(changed, "PropertiesChanged", PROPS, "org.bluez", path_keyword="path"); load(); bus.watch_name_owner("org.bluez", owner)

    rest = [b""]
    def typed(fd, cond):
        d = os.read(fd, 65536)
        if not d: loop.quit(); return False
        *lines, rest[0] = (rest[0] + d).split(b"\n")
        for line in lines:
            try: run(json.loads(line))
            except (ValueError, KeyError, dbus.DBusException) as e: print(e, file=sys.stderr)
        return True
    GLib.io_add_watch(0, GLib.IO_IN | GLib.IO_HUP, typed); loop.run()


if __name__ == "__main__": helper()
