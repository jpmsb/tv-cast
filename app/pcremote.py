#!/usr/bin/env python3
"""Control of this computer from the phone, with mouse, keyboard, media and volume, through the RemoteDesktop portal of KDE on Wayland.

PcControl, used by the app, checks the requests and passes them to a helper process, this same file, which keeps the session of the portal.
The first time KDE asks whether the control is allowed, and the permission is saved in rd_token."""
import json, os, re, secrets, signal, subprocess, sys, tempfile, threading, time, urllib.parse
from i18n import tr
import pcapps, pcclip

BUTTONS = {"left": 272, "right": 273, "middle": 274}
_K = {"enter": 0xff0d, "backspace": 0xff08, "escape": 0xff1b, "tab": 0xff09, "space": 0x20, "delete": 0xffff,
      "left": 0xff51, "up": 0xff52, "right": 0xff53, "down": 0xff54, "pageup": 0xff55, "pagedown": 0xff56,
      "home": 0xff50, "end": 0xff57, "insert": 0xff63, "print": 0xff61, "menu": 0xff67, **{f"f{n}": 0xffbd + n for n in range(1, 13)}, "super": 0xffeb, "ctrl": 0xffe3, "alt": 0xffe9, "shift": 0xffe1,
      "playpause": 0x1008ff14, "next": 0x1008ff17, "previous": 0x1008ff16,
      "volup": 0x1008ff13, "voldown": 0x1008ff11, "mute": 0x1008ff12}
# shortcuts offered by the page: name -> keys, modifiers first
SHORTCUTS = {n: (n,) for n in ("enter", "backspace", "escape", "tab", "space", "delete", "left", "up", "right", "down",
                                "pageup", "pagedown", "home", "end", "insert", "print", "menu", *(f"f{n}" for n in range(1, 13)), "super", "playpause", "next", "previous", "volup", "voldown", "mute")}
SHORTCUTS.update({"alttab": ("alt", "tab"), "close": ("alt", 0xffc1), "copy": ("ctrl", ord("c")), "paste": ("ctrl", ord("v")),
                  "closetab": ("ctrl", ord("w")), "newtab": ("ctrl", ord("t")),
                  **{n: ("ctrl", ord(c)) for n, c in (("cut", "x"), ("undo", "z"), ("selectall", "a"), ("save", "s"), ("find", "f"))}, "redo": ("ctrl", "shift", ord("z")),
                  "zoomin": ("ctrl", ord("=")), "zoomout": ("ctrl", ord("-")), "zoomreset": ("ctrl", ord("0"))})
ZOOM = {"zoomin": -1, "zoomout": 1}      # wheel steps with Ctrl, only for LibreOffice, where the keys above edit the document
MODS = ("ctrl", "alt", "shift", "super")
POWER = {"lock": ["loginctl", "lock-session"], "suspend": ["systemctl", "suspend"]}


# Windows and cursor: Wayland only lets KWin touch them, with a script that answers over D-Bus. @A@ holds the arguments and @TO@ the address.
KWIN = """const A = @A@; const TV = workspace.screens.find(s => s.name === A.tv);
const rect = g => [g.x, g.y, g.width, g.height], skip = ["kodi", "plasmashell", "xwaylandvideobridge"];
const list = () => workspace.stackingOrder.filter(w => w.normalWindow && !w.skipTaskbar && skip.indexOf(String(w.resourceClass).toLowerCase()) < 0).reverse();
const at = id => workspace.windowList().find(w => String(w.internalId) === id);
const full = w => { const a = workspace.clientArea(KWin.MaximizeArea, w), g = w.frameGeometry; return Math.abs(g.width - a.width) < 3 && Math.abs(g.height - a.height) < 3; };
const old = w => ({id: String(w.internalId), scr: w.output.name, max: full(w), g: rect(w.frameGeometry), min: w.minimized});
let R = {ok: true};
if (!TV && A.op !== "list" && A.op !== "show") R = {ok: false};
else if (A.op === "where") { const c = workspace.cursorPos; R = {ok: true, cur: [c.x, c.y], tv: rect(TV.geometry), geo: list().filter(w => w.output !== TV).map(old)}; }
else if (A.op === "list") R = {ok: true, act: workspace.activeWindow ? String(workspace.activeWindow.desktopFileName || workspace.activeWindow.resourceClass) : "", wins: list().slice(0, 60).map(w => ({id: String(w.internalId), t: String(w.caption).slice(0, 160), app: String(w.desktopFileName || w.resourceClass), tv: w.output === TV, on: w === workspace.activeWindow}))};
else if (A.op === "show") {                             // the TV is showing something else: a window there would not be seen
    const w = at(A.id), nb = workspace.screens.find(s => s !== TV);
    if (!w) R = {ok: false};
    else { w.minimized = false; if (TV && nb && w.output === TV) workspace.sendClientToScreen(w, nb); workspace.activeWindow = w; }
}
else if (A.op === "bring") {
    const w = at(A.id);
    if (!w) R = {ok: false};
    else {
        if (w.output !== TV) R.old = old(w);
        w.minimized = false;
        if (w.output !== TV) workspace.sendClientToScreen(w, TV);
        if (!w.fullScreen && w.maximizable) w.setMaximize(true, true);
        workspace.activeWindow = w;
    }
}
else if (A.op === "leave") {
  const nb = workspace.screens.find(s => s !== TV), c = workspace.cursorPos;
  R = {ok: true, cur: [c.x, c.y], tv: rect(TV.geometry), nb: nb ? rect(nb.geometry) : null};
  for (const o of A.olds) {
    const w = at(o.id), s = workspace.screens.find(s => s.name === o.scr);
    if (!w || !s || w.output !== TV) continue;          // closed, or already taken back
    if (!w.fullScreen) w.setMaximize(false, false);
    workspace.sendClientToScreen(w, s);
    if (!w.fullScreen) { if (o.max) w.setMaximize(true, true); else w.frameGeometry = {x: o.g[0], y: o.g[1], width: o.g[2], height: o.g[3]}; }
    if (o.min) w.minimized = true;
  }
  if (A.all && nb) for (const w of list()) if (w.output === TV) workspace.sendClientToScreen(w, nb);
}
R.n = A.n;
callDBus("@TO@", "/tvcast", "local.tvcast.Pc", "reply", JSON.stringify(R));
"""


def keysym(ch):
    if ch == "\n": return _K["enter"]
    if ch == "\t": return _K["tab"]
    cp = ord(ch)
    if cp < 0x20 or 0x7f <= cp < 0xa0 or 0xd800 <= cp <= 0xdfff: return None
    return cp if cp <= 0xff else 0x01000000 | cp


def site(text):
    """Address typed on the phone. What does not look like one becomes a search, as in Safari. Raises ValueError."""
    t = text.strip() if isinstance(text, str) else ""
    if not t or len(t) > 1000 or any(ord(c) < 32 or ord(c) == 127 for c in t): raise ValueError("site")
    if re.match(r"https?://", t, re.I) and not re.search(r"\s", t): u = t
    elif re.match(r"(file|javascript|data|about|chrome|view-source|blob|ftp)\s*:", t, re.I): raise ValueError("site")
    elif re.fullmatch(r"(localhost|[^\s/?#]+\.[^\s/?#.]{2,}|\d+(\.\d+){3})(:\d+)?([/?#]\S*)?", t, re.I): u = ("http://" if re.match(r"(localhost|\d+(\.\d+){3}|[^/?#:]+\.local)([:/?#]|$)", t, re.I) else "https://") + t      # the router and other devices at home only answer over http
    else: return "https://www.google.com/search?q=" + urllib.parse.quote_plus(t)
    if not urllib.parse.urlsplit(u).hostname: raise ValueError("site")
    return u


def combo(name, mods):
    """Keysyms of a key, a shortcut or a single character, with the modifiers first. They are pressed and released together, so none can get stuck."""
    if not isinstance(name, str) or not isinstance(mods, list) or any(m not in MODS for m in mods): raise ValueError(tr("key"))
    if name in SHORTCUTS: keys = SHORTCUTS[name]
    else:
        keys = (keysym(name.lower() if len(name.lower()) == 1 else name),) if len(name) == 1 else (None,)
        if keys[0] is None: raise ValueError(tr("key"))
        # Accented letters may have no key of their own, and then Shift would not change them.
        if mods == ["shift"] and name.isalpha() and len(name.upper()) == 1: return [keysym(name.upper())]
    if len(keys) > 1 and mods: raise ValueError(tr("key combination"))
    # Ctrl+Alt+F1 to F12 leaves the desktop for a text console, where the phone can no longer help.
    if {"ctrl", "alt"} <= set(mods) and re.fullmatch(r"f\d+", name): raise ValueError(tr("combination that leaves the desktop"))
    return [_K[k] if isinstance(k, str) else k for k in (*(m for m in MODS if m in mods), *keys)]


def parse(d):
    """Checks a request from the network and returns the command for the helper. Raises ValueError."""
    def num(k, lim):
        v = d.get(k, 0)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")): raise ValueError(k)
        return max(-lim, min(lim, round(v)))
    do = d.get("do")
    if do == "mouse":
        click = d.get("click")
        if click not in (None, "left", "right", "middle", "back", "home", "down", "up", "hold"): raise ValueError("click")
        # The touchpad of the page sends "back", a tap with 2 fingers, and "home": here they are the right and middle buttons.
        return {"m": [num("dx", 2000), num("dy", 2000), num("scroll", 12)], "p": [num("px", 4000), num("py", 4000)], "click": {"back": "right", "home": "middle"}.get(click, click)}
    if do == "text":
        ins = d.get("insert") or ""
        if not isinstance(ins, str): raise ValueError("insert")
        return {"del": max(0, num("delete", 200)), "text": ins[:500], "enter": d.get("enter") is True}
    if do == "key":
        return {"key": combo(d.get("name"), d.get("mods") or [])}
    raise ValueError(tr("action"))


class Buttons:
    """Mouse buttons. To drag, "down" holds the left one and "up" releases it, and the page sends "hold" meanwhile.
    After LIMIT seconds without news, as when the Wi-Fi drops or the phone locks, the button is released, so it never gets stuck."""
    LIMIT = 3.0

    def __init__(self, press, now=time.monotonic):
        self.press, self.now = press, now; self.held = False; self.seen = 0.0

    def alive(self): self.seen = self.now()

    def release(self):
        if self.held: self.held = False; self.press(BUTTONS["left"], 0)

    def do(self, click):
        if click == "hold": return
        if click == "down":
            if not self.held: self.alive(); self.held = True; self.press(BUTTONS["left"], 1)
        elif click == "up": self.release()
        else:
            if click == "left": self.release()
            self.press(BUTTONS[click], 1); self.press(BUTTONS[click], 0)

    def tick(self):
        if self.held and self.now() - self.seen > self.LIMIT: self.release()
        return True


class PairGate:
    """Permission for a phone, given on the computer: the phone asks, the app shows a question with a code to compare, and the phone checks the answer."""
    TTL, COOLDOWN = 60.0, 10.0

    def __init__(self, now=time.monotonic):
        self.now = now; self.lock = threading.Lock(); self.cur = None; self.denied = -1e9

    def request(self, ip):
        """Returns the request and whether it is new. Raises ValueError if it cannot ask now."""
        with self.lock:
            c, t = self.cur, self.now()
            if c and c["ok"] is None and t < c["end"]:
                if c["ip"] == ip: return c, False
                raise ValueError(tr("Another request is waiting for an answer on the computer"))
            if t - self.denied < self.COOLDOWN: raise ValueError(tr("Request refused on the computer. Wait a few seconds"))
            self.cur = c = {"id": secrets.token_urlsafe(18), "code": f"{secrets.randbelow(10000):04d}", "ip": ip, "end": t + self.TTL, "ok": None}
            return c, True

    def answer(self, rid, ok):
        with self.lock:
            c = self.cur
            if not c or c["id"] != rid or c["ok"] is not None: return
            c["ok"] = bool(ok) and self.now() < c["end"]
            if c["ok"]: c["end"] = self.now() + 15        # time for the phone to fetch the answer
            else: self.denied = self.now()

    def status(self, rid, ip):
        """One of "wait", "no" and "ok", which is given only once."""
        with self.lock:
            c = self.cur
            if not c or not isinstance(rid, str) or not secrets.compare_digest(rid.encode(), c["id"].encode()) or c["ip"] != ip or self.now() >= c["end"]: return "no"
            if c["ok"] is None: return "wait"
            self.cur = None
            return "ok" if c["ok"] else "no"


class PcControl:
    def __init__(self, on_change=lambda: None):
        self.p = None; self.ready = False; self.error = ""; self.on_change = on_change
        self.lock = threading.Lock(); self.wlock = threading.Lock()   # one for the state and one for writing, which may block
        self.tv_out = lambda: ""; self.tv_on = lambda: True; self.apps = pcapps.Programs(); self.off = False; self.off_t = -9.0; self.waits = {}; self.n = 0; self.tries = 0; self.f_end = 0.0; self.f_on = False        # tv_out: video output of KDE where the TV is

    RETRY = (5, 15, 60)

    @staticmethod
    def allowed():
        import tvcast
        return bool(tvcast.load_cfg().get("rd_token"))

    def start(self, again=False):
        with self.lock:
            if self.p and self.p.poll() is None: return
            if not again: self.tries = 0
            self.ready, self.error = False, ""
            self.p = subprocess.Popen(["setpriv", "--pdeathsig", "TERM", "--", sys.executable, os.path.abspath(__file__)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
            threading.Thread(target=self._read, args=(self.p,), daemon=True).start()

    def _read(self, p):
        t0 = time.monotonic(); refused = False
        for line in p.stdout:
            if p is not self.p: break
            if line.strip() == "@@ready": self.ready = True
            elif line.startswith("@@error "): self.error = line[8:].strip()
            elif line.startswith("@@refused "): self.error = line[10:].strip(); refused = True
            elif line.startswith("@@r "):
                try: d = json.loads(line[4:]); w = self.waits.get(d.pop("n"))
                except (ValueError, KeyError, AttributeError): continue
                if w: w[1] = d; w[0].set()
                continue
            else: continue
            self.on_change()
        p.wait()
        if p is self.p:
            self.ready = False; self.error = self.error or tr("the computer control stopped"); self.on_change()
            if time.monotonic() - t0 > 300: self.tries = 0
            if refused or self.tries >= len(self.RETRY) or not self.allowed(): return        # without a saved permission KDE would keep asking
            wait, self.tries = self.RETRY[self.tries], self.tries + 1; time.sleep(wait)
            if p is self.p: self.start(again=True)

    def stop(self):
        with self.lock:
            p, self.p = self.p, None
        self.ready, self.error = False, ""
        if p:
            p.terminate()                       # before closing the pipe, to release whoever is stuck writing
            try: p.wait(2)
            except subprocess.TimeoutExpired: p.kill()
            try: p.stdin.close()
            except (OSError, ValueError): pass

    def _write(self, cmd):
        with self.wlock: self.p.stdin.write(json.dumps(cmd) + "\n"); self.p.stdin.flush()

    def screen(self, op, timeout=4, **kw):
        """Windows and cursor on the TV screen: "enter" takes the cursor there, "bring" takes the window `id`, "leave" returns what was taken, or every window with `all`. "list" and "show", which only brings the window to the front, also work without the TV."""
        out = self.tv_out()
        if not out and op not in ("list", "show"): return {"ok": False, "error": tr("The computer is not connected to the TV with the HDMI cable")}
        if not self.ready: return {"ok": False, "error": self.error or tr("The computer control is off")}
        with self.lock: self.n += 1; n = self.n
        w = self.waits[n] = [threading.Event(), None]
        try:
            self._write({"tv": out, "op": op, "n": n, **kw})
            if not w[0].wait(timeout) or not w[1]: return {"ok": False, "error": tr("The computer did not answer")}
            return w[1] if w[1].get("ok") else {"ok": False, "error": tr("That window is no longer open") if op in ("bring", "show") else tr("The computer did not answer") if op == "list" else tr("The TV does not appear as a screen on the computer")}
        except (OSError, ValueError, AttributeError): return {"ok": False, "error": tr("the computer control stopped")}
        finally: self.waits.pop(n, None)

    def front(self, i):
        """The window goes to the screen in use: the TV while it shows the computer, otherwise the one of the computer."""
        return self.screen("bring" if self.tv_out() and self.tv_on() else "show", id=i)

    def follow(self, secs=10):
        """The windows that a command of the terminal opens go to the TV while it shows the computer. Watches for a while and gives up."""
        if not self.ready or not self.tv_out() or not self.tv_on(): return
        with self.lock:
            self.f_end = time.monotonic() + secs
            if self.f_on: return
            self.f_on = True
        def watch():
            old = None
            while time.monotonic() < self.f_end and self.ready and self.tv_on():
                r = self.screen("list")
                if r["ok"]:
                    if old is not None:
                        for w in r["wins"]:
                            if w["id"] not in old and not w["tv"]: self.screen("bring", id=w["id"])
                    old = (old or set()) | {w["id"] for w in r["wins"]}
                time.sleep(0.5)
            with self.lock: self.f_on = False
        threading.Thread(target=watch, daemon=True).start()

    @staticmethod
    def default(what):
        """Identifier of the default browser or file manager, or ''."""
        try: app = subprocess.run(["xdg-mime", "query", "default", "inode/directory"] if what == "files" else ["xdg-settings", "get", "default-web-browser"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError): return ""
        return app if pcapps.ID.fullmatch(app) else ""

    def starters(self): return [i for i in (self.default("web"), self.default("files"), "systemsettings.desktop") if self.apps.get(i)]

    def open(self, d):
        """Opens a site or a program of the menu, or brings its window if it is already open. Only these: the phone does not choose commands."""
        url = wm = ""
        if d.get("what") == "app":
            a = self.apps.get(d.get("id"))
            if not a: return {"ok": False, "error": tr("That program is no longer on the computer")}
            app, wm = a["id"], a["wm"].lower()
        elif d.get("what") == "site":
            try: url = site(d.get("url"))
            except ValueError: return {"ok": False, "error": tr("Invalid address")}
            app = self.default("web")
            if not app: return {"ok": False, "error": tr("Could not find the default program on the computer")}
        else: return {"ok": False, "error": tr("invalid request")}
        name = app[:-8].lower(); names = {name, name.split(".")[-1], wm} - {""}; mine = lambda w: w["app"].lower() in names
        r = self.screen("list")
        if not r["ok"]: return r
        ids = {w["id"] for w in r["wins"]}; old = {w["id"] for w in r["wins"] if mine(w)}
        if not old or url:
            try: subprocess.run(["kstart", "--application", app[:-8], *(["--url", url] if url else [])], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
            except (OSError, subprocess.SubprocessError): return {"ok": False, "error": tr("Could not open the program")}
        t = time.monotonic()
        while (dt := time.monotonic() - t) < 9:          # the new window, or the old one when the site opens in a tab. Some programs use another name in the window
            r = self.screen("list"); now = r.get("wins", []) if r["ok"] else []
            w = next((w for w in now if w["id"] not in ids and (mine(w) or dt > 2.5 and not old)), None) or (next((w for w in now if w["id"] in old), None) if dt > (1.2 if url else 0) else None)
            if w: return self.front(w["id"])
            time.sleep(0.3)
        return {"ok": False, "error": tr("The program is taking long to open. Look at the open windows in a moment")}

    def active(self):
        """Program of the active window, '' without one, or None if the computer did not answer."""
        r = self.screen("list"); return r.get("act", "") if r["ok"] else None

    def office(self):
        """Whether the active window is of LibreOffice. The answer lasts for the steps of one gesture."""
        now = time.monotonic()
        if now - self.off_t > 1.5: self.off = (self.active() or "").lower().startswith(("libreoffice", "soffice"))
        self.off_t = now; return self.off

    def handle(self, d):
        if d.get("do") == "open": return self.open(d)
        if d.get("do") == "wins": return self.screen("list")
        if d.get("do") == "apps": return {"ok": True, "apps": [[a["id"], a["name"], a["find"]] for a in self.apps.all().values()]}
        if d.get("do") == "win":
            if not isinstance(d.get("id"), str) or not re.fullmatch(r"\{?[0-9a-fA-F-]{8,40}\}?", d["id"]): return {"ok": False, "error": tr("invalid window")}
            return self.front(d["id"])
        if d.get("do") == "power":
            if d.get("what") not in POWER: return {"ok": False, "error": tr("invalid power action")}
            subprocess.Popen(POWER[d["what"]])
            return {"ok": True}
        try: cmd = parse(d)
        except (ValueError, TypeError, OverflowError) as e: return {"ok": False, "error": tr("invalid value: {name}", name=e)}
        if d.get("do") == "key" and d["name"] in ("zoomin", "zoomout", "zoomreset") and self.office():
            if d["name"] not in ZOOM: return {"ok": False, "error": tr("LibreOffice has no shortcut for the normal size")}
            cmd = {"zoom": ZOOM[d["name"]]}
        if d.get("do") == "key" and d["name"] in ("copy", "paste") and self.ready:
            term = pcclip.terminal(self.active() or "")
            if term == "old" and d["name"] == "copy": return {"ok": False, "error": tr("This terminal copies what you select with the mouse")}
            if term: cmd = {"key": combo("insert", ["shift"]) if term == "old" else combo("c" if d["name"] == "copy" else "v", ["ctrl", "shift"])}
        if not self.ready: return {"ok": False, "error": self.error or tr("Allow the control in the KDE dialog, on the computer")}
        try:
            self._write(cmd)
        except (OSError, ValueError, AttributeError): return {"ok": False, "error": tr("the computer control stopped")}
        return {"ok": True}


# ---------- helper process ----------
def helper():
    import dbus, dbus.mainloop.glib, dbus.service
    from gi.repository import GLib
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tvcast
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus(); loop = GLib.MainLoop()
    obj = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
    rd = dbus.Interface(obj, "org.freedesktop.portal.RemoteDesktop")
    me = bus.get_unique_name()[1:].replace(".", "_")

    def fail(msg, kind="error"): print(f"@@{kind} {msg}", flush=True); sys.exit(1)

    def call(method, *args, opts):
        tok = f"tvpc{os.getpid()}_{time.monotonic_ns()}"
        out = {}
        def on(code, results): out.update(code=code, r=results); loop.quit()
        m = bus.add_signal_receiver(on, "Response", "org.freedesktop.portal.Request", path=f"/org/freedesktop/portal/desktop/request/{me}/{tok}")
        opts["handle_token"] = tok
        method(*args, opts); loop.run(); m.remove()
        if out.get("code") == 1: fail(tr("computer control denied in KDE"), "refused")
        if out.get("code") != 0: fail(tr("KDE did not answer the control request"))
        return out["r"]

    try:
        sess = call(rd.CreateSession, opts={"session_handle_token": f"tvpcs{os.getpid()}"})["session_handle"]
        o = {"types": dbus.UInt32(3), "persist_mode": dbus.UInt32(2)}
        saved = tvcast.load_cfg().get("rd_token")
        if saved: o["restore_token"] = saved
        call(rd.SelectDevices, sess, opts=o)
        r = call(rd.Start, sess, "", opts={})
    except dbus.DBusException as e:
        fail(tr("remote control portal unavailable: {error}", error=str(e)[:100]))
    if "restore_token" in r: tvcast.save_cfg(rd_token=str(r["restore_token"]))
    if int(r.get("devices", 0)) & 3 != 3: fail(tr("KDE did not allow mouse and keyboard"))
    none = dbus.Dictionary({}, signature="sv")

    def key(sym, down): rd.NotifyKeyboardKeysym(sess, none, dbus.Int32(sym), dbus.UInt32(down))

    def tap(syms):
        down = []
        try:
            for s in syms: key(s, 1); down.append(s)
        finally:                       # never leaves a key pressed
            for s in reversed(down): key(s, 0)

    btn = Buttons(lambda b, st: rd.NotifyPointerButton(sess, none, dbus.Int32(b), dbus.UInt32(st)))

    kq = []; olds = {}; geo = {}; seq = [0]; home = []          # requests to KWin, one at a time; olds: where each window on the TV came from; geo: how windows were before the taskbar moved; home: where the cursor was

    class Reply(dbus.service.Object):
        @dbus.service.method("local.tvcast.Pc", in_signature="s", out_signature="", sender_keyword="sender")
        def reply(self, text, sender=None):
            if sender == bus.get_name_owner("org.kde.KWin") and kq:
                r = json.loads(str(text))
                if r.get("n") == kq[0]["a"]["n"]: done(kq[0], r)          # a late answer to an expired request must not go to the next one
    keep = Reply(bus, "/tvcast")

    def kwin(op, cb, **a):
        seq[0] += 1; kq.append({"op": op, "cb": cb, "a": {**a, "n": seq[0]}})
        if len(kq) == 1: step()

    def step():
        q = kq[0]; fd, path = tempfile.mkstemp(suffix=".js"); q["path"] = path; q["name"] = f"tvcast-pc-{os.getpid()}-{time.monotonic_ns()}"
        with os.fdopen(fd, "w") as f: f.write(KWIN.replace("@TO@", bus.get_unique_name()).replace("@A@", json.dumps({"op": q["op"], **q["a"]})))
        q["t"] = GLib.timeout_add(2500, lambda: (done(q, {"ok": False}, True), False)[1])
        try:
            i = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting"), "org.kde.kwin.Scripting").loadScript(path, q["name"], signature="ss")
            dbus.Interface(bus.get_object("org.kde.KWin", f"/Scripting/Script{int(i)}"), "org.kde.kwin.Script").run(ignore_reply=True)
        except dbus.DBusException as e: print("warning:", str(e)[:120], file=sys.stderr, flush=True); GLib.idle_add(lambda: (done(q, {"ok": False}), False)[1])

    def done(q, r, late=False):
        if not kq or kq[0] is not q: return
        kq.pop(0)
        if not late: GLib.source_remove(q["t"])
        try: os.unlink(q["path"])
        except OSError: pass
        try: bus.call_async("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", (q["name"],), None, None)
        except dbus.DBusException: pass
        if kq: GLib.idle_add(lambda: (step(), False)[1])
        q["cb"](r)

    def screen(c):
        op, tv = c["op"], c["tv"]
        def ans(r): print("@@r " + json.dumps({**{k: v for k, v in r.items() if k in ("ok", "wins", "act")}, "n": c["n"]}), flush=True)
        if op == "enter":
            def move(r):
                if r.get("ok"):
                    (x, y), (gx, gy, gw, gh) = r["cur"], r["tv"]
                    if not geo: geo.update((o["id"], o) for o in r["geo"])
                    if not (gx <= x < gx + gw and gy <= y < gy + gh): home[:] = (x, y); rd.NotifyPointerMotion(sess, none, gx + gw / 2 - x, gy + gh / 2 - y)
                ans(r)
            kwin("where", move, tv=tv)
        elif op == "bring":
            def brought(r):
                if r.get("old"): olds[c["id"]] = geo.pop(c["id"], None) or r["old"]          # the position from before the taskbar changed screens
                ans(r)
            kwin("bring", brought, tv=tv, id=c["id"])
        elif op == "leave":
            back = list(olds.values())
            def left(r):                     # with the same picture on both there is no other screen, and all this waits for it. The cursor also goes back, because new programs open on its screen
                if r.get("ok") and not r.get("nb"): return ans(r)
                if r.get("ok"):
                    (x, y), (gx, gy, gw, gh), (nx, ny, nw, nh) = r["cur"], r["tv"], r["nb"]; h = home or (nx + nw / 2, ny + nh / 2)
                    if gx <= x < gx + gw and gy <= y < gy + gh: rd.NotifyPointerMotion(sess, none, h[0] - x, h[1] - y)
                olds.clear(); geo.clear(); home.clear(); ans(r)
            kwin("leave", left, tv=tv, olds=back, all=c.get("all", False))
        elif op == "show": olds.pop(c["id"], None); kwin("show", ans, tv=tv, id=c["id"])
        else: kwin("list", ans, tv=tv)

    def run(c):
        if "tv" in c: return screen(c)
        if "m" in c:
            btn.alive()
            dx, dy, sc = c["m"]
            if dx or dy: rd.NotifyPointerMotion(sess, none, float(dx), float(dy))
            if sc: rd.NotifyPointerAxisDiscrete(sess, none, dbus.UInt32(0), dbus.Int32(sc))
            px, py = c.get("p") or (0, 0)          # smooth scroll, in points, on both axes
            if px or py: rd.NotifyPointerAxis(sess, none, float(px), -float(py))       # measured in KDE: only the vertical axis is inverted
            if c.get("click"): btn.do(c["click"])
        elif "zoom" in c:
            key(_K["ctrl"], 1)
            try: rd.NotifyPointerAxisDiscrete(sess, none, dbus.UInt32(0), dbus.Int32(c["zoom"]))
            finally: key(_K["ctrl"], 0)
        elif "key" in c:
            tap(c["key"])
        else:
            for _ in range(c.get("del", 0)): tap([_K["backspace"]])
            for ch in c.get("text", ""):
                s = keysym(ch)
                if s is not None: tap([s])
            if c.get("enter"): tap([_K["enter"]])

    buf = bytearray()
    def on_stdin(fd, cond):
        data = os.read(fd, 65536)
        if not data: loop.quit(); return False
        buf.extend(data)
        while b"\n" in buf:
            i = buf.index(b"\n"); line = bytes(buf[:i]); del buf[:i + 1]
            try: run(json.loads(line))
            except Exception as e: print("warning:", str(e)[:120], file=sys.stderr, flush=True)
        return True

    GLib.io_add_watch(0, GLib.IO_IN | GLib.IO_HUP, on_stdin)
    bus.add_signal_receiver(lambda *a: (print("@@refused " + tr("the control was ended in KDE"), flush=True), loop.quit()), "Closed", "org.freedesktop.portal.Session", path=sess)
    GLib.timeout_add(500, btn.tick)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, loop.quit)      # no traceback after Ctrl+C in the terminal
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, loop.quit)     # the normal way out, which releases the button
    print("@@ready", flush=True)
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    try: btn.release()
    except dbus.DBusException: pass          # KDE already closed the session


if __name__ == "__main__":
    helper()
