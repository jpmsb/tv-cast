"""Downloads that Elementum keeps running after the video is closed. Read from its local address only while somebody watches the Kodi tab."""
import json, re, threading, time, urllib.request

HOST = "http://127.0.0.1:65220"
FINISHED, SEEDING, PAUSED, PLAYED = 4, 5, 8, 10
EVERY = 3
HASH = re.compile(r"[0-9a-f]{40}")
TAGS = r"\b(?:\d{3,4}p|4k|uhd|x26[45]|h\.?26[45]|web|bluray|bdrip|remux|hdr)\b"


def title(name):
    """"A.Show.S01E02.2160p.x265.mkv" becomes "A Show S01E02" and "A.Film.2026.2160p" becomes "A Film (2026)"."""
    tidy = lambda s: re.sub(r"[ _]+" if " " in name else r"[ ._]+", " ", s).strip(" -[(")
    if m := re.match(r"(.+?)[ ._-]+(s\d{1,2}(?:[ ._-]?e\d{1,3})?)\b", name, re.I): return f"{tidy(m[1])} {m[2].upper()}"
    if m := re.match(r"(.+)[ ._]*[\[( ._]((?:19|20)\d\d)[\]) ._]+.*" + TAGS, name, re.I): return f"{tidy(m[1])} ({m[2]})"
    return re.sub(r"\.(mkv|mp4|avi|ts|m4v)$", "", name, flags=re.I)


class Downloads:
    def __init__(self, changed=lambda: None, get=None):
        self.changed = changed; self.get = get or self._get; self.out = []; self.marks = {}; self.held = set(); self.next = 0.0; self.th = None        # held: paused from here, which stay on the line so that they can be resumed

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

    def read(self):
        try: ts = json.loads(self.get("/torrents/list")) or []; now = time.monotonic(); out = [x for x in (self._item(t, now) for t in ts) if x]
        except (OSError, ValueError, AttributeError, TypeError, KeyError): out = []
        ids = {x["id"] for x in out}; self.held &= ids; self.marks = {k: v for k, v in self.marks.items() if k in ids}
        if out != self.out: self.out = out; self.changed()

    def _item(self, t, now):
        i, pct, code = str(t["id"]), float(t.get("progress") or 0), t.get("status_code")
        if pct >= 100 or code in (FINISHED, SEEDING, PLAYED) or not HASH.fullmatch(i): return None
        off = code == PAUSED; rate = int((t.get("download_rate") or 0) * 1024); size = int(t.get("size_bytes") or 0)
        if off: self.marks.pop(i, None)
        else: self.held.discard(i)
        return {"id": i, "name": title(str(t.get("name") or ""))[:160], "p": round(pct, 1), "size": size, "rate": 0 if off else rate, "eta": None if off else self._left(i, pct, size, rate, now), "off": off, "held": off and i in self.held}

    def switch(self, i, on):
        """Pauses or resumes one of the listed downloads. Raises OSError if Elementum does not answer."""
        if not any(x["id"] == i for x in self.out): return False
        self.get(f"/torrents/{'resume' if on else 'pause'}/{i}")
        self.held.discard(i) if on else self.held.add(i)
        time.sleep(.3); self.read(); return True
