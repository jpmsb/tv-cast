"""Installs, updates and removes TV Cast in the folder of the user. Opened by install.sh and uninstall.sh.

What is missing in the system is installed by its package manager, with the command shown and only if the user agrees."""
import argparse, configparser, ctypes, hashlib, importlib, os, re, shlex, shutil, signal, subprocess, sys, time
from pathlib import Path

import elempatch, entries, kodilink, tvcast
from i18n import tr

SRC = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
TARGET = DATA / "tvcast"
COMMAND = Path.home() / ".local/bin/tvcast"
MARK = ".installed"
MAIN = "app/tvcast_qt.py"
ITEMS = ("app", "*.sh", "LICENSE", "README.md", "web", "locale", "kodi", "elementum", "airplay", "airplay-rx", "rtc")
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", "*.bak", "*.log")
CONFIG = [Path.home() / ".config" / n for n in ("tvcast.json", "tvcast.broken.json", "tvcast.lock", "tvcast_tls", "tvcast-airplay.json", "tvcast-uxplay.register", "tvcast-elementum")] + [Path.home() / ".cache/tvcast"]
NEW, OLD = DATA / ".tvcast-new", DATA / ".tvcast-old"      # only touched when they have the mark
PORTS = "8765-8799/tcp", "8765-8799/udp", "7100-7102/tcp", "7100-7102/udp"

# what each part needs to be built: file, sources, commands, and the packages by family of distribution
PARTS = {
    "rtc": ("tvcast-rtc", ("go.mod", "go.sum", "main.go", "build.sh"), ("go",), {"suse": "go", "fedora": "golang", "debian": "golang-go", "arch": "go"}),
    "airplay": ("doubletake", (".rev", "tvcast.patch", "build.sh"), ("go", "git", "gcc"),
                {"suse": "go git gcc", "fedora": "golang git gcc", "debian": "golang-go git gcc libc6-dev", "arch": "go git gcc"}),
    "airplay-rx": ("uxplay", (".rev", "build.sh"), ("git", "cmake", "g++", "make", "pkg-config"),
                   {"suse": "git cmake gcc-c++ make pkgconf-pkg-config libplist-2_0-devel libopenssl-devel gstreamer-devel gstreamer-plugins-base-devel avahi-compat-mDNSResponder-devel",
                    "fedora": "git cmake gcc-c++ make pkgconf-pkg-config libplist-devel openssl-devel gstreamer1-devel gstreamer1-plugins-base-devel avahi-compat-libdns_sd-devel",
                    "debian": "git cmake g++ make pkgconf libplist-dev libssl-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev libavahi-compat-libdnssd-dev",
                    "arch": "git cmake gcc make pkgconf libplist openssl gstreamer gst-plugins-base-libs avahi"})}


def python(*mods):
    try: return all(importlib.import_module(m) for m in mods)
    except ImportError: return False


def typelib(**want):
    try:
        import gi
        for n, v in want.items(): gi.require_version(n, v)
        return True
    except (ImportError, ValueError, AttributeError): return False          # an empty gi folder, left by other packages, imports too


def command(*names): return all(shutil.which(n) for n in names)
def library(name):
    try: return bool(ctypes.CDLL(name))
    except OSError: return False
def element(*names): return command("gst-inspect-1.0") and all(tvcast.have(n) for n in names)


def ffmpeg():
    """The versions of some distributions come without the H.264 encoder."""
    return command("ffmpeg", "ffprobe") and " libx264 " in subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout


def needs():
    """What the app uses from the system: name, purpose, whether it cannot work without it, whether it is here, and the packages."""
    P = lambda *p: dict(zip(("suse", "fedora", "debian", "arch"), p))
    return [
        ("PyQt6", tr("window of the app"), True, python("PyQt6.QtWidgets", "PyQt6.QtSvg", "PyQt6.QtDBus", "PyQt6.QtNetwork"), P("python3-PyQt6", "python3-pyqt6", "python3-pyqt6 python3-pyqt6.qtsvg", "python-pyqt6 qt6-svg")),
        ("dbus-python", tr("screen capture and computer control"), True, python("dbus", "dbus.mainloop.glib"), P("python3-dbus-python", "python3-dbus", "python3-dbus", "python-dbus")),
        ("PyGObject", tr("screen capture and computer control"), True, typelib(Gst="1.0", GstVideo="1.0"), P("python3-gobject typelib-1_0-Gst-1_0 typelib-1_0-GstVideo-1_0", "python3-gobject gstreamer1 gstreamer1-plugins-base", "python3-gi gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0", "python-gobject gstreamer gst-plugins-base-libs")),
        ("GStreamer", tr("screen capture"), True, command("gst-launch-1.0") and element("pipewiresrc", "h264parse", "videorate", "opusenc", "rtph264pay", "pulsesrc"),
         P("gstreamer-utils gstreamer-plugin-pipewire gstreamer-plugins-base gstreamer-plugins-good gstreamer-plugins-bad", "gstreamer1 pipewire-gstreamer gstreamer1-plugins-base gstreamer1-plugins-good gstreamer1-plugins-bad-free", "gstreamer1.0-tools gstreamer1.0-pipewire gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad", "gstreamer gst-plugin-pipewire gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-bad-libs")),
        ("H.264", tr("video encoder"), True, element("x264enc") or element("vah264enc"), P("gstreamer-plugins-ugly-codecs", "gstreamer1-plugins-ugly", "gstreamer1.0-plugins-ugly", "gst-plugins-ugly gst-plugin-va")),
        ("FFmpeg", tr("videos and files on the TV"), True, ffmpeg(), P("ffmpeg", "ffmpeg", "ffmpeg", "ffmpeg")),
        ("OpenSSL", tr("secure page on the phone"), True, command("openssl"), P("openssl", "openssl", "openssl", "openssl")),
        ("pactl", tr("sound of the computer"), True, command("pactl"), P("pulseaudio-utils", "pulseaudio-utils", "pulseaudio-utils", "libpulse")),
        ("KScreen", tr("virtual monitor and TV as a screen"), False, command("kscreen-doctor"), P("libkscreen6-plugin", "libkscreen", "libkscreen-bin|libkf5screen-bin", "libkscreen")),
        ("GStreamer libav", tr("sound in the compatible mode"), False, element("avenc_aac"), P("gstreamer-plugins-libav", "gstreamer1-plugin-libav", "gstreamer1.0-libav", "gst-libav")),
        ("fdk-aac", tr("sound over AirPlay"), False, library("libfdk-aac.so.2"), P("libfdk-aac2", "fdk-aac-free", "libfdk-aac2t64|libfdk-aac2|", "libfdk-aac")),
        ("AT-SPI", tr("warning of text fields on the phone"), False, typelib(Atspi="2.0"), P("typelib-1_0-Atspi-2_0", "at-spi2-core", "gir1.2-atspi-2.0", "at-spi2-core")),
        ("yt-dlp", tr("YouTube and other sites"), False, command("yt-dlp"), P("yt-dlp", "yt-dlp", "yt-dlp", "yt-dlp")),
        ("Node.js", tr("all the qualities of YouTube"), False, command("deno") or command("node"), P("nodejs-default", "nodejs", "nodejs", "deno")),
        ("Kodi", tr("movies and TV shows of the computer"), False, command("kodi"), P("kodi", "kodi", "kodi", "kodi"))]


def os_release():
    try: return {k: v.strip("\"'") for k, v in (l.split("=", 1) for l in Path("/etc/os-release").read_text().splitlines() if "=" in l)}
    except OSError: return {}


def system():
    """The distribution and the ones it derives from."""
    t = os_release(); return " ".join(t.get(k, "") for k in ("ID", "ID_LIKE")).split() or [""]


def family():
    ids = system()
    return next((f for i in ids for f, names in (("suse", ("suse", "opensuse")), ("fedora", ("fedora", "rhel")), ("debian", ("debian", "ubuntu")), ("arch", ("arch",))) if i in names), "")


def pick(names):
    """Of names separated by |, the first one that apt knows: a single unknown name makes it refuse the whole command.
    A list that ends with | is left out when it knows none, as with what comes from a part of the repository that is turned off."""
    every = [x for n in names for x in n.split("|") if x]
    try: known = set(re.findall(r"^Package: (.+)$", subprocess.run(["apt-cache", "show", "--no-all-versions", *every], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout, re.M))
    except OSError: known = set()
    return [x for n in names if (x := next((x for x in n.split("|") if x in known), "" if n.endswith("|") else n.split("|")[0]))]


def get(packages):
    """The command that installs packages, one string for each family."""
    f = family(); names = list(dict.fromkeys(" ".join(p.get(f, "") for p in packages).split())); names = " ".join(pick(names) if f == "debian" else names)
    return {"suse": "sudo zypper install ", "fedora": "sudo dnf install ", "debian": "sudo apt install ", "arch": "sudo pacman -Syu --needed "}[f] + names if f and names else ""


def ask(text, default, auto=False, eof=None):
    """A yes or no question. Without a terminal, or with --yes, the default is the answer."""
    if auto or not sys.stdin.isatty(): return default
    while True:
        try: a = input(f"{text} [{tr('Y/n') if default else tr('y/N')}] ").strip().lower()
        except EOFError: print(); return default if eof is None else eof
        if not a: return default
        if a[0] in ("y", tr("y")): return True
        if a[0] in ("n", tr("n")): return False


def say(text="", mark="  "): print(f"{mark} {text}" if text else "", flush=True)


def check():
    """Shows what is missing and returns it: name, whether the app cannot work without it, and the packages."""
    print(tr("Checking this computer")); lack = []
    for name, use, must, ok, packages in needs():
        say(f"{name}: {use}" + ("" if ok else " (" + (tr("missing") if must else tr("missing, optional")) + ")"), "✓" if ok else "✗" if must else "-")
        if not ok: lack.append((name, must, packages))
    if "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "") or os.environ.get("XDG_SESSION_TYPE") != "wayland": say(tr("TV Cast was made for KDE Plasma on Wayland. Elsewhere, casting the screen and controlling the computer may not work."), "!")
    if lack:
        cmds = steps(lack); print()
        if repo := missing_repository(lack): say(repo[1]); say("    " + repo[2]) if repo[2] else None
        say(tr("To install what is missing, run:") if cmds else tr("Install what is missing with the package manager of your system."))
        for c in cmds: say("    " + c)
        if system()[0] == "debian" and any(n == "fdk-aac" for n, *_ in lack) and "libfdk" not in " ".join(cmds): say(tr("The fdk-aac library is in the non-free component of Debian. With it turned on, run:")); say("    sudo apt install libfdk-aac2")
    print(); return lack


def repository(name, on=True):
    """The alias of a repository of packages that is turned on, or off, found by its name or address."""
    for p in [*Path("/etc/yum.repos.d").glob("*.repo"), *Path("/etc/zypp/repos.d").glob("*.repo")]:
        c = configparser.ConfigParser(interpolation=None, strict=False)
        try: c.read_string(p.read_text(errors="replace"))
        except (OSError, configparser.Error): continue
        for s in c.sections():
            if s.endswith(("-debuginfo", "-debug", "-source")) or name not in " ".join((s, *(c[s].get(k, "") for k in ("baseurl", "mirrorlist", "metalink")))).lower(): continue
            if (c[s].get("enabled", "1").strip().lower() in ("1", "true", "yes", "on")) == on: return s
    return ""


def image():
    """Systems that come as a whole image do not install packages in the usual way."""
    return Path("/run/ostree-booted").exists() or bool(os.statvfs("/usr").f_flag & os.ST_RDONLY) or command("transactional-update")


APART = {"fedora": ("rpmfusion-free", {"H.264", "FFmpeg", "Kodi"}), "suse": ("packman", {"H.264", "FFmpeg", "Kodi"})}      # what Fedora and openSUSE do not have


def missing_repository(lack):
    """The repository that has to be on before the packages are found: name, explanation and the command that turns it on, when known."""
    f = family(); name, what = APART.get(f, ("", ())); t = os_release(); ident, v = system()[0], t.get("VERSION_ID", "")
    if not any(n in what for n, *_ in lack) or repository(name) or image(): return ""
    off = shlex.quote(repository(name, False))
    if f == "fedora": return "RPM Fusion", tr("First, turn on the RPM Fusion repository, which has the H.264 encoder, the complete FFmpeg and Kodi."), f"sudo dnf config-manager setopt {off}.enabled=1" if off != "''" else f"sudo dnf install https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-{v}.noarch.rpm" if ident == "fedora" and v.isdigit() else ""
    return "Packman", tr("First, turn on the Packman repository, which has the H.264 encoder, the complete FFmpeg and Kodi."), f"sudo zypper modifyrepo --enable {off}" if off != "''" else "sudo zypper addrepo -cfp 90 https://ftp.gwdg.de/pub/linux/misc/packman/suse/openSUSE_Tumbleweed/ packman" if ident == "opensuse-tumbleweed" else ""


def steps(lack):
    """The commands that install what is missing. Fedora and openSUSE come with a reduced FFmpeg, which has to be replaced."""
    f = family(); cmd = "" if image() else get([p for *_, p in lack]); ffmpeg = any(n == "FFmpeg" for n, *_ in lack)
    if not cmd: return []
    if f == "debian": return ["sudo apt update", cmd]
    if f == "fedora" and ffmpeg: return [cmd.replace("install ", "install --allowerasing ", 1)]
    if f == "suse" and ffmpeg and command("ffmpeg"): return [f"sudo zypper dist-upgrade --from {shlex.quote(repository('packman') or repository('packman', False) or 'packman')} --allow-vendor-change", cmd]
    return [cmd]


def run(cmd):
    """Runs a command that was shown. The package manager lists the changes and asks before doing them."""
    print(f"\n$ {cmd}", flush=True)
    try: p = subprocess.Popen(shlex.split(cmd)); code = p.wait()
    except OSError: code = 127
    except KeyboardInterrupt: p.wait(); raise
    if code == 0 or "zypper" in cmd and code in (102, 103, 106, 107): return True          # zypper finished, with something to tell
    print(); say(tr("The command did not finish, for the reason above."), "✗"); return False


def offer(lack, auto=False):
    """Offers to run the commands for what is missing. Returns whether something may have changed."""
    if auto or not sys.stdin.isatty() or not command("sudo") or not steps(lack): return False
    must = [x for x in lack if x[1]]; extra = ", ".join(n for n, m, _ in lack if not m)
    if not ask(tr("Install what is missing now, with the commands above? It asks for the administrator password") if must else tr("Install the optional parts now, with the commands above? It asks for the administrator password"), bool(must), eof=False): return False
    if must and extra and not ask(tr("Include the optional parts? {names}", names=extra), True): lack = must
    repo = missing_repository(lack)
    if repo and not (repo[2] and ask(tr("Turn on the {name} repository? Volunteers keep it, apart from your system", name=repo[0]), False)):
        repo, lack = "", [x for x in lack if x[0] not in APART[family()][1]]          # the rest does not need it
    if not steps(lack): return False
    if repo and not run(repo[2]): return True
    if family() == "debian": run("sudo apt update")          # an old source that fails does not stop the others, and the names are known only after it
    for c in steps(lack):
        if c != "sudo apt update" and not run(c): break
    return True


def running(installed=True):
    """Open copies of the app, as pairs of process and file: the installed one or, with False, the ones that run from another folder."""
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit(): continue
        try:
            if d.stat().st_uid != os.getuid() or not (d / "exe").readlink().name.startswith("python"): continue
            f = next((a for a in (d / "cmdline").read_bytes().decode(errors="replace").split("\0")[1:] if a and not a.startswith("-")), "")
            if Path(f).name != "tvcast_qt.py": continue
            p = ((d / "cwd").readlink() / f).resolve()
            if (p == (TARGET / MAIN).resolve()) == installed: out.append((int(d.name), p))
        except OSError: pass
    return out


def elsewhere():
    """Two copies share the settings and only one opens at a time, so one that runs from another folder has to be closed by the user."""
    o = running(False)
    if o: print(tr("TV Cast is open from {path}. Close it and run this again.", path=o[0][1].parent.parent if o[0][1].parent.name == "app" else o[0][1].parent))
    return bool(o)


def stop():
    """Closes the app, which finishes what it is casting."""
    for p, _ in running():
        try: os.kill(p, signal.SIGTERM)
        except ProcessLookupError: pass
    end = time.monotonic() + 15
    while running() and time.monotonic() < end: time.sleep(.2)
    return not running()


def sources(root, part): return hashlib.sha256(b"\0".join((root / part / n).read_bytes() for n in PARTS[part][1])).hexdigest()


def runs(f):
    """False if it was built for another processor or for libraries that this system does not have."""
    try: subprocess.run([str(f), "-h"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except subprocess.TimeoutExpired: pass
    except OSError: return False
    r = subprocess.run(["ldd", str(f)], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}); return "not found" not in r.stdout + r.stderr


def reuse(new):
    """Keeps the parts already built, from this folder or from the installed copy, while their sources are the same. The packages
    of the project come with them, and theirs go first because they may have newer libraries inside."""
    for part, (name, *_) in PARTS.items():
        for n in (name, name + ".sources"): (new / part / n).unlink(missing_ok=True)
        want = sources(new, part)
        for root in (SRC, TARGET):
            f = root / part / name; seal = root / part / (name + ".sources")
            try: same = f.is_file() and (seal.read_text() == want if seal.is_file() else root == SRC and all(f.stat().st_mtime >= (SRC / part / n).stat().st_mtime for n in PARTS[part][1]))
            except OSError: same = False
            if not same or not runs(f): continue
            shutil.copy2(f, new / part / name); (new / part / (name + ".sources")).write_text(want)
            for x in (root / part).glob("LICENSE.*"): shutil.copy2(x, new / part / x.name)
            break


def wipe(d):
    """Deletes a folder made by the installer. The mark goes last, so what is left after a failure is still known as ours."""
    if not d.exists() and not d.is_symlink(): return
    if d.is_symlink() or not (d / MARK).is_file(): raise OSError(tr("{path} already exists and was not made by this installer", path=d))
    for p in d.iterdir():
        if p.name != MARK: shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    (d / MARK).unlink(); d.rmdir()


def copy():
    """Puts the files in a new folder and only then takes the place of the old one, so an interruption never leaves half a copy."""
    if (OLD / MARK).is_file() and not TARGET.exists() and (OLD / MAIN).is_file() and (OLD / "app/installer.py").is_file(): OLD.rename(TARGET)
    if TARGET.is_symlink(): raise OSError(tr("{path} is a link to another folder. Remove the link and try again.", path=TARGET))
    if TARGET.exists() and not (TARGET / MARK).is_file(): raise OSError(tr("{path} already exists and was not made by this installer", path=TARGET))
    wipe(NEW); wipe(OLD); NEW.mkdir(parents=True); (NEW / MARK).write_text("")
    for item in ITEMS:
        for p in SRC.glob(item):
            if p.is_dir(): shutil.copytree(p, NEW / p.name, ignore=SKIP)
            else: shutil.copy2(p, NEW / p.name)
    for p in NEW.rglob("*.sh"): p.chmod(0o755)               # some downloads lose it
    reuse(NEW)
    if TARGET.exists(): TARGET.rename(OLD)
    NEW.rename(TARGET); wipe(OLD)


def build(auto):
    """Offers to build the parts that are missing."""
    names = {"rtc": (tr("Casting over WebRTC, the mode with less delay in the TV browser"), True), "airplay": (tr("Casting over AirPlay"), False), "airplay-rx": (tr("Receiving AirPlay from an iPhone, iPad or Mac"), False)}
    for part, (text, default) in names.items():
        name, _, tools, packages = PARTS[part]
        if (TARGET / part / name).is_file(): say(text, "✓"); continue
        if part == "airplay-rx" and command("uxplay"): say(text, "✓"); continue
        if not command(*tools):
            say(tr("{part}: left out. To build it, run the command below and then this installer again:", part=text), "-"); say("    " + (get([packages]) or " ".join(tools)))
            continue
        if not ask(tr("{part}. Download and build it? It may take a few minutes", part=text), default, auto): continue
        try: ok = subprocess.run(["sh", str(TARGET / part / "build.sh")], stdin=subprocess.DEVNULL).returncode == 0
        except KeyboardInterrupt: ok = False; print()
        if ok: (TARGET / part / (name + ".sources")).write_text(sources(TARGET, part)); say(text, "✓")
        else: say(tr("{part}: could not be built, for the reason above. The rest of the app works without it. The packages it needs:", part=text), "✗"); say("    " + (get([packages]) or " ".join(tools)))


def shortcuts(auto):
    saved = lambda: g if isinstance(g := tvcast.load_cfg().get("gui"), dict) else {}
    entries.APP = str(TARGET / MAIN); entries.install_launcher()
    first = not isinstance(saved().get("autostart"), bool)          # in an update, an entry the user removed stays removed
    on = ask(tr("Start TV Cast with the computer, hidden in the tray?"), first or entries.start_file().is_file(), auto); entries.set_autostart(on); tvcast.save_cfg(gui={**saved(), "autostart": on})
    if not isinstance(saved().get("files"), bool):                  # asked once, then the choice lives in the app
        files = ask(tr("Allow opening and organizing the files of this computer from the phone? Only on phones you authorize. You can change it later in the app"), False, auto); tvcast.save_cfg(gui={**saved(), "files": files})
    COMMAND.parent.mkdir(parents=True, exist_ok=True)
    if COMMAND.is_symlink() or COMMAND.exists() and str(TARGET) not in COMMAND.read_text(errors="replace"): say(tr("{path} belongs to something else and was left alone", path=COMMAND), "!")
    else: COMMAND.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(TARGET / MAIN))} "$@"\n'); COMMAND.chmod(0o755)


def kodi(auto):
    if not command("kodi"): return
    st = kodilink.installed()
    if st is not True and ask(tr("Update the TV Cast add-on in Kodi?") if st is False else tr("Install the TV Cast add-on in Kodi? With it, what plays in Kodi goes to the TV"), True, auto):
        try: kodilink.install(); say(tr("Add-on copied. Restart Kodi and turn it on in Add-ons > My add-ons > Services > TV Cast"), "✓")
        except OSError as x: say(tr("Could not install the add-on: {error}", error=x.strerror or x), "✗")
    e = elempatch.status()
    if e and e["state"] == "old" or e and e["pt"] and e["state"] == "off":
        print(); say(tr("Elementum and Elementum Burst are add-ons by elgatito, under the MIT license, and are not part of TV Cast. The improvements revise the Brazilian Portuguese texts and show the countries in Portuguese, only in the copy installed on this computer. You can undo them at any time."))
        if auto or not sys.stdin.isatty(): return                   # the app asks later
        if ask(tr("Apply the optional improvements to Elementum?"), False):
            try: elempatch.run("apply"); tvcast.save_cfg(elem="yes"); say(tr("Improvements applied to Elementum."), "✓")
            except OSError as x: say(tr("Could not change Elementum: {error}", error=x.strerror or x), "✗")
        elif e["state"] == "off": tvcast.save_cfg(elem="no")


def firewall():
    on = [s for s in ("firewalld", "ufw") if command("systemctl") and subprocess.run(["systemctl", "is-active", "-q", s], stderr=subprocess.DEVNULL).returncode == 0]
    if not on: return
    print(); say(tr("This computer has a firewall. If the phone or the TV cannot reach it, run:"), "!")
    if on[0] == "firewalld": say("    sudo firewall-cmd --permanent " + " ".join("--add-port=" + p for p in PORTS) + " --add-service=mdns && sudo firewall-cmd --reload")
    else:
        for p in PORTS: say("    sudo ufw allow " + p.replace("-", ":"))


def install(a):
    if SRC == TARGET.resolve(): print(tr("This is the installed copy. To update, run install.sh from the new download.")); return 1
    offered = os.environ.pop("TVCAST_OFFERED", "")                 # the second time, after the commands
    if not offered: print(tr("TV Cast goes to {path}. Nothing is changed in the system without asking you.", path=TARGET)); print()
    lack = check(); ok = not any(must for _, must, _ in lack)
    if a.check: return 0 if ok else 1
    if not offered and offer(lack, a.yes):          # starts again, since the system may even have another Python now
        print(flush=True); os.execve(sys.executable, [sys.executable, "-B", *sys.argv], {**os.environ, "TVCAST_OFFERED": "1"})
    if not ok and not ask(tr("The app will not work without what is missing. Install it anyway?"), False, a.yes): return 1
    if elsewhere(): return 1
    again = bool(running())
    if again:
        if not ask(tr("TV Cast is open. Close it to go on? What is on the TV stops"), True, a.yes): return 1
        if not stop(): print(tr("TV Cast did not close. Close it and try again.")); return 1
    try:
        print(tr("Copying the files")); copy(); shortcuts(a.yes); print(); build(a.yes); print(); kodi(a.yes); firewall(); print()
        print(tr("Done. TV Cast is in the menu of the system. To remove it, run {path}", path=TARGET / "uninstall.sh"))
        again = again or not a.yes and sys.stdin.isatty() and ask(tr("Open it now?"), True)
    finally:
        if again and (TARGET / MAIN).is_file(): subprocess.Popen([sys.executable, str(TARGET / MAIN)], cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return 0


def remove(p):
    if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
    else: p.unlink(missing_ok=True)


def uninstall(a):
    if TARGET.is_symlink() or not (TARGET / MARK).is_file(): print(tr("TV Cast is not installed in {path}", path=TARGET)); return 1
    if elsewhere(): return 1
    if not a.yes and not ask(tr("Remove TV Cast from {path}?", path=TARGET), False): return 1
    if not stop(): print(tr("TV Cast did not close. Close it and try again.")); return 1
    e = elempatch.status()
    if e and "undo" in e["can"] and ask(tr("Undo the improvements and go back to the original files of Elementum?"), True, a.yes):
        try: elempatch.run("undo")
        except OSError as x: say(tr("Could not change Elementum: {error}", error=x.strerror or x), "✗")
    if kodilink.installed() is not None and not kodilink.folder().is_symlink() and ask(tr("Remove the TV Cast add-on from Kodi?"), True, a.yes): remove(kodilink.folder())
    gui = tvcast.load_cfg().get("gui")
    if isinstance(gui, dict) and gui.get("a11y_mine") is True:
        import pwfocus
        pwfocus.service(False)                 # the app had turned on the accessibility of the system
    for f in (entries.menu_file(), entries.start_file(), COMMAND):
        try: ours = str(TARGET) in f.read_text(errors="replace")
        except OSError: ours = False
        if ours: remove(f)
    if ask(tr("Delete the settings too, such as the pairing with the TV and the authorized phones?"), False, a.yes):
        keep = elempatch.KEPT if "undo" in (elempatch.status() or {}).get("can", ()) else None          # still needed to undo the improvements
        for f in CONFIG:
            if f != keep: remove(f)
    wipe(TARGET); print(tr("TV Cast was removed.")); return 0


def main():
    p = argparse.ArgumentParser(prog="install.sh", description=tr("Installs, updates or removes TV Cast in your user folder"))
    p.add_argument("--yes", action="store_true", help=tr("does not ask anything and uses the default answers")); p.add_argument("--check", action="store_true", help=tr("only shows what is missing in this computer")); p.add_argument("--uninstall", action="store_true", help=tr("removes the app"))
    a = p.parse_args()
    try: return uninstall(a) if a.uninstall else install(a)
    except OSError as e: print(tr("error: {error}", error=e.strerror and f"{e.strerror}: {e.filename or ''}" or e)); return 1
    except KeyboardInterrupt: print(); return 1


if __name__ == "__main__": sys.exit(main())
