#!/usr/bin/env python3
"""Mirrors the screen of a Wayland/KDE computer on an LG webOS TV, with only the standard library, GStreamer and dbus. The usage is in main."""
import argparse, fcntl, json, os, re, secrets, shutil, socket, struct, subprocess
import sys, time, tempfile, threading, http.server, signal, warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
from pathlib import Path
from i18n import tr
from tv import my_ip
from tv.webos import WebOS

CFG = Path.home() / ".config" / "tvcast.json"


def load_cfg():
    try: c = json.loads(CFG.read_text())
    except (OSError, ValueError): return {}
    return c if isinstance(c, dict) else {}


_cfg_lock = threading.Lock()


def save_cfg(**kw):
    """Merge kw into the config file. Safe across threads and processes."""
    CFG.parent.mkdir(parents=True, exist_ok=True)
    # A separate lock file, since CFG itself is replaced on every write.
    with _cfg_lock, open(os.open(CFG.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = {}
        try:
            old = json.loads(CFG.read_text())
            if not isinstance(old, dict): raise ValueError("not an object")
        except FileNotFoundError: pass
        except ValueError:
            # Keep the damaged file: it may still hold the TV pairing key.
            old = {}; shutil.copy2(CFG, CFG.with_suffix(".broken.json"))
        new = {**old, **kw}
        if new == old: return
        fd, tmp = tempfile.mkstemp(prefix=CFG.stem + "-", suffix=".tmp", dir=CFG.parent)
        try:
            with os.fdopen(fd, "w") as f: f.write(json.dumps(new))
            os.replace(tmp, CFG)
        except BaseException:
            os.unlink(tmp); raise


# ---------- the TV ----------
def tv_at(ip): return WebOS(ip, load_cfg, save_cfg)


def ask(request, *args):
    """A request to the TV that raises when it fails."""
    p, e = request.__self__.sync(request, *args, timeout=10)
    if e: raise e if isinstance(e, OSError) else OSError(e)
    return p


def open_on_tv(ip, url):
    """Opens the address and then sends an OK of the remote, which counts as a user gesture and allows the sound of the page."""
    tv = tv_at(ip); tv.connect()
    try: ask(tv.open_url, url)
    except BaseException: tv.close(); raise
    def press():
        try:
            for d in (5, 4): time.sleep(d); tv.button("ENTER")
        except Exception as e: print(tr("warning: could not turn on the sound automatically: {error}", error=e), flush=True)
        finally: tv.close()
    threading.Thread(target=press, daemon=True).start()


def tv_cmd(ip, args):
    """volume N|up|down | mute [on|off] | hdmi N | off"""
    tv = tv_at(ip); tv.connect(); c = args[0]; v = args[1] if len(args) > 1 else None
    try:
        if c == "volume" and v in ("up", "down"): ask(tv.set_volume, max(0, min(100, (tv.volume()[0] or 0) + (1 if v == "up" else -1))))
        elif c == "volume" and v and v.isdigit(): ask(tv.set_volume, max(0, min(100, int(v)))); print(tr("Volume: {n}", n=v))
        elif c == "volume": print(tr("Volume: {n}", n=tv.volume()[0]))
        elif c == "mute": new = {"on": True, "off": False}.get(v, not tv.volume()[1]); ask(tv.set_mute, new); print(tr("Mute: on") if new else tr("Mute: off"))
        elif c == "hdmi" and v and v.isdigit(): ask(tv.set_input, tv.input_of(int(v))); print(tr("Input: HDMI {n}", n=v))
        elif c == "off": ask(tv.turn_off); print(tr("TV turned off."))
        else: sys.exit(tr("usage: --tv volume N|up|down | mute [on|off] | hdmi N | off"))
    finally: tv.close()


# ---------- capture through the ScreenCast portal ----------
def outputs():
    try:
        j = json.loads(subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True).stdout)
        return {o["name"]: o for o in j["outputs"]}
    except Exception: return {}


def set_virtual_mode(before, w, h, hz=60):
    """Finds the new virtual monitor and applies the size, creating a custom mode if needed."""
    new = [n for n in outputs() if n not in before]
    if not new: print(tr("warning: virtual monitor not found in kscreen")); return None
    n = new[0]; k = lambda *a: subprocess.run(["kscreen-doctor", *a], capture_output=True, text=True)
    k(f"output.{n}.addCustomMode.{w}.{h}.{hz*1000}.full")
    r = k(f"output.{n}.mode.{w}x{h}@{hz}")
    mode = f"{w}x{h}@{hz}"
    print(tr("Virtual monitor {name}: {mode}", name=n, mode=mode) if r.returncode == 0 else
          tr("Virtual monitor {name}: {mode} (failed: {error})", name=n, mode=mode, error=r.stderr.strip() or r.stdout.strip()))
    return n


def portal_screencast(virtual=None, window=False, retry=True):
    import dbus, dbus.mainloop.glib
    from gi.repository import GLib
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus(); loop = GLib.MainLoop()
    p = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
    sc = dbus.Interface(p, "org.freedesktop.portal.ScreenCast")
    me = bus.get_unique_name()[1:].replace(".", "_")
    cnt = [0]; res = {}

    def call(method, *args, opts):
        cnt[0] += 1; tok = f"tvcast{os.getpid()}_{time.monotonic_ns()}_{cnt[0]}"
        path = f"/org/freedesktop/portal/desktop/request/{me}/{tok}"
        out = {}
        def on(code, results): out.update(code=code, r=results); loop.quit()
        bus.add_signal_receiver(on, "Response", "org.freedesktop.portal.Request", path=path)
        opts["handle_token"] = tok
        # The Python signal handler does not run inside the GLib loop.
        srcs = [GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, n, lambda: (out.update(code=99, r={}), loop.quit(), False)[2])
                for n in (signal.SIGTERM, signal.SIGINT)]
        method(*args, opts)
        loop.run()
        if out.get("code") != 99:  # a signal that fired has already removed its source
            for i in srcs: GLib.source_remove(i)
        if out.get("code") == 99: sys.exit(tr("Interrupted."))
        if out["code"] != 0: sys.exit(tr("Screen capture denied or canceled."))
        return out["r"]

    r = call(sc.CreateSession, opts={"session_handle_token": f"tvs{os.getpid()}_{time.monotonic_ns()}"})
    sess = r["session_handle"]
    o = {"types": dbus.UInt32(4 if virtual else 2 if window else 1), "cursor_mode": dbus.UInt32(1 if window else 2), "persist_mode": dbus.UInt32(2)}
    tk = "vtoken" if virtual else "wtoken" if window else "token"  # one token for each kind of source
    saved = load_cfg().get(tk)
    if saved: o["restore_token"] = saved
    call(sc.SelectSources, sess, opts=o)
    before = set(outputs())
    r = call(sc.Start, sess, "", opts={})
    if virtual:
        time.sleep(1); set_virtual_mode(before, *virtual)
        keep = True
    else:
        # KDE also offers a new virtual output in the screen and window dialog, and the saved permission repeats that choice
        # without asking: mirroring the real screen would create a virtual monitor forever.
        time.sleep(0.5)
        keep = not any(n.startswith("Virtual-") for n in set(outputs()) - before)
        if not keep:
            save_cfg(**{tk: None})
            if saved and retry:
                print(tr("warning: the saved permission created a virtual monitor; asking for the choice again"), flush=True)
                bus.get_object("org.freedesktop.portal.Desktop", sess).Close(dbus_interface="org.freedesktop.portal.Session")
                return portal_screencast(virtual, window, retry=False)
            print(tr("warning: a virtual output was chosen in the KDE dialog; to mirror the real screen, choose the notebook screen"), flush=True)
    if keep and "restore_token" in r: save_cfg(**{tk: str(r["restore_token"])})
    node = int(r["streams"][0][0])
    sz = r["streams"][0][1].get("size", (1280, 720) if window else (1920, 1080))
    fd = sc.OpenPipeWireRemote(sess, {}).take()
    return node, fd, (int(sz[0]), int(sz[1]))


# ---------- AirPlay, the native mirroring of the TV, through doubletake ----------
AIRPLAY_BIN = Path(os.environ.get("TVCAST_AIRPLAY_BIN") or Path(__file__).resolve().parent.parent / "airplay" / "doubletake")
AIRPLAY_CREDS = Path.home() / ".config" / "tvcast-airplay.json"
# Lines of airplay/tvcast.patch that reach the screen. The markers stay, since tvcast_qt.py looks for them.
AIRPLAY_LINES = ((re.compile(r"\[NET\] sending stopped after (?P<s>[\d.]+) s: (?P<error>.*)"), tr("[NET] sending stopped after {s} s: {error}")),
                 (re.compile(r"\[ABR\] rate (?P<old>\d+) -> (?P<new>\d+) kbps, maximum (?P<max>\d+)"), tr("[ABR] rate {old} -> {new} kbps (maximum {max})")),
                 (re.compile(r"\[ABR\] could not adjust the encoder: (?P<error>.*)"), tr("[ABR] could not adjust the encoder: {error}")))


NO_SOUND = "AAC-ELD encoder is unavailable"


def airplay_line(line):
    if NO_SOUND in line: return tr("Casting without sound. Install the fdk-aac library to hear it on the TV.")
    for rx, text in AIRPLAY_LINES:
        if m := rx.search(line): return line[:m.start()] + text.format(**m.groupdict())
    return line


def find_airplay(tv_ip=None, timeout=6):
    """IP of the AirPlay receiver of the TV, by mDNS through Avahi. LG announces the Wi-Fi IP, which may differ from the cable one.
    Only accepts a receiver known to be the TV, by MAC, IP, or LG as maker or name, never just any."""
    import dbus, dbus.mainloop.glib
    from gi.repository import GLib
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    srv = dbus.Interface(bus.get_object("org.freedesktop.Avahi", "/"), "org.freedesktop.Avahi.Server")
    found = {}
    def new(i, p, name, typ, dom, flags):
        try:
            r = srv.ResolveService(i, p, name, typ, dom, 0, 0)  # protocol 0 is IPv4
            txt = {}
            for t in r[9]:
                k, _, v = bytes(bytearray(t)).decode("utf-8", "replace").partition("=")
                txt[k] = v
            found[str(r[7])] = (str(name), txt)
            GLib.timeout_add(600, loop.quit)  # waits a little for other announcements
        except Exception: pass
    b = dbus.Interface(bus.get_object("org.freedesktop.Avahi", srv.ServiceBrowserNew(-1, 0, "_airplay._tcp", "local", 0)),
                       "org.freedesktop.Avahi.ServiceBrowser")
    b.connect_to_signal("ItemNew", new)
    loop = GLib.MainLoop(); GLib.timeout_add_seconds(timeout, loop.quit); loop.run()
    try: b.Free()
    except Exception: pass
    mac = (load_cfg().get("mac") or "").lower()
    for ip, (name, txt) in found.items():
        if mac and mac in (txt.get("deviceid", "") + txt.get("serialNumber", "")).lower(): return ip
    if tv_ip in found: return tv_ip
    lg = [ip for ip, (name, txt) in found.items()
          if txt.get("manufacturer", "").upper() == "LG" or "lg" in name.lower().split() or "webos" in name.lower()]
    if len(lg) == 1: return lg[0]
    if len(lg) > 1: sys.exit(tr("several LG receivers on the network ({list}); use --airplay-ip", list=", ".join(lg)))
    if found: print(tr("warning: AirPlay receivers found, but none is the TV: {list}", list=", ".join(f"{n} ({i})" for i, (n, _) in found.items())), flush=True)
    return None


def port_open(ip, port, timeout=1.5):
    try:
        with socket.create_connection((ip, port), timeout): return True
    except OSError: return False


def airplay_target(a):
    """Finds the IP of the receiver BEFORE creating the capture, to fail early, without a useless dialog or virtual monitor."""
    if not AIRPLAY_BIN.exists(): sys.exit(tr("airplay/doubletake is missing (see airplay/build.sh)"))
    # The TV may announce a second address by mDNS: the video arrives through it, but without sound, since the packets of the TV
    # leave from the other one. So the control address comes first whenever it accepts AirPlay.
    ip = a.ip or load_cfg().get("ip")
    target = a.airplay_ip or (ip if ip and port_open(ip, 7000) else None) or find_airplay(ip) or load_cfg().get("airplay_ip")
    if not target: sys.exit(tr("AirPlay receiver not found (the TV must be on and in the same network); use --airplay-ip"))
    save_cfg(airplay_ip=target)
    return target


PIN_PROMPTS = (b"shown on the receiver", b"configured password")


def run_airplay(a, target, node, fd, size):
    """Mirrors over AirPlay 2 with doubletake, using the capture already created.
    The first time the TV shows a PIN. A terminal asks for it. Without one, prints @@PIN and reads a line of the input."""
    print(f"AirPlay: {target}", flush=True)
    AIRPLAY_CREDS.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(AIRPLAY_BIN), "-target", target, "-hwaccel", "vaapi" if getattr(a, "encoder", "cpu") == "gpu" else "none", "-fps", str(a.fps), "-bitrate", str(a.kbps),
           "-creds", str(AIRPLAY_CREDS)]
    if a.no_audio: cmd.append("-no-audio")
    else: cmd += ["-target-latency-ms", "250"]  # with 85 ms the sound breaks up on 2.4 GHz Wi-Fi
    if os.environ.get("TVCAST_AIRPLAY_DEBUG"): cmd.append("-debug")
    cmd += os.environ.get("TVCAST_AIRPLAY_EXTRA", "").split()  # for experiments, such as -target-latency-ms 500
    if a.airplay_pair or not (AIRPLAY_CREDS.exists() and AIRPLAY_CREDS.stat().st_size > 2): cmd.append("-pair")
    env = {**os.environ, "TVCAST_PW_FD": str(fd), "TVCAST_PW_NODE": str(node),
           "TVCAST_PW_W": str(size[0]), "TVCAST_PW_H": str(size[1])}
    for k in ("TVCAST_GSTRUN", "TVCAST_FIXED_RATE"): env.pop(k, None)
    adaptive = getattr(a, "adaptive", False)   # --kbps becomes the ceiling
    if adaptive or getattr(a, "encoder", "cpu") == "gpu":   # with the GPU, gstrun.py also waits for each picture to be ready
        env["TVCAST_GSTRUN"] = str(AIRPLAY_BIN.parent / "gstrun.py")
        if not adaptive: env["TVCAST_FIXED_RATE"] = "1"
    p = spawn(cmd, pass_fds=[fd], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
              start_new_session=True)  # own group, so its gst-launch child dies with it

    def ask_pin():
        print(tr("The TV asks for a PIN/code (shown on its screen)."), flush=True)
        try:
            pin = input("PIN: ") if sys.stdin.isatty() else (print("@@PIN", flush=True), sys.stdin.readline())[1]
        except (EOFError, OSError): pin = ""
        pin = pin.strip()
        try: p.stdin.write((pin + "\n").encode()); p.stdin.flush()
        except OSError: return
        if not pin: p.send_signal(signal.SIGINT)  # canceled

    def pump():
        buf = bytearray(); asked = False
        while True:
            try: ch = p.stdout.read1(4096)
            except (OSError, ValueError): return
            if not ch: return
            for c in ch:
                if c in (10, 13):
                    line = buf.decode("utf-8", "replace").strip(); buf.clear(); asked = False
                    if "[NET]" in line:   # without an answer from the TV, the goodbye of doubletake may wait forever
                        t = threading.Timer(3, p.kill); t.daemon = True; t.start()
                    if line and (adaptive or "[ABR]" not in line):
                        try: print("@@NOSOUND\n" * (NO_SOUND in line) + airplay_line(line)[-200:], flush=True)
                        except OSError: pass
                else:
                    buf.append(c)
                    if len(buf) > 512: del buf[:256]
                    if not asked and any(k in buf for k in PIN_PROMPTS) and buf.rstrip().endswith(b":"):
                        asked = True; buf.clear()
                        threading.Thread(target=ask_pin, daemon=True).start()
    rc = None
    try:
        threading.Thread(target=pump, daemon=True).start()
        time.sleep(1.5)
        if p.poll() is not None:
            print(tr("error: {name} ended right after starting (code {code})", name="doubletake", code=p.returncode), flush=True); rc = 1
        else:
            print("@@STARTED\n" + tr("Casting over AirPlay   (Ctrl+C to stop)"), flush=True)
            p.wait()
            print(tr("warning: AirPlay ended by itself (code {code})", code=p.returncode), flush=True)
            rc = 1 if p.returncode < 0 else p.returncode
    except KeyboardInterrupt:
        rc = 0
    finally:
        for sg in (signal.SIGINT, signal.SIGTERM): signal.signal(sg, signal.SIG_IGN)  # nothing interrupts the cleanup
        if p.poll() is None:
            p.send_signal(signal.SIGINT)  # clean end, with a TEARDOWN on the TV
            try: p.wait(5)
            except subprocess.TimeoutExpired: pass
        try: os.killpg(p.pid, signal.SIGKILL)  # what is left of the group
        except ProcessLookupError: pass
        try: p.wait(2)
        except subprocess.TimeoutExpired: pass
    return rc


# ---------- pipeline ----------
def spawn(cmd, **kw):
    """Child that dies with its parent, so no orphan competes for the GPU, and leaves no core dump:
    the iHD driver on Broadwell corrupts the memory when it destroys the encoder context."""
    pre = ["setpriv", "--pdeathsig", "KILL", "prlimit", "--core=0", "--"]
    return subprocess.Popen(pre + cmd, **kw)


def have(el):
    return subprocess.run(["gst-inspect-1.0", el], capture_output=True).returncode == 0


def default_sink():
    try: return subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=3).stdout.strip() or None
    except Exception: return None


def start_gst(node, fd, audio, fps, kbps, width, size, rtc=False, encoder="cpu"):
    width = min(width, size[0]) // 2 * 2
    height = round(width * size[1] / size[0] / 2) * 2
    prof = "constrained-baseline" if rtc else "main"
    src = f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=100 ! "
    src += "queue max-size-buffers=2 leaky=downstream ! "
    if encoder == "gpu" and have("vah264enc") and have("vapostproc"):
        # Measured on VA-API: ref-frames=1 lowers the encoder delay from about 134 ms to 36 ms.
        # WebRTC goes without videorate: the source already gives about 60 fps and the encoder delay is about 2 frames.
        if not rtc: src += f"videorate ! video/x-raw(ANY),framerate={fps}/1 ! "
        # Colors and size on the CPU: with a busy GPU, vapostproc could hang forever in the iHD driver.
        enc = (f"videoconvert n-threads=2 ! videoscale ! video/x-raw,format=NV12,width={width},"
               f"height={height},pixel-aspect-ratio=1/1 ! vah264enc name=venc bitrate={kbps} rate-control=cbr b-frames=0 ref-frames=1 "
               f"key-int-max={fps} target-usage=7 cpb-size={int(kbps*0.3)} ! video/x-h264,profile={prof}")
        mode = tr("GPU (VA-API, saves power)")
    else:
        # x264 ultrafast with zerolatency: about 10 ms from capture to output, measured, without touching the GPU.
        src += f"videorate drop-only=true ! video/x-raw(ANY),framerate=0/1,max-framerate={fps}/1 ! "
        enc = (f"videoconvert ! videoscale ! video/x-raw,width={width},height={height} ! "
               f"x264enc name=venc tune=zerolatency speed-preset=ultrafast bitrate={kbps} vbv-buf-capacity=300 "
               f"key-int-max={fps} bframes=0 threads=2 sliced-threads=true ! video/x-h264,profile={prof}")
        mode = tr("CPU (x264, low latency)")
    print(tr("Encoder: {mode}", mode=mode))
    if rtc:  # RTP with H.264 and Opus over local UDP, to the WebRTC sender in Go
        pipe = (src + enc + " ! h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au"
                " ! rtph264pay config-interval=-1 pt=96 mtu=1200 aggregate-mode=zero-latency"
                " ! udpsink host=127.0.0.1 port=5004 sync=false")
        if audio:
            print(tr("Audio: {name}", name=audio))
            pipe += (f" pipewiresrc target-object={audio} stream-properties=props,stream.capture.sink=true"
                     " do-timestamp=true ! audio/x-raw,rate=48000,channels=2 ! audioconvert ! am."
                     " audiotestsrc wave=silence is-live=true ! audio/x-raw,rate=48000,channels=2 ! am."
                     " audiomixer name=am ! audioconvert ! audioresample ! opusenc bitrate=128000 frame-size=10"
                     " ! rtpopuspay pt=111 ! udpsink host=127.0.0.1 port=5006 sync=false")
        # gstrun.py accepts the keyframe requests that come from the sender
        return spawn([sys.executable, str(Path(__file__).parent / "gstrun.py"), "5008", pipe], pass_fds=[fd])
    pipe = (src + enc + " ! h264parse config-interval=-1 ! queue ! mux. "
            "mp4mux name=mux fragment-duration=50 streamable=true ! fdsink fd=1")
    if audio:
        print(tr("Audio: {name}", name=audio))
        pipe += (f" pipewiresrc target-object={audio} stream-properties=props,stream.capture.sink=true"
                 " do-timestamp=true ! audio/x-raw,rate=48000,channels=2 ! audioconvert ! am."
                 " audiotestsrc wave=silence is-live=true ! audio/x-raw,rate=48000,channels=2 ! am."
                 " audiomixer name=am ! audioconvert ! audioresample ! avenc_aac bitrate=128000"
                 " ! aacparse ! queue ! mux.")
    if "vah264enc" in pipe:   # gstrun.py waits for each picture to be ready, and ends if its standard input closes
        return spawn([sys.executable, "-I", str(AIRPLAY_BIN.parent / "gstrun.py")] + pipe.split(), pass_fds=[fd],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    return spawn(["gst-launch-1.0", "-q"] + pipe.split(), pass_fds=[fd],
                 stdout=subprocess.PIPE, bufsize=0)


PAGE = """<!doctype html><meta charset=utf-8>
<style>html,body{margin:0;height:100%;overflow:hidden;background:#000}
video{display:block;width:100vw;height:100vh;object-fit:contain}
#m{position:fixed;left:8px;top:8px;color:#888;font:20px sans-serif}</style>
<video autoplay></video><div id=m></div>
<script>
var L=@TEXTS@,v=document.querySelector('video'),m=document.getElementById('m');
function go(){
 var ms=new MediaSource;v.src=URL.createObjectURL(ms);
 ms.addEventListener('sourceopen',function(){
  var sb=ms.addSourceBuffer('video/mp4; codecs="avc1.4d0028,mp4a.40.2"'),q=[],busy=0;sb.mode='sequence';
  function pump(){if(busy||!q.length||sb.updating)return;busy=1;sb.appendBuffer(q.shift())}
  sb.addEventListener('updateend',function(){busy=0;
   var b=sb.buffered;if(b.length){var e=b.end(b.length-1);
    var l=e-v.currentTime;
    if(l>1.2)v.currentTime=e-0.2;else v.playbackRate=l>0.5?1.05:l<0.1?0.96:1;
    if(b.start(0)<v.currentTime-3&&!sb.updating){busy=1;try{sb.remove(0,v.currentTime-2)}catch(x){busy=0}}}
   pump()});
  fetch('stream').then(function(r){var d=r.body.getReader();
   (function rd(){d.read().then(function(x){if(x.done)throw 0;q.push(x.value);pump();rd()})})()})
  .catch(function(){m.textContent=L.again;setTimeout(function(){location.reload()},2000)});
  var p=v.play();if(p)p.catch(function(){v.muted=true;v.play();m.textContent=L.muted})})}
document.onkeydown=document.onclick=function(){v.muted=false;m.textContent=''};
if(window.MediaSource)go();else m.textContent=L.mse;
</script>""".replace("@TEXTS@", json.dumps({"again": tr("reconnecting..."), "muted": tr("Sound is off: press OK on the remote"), "mse": tr("MSE not supported")})).encode()


class L(list):
    __hash__ = object.__hash__


class Hub:
    """Hands the fMP4 of gst to the clients and keeps the init part, ftyp and moov."""
    def __init__(self): self.init = b""; self.clients = set(); self.lock = threading.Lock()

    def run(self, f):
        buf = b""; hdr = []
        while True:
            c = f.read(65536)
            if not c: break
            buf += c
            while len(buf) >= 8:
                n = struct.unpack(">I", buf[:4])[0]
                if len(buf) < n: break
                box, buf = buf[:n], buf[n:]
                t = box[4:8]
                if t in (b"ftyp", b"moov"): self.init += box; continue
                hdr.append(box)
                if t == b"mdat":  # moof and mdat make a whole fragment
                    frag = b"".join(hdr); hdr = []
                    with self.lock:
                        for q in self.clients:
                            if q is not None and len(q) < 60: q.append(frag)


def make_handler(hub, key, audio=True):
    """Serves the page and the stream only under the random key that goes in the address opened on the TV."""
    page = PAGE if audio else PAGE.replace(b",mp4a.40.2", b"")
    class H(http.server.BaseHTTPRequestHandler):
        disable_nagle_algorithm = True
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path not in (f"/{key}/", f"/{key}/stream"): self.send_error(404); return
            if self.path.endswith("/stream"):
                self.send_response(200); self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store"); self.end_headers()
                q = L()
                try:
                    while not hub.init: time.sleep(0.05)
                    self.wfile.write(hub.init)
                    with hub.lock: hub.clients.add(q)
                    while True:
                        if q: self.wfile.write(q.pop(0))
                        else: time.sleep(0.005)
                except OSError: pass
                finally:
                    with hub.lock: hub.clients.discard(q)
            else:
                self.send_response(200); self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(page))); self.end_headers()
                self.wfile.write(page)
    return H


def main():
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    a = argparse.ArgumentParser(description=tr("""tvcast - mirrors the screen (Wayland/KDE) on an LG webOS TV. Only stdlib + gst + dbus.

Usage: ./tvcast.py [TV_IP] [--virtual 1920x1080] [--tv volume 20|mute|hdmi 1|off]
       ./tvcast.py [TV_IP] [--fps 30] [--kbps 6000] [--scale 1920]
Flow: ScreenCast portal -> PipeWire -> GStreamer(x264) -> HLS in /dev/shm -> HTTP
      -> the TV opens the browser at the URL (through SSAP, ws :3000).
"""), formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("ip", nargs="?"); a.add_argument("--fps", type=int, default=30)
    a.add_argument("--kbps", type=int, default=6000); a.add_argument("--scale", type=int, default=1920)
    a.add_argument("--adaptive", action="store_true", help=tr("AirPlay: lowers the bitrate when sending falls behind and goes back up to --kbps"))
    a.add_argument("--window", action="store_true", help=tr("casts a single window (you choose it in the KDE dialog), for example the browser with the video"))
    a.add_argument("--virtual", metavar=tr("WxH"), help=tr("creates a virtual monitor, e.g. 1920x1080 (extend the desktop to the TV)"))
    a.add_argument("--tv", nargs="+", metavar="CMD", help=tr("controls the TV: volume N|up|down, mute [on|off], hdmi N, off"))
    a.add_argument("--rtc", action="store_true", help=tr("casts over WebRTC (sender in Go, less delay, with audio)"))
    a.add_argument("--encoder", choices=["cpu", "gpu"], default="gpu", help=tr("cpu: x264, less delay (~10 ms); gpu: VA-API, less CPU (~36 ms)"))
    a.add_argument("--split-av", action="store_true", help=tr("WebRTC: audio and video in separate sync groups (tests whether the video was held by the audio buffer)"))
    a.add_argument("--airplay", action="store_true", help=tr("mirrors over AirPlay 2 (doubletake): very low delay, needs Wi-Fi; experimental audio"))
    a.add_argument("--airplay-ip", help=tr("IP of the AirPlay receiver (default: found by mDNS)"))
    a.add_argument("--airplay-pair", action="store_true", help=tr("forces a new pairing (the TV shows a PIN)"))
    a.add_argument("--no-audio", action="store_true", help=tr("do not cast the system sound"))
    a.add_argument("--port", type=int, default=8765)
    a = a.parse_args()

    ip = a.ip or load_cfg().get("ip") or WebOS.find()
    if not ip: sys.exit(tr("TV not found; give its IP: ./tvcast.py 192.168.x.x"))
    save_cfg(ip=ip)
    if a.tv: return tv_cmd(ip, a.tv)
    me = my_ip(ip)
    print(tr("TV: {ip}   notebook: {me}", ip=ip, me=me), flush=True)

    virt = tuple(int(x) for x in a.virtual.lower().split("x")) if a.virtual else None
    ap_target = airplay_target(a) if a.airplay else None
    node, fd, size = portal_screencast(virt, a.window)
    if virt: size = virt              # the portal tells the size from before the mode change
    if a.window and a.airplay:        # fixed output at the first size, up to 1080p. doubletake scales each frame when the window changes
        f = min(1.0, 1920 / size[0], 1080 / size[1])
        size = (int(size[0] * f) // 2 * 2, int(size[1] * f) // 2 * 2); os.environ["TVCAST_PW_FIT"] = "1"
    if a.airplay:
        sys.exit(run_airplay(a, ap_target, node, fd, size) or 0)
    key = secrets.token_urlsafe(16); sink = None if a.no_audio else default_sink()
    if a.rtc:
        exe = Path(__file__).resolve().parent.parent / "rtc" / "tvcast-rtc"
        if not exe.exists(): sys.exit(tr("build it first: (cd rtc && go build -trimpath -ldflags='-s -w' -o tvcast-rtc .)"))
        port = 8766
        g = start_gst(node, fd, sink, a.fps, a.kbps, a.scale, size, rtc=True, encoder=a.encoder)
        srv = spawn([str(exe), "-ip", me, "-port", str(port), "-ctl", "0" if os.environ.get("TVCAST_NOKEY") else "5008"] + (["-split"] if a.split_av else []), env={**os.environ, "TVCAST_KEY": key})
        url = f"http://{me}:{port}/"
    else:
        hub = Hub()
        srv = http.server.ThreadingHTTPServer(("", a.port), make_handler(hub, key, bool(sink)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        g = start_gst(node, fd, sink, a.fps, a.kbps, a.scale, size, encoder=a.encoder)
        threading.Thread(target=hub.run, args=(g.stdout,), daemon=True).start()
        url = f"http://{me}:{a.port}/"
    time.sleep(1.5)
    for name, p in (("gst-launch", g), (tr("sender"), srv if a.rtc else None)):
        if p is not None and p.poll() is not None:
            g.kill(); sys.exit(tr("error: {name} ended right after starting (code {code})", name=name, code=p.returncode))
    rc = 0
    try:
        open_on_tv(ip, url + key + "/")
        print("@@STARTED\n" + tr("Casting → {url}   (Ctrl+C to stop)", url=url), flush=True)
        rc = g.wait()
        print(tr("warning: the pipeline ended by itself (code {code})", code=g.returncode), flush=True)
    except KeyboardInterrupt: pass
    finally:
        g.kill()  # SIGKILL: destroying the VA context crashes in the iHD driver
        srv.kill() if a.rtc else srv.shutdown()
    sys.exit(1 if rc else 0)


if __name__ == "__main__":
    main()
