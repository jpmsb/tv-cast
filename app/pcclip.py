"""Text copied on the computer, through the clipboard service of KDE. Images and what a password manager marks as secret stay out."""
import re, threading, time
from typing import Any

from i18n import tr

MAX = 500_000
TERMINALS = {"konsole", "yakuake", "alacritty", "kitty", "foot", "wezterm", "ghostty", "ptyxis", "console", "terminal", "gnome-terminal-server", "tilix", "terminator", "xfce4-terminal", "contour", "st", "st-256color", "rio", "lxterminal", "qterminal", "deepin-terminal"}
OLD = {"xterm", "uxterm", "urxvt", "rxvt"}         # without a shortcut to copy, and Shift+Insert pastes


def terminal(app: str) -> str:
    """"shift" or "old" in a terminal, where Ctrl+C ends the program in use, and '' elsewhere."""
    n = app.lower().removesuffix(".desktop").split(".")[-1]; return "shift" if n in TERMINALS else "old" if n in OLD else ""


class Clipboard:
    def __init__(self) -> None: self.lock = threading.Lock()       # the text of one phone never takes the place of another before the key

    def _call(self, name: str, *args: Any) -> Any:
        """Its own connection, since requests come from several threads. Raises OSError."""
        import dbus
        bus = None
        try:
            bus = dbus.SessionBus(private=True)
            return dbus.Interface(bus.get_object("org.kde.klipper", "/klipper", introspect=False), "org.kde.klipper.klipper").get_dbus_method(name)(*args, signature="s" * len(args), timeout=4)
        except dbus.DBusException as e: raise OSError(tr("The clipboard of the computer did not answer")) from e
        finally:
            if bus: bus.close()

    def read(self) -> str:
        t = str(self._call("getClipboardContents")); return "" if re.fullmatch(r"▨ \d+x\d+ \d+bpp", t) else t

    def write(self, text: str) -> None:
        """Returns when the text is there, so that a paste right after it does not bring the old one."""
        self._call("setClipboardContents", text); end = time.monotonic() + 1.5
        while self.read() != text:
            if time.monotonic() > end: raise OSError(tr("The clipboard of the computer did not answer"))
            time.sleep(0.05)
        time.sleep(0.05)

    def paste(self, text: Any, press: Any) -> None:
        """`press` sends the key of the computer. Raises ValueError if the text cannot be used."""
        if not isinstance(text, str): raise ValueError("text")
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "").lstrip("\ufeff")
        try: text.encode()
        except UnicodeError: raise ValueError("text") from None
        if not text or len(text) > MAX: raise ValueError(tr("text too long") if text else "text")
        with self.lock: self.write(text); press("paste"); time.sleep(0.15)          # the program reads the text a little after the key

    def copy(self, press: Any) -> tuple[str, bool]:
        """What is selected on the computer or, without a selection, the last text copied there. Also tells whether it is new."""
        with self.lock:
            old = self.read(); press("copy"); end = time.monotonic() + 0.8
            while (t := self.read()) == old and time.monotonic() < end: time.sleep(0.05)
        if len(t) > MAX: raise ValueError(tr("text too long"))
        return t, t != old
