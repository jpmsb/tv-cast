"""Light log of the network while casting: one line per second with the Wi-Fi signal and the answers of the router and the TV.
It tells who stopped in a drop: with no answer from both it was the Wi-Fi or the router, and from the TV alone it was the TV or its cable."""
import os, re, shutil, subprocess, threading, time
from pathlib import Path

IW = shutil.which("iw") or "/usr/sbin/iw"
SLOW = 100          # ms, from here an answer is slow
MAX_BYTES = 3_000_000
RTT = re.compile(r"time=([\d.]+)")
FIELDS = {"signal": r"^\s*signal:\s+(-?\d+)", "beacon": r"beacon signal avg:\s+(-?\d+)", "tx": r"tx bitrate:\s+([\d.]+)",
          "rx": r"rx bitrate:\s+([\d.]+)", "retx": r"tx retries:\s+(\d+)", "failed": r"tx failed:\s+(\d+)"}


def route(ip):
    """Interface used to reach the TV and router of the default route."""
    env = {**os.environ, "LC_ALL": "C"}
    def run(*a):
        try: return subprocess.run(["ip", "-4", "route", *a], capture_output=True, text=True, timeout=3, env=env).stdout
        except (OSError, subprocess.SubprocessError): return ""
    dev = re.search(r"\bdev (\S+)", run("get", ip)); dev = dev[1] if dev else ""
    gw = re.search(r"^default via (\S+)", run("show", "default", *(["dev", dev] if dev else [])), re.M)
    return dev, gw[1] if gw else ""


def wifi(dev):
    try: t = subprocess.run([IW, "dev", dev, "station", "dump"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError): return {}
    return {k: float(m[1]) for k, rx in FIELDS.items() if (m := re.search(rx, t, re.M))}


class Pinger:
    """A continuous ping. take returns the longest delay since the last call, or None if nothing answered."""
    def __init__(self, host, spawn):
        self.got = []; self.lock = threading.Lock()
        self.p = spawn(["ping", "-n", "-i", "0.5", host], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       text=True, env={**os.environ, "LC_ALL": "C"})
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            m = RTT.search(line)
            if m:
                with self.lock: self.got.append(float(m[1]))

    def take(self):
        with self.lock: g, self.got = self.got, []
        return max(g) if g else None

    def stop(self): self.p.kill(); self.p.wait()


class NetLog:
    def __init__(self, ip, path, spawn=subprocess.Popen):
        self.ip, self.path, self.spawn = ip, Path(path), spawn
        self._end = threading.Event(); self.t = threading.Thread(target=self._run, daemon=True); self.t.start()

    def stop(self, wait=0):
        self._end.set()
        if wait: self.t.join(wait)

    def _run(self):
        pings = []
        try:
            dev, gw = route(self.ip); radio = os.path.isdir(f"/sys/class/net/{dev}/wireless") or os.path.exists(f"/sys/class/net/{dev}/phy80211")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists(): os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            with open(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(f"# {time.strftime('%F %T')} TV {self.ip}, router {gw or '?'}, {dev or '?'} ({'Wi-Fi' if radio else 'cable'}); '-' = no answer\n"
                        "# time     signal beacon    tx    rx  retx failed   router_ms  tv_ms\n")
                hosts = [h for h in (gw, self.ip) if h]
                pings = [Pinger(h, self.spawn) for h in hosts]; by = dict(zip(hosts, pings))
                self._loop(f, dev if radio else "", by.get(gw), by[self.ip])
        except Exception as e:      # the log must never disturb the cast
            try:
                with open(self.path, "a") as f: f.write(f"# log interrupted: {type(e).__name__}: {e}\n")
            except OSError: pass
        finally:
            for p in pings:
                try: p.stop()
                except Exception: pass

    def _loop(self, f, dev, gw, tv):
        n = both = only_tv = slow = 0; old = {}; sig = []
        nxt = time.monotonic() + 1.5
        while not self._end.wait(max(0.0, nxt - time.monotonic())):
            nxt = max(nxt + 1, time.monotonic() + 0.2)
            w = wifi(dev) if dev else {}
            g, t = gw.take() if gw else None, tv.take()
            d = {k: max(0, w[k] - old.get(k, w[k])) for k in ("retx", "failed") if k in w}; old = w or old
            c = lambda v, width, nd=0: ("-" if v is None else f"{v:.{nd}f}").rjust(width)
            mark = ""
            if t is None and g is None: both += 1; mark = "  <- no answer from router and TV" if gw else "  <- no answer from TV"
            elif t is None: only_tv += 1; mark = "  <- no answer from TV only"
            elif max(t, g or 0) >= SLOW: slow += 1; mark = "  <- slow"
            n += 1
            if "signal" in w: sig.append(w["signal"])
            if f.tell() < MAX_BYTES or mark:
                f.write(f"{time.strftime('%T')}  {c(w.get('signal'), 7)} {c(w.get('beacon'), 6)} {c(w.get('tx'), 5)} {c(w.get('rx'), 5)} "
                        f"{c(d.get('retx'), 5)} {c(d.get('failed'), 6)} {c(g, 11, 1)} {c(t, 6, 1)}{mark}\n"); f.flush()
        s = f"; signal from {min(sig):.0f} to {max(sig):.0f} dBm" if sig else ""
        f.write(f"# {time.strftime('%F %T')} end: {n} s; no answer from router and TV {both} s; TV only {only_tv} s; slow {slow} s{s}\n")
