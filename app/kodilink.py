"""Channel between the Kodi add-on, in kodi/service.tvcast, and TV Cast: a Unix socket that only this user can open.

Each line is a JSON request and gets one JSON line back. It is a separate channel on purpose: the web interface, open to the
network, never accepts paths of files on the computer. See play_action."""
import json, os, re, shutil, socket, struct, threading
from pathlib import Path

import kodinav
from i18n import tr

SUB_EXT = {".srt", ".ass", ".ssa", ".vtt"}
ADDON = "service.tvcast"
SRC = Path(__file__).resolve().parent.parent / "kodi" / ADDON
MAX_URL = 2000


def sock_path():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "tvcast-kodi.sock")


def near_subs(video):
    """Text subtitles that Kodi would find too: same start of the name, in the folder of the video or in the usual subfolders."""
    v = Path(video); stem = v.stem.lower(); out = []
    dirs = [v.parent]
    try: dirs += sorted(d for d in v.parent.iterdir() if d.is_dir() and d.name.lower() in ("subs", "subtitles", "sub", "subtitle"))
    except OSError: pass
    for d in dirs:
        try: out += sorted(str(f) for f in d.iterdir() if f.suffix.lower() in SUB_EXT and f.stem.lower().startswith(stem) and f.is_file())
        except OSError: pass
    return out


LANG = {"por": ("pt", "por", "pob", "pb", "br", "bra", "portuguese", "portugues"), "eng": ("en", "eng", "english"), "spa": ("es", "spa", "esp", "spanish")}

def pick_sub(video, embedded, d):
    """Converts the subtitle chosen in Kodi, where external ones come first in the list and the ones inside the video come after.
    Returns None, a "file" pair with the path or an "emb" pair with the number."""
    i, total, f = d.get("index"), d.get("total"), d.get("file")
    if d.get("on") and isinstance(f, str):          # downloaded during the video: the add-on knows which file it is
        return ("file", f) if os.path.isabs(f) and Path(f).suffix.lower() in SUB_EXT and os.path.isfile(f) else None
    if not d.get("on") or not isinstance(i, int) or not isinstance(total, int) or not 0 <= i < total: return None
    ext = max(0, total - embedded)
    if i >= ext: return ("emb", i - ext)
    files = near_subs(video)
    if not files: return None
    lang = str(d.get("lang") or "").lower(); names = next((v for v in LANG.values() if lang in v), (lang,) if lang else ())
    if names:
        stem = len(Path(video).stem)
        hit = [f for f in files if set(re.split(r"[^a-z]+", Path(f).stem.lower()[stem:])) & set(names)]
        if hit and files[min(i, len(files) - 1)] not in hit: return ("file", hit[0])
    return ("file", files[min(i, len(files) - 1)])


def remote_url(p):
    return isinstance(p, str) and len(p) <= MAX_URL and p.startswith(("http://", "https://"))


def folder(): return Path.home() / ".kodi" / "addons" / ADDON


def installed():
    """None if the add-on is not in this Kodi profile, otherwise whether it is the same one that came with the app."""
    d = folder()
    if not (d / "addon.xml").is_file(): return None
    return all((d / f.relative_to(SRC)).is_file() and (d / f.relative_to(SRC)).read_bytes() == f.read_bytes() for f in SRC.rglob("*") if f.is_file() and "__pycache__" not in f.parts)

def install():
    d = folder()
    if d.is_symlink(): raise OSError(tr("{path} is a link to another folder and was left alone", path=d))
    shutil.copytree(SRC, d, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))


class KodiLink:
    """`player`: playto.Player. `ready`: a function that returns "" if the TV can play now, or the reason why not."""
    def __init__(self, player, ready):
        self.player = player; self.ready = ready; self.n = 0; self.path = None; self.nsub = 0; self.srv = None; self.lock = threading.Lock(); self.nav = kodinav.NavHub(); self.nav.casting = player.paths
        self.todo = []; self.todo_cv = threading.Condition(); self.worker = None

    def start(self):
        p = sock_path()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:        # another TV Cast is running: do not take its place
            c.settimeout(1)
            try: c.connect(p); busy = True
            except OSError: busy = False
        if busy: raise OSError(tr("the channel is already in use by another copy of TV Cast"))
        try: os.unlink(p)
        except FileNotFoundError: pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); old = os.umask(0o177)
        try: s.bind(p)
        finally: os.umask(old)
        s.listen(4); self.srv = s; self.ino = os.stat(p).st_ino
        threading.Thread(target=self._accept, args=(s,), daemon=True).start()

    def stop(self):
        s, self.srv = self.srv, None
        self.nav.close()
        if not s: return
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        s.close()
        try:
            if os.stat(sock_path()).st_ino == self.ino: os.unlink(sock_path())
        except OSError: pass

    def _accept(self, s):
        while self.srv is s:
            try: c, _ = s.accept()
            except OSError: return
            uid = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            if uid != os.getuid(): c.close(); continue
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        with c, c.makefile("rb") as f:
            try:
                while self.srv:
                    line = f.readline(65537)
                    if not line or len(line) > 65536: return
                    try:
                        d = json.loads(line)
                        if not isinstance(d, dict): raise ValueError("invalid request")
                        if d.get("do") == "nav": return self.nav.serve(c, f)      # from here on the connection belongs to the navigation mirror
                        r = self.do(d)
                    except ValueError: r = {"ok": False, "error": tr("invalid request")}
                    except Exception as e: r = {"ok": False, "error": str(e)[:200]}
                    c.sendall(json.dumps(r, ensure_ascii=False).encode() + b"\n")
            except (OSError, TimeoutError): pass

    def _later(self, what, sess, pos):
        """The native player may take seconds to answer, and the add-on would freeze waiting. It learns the result from "state"."""
        with self.todo_cv:
            if what == "seek" and self.todo and self.todo[-1][:2] == (what, sess): self.todo.pop()
            self.todo.append((what, sess, pos)); self.todo_cv.notify()
            if not self.worker: self.worker = threading.Thread(target=self._work, daemon=True); self.worker.start()

    def _work(self):
        while True:
            with self.todo_cv:
                if not self.todo and not self.todo_cv.wait_for(lambda: self.todo, 30): self.worker = None; return
                what, sess, pos = self.todo.pop(0)
            st = self.player.file_state()
            if st["sess"] != sess or st["taken"] or not st["active"]: continue
            try: self.player.control("seek", pos) if what == "seek" else self.player.control("play" if what == "resume" else "pause")
            except Exception as e: self.player.log(f"Kodi request failed: {e}")

    def do(self, d):
        import playto
        what = d.get("do"); num = lambda k: float(d[k]) if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) and 0 <= d[k] < 1e6 else 0.0
        if what == "hello":
            why = self.ready(); return {"ok": not why, "error": why}
        if what == "play":
            why = self.ready()
            if why: return {"ok": False, "error": why}
            p = d.get("path")
            if not isinstance(p, str) or len(p) > MAX_URL: return {"ok": False, "error": tr("Invalid file or address")}
            dsub = d.get("sub") if isinstance(d.get("sub"), dict) else {}
            au = d.get("audio") if isinstance(d.get("audio"), int) else None
            origin = str(d.get("origin") or "Kodi")[:60]; plugin = str(d.get("plugin") or "")[:120]
            if os.path.isabs(p) and os.path.isfile(p):
                info = playto.probe(p); sub = pick_sub(p, len(info["s"]), dsub)
                with self.lock: self.n += 1; n = self.n; self.path = p; self.nsub = len(info["s"])
                threading.Thread(target=self.player.start_file, args=(p, str(d.get("title") or ""), num("pos"), au, sub, n, origin, plugin), daemon=True).start()
                return {"ok": True, "sess": n, "dur": info["dur"]}
            if remote_url(p):
                # Media from an add-on or stream: the player resolves the link and keeps the Kodi session.
                with self.lock: self.n += 1; n = self.n; self.path = p; self.nsub = 0
                threading.Thread(target=self.player.start_remote, args=(p, str(d.get("title") or "")[:200], num("pos"), au, dsub, n, num("dur"), origin, plugin), daemon=True).start()
                return {"ok": True, "sess": n, "dur": num("dur")}
            return {"ok": False, "error": tr("File not found")}
        if what == "state":
            self.player.set_kodi_meta(d.get("subs"), d.get("sub"), d.get("origin"), d.get("plugin"),
                                      d.get("has_next"), d.get("has_prev"), d.get("media"))
            self.player.set_down(d.get("down"))
            st = self.player.file_state()
            if st["sess"] != self.n: st.update(sess=self.n, active=True, state="LOADING", pos=0.0)          # the request is still starting
            cmd = self.player.take_kodi_cmd()
            if cmd: st["cmd"] = cmd
            return {"ok": True, **st}
        st = self.player.file_state()
        if d.get("sess") != st["sess"] or st["taken"] or not st["active"]: return {"ok": False, "error": tr("The video is no longer on the TV")}
        if what in ("pause", "resume", "seek"): self._later(what, st["sess"], num("pos"))
        elif what == "stop":
            with self.todo_cv: self.todo.clear()
            self.player.stop()
        elif what == "sub":
            if remote_url(self.path): self.player.set_remote_sub(self.path, d)
            else: self.player.set_sub(pick_sub(self.path, self.nsub, d))
        else: return {"ok": False, "error": tr("invalid request")}
        return {"ok": True}
