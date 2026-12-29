"""LG TVs with webOS, through SSAP: JSON messages over a WebSocket on port 3001, or 3000 on older models."""
import http.client, re, socket, ssl, threading, time, urllib.parse, urllib.request
from collections.abc import Callable
from typing import Any

from i18n import tr
from tv import TV, Answer, NoAnswer, search_socket
from tv.ws import WS, keepalive

PERMS = ["LAUNCH", "LAUNCH_WEBAPP", "APP_TO_APP", "CLOSE", "TEST_OPEN", "TEST_PROTECTED",
         "CONTROL_AUDIO", "CONTROL_DISPLAY", "CONTROL_INPUT_JOYSTICK", "CONTROL_INPUT_MEDIA_RECORDING",
         "CONTROL_INPUT_MEDIA_PLAYBACK", "CONTROL_INPUT_TV", "CONTROL_POWER", "CONTROL_INPUT_TEXT",
         "CONTROL_MOUSE_AND_KEYBOARD", "READ_APP_STATUS", "READ_CURRENT_CHANNEL", "READ_INPUT_DEVICE_LIST",
         "READ_NETWORK_STATE", "READ_RUNNING_APPS", "READ_TV_CHANNEL_LIST", "READ_POWER_STATE",
         "READ_INSTALLED_APPS", "READ_SETTINGS", "WRITE_NOTIFICATION_TOAST",
         "CONTROL_TV_SCREEN", "CONTROL_TV_STANBY", "READ_UPDATE_INFO", "READ_COUNTRY_INFO", "WRITE_NOTIFICATION_ALERT"]
PERM_VER = 4  # goes up when PERMS changes, to force a new pairing
HOME, SAVER, BROWSER, HDMI = "com.webos.app.home", "com.webos.app.screensaver", "com.webos.app.browser", "com.webos.app.hdmi"
OFF = ("Active Standby", "Suspend", "Power Off")


def _levels(p):
    v = p.get("volumeStatus", p); volume = v.get("volume", p.get("volume")); mute = v.get("muteStatus", v.get("mute", p.get("muted")))
    return None if volume is None else int(volume), None if mute is None else bool(mute)


class WebOS(TV):
    SOUND_OUT = {"tv_speaker": tr("TV speaker"), "tv_external_speaker": tr("TV + external speaker"), "external_optical": tr("Optical output"),
                 "external_arc": "HDMI ARC / eARC", "lineout": tr("Line out"), "headphone": tr("Headphones"), "bt_soundbar": tr("Bluetooth soundbar"),
                 "soundbar": tr("LG soundbar (Wi-Fi)")}
    POWER = {"Active": tr("Turned on"), "Screen Saver": tr("Screen saver"), "Screen Off": tr("Screen turned off"), "Suspend": tr("Standby"), "Active Standby": tr("Active standby")}
    SOUND_MODE = {"standard": tr("Standard"), "news": tr("News/clear voice"), "music": tr("Music"), "cinema": "Cinema", "sports": tr("Sports"), "game": tr("Game"),
                  "aiSoundPlus": "AI Sound Pro", "aiSound": "AI Sound"}
    APPS = {"airplay": "AirPlay", HOME: tr("Home screen"), "com.webos.app.livetv": tr("Live TV"), HDMI + "1": "HDMI 1",
            HDMI + "2": "HDMI 2", HDMI + "3": "HDMI 3", SAVER: tr("Screen saver")}

    def __init__(self, ip: str, load: Callable[[], dict] = dict, save: Callable[..., None] = lambda **k: None):
        super().__init__(ip, load, save); self.ws: Any = None; self.ptr: Any = None; self.n = 0
        self.cb: dict[str, tuple[Answer, bool]] = {}; self.lock = threading.Lock(); self.plock = threading.Lock(); self.olock = threading.Lock()
        self._cap_lock = threading.Lock(); self._cap_conn: Any = None

    # ---- connection
    @staticmethod
    def find(timeout: float = 4) -> str | None:
        msg = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
               'MX: 2\r\nST: urn:lge-com:service:webos-second-screen:1\r\n\r\n').encode()
        s = search_socket(timeout)
        try:
            s.sendto(msg, ("239.255.255.250", 1900))      # raises without a network, as right after waking from suspend
            return s.recvfrom(2048)[1][0]
        except OSError: return None
        finally: s.close()

    @staticmethod
    def reachable(ip: str, timeout: float = 2) -> bool:
        for port in (3001, 3000):
            try: socket.create_connection((ip, port), timeout=timeout).close(); return True
            except OSError: pass
        return False

    def connect(self) -> None:
        self.ws = self._register(); self.ws.s.settimeout(None); keepalive(self.ws.s)
        threading.Thread(target=self._rx, daemon=True).start()

    def _register(self):
        try: ws = WS(self.ip, 3001, secure=True)
        except OSError: ws = WS(self.ip, 3000)
        try:
            c = self.load(); reg: dict = {"forcePairing": False, "pairingType": "PROMPT", "manifest": {"permissions": PERMS}}
            if "key" in c and c.get("perm") == PERM_VER: reg["client-key"] = c["key"]
            else: print(tr("→ Accept the pairing request on the TV with the remote."), flush=True)
            ws.send({"type": "register", "id": "reg", "payload": reg}); ws.s.settimeout(60)
            while True:
                m = ws.recv()
                if m.get("type") == "registered": self.save(key=m["payload"]["client-key"], perm=PERM_VER); return ws
                if m.get("type") == "error": raise OSError(m.get("error"))
        except BaseException: ws.kill(); raise

    def _rx(self):
        try:
            while True:
                m = self.ws.recv(); i = m.get("id")
                if i not in self.cb: continue
                cb, sub = self.cb[i]
                if not sub: self.cb.pop(i, None)
                if m.get("type") == "error": cb(None, m.get("error"))
                else: cb(m.get("payload", {}), None)
        except Exception: pass
        with self.plock: p, self.ptr = self.ptr, None
        if p: p.kill()
        if self.on_close: self.on_close()

    def close(self) -> None:
        self.stop_keys()
        for w in (self.ws, self.ptr):
            if w: w.kill()
        try: self._cap_conn and self._cap_conn.close()
        except Exception: pass
        self._cap_conn = None

    @staticmethod
    def explain(error: Any) -> str:
        s = str(error); l = s.lower()
        if "401" in l or "insufficient permission" in l: return tr("The TV does not allow this to external apps.")
        if "403" in l or "access denied" in l: return tr("The TV denied access to this function.")
        if "404" in l or "no such service" in l: return tr("This TV does not have this function.")
        if "500" in l or "application error" in l: return tr("The TV could not do it now (maybe the right app needs to be open).")
        if isinstance(error, TimeoutError) or "timeout" in l: return tr("The TV did not answer.")
        return s[:100]

    def call(self, uri: str, payload: dict | None = None, cb: Answer | None = None, sub: bool = False) -> str:
        """Any request of SSAP. With `sub`, cb is called at every change."""
        with self.lock:
            self.n += 1; i = f"c{self.n}"
            if cb: self.cb[i] = (cb, sub)
            try: self.ws.send({"type": "subscribe" if sub else "request", "id": i, "uri": "ssap://" + uri, "payload": payload or {}})
            except Exception: self.cb.pop(i, None); raise
        return i

    def forget(self, request: Any) -> None:
        with self.lock: self.cb.pop(request, None)

    # ---- what is on the screen
    @staticmethod
    def kind(app: str) -> str:
        if app in (HOME, SAVER): return "home"
        return {BROWSER: "browser", "airplay": "airplay"}.get(app) or ("hdmi" if app.startswith(HDMI) else "youtube" if app.startswith("youtube.leanback") else "app")

    @staticmethod
    def port_of(app: str) -> int: m = re.fullmatch(re.escape(HDMI) + r"(\d+)", app); return int(m[1]) if m else 0

    @staticmethod
    def input_of(port: int) -> str: return f"HDMI_{port}"

    # ---- notices
    def _watch(self, uri, read, sub=True):
        def cb(p, e):
            try:
                if p and not e: read(p)
            except (AttributeError, KeyError, TypeError, ValueError): pass       # an odd answer loses only this notice, not the connection
        self.call(uri, None, cb, sub)

    def watch_app(self, cb: Callable[[str], None]) -> None:
        self._watch("com.webos.applicationManager/getForegroundAppInfo", lambda p: cb(p["appId"]) if p.get("appId") else None)

    def watch_power(self, cb: Callable[[str, bool], None]) -> None:
        def read(p):
            state, going = p.get("state"), str(p.get("processing") or "")
            cb("off" if state in OFF else "on" if state == "Active" else "other" if state else "", state in OFF or any(x in going for x in OFF))
        self._watch("com.webos.service.tvpower/power/getPowerState", read)

    def watch_keyboard(self, cb: Callable[[bool, str], None]) -> None:
        def read(p):
            if "currentWidget" in p: w = p["currentWidget"] or {}; cb(bool(w.get("focus")), str(w.get("contentType") or ""))
        self._watch("com.webos.service.ime/registerRemoteKeyboard", read)

    def watch_volume(self, cb: Callable[[int | None, bool | None], None]) -> None: self._watch("audio/getVolume", lambda p: cb(*_levels(p)))

    # ---- lists
    def inputs(self, cb: Callable[[list[dict]], None]) -> None:
        self._watch("tv/getExternalInputList", lambda p: cb([{"id": d["id"], "label": d.get("label") or d["id"]} for d in p.get("devices", []) if d.get("id")]), sub=False)

    def apps(self, cb: Callable[[list[dict]], None]) -> None:
        self._watch("com.webos.applicationManager/listLaunchPoints", lambda p: cb([{"id": a["id"], "title": a.get("title", a["id"]), "icon": a.get("largeIcon") or a.get("icon") or ""}
                                                                                 for a in p.get("launchPoints", []) if isinstance(a, dict) and isinstance(a.get("id"), str)]), sub=False)

    def icon(self, url: str) -> bytes:
        """Only from the TV itself, which has a self-signed certificate."""
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or u.hostname != self.ip: raise OSError(tr("unexpected capture address"))
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()), NoRedirect)
        with op.open(url, timeout=6) as r: return r.read(2_000_000)

    # ---- requests
    def launch(self, app: str, cb: Answer | None = None) -> str: return self.call("system.launcher/launch", {"id": app}, cb)
    def open_browser(self, cb: Answer | None = None) -> str: return self.launch(BROWSER, cb)
    def close_browser(self, cb: Answer | None = None) -> str: return self.close_app(BROWSER, cb)
    def close_app(self, app: str, cb: Answer | None = None) -> str: return self.call("system.launcher/close", {"id": app}, cb)
    def open_url(self, url: str, cb: Answer | None = None) -> str: return self.call("system.launcher/open", {"target": url}, cb)
    def set_input(self, id: str, cb: Answer | None = None) -> str: return self.call("tv/switchInput", {"inputId": id}, cb)
    def set_volume(self, volume: int, cb: Answer | None = None) -> str: return self.call("audio/setVolume", {"volume": volume}, cb)
    def set_mute(self, on: bool, cb: Answer | None = None) -> str: return self.call("audio/setMute", {"mute": on}, cb)
    def set_sound_output(self, id: str, cb: Answer | None = None) -> str: return self.call("com.webos.service.apiadapter/audio/changeSoundOutput", {"output": id}, cb)
    def media(self, command: str, cb: Answer | None = None) -> str: return self.call("media.controls/" + command, None, cb)
    def screen(self, on: bool, cb: Answer | None = None) -> str: return self.call("com.webos.service.tvpower/power/turnO" + ("n" if on else "ff") + "Screen", None, cb)
    def turn_off(self, cb: Answer | None = None) -> str: return self.call("system/turnOff", None, cb)
    def toast(self, text: str, cb: Answer | None = None) -> str: return self.call("system.notifications/createToast", {"message": text}, cb)
    def erase(self, count: int, cb: Answer | None = None) -> str: return self.call("com.webos.service.ime/deleteCharacters", {"count": count}, cb)
    def write(self, text: str, cb: Answer | None = None) -> str: return self.call("com.webos.service.ime/insertText", {"text": text, "replace": 0}, cb)
    def enter(self, cb: Answer | None = None) -> str: return self.call("com.webos.service.ime/sendEnterKey", None, cb)

    # ---- keys and cursor, through a second socket
    def _ptr_open(self):
        p, _ = self.sync(lambda cb: self.call("com.webos.service.networkinput/getPointerInputSocket", None, cb), timeout=3)
        u = (p or {}).get("socketPath")
        if not u: raise OSError(tr("no input socket"))
        ws = WS(self.ip, 3001, "/" + u.split("/", 3)[3], secure=True); ws.s.settimeout(None); keepalive(ws.s)
        def rx():       # answers the pings of the TV and notices when it closes, so the next send opens another
            try:
                while True:
                    try: ws.recv()
                    except ValueError: pass
            except Exception: pass
            with self.plock:
                if self.ptr is ws: self.ptr = None
            ws.kill()
        threading.Thread(target=rx, daemon=True).start()
        return ws

    def _ptr_get(self):
        """Pointer socket ready to use. Opening one may be slow and does not hold who already has a socket.
        The TV sends a ping about every 22 s, so after 60 s without any frame the socket is taken as dead."""
        ws = self.ptr
        if ws is not None and time.time() - ws.last < 60: return ws
        with self.olock:
            ws = self.ptr
            if ws is not None and time.time() - ws.last < 60: return ws
            if ws is not None: ws.kill()
            ws = self._ptr_open()
            with self.plock: self.ptr = ws
            return ws

    def _ptr_send(self, text):
        """Sends through the pointer socket, opened on demand and once more if the connection dropped. Safe across threads."""
        for attempt in (1, 2):
            ws = None
            try:
                ws = self._ptr_get(); ws.send_text(text); return
            except Exception:
                if ws is not None:
                    with self.plock:
                        if self.ptr is ws: self.ptr = None
                    ws.kill()
                if attempt == 2 or self.closed: raise

    def button(self, name: str) -> None: self._ptr_send(f"type:button\nname:{name}\n\n")

    def mouse(self, dx: int = 0, dy: int = 0, click: bool = False, scroll: int = 0) -> None:
        """The TV scrolls one notch per message, and a positive dy in the message scrolls UP."""
        if dx or dy: self._ptr_send(f"type:move\ndx:{int(dx)}\ndy:{int(dy)}\ndown:0\n\n")
        for _ in range(min(abs(int(scroll)), 6)): self._ptr_send(f"type:scroll\ndx:0\ndy:{-5 if scroll > 0 else 5}\n\n")
        if click: self._ptr_send("type:click\n\n")

    # ---- readings
    def call_sync(self, uri: str, payload: dict | None = None, timeout: float = 5) -> tuple[Any, Any]: return self.sync(self.call, uri, payload, timeout=timeout)

    def volume(self) -> tuple[int | None, bool | None]:
        p, e = self.call_sync("audio/getVolume")
        if e: raise e if isinstance(e, OSError) else OSError(e)
        return _levels(p or {})

    def playing(self, app: str) -> tuple[str, tuple[str, ...]]:
        """The TV accepts a subscription to this but never sends the changes, so whoever wants them asks again."""
        p, e = self.call_sync("com.webos.media/getForegroundAppInfo", timeout=3)
        if e: raise e if isinstance(e, OSError) else OSError(e)
        l = (p or {}).get("foregroundAppInfo"); l = [a for a in (l if isinstance(l, list) else []) if isinstance(a, dict) and a.get("appId") == app]; s = [a.get("playState") for a in l]
        return next((x for x in ("playing", "paused") if x in s), ""), tuple(str(a["mediaId"]) for a in l if a.get("mediaId"))

    def capture(self, timeout: float = 6) -> bytes:
        """A picture of 960x540."""
        p, _ = self.call_sync("tv/executeOneShot", {}, timeout); uri = (p or {}).get("imageUri")
        if not isinstance(uri, str): raise OSError(tr("the TV did not return the screen capture"))
        try:
            u = urllib.parse.urlparse(uri)
            if u.scheme != "https" or u.hostname != self.ip: raise OSError(tr("unexpected capture address"))
            path = u.path + ("?" + u.query if u.query else "")
            with self._cap_lock:                       # keeping the connection saves the TLS handshake, about 50 of 110 ms
                for attempt in (1, 2):
                    try:
                        if self._cap_conn is None:     # the TV has its own certificate, and only the address it gave on the local network is accepted
                            self._cap_conn = http.client.HTTPSConnection(self.ip, u.port or 443, context=ssl._create_unverified_context(), timeout=timeout)
                        self._cap_conn.request("GET", path); r = self._cap_conn.getresponse(); data = r.read(8 << 20)
                        if r.status != 200: raise OSError(tr("the TV answered {status} to the capture", status=r.status))
                        return data
                    except Exception as e:
                        try: self._cap_conn and self._cap_conn.close()
                        except Exception: pass
                        self._cap_conn = None
                        if attempt == 2: raise OSError(tr("could not download the capture from the TV: {error}", error=e))
        except OSError: raise
        except Exception as e: raise OSError(tr("could not download the capture from the TV: {error}", error=e))
        raise AssertionError

    def info(self) -> dict:
        end = time.time() + 12; dead = []
        def one(uri, p=None):
            if dead or time.time() > end: return {}
            r, e = self.call_sync(uri, p, 3)
            if isinstance(e, NoAnswer): dead.append(1)       # silent TV: give up soon instead of waiting for every call
            return r if isinstance(r, dict) and not e and r.get("returnValue", True) else {}
        def setting(category, k): return (one("settings/getSystemSettings", {"category": category, "keys": [k]}).get("settings") or {}).get(k)
        si, pw, so, au = (one("system/getSystemInfo"), one("com.webos.service.tvpower/power/getPowerState"),
                          one("com.webos.service.apiadapter/audio/getSoundOutput"), one("audio/getStatus"))
        tz = setting("time", "timeZone"); pic = {k: setting("picture", k) for k in ("brightness", "contrast", "color", "backlight", "energySaving")}
        return {"model": si.get("modelName"), "power": pw.get("state"), "sound_output": so.get("soundOutput"), "volume": au.get("volume"), "mute": au.get("mute"),
                "sound_mode": setting("sound", "soundMode"), "av_sync": setting("sound", "avSync"), "picture": {k: v for k, v in pic.items() if v is not None},
                "country": setting("option", "country"), "tz": tz.get("ZoneID") if isinstance(tz, dict) else None}
