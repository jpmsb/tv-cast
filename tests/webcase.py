"""Shared by the web tests: the real server with a fake app behind it."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import webui
webui.TLS_PORT = 18890       # not the ports of the app, which may be in use on this computer

STATE = {"state": "ok", "status": "Connected", "ip": "10.0.0.9", "pc_net": [], "volume": 9, "mute": False, "inputs": [{"id": "HDMI_1", "label": "HDMI 1"}], "apps": [], "fg": {"id": "x", "title": "X"},
         "err": {"n": 0, "msg": ""}, "kb": {"focus": False, "type": ""}, "yt": False, "theme": {"key": "auto", "auto": True, "dark": True, "ac": "#3daee9", "ach": "#fcfcfc", "veil": "#12141c", "opacity": 94},
         "https_port": 0, "airrx": {"ok": False, "on": False, "running": False, "name": "", "pin": False, "device": "", "error": ""}, "mediactl": True, "screen": {"pc": False, "on": True, "back": ""}, "pad": {"on": False, "first": False, "text": ""}, "wake": {"open": False, "use": False, "now": ""}, "down_tv": None, "elem": None,
         "onpower": {"value": "", "options": [["", "None"]]}, "pc": {"enabled": False, "ready": False, "info": "", "term": False}, "files": {"enabled": False}, "cast": {"running": False, "stopping": False, "live": False, "info": ""},
         "settings": {"transp": 0, "mon": 0, "custom": "1920x1080", "preset": 0, "width": 0, "kbps": 5000, "fps": 30, "enc": 0, "audio": True, "split": False},
         "options": {k: ["a"] for k in ("transports", "monitors", "resolutions", "presets", "widths", "encoders")}}


class Nav:
    def __init__(self): self.ver = 0; self.cv = threading.Condition(); self.opened = 0
    def watch(self): self.opened += 1
    def unwatch(self): pass
    def delta(self, ver, g): return self.ver, {"on": False, "app": {}, "g": "g"}


class Core:
    pc_key = "p" * 24

    def __init__(self): self.nav = Nav(); self.files = mock.Mock(); self.calls = []; self.reply = {"ok": True}; self.snapshots = 0
    def snapshot(self): self.snapshots += 1; return STATE
    def call_ui(self, f): return f()
    def files_on(self): return True
    def files_gate(self, *a): return None
    def kodi_nav(self): return self.nav
    def play_state(self): return {"active": False, "state": "IDLE"}
    def pwa_icon(self, n): return b""
    def kodi_art(self, key): return None
    def take(self, d): self.calls.append(d); return dict(self.reply)
    def wake_for(self, d): return None
    def screen_action(self, show): return self.take({"do": "screen", "show": show})
    action = play_action = app_action = kodi_action = mouse_action = pc_action = files_action = take


class WebCase(unittest.TestCase):
    TOKEN = "t" * 24

    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(d.cleanup); self.tmp = Path(d.name); p = mock.patch.object(webui, "TLS_DIR", self.tmp / "tls"); p.start(); self.addCleanup(p.stop)
        self.core = Core(); self.web = webui.WebUI(self.core, self.TOKEN, 18800, webui.ensure_cert([])); self.web.start(); self.addCleanup(self.web.stop)
