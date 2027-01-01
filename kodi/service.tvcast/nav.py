"""Mirrors the Kodi navigation in TV Cast, on the phone and on the computer, and receives the taps from there.

It runs in its own thread, with its own connection to the TV Cast socket. It only reads the screen while somebody has the Kodi tab
open. It never asks executebuiltin to wait: with a menu or dialog on the screen, it would only return when the menu closed."""
import json
import os
import re
import select
import socket
import threading
import time

import xbmc
import xbmcgui
import xbmcvfs

import progress
import covers
import elementum_install
import sources
import skin
import trail
from words import tr

L, C = xbmc.getInfoLabel, xbmc.getCondVisibility
NONE = 9999
LOG = xbmcvfs.translatePath("special://logpath/kodi.log")
BUSY = {10138, 10160}
KEYBOARD, NUMERIC, CONTEXT, CONFIRM, OKDLG, PROGRESS = 10103, 10109, 10106, 10100, 12002, 10101
SUBTITLES, INFO, TEXTVIEW = 10153, 12003, 10147
FULLSCREEN = {12005, 12006}
OSD = {12901, 12902, 10115, 10114, 10120}          # controls of the player itself: the phone has its own
SETTINGS = {"SettingsCategory.xml", "DialogSettings.xml", "DialogAddonSettings.xml"}
PLAYOPT = {"subsearch", "subs", "audio"}
ELEMENTUM = "plugin.video.elementum"
BUTTONS = {CONTEXT: range(1001, 1061), CONFIRM: (11, 10, 12), OKDLG: (11, 10)}
ACTIONS = {"up", "down", "left", "right", "select", "back", "contextmenu", "info", "osd", "pageup", "pagedown", "playpause", "stop",
           "stepback", "stepforward", "bigstepback", "bigstepforward", "skipnext", "skipprevious", "fullscreen"}
OPEN = {"home": "ActivateWindow(home)", "videos": "ActivateWindow(videos,sources://video/,return)",
        "movies": "ActivateWindow(videos,videodb://movies/titles/,return)", "tvshows": "ActivateWindow(videos,videodb://tvshows/titles/,return)",
        "addons": "ActivateWindow(videos,addons://sources/video/,return)", "favourites": "ActivateWindow(favouritesbrowser)",
        "settings": "ActivateWindow(settings)"}
PANEL = {"select": 7, "back": 10, "contextmenu": 117, "right": 2, "left": 1, "up": 3, "down": 4, "playpause": 7, "stop": 13, "stepforward": 20,
         "stepback": 21, "bigstepforward": 22, "bigstepback": 23}          # codes that the panel of service.py understands
MEDIA = {"playpause", "stop", "stepforward", "stepback", "bigstepforward", "bigstepback"}
MAX_IDX = 5000       # each position read takes a permanent record in Kodi, so huge lists have a limit
ALL = 1500           # up to here the whole list is read, and the covers downloaded, without waiting for somebody to scroll
NEAR = 12            # items around the focus that are read again from time to time, for the watched mark and the covers that arrive


def rpc(method, **params):
    try:
        return json.loads(xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))).get("result")
    except ValueError:
        return None


def plain(t, n=300):
    """Removes the Kodi formatting, such as [B] and [COLOR red]."""
    t = re.sub(r"\[CR\]", "\n", t or "", flags=re.I)
    return re.sub(r"\[/?(?:B|I|LIGHT|UPPERCASE|LOWERCASE|CAPITALIZE|COLOR|TABS|UL)(?: [^\]]*)?\]", "", t, flags=re.I).strip()[:n]


COUNTRY = {"united states of america": 32070, "united states": 32070, "usa": 32070, "united kingdom": 32071, "uk": 32071, "brazil": 32072,
           "south korea": 32073, "japan": 32074, "france": 32075, "germany": 32076, "spain": 32077, "italy": 32078, "canada": 32079,
           "australia": 32080, "mexico": 32081, "india": 32082, "turkey": 32083, "russia": 32084, "denmark": 32085, "sweden": 32086,
           "norway": 32087, "finland": 32088, "ireland": 32089, "belgium": 32090, "netherlands": 32091, "poland": 32092, "colombia": 32093,
           "new zealand": 32094, "south africa": 32095, "austria": 32096, "switzerland": 32097, "greece": 32098, "thailand": 32099,
           "czech republic": 32100, "hungary": 32101, "iceland": 32102, "romania": 32103}


def countries(t):
    """Countries of origin in the language of Kodi. Elementum already sends them so; the Kodi library usually keeps them in English."""
    names = [c.strip() for c in plain(t).split(" / ") if c.strip()]
    return ", ".join(tr(COUNTRY[c.lower()]) if c.lower() in COUNTRY else c for c in names)


def button(t):
    """Label and state of a button: True on, 0 off, False if it is not a switch. Kodi ends the label of a switch with a mark that is blank or an asterisk."""
    t = plain(t, 160)
    m = re.search(r"\s*\(([ *])\)$", t)
    return (t[:m.start()], m.group(1) == "*" or 0) if m else (t, False)


def num(t):
    try:
        return int(re.sub(r"[^\d-]", "", t))
    except ValueError:
        return 0


class Asked(xbmc.Monitor):
    """Keeps the type of the text field that Kodi opened. The label of the field has the password in the clear, so only this
    notice tells whether the content may leave here."""
    kind = ""

    def onNotification(self, sender, method, data):
        if method == "Input.OnInputRequested":
            try:
                self.kind = str(json.loads(data).get("type") or "")
            except (ValueError, AttributeError):
                self.kind = ""
        elif method == "Input.OnInputFinished":
            self.kind = ""


class Nav(threading.Thread):
    def __init__(self, svc):
        super().__init__(daemon=True)
        self.svc = svc
        self.down = progress.Watch()               # only for the video playing here in Kodi; the one on the TV comes from service.py
        self.mon = xbmc.Monitor()
        self.asked = Asked()
        self.c = None
        self.out_l = threading.Lock()           # refetch in service.py also sends, from its own thread
        self.watch = False
        self.covers = covers.Covers(self.mon)
        self.hunt = sources.Search(LOG)
        self.skin = skin.Skin()
        self.trail = trail.Trail()
        self.inst, self.told = None, {}
        self.reset()

    def reset(self):
        self.sig = self.cid = None
        self.gen = 0
        self.sent, self.state = {}, None
        self.rec_v, self.rec_art = None, []          # unfinished videos already sent
        self.cut_t = 0.0
        self.near_t = 0.0
        self.n = self.next = 0
        self.scr_k, self.scr_t, self.scr = None, 0.0, ([], [])
        self.page = None
        self.known = None        # settings screen that is open: categories and settings already read
        self.goal = None         # folder asked for by a shortcut
        self.hunt.clear()
        self.hunting = self.hunt_t = self.bar_t = 0.0
        self.back = None         # when, button, list: gives the focus back to the list after a button of the side menu

    # ---- connection
    def run(self):
        wait = 1.0
        while not self.mon.waitForAbort(wait):
            try:
                wait = 3.0 if self.session() else 30.0          # 30 s: the TV Cast that is open is old and does not know this request
            except Exception as e:
                wait = 3.0
                if not isinstance(e, (OSError, EOFError)):
                    xbmc.log("[service.tvcast] nav: %r" % e, xbmc.LOGERROR)
            finally:
                if self.c:
                    self.c.close()
                self.c = None

    def close(self):
        """Wakes up the wait for requests."""
        try:
            if self.c:
                self.c.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def send(self, **d):
        with self.out_l:
            self.c.sendall(json.dumps(d).encode() + b"\n")

    def tell_install(self, **d):
        """TV Cast may have closed in the meantime."""
        self.told = d
        try:
            self.send(elem=d)
        except (OSError, AttributeError):
            pass

    def session(self):
        self.watch = False
        self.reset()
        self.c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.c.settimeout(5)
        self.c.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid(), "tvcast-kodi.sock"))
        self.send(do="nav", v=1)
        buf, hello = b"", False
        while not self.mon.abortRequested():
            if select.select([self.c], [], [], 0.12 if self.watch else 0.5)[0]:
                b = self.c.recv(65536)
                if not b:
                    return hello
                buf += b
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    d = json.loads(ln)
                    if not hello:
                        if not d.get("ok"):
                            return False
                        hello = True
                    else:
                        self.command(d)
            if hello and self.watch:
                self.look()
        return True

    # ---- reading the screen
    def focus_list(self, cid):
        """Number of items, 1 if there is a '..' and position of the focus, or None if the focus is not on a list."""
        c = "Container(%d)." % cid
        n = L(c + "NumAllItems")
        if not n:
            return None
        n, shown = num(n), num(L(c + "NumItems"))
        off = 1 if n > shown else 0
        return n, off, max(0, num(L(c + "CurrentItem")) - (0 if off else 1))

    def meta(self, p):
        """What is known about the movie, TV show or episode in `p`; empty for folders and menus."""
        kind, plot = L(p + "DBTYPE"), plain(L(p + "Plot") or L(p + "PlotOutline"), 1500)
        if not kind and not plot:
            return {}
        m = {"t": kind, "y": L(p + "Year"), "c": countries(L(p + "Country")), "g": plain(L(p + "Genre")), "r": L(p + "Rating"),
             "d": L(p + "Duration(mins)"), "p": plot}
        if kind == "episode":
            m.update(s=L(p + "Season"), e=L(p + "Episode"))
        return {k: v for k, v in m.items() if v and v != "0"}

    def item(self, p):
        art = own = ""                     # own: picture built into the skin, on the home screen; it cannot be downloaded, so only its name goes
        for k in ("Art(poster)", "Art(thumb)", "Icon"):
            art = L(p + k)
            if art.startswith(("image://", "/", "http://", "https://", "special://", "smb://", "nfs://")) and not art.startswith("image://Default"):
                break
            own = art if art.startswith("icons/") else own
            art = ""
        fl = ("d" if C(p + "IsFolder") else "") + ("s" if C(p + "IsSelected") else "") + ("w" if num(L(p + "PlayCount")) > 0 else "")
        a, b = plain(L(p + "Label")), plain(L(p + "Label2"), 160)
        if self.sig and self.sig[0] == "list" and self.sig[2] == SUBTITLES and b:              # in the subtitle search what matters is the file name
            a, b = b, a
        return [a, b, self.covers.key(art) if art else "", fl, self.meta(p) or ({"i": os.path.basename(own).split(".")[0]} if own else {})]

    def at(self, i):
        return "Container(%d).ListItemAbsolute(%d)." % (self.cid, i)

    def push(self, idx, first=True):
        new = {}
        for i in idx:
            if 0 <= i < min(self.n, MAX_IDX):
                it = self.item(self.at(i))
                if self.sent.get(i) != it:
                    self.sent[i] = new[i] = it
        if new:
            self.send(gen=self.gen, items=new)
            self.covers.ask([it[2] for it in new.values() if it[2]], first)

    def screen(self, xml, key):
        """Lists in view and buttons in view of the open window; read again every 0.4 s or when the focus changes."""
        now = time.time()
        if key != self.scr_k or now - self.scr_t > 0.4:
            self.scr_k, self.scr_t = key, now
            if os.path.basename(xml) not in SETTINGS:
                self.known = None
            if os.path.basename(xml) in SETTINGS:
                self.scr = [], self.settings(xml)
            else:
                ls, bs = self.skin.shown(xml)
                out = []
                for i in bs:
                    t, on = button(L("Control.GetLabel(%d)" % i))
                    if t and not (key[1] == INFO and 130 <= i < 200):       # there, these repeat the card of the movie
                        out.append([i, t, on, ""])
                self.scr = [i for i in ls if num(L("Container(%d).NumAllItems" % i))], out
        return self.scr

    def sweep(self, a, b, gap):
        """Label and state, by number, of the settings from a to b, moving the focus through them; stops after `gap` empty numbers."""
        out, miss = {}, 0
        for i in range(a, b):
            xbmc.executebuiltin("SetFocus(%d)" % i)
            for _ in range(9):
                if self.mon.waitForAbort(0.008):
                    return out
                if num(L("System.CurrentControlID")) == i:
                    out[i] = list(button(L("System.CurrentControl")))
                    break
            miss = 0 if i in out else miss + 1
            if miss > gap:
                break
        return out

    def settings(self, xml):
        """Buttons of a settings screen. Kodi creates them on the spot, with negative numbers: categories from -200, settings from -180,
        and only tells the name of the focused one. So, when the screen opens, the focus goes once through all of them and back. Do not
        use xbmcgui.Window.getControl here: Kodi destroys these controls when the category changes, and touching one crashes it."""
        now, here = time.time(), (xbmcgui.getCurrentWindowId(), xbmcgui.getCurrentWindowDialogId())
        cur, k = num(L("System.CurrentControlID")), self.known
        same = bool(k) and k["here"] == here
        cat = cur if -200 <= cur < -180 else k["cat"] if same else 0
        if not same or k["cat"] != cat:
            k = self.known = {"here": here, "cat": cat, "t": now + 0.5, "cats": k["cats"] if same else None, "rows": None}
        if k["cats"] is None:
            k["cats"] = self.sweep(-200, -180, 0) if cat else {}
            if cat:
                xbmc.executebuiltin("SetFocus(%d)" % cur)
        elif k["rows"] is None and now > k["t"] and cur:        # the settings of the category arrive soon after the focus
            k["rows"] = self.sweep(-180, -110, 4)
            xbmc.executebuiltin("SetFocus(%d)" % cur)
            for _ in range(20):
                if num(L("System.CurrentControlID")) == cur or self.mon.waitForAbort(0.01):
                    break
        elif k["rows"] and cur in k["rows"]:
            k["rows"][cur] = list(button(L("System.CurrentControl")))          # value that has just changed
        rows = k["rows"] or {}
        self.page = (here, cat)
        out = [[i, v[0], v[1], "c"] for i, v in k["cats"].items()] + [[i, v[0], v[1], ""] for i, v in rows.items() if v[0]]
        for i in self.skin.shown(xml)[1]:
            t, on = button(L("Control.GetLabel(%d)" % i))
            if t:
                out.append([i, t, on, ""])
        return out

    def play(self):
        s = self.svc.s
        if s:
            return {"title": s["title"], "pos": int(s["seek"] if s["seek"] is not None else s["pos"]), "dur": int(s["dur"] or 0),
                    "paused": s["state"] == "PAUSED", "tv": True, "buf": s["state"] in ("LOADING", "BUFFERING"), "lvl": 0,
                    "down": self.svc.down_now, "src": s["path"]}
        if not C("Player.HasMedia"):
            return None
        try:
            pos, dur = self.svc.pl.getTime(), self.svc.pl.getTotalTime()
        except RuntimeError:
            pos = dur = 0
        try:
            path = self.svc.pl.getPlayingFile()
        except RuntimeError:
            path = ""
        down = self.down.look(path, C("Player.Paused")) if progress.ours(path) else None
        return {"title": plain(self.svc.name_of("Player.Title", path) if path else L("Player.Title") or L("Player.Filename")), "pos": int(pos), "dur": int(dur), "paused": C("Player.Paused"), "tv": False,
                "buf": C("Player.Caching"), "lvl": num(L("Player.CacheLevel")) if C("Player.Caching") else 0, "down": down, "src": path}

    def search(self, now, dlg, play):
        """Search for sources. If Kodi is waiting for it, it becomes a progress window on the phone."""
        if C("Window.IsVisible(10151)"):             # the notice in the corner of the screen
            self.bar_t = now
            if now - self.hunt_t > 0.4:
                self.hunt_t = now
                self.hunt.poll()
        elif self.hunt.on and now - self.bar_t > 0.4:       # the notice closed: the last line may have come after the reading
            self.hunt.poll()
            if self.hunt.on and now - self.bar_t > 3:
                self.hunt.clear()
        if dlg not in BUSY:
            self.hunting = 0.0
            if not self.hunt.on:
                self.hunt.found = None
                self.hunt.names = []
            return None
        if self.hunt.on:
            self.hunting = now
        if not self.hunting:
            return None
        pct, txt = self.hunt.text()
        if self.sig != ("hunt",):
            self.sig = ("hunt",)
            self.gen += 1
            self.sent = {}
            self.next = self.n = 0
        return {"kind": "progress", "title": "", "path": "", "head": tr(32044), "body": "\n".join(txt), "focus": "", "busy": False, "play": play, "dlg": True, "n": 0, "cur": 0,
                "pct": pct, "hunt": True, "buttons": [[10, tr(32045)]] if dlg == 10138 else []}

    def recents(self):
        self.rec_v = self.svc.recent.ver
        out = [[e["id"], e["title"], e.get("sub") or "", self.covers.key(e["art"]) if e.get("art") else "", e["pos"], e["dur"]] for e in self.svc.recent.list()]
        self.rec_art = [e[3] for e in out if e[3]]
        self.send(recent=out)
        self.covers.ask(self.rec_art, True)

    def look(self):
        now = time.time()
        if self.rec_v != self.svc.recent.ver:
            self.recents()
        win, dlg = xbmcgui.getCurrentWindowId(), xbmcgui.getCurrentWindowDialogId()
        play = self.play()
        busy = dlg in BUSY
        hunt = self.search(now, dlg, play)
        if hunt:
            return self.put(hunt)
        if busy and self.state:                      # loading: keeps the list from before and only tells
            return self.put(dict(self.state, busy=True, play=play))
        cid = num(L("System.CurrentControlID"))
        st = {"title": plain(L("System.CurrentWindow")), "path": "", "head": "", "body": "", "focus": button(L("System.CurrentControl"))[0],
              "home": win == 10000 and dlg == NONE, "busy": busy or C("Container.IsUpdating"), "play": play, "dlg": dlg != NONE and not busy, "n": 0, "cur": 0}
        panel = bool(self.svc.panel) and L("Window.Property(tvcast)") == "1"        # the panel is on top, and not a window opened over it
        if self.hunt.on:                             # the search runs in the corner of the screen, without holding Kodi
            st["bg"] = " · ".join(self.hunt.text()[1][:2]).replace(" - ", " · ")
        lst = sig = None
        if panel or dlg in OSD or (dlg == NONE and win in FULLSCREEN):
            st["kind"] = "play"
            sig = ("play",)
        elif dlg in (KEYBOARD, NUMERIC):
            st["kind"] = "text"
            st["head"] = plain(L("Control.GetLabel(%d)" % (311 if dlg == KEYBOARD else 1)))
            st["hidden"] = self.asked.kind not in ("keyboard", "number", "date", "time", "ip", "seconds")        # an unknown type counts as a password
            st["text"] = "" if st["hidden"] else L("Control.GetLabel(312).index(1)" if dlg == KEYBOARD else "Control.GetLabel(4)")[:500]
            st["num"] = dlg == NUMERIC
            sig = ("text", dlg, st["head"], st["hidden"])
        elif dlg == PROGRESS:                        # percentage and text change every second: they stay out of `sig`, as the screen is the same
            st["kind"] = "progress"
            st["head"], st["body"] = plain(L("Control.GetLabel(1)")), plain(L("Control.GetLabel(9)"), 2000)
            st["pct"] = min(100, num(L("System.Progressbar"))) if C("Control.IsVisible(20)") else -1
            st["buttons"], st["cur"] = [[i, plain(L("Control.GetLabel(%d)" % i))] for i in (11, 10) if L("Control.GetLabel(%d)" % i) and C("Control.IsVisible(%d)" % i)], cid
            sig = ("progress", st["head"], [b[0] for b in st["buttons"]])
        elif dlg in BUTTONS:
            st["kind"] = "buttons"
            b = []
            for i in BUTTONS[dlg]:
                t = L("Control.GetLabel(%d)" % i)
                if t and C("Control.IsVisible(%d)" % i):
                    b.append([i, plain(t)])
                elif dlg == CONTEXT:
                    break
            old = (self.state or {}).get("buttons") or []
            if dlg == CONTEXT and len(b) < len(old) and b == old[:len(b)] and old[0][0] == 1001:     # closing: the options vanish before the window
                self.cut_t = self.cut_t or now
                if now - self.cut_t < 0.8:
                    return
            self.cut_t = 0.0
            st["buttons"], st["cur"] = b, cid
            if dlg != CONTEXT:
                st["head"], st["body"] = plain(L("Control.GetLabel(1)")), plain(L("Control.GetLabel(9)"), 2000)
            sig = ("buttons", dlg, st["head"], st["body"], json.dumps([x[0] for x in b] if dlg == CONFIRM else b))      # a button may count the seconds
        else:
            xml = L("Window.Property(xmlfile)")
            ls, st["btns"] = self.screen(xml, (win, dlg, xml, cid))
            st["foc"] = cid
            lst = self.focus_list(cid)
            if not lst and ls:                       # focus on a button: the list still serves on the phone
                cid = self.cid if self.cid in ls else max(ls, key=lambda i: num(L("Container(%d).NumAllItems" % i)))
                lst = self.focus_list(cid)
            st["lists"] = [[i, plain(L("Container(%d).ListItem.Label" % i), 40)] for i in ls if i != cid] if lst else []
            if dlg == NONE:
                st["path"] = plain(L("Container.FolderName"))
                here = L("Container.FolderPath") if win == 10025 else ""
                at = self.trail.at(here, plain(L("ListItem.TVShowTitle"), 80))
                if at:
                    st["trail"], st["page"] = at
                    st["top"] = trail.split(here)[0] != ""          # there is a start menu to go back to
                    if lst:
                        c = "Container(%d).ListItem." % cid
                        self.trail.note(here, L(c + "FolderPath"), plain(L(c + "Label")))
            elif dlg == SUBTITLES:
                st["head"], st["body"] = tr(32064) % plain(L("Control.GetLabel(100)")), plain(L("Control.GetLabel(140)"))
            else:
                st["head"] = plain(L("Control.GetLabel(1)") or L("Control.GetLabel(32501)"))        # 32501: Elementum windows
            if dlg == TEXTVIEW:
                st["body"] = plain(L("Control.GetLabel(5)"), 20000)
            if dlg == INFO:
                st["info"] = self.item("ListItem.")
                st["head"] = st["info"][0]
                if st["info"][2]:
                    self.covers.ask([st["info"][2]], True)
            if lst:
                n, off, cur = lst
                c = "Container(%d)." % cid
                st.update(kind="list", n=min(n, MAX_IDX), cur=cur)
                ends = [L(c + "ListItemAbsolute(%d).Label" % i) for i in (0, off, min(n, MAX_IDX) - 1)]
                sig = ("list", win, dlg, cid, L("Container.FolderPath") if dlg == NONE else "", n, L("Container.SortMethod"), L("Container.SortOrder"), st["head"], ends)
            else:
                st["kind"] = "focus"
                sig = ("focus", win, dlg, self.page if os.path.basename(xml) in SETTINGS else [b[0] for b in st["btns"]])
        if sig != self.sig:
            self.sig, self.cid = sig, cid
            self.gen += 1
            self.sent = {}
            self.near_t = 0.0
            self.next = 0
            self.covers.clear()
            if st["home"]:
                self.covers.ask(self.rec_art, True)
        self.n = st["n"]
        self.put(st)
        if lst:
            cur = st["cur"]
            if now - self.near_t > 1.0:
                self.near_t = now
                self.push(range(cur - NEAR, cur + NEAR + 1))
            self.push(i for i in range(cur - 40, cur + 41) if i not in self.sent)
            if not st["busy"] and self.next < min(self.n, ALL):         # the rest of the list, little by little
                self.push([i for i in range(self.next, self.next + 15) if i not in self.sent], False)
                self.next += 15
        if self.back and now > self.back[0]:
            _t, b, c = self.back
            self.back = None
            if dlg == NONE and st.get("foc") == b and L("Container(%d).NumAllItems" % c):
                xbmc.executebuiltin("SetFocus(%d)" % c)
        if self.goal and L("Container.FolderPath") == self.goal[1]:
            self.goal = None
        if self.goal and now > self.goal[0] and not st["busy"]:       # Kodi sometimes goes back to the last folder instead of opening the one asked for
            path, self.goal = self.goal[1], None
            if win == 10025 and dlg == NONE and L("Container.FolderPath") != path:
                xbmc.executebuiltin("Container.Update(%s)" % path)
        ready = self.covers.take()
        if ready:
            self.send(arts=ready)

    def put(self, st):
        st["gen"] = self.gen
        if st != self.state:
            self.state = st
            self.send(st=st)

    # ---- requests from TV Cast
    def key(self, name):
        p = self.svc.panel
        if p and self.svc.s and name in PANEL and (name in MEDIA or (self.state or {}).get("kind") == "play"):
            p.keys.append(PANEL[name])       # video on the TV: straight to the panel; through Kodi, the key would also act on the player paused here
            return
        rpc("Input.ExecuteAction", action=name)          # wakes the screensaver, which Action does not do

    def go_to(self, idx, label):
        """Puts the focus on the item, checking that it is still the one the person saw on the phone."""
        cid = self.cid
        if not cid or not L("Container(%d).NumAllItems" % cid) or self.item(self.at(idx))[0] != label:
            return False
        here = lambda: num(L("System.CurrentControlID")) == cid
        for turn in range(2):
            cur = self.focus_list(cid)
            if cur and cur[2] == idx and here():
                return True
            if turn == 0:
                xbmc.executebuiltin("SetFocus(%d,%d,absolute)" % (cid, idx))
                for _ in range(20):
                    if self.mon.waitForAbort(0.03):
                        return False
                    cur = self.focus_list(cid)
                    if cur and cur[2] == idx and here():
                        break
        return False

    def command(self, d):
        if {"act", "go", "btn", "open", "up"} & d.keys():
            self.goal = None                # the person has already moved on
        if "watch" in d:
            self.watch = bool(d["watch"])
            self.covers.clear()
            self.reset_view()
        elif "recent" in d:
            if d.get("then") == "del":
                self.svc.recent.drop(d["recent"])
            else:
                threading.Thread(target=self.svc.go_on, args=(d["recent"], lambda t: self.send(msg=t)), daemon=True).start()
        elif "torrent" in d:
            threading.Thread(target=self.svc.open_torrent, args=(str(d["torrent"]), lambda t: self.send(msg=t)), daemon=True).start()
        elif d.get("install") == "elementum":
            if self.inst and self.inst.is_alive():               # TV Cast lost the connection in the middle: it goes on from here
                self.tell_install(**self.told)
            else:
                self.told = {}
                self.inst = elementum_install.Install(rpc, self.tell_install, self.mon, lambda: bool(self.svc.s or self.svc.panel or C("Player.HasMedia")))
                self.inst.start()
        elif "art" in d:
            self.covers.ask([str(d["art"])], True)
        elif "want" in d:
            if d.get("gen") == self.gen and self.sig and self.sig[0] == "list":
                a, n = d["want"]
                self.push(i for i in range(a, a + min(n, 100)) if i not in self.sent)
        elif d.get("act") in ACTIONS:
            self.key(d["act"])
        elif "go" in d:
            if d.get("gen") != self.gen or not self.go_to(d["go"], d.get("label")):
                self.send(msg=tr(32056))
            else:
                self.trail.note(L("Container.FolderPath"), L(self.at(d["go"]) + "FolderPath"), d.get("label") or "")
                if (self.state or {}).get("kind") == "list":
                    self.put(dict(self.state, cur=d["go"]))          # before opening: TV Cast keeps the item the next window came from
                if d.get("then") in ACTIONS:
                    self.key(d["then"])
        elif "btn" in d:
            s = self.state or {}
            if s.get("hunt"):                        # the button only exists on the phone: in Kodi, Back is what cancels the wait
                if d.get("gen") == self.gen:
                    self.key("back")
                return
            ok = d.get("gen") == self.gen and any(b[0] == d["btn"] for b in (s.get("buttons") or s.get("btns") or []))
            if ok:
                xbmc.executebuiltin("SetFocus(%d)" % d["btn"])
                for _ in range(15):
                    if self.mon.waitForAbort(0.03) or num(L("System.CurrentControlID")) == d["btn"]:
                        break
                ok = num(L("System.CurrentControlID")) == d["btn"]
            if ok:
                self.key("select")
                if s.get("kind") == "list" and not s["dlg"] and s.get("foc") == self.cid:
                    self.back = (time.time() + 0.7, d["btn"], self.cid)
            else:
                if self.known:
                    self.known["rows"] = None          # a setting vanished or showed up: read again
                self.send(msg=tr(32057))
        elif "list" in d:
            if d.get("gen") == self.gen and any(x[0] == d["list"] for x in (self.state or {}).get("lists") or []):
                xbmc.executebuiltin("SetFocus(%d)" % d["list"])
        elif "seek" in d:
            s = self.svc.s
            try:
                if s:
                    self.svc.move(to=float(d["seek"]))
                elif C("Player.SeekEnabled"):
                    self.svc.pl.seekTime(float(d["seek"]))
            except (RuntimeError, TypeError):           # the video ended at this very moment
                pass
        elif d.get("opt") in PLAYOPT:
            self.option(d["opt"])
        elif "up" in d:
            here = L("Container.FolderPath")
            to = self.trail.above(here, d["up"], plain(L("ListItem.TVShowTitle"), 80)) if d.get("gen") == self.gen and xbmcgui.getCurrentWindowId() == 10025 else None
            if not to or self.svc.panel or xbmcgui.getCurrentWindowDialogId() != NONE:
                self.send(msg=tr(32058))
            else:                                    # goes through the start menu, so that Back does not repeat the pages already seen
                xbmc.executebuiltin("Container.Update(%s,replace)" % trail.ROOT)
                for _ in range(120):
                    if self.mon.waitForAbort(0.05):
                        return
                    if L("Container.FolderPath") == trail.ROOT and not C("Container.IsUpdating") and xbmcgui.getCurrentWindowDialogId() == NONE:
                        xbmc.executebuiltin("Container.Update(%s)" % to)
                        break
        elif "text" in d:
            if xbmcgui.getCurrentWindowDialogId() in (KEYBOARD, NUMERIC):
                rpc("Input.SendText", text=d["text"], done=bool(d.get("done")))
            else:
                self.send(msg=tr(32059))
        elif d.get("open") in OPEN or d.get("open") in ("search", "start"):
            if self.svc.panel:
                self.send(msg=tr(32060))
            elif xbmcgui.getCurrentWindowDialogId() != NONE:
                self.send(msg=tr(32061))
            elif d["open"] == "start":                # the Elementum start menu, without going back page by page
                if xbmcgui.getCurrentWindowId() == 10025 and trail.split(L("Container.FolderPath")):
                    xbmc.executebuiltin("Container.Update(%s,replace)" % trail.ROOT)
            elif d["open"] == "search":
                if xbmc.getSkinDir() == "skin.estuary":
                    xbmc.executebuiltin("ActivateWindow(1107)")
                else:
                    self.send(msg=tr(32062))
            else:
                go, what = OPEN[d["open"]], {"movies": ("movies", "movies"), "tvshows": ("tvshows", "shows")}.get(d["open"])
                if what and not C("Library.HasContent(%s)" % what[0]) and C("System.HasAddon(%s)" % ELEMENTUM):      # empty library: the ones of Elementum
                    go = "ActivateWindow(videos,plugin://%s/%s/,return)" % (ELEMENTUM, what[1])
                xbmc.executebuiltin(go)
                m = re.match(r"ActivateWindow\(videos,(.+),return\)$", go)
                self.goal = (time.time() + 0.7, m.group(1)) if m else None

    def option(self, name):
        """Subtitles and audio of the video that is playing, on the TV or in Kodi. The windows that open are mirrored like the others."""
        if self.svc.panel and self.svc.s:
            if (self.state or {}).get("kind") == "play":
                self.svc.panel.keys.append(name)
        elif not C("Player.HasVideo"):
            self.send(msg=tr(32063))
        elif xbmcgui.getCurrentWindowDialogId() not in OSD | {NONE}:
            self.send(msg=tr(32061))
        elif name == "subsearch":
            self.svc.forget_dirs()
            xbmc.executebuiltin("ActivateWindow(subtitlesearch)")
        else:
            threading.Thread(target=self.choose, args=(name,), daemon=True).start()       # select only returns when the person chooses

    def choose(self, name):
        st, subs = self.svc.streams(), name == "subs"
        if not st:
            return
        xs = (st.get("subtitles") if subs else st.get("audiostreams")) or []
        cur = (st.get("currentsubtitle") if subs else st.get("currentaudiostream")) or {}
        off = 1 if subs else 0
        pre = cur.get("index", -1) + off if not subs or st.get("subtitleenabled") else 0
        labels = [self.svc.choice_label(x, i) for i, x in enumerate(xs)]
        k = xbmcgui.Dialog().select(xbmc.getLocalizedString(287 if subs else 460), ([xbmc.getLocalizedString(1223)] if subs else []) + labels, preselect=pre)
        p = [x["playerid"] for x in rpc("Player.GetActivePlayers") or [] if x.get("type") == "video"]
        if k < 0 or not p:
            return
        if not subs:
            rpc("Player.SetAudioStream", playerid=p[0], stream=k)
        elif k == 0:
            rpc("Player.SetSubtitle", playerid=p[0], subtitle="off")
        else:
            rpc("Player.SetSubtitle", playerid=p[0], subtitle=k - 1, enable=True)

    def reset_view(self):
        self.sig = self.state = self.rec_v = None
        self.sent = {}
