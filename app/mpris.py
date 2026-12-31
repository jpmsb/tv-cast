"""What plays on the TV as a media player of the desktop, through MPRIS. Plasma shows it in its media controls, the media keys of the
keyboard reach it, and KDE Connect takes it to the lock screen of an Android phone, without using the sound of that phone.

It has its own thread and its own connection to the bus, so a program that asks too much never holds the window."""
import os, threading, time, urllib.parse

NAME, PATH = "org.mpris.MediaPlayer2.tvcast", "/org/mpris/MediaPlayer2"
ROOT, PLAYER, PROPS = "org.mpris.MediaPlayer2", "org.mpris.MediaPlayer2.Player", "org.freedesktop.DBus.Properties"
XML = f"""<node><interface name="{ROOT}"><method name="Raise"/><method name="Quit"/>
<property name="CanQuit" type="b" access="read"/><property name="CanRaise" type="b" access="read"/><property name="HasTrackList" type="b" access="read"/>
<property name="Identity" type="s" access="read"/><property name="DesktopEntry" type="s" access="read"/>
<property name="SupportedUriSchemes" type="as" access="read"/><property name="SupportedMimeTypes" type="as" access="read"/></interface>
<interface name="{PLAYER}"><method name="Next"/><method name="Previous"/><method name="Pause"/><method name="PlayPause"/><method name="Stop"/><method name="Play"/>
<method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
<method name="SetPosition"><arg name="TrackId" type="o" direction="in"/><arg name="Position" type="x" direction="in"/></method>
<method name="OpenUri"><arg name="Uri" type="s" direction="in"/></method><signal name="Seeked"><arg name="Position" type="x"/></signal>
<property name="PlaybackStatus" type="s" access="read"/><property name="Rate" type="d" access="readwrite"/><property name="Metadata" type="a{{sv}}" access="read"/>
<property name="Volume" type="d" access="readwrite"/>
<property name="Position" type="x" access="read"><annotation name="org.freedesktop.DBus.Property.EmitsChangedSignal" value="false"/></property>
<property name="MinimumRate" type="d" access="read"/><property name="MaximumRate" type="d" access="read"/>
<property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/><property name="CanPlay" type="b" access="read"/>
<property name="CanPause" type="b" access="read"/><property name="CanSeek" type="b" access="read"/><property name="CanControl" type="b" access="read"/></interface></node>"""
clean = lambda t: str(t or "").encode("utf-8", "replace").decode()          # the name of a file may not be valid text
JUMP = 3.0      # seconds between the expected position and the real one that count as a jump


class Mpris:
    """`show` says what plays and `act` gets what other programs ask for: play, pause, stop, next, prev, seek, volume and raise."""
    def __init__(self, act, app_id="local.tvcast"):
        self.act = act; self.app_id = app_id; self.lock = threading.Lock(); self.now = None; self.at = 0.0; self.track = 0; self.jumped = False; self.sent = {}
        self.th = None; self.ctx = None; self.bus = None; self.owned = False; self.over = False

    def start(self):
        if not self.th: self.th = threading.Thread(target=self._run, daemon=True); self.th.start()

    def stop(self):
        self.over = True
        if self.ctx: self.ctx.wakeup()
        if self.th and self.th is not threading.current_thread(): self.th.join(2)

    def show(self, now):
        """A dictionary with title, by, art, playing, pos, dur, vol, next, prev and seek, or None with nothing to control. From any thread."""
        with self.lock:
            old, was = self.now, self.pos(); same = bool(old and now and (old["title"], old["by"]) == (now["title"], now["by"]))
            if now and not same: self.track += 1
            self.now = now; self.at = time.monotonic(); self.jumped = self.jumped or same and bool(now["dur"]) and abs(self.pos() - was) > JUMP
        if self.ctx: self.ctx.wakeup()

    def pos(self):
        n = self.now
        if not n or not n["dur"]: return 0.0            # an app of the TV does not say where it is
        return max(0.0, min(n["pos"] + (time.monotonic() - self.at if n["playing"] else 0.0), n["dur"]))

    # ---- the thread
    def _run(self):
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
            self.Gio, self.GLib = Gio, GLib; addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            ctx = GLib.MainContext.new(); ctx.push_thread_default(); F = Gio.DBusConnectionFlags
            self.bus = Gio.DBusConnection.new_for_address_sync(addr, F.AUTHENTICATION_CLIENT | F.MESSAGE_BUS_CONNECTION, None, None); self.bus.set_exit_on_close(False)
            for i in Gio.DBusNodeInfo.new_for_xml(XML).interfaces: self.bus.register_object(PATH, i, self._method, self._get, self._set)
        except Exception: self.bus = None; return           # a desktop without the bus only loses these controls
        self.ctx = ctx
        while not self.over and not self.bus.is_closed():
            try: self._sync()
            except Exception: pass
            ctx.iteration(True)
        try: self.bus.close_sync(None)                     # gives the name back too
        except Exception: pass

    def _sync(self):
        with self.lock: now, jumped, self.jumped = self.now, self.jumped, False
        if bool(now) != self.owned:
            v = self.GLib.Variant("(su)", (NAME, 4)) if now else self.GLib.Variant("(s)", (NAME,))
            if now: self.sent = self._props()
            r = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName" if now else "ReleaseName", v, None, 0, 2000, None).unpack()[0]
            self.owned = bool(now) and r in (1, 4); return          # 1 and 4: the name is ours. Otherwise it asks again with the next news
        if not now: return
        p = self._props(); new = {k: v for k, v in p.items() if not (k in self.sent and self.sent[k].equal(v))}; self.sent = p
        if new: self._emit(PROPS, "PropertiesChanged", self.GLib.Variant("(sa{sv}as)", (PLAYER, new, [])))
        if jumped: self._emit(PLAYER, "Seeked", self.GLib.Variant("(x)", (round(self.pos() * 1e6),)))

    def _emit(self, iface, name, v):
        try: self.bus.emit_signal(None, PATH, iface, name, v)
        except self.GLib.Error: pass

    def _track(self): return f"/local/tvcast/track/{self.track}"

    def _props(self):
        V = self.GLib.Variant; n = self.now or {}; b = lambda k: V("b", bool(n.get(k)))
        m = {"mpris:trackid": V("o", self._track()), "xesam:title": V("s", clean(n.get("title"))), "xesam:artist": V("as", [clean(n.get("by")) or "TV"])}
        if n.get("dur"): m["mpris:length"] = V("x", round(n["dur"] * 1e6))
        if n.get("art"): m["mpris:artUrl"] = V("s", "file://" + urllib.parse.quote(os.fsencode(n["art"])))
        return {"PlaybackStatus": V("s", "Playing" if n.get("playing") else "Paused" if n else "Stopped"), "Metadata": V("a{sv}", m), "Volume": V("d", (n.get("vol") or 0) / 100),
                "CanGoNext": b("next"), "CanGoPrevious": b("prev"), "CanSeek": b("seek"), "CanPlay": V("b", bool(n)), "CanPause": V("b", bool(n))}

    def _get(self, conn, sender, path, iface, name):
        V = self.GLib.Variant
        with self.lock:
            if name == "Position": return V("x", round(self.pos() * 1e6))
            return {**self._props(), "CanQuit": V("b", False), "CanRaise": V("b", True), "HasTrackList": V("b", False), "Identity": V("s", "TV Cast"), "DesktopEntry": V("s", self.app_id),
                    "SupportedUriSchemes": V("as", []), "SupportedMimeTypes": V("as", []), "Rate": V("d", 1.0), "MinimumRate": V("d", 1.0), "MaximumRate": V("d", 1.0), "CanControl": V("b", True)}[name]

    def _set(self, conn, sender, path, iface, name, value):
        if name == "Volume": self._ask("volume", round(max(0.0, min(1.0, value.get_double())) * 100))
        return True

    def _method(self, conn, sender, path, iface, name, args, call):
        call.return_value(None); a = args.unpack()
        with self.lock: n = self.now; pos = self.pos(); track = self._track()
        if name == "Raise": return self._ask("raise")
        if not n: return
        if name == "PlayPause": self._ask("pause" if n["playing"] else "play")
        elif name in ("Play", "Pause", "Stop"): self._ask(name.lower())
        elif name in ("Next", "Previous"):
            if n["next" if name == "Next" else "prev"]: self._ask("next" if name == "Next" else "prev")
        elif name in ("Seek", "SetPosition") and n["seek"]:
            to = pos + a[0] / 1e6 if name == "Seek" else a[1] / 1e6
            if name == "SetPosition" and (a[0] != track or not 0 <= to <= (n["dur"] or to)): return
            if name == "Seek" and n["dur"] and to > n["dur"]: return self._ask("next") if n["next"] else None
            self._ask("seek", max(0.0, to))

    def _ask(self, what, value=None):
        try: self.act(what, value)
        except Exception: pass
