"""Files of this computer on the phone: list, search, play on the TV, download, upload, rename, move, copy and send to the Trash.

The caller has already checked HTTPS and the key of the computer. Limits:
  - only the home folder and removable disks, and the real path, with links resolved, must be inside them;
  - hidden items, with a name that starts with a dot, are never listed, read or changed: passwords, keys and settings live there;
  - nothing is overwritten, a repeated name gets a number, and deleting goes through the Trash;
  - downloading and viewing on the phone use a temporary ticket in the address in place of the key."""
import ctypes, errno, hashlib, json, os, re, secrets, shutil, stat, subprocess, threading, time, unicodedata
from i18n import tr, trn

VIDEO = {".mp4", ".mkv", ".avi", ".mov", ".ts", ".m2ts", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".3gp", ".ogv"}
AUDIO = {".mp3", ".m4a", ".flac", ".wav", ".ogg", ".aac", ".wma", ".opus"}
IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".avif"}
TEXT = {".txt", ".md", ".log", ".srt", ".vtt", ".ass", ".csv", ".json", ".xml", ".ini", ".conf", ".yml", ".yaml", ".toml", ".py", ".js", ".css", ".html", ".htm", ".sh", ".c", ".h", ".cpp", ".java", ".sql", ".tex"}
ZIP = {".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".bz2", ".zst", ".iso"}
# Types the phone may open directly. The rest is only downloaded, because an .html page opened here would have access to the app.
INLINE = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp", ".heic": "image/heic", ".heif": "image/heif", ".avif": "image/avif",
          ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".mkv": "video/x-matroska", ".3gp": "video/3gpp",
          ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".pdf": "application/pdf"}
NO_OPEN = {".desktop", ".appimage", ".exe", ".msi", ".bat", ".cmd", ".com", ".jar", ".run", ".rpm", ".flatpakref", ".lnk"}
MAX_LIST, MAX_FOUND, TICKET_IDLE = 20000, 300, 1800
PART = ".tvcast-"
BUSY = tr("The Trash is busy. Wait for it to finish and try again")


class FileError(Exception): pass


def kind(name):
    e = os.path.splitext(name)[1].lower()
    for k, s in (("video", VIDEO), ("audio", AUDIO), ("image", IMAGE), ("text", TEXT), ("zip", ZIP)):
        if e in s: return k
    return "pdf" if e == ".pdf" else "file"


def plain(s): return "".join(c for c in unicodedata.normalize("NFD", s.casefold()) if not unicodedata.combining(c))


def why(e):
    """Message for the user from an OSError."""
    return {errno.EACCES: tr("No permission for this"), errno.EPERM: tr("No permission for this"), errno.ENOENT: tr("The item no longer exists"), errno.ENOSPC: tr("There is no space on the disk"),
            errno.EROFS: tr("This disk is read-only"), errno.EEXIST: tr("There is already an item with this name"), errno.ENAMETOOLONG: tr("Name too long"), errno.ENOTDIR: tr("This is not a folder"),
            errno.EIO: tr("Disk read error"), errno.EFBIG: tr("File too big for this disk"), errno.EINVAL: tr("This disk does not accept this name")}.get(e.errno, e.strerror or tr("Disk failure"))


_libc = ctypes.CDLL(None, use_errno=True)
def move_new(src, dst):
    """Renames without ever overwriting. FileExistsError if `dst` exists."""
    try:
        if _libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1) == 0: return      # RENAME_NOREPLACE
        e = ctypes.get_errno()
        if e not in (errno.EINVAL, errno.ENOSYS): raise OSError(e, os.strerror(e), dst)
    except AttributeError: pass
    if os.path.lexists(dst): raise FileExistsError(errno.EEXIST, "exists", dst)      # some USB drives do not offer the safe rename
    os.rename(src, dst)


def sync_disk(fd):
    """Flush the whole disk that holds fd. Raises OSError if anything written since fd was opened did not reach it."""
    if _libc.syncfs(fd): e = ctypes.get_errno(); raise OSError(e, os.strerror(e))


class Job:
    """A copy or move in progress."""
    def __init__(self, op, n): self.id = secrets.token_hex(6); self.op = op; self.n = n; self.total = 0; self.done = 0; self.name = ""; self.skipped = 0; self.fat = False; self.sync = None; self.dirty = 0; self.fuse = False; self.state = "run"; self.error = ""; self.cancel = threading.Event(); self.end = threading.Event(); self.t = time.time()
    def view(self): return {"id": self.id, "op": self.op, "n": self.n, "total": self.total, "done": self.done, "name": self.name, "state": self.state, "error": self.error}


class Files:
    def __init__(self, play=None, home=None, cache=None, mounts="/proc/self/mounts"):
        self.play = play; self.home = os.path.realpath(home or os.path.expanduser("~")); self.mounts = mounts
        self.cache = cache or os.path.expanduser("~/.cache/tvcast/thumbs")
        self.lock = threading.Lock(); self.tickets = {}; self.jobs = {}; self.undo = {}; self.busy = threading.Lock(); self.thumbs = threading.Semaphore(2); self.trashing = threading.Lock(); self.live = set(); self.asks = {}; self.slow = {}
        threading.Thread(target=self.sweep, daemon=True).start()

    # ---- what may be touched
    @staticmethod
    def _unesc(b): return os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), b))

    def drives(self):
        """Path and name of the removable disks and others that the user mounted."""
        out = []
        try: lines = open(self.mounts, "rb").read().splitlines()
        except OSError: return out
        for ln in lines:
            f = ln.split(b" ")
            if len(f) < 2: continue
            p = self._unesc(f[1])
            if (p.startswith(("/run/media/", "/media/")) or p.startswith("/mnt")) and p not in (x[0] for x in out): out.append((p, os.path.basename(p.rstrip("/")) or p))
        return out

    def roots(self): return [self.home] + [p for p, _ in self.drives()]

    def _root(self, real, roots=None):
        """The root that contains `real`. Refuses what is outside or goes through something hidden."""
        best = max((r for r in (self.roots() if roots is None else roots) if real == r or real.startswith(r.rstrip("/") + "/")), key=len, default=None)
        if best is None: raise FileError(tr("This folder is not available to the phone"))
        if any(x.startswith(".") for x in real[len(best):].split("/") if x): raise FileError(tr("Hidden items are not available on the phone"))
        return best

    @staticmethod
    def _str(p):
        if not isinstance(p, str) or not p.startswith("/") or "\0" in p or len(p) > 4096: raise FileError(tr("Invalid path"))
        return p

    def real(self, p, roots=None):
        """For reading: the real path, already checked."""
        r = os.path.realpath(self._str(p)); self._root(r, roots)
        if not os.path.lexists(r): raise FileError(tr("The item no longer exists"))
        return r

    def folder(self, p, roots=None):
        r = self.real(p, roots)
        if not os.path.isdir(r): raise FileError(tr("This is not a folder"))
        return r

    def _fixed(self): return self.roots(), {x["path"] for x in self.places()}

    def entry(self, p, fixed=None):
        """For changing: the item itself inside an allowed folder. For a link, the link and not its target."""
        p = self._str(p).rstrip("/"); d, n = os.path.split(p)
        if n in ("", ".", ".."): raise FileError(tr("Invalid path"))
        roots, places = fixed or self._fixed(); full = os.path.join(self.folder(d or "/", roots), n); self._root(full, roots)
        if not os.path.lexists(full): raise FileError(tr("The item no longer exists"))
        if full in roots or full in places: raise FileError(tr("This is a system folder and cannot be changed from the phone"))
        if any(r.startswith(full + "/") for r in roots): raise FileError(tr("There is a disk mounted inside this folder"))
        return full

    def entries(self, ps): fixed = self._fixed(); return self._only_tops([self.entry(p, fixed) for p in ps])       # read once per request, never kept: an unplugged drive must stop counting

    @staticmethod
    def name(n):
        n = unicodedata.normalize("NFC", n).strip() if isinstance(n, str) else ""
        if not n: raise FileError(tr("Type a name"))
        if "/" in n or n in (".", "..") or any(ord(c) < 32 or ord(c) == 127 for c in n): raise FileError(tr("The name cannot have a slash or special characters"))
        if n.startswith("."): raise FileError(tr("The name cannot start with a dot"))
        if len(n.encode()) > 240: raise FileError(tr("Name too long"))
        return n

    def free_name(self, d, n, isdir=False):
        if not os.path.lexists(os.path.join(d, n)): return n
        b, e = (n, "") if isdir else os.path.splitext(n)
        m = re.match(r"(.*) \((\d{1,4})\)$", b); b, k = (m[1], int(m[2])) if m else (b, 1)
        while True:
            k += 1; x = f"{b} ({k}){e}"
            if not os.path.lexists(os.path.join(d, x)): return x

    def place(self, tmp, d, n, isdir=False):
        """Puts `tmp` in `d` with the name `n` or the first free one. Returns the name used."""
        for _ in range(50):
            x = self.free_name(d, n, isdir)
            try: move_new(tmp, os.path.join(d, x)); return x
            except FileExistsError: continue
        raise FileError(tr("There is already an item with this name"))

    # ---- view
    def places(self):
        out = [{"name": tr("Home folder"), "path": self.home, "ic": "home"}]; dirs = {}
        try:
            for m in re.finditer(r'^XDG_(\w+)_DIR="\$HOME/([^"\n]+)"', open(os.path.join(self.home, ".config/user-dirs.dirs"), encoding="utf-8").read(), re.M): dirs[m[1]] = os.path.join(self.home, m[2].rstrip("/"))
        except OSError: pass
        for k, ic in (("DOWNLOAD", "down2"), ("VIDEOS", "h-videos"), ("PICTURES", "h-pictures"), ("DOCUMENTS", "file"), ("MUSIC", "h-music"), ("DESKTOP", "pc")):
            p = dirs.get(k)
            if p and os.path.isdir(p): out.append({"name": os.path.basename(p), "path": p, "ic": ic})
        return out

    def space(self, p):
        try: u = shutil.disk_usage(p); return {"free": u.free, "total": u.total}
        except OSError: return {}

    def home_view(self):
        self.sweep()
        pl = self.places(); pl[0].update(self.space(self.home))
        return {"trash": sum(os.path.lexists(self._held(i)) for i in self._trash_list()), "places": pl, "drives": [{"name": n, "path": p, "ic": "usb", **self.space(p)} for p, n in self.drives()]}

    def _item(self, name, full):
        """Data of an item, or None if it cannot be shown."""
        if name.startswith("."): return None
        try: name.encode()
        except UnicodeEncodeError: return None              # name in another encoding: it cannot be sent, nor asked for later
        try:
            if os.path.islink(full): self._root(os.path.realpath(full))
            st = os.stat(full)
        except (OSError, FileError): return None
        d = stat.S_ISDIR(st.st_mode)
        if not d and not stat.S_ISREG(st.st_mode): return None
        return {"n": name, "k": "dir" if d else kind(name), "s": 0 if d else st.st_size, "m": int(st.st_mtime)}

    def crumb(self, r):
        root = self._root(r); name = next((n for p, n in self.drives() if p == root), tr("Home folder")); out = [{"name": name, "path": root}]; p = root
        for x in [x for x in r[len(root):].split("/") if x]: p = os.path.join(p, x); out.append({"name": x, "path": p})
        return out

    def list(self, p):
        r = self.folder(p); items = []; more = False
        with os.scandir(r) as it:
            for e in it:
                x = self._item(e.name, e.path)
                if x: items.append(x)
                if len(items) >= MAX_LIST: more = True; break
        return {"path": r, "crumbs": self.crumb(r), "items": items, "more": more, "write": os.access(r, os.W_OK | os.X_OK)}

    def find(self, p, q):
        """Searches by name in `p` and below, ignoring accents. Stops after 4 s or MAX_FOUND."""
        r = self.folder(p); words = plain(str(q)[:100]).split(); end = time.time() + 4; out = []; todo = [r]
        if not words: raise FileError(tr("Type what to search for"))
        while todo and time.time() < end and len(out) < MAX_FOUND:
            d = todo.pop(0)
            try: it = sorted(os.scandir(d), key=lambda e: e.name)
            except OSError: continue
            for e in it:
                if e.name.startswith("."): continue
                if all(w in plain(e.name) for w in words):
                    x = self._item(e.name, e.path)
                    if x: x["p"] = e.path; x["in"] = os.path.relpath(d, r) if d != r else ""; out.append(x)
                if e.is_dir(follow_symlinks=False): todo.append(e.path)
        return {"path": r, "items": out[:MAX_FOUND], "more": bool(todo) or len(out) >= MAX_FOUND}

    def text(self, p):
        r = self.real(p)
        if not os.path.isfile(r) or kind(r) != "text": raise FileError(tr("This file cannot be read as text"))
        with open(r, "rb") as f: b = f.read(200_001)
        try: t = b[:200_000].decode("utf-8", "strict" if len(b) <= 200_000 else "ignore")
        except UnicodeDecodeError: t = b[:200_000].decode("cp1252", "replace")
        return {"text": t, "cut": len(b) > 200_000}

    def thumb(self, p):
        """JPEG thumbnail of an image or video, or None. Kept on disk by the date and size of the file."""
        r = self.real(p); k = kind(r)
        if k not in ("image", "video") or not os.path.isfile(r): return None
        st = os.stat(r); f = os.path.join(self.cache, hashlib.sha1(f"{r}\0{st.st_mtime_ns}\0{st.st_size}".encode()).hexdigest() + ".jpg")
        try:
            with open(f, "rb") as h: return h.read() or None      # empty: already known to fail
        except OSError: pass
        os.makedirs(self.cache, mode=0o700, exist_ok=True)
        with self.thumbs:
            if self.slow.get(f, 0) > time.time(): return None
            tmp = f"{f}.{secrets.token_hex(4)}.jpg"; good = False; final = True
            try:
                if k == "image":
                    from PyQt6.QtCore import QSize, Qt
                    from PyQt6.QtGui import QImageReader
                    rd = QImageReader(r); rd.setDecideFormatFromContent(True); rd.setAutoTransform(True); 
                    # Only common photos: a .png that is SVG inside would make Qt draw with no time limit.
                    if bytes(rd.format()) not in (b"jpeg", b"png", b"gif", b"webp", b"bmp", b"heic", b"heif", b"avif"): raise OSError(errno.EINVAL, "format")
                    s = rd.size()
                    if s.isValid() and max(s.width(), s.height()) > 480: rd.setScaledSize(s.scaled(QSize(480, 480), Qt.AspectRatioMode.KeepAspectRatio))
                    im = rd.read(); good = not im.isNull() and im.convertToFormat(im.Format.Format_RGB32).save(tmp, "JPEG", 80)
                    final = im.isNull()              # read but not saved: the disk of the cache is full
                else:
                    rc = subprocess.run(["nice", "-n", "10", "ffmpegthumbnailer", "-i", r, "-o", tmp, "-s", "480", "-c", "jpeg", "-q", "7"], capture_output=True, timeout=20).returncode
                    good = rc == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0; final = rc not in (126, 127)      # what nice returns when the program is missing
                    if rc < 0: final = False; self.slow[f] = time.time() + 3600
            except subprocess.TimeoutExpired: final = False; self.slow[f] = time.time() + 3600
            except OSError as e: final = e.errno == errno.EINVAL
            if not good:
                try: os.unlink(tmp)
                except OSError: pass
                try:
                    with open(r, "rb") as h: h.read(1)
                except OSError: final = False                # the drive was pulled out
                if final and time.time() - st.st_mtime > 120: open(f, "wb").close()          # a file still being written is tried again later
                return None
            os.replace(tmp, f)
        self._prune()
        with open(f, "rb") as h: return h.read()

    def _prune(self, keep=4000):
        try: fs = [e for e in os.scandir(self.cache) if e.name.endswith(".jpg")]
        except OSError: return
        if len(fs) > keep + 400:
            for e in sorted(fs, key=lambda e: e.stat().st_mtime)[:len(fs) - keep]:
                try: os.unlink(e.path)
                except OSError: pass

    # ---- temporary tickets, to download and view on the phone
    def ticket(self, p):
        r = self.real(p)
        if not os.path.isfile(r): raise FileError(tr("Only files can be downloaded"))
        t = secrets.token_urlsafe(24); now = time.time()
        with self.lock:
            self.tickets = {k: v for k, v in self.tickets.items() if now - v[1] < TICKET_IDLE}
            while len(self.tickets) >= 200: self.tickets.pop(next(iter(self.tickets)))
            self.tickets[t] = [r, now]
        return t

    def drop_tickets(self):
        with self.lock: self.tickets = {}

    def redeem(self, t):
        """Path of the ticket, checked again at reading time. None if it expired."""
        with self.lock:
            v = self.tickets.get(t)
            if not v or time.time() - v[1] > TICKET_IDLE: self.tickets.pop(t, None); return None
            v[1] = time.time(); p = v[0]
        try: r = self.real(p)
        except FileError: return None
        return r if r == p and os.path.isfile(r) else None

    # ---- change
    def mkdir(self, p, n):
        d = self.folder(p); n = self.name(n)
        os.mkdir(os.path.join(d, n)); return {"name": n}

    def rename(self, p, n):
        f = self.entry(p); n = self.name(n); d, old = os.path.split(f)
        if n == old: return {"name": n}
        dst = os.path.join(d, n)
        if n.casefold() == old.casefold() and os.path.lexists(dst) and n not in os.listdir(d) and os.path.samestat(os.lstat(f), os.lstat(dst)):      # USB drive that ignores letter case
            os.rename(f, dst); return {"name": n}
        move_new(f, dst); return {"name": n}

    def _trash_dirs(self):
        """Folder of each real trash and base of its paths. A USB drive could bring a "trash" that is a link to another folder, which does not count."""
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(self.home, ".local/share"); out = []
        for t, top in [(os.path.join(data, "Trash"), "/")] + [(os.path.join(p, x), p) for p, _ in self.drives() for x in (f".Trash-{os.getuid()}", f".Trash/{os.getuid()}")]:
            t = os.path.join(os.path.realpath(top if top != "/" else data), os.path.relpath(t, top if top != "/" else data))
            try:
                if all(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() for st in (os.lstat(x) for x in (t, t + "/files", t + "/info"))) and os.path.realpath(t) == t: out.append((t, top))
            except OSError: pass
        return out

    def _trash_all(self):
        """For each .trashinfo record, the original path and the date of deletion."""
        from urllib.parse import unquote
        out = {}
        for t, top in self._trash_dirs():
            try: names = os.listdir(t + "/info")
            except OSError: continue
            for n in names:
                if not n.endswith(".trashinfo"): continue
                i = os.path.join(t, "info", n)
                try: x = open(i, encoding="utf-8", errors="replace").read()
                except OSError: continue
                m = re.search(r"^Path=(.*)$", x, re.M); w = re.search(r"^DeletionDate=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", x, re.M)
                try: w = int(time.mktime(time.strptime(w[1], "%Y-%m-%dT%H:%M:%S"))) if w else 0
                except (ValueError, OverflowError): w = 0
                if m: out[i] = (os.path.join(top, unquote(m[1])), w)
        return out

    def _trash_list(self): return {i: o for i, (o, _) in self._trash_all().items()}

    @staticmethod
    def _held(i): return os.path.join(os.path.dirname(os.path.dirname(i)), "files", os.path.basename(i)[:-len(".trashinfo")])

    def _weigh(self, p, end):
        """Size, and whether there was time to add up everything."""
        try:
            st = os.lstat(p)
            if not stat.S_ISDIR(st.st_mode): return st.st_size, True
            n = 0; full = True
            with os.scandir(p) as it:
                for e in it:
                    if time.time() > end: return n, False
                    a, f = self._weigh(e.path, end); n += a; full &= f
            return n, full
        except OSError: return 0, True

    def trash_view(self):
        end = time.time() + 3; items = []; hid = 0; tot = 0; full = True
        for i, (o, w) in sorted(self._trash_all().items(), key=lambda x: -x[1][1]):
            f = self._held(i)
            if not os.path.lexists(f): continue
            s, ok = self._weigh(f, end); tot += s; full &= ok; n = os.path.basename(o)
            try: n.encode(); i.encode(); root = self._root(o)
            except (UnicodeEncodeError, FileError): hid += 1; continue       # hidden or outside: only counted
            if len(items) < 5000:
                d = os.path.dirname(o); items.append({"n": n, "k": "dir" if os.path.isdir(f) and not os.path.islink(f) else kind(n), "s": s, "m": w, "p": i, "in": os.path.relpath(d, root) if d != root else tr("Home folder") if root == self.home else os.path.basename(root)})
        return {"path": "trash:", "crumbs": [{"name": tr("Trash"), "path": "trash:"}], "items": items, "more": hid + len(items) >= 5000, "write": False, "hidden": hid, "size": tot, "full": full}

    def _shown(self, o):
        try: self._root(o); return True
        except FileError: return False

    def trash_ask(self, ids):
        """First step of deleting for good: counts the items and returns a one-time token that is valid only for them."""
        al = self._trash_all(); ids = [i for i in (ids if ids is not None else al) if i in al and os.path.lexists(self._held(i))]
        if not ids: raise FileError(tr("The Trash is already empty") if not al else tr("These items are no longer in the Trash"))
        end = time.time() + 5; ws = [self._weigh(self._held(i), end) for i in ids]; t = secrets.token_hex(12)
        keep = []
        for i in ids:
            st = os.lstat(self._held(i)); keep.append((i, (st.st_dev, st.st_ino, st.st_ctime_ns)))
        with self.lock:
            self.asks = {k: v for k, v in self.asks.items() if time.time() - v[1] < 300}; self.asks[t] = (keep, time.time())
        return {"token": t, "n": len(ids), "size": sum(w[0] for w in ws), "full": all(w[1] for w in ws), "hidden": sum(not self._shown(al[i][0]) for i in ids), "name": os.path.basename(al[ids[0]][0])}

    def trash_kill(self, t):
        with self.lock: v = self.asks.pop(t, None) if isinstance(t, str) else None
        if not v or time.time() - v[1] > 300: raise FileError(tr("The confirmation expired. Nothing was deleted: start again."))
        job = Job("empty", len(v[0]))
        with self.lock: self.jobs[job.id] = job
        threading.Thread(target=self._kill, args=(job, v[0]), daemon=True).start(); job.end.wait(0.8); return {"job": job.view()}

    def _kill(self, job, keep):
        bad = ""
        try:
            with self.trashing:
                valid = {t for t, _ in self._trash_dirs()}; job.total = len(keep)
                for i, sig in keep:
                    if job.cancel.is_set(): break
                    f = self._held(i); job.name = os.path.basename(f)
                    try:
                        if os.path.dirname(os.path.dirname(i)) not in valid: raise OSError(errno.ENOENT, "no trash")
                        st = os.lstat(f)
                        if (st.st_dev, st.st_ino, st.st_ctime_ns) != sig: raise OSError(errno.ESTALE, "changed")           # another item with the same name was not confirmed
                        if stat.S_ISDIR(st.st_mode):
                            os.chmod(f, 0o700)
                            for d, ds, _ in os.walk(f):
                                for x in (os.path.join(d, x) for x in ds):
                                    xs = os.lstat(x)
                                    if stat.S_ISLNK(xs.st_mode): continue
                                    if xs.st_dev != sig[0]: raise OSError(errno.EXDEV, "another disk mounted")
                                    os.chmod(x, 0o700)
                            shutil.rmtree(f)
                        else: os.unlink(f)
                        os.unlink(i)
                    except FileNotFoundError: pass
                    except OSError: bad = bad or job.name; continue
                    job.done += 1
            job.state = "cancel" if job.cancel.is_set() else "err" if bad else "ok"
            if bad: job.error = tr("“{name}” could not be deleted ({done} of {total} deleted)", name=bad, done=job.done, total=job.n)
        except Exception as e: job.state = "err"; job.error = tr("Unexpected failure: {error}", error=str(e)[:80])
        finally: job.t = time.time(); job.end.set(); self._tell_kde()

    def _tell_kde(self):
        """The Trash icon of Plasma only updates when it is told."""
        try:
            subprocess.run(["kwriteconfig6", "--file", "trashrc", "--group", "Status", "--key", "Empty", "--type", "bool", "false" if self._trash_all() else "true"], capture_output=True, timeout=5)
            subprocess.run(["dbus-send", "--session", "--type=signal", "/KDirNotify", "org.kde.KDirNotify.FilesAdded", "string:trash:/"], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError): pass

    def untrash(self, ids):
        al = self._trash_list(); d = {i: al[i] for i in ids if i in al}
        if not d: raise FileError(tr("These items are no longer in the Trash"))
        for o in d.values():                                        # the original folder may be gone: make it again, inside the limits
            if self.trashing.locked(): raise FileError(BUSY)
            p = os.path.dirname(o)
            if not os.path.isdir(p):
                q = p
                while not os.path.lexists(q): q = os.path.dirname(q)
                self.folder(q); self._root(os.path.normpath(p)); os.makedirs(p, exist_ok=True)
        t = secrets.token_hex(8)
        with self.lock: self.undo[t] = d
        return self.restore(t)

    def trash(self, ps):
        fs = self.entries(ps)
        with self.trashing:
            before = self._trash_list()
            for i in range(0, len(fs), 100): subprocess.run(["gio", "trash", "--", *fs[i:i + 100]], capture_output=True, timeout=120)
            err = next((os.path.basename(f) for f in fs if os.path.lexists(f)), "")
            new = {u: o for u, o in self._trash_list().items() if u not in before and o in fs}
        gone = [f for f in fs if not os.path.lexists(f)]; t = ""; self._tell_kde()
        if new:
            t = secrets.token_hex(8)
            with self.lock:
                self.undo[t] = new
                while len(self.undo) > 20: self.undo.pop(next(iter(self.undo)))
        if err and not gone: raise FileError(tr("Could not send “{name}” to the Trash. Nothing was deleted.", name=err))
        return {"n": len(gone), "undo": t, "warn": tr("“{name}” did not go to the Trash", name=err) if err else ""}

    def restore(self, t):
        # Emptying keeps deleting inside a folder even after it is moved, so never restore while it runs.
        if not self.trashing.acquire(blocking=False): raise FileError(BUSY)
        try:
            with self.lock: d = self.undo.pop(t, None)
            if not d: raise FileError(tr("This can no longer be undone here. The items are in the Trash of the computer."))
            bad = {}; other = False
            for u, o in sorted(d.items(), key=lambda x: len(x[1])):
                src = self._held(u)
                try: self.place(src, self.folder(os.path.dirname(o)), os.path.basename(o), os.path.isdir(src)); os.unlink(u)
                except (OSError, FileError) as e: bad[u] = o; other = other or getattr(e, "errno", 0) == errno.EXDEV
            if bad:
                with self.lock: self.undo[t] = bad
        finally: self.trashing.release()
        self._tell_kde()
        if other: raise FileError(tr("Some items came from another disk. Restore those from the Trash of the computer."))
        if bad: raise FileError(tr("Not everything came back. The rest is in the Trash of the computer."))
        return {"n": len(d)}

    def _size(self, f, job):
        """Size of what will be copied. For a move, already refuses what could not be removed from the source later."""
        if job.cancel.is_set(): raise FileError(tr("Canceled"))
        st = os.lstat(f)
        if stat.S_ISDIR(st.st_mode):
            if job.op == "move" and not os.access(f, os.W_OK | os.X_OK): raise FileError(tr("the folder “{name}” is read-only. Use Copy", name=os.path.basename(f)))
            with os.scandir(f) as it: return sum(self._size(e.path, job) for e in it)
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)): raise FileError(tr("“{name}” is a special item and cannot be copied", name=os.path.basename(f)))
        if stat.S_ISREG(st.st_mode) and st.st_size >= 1 << 32 and job.fat: raise FileError(tr("“{name}” is over 4 GB, which this disk (FAT32) does not accept", name=os.path.basename(f)))
        return st.st_size if stat.S_ISREG(st.st_mode) else 0

    @staticmethod
    def _sig(st): return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    def _copy(self, src, dst, job, rec):
        """Copies and notes in `rec` each item as it was when copied. A move may remove only that from the source."""
        if job.cancel.is_set(): raise FileError(tr("Canceled"))
        if os.path.islink(src):
            st = os.lstat(src)
            try: os.symlink(os.readlink(src), dst); rec.append((src, False, self._sig(st)))
            except OSError as e:
                if e.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS): raise
                job.skipped += 1                                 # USB drives have no links: it is left out, and stays in the source
            return
        if os.path.isdir(src):
            os.mkdir(dst, 0o700); rec.append((src, True, None))
            with os.scandir(src) as it: es = list(it)
            for e in es: self._copy(e.path, os.path.join(dst, e.name), job, rec)
        else:
            job.name = os.path.basename(src)
            with open(src, "rb") as a, open(dst, "xb") as b:
                sig = self._sig(os.fstat(a.fileno()))
                while True:
                    if job.cancel.is_set(): raise FileError(tr("Canceled"))
                    d = a.read(1 << 20)
                    if not d: break
                    b.write(d); job.done += len(d); job.dirty += len(d)
                b.flush(); rec.append((src, False, sig))
                if job.fuse: os.fsync(b.fileno())
            if job.sync is not None and job.dirty > 64 << 20: sync_disk(job.sync); job.dirty = 0
        try: shutil.copystat(src, dst, follow_symlinks=False)
        except OSError: pass

    def _clear(self, rec):
        """Removes from the source only what was copied and is still the same. Returns False if something had to stay."""
        ok = True
        for p, isdir, sig in reversed(rec):
            try:
                if isdir: os.rmdir(p)
                elif self._sig(os.lstat(p)) == sig: os.unlink(p)
                else: ok = False
            except FileNotFoundError: pass
            except OSError: ok = False
        return ok

    @staticmethod
    def _wipe(p):
        """Deletes a partial copy made by this module."""
        if not os.path.basename(p).startswith(PART) or not os.path.lexists(p): return
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                os.chmod(p, 0o700)
                for d, ds, _ in os.walk(p):
                    for x in ds:
                        if not os.path.islink(os.path.join(d, x)): os.chmod(os.path.join(d, x), 0o700)
                shutil.rmtree(p)
            else: os.unlink(p)
        except OSError: pass

    # Partial copies are noted, so the next start cleans them if the app closes halfway.
    def _notes(self, f):
        with self.lock:
            n = os.path.join(os.path.dirname(self.cache), "partials.json")
            try: cur = [x for x in json.load(open(n, encoding="utf-8")) if isinstance(x, str)]
            except (OSError, ValueError, TypeError): cur = []
            new = f(cur)
            if new != cur:
                os.makedirs(os.path.dirname(n), mode=0o700, exist_ok=True)
                with open(n + ".new", "w", encoding="utf-8") as h: json.dump(new, h)
                os.replace(n + ".new", n)
            return new

    def _part(self, d):
        p = os.path.join(d, PART + secrets.token_hex(6)); self.live.add(p); self._notes(lambda c: c + [p]); return p

    def _unpart(self, p):
        self._wipe(p); self.live.discard(p)
        if not os.path.lexists(p): self._notes(lambda c: [x for x in c if x != p])

    def sweep(self):
        """Cleans what interrupted copies left behind. Those on an unplugged disk wait for it to come back."""
        try: ps = self._notes(lambda c: c)
        except OSError: return
        for p in ps:
            if p in self.live or not os.path.isdir(os.path.dirname(p)): continue
            try: self._root(os.path.dirname(p)); self._unpart(p)
            except (OSError, FileError): pass

    def stop(self):
        js = [j for j in list(self.jobs.values()) if j.state == "run"]
        for j in js: j.cancel.set()
        for j in js: j.end.wait(3)

    @staticmethod
    def _only_tops(fs):
        """Drops repeated items and those that already go with their folder."""
        s = set(fs)
        def inside(f):
            while (f := os.path.dirname(f)) not in ("/", ""):
                if f in s: return True
            return False
        return [f for f in dict.fromkeys(fs) if not inside(f)]

    def _fs(self, d):
        best = ("", "")
        try:
            for ln in open(self.mounts, "rb").read().splitlines():
                f = ln.split(b" ")
                if len(f) > 2:
                    p = self._unesc(f[1])
                    if (d == p or d.startswith(p.rstrip("/") + "/")) and len(p) >= len(best[0]): best = (p, f[2].decode())
        except OSError: pass
        return best[1]

    def transfer(self, op, ps, to):
        if op not in ("copy", "move"): raise FileError(tr("Invalid request"))
        d = self.folder(to); fs = self.entries(ps)
        for f in fs:
            if d == f or d.startswith(f + "/"): raise FileError(tr("A folder cannot go inside itself"))
        if op == "move":
            fs = [f for f in fs if os.path.dirname(f) != d]
            if not fs: raise FileError(tr("The items are already in this folder"))
        if not os.access(d, os.W_OK | os.X_OK): raise FileError(tr("No permission to write in this folder"))
        job = Job(op, len(fs)); job.fat = self._fs(d) in ("vfat", "msdos")
        with self.lock:
            self.jobs = {k: v for k, v in self.jobs.items() if v.state == "run" or time.time() - v.t < 600}; self.jobs[job.id] = job
        threading.Thread(target=self._work, args=(job, fs, d), daemon=True).start(); job.end.wait(0.8); return {"job": job.view()}

    def _name_fits(self, d, n):
        """Finds out whether the disk accepts this name before gigabytes are copied."""
        p = os.path.join(d, n)
        if os.path.lexists(p): return
        try: os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)); os.unlink(p)
        except FileExistsError: pass
        except OSError as e:
            if e.errno == errno.EINVAL: raise FileError(tr("this disk does not accept a character in the name. Rename it first")) from None
            raise

    def _work(self, job, fs, d):
        cur = None; ok = 0
        with self.busy:                                   # one at a time: two copies together only make both slower
            try:
                left = []; kept = []
                for f in fs:
                    cur = f
                    if job.cancel.is_set(): raise FileError(tr("Canceled"))
                    if job.op == "move":
                        try: self.place(f, d, os.path.basename(f), os.path.isdir(f) and not os.path.islink(f)); ok += 1; continue
                        except OSError as e:
                            if e.errno != errno.EXDEV: raise
                        if not os.access(os.path.dirname(f), os.W_OK | os.X_OK): raise FileError(tr("the source folder is read-only. Use Copy"))
                    left.append(f)
                for f in left: cur = f; job.total += self._size(f, job); self._name_fits(d, os.path.basename(f))
                if left and job.total + (50 << 20) > shutil.disk_usage(d).free: cur = None; raise FileError(tr("There is no space on the destination disk"))
                if left and (job.op == "move" or os.stat(d).st_dev != os.stat(self.home).st_dev):
                    job.sync = os.open(d, os.O_RDONLY | os.O_DIRECTORY); job.fuse = self._fs(d).startswith("fuse")
                for f in left:
                    cur = f; tmp = self._part(d); rec = []; skipped = job.skipped
                    try:
                        isdir = os.path.isdir(f) and not os.path.islink(f); self._copy(f, tmp, job, rec)
                        if os.path.lexists(tmp): self.place(tmp, d, os.path.basename(f), isdir)
                    finally: self._unpart(tmp)
                    if job.sync is not None: sync_disk(job.sync); job.dirty = 0
                    ok += 1
                    if job.op == "move" and (not self._clear(rec) or job.skipped > skipped): kept.append(os.path.basename(f))
                job.state = "ok"
                if kept: job.error = tr("“{name}” and {n} more: copied, but part of the original changed or could not be removed, and was kept", name=kept[0], n=len(kept) - 1) if len(kept) > 1 else tr("“{name}”: copied, but part of the original changed or could not be removed, and was kept", name=kept[0])
                elif job.skipped: job.error = trn("Copied without {n} link: this disk does not accept links", "Copied without {n} links: this disk does not accept links", job.skipped)
            except (FileError, OSError) as e:
                if job.cancel.is_set(): job.state = "cancel"
                else:
                    m = why(e) if isinstance(e, OSError) else str(e); job.state = "err"
                    if cur: m = tr("“{name}”: {error}", name=os.path.basename(cur), error=m[:1].lower() + m[1:])
                    job.error = tr("{error} ({done} of {total} done)", error=m, done=ok, total=len(fs)) if ok else m
            except Exception as e: job.state = "err"; job.error = tr("Unexpected failure: {error}", error=str(e)[:80])
            finally:
                if job.sync is not None: os.close(job.sync)
                job.t = time.time(); job.end.set()

    def job(self, i, cancel=False):
        with self.lock: j = self.jobs.get(i)
        if not j: raise FileError(tr("This task no longer exists"))
        if cancel: j.cancel.set()
        return {"job": j.view()}

    def receive(self, p, n, size, read):
        """File from the phone: writes a partial copy and names it only at the end. `read` takes the maximum number of bytes to return."""
        d = self.folder(p); n = self.name(os.path.basename(n.replace("\\", "/").lstrip(".")) if isinstance(n, str) else n)
        if size + (50 << 20) > shutil.disk_usage(d).free: raise FileError(tr("There is no space on the disk of the computer"))
        tmp = self._part(d); left = size
        try:
            with open(tmp, "xb") as f:
                while left:
                    b = read(min(left, 1 << 20))
                    if not b: raise FileError(tr("The upload was interrupted"))
                    f.write(b); left -= len(b)
                f.flush(); os.fsync(f.fileno())
            return {"name": self.place(tmp, d, n)}
        finally: self._unpart(tmp)

    def can_put(self, p, n, size):
        """Checks before the upload: a refusal halfway would reach the phone only as a cut connection."""
        d = self.folder(p); n = self.name(os.path.basename(str(n).replace("\\", "/").lstrip(".")))
        if not isinstance(size, int) or size < 0: raise FileError(tr("Invalid request"))
        if not os.access(d, os.W_OK | os.X_OK): raise FileError(tr("No permission to write in this folder"))
        if size + (50 << 20) > shutil.disk_usage(d).free: raise FileError(tr("There is no space on the disk of the computer"))
        if size >= 1 << 32 and self._fs(d) in ("vfat", "msdos"): raise FileError(tr("This disk (FAT32) does not accept files over 4 GB"))
        try: self._name_fits(d, n)
        except FileError as e: raise FileError(str(e)[:1].upper() + str(e)[1:]) from None
        return {}

    def open_here(self, p):
        """Opens on the screen of the computer with the default program. Programs are not run."""
        r = self.real(p)
        if os.path.isfile(r):
            with open(r, "rb") as f: h = f.read(4)
            if os.path.splitext(r)[1].lower() in NO_OPEN or h == b"\x7fELF" or h[:2] in (b"#!", b"MZ"): raise FileError(tr("Programs cannot be opened from the phone"))
        # Outside the TV Cast service, so restarting it does not close what was opened.
        o = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--expand-environment=no", "--", "xdg-open", r], capture_output=True, text=True, timeout=15)
        if o.returncode: raise FileError(tr("Could not open it on the computer"))
        return {}

    # ---- entry point, with the JSON of the phone
    def handle(self, d):
        ps = d.get("ps") if isinstance(d.get("ps"), list) and d["ps"] else None
        try:
            c = d.get("cmd"); p = d.get("p")
            if (c in ("trash", "transfer", "untrash") or c == "trashask" and "ps" in d) and not ps: raise FileError(tr("Choose at least one item"))
            if ps and len(ps) > 5000: raise FileError(tr("Too many items at once: choose up to 5000"))
            r = (self.home_view() if c == "home" else self.list(p) if c == "list" else self.find(p, d.get("q", "")) if c == "find" else self.text(p) if c == "text"
                 else {"ticket": self.ticket(p)} if c == "ticket" else self.can_put(p, d.get("name"), d.get("size")) if c == "canput" else self.mkdir(p, d.get("name")) if c == "mkdir" else self.rename(p, d.get("name")) if c == "rename"
                 else self.trash(ps) if c == "trash" else self.restore(d.get("undo")) if c == "restore" else self.trash_view() if c == "trashview" else self.trash_ask(ps if "ps" in d else None) if c == "trashask" else self.trash_kill(d.get("token")) if c == "trashkill" else self.untrash(ps) if c == "untrash" else self.transfer(d.get("op"), ps, d.get("to")) if c == "transfer"
                 else self.job(d.get("id"), d.get("cancel") is True) if c == "job" else self.open_here(p) if c == "open" else self._play(p) if c == "play" else None)
            return {"ok": True, **r} if r is not None else {"ok": False, "error": tr("invalid request")}
        except FileError as e: return {"ok": False, "error": str(e)}
        except subprocess.TimeoutExpired: return {"ok": False, "error": tr("The computer took too long to answer")}
        except OSError as e: return {"ok": False, "error": why(e)}

    def _play(self, p):
        r = self.real(p)
        if not os.path.isfile(r) or kind(r) not in ("video", "audio", "image"): raise FileError(tr("This file cannot be shown on the TV"))
        if not self.play: raise FileError(tr("Not connected to the TV"))
        x = self.play(r); return {"title": (x or {}).get("title", "")}
