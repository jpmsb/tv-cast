"""Progress of the video that Elementum is downloading: how much has arrived, speed, sources and time left.

The query is local and runs on its own; the main loop only takes the last answer."""
import json
import threading
import time
import urllib.parse
import urllib.request

HOST = "http://127.0.0.1:65220"


def ours(path):
    """Whether the address is of a video served by Elementum."""
    return path.startswith((HOST + "/", HOST.replace("127.0.0.1", "localhost") + "/"))


def pick(ts, path):
    """The torrent the video `path` comes from, or None. The address is http://127.0.0.1:65220/files/<torrent>/…"""
    u = urllib.parse.urlsplit(path)
    parts = [p for p in urllib.parse.unquote(u.path).split("/") if p]
    if parts and parts[0] == "files":
        parts = parts[1:]
    for t in ts:
        if t.get("name") and t["name"] in parts:
            return t
    on = [t for t in ts if t.get("download_rate") or 0 < (t.get("progress") or 0) < 100]
    return on[0] if len(on) == 1 else None


def left(marks, size, rate):
    """Seconds until the end. By the measured progress, which also works when only part of the torrent is downloaded; at the start, by the size."""
    (t0, p0), (t1, p1) = marks[0], marks[-1]
    if t1 - t0 >= 20 and p1 > p0:
        return (100 - p1) * (t1 - t0) / (p1 - p0)
    return size * (100 - p1) / 100 / rate if rate > 0 and size else None


class Watch:
    def __init__(self, get=None):
        self.get = get or self._get
        self.path = None
        self.reset()

    def reset(self):
        self.marks, self.rates, self.out = [], [], None
        self.next = self.at = 0.0
        self.th = None

    @staticmethod
    def _get():
        with urllib.request.urlopen(HOST + "/torrents/list", timeout=4) as r:
            return json.loads(r.read().decode("utf-8")) or []

    def look(self, path, paused):
        """Last reading, or None. It asks less often while the video is playing."""
        now = time.time()
        if path != self.path:
            self.path = path
            self.reset()
        if paused and self.next > now + 2:
            self.next = now
        if now >= self.next and not (self.th and self.th.is_alive()):
            self.next = now + (2 if paused else 4)
            self.th = threading.Thread(target=self._read, args=(path,), daemon=True)
            self.th.start()
        return self.out if now - self.at < 15 else None

    def _read(self, path):
        try:
            t = pick(self.get(), path)
        except (OSError, ValueError, AttributeError, TypeError):
            return
        if path != self.path or not t:
            return
        now, p = time.time(), min(100.0, float(t.get("progress") or 0))
        rate = float(t.get("download_rate") or 0) * 1024            # comes in KiB/s
        if self.marks and p < self.marks[-1][1]:                     # checking the files: the count starts over
            self.marks = []
        self.marks = [m for m in self.marks if now - m[0] <= 90] + [(now, p)]
        self.rates = self.rates[-2:] + [rate]
        rate = sum(self.rates) / len(self.rates)
        size = int(t.get("size_bytes") or 0)
        done = p >= 99.995
        eta = None if done or rate < 1024 else left(self.marks, size, rate)
        self.out = {"p": round(p, 1), "size": size, "rate": int(rate), "up": int(float(t.get("upload_rate") or 0) * 1024),
                    "seeds": int(t.get("seeders") or 0), "peers": int(t.get("peers") or 0), "eta": None if eta is None else int(min(eta, 10**7)), "done": done}
        self.at = now
