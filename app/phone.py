"""What the page of the phone can see and ask. webui calls it from the threads of the HTTP server, and what has to be in the interface
thread goes through call_ui."""
import math, os, re, secrets, threading, time
from typing import Any

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPen, QPolygonF
from PyQt6.QtNetwork import QAbstractSocket, QNetworkInterface

import airkind, koditv, pcbt, pcclip, pcfiles, pcremote, pcstat, pcterm, playto, tvcast
from i18n import tr
from tv import KEYS, MEDIA

FAVS_MAX = 24
NEEDS_TV = ("key", "vol", "mute", "input", "launch", "media", "power", "toast", "url", "text", "soundout", "closeapp")


def number(v: Any, low: float, high: float) -> bool: return isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def fail(text: Any) -> dict: return {"ok": False, "error": str(text)}


def encoded(image, kind: str, quality: int = -1) -> bytes:
    ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.OpenModeFlag.WriteOnly); image.save(buf, kind, quality); return bytes(ba)


class Phone:
    def __init__(self, win):
        self.win = win; self.pc_key = ""; self.gate = pcremote.PairGate(); self.files = pcfiles.Files(play=self._play_file)
        self.stats = pcstat.Stats(); self.term = pcterm.Terminal(); self.bt = pcbt.Bluetooth(); self.clip = pcclip.Clipboard()
        self._app_icon: dict[int, bytes] = {}; self._pc_icons: dict[str, bytes] = {}; self._net: tuple[float, str, list] = (-math.inf, "", [])
        self._app_lock = threading.Lock(); self._app_play: tuple[float, str, str, str] = (-math.inf, "", "", ""); self._air = airkind.AirKind()

    def call_ui(self, fn): return self.win.call_ui(fn)

    def new_key(self) -> None: self.pc_key = secrets.token_urlsafe(24); tvcast.save_cfg(pc_key=self.pc_key)

    def forget(self, key: str) -> None:
        """Another computer key: requests and download links of the phones that had the old one end too."""
        self.pc_key = key; self.gate = pcremote.PairGate(); self.files.drop_tickets()

    # ---- state, in the interface thread
    def snapshot(self) -> dict:
        w = self.win; port = w.tv_port(); mine = w.brand.input_of(port[1]) if port else ""; n = w.brand.port_of(w.fg["id"]) if w.fg else 0; now = w.brand.input_of(n) if n else ""
        return {"state": "off" if w.state == "ok" and w.wake.standby() else w.state, "status": w.status.text(), "ip": w.ip.text(), "pc_net": self.net(), "volume": w.vol.value(), "mute": w.mute.isChecked(),
                "inputs": [{"id": d["id"], "label": tr("{name} (computer)", name=d["label"]) if d["id"] == mine else d["label"], "pc": d["id"] == mine, "on": d["id"] == now} for d in w.inputs],
                "apps": [{"id": i, "title": w.launch[i], "icon": w._icon_ver.get(i, 0), "fav": i in w.fav, "rec": i in w.recent} for i in w.apps_order],
                "fg": w.fg and {**w.fg, "kind": w.brand.kind(w.fg["id"])}, "err": {"n": w.err_seq, "msg": w.err_msg}, "kb": {"focus": False, "type": ""} if w.wake.standby() else w.kb, "yt": not w.wake.standby() and w.yt_mode(), "theme": w.theme_snapshot(), "https_port": w.web.sport if w.web else None,
                "airrx": w.airrx_state(), "elem": w.elem_state(), "screen": w.screen_state(), "pad": w.pad.state(), "mediactl": w.mpris_pref, "wake": {"open": w.wake.open, "use": w.wake.use, "now": w.wake.stage()}, "down_tv": w.player.down_tv if koditv.available() else None,
                "onpower": {"value": w.onpower, "options": w.onpower_options()},
                "pc": {"enabled": w.pc_pref, "ready": w.pc.ready, "info": w.pc_status(), "term": w.term_pref}, "files": {"enabled": w.files_pref},
                "cast": {"running": w.casting(), "stopping": w.cast_stopping, "live": w._cast_live, "info": w.cast_info.text()}, "settings": w.cast_settings(), "options": w.cast_options()}

    def net(self) -> list[dict]:
        """Addresses of this computer on the local network: [{ip, kind, tv}], where `tv` marks the one that talks to the TV. Read again every 5 s."""
        t, was, out = self._net; tvip = self.win.ip.text().strip()
        if was == tvip and time.monotonic() - t < 5: return out
        F, T = QNetworkInterface.InterfaceFlag, QNetworkInterface.InterfaceType; out = []; me = "" if re.search("[^0-9.]", tvip) else self.win.my_ip()      # a name instead of a number does not query DNS in the interface
        for i in QNetworkInterface.allInterfaces():
            fl = i.flags(); kind = {T.Ethernet: tr("Cable"), T.Wifi: "Wi-Fi"}.get(i.type())
            if not kind or not fl & F.IsRunning or fl & F.IsLoopBack: continue
            real = os.path.exists(f"/sys/class/net/{i.name()}/device")         # bridges and virtual machine cards stay out
            for e in i.addressEntries():
                a = e.ip()
                if a.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol and (real or a.toString() == me): out.append({"ip": a.toString(), "kind": kind, "tv": a.toString() == me})
        if me and not any(x["tv"] for x in out) and not me.startswith("127."): out.append({"ip": me, "kind": tr("Network"), "tv": True})
        out.sort(key=lambda x: not x["tv"]); self._net = (time.monotonic(), tvip, out); return out

    def tv_info(self) -> dict: return self.win.tv_info()
    def capture_jpeg(self, max_age: float = 0.12, soft: bool = False) -> bytes: return self.win.capture_jpeg(max_age, soft)
    def icon_path(self, app: str) -> str | None: return self.win._icons.get(app)

    def pwa_icon(self, size: int) -> bytes:
        """Square opaque PNG, since iOS requires an opaque background in the home screen icon: a TV over a blue gradient."""
        size = size if size in (180, 192, 512) else 192
        if size not in self._app_icon:
            im = QImage(size, size, QImage.Format.Format_RGB32); p = QPainter(im); p.setRenderHint(QPainter.RenderHint.Antialiasing)
            g = QLinearGradient(0, 0, size, size); g.setColorAt(0, QColor("#3ab0ee")); g.setColorAt(1, QColor("#2466c4")); p.fillRect(0, 0, size, size, g)
            u = size / 100.0; pen = QPen(QColor("white"), 6.5 * u); pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin); pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(22 * u, 28 * u, 56 * u, 38 * u), 7 * u, 7 * u)       # screen, inside the safe area of the icon
            p.drawLine(QPointF(38 * u, 76 * u), QPointF(62 * u, 76 * u))                  # stand
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(255, 255, 255, 235)); p.drawPolygon(QPolygonF([QPointF(44 * u, 40 * u), QPointF(44 * u, 55 * u), QPointF(58 * u, 47.5 * u)]))  # play
            p.end(); self._app_icon[size] = encoded(im, "PNG")
        return self._app_icon[size]

    # ---- the TV and the app, in the interface thread
    def action(self, d: dict) -> dict:
        w = self.win; do = d.get("do")
        if do in NEEDS_TV and not w.tv and not (do == "power" and d.get("what") == "wol"): return fail(tr("Not connected to the TV"))
        if do == "connect":
            if w.state != "busy": w.start_connect(True)
        elif do == "disconnect":
            if w.state in ("ok", "busy"): w.on_connect()        # the same button of the window: leaves the TV or stops looking for it
        elif do == "airrx":
            if d.get("cmd") == "disconnect": w.rxtab.disconnect_all()
            elif not isinstance(d.get("on"), bool): return fail(tr("invalid request"))
            elif d["on"] and not w.airrx.available(): return fail(tr("The AirPlay receiver is not installed on this computer"))
            else: w.rxtab.on.setChecked(d["on"]); w._web_changed()        # the same box of the Receive tab, so it saves and applies the same way
        elif do == "elem":
            if d.get("cmd") not in ("install", "apply", "undo"): return fail(tr("invalid request"))
            ok, text = w.elem_run(d["cmd"]); return {"ok": True, "text": text} if ok else fail(text)
        elif do == "onpower":
            if not w.set_onpower(str(d.get("value") or "")): return fail(tr("invalid option"))
        elif do == "wake": return {"ok": True, "sent": w.wake.opened()}
        elif do == "wakeset":
            v = {k: d[k] for k in ("open", "use") if k in d}
            if not v or not all(isinstance(x, bool) for x in v.values()): return fail(tr("invalid request"))
            w.set_wake(**v)
        elif do == "mediactl":
            if not isinstance(d.get("on"), bool): return fail(tr("invalid request"))
            w.set_mpris(d["on"])
        elif do == "gamepad":
            if "on" not in d and "first" not in d or not all(isinstance(d.get(k, True), bool) for k in ("on", "first")): return fail(tr("invalid request"))
            if "first" in d: w.set_gamepad_first(d["first"])
            if "on" in d: w.set_gamepad(d["on"])
        elif do == "key":
            if d.get("name") not in KEYS: return fail(tr("invalid key"))
            w.key(d["name"])
        elif do == "vol": w.set_volume(max(0, min(100, int(d.get("value", 0)))))
        elif do == "mute": w.set_mute(bool(d.get("on")))
        elif do == "input":
            if str(d.get("id")) not in [x["id"] for x in w.inputs]: return fail(tr("invalid input"))
            w.keep_media(); w.ask_tv("set_input", str(d["id"]))
        elif do in ("launch", "fav"):
            if d.get("id") not in w.launch: return fail(tr("unknown app"))
            (w._launch if do == "launch" else w._fav_toggle)(d["id"])
        elif do == "media":
            if d.get("cmd") not in MEDIA: return fail(tr("invalid command"))
            w.ask_tv("media", d["cmd"])
        elif do == "power":
            what = d.get("what")
            if what == "wol":
                err = w.wol()
                if err: return fail(err)
            elif what in ("screen_off", "screen_on"): w.ask_tv("screen", what == "screen_on")
            elif what == "off": w.ask_tv("turn_off")
            else: return fail(tr("invalid power action"))
        elif do == "text":  # virtual keyboard: erases characters, inserts text and presses Enter on the TV
            dele, ins = d.get("delete", 0), d.get("insert", "")
            if not isinstance(dele, int) or isinstance(dele, bool) or not isinstance(ins, str) or not 0 <= dele <= 200 or len(ins) > 200: return fail(tr("invalid text"))
            w.send_text(dele, ins, bool(d.get("enter")))
        elif do == "soundout":
            if not isinstance(d.get("output"), str) or d["output"] not in w.brand.SOUND_OUT: return fail(tr("invalid sound output"))
            w.ask_tv("set_sound_output", d["output"])
        elif do == "closeapp":
            if d.get("id") and (not w.fg or w.fg["id"] != d["id"]): return fail(tr("The TV already switched to something else"))
            if not w.close_front(): return fail(tr("no app to close"))
        elif do == "toast": w.ask_tv("toast", str(d.get("text", ""))[:200])
        elif do == "url":
            u = str(d.get("url", "")).strip()
            w.ask_tv("open_url", u if u.lower().startswith(("http://", "https://")) else "https://" + u)
        elif do == "settings": w.apply_settings(d.get("values") or {})
        elif do == "cast":
            if bool(d.get("on")) != w.casting(): w.on_cast()
        elif do == "mirror": w.mirror(d.get("on") is not False, bool(d.get("window")))
        else: return fail(tr("unknown action"))
        return {"ok": True}

    def wake_for(self, d: dict) -> dict | None:
        """Before a request that needs the TV: turns it on if that was allowed, and blocks until it is ready. What to answer if it did not work.
        The video, the files and the screen of the computer do it on their own."""
        do = d.get("do")
        return self.win.wake.need() if do in ("launch", "input", "url") or do in ("cast", "mirror") and d.get("on") is True and not self.win.casting() else None

    def screen_action(self, show: Any) -> dict: return self.win.screen_action(show)

    def app_action(self, d: dict) -> dict:
        """What the app on the screen does. Phones that ask at the same time share one reading."""
        w = self.win
        with self._app_lock:
            tv, fg = w.tv, w.fg
            if not tv or not fg: return fail(tr("Not connected to the TV"))
            t, app, play, air = self._app_play
            if app != fg["id"] or time.monotonic() - t > 1.5:
                try: play, ids = tv.playing(fg["id"])
                except OSError as e: return fail(tv.explain(e))
                app = fg["id"]; air = self._air.feed(play, ids, self._tv_shape) if w.brand.kind(app) == "airplay" else ""
                self._app_play = (time.monotonic(), app, play, air)
        return {"ok": True, "app": app, "play": play, "air": air}

    def _tv_shape(self) -> str:
        i = QImage.fromData(self.capture_jpeg(2.0))
        if i.isNull(): return ""
        i = i.convertToFormat(QImage.Format.Format_Grayscale8); return airkind.shape(i.constBits().asstring(i.sizeInBytes()), i.width(), i.height(), i.bytesPerLine())

    def mouse_action(self, d: dict) -> dict:
        """Cursor of the TV. It stays out of the interface thread, since dozens arrive per second."""
        def num(k, lim):
            v = d.get(k, 0)
            if not number(v, -math.inf, math.inf) or not math.isfinite(v): raise ValueError(k)
            return max(-lim, min(lim, round(v)))
        try: dx, dy, sc = num("dx", 2000), num("dy", 2000), num("scroll", 12)
        except ValueError as e: return fail(tr("invalid value: {name}", name=e))
        click = d.get("click")
        if click not in (None, "left", "back", "home"): return fail(tr("invalid click"))
        return {"ok": True} if self.win.mouse_feed(dx, dy, sc, click) else fail(tr("Not connected to the TV"))

    # ---- what plays on the TV
    def play_state(self) -> dict: return self.win.player.state()
    def play_diag(self) -> Any: return self.win.player.diag()

    def play_action(self, d: dict) -> dict:
        """The "play" and "playctl" actions, used by the window too. Runs in any thread, and "play" blocks until the TV starts."""
        p = self.win.player; cmd, val = d.get("cmd"), d.get("value")
        if cmd == "down_tv":           # a preference, so it also works with the TV off
            if not isinstance(val, bool): return fail(tr("invalid request"))
            self.win.set_down_tv(val); return {"ok": True}
        if d.get("do") == "play" and (e := self.win.wake.need()): return e
        if not self.win.tv: return fail(tr("Not connected to the TV"))
        try:
            if d.get("do") == "play":
                url = d.get("url"); title = d.get("title", "")
                if not isinstance(url, str) or not isinstance(title, str): return fail(tr("invalid request"))
                return {"ok": True, **p.start(url, title[:200])}      # never local: files of the PC only through the File button of the app
            if cmd == "sub": p.select_kodi_sub(d.get("index"))
            elif cmd == "audio":
                if not isinstance(val, str) or len(val) > 40: return fail(tr("Invalid audio track"))
                p.set_audio(val)
            elif cmd == "to_kodi": p.kodi_handoff()
            elif cmd == "next": p.kodi_next()
            elif cmd == "prev": p.kodi_prev()
            elif cmd == "sub_scale":
                if not number(val, 50, 200): return fail(tr("Invalid size"))
                p.set_sub_scale(val / 100.0); tvcast.save_cfg(sub_scale=int(val))
            elif cmd == "sub_delay":
                if not number(val, -playto.SUB_DELAY_MAX, playto.SUB_DELAY_MAX): return fail(tr("Invalid delay"))
                p.set_sub_delay(val); tvcast.save_cfg(sub_delay=float(val))
            elif cmd == "sub_pos":
                if not number(val, 0, 40): return fail(tr("Invalid position"))
                p.set_sub_pos(val); tvcast.save_cfg(sub_pos=int(val))
            elif cmd == "play_mode":
                if val not in ("auto", "page", "native"): return fail(tr("invalid mode"))
                p.set_play_mode(val); tvcast.save_cfg(play_mode=val)
            elif cmd in ("play", "pause", "stop", "seek"): p.control(cmd, d.get("pos"))
            else: return fail(tr("invalid command"))
            return {"ok": True}
        except playto.PlayError as e: return e.reply()
        except Exception as e: return fail(tr("Unexpected failure: {error}", error=str(e)[:100]))

    # ---- Kodi
    def kodi_nav(self): return self.win.klink.nav if self.win.klink else None

    def kodi_action(self, d: dict) -> dict:
        nav = self.kodi_nav()
        if d.get("cmd") == "tor" and d.get("then") == "kill" and not d.get("_pc"): return fail(tr("Only a phone authorized for the computer can delete its files"))
        return nav.command(d) if nav else fail(tr("The Kodi channel did not open: restart TV Cast"))

    def kodi_cover(self, title: str) -> str:
        """Path of the cover of the video that Kodi sent to the TV, or empty."""
        nav = self.kodi_nav(); return nav.cover(title) if nav and title else ""

    def kodi_art(self, key: str) -> bytes | None:
        """Cover as JPEG or icon as PNG of an item that Kodi listed, or None. Only what was read as an image leaves here."""
        nav = self.kodi_nav(); p = nav.art(key) if nav else ""; im = self.win.kodi_image(p, 420) if p else None
        if im is None: return None
        if im.hasAlphaChannel(): return encoded(im.scaledToHeight(min(im.height(), 192), Qt.TransformationMode.SmoothTransformation), "PNG")      # icon: the transparent background lets the page theme show
        flat = QImage(im.size(), QImage.Format.Format_RGB32); flat.fill(QColor("#20232c")); q = QPainter(flat); q.drawImage(0, 0, im); q.end(); return encoded(flat, "JPEG", 82)

    # ---- the computer itself
    def pc_action(self, d: dict) -> dict:
        w = self.win; do = d.get("do")
        if not w.pc_pref: return fail(tr("Turn it on in the computer app: Phone › Allow controlling this computer"))
        if not d.get("_secure"): return fail(tr("The computer control only works through the HTTPS link"))
        if not d.get("_pc"): return {**fail(tr("This phone is not authorized: tap Authorize this phone")), "auth": False}
        if not w.web: return fail(tr("phone access turned off"))
        if do == "stat": return {"ok": True, "stat": self.stats.read()}
        if do == "bt": return self._pc_bt(d)
        if do == "term": return self._pc_term(d)
        if do == "screens":
            s = w.screens; cmd = d.get("cmd")
            return s.state() if cmd is None else s.keep() if cmd == "keep" else s.undo() if cmd == "undo" else s.set(d.get("what"), d.get("value")) if cmd == "set" and isinstance(d.get("what"), str) else fail(tr("invalid request"))
        if not w.pc.ready: return fail(w.pc.error or tr("Allow the control in the KDE dialog, on the computer"))
        if do == "clip": return self._pc_clip(d)
        if do == "pwfocus": return w.pwatch.wait(d.get("was") is True, kind=d["kind"] if type(d.get("kind")) is int else None)
        if do == "pwdetect": return w.set_pwdetect(d.get("on") is True)
        if do == "appfav": return self._pc_fav(d.get("id"), d.get("on") is True)
        r = w.pc.handle(d)
        if do == "apps": r["favs"] = self._pc_favs()
        return r

    def _pc_bt(self, d: dict) -> dict:
        """The list, which answers when something changes, or a request about Bluetooth."""
        if "cmd" not in d:
            r = self.bt.wait(d.get("ver") if type(d.get("ver")) is int else None)
            return {"ok": True, **r} if r else fail(tr("Bluetooth did not answer on the computer"))
        try: return {"ok": True} if self.bt.send(d) else fail(tr("Bluetooth did not answer on the computer"))
        except ValueError as e: return fail(tr("invalid value: {name}", name=e))

    def _pc_clip(self, d: dict) -> dict:
        """Text that goes from the phone to the computer, or back, by the clipboard."""
        def press(name):
            if name == "copy":                      # never Ctrl+C without knowing where it goes
                app = self.win.pc.active()
                if app is None: raise OSError(self.win.pc.error or tr("The computer did not answer"))
                if pcclip.terminal(app) == "old": return
            r = self.win.pc.handle({"do": "key", "name": name})
            if not r["ok"]: raise OSError(r["error"])
        try:
            if d.get("op") == "paste": self.clip.paste(d.get("text"), press); return {"ok": True}
            if d.get("op") == "copy": t, new = self.clip.copy(press); return {"ok": True, "text": t, "new": new}
        except OSError as e: return fail(e)
        except ValueError as e: return fail(tr("invalid value: {name}", name=e))
        return fail(tr("invalid request"))

    def term_on(self) -> bool: return self.win.pc_pref and self.win.term_pref and bool(self.win.web)

    def _pc_term(self, d: dict) -> dict:
        w, t, op = self.win, self.term, d.get("op")
        if not self.term_on(): return {**fail(tr("Turn it on in the computer app: Phone › Allow the terminal")), "off": True}
        size = [d.get(k) for k in ("cols", "rows")]
        if op in ("open", "size") and not all(type(x) is int for x in size): return fail(tr("invalid request"))
        if op == "open":
            try: new = t.open(*size)
            except OSError as e: return fail(e)
            if new: self.call_ui(lambda: w.notify(tr("Terminal opened"), tr("The phone {ip} opened a terminal on this computer", ip=d["_ip"])))
            return {"ok": True, "new": new}
        if op == "size": t.resize(*size); return {"ok": True}
        if op == "close": t.close(); return {"ok": True}
        if op != "in" or not isinstance(d.get("text"), str): return fail(tr("invalid request"))
        if "\r" in d["text"] and t.idle(): w.pc.follow()
        return {"ok": True} if t.write(d["text"]) else fail(tr("The terminal is closed"))

    def _pc_favs(self) -> list[str]:
        """Until the first change they are the browser, the files and the settings."""
        return self.win.pc_favs if self.win.pc_favs is not None else self.win.pc.starters()

    def _pc_fav(self, i: Any, on: bool) -> dict:
        w = self.win
        if on and not w.pc.apps.get(i): return fail(tr("That program is no longer on the computer"))
        new = [x for x in self._pc_favs() if x != i] + [i] * on
        if len(new) > FAVS_MAX: return fail(tr("There are already 24 favorites. Remove one first"))
        def save(): w.pc_favs = new; w._save(); return {"ok": True, "favs": new}
        return self.call_ui(save)

    def pc_icon(self, i: str) -> bytes | None:
        """PNG of the icon of a program in the menu, or None. The icon themes only answer in the interface thread."""
        a = self.win.pc.apps.get(i)
        if not a: return None
        def draw():
            ic = QIcon(a["icon"]) if a["icon"].startswith("/") else QIcon.fromTheme(a["icon"]); pm = ic.pixmap(QSize(128, 128), 1.0)
            return b"" if pm.isNull() else encoded(pm, "PNG")
        if a["icon"] not in self._pc_icons: self._pc_icons[a["icon"]] = self.call_ui(draw) if a["icon"] else b""
        return self._pc_icons[a["icon"]] or None

    def pc_auth(self, d: dict) -> dict:
        """Authorizes a phone without reading the QR code again. The key only leaves after someone clicks Allow on the computer screen."""
        w = self.win
        if not d.get("_secure"): return fail(tr("The computer control only works through the HTTPS link"))
        if d.get("check"): return {"ok": True, "auth": bool(d.get("_pc"))}
        if not (w.pc_pref or w.files_pref): return fail(tr("Turn it on in the computer app: Phone › Allow controlling this computer"))
        if "id" in d:
            st = self.gate.status(d["id"], d["_ip"])
            return {"ok": True, "st": st, "pk": self.pc_key} if st == "ok" else {"ok": True, "st": st}
        try: r, new = self.gate.request(d["_ip"])
        except ValueError as e: return fail(e)
        if new: w.ask_phone(r)
        return {"ok": True, "id": r["id"], "code": r["code"]}

    # ---- files of the computer
    def files_on(self) -> bool: return self.win.files_pref and bool(self.win.web)

    def files_gate(self, secure: Any, auth: Any) -> dict | None:
        """None if this phone may use the files, otherwise what to tell it."""
        if not self.files_on(): return {"error": tr("Turn it on in the computer app: Phone › Allow opening and organizing files"), "off": True}
        if not secure: return {"error": tr("The files of the computer only open through the HTTPS link")}
        return None if auth else {"error": tr("This phone is not authorized"), "auth": False}

    def files_action(self, d: dict) -> dict:
        e = self.files_gate(d.get("_secure"), d.get("_pc"))
        return {**e, "ok": False} if e else self.files.handle(d)

    def _play_file(self, path: str) -> dict:
        if e := self.win.wake.need(): raise pcfiles.FileError(e["error"])
        if not self.win.tv: raise pcfiles.FileError(tr("Not connected to the TV"))
        try: return self.win.player.start(path, local=True)
        except playto.PlayError as e: raise pcfiles.FileError(str(e))
