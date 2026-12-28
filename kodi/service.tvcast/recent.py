"""Videos left unfinished, to go on later from the same point. The list belongs to this add-on, because Kodi only keeps part of what comes from other add-ons."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import progress

KEEP = 20            # videos in the list
MIN_POS = 120        # less than this is only a look at the beginning
MIN_DUR = 300
DONE = 0.92
EVERY = 30           # seconds between writes while the video plays


def key(*parts):
    return hashlib.md5("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def made_up(title, address):
    """Whether Kodi took the title from the end of the address of a plugin that gave none, such as "play" of plugin://x/play/?id=1."""
    return address.startswith("plugin://") and title == urllib.parse.unquote(urllib.parse.urlsplit(address).path).rstrip("/").rsplit("/", 1)[-1]


def tidy(name):
    """A readable title for a file that has no title in Kodi: "A.Film.2026.2160p.x265" becomes "A Film (2026)" and "A.Show.S01E02.1080p", "A Show S01E02"."""
    m = re.match(r"(.+?)[ ._-]+(s\d{1,2}[ ._-]?e\d{1,3})\b", name, re.I)
    if m:
        return "%s %s" % (re.sub(r"[ ._]+", " ", m.group(1)).strip(" -[("), m.group(2).upper())
    m = re.match(r"(.+)[ ._]*[\[( ._]((?:19|20)\d\d)[\]) ._]+.*\b(?:\d{3,4}p|4k|x26[45]|h\.?26[45]|web|bluray|bdrip|remux|hdr)\b", name, re.I)
    if m:
        return "%s (%s)" % (re.sub(r"[ ._]+", " ", m.group(1)).strip(" -"), m.group(2))
    return name


def _get(where):
    with urllib.request.urlopen(progress.HOST + where, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def source(path, get=_get):
    """The torrent of a video served by Elementum and the address that opens it again, or None."""
    t = progress.pick(get("/torrents/list") or [], path)
    parts = [urllib.parse.unquote(p) for p in urllib.parse.urlsplit(path).path.split("/")]
    if not t or not t.get("id") or t.get("name") not in parts:
        return None
    return t["id"], opener(t["id"], get)


def opener(i, get=_get):
    """The address with which Elementum opens a torrent of its list, or an empty text."""
    return next((it["path"] for it in (get("/torrents/") or {}).get("items") or [] if "resume=" + i in (it.get("path") or "")), "")


def address(e, get=_get):
    """What Kodi has to open. A torrent that is no longer in Elementum comes from its history, which still knows where to download it."""
    if not e.get("hash"):
        return e["play"]
    if e["play"] and any(t.get("id") == e["hash"] for t in get("/torrents/list") or []):
        return e["play"] + "&doresume=false"
    return "plugin://plugin.video.elementum/history?infohash=%s&doresume=false" % e["hash"]


class Recent:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.ver = 0             # changes when the list on the phone has to change
        self.saved = 0.0
        self.dirty = False
        try:
            with open(path, encoding="utf-8") as f:
                self.items = [e for e in json.load(f) if isinstance(e, dict) and {"id", "title", "play", "pos", "dur"} <= e.keys()]
        except (OSError, ValueError, TypeError):
            self.items = []
        for e in self.items:
            if e.get("file") and made_up(e["title"], e["play"]):
                e.update(title=tidy(os.path.splitext(urllib.parse.unquote(e["file"]))[0]), guess=True)

    def _save(self):
        tmp = self.path + ".new"
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False)
        os.replace(tmp, self.path)
        self.saved = time.time()
        self.dirty = False

    def note(self, video, pos, dur, end=False, now=False):
        """Keeps the point of the video, or takes it out of the list when it got to the end."""
        if dur < MIN_DUR or not end and pos < MIN_POS:
            return
        with self.lock:
            old = next((e for e in self.items if e["id"] == video["id"]), None)
            if end or pos >= DONE * dur:
                if old:
                    self.items.remove(old)
                    self.ver += 1
                    self._save()
                return
            first = not old or self.items[0] is not old
            if old:
                self.items.remove(old)
                if video.get("guess") and not old.get("guess"):          # opened again by an address without the details
                    video = dict(video, guess=False, **{k: old.get(k) or "" for k in ("title", "sub", "art")})
            self.items.insert(0, dict(video, pos=int(pos), dur=int(dur), at=int(time.time())))
            del self.items[KEEP:]
            self.dirty = True
            if first or now or time.time() - self.saved > EVERY:
                self.ver += 1
                self._save()

    def flush(self):
        with self.lock:
            if self.dirty:
                self.ver += 1
                self._save()

    def get(self, i):
        with self.lock:
            return next((dict(e) for e in self.items if e["id"] == i), None)

    def drop(self, i):
        with self.lock:
            self.items = [e for e in self.items if e["id"] != i]
            self.ver += 1
            self._save()

    def list(self):
        with self.lock:
            return [dict(e) for e in self.items]
