"""Status of this computer for the phone: processor, memory, disk, network, temperature, battery and the busiest programs. Everything comes from /proc and /sys."""
import glob, os, socket, threading, time

CHIPS = ("coretemp", "k10temp", "zenpower", "cpu_thermal")      # sensors of the processor
HZ, PAGE = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f: return f.read().strip()
    except OSError: return ""


def _int(path):
    try: return int(_read(path))
    except ValueError: return None


def cpu_times():
    """(busy, total) of the whole processor and then of each core. The time of virtual machines is already part of the user time."""
    out = []
    for line in _read("/proc/stat").splitlines():
        if not line.startswith("cpu"): break
        v = [int(x) for x in line.split()[1:9]]; out.append((sum(v) - v[3] - v[4], sum(v)))
    return out


def programs():
    """{pid: (name, processor time, memory in bytes)}"""
    out = {}
    for d in os.listdir("/proc"):
        if not d.isdigit(): continue
        s = _read(f"/proc/{d}/stat"); a, b = s.find("("), s.rfind(")")
        if b < 0: continue
        f = s[b + 2:].split()
        try: out[int(d)] = (s[a + 1:b], int(f[11]) + int(f[12]), int(f[21]) * PAGE)
        except (IndexError, ValueError): pass
    return out


def memory():
    m = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        try: m[k] = int(v.split()[0]) * 1024
        except (IndexError, ValueError): pass
    t, s = m.get("MemTotal", 0), m.get("SwapTotal", 0)
    return {"used": t - m.get("MemAvailable", t), "total": t, "swap": s - m.get("SwapFree", s), "swap_total": s}


def traffic():
    """Bytes received and sent by the real network cards. Bridges, tunnels and virtual machines would count the same bytes twice."""
    rx = tx = 0
    for d in glob.glob("/sys/class/net/*/device"):
        s = os.path.join(os.path.dirname(d), "statistics"); rx += _int(s + "/rx_bytes") or 0; tx += _int(s + "/tx_bytes") or 0
    return rx, tx


def temperature():
    """Degrees of the processor, or None. Without a sensor of its own, a sensor labelled CPU does."""
    best = None
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        name = _read(h + "/name")
        for f in glob.glob(h + "/temp*_input"):
            v = _int(f)
            if v is None or not 0 < v < 150000: continue
            if name in CHIPS: best = max(best or 0, v)
            elif best is None and _read(f[:-5] + "label").upper() == "CPU": best = v
    return round(best / 1000) if best else None


def graphics():
    """Use of the graphics card where the driver tells it, otherwise its clock."""
    for c in sorted(glob.glob("/sys/class/drm/card[0-9]")):
        v = _int(c + "/device/gpu_busy_percent")
        if v is not None: return {"pct": v}
        now, top = _int(c + "/gt_act_freq_mhz"), _int(c + "/gt_max_freq_mhz")
        if now is not None and top: return {"mhz": now, "max": top}
    return None


def battery():
    """Only the battery of the computer: gamepads and mice also show up there, as a device."""
    for d in sorted(glob.glob("/sys/class/power_supply/*")):
        if _read(d + "/type") == "Battery" and _read(d + "/scope") != "Device":
            v = _int(d + "/capacity")
            if v is not None: return {"pct": v, "charging": _read(d + "/status") in ("Charging", "Full", "Not charging")}
    return None


def disks():
    out, seen = [], set()
    for p in ("/", os.path.expanduser("~")):
        try: s, dev = os.statvfs(p), os.stat(p).st_dev
        except OSError: continue
        k = (s.f_blocks, s.f_bfree)          # on Btrfs the same disk has several device numbers
        if dev in seen or k in seen or not s.f_blocks: continue
        seen |= {dev, k}; out.append({"path": p, "used": (s.f_blocks - s.f_bfree) * s.f_frsize, "total": (s.f_blocks - s.f_bfree + s.f_bavail) * s.f_frsize})
    return out


class Stats:
    """Rates need two readings. They are kept between requests, and one answer serves all the phones for a second."""
    def __init__(self): self.lock = threading.Lock(); self.last = None; self.out = None

    def _sample(self): return time.monotonic(), cpu_times(), traffic(), programs()

    def read(self):
        with self.lock:
            if self.out and time.monotonic() - self.last[0] < 1: return self.out
            if not self.last or time.monotonic() - self.last[0] > 10: self.last = self._sample(); time.sleep(0.4)
            (t0, c0, n0, p0), new = self.last, self._sample(); t1, c1, n1, p1 = self.last = new; dt = t1 - t0
            pct = [max(0, min(100, round(100 * (b[0] - a[0]) / (b[1] - a[1])))) if b[1] > a[1] else 0 for a, b in zip(c0, c1)] or [0]; cores = max(1, len(c1) - 1); sums = {}
            for pid, (name, ticks, mem) in p1.items():
                old = p0.get(pid); s = sums.setdefault(name, [0, 0]); s[0] += max(0, ticks - old[1]) if old and old[0] == name else 0; s[1] += mem
            top = [{"name": k, "cpu": round(100 * v[0] / HZ / dt / cores, 1), "mem": v[1]} for k, v in sorted(sums.items(), key=lambda x: (-x[1][0], -x[1][1]))[:6]]
            self.out = {"host": socket.gethostname(), "up": int(float((_read("/proc/uptime") or "0").split()[0])), "cpu": pct[0], "cores": pct[1:], "load": round(os.getloadavg()[0], 2), "temp": temperature(), "mem": memory(), "disks": disks(),
                        "net": [max(0, round((b - a) / dt)) for a, b in zip(n0, n1)], "gpu": graphics(), "bat": battery(), "top": top}
            return self.out
