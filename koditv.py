"""Opens and closes Kodi: on the computer with `launch`, or in full screen on the virtual monitor with `open_on_tv`, without changing its settings.

Uses the X11 mode, since forced full screen comes out displaced on Wayland, and KWin to move the window, since changing the monitor
inside Kodi 21 may hang it, xbmc #31062."""
import json, os, re, shutil, socket, subprocess, tempfile, time
from i18n import tr

PREFIX = "Virtual-"   # the rest of the name depends on who started the cast

SCRIPT = """
const target = workspace.screens.find(s => s.name.indexOf("%s") === 0);
for (const w of workspace.windowList())
    if (target && w.normalWindow && String(w.resourceClass).toLowerCase().indexOf("kodi") >= 0) {
        workspace.sendClientToScreen(w, target); w.fullScreen = true; print("TVCAST_KODI_OK");
    }
""" % PREFIX

HOME = """
const tv = workspace.screens.find(s => s.name === "%s"), nb = workspace.screens.find(s => s.name !== "%s" && s.name.indexOf("eDP") === 0) || workspace.screens.find(s => s.name !== "%s" && s.name.indexOf("Virtual-") !== 0);
for (const w of workspace.windowList())
    if (tv && nb && w.normalWindow && w.output === tv && String(w.resourceClass).toLowerCase() === "kodi") {
        const f = w.fullScreen; if (f) w.fullScreen = false;
        workspace.sendClientToScreen(w, nb); if (f) w.fullScreen = true;
    }
"""

def to_notebook(tv):
    """Moves Kodi from the video output `tv`, the TV on HDMI, to the notebook screen, keeping full screen. Without another screen it stays."""
    if not re.fullmatch(r"[\w-]{1,40}", tv or "") or not shutil.which("gdbus"): return
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w") as f: f.write(HOME % (tv, tv, tv))
        _kwin(path, f"tvcast-kodi-nb-{os.getpid()}-{time.monotonic_ns()}")
    except (OSError, subprocess.SubprocessError): pass
    finally: os.unlink(path)

def available():
    return bool(shutil.which("kodi") and shutil.which("gdbus"))

def _run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=8).stdout

def _kwin(path, name):
    base = ["gdbus", "call", "--session", "--dest", "org.kde.KWin", "--object-path"]
    out = _run(*base, "/Scripting", "--method", "org.kde.kwin.Scripting.loadScript", path, name)
    ident = out.strip().strip("(),")
    try:
        if ident.isdigit():
            _run(*base, f"/Scripting/Script{ident}", "--method", "org.kde.kwin.Script.run")
            time.sleep(0.5)
    finally:
        _run(*base, "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", name)

def _pids():
    return _run("pgrep", "-x", "kodi.bin").split()

def age():
    """For how many seconds the Kodi of this user has been open, or None. Reads /proc directly, since it is asked every second."""
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/comm") as f:
                    if f.read().strip() != "kodi.bin": continue
                st = os.stat(f"/proc/{d}")
                with open(f"/proc/{d}/stat") as f: a = f.read().rpartition(")")[2].split()
                if st.st_uid != os.getuid() or a[0] == "Z": continue
                with open("/proc/uptime") as f: return max(0.0, float(f.read().split()[0]) - int(a[19]) / os.sysconf("SC_CLK_TCK"))
            except (OSError, ValueError, IndexError): continue
    return None

def _spawn(*args):
    """Kodi in its own systemd service: as a child of TV Cast, it would close whenever TV Cast restarts."""
    exe = shutil.which("kodi")
    if not exe: raise OSError(tr("Kodi is not installed"))
    if shutil.which("systemd-run"):
        r = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--slice=app.slice", f"--unit=app-tvcast-kodi-{time.time_ns()}", "--", exe, *args], capture_output=True, text=True, timeout=10)
        if r.returncode == 0: return
    subprocess.Popen([exe, *args], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def launch():
    """Opens Kodi and waits for its process. With the virtual monitor in use it opens there, the screen that is on the TV. Returns the error or an empty text."""
    if age() is not None: return ""
    try: virtual = bool(shutil.which("gdbus") and virtual_on())
    except (OSError, subprocess.SubprocessError): virtual = False
    if virtual:
        m = open_on_tv(); return "" if age() is not None else m
    _spawn()
    for _ in range(60):
        if age() is not None: return ""
        time.sleep(0.25)
    return tr("Kodi did not open")

def close(port=9090, wait=20):
    """Asks Kodi to close, which saves everything first, and waits. Never forces it. Returns the error or an empty text."""
    if age() is None: return ""
    try:
        with socket.create_connection(("127.0.0.1", port), 3) as s: s.sendall(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Application.Quit"}).encode()); s.settimeout(3); s.recv(4096)
    except TimeoutError: pass
    except OSError: return tr("Kodi did not accept the request. Close it on the computer")
    for _ in range(wait * 4):
        if age() is None: return ""
        time.sleep(0.25)
    return tr("Kodi did not close. Check on the computer if it is waiting for an answer")

def virtual_on(): return bool(re.search(r"Output:\D*\d+\D*?" + PREFIX, re.sub(r"\x1b\[[0-9;]*m", "", _run("kscreen-doctor", "-o"))))

def open_on_tv():
    """Blocks for some seconds, so not for the interface thread. Returns the message for the user."""
    if not virtual_on():
        return tr("First start the cast with the \"Virtual monitor\" source")
    running = _pids()
    if running:
        with open(f"/proc/{running[0]}/cmdline", "rb") as f:
            if b"--windowing=x11" not in f.read():
                return tr("Close Kodi and click again: it must open in X11 mode")
    else:
        _spawn("--windowing=x11")
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(SCRIPT)
        for _ in range(20):
            if _pids():
                break
            time.sleep(0.5)
        time.sleep(0 if running else 6)      # waits for the window
        _kwin(path, f"tvcast-kodi-{os.getpid()}-{time.monotonic_ns()}")
    finally:
        os.unlink(path)
    return tr("Kodi opened on the TV") if _pids() else tr("Kodi did not open")
