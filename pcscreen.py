"""The TV as a screen of this computer, over HDMI: which input of the TV it uses and which screen has the taskbar."""
import json, re, subprocess
from pathlib import Path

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
    if not re.fullmatch(r"[\w-]{1,40}", name or ""): return False
    try: return subprocess.run(["kscreen-doctor", f"output.{name}.priority.1"], capture_output=True, timeout=8).returncode == 0
    except (OSError, subprocess.SubprocessError): return False
