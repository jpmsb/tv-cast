"""The Elementum submenu the person is in, such as "Movies › Mystery". Kodi only tells the name of the add-on, the same in every folder;
the names come from the item used to enter and, for a folder already open, from the menus that Elementum itself lists."""
import json
import re
import threading
import time
import urllib.parse
import urllib.request

from words import tr

ID = "plugin.video.elementum"
ROOT = "plugin://%s/" % ID
API = "http://127.0.0.1:65220/"
GROUP = {"genres", "languages", "countries"}          # menus on the way: "Movies › Mystery" and not "Movies › Genres › Mystery"


def split(path):
    """Folder key, page and search of an Elementum address, or None if it is not one."""
    if not path.startswith(ROOT):
        return None
    u = urllib.parse.urlsplit(path[len(ROOT):])
    q = dict(urllib.parse.parse_qsl(u.query))
    page = q.get("page", "")
    find = q.get("q") or q.get("query") or q.get("keyword") or ""
    return urllib.parse.unquote(u.path).strip("/"), int(page) if page.isdigit() else 1, find


def name(t):
    return re.sub(r"\s+>\s+", " › ", t.strip())[:80]


class Trail:
    def __init__(self, fetch=None):
        self.fetch = fetch or self._fetch
        self.menu = {}             # key: list of key and name pairs, of the fixed menus
        self.seen = {}             # the same, of the items the focus went through
        self.url = {}              # key: address as Elementum writes it
        self.t = 0.0
        self.th = None

    @staticmethod
    def _fetch(key):
        with urllib.request.urlopen(API + key + "?doresume=false", timeout=6) as r:
            return [(i.get("label") or "", i.get("path") or "") for i in json.loads(r.read().decode("utf-8")).get("items") or []]

    def load(self):
        """Reads the menus once, on its own thread: the screen does not wait for it."""
        if self.menu or self.th and self.th.is_alive() or time.time() - self.t < 20:
            return
        self.t = time.time()
        self.th = threading.Thread(target=self._load, daemon=True)
        self.th.start()

    def _load(self):
        menu = {}

        def read(key, up):
            for label, path in self.fetch(key + "/" if key in ("movies", "shows") else key):
                s = split(path)
                if s and s[0] and label and s[0] not in menu:
                    menu[s[0]] = up + [(s[0], name(label))]
                    self.url[s[0]] = path
        try:
            read("", [])
            for a in ("movies", "shows"):
                if a in menu:
                    read(a, menu[a])
                    for b in sorted(GROUP):
                        if a + "/" + b in menu:
                            try:
                                read(a + "/" + b, menu[a])
                            except (OSError, ValueError):
                                pass
        except (OSError, ValueError):               # Elementum still starting
            pass
        if len(menu) > 3:
            self.menu = menu

    def find(self, key, show="", season=""):
        """Key and name pairs down to the folder."""
        if not key:
            return []
        got = self.menu.get(key) or self.seen.get(key)
        if got:
            return got
        m = re.match(r"(movies|shows)/(\w+)/(genre|language|country)/([^/]+)$", key)
        if m and m[2] != "popular":                 # "Recently released", from the menu of the item
            up = self.menu.get("%s/popular/%s/%s" % (m[1], m[3], m[4]))
            if up:
                return up + [(key, tr(32043))] if m[2] == "recent" else up
        m = re.match(r"show/\d+(?:/season/(\d+))?", key)
        if m:
            up = self.menu.get("shows") or [("shows", tr(32042))]
            if show:
                up = up + [(m[0].split("/season")[0] + "/seasons", show)]
            return up + [(key, tr(32041) % m[1])] if m[1] else up
        return self.menu.get(key.split("/")[0]) or []

    def at(self, path, show=""):
        """Names down to the folder and page, or None outside Elementum."""
        s = split(path)
        if not s:
            return None
        self.load()
        got = self.find(s[0], show)
        out = [n for _k, n in got]
        if s[2]:
            out.append("“%s”" % s[2][:60])
        return out, s[1]

    def above(self, path, i, show=""):
        """Address of folder number `i` on the way to `path`, or None if it is not above it."""
        s = split(path)
        up = self.find(s[0], show) if s else []
        if not 0 <= i < len(up) or up[i][0] == s[0] and not s[2]:
            return None
        return self.url.get(up[i][0]) or ROOT + urllib.parse.quote(up[i][0])

    def note(self, here, path, label):
        """The focus is on `label`, which opens `path`, inside the folder `here`."""
        a, b = split(here), split(path)
        if not a or not b or not b[0] or not label or label == ".." or b[0] in self.menu or b[0] == a[0]:
            return
        up = self.find(a[0])
        if any(k == b[0] for k, _n in up):          # the folder has changed but the list has not yet
            return
        self.seen.pop(b[0], None)
        self.seen[b[0]] = up + [(b[0], name(label))]
        self.url[b[0]] = path
        if len(self.seen) > 400:
            self.seen.pop(next(iter(self.seen)))
