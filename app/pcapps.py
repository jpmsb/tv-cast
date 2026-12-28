"""Programs in the menu of this computer, for the phone to open. The phone only sends the identifier of one of them, never a command."""
import json, os, re, subprocess, sys, threading, time
from pathlib import Path

ID = re.compile(r"[\w.@+-]{1,150}\.desktop")
HIDDEN = {"kodi.desktop", "tv.kodi.Kodi.desktop", "local.tvcast.desktop"}       # Kodi has its own tab, and opening it here would skip what that tab does


def dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return [Path(d) / "applications" for d in [home, *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")] if d]


def scan():
    """What the menu shows, in the language of the computer. Runs in a process of its own, away from the interface."""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio
    out = []
    for a in Gio.AppInfo.get_all():
        i, ic = a.get_id() or "", a.get_icon()
        if not a.should_show() or i in HIDDEN or not ID.fullmatch(i): continue
        out.append({"id": i, "name": a.get_display_name()[:80], "find": " ".join(filter(None, [a.get_generic_name(), *a.get_keywords()]))[:200], "wm": a.get_startup_wm_class() or "", "icon": ic.to_string() if ic else ""})
    return sorted(out, key=lambda a: a["name"].casefold())


class Programs:
    def __init__(self): self.lock = threading.Lock(); self.apps = {}; self.mark = None; self.at = 0.0

    @staticmethod
    def _mark():
        out = []
        for d in dirs():
            try: out.append((str(d), d.stat().st_mtime_ns))
            except OSError: pass
        return out

    def all(self):
        """By identifier. Read again only when a program was installed or removed."""
        with self.lock:
            m = self._mark()
            if m != self.mark or time.monotonic() - self.at > 3600:
                try: r = subprocess.run([sys.executable, os.path.abspath(__file__)], capture_output=True, text=True, timeout=10, check=True); self.apps = {a["id"]: a for a in json.loads(r.stdout)}; self.mark, self.at = m, time.monotonic()
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e: print("warning: programs:", str(e)[:200], file=sys.stderr, flush=True)
            return self.apps

    def get(self, i): return self.all().get(i) if isinstance(i, str) else None


if __name__ == "__main__": print(json.dumps(scan()))
