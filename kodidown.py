"""Torrents of Elementum: what is downloading, paused or finished. Read from its local address only while somebody watches the Kodi tab."""
import json, re, shutil, threading, time, urllib.parse, urllib.request
from pathlib import Path

HOST = "http://127.0.0.1:65220"
CHECKING, FINISHED, SEEDING, PAUSED, BUFFERING, PLAYED = 1, 4, 5, 8, 9, 10
EVERY = 3
HASH = re.compile(r"[0-9a-f]{40}")
TAGS = r"\b(?:\d{3,4}p|4k|uhd|x26[45]|h\.?26[45]|web|bluray|bdrip|remux|hdr)\b"


def title(name):
    """"A.Show.S01E02.2160p.x265.mkv" becomes "A Show S01E02" and "A.Film.2026.2160p" becomes "A Film (2026)"."""
    tidy = lambda s: re.sub(r"[ _]+" if " " in name else r"[ ._]+", " ", s).strip(" -[(")
    if m := re.match(r"(.+?)[ ._-]+(s\d{1,2}(?:[ ._-]?e\d{1,3})?)\b", name, re.I): return f"{tidy(m[1])} {m[2].upper()}"
    if m := re.match(r"(.+)[ ._]*[\[( ._]((?:19|20)\d\d)[\]) ._]+.*" + TAGS, name, re.I): return f"{tidy(m[1])} ({m[2]})"
    return re.sub(r"\.(mkv|mp4|avi|ts|m4v)$", "", name, flags=re.I)


def names(path):
    """The parts of a local path or of the address of a video served by Elementum, one of which is the name of its torrent."""
    if path.startswith((HOST + "/", HOST.replace("127.0.0.1", "localhost") + "/")): path = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
    elif path.startswith("file://"): path = urllib.parse.unquote(path[7:])
    return {p for p in path.split("/") if p} if path.startswith("/") else set()


def free():
    """Free space where Elementum saves the videos, or None."""
    import kodilink
    try: return shutil.disk_usage(json.loads((kodilink.folder().parent.parent / "userdata/addon_data/plugin.video.elementum/settings.json").read_text())["Settings"]["download_path"] or Path("/nowhere")).free // 10**8 * 10**8
    except (OSError, ValueError, KeyError, TypeError): return None


class Downloads:
    def __init__(self, changed=lambda: None, get=None):
        self.changed = changed; self.get = get or self._get; self.out = []; self.free = None; self.marks = {}; self.held = set(); self.next = 0.0; self.th = None; self.lock = threading.RLock(); self.bad = 0        # held: paused from here, which stay on the line so that they can be resumed

    @staticmethod
    def _get(where):
        with urllib.request.urlopen(HOST + where, timeout=4) as r: return r.read()

    def tick(self):
        now = time.monotonic()
        if now < self.next or self.th and self.th.is_alive(): return
        self.next = now + EVERY; self.th = threading.Thread(target=self.read, daemon=True); self.th.start()

    def clear(self): self.out = []; self.marks = {}; self.next = 0.0

    def _left(self, i, pct, size, rate, now):
        """Seconds to the end by the measured progress, which also works when only part of the files is wanted."""
        m = self.marks.setdefault(i, [])
        if m and pct < m[-1][1]: m.clear()
        m.append((now, pct)); del m[:-40]
        if now - m[0][0] >= 20 and pct > m[0][1]: return int((100 - pct) * (now - m[0][0]) / (pct - m[0][1]))
        return int(size * (100 - pct) / 100 / rate) if rate > 0 and size else None

    def read(self, strict=False):
        """With strict, a failure is raised. Otherwise a short one keeps the last list."""
        with self.lock:
            try: ts = json.loads(self.get("/torrents/list")) or []; now = time.monotonic(); out = [x for x in (self._item(t, now) for t in ts) if x]; self.bad = 0
            except (OSError, ValueError, AttributeError, TypeError, KeyError) as e:
                if strict: raise OSError(str(e)) from e
                self.bad += 1
                if self.bad < 3: return
                out = []
            ids = {x["id"] for x in out}; self.held &= ids; self.marks = {k: v for k, v in self.marks.items() if k in ids}; room = free() if out else None
            if (out, room) != (self.out, self.free): self.out, self.free = out, room; self.changed()

    def _item(self, t, now):
        i, pct, code = str(t["id"]), float(t.get("progress") or 0), t.get("status_code")
        if not HASH.fullmatch(i): return None
        kind = "seed" if code == SEEDING else "done" if pct >= 100 or code in (FINISHED, PLAYED) else "check" if code == CHECKING else "down"; run = kind == "down"
        off = run and code == PAUSED; rate = int((t.get("download_rate") or 0) * 1024) if run and not off else 0; size = int(t.get("size_bytes") or 0); raw = str(t.get("name") or "")
        if off or not run: self.marks.pop(i, None)
        if not off: self.held.discard(i)
        return {"id": i, "raw": raw, "name": title(raw)[:160], "kind": kind, "code": code, "p": round(pct, 1), "size": size, "rate": rate, "eta": self._left(i, pct, size, rate, now) if run and not off else None, "off": off, "held": off and i in self.held}

    def _busy(self, paths):
        """Names in use: those of what is playing and of what is about to play. Torrents with the same name have the same files."""
        return set().union(*map(names, paths)) | {x["raw"] for x in self.out if x["code"] == BUFFERING}

    def shown(self, paths):
        """The list for the phone. `paths` are the addresses of what is playing."""
        busy = self._busy(paths); return [{**{k: v for k, v in x.items() if k not in ("raw", "code")}, "use": x["raw"] in busy} for x in self.out]

    def act(self, ids, then, paths=lambda: ()):
        """Pauses, resumes or deletes with the files those of the list. Returns how many. Raises OSError if Elementum does not answer.

        What is in use is never deleted, nor what shares its files with another torrent that stays."""
        with self.lock:
            self.read(True); L = [x for x in self.out if x["id"] in ids and (then == "kill" or x["kind"] == "down" and x["off"] == (then == "resume"))]; done = []
            if then == "kill":
                stay = {x["raw"] for x in self.out if x["id"] not in ids}; L = [x for x in L if x["raw"] not in stay]
            try:
                for x in L:
                    if then == "kill" and x["raw"] in self._busy(paths()): continue
                    self.get(f"/torrents/delete/{x['id']}?torrent=true&files=true" if then == "kill" else f"/torrents/{then}/{x['id']}"); done.append(x["id"])
                    if then == "pause": self.held.add(x["id"])
            except OSError:
                if not done: raise
            if not done: return 0
            time.sleep(.3 if then == "kill" else .7); self.read(True)
            if then == "resume" and self.out and all(x["code"] == PAUSED for x in self.out):         # even the finished ones say paused only when Elementum itself is: the others stay as they are
                for x in self.out:
                    if x["id"] not in done and x["off"]: self.get("/torrents/pause/" + x["id"])
                self.get("/torrents/resume"); time.sleep(.7); self.read(True)
            left = {x["id"] for x in self.out}; return sum(i not in left for i in done) if then == "kill" else len(done)
