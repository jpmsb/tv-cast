"""AirPlay receiver of the PC: iPhone, iPad and Mac can mirror the screen and play audio and YouTube videos on this computer.
Uses UxPlay, a separate program: first airplay-rx/uxplay, built here, then the one in PATH."""
import os, re, shutil, signal, socket, subprocess, threading, time
from pathlib import Path
from i18n import tr

HERE = Path(__file__).resolve().parent.parent
PORT = 7100
LOCAL_BIN = HERE / "airplay-rx" / "uxplay"
REGISTER = Path.home() / ".config" / "tvcast-uxplay.register"


def find_bin():
    if LOCAL_BIN.exists() and os.access(LOCAL_BIN, os.X_OK): return str(LOCAL_BIN)
    return shutil.which("uxplay")


def free(port, n):
    """Whether `n` ports in a row are free, in TCP and in UDP."""
    try:
        for p in range(port, port + n):
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                with socket.socket(socket.AF_INET, kind) as s:
                    if kind == socket.SOCK_STREAM: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)          # connections just closed do not count
                    s.bind(("", p))
        return True
    except OSError: return False


def audio_sinks():
    """Audio outputs of PipeWire or PulseAudio, as pairs of technical name and description."""
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sinks"], capture_output=True, text=True, timeout=4).stdout
        import json
        return [(s["name"], s["description"] if s.get("description") not in (None, "", "(null)") else s["name"]) for s in json.loads(out)]
    except Exception: return []


DEFAULTS = {"on": False, "name": "TV Cast (PC)", "pin": "", "fs": False, "audio": "", "video": True, "reg": False, "nohold": False,
            "fps": 30, "taper": False}


def clean(o):
    """Validates the options of the config file. Nothing becomes an argument without a check."""
    o = {**DEFAULTS, **(o if isinstance(o, dict) else {})}
    name = re.sub(r"[^\w .()-]", "", str(o["name"]))[:40].strip() or DEFAULTS["name"]
    pin = str(o["pin"]) if re.fullmatch(r"\d{4}", str(o["pin"])) else ""
    audio = str(o["audio"]) if re.fullmatch(r"[\w.\-:+]{1,160}", str(o["audio"])) or o["audio"] in ("", "0") else ""
    return {"on": bool(o["on"]), "name": name, "pin": pin, "fs": bool(o["fs"]), "audio": audio, "video": bool(o["video"]),
            "reg": bool(o["reg"]), "nohold": bool(o["nohold"]), "fps": 60 if o["fps"] == 60 else 30, "taper": bool(o["taper"])}


def build_cmd(binary, o):
    o = clean(o)
    cmd = [binary, "-n", o["name"], "-nh", "-d", "1", "-fps", str(o["fps"])]
    if free(PORT, 3): cmd += ["-p", str(PORT)]              # known ports, for those who use a firewall
    if o["pin"]: cmd += ["-pin", o["pin"]]                  # fixed PIN of 4 digits
    if o["reg"]: REGISTER.parent.mkdir(parents=True, exist_ok=True); cmd += ["-reg", str(REGISTER)]     # paired devices do not need the PIN again
    if o["fs"]: cmd.append("-fs")
    if o["nohold"]: cmd.append("-nohold")                   # a new device takes the place of the connected one
    if o["taper"]: cmd.append("-taper")
    if not o["video"]: cmd += ["-vs", "0"]
    if o["audio"] == "0": cmd += ["-as", "0"]
    elif o["audio"]: cmd += ["-as", f"pulsesink device={o['audio']}"]
    return cmd


class AirReceiver:
    """Turns UxPlay on and off and follows what it tells, such as who connected and errors. Restarts it after a crash, up to 3 times in 2 min."""
    def __init__(self, on_change=lambda: None):
        self.on_change = on_change; self.proc = None; self.lock = threading.Lock(); self.work = threading.Lock(); self.asked = 0; self.opts = None; self.crashes = []
        self.st = {"running": False, "clients": 0, "device": "", "model": "", "error": "", "last": ""}

    def available(self): return find_bin() is not None

    def state(self):
        with self.lock: return dict(self.st)

    def _set(self, **kw):
        with self.lock:
            tell = "running" in kw or any(self.st[k] != v for k, v in kw.items() if k != "last")       # a start or stop always tells, since the options may be new
            self.st.update(kw)
        if not tell: return
        try: self.on_change()
        except Exception: pass

    def _ask(self, job, wait=False):
        """Requests run one at a time, away from the interface. Only the newest one counts."""
        with self.lock: self.asked += 1; n = self.asked
        if wait: self._run(n, job)
        else: threading.Thread(target=self._run, args=(n, job), daemon=True).start()

    def _run(self, n, job):
        with self.work:
            if n == self.asked: job()

    def _start(self):
        b = find_bin()
        if not b: self._set(error=tr("UxPlay is not installed (see airplay-rx/README.md).")); return False
        if self.proc and self.proc.poll() is None: return True
        o = self.opts or clean({})
        if o["audio"] not in ("", "0") and o["audio"] not in [n for n, _ in audio_sinks()]: o = {**o, "audio": ""}      # chosen output is away
        try:
            self.proc = subprocess.Popen(build_cmd(b, o), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1,
                                         start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
        except OSError as e:
            self._set(error=tr("Could not start UxPlay: {error}", error=e)); return False
        self._set(running=True, clients=0, device="", model="", error="", last="")
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return True

    def _read(self, p):
        for line in p.stdout:
            line = line.rstrip()
            if not line.strip(): continue
            m = re.search(r"connection request from (.+?) \((.*?)\) with deviceID", line)
            if m: self._set(device=m.group(1)[:60], model=m.group(2)[:40])
            m = re.search(r"Open connections: (\d+)", line)
            if m:
                n = int(m.group(1)); self._set(clients=n, **({} if n else {"device": "", "model": ""}))
            if re.search(r"DENIED|blocked client", line): self._set(error=tr("A device was refused (blocked or not on the list)."))
            if re.search(r"ERROR|lost connection with client", line): self._set(error=line.strip()[-160:])
            if re.search(r"^\s*\S*(?:Registered|registered new client)", line): self._set(error="")
            self._set(last=line.strip()[-160:])
        p.wait()
        with self.lock: mine, n = self.proc is p, self.asked
        if mine:
            self.proc = None
            self._set(running=False, clients=0, device="", model="")
            if p.returncode not in (0, -15, -2):
                now = time.time(); self.crashes = [t for t in self.crashes if now - t < 120] + [now]
                if len(self.crashes) <= 3:
                    self._set(error=tr("UxPlay crashed (code {code}); restarting…", code=p.returncode)); time.sleep(1.5); self._run(n, self._start)
                else: self._set(error=tr("UxPlay crashed several times (code {code}). Last message: {last}", code=p.returncode, last=self.st["last"]))

    def stop(self, wait=False): self._ask(self._stop, wait)

    def restart(self, opts=None, wait=False):
        if opts is not None: self.opts = clean(opts)
        def job(): self._stop(); self.crashes = []; self._start()
        self._ask(job, wait)

    def _stop(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            try: os.killpg(p.pid, signal.SIGTERM)
            except OSError: pass
            try: p.wait(4)
            except subprocess.TimeoutExpired:
                try: os.killpg(p.pid, signal.SIGKILL)
                except OSError: pass
        self._set(running=False, clients=0, device="", model="", error="")
