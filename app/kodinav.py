"""Mirror of the Kodi navigation: keeps the screen that the add-on describes in kodi/service.tvcast/nav.py, tells whoever is watching,
on the phone or in the tab on the computer, and sends the taps back.

The add-on only reads the Kodi screen while somebody is watching. Each new screen gets a number, g: a tap on a list that is no
longer there is refused instead of opening something else."""
import json, re, threading, time
import kodidown, koditv
from i18n import tr

ACTS = ("up", "down", "left", "right", "select", "back", "contextmenu", "info", "osd", "pageup", "pagedown", "playpause", "stop",
        "stepback", "stepforward", "bigstepback", "bigstepforward", "skipnext", "skipprevious", "fullscreen")
OPTS = ("subsearch", "subs", "audio")
OPENS = ("home", "videos", "movies", "tvshows", "addons", "favourites", "settings", "search", "start")
LINE = 1 << 22
SLOW = 45      # seconds before suspecting an open Kodi that does not talk to the app: the add-on may take 30 to try again
STAT = re.compile(r"\b([DUSP]):\s*(\d[\d.,]*\s*[kKMGT]?i?B(?:/s)?|\d+\s*/\s*\d+|\d+)")       # Elementum line of numbers: D:2.4MB/s U:10kB/s S:12/48 P:3/9
PCT = re.compile(r"\s*\(?(\d+)(?:[.,]\d+)?\s*%\)?")


def progress(body, pct):
    """Splits the text of a progress window into phase, detail, numbers and the rest, which is the file name. It relies only on the
    separators and on the Elementum letters, never on words. Text of another add-on, without this format, goes whole into `label` and `note`."""
    out = {"pct": pct, "label": "", "det": "", "note": ""}; note = []
    for ln in filter(None, (x.strip() for x in body.split("\n"))):
        m = STAT.findall(ln)
        if len(m) > 1: out.update({{"D": "down", "U": "up", "S": "seeds", "P": "peers"}[k]: re.sub(r"\s*/\s*", "/", v) if k in "SP" else re.sub(r"(?<=\d)(?=[kKMGTB])", " ", v) for k, v in m}); continue
        if not out["label"]:
            if pct is None and PCT.search(ln): out["pct"] = min(100, int(PCT.search(ln)[1]))
            a = [x.strip(" ()") for x in re.split(r"\s+[-|]\s+|\s*\|\s*", PCT.sub("", ln, count=1))]; out["label"], out["det"] = a[0], " · ".join(x for x in a[1:] if x)
        else: note.append(ln)
    if out["pct"] is None: out["pct"] = -1
    out["note"] = "\n".join(note); return out


def is_media(it): return bool(it and len(it) > 4 and it[4].get("t") and (it[2] or it[4].get("p")))


class NavHub:
    def __init__(self):
        self.cv = threading.Condition(); self.wl = threading.Lock(); self.watch_l = threading.Lock(); self.conn = None; self.on_open = self.on_elem = None; self.casting = lambda: (); self.listeners = []; self.watchers = 0
        self.want = self.steps = None; self.app = "off"; self.mon = None; self.lost = time.monotonic()        # want: "opening" or "closing" and since when, while a request from here is running
        self.st = None; self.g = 0; self.kgen = None; self.items = {}; self.recent = []; self.ver = 0; self.msg = (0, ""); self.arts = {}; self.last = self.pick = None; self.down = kodidown.Downloads(self._down)        # last: item the open window came from, which gives the cover and the name to the menu and the progress

    # ---- Kodi side
    def serve(self, c, f):
        """Serves the connection of the add-on until it drops. One at a time: the newest wins."""
        try: self._send(c, {"ok": True})        # before anything else: the add-on expects this answer as the first line
        except OSError: return
        with self.cv: old, self.conn = self.conn, c; self._clear(); self._bump()
        if old: self._shut(old)
        elif self.on_open: threading.Thread(target=self.on_open, daemon=True).start()
        try:
            if self.watchers: self._tell_watch()
            while self.conn is c:
                line = f.readline(LINE + 1)
                if not line or len(line) > LINE: return
                self._take(json.loads(line), c)
        except (OSError, ValueError, KeyError, TypeError, AttributeError): pass
        finally:
            with self.cv:
                if self.conn is c: self.conn = None; self.lost = time.monotonic(); self._clear(); self._bump()

    def _paths(self): p = (self.st or {}).get("play"); return [*self.casting(), str(p.get("src") or "") if p else ""]

    def _down(self):
        with self.cv: self._bump()

    def _clear(self): self.down.clear(); self.recent = []; self.st = self.last = self.pick = None; self.kgen = None; self.g += 1; self.items = {}

    def _bump(self):
        self.ver += 1; self.cv.notify_all()
        for fn in list(self.listeners): fn()

    def _take(self, d, c):
        if "elem" in d:            # steps of the installation of Elementum
            if self.conn is c and self.on_elem and isinstance(d["elem"], dict): self.on_elem(d["elem"])
            return
        with self.cv:
            if self.conn is not c: return
            if "st" in d:
                st, old = d["st"], self.st
                if st["kind"] == "buttons" and st["dlg"] and len(st["buttons"]) == 1 and PCT.search(st["body"]): st.update(kind="progress", pct=None, old=True)       # add-on up to 1.7.0
                if st["gen"] != self.kgen and old and old["kind"] == "list" and not old["dlg"]: self.last = self.items.get(old["cur"] if self.pick is None else self.pick, (0, None))[1]
                if not old or st["gen"] != self.kgen or st["cur"] != old["cur"]: self.pick = None
                if st["gen"] != self.kgen: self.kgen = st["gen"]; self.g += 1; self.items = {}
                self.st = st
            elif "items" in d:
                if d["gen"] != self.kgen: return
                for i, it in d["items"].items(): self.items[int(i)] = (self.ver + 1, it)
            elif "arts" in d:           # covers that Kodi has just downloaded, '' if it could not: their items are sent again
                if len(self.arts) > 20000: self.arts.clear()
                new = {str(k): str(p) for k, p in d["arts"].items() if self.arts.get(k) != p}; self.arts.update(new)
                for i, (_v, it) in list(self.items.items()):
                    if it[2] in new: self.items[i] = (self.ver + 1, it)
                if not new: return
            elif "recent" in d: self.recent = [[str(e[0]), str(e[1])[:160], str(e[2])[:160], str(e[3]), int(e[4]), int(e[5])] for e in d["recent"][:20]]
            elif "msg" in d: self.msg = (self.msg[0] + 1, str(d["msg"])[:200])
            else: return
            self._bump()

    @staticmethod
    def _shut(c):
        try: c.shutdown(2)
        except OSError: pass

    def close(self):
        c = self.conn
        if c: self._shut(c)

    def _send(self, c, d):
        with self.wl: c.sendall(json.dumps(d, ensure_ascii=False).encode() + b"\n")

    def tell(self, **d):
        c = self.conn
        if not c: return False
        try: self._send(c, d); return True
        except OSError: return False

    # ---- viewer side
    def watch(self):
        with self.cv: self.watchers += 1; first = self.watchers == 1; self._clear() if first else None
        if first: self._tell_watch()
        with self.cv:
            if self.mon is None: self.mon = threading.Thread(target=self._monitor, daemon=True); self.mon.start()

    # ---- Kodi itself: open, opening, closed
    def _app(self):
        """on: connected to the app; opening, closing: on the way; link: open, waiting for the connection; mute: open, but did not talk to the app; off: closed."""
        w = self.want
        if w and w[0] == "closing": return "closing"
        if self.conn: return "on"
        a = koditv.age()
        if w and w[0] == "opening": return "opening"
        return "off" if a is None else "opening" if a < SLOW else "link" if time.monotonic() - self.lost < SLOW else "mute"

    def _look(self):
        try: s = self._app()
        except OSError: return
        with self.cv:
            if s != self.app: self.app = s; self._bump()

    def _monitor(self):
        """Only while somebody is watching: Kodi also opens and closes without going through here."""
        while True:
            self._look()
            with self.cv:
                if not self.watchers: self.mon = None; return
                self.cv.wait(1.0) if self.conn else None
            if self.conn: self.down.tick()
            if not self.conn: time.sleep(1.0)

    def _run_app(self, steps):
        """Opens, closes or restarts in the background. One request at a time; the result shows in the state, and an error as a message."""
        with self.cv:
            if self.want: return {"ok": True} if steps == self.steps else {"ok": False, "error": tr("Kodi is still opening. Try again in a moment") if self.want[0] == "opening" else tr("Kodi is still closing. Try again in a moment")}
            self.want = (steps[0], time.time()); self.steps = steps
        def work():
            err = ""
            try:
                for s in steps:
                    with self.cv: self.want = (s, time.time())
                    self._look(); err = koditv.launch() if s == "opening" else koditv.close()
                    if err: break
            except Exception as e: err = tr("Could not open Kodi: {error}", error=e) if s == "opening" else tr("Could not close Kodi: {error}", error=e)
            with self.cv:
                self.want = None
                if err: self.msg = (self.msg[0] + 1, err[:200]); self._bump()
            self._look()
        self._look(); threading.Thread(target=work, daemon=True).start(); return {"ok": True}

    def unwatch(self):
        with self.cv: self.watchers -= 1; last = self.watchers == 0
        if last: self._tell_watch()

    def _tell_watch(self):
        """The count is read at the moment of sending, so the last message is always right."""
        with self.watch_l: self.tell(watch=self.watchers > 0)

    def _shown(self, it):
        """The item with the cover key only if the cover exists: '?' while Kodi downloads it, '' if there is none."""
        p = self.arts.get(it[2], "?") if it[2] else ""; return [*it[:2], it[2] if p not in ("", "?") else p, *it[3:]]

    @staticmethod
    def _same(a, b): a, b = a.casefold().strip(), b.casefold().strip(); return bool(a and b and (a in b or b in a))

    def delta(self, ver=0, g=None):
        """What changed since version `ver`; with another screen g, everything. Returns the version and the data."""
        with self.cv:
            if g != self.g: ver = 0
            st = {k: v for k, v in self.st.items() if k != "gen"} if self.st and self.app != "closing" else None        # closing: the old screen is no longer valid
            if st and st.get("info"): st["info"] = self._shown(st["info"])
            if st and st["kind"] == "progress": st["pg"] = progress(st["body"], st["pct"])
            it = self.last
            if st and it and (st["kind"] == "buttons" or st["kind"] == "progress" and is_media(it) or st["kind"] == "play" and st["play"] and is_media(it) and self._same(it[0], st["play"]["title"])): st["item"] = self._shown(it)
            return self.ver, {"down": self.down.shown(self._paths()), "free": self.down.free, "recent": [[*e[:3], self._shown(["", "", e[3]])[2], *e[4:]] for e in self.recent], "on": self.conn is not None and self.app != "closing", "app": "on" if self.conn is not None and self.app != "closing" else "link" if self.app == "on" else self.app, "g": self.g, "st": st, "items": {i: self._shown(it) for i, (v, it) in self.items.items() if v > ver}, "msg": self.msg}

    def art(self, key):
        """Path of the image of an item, or '' if there is none yet. The key only exists if Kodi has listed the image."""
        with self.cv: return self.arts.get(key, "")

    def cover(self, title):
        """Path of the image of the video that is playing, from the item it was opened from or from the last ones watched."""
        with self.cv:
            play = (self.st or {}).get("play"); it = self.last
            keys = [self._shown(it)[2]] if play and play["title"] == title and is_media(it) and self._same(it[0], title) else []
            keys += [self._shown(["", "", e[3]])[2] for e in self.recent if e[1] and re.fullmatch(re.escape(e[1]) + r"(\W+(S\d+ ?E|\d+x)\d+.*)?", title, re.I)]
            return next((p for k in keys if k and (p := self.arts.get(k, "")) not in ("", "?")), "")

    def command(self, d):
        """Request from the phone or from the tab on the computer. Only the actions listed here pass, never free Kodi commands."""
        steps = {"launch": ("opening",), "quit": ("closing",), "restart": ("closing", "opening")}.get(d["cmd"]) if isinstance(d.get("cmd"), str) else None
        if steps: return self._run_app(steps)
        if not self.conn or self.app == "closing": return {"ok": False, "error": tr("Kodi is not connected to TV Cast")}
        whole = lambda v, hi: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi
        cmd = d.get("cmd"); out = None
        if cmd == "tor" and d.get("then") in ("pause", "resume", "kill") and isinstance(d.get("ids"), list) and all(isinstance(i, str) for i in d["ids"]):
            play = (self.st or {}).get("play")
            if d["then"] == "kill" and not self.st: return {"ok": False, "error": tr("Kodi is still answering. Try again in a moment")}
            if d["then"] == "kill" and play and "src" not in play: return {"ok": False, "error": tr("Stop the video first, or update the TV Cast add-on in Kodi")}
            try: n = self.down.act(d["ids"], d["then"], self._paths)
            except OSError: return {"ok": False, "error": tr("Elementum did not answer")}
            return {"ok": True, "n": n} if n else {"ok": False, "error": tr("That torrent is in use, shares its files with another one or is no longer in Elementum")}
        if cmd == "act" and d.get("name") in ACTS: out = {"act": d["name"]}
        elif cmd == "open" and d.get("name") in OPENS: out = {"open": d["name"]}
        elif cmd == "text" and isinstance(d.get("text"), str) and len(d["text"]) <= 500: out = {"text": d["text"], "done": bool(d.get("done"))}
        elif cmd == "seek" and whole(d.get("pos"), 10**6): out = {"seek": d["pos"]}
        elif cmd == "recent" and isinstance(d.get("id"), str) and re.fullmatch("[0-9a-f]{16}", d["id"]) and d.get("then") in ("play", "del"): out = {"recent": d["id"], "then": d["then"]}
        elif cmd == "tor" and d.get("then") == "play" and any(x["id"] == d.get("id") for x in self.down.out): out = {"torrent": d["id"]}
        elif cmd == "opt" and d.get("name") in OPTS: out = {"opt": d["name"]}
        elif cmd in ("go", "btn", "want", "list", "up"):
            with self.cv:
                if d.get("g") != self.g: return {"ok": False, "error": "" if cmd == "want" else tr("The screen changed in Kodi. Try again")}
                kgen = self.kgen; it = self.items.get(d.get("i")) if whole(d.get("i"), 10**6) else None
            num = isinstance(d.get("i"), int) and not isinstance(d["i"], bool) and abs(d["i"]) <= 10**6        # settings have negative numbers
            if cmd == "go" and it and d.get("then", "") in ("", "select", "contextmenu", "info"): self.pick = d["i"] if d.get("then") else self.pick; out = {"go": d["i"], "label": it[1][0], "gen": kgen, "then": d.get("then", "")}
            elif cmd in ("btn", "list") and num: out = {cmd: d["i"], "gen": kgen}
            elif cmd == "up" and whole(d.get("i"), 20): out = {"up": d["i"], "gen": kgen}
            elif cmd == "want" and whole(d.get("i"), 10**6) and whole(d.get("n"), 100): out = {"want": [d["i"], d["n"]], "gen": kgen}
        if out is None: return {"ok": False, "error": tr("invalid request")}
        return {"ok": True} if self.tell(**out) else {"ok": False, "error": tr("Kodi did not answer")}
