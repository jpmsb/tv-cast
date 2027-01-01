"""What only shows up in kodi.log: the progress of the search for sources and the file that Elementum could not find to play.
Kodi shows the search in a notice in the corner of the screen, whose text add-ons cannot read."""
import json, os, re, threading, time, urllib.parse, urllib.request

from progress import HOST
from words import tr

# the Burst add-on
BEGIN = re.compile(r"\[script\.elementum\.burst\] Burstin' with (.+)")
ONE = re.compile(r"\[script\.elementum\.burst\] \[[^\]]+\] >>\s+(.+?) returned\s+(\d+) results in")
END = re.compile(r"\[script\.elementum\.burst\] Providers returned (\d+) results in")
# the search of Elementum itself, since 0.1.122, which writes the identifiers of the sites instead of their names
OWN = r"\[plugin\.video\.elementum\] \S+\s+%s\s.*?"
BEGIN_OWN = re.compile(OWN % "burst" + r"Searching \w+ with (.+)")
ONE_OWN = re.compile(OWN % "burst" + r"\[([^][]+)\] returned (\d+) results in")
LATE_OWN = re.compile(OWN % "burst" + r"Search timed out after")
MISS = re.compile(r"(?m)^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*?(?:CCurlFile|CFileCache)::Open - <(http://127\.0\.0\.1:\d+)/files/([^>|]+)")


class Search:
    """Progress of a search, read from the end of the log. Burst and Elementum may search at the same time, if the user chose both."""
    def __init__(self, log, get=None):
        self.log = log
        self.get = get or self._get
        self.pos = None
        self.label = {}                                # names of the sites, by identifier
        self.names, self.done, self.found, self.left = [], {}, None, set()

    def clear(self):
        label = self.label
        self.__init__(self.log, self.get)
        self.label = label

    @staticmethod
    def _get():
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(HOST + "/api/providers", timeout=4) as r:
            return json.loads(r.read().decode("utf-8"))

    def _learn(self):
        """Without the names, as when Elementum asks for a password, the identifiers are shown."""
        try:
            self.label = {x["id"]: x["name"] for x in self.get() if x.get("name")}
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            self.label = {}

    @property
    def on(self):
        return bool(self.names) and self.found is None

    def _begin(self, who, names):
        if not self.on or who in self.left:            # not the second of the two at the same time
            self.names, self.done, self.found, self.left = [], {}, None, set()
        self.left.add(who)
        self.names += [(who, x.strip()) for x in names.split(",") if x.strip()]

    def _end(self, who):
        self.left.discard(who)
        if self.names and not self.left and self.found is None:
            self.found = sum(self.done.values())

    def poll(self):
        try:
            with open(self.log, "rb") as f:
                size = f.seek(0, 2)
                if self.pos is None or self.pos > size:
                    self.pos = max(0, size - 65536)
                f.seek(self.pos)
                b = f.read(1 << 20)
        except OSError:
            return
        b = b[:b.rfind(b"\n") + 1]                     # half a line: left for the next time
        self.pos += len(b)
        for ln in b.decode("utf-8", "replace").splitlines():
            if "script.elementum.burst" in ln:
                who, begin, one, end = "burst", BEGIN, ONE, END
            elif "plugin.video.elementum" in ln:
                who, begin, one, end = "own", BEGIN_OWN, ONE_OWN, LATE_OWN
            else:
                continue
            m = begin.search(ln)
            if m:
                self._begin(who, m[1])
                if who == "own" and not self.label:
                    threading.Thread(target=self._learn, daemon=True).start()
                continue
            if end.search(ln):
                self._end(who)
                continue
            m = one.search(ln)
            if m and who in self.left:
                self.done[who, m[1].strip()] = int(m[2])
                if who == "own" and all(x in self.done for x in self.names if x[0] == who):
                    self._end(who)

    def text(self):
        """Percentage and lines, in the format of the Elementum progress windows. The app splits the lines at " - "."""
        if not self.on:
            n = self.found or 0
            return -1, [tr(32046), tr(32047 if n == 1 else 32048) % n] if n else [tr(32046)]
        k, n, s = min(len(self.done), len(self.names)), len(self.names), sum(self.done.values())
        wait = [self.label.get(x[1], x[1]) for x in self.names if x not in self.done]
        out = [tr(32049 if n == 1 else 32050) % (k, n)]
        out.append(tr(32051 if s == 1 else 32052) % s if k else tr(32053))
        if wait and k:
            names = ", ".join(wait[:3])
            out.append(tr(32055) % (names, len(wait) - 3) if len(wait) > 3 else tr(32054) % names)
        return int(k * 100 / n), out


def missing(log, now=None, span=20):
    """Pairs of Elementum address and path, of the files it could not deliver in the last seconds."""
    try:
        with open(log, "rb") as f:
            f.seek(max(0, f.seek(0, 2) - 131072))
            t = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    now, out = now or time.time(), []
    for w, base, rel in MISS.findall(t):
        rel = urllib.parse.unquote(rel)
        try:
            old = now - time.mktime(time.strptime(w, "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if -5 < old < span and (base, rel) not in out and ".." not in rel.split("/"):
            out.append((base, rel))
    return out


def recover(log, settings, now=None, get=None):
    """A video that Elementum considers downloaded but whose file was deleted: a recheck makes it download again.
    Only touches the torrent that has just failed to play. Returns True if any was fixed."""
    get = get or (lambda u: urllib.request.build_opener(urllib.request.ProxyHandler({})).open(u, timeout=6).read())
    miss = missing(log, now)
    if not miss:
        return False
    try:
        with open(settings, encoding="utf-8") as f:
            cfg = json.load(f).get("Settings") or {}
        root = cfg.get("download_path")
        if cfg.get("download_storage") != 0 or not root or not os.path.isdir(root):       # in memory there is no file anyway, and a folder that is offline, such as a USB drive, is not a deleted file
            return False
        ok = False
        for base, rel in miss:
            if os.path.exists(os.path.join(root, rel)):
                continue
            for t in json.loads(get(base + "/torrents/list")):
                if t.get("name") == rel.split("/")[0] and (t.get("progress") or 0) > 0 and re.fullmatch(r"[0-9a-f]{40}", str(t.get("id"))):
                    get(base + "/torrents/recheck/" + t["id"])
                    ok = True
        return ok
    except (OSError, ValueError, AttributeError, TypeError):
        return False
