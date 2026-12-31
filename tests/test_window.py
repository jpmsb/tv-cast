"""The whole window with a stand-in TV, in a process and a home folder of its own, and what the phone asks from it."""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = r"""
import json, sys
import tvcast_qt as qt
from unittest import mock; qt.mock = mock
from PyQt6.QtTest import QTest
log = []; qt.webui.TLS_PORT = 18890; qt.pcscreen.tv_port = lambda: None          # not the cable of this computer
ANSWERS = {"com.webos.applicationManager/getForegroundAppInfo": {"appId": "netflix"}, "com.webos.service.tvpower/power/getPowerState": {"state": "Active"},
           "com.webos.service.ime/registerRemoteKeyboard": {"currentWidget": {"focus": True, "contentType": "text"}}, "audio/getVolume": {"volumeStatus": {"volume": 11, "muteStatus": False}}, "com.webos.media/getForegroundAppInfo": {"foregroundAppInfo": [{"appId": "netflix", "playState": "paused"}]},
           "tv/getExternalInputList": {"devices": [{"id": "HDMI_1", "label": "PC"}]}, "com.webos.applicationManager/listLaunchPoints": {"launchPoints": [{"id": "netflix", "title": "Netflix"}]}}

class Fake(qt.WebOS):
    @staticmethod
    def find(timeout=4): return None
    @staticmethod
    def reachable(ip, timeout=2): return True
    def connect(self): pass
    def close(self): self.stop_keys()
    def call(self, uri, payload=None, cb=None, sub=False):
        log.append([uri, payload])
        if cb: cb(ANSWERS.get(uri, {}), None)
    def button(self, name): log.append(["button", name])
    def mouse(self, *a, **k): log.append(["mouse", a, k])

app = qt.QApplication([]); qt.BR = qt.Bridge(); qt._ORIG_PAL = qt.QPalette(app.palette()); qt.apply_theme(app); qt.Win.brand = Fake
w = qt.Win(); qt.follow_system(app, w.retheme); w.show(); w.start_connect(True); QTest.qWait(500); p = w.phone; out = {"state": p.snapshot(), "do": []}
for d in json.loads(sys.argv[1]): log.clear(); r = p.action(d); QTest.qWait(20); out["do"].append([r, list(log)])
out["pad"] = [p.snapshot()["pad"]["on"], w.padon.isChecked(), qt.tvcast.load_cfg()["gui"]["gamepad"], w.pad.role()]; w.on_pc_screen = lambda: True; out["pad"].append(w.pad.role()); del w.on_pc_screen; p.action({"do": "gamepad", "on": False}); out["pad"].append(w.pad.pads.run); p.action({"do": "gamepad", "first": True}); out["first"] = [p.snapshot()["pad"]["first"], w.padfirst.isChecked(), w.padfirst.isEnabled(), qt.tvcast.load_cfg()["gui"]["gamepad_first"], w.pad.on]
out["media"] = [p.action({"do": "mediactl", "on": x}) and [p.snapshot()["mediactl"], w.mprison.isChecked(), qt.tvcast.load_cfg()["gui"]["mpris"], bool(w.mpris)] for x in (False,)] + [p.action({"do": "mediactl"})["ok"]]
o = {n: {"name": n, "enabled": True, "connected": True, "priority": i, "pos": {"x": 1366 * i, "y": 0}, "size": {"width": 1366, "height": 768}, "scale": 1} for i, n in enumerate(("eDP-1", "HDMI-A-1"))}; w._port = (qt.time.monotonic() + 9, ("HDMI-A-1", 1))
w.open_screens(); s = w.scrsdlg; s.showEvent = lambda e: None; qt.pcscreen._outputs = lambda: o; s.refresh(); [QTest.qWait(50) for _ in range(100) if s.box["use"].currentData() is None]; out["screens"] = [s.box[k].currentData() for k in ("use", "side", "main")] + [s.ok.isVisible()]; s.show_state({**w.screens.state(), "left": 9}); out["screens"] += [s.ok.isVisible(), s.info.text()]; s.close(); w._port = (0, None)
log.clear(); out["app"] = [p.app_action({}), p.app_action({}), len(log)]; log.clear(); out["mouse"] = [p.mouse_action({"dx": 5, "click": "left"}), p.mouse_action({"dx": float("nan")})]; QTest.qWait(80); out["moved"] = list(log)
up = [True]; Fake.reachable = staticmethod(lambda ip, timeout=2: up[0]); wol = []; qt.wake_on_lan = lambda m: (wol.append(m), up.__setitem__(0, True)); qt.tvcast.save_cfg(mac="aa:bb:cc:dd:ee:ff"); wk = w.wake; qt.wake.SETTLE = .5; out["wake"] = z = {}
def ask(d):
    r = []; qt.bg(lambda: r.append(p.wake_for(d) or qt.call_ui(lambda: p.action(d)))); t = 0
    while not r and t < 120: QTest.qWait(100); t += 1
    return r and r[0]
def sleep(since=0): up[0] = False; w._on_power("off", True); w._lost(w.tv); w._lost_t.stop(); w._retry.stop(); w.state = "err"; wk.off_at -= since; wol.clear(); log.clear()
w.onpower = "input:HDMI_1"; sleep(); z["denied"] = [ask({"do": "launch", "id": "netflix"}), p.action({"do": "wake"}), len(wol)]
z["set"] = [p.action({"do": "wakeset", "use": 1}), p.action({"do": "wakeset", "use": True, "open": True}), p.snapshot()["wake"], qt.tvcast.load_cfg()["gui"]["wake_use"]]
z["quiet"] = [p.action({"do": "wake"})["sent"], len(wol)]; z["use"] = [ask({"do": "launch", "id": "netflix"}), bool(wol), [l for l in log if "launch" in l[0]]]; QTest.qWait(5500); z["kept"] = [l for l in log if "switchInput" in l[0]]
z["awake"] = p.action({"do": "wake"})["sent"]; sleep(700); wk.asked = -1e9; z["open"] = [p.action({"do": "wake"})["sent"], len(wol)]; t = 0
while not w.tv and t < 60: QTest.qWait(100); t += 1
QTest.qWait(5500); z["chosen"] = [l for l in log if "switchInput" in l[0]]; w.onpower = ""
sleep(); shown = lambda: [p.snapshot()["wake"]["now"], w.status.text(), w.busybar.isVisibleTo(w)]; z["button"] = [p.action({"do": "power", "what": "wol"}), shown()]; t = 0
while (not w.tv or wk.going) and t < 60: QTest.qWait(100); t += 1
z["button"].append(shown())
z["standby"] = []; tray = lambda: [w._tm[k].isEnabled() for k in ("wol", "off")] if w._tm else None; w.tray = w.tray or qt.mock.Mock(); w.tmenu = getattr(w, "tmenu", None) or qt.QMenu(); w.refresh_tray()
for a in (("on", True), ("off", True)): w._on_power(*a); z["standby"].append([p.snapshot()["state"], w.status.text(), w.ctl_stat.text(), tray()])
z["screen"] = []; w._hdmi = w.wake.use = True; w.on_pc_screen = lambda: True; w._on_power("on", False); z["hold"] = h = []; w.player.reset = lambda *a: h.append("limit"); w.player.tv_back = lambda: h.append("back")
for a in ("off", "off", "on"): w._on_power(a, a == "off"); s = w.screen_state(); z["screen"].append([s["pc"], s["on"]])
del w.on_pc_screen, w.player.reset, w.player.tv_back
w._on_power("off", True); w._lost(w.tv); w._lost_t.stop(); w._retry.stop(); w.state = "err"; w.start_connect(True); t = 0
while not w.tv and t < 60: QTest.qWait(100); t += 1
QTest.qWait(200); z["back"] = [p.snapshot()["state"], qt.COLORS["ok"] in w.dot.styleSheet(), tray()]; w._on_power("off", True)
z["again"] = [p.action({"do": "power", "what": "wol"}), shown()]; w._on_power("on", False); QTest.qWait(1200); z["again"] += [p.snapshot()["state"], shown(), tray()]
i = qt.TvInfoDialog(w); i.show(); QTest.qWait(200); out["info"] = i.txt.text(); w.disconnect(); out["off"] = p.action({"do": "key", "name": "UP"}); w._shutdown(); print("@@" + json.dumps(out))
"""
# what the phone asks, and the requests that reach the TV or the error
CASES = [({"do": "key", "name": "UP"}, [["button", "UP"]]), ({"do": "vol", "value": 999}, [["audio/setVolume", {"volume": 100}]]), ({"do": "mute", "on": True}, [["audio/setMute", {"mute": True}]]),
         ({"do": "input", "id": "HDMI_1"}, [["tv/switchInput", {"inputId": "HDMI_1"}]]), ({"do": "launch", "id": "netflix"}, [["system.launcher/launch", {"id": "netflix"}]]), ({"do": "media", "cmd": "play"}, [["media.controls/play", None]]),
         ({"do": "power", "what": "screen_off"}, [["com.webos.service.tvpower/power/turnOffScreen", None]]), ({"do": "url", "url": "a.com"}, [["system.launcher/open", {"target": "https://a.com"}]]),
         ({"do": "text", "delete": 2, "insert": "ab", "enter": True}, [["com.webos.service.ime/deleteCharacters", {"count": 2}], ["com.webos.service.ime/insertText", {"text": "ab", "replace": 0}], ["com.webos.service.ime/sendEnterKey", None]]),
         ({"do": "soundout", "output": "headphone"}, [["com.webos.service.apiadapter/audio/changeSoundOutput", {"output": "headphone"}]]), ({"do": "closeapp", "id": "netflix"}, [["system.launcher/close", {"id": "netflix"}]]), ({"do": "closeapp", "id": "amazon"}, "The TV already switched to something else"),
         ({"do": "key", "name": "X"}, "invalid key"), ({"do": "input", "id": "Z"}, "invalid input"), ({"do": "launch", "id": "Z"}, "unknown app"), ({"do": "media", "cmd": "Z"}, "invalid command"), ({"do": "power", "what": "Z"}, "invalid power action"),
         ({"do": "text", "insert": 3}, "invalid text"), ({"do": "soundout", "output": []}, "invalid sound output"), ({"do": "elem", "cmd": "Z"}, "invalid request"), ({"do": "gamepad", "on": 1}, "invalid request"), ({"do": "gamepad"}, "invalid request"), ({"do": "gamepad", "on": True, "first": 1}, "invalid request"), ({"do": "gamepad", "on": True}, []), ({"do": "Z"}, "unknown action")]


class WindowTest(unittest.TestCase):
    def test_window_and_phone(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".config").mkdir(); (Path(d) / ".config/tvcast.json").write_text(json.dumps({"ip": "127.0.0.9", "web_port": 18870, "gui": {"autostart": False}}))
            env = {**os.environ, "HOME": d, "XDG_RUNTIME_DIR": d, "XDG_CONFIG_HOME": d + "/.config", "XDG_CACHE_HOME": d + "/.cache", "TVCAST_NO_LAUNCHER": "1", "TVCAST_LANG": "en", "QT_QPA_PLATFORM": "offscreen",
                   "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent", "PYTHONPATH": str(ROOT / "app"), "PYTHONDONTWRITEBYTECODE": "1"}
            p = subprocess.run([sys.executable, "-W", "ignore", "-c", CODE, json.dumps([c for c, _ in CASES])], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("@@", p.stdout, p.stderr[-1500:]); r = json.loads(p.stdout.split("@@")[1]); s = r["state"]
        self.assertEqual((s["state"], s["volume"], s["fg"], s["kb"], s["inputs"]), ("ok", 11, {"id": "netflix", "title": "Netflix", "kind": "app"}, {"focus": True, "type": "text"}, [{"id": "HDMI_1", "label": "PC", "pc": False, "on": False}]))
        for (ask, want), (reply, sent) in zip(CASES, r["do"]):
            with self.subTest(ask): self.assertEqual((reply, sent), ({"ok": False, "error": want}, []) if isinstance(want, str) else ({"ok": True}, want))
        self.assertEqual(r["media"], [[False, False, False, False], False])
        self.assertEqual(r["pad"], [True, True, True, "tv", "pc", None])
        self.assertEqual(r["first"], [True, True, False, True, False])
        self.assertEqual(r["screens"], ["both", "right", "tv", False, True, "Keep it like this? It goes back by itself in 9 s"])
        self.assertEqual(r["app"], [{"ok": True, "app": "netflix", "play": "paused", "air": ""}] * 2 + [1]); self.assertTrue(r["mouse"][0]["ok"]); self.assertFalse(r["mouse"][1]["ok"]); self.assertEqual([m[0] for m in r["moved"]], ["mouse", "mouse"]); self.assertIn("Netflix", r["info"]); self.assertEqual(r["off"]["error"], "Not connected to the TV")
        z = r["wake"]; self.assertEqual(z["denied"], [{"ok": False, "error": "Not connected to the TV"}, {"ok": True, "sent": False}, 0]); self.assertEqual(z["set"], [{"ok": False, "error": "invalid request"}, {"ok": True}, {"open": True, "use": True, "now": ""}, True])
        self.assertEqual(z["quiet"], [False, 0]); self.assertEqual(z["use"], [{"ok": True}, True, [["system.launcher/launch", {"id": "netflix"}]]]); self.assertEqual(z["kept"], [], "the choice for when the TV turns on took the place of the app")
        self.assertEqual(z["standby"], [["off", "The TV is off", "The TV is off", [True, False]]] * 2, "off and still connected"); self.assertEqual(z["again"], [{"ok": True}, ["on", "Turning on the TV…", True], "ok", ["", "Connected", False], [False, True]])
        self.assertEqual(z["screen"], [[True, False], [True, False], [False, True]]); self.assertEqual(z["hold"], ["limit", "back"], "repeated notices restart the limit"); self.assertEqual(z["back"], ["ok", True, [False, True]], "the state of the last connection stayed")
        self.assertEqual(z["button"], [{"ok": True}, ["on", "Turning on the TV…", True], ["", "Connected", False]]); self.assertFalse(z["awake"]); self.assertEqual(z["open"], [True, 3]); self.assertEqual(z["chosen"], [["tv/switchInput", {"inputId": "HDMI_1"}]])


if __name__ == "__main__": unittest.main()
