"""The Kodi tab of the app: shows the screen Kodi is on, be it a list, menu, dialog or text, and navigates it. See kodinav.py."""
import re, threading, time
from pathlib import Path
from PyQt6.QtCore import Qt, QEvent, QRect, QRectF, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit, QPushButton, QListWidget, QListWidgetItem, QAbstractItemView, QScrollArea, QSizePolicy, QLayout, QProgressBar, QMenu, QMessageBox
from i18n import tr, trn

K = Qt.Key
KEYS = {K.Key_Up: "up", K.Key_Down: "down", K.Key_Left: "left", K.Key_Right: "right", K.Key_Return: "select", K.Key_Enter: "select", K.Key_Backspace: "back",
        K.Key_Escape: "back", K.Key_C: "contextmenu", K.Key_Menu: "contextmenu", K.Key_I: "info", K.Key_PageUp: "pageup", K.Key_PageDown: "pagedown", K.Key_Space: "playpause"}
SHORT = ((tr("Home"), "home"), (tr("Videos"), "videos"), (tr("Movies"), "movies"), (tr("TV shows"), "tvshows"), (tr("Add-ons"), "addons"), (tr("Favorites"), "favourites"), (tr("Search"), "search"), (tr("Settings"), "settings"))
PLAYOPTS = ((tr("Download subtitles"), "subsearch"), (tr("Subtitles"), "subs"), (tr("Audio"), "audio"))
IDX = Qt.ItemDataRole.UserRole
PLAIN = Qt.TextFormat.PlainText


_home = {}
def home_icon(name, color):
    """Icon of an option of the Kodi home screen, from the same KHOME table as the phone page, or None."""
    if not _home:
        _home[""] = ""
        try: _home.update(re.findall(r"^ (\w+):'(.+)'", (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text("utf-8").split("const KHOME={", 1)[1].split("};", 1)[0], re.M))
        except (OSError, IndexError): pass
    if not _home.get(name): return None
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{_home[name]}</svg>'
    px = QPixmap(96, 96); px.fill(Qt.GlobalColor.transparent); p = QPainter(px); QSvgRenderer(svg.encode()).render(p, QRectF(8, 8, 80, 80)); p.end(); return QIcon(px)


def is_media(d): return bool(len(d) > 4 and d[4].get("t") and (d[2] or d[4].get("p")))


def facts(m):
    """Short line of the card: year, rating, duration, country."""
    r = m.get("r", "").replace(",", ".")
    try: r = f"★ {float(r):.1f}" if r else ""
    except ValueError: r = ""
    ep = tr("S{s} E{e}", s=m["s"], e=m.get("e", "?")) if m.get("t") == "episode" and m.get("s") else ""
    return "  ·  ".join(x for x in (ep, m.get("y"), r, m.get("d") and m["d"] + " min", m.get("c")) if x)


class Flow(QLayout):
    """Buttons side by side that wrap to the next line when they do not fit."""
    def __init__(self, parent=None): super().__init__(parent); self.xs = []; self.setContentsMargins(0, 0, 0, 0); self.setSpacing(6)
    def addItem(self, it): self.xs.append(it)
    def count(self): return len(self.xs)
    def itemAt(self, i): return self.xs[i] if 0 <= i < len(self.xs) else None
    def takeAt(self, i): return self.xs.pop(i) if 0 <= i < len(self.xs) else None
    def hasHeightForWidth(self): return True
    def heightForWidth(self, w): return self._lay(QRect(0, 0, w, 0), False)
    def sizeHint(self): return self.minimumSize()
    def minimumSize(self): return QSize(max((i.sizeHint().width() for i in self.xs), default=0), max((i.sizeHint().height() for i in self.xs), default=0))
    def setGeometry(self, r): super().setGeometry(r); self._lay(r, True)

    def _lay(self, r, go):
        x, y, h = r.x(), r.y(), 0
        for i in self.xs:
            s = i.sizeHint(); w = min(s.width(), r.width())
            if x > r.x() and x + w > r.right() + 1: x = r.x(); y += h + self.spacing(); h = 0
            if go: i.setGeometry(QRect(x, y, w, s.height()))
            x += w + self.spacing(); h = max(h, s.height())
        return y + h - r.y()


def hms(t): return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


class KodiWidget(QWidget):
    dirty = pyqtSignal(); got_art = pyqtSignal(str, object)

    def __init__(self, win, nav):
        super().__init__(); self.win, self.nav = win, nav; self.setObjectName("page")
        self.ver, self.g, self.st, self.msg_n = 0, None, None, None; self.items = {}; self.on = False; self.app = "off"; self.pix = {}; self.icons = {}; self.waiting = set(); self.loading = set(); self.failed = {}; self.tall = None; self.card_i = None; self.opt_k = None; self._pending = False; self._watch = False
        v = QVBoxLayout(self); v.setContentsMargins(0, 8, 0, 0); v.setSpacing(6)
        h = QHBoxLayout(); h.setSpacing(4)
        self.short = []
        for t, n in SHORT:
            b = QPushButton(t); self.short.append(b); b.setStyleSheet("padding: 6px 4px;"); b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.clicked.connect(lambda _c=False, n=n: self.do(cmd="open", name=n)); h.addWidget(b, 1)
        self.more = QPushButton("Kodi"); self.more.setStyleSheet("padding: 6px 4px;"); self.more.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.more.setToolTip(tr("Restart or close Kodi")); m = QMenu(self.more)
        for t, q, n in ((tr("Restart Kodi"), tr("Restart Kodi? The video that is playing will stop."), "restart"), (tr("Close Kodi"), tr("Close Kodi? The video that is playing will stop."), "quit")): m.addAction(t).triggered.connect(lambda _c=False, q=q, n=n: self._ask(q, n))
        self.more.setMenu(m); h.addWidget(self.more, 1); v.addLayout(h)
        self.head = QLabel(""); f = self.head.font(); f.setBold(True); f.setPointSizeF(f.pointSizeF() + 1); self.head.setFont(f); self.head.setWordWrap(True); h = QHBoxLayout(); h.setSpacing(8); h.addWidget(self.head, 1); v.addLayout(h)
        self.top = QPushButton(tr("Start menu")); self.top.setToolTip(tr("Back to the Elementum start menu")); self.top.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.top.clicked.connect(lambda: self.do(cmd="open", name="start")); self.top.hide(); h.addWidget(self.top)
        self.body = QLabel(""); self.body.setObjectName("cap"); self.body.setWordWrap(True); self.body.setTextFormat(Qt.TextFormat.PlainText); self.head.setTextFormat(Qt.TextFormat.PlainText); v.addWidget(self.body)
        self.busy = QProgressBar(); self.busy.setRange(0, 0); self.busy.setFixedHeight(3); self.busy.setTextVisible(False); sp = self.busy.sizePolicy(); sp.setRetainSizeWhenHidden(True); self.busy.setSizePolicy(sp); v.addWidget(self.busy)
        # progress window of Kodi, such as the Elementum buffer, in the center
        self.prog = QWidget(); o = QHBoxLayout(self.prog); o.setContentsMargins(0, 0, 0, 0); o.addStretch(1); box = QWidget(); box.setMaximumWidth(460); box.setMinimumWidth(300); o.addWidget(box, 6); o.addStretch(1); c = QVBoxLayout(box); c.setSpacing(8); c.addStretch(1)
        self.pimg, self.ptit, self.ppct, self.plab, self.pbar, self.pnum, self.pnote = QLabel(), QLabel(), QLabel(), QLabel(), QProgressBar(), QLabel(), QLabel()
        for w, d in ((self.ptit, 4), (self.ppct, 18), (self.plab, 0), (self.pnum, 0), (self.pnote, -1)): f = w.font(); f.setPointSizeF(f.pointSizeF() + d); f.setBold(d > 0); w.setFont(f); w.setTextFormat(PLAIN); w.setWordWrap(True)
        self.pnote.setObjectName("cap"); self.pbar.setFixedHeight(8); self.pbar.setTextVisible(False); self.pbar.setAccessibleName(tr("Progress")); self.pcan = QPushButton(tr("Cancel")); self.pcan.setMinimumHeight(38); self.pcan.clicked.connect(self._cancel)
        for w in (self.pimg, self.ptit, self.ppct, self.plab, self.pbar, self.pnum, self.pnote, self.pcan):
            if isinstance(w, QLabel): w.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            c.addWidget(w)
        c.addStretch(1)
        # Kodi closed, opening or not answering: it opens from here
        self.gate = QWidget(); o = QVBoxLayout(self.gate); o.setSpacing(10); o.addStretch(1); self.gt, self.gp = QLabel(), QLabel(); self.gp.setObjectName("cap"); f = self.gt.font(); f.setPointSizeF(f.pointSizeF() + 5); f.setBold(True); self.gt.setFont(f)
        for w in (self.gt, self.gp): w.setTextFormat(PLAIN); w.setWordWrap(True); w.setAlignment(Qt.AlignmentFlag.AlignHCenter); o.addWidget(w)
        self.gbar = QProgressBar(); self.gbar.setRange(0, 0); self.gbar.setFixedHeight(6); self.gbar.setTextVisible(False); self.gbar.setFixedWidth(280); o.addWidget(self.gbar, 0, Qt.AlignmentFlag.AlignHCenter)
        self.gbtn = QPushButton(); self.gbtn.setObjectName("okbtn"); self.gbtn.setMinimumSize(220, 42); self.gbtn.clicked.connect(lambda: self.do(cmd="restart" if self.app == "mute" else "launch")); o.addWidget(self.gbtn, 0, Qt.AlignmentFlag.AlignHCenter); o.addStretch(1)
        self.edit = QLineEdit(); self.edit.setPlaceholderText(tr("Text for Kodi (Enter confirms)")); self.edit.textEdited.connect(lambda t: self.do(cmd="text", text=t))
        self.edit.returnPressed.connect(lambda: self.do(cmd="text", text=self.edit.text(), done=True)); v.addWidget(self.edit)
        self.list = QListWidget(); self.list.setUniformItemSizes(True); self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); self.list.setToolTip(tr("Click opens in Kodi (for movies and TV shows, it shows the details; a double click opens); right click opens the menu of the item. On the keyboard: arrows, Enter, Backspace (back), C (menu), I (information)"))
        self.list.itemClicked.connect(self._click); self.list.itemDoubleClicked.connect(lambda it: self._media(it) and self.pick(it, "select")); self.list.installEventFilter(self); self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(lambda p: self.list.itemAt(p) and self.pick(self.list.itemAt(p), "contextmenu")); self.list.verticalScrollBar().valueChanged.connect(lambda _v: self.need())
        # to the right of the list: the card of the movie in focus
        self.card = QWidget(); c = QVBoxLayout(self.card); c.setContentsMargins(4, 0, 0, 0); c.setSpacing(6); self.cimg = QLabel(); self.cimg.setAlignment(Qt.AlignmentFlag.AlignHCenter); c.addWidget(self.cimg)
        self.ctit = QLabel(); f = self.ctit.font(); f.setBold(True); f.setPointSizeF(f.pointSizeF() + 2); self.ctit.setFont(f); self.cfac = QLabel(); self.cori = QLabel(); self.cgen = QLabel(); self.cgen.setObjectName("cap"); self.csyn = QLabel()
        for w in (self.ctit, self.cfac, self.cori, self.cgen): w.setTextFormat(PLAIN); w.setWordWrap(True); c.addWidget(w)
        self.csyn.setTextFormat(PLAIN); self.csyn.setWordWrap(True); self.csyn.setAlignment(Qt.AlignmentFlag.AlignTop); self.csyn.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        a = QScrollArea(); a.setWidgetResizable(True); a.setFrameShape(QScrollArea.Shape.NoFrame); a.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"); a.setWidget(self.csyn); c.addWidget(a, 1)
        self.cbtn = QWidget(); h = QHBoxLayout(self.cbtn); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6); self.cgo = QPushButton(tr("Open")); self.cgo.setObjectName("okbtn"); m = QPushButton(tr("More options")); h.addWidget(self.cgo, 1); h.addWidget(m, 1); c.addWidget(self.cbtn)
        for b, then in ((self.cgo, "select"), (m, "contextmenu")): b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.clicked.connect(lambda _c=False, t=then: self.card_i is not None and self.do(cmd="go", g=self.g, i=self.card_i, then=t))
        self.mid = QWidget(); h = QHBoxLayout(self.mid); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(10); h.addWidget(self.list, 5); h.addWidget(self.card, 4); v.addWidget(self.mid, 4); v.addWidget(self.prog, 4); v.addWidget(self.gate, 4); self.fill = QWidget(); v.addWidget(self.fill, 1)
        self.opts = QWidget(); self.flow = Flow(self.opts); self.optsc = QScrollArea(); self.optsc.setWidgetResizable(True); self.optsc.setFrameShape(QScrollArea.Shape.NoFrame); self.optsc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.optsc.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"); self.optsc.setWidget(self.opts); v.addWidget(self.optsc)
        self.now = QLabel(""); self.now.setObjectName("cap"); self.now.setTextFormat(Qt.TextFormat.PlainText); self.now.setWordWrap(True); v.addWidget(self.now)
        self.media = QWidget(); h = QHBoxLayout(self.media); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)
        for kind, name, tip in (("rewind", "stepback", tr("Step back")), ("play", "playpause", tr("Play/pause")), ("stop", "stop", tr("Stop")), ("forward", "stepforward", tr("Step forward"))):
            b = QPushButton(); win._glyph(b, kind); b.setToolTip(tip); self._wire(b, name); h.addWidget(b)
        for t, n in PLAYOPTS: b = QPushButton(t); b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.clicked.connect(lambda _c=False, n=n: self.do(cmd="opt", name=n)); h.addWidget(b)
        v.addWidget(self.media)
        g = QGridLayout(); g.setSpacing(6)
        for c, (t, n) in enumerate(((tr("Back"), "back"), ("left", "left"), ("up", "up"), ("OK", "select"), ("down", "down"), ("right", "right"), (tr("Menu"), "contextmenu"), (tr("Info"), "info"))):
            b = QPushButton("" if n in ("left", "right", "up", "down") else t); b.setMinimumHeight(34); g.addWidget(b, 0, c); g.setColumnStretch(c, 1); self._wire(b, n)
            if n in ("left", "right", "up", "down"): win._glyph(b, n); b.setAutoRepeat(True); b.setAutoRepeatDelay(400); b.setAutoRepeatInterval(110)
            if n == "select": b.setObjectName("okbtn")
        v.addLayout(g)
        self.dirty.connect(self._pull); self.got_art.connect(self._art_ready); nav.listeners.append(self._changed); self.render()

    def _wire(self, b, name): b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.clicked.connect(lambda _c=False: self.do(cmd="act", name=name))

    # ---- follows Kodi only with the tab in view
    def showEvent(self, e):
        super().showEvent(e)
        if not self._watch: self._watch = True; self.nav.watch(); self._pull()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.st: QTimer.singleShot(0, self.render_same)       # the cover of the card follows the size of the window

    def render_same(self): self.render(False, self.st)

    def hideEvent(self, e):
        super().hideEvent(e)
        if self._watch: self._watch = False; self.nav.unwatch()

    def _changed(self):        # called in another thread; joins repeated notices into one
        if self._watch and not self._pending: self._pending = True; self.dirty.emit()

    def do(self, **d):
        r = self.nav.command(d)
        if not r["ok"] and r["error"]: self.win.say_toast(r["error"])

    # ---- screen
    def _pull(self):
        self._pending = False; self.ver, d = self.nav.delta(self.ver, self.g); n, t = d["msg"]
        if self.msg_n is not None and n != self.msg_n and t: self.win.say_toast(t)
        self.msg_n = n; new = d["g"] != self.g; self.on = d["on"]; self.app = d["app"]
        if new: self.g = d["g"]; self.items = {}; self.waiting = set(); self.failed.clear(); self.list.clear(); self.card_i = None
        self.items.update(d["items"]); prev, self.st = self.st, d["st"]; self.render(new, prev, d["items"])

    def render(self, new=True, prev=None, changed=()):
        st = self.st; kind = st["kind"] if st else ""
        if not self.on: head, body = "", ""
        elif not st: head, body = "Kodi", tr("Reading the Kodi screen…")
        else:
            head = st["head"] or " › ".join(st.get("trail") or []) or " › ".join(t for t in (st["title"], st["path"]) if t and t != ".."); body = st["body"]
            if kind == "list" and not body: n = st["n"] - (1 if self.items.get(0, [""])[0] == ".." else 0); body = tr("Empty folder") if n < 1 else trn("{n} item", "{n} items", n); body = tr("Page {n}", n=st["page"]) + " · " + body if st.get("page", 1) > 1 else body
            if kind == "focus" and not st.get("info"): body = "\n".join(x for x in (body, tr("Selected: {name}", name=st["focus"]) if st["focus"] else "" if st.get("btns") else tr("Use the arrows and OK.")) if x)
            if kind == "play": head, body = tr("Now playing"), tr("Loading…") if st["play"] and st["play"].get("buf") else ""
            if kind == "progress": head = body = ""
            if kind == "buttons" and st.get("item") and st["buttons"] and st["buttons"][0][0] >= 1000: head = tr("Menu") if st["item"][0] == ".." else st["item"][0]
            if st["busy"] and kind != "progress": body = tr("Loading…")
            if st.get("bg"): body = st["bg"]
        self.busy.setVisible(bool(self.on and st and kind != "progress" and (st["busy"] or st["play"] and st["play"].get("buf"))))
        self.more.setEnabled(self.on); self.top.setVisible(bool(self.on and st and st.get("top") and not st["dlg"]))
        for b in self.short: b.setEnabled(bool(self.on and st and not (st["dlg"] and kind != "play") and not (kind == "play" and st["play"] and st["play"]["tv"])))
        self.head.setVisible(bool(head)); self.body.setVisible(bool(body)); self.prog.setVisible(kind == "progress"); self.gate.setVisible(not self.on)
        if not self.on: self._gate()
        if kind == "progress": self._progress(st)
        self.head.setText(head); self.body.setText(body); lst = kind in ("list", "buttons"); self.list.setVisible(lst); info = st.get("info") if st and self.on else None; self._options(st if self.on else None)
        self.edit.setVisible(kind == "text")
        if kind == "text":
            self.edit.setEchoMode(QLineEdit.EchoMode.Password if st["hidden"] else QLineEdit.EchoMode.Normal)
            if new or not prev: self.edit.setText(st["text"]); self.edit.setFocus()
        p = st and st["play"]; self.media.setVisible(bool(p)); self.now.setVisible(bool(p))
        if p: self.now.setText((tr("On the TV: {title}", title=p["title"]) if p["tv"] else tr("In Kodi: {title}", title=p["title"])) + (f"  ·  {hms(p['pos'])} / {hms(p['dur'])}" if p["dur"] else "") + ("  ·  " + tr("loading…") if p.get("buf") else "  ·  " + tr("paused") if p["paused"] else ""))
        if kind == "buttons" and new:
            for i, t in st["buttons"]: it = QListWidgetItem(t); it.setSizeHint(QSize(100, 42)); it.setData(IDX, i); self.list.addItem(it)
        elif kind == "buttons":                      # a button may count the seconds
            for r, (_i, t) in enumerate(st["buttons"]):
                if (it := self.list.item(r)) and it.text() != t: it.setText(t)
        if kind == "list":
            self._size()
            while self.list.count() < st["n"]: it = QListWidgetItem("…"); it.setSizeHint(QSize(100, 82 if self.tall else 42)); it.setData(IDX, self.list.count()); self.list.addItem(it)
            for i in changed:
                it = self.list.item(i)
                if it: self._fill(it, self.items[i])
        if lst:
            row = st["cur"] if kind == "list" else next((r for r, b in enumerate(st["buttons"]) if b[0] == st["cur"]), -1)
            if new or not prev or prev["cur"] != st["cur"] or self.list.currentRow() < 0:
                self.list.setCurrentRow(row)
                if row >= 0: self.list.scrollToItem(self.list.item(row))
            self.need()
        cur = info or (self.items.get(st["cur"]) if kind == "list" and self.on else None); show = bool(cur and (info or is_media(cur)))
        self.card_i = st["cur"] if show and not info else None; self.card.setVisible(show); self.cbtn.setVisible(show and not info)
        self.mid.setVisible(lst or show); self.fill.setVisible(self.on and not (lst or show or kind == "progress"))
        if show: self._show_card(cur)

    def _ask(self, text, cmd):
        if self.st and self.st["play"] and QMessageBox.question(self, "TV Cast", text) != QMessageBox.StandardButton.Yes: return
        self.do(cmd=cmd)

    def _gate(self):
        t, p, b = {"opening": (tr("Opening Kodi…"), tr("It usually takes a few seconds."), ""), "closing": (tr("Closing Kodi…"), "", ""), "link": (tr("Connecting to Kodi…"), "", ""),
                   "mute": (tr("Kodi did not answer"), tr("It is open, but the TV Cast add-on did not talk to the app. Closing and opening it usually helps; if not, check the add-on in the Play media tab."), tr("Close and open again"))
                   }.get(self.app, (tr("Kodi is closed"), tr("It opens on the screen of this computer, and you browse from here or from the phone."), tr("Open Kodi")))
        self.gt.setText(t); self.gp.setText(p); self.gp.setVisible(bool(p)); self.gbar.setVisible(not b); self.gbtn.setVisible(bool(b)); self.gbtn.setText(b)

    def _progress(self, st):
        g, it = st["pg"], st.get("item"); px = self.pix.get(it[2]) if it else None
        self.ptit.setText(it[0] if it else st["head"] or tr("Loading")); self.pimg.setVisible(bool(px)); h = 200 if self.height() > 620 else 110
        if px: self.pimg.setPixmap(px.scaled(320, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        elif it and len(it[2]) > 1: self._load(it[2])
        wait = g["pct"] < 0 or (st["busy"] and g["pct"] >= 100); self.ppct.setVisible(g["pct"] >= 0); self.ppct.setText(f"{g['pct']}%")
        if (self.pbar.maximum() == 0) != wait: self.pbar.setRange(0, 0 if wait else 100)
        if not wait: self.pbar.setValue(g["pct"])
        self.plab.setText(tr("Opening the video…") if st["busy"] else "  ·  ".join(x for x in (g["label"] or tr("Loading…"), g["det"]) if x))
        of = lambda v: tr("{n} of {total}", n=v.split("/")[0], total=v.split("/")[1]) if "/" in v else v
        n = "     ".join(x for x in (g.get("down") and tr("Speed {rate}", rate=g["down"]), g.get("seeds") and tr("Seeds {n}", n=of(g["seeds"])), g.get("peers") and tr("Peers {n}", n=of(g["peers"]))) if x); self.pnum.setText(n); self.pnum.setVisible(bool(n))
        self.pnote.setText(g["note"].replace(".", ".\u200b")); self.pnote.setVisible(bool(g["note"])); self.pcan.setVisible(bool(st["buttons"])); st["buttons"] and self.pcan.setText(st["buttons"][-1][1])

    def _cancel(self):
        st = self.st
        if st and st["kind"] == "progress" and st["buttons"]: self.do(cmd="act", name="back") if st.get("old") else self.do(cmd="btn", g=self.g, i=st["buttons"][-1][0])

    def _size(self):
        """Tall lines, with a readable cover, when the list has movies, TV shows or episodes."""
        n = sum(map(is_media, self.items.values())); tall = n * 2 >= max(1, len(self.items))
        if tall == self.tall: return
        self.tall = tall; self.list.setIconSize(QSize(74, 74) if tall else QSize(34, 34))
        for r in range(self.list.count()): self.list.item(r).setSizeHint(QSize(100, 82 if tall else 42))

    def _show_card(self, d):
        m = d[4]; px = self.pix.get(d[2]); self.ctit.setText(d[0]); w = max(140, self.card.width() - 10); h = 230 if self.height() > 560 else 150
        self.cimg.setVisible(bool(px)); px and self.cimg.setPixmap(px.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        for lb, t in ((self.cfac, facts({**m, "c": ""})), (self.cori, m.get("c") and (tr("Countries of origin: {names}", names=m["c"]) if ", " in m["c"] else tr("Country of origin: {name}", name=m["c"]))), (self.cgen, m.get("g"))): lb.setText(t or ""); lb.setVisible(bool(t))
        self.csyn.setText(m.get("p") or tr("No synopsis.")); self.cgo.setText(tr("Open") if "d" in d[3] else tr("Watch"))
        if len(d[2]) > 1 and not px: self._load(d[2])

    def _options(self, st):
        """Buttons and other lists that the Kodi screen has besides the list shown."""
        bs = [("btn", b[0], ("✓ " if b[2] else "") + b[1], b[3]) for b in (st or {}).get("btns", [])] + [("list", l[0], tr("Other list: {name}", name=l[1]), "") for l in (st or {}).get("lists", [])]
        solo = bool(st) and st["kind"] == "focus" and not st.get("info"); foc = (st or {}).get("foc")
        if (self.g, bs) != self.opt_k:
            self.opt_k = (self.g, bs)
            while self.flow.count(): w = self.flow.takeAt(0).widget(); w.hide(); w.deleteLater()
            for kind, i, t, _c in bs:
                b = QPushButton(t); b.setProperty("kid", i); b.setFocusPolicy(Qt.FocusPolicy.NoFocus); b.setStyleSheet("padding: 5px 10px;"); b.setCheckable(True); b.clicked.connect(lambda _c=False, k=kind, i=i: self.do(cmd=k, g=self.g, i=i)); self.flow.addWidget(b); b.show()
        for i in range(self.flow.count()): b = self.flow.itemAt(i).widget(); b.setChecked(b.property("kid") == foc)
        self.optsc.setVisible(bool(bs)); self.optsc.setMinimumHeight(180 if solo else 0); self.optsc.setMaximumHeight(16777215 if solo else 78)
        self.optsc.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding if solo else QSizePolicy.Policy.Maximum)

    def _fill(self, it, d):
        l, l2, art, fl = d[:4]; m = is_media(d); sub = facts(d[4]) if m else l2 if l2 != l else ""
        it.setText(("✓ " if "w" in fl else "") + ("✓ " if "s" in fl and "w" not in fl else "") + (tr("Up one folder") if l == ".." else l) + ((("\n" if m else "   ·   ") + sub) if sub else ""))
        px = self.icons.get(art); it.setIcon(px if px else home_icon(d[4].get("i"), self.palette().text().color().name()) or QIcon.fromTheme("go-up" if l == ".." else "folder" if "d" in fl else "media-playback-start"))

    def need(self):
        """Asks Kodi for the items in view that are still missing and loads their covers."""
        if not self.st or self.st["kind"] != "list" or not self.list.count(): return
        vp = self.list.viewport().rect(); a = self.list.indexAt(vp.topLeft() + type(vp.topLeft())(8, 8)).row(); b = self.list.indexAt(vp.bottomLeft() + type(vp.topLeft())(8, -8)).row()
        a = max(0, a); b = b if b >= 0 else min(self.list.count() - 1, a + 20)
        miss = [i for i in range(a, b + 1) if i not in self.items and i not in self.waiting]
        if miss: i = max(0, miss[0] - 10); self.waiting.update(range(i, i + 60)); self.nav.command({"cmd": "want", "g": self.g, "i": i, "n": 60})
        for i in range(a, b + 1):
            k = self.items[i][2] if i in self.items else ""
            if len(k) > 1 and k not in self.icons: self._load(k)          # "?": Kodi is still downloading it and tells when it arrives

    def _load(self, k):
        if k in self.pix or k in self.loading or time.monotonic() - self.failed.get(k, -1e9) < 30: return       # Kodi may still be writing the file, so a failure is not final
        self.loading.add(k)
        def work():
            try: p = self.nav.art(k); im = self.win.kodi_image(p, 460) if p else None
            except Exception: im = None
            self.got_art.emit(k, im)
        threading.Thread(target=work, daemon=True).start()

    def _art_ready(self, k, im):
        self.loading.discard(k)
        if im is None or im.isNull(): self.failed[k] = time.monotonic(); return
        # The list needs hundreds of small images. The big ones, for the card and the progress, are few and large.
        while len(self.icons) > 250: self.icons.pop(next(iter(self.icons)))
        while len(self.pix) > 8: self.pix.pop(next(iter(self.pix)))
        self.icons[k] = QIcon(QPixmap.fromImage(im.scaledToHeight(min(im.height(), 150), Qt.TransformationMode.SmoothTransformation))); self.pix[k] = QPixmap.fromImage(im)
        for i, d in self.items.items():
            if d[2] == k and self.list.item(i): self.list.item(i).setIcon(self.icons[k])
        if self.st and self.st["kind"] == "progress": self._progress(self.st)
        cur = self.st and (self.st.get("info") or self.items.get(self.card_i))
        if cur and cur[2] == k and self.card.isVisible(): self._show_card(cur)

    # ---- taps
    def _media(self, it): return bool(self.st and self.st["kind"] == "list" and it.data(IDX) in self.items and is_media(self.items[it.data(IDX)]))

    def _click(self, it): self.pick(it, "" if self._media(it) else "select")

    def pick(self, it, then):
        i = it.data(IDX)
        if self.st and self.st["kind"] == "buttons": self.do(cmd="btn", g=self.g, i=i) if then == "select" else None
        elif i in self.items: self.do(cmd="go", g=self.g, i=i, then=then)

    def eventFilter(self, o, e):
        if o is self.list and e.type() == QEvent.Type.KeyPress and e.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier) and e.key() in KEYS:
            self.do(cmd="act", name=KEYS[e.key()]); return True       # Kodi moves the selection, and it comes back through the mirror
        return super().eventFilter(o, e)
