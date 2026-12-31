"""The TV as a screen of this computer, over HDMI: which input of the TV it uses and which screen has the taskbar."""
import json, math, re, subprocess, threading, time
from pathlib import Path

from i18n import tr

DRM = Path("/sys/class/drm")


def edid_info(b):
    """Name of the screen, number of the HDMI input of the TV and whether a receiver is in between, from the EDID. The number is 0 if unknown.
    Each input of the TV sends an EDID with its CEC address: 1.0.0.0 on HDMI 1, 2.0.0.0 on HDMI 2, and 1.x.0.0 with a receiver in between."""
    if len(b) < 128 or b[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00": return "", 0, False
    name = ""
    for i in range(54, 126, 18):
        if b[i:i + 5] == b"\x00\x00\x00\xfc\x00": name = b[i + 5:i + 18].split(b"\n")[0].decode("latin-1").strip()
    for o in range(128, len(b) - 127, 128):
        e = b[o:o + 128]
        if e[0] != 2: continue
        i, end = 4, min(e[2], 127)
        while i < end:
            n, tag = e[i] & 31, e[i] >> 5; d = e[i + 1:i + 1 + n]
            if tag == 3 and len(d) >= 5 and d[:3] == b"\x03\x0c\x00": return name, d[3] >> 4, bool(d[3] & 15)
            i += n + 1
    return name, 0, False


def tv_port(drm=DRM):
    """Video output in KDE and number of the input of the TV, or None without the cable."""
    out = []
    for d in sorted(drm.glob("card*-HDMI-A-*")) + sorted(drm.glob("card*-DP-*")):
        try:
            if (d / "status").read_text().strip() != "connected": continue
            name, n, avr = edid_info((d / "edid").read_bytes())
        except OSError: continue
        if n and ("TV" in name.upper() or avr): out.append((avr, d.name.split("-", 1)[1], n))      # an ordinary monitor also sends a number
    return min(out)[1:] if out else None


def _outputs():
    try: return {o["name"]: o for o in json.loads(subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True, timeout=8).stdout)["outputs"]}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError): return {}


def primary():
    return next((n for n, o in _outputs().items() if o.get("enabled") and o.get("priority") == 1), "")


def enabled(name): return bool(_outputs().get(name, {}).get("enabled"))


def set_primary(name):
    """Moves the taskbar to the screen `name`. Only the order of the screens changes, not their resolution or position."""
    if not re.fullmatch(r"[\w-]{1,40}", name or "") or not enabled(name): return False
    try: return subprocess.run(["kscreen-doctor", f"output.{name}.priority.1"], capture_output=True, timeout=8).returncode == 0
    except (OSError, subprocess.SubprocessError): return False


SIDES = ("left", "right", "above", "below"); SCALES = {"small": 1.0, "normal": 1.35, "large": 1.75}
CHOICES = {"use": ("both", "same", "tv", "pc"), "side": SIDES, "main": ("tv", "pc"), "size": tuple(SCALES)}


def area(o):
    """Place that an output takes on the desktop: left, top, width and height."""
    m = next((m["size"] for m in o.get("modes", []) if m["id"] == o.get("currentModeId")), None) or o["size"]; w, h = m["width"], m["height"]; s = o.get("scale") or 1
    if o.get("rotation") in (2, 8, 32, 128): w, h = h, w
    return o["pos"]["x"], o["pos"]["y"], math.ceil(w / s - .001), math.ceil(h / s - .001)


def other(outs, tv):
    """The screen of the computer: the built-in one, or the first monitor."""
    return min((n for n, o in outs.items() if n != tv and o.get("connected") and not n.startswith("Virtual-")), key=lambda n: (not re.match("eDP|LVDS|DSI", n), not outs[n].get("enabled"), n), default="")


def around(rects):
    """The smallest area that has all of them."""
    x, y = min(r[0] for r in rects), min(r[1] for r in rects); return x, y, max(r[0] + r[2] for r in rects) - x, max(r[1] + r[3] for r in rects) - y


def scale_of(o, size):
    """The sizes are for 1080 lines. A TV with more lines needs more to show the same."""
    return max(1.0, round(SCALES[size] * (area({**o, "scale": 1, "rotation": 1})[3] / 1080) * 120) / 120)


def layout(outs, tv):
    """How the screens are, in the terms of CHOICES. Empty text for what matches none of the choices."""
    t = outs[tv]; pc = other(outs, tv); on = [n for n, o in outs.items() if n != tv and o.get("enabled") and not n.startswith("Virtual-")]
    d = {"use": "both" if t.get("enabled") and on else "tv" if t.get("enabled") else "pc", "side": "", "main": "", "size": "", "pc": bool(pc), "rects": {}}
    if t.get("enabled") and not t.get("replicationSource"): d["size"] = next((k for k in SCALES if abs(scale_of(t, k) - (t.get("scale") or 1)) < .02), "")
    if any(o.get("replicationSource") for o in outs.values() if o.get("enabled")): return {**d, "use": "same"}
    if d["use"] == "both":
        a = area(t); b = around([area(outs[n]) for n in on]); gap = {"left": b[0] - a[0] - a[2], "right": a[0] - b[0] - b[2], "above": b[1] - a[1] - a[3], "below": a[1] - b[1] - b[3]}
        d["side"] = max(gap, key=gap.get); d["side"] = d["side"] if gap[d["side"]] >= -2 else ""; d["main"] = "tv" if t.get("priority") == 1 else "pc"; d["rects"] = {"tv": a, "pc": b}
    return d


def plan(outs, tv, use, side, main, size, back=()):
    """The settings for kscreen-doctor. Empty `side` and `size` keep what there is, and `back` are the screens to turn on again when only the TV is on."""
    t = outs[tv]; pc = other(outs, tv); on = [n for n, o in outs.items() if n != tv and o.get("enabled") and not n.startswith("Virtual-")]; s = scale_of(t, size) if size else t.get("scale") or 1; out = [f"{n}.mirror.none" for n, o in outs.items() if o.get("replicationSource")]
    if use == "tv": return [*out, f"{tv}.enable", f"{tv}.scale.{s:g}", f"{tv}.position.0,0", f"{tv}.priority.1", *(f"{n}.disable" for n in on)]
    if not on: on = [n for n in back if n in outs] or [pc]; out += [f"{n}.enable" for n in on]
    if use == "same": return [x for x in out if x.split(".")[0] not in on or not x.endswith("none")] + [f"{tv}.enable", f"{tv}.scale.{s:g}", f"{tv}.priority.1", *(f"{n}.mirror.{tv}" for n in on)]          # the computer copies the TV: the other way is less sharp on it
    if use == "pc":
        x, y, *_ = around([area(outs[n]) for n in on]); best = min(on, key=lambda n: outs[n].get("priority") or 99)
        return [*out, *(f"{n}.position.{outs[n]['pos']['x'] - x},{outs[n]['pos']['y'] - y}" for n in on), f"{best}.priority.1", f"{tv}.disable"]
    bx, by, bw, bh = around([area(outs[n]) for n in on]); _, _, w, h = area({**t, "scale": s})
    at = {"left": (bx - w, by + bh - h), "right": (bx + bw, by + bh - h), "above": (bx + (bw - w) // 2, by - h), "below": (bx + (bw - w) // 2, by + bh)}[side or "left"]        # the lower edges together, as they usually are on the furniture
    zx, zy = min(at[0], bx), min(at[1], by)
    out += [f"{tv}.enable", f"{tv}.scale.{s:g}", f"{tv}.position.{at[0] - zx},{at[1] - zy}", *(f"{n}.position.{outs[n]['pos']['x'] - zx},{outs[n]['pos']['y'] - zy}" for n in on)]
    return out + [f"{tv if main == 'tv' else pc if pc in on else on[0]}.priority.1"]


def restore(outs, now):
    """The settings that bring back the screens as they were in `outs`, from how they are in `now`."""
    on = sorted((n for n, o in outs.items() if o.get("enabled")), key=lambda n: outs[n].get("priority") or 99)
    ids = {o.get("id"): n for n, o in outs.items()}
    return [f"{n}.mirror.none" for n in outs if now.get(n, {}).get("replicationSource") and not outs[n].get("replicationSource")] + [f"{n}.mirror.{ids[outs[n]['replicationSource']]}" for n in on if outs[n].get("replicationSource") in ids] + [x for n in on for x in (f"{n}.enable", f"{n}.scale.{outs[n].get('scale') or 1:g}", f"{n}.position.{outs[n]['pos']['x']},{outs[n]['pos']['y']}")] + [f"{n}.priority.{i}" for i, n in enumerate(on, 1)] + [f"{n}.disable" for n, o in outs.items() if o.get("connected") and not o.get("enabled")]


def apply(args):
    try: return subprocess.run(["kscreen-doctor", *("output." + a for a in args)], capture_output=True, timeout=12).returncode == 0
    except (OSError, subprocess.SubprocessError): return False


class Screens:
    """Changes how the screens are used, and goes back by itself if nobody confirms: the change may leave the person without a picture."""
    HOLD = 15; AGAIN = 3
    def __init__(self, tv, kodi_open, changed, lock):
        """`tv` gives the video output of the TV, or an empty text. `lock` is held while the screens change. `changed` is told if the screens no longer have the same picture."""
        self.tv, self.kodi_open, self.changed, self.lock = tv, kodi_open, changed, lock; self.before = None; self.until = 0.0; self.timer = None; self.side = "left"; self.last = "pc"; self.back = {}

    def _note(self, d): self.side = d["side"] or self.side; self.last = d["main"] or self.last

    def state(self):
        tv = self.tv(); outs = _outputs() if tv else {}
        if tv not in outs: return {"ok": True, "tv": False, "left": 0}
        d = layout(outs, tv); self._note(d)
        return {"ok": True, "tv": True, "left": max(1, round(self.until - time.monotonic())) if self.before else 0, "kodi": bool(self.kodi_open()), **d}

    def set(self, what, value):
        if value not in CHOICES.get(what, ()): return {"ok": False, "error": tr("invalid request")}
        if not self.lock.acquire(timeout=6): return {"ok": False, "error": tr("The TV is still switching screens")}
        try:
            tv = self.tv(); outs = _outputs() if tv else {}
            if tv not in outs: return {"ok": False, "error": tr("Connect the computer to the TV with the HDMI cable")}
            now = layout(outs, tv); self._note(now)
            if what == "use" and value != "tv" and not now["pc"]: return {"ok": False, "error": tr("The TV is the only screen of the computer")}
            if what == "use" and value == "tv" and self.kodi_open(): return {"ok": False, "error": tr("Close Kodi first: it needs the screen of the computer")}
            paired = outs[tv].get("replicationSource") or any(o.get("enabled") and o.get("replicationSource") == outs[tv]["id"] for o in outs.values())          # two monitors may copy each other without the TV
            if what == "size" and (now["use"] == "pc" or now["use"] == "same" and not paired) or what in ("side", "main") and now["use"] != "both": return {"ok": False, "error": tr("Use both screens first")}
            done = lambda o: not o[tv].get("replicationSource") and abs(scale_of(o[tv], value) - (o[tv].get("scale") or 1)) < .02 if what == "size" else layout(o, tv)[what] == value         # two sizes may be the same on a small TV
            if done(outs): return self.state()
            if what == "use" and value == "tv": self.back = {n: o["pos"] for n, o in outs.items() if n != tv and o.get("enabled") and not n.startswith("Virtual-")}
            elif now["use"] == "tv": outs = {n: {**o, "pos": self.back.get(n, o["pos"])} for n, o in outs.items()}
            want = {**now, "side": self.side, "main": self.last, what: value}; self._stop(); before = self.before or outs
            if not apply(plan(outs, tv, want["use"], want["side"], want["main"], value if what == "size" else "", self.back)) or (new := _outputs()) and tv in new and not done(new):
                apply(restore(before, _outputs())); self.before = None; return {"ok": False, "error": tr("The system did not accept this change")}
            self.before = before; self.until = time.monotonic() + self.HOLD; self._wait(self.HOLD)
        finally: self.lock.release()
        self.changed(now["use"] == "same" and what == "use"); return self.state()

    def main_is(self, name):
        """The TV started or stopped showing the computer, which moves the main screen: going back to how it was keeps that. Called with the lock held."""
        self.last = "tv" if name == self.tv() else "pc"; b = self.before
        if b and name in b: b[name]["priority"] = min(o.get("priority") or 99 for o in b.values()) / 2

    def _wait(self, s): self.timer = t = threading.Timer(s, lambda: self.undo(t)); t.daemon = True; t.start()

    def _stop(self):
        if self.timer: self.timer.cancel()
        self.timer = None

    def keep(self):
        with self.lock: self._stop(); self.before = None
        self.changed(False); return self.state()

    def undo(self, timer=None):
        with self.lock:
            if timer and timer is not self.timer: return            # confirmed or changed again while this one waited
            self._stop(); b = self.before; tv = self.tv() if b else ""; outs = _outputs() if tv else {}
            if b and tv not in outs: self._wait(self.AGAIN); return self.state()          # without the TV the system uses another arrangement, and this one would come back with it
            apart = bool(b) and layout(outs, tv)["use"] == "same"
            if b: apply(restore({n: o for n, o in b.items() if n in outs}, outs)); self.before = None
        self.changed(apart); return self.state()
