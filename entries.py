"""Entries of TV Cast in the menu and in the list of programs that start with the system. Used by the app and by the installer."""
import os, re, sys
from pathlib import Path

from i18n import tr

APP_ID = "local.tvcast"
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tvcast_qt.py")


def menu_file(): return Path.home() / ".local/share/applications" / f"{APP_ID}.desktop"
def start_file(): return Path.home() / ".config/autostart" / f"{APP_ID}.desktop"


def desktop_entry(background):
    q = lambda p: '"' + re.sub(r'[\\"`$]', lambda m: "\\" * (4 if m[0] == "\\" else 2) + m[0].replace("\\", ""), p).replace("%", "%%") + '"'
    exe = f"{q(sys.executable)} {q(APP)}" + (" --background" if background else "")
    return (f"[Desktop Entry]\nType=Application\nName=TV Cast\nComment={tr('Cast the screen to the LG TV and control it')}\n"
            f"Exec={exe}\nIcon=video-display\nTerminal=false\nCategories=AudioVideo;Video;Network;\n"
            "StartupNotify=false\nX-KDE-autostart-delay=3\nX-GNOME-Autostart-enabled=true\n")


def install_launcher():
    p = menu_file()
    try: p.parent.mkdir(parents=True, exist_ok=True); p.write_text(desktop_entry(False))
    except OSError: pass


def fix_autostart():
    """Points an existing entry to this copy, in case the app moved. An entry the user removed stays removed."""
    p = start_file()
    try:
        if p.is_file() and p.read_text() != desktop_entry(True): p.write_text(desktop_entry(True))
    except (OSError, ValueError): pass


def set_autostart(on):
    p = start_file()
    try:
        if on: p.parent.mkdir(parents=True, exist_ok=True); p.write_text(desktop_entry(True))
        else: p.unlink(missing_ok=True)
    except OSError: pass
