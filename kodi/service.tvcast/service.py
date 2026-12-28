"""Kodi add-on: sends the video that started playing to the TV, through the TV Cast app, and becomes its remote control.

It works for local files and for links or streams, including the ones that come from Kodi add-ons. The video stays paused here,
covered by a panel, while the TV plays the media. At the end, the position or the watched mark is saved in Kodi for local files;
media of an add-on follows the rules of that add-on. If something fails before the TV starts, the video just goes on playing
in Kodi."""
import ctypes
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
import urllib.parse

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

import progress
import recent
import sources
import nav
from words import tr

ADDON = xbmcaddon.Addon()
MEDIA = os.path.join(ADDON.getAddonInfo("path"), "resources", "media")
OK, BACK, STOP, PAUSE = {7, 100}, {10, 92}, {13}, {12, 68, 79, 229}
STEP = {1: -10, 2: 10, 3: 60, 4: -60, 20: 10, 21: -10, 22: 600, 23: -600, 77: 30, 78: -30, 104: 10, 105: -10}
MENU = {117, 101}
SUBS = (".srt", ".ass", ".ssa", ".vtt")
BAR_X, BAR_Y, BAR_W, BAR_H = 50, 230, 1180, 28          # progress bar of the panel, on the 1280 x 720 screen
RUN_W = 280                                              # part that goes back and forth while loading
# Kodi itself moves that part, on every frame: moved from here, it stuttered and stopped when the main loop waited for the TV
RUN_ANIM = "effect=slide start=0,0 end=%d,0 time=1200 tween=sine easing=inout pulse=true condition=true" % (BAR_W - RUN_W)
SAVE_MIN = 60        # below this the position is not saved
SYNC = 20            # seconds between the moments when the player paused here follows the position of the TV
SYNC_LINK = 240      # the same for a video that comes from a link



def rpc(method, **params):
    try:
        return json.loads(xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))).get("result")
    except ValueError:
        return None


def hms(t):
    t = int(max(0, t))
    return "%d:%02d:%02d" % (t // 3600, t // 60 % 60, t % 60)


def clock(t):
    """Time of the clock, in 12 or 24 h according to the region chosen in Kodi."""
    t = time.localtime(t)
    if "%p" in xbmc.getRegion("time"):
        return "%d:%02d %s" % (t.tm_hour % 12 or 12, t.tm_min, "PM" if t.tm_hour >= 12 else "AM")
    return "%02d:%02d" % (t.tm_hour, t.tm_min)


def num(v, n=1):
    """Number with the comma or the point of the Kodi language."""
    t = "%.*f" % (n, v)
    return t.replace(".", ",") if tr(32034) == "," else t


def amount(b):
    for unit, k in (("GB", 1e9), ("MB", 1e6)):
        if b >= k:
            return num(b / k) + " " + unit
    return "%d kB" % (b / 1e3) if b >= 1e3 else "%d B" % b


def span(t):
    if t >= 86400:
        return tr(32033)
    m = int(t / 60 + 0.5)
    return tr(32032) if m < 1 else "%d min" % m if m < 60 else "%d h %02d min" % (m // 60, m % 60)


def down_text(d):
    """The two lines of the download progress. See progress.py."""
    if not d:
        return "", ""
    if d["done"]:
        return tr(32028), ""
    a = tr(32029) % (amount(d["rate"]) + "/s", amount(d["size"]), num(d["p"]) + "%")
    b = [tr(32030) % span(d["eta"])] if d["eta"] is not None else []
    b += [tr(32036) % (amount(d["up"]) + "/s"),
         tr(32037) % d["seeds"] if d["seeds"] != 1 else tr(32038)]
    return a, "  ·  ".join(b)


class Link:
    """Talks to TV Cast: one JSON line there, one back."""

    def __init__(self):
        self.c = self.f = None

    def close(self):
        for x in (self.f, self.c):
            try:
                if x:
                    x.close()
            except OSError:
                pass
        self.c = self.f = None

    def tell(self, **d):
        """Without waiting for the answer."""
        try:
            if self.c:
                self.c.sendall(json.dumps(d).encode() + b"\n")
        except OSError:
            pass

    def ask(self, **d):
        """Answer of TV Cast, or None if it is not open. If the old connection died because TV Cast restarted, tries a new one."""
        old = self.c is not None
        try:
            if not self.c:
                self.c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.c.settimeout(25 if d.get("do") == "play" else 4)
                self.c.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid(), "tvcast-kodi.sock"))
                self.f = self.c.makefile("rb")
            self.c.settimeout(25 if d.get("do") == "play" else 4)
            self.c.sendall(json.dumps(d).encode() + b"\n")
            line = self.f.readline()
            if line:
                r = json.loads(line)
                if isinstance(r, dict):
                    return r
        except TimeoutError:                 # it may have received it: repeating would do it twice
            old = False
        except (OSError, ValueError):
            pass
        self.close()
        return self.ask(**d) if old else None


class Panel(xbmcgui.WindowDialog):
    """Black screen with title, time and state. The keys only enter a queue; the main loop decides."""

    def setup(self, title):
        self.keys = []
        self.shown = {}
        self.end_t = 0.0
        self.setProperty("tvcast", "1")          # tells nav.py that the panel is what is on top
        big = xbmc.getSkinDir() == "skin.estuary"          # in another skin these fonts may not exist
        self.addControl(xbmcgui.ControlImage(0, 0, 1280, 720, os.path.join(MEDIA, "black.png")))
        img = lambda y, h, w, c: xbmcgui.ControlImage(BAR_X, y, w, h, os.path.join(MEDIA, "white.png"), colorDiffuse=c)

        def label(y, h, font, color, align=2, x=BAR_X, w=BAR_W, text=""):
            return xbmcgui.ControlLabel(x, y, w, h, text, font=font if big else "font13", textColor=color, alignment=align | 4)
        # from top to bottom: clock, title, bar with the times at the ends, notice, download, keys and end time
        self.now = label(12, 130, "WeatherTemp", "0xFFFFFFFF")
        self.title = label(150, 64, "font52_title", "0xFFFFFFFF", text=title)
        self.back, self.bar = img(BAR_Y, BAR_H, BAR_W, "0x50FFFFFF"), img(BAR_Y, BAR_H, BAR_H, "0xFF8AB4F8")
        self.run = img(BAR_Y, BAR_H, RUN_W, "0xFF8AB4F8")
        self.t0 = label(270, 64, "font60", "0xFFFFFFFF", 0, w=300)
        self.t1 = label(270, 64, "font60", "0xFFDDDDDD", 1, x=BAR_X + BAR_W - 300, w=300)
        self.state = label(270, 64, "font60", "0xFF8AB4F8", x=BAR_X + 300, w=BAR_W - 600)
        self.note = label(342, 50, "font45", "0xFFFFCC66")
        self.down1 = label(400, 62, "font60", "0xFFFFFFFF")
        self.down2 = label(464, 50, "font45", "0xFFBBBBBB")
        self.help = label(554, 44, "font37", "0xFF999999", text=tr(32013))
        self.end = label(622, 80, "font60", "0xFFFFFFFF")
        self.addControls([self.back, self.bar, self.run, self.now, self.title, self.t0, self.t1, self.state, self.note, self.down1, self.down2, self.help, self.end])
        self.run.setAnimations([("conditional", RUN_ANIM)])
        self.run.setVisible(False)
        return self

    def put(self, name, text):
        if self.shown.get(name) != text:
            self.shown[name] = text
            getattr(self, name).setLabel(text)

    def refresh(self, state, pos, dur, note, playing=False, wait=False):
        now = time.time()
        self.put("now", clock(now))
        if playing and dur:
            end = now + max(0.0, dur - pos)
            if abs(end - self.end_t) > 3:            # the position arrives in jumps: without the slack, the minute would go back and forth
                self.end_t = end
            self.put("end", tr(32027) % clock(self.end_t))
        else:
            self.put("end", "")
        self.put("state", state)
        self.put("t0", "[B]%s[/B]" % hms(pos) if dur else "")
        self.put("t1", "[B]%s[/B]" % hms(dur) if dur else "")
        self.put("note", note)
        if self.shown.get("wait") != wait:           # opening or loading: a part goes back and forth, to show that something is happening
            self.shown["wait"] = wait
            self.run.setVisible(wait)
            self.bar.setVisible(not wait)
        w = max(BAR_H, int(BAR_W * min(1.0, pos / dur))) if dur else BAR_H
        if self.shown.get("bar") != w:
            self.shown["bar"] = w
            self.bar.setWidth(w)

    def onAction(self, a):
        self.keys.append(a.getId())


class Events(xbmc.Player):
    """The notices of Kodi become items of a queue, as nothing here may take long."""

    def __init__(self):
        super().__init__()
        self.q = []

    def onPlayBackStarted(self):
        self.q.append(("started",))

    def onAVStarted(self):
        self.q.append(("av",))

    def onPlayBackResumed(self):
        self.q.append(("resumed", time.time()))

    def onPlayBackSeek(self, t, _off):
        self.q.append(("seek", t / 1000.0, time.time()))

    def onPlayBackStopped(self):
        self.q.append(("stopped",))

    def onPlayBackEnded(self):
        self.q.append(("stopped",))

    def onPlayBackError(self):
        self.q.append(("stopped",))
        self.q.append(("failed",))


class Service:
    def __init__(self):
        self.mon = xbmc.Monitor()
        self.pl = Events()
        self.link = Link()
        self.panel = None
        self.s = None            # video that is on the TV
        self.late = None         # previous video, not saved yet
        self.down = progress.Watch()
        self.down_now = None                    # last download progress of the video on the TV; nav.py reads it too
        self.offer = None        # the TV is available for the video that has just started
        self.pause_t = self.key_t = self.sync_t = 0.0
        self.asking = False      # a menu of ours is open
        self.recent = recent.Recent(xbmcvfs.translatePath("special://profile/addon_data/service.tvcast/recent.json"))
        self.video = None        # what goes to the list of unfinished videos
        self.video_t = 0.0
        self.want = None         # video opened from that list and the point where it has to start
        self.answers = []        # session, what to do and choice, of menus already closed

    # ---- go on watching
    def meet(self, path):
        """Learns what is playing. The address that opens an Elementum video again takes two local queries, so they run apart."""
        self.video = None
        if self.media_kind() != "video":
            return
        L = xbmc.getInfoLabel
        show, title = L("VideoPlayer.TVShowTitle"), self.name_of("VideoPlayer.Title", path)
        code = "S%sE%s" % (L("VideoPlayer.Season").zfill(2), L("VideoPlayer.Episode").zfill(2)) if show and L("VideoPlayer.Episode") else ""
        art = next((a for a in (L("Player.Art(%s)" % k) for k in ("tvshow.poster", "poster", "thumb")) if a and not a.startswith("image://Default")), "")
        v = {"title": show or recent.tidy(title), "sub": " · ".join(t for t in (code, title if show and title != show else "") if t) or L("VideoPlayer.Year"), "art": art, "hash": "", "file": path.rsplit("/", 1)[-1],
             "guess": not show and title != L("VideoPlayer.Title")}
        if path.startswith("/"):
            self.video = dict(v, id=recent.key(path), play=path)
        elif progress.ours(path):
            def work():
                try:
                    r = recent.source(path)
                except (OSError, ValueError, AttributeError, TypeError):
                    r = None
                if r and self.playing_file() == path:
                    self.video = dict(v, id=recent.key(r[0], path.rsplit("/", 1)[-1]), hash=r[0], play=r[1])
            threading.Thread(target=work, daemon=True).start()
        else:
            f = self.plugin_file()
            if f.startswith("plugin://"):
                self.video = dict(v, id=recent.key(f), play=f)

    @staticmethod
    def plugin_file():
        return ((rpc("Player.GetItem", playerid=1, properties=["file"]) or {}).get("item") or {}).get("file") or ""

    def keep(self, s=None, now=False):
        """Writes down the point of the video, on the TV or here."""
        self.video_t = time.time()
        if not self.video:
            return
        try:
            if s:
                if s["played"]:
                    self.recent.note(self.video, s["pos"], s["dur"], bool(s.get("end")), now)
            elif self.pl.isPlayingVideo():
                self.recent.note(self.video, self.pl.getTime(), self.pl.getTotalTime(), False, now)
        except (RuntimeError, OSError) as e:
            xbmc.log("[service.tvcast] recent: %r" % e, xbmc.LOGWARNING)

    def left(self):
        """The video is over or gave way to another one: the player no longer tells its point, so the last one read counts."""
        if self.s:
            self.keep(self.s, True)
        else:
            try:
                self.recent.flush()
            except OSError:
                pass
        self.video = None

    def go_on(self, i, say):
        """Opens an unfinished video at the point where it stopped. Runs apart from the main loop."""
        e = self.recent.get(i)
        if not e:
            return
        if self.s or self.pl.isPlayingVideo():
            return say(tr(32104))
        try:
            to = recent.address(e)
        except (OSError, ValueError, AttributeError, TypeError):
            return say(tr(32105))
        if to.startswith("/") and not os.path.isfile(to):
            return say(tr(32106))
        if self.mon.abortRequested():
            return
        self.want = (e, time.time())
        if to.startswith("plugin://"):           # Player.Open would only return after the add-on found the video
            xbmc.executebuiltin('PlayMedia("%s",noresume)' % to.replace("\\", "\\\\").replace('"', '\\"'))
        else:
            rpc("Player.Open", item={"file": to}, options={"resume": False})

    def open_torrent(self, i, say):
        """Opens a torrent of Elementum, at the point where it stopped if it is among the unfinished videos."""
        e = next((e for e in self.recent.list() if e.get("hash") == i), None)
        if e:
            return self.go_on(e["id"], say)
        if self.s or self.pl.isPlayingVideo():
            return say(tr(32104))
        try:
            to = recent.opener(i)
        except (OSError, ValueError, AttributeError, TypeError):
            to = ""
        if not to.startswith("plugin://plugin.video.elementum/"):
            return say(tr(32105))
        if not self.mon.abortRequested():
            xbmc.executebuiltin('PlayMedia("%s")' % to.replace("\\", "\\\\").replace('"', '\\"'))

    def start_at(self, pos, total, path):
        """The point asked for by the list, if this is the video it opened. The person may have given up and opened another one."""
        w, self.want = self.want, None
        if not w or not path or time.time() - w[1] > 900:
            return pos
        e = w[0]
        if e.get("hash"):
            same = progress.ours(path) and path.rsplit("/", 1)[-1] == e.get("file")
        else:
            same = e["play"] in (path, self.plugin_file())
        return e["pos"] if same and (not total or abs(total - e["dur"]) <= max(5, 0.01 * e["dur"])) else pos

    # ---- helpers
    def ask_user(self, dialog, then):
        """Opens a menu without stopping the main loop, which goes on following the TV. The choice is handled there."""
        if self.asking or not self.s:
            return
        self.asking, sess = True, self.s["id"]

        def work():
            try:
                choice = dialog()            # before touching the list: the main loop replaces it while the menu is open
                self.answers.append((sess, then, choice))
            finally:
                self.asking = False
        threading.Thread(target=work, daemon=True).start()

    def answered(self):
        q, self.answers = self.answers, []
        for sess, then, choice in q:
            if self.s and self.s["id"] == sess:
                then(choice)

    def close_menu(self):
        if self.asking:
            for w in ("contextmenu", "selectdialog"):
                xbmc.executebuiltin("Dialog.Close(%s)" % w)

    def cover(self, title):
        if not self.panel:
            self.panel = Panel().setup(title)
            self.panel.show()
        self.panel.put("title", title)
        self.panel.refresh(tr(32010), 0, 0, "", wait=True)

    def uncover(self):
        self.close_menu()
        p, self.panel = self.panel, None
        if p:
            p.close()

    def hold(self):
        """Keeps Kodi paused. xbmc.Player.pause is a toggle, so it only acts if something is really playing."""
        if self.pl.isPlaying() and not xbmc.getCondVisibility("Player.Paused") and time.time() - self.pause_t > 0.7:
            self.pause_t = time.time()
            self.pl.pause()

    def follow(self, pos):
        """Takes the player paused here to the position of the TV: Kodi saves it on stop, even outside the library folders."""
        try:
            if self.pl.isPlaying() and abs(self.pl.getTime() - pos) > 2:
                self.sync_t = time.time()
                self.pl.seekTime(pos)
                return True
        except RuntimeError:
            pass
        return False

    def playing_file(self):
        try:
            return self.pl.getPlayingFile() or None
        except RuntimeError:
            return None

    def media_path(self):
        """Local file or http link of the current video. None for paths that the TV cannot open, such as a plugin:// not resolved yet."""
        p = self.playing_file()
        if not p or len(p) > 2000:
            return None
        if p.startswith("file://"):
            p = urllib.parse.unquote(urllib.parse.urlparse(p).path)
        elif p.startswith("special://"):
            p = xbmcvfs.translatePath(p)
        if p.startswith("/") and os.path.isfile(p):
            return p
        if p.startswith(("http://", "https://")):
            return p
        return None

    def media_kind(self):
        try:
            if self.pl.isPlayingVideo():
                return "video"
            if getattr(self.pl, "isPlayingAudio", lambda: False)():
                return "music"
        except RuntimeError:
            pass
        return ""

    def title_label(self):
        kind = self.media_kind()
        return "MusicPlayer.Title" if kind == "music" else "VideoPlayer.Title" if kind == "video" else "Player.Title"

    @staticmethod
    def name_of(label, path):
        t = xbmc.getInfoLabel(label)
        if "://" in path:
            base = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(path).path).rstrip("/"))
        else:
            base = os.path.basename(path)
        if t and t not in (base, path) and not recent.made_up(t, xbmc.getInfoLabel("Player.FilenameAndPath")):
            return t
        return recent.tidy(os.path.splitext(base)[0]) if base else path

    def plugin_id(self):
        """ID of the add-on that provided the current media, when Kodi knows it, such as plugin.video.elementum."""
        try:
            pid = 0 if self.media_kind() == "music" else 1
            f = ((rpc("Player.GetItem", playerid=pid, properties=["file"]) or {}).get("item") or {}).get("file") or ""
        except Exception:
            f = ""
        if isinstance(f, str) and f.startswith("plugin://"):
            return f[len("plugin://"):].split("/")[0][:120]
        p = self.media_path() or ""
        if p.startswith(("http://", "https://")):
            try:
                u = urllib.parse.urlparse(p)
                if (u.hostname or "") in ("127.0.0.1", "localhost") and u.port == 65220:
                    return "plugin.video.elementum"
            except ValueError:
                pass
        return ""

    def wanted(self):
        global ADDON
        ADDON = xbmcaddon.Addon()          # reads the current setting, without restarting Kodi
        return ADDON.getSettingBool("enabled")

    def streams(self):
        vid = self.media_kind() != "music"
        props = ["currentaudiostream", "audiostreams"] + (["subtitleenabled", "currentsubtitle", "subtitles"] if vid else [])
        return rpc("Player.GetProperties", playerid=1 if vid else 0, properties=props) or {}

    def playlist_flags(self):
        s = self.s
        if not s:
            return False, False
        try:
            pls = xbmc.PlayList(xbmc.PLAYLIST_MUSIC if s.get("media") == "music" else xbmc.PLAYLIST_VIDEO)
            pos, size = pls.getposition(), pls.size()
            return 0 <= pos < size - 1, pos > 0
        except Exception:
            return False, False

    # ---- start
    def started(self):
        self.left()
        if self.s:                       # another video started over it: keeps the previous one and releases the TV
            self.late, self.s = self.s, None         # saves after handing over the new one: here it would delay its pause
        self.offer = None
        p = self.playing_file()
        r = self.link.ask(do="hello") if p and self.wanted() else None
        if not r or not r.get("ok"):
            if p:                        # without a file yet, av decides
                self.uncover()
            return self.drop_late()
        self.offer = True
        self.cover(self.name_of(self.title_label(), self.media_path() or p))

    def drop_late(self):
        """The new video does not go to the TV, and the TV does not go on with the previous one either."""
        if self.late:
            self.link.ask(do="stop", sess=self.late["id"])

    def av(self):
        path = self.media_path()
        kind = self.media_kind()
        if path and not self.s:
            self.meet(path)
        if self.s or not path or kind not in ("video", "music"):
            self.offer = None
            if not self.s:
                self.start_here()
                self.uncover()
                self.drop_late()
            return
        if not self.offer:               # the link of the plugin was only ready after onPlayBackStarted
            r = self.link.ask(do="hello") if self.wanted() else None
            if not r or not r.get("ok"):
                self.offer = None
                self.uncover()
                self.start_here()
                return self.drop_late()
            self.offer = True
            self.cover(self.name_of(self.title_label(), path))
        self.offer = None
        self.hold()
        st = self.streams()
        title = self.name_of("MusicPlayer.Title" if kind == "music" else "VideoPlayer.Title", path)
        local = path.startswith("/") and os.path.isfile(path)
        old = (rpc("Files.GetFileDetails", file=path, media=kind, properties=["playcount"]) or {}).get("filedetails") if local else None
        try:
            pos, total = self.pl.getTime(), self.pl.getTotalTime()
        except RuntimeError:
            return self.uncover()
        pos = self.start_at(pos, total, path) if kind == "video" else pos
        self.send(path, title, pos, total, (st.get("currentaudiostream") or {}).get("index"), self.sub_req(st), int(old.get("playcount") or 0) if old is not None else None, st, kind)

    def start_here(self):
        try:
            if self.want and self.pl.isPlayingVideo():
                pos = self.start_at(0, self.pl.getTotalTime(), self.media_path() or self.playing_file())
                if pos:
                    self.pl.seekTime(pos)
        except RuntimeError:
            pass

    @staticmethod
    def sub_req(st):
        cur = st.get("currentsubtitle") or {}
        return {"on": bool(st.get("subtitleenabled")), "index": cur.get("index"), "total": len(st.get("subtitles") or []), "lang": cur.get("language") or "", "name": cur.get("name") or ""}

    @staticmethod
    def sub_roots():
        """Folders where Kodi and add-ons such as Elementum keep external subtitles."""
        out = []
        def add(p, depth=0):
            if not p: return
            try: p = xbmcvfs.translatePath(p)
            except Exception: return
            if p and (p, depth) not in out: out.append((p, depth))
        add("special://temp/", 0)
        add("special://temp/Subtitles/", 0)
        add("special://temp/elementum/", 4)
        add("special://temp/elementum_downloads/", 4)
        prof = "special://profile/addon_data/plugin.video.elementum/"
        add(prof, 0)
        add(prof + "downloads/", 1)
        add(prof + "downloads/Subtitles/", 0)
        try:
            with open(xbmcvfs.translatePath(prof + "settings.json"), encoding="utf-8") as f:
                cfg = json.load(f).get("Settings") or {}
            for k in ("download_path", "library_path"):
                v = cfg.get(k)
                if isinstance(v, str) and v and v != ".":
                    add(os.path.join(v, "Subtitles"), 0)
                    add(v, 2)
        except (OSError, ValueError, TypeError):
            pass
        own = (rpc("Settings.GetSettingValue", setting="subtitles.custompath") or {}).get("value") or ""
        if own: add(own, 1)
        return out

    def find_sub(self, name, path):
        """Local file or URL of an external subtitle listed by Kodi, such as one from the subtitle service of Elementum."""
        if not isinstance(name, str): return None
        n = os.path.basename(urllib.parse.unquote(str(name).split("?")[0])).strip()
        n = re.sub(r"\s+\(External\)$", "", n, flags=re.I)
        if not n or not n.lower().endswith(SUBS): return None
        low = n.lower()
        roots = self.sub_roots()
        for root, _ in roots:
            cand = os.path.join(root, n)
            if os.path.isfile(cand): return cand
        for root, max_depth in roots:
            if not max_depth or not os.path.isdir(root): continue
            base_depth = root.rstrip(os.sep).count(os.sep)
            for cur, dirs, files in os.walk(root):
                if cur.count(os.sep) - base_depth >= max_depth: dirs[:] = []
                for f in files:
                    if f.lower() == low: return os.path.join(cur, f)
        if isinstance(path, str) and path.startswith(("http://", "https://")) and "/files/" in urllib.parse.urlparse(path).path:
            try:
                u = urllib.parse.urlparse(path)
                rel = urllib.parse.unquote(u.path.split("/files/", 1)[1])
                d = os.path.dirname(rel)
                for root in ("special://temp/elementum_downloads/", "special://temp/elementum/"):
                    cand = os.path.join(xbmcvfs.translatePath(root), d, n)
                    if os.path.isfile(cand): return cand
                base = u.path.rsplit("/", 1)[0]
                return urllib.parse.urlunparse(u._replace(path=base + "/" + urllib.parse.quote(n), query="", fragment=""))
            except (ValueError, OSError):
                pass
        return None

    def kodi_sub(self, st, path):
        d = self.sub_req(st)
        if d["on"] and d.get("name") and not d.get("file"):
            f = self.find_sub(d["name"], path)
            if f: d["file"] = f
        return d

    @staticmethod
    def sub_key(d):
        return (bool(d.get("on")), d.get("index"), d.get("total"), d.get("name") or "", d.get("file") or "")

    def refresh_choices(self, st):
        s = self.s
        kodi_subs = list((st or {}).get("subtitles") or [])
        s["kodi_subs"] = kodi_subs
        if s.get("local"):
            subs = list(kodi_subs[:s.get("base", len(kodi_subs))])
        else:
            s["base"] = len(kodi_subs)
            subs = list(kodi_subs)
        subs += [{"name": os.path.basename(f), "language": ""} for f in s.get("got") or []]
        return subs

    def sub_choices(self, st=None):
        if st is not None:
            return self.refresh_choices(st)
        s = self.s
        kodi_subs = s.get("kodi_subs") or []
        subs = list(kodi_subs[:s.get("base", len(kodi_subs))]) if s.get("local") else list(kodi_subs)
        subs += [{"name": os.path.basename(f), "language": ""} for f in s.get("got") or []]
        return subs

    @staticmethod
    def choice_label(x, i):
        return " · ".join(t for t in (x.get("language"), x.get("name")) if t) or "%s %d" % (tr(32022), i + 1)

    def state_subs(self):
        return [{"index": i, "name": x.get("name") or "", "lang": x.get("language") or ""} for i, x in enumerate(self.sub_choices())]

    def state_sub(self):
        d = self.s.get("sub") if isinstance(self.s.get("sub"), dict) else {}
        return {k: d.get(k) for k in ("on", "index", "total", "lang", "name") if k in d}

    def choose_sub(self, index, st=None):
        """Chooses a subtitle from the Kodi list. Requests from the phone and the app use it too."""
        s = self.s
        if not s:
            return False
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        st = st or self.streams()
        if not st:
            return False
        subs = self.refresh_choices(st)
        if index < 0:
            sub = {"on": False, "index": -1, "total": s["base"] if s.get("local") else len(subs), "lang": ""}
        else:
            if index >= len(subs):
                return False
            entry = subs[index]
            sub = {"on": True, "index": index, "total": s["base"] if s.get("local") else len(subs), "lang": entry.get("language") or "", "name": entry.get("name") or ""}
            if index >= s["base"] and index - s["base"] < len(s.get("got") or []):
                sub["file"] = s["got"][index - s["base"]]
            elif not s.get("local"):
                f = self.find_sub(sub.get("name"), s.get("path"))
                if f:
                    sub["file"] = f
        s["sub"] = sub
        self.link.ask(do="sub", sess=s["id"], **sub)
        return True

    def send(self, path, title, pos, total, audio, sub, plays, st, media="video"):
        local = path.startswith("/") and os.path.isfile(path)
        if media != "video":
            sub = {"on": False, "index": None, "total": 0, "lang": ""}
        if not local and isinstance(sub, dict) and sub.get("on") and not sub.get("file"):
            f = self.find_sub(sub.get("name"), path)
            if f: sub = dict(sub, file=f)
        plugin = self.plugin_id()
        r = self.link.ask(do="play", path=path, title=title, pos=pos, dur=total, audio=audio, sub=sub, origin="Kodi", plugin=plugin)
        if not r or not r.get("ok"):
            self.drop_late()
            if self.s:
                self.link.ask(do="stop", sess=self.s["id"])
            return self.back_to_kodi(pos, (r or {}).get("error") or tr(32021))
        self.s = {"id": r["sess"], "path": path, "title": title, "pos": pos, "dur": r.get("dur") or total, "begin": pos, "played": False, "state": "LOADING", "seek": None,
                  "seek_t": 0.0, "poll": 0.0, "plays": plays, "st": st, "audio": audio, "sub": sub, "miss": 0, "base": len(st.get("subtitles") or []), "got": [],
                  "kodi_subs": list(st.get("subtitles") or []) if media == "video" else [], "plugin": plugin, "media": media,
                  "local": local, "sub_key": self.sub_key(sub) if isinstance(sub, dict) else None,
                  "sub_base": (bool(sub.get("on")), sub.get("index"), sub.get("total"), sub.get("name") or "") if isinstance(sub, dict) else None, "sub_poll": 0.0}

    def back_to_kodi(self, pos=None, msg=""):
        """Removes the panel and lets the video go on here."""
        self.s = None
        self.uncover()
        try:
            if pos is not None and self.pl.isPlaying():
                if abs(self.pl.getTime() - pos) > 3:
                    self.pl.seekTime(pos)
                if xbmc.getCondVisibility("Player.Paused"):
                    self.pl.pause()
        except RuntimeError:
            pass
        if msg:
            xbmcgui.Dialog().notification("TV Cast", "%s. %s" % (msg.rstrip("."), tr(32019)), xbmcgui.NOTIFICATION_INFO, 5000)

    # ---- end
    def finish(self, stop_kodi=True, msg=""):
        self.close_menu()
        self.keep(self.s, True)
        self.video = None
        s, self.s = self.s, None
        nxt = False
        if s.get("dl"):                  # the TV stopped with the subtitle search open
            xbmc.executebuiltin("Dialog.Close(subtitlesearch)")
        if stop_kodi and self.pl.isPlaying():
            at = 0.97 * s["dur"] if s.get("end") else s["pos"]
            if s["played"] and self.follow(at):
                for _ in range(30):
                    if self.mon.waitForAbort(0.1) or not self.pl.isPlaying() or abs(self.pl.getTime() - at) < 5:
                        break
                self.mon.waitForAbort(0.5)
            pls = xbmc.PlayList(xbmc.PLAYLIST_MUSIC if s.get("media") == "music" else xbmc.PLAYLIST_VIDEO)
            nxt = bool(s.get("end")) and 0 <= pls.getposition() < pls.size() - 1
            self.pl.playnext() if nxt else self.pl.stop()
            for _ in range(40):          # Kodi saves its own old position on close: ours comes after
                if self.mon.waitForAbort(0.1) or not self.pl.isPlaying() or (nxt and self.media_path() != s["path"]):
                    break
        if nxt:
            self.late = s                # the next one is already starting: saves after handing it to the TV
        else:
            self.uncover()
            self.save(s)
        if msg:
            xbmcgui.Dialog().notification("TV Cast", msg, xbmcgui.NOTIFICATION_INFO, 4000)

    def save(self, s):
        # Media from an add-on or link has no file in Kodi to save a position to: the add-on itself takes care of that, if it does.
        if not s.get("local") or not s["played"] or s["plays"] is None:       # None: Kodi does not let this file be saved from here, so the position of the player stays
            return
        done = bool(s.get("end")) or (s["dur"] and s["pos"] >= 0.92 * s["dur"])
        at = 0.0 if done or s["pos"] < SAVE_MIN else float(s["pos"])
        media = s.get("media", "video")
        want = {"file": s["path"], "media": media, "resume": {"position": at, "total": float(s["dur"])}}
        if done:
            want["playcount"] = s["plays"] + 1
            want["lastplayed"] = time.strftime("%Y-%m-%d %H:%M:%S")
        for _ in range(6):               # repeats until it holds: Kodi may save its own a little later
            self.mon.waitForAbort(0.4)
            rpc("Files.SetFileDetails", **want)
            self.mon.waitForAbort(0.3)
            d = (rpc("Files.GetFileDetails", file=s["path"], media=media, properties=["resume", "playcount"]) or {}).get("filedetails") or {}
            good = abs(float((d.get("resume") or {}).get("position") or 0) - at) < 2 and (not done or int(d.get("playcount") or 0) == want["playcount"])
            if good and s.get("sure"):
                return
            s["sure"] = good

    # ---- during
    def toggle(self):
        s = self.s
        if s["state"] in ("PLAYING", "PAUSED", "BUFFERING"):
            on = s["state"] != "PAUSED"
            self.link.ask(do="pause" if on else "resume", sess=s["id"])
            s["state"] = "PAUSED" if on else "PLAYING"
            s["poll"] = time.time() + 0.8          # the TV takes up to half a second to tell that it changed

    def move(self, d=None, to=None):
        s = self.s
        base = s["seek"] if s["seek"] is not None else s["pos"]
        s["seek"] = max(0.0, min((s["dur"] or 1e6) - 2, to if to is not None else base + d))
        s["seek_t"] = time.time()

    def fresh(self):
        """The position now, and not the one of the last query."""
        r = self.link.ask(do="state") or {}
        if r.get("active") and r.get("sess") == self.s["id"] and r.get("pos"):
            self.s["pos"] = r["pos"]
        return self.s["pos"]

    def menu(self):
        s = self.s
        video = s.get("media", "video") == "video"
        if video:
            items, ops = [tr(32014), tr(32023), tr(32015), tr(32016), tr(32017)], [0, 1, 2, 3, 4]
        else:
            items, ops = [tr(32015), tr(32016), tr(32017)], [2, 3, 4]
        self.ask_user(lambda: xbmcgui.Dialog().contextmenu(items), lambda k: self.menu_pick(ops[k] if 0 <= k < len(ops) else -1))

    def menu_pick(self, op):
        if 0 <= op <= 2:
            self.option(("subs", "subsearch", "audio")[op])
        elif op == 3:
            self.handoff()
        elif op == 4:
            self.end_tv()

    def option(self, what):
        """Subtitle, subtitle search or audio: from the menu of the panel or from the buttons of the phone."""
        s, st, name = self.s, self.streams(), self.choice_label
        if s.get("media", "video") != "video" and what != "audio":
            return
        if what == "subs":
            subs = self.refresh_choices(st)
            cur = s["sub"].get("index") if s["sub"].get("on") else -1
            items, pre = [tr(32018)] + [name(x, i) for i, x in enumerate(subs)], (cur if isinstance(cur, int) else -1) + 1
            self.ask_user(lambda: xbmcgui.Dialog().select(tr(32014), items, preselect=pre), lambda k: self.choose_sub(k - 1, st) if k >= 0 else None)
        elif what == "subsearch":
            self.search()
        elif what == "audio":
            items, pre = [name(x, i) for i, x in enumerate(st.get("audiostreams") or [])], s["audio"] if isinstance(s["audio"], int) else -1
            self.ask_user(lambda: xbmcgui.Dialog().select(tr(32015), items, preselect=pre), self.choose_audio)

    def choose_audio(self, k):
        s = self.s
        if k >= 0 and k != s["audio"]:
            played, plays, base, got, seen = s["played"], s["plays"], s["base"], s["got"], s["sub_base"]
            self.send(s["path"], s["title"], self.fresh(), s["dur"], k, s["sub"], plays, s["st"], s.get("media", "video"))
            if self.s:
                self.s.update(played=played, base=base, got=got, sub_base=seen)      # the subtitle chosen on the phone stays

    def handoff(self):
        """Releases the TV and gives the playback back to Kodi, at the current position, without ending the video."""
        s = self.s
        if not s:
            return
        pos = self.fresh()
        self.link.ask(do="stop", sess=s["id"])
        self.back_to_kodi(pos)

    # ---- download a subtitle: the search is the one of Kodi itself; here only the file it saved is found
    @staticmethod
    def elementum_subs():
        """Folders where Elementum saves the subtitles it downloads, before Kodi copies them to its own."""
        try:
            with open(xbmcvfs.translatePath("special://profile/addon_data/plugin.video.elementum/settings.json"), encoding="utf-8") as f:
                cfg = json.load(f).get("Settings") or {}
        except (OSError, ValueError, AttributeError):
            cfg = {}
        out = [os.path.join(xbmcvfs.translatePath(v), "Subtitles") for v in (cfg.get("download_path"), cfg.get("library_path"), "special://temp/elementum/", "special://profile/addon_data/plugin.video.elementum/downloads/") if isinstance(v, str) and v and v != "."]
        return [d for d in dict.fromkeys(out) if os.path.isdir(d)]

    def forget_dirs(self):
        """Kodi keeps the list of each folder it reads and refuses a file created later by another program: "Saving of subtitle ... failed".
        Deleting a file through Kodi discards that list."""
        for d in self.elementum_subs():
            f = os.path.join(d, ".tvcast")
            try:
                open(f, "w").close()
                xbmcvfs.delete(f)
                if os.path.exists(f): os.unlink(f)
            except OSError:
                pass

    def sub_files(self):
        """Subtitles in the folders where Kodi saves the downloaded ones: the one of the video, the one chosen in its settings or the temporary one."""
        own = (rpc("Settings.GetSettingValue", setting="subtitles.custompath") or {}).get("value") or ""
        out = {}
        dirs = {xbmcvfs.translatePath(own) if own else "", xbmcvfs.translatePath("special://temp/")} | set(self.elementum_subs())
        if self.s.get("local"):
            dirs.add(os.path.dirname(self.s["path"]))
        for d in dirs:
            try:
                for f in os.scandir(d) if d else ():
                    if f.is_file():
                        t = f.stat()
                        out[f.path] = (t.st_mtime_ns, t.st_size, t.st_ino)
            except OSError:
                pass
        return out

    def search(self):
        s = self.s
        if not (rpc("Addons.GetAddons", type="xbmc.subtitle.module", enabled=True) or {}).get("addons"):
            xbmcgui.Dialog().ok("TV Cast", tr(32024))
            return
        s["dl"] = {"old": self.sub_files(), "paused": s["state"] == "PLAYING", "t": time.time(), "seen": False}
        if s["dl"]["paused"]:
            self.toggle()
        self.forget_dirs()
        xbmc.executebuiltin("ActivateWindow(subtitlesearch)")

    def searching(self):
        """Called on every turn while the search is open; the TV is still followed as usual."""
        s = self.s
        d = s["dl"]
        if xbmc.getCondVisibility("Window.IsVisible(subtitlesearch)"):
            d["seen"] = True
            if time.time() - d.get("look", 0) >= 1:
                d["look"] = time.time()
                new = [v for f, v in self.sub_files().items() if d["old"].get(f) != v and f.lower().endswith(SUBS) and v[1]]
                if new and time.time() - max(v[0] for v in new) / 1e9 > 2:       # already downloaded and the window did not close: Kodi could not copy it
                    xbmc.executebuiltin("Dialog.Close(subtitlesearch)")
            return
        if not d["seen"] and time.time() - d["t"] < 3:         # still opening
            return
        del s["dl"]
        new = [(v[0], f) for f, v in self.sub_files().items() if d["old"].get(f) != v]
        good = [x for x in new if x[1].lower().endswith(SUBS)]
        if good:
            # the same subtitle may be in the temporary folder and in the one of the video: the final one is worth more
            tmp = xbmcvfs.translatePath("special://temp/")
            f = max(good, key=lambda x: (not x[1].startswith(tmp), x[0]))[1]
            if f not in s["got"]:
                s["got"].append(f)
            s["sub"] = {"on": True, "index": s["base"] + s["got"].index(f), "total": s["base"], "lang": "", "name": os.path.basename(f), "file": f}
            self.link.ask(do="sub", sess=s["id"], **s["sub"])
        elif any(x[1].lower().endswith((".sub", ".idx", ".sup", ".smi", ".txt")) for x in new):
            xbmcgui.Dialog().notification("TV Cast", tr(32025), xbmcgui.NOTIFICATION_INFO, 5000)
        if d["paused"] and s["state"] == "PAUSED":
            self.toggle()

    def refetch(self):
        """The video did not open: if the file downloaded by Elementum had been deleted, it downloads again."""
        if self.mon.waitForAbort(0.7):               # the Kodi log gets the reason right after the notice
            return
        if sources.recover(nav.LOG, xbmcvfs.translatePath("special://profile/addon_data/plugin.video.elementum/settings.json")):
            t = tr(32065)
            xbmcgui.Dialog().notification("TV Cast", t, xbmcgui.NOTIFICATION_INFO, 8000)
            try:
                self.nav.send(msg=t)
            except (OSError, AttributeError):        # no phone watching
                pass

    def end_tv(self):
        self.link.ask(do="stop", sess=self.s["id"])
        self.finish()

    def keys(self):
        ks, self.panel.keys = self.panel.keys, []
        for k in ks:
            if not self.s:
                return
            if k in STEP:
                self.key_t = time.time()
                self.move(STEP[k])
            elif k in OK or k in PAUSE:
                self.key_t = time.time()
                self.toggle()
            elif k in BACK or k in STOP:
                return self.end_tv()
            elif k in MENU:
                self.menu()
                return
            elif k in nav.PLAYOPT:
                self.option(k)
                return

    def tick(self):
        s, now = self.s, time.time()
        self.hold()
        if s.get("media", "video") == "video" and not s.get("local") and s.get("played") and now >= s.get("sub_poll", 0.0):
            s["sub_poll"] = now + 2.0
            st = self.streams()
            if st:
                self.refresh_choices(st)
                raw = self.sub_req(st)
                base = (raw["on"], raw.get("index"), raw.get("total"), raw.get("name") or "")
                if base != s.get("sub_base"):
                    sub = self.kodi_sub(st, s["path"])
                    key = self.sub_key(sub)
                    s["sub_base"] = base
                    s["sub_key"] = key
                    if sub.get("on"):
                        s["sub"] = sub
                        self.link.ask(do="sub", sess=s["id"], **sub)
        if s["seek"] is not None and now - s["seek_t"] > 0.35 and s["state"] in ("PLAYING", "PAUSED"):
            s["pos"], s["seek"] = s["seek"], None
            self.link.ask(do="seek", sess=s["id"], pos=s["pos"])
            s["poll"] = now + 1.0
        down = self.down.look(s["path"], s["state"] == "PAUSED") if s.get("plugin") == nav.ELEMENTUM else None
        self.down_now = down
        if now >= s["poll"]:
            s["poll"] = now + 0.5
            has_next, has_prev = self.playlist_flags()
            r = self.link.ask(do="state", subs=self.state_subs(), sub=self.state_sub(), has_next=has_next, has_prev=has_prev,
                              media=s.get("media", "video"), down=down)       # TV Cast decides where to show it: always on the phone, on the TV only when paused
            if not r or not r.get("ok"):
                s["miss"] += 1
                if s["miss"] >= 4:
                    return self.finish(msg=tr(32021)) if s["played"] else self.back_to_kodi(s["begin"], tr(32021))
                return
            s["miss"] = 0
            if r["sess"] != s["id"] or r["taken"] or not r["active"]:
                mine = r["sess"] == s["id"]
                if mine and r["pos"]:
                    s["pos"] = r["pos"] if s["played"] else s["pos"]
                s["end"] = mine and r["end"]
                if s["played"]:
                    return self.finish(msg=r["error"] if mine else "")
                return self.back_to_kodi(s["begin"], r["error"] or tr(32020))
            s["state"], s["note"] = r["state"], r["note"]
            cmd = r.get("cmd")
            if isinstance(cmd, dict):
                if cmd.get("handoff"):
                    self.handoff()
                    return
                if cmd.get("next"):
                    xbmc.executebuiltin("PlayerControl(Next)")
                    return
                if cmd.get("prev"):
                    xbmc.executebuiltin("PlayerControl(Previous)")
                    return
                if "sub" in cmd:
                    self.choose_sub(cmd.get("sub"))
            if r["state"] in ("PLAYING", "PAUSED", "BUFFERING"):
                s["played"] = True
                s["pos"] = r["pos"] or s["pos"]
                s["dur"] = r["dur"] or s["dur"]
                still = r["state"] == "PAUSED"
                # A seek makes the paused player fill its buffer again. On a link that repeats the download the TV is already doing.
                gap = SYNC if s.get("local") or s.get("plugin") == nav.ELEMENTUM else 0 if still and not s.get("still") else SYNC_LINK
                s["still"] = still
                if s["seek"] is None and now - self.sync_t > gap:
                    self.sync_t = now
                    self.follow(s["pos"])
        if self.panel:
            for name, text in zip(("down1", "down2"), down_text(down if ADDON.getSettingBool("down_info") else None)):
                self.panel.put(name, text)
            txt = tr({"PLAYING": 32011, "PAUSED": 32012, "BUFFERING": 32026}.get(s["state"], 32010))
            self.panel.refresh(txt, s["seek"] if s["seek"] is not None else s["pos"], s["dur"], s.get("note") or "",
                               s["state"] in ("PLAYING", "PAUSED", "BUFFERING"), s["state"] in ("LOADING", "BUFFERING"))

    def events(self):
        q, self.pl.q = self.pl.q, []
        for e in q:
            if e[0] == "started":
                self.started()
            elif e[0] == "av":
                self.av()
            elif e[0] == "stopped":
                self.offer = None
                if self.s:                                   # stopped here, by the X key or a phone with the Kodi app: the TV stops too
                    self.link.ask(do="stop", sess=self.s["id"])
                    self.finish(stop_kodi=False)
                else:
                    self.uncover()
                    self.left()
            elif e[0] == "failed":
                threading.Thread(target=self.refetch, daemon=True).start()
            elif self.s and self.s["played"]:
                # the same key reaches the panel and the paused player: only what came from outside counts here, such as a Kodi remote on the phone
                t = e[-1]
                if abs(t - self.key_t) < 1.2 or abs(t - self.pause_t) < 0.3 or (e[0] == "seek" and 0 <= t - self.sync_t < 3):
                    continue
                if e[0] == "resumed":
                    self.toggle()
                elif e[0] == "seek" and abs(e[1] - self.s["pos"]) > 2:
                    self.move(to=e[1])

    def step(self):
        self.answered()
        if self.s and self.panel:
            self.keys()
        self.events()
        if self.s and self.s.get("dl"):
            self.searching()
        if self.s:
            self.tick()
        if time.time() - self.video_t > 5:
            self.keep(self.s)
        if self.late and (self.s or not self.panel):
            old, self.late = self.late, None
            self.save(old)

    def run(self):
        self.nav = nav.Nav(self)
        self.nav.start()
        while not self.mon.waitForAbort(0.1 if (self.s or self.panel) else 0.3):
            try:
                self.step()
            except Exception as e:                           # never leaves the screen covered because of an error of ours
                xbmc.log("[service.tvcast] %r" % e, xbmc.LOGERROR)
                if self.s:
                    self.link.ask(do="stop", sess=self.s["id"])
                self.back_to_kodi(self.s["pos"] if self.s else None)
        self.keep(self.s, True)
        s, self.s = self.s, None
        self.leave_panel()
        if s:
            self.link.tell(do="stop", sess=s["id"])
            self.save(s)
        self.left()
        self.link.close()
        self.join()

    def leave_panel(self):
        """While Kodi waits for the script to end its screen is stopped, and closing or destroying the panel would wait for the screen forever.
        The panel is left alive, and Kodi closes it by the queue as soon as the script is gone."""
        p, self.panel = self.panel, None
        if p:
            ctypes.pythonapi.Py_IncRef(ctypes.py_object(p))
            xbmc.executebuiltin("Dialog.Close(all,true)")

    def join(self):
        """Kodi waits for every thread of the script. One that stays goes to the log with the place where it is."""
        self.nav.close()
        end = time.time() + 1.5
        rest = [t for t in threading.enumerate() if t not in (threading.current_thread(), threading.main_thread())]
        for t in rest:
            t.join(max(0.0, end - time.time()))
        frames = sys._current_frames()
        for t in rest:
            if t.is_alive() and t.ident in frames:
                xbmc.log("[service.tvcast] still running: %s\n%s" % (t.name, "".join(traceback.format_stack(frames[t.ident]))), xbmc.LOGWARNING)


if __name__ == "__main__":
    Service().run()
