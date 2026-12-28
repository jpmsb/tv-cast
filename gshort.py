"""Global keyboard shortcuts through the GlobalShortcuts portal of the desktop. They work with the window closed or another app in focus.
On KDE Plasma with Wayland, Qt cannot register global shortcuts by itself. The portal does it, and the keys can be seen and changed in
System Settings > Shortcuts. It runs in its own GLib thread, where `on_activate` and `on_bound` are called."""
import secrets, threading
from i18n import tr

PORTAL, PATH, IFACE = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.GlobalShortcuts"


class GlobalShortcuts:
    def __init__(self, items, on_activate, on_bound=None, on_error=None, app_id="local.tvcast", seed=False, friendly="TV Cast"):
        self.app_id = app_id; self.seed = seed; self.friendly = friendly
        self.items = items; self.on_activate = on_activate; self.on_bound = on_bound or (lambda l: None); self.on_error = on_error or (lambda m: None)
        self.loop = None; self.bus = None; self.session = None; self.stopped = False; self.th = None

    def start(self):
        self.th = threading.Thread(target=self._run, daemon=True); self.th.start()

    def stop(self):
        self.stopped = True; self._close()
        if self.loop: self.loop.quit(); self.GLib.timeout_add(50, self._quit)

    def _quit(self):
        """Repeats until the thread ends, because a quit that arrives just before the loop runs is lost."""
        self.loop.quit(); return self.th.is_alive()

    def _close(self):
        try:
            if self.bus and self.session:
                self.bus.call_async(PORTAL, self.session, "org.freedesktop.portal.Session", "Close", "", (), lambda *a: None, lambda *a: None)
        except Exception: pass

    def _run(self):
        try:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop
            from gi.repository import GLib
            self.dbus = dbus; self.GLib = GLib
            self.bus = dbus.SessionBus(mainloop=DBusGMainLoop())
            obj = self.bus.get_object(PORTAL, PATH)
            self.portal = dbus.Interface(obj, IFACE)
            try:   # otherwise the shortcuts would belong to the program that opened the app, such as a terminal
                dbus.Interface(obj, "org.freedesktop.host.portal.Registry").Register(self.app_id, {})
            except Exception: pass
        except Exception as e:
            return self.on_error(tr("shortcuts portal unavailable ({kind}: {error})", kind=type(e).__name__, error=str(e)[:80]))
        self.loop = GLib.MainLoop()
        if self.stopped: return
        GLib.idle_add(self._create)
        self.loop.run()

    def _request(self, call):
        """Calls a portal method that answers with the Response signal of a Request object."""
        dbus = self.dbus; token = "tvcast" + secrets.token_hex(6)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        done = {}
        def resp(code, results):
            if done: return
            done["x"] = 1; self._on_resp(call.__name__, int(code), results)
        self.bus.add_signal_receiver(resp, "Response", "org.freedesktop.portal.Request", PORTAL, path)
        call(token)

    def _create(self):
        if self.stopped: return False
        def CreateSession(token):
            self.portal.CreateSession({"handle_token": token, "session_handle_token": "tvcast" + secrets.token_hex(4)},
                                      reply_handler=lambda *_: None, error_handler=lambda e: self.on_error("CreateSession: " + str(e)[:100]))
        self._request(CreateSession); return False

    def _bind(self):
        dbus = self.dbus
        def BindShortcuts(token):
            sc = dbus.Array([dbus.Struct((i, dbus.Dictionary({"description": d, "preferred_trigger": t}, signature="sv")), signature="sa{sv}")
                             for i, d, t in self.items], signature="(sa{sv})")
            self.portal.BindShortcuts(dbus.ObjectPath(self.session), sc, "", {"handle_token": token},
                                      reply_handler=lambda *_: None, error_handler=lambda e: self.on_error("BindShortcuts: " + str(e)[:100]))
        self._request(BindShortcuts)

    def _on_resp(self, name, code, results):
        if code != 0: return self.on_error(tr("the desktop refused ({name}, code {code})", name=name, code=code))
        if name == "CreateSession":
            self.session = str(results.get("session_handle", ""))
            if self.stopped: return self._close()
            self.bus.add_signal_receiver(self._activated, "Activated", IFACE, PORTAL, PATH)
            self._bind()
        elif name == "BindShortcuts" and not self.stopped:
            out = []
            for sid, props in results.get("shortcuts", []):
                out.append((str(sid), str(props.get("trigger_description", ""))))
            if self.seed: out = self._seed(out)
            self.on_bound(out)

    MODS = {"CTRL": 0x04000000, "ALT": 0x08000000, "SHIFT": 0x02000000, "META": 0x10000000}
    KEYS = {"Up": 0x01000013, "Down": 0x01000015, "Left": 0x01000012, "Right": 0x01000014}

    def _code(self, trig):
        code = 0
        for part in trig.split("+"):
            if part.upper() in self.MODS: code |= self.MODS[part.upper()]
            elif part in self.KEYS: code |= self.KEYS[part]
            elif len(part) == 1 and part.isalnum(): code |= ord(part.upper())
            else: return 0
        return code

    def _seed(self, out):
        """KDE registers the suggested key only as the default, with none active. The first time, this activates the suggested keys that are
        free. After that the choice belongs to the user. Shortcuts that already have a key are left alone."""
        dbus = self.dbus; res = []
        try:
            ga = dbus.Interface(self.bus.get_object("org.kde.kglobalaccel", "/kglobalaccel"), "org.kde.KGlobalAccel")
            desc = {i: d for i, d, _ in self.items}; pref = {i: t for i, _, t in self.items}
            for sid, cur in out:
                code = self._code(pref.get(sid, "")) if not cur else 0
                if code:
                    got = ga.setShortcut(dbus.Array([self.app_id, sid, self.friendly, desc.get(sid, sid)], signature="s"), dbus.Array([dbus.Int32(code)], signature="i"), dbus.UInt32(4))
                    cur = pref[sid] if list(got) == [code] else cur
                res.append((sid, cur))
        except Exception as e:
            self.on_error(tr("could not activate the suggested keys: {error}", error=str(e)[:100])); return out
        return res

    def _activated(self, session, sid, ts, opts):
        if str(session) == self.session and not self.stopped: self.on_activate(str(sid))
