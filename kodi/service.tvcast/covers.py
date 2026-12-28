"""Covers of the listed items. Kodi only downloads the ones shown on its own screen; here it is asked to download those of the whole
list, for the phone and the computer. The images stay in the thumbnail folder that Kodi already uses."""
import collections
import json
import os
import threading
import time
import urllib.parse
import zlib

import xbmc
import xbmcvfs

IMG = (".jpg", ".jpeg", ".png", ".webp", ".tbn")
IDLE = 10       # seconds without work before a download thread ends


def cached(url):
    """File that Kodi has already stored for this image, or ''."""
    try:
        r = json.loads(xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Textures.GetTextures", "params": {
            "properties": ["cachedurl"], "filter": {"field": "url", "operator": "is", "value": url}}}))).get("result") or {}
    except ValueError:
        return ""
    for t in r.get("textures") or []:
        if t.get("cachedurl"):
            p = xbmcvfs.translatePath("special://thumbnails/" + t["cachedurl"])
            if os.path.isfile(p):
                return p
    return ""


def find(url, fetch=True):
    """Local path of the image; with `fetch`, Kodi downloads it if it does not have it yet."""
    raw = urllib.parse.unquote(url[8:].rstrip("/")) if url.startswith("image://") else url
    if raw.startswith("special://"):
        raw = xbmcvfs.translatePath(raw)
    if raw.startswith("/") and raw.lower().endswith(IMG) and os.path.isfile(raw):
        return raw
    p = cached(url) or (cached(raw) if raw != url else "")
    if p or not fetch or url.startswith("image://video@"):       # frame taken from a video: only if Kodi has already made it
        return p
    f = xbmcvfs.File(url if url.startswith("image://") else "image://" + urllib.parse.quote(url, safe="") + "/")
    try:
        f.size()
    finally:
        f.close()
    return cached(url) or (cached(raw) if raw != url else "")


class Covers:
    """Queue with 4 downloads at a time. The covers near what is in view go first."""

    def __init__(self, mon):
        self.mon = mon
        self.cv = threading.Condition()
        self.q = collections.deque()
        self.url, self.path, self.tries, self.busy = {}, {}, {}, set()
        self.out = {}            # ready, or '' when given up, waiting for whoever sends them
        self.workers = 0

    def key(self, url):
        k = "%08x%08x" % (zlib.crc32(url.encode()), zlib.adler32(url.encode()))
        with self.cv:
            if len(self.url) > 20000:
                self.url.clear()
                self.path.clear()
            self.url[k] = url
        return k

    def ask(self, keys, first):
        """Asks for covers; the ones already resolved come back at once in `out`."""
        with self.cv:
            for k in (reversed(keys) if first else keys):
                if k in self.path:
                    self.out[k] = self.path[k]
                elif k not in self.busy:
                    self.q.appendleft(k) if first else self.q.append(k)
            while self.q and self.workers < 4:
                threading.Thread(target=self.work, daemon=True).start()
                self.workers += 1
            self.cv.notify_all()

    def take(self):
        with self.cv:
            o, self.out = self.out, {}
            return o

    def clear(self):
        with self.cv:
            self.q.clear()

    def work(self):
        end = time.monotonic() + IDLE
        while not self.mon.abortRequested():
            with self.cv:
                if not self.q:
                    if time.monotonic() > end:       # ask starts another one when there is work
                        self.workers -= 1
                        return
                    self.cv.wait(0.5)
                    continue
                k = self.q.popleft()
                end = time.monotonic() + IDLE
                if k in self.path or k in self.busy or k not in self.url:
                    continue
                self.busy.add(k)
                url = self.url[k]
            try:
                p = find(url)
            except Exception as e:
                p = ""
                xbmc.log("[service.tvcast] cover: %r" % e, xbmc.LOGWARNING)
            with self.cv:
                self.busy.discard(k)
                n = self.tries[k] = self.tries.get(k, 0) + 1
                if p:
                    self.path[k] = self.out[k] = p
                elif n < 2:
                    self.q.append(k)
                else:
                    self.tries.pop(k)
                    self.out[k] = ""       # gives up for now; opening the list again makes another try
