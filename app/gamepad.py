"""A game controller connected to this computer, used as a remote of the TV.

It is only read while it commands something. As soon as another program opens the controller, such as a game, it belongs to that
program until it closes."""
import ctypes, fcntl, os, select, struct, threading, time
from pathlib import Path

from i18n import tr

SYS, DEV = Path("/sys/class/input"), Path("/dev")
EVENT = struct.Struct("llHHi"); KEY, ABS = 1, 3
# by position, the same on every brand: ok is the lower button and back is the right one. The last lines are pads that send the arrows as keys
BUTTONS = {304: "ok", 305: "back", 310: "voldown", 311: "volup", 312: "rewind", 313: "forward", 315: "menu", 316: "home", 318: "click",
           544: "up", 545: "down", 546: "left", 547: "right",
           103: "up", 108: "down", 105: "left", 106: "right", 407: "volup", 412: "voldown"}
ARROWS = ("up", "down", "left", "right")
REPEAT = {*ARROWS, "volup", "voldown"}; FIRST, NEXT = 0.4, 0.11          # seconds, the same as holding a button in the window
SPEED = 1500        # pixels per second of the cursor with the stick at the end
AIM = 10            # seconds in which ok clicks where the cursor is, after it moves
QUIET = {"kwin_wayland"}          # keeps every input device open and does not play
ACTIVE = ("tv", "kodi", "wake")
WATCH = 0x4 | 0x8 | 0x10 | 0x20 | 0x100 | 0x200        # inotify: attributes, close, open, create and delete


def bits(text):
    n = 0
    for w in text.split(): n = n << 64 | int(w, 16)
    return n


def find(sys=SYS, dev=DEV):
    """The connected controllers: name, file of the events and other files of the same controller."""
    out = []
    for e in sorted(sys.glob("event*"), key=lambda p: int(p.name[5:])):
        d = e / "device"
        try:
            if not bits((d / "capabilities/key").read_text()) >> 304 & 1 or "/devices/virtual/input/" in str(e.resolve()): continue       # those are made by programs, from a real one
            name = (d / "name").read_text().strip()
        except (OSError, ValueError): continue
        out.append((name, dev / "input" / e.name, [*(dev / "input" / p.name for p in d.glob("js*")), *(dev / p.name for p in d.glob("device/hidraw/*"))]))
    return out


def user_of(files, proc=Path("/proc")):
    """Name of another program that has one of the files open, or an empty text."""
    want = {str(f) for f in files}
    for p in proc.iterdir():
        if not p.name.isdigit() or int(p.name) == os.getpid(): continue
        try: fds = os.listdir(p / "fd")
        except OSError: continue
        for f in fds:
            try:
                if os.readlink(p / "fd" / f) in want and (n := (p / "comm").read_text(errors="replace").strip()) not in QUIET: return n
            except OSError: pass
    return ""


class Decoder:
    """Turns the events of one controller into names pressed and released, and keeps the position of the right stick."""
    def __init__(self, keys, axes):
        """`axes` has the lowest and the highest value of each axis. The current one is left out: it is wrong until the first event."""
        self.range = {c: (a, b) for c, (a, b) in axes.items() if b > a}; r = self.range
        self.aim = (3, 4) if 3 in r and 4 in r else (2, 5) if 2 in r and 5 in r else None
        self.trig = {10: "rewind", 9: "forward"} if 9 in r and 10 in r else {} if keys >> 312 & 1 else {2: "rewind", 5: "forward"} if self.aim == (3, 4) else {}
        self.rest()

    def rest(self): self.at = {0: 0.0, 1: 0.0}; self.right = [0.0, 0.0]; self.held = {}; self.stick = None

    def part(self, c, v): a, b = self.range[c]; return (v - a) / (b - a)

    def _set(self, source, name):
        """What `source` presses now, which may be nothing. The same name from two sources, such as the stick and the pad, counts once."""
        old = self.held.get(source); out = []
        if old == name: return out
        self.held.pop(source, None)
        if old and old not in self.held.values(): out.append((old, False))
        if name:
            if name not in self.held.values(): out.append((name, True))
            self.held[source] = name
        return out

    def feed(self, kind, code, v):
        if kind == KEY: return self._set(code, BUTTONS[code] if v else None) if code in BUTTONS else []
        if kind == 0 and code == 3: self.rest(); return [(n, False) for n in BUTTONS.values()]         # events were lost
        if kind != ABS: return []
        if code in (16, 17): return self._set(code, ARROWS[(code == 16) * 2 + (v > 0)] if v else None)
        if code not in self.range: return []
        if code in self.trig: p = self.part(code, v); return self._set(code, self.trig[code] if p > (.3 if code in self.held else .5) else None)
        if self.aim and code in self.aim: self.right[self.aim.index(code)] = self.part(code, v) * 2 - 1; return []
        if code in self.at: self.at[code] = self.part(code, v) * 2 - 1; return self._set("stick", self._arrow())
        return []

    def _arrow(self):
        x, y = self.at[0], self.at[1]; now = {"left": -x, "right": x, "up": -y, "down": y}
        if self.stick and now[self.stick] > .4: return self.stick
        n = max(now, key=now.get); self.stick = n if now[n] > .6 else None; return self.stick

    def pull(self):
        """Speed of the cursor on each axis, from -1 to 1: slow near the center, to be precise."""
        x, y = self.right; m = (x * x + y * y) ** .5
        if m < .18: return 0.0, 0.0
        k = ((min(m, 1) - .18) / .82) ** 2 / m; return x * k, y * k


class Pad:
    def __init__(self, name, path, others): self.name = name; self.path = path; self.others = others; self.fd = -1; self.dec = None; self.by = self.raw = ""; self.denied = self.alone = False

    def open(self):
        try: self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC); self.denied = False
        except PermissionError: self.denied = True; return
        except OSError: return
        axes = {}
        try:
            d = SYS / self.path.name / "device/capabilities"; keys, has = bits((d / "key").read_text()), bits((d / "abs").read_text())
            for c in (0, 1, 2, 3, 4, 5, 9, 10):
                if has >> c & 1: axes[c] = struct.unpack("6i", fcntl.ioctl(self.fd, 0x80184540 + c, bytes(24)))[1:3]
        except (OSError, ValueError): self.close(); return
        self.dec = Decoder(keys, axes)

    def close(self):
        if self.fd >= 0: os.close(self.fd)
        self.fd = -1; self.dec = None; self.alone = False

    def take(self, alone):
        """With `alone` nobody else receives the buttons, except a program that reads the hidraw file, such as Steam: the system cannot hide it."""
        if self.fd < 0 or alone == self.alone or alone and self.by and not self.calm(): return          # the other program would not see the button go up
        try: fcntl.ioctl(self.fd, 0x40044590, int(alone)); self.alone = alone
        except OSError: pass

    def calm(self):
        """Nothing is held on the controller."""
        try:
            if int.from_bytes(fcntl.ioctl(self.fd, 0x80604518, bytes(96)), "little") >> 256: return False
            for c in (*self.dec.range, 16, 17):
                v, a, b = struct.unpack("6i", fcntl.ioctl(self.fd, 0x80184540 + c, bytes(24)))[:3]
                if b > a and (abs(v) if c > 15 else (v - a) / (b - a) if c in self.dec.trig or c in (9, 10) or c in (2, 5) and self.dec.aim != (2, 5) else abs((v - a) / (b - a) * 2 - 1)) > .35: return False
        except OSError: return False
        return True

    def read(self):
        """The events that arrived. OSError when the controller is gone."""
        b = os.read(self.fd, EVENT.size * 64)
        for i in range(0, len(b) - EVENT.size + 1, EVENT.size): yield EVENT.unpack_from(b, i)[2:]


class Gamepad:
    """`role` tells what the controller commands now: tv, kodi or wake, which is a TV that is off and that the home button turns on. Any
    other answer leaves it alone. With `first` the TV keeps the controller even if a game is open, but only while `app` says that it shows one. `press` receives a name and the role, `move` the pixels of the cursor. All are called from the thread that reads."""
    def __init__(self, role, press, move, changed):
        self.role, self.press, self.move, self.changed = role, press, move, changed
        self.lock = threading.Lock(); self.run = None; self.first = False; self.app = lambda: True; self.shown = {"name": "", "role": "", "by": "", "raw": "", "denied": False}

    def start(self):
        with self.lock:
            if self.run: return
            self.run = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK); threading.Thread(target=self._loop, args=(self.run,), daemon=True).start()

    def stop(self):
        with self.lock:
            r, self.run = self.run, None
            if r: os.write(r[1], b"x")

    def _show(self, pads, role):
        """The one that commands comes first, then one that another program uses."""
        p = min(pads, key=lambda p: (bool(p.by) and not p.alone, p.denied, not p.alone or not p.raw), default=None)
        s = {"name": p.name if p else "", "role": role if p else "", "by": p.by if p and not p.alone else "", "raw": p.raw if p and p.alone else "", "denied": bool(p and p.denied)}
        if s != self.shown: self.shown = s; self.changed()

    def _loop(self, run):
        libc = ctypes.CDLL(None, use_errno=True); ino = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC); seen = set(); pads = []; role = ""
        def watch(p):
            if ino >= 0 and p not in seen and libc.inotify_add_watch(ino, os.fsencode(p), WATCH) >= 0: seen.add(p)
        watch(DEV / "input"); look = 0.0; ask = 0.0; reps = {}; aimed = -1e9; rest = [0.0, 0.0]; last = time.monotonic()
        try:
            while self.run is run:
                now = time.monotonic()
                if now >= look:
                    look = now + (60 if ino >= 0 else 3); have = {(p.name, p.path): p for p in pads}; pads = []
                    for n, path, others in find():
                        p = have.pop((n, path), None) or Pad(n, path, others); p.others = others; p.by = user_of([path, *others]); p.raw = user_of([o for o in others if "hidraw" in o.name]) if p.by else ""; pads.append(p)
                        for f in others: watch(f)
                    for p in have.values(): p.close(); reps.clear()
                    seen &= {DEV / "input", *(f for p in pads for f in p.others)}; ask = 0.0
                if now >= ask:
                    ask = now + .4 if pads else look; new = self.role() if pads else ""
                    if new != role: role = new; reps.clear(); aimed = -1e9
                    first = self.first and role == "tv" and self.app()
                    for p in pads:
                        want = role in ACTIVE and (first or not p.by)
                        if want and p.fd < 0: p.open()
                        elif not want and p.fd >= 0: p.close(); reps.clear(); aimed = -1e9            # what was held is not seen going up
                        p.take(first)
                    self._show(pads, role)
                on = [p for p in pads if p.fd >= 0]; pull = [p.dec.pull() for p in on if p.alone or not p.by]; dx, dy = max(pull, key=lambda v: abs(v[0]) + abs(v[1]), default=(0, 0)); aim = role == "tv" and (dx or dy)
                due = min([look, ask, *reps.values()]); r = select.select([run[0], *([ino] if ino >= 0 else []), *(p.fd for p in on)], [], [], .016 if aim else max(0, due - now))[0]
                now = time.monotonic(); gap, last = min(now - last, .05), now
                if ino in r: os.read(ino, 65536); look = min(look, now + .3)
                for p in on:
                    if p.fd not in r: continue
                    try: names = [x for e in p.read() for x in p.dec.feed(*e)]
                    except BlockingIOError: continue
                    except OSError: p.close(); look = 0.0; reps.clear(); continue
                    for n, down in names if p.alone or not p.by else ():
                        if not down: reps.pop(n, None); continue
                        if n in ARROWS: aimed = -1e9
                        if n in REPEAT: reps[n] = now + FIRST
                        self.press("click" if n == "ok" and role == "tv" and now - aimed < AIM else n, role)
                if aim:
                    aimed = now; rest[0] += dx * SPEED * gap; rest[1] += dy * SPEED * gap; x, y = int(rest[0]), int(rest[1])
                    if x or y: rest[0] -= x; rest[1] -= y; self.move(x, y)
                else: rest = [0.0, 0.0]
                for n in [n for n, t in reps.items() if t <= now]: reps[n] = now + NEXT; self.press(n, role)
                if on and not aim: time.sleep(.008)          # a controller at rest still sends hundreds of events per second: they are read together
        finally:
            for p in pads: p.close()
            with self.lock:
                if self.run is run: self.run = None
                for f in (*run, *([ino] if ino >= 0 else [])): os.close(f)
            if self.run is None: self._show([], "")


TV = {"ok": "ENTER", "back": "BACK", "home": "HOME", "menu": "MENU", "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "volup": "VOLUMEUP", "voldown": "VOLUMEDOWN"}
SKIP = {"rewind": "rewind", "forward": "fastForward"}
KODI = {"ok": "select", "back": "back", "menu": "contextmenu", "up": "up", "down": "down", "left": "left", "right": "right", "rewind": "stepback", "forward": "stepforward"}


class Remote:
    """What the buttons do in the app. `win` has the TV and Kodi, and `later` runs something in the interface thread."""
    def __init__(self, win, later):
        self.win = win; self.later = later; self.on = False; self.pads = Gamepad(self.role, self.press, win.mouse_feed, lambda: later(win.pad_changed)); self.pads.app = self.app

    def set(self, on): self.on = on; self.pads.start() if on else self.pads.stop()

    def role(self):
        w = self.win
        try:
            fg = w.fg; kind = w.brand.kind(fg["id"]) if fg else ""
            if not w.tv or w.wake.standby(): return "wake" if w.wake.use and w._auto else "off"
            if not w.on_pc_screen() and not (w.casting() and kind in ("airplay", "browser")): return "tv"
            return "kodi" if w.klink and w.klink.nav.conn else "pc"
        except TypeError: return "off"           # the TV changed in the middle

    def app(self): fg = self.win.fg; return bool(fg) and self.win.brand.kind(fg["id"]) != "hdmi"

    def press(self, name, role):
        w = self.win
        if role == "wake": return self.later(w.pad_wake) if name == "home" else None
        if role == "kodi" and (name in KODI or name == "home"): w.klink and w.klink.nav.command({"cmd": "open", "name": "home"} if name == "home" else {"cmd": "act", "name": KODI[name]})
        elif name == "click": w.mouse_feed(click="left") if role == "tv" else None
        elif w.tv: self.later(w.ask_tv, "media", SKIP[name]) if name in SKIP else self.later(w.key, TV[name])

    def text(self):
        """What the controller is doing, for the window and the phone."""
        s = self.pads.shown; n = s["name"]
        if not self.on: return ""
        if not n: return tr("No compatible game controller connected to the computer")
        if s["denied"]: return tr("{name}: this computer does not let the app read it", name=n)
        if s["by"]: return tr("{name}: in use by {program}. It comes back when that program closes", name=n, program=s["by"])
        if s["raw"]: return tr("{name}: controlling the TV. {program} also receives the buttons, close it if it reacts", name=n, program=s["raw"])
        return {"tv": tr("{name}: controlling the TV", name=n), "kodi": tr("{name}: controlling Kodi", name=n), "pc": tr("{name}: free for games while the TV shows the computer", name=n),
                "wake": tr("{name}: the center button turns on the TV", name=n)}.get(s["role"], tr("{name}: waiting for the TV", name=n))

    def state(self): return {"on": self.on, "first": self.pads.first, "text": self.text()}
