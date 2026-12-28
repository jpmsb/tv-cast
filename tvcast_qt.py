#!/usr/bin/env python3
"""TV Cast: Qt6 window that casts the screen and controls an LG webOS TV.
It lives in the system tray, starts with the session, finds the TV by itself and reconnects when it turns on.
Usage: ./tvcast_qt.py [--background], where --background starts only in the tray."""
import fcntl, os, re, sys, time, signal, subprocess, threading, socket, ssl, queue
from pathlib import Path
from PyQt6.QtCore import Qt, QObject, pyqtSignal, QTimer, QSize, QPointF, QRectF, QRegularExpression, QLocale, QStandardPaths
from PyQt6.QtGui import QImage, QPixmap, QIcon, QAction, QGuiApplication, QPainter, QColor, QRadialGradient, QRegion, QPolygonF, QPen, QPalette, QRegularExpressionValidator
from PyQt6.QtNetwork import QLocalServer, QLocalSocket, QNetworkInterface, QAbstractSocket
from PyQt6.QtWidgets import (QApplication, QStyle, QStyleOptionSlider, QListView, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout,
                             QLabel, QLineEdit, QPushButton, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QTabWidget, QScrollArea,
                             QSlider, QListWidget, QListWidgetItem, QGroupBox, QFrame, QSizePolicy, QSystemTrayIcon, QMenu, QInputDialog, QProgressBar,
                             QMessageBox, QStyleFactory, QDialog, QFileDialog, QPlainTextEdit)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import i18n
from i18n import tr, trn
import pcfiles, tvcast, webui, ytkb, gshort, playto, airrecv, pcremote, pwfocus, netlog, pcscreen
from qrcode_min import qr_matrix
import elempatch, koditv, kodilink, kodiwidget
import secrets
from concurrent.futures import Future

APP_ID = "local.tvcast"
MONITORS = [tr("Mirror the real screen"), tr("Virtual monitor"), tr("Only one window (experimental)")]
SRC_VIRTUAL, SRC_WINDOW = 1, 2
RESOLUTIONS = ["1280x720", "1366x768", "1600x900", "1920x1080", "2560x1440", "3840x2160"]


def valid_res(s):
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", s)
    return bool(m) and 320 <= int(m[1]) <= 7680 and 240 <= int(m[2]) <= 4320


NET_FAILED = re.compile(r"\[NET\]\D*([\d.]+) s\b")   # AirPlay: the network or the TV stopped receiving
RECON_MAX, RECON_WAIT = 5, 120     # reconnection attempts, and how long to wait for the TV in seconds
# Failures where starting again with the CPU helps. A TEARDOWN asked by the TV does not pass here.
CAPTURE_FAILED = re.compile(r"capture process exited|start gst-launch|ERR.*va(h264enc|postproc)", re.I)


def gpu_hangs():
    """How many times "GPU HANG" is in the kernel log, or 0 if it cannot be read."""
    try: return subprocess.run(["dmesg"], capture_output=True, text=True, errors="replace", timeout=3).stdout.count("GPU HANG")
    except Exception: return 0


def migrate_source(d):
    """Old settings: the source had one item per resolution, and the text field, when filled, had priority over it."""
    if d.get("srcv") == 2 or "mon" not in d: return d
    old, custom = d["mon"], str(d.get("custom") or "").strip()
    res = [None, "1280x720", "1920x1080", "2560x1440", "3840x2160"]
    if old == 5: return {**d, "mon": SRC_WINDOW, "custom": ""}
    if custom or old in (1, 2, 3, 4): return {**d, "mon": SRC_VIRTUAL, "custom": custom or res[old]}
    return {**d, "mon": 0}


WIDTHS = [960, 1280, 1600, 1920]  # the width sent is never larger than the native width of the source
PRESETS = [(tr("Light (weak network)"), 1, 2500, 30), (tr("Balanced (1080p)"), 3, 6000, 30),
           (tr("High quality (1080p, cable)"), 3, 10000, 30), (tr("Smooth (60 fps, 720p)"), 1, 6000, 60)]
TRANSPORTS = [tr("WebRTC (browser)"), tr("fMP4 / MSE (compatible)"), tr("AirPlay 2 (native)")]
COLORS = {"ok": "#27ae60", "err": "#da4453", "busy": "#f67400", "idle": "#7f8c8d"}


CACHE = Path.home() / ".cache" / "tvcast"


def _svg(name, body, color):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{name}-{color.lstrip('#')}.svg"
    if not p.exists():
        p.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" fill="none" '
                     f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    return str(p)


# Color themes. With dark None it follows Plasma: light or dark and the accent of the system. The others set the mode, the accent and the background.
THEMES = {
    "auto":       {"name": tr("Automatic (follows Plasma)"), "dark": None, "ac": None, "veil": None},
    "dark":     {"name": tr("Dark"),     "dark": True,  "ac": "#3daee9", "veil": (18, 20, 28)},
    "graphite":    {"name": tr("Graphite"),    "dark": True,  "ac": "#8fa3c4", "veil": (26, 27, 30)},
    "ocean":     {"name": tr("Ocean"),     "dark": True,  "ac": "#22b8cf", "veil": (9, 24, 34)},
    "forest":   {"name": tr("Forest"),   "dark": True,  "ac": "#3fb97a", "veil": (11, 27, 20)},
    "amethyst":   {"name": tr("Amethyst"),   "dark": True,  "ac": "#a974ea", "veil": (24, 17, 36)},
    "sunset": {"name": tr("Sunset"), "dark": True,  "ac": "#f0884a", "veil": (34, 20, 18)},
    "light":      {"name": tr("Light"),      "dark": False, "ac": "#3daee9", "veil": (246, 248, 252)},
    "mint":      {"name": tr("Mint"),      "dark": False, "ac": "#1f9d7a", "veil": (238, 250, 245)},
    "pink":       {"name": tr("Pink"),       "dark": False, "ac": "#d9468f", "veil": (253, 241, 247)},
}
TH = {"key": "auto", "opacity": 94}  # background opacity in percent, 60 to 100
_ORIG_PAL = None


def theme_info():
    """Colors in use by the current theme, for the QSS, the glass background and the icons."""
    t = THEMES.get(TH["key"], THEMES["auto"]); base = _ORIG_PAL or QGuiApplication.palette()
    if t["dark"] is None:
        dark = base.window().color().lightness() < 128
        return {"dark": dark, "fg": base.windowText().color().name(), "ac": base.highlight().color(), "ach": base.highlightedText().color().name(),
                "veil": QColor(18, 20, 28) if dark else QColor(246, 248, 252), "auto": True}
    ac = QColor(t["ac"])
    return {"dark": t["dark"], "fg": "#eef1f6" if t["dark"] else "#1d2330", "ac": ac, "ach": "#ffffff" if ac.lightnessF() < 0.62 else "#101418",
            "veil": QColor(*t["veil"]), "auto": False}


def theme_palette():
    """QPalette that matches the theme, for what the QSS does not cover, such as combo lists and dialogs."""
    i = theme_info()
    if i["auto"]: return QPalette(_ORIG_PAL or QGuiApplication.palette())
    fg, v, dark = QColor(i["fg"]), i["veil"], i["dark"]
    base = v.lighter(125) if dark else QColor("#ffffff"); pal = QPalette(); R = QPalette.ColorRole
    for role, c in ((R.Window, v), (R.WindowText, fg), (R.Base, base), (R.AlternateBase, v.lighter(115) if dark else QColor("#f3f5f8")), (R.Text, fg),
                    (R.Button, v.lighter(135) if dark else QColor("#ffffff")), (R.ButtonText, fg), (R.Highlight, i["ac"]), (R.HighlightedText, QColor(i["ach"])),
                    (R.ToolTipBase, v.lighter(140) if dark else QColor("#ffffff")), (R.ToolTipText, fg), (R.Link, i["ac"]), (R.BrightText, QColor("#ffffff"))):
        pal.setColor(role, c)
    soft = QColor(fg); soft.setAlpha(110); pal.setColor(R.PlaceholderText, soft)
    for role in (R.WindowText, R.Text, R.ButtonText): pal.setColor(QPalette.ColorGroup.Disabled, role, soft)
    return pal


def apply_theme(app, key=None, opacity=None):
    if key in THEMES: TH["key"] = key
    if opacity is not None: TH["opacity"] = max(60, min(100, int(opacity)))
    app.setPalette(theme_palette()); app.setStyleSheet(build_qss(app.palette()))


def system_palette(app):
    """The palette of the desktop, without the one that apply_theme set."""
    app.setPalette(QPalette()); return QPalette(app.palette())


def follow_system(app, retheme):
    """Reads the desktop colors again when it changes between light and dark."""
    hints = app.styleHints(); last = hints.colorScheme()
    def update():
        nonlocal last
        global _ORIG_PAL
        if hints.colorScheme() == last: return      # also ends the loop if our own palette sends the signal
        last = hints.colorScheme(); _ORIG_PAL = system_palette(app); apply_theme(app); retheme()
    t = QTimer(app); t.setSingleShot(True); t.setInterval(200); t.timeout.connect(update); hints.colorSchemeChanged.connect(lambda _s: t.start()); return t


def build_qss(pal=None):
    """Glass look: translucent panels over the KWin blur, with the colors of the chosen theme."""
    ti = theme_info(); dark = ti["dark"]; fg = ti["fg"]; ac = ti["ac"].name(); ach = ti["ach"]
    pv = ti["veil"].lighter(135).name() if dark else "#fafbfc"
    if dark:
        card, field, fhover, line, soft, pop = "rgba(255,255,255,0.075)", "rgba(255,255,255,0.10)", "rgba(255,255,255,0.16)", "rgba(255,255,255,0.14)", "rgba(255,255,255,0.55)", pv
    else:
        card, field, fhover, line, soft, pop = "rgba(255,255,255,0.50)", "rgba(255,255,255,0.70)", "rgba(255,255,255,0.95)", "rgba(0,0,0,0.12)", "rgba(0,0,0,0.50)", pv
    down = _svg("down", '<path d="M3 6l5 5 5-5"/>', fg); up = _svg("up", '<path d="M3 10l5-5 5 5"/>', fg)
    tick = _svg("tick", '<path d="M3 8.5l3.2 3.2L13 5"/>', ach)
    return f"""
* {{ color: {fg}; }}
QMainWindow, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QToolTip {{ background: {pop}; color: {fg}; border: 1px solid {line}; border-radius: 6px; padding: 4px 8px; }}
QGroupBox {{ background: {card}; border: 1px solid {line}; border-radius: 14px; margin-top: 10px; padding: 12px 12px 8px 12px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 14px; padding: 0 6px; font-weight: 700; color: {soft}; }}
QFrame#hero {{ background: {card}; border: 1px solid {line}; border-radius: 16px; }}
QLabel {{ background: transparent; }}
QLabel#cap {{ color: {soft}; font-size: 11px; }}
QLabel#tvname {{ font-size: 16px; font-weight: 700; }}
QLabel#toast {{ background: {pop}; border: 1px solid {line}; border-radius: 10px; padding: 9px 14px; }}
QLineEdit, QAbstractSpinBox, QComboBox {{ background: {field}; border: 1px solid {line}; border-radius: 9px; padding: 6px 10px; min-height: 20px;
                                  selection-background-color: {ac}; selection-color: {ach}; }}
QLineEdit:hover, QAbstractSpinBox:hover, QComboBox:hover {{ background: {fhover}; }}
QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus {{ border: 1px solid {ac}; }}
QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {{ color: {soft}; background: {card}; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url({down}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {pop}; border: 1px solid {line}; border-radius: 8px; padding: 4px; outline: none;
                               selection-background-color: {ac}; selection-color: {ach}; }}
QAbstractSpinBox {{ padding: 4px 24px 4px 10px; min-height: 22px; }}
QAbstractSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 22px; height: 11px; border: none; background: transparent; }}
QAbstractSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; height: 11px; border: none; background: transparent; }}
QAbstractSpinBox::up-arrow {{ image: url({up}); width: 10px; height: 10px; }}
QAbstractSpinBox::down-arrow {{ image: url({down}); width: 10px; height: 10px; }}
QCheckBox {{ spacing: 9px; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 6px; border: 1px solid {line}; background: {field}; }}
QCheckBox::indicator:checked {{ background: {ac}; border: 1px solid {ac}; image: url({tick}); }}
QCheckBox::indicator:disabled {{ background: {card}; }}
QSlider::groove:horizontal {{ height: 6px; border-radius: 3px; background: {field}; }}
QSlider::sub-page:horizontal {{ border-radius: 3px; background: {ac}; }}
QSlider::handle:horizontal {{ width: 18px; height: 18px; margin: -6px 0; border-radius: 9px; background: {fg}; }}
QPushButton {{ background: {field}; border: 1px solid {line}; border-radius: 10px; padding: 7px 14px; min-height: 20px; }}
QPushButton:hover {{ background: {fhover}; }}
QPushButton:pressed {{ background: {ac}; color: {ach}; }}
QPushButton:disabled {{ color: {soft}; background: {card}; }}
QPushButton#go {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {ac}, stop:1 {ac}cc); color: {ach}; border: none;
                  border-radius: 12px; font-size: 14px; font-weight: 700; min-height: 30px; padding: 8px 14px; }}
QPushButton#go:hover {{ background: {ac}; }}
QPushButton#go[casting="true"] {{ background: #da4453; color: white; }}
QPushButton#go:disabled {{ background: {card}; color: {soft}; }}
QPushButton#okbtn {{ background: {ac}; color: {ach}; border: none; font-weight: 700; }}
QPushButton#color {{ border: none; border-radius: 8px; min-height: 18px; max-height: 18px; padding: 0; }}
QTabWidget::pane {{ border: none; background: transparent; top: 8px; }}
QTabWidget::tab-bar {{ alignment: center; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: {card}; border: 1px solid {line}; padding: 7px 18px; margin: 0 3px; border-radius: 16px; }}
QTabBar::tab:hover {{ background: {fhover}; }}
QTabBar::tab:selected {{ background: {ac}; color: {ach}; border: 1px solid {ac}; font-weight: 600; }}
QListWidget {{ background: {card}; border: 1px solid {line}; border-radius: 14px; padding: 6px; outline: none; }}
QListWidget::item {{ padding: 4px 4px; border-radius: 12px; }}
QListWidget::item:hover {{ background: {field}; }}
QListWidget::item:selected {{ background: {ac}; color: {ach}; }}
QProgressBar {{ border: none; background: {field}; border-radius: 2px; }}
QProgressBar::chunk {{ background: {ac}; border-radius: 2px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {soft}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {line}; border-radius: 4px; min-width: 30px; }}
"""


class Glass(QWidget):
    """Window background: a translucent veil with glows in the accent color, over the KWin blur."""
    def paintEvent(self, _e):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ti = theme_info(); ac = ti["ac"]; veil = QColor(ti["veil"]); veil.setAlpha(round(255 * TH["opacity"] / 100))
        p.fillRect(self.rect(), veil)
        w, h = self.width(), self.height()
        for cx, cy, r, hue, a in ((0.1, 0.0, 0.9, 0, 95), (1.0, 1.0, 0.8, 60, 70)):
            c = QColor(ac); c.setHsv((c.hue() + hue) % 360, max(c.saturation(), 120), c.value(), a)
            g = QRadialGradient(w * cx, h * cy, max(w, h) * r); g.setColorAt(0, c); c.setAlpha(0); g.setColorAt(1, c)
            p.fillRect(self.rect(), g)


def enable_blur(win):
    """Asks KWin to blur behind the window, with KWindowEffects through ctypes. Fails silently outside KDE."""
    try:
        import ctypes
        from PyQt6 import sip
        lib = ctypes.CDLL("libKF6WindowSystem.so.6")
        fn = lib._ZN14KWindowEffects16enableBlurBehindEP7QWindowbRK7QRegion
        fn.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_void_p]; fn.restype = None
        reg = QRegion(); h = win.windowHandle()
        if h is None: return False
        fn(sip.unwrapinstance(h), True, sip.unwrapinstance(reg)); return True
    except Exception: return False


class Bridge(QObject):
    """Takes calls from other threads to the interface thread."""
    sig = pyqtSignal(object)

    def __init__(self):
        super().__init__(); self.sig.connect(self._run)

    def _run(self, f): f()


BR = None


def ui(fn, *a): BR.sig.emit(lambda: fn(*a))
def bg(fn, *a): threading.Thread(target=fn, args=a, daemon=True).start()


def call_ui(fn, timeout=6):
    """Runs fn in the interface thread and returns the result. Used by the web server."""
    f = Future()
    def run():
        if not f.set_running_or_notify_cancel(): return          # the server already answered that it took too long, so a late action would run twice if the person taps again
        try: f.set_result(fn())
        except Exception as e: f.set_exception(e)
    BR.sig.emit(run)
    try: return f.result(timeout)
    except Exception:
        if not f.cancel() and not f.done(): raise TimeoutError(tr("The action is still running")) from None
        raise


KEYS = {"UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "EXIT", "MENU", "RED", "GREEN", "YELLOW", "BLUE",
        "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP", "CHANNELDOWN", "INFO",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "DASH", "ASTERISK", "LIST", "GUIDE", "CC"}
SOUND_OUT = {"tv_speaker": tr("TV speaker"), "tv_external_speaker": tr("TV + external speaker"), "external_optical": tr("Optical output"),
             "external_arc": "HDMI ARC / eARC", "lineout": tr("Line out"), "headphone": tr("Headphones"), "bt_soundbar": tr("Bluetooth soundbar"),
             "soundbar": tr("LG soundbar (Wi-Fi)")}
POWER_TXT = {"Active": tr("Turned on"), "Screen Saver": tr("Screen saver"), "Screen Off": tr("Screen turned off"), "Suspend": tr("Standby"), "Active Standby": tr("Active standby")}
SOUND_MODE_TXT = {"standard": tr("Standard"), "news": tr("News/clear voice"), "music": tr("Music"), "cinema": "Cinema", "sports": tr("Sports"), "game": tr("Game"),
                  "aiSoundPlus": "AI Sound Pro", "aiSound": "AI Sound"}
FRIENDLY = {"airplay": tr("AirPlay (mirroring)"), "com.webos.app.home": tr("Home screen"), "com.webos.app.livetv": tr("Live TV"), "com.webos.app.hdmi1": "HDMI 1",
            "com.webos.app.hdmi2": "HDMI 2", "com.webos.app.hdmi3": "HDMI 3", "com.webos.app.screensaver": tr("Screen saver")}


def tcp_ok(host, timeout=2):
    for port in (3001, 3000):
        try:
            socket.create_connection((host, port), timeout=timeout).close(); return True
        except OSError: pass
    return False


# ---------- start with the system ----------
def desktop_entry(background):
    q = lambda p: '"' + re.sub(r'[\\"`$]', lambda m: "\\" * (4 if m[0] == "\\" else 2) + m[0].replace("\\", ""), p).replace("%", "%%") + '"'
    exe = f"{q(sys.executable)} {q(os.path.join(HERE, 'tvcast_qt.py'))}" + (" --background" if background else "")
    return (f"[Desktop Entry]\nType=Application\nName=TV Cast\nComment={tr('Cast the screen to the LG TV and control it')}\n"
            f"Exec={exe}\nIcon=video-display\nTerminal=false\nCategories=AudioVideo;Video;Network;\n"
            "StartupNotify=false\nX-KDE-autostart-delay=3\nX-GNOME-Autostart-enabled=true\n")


def install_launcher():
    p = Path.home() / ".local/share/applications" / f"{APP_ID}.desktop"
    try: p.parent.mkdir(parents=True, exist_ok=True); p.write_text(desktop_entry(False))
    except OSError: pass


def fix_autostart():
    """Points an existing entry to this copy, in case the app moved. An entry the user removed stays removed."""
    p = Path.home() / ".config/autostart" / f"{APP_ID}.desktop"
    try:
        if p.is_file() and p.read_text() != desktop_entry(True): p.write_text(desktop_entry(True))
    except (OSError, ValueError): pass


def set_autostart(on):
    p = Path.home() / ".config/autostart" / f"{APP_ID}.desktop"
    try:
        if on: p.parent.mkdir(parents=True, exist_ok=True); p.write_text(desktop_entry(True))
        else: p.unlink(missing_ok=True)
    except OSError: pass


def glyph_color(): return theme_info()["fg"]


def glyph_icon(kind, color=None, px=22):
    """Playback icons and arrows drawn here, without an icon theme: 24x24 grid, solid color."""
    dpr = 2; pm = QPixmap(px * dpr, px * dpr); pm.setDevicePixelRatio(dpr); pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.scale(px / 24, px / 24)
    c = QColor(color or glyph_color()); p.setPen(Qt.PenStyle.NoPen); p.setBrush(c)
    tri = lambda *pts: p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in pts]))
    if kind == "play": tri((8, 5), (19, 12), (8, 19))
    elif kind == "pause": p.drawRoundedRect(6, 5, 4, 14, 1, 1); p.drawRoundedRect(14, 5, 4, 14, 1, 1)
    elif kind == "stop": p.drawRoundedRect(6, 6, 12, 12, 1.5, 1.5)
    elif kind == "rewind": tri((11, 6), (11, 18), (3, 12)); tri((20, 6), (20, 18), (12, 12))
    elif kind == "forward": tri((13, 6), (13, 18), (21, 12)); tri((4, 6), (4, 18), (12, 12))
    elif kind == "phone":
        pen = QPen(c, 2.0); pen.setCapStyle(Qt.PenCapStyle.RoundCap); p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush); p.drawRoundedRect(QRectF(7, 2.5, 10, 19), 2.2, 2.2)
        p.drawLine(QPointF(10.5, 18.3), QPointF(13.5, 18.3))
    elif kind == "palette":
        pen = QPen(c, 2.0); pen.setCapStyle(Qt.PenCapStyle.RoundCap); p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush); p.drawEllipse(QPointF(12, 12), 9, 9)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(c)
        for x, y in ((8, 10.5), (12, 7.5), (16, 10.5), (8.5, 15)): p.drawEllipse(QPointF(x, y), 1.5, 1.5)
    else:
        pen = QPen(c, 2.6); pen.setCapStyle(Qt.PenCapStyle.RoundCap); pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin); p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        lines = {"up": [((6.5, 15), (12, 9), (17.5, 15))], "down": [((6.5, 9), (12, 15), (17.5, 9))],
                 "left": [((15, 6.5), (9, 12), (15, 17.5))], "right": [((9, 6.5), (15, 12), (9, 17.5))],
                 "enter": [((19, 6), (19, 12), (6, 12)), ((10, 8), (6, 12), (10, 16))],
                 "backspace": [((9, 6), (20, 6), (20, 18), (9, 18), (3, 12), (9, 6)), ((12.5, 9.5), (16.5, 14.5)), ((16.5, 9.5), (12.5, 14.5))]}[kind]
        for pts in lines: p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in pts]))
    p.end(); return QIcon(pm)


def qr_pixmap(text, scale=8, quiet=4):
    """QR code: dark modules on white, with the quiet border that readers need."""
    m = qr_matrix(text); n = len(m); size = (n + 2 * quiet) * scale
    img = QImage(size, size, QImage.Format.Format_RGB32); img.fill(QColor("white")); p = QPainter(img)
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v: p.fillRect((x + quiet) * scale, (y + quiet) * scale, scale, scale, QColor("black"))
    p.end(); return QPixmap.fromImage(img)


class PhoneDialog(QDialog):
    """Connect the phone: turns the web access on or off and shows the QR code and the link. Reached from the header in any tab."""
    def __init__(self, win):
        super().__init__(win); self.win = win; self._shown_link = None; self.setWindowTitle(tr("Connect the phone")); self.setMinimumWidth(380)
        v = QVBoxLayout(self); v.setContentsMargins(22, 18, 22, 16); v.setSpacing(10)
        self.check = QCheckBox(tr("Allow access from the phone (browser)")); self.check.setChecked(True); self.check.toggled.connect(win.on_web); v.addWidget(self.check)
        self.title = QLabel(tr("Point the phone camera at the code")); self.title.setObjectName("tvname"); self.title.setAlignment(Qt.AlignmentFlag.AlignCenter); v.addWidget(self.title)
        self.sec = QCheckBox(tr("Secure link (HTTPS): needed for the gyroscope")); self.sec.setChecked(win.https_pref); self.sec.toggled.connect(self._sec); v.addWidget(self.sec)
        self.qr = QLabel(); self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter); self.qr.setMinimumHeight(250); v.addWidget(self.qr)
        self.host = QLabel(""); self.host.setAlignment(Qt.AlignmentFlag.AlignCenter); self.host.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); v.addWidget(self.host)
        self.hint = QLabel(""); self.hint.setObjectName("cap"); self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter); self.hint.setWordWrap(True); v.addWidget(self.hint)
        self.pc = QCheckBox(tr("Allow controlling this computer (HTTPS link only)")); self.pc.setChecked(win.pc_pref); self.pc.toggled.connect(win.set_pc_control); v.addWidget(self.pc)
        self.files = QCheckBox(tr("Allow opening and organizing files (HTTPS link only)")); self.files.setChecked(win.files_pref); self.files.toggled.connect(win.set_files); v.addWidget(self.files)
        self.files.setToolTip(tr("Home folder and USB drives, only on authorized phones. Hidden items never appear."))
        self.pcinfo = QLabel(""); self.pcinfo.setObjectName("cap"); self.pcinfo.setAlignment(Qt.AlignmentFlag.AlignCenter); self.pcinfo.setWordWrap(True); v.addWidget(self.pcinfo)
        h = QHBoxLayout(); self.copy = QPushButton(tr("Copy link")); self.copy.clicked.connect(win.copy_web_link)
        b = QPushButton(tr("Close")); b.clicked.connect(self.close); b.setAutoDefault(False); self.copy.setAutoDefault(False)
        h.addWidget(self.copy, 1); h.addWidget(b, 1); v.addLayout(h); self.refresh()

    def _sec(self, on): self.win.https_pref = on; self.win._save(); self.refresh()

    def refresh(self):
        web_on = bool(self.win.web); https_ok = web_on and bool(self.win.web.sport)
        self.sec.setEnabled(https_ok); self.sec.setToolTip("" if https_ok else tr("HTTPS unavailable (openssl missing or ports in use)"))
        link = self.win.web_link(); on = bool(link)
        self.pc.blockSignals(True); self.pc.setChecked(self.win.pc_pref); self.pc.blockSignals(False)
        self.files.blockSignals(True); self.files.setChecked(self.win.files_pref); self.files.blockSignals(False)
        self.pcinfo.setText(self.win.pc_status()); self.pcinfo.setVisible(bool(self.pcinfo.text()))
        for w in (self.qr, self.host, self.title): w.setVisible(on or w is self.qr)
        self.copy.setEnabled(on)
        if on:
            if link != self._shown_link: self._shown_link = link; self.qr.setPixmap(qr_pixmap(link, 6))
            self.host.setText(link.split("?")[0])
            self.hint.setText(tr("The phone must be on the same Wi-Fi network as the computer.\nThe code contains the access key: do not share it.")
                              + ("\n" + tr("The first time, the browser warns that the certificate is not trusted (it is the app's own): accept and continue.") if link.startswith("https") else "")
                              + ("\n" + tr("HTTPS unavailable right now: using the HTTP link.") if self.win.https_pref and not link.startswith("https") else ""))
        else:
            self._shown_link = None; self.qr.clear(); self.qr.setText(tr("Access turned off")); self.host.setText("")
            self.hint.setText(tr("Check the option above to create the QR code and the link."))

    def showEvent(self, ev): self.refresh(); super().showEvent(ev)


class ElideLabel(QLabel):
    """Single line: a long text is cut with an ellipsis instead of stretching the window. The whole text stays in the tooltip and in .full."""
    def __init__(self, text=""):
        super().__init__(); self.full = ""; self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred); self.setText(text)

    def setText(self, t):
        self.full = t; self.setToolTip(t); self._elide()

    def text(self): return self.full

    def _elide(self): QLabel.setText(self, self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideRight, max(20, self.width() - 2)))

    def resizeEvent(self, ev): super().resizeEvent(ev); self._elide()


class PointerPump(threading.Thread):
    """Queue of the virtual mouse: joins moves, scrolls and clicks that arrive too fast, 60 or more per second,
    and sends them to the TV in order from its own thread, without blocking the interface."""
    def __init__(self, win):
        super().__init__(daemon=True); self.win = win; self.cv = threading.Condition(); self.stop_ = False
        self.dx = self.dy = 0; self.sc = 0; self.clicks = []      # clicks: type and attempts that failed

    def feed(self, dx=0, dy=0, scroll=0, click=None):
        with self.cv:
            self.dx = max(-4000, min(4000, self.dx + dx)); self.dy = max(-4000, min(4000, self.dy + dy)); self.sc = max(-12, min(12, self.sc + scroll))
            if click and len(self.clicks) < 8: self.clicks.append((click, 0))
            self.cv.notify()

    def run(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.stop_ or self.dx or self.dy or self.sc or self.clicks)
                if self.stop_: return
                dx, dy, sc, clicks = self.dx, self.dy, self.sc, self.clicks
                self.dx = self.dy = self.sc = 0; self.clicks = []
            tv = self.win.tv
            if tv:
                fail = None
                def step(fn, *a, **k):
                    nonlocal fail
                    try: fn(*a, **k); return True
                    except Exception as e: fail = e; return False
                if dx or dy:
                    n = (max(abs(dx), abs(dy)) + 399) // 400  # steps of up to 400 px that add up to exactly dx, dy
                    for i in range(n): step(tv.mouse, dx * (i + 1) // n - dx * i // n, dy * (i + 1) // n - dy * i // n)
                if sc: step(tv.mouse, scroll=max(-6, min(6, sc)))
                lost = []
                for c, tries in clicks:      # a click that fails does not take the others with it, and returns to the queue once
                    ok = step(tv.mouse, click=True) if c == "left" else step(tv.button, c.upper()) if c in ("back", "home") else True
                    if not ok and not tries: lost.append((c, 1))      # the second failure drops it, and the warning was already shown
                if lost:
                    with self.cv:
                        self.clicks = lost + self.clicks
                if fail is not None: ui(self.win._key_err, fail)
            time.sleep(0.016)  # at most about 60 sends per second: the rest adds up and goes together

    def close(self):
        with self.cv: self.stop_ = True; self.cv.notify()


def pointer_gain(dx, dy, sens):
    """Simple acceleration: fast moves go further. The phone page uses the same formula."""
    sp = (dx * dx + dy * dy) ** 0.5
    return sens * (1 + min(sp, 30) / 30)


class PadWidget(QWidget):
    """Touch area of the virtual mouse: moving the mouse over it moves the TV cursor. Left clicks, right is Back,
    middle is Home and the wheel scrolls."""
    def __init__(self, win):
        super().__init__(); self.win = win; self.last = None; self.acc = 0.0; self.rx = self.ry = 0.0; self.setMouseTracking(True); self.setMinimumSize(360, 170)
        self.setCursor(Qt.CursorShape.CrossCursor); self.flash = 0

    def paintEvent(self, _e):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing); ti = theme_info(); ac = QColor(ti["ac"])
        fill = QColor(255, 255, 255, 22 if ti["dark"] else 120); p.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 150 if self.last is not None else 70), 2))
        p.setBrush(fill); p.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 16, 16)
        f = p.font(); f.setPointSizeF(f.pointSizeF() + 1); p.setFont(f); fg = QColor(ti["fg"]); fg.setAlpha(150); p.setPen(fg)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("Move the mouse here to move the TV cursor\n\nClick = click  ·  right button = Back\nmiddle button = Home  ·  wheel = scroll"))

    def enterEvent(self, e): self.last = None; self.rx = self.ry = 0.0; self.update()

    def leaveEvent(self, e): self.last = None; self.rx = self.ry = 0.0; self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self.last is not None:
            dx, dy = pos.x() - self.last.x(), pos.y() - self.last.y(); g = pointer_gain(dx, dy, self.win.mouse_sens)
            self.rx += dx * g; self.ry += dy * g; ix, iy = round(self.rx), round(self.ry)  # what is left, under 1 px, waits for the next move
            self.rx -= ix; self.ry -= iy
            if ix or iy: self.win.mouse_feed(dx=ix, dy=iy)
        self.last = pos

    def mousePressEvent(self, e):
        b = e.button(); self.win.mouse_feed(click={Qt.MouseButton.LeftButton: "left", Qt.MouseButton.RightButton: "back", Qt.MouseButton.MiddleButton: "home"}.get(b))

    def wheelEvent(self, e):
        self.acc += -e.angleDelta().y() / 120.0; n = int(self.acc); self.acc -= n
        if n: self.win.mouse_feed(scroll=n)


class PanelDialog(QDialog):
    """Dialog used as part of a tab: Esc must not hide it."""
    def reject(self): pass


class MouseDialog(PanelDialog):
    """Virtual mouse: the PC mouse or touchpad, or the buttons, move the TV cursor."""
    def __init__(self, win):
        super().__init__(win); self.win = win; self.setWindowTitle(tr("TV mouse")); self.setMinimumWidth(460)
        v = QVBoxLayout(self); v.setContentsMargins(16, 14, 16, 12); v.setSpacing(10)
        self.pad = PadWidget(win); v.addWidget(self.pad, 1)
        h = QHBoxLayout(); h.setSpacing(8)
        for txt, kind, fn in ((tr("Click"), None, lambda: win.mouse_feed(click="left")), (tr("Back"), None, lambda: win.mouse_feed(click="back")),
                              ("Home", None, lambda: win.mouse_feed(click="home")), ("", "up", lambda: win.mouse_feed(scroll=-1)), ("", "down", lambda: win.mouse_feed(scroll=1))):
            b = QPushButton(txt); b.setMinimumHeight(34); b.setAutoDefault(False); b.setDefault(False); b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.setAutoRepeat(bool(kind)); b.setAutoRepeatInterval(120); b.clicked.connect(lambda _c=False, fn=fn: fn())
            if kind: win._glyph(b, kind); b.setToolTip(tr("Scroll up") if kind == "up" else tr("Scroll down")); b.setMinimumWidth(44)
            h.addWidget(b, 0 if kind else 1)
        v.addLayout(h)
        h = QHBoxLayout(); h.addWidget(QLabel(tr("Speed"))); self.sl = QSlider(Qt.Orientation.Horizontal); self.sl.setRange(5, 40); self.sl.setValue(round(win.mouse_sens * 10))
        self.val = QLabel(f"{win.mouse_sens:.1f}×"); self.val.setMinimumWidth(36); self.sl.valueChanged.connect(self._sens); h.addWidget(self.sl, 1); h.addWidget(self.val); v.addLayout(h)
        self.hint = QLabel(""); self.hint.setObjectName("cap"); self.hint.setWordWrap(True); v.addWidget(self.hint); self.refresh()

    def _sens(self, n): self.win.mouse_sens = n / 10; self.val.setText(f"{n / 10:.1f}×"); self.win.save_later()

    def refresh(self):
        on = bool(self.win.tv); self.pad.setEnabled(on)
        self.hint.setText(tr("The cursor appears on the TV when you start moving.") if on else tr("Connect to the TV to use the mouse."))


class KbLine(QLineEdit):
    backspace_empty = pyqtSignal()

    def keyPressEvent(self, e):  # with the field empty, Backspace erases what was already on the TV
        if e.key() == Qt.Key.Key_Backspace and not self.text() and not self.hasSelectedText(): self.backspace_empty.emit(); return
        super().keyPressEvent(e)


class YTInput:
    """Types on the on-screen keyboard of the YouTube app, which ignores the system keyboard, with the remote arrows at about 1 s per letter.
    Requests go into a queue and the ones that pile up become a single one. ytkb explains the method."""
    MAX_JOB, MAX_QUEUE = 200, 40

    def __init__(self, win):
        self.win = win; self.q = queue.Queue(); self.typist = None; self.tv = None
        self.busy = False
        self.mirror = []        # keys that each character of the PC field made on the TV, 0 if dropped, so that erasing counts real keys
        threading.Thread(target=self._loop, daemon=True).start()

    def send(self, dele, ins, enter):
        if len(ins) > self.MAX_JOB or dele > self.MAX_JOB or self.q.qsize() >= self.MAX_QUEUE:
            self._drop(); return ui(self._fail, tr("Too much text for the YouTube keyboard: type less at a time"))
        self.q.put((dele, ins, enter))

    @staticmethod
    def merge(a, b):
        """a followed by b, as a single request of erase, insert and enter."""
        (da, ia, _), (db, ib, eb) = a, b
        return (da, ia[:len(ia) - db] + ib, eb) if db <= len(ia) else (da + db - len(ia), ib, eb)

    def _grab(self, tv):
        img = QImage.fromData(tv.capture())
        if img.isNull(): raise OSError(tr("invalid screen capture"))
        return img

    def _fail(self, msg):
        self.win.say_toast(msg)
        self.win.kb_reset()                         # the PC field no longer matches the one on the TV

    def _loop(self):
        while True:
            try: self._one()
            except Exception as e:                  # nothing may end this thread, or typing on YouTube would only work again after restarting the app
                self._drop(); self.mirror = []; ui(self._fail, tr("YouTube: unexpected error ({kind}: {error})", kind=type(e).__name__, error=str(e)[:60]))

    def _one(self):
        job = self.q.get()
        while not job[2]:                          # joins what is already waiting, up to an Enter
            try: job = self.merge(job, self.q.get_nowait())
            except queue.Empty: break
        tv = self.win.tv
        if tv is None: return ui(self.win.say_toast, tr("Not connected to the TV"))
        if tv is not self.tv:
            self.tv = tv; self.mirror = []
            self.typist = ytkb.Typist(tv, lambda t=tv: self._grab(t), settle=0.12, alive=lambda t=tv: self.win.tv is t and self.win.yt_mode())
        dele, ins, enter = job
        self.busy = True
        try: self._run(job)
        finally: self.busy = False

    def _run(self, job):
        tv = self.win.tv; dele, ins, enter = job
        keys = 0                                   # each erased character undoes the keys it made
        for _ in range(dele): keys += self.mirror.pop() if self.mirror else 1
        try:
            skipped = self.typist.run(keys, ins, enter)
        except ytkb.YTNotOpen:
            self._drop(); self.mirror = []; return ui(self._fail, tr("Open the YouTube search on the TV (Search field) to type"))
        except (ytkb.YTError, OSError) as e:
            self._drop(); self.mirror = []; return ui(self._fail, tr("YouTube: could not type ({error})", error=str(e)[:80]))
        self.mirror = [] if enter else self.mirror + [len(ytkb.normalize(c)[0]) for c in ins]
        if skipped: ui(self.win.say_toast, trn("{n} character without a key on the YouTube keyboard was ignored", "{n} characters without a key on the YouTube keyboard were ignored", skipped))

    def _drop(self):
        try:
            while True: self.q.get_nowait()
        except queue.Empty: pass


class KeyboardDialog(PanelDialog):
    """Live typing from the PC keyboard: each key becomes an erase or insert in the text field that has the focus on the TV."""
    def __init__(self, win):
        super().__init__(win); self.win = win; self.prev = ""; self.setWindowTitle(tr("TV keyboard")); self.setMinimumWidth(440)
        v = QVBoxLayout(self); v.setContentsMargins(18, 16, 18, 14); v.setSpacing(10)
        h = QHBoxLayout(); h.setSpacing(8)
        self.edit = KbLine(); self.edit.setPlaceholderText(tr("Type here to write on the TV")); self.edit.setMinimumHeight(38)
        f = self.edit.font(); f.setPointSizeF(f.pointSizeF() + 2); self.edit.setFont(f)
        self.edit.textEdited.connect(self._changed); self.edit.returnPressed.connect(self._enter); self.edit.backspace_empty.connect(lambda: self.win.send_text(1, ""))
        self.bdel = QPushButton(); self.bdel.setIcon(glyph_icon("backspace")); self.bdel.setIconSize(QSize(20, 20)); self.bdel.setToolTip(tr("Erase")); self.bdel.setMinimumSize(48, 38)
        self.bent = QPushButton(); self.bent.setIcon(glyph_icon("enter")); self.bent.setIconSize(QSize(20, 20)); self.bent.setToolTip("Enter"); self.bent.setMinimumSize(48, 38)
        win._glyphs += [(self.bdel, "backspace"), (self.bent, "enter")]
        self.bdel.clicked.connect(self._delete); self.bent.clicked.connect(self._enter)
        h.addWidget(self.edit, 1); h.addWidget(self.bdel); h.addWidget(self.bent); v.addLayout(h)
        self.hint = QLabel(""); self.hint.setObjectName("cap"); self.hint.setWordWrap(True); v.addWidget(self.hint)
        self.refresh()

    def _changed(self, new):  # sends only the difference, like the phone page
        old = self.prev; i = 0; m = min(len(old), len(new))
        while i < m and old[i] == new[i]: i += 1
        self.prev = new; self.win.send_text(len(old) - i, new[i:])

    def _enter(self): self.win.send_text(0, "", True); self.edit.clear(); self.prev = ""; self.edit.setFocus()

    def _delete(self):
        t = self.edit.text()
        if t: self.edit.setText(t[:-1]); self._changed(t[:-1])
        else: self.win.send_text(1, "")
        self.edit.setFocus()

    def refresh(self, was=None):
        kb = self.win.kb; on = bool(self.win.tv); self.edit.setEnabled(on); self.bdel.setEnabled(on); self.bent.setEnabled(on)
        if kb.get("focus") and was is False: self.edit.clear(); self.prev = ""  # a new field on the TV
        yt = self.win.yt_mode()
        self.hint.setText(tr("Connect to the TV to use the keyboard.") if not on else
                          tr("● Text field active on the TV: type above.") if kb.get("focus") else
                          tr("YouTube: open the search on the TV (Search field) and type here. The text is typed on the on-screen keyboard with the remote arrows, about 1 s per letter; letters without accents, numbers and some symbols. Enter searches.") if yt else
                          tr("Select a text field on the TV and type here (Enter sends). It works in fields of the system and of the TV browser (and in the YouTube search); other apps with their own keyboard do not receive the text."))
        self.hint.setStyleSheet("color:#2ec27e" if on and kb.get("focus") else "")

    def showEvent(self, ev): super().showEvent(ev); self.edit.setFocus()


def kodi_tile(im, side=192):
    """Menu icon of an add-on, a small white drawing on a translucent background like the ones of Elementum: crops the drawing and puts it large
    on a frame of solid color, readable in light and dark themes. Covers and colored logos come back unchanged."""
    if not im.hasAlphaChannel() or not 0.6 <= im.width() / max(1, im.height()) <= 1.7: return im
    sw = max(1, round(side * im.width() / im.height())); s = im.scaled(sw, side, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_RGBA8888)
    d = s.constBits().asstring(s.sizeInBytes()); al = d[3::4]; bg = al[sw + 1]          # RGBA: 4 bytes per pixel, no padding at the end of the line
    if bg > 200 or max(al) < bg + 60: return im
    top = bg + (max(al) - bg) * 3 // 4
    if any(a >= top and (min(c := d[i * 4:i * 4 + 3]) < 130 or max(c) - min(c) > 40) for i, a in enumerate(al)): return im      # it has color, so it is a logo
    lut = bytes(max(0, min(255, (a - bg) * 255 // (255 - bg))) for a in range(256)); al = al.translate(lut)
    ys = [y for y in range(side) if max(al[y * sw:(y + 1) * sw]) > 40]; xs = [x for x in range(sw) if max(al[x::sw]) > 40]
    if not xs: return im
    glyph = QImage(sw, side, QImage.Format.Format_ARGB32); glyph.fill(QColor("white")); glyph.setAlphaChannel(QImage(al, sw, side, sw, QImage.Format.Format_Alpha8))
    w, h = xs[-1] - xs[0] + 1, ys[-1] - ys[0] + 1; k = side * 0.6 / max(w, h); out = QImage(side, side, QImage.Format.Format_ARGB32); out.fill(0)
    q = QPainter(out); q.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform); q.setPen(Qt.PenStyle.NoPen); q.setBrush(QColor("#2f6690"))
    q.drawRoundedRect(QRectF(0, 0, side, side), side * 0.22, side * 0.22)
    q.drawImage(QRectF((side - w * k) / 2, (side - h * k) / 2, w * k, h * k), glyph, QRectF(xs[0], ys[0], w, h)); q.end(); return out


class SeekSlider(QSlider):
    """Clicking anywhere on the track goes to that point. `stepped` fires once after keys or the wheel settle."""
    stepped = pyqtSignal()

    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal); self._t = QTimer(self); self._t.setSingleShot(True); self._t.setInterval(400); self._t.timeout.connect(self.stepped)
        self.actionTriggered.connect(lambda _a: None if self.isSliderDown() else self._t.start())

    def waiting(self): return self._t.isActive()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            o = QStyleOptionSlider(); self.initStyleOption(o); h = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, o, QStyle.SubControl.SC_SliderHandle, self)
            if not h.contains(ev.position().toPoint()):
                self.setValue(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), int(ev.position().x() - h.width() / 2), self.width() - h.width(), o.upsideDown))
        super().mousePressEvent(ev)


def play_error(e): return {"ok": False, "error": str(e), "code": getattr(e, "code", "")}


class ElementumRow(QWidget):
    """Optional improvements for the Elementum of this computer. Offered once, and always available here afterwards. `elem` in the settings
    keeps the answer: "yes", "no" or nothing while it was not asked."""
    def __init__(self, win):
        super().__init__(); self.win = win; self.ask = None; self.what = ""; h = QHBoxLayout(self); h.setContentsMargins(0, 0, 0, 0); self.lbl = QLabel(""); self.lbl.setObjectName("cap"); self.lbl.setWordWrap(True)
        self.do = QPushButton(); self.do.clicked.connect(lambda: self.confirm("apply")); self.undo = QPushButton(tr("Undo")); self.undo.clicked.connect(lambda: self.confirm("undo"))
        h.addWidget(self.lbl, 1); h.addWidget(self.do); h.addWidget(self.undo); self.refresh()

    def refresh(self):
        st = self.win.elem_state(True); self.setVisible(bool(st))
        if self.ask and self.what not in (st or {}).get("can", ()): self.ask.close()          # already done from the phone
        if not st: return
        self.lbl.setText({"on": tr("Elementum: improvements applied."), "off": tr("Elementum: there are optional improvements for Brazilian Portuguese."), "old": tr("Elementum: there is a new version of the improvements."),
                          "other": tr("Elementum: the improvements do not work with the installed version.")}[st["state"]])
        self.do.setText(tr("Update…") if st["state"] == "old" else tr("Apply…")); self.do.setVisible("apply" in st["can"]); self.undo.setVisible("undo" in st["can"])

    def offer(self):
        """Asks once, and once more if an update of Elementum takes away what had been applied."""
        st = self.win.elem_state(True); said = tvcast.load_cfg().get("elem")
        if st and st["pt"] and st["state"] == "off" and said != "no": self.confirm("apply", tr("An update of Elementum removed the improvements. Apply them again?") if said == "yes" else "")

    def confirm(self, what, text=""):
        if self.ask: return self.ask.raise_()
        self.what = what; b = self.ask = QMessageBox(QMessageBox.Icon.Question, "Elementum", text or (tr("Apply the optional improvements to Elementum?") if what == "apply" else tr("Undo the improvements and go back to the original files of Elementum?")), parent=self.window())
        b.setInformativeText(tr("Elementum and Elementum Burst are add-ons by elgatito, under the MIT license, and are not part of TV Cast. The improvements revise the Brazilian Portuguese texts and show the countries in Portuguese, only in the copy installed on this computer. You can undo them at any time."))
        yes = b.addButton(tr("Apply") if what == "apply" else tr("Undo"), QMessageBox.ButtonRole.AcceptRole); b.addButton(tr("Not now"), QMessageBox.ButtonRole.RejectRole); b.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        def end(_):
            self.ask = None
            if b.clickedButton() is yes: self.win.say_toast(self.win.elem_run(what)[1])
            elif what == "apply" and (self.win.elem_state(True) or {}).get("state") == "off": tvcast.save_cfg(elem="no")
        b.finished.connect(end); b.open()


class PlayWidget(QWidget):
    """Play tab: sends a link, such as YouTube, a video site or a file address, or a file of the PC, for the TV to play by itself."""
    def __init__(self, win):
        super().__init__(); self.win = win; self.setObjectName("page"); self._drag = False
        v = QVBoxLayout(self); v.setContentsMargins(0, 8, 0, 0); v.setSpacing(8)
        cap = QLabel(tr("Play on the TV")); cap.setObjectName("cap"); v.addWidget(cap)
        h = QHBoxLayout(); self.link = QLineEdit(); self.link.setPlaceholderText(tr("Video link (YouTube, video site, file address)")); self.link.setClearButtonEnabled(True)
        self.go = QPushButton(tr("Play media")); self.fbtn = QPushButton(tr("File…"))
        self.sub = None; self.sbtn = QPushButton(tr("Subtitles…")); self.sbtn.clicked.connect(self.pick_sub)
        self.sbtn.setToolTip(tr("Chooses the .srt subtitles of the next file. If they are next to the video, with the same name, they are used automatically."))
        self.link.returnPressed.connect(self.go_clicked); self.go.clicked.connect(self.go_clicked); self.fbtn.clicked.connect(self.pick_file)
        h.addWidget(self.link, 1); h.addWidget(self.go); h.addWidget(self.sbtn); h.addWidget(self.fbtn); v.addLayout(h)
        self.title = QLabel(tr("Nothing playing")); f = self.title.font(); f.setPointSizeF(f.pointSizeF() + 2); f.setBold(True); self.title.setFont(f); self.title.setWordWrap(True); v.addWidget(self.title)
        self.stat = QLabel(""); self.stat.setObjectName("cap"); self.stat.setWordWrap(True); v.addWidget(self.stat)
        h = QHBoxLayout(); self.psublbl = QLabel(tr("Subtitle")); self.psub = QComboBox(); self._psub_busy = False; self._psub_key = None
        self.psub.currentIndexChanged.connect(lambda _i: self.pick_online_sub())
        h.addWidget(self.psublbl); h.addWidget(self.psub, 1); v.addLayout(h)
        self.psublbl.setVisible(False); self.psub.setVisible(False)
        h = QHBoxLayout(); self.paudlbl = QLabel(tr("Audio")); self.paud = QComboBox(); self._paud_key = None
        self.paud.activated.connect(lambda _i: self.ctl("audio", value=self.paud.currentData()))
        h.addWidget(self.paudlbl); h.addWidget(self.paud, 1); v.addLayout(h)
        self.paudlbl.setVisible(False); self.paud.setVisible(False)
        self.sl = SeekSlider(); self.sl.setRange(0, 1000); self.sl.stepped.connect(self.seek_released); self.sl.sliderPressed.connect(lambda: setattr(self, "_drag", True))
        self.sl.sliderReleased.connect(self.seek_released); self.tm = QLabel("0:00 / 0:00"); self.tm.setMinimumWidth(96)
        h = QHBoxLayout(); h.addWidget(self.sl, 1); h.addWidget(self.tm); v.addLayout(h)
        h = QHBoxLayout(); self.pp = QPushButton(tr("Pause")); self.stp = QPushButton(tr("Stop")); self.bk = QPushButton("−10 s"); self.fw = QPushButton("+10 s")
        self.prevb = QPushButton(tr("◀ Previous")); self.nextb = QPushButton(tr("Next ▶")); self.tokbtn = QPushButton(tr("Continue in Kodi"))
        self.pp.clicked.connect(self.toggle); self.stp.clicked.connect(lambda: self.ctl("stop"))
        self.bk.clicked.connect(lambda: self.skip(-10)); self.fw.clicked.connect(lambda: self.skip(10))
        self.prevb.clicked.connect(lambda: self.ctl("prev")); self.nextb.clicked.connect(lambda: self.ctl("next")); self.tokbtn.clicked.connect(lambda: self.ctl("to_kodi"))
        h.addWidget(self.prevb); h.addWidget(self.bk); h.addWidget(self.pp); h.addWidget(self.fw); h.addWidget(self.nextb); h.addWidget(self.stp); h.addWidget(self.tokbtn); h.addStretch(1); v.addLayout(h)
        for w in (self.prevb, self.nextb, self.tokbtn): w.setVisible(False)
        h = QHBoxLayout(); h.addWidget(QLabel(tr("Subtitle size on the TV"))); self.ssize = QSlider(Qt.Orientation.Horizontal)
        self.ssize.setRange(50, 200); self.ssize.setSingleStep(5); self.ssize.setFixedWidth(170)
        try: sv = int(tvcast.load_cfg().get("sub_scale", 100))
        except (TypeError, ValueError): sv = 100
        self.ssize.setValue(max(50, min(200, sv))); self.slbl = QLabel(""); self.slbl.setMinimumWidth(42)
        self.ssize.valueChanged.connect(self.sub_size_changed); self.sub_size_changed(self.ssize.value(), False)
        h.addWidget(self.ssize); h.addWidget(self.slbl); h.addStretch(1); v.addLayout(h)
        h = QHBoxLayout(); h.addWidget(QLabel(tr("Subtitle delay"))); self.sdelay = QDoubleSpinBox()
        self.sdelay.setLocale(QLocale(i18n.LANG)); self.sdelay.setGroupSeparatorShown(False); self.sdelay.setDecimals(1); self.sdelay.setRange(-playto.SUB_DELAY_MAX, playto.SUB_DELAY_MAX)
        self.sdelay.setSingleStep(0.5); self.sdelay.setSuffix(" s"); self.sdelay.setFixedWidth(130); self.sdelay.setKeyboardTracking(False)
        self.sdelay.setToolTip(tr("Positive: the subtitles appear later. Negative: earlier.\nIt goes back to zero when another video starts.\nType the seconds or use the arrows; Page Up and Page Down change 5 s."))
        try: dv = float(tvcast.load_cfg().get("sub_delay", 0))
        except (TypeError, ValueError): dv = 0.0
        self.sdelay.setValue(dv); self.dzero = QPushButton(tr("Reset")); self.dzero.clicked.connect(lambda: self.sdelay.setValue(0))
        self.sdelay.valueChanged.connect(self.sub_delay_changed); self.sub_delay_changed(self.sdelay.value(), False)
        h.addWidget(self.sdelay); h.addWidget(self.dzero); h.addStretch(1); v.addLayout(h)
        h = QHBoxLayout(); h.addWidget(QLabel(tr("Subtitle position"))); self.spos = QSlider(Qt.Orientation.Horizontal)
        self.spos.setRange(0, 40); self.spos.setSingleStep(1); self.spos.setFixedWidth(170)
        try: pv = int(tvcast.load_cfg().get("sub_pos", 0))
        except (TypeError, ValueError): pv = 0
        self.spos.setValue(max(0, min(40, pv))); self.plbl = QLabel(""); self.plbl.setMinimumWidth(42)
        self.spos.valueChanged.connect(self.sub_pos_changed); self.sub_pos_changed(self.spos.value(), False)
        h.addWidget(self.spos); h.addWidget(self.plbl); h.addStretch(1); v.addLayout(h)
        h = QHBoxLayout(); h.addWidget(QLabel(tr("Playback mode"))); self.pmode = QComboBox()
        for label, val in ((tr("Automatic (page; native if it stutters)"), "auto"), (tr("Page (subtitles and adjustments)"), "page"), (tr("Native player (smoother)"), "native")):
            self.pmode.addItem(label, val)
        mv = tvcast.load_cfg().get("play_mode", "auto")
        k = self.pmode.findData(mv if mv in ("auto", "page", "native") else "auto"); self.pmode.setCurrentIndex(k if k >= 0 else 0)
        self.pmode.currentIndexChanged.connect(lambda _i: self.play_mode_changed())
        h.addWidget(self.pmode, 1); v.addLayout(h)
        h = QHBoxLayout(); self.diagbtn = QPushButton(tr("Diagnostics…")); self.diagbtn.clicked.connect(self.show_diag); h.addWidget(self.diagbtn); h.addStretch(1); v.addLayout(h)
        hint = QLabel(tr("The video (YouTube and other sites) goes through the computer (yt-dlp/ffmpeg), without ads, and may take a few seconds to start. Protected movies (Netflix, Prime, Disney+) do not work here: use the app of the TV itself."))
        hint.setObjectName("cap"); hint.setWordWrap(True); v.addWidget(hint)
        if koditv.available():
            h = QHBoxLayout(); self.kst = QLabel(""); self.kst.setObjectName("cap"); self.kst.setWordWrap(True); self.kbtn = QPushButton(); self.kbtn.clicked.connect(self.kodi_install)
            self.kbtn.setToolTip(tr("With the add-on, playing a video in Kodi (local file or add-on media) opens it directly on the TV, and Kodi becomes the remote"))
            h.addWidget(self.kst, 1); h.addWidget(self.kbtn); v.addLayout(h); self.kodi_refresh(); self.elem = ElementumRow(self.win); v.addWidget(self.elem)
            self.downtv = QCheckBox(tr("Show the download progress on the TV when paused")); self.downtv.setChecked(tvcast.load_cfg().get("down_tv") is True)
            self.downtv.setToolTip(tr("Elementum videos: how much was downloaded, the speed and the time left. In the Kodi panel, the option is in the settings of the TV Cast add-on"))
            self.downtv.clicked.connect(lambda on: (self.win.player.set_down(tv=on), tvcast.save_cfg(down_tv=bool(on)), self.win._web_changed())); v.addWidget(self.downtv)
        v.addStretch(1); self.refresh()

    def showEvent(self, ev):
        super().showEvent(ev); self.refresh()
        if getattr(self, "elem", None): self.elem.refresh(); QTimer.singleShot(800, lambda: self.isVisible() and self.elem.offer())

    def kodi_refresh(self):
        st = kodilink.installed(); self.kbtn.setText(tr("Update the Kodi add-on") if st is False else tr("Install the Kodi add-on")); self.kbtn.setVisible(not st)
        self.kst.setText(tr("Kodi: add-on installed. To turn it on or off: Add-ons > My add-ons > Services > TV Cast.") if st else
                         tr("Kodi: there is a new version of the add-on.") if st is False else tr("Kodi: with the add-on, playing in Kodi opens the video on the TV."))

    def kodi_install(self):
        try: kodilink.install()
        except OSError as e: return self.win.say_toast(tr("Could not install the add-on: {error}", error=e))
        self.kodi_refresh(); self.win.say_toast(tr("Add-on copied. Restart Kodi and turn it on in Add-ons > My add-ons > Services > TV Cast"))

    @staticmethod
    def fmt(t): t = int(max(0, t)); return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"

    def sub_size_changed(self, val, save=True):
        self.slbl.setText(f"{int(val)}%")
        if getattr(self.win, "player", None): self.win.player.set_sub_scale(val / 100.0)
        if save: self.win.save_later("sub_scale", lambda: round(self.win.player.sub_scale * 100))

    def sub_delay_changed(self, val, save=True):
        val = round(val, 1); self.dzero.setEnabled(bool(val))
        if getattr(self.win, "player", None): self.win.player.set_sub_delay(val)
        if save: tvcast.save_cfg(sub_delay=val)

    def sub_pos_changed(self, val, save=True):
        self.plbl.setText(f"{int(val)}%")
        if getattr(self.win, "player", None): self.win.player.set_sub_pos(val)
        if save: self.win.save_later("sub_pos", lambda: int(self.win.player.sub_pos))

    def show_diag(self):
        log = "\n".join(self.win.player.diag()) or tr("No events recorded.")
        d = QDialog(self); d.setWindowTitle(tr("TV Cast: diagnostics")); d.resize(620, 400)
        v = QVBoxLayout(d); txt = QPlainTextEdit(); txt.setReadOnly(True); txt.setPlainText(log); v.addWidget(txt, 1)
        h = QHBoxLayout(); cp = QPushButton(tr("Copy")); cp.clicked.connect(lambda: QApplication.clipboard().setText(log)); cl = QPushButton(tr("Close")); cl.clicked.connect(d.accept)
        h.addStretch(1); h.addWidget(cp); h.addWidget(cl); v.addLayout(h); d.exec()

    def play_mode_changed(self):
        mode = self.pmode.currentData()
        if mode not in ("auto", "page", "native"): return
        if getattr(self.win, "player", None): self.win.player.set_play_mode(mode)
        tvcast.save_cfg(play_mode=mode)

    def busy(self, on): self.go.setEnabled(not on and bool(self.win.tv)); self.fbtn.setEnabled(not on and bool(self.win.tv)); self.go.setText(tr("Opening…") if on else tr("Play media"))

    def run(self, fn, *a):
        self.busy(True)
        def work():
            r = fn(*a)
            ui(self.done, r)
        bg(work)

    def done(self, r):
        self.busy(False)
        if not r.get("ok"): self._paud_key = None; self.win.say_toast(r.get("error", tr("Failed"))); self.stat.setText(r.get("error", ""))
        else:
            if r.get("kind") or r.get("title"): self.link.clear()
            if r.get("sub"): self.win.say_toast(tr("Sent with the subtitles {name}", name=r["sub"]))

    def go_clicked(self):
        t = self.link.text().strip()
        if t: self.run(lambda: self.win.play_action({"do": "play", "url": t}))

    def pick_sub(self):
        f, _ = QFileDialog.getOpenFileName(self, tr("Choose subtitles for the next file"), str(Path.home()), tr("Subtitles (*.srt)"))
        self.sub = f or None; self.sbtn.setText(tr("Subtitles ✓") if f else tr("Subtitles…"))
        if f: self.win.say_toast(tr("Subtitles chosen. Now click File… and choose the video."))

    def pick_file(self):
        f, _ = QFileDialog.getOpenFileName(self, tr("Choose video, audio or image"), str(Path.home()), tr("Media") + " (*.mp4 *.mkv *.avi *.mov *.ts *.webm *.mp3 *.m4a *.flac *.wav *.ogg *.jpg *.jpeg *.png);;" + tr("All files") + " (*)")
        if not f: return
        sub, self.sub = self.sub, None; self.sbtn.setText(tr("Subtitles…"))
        def work():
            try: return {"ok": True, **self.win.player.start(f, local=True, sub=sub)}
            except playto.PlayError as e: return play_error(e)
            except Exception as e: return {"ok": False, "error": tr("Unexpected failure: {error}", error=str(e)[:100])}
        self.run(work)

    def ctl(self, cmd, pos=None, index=None, value=None):
        d = {"do": "playctl", "cmd": cmd}
        if pos is not None: d["pos"] = pos
        if index is not None: d["index"] = index
        if value is not None: d["value"] = value
        bg(lambda: ui(self.done, self.win.play_action(d)))

    def pick_online_sub(self):
        if self._psub_busy: return
        idx = self.psub.currentData()
        if idx is not None: self.ctl("sub", index=int(idx))

    def toggle(self):
        self.ctl("play" if self.win.player.state()["state"] == "PAUSED" else "pause")

    def skip(self, d):
        st = self.win.player.state()
        if st["dur"] > 0: self.ctl("seek", max(0.0, min(st["dur"] - 2, st["pos"] + d)))

    def seek_released(self):
        self._drag = False; st = self.win.player.state()
        if st["dur"] > 0: self.ctl("seek", self.sl.value() / 1000 * st["dur"])

    def refresh(self):
        st = self.win.player.state(); on = bool(self.win.tv); act = st["active"]
        self.busy(False if on else False); self.go.setEnabled(on); self.fbtn.setEnabled(on)
        self.title.setText(st["title"] if act else tr("Nothing playing"))
        txt = {"LOADING": tr("Opening on the TV…"), "PLAYING": tr("Playing"), "PAUSED": tr("Paused"), "BUFFERING": tr("Loading…")}.get(st["state"], "") if act else ""
        if act and st["kind"] == "youtube": txt = tr("Playing in the YouTube app of the TV (use the TV remote to pause or skip)")
        orig = ""
        if act and st.get("origin"):
            plug = (st.get("plugin") or "").strip()
            if plug:
                plug = plug.split("/")[0]
                for pre in ("plugin.video.", "plugin."):
                    if plug.startswith(pre): plug = plug[len(pre):]; break
                plug = plug.replace("_", " ").replace(".", " ").title()
            orig = tr("Via {name}", name=st["origin"]) + (f" · {plug}" if plug else "")
        if act and orig: txt = orig + (" — " + txt if txt else "")
        self.stat.setText(txt if act else (st["error"] or (tr("Connect to the TV to play.") if not on else "")))
        kodi = bool(act and st.get("origin"))
        for w in (self.link, self.go, self.fbtn): w.setEnabled(on and not kodi)
        self.sbtn.setVisible(not kodi); self.sbtn.setEnabled(on and not kodi)
        self.tokbtn.setVisible(kodi); self.tokbtn.setEnabled(kodi)
        nav = bool(kodi and (st.get("has_next") or st.get("has_prev")))
        self.prevb.setVisible(nav); self.nextb.setVisible(nav)
        self.prevb.setEnabled(bool(st.get("has_prev"))); self.nextb.setEnabled(bool(st.get("has_next")))
        if "sub_scale" in st:
            sc = max(50, min(200, int(st.get("sub_scale") or 100)))
            if self.ssize.value() != sc:
                self.ssize.blockSignals(True); self.ssize.setValue(sc); self.ssize.blockSignals(False); self.slbl.setText(f"{sc}%")
            dl = round(float(st.get("sub_delay") or 0), 1)
            if self.sdelay.value() != dl and not (self.sdelay.hasFocus() and self.sdelay.lineEdit().isModified()):      # does not erase what is being typed
                self.sdelay.blockSignals(True); self.sdelay.setValue(dl); self.sdelay.blockSignals(False); self.dzero.setEnabled(bool(dl))
            ps = max(0, min(40, int(st.get("sub_pos") or 0)))
            if self.spos.value() != ps:
                self.spos.blockSignals(True); self.spos.setValue(ps); self.spos.blockSignals(False); self.plbl.setText(f"{ps}%")
        if "play_mode" in st:
            k = self.pmode.findData(st.get("play_mode"))
            if k >= 0 and self.pmode.currentIndex() != k:
                self.pmode.blockSignals(True); self.pmode.setCurrentIndex(k); self.pmode.blockSignals(False)
        subs = st.get("subs") or []; selsub = st.get("sub") or {}
        show_sub = bool(act and st.get("origin") and subs)
        self.psublbl.setVisible(show_sub); self.psub.setVisible(show_sub)
        if show_sub:
            cur = selsub.get("index") if selsub.get("on") else -1
            want = tuple((i, x.get("lang") or "", x.get("name") or "") for i, x in enumerate(subs))
            if self._psub_key != (want, cur):
                self._psub_key = (want, cur); self._psub_busy = True
                self.psub.clear(); self.psub.addItem(tr("No subtitles"), -1)
                for i, lang, nm in want:
                    self.psub.addItem(" · ".join(t for t in (lang, nm) if t) or tr("Track {n}", n=i + 1), i)
                k = self.psub.findData(cur if isinstance(cur, int) else -1)
                self.psub.setCurrentIndex(k if k >= 0 else 0)
                self._psub_busy = False
        auds = (st.get("audios") or []) if act else []; akey = (tuple((x["id"], x["name"]) for x in auds), st.get("audio"))
        self.paudlbl.setVisible(bool(auds)); self.paud.setVisible(bool(auds))
        if self._paud_key != akey:
            self._paud_key = akey; self.paud.clear()
            for i, nm in akey[0]: self.paud.addItem(nm, i)
            self.paud.setCurrentIndex(self.paud.findData(akey[1]))
        seekable = act and st["dur"] > 0 and st["kind"] not in ("youtube", "image")
        self.sl.setEnabled(bool(seekable)); self.bk.setEnabled(bool(seekable)); self.fw.setEnabled(bool(seekable)); self.pp.setEnabled(act and st["kind"] not in ("youtube", "image")); self.stp.setEnabled(act)
        self.pp.setText(tr("Resume") if st["state"] == "PAUSED" else tr("Pause"))
        if seekable: self.sl.setSingleStep(max(1, round(10000 / st["dur"]))); self.sl.setPageStep(max(1, round(60000 / st["dur"])))
        if not self._drag and not self.sl.waiting(): self.sl.setValue(int(st["pos"] / st["dur"] * 1000) if act and st["dur"] > 0 else 0)
        self.tm.setText(f'{self.fmt(st["pos"])} / {self.fmt(st["dur"])}' if act and st["dur"] > 0 else (self.fmt(st["pos"]) if act and st["kind"] not in ("youtube", "image") else ""))


class ReceiveWidget(QWidget):
    """Receive tab: the PC becomes an AirPlay receiver, where iPhone, iPad and Mac mirror the screen or play audio."""
    def __init__(self, win):
        super().__init__(); self.win = win; self.setObjectName("page"); self._loading = True
        raw = tvcast.load_cfg().get("airrx"); o = airrecv.clean(raw); self._pin = o["pin"]; self._applied = None
        v = QVBoxLayout(self); v.setContentsMargins(0, 8, 0, 0); v.setSpacing(8)
        cap = QLabel(tr("AirPlay receiver (iPhone, iPad and Mac)")); cap.setObjectName("cap"); v.addWidget(cap)
        self.on = QCheckBox(tr("Receive AirPlay on this computer (turns on with the app)")); self.on.setChecked(o["on"]); v.addWidget(self.on)
        g = QGridLayout(); g.setHorizontalSpacing(10); g.setVerticalSpacing(8); v.addLayout(g)
        self.name = QLineEdit(o["name"]); self.name.setMaxLength(40)
        self.audio = QComboBox(); self.audio.addItem(tr("System default output"), ""); self.audio.addItem(tr("No audio"), "0")
        self._sinks([], o["audio"])
        self.video = QComboBox(); self.video.addItem(tr("Video window"), True); self.video.addItem(tr("Audio only"), False); self.video.setCurrentIndex(0 if o["video"] else 1)
        self.fps = QComboBox(); self.fps.addItem(tr("30 frames/s"), 30); self.fps.addItem(tr("60 frames/s"), 60); self.fps.setCurrentIndex(1 if o["fps"] == 60 else 0)
        self.pin = QLineEdit(o["pin"]); self.pin.setMaxLength(4); self.pin.setPlaceholderText(tr("empty = no PIN")); self.pin.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,4}")))
        for r, (t, w) in enumerate(((tr("Name in the AirPlay list"), self.name), (tr("Audio output"), self.audio), (tr("Video"), self.video), (tr("Maximum rate"), self.fps), (tr("4-digit PIN"), self.pin))):
            g.addWidget(QLabel(t), r, 0); g.addWidget(w, r, 1)
        g.setColumnStretch(1, 1)
        self.fs = QCheckBox(tr("Open in full screen")); self.reg = QCheckBox(tr("Remember paired devices (do not ask for the PIN again)"))
        self.nohold = QCheckBox(tr("A new device takes the place of the connected one")); self.taper = QCheckBox(tr("Softer volume (iPhone volume curve)"))
        for w, key in ((self.fs, "fs"), (self.reg, "reg"), (self.nohold, "nohold"), (self.taper, "taper")): w.setChecked(o[key]); v.addWidget(w)
        h = QHBoxLayout(); self.kick = QPushButton(tr("Disconnect device")); self.kick.clicked.connect(self.disconnect_all); h.addWidget(self.kick); h.addStretch(1); v.addLayout(h)
        self.stat = QLabel(""); self.stat.setWordWrap(True); v.addWidget(self.stat)
        note = QLabel(tr("Mirrors the screen, plays the audio and (in the YouTube app) the video coming from the iPhone. iOS content with DRM (Apple TV app and streaming services) does not appear: only the audio. Apple devices see this computer in the AirPlay list, on the same Wi-Fi network.\nMiracast (Windows/Android \"Cast\") is not supported: Linux has no Miracast receiver that works without dropping the Wi-Fi."))
        note.setObjectName("cap"); note.setWordWrap(True); v.addWidget(note); v.addStretch(1)
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(700); self._timer.timeout.connect(self.apply)
        for w in (self.on, self.fs, self.reg, self.nohold, self.taper): w.toggled.connect(self._changed)
        for w in (self.audio, self.video, self.fps): w.currentIndexChanged.connect(self._changed)
        for w in (self.name, self.pin): w.textEdited.connect(self._changed)
        self._loading = False; self.refresh()
        if o["on"]: QTimer.singleShot(1500, self.apply)

    def _sinks(self, found, want=None):
        """Lists the outputs. The chosen one stays in the list even while it is not connected."""
        want = self.audio.currentData() if want is None else want; busy, self._loading = self._loading, True
        while self.audio.count() > 2: self.audio.removeItem(2)
        for n, d in found: self.audio.addItem(d, n)
        if self.audio.findData(want) < 0: self.audio.addItem(tr("{name} (unavailable right now)", name=want), want)
        self.audio.setCurrentIndex(self.audio.findData(want)); self._loading = busy

    def showEvent(self, ev): super().showEvent(ev); bg(lambda: ui(self._sinks, airrecv.audio_sinks()))

    def _pin_short(self): return 0 < len(self.pin.text()) < 4

    def opts(self):
        """An incomplete PIN keeps the previous one. Only an empty field means no PIN."""
        return airrecv.clean({"on": self.on.isChecked(), "name": self.name.text(), "pin": self._pin if self._pin_short() else self.pin.text(), "fs": self.fs.isChecked(),
                              "audio": self.audio.currentData(), "video": self.video.currentData(), "reg": self.reg.isChecked(), "nohold": self.nohold.isChecked(),
                              "fps": self.fps.currentData(), "taper": self.taper.isChecked()})

    def _changed(self, *_):
        if not self._loading: self._timer.start()      # joins several changes in a row before restarting the receiver

    def apply(self):
        o = self.opts(); a = self.win.airrx
        if self._pin_short() and o == self._applied: return self.refresh()      # nothing else changed: do not drop who is connected
        self._pin = o["pin"]; self._applied = o
        try: tvcast.save_cfg(airrx=o)
        except Exception: pass
        if o["on"]: a.restart(o)
        else: a.stop()
        self.refresh()

    def disconnect_all(self):
        if self.win.airrx.state()["running"]: self.win.airrx.restart(); self.refresh()

    def refresh(self):
        a = self.win.airrx; st = a.state(); o = self.opts()
        if not a.available(): t = tr("UxPlay is not installed. See airplay-rx/README.md to build it (once).")
        elif st["error"] and not st["running"]: t = tr("Error: {error}", error=st["error"])
        elif st["running"]:
            if st["clients"] or st["device"]:
                t = tr("Connected: {name}", name=(st["device"] or tr("device")) + (f' ({st["model"]})' if st["model"] else ""))
            else: t = tr('Waiting for connections as "{name}".', name=o["name"]) + (f' PIN: {o["pin"]}' if o["pin"] else "")
            if st["error"]: t += "\n" + st["error"]
        else: t = tr("Turned off.")
        if self._pin_short(): t += "\n" + tr("The PIN needs 4 digits.") + " " + (tr("The previous one is still in use.") if o["pin"] else tr("For now, the receiver has no PIN."))
        self.stat.setText(t); self.kick.setEnabled(st["running"] and bool(st["clients"] or st["device"]))
        self.on.setEnabled(a.available() or self.on.isChecked())


class ScreenDialog(QDialog):
    """See the TV screen: a single capture, or live with captures in sequence, about 5 per second. Stops by itself on close or after 5 minutes."""
    MAX_LIVE = 300

    def __init__(self, win):
        super().__init__(win); self.win = win; self.setWindowTitle(tr("See the TV")); self.jpg = None; self.live = False; self.gen = 0
        v = QVBoxLayout(self); self.img = QLabel(tr("Click Capture or Live")); self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setMinimumSize(480, 270); self.img.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding); v.addWidget(self.img, 1)
        h = QHBoxLayout(); self.shot = QPushButton(tr("Capture")); self.shot.clicked.connect(self.capture_once)
        self.livebtn = QPushButton(tr("Live")); self.livebtn.setCheckable(True); self.livebtn.toggled.connect(self.set_live)
        sv = QPushButton(tr("Save…")); sv.clicked.connect(self.save); cp = QPushButton(tr("Copy")); cp.clicked.connect(self.copy)
        for b in (self.shot, self.livebtn, sv, cp): h.addWidget(b)
        self.stat = QLabel(""); self.stat.setObjectName("cap"); h.addWidget(self.stat, 1); v.addLayout(h); self.resize(720, 460)

    def _err(self, gen, msg):
        self.shot.setEnabled(True)
        if gen != self.gen: return
        self.stat.setText(tr("Failed: {error}", error=msg[:70])); self.livebtn.setChecked(False)

    def _show(self, gen, jpg):
        self.shot.setEnabled(True)
        if gen != self.gen: return
        pm = QPixmap(); 
        if pm.loadFromData(jpg):
            self.jpg = jpg; self._pm = pm; self._paint(); self.stat.setText(time.strftime("%H:%M:%S") + (" · " + tr("live") if self.live else ""))

    def _paint(self):
        pm = getattr(self, "_pm", None)
        if pm: self.img.setPixmap(pm.scaled(self.img.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation))

    def resizeEvent(self, ev): super().resizeEvent(ev); self._paint()

    def capture_once(self):
        self.shot.setEnabled(False); gen = self.gen
        def run():
            try: jpg = self.win.capture_jpeg(0)
            except Exception as e: return ui(self._err, gen, str(e))
            ui(self._show, gen, jpg)
        bg(run)

    def set_live(self, on):
        self.gen += 1; self.live = on
        if not on: return
        gen = self.gen
        def loop():
            t0 = time.time()
            while self.gen == gen and self.live and time.time() - t0 < self.MAX_LIVE:
                t = time.time()
                try: jpg = self.win.capture_jpeg(0)
                except Exception as e: return ui(self._err, gen, str(e))
                ui(self._show, gen, jpg); time.sleep(max(0.0, 0.2 - (time.time() - t)))
            if self.gen == gen: ui(self.livebtn.setChecked, False)
        bg(loop)

    def save(self):
        if not self.jpg: return
        d = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)); d = d if d.is_dir() else Path.home()
        f, _ = QFileDialog.getSaveFileName(self, tr("Save capture"), str(d / time.strftime("tv-%Y%m%d-%H%M%S.jpg")), tr("JPEG image (*.jpg)"))
        if f:
            try: Path(f).write_bytes(self.jpg)
            except OSError as e: self.stat.setText(tr("Not saved: {error}", error=str(e)[:60]))

    def copy(self):
        if getattr(self, "_pm", None): QApplication.clipboard().setPixmap(self._pm); self.stat.setText(tr("Image copied"))

    def hideEvent(self, ev): self.gen += 1; self.live = False; self.livebtn.setChecked(False); super().hideEvent(ev)


class TvInfoDialog(QDialog):
    """What the TV lets us read, the sound output, and closing the app in the foreground."""
    def __init__(self, win):
        super().__init__(win); self.win = win; self.setWindowTitle(tr("TV information")); v = QVBoxLayout(self)
        self.txt = QLabel(""); self.txt.setTextFormat(Qt.TextFormat.PlainText); self.txt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); v.addWidget(self.txt)
        f = QFormLayout(); self.out = QComboBox()
        for k, t in SOUND_OUT.items(): self.out.addItem(t, k)
        self.out.activated.connect(self._out); f.addRow(tr("Sound output"), self.out); v.addLayout(f)
        h = QHBoxLayout(); rb = QPushButton(tr("Refresh")); rb.clicked.connect(self.refresh); self.closebtn = QPushButton(tr("Close the app in the foreground"))
        self.closebtn.clicked.connect(lambda: self._do({"do": "closeapp"})); h.addWidget(rb); h.addWidget(self.closebtn); v.addLayout(h)
        self.resize(420, 300)

    def _do(self, d):
        try: r = self.win.call_ui(lambda: self.win.action(d))
        except Exception as e: r = {"ok": False, "error": str(e)}
        if not r.get("ok"): self.win.say_toast(r.get("error") or tr("Not possible")); return False
        return True

    def _out(self, i):
        if not self._do({"do": "soundout", "output": self.out.itemData(i)}): self.refresh()

    def refresh(self):
        self.txt.setText(tr("Reading from the TV…"))
        def run():
            try: d = self.win.tv_info()
            except Exception as e: return ui(self.txt.setText, tr("Could not read: {error}", error=str(e)[:80]))
            ui(self._fill, d)
        bg(run)

    def _fill(self, d):
        self.txt.setText(info_text(d)); i = self.out.findData(d.get("sound_output")); 
        if i >= 0: self.out.setCurrentIndex(i)

    def showEvent(self, ev): super().showEvent(ev); self.refresh()


def friendly_err(e):
    """An error of the TV, such as "401 insufficient permissions", in plain language."""
    s = str(e); l = s.lower()
    if "401" in l or "insufficient permission" in l: return tr("The TV does not allow this to external apps.")
    if "403" in l or "access denied" in l: return tr("The TV denied access to this function.")
    if "404" in l or "no such service" in l: return tr("This TV does not have this function.")
    if "500" in l or "application error" in l: return tr("The TV could not do it now (maybe the right app needs to be open).")
    if isinstance(e, TimeoutError) or "timeout" in l: return tr("The TV did not answer.")
    return s[:100]


def info_text(d):
    """Readable summary of what the TV tells, as plain text."""
    p = d.get("picture") or {}
    rows = [(tr("Model"), d.get("model")), (tr("State"), POWER_TXT.get(d.get("power"), d.get("power"))), (tr("App in the foreground"), d.get("fg")),
            (tr("Volume"), (tr("{n} (muted)", n=d["volume"]) if d.get("mute") else str(d["volume"])) if d.get("volume") is not None else None),
            (tr("Sound mode"), SOUND_MODE_TXT.get(d.get("sound_mode"), d.get("sound_mode"))), (tr("Audio/video sync"), d.get("av_sync")),
            (tr("Brightness / contrast / color"), " / ".join(str(p.get(k)) for k in ("brightness", "contrast", "color")) if p else None),
            (tr("Backlight"), p.get("backlight")), (tr("Energy saving"), p.get("energySaving")), (tr("Country"), d.get("country")), (tr("Time zone"), d.get("tz"))]
    return "\n".join(f"{k}: {v}" for k, v in rows if v not in (None, "")) + "\n\n" + tr("(The TV does not allow external apps to change the picture or the sound mode.)")


def language_name(code):
    """The name of a language in that language. Its translation file has it under the key "English"."""
    return i18n.texts(code, "desktop").get("English", code) if code != "en" else "English"


class AppearanceDialog(QDialog):
    """Color theme, background opacity and language. Colors change right away, also on the phone page."""
    def __init__(self, win):
        super().__init__(win); self.win = win; self.setWindowTitle(tr("Appearance")); self.setMinimumWidth(380)
        v = QVBoxLayout(self); v.setContentsMargins(18, 16, 18, 14); v.setSpacing(10)
        v.addWidget(QLabel(tr("Color theme")))
        self.combo = QComboBox()
        for k, t in THEMES.items():
            pm = QPixmap(14, 14); pm.fill(Qt.GlobalColor.transparent); p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing)
            c = QColor(t["ac"]) if t["ac"] else QColor("#9aa0a6"); p.setBrush(c); p.setPen(QColor(0, 0, 0, 60)); p.drawEllipse(1, 1, 12, 12); p.end()
            self.combo.addItem(QIcon(pm), t["name"], k)
        self.combo.setCurrentIndex(max(0, self.combo.findData(TH["key"]))); self.combo.activated.connect(self._theme); v.addWidget(self.combo)
        v.addWidget(QLabel(tr("Background opacity")))
        h = QHBoxLayout(); self.sl = QSlider(Qt.Orientation.Horizontal); self.sl.setRange(60, 100); self.sl.setValue(TH["opacity"])
        self.pct = QLabel(f"{TH['opacity']}%"); self.pct.setMinimumWidth(38); self.sl.valueChanged.connect(self._opacity)
        h.addWidget(self.sl, 1); h.addWidget(self.pct); v.addLayout(h)
        hint = QLabel(tr("The higher it is, the less you see of what is behind the window.")); hint.setObjectName("cap"); v.addWidget(hint)
        v.addWidget(QLabel(tr("Language"))); self.lang = QComboBox(); self.lang.addItem(tr("Automatic"), "auto")
        for code in i18n.languages(): self.lang.addItem(language_name(code), code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(i18n.choice()))); self.lang.activated.connect(self._lang); v.addWidget(self.lang)
        hint = QLabel(tr("The language changes after you restart TV Cast.")); hint.setObjectName("cap"); v.addWidget(hint)
        b = QPushButton(tr("Close")); b.clicked.connect(self.accept); v.addWidget(b)

    def _lang(self, _i): tvcast.save_cfg(lang=self.lang.currentData())

    def _apply(self): apply_theme(QApplication.instance()); self.win.retheme(); self.win._save()

    def _theme(self, _i): TH["key"] = self.combo.currentData(); self._apply()

    def _opacity(self, val): TH["opacity"] = val; self.pct.setText(f"{val}%"); self.win.centralWidget().update(); self.win.save_later()


class Win(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TV Cast"); self._glyphs = []
        scr = QGuiApplication.primaryScreen(); avail = scr.availableGeometry().height() if scr else 768
        self.resize(600, max(420, min(680, avail - 44))); self.setMinimumHeight(420)  # never taller than the screen, with room for the title bar and the panel
        self.tv = None; self.cast = None; self._lock = False; self.inputs = []; self.tray = None
        self.err_seq = 0; self.err_msg = ""; self._cap_lock = threading.Lock(); self._cap = None; self._info_lock = threading.Lock(); self._info = None; self.scrdlg = None; self.infodlg = None
        self.fav = []; self.recent = []; self._raw_apps = []; self.gsc_seeded = False
        self.fg = None; self.fg_seen = False; self.launch = {}; self.apps_order = []; self._icons = {}; self._icon_ver = {}; self.kb = {"focus": False, "type": ""}
        self._probe_n = 0; self._cast_live = False; self.cast_stopping = False; self.web = None
        self._recon = None; self._tv_power = None; self._tv_left = None; self._netlog = None
        self.onpower = ""; self.onpower_label = ""; self._tv_was_off = False; self._down_since = self._down_last = 0.0
        self.files_pref = True; self.files = pcfiles.Files(play=self._play_file)
        self.pc_pref = False; self.pc_key = ""; self.pc = pcremote.PcControl(lambda: ui(self._pc_changed)); self.pwatch = pwfocus.PasswordWatch(); self.pw_pref = self.a11y_mine = False; self.pcgate = pcremote.PairGate(); self.pcask = None
        self._port = (0.0, None); self._scr_lock = threading.Lock(); self._desk = False; self._desk_t = 0.0; self._media_app = ""; self._desk_prev = str(tvcast.load_cfg().get("pc_prim") or "")
        self.pc.tv_out = lambda: (self.tv_port() or ("", 0))[0]; self.pc.tv_on = lambda: bool(self.tv) and self.on_pc_screen(); self.pc_favs = None; self._pc_icons = {}
        self.state = "idle"; self._busy = False; self._auto = True; self._retry_n = 0; self._quitting = False
        self._retry = QTimer(self); self._retry.setSingleShot(True); self._retry.timeout.connect(lambda: self.start_connect(False))
        self._voltimer = QTimer(self); self._voltimer.setSingleShot(True); self._voltimer.timeout.connect(self._send_vol)
        self._late = {}; self._latetimer = QTimer(self); self._latetimer.setSingleShot(True); self._latetimer.timeout.connect(self._save_late)
        cfg = tvcast.load_cfg(); g = cfg.get("gui", {})
        ms = g.get("mouse_sens"); self.mouse_sens = float(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) and 0.5 <= ms <= 4 else 1.5
        self.pump = PointerPump(self); self.pump.start(); self._play_init()
        self.ytin = YTInput(self)
        def screens(*_): self._port = (0.0, None); self._web_changed(); self.refresh_tray()          # HDMI cable plugged in or removed
        QGuiApplication.instance().screenAdded.connect(screens); QGuiApplication.instance().screenRemoved.connect(screens)
        self._pwa_icons = {}
        self.https_pref = bool(g.get("https", False))  # the link and QR code of the phone use HTTPS, which the gyroscope needs

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        root = Glass(); self.setCentralWidget(root); v = QVBoxLayout(root); v.setContentsMargins(14, 10, 14, 8); v.setSpacing(8)
        hero = QFrame(); hero.setObjectName("hero"); hl = QHBoxLayout(hero); hl.setContentsMargins(14, 8, 14, 8); hl.setSpacing(12)
        ic = QLabel(); ic.setPixmap(QIcon.fromTheme("video-television", QIcon.fromTheme("video-display")).pixmap(40, 40)); hl.addWidget(ic)
        col = QVBoxLayout(); col.setSpacing(2)
        nm = QLabel(tr("LG TV")); nm.setObjectName("tvname"); col.addWidget(nm)
        row = QHBoxLayout(); row.setSpacing(6)
        self.dot = QLabel("●"); self.status = ElideLabel(tr("Disconnected"))
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop); row.addWidget(self.status, 1); col.addLayout(row)
        hl.addLayout(col, 1)
        self.ip = QLineEdit(cfg.get("ip", "")); self.ip.setPlaceholderText(tr("IP (empty = search)")); self.ip.setFixedWidth(138)
        self.ip.setClearButtonEnabled(True); self.ip.returnPressed.connect(self.on_connect)
        self.conn = QPushButton(tr("Connect")); self.conn.clicked.connect(self.on_connect); self.conn.setMinimumHeight(32)
        self.phonedlg = PhoneDialog(self); self.webon = self.phonedlg.check
        self.phonebtn = QPushButton(); self.phonebtn.setToolTip(tr("Connect the phone (QR code and link)")); self.phonebtn.setFixedSize(38, 32)
        self._glyph(self.phonebtn, "phone"); self.phonebtn.clicked.connect(self.open_phone)
        self.appbtn = QPushButton(); self.appbtn.setToolTip(tr("Appearance: color theme and background opacity")); self.appbtn.setFixedSize(38, 32)
        self._glyph(self.appbtn, "palette"); self.appbtn.clicked.connect(self.open_appearance)
        hl.addWidget(self.ip); hl.addWidget(self.conn); hl.addWidget(self.phonebtn); hl.addWidget(self.appbtn); v.addWidget(hero)
        self.busybar = QProgressBar(); self.busybar.setRange(0, 0); self.busybar.setFixedHeight(4); self.busybar.setTextVisible(False)
        self.busybar.hide(); v.addWidget(self.busybar)

        self.tabs = QTabWidget(); self.tabs.setDocumentMode(True); self.tabs.tabBar().setDrawBase(False); self.tabs.tabBar().setExpanding(False); v.addWidget(self.tabs, 1)
        self.tabs.addTab(self.scrolled(self.page_cast()), QIcon.fromTheme("video-display"), tr("Cast"))
        self.tabs.addTab(self.scrolled(self.page_control()), QIcon.fromTheme("input-gaming"), tr("Remote"))
        self.tabs.addTab(self.page_apps(), QIcon.fromTheme("view-grid"), tr("Apps"))
        # virtual keyboard and mouse inside the window, as parts of a tab
        self.kbdlg = KeyboardDialog(self); self.mousedlg = MouseDialog(self)
        km = QWidget(); km.setObjectName("page"); kl = QVBoxLayout(km); kl.setContentsMargins(0, 8, 0, 0); kl.setSpacing(8)
        for title, d in ((tr("Keyboard"), self.kbdlg), (tr("Mouse"), self.mousedlg)):
            d.setWindowFlags(Qt.WindowType.Widget); d.setMinimumWidth(0); d.setAutoFillBackground(False); d.setStyleSheet("QDialog { background: transparent; }")
            d.layout().setContentsMargins(2, 0, 2, 0)
            cap = QLabel(title); cap.setObjectName("cap"); kl.addWidget(cap); kl.addWidget(d, 1 if d is self.mousedlg else 0)
        self.km_tab = self.scrolled(km); self.tabs.addTab(self.km_tab, QIcon.fromTheme("input-keyboard"), tr("Keyboard/mouse"))
        self.airrx = airrecv.AirReceiver(lambda: ui(self._airrx_changed))
        self.rxtab = ReceiveWidget(self); self.tabs.addTab(self.scrolled(self.rxtab), QIcon.fromTheme("network-wireless"), tr("Receive"))
        self.playtab = PlayWidget(self); self.tabs.insertTab(2, self.scrolled(self.playtab), QIcon.fromTheme("media-playback-start"), tr("Play media"))
        self.koditab = None
        if self.klink and koditv.available():
            self.koditab = kodiwidget.KodiWidget(self, self.klink.nav); self.tabs.insertTab(3, self.koditab, QIcon.fromTheme("kodi", QIcon.fromTheme("folder-videos")), "Kodi")
        self.tabs.currentChanged.connect(lambda i: self.kbdlg.edit.setFocus() if self.tabs.widget(i) is self.km_tab and self.tv else None)
        self.toast = QLabel("", root); self.toast.setObjectName("toast"); self.toast.setWordWrap(True); self.toast.hide()  # floats over the content, so it does not change the layout or the window size
        self.toast.mousePressEvent = lambda e: self.toast.hide()
        self._toast_t = QTimer(self); self._toast_t.setSingleShot(True); self._toast_t.timeout.connect(self.toast.hide)

        self.setMinimumWidth(max(self.tabs.widget(i).widget().minimumSizeHint().width() if isinstance(self.tabs.widget(i), QScrollArea) else self.tabs.widget(i).minimumSizeHint().width()
                                 for i in range(self.tabs.count())) + 34)
        self.tabs.tabBar().setUsesScrollButtons(False); self.setMinimumWidth(max(self.minimumWidth(), self.tabs.tabBar().sizeHint().width() + 34))
        self.setMinimumWidth(max(self.minimumWidth(), 640))  # the scroll area hides the minimum of the pages, so the width is always the one of the content
        self.resize(max(self.width_hint_(), 680), self.size().height())
        self._restore(g)
        self.set_state("idle", tr("Disconnected"))
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(QIcon.fromTheme("video-display"), self)
            self.tmenu = QMenu(); self.tray.setContextMenu(self.tmenu)
            self.tray.activated.connect(lambda r: self.toggle() if r in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.MiddleClick) else None)
            self.tray.show()
        self.blur_ok = False
        self.refresh_tray()
        if g.get("autostart") is None: set_autostart(True)  # first run: starts with the system, and the Cast tab turns it off
        if not os.environ.get("TVCAST_NO_LAUNCHER"): install_launcher(); fix_autostart()      # set it when running a copy for tests
        self._cert_ips = []; self._cert_t = QTimer(self); self._cert_t.setInterval(30000); self._cert_t.timeout.connect(self._check_cert); self._cert_t.start()
        self.apply_web(self.webon.isChecked())
        QTimer.singleShot(2500, lambda: self._gsc_apply(self.gsc.isChecked()))
        if self._auto_on(): QTimer.singleShot(300, lambda: self.start_connect(False))

    def _fit_height(self):
        """Initial height: what the content needs to not scroll, limited by the screen."""
        pages = [self.tabs.widget(i) for i in range(self.tabs.count())]
        need = max(max(p.widget().sizeHint().height(), p.widget().minimumSizeHint().height()) for p in pages if isinstance(p, QScrollArea))
        extra = self.height() - self.tabs.currentWidget().viewport().height()
        scr = self.screen(); avail = scr.availableGeometry().height() if scr else 768
        want = max(420, min(extra + need + 4, avail - 44))
        if want > self.height(): self.resize(self.geometry().width(), want)      # self.width is the "Width sent" combo, not the method of the window

    def showEvent(self, ev):
        super().showEvent(ev)
        if not getattr(self, "_fitted", False): self._fitted = True; QTimer.singleShot(0, self._fit_height)
        if not self.blur_ok: QTimer.singleShot(0, lambda: setattr(self, "blur_ok", enable_blur(self)))

    # ================= interface helpers =================
    def width_hint_(self): return self.minimumWidth()

    def scrolled(self, page):
        """Page inside a scroll area. The bar appears only if the screen is shorter than the content."""
        sa = QScrollArea(); sa.setWidgetResizable(True); sa.setFrameShape(QFrame.Shape.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); sa.setWidget(page)
        sa.viewport().setAutoFillBackground(False); return sa

    def _place_toast(self):
        r = self.centralWidget().rect(); w = r.width() - 32
        self.toast.setFixedWidth(w); self.toast.setFixedHeight(self.toast.heightForWidth(w) if self.toast.hasHeightForWidth() else self.toast.sizeHint().height())
        self.toast.move(16, r.height() - self.toast.height() - 14); self.toast.raise_()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.toast.isVisible(): self._place_toast()

    def say_toast(self, t):
        self.toast.setText(t); self.toast.show(); self._place_toast(); self._toast_t.start(6000)

    def toggle(self):
        if self.isVisible() and not self.isMinimized(): self.hide()
        else: self.show_front()

    def show_front(self):
        self.showNormal(); self.raise_(); self.activateWindow()

    def _auto_on(self): return self.autoconn.isChecked()

    # ================= pages =================
    def combo(self, items, sel=0):
        c = QComboBox(); c.addItems(items); c.setCurrentIndex(sel); return c

    def cell(self, label, widget):
        w = QWidget(); l = QVBoxLayout(w); l.setContentsMargins(0, 0, 0, 0); l.setSpacing(3)
        c = QLabel(label); c.setObjectName("cap"); l.addWidget(c); l.addWidget(widget); return w

    def page_cast(self):
        w = QWidget(); w.setObjectName("page"); v = QVBoxLayout(w); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(6)
        b = QGroupBox(tr("Casting")); g = QGridLayout(b); g.setHorizontalSpacing(12); g.setVerticalSpacing(8)
        self.transp = self.combo(TRANSPORTS); self.transp.currentIndexChanged.connect(self.on_transp)
        self.mon = self.combo(MONITORS, SRC_VIRTUAL)
        self.custom = self.combo(RESOLUTIONS, RESOLUTIONS.index("1920x1080")); self.custom.setEditable(True)
        self.custom.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.custom.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{3,4}x\d{3,4}"), self.custom))
        self.custom.setToolTip(tr("Choose or type WIDTHxHEIGHT. Above 1920x1080 the picture is sent in 1080p over AirPlay."))
        self.mon.currentIndexChanged.connect(lambda i: self.custom.setEnabled(i == SRC_VIRTUAL))
        self.preset = self.combo([p[0] for p in PRESETS], 1); self.preset.currentIndexChanged.connect(self.on_preset)
        self.width = self.combo([f"{x}px" for x in WIDTHS], 3)
        self.kbps = QSpinBox(); self.kbps.setRange(500, 20000); self.kbps.setSingleStep(250); self.kbps.setValue(6000); self.kbps.setSuffix(" kbps")
        self.fps = QSpinBox(); self.fps.setRange(10, 60); self.fps.setSingleStep(5); self.fps.setValue(30); self.fps.setSuffix(" fps")
        self.encsel = self.combo([tr("CPU (less delay)"), tr("GPU (saves power)")], 1)
        self.audio = QCheckBox(tr("System sound")); self.audio.setChecked(True)
        self.split = QCheckBox(tr("Separate audio and video (WebRTC)")); self.audio.toggled.connect(self.sync_split)
        cells = [(tr("Transport"), self.transp), (tr("Source"), self.mon), (tr("Virtual monitor resolution"), self.custom), (tr("Profile"), self.preset),
                 (tr("Width sent"), self.width), (tr("Encoder"), self.encsel), (tr("Bitrate"), self.kbps), (tr("Frames per second"), self.fps)]
        for i, (lbl, wd) in enumerate(cells): g.addWidget(self.cell(lbl, wd), i // 4, i % 4)
        for c in range(4): g.setColumnStretch(c, 1)
        for wd in (self.transp, self.mon, self.custom, self.preset, self.width, self.encsel): wd.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon); wd.setMinimumContentsLength(8)
        self.abr = QCheckBox(tr("Automatic bitrate")); self.abr.setChecked(True)
        self.abr.setToolTip(tr("AirPlay: lowers the bitrate when sending to the TV falls behind, then raises it again up to the value above. Applies to the next cast"))
        h = QHBoxLayout(); h.setSpacing(22); h.addWidget(self.audio); h.addWidget(self.split); h.addWidget(self.abr); h.addStretch(1)
        if koditv.available():
            self.kodibtn = QPushButton(tr("Open Kodi on the TV")); self.kodibtn.setToolTip(tr("Opens Kodi in full screen on the virtual monitor (X11 mode), without changing the Kodi settings"))
            self.kodibtn.clicked.connect(self.open_kodi); h.addWidget(self.kodibtn)
        g.addLayout(h, 2, 0, 1, 4)
        v.addWidget(b)
        self.go = QPushButton(tr("Start casting")); self.go.setObjectName("go"); self.go.setProperty("casting", False); self.go.clicked.connect(self.on_cast)
        self.cast_info = QLabel(""); self.cast_info.setObjectName("cap"); self.cast_info.setWordWrap(True); self.cast_info.setFixedHeight(28)
        self.cast_info.setAlignment(Qt.AlignmentFlag.AlignTop)
        v.addWidget(self.go); v.addWidget(self.cast_info)
        b = QGroupBox(tr("Application")); gl = QGridLayout(b); gl.setHorizontalSpacing(18); gl.setVerticalSpacing(6)
        self.onpow = QComboBox(); self.onpow.addItem(tr("Change nothing"), ""); self.onpow.activated.connect(self._onpow_picked)
        self.onpow.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon); self.onpow.setMinimumContentsLength(20)
        gl.addWidget(self.cell(tr("When the TV turns on, switch to"), self.onpow), 0, 2, 2, 1); gl.setColumnStretch(2, 1)
        self.autostart = QCheckBox(tr("Start with the system")); self.autostart.toggled.connect(lambda on: (set_autostart(on), self._save()))
        self.autoconn = QCheckBox(tr("Connect to the TV automatically")); self.autoconn.setChecked(True)
        self.autoconn.toggled.connect(self.on_autoconn)
        self.notif = QCheckBox(tr("Desktop notifications")); self.notif.setChecked(True); self.notif.toggled.connect(lambda _on: self._save())
        self.gsc = QCheckBox(tr("Global keyboard shortcuts")); self.gsc.setChecked(True)
        self.gsc.setToolTip(tr("Controls the TV from any program. The suggested keys are in System Settings > Shortcuts > TV Cast, where you can change them"))
        self.gsc.toggled.connect(lambda on: (self._gsc_apply(on), self._save()))
        gl.addWidget(self.autostart, 0, 0); gl.addWidget(self.autoconn, 0, 1); gl.addWidget(self.notif, 1, 0); gl.addWidget(self.gsc, 1, 1)
        v.addWidget(b); v.addStretch(1)
        return w

    def page_control(self):
        w = QWidget(); w.setObjectName("page"); v = QVBoxLayout(w); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(6)
        self.ctl_stat = QLabel(tr("Not connected to the TV")); self.ctl_stat.setObjectName("cap")
        self.thumb_on = QCheckBox(tr("Thumbnail")); self.thumb_on.setToolTip(tr("Shows the TV screen here, updated every 6 s (a small load on the TV)"))
        self.thumb_on.toggled.connect(lambda on: (self.thumb.setVisible(False) if not on else self._thumb_tick(), self._save()))
        self.thumb = QLabel(); self.thumb.setFixedSize(142, 80); self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter); self.thumb.setVisible(False)
        self.thumb.setToolTip(tr("TV thumbnail (updates every few seconds). Click to enlarge")); self.thumb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumb.mousePressEvent = lambda ev: self.open_screen()
        self._thumb_busy = False; self._thumb_t = QTimer(self); self._thumb_t.timeout.connect(self._thumb_tick); self._thumb_t.start(6000)
        top = QHBoxLayout(); top.setSpacing(10)
        b = QGroupBox(tr("Sound")); l = QVBoxLayout(b)
        h = QHBoxLayout(); self.vol = QSlider(Qt.Orientation.Horizontal); self.vol.setRange(0, 100); self.vol_l = QLabel("0"); self.vol_l.setMinimumWidth(26)
        self.vol.valueChanged.connect(self.on_vol); h.addWidget(self.vol, 1); h.addWidget(self.vol_l)
        self.mute = QCheckBox(tr("Mute TV")); self.mute.toggled.connect(self.on_mute); h.addWidget(self.mute); l.addLayout(h); l.addWidget(self.ctl_stat); l.addStretch(1); top.addWidget(b, 1)
        b = QGroupBox(tr("Input")); l = QVBoxLayout(b)
        self.inp = QComboBox(); self.inp.addItem(tr("(connect to the TV)")); self.inp.activated.connect(self.on_input); er = QHBoxLayout(); er.addWidget(self.inp, 1); er.addWidget(self.thumb_on); l.addLayout(er); l.addStretch(1)
        top.addWidget(b, 1); top.addWidget(self.thumb); v.addLayout(top)

        b = QGroupBox(tr("Power and screen")); h = QHBoxLayout(b)
        for lbl, fn in ((tr("Turn on"), self.wol), (tr("Turn screen off"), lambda: self.call("com.webos.service.tvpower/power/turnOffScreen")),
                        (tr("Turn screen on"), lambda: self.call("com.webos.service.tvpower/power/turnOnScreen")),
                        (tr("Turn off"), lambda: self.call("system/turnOff"))):
            x = QPushButton(lbl); x.clicked.connect(lambda _c=False, fn=fn: fn()); h.addWidget(x)
        for lbl, fn, tip in ((tr("See the TV…"), self.open_screen, tr("TV screenshot and live view")),
                             (tr("Information…"), self.open_info, tr("TV data, sound output and closing the app in the foreground"))):
            x = QPushButton(lbl); x.setToolTip(tip); x.clicked.connect(lambda _c=False, fn=fn: fn()); h.addWidget(x)
        v.addWidget(b)

        b = QGroupBox(tr("Remote control")); l = QVBoxLayout(b); l.setSpacing(6); grid = QGridLayout(); grid.setSpacing(6)
        ICONS = {"UP": "up", "DOWN": "down", "LEFT": "left", "RIGHT": "right"}
        def key(lbl, name, c, r):
            x = QPushButton(lbl); x.setMinimumSize(46, 32); grid.addWidget(x, r, c)
            if name in ICONS or name in ("VOLUMEUP", "VOLUMEDOWN", "CHANNELUP", "CHANNELDOWN"):   # holding repeats: one key on press, then one every 110 ms
                x.pressed.connect(lambda n=name, b=x: self._hold_start(b, n)); x.released.connect(lambda b=x: self._hold_stop(b))
            else: x.clicked.connect(lambda _c=False, n=name: self.key(n))
            if name in ICONS: x.setText(""); self._glyph(x, ICONS[name])
            if name == "ENTER": x.setObjectName("okbtn")
        for a in ((tr("Back"), "BACK", 0, 1), ("▲", "UP", 1, 1), ("Home", "HOME", 2, 1),
                  ("◀", "LEFT", 0, 2), ("OK", "ENTER", 1, 2), ("▶", "RIGHT", 2, 2),
                  (tr("Exit"), "EXIT", 0, 3), ("▼", "DOWN", 1, 3), ("Menu", "MENU", 2, 3),
                  ("Vol +", "VOLUMEUP", 4, 1), (tr("Mute TV"), "MUTE", 4, 2), ("Vol −", "VOLUMEDOWN", 4, 3),
                  ("CH +", "CHANNELUP", 5, 1), ("Info", "INFO", 5, 2), ("CH −", "CHANNELDOWN", 5, 3)): key(*a)
        for c, t in ((4, tr("Volume")), (5, tr("Channel"))):
            cap = QLabel(t); cap.setObjectName("cap"); cap.setAlignment(Qt.AlignmentFlag.AlignCenter); grid.addWidget(cap, 0, c)
        grid.setColumnMinimumWidth(3, 28)
        for c in (0, 1, 2, 4, 5): grid.setColumnStretch(c, 1)
        l.addLayout(grid)
        h = QHBoxLayout(); h.setSpacing(6)
        for uri, kind in (("media.controls/rewind", "rewind"), ("media.controls/play", "play"), ("media.controls/pause", "pause"),
                          ("media.controls/stop", "stop"), ("media.controls/fastForward", "forward")):
            x = QPushButton(); x.setMinimumHeight(30); self._glyph(x, kind)
            x.clicked.connect(lambda _c=False, u=uri: self.call(u)); h.addWidget(x)
        for n, c in (("RED", "#e01b24"), ("GREEN", "#2ec27e"), ("YELLOW", "#f5c211"), ("BLUE", "#3584e4")):
            x = QPushButton(); x.setObjectName("color"); x.setStyleSheet(f"background:{c}"); x.clicked.connect(lambda _c=False, k=n: self.key(k)); h.addWidget(x)
        l.addLayout(h); v.addWidget(b)

        b = QGroupBox(tr("Send to the TV")); h = QHBoxLayout(b)
        self.msg = QLineEdit(); self.msg.setPlaceholderText(tr("Message on the screen")); self.msg.returnPressed.connect(
            lambda: self.call("system.notifications/createToast", {"message": self.msg.text()}))
        self.url = QLineEdit(); self.url.setPlaceholderText(tr("Open URL on the TV")); self.url.returnPressed.connect(
            lambda: self.call("system.launcher/open", {"target": self.url.text()}))
        self.kbbtn = QPushButton(tr("Keyboard…")); self.kbbtn.setToolTip(tr("Opens the Keyboard and mouse tab: write in the TV text field with the PC keyboard")); self.kbbtn.clicked.connect(self.open_keyboard)
        self.mousebtn = QPushButton(tr("Mouse…")); self.mousebtn.setToolTip(tr("Opens the Keyboard and mouse tab: control the TV cursor with the PC mouse/touchpad")); self.mousebtn.clicked.connect(self.open_mouse)
        h.addWidget(self.msg, 1); h.addWidget(self.url, 1); h.addWidget(self.kbbtn); h.addWidget(self.mousebtn); v.addWidget(b); v.addStretch(1)
        return w

    def page_apps(self):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(0, 8, 0, 0)
        self.app_filter = QLineEdit(); self.app_filter.setPlaceholderText(tr("Search app")); self.app_filter.setClearButtonEnabled(True)
        self.apps_list = QListWidget(); self.apps_list.addItem(tr("Connect to the TV to list the apps"))
        L = self.apps_list; L.setViewMode(QListView.ViewMode.ListMode); L.setFlow(QListView.Flow.LeftToRight); L.setWrapping(True)
        L.setIconSize(QSize(32, 32)); L.setGridSize(QSize(172, 64)); f = L.font(); f.setPointSizeF(max(8.0, f.pointSizeF() - 1.5)); L.setFont(f); L.setResizeMode(QListView.ResizeMode.Adjust)
        L.setMovement(QListView.Movement.Static); L.setWordWrap(True); L.setUniformItemSizes(True); L.setSpacing(0)
        L.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); self._app_items = {}
        L.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu); L.customContextMenuRequested.connect(self._app_menu)
        self.apps_list.itemActivated.connect(self._app_click); self.apps_list.itemClicked.connect(self._app_click)
        self.app_filter.textChanged.connect(lambda t: [self.apps_list.item(i).setHidden(t.lower() not in self.apps_list.item(i).text().lower())
                                                        for i in range(self.apps_list.count())])
        v.addWidget(self.app_filter); v.addWidget(self.apps_list, 1); return w

    def _app_click(self, it):
        i = it.data(Qt.ItemDataRole.UserRole)
        if i: self._launch(i)

    def _launch(self, i):
        self.call("system.launcher/launch", {"id": i})
        self.recent = [i] + [x for x in self.recent if x != i][:7]; self._apps_resort()

    def _fav_toggle(self, i):
        if i not in self.launch: return
        self.fav = [x for x in self.fav if x != i] if i in self.fav else self.fav + [i]; self._apps_resort()

    def _app_menu(self, pos):
        it = self.apps_list.itemAt(pos)
        i = it.data(Qt.ItemDataRole.UserRole) if it else None
        if not i: return
        m = QMenu(self); a = m.addAction(tr("Remove from favorites") if i in self.fav else tr("Add to favorites"))
        if m.exec(self.apps_list.viewport().mapToGlobal(pos)) is a: self._fav_toggle(i)

    def _app_rank(self, i):
        """Favorites first, in the order they were marked, then the recent ones, then the rest by name."""
        if i in self.fav: return (0, self.fav.index(i))
        if i in self.recent: return (1, self.recent.index(i))
        return (2, 0)

    def _apps_resort(self):
        self._save(); self._build_apps()

    # ================= state and connection =================
    def set_state(self, st, text):
        if st != "busy" and (st, text) == (self.state, self.status.text()): return
        self.state = st; self.status.setText(text); self.status.setToolTip(text)
        self.dot.setStyleSheet(f"color:{COLORS[st]};font-size:14px"); self.busybar.setVisible(st == "busy")
        self.conn.setText({"ok": tr("Disconnect"), "busy": tr("Cancel")}.get(st, tr("Connect")))
        self.refresh_tray(); self._web_changed(); self._upd_status()
        if getattr(self, "playtab", None): self.playtab.refresh()
        if getattr(self, "kbdlg", None): self.kbdlg.refresh()
        if getattr(self, "mousedlg", None): self.mousedlg.refresh()

    def refresh_tray(self):
        """The tray menu is built once and only updated later: KDE complains if it is erased and rebuilt."""
        if not self.tray: return
        self.tray.setToolTip(tr("TV Cast: {status}", status=self.status.text()))
        if getattr(self, "_tm", None) is None:
            m = self.tmenu; t = self._tm = {}
            t["open"] = m.addAction(tr("Open TV Cast")); t["open"].triggered.connect(self.show_front)
            t["st"] = m.addAction(""); t["st"].setEnabled(False)
            m.addSeparator()
            t["scr"] = m.addAction(""); t["scr"].triggered.connect(self.toggle_screen)
            t["cast"] = m.addAction(""); t["cast"].triggered.connect(self.on_cast)
            qm = m.addMenu(tr("Quick controls")); t["qm"] = []
            for lbl, fn in (("Volume +", lambda: self.key("VOLUMEUP")), ("Volume −", lambda: self.key("VOLUMEDOWN")), (tr("Mute / sound"), lambda: self.key("MUTE")),
                            (tr("TV home"), lambda: self.key("HOME")), (tr("Back"), lambda: self.key("BACK")),
                            (tr("Turn off the TV screen"), lambda: self.call("com.webos.service.tvpower/power/turnOffScreen")),
                            (tr("Turn on the TV screen"), lambda: self.call("com.webos.service.tvpower/power/turnOnScreen")),
                            (tr("See the TV…"), self.open_screen), (tr("TV information…"), self.open_info)):
                a = qm.addAction(lbl); a.triggered.connect(lambda _c=False, fn=fn: fn()); t["qm"].append(a)
            qm.addSeparator(); t["wol"] = qm.addAction(tr("Turn on the TV (Wake-on-LAN)")); t["wol"].triggered.connect(self.wol)
            t["off"] = qm.addAction(tr("Turn off the TV")); t["off"].triggered.connect(lambda: self.call("system/turnOff"))
            t["kb"] = m.addAction(tr("TV keyboard…")); t["kb"].triggered.connect(self.open_keyboard)
            t["ms"] = m.addAction(tr("TV mouse…")); t["ms"].triggered.connect(self.open_mouse)
            if koditv.available(): t["kodi"] = m.addAction(tr("Open Kodi")); t["kodi"].triggered.connect(lambda: self.show_kodi(True))
            m.addAction(tr("Appearance…")).triggered.connect(self.open_appearance)
            t["conn"] = m.addAction(""); t["conn"].triggered.connect(self.on_connect)
            t["qr"] = m.addAction(tr("QR code for the phone")); t["qr"].triggered.connect(self.open_phone)
            t["link"] = m.addAction(tr("Copy the phone link")); t["link"].triggered.connect(self.copy_web_link)
            m.addSeparator(); m.addAction(tr("Exit")).triggered.connect(self.quit_app)
        t = self._tm; on = bool(self.tv)
        t["st"].setText(f"● {self.status.text()}"); t["cast"].setText(tr("Stop casting") if self.casting() else tr("Start casting"))
        for a in t["qm"] + [t["off"], t["kb"], t["ms"]]: a.setEnabled(on)
        t["scr"].setText(tr("Back to the media on the TV") if on and self.on_pc_screen() else tr("Use the computer on the TV (HDMI)")); t["scr"].setEnabled(on)
        t["wol"].setEnabled(not on)
        t["conn"].setText({"ok": tr("Disconnect from the TV"), "busy": tr("Cancel")}.get(self.state, tr("Connect to the TV")))
        for k in ("qr", "link"): t[k].setVisible(bool(self.web))

    def on_autoconn(self, on):
        self._save()
        if on and self.state in ("idle", "err"): self.start_connect(True)
        if not on: self._retry.stop()

    def on_connect(self, *_):
        if self.state == "ok": return self.disconnect()
        if self.state == "busy": self._busy = False; self._gen += 1; self._retry.stop(); return self.set_state("idle", tr("Canceled"))
        self.start_connect(True)

    _gen = 0

    def disconnect(self):
        self._retry.stop(); t, self.tv = self.tv, None
        if t: t.on_close = None; t.close()
        self.fg = None; self.fg_seen = False; self.kb = {"focus": False, "type": ""}; self.player.reset(True); self._desk_check()
        self.set_state("idle", tr("Disconnected")); self.say_toast(tr("Disconnected from the TV (automatic reconnection paused)"))
        self._auto = False

    def start_connect(self, manual):
        if self._busy or self.state == "ok": return
        if manual: self._auto = True; self._retry_n = 0
        elif not (self._auto and self._auto_on()): return
        quiet = (not manual) and self.state == "err"  # new automatic attempt, without flashing the connecting text
        self._busy = True; self._gen += 1; gen = self._gen; self._retry.stop()
        ip = self.ip.text().strip()
        if not quiet: self.set_state("busy", tr("Connecting to {ip}…", ip=ip) if ip else tr("Looking for the TV on the network…"))
        bg(self._connect_flow, ip, manual, gen, quiet)

    def _connect_flow(self, ip, manual, gen, quiet):
        try: self._connect_flow2(ip, manual, gen, quiet)
        except Exception as e:      # any unexpected failure, such as the network gone after a suspend, follows the normal retry instead of ending the thread with _busy set
            ui(self._failed, gen, tr("No network right now ({kind})", kind=type(e).__name__), manual)

    def _connect_flow2(self, ip, manual, gen, quiet):
        saved = tvcast.load_cfg().get("ip", "")
        found = next((h for h in dict.fromkeys(x for x in (ip, saved) if x) if tcp_ok(h, 2 if manual else 1)), None)
        if not found and (manual or not quiet or self._probe_n % 8 == 0):  # automatic attempts run the SSDP search only now and then
            if not quiet: ui(self._step, gen, tr("Looking for the TV on the network…"))
            for _ in range(2 if manual else 1):
                found = tvcast.find_tv(3 if manual else 2)
                if found: break
        if not found:
            self._probe_n += 1
            return ui(self._failed, gen, tr("TV not found on the network"), manual)
        if not quiet: ui(self._step, gen, tr("Connecting to {ip}… (accept on the TV, if asked)", ip=found))
        tv = tvcast.TV(found); tv.on_close = lambda: ui(self._lost, tv)  # before connect, to not miss an immediate drop
        try: tv.connect()
        except Exception as e: return ui(self._failed, gen, tr("Could not connect to {ip}: {error}", ip=found, error=e), manual)
        ui(self._connected, gen, tv, found)

    def _step(self, gen, text):
        if gen == self._gen: self.set_state("busy", text)

    def _failed(self, gen, text, manual):
        if gen != self._gen: return
        self._busy = False; self.set_state("err", text); self._note_tv_down()
        if manual: self.say_toast(text)
        self._schedule_retry()

    def _schedule_retry(self):
        if not (self._auto and self._auto_on()): return
        d = 3 if self._retry_n < 40 else 10; self._retry_n += 1  # 3 s for about 2 min, then 10 s, to reconnect soon after the TV turns on
        self._retry.start(d * 1000)

    def _connected(self, gen, tv, ip):
        if gen != self._gen: tv.close(); return
        self._busy = False; self._retry_n = 0; self._auto = True; self.tv = tv
        self.ip.setText(ip); self.set_state("ok", tr("Connected"))
        self.fg = None; self.fg_seen = False; self._probe_n = 0; self._tv_power = None
        if getattr(self, "_lost_t", None) and self._lost_t.isActive(): self._lost_t.stop()  # it came back fast, so no warning
        else: self.notify(tr("TV connected"), ip)
        tv.call("com.webos.applicationManager/getForegroundAppInfo", None, lambda p, e: ui(self._fg_cb, p, e), sub=True)
        self._down_since = self._down_last = 0.0
        tv.call("com.webos.service.tvpower/power/getPowerState", None, lambda p, e: ui(self._power_cb, tv, p, e), sub=True)
        tv.call("com.webos.service.ime/registerRemoteKeyboard", None, lambda p, e: ui(self._kb_cb, tv, p, e), sub=True)
        def keep():  # outside the interface thread
            tvcast.save_cfg(ip=ip); m = tvcast.mac_of(ip)
            if m: tvcast.save_cfg(mac=m)
        bg(keep)
        try:
            tv.call("audio/getVolume", None, lambda p, e: ui(self._vol_cb, p, e), sub=True)
            tv.call("tv/getExternalInputList", None, lambda p, e: ui(self._inputs_cb, p, e))
            tv.call("com.webos.applicationManager/listLaunchPoints", None, lambda p, e: ui(self._apps_cb, p, e))
        except OSError: self._lost(tv)

    def _lost(self, tv):
        if tv is not self.tv: return
        # Short drops are common: the LG closes the connection about 30 s after AirPlay starts and it comes back by itself. Warn only if it is not back in 5 s.
        self.player.reset()
        tv.on_close = None; bg(tv.close)       # without this the socket of the old pointer stays alive, since it answers pings, and the TV piles up connections
        self.tv = None; self.fg = None; self.kb = {"focus": False, "type": ""}; self.set_state("err", tr("Reconnecting to the TV…")); self._busy = False
        self._lost_t = getattr(self, "_lost_t", None) or QTimer(self); self._lost_t.setSingleShot(True)
        try: self._lost_t.timeout.disconnect()
        except TypeError: pass
        def confirm_lost():
            if self.state == "ok": return
            self._desk_check(); self.set_state("err", tr("Connection to the TV lost"))
            self.notify(tr("TV disconnected"), tr("The connection to the TV was lost (turned off or out of the network)"))
        self._lost_t.timeout.connect(confirm_lost); self._lost_t.start(5000)
        self._retry_n = 0; self._retry.start(800)

    # ================= what to do when the TV turns on =================
    def onpower_options(self):
        o = [("", tr("Change nothing"))]
        o += [(f"input:{d['id']}", tr("Input: {name}", name=d.get('label') or d['id'])) for d in self.inputs if d.get("id")]
        o += [("mirror", tr("Mirror the computer screen"))]
        o += sorted(((f"app:{i}", tr("App: {name}", name=self.launch[i])) for i in self.apps_order if i in self.launch), key=lambda x: x[1].lower())
        if self.onpower and self.onpower not in [v for v, _ in o]: o.append((self.onpower, self.onpower_text()))   # TV off: keeps the choice
        return o

    def onpower_text(self):
        """The saved label in the current language. It was written in the language of that moment, as kind and name."""
        kind = self.onpower.partition(":")[0]; name = self.onpower_label.split(": ", 1)[-1]
        if kind == "mirror": return tr("Mirror the computer screen")
        if not name: return self.onpower
        return tr("Input: {name}", name=name) if kind == "input" else tr("App: {name}", name=name) if kind == "app" else self.onpower_label

    def fill_onpower(self):
        self.onpow.blockSignals(True); self.onpow.clear()
        for v, t in self.onpower_options(): self.onpow.addItem(t, v)
        self.onpow.setCurrentIndex(max(0, self.onpow.findData(self.onpower))); self.onpow.blockSignals(False)

    def set_onpower(self, value):
        labels = dict(self.onpower_options())
        if value not in labels: return False
        self.onpower, self.onpower_label = value, labels[value] if value else ""
        self._save(); self.fill_onpower(); self._web_changed(); return True

    def _onpow_picked(self, i): self.set_onpower(self.onpow.itemData(i))

    def _note_tv_down(self):
        """TV out of reach for 30 s with the computer on the network: it is probably off, without having told us."""
        try: tvcast.my_ip(self.ip.text().strip() or "192.168.0.1")
        except OSError: self._down_since = 0.0; return          # the problem is the network of the computer
        now = time.time()
        if not self._down_since or now - self._down_last > 60: self._down_since = now    # long gap: the computer was asleep
        self._down_last = now
        if now - self._down_since >= 30: self._tv_was_off = True

    def _power_cb(self, tv, p, e):
        if tv is not self.tv or e or not p: return
        state, going = p.get("state"), str(p.get("processing") or "")
        self._tv_power = state
        if state in ("Active Standby", "Suspend", "Power Off") or any(x in going for x in ("Power Off", "Active Standby", "Suspend")):
            self._tv_was_off = True
            if self._desk: bg(self._desk_off)
        elif state == "Active" and self._tv_was_off:
            self._tv_was_off = False
            if self.onpower: QTimer.singleShot(5000, lambda: self._apply_onpower(tv))   # waits for the TV to finish opening what was there before

    def _apply_onpower(self, tv):
        if tv is not self.tv or self._tv_was_off or not self.onpower: return
        kind, _, target = self.onpower.partition(":")
        self.notify(tr("TV turned on"), tr("Switching to {name}", name=self.onpower_text().split(": ", 1)[-1]))
        if kind == "input": self.call("tv/switchInput", {"inputId": target})
        elif kind == "app": self.call("system.launcher/launch", {"id": target})
        elif kind == "mirror" and not self.casting(): self.action({"do": "mirror", "on": True})

    # ================= notifications =================
    def notify(self, title, body=""):
        if self.tray and self.notif.isChecked(): self.tray.showMessage(title, body, QIcon.fromTheme("video-display"), 4000)

    # ================= the TV as the computer screen over HDMI =================
    def tv_port(self):
        """Video output and TV input number of the HDMI cable, or None. Read again every 3 s."""
        t, p = self._port
        if time.monotonic() - t > 3: p = pcscreen.tv_port(); self._port = (time.monotonic(), p)
        return p

    def on_pc_screen(self):
        p = self.tv_port(); return bool(p and self.fg and self.fg["id"] == f"com.webos.app.hdmi{p[1]}")

    def screen_state(self):
        """For the interfaces: whether the cable is connected, whether the TV shows the computer, and what comes back when switching to the media."""
        a = self._media_app
        return {"pc": bool(self.tv_port()), "on": bool(self.tv) and self.on_pc_screen(), "back": self.app_title(a) if a and a != playto.Player.BROWSER else ""}

    def screen_action(self, show):
        """Switches what the TV shows: "pc" is this computer over HDMI and "media" is what was there before. Blocks for 1 to 3 s, so keep it outside the interface thread."""
        if show not in ("pc", "media"): return {"ok": False, "error": tr("invalid request")}
        tv = self.tv
        if not tv: return {"ok": False, "error": tr("Not connected to the TV")}
        if not self._scr_lock.acquire(timeout=6): return {"ok": False, "error": tr("The TV is still switching screens")}
        try:
            if show == "media":
                if self.player.back(): return {"ok": True}
                a = self._media_app
                if not a or a not in self.launch: return {"ok": False, "error": tr("Nothing to go back to. Choose an app, a video or Kodi")}
                p, e = tv.call_sync("system.launcher/launch", {"id": a}); return {"ok": not e, "error": str(e or "")}
            port = self.tv_port()
            if not port: return {"ok": False, "error": tr("Connect the computer to the TV with the HDMI cable")}
            if not pcscreen.enabled(port[0]): return {"ok": False, "error": tr("The TV screen is turned off in the display settings of the computer")}
            if not self.on_pc_screen():
                fg = self.fg["id"] if self.fg else ""
                if fg and fg not in ("com.webos.app.home", "com.webos.app.screensaver") and not fg.startswith("com.webos.app.hdmi"): self._media_app = fg
                self.player.park()
                p, e = tv.call_sync("tv/switchInput", {"inputId": f"HDMI_{port[1]}"})
                if e: self.player.unpark(); return {"ok": False, "error": tr("The TV did not switch inputs: {error}", error=e)}
            self._desk_on(port[0]); return {"ok": True}
        except playto.PlayError as e: return play_error(e)
        finally: self._scr_lock.release()

    def _desk_on(self, out):
        """Taskbar and cursor on the TV. The previous main screen is saved to disk, to come back even if the app crashes."""
        self._desk_t = time.monotonic()
        if koditv.available(): bg(koditv.to_notebook, out)          # Kodi is the helper panel, so it stays on the notebook
        if self.pc.ready: self.pc.screen("enter")               # before the taskbar moves: notes the position of each window
        if not self._desk:
            old = pcscreen.primary()
            if old and old != out:
                tvcast.save_cfg(pc_prim=old); self._desk_prev = old
                if not pcscreen.set_primary(out): tvcast.save_cfg(pc_prim=""); self._desk_prev = ""
            self._desk = True

    def _desk_enter(self):
        """The TV went to HDMI another way, such as the remote or the input list. The computer mode applies all the same."""
        with self._scr_lock:
            p = self.tv_port()
            if p and not self._desk and self.on_pc_screen() and pcscreen.enabled(p[0]): self._desk_on(p[0])

    def _desk_off(self, since=None):
        """The TV left the computer: the taskbar, the cursor and the windows that were moved return to the previous screen. Gives up if the TV went back to HDMI after `since`."""
        with self._scr_lock:
            if since is not None and (self.on_pc_screen() or self._desk_t != since): return
            was, self._desk = self._desk, False; old = self._desk_prev
            if old and pcscreen.set_primary(old): self._desk_prev = ""; tvcast.save_cfg(pc_prim="")         # if it fails, the next switch or the next start tries again
            if was and self.pc.ready: time.sleep(0.4); self.pc.screen("leave")          # the taskbar must already be in place, or the windows go under it

    def _desk_check(self):
        """After a change on the TV, or when it is gone: undoes the computer mode if it no longer shows HDMI."""
        if (self._desk or self._desk_prev) and not self.on_pc_screen() and (not self._desk or time.monotonic() - self._desk_t > 1.5): bg(self._desk_off, self._desk_t)

    def toggle_screen(self):
        def work():
            r = self.screen_action("media" if self.on_pc_screen() else "pc")
            if not r["ok"]: ui(self.say_toast, r["error"])
        bg(work)

    def app_title(self, aid): return self.launch.get(aid) or FRIENDLY.get(aid) or aid

    def _fg_cb(self, p, e):
        aid = (p or {}).get("appId") if not e else None
        if not aid or (self.fg and self.fg["id"] == aid): return
        first = not self.fg_seen; self.fg_seen = True
        if self.fg and self.fg["id"] == "airplay": self._tv_left = time.monotonic()   # just left AirPlay
        self.fg = {"id": aid, "title": self.app_title(aid)}; self.player.tv_app(aid); self._web_changed(); self._upd_status(); self.refresh_tray()
        if self._desk or self._desk_prev: QTimer.singleShot(1600, self._desk_check)
        if self.on_pc_screen() and not self._desk: bg(self._desk_enter)
        if getattr(self, "kbdlg", None): self.kbdlg.refresh()
        if not first: self.notify(tr("On the TV: {name}", name=self.fg['title']), tr("The app in the foreground changed"))

    def call(self, uri, payload=None):
        if not self.tv: return self.say_toast(tr("Not connected to the TV"))
        def cb(p, e):
            if e: ui(self._tv_err, e)
        try: self.tv.call(uri, payload, cb)
        except OSError: ui(self._lost, self.tv)

    def _hold_start(self, b, name):
        self.key(name)
        t = getattr(b, "_ht", None)
        if t is None:
            t = b._ht = QTimer(b); t.timeout.connect(lambda: self._hold_tick(b, name))
        b._hn = 0; t.start(400)

    def _hold_tick(self, b, name):
        if not b.isDown(): return self._hold_stop(b)
        if b._hn == 0: b._ht.setInterval(110)
        b._hn += 1; self.key(name)

    def _hold_stop(self, b):
        t = getattr(b, "_ht", None)
        if t: t.stop()

    def _tv_err(self, e, ours=False):
        """Shows an error here and on the phone, through the state sent to the page. `ours` marks a text of the app, shown as it is."""
        self.err_seq += 1; self.err_msg = str(e) if ours else friendly_err(e); self.say_toast(self.err_msg); self._web_changed()

    def _thumb_tick(self):
        """Thumbnail of the TV in the Remote tab: only while the tab and the window are visible, and never while typing on YouTube."""
        if not self.thumb_on.isChecked(): return
        if self._thumb_busy or not self.tv or not self.isVisible() or self.tabs.currentIndex() != 1 or self.ytin.busy or not self.ytin.q.empty():
            if not self.tv: self.thumb.setVisible(False)
            return
        self._thumb_busy = True; tv = self.tv
        def run():
            try: jpg = self.capture_jpeg(2.0, soft=True)
            except Exception: jpg = None
            ui(self._thumb_set, tv, jpg)
        bg(run)

    def _thumb_set(self, tv, jpg):
        self._thumb_busy = False
        if tv is not self.tv: return
        pm = QPixmap()
        if jpg and pm.loadFromData(jpg):
            self.thumb.setPixmap(pm.scaledToHeight(self.thumb.height(), Qt.TransformationMode.SmoothTransformation)); self.thumb.setVisible(True)
        else: self.thumb.setVisible(False)

    def _upd_status(self):
        """Status line at the top of the Remote tab: app in the foreground and volume."""
        if getattr(self, "ctl_stat", None) is None: return
        if not self.tv: self.ctl_stat.setText(tr("Not connected to the TV")); return
        t = [self.fg["title"]] if self.fg else []
        t.append(tr("Volume {n} (muted)", n=self.vol.value()) if self.mute.isChecked() else tr("Volume {n}", n=self.vol.value()))
        self.ctl_stat.setText(tr("On the TV: {name}", name=" · ".join(t)))

    def key(self, name):
        tv = self.tv
        if not tv: return self._tv_err(tr("Not connected to the TV"), True)
        tv.key(name, lambda e: ui(self._key_err, e))      # single queue in the order of the requests, see TV.key

    def _key_err(self, e):
        if time.time() - getattr(self, "_key_err_t", 0) > 2:     # holding a key with the TV unreachable does not become a flood of warnings
            self._key_err_t = time.time(); self._tv_err(tr("The key did not reach the TV: {error}", error=str(e)[:80]), True)

    # ================= TV callbacks =================
    def _kb_cb(self, tv, p, e):
        """Notices of the TV keyboard: whether a text field has the focus. The phone page highlights the keyboard."""
        if tv is not self.tv or not p: return
        w = p.get("currentWidget")
        if w is None and "currentWidget" not in p: return
        kb = {"focus": bool((w or {}).get("focus")), "type": str((w or {}).get("contentType") or "")}
        if kb != self.kb:
            was = self.kb.get("focus"); self.kb = kb; self._web_changed()
            if getattr(self, "kbdlg", None): self.kbdlg.refresh(was)

    def _vol_cb(self, p, e):
        if e or not p: return
        v = p.get("volumeStatus", p)
        vol = v.get("volume", p.get("volume")); mute = v.get("muteStatus", v.get("mute", p.get("muted")))
        self._lock = True
        if vol is not None: self.vol.setValue(int(vol)); self.vol_l.setText(str(int(vol)))
        if mute is not None: self.mute.setChecked(bool(mute))
        self._lock = False; self._web_changed(); self._upd_status()

    def _inputs_cb(self, p, e):
        if e or not p: return
        self.inputs = p.get("devices", []); self._lock = True
        self.inp.clear(); self.inp.addItems([d.get("label") or d.get("id") for d in self.inputs]); self._lock = False; self.fill_onpower(); self._web_changed()

    def _apps_cb(self, p, e):
        if e or not p: return
        self._raw_apps = [a for a in p.get("launchPoints", []) if isinstance(a, dict) and isinstance(a.get("id"), str)]
        todo = self._build_apps(fetch=True)
        if self.fg: self.fg["title"] = self.app_title(self.fg["id"])
        self.fill_onpower(); self._web_changed()
        if self.tv and todo: bg(self._fetch_icons, self.tv.ip, todo)

    def _build_apps(self, fetch=False):
        """Builds the list with favorites, recent ones and the rest, reusing the icons already downloaded. Returns what is left to download."""
        self.apps_list.clear(); self._app_items = {}; todo = []; self.launch = {}; self.apps_order = []
        ph = QIcon.fromTheme("applications-other")
        ids = {a["id"] for a in self._raw_apps}
        self.fav = [x for x in self.fav if x in ids or not ids]; self.recent = [x for x in self.recent if x in ids or not ids]
        for a in sorted(self._raw_apps, key=lambda x: (self._app_rank(x["id"]), x.get("title", "").lower())):
            i = a["id"]; t = a.get("title", i)
            self.launch[i] = t; self.apps_order.append(i)
            it = QListWidgetItem(ph, ("★ " if i in self.fav else "") + t); self.apps_list.addItem(it)
            it.setData(Qt.ItemDataRole.UserRole, i); it.setToolTip(t + "\n" + (tr("Favorite") if i in self.fav else tr("Right click: add to favorites")))
            it.setSizeHint(QSize(168, 60)); self._app_items[i] = it
            if i in self._icons and os.path.exists(self._icons[i]): it.setIcon(QIcon(self._icons[i]))
            elif fetch:
                url = a.get("largeIcon") or a.get("icon")
                if url: todo.append((i, url))
        self.app_filter.textChanged.emit(self.app_filter.text()); self._web_changed()
        return todo

    def _fetch_icons(self, host, todo):
        """Downloads the icons from the TV itself, over self-signed HTTPS, into the cache. Accepts only URLs with the IP of the TV."""
        import ssl, urllib.request, urllib.parse, hashlib
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        d = CACHE / "icons"; d.mkdir(parents=True, exist_ok=True)
        for app_id, url in todo:
            try:
                u = urllib.parse.urlparse(url)
                if u.scheme not in ("http", "https") or u.hostname != host: continue
                f = d / (hashlib.sha1(url.encode()).hexdigest() + ".png")
                if not f.exists() or f.stat().st_size == 0:
                    class NoRedirect(urllib.request.HTTPRedirectHandler):
                        def redirect_request(self, *a, **k): return None
                    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), NoRedirect)
                    data = op.open(url, timeout=6).read(2_000_000)
                    f.write_bytes(data)
                ui(self._set_icon, app_id, str(f))
            except Exception: pass

    def _set_icon(self, app_id, path):
        it = self._app_items.get(app_id); pm = QPixmap(path)
        if it is not None and not pm.isNull(): 
            try: self._icon_ver[app_id] = int(os.path.getmtime(path))
            except OSError: return
            it.setIcon(QIcon(pm)); self._icons[app_id] = path; self._web_changed()

    # ================= actions =================
    def on_vol(self, val):
        self.vol_l.setText(str(val))
        if not self._lock: self._voltimer.start(120)

    def _send_vol(self): self.call("audio/setVolume", {"volume": int(self.vol.value())}); self._web_changed()

    def on_mute(self, on):
        if not self._lock: self.call("audio/setMute", {"mute": on})

    def on_input(self, i):
        if not self._lock and 0 <= i < len(self.inputs): self.call("tv/switchInput", {"inputId": self.inputs[i]["id"]})

    def wol(self):
        m = tvcast.load_cfg().get("mac") or tvcast.mac_of(self.ip.text().strip())
        if not m: return self.say_toast(tr("The MAC of the TV is unknown (connect once with it turned on)"))
        try:
            for _ in range(3): tvcast.wake_on_lan(m)
            err = ""; self.say_toast(tr("Wake-on-LAN sent to {mac}", mac=m))
        except OSError: err = tr("No network right now"); self.say_toast(err)
        self._auto = True; self._retry_n = 0
        if self.state in ("err", "idle"): self._retry.start(8000)  # gives the TV time to turn on, then connects by itself
        return err

    def on_preset(self, i):
        _n, w, k, f = PRESETS[i]; self.width.setCurrentIndex(w); self.kbps.setValue(k); self.fps.setValue(f)

    def open_kodi(self):
        self.kodibtn.setEnabled(False)
        def work():
            try: msg = koditv.open_on_tv()
            except Exception as e: msg = tr("Could not open Kodi: {error}", error=e)
            def done(): self.kodibtn.setEnabled(True); self.say_toast(msg)
            BR.sig.emit(done)
        bg(work)

    def sync_split(self, *_):
        # Separate audio and video exists only in WebRTC and only makes sense with the system sound on.
        ok = self.transp.currentIndex() == 0 and self.audio.isChecked()
        self.split.setVisible(ok)  # hidden where it does not apply
        self.abr.setVisible(self.transp.currentIndex() == 2)

    def on_transp(self, *_):
        ap = self.transp.currentIndex() == 2
        self.width.setEnabled(not ap)   # the encoder choice applies to AirPlay too
        self.sync_split()
        if ap: self.set_info(tr("AirPlay: the IP of the TV is found automatically; the first time, the TV shows a PIN."))

    def ask_pin(self, proc):
        pin, ok = QInputDialog.getText(self, tr("AirPlay pairing"), tr("Type the PIN the TV is showing:"))
        pin = pin.strip() if ok else ""
        try: proc.stdin.write(pin + "\n"); proc.stdin.flush()
        except Exception: pass
        if not pin:
            try: proc.send_signal(signal.SIGINT)
            except Exception: pass

    # ================= preferences =================
    def _restore(self, d):
        try:
            self.onpower, self.onpower_label = str(d.get("onpower") or ""), str(d.get("onpower_label") or ""); self.fill_onpower()
            self.pc_pref = d.get("pcctl") is True; f = d.get("pcfavs"); self.pc_favs = [i for i in f if isinstance(i, str)][:24] if isinstance(f, list) else None; self.pw_pref = d.get("pwdetect") is True; self.a11y_mine = d.get("a11y_mine") is True; self.files_pref = d.get("files") is not False
            d = migrate_source(d)
            if d.get("encv") != 2: d = {**d, "enc": 1}   # the GPU became the default
            if "preset" in d: self.preset.setCurrentIndex(d["preset"])
            for key, w in (("mon", self.mon), ("width", self.width), ("transp", self.transp), ("enc", self.encsel)):
                if key in d: w.setCurrentIndex(d[key])
            if "kbps" in d: self.kbps.setValue(d["kbps"])
            if "fps" in d: self.fps.setValue(d["fps"])
            if "audio" in d: self.audio.setChecked(d["audio"])
            if "split" in d: self.split.setChecked(d["split"])
            if "abr" in d: self.abr.setChecked(bool(d["abr"]))
            if valid_res(str(d.get("custom") or "")): self.custom.setCurrentText(d["custom"])
            self.custom.setEnabled(self.mon.currentIndex() == SRC_VIRTUAL)
            self.thumb_on.blockSignals(True); self.thumb_on.setChecked(bool(d.get("thumb", False))); self.thumb_on.blockSignals(False)
            for key in ("fav", "recent"):
                v = d.get(key); setattr(self, key, [x for x in v if isinstance(x, str)][:60] if isinstance(v, list) else [])
            self.autoconn.blockSignals(True); self.autoconn.setChecked(d.get("autoconnect", True)); self.autoconn.blockSignals(False)
            self.autostart.blockSignals(True); self.autostart.setChecked(d.get("autostart", True)); self.autostart.blockSignals(False)
            self.gsc.blockSignals(True); self.gsc.setChecked(d.get("gsc", True)); self.gsc.blockSignals(False); self.gsc_seeded = d.get("gsc_seeded") is True
            for key, w in (("notify", self.notif), ("web", self.webon)):
                w.blockSignals(True); w.setChecked(d.get(key, True)); w.blockSignals(False)
        except Exception: pass
        self.on_transp()

    def _save(self):
        # Mirroring asked by the phone changes these controls for a while. What the user chose is what gets saved.
        mon, custom, transp, audio, enc = getattr(self, "_mirror_prev", None) or (self.mon.currentIndex(), self.custom.currentText(), self.transp.currentIndex(), self.audio.isChecked(), self.encsel.currentIndex())
        tvcast.save_cfg(gui={"srcv": 2, "encv": 2, "pcctl": self.pc_pref, "pcfavs": self.pc_favs, "pwdetect": self.pw_pref, "a11y_mine": self.a11y_mine, "files": self.files_pref, "onpower": self.onpower, "onpower_label": self.onpower_label, "mon": mon, "custom": custom, "preset": self.preset.currentIndex(),
                             "width": self.width.currentIndex(), "kbps": self.kbps.value(), "fps": self.fps.value(),
                             "audio": audio, "transp": transp, "enc": enc,
                             "split": self.split.isChecked(), "abr": self.abr.isChecked(), "autostart": self.autostart.isChecked(),
                             "autoconnect": self.autoconn.isChecked(), "notify": self.notif.isChecked(), "web": self.webon.isChecked(),
                             "theme": TH["key"], "opacity": TH["opacity"], "mouse_sens": round(self.mouse_sens, 1), "https": self.https_pref,
                             "fav": self.fav, "recent": self.recent, "thumb": self.thumb_on.isChecked(), "gsc": self.gsc.isChecked(), "gsc_seeded": self.gsc_seeded})

    def save_later(self, key="gui", value=None):
        """Joins the steps of a slider into one write. The value is read when saving, since the phone may have changed it."""
        self._late[key] = value; self._latetimer.start(400)

    def _save_late(self):
        self._latetimer.stop(); late, self._late = self._late, {}
        if "gui" in late: late.pop("gui"); self._save(); self._web_changed()
        if late: tvcast.save_cfg(**{k: f() for k, f in late.items()})

    # ================= casting =================
    def on_cast(self, *_):
        if self.cast:
            self.go.setEnabled(False); self.cast_stopping = True; self.set_info(tr("Stopping…"))
            self.cast.send_signal(signal.SIGINT); return
        if self._recon: return self._recon_end(tr("The cast has ended."))     # waiting to reconnect, so this is a stop
        ip = self.ip.text().strip() or tvcast.load_cfg().get("ip", "")
        if not ip: self.show_front(); return self.say_toast(tr("Enter the IP of the TV (or connect first)"))
        self._save()
        cmd = [sys.executable, os.path.join(HERE, "tvcast.py"), ip, "--fps", str(self.fps.value()),
               "--kbps", str(self.kbps.value()), "--scale", str(WIDTHS[self.width.currentIndex()])]
        src = self.mon.currentIndex()
        if src == SRC_WINDOW: cmd.append("--window")
        elif src == SRC_VIRTUAL:
            res = self.custom.currentText().strip()
            if not valid_res(res): self.show_front(); return self.say_toast(tr("Invalid resolution; use WIDTHxHEIGHT, for example 1600x900"))
            cmd += ["--virtual", res]
        if not self.audio.isChecked(): cmd.append("--no-audio")
        t = self.transp.currentIndex()
        if t == 2:
            cmd.append("--airplay")
            if self.abr.isChecked(): cmd.append("--adaptive")
        if t == 0:
            cmd.append("--rtc")
            if self.split.isChecked() and self.audio.isChecked(): cmd.append("--split-av")
        cmd += ["--encoder", "cpu" if self.encsel.currentIndex() == 0 else "gpu"]
        self._launch_cast(cmd)

    def casting(self): return bool(self.cast or self._recon)

    def _launch_cast(self, cmd):
        self._net_failed = self._session_at = self._tv_left = None
        if not self._netlog: self._netlog = netlog.NetLog(cmd[2], CACHE / "network.log", tvcast.spawn)   # goes on during the reconnections
        self._cast_cmd, self._hangs_before, self._capture_failed = cmd, gpu_hangs(), False
        self._tv_airplay, self._tv_misses, self._tv_closed = False, 0, False
        if not hasattr(self, "_tvwatch"):
            self._tvwatch = QTimer(self); self._tvwatch.setInterval(2000); self._tvwatch.timeout.connect(self._watch_tv)
        if "--airplay" in cmd: self._tvwatch.start()
        # If this app dies, the cast ends too. The signal follows the thread that starts it, so keep this call on the interface thread.
        self.cast = subprocess.Popen(["setpriv", "--pdeathsig", "TERM", "--", *cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                     env={**os.environ, "PYTHONUNBUFFERED": "1"})
        self.go.setText(tr("Stop casting")); self._casting_style(True); self.set_info(tr("Starting… allow the screen sharing if KDE asks."))
        self._cast_live = False; self.cast_stopping = False; self.refresh_tray(); self._web_changed(); bg(self._read_cast, self.cast)

    def set_info(self, t): self.cast_info.setText(t); self._web_changed()

    def _casting_style(self, on):
        self.go.setProperty("casting", on); self.go.style().unpolish(self.go); self.go.style().polish(self.go)

    def _read_cast(self, proc):
        last = ""
        try:   # log of the last cast and the one before, to find out why they dropped
            CACHE.mkdir(parents=True, exist_ok=True); path = CACHE / "cast.log"
            if path.exists(): os.replace(path, CACHE / "cast.log.1")
            log = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", errors="replace")
        except OSError: log = None
        size = 0
        for line in proc.stdout:
            line = line.strip()
            if log and size < 2_000_000:
                try: size += log.write(f"{time.strftime('%F %T')} {line}\n"); log.flush()
                except OSError: log = None          # disk full: keep reading, or the cast would block
            if line == "@@PIN": ui(self.ask_pin, proc); continue
            if line == "@@STARTED": ui(self._cast_started); continue
            if line: last = line; ui(self.set_info, line[-160:])
            if CAPTURE_FAILED.search(line): self._capture_failed = True
            if "mirror session ready" in line: self._session_at = time.monotonic()
            m = NET_FAILED.search(line)
            if m: self._net_failed = time.monotonic() - float(m[1])     # when the TV stopped receiving
        proc.wait()
        try:
            if log: log.write(f"{time.strftime('%F %T')} [app] process ended, code {proc.returncode}\n"); log.close()
        except OSError: pass
        ui(self._cast_done, proc, last)

    def _watch_tv(self):
        """While mirroring over AirPlay, the TV sometimes leaves it and the sender goes on as if nothing had happened."""
        if not self.cast: return self._tvwatch.stop()
        if not self._cast_live or self.cast_stopping or not self.tv or not self.fg: return
        if self.fg["id"] == "airplay": self._tv_airplay, self._tv_misses = True, 0; return
        if not self._tv_airplay: return
        self._tv_misses += 1
        if self._tv_misses >= 3:   # about 6 s out of AirPlay
            self._tv_closed = self.cast_stopping = True; self.go.setEnabled(False)
            self.cast.send_signal(signal.SIGINT)

    def _cast_started(self):
        self._cast_live = True; self.notify(tr("Cast resumed") if self._recon else tr("Cast started"), self.transp.currentText())

    def _retry_on_cpu(self, proc):
        """A cast with the GPU that dropped by a hang or a capture failure starts again once with the CPU."""
        cmd = getattr(self, "_cast_cmd", [])
        if self.cast_stopping or self.cast or proc.returncode in (0, None, -2, 130) or cmd[-2:] != ["--encoder", "gpu"]: return False
        hang = gpu_hangs() > self._hangs_before
        if not (hang or (self._capture_failed and not self._net_failed)): return False
        why = tr("The GPU hung") if hang else tr("The capture with the GPU failed")
        self._cast_live = False; self._launch_cast(cmd[:-1] + ["cpu"])
        self.set_info(tr("{reason}; resuming with the CPU…", reason=why)); self.notify(why, tr("Resuming the cast with the CPU"))
        return True

    def _reconnect(self, proc):
        """AirPlay interrupted by the network: waits for the TV and starts again, unless someone stopped it, turned the TV off or left AirPlay there."""
        r, now = self._recon, time.monotonic()
        if self.cast_stopping or self.cast or proc.returncode in (0, None, -2, 130) or "--airplay" not in self._cast_cmd: return False
        if r and self._session_at and now - self._session_at >= 60: r = None      # the resumed cast lasted, so count again
        if not r and not self._net_failed: return False
        if not r: r = {"n": 0, "fg": None}; self.notify(tr("Cast interrupted"), tr("The network or the TV stopped answering; trying to reconnect"))
        elif r["n"] >= RECON_MAX: return False
        r.update(fg=None, stall=self._net_failed, next=now + 3 + 3 * r["n"], until=now + RECON_WAIT); self._recon = r
        self._cast_live = False; self.set_info(tr("Connection to the TV interrupted; reconnecting…")); self.refresh_tray()
        if not hasattr(self, "_recon_t"):
            self._recon_t = QTimer(self); self._recon_t.setInterval(1000); self._recon_t.timeout.connect(self._recon_tick)
        self._recon_t.start(); return True

    def _recon_tick(self):
        r, now = self._recon, time.monotonic()
        if not r or self.cast: return self._recon_t.stop()
        if now < r["next"]: return
        # Leaving AirPlay on the TV causes the same failure, but the app changes together with the stop, not seconds later.
        if self._tv_left and r["stall"] and self._tv_left <= r["stall"] + 3: return self._recon_end(tr("The TV left AirPlay: the cast has ended."))
        if self._tv_was_off or (self.tv and self._tv_power in ("Active Standby", "Suspend", "Power Off")): return self._recon_end(tr("The TV was turned off: the cast has ended."))
        fg = self.fg["id"] if self.tv and self.fg else None
        if fg and fg != "airplay":
            if r["fg"] and fg != r["fg"]: return self._recon_end(tr("The TV is in use: the cast has ended."))   # someone opened another app
            r["fg"] = fg
        if now > r["until"]: return self._recon_end(tr("Could not reconnect to the TV."))
        if not self.tv or not self._tv_power: return self.set_info(tr("Waiting for the TV to answer to reconnect…"))
        r["n"] += 1; self._recon_t.stop(); self._launch_cast(self._cast_cmd)
        self.set_info(tr("Reconnecting to the TV (attempt {n} of {total})…", n=r['n'], total=RECON_MAX))

    def _recon_end(self, msg):
        self._recon = None; self._recon_t.stop(); self._cast_finish(); self.set_info(msg); self.notify(tr("Cast ended"), msg)

    def _cast_finish(self):
        """Puts the interface, and the options that mirroring from the phone changed, back to the stopped state."""
        prev = getattr(self, "_mirror_prev", None); self._mirror_prev = None
        if prev:
            self.mon.setCurrentIndex(prev[0]); self.custom.setCurrentText(prev[1]); self.transp.setCurrentIndex(prev[2]); self.audio.setChecked(prev[3]); self.encsel.setCurrentIndex(prev[4]); self._save()
        self._cast_live = False; self.cast_stopping = False
        if self._netlog: self._netlog.stop(); self._netlog = None
        self.go.setEnabled(True); self.go.setText(tr("Start casting")); self._casting_style(False); self.refresh_tray(); self._web_changed()

    def _cast_done(self, proc, last=""):
        if self.cast is proc: self.cast = None
        if self._retry_on_cpu(proc) or self._reconnect(proc): return
        was_live, stopping = self._cast_live, self.cast_stopping; self._recon = None; self._cast_finish()
        bad = proc.returncode not in (0, None, -2, 130)
        self.set_info(tr("Ended with an error: {error}", error=last[-140:]) if bad and last else tr("The cast has ended."))
        if getattr(self, "_tv_closed", False): self.set_info(tr("The TV left AirPlay: the cast has ended."))
        self.refresh_tray(); self._web_changed()
        if bad: self.notify(tr("Cast interrupted"), last[-120:] or tr("Cast error"))
        elif was_live or stopping: self.notify(tr("Cast ended"), tr("The screen is no longer being sent to the TV"))

    # ================= web interface for the phone =================
    def _web_changed(self):
        if self.web: self.web.changed()

    def on_web(self, on): self._save(); self.apply_web(on)

    def apply_web(self, on):
        if on and not self.web:
            cfg = tvcast.load_cfg(); tok = cfg.get("web_token") or secrets.token_urlsafe(18)
            if tok != cfg.get("web_token"): tvcast.save_cfg(web_token=tok)
            self.pc_key = cfg.get("pc_key") or self._new_pc_key()   # before the server, so it is already in the QR code
            try:
                self._cert_ips = self._net_ips(); tls = webui.ensure_cert(self._cert_ips, self._cert_names())
                self.web = webui.WebUI(self, tok, int(cfg.get("web_port", 8780)), tls); self.web.start()
            except OSError as e:
                self.web = None; self.webon.blockSignals(True); self.webon.setChecked(False); self.webon.blockSignals(False)
                self.say_toast(tr("Web interface unavailable: {error}", error=e))
        elif not on and self.web: self.web.stop(); self.web = None
        self.apply_pc(); self.refresh_tray()

    def _my_ip(self):
        try: return tvcast.my_ip(self.ip.text().strip() or tvcast.load_cfg().get("ip") or "192.168.0.1")
        except OSError: return "127.0.0.1"

    def _net_ips(self): return sorted({self._my_ip(), *(x["ip"] for x in self.pc_net())} - {"127.0.0.1"})

    @staticmethod
    def _cert_names(): n = socket.gethostname(); return [n] + ([n + ".local"] if "." not in n else [])

    def _check_cert(self):
        """The network may come up after the app, or the address may change."""
        ips = self._net_ips() if self.web and self.web.sport else []
        if set(ips) <= set(self._cert_ips): return
        self._cert_ips = ips; web = self.web; names = self._cert_names()
        def run():
            try: web.use_cert(webui.ensure_cert(ips, names))
            except (OSError, ssl.SSLError): pass
        bg(run)

    def web_link(self, secure=None):
        if not self.web: return ""
        if secure is None: secure = self.https_pref or self.pc_pref or self.files_pref     # the computer control exists only over HTTPS
        if secure and self.web.sport:  # without HTTPS it falls back to HTTP, and the preference is kept
            pk = f"&pk={self.pc_key}" if self.pc_key else ""     # always in the QR code: reading it once is enough, even with the control off
            return f"https://{self._my_ip()}:{self.web.sport}/?t={self.web.token}{pk}"
        return f"http://{self._my_ip()}:{self.web.port}/?t={self.web.token}"

    # ================= play on the TV: video, audio and images played by the TV itself =================
    def _play_init(self):
        def tvcall(uri, payload, cb=None):
            tv = self.tv
            if not tv: raise playto.PlayError(tr("Not connected to the TV"))
            tv.call(uri, payload, cb)
        try:
            cfg = tvcast.load_cfg(); sc = int(cfg.get("sub_scale", 100)) / 100.0
            sd = float(cfg.get("sub_delay", 0)); sp = float(cfg.get("sub_pos", 0)); pm = cfg.get("play_mode", "auto")
        except (TypeError, ValueError):
            sc, sd, sp, pm = 1.0, 0.0, 0.0, "auto"
        self.player = playto.Player(lambda: self.tv.ip if self.tv else None, lambda: tvcast.my_ip(self.tv.ip) if self.tv else "", tvcall,
                                    lambda: ui(self._play_changed), tvkey=lambda k: self.tv and self.tv.button(k), sub_scale=sc, sub_delay=sd, sub_pos=sp, play_mode=pm); self.player.set_down(tv=tvcast.load_cfg().get("down_tv") is True)
        self.player.sub_media = str(tvcast.load_cfg().get("sub_media") or "")
        self.player.on_media = lambda: ui(lambda: tvcast.save_cfg(sub_media=self.player.sub_media, sub_delay=self.player.sub_delay))
        self._awake = None; self.klink = kodilink.KodiLink(self.player, self._kodi_ready)
        self.klink.nav.on_open = self._kodi_home
        try: self.klink.start()
        except OSError as e: self.klink = None; print("Kodi:", e, file=sys.stderr)

    # ---- mirror of the Kodi navigation for the phone and the Kodi tab
    def _kodi_home(self):
        """Kodi opened, from here or not: it stays on the notebook screen. It starts where the cursor is, which may be the TV."""
        p = self.tv_port()
        for w in (0, 3) if p else (): time.sleep(w); koditv.to_notebook(p[0])

    def kodi_nav(self): return self.klink.nav if self.klink else None

    def show_kodi(self, start=False):
        """Kodi tab of the app. With `start` it also opens Kodi if it is closed."""
        if hasattr(self, "koditab"): self.show_front(); self.tabs.setCurrentWidget(self.koditab)
        if start:
            r = self.kodi_action({"cmd": "launch"})
            if not r["ok"]: self.say_toast(r["error"])

    def kodi_action(self, d):
        nav = self.kodi_nav()
        return nav.command(d) if nav else {"ok": False, "error": tr("The Kodi channel did not open: restart TV Cast")}

    @staticmethod
    def kodi_image(path, h):
        """Kodi image reduced to a QImage, or None. Can be called from any thread."""
        from PyQt6.QtGui import QImageReader
        r = QImageReader(path); r.setDecideFormatFromContent(True); s = r.size()
        if s.isValid() and s.height() > h: r.setScaledSize(QSize(max(1, min(h * 3, s.width() * h // s.height())), h))
        im = r.read(); return None if im.isNull() else kodi_tile(im)

    def kodi_art(self, key):
        """Cover as JPEG or icon as PNG of an item that Kodi listed, or None. Only what was read as an image leaves here."""
        nav = self.kodi_nav(); p = nav.art(key) if nav else ""; im = self.kodi_image(p, 420) if p else None
        if im is None: return None
        from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
        if im.hasAlphaChannel():      # icon: the transparent background lets the page theme show
            ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.OpenModeFlag.WriteOnly); im.scaledToHeight(min(im.height(), 192), Qt.TransformationMode.SmoothTransformation).save(buf, "PNG"); return bytes(ba)
        flat = QImage(im.size(), QImage.Format.Format_RGB32); flat.fill(QColor("#20232c")); q = QPainter(flat); q.drawImage(0, 0, im); q.end()
        ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.OpenModeFlag.WriteOnly); flat.save(buf, "JPEG", 82); return bytes(ba)

    def _kodi_ready(self):
        """Empty if Kodi can send a video now, otherwise the reason. Called outside the interface thread."""
        if not self.tv: return tr("The TV is not connected to TV Cast")
        if self._tv_power in ("Active Standby", "Suspend", "Power Off"): return tr("The TV is off")
        if self.casting(): return tr("The screen is being cast to the TV")
        return ""

    def _keep_awake(self, on):
        """While the TV downloads the video from this computer, it must not suspend for inactivity. Plasma releases it by itself if the app closes.
        It does not wait for the answer: _awake is None when released, 0 while asking, or the number used to release it."""
        self._awake_on = on
        try:
            from PyQt6.QtCore import QMetaType
            from PyQt6.QtDBus import QDBusConnection, QDBusMessage, QDBusArgument, QDBusPendingCallWatcher, QDBusPendingReply
            def msg(m, *a):
                n = "org.freedesktop.PowerManagement"; q = QDBusMessage.createMethodCall(n, "/org/freedesktop/PowerManagement/Inhibit", n + ".Inhibit", m); q.setArguments(list(a)); return q
            bus = QDBusConnection.sessionBus()
            if on and self._awake is None:
                self._awake = 0; self._awake_w = w = QDBusPendingCallWatcher(bus.asyncCall(msg("Inhibit", "TV Cast", tr("The TV is playing a video from this computer"))), QApplication.instance())
                def done(_):
                    r = QDBusPendingReply(w); c = None if r.isError() else r.argumentAt(0); self._awake = c if isinstance(c, int) and c else None
                    if self._awake and not self._awake_on: self._keep_awake(False)
                w.finished.connect(done)
            elif not on and self._awake:
                a = QDBusArgument(); a.add(self._awake, QMetaType.Type.UInt.value); self._awake = None; bus.asyncCall(msg("UnInhibit", a))
        except Exception: self._awake = None

    def play_state(self): return self.player.state()

    def play_diag(self): return self.player.diag()

    def play_action(self, d):
        """The "play" and "playctl" actions of the phone and the PC. Runs in any thread, and "play" blocks until the TV starts."""
        if d.get("cmd") == "down_tv":           # a preference, so it also works with the TV off
            if not isinstance(d.get("value"), bool): return {"ok": False, "error": tr("invalid request")}
            self.player.set_down(tv=d["value"]); tvcast.save_cfg(down_tv=d["value"]); ui(self._down_changed); return {"ok": True}
        if not self.tv: return {"ok": False, "error": tr("Not connected to the TV")}
        try:
            if d.get("do") == "play":
                url = d.get("url"); title = d.get("title", "")
                if not isinstance(url, str) or not isinstance(title, str): return {"ok": False, "error": tr("invalid request")}
                return {"ok": True, **self.player.start(url, title[:200])}      # never local: files of the PC only through the File button of the app
            cmd = d.get("cmd")
            if cmd == "sub": self.player.select_kodi_sub(d.get("index")); return {"ok": True}
            if cmd == "audio":
                if not isinstance(d.get("value"), str) or len(d["value"]) > 40: return {"ok": False, "error": tr("Invalid audio track")}
                self.player.set_audio(d["value"]); return {"ok": True}
            if cmd == "to_kodi": self.player.kodi_handoff(); return {"ok": True}
            if cmd == "next": self.player.kodi_next(); return {"ok": True}
            if cmd == "prev": self.player.kodi_prev(); return {"ok": True}
            if cmd in ("sub_scale", "sub_delay", "sub_pos"):
                val = d.get("value")
                if cmd == "sub_scale":
                    if not isinstance(val, (int, float)) or isinstance(val, bool) or not 50 <= val <= 200: return {"ok": False, "error": tr("Invalid size")}
                    self.player.set_sub_scale(val / 100.0); tvcast.save_cfg(sub_scale=int(val))
                elif cmd == "sub_delay":
                    if not isinstance(val, (int, float)) or isinstance(val, bool) or not abs(val) <= playto.SUB_DELAY_MAX: return {"ok": False, "error": tr("Invalid delay")}
                    self.player.set_sub_delay(val); tvcast.save_cfg(sub_delay=float(val))
                else:
                    if not isinstance(val, (int, float)) or isinstance(val, bool) or not 0 <= val <= 40: return {"ok": False, "error": tr("Invalid position")}
                    self.player.set_sub_pos(val); tvcast.save_cfg(sub_pos=int(val))
                return {"ok": True}
            if cmd == "play_mode":
                val = d.get("value")
                if val not in ("auto", "page", "native"): return {"ok": False, "error": tr("invalid mode")}
                self.player.set_play_mode(val); tvcast.save_cfg(play_mode=val); return {"ok": True}
            if cmd not in ("play", "pause", "stop", "seek"): return {"ok": False, "error": tr("invalid command")}
            self.player.control(cmd, d.get("pos")); return {"ok": True}
        except playto.PlayError as e: return play_error(e)
        except Exception as e: return {"ok": False, "error": tr("Unexpected failure: {error}", error=str(e)[:100])}

    def _airrx_changed(self):
        w = getattr(self, "rxtab", None)
        if w: w.refresh()
        self._web_changed()

    def elem_state(self, now=False):
        """Improvements for Elementum, or None without Elementum. The files are looked at again after 5 s, or at once with `now`."""
        if not koditv.available(): return None
        t = time.monotonic()
        if now or t - getattr(self, "_elem_t", -9) > 5: self._elem = elempatch.status(); self._elem_t = t
        return self._elem

    def elem_run(self, what):
        """Applies or undoes the improvements. Returns whether it worked and the text to show."""
        try: elempatch.run(what); err = ""
        except OSError as e: err = str(e.strerror or e)
        if not err: tvcast.save_cfg(elem="yes" if what == "apply" else "no")
        row = getattr(getattr(self, "playtab", None), "elem", None)
        if row: row.refresh()
        else: self.elem_state(True)
        self._web_changed()
        if err: return False, tr("Could not change Elementum: {error}", error=err)
        t = tr("Improvements applied to Elementum.") if what == "apply" else tr("Elementum is back to the original files.")
        return True, t + " " + tr("Restart Kodi to see the change.") if koditv.age() is not None else t

    def airrx_state(self):
        """AirPlay receiver of this computer, for the phone. It only tells whether there is a PIN."""
        w = getattr(self, "rxtab", None); st = self.airrx.state(); o = w.opts() if w else airrecv.clean(None)
        return {"ok": self.airrx.available(), "on": o["on"], "running": st["running"], "name": o["name"], "pin": bool(o["pin"]),
                "device": (st["device"] or tr("device")) if st["clients"] or st["device"] else "", "error": st["error"]}

    def _down_changed(self):
        w = getattr(self, "playtab", None)
        if w and hasattr(w, "downtv"): w.downtv.setChecked(self.player.down_tv)
        self._web_changed()

    def _play_changed(self):
        self._keep_awake(bool(self.player.st["active"]))
        w = getattr(self, "playtab", None)
        if w and w.isVisible(): w.refresh()

    def copy_web_link(self):
        l = self.web_link()
        if l: QApplication.clipboard().setText(l); self.say_toast(tr("Link copied ({link}): paste it in the phone browser", link=l.split('?')[0]))

    def _glyph(self, btn, kind):
        self._glyphs.append((btn, kind)); btn.setIcon(glyph_icon(kind)); btn.setIconSize(QSize(20, 20))

    def retheme(self):
        for b, k in self._glyphs: b.setIcon(glyph_icon(k))
        self.centralWidget().update()
        if getattr(self, "kbdlg", None): self.kbdlg.refresh()
        self._web_changed()

    def open_appearance(self):
        AppearanceDialog(self).exec()

    def open_mouse(self):
        self.show_front(); self.tabs.setCurrentWidget(self.km_tab); self.mousedlg.refresh()

    def mouse_feed(self, dx=0, dy=0, scroll=0, click=None):
        """Virtual mouse, thread-safe: moves, scrolls and clicks the TV cursor. Accepted clicks: left, back, home."""
        if not self.tv: return False
        self.pump.feed(dx, dy, scroll, click if click in ("left", "back", "home") else None); return True

    # ----- control of the computer itself from the phone
    def _new_pc_key(self):
        k = secrets.token_urlsafe(24); tvcast.save_cfg(pc_key=k); return k

    def set_pc_control(self, on):
        self.pc_pref = bool(on)
        self._save(); self.apply_pc()

    def apply_pc(self):
        self._pw_apply()
        if self.pc_pref and self.web: self.pc.start()
        elif self._desk and self.pc.ready: bg(lambda: (self.pc.screen("leave"), self.pc.stop(), ui(self._pc_changed)))      # gives the windows back before losing the control
        else: self.pc.stop()
        self._pc_changed()

    def pc_status(self):
        if not self.pc_pref: return ""
        if self.pc.ready: return tr("Computer control is on.")
        return self.pc.error or tr("Allow the control in the KDE dialog that appeared.")

    def _pc_changed(self):
        self.phonedlg.refresh(); self._web_changed()

    def pc_action(self, d):
        """Requests of the page meant for this computer. Runs in the thread of the HTTP server."""
        if not self.pc_pref: return {"ok": False, "error": tr("Turn it on in the computer app: Connect the phone › Allow controlling this computer")}
        if not d.get("_secure"): return {"ok": False, "error": tr("The computer control only works through the HTTPS link")}
        if not d.get("_pc"): return {"ok": False, "error": tr("This phone is not authorized: tap Authorize this phone"), "auth": False}
        if not self.web or not self.pc.ready: return {"ok": False, "error": self.pc.error or tr("Allow the control in the KDE dialog, on the computer")}
        if d.get("do") == "pwfocus": return self.pwatch.wait(d.get("was") is True, kind=d["kind"] if type(d.get("kind")) is int else None)
        if d.get("do") == "pwdetect": return self.set_pwdetect(d.get("on") is True)
        if d.get("do") == "appfav": return self.pc_fav(d.get("id"), d.get("on") is True)
        r = self.pc.handle(d)
        if d.get("do") == "apps": r["favs"] = self.pc_favs if self.pc_favs is not None else self.pc.starters()
        return r

    def pc_fav(self, i, on):
        """Favorite programs of the computer. Until the first change they are the browser, the files and the settings."""
        if on and not self.pc.apps.get(i): return {"ok": False, "error": tr("That program is no longer on the computer")}
        new = self.pc_favs if self.pc_favs is not None else self.pc.starters(); new = [x for x in new if x != i] + [i] * on
        if len(new) > 24: return {"ok": False, "error": tr("There are already 24 favorites. Remove one first")}
        def save(): self.pc_favs = new; self._save(); return {"ok": True, "favs": new}
        return self.call_ui(save)

    def pc_icon(self, i):
        """PNG of the icon of a program in the menu, or None. The icon themes only answer in the interface thread."""
        a = self.pc.apps.get(i)
        if not a: return None
        def draw():
            from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
            ic = QIcon(a["icon"]) if a["icon"].startswith("/") else QIcon.fromTheme(a["icon"]); pm = ic.pixmap(QSize(128, 128), 1.0)
            if pm.isNull(): return b""
            ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.OpenModeFlag.WriteOnly); pm.save(buf, "PNG"); return bytes(ba)
        if a["icon"] not in self._pc_icons: self._pc_icons[a["icon"]] = self.call_ui(draw) if a["icon"] else b""
        return self._pc_icons[a["icon"]] or None

    def _pw_apply(self):
        if self.pw_pref and self.pc_pref and self.web: self.pwatch.start(); bg(self._pw_service)
        else: self.pwatch.stop()

    def _pw_service(self):
        """The accessibility service starts turned off at every login."""
        if pwfocus.service() is False and self.pw_pref and pwfocus.service(True) and not self.a11y_mine: self.a11y_mine = True; ui(self._save)

    def set_pwdetect(self, on):
        """The accessibility service goes back to what it was, unless something else had turned it on."""
        was = pwfocus.service()
        if on and (was is None or not was and not pwfocus.service(True)): return {"ok": False, "error": tr("This computer does not offer the accessibility service")}
        if not on and self.a11y_mine: pwfocus.service(False)
        def save(): self.pw_pref = on; self.a11y_mine = on and (self.a11y_mine or not was); self._save(); self._pw_apply(); return {"ok": True, "on": on}
        return self.call_ui(save)

    def set_files(self, on): self.files_pref = bool(on); self._save(); self._pc_changed()

    def files_on(self): return self.files_pref and bool(self.web)

    def files_gate(self, secure, auth):
        """None if this phone may use the files, otherwise what to tell it."""
        if not self.files_on(): return {"error": tr("Turn it on in the computer app: Connect the phone › Allow opening and organizing files"), "off": True}
        if not secure: return {"error": tr("The files of the computer only open through the HTTPS link")}
        if not auth: return {"error": tr("This phone is not authorized"), "auth": False}

    def files_action(self, d):
        """Files of this computer asked by the page. Runs in the thread of the HTTP server."""
        e = self.files_gate(d.get("_secure"), d.get("_pc"))
        return {**e, "ok": False} if e else self.files.handle(d)

    def _play_file(self, path):
        if not self.tv: raise pcfiles.FileError(tr("Not connected to the TV"))
        try: return self.player.start(path, local=True)
        except playto.PlayError as e: raise pcfiles.FileError(str(e))

    def pc_auth(self, d):
        """Authorizes a phone without reading the QR code again. Runs in the thread of the HTTP server. The key only leaves after someone clicks Allow on the computer screen."""
        if not d.get("_secure"): return {"ok": False, "error": tr("The computer control only works through the HTTPS link")}
        if d.get("check"): return {"ok": True, "auth": bool(d.get("_pc"))}
        if not (self.pc_pref or self.files_pref): return {"ok": False, "error": tr("Turn it on in the computer app: Connect the phone › Allow controlling this computer")}
        if "id" in d:
            st = self.pcgate.status(d["id"], d["_ip"])
            return {"ok": True, "st": st, "pk": self.pc_key} if st == "ok" else {"ok": True, "st": st}
        try: r, new = self.pcgate.request(d["_ip"])
        except ValueError as e: return {"ok": False, "error": str(e)}
        if new: ui(self._pc_ask, r)
        return {"ok": True, "id": r["id"], "code": r["code"]}

    def _pc_ask(self, r):
        if self.pcask: self.pcask.close()
        what = tr("mouse and keyboard and your files") if self.pc_pref and self.files_pref else tr("mouse and keyboard") if self.pc_pref else tr("your files")
        b = self.pcask = QMessageBox(QMessageBox.Icon.Question, tr("TV Cast: authorize phone"), tr("The phone {ip} wants to use this computer: {what}.\n\nCode: {code}", ip=r["ip"], what=what, code=r["code"]))
        b.setInformativeText(tr("Allow it only if the same code is showing on your phone."))
        yes = b.addButton(tr("Allow"), QMessageBox.ButtonRole.AcceptRole); no = b.addButton(tr("Refuse"), QMessageBox.ButtonRole.RejectRole)
        b.setDefaultButton(no); b.setEscapeButton(no); b.setModal(False); b.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        def done(_=0):
            self.pcgate.answer(r["id"], b.clickedButton() is yes)
            if self.pcask is b: self.pcask = None
            b.deleteLater()
        b.finished.connect(done); t = QTimer(b); t.setSingleShot(True); t.timeout.connect(b.reject); t.start(int(self.pcgate.TTL * 1000))
        b.show(); b.raise_(); b.activateWindow(); self.notify(tr("Authorize phone"), tr("A phone wants to use this computer. Code: {code}", code=r['code']))

    def mouse_action(self, d):
        """The "mouse" action of the web page. Runs in the thread of the HTTP server, without the interface."""
        def num(k, lim):
            v = d.get(k, 0)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")): raise ValueError(k)
            return max(-lim, min(lim, round(v)))
        try: dx, dy, sc = num("dx", 2000), num("dy", 2000), num("scroll", 12)
        except ValueError as e: return {"ok": False, "error": tr("invalid value: {name}", name=e)}
        click = d.get("click")
        if click not in (None, "left", "back", "home"): return {"ok": False, "error": tr("invalid click")}
        if not self.mouse_feed(dx, dy, sc, click): return {"ok": False, "error": tr("Not connected to the TV")}
        return {"ok": True}

    def open_keyboard(self):
        self.show_front(); self.tabs.setCurrentWidget(self.km_tab); self.kbdlg.refresh(); self.kbdlg.edit.setFocus()

    def kb_reset(self):
        """Empties the field of the virtual keyboard when it no longer matches the one on the TV."""
        d = getattr(self, "kbdlg", None)
        if d: d.edit.clear(); d.prev = ""

    def yt_mode(self):
        """YouTube in the foreground and no system text field active on the TV: the text goes through the on-screen keyboard of YouTube."""
        return bool(self.tv and self.fg and self.fg["id"].startswith("youtube.leanback") and not self.kb.get("focus"))

    def send_text(self, dele=0, ins="", enter=False):
        """Virtual keyboard: erases characters, inserts text and presses Enter in the focused text field of the TV, in this order."""
        if not self.tv: return
        if self.yt_mode(): return self.ytin.send(dele, ins, enter)
        if dele: self.call("com.webos.service.ime/deleteCharacters", {"count": dele})
        if ins: self.call("com.webos.service.ime/insertText", {"text": ins, "replace": 0})
        if enter: self.call("com.webos.service.ime/sendEnterKey")

    def open_screen(self):
        if self.scrdlg is None: self.scrdlg = ScreenDialog(self)
        self.scrdlg.show(); self.scrdlg.raise_(); self.scrdlg.activateWindow()

    def open_info(self):
        if self.infodlg is None: self.infodlg = TvInfoDialog(self)
        self.infodlg.show(); self.infodlg.raise_(); self.infodlg.activateWindow()

    def capture_jpeg(self, max_age=0.12, soft=False):
        """Screen capture of the TV as JPEG. Thread-safe, and very close captures reuse the previous one. Call it outside the interface thread."""
        tv = self.tv
        if not tv: raise OSError(tr("Not connected to the TV"))
        if soft and (self.ytin.busy or not self.ytin.q.empty()): raise OSError(tr("typing on the TV"))   # the thumbnail does not get in the way of typing
        if not self._cap_lock.acquire(timeout=8): raise OSError(tr("the TV is busy with another capture"))
        try:
            c = self._cap
            if c and c[2] is tv and not c[3] and time.time() - c[0] < max_age: return c[1]
            if c and c[2] is tv and c[3] and time.time() - c[0] < 3: raise OSError(c[3])   # it has just failed, so do not insist at every request
            try: jpg = tv.capture()
            except OSError as e: self._cap = (time.time(), None, tv, str(e)); raise
            self._cap = (time.time(), jpg, tv, ""); return jpg
        finally: self._cap_lock.release()

    def tv_info(self):
        """What the TV lets us read. It makes many calls in a row, so call it outside the interface thread."""
        tv = self.tv
        if not tv: raise OSError(tr("Not connected to the TV"))
        with self._info_lock:                        # one reading at a time, and requests in a row reuse the result of a few seconds ago
            c = self._info
            if c and c[2] is tv and time.time() - c[0] < 2.5: return c[1]
            d = self._tv_info(tv); self._info = (time.time(), d, tv); return d

    def _tv_info(self, tv):
        t_end = time.time() + 12; dead = []
        def one(uri, p=None):
            if dead or time.time() > t_end: return {}
            r, e = tv.call_sync(uri, p, 3)
            if isinstance(e, TimeoutError): dead.append(1)       # silent TV: give up soon instead of waiting for every call
            return r if isinstance(r, dict) and not e and r.get("returnValue", True) else {}
        def st(cat, k): return (one("settings/getSystemSettings", {"category": cat, "keys": [k]}).get("settings") or {}).get(k)
        si, pw, so, au = (one("system/getSystemInfo"), one("com.webos.service.tvpower/power/getPowerState"),
                          one("com.webos.service.apiadapter/audio/getSoundOutput"), one("audio/getStatus"))
        tz = st("time", "timeZone"); pic = {k: st("picture", k) for k in ("brightness", "contrast", "color", "backlight", "energySaving")}
        return {"model": si.get("modelName"), "power": pw.get("state"), "sound_output": so.get("soundOutput"), "volume": au.get("volume"), "mute": au.get("mute"),
                "sound_mode": st("sound", "soundMode"), "av_sync": st("sound", "avSync"), "picture": {k: v for k, v in pic.items() if v is not None},
                "country": st("option", "country"), "tz": tz.get("ZoneID") if isinstance(tz, dict) else None,
                "fg": self.app_title(self.fg["id"]) if self.fg else None, "sound_outputs": [{"id": k, "label": t} for k, t in SOUND_OUT.items()]}

    def open_phone(self):
        self.phonedlg.show(); self.phonedlg.raise_(); self.phonedlg.activateWindow()

    def icon_path(self, app_id): return self._icons.get(app_id)

    def pwa_icon(self, size):
        """Square opaque PNG, since iOS requires an opaque background in the home screen icon: a TV over a blue gradient."""
        size = size if size in (180, 192, 512) else 192
        if size not in self._pwa_icons:
            from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
            im = QImage(size, size, QImage.Format.Format_RGB32); p = QPainter(im); p.setRenderHint(QPainter.RenderHint.Antialiasing)
            from PyQt6.QtGui import QLinearGradient
            g = QLinearGradient(0, 0, size, size); g.setColorAt(0, QColor("#3ab0ee")); g.setColorAt(1, QColor("#2466c4")); p.fillRect(0, 0, size, size, g)
            u = size / 100.0; pen = QPen(QColor("white"), 6.5 * u); pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin); pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(22 * u, 28 * u, 56 * u, 38 * u), 7 * u, 7 * u)       # screen, inside the safe area of the icon
            p.drawLine(QPointF(38 * u, 76 * u), QPointF(62 * u, 76 * u))                  # stand
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(255, 255, 255, 235)); p.drawPolygon(QPolygonF([QPointF(44 * u, 40 * u), QPointF(44 * u, 55 * u), QPointF(58 * u, 47.5 * u)]))  # play
            p.end(); ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.OpenModeFlag.WriteOnly); im.save(buf, "PNG"); self._pwa_icons[size] = bytes(ba)
        return self._pwa_icons[size]

    def call_ui(self, fn): return call_ui(fn)

    def pc_net(self):
        """Addresses of this computer on the local network, for the page: [{ip, kind, tv}], where `tv` marks the one that talks to the TV. Read again every 5 s."""
        c = getattr(self, "_pcnet", None); tvip = self.ip.text().strip()
        if c and c[1] == tvip and time.monotonic() - c[0] < 5: return c[2]
        F, T = QNetworkInterface.InterfaceFlag, QNetworkInterface.InterfaceType; out = []; me = "" if re.search("[^0-9.]", tvip) else self._my_ip()      # a name instead of a number does not query DNS in the interface
        for i in QNetworkInterface.allInterfaces():
            fl = i.flags(); kind = {T.Ethernet: tr("Cable"), T.Wifi: "Wi-Fi"}.get(i.type())
            if not kind or not fl & F.IsRunning or fl & F.IsLoopBack: continue
            real = os.path.exists(f"/sys/class/net/{i.name()}/device")         # bridges and virtual machine cards stay out
            for e in i.addressEntries():
                a = e.ip()
                if a.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol and (real or a.toString() == me): out.append({"ip": a.toString(), "kind": kind, "tv": a.toString() == me})
        if me and not any(x["tv"] for x in out) and not me.startswith("127."): out.append({"ip": me, "kind": tr("Network"), "tv": True})
        out.sort(key=lambda x: not x["tv"]); self._pcnet = (time.monotonic(), tvip, out); return out

    def snapshot(self):
        sets = {"transp": self.transp.currentIndex(), "mon": self.mon.currentIndex(), "custom": self.custom.currentText(),
                "preset": self.preset.currentIndex(), "width": self.width.currentIndex(), "kbps": self.kbps.value(),
                "fps": self.fps.value(), "enc": self.encsel.currentIndex(), "audio": self.audio.isChecked(), "split": self.split.isChecked()}
        apps = [{"id": i, "title": self.launch[i], "icon": self._icon_ver.get(i, 0),
                 "fav": i in self.fav, "rec": i in self.recent} for i in self.apps_order]
        port = self.tv_port(); pcin = f"HDMI_{port[1]}" if port else ""
        return {"state": self.state, "status": self.status.text(), "ip": self.ip.text(), "pc_net": self.pc_net(), "volume": self.vol.value(), "mute": self.mute.isChecked(),
                "inputs": [{"id": d["id"], "label": tr("{name} (computer)", name=d.get("label") or d["id"]) if d["id"] == pcin else d.get("label") or d["id"]} for d in self.inputs], "apps": apps, "fg": self.fg, "err": {"n": self.err_seq, "msg": self.err_msg}, "kb": self.kb, "yt": self.yt_mode(), "theme": self.theme_snapshot(),
                "https_port": self.web.sport if self.web else None,
                "airrx": self.airrx_state(), "elem": self.elem_state(), "screen": self.screen_state(), "down_tv": self.player.down_tv if koditv.available() and getattr(self, "player", None) else None,
                "onpower": {"value": self.onpower, "options": self.onpower_options()},
                "pc": {"enabled": self.pc_pref, "ready": self.pc.ready, "info": self.pc_status()},
                "files": {"enabled": self.files_pref},
                "cast": {"running": self.casting(), "stopping": self.cast_stopping, "info": self.cast_info.text()}, "settings": sets,
                "options": {"transports": TRANSPORTS, "monitors": MONITORS, "resolutions": RESOLUTIONS, "presets": [p[0] for p in PRESETS],
                            "widths": [f"{w}px" for w in WIDTHS], "encoders": [tr("CPU (less delay)"), tr("GPU (saves power)")]}}

    def theme_snapshot(self):
        i = theme_info(); t = THEMES.get(TH["key"], THEMES["auto"])
        return {"key": TH["key"], "auto": i["auto"], "dark": i["dark"], "ac": i["ac"].name(), "ach": i["ach"], "veil": i["veil"].name(), "opacity": TH["opacity"]}

    def apply_settings(self, v):
        for k, w in (("transp", self.transp), ("mon", self.mon), ("preset", self.preset), ("width", self.width), ("enc", self.encsel)):
            if k in v and isinstance(v[k], int) and 0 <= v[k] < w.count(): w.setCurrentIndex(v[k])
        if isinstance(v.get("kbps"), int): self.kbps.setValue(max(500, min(20000, v["kbps"])))
        if isinstance(v.get("fps"), int): self.fps.setValue(max(10, min(60, v["fps"])))
        if "custom" in v:
            c = str(v["custom"]).strip().lower()
            if valid_res(c): self.custom.setCurrentText(c)
        for k, w in (("audio", self.audio), ("split", self.split)):
            if k in v: w.setChecked(bool(v[k]))
        self._save(); self._web_changed()

    def action(self, d):
        do = d.get("do")
        if do in ("key", "vol", "mute", "input", "launch", "media", "power", "toast", "url", "text", "soundout", "closeapp") and not self.tv and not (do == "power" and d.get("what") == "wol"):
            return {"ok": False, "error": tr("Not connected to the TV")}
        if do == "connect":
            if self.state != "busy": self.start_connect(True)
        elif do == "airrx":
            if d.get("cmd") == "disconnect": self.rxtab.disconnect_all()
            elif not isinstance(d.get("on"), bool): return {"ok": False, "error": tr("invalid request")}
            elif d["on"] and not self.airrx.available(): return {"ok": False, "error": tr("The AirPlay receiver is not installed on this computer")}
            else: self.rxtab.on.setChecked(d["on"]); self._web_changed()        # the same box of the Receive tab, so it saves and applies the same way
        elif do == "elem":
            if d.get("cmd") not in ("apply", "undo"): return {"ok": False, "error": tr("invalid request")}
            ok, text = self.elem_run(d["cmd"]); return {"ok": True, "text": text} if ok else {"ok": False, "error": text}
        elif do == "onpower":
            if not self.set_onpower(str(d.get("value") or "")): return {"ok": False, "error": tr("invalid option")}
        elif do == "disconnect":
            if self.state == "ok": self.disconnect()
        elif do == "key":
            if d.get("name") not in KEYS: return {"ok": False, "error": tr("invalid key")}
            self.key(d["name"])
        elif do == "vol":
            v = max(0, min(100, int(d.get("value", 0)))); self._lock = True; self.vol.setValue(v); self._lock = False
            self.call("audio/setVolume", {"volume": v})
        elif do == "mute":
            self._lock = True; self.mute.setChecked(bool(d.get("on"))); self._lock = False; self.call("audio/setMute", {"mute": bool(d.get("on"))})
        elif do == "input":
            if str(d.get("id")) not in [x["id"] for x in self.inputs]: return {"ok": False, "error": tr("invalid input")}
            self.call("tv/switchInput", {"inputId": str(d["id"])})
        elif do == "launch":
            if d.get("id") not in self.launch: return {"ok": False, "error": tr("unknown app")}
            self._launch(d["id"])
        elif do == "fav":
            if d.get("id") not in self.launch: return {"ok": False, "error": tr("unknown app")}
            self._fav_toggle(d["id"])
        elif do == "media":
            if d.get("cmd") not in ("rewind", "play", "pause", "stop", "fastForward"): return {"ok": False, "error": tr("invalid command")}
            self.call("media.controls/" + d["cmd"])
        elif do == "power":
            w = d.get("what")
            if w == "wol":
                err = self.wol()
                if err: return {"ok": False, "error": err}
            elif w == "screen_off": self.call("com.webos.service.tvpower/power/turnOffScreen")
            elif w == "screen_on": self.call("com.webos.service.tvpower/power/turnOnScreen")
            elif w == "off": self.call("system/turnOff")
            else: return {"ok": False, "error": tr("invalid power action")}
        elif do == "text":  # virtual keyboard: erases characters, inserts text and presses Enter on the TV
            dele, ins = d.get("delete", 0), d.get("insert", "")
            if not isinstance(dele, int) or isinstance(dele, bool) or not isinstance(ins, str) or not 0 <= dele <= 200 or len(ins) > 200:
                return {"ok": False, "error": tr("invalid text")}
            self.send_text(dele, ins, bool(d.get("enter")))
        elif do == "soundout":
            if not isinstance(d.get("output"), str) or d["output"] not in SOUND_OUT: return {"ok": False, "error": tr("invalid sound output")}
            self.call("com.webos.service.apiadapter/audio/changeSoundOutput", {"output": d["output"]})
        elif do == "closeapp":
            aid = self.fg["id"] if self.fg else None
            if not aid or aid in ("com.webos.app.home", "com.webos.app.screensaver"): return {"ok": False, "error": tr("no app to close")}
            self.call("system.launcher/close", {"id": aid})
        elif do == "toast": self.call("system.notifications/createToast", {"message": str(d.get("text", ""))[:200]})
        elif do == "url":
            u = str(d.get("url", "")).strip()
            if not u.lower().startswith(("http://", "https://")): u = "https://" + u
            self.call("system.launcher/open", {"target": u})
        elif do == "settings": self.apply_settings(d.get("values") or {})
        elif do == "cast":
            if bool(d.get("on")) != self.casting(): self.on_cast()
        elif do == "mirror":      # mirrors the real screen with sound, for sites with DRM, and restores the options on stop
            if d.get("on") is False:
                if self.casting(): self.on_cast()
            elif not self.casting():
                self._mirror_prev = (self.mon.currentIndex(), self.custom.currentText(), self.transp.currentIndex(), self.audio.isChecked(), self.encsel.currentIndex())
                self.mon.setCurrentIndex(SRC_WINDOW if d.get("window") else 0); self.transp.setCurrentIndex(2); self.audio.setChecked(True)
                self.on_cast()
                if not self.cast: self._cast_finish()
        else: return {"ok": False, "error": tr("unknown action")}
        return {"ok": True}

    # ================= life cycle =================
    def closeEvent(self, ev):
        if self.tray and self.tray.isVisible() and not self._quitting:
            ev.ignore(); self.hide(); return
        self._shutdown(); ev.accept(); QApplication.quit()

    GSC = [("vol_up", tr("TV volume +"), "CTRL+ALT+Up"), ("vol_down", tr("TV volume −"), "CTRL+ALT+Down"), ("mute", tr("Mute the TV"), "CTRL+ALT+M"),
           ("home", tr("TV home"), "CTRL+ALT+H"), ("back", tr("Back on the TV"), "CTRL+ALT+B"), ("screen_off", tr("Turn off the TV screen"), "CTRL+ALT+O"),
           ("screen_on", tr("Turn on the TV screen"), "CTRL+ALT+P"), ("play", tr("Play on the TV"), ""), ("pause", tr("Pause on the TV"), ""),
           ("tv_off", tr("Turn off the TV"), ""), ("show", tr("Show TV Cast"), "CTRL+ALT+T")]

    def _gsc_apply(self, on):
        """Turns the global shortcuts on or off, through the GlobalShortcuts portal of the desktop. Without the portal it stays quiet."""
        g = getattr(self, "_gsc", None)
        if g: g.stop(); self._gsc = None
        if not on: return
        self._gsc = g = gshort.GlobalShortcuts(self.GSC, lambda i: ui(self._gsc_do, i), lambda l: ui(self._gsc_bound, l), lambda m: ui(self._gsc_err, m), seed=not self.gsc_seeded)
        g.start()

    def _gsc_bound(self, lst):
        if not self.gsc_seeded: self.gsc_seeded = True; self._save()
        self.gsc_info = ", ".join(f"{dict((i, d) for i, d, _ in self.GSC).get(i, i)}: {t or tr('no key')}" for i, t in lst)
        self.gsc.setToolTip(tr("Registered shortcuts:\n{list}\nChange them in System Settings > Shortcuts > TV Cast", list=self.gsc_info.replace(", ", "\n")))

    def _gsc_err(self, m):
        self.gsc.setToolTip(tr("Global shortcuts unavailable: {error}", error=m))
        with open(CACHE / "errors.log", "a") as f: f.write(time.strftime("%F %T ") + "shortcuts: " + m + "\n")

    def _gsc_do(self, i):
        keys = {"vol_up": "VOLUMEUP", "vol_down": "VOLUMEDOWN", "mute": "MUTE", "home": "HOME", "back": "BACK"}
        calls = {"screen_off": "com.webos.service.tvpower/power/turnOffScreen", "screen_on": "com.webos.service.tvpower/power/turnOnScreen",
                 "play": "media.controls/play", "pause": "media.controls/pause", "tv_off": "system/turnOff"}
        if i == "show": return self.show_front()
        if not self.tv: return self.say_toast(tr("Not connected to the TV"))
        if i in keys: self.key(keys[i])
        elif i in calls: self.call(calls[i])

    def _shutdown(self):
        try: self._save_late()
        except Exception: pass
        if getattr(self, "_gsc", None): self._gsc.stop(); self._gsc = None
        if self.klink: self.klink.stop()
        try: self.player.shutdown()
        except Exception: pass
        self.files.stop()
        try: self.airrx.stop(wait=True)
        except Exception: pass
        if self._desk or self._desk_prev:
            try: self._desk_off()
            except Exception: pass
        self._recon = None
        if self._netlog: self._netlog.stop(2); self._netlog = None
        if self.cast:
            self.cast.send_signal(signal.SIGINT)
            try: self.cast.wait(timeout=8)
            except subprocess.TimeoutExpired: self.cast.kill()
        if self.web: self.web.stop(); self.web = None
        self.pc.stop(); self.pwatch.stop()
        self.pump.close()
        if self.tv: self.tv.on_close = None; self.tv.close()
        if self.tray: self.tray.hide()

    def quit_app(self):
        self._quitting = True; self._shutdown(); QApplication.quit()


def instance_lock(name):
    """Holds the lock until the process ends. Returns None if another instance has it."""
    try: CACHE.mkdir(parents=True, exist_ok=True); f = open(CACHE / f"{name}.lock", "w")
    except OSError: return True      # without the folder, only the socket tells the instances apart
    try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); return f
    except BlockingIOError: f.close(); return None
    except OSError: return f


def call_first(name, show):
    """Reaches the instance that is already open and asks for its window, if wanted."""
    s = QLocalSocket(); s.connectToServer(name)
    if not s.waitForConnected(300): return False
    if show: s.write(b"show"); s.flush(); s.waitForBytesWritten(300)
    return True


def listen_calls(name, show):
    QLocalServer.removeServer(name); srv = QLocalServer()
    def on_new():
        while c := srv.nextPendingConnection():
            def read(c=c):
                if b"show" in bytes(c.readAll()): show()
            c.readyRead.connect(read); c.disconnected.connect(c.deleteLater); read()
    srv.newConnection.connect(on_new); srv.listen(name); return srv


def main():
    global BR
    os.environ["TVCAST_LANG"] = i18n.LANG      # for the child processes
    background = "--background" in sys.argv
    name = f"tvcast-qt-{os.getuid()}"
    if call_first(name, not background): return 0  # another instance is open: only bring its window
    for _ in range(50):
        lock = instance_lock(name)      # kept in a variable: the lock ends with it
        if lock: break
        time.sleep(0.1)      # the other one is still starting and will listen soon
        if call_first(name, not background): return 0
    else: return 0
    def _hook(t, v, tb):    # an error in an interface function is logged and the app goes on, since PyQt would end the whole app
        import traceback
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            with open(CACHE / "errors.log", "a") as f: f.write(time.strftime("%F %T ") + "".join(traceback.format_exception(t, v, tb)) + "\n")
        except OSError: pass
        traceback.print_exception(t, v, tb)
    sys.excepthook = _hook
    QGuiApplication.setDesktopFileName(APP_ID)
    app = QApplication([sys.argv[0]]); app.setApplicationName("TV Cast"); app.setQuitOnLastWindowClosed(False)
    if "Breeze" in QStyleFactory.keys() and not os.environ.get("QT_STYLE_OVERRIDE"): app.setStyle("Breeze")
    win = None; early = False
    def show():
        nonlocal early
        if win: win.show_front()
        else: early = True      # asked before the window exists
    srv = listen_calls(name, show)
    global _ORIG_PAL
    _ORIG_PAL = QPalette(app.palette()); g = tvcast.load_cfg().get("gui") or {}
    if g.get("theme") in THEMES: TH["key"] = g["theme"]
    if isinstance(g.get("opacity"), int): TH["opacity"] = max(60, min(100, g["opacity"]))
    BR = Bridge(); apply_theme(app)
    win = Win(); follow_system(app, win.retheme)
    for sg in (signal.SIGINT, signal.SIGTERM): signal.signal(sg, lambda *_: win.quit_app())
    t = QTimer(); t.start(500); t.timeout.connect(lambda: None)  # lets Python handle signals
    if early or not (background and win.tray): win.show()
    rc = app.exec()
    win._shutdown(); return rc


if __name__ == "__main__":
    sys.exit(main())
