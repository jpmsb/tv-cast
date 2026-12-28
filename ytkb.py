"""Types on the on-screen keyboard of the YouTube app of a webOS TV.

YouTube does not use the system keyboard: it draws its own, a grid of letters. So typing works as with the remote: arrows to walk
the grid and OK to press each key. The position of the focus is checked in a capture of the TV screen before the OK, to never press
the wrong key.

Grid on a 960x540 screen: letters in 7 columns, column 7 with erase, &123 and globe, row 4 with SPACE, CLEAR and SEARCH.
The &123 layer has the numbers and symbols, and its ABC button goes back to the letters."""
import time, unicodedata
from collections import deque
from i18n import tr

ABC = ("ABCDEFG", "HIJKLMN", "OPQRSTU", "VWXYZ-'")
SYM = ("123&#()", "456@!?:", "789.-_\"", "0/$%+[]")
LAYERS = {"abc": ABC, "sym": SYM}
BACK, TOGGLE, SPACE, CLEAR, SEARCH = (0, 7), (1, 7), (4, 0), (4, 1), (4, 2)
KEYS = ("UP", "DOWN", "LEFT", "RIGHT")


class YTError(Exception): pass
class YTNotOpen(YTError): pass


def valid(r, c, layer):
    if r < 0 or c < 0 or r > 4: return False
    if r == 4: return c <= 2
    if c <= 6: return True
    return c == 7 and r <= (2 if layer == "abc" else 1)


def step(pos, key, layer, mem=None):
    """Where the focus goes with an arrow, as new position and memory, or None if it would leave the grid.
    The TV has a memory: down from the last row of letters always lands on SPACE, and up from any button returns to the key it came from."""
    r, c = pos
    if r == 4:
        if key in ("LEFT", "RIGHT"):
            n = (4, c + (1 if key == "RIGHT" else -1)); return (n, mem) if valid(*n, layer) else None
        return ((mem or (3, 0)), None) if key == "UP" else None
    if key == "LEFT": n = (r, c - 1)
    elif key == "RIGHT": n = (r, c + 1)
    elif key == "UP":
        if r == 0: return None
        n = (r - 1, c)
    else:
        if r == 3 and c <= 6: return (4, 0), (r, c)
        n = (r + 1, c)
    return (n, None) if valid(*n, layer) else None


def path(src, dst, layer, mem=None):
    """Shortest sequence of arrows from src to dst, by breadth-first search over position and memory."""
    start = (src, mem if src[0] == 4 else None)
    if src == dst: return []
    seen = {start: None}; q = deque([start])
    while q:
        st = q.popleft()
        for k in KEYS:
            r = step(st[0], k, layer, st[1])
            if r is None or r in seen: continue
            seen[r] = (st, k)
            if r[0] == dst:
                out = []; cur = r
                while seen[cur]: cur, k = seen[cur]; out.append(k)
                return out[::-1]
            q.append(r)
    raise YTError(tr("no path {src}->{dst}", src=src, dst=dst))


def normalize(text):
    """Upper case letters without accents, since the search ignores both. Drops what the keyboard does not have."""
    out, skipped = [], 0
    for ch in unicodedata.normalize("NFD", text):
        if unicodedata.combining(ch): continue
        u = ch.upper()
        if u == " " or any(u in row for row in ABC) or any(u in row for row in SYM): out.append(u)
        else: skipped += 1
    return "".join(out), skipped


def cell_of(ch, layer):
    for r, row in enumerate(LAYERS[layer]):
        if ch in row: return (r, row.index(ch))
    return None


def locate(img):
    """Row and column of the highlighted key, a white box, in a capture of the TV, or None if the keyboard is not on the screen.
    img is a QImage or anything with width, height and pixel, which gives 0xAARRGGBB."""
    sx, sy = img.width() / 960.0, img.height() / 540.0
    xs, ys = [], []
    for y in range(int(85 * sy), int(250 * sy)):
        for x in range(int(340 * sx), int(650 * sx)):
            p = img.pixel(x, y)
            if (p >> 16) & 255 >= 235 and (p >> 8) & 255 >= 235 and p & 255 >= 235: xs.append(x / sx); ys.append(y / sy)
    if len(xs) < 150: return None
    mx, my = sorted(xs)[len(xs) // 2], sorted(ys)[len(ys) // 2]
    pts = [(x, y) for x, y in zip(xs, ys) if abs(x - mx) < 45 and abs(y - my) < 25]
    if len(pts) < 150: return None
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts); y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    w, h = x1 - x0 + 1, y1 - y0 + 1
    # The highlight box is always about 27 px high, 27 to 65 px wide and almost all white. Anything else that is bright there,
    # such as video thumbnails when the screen scrolls, is rejected instead of giving a false position.
    if not (24 <= h <= 30 and 22 <= w <= 85 and len(pts) / float(w * h) >= 0.7): return None
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if abs(cy - 232) < 14: return (4, 0 if cx < 430 else 1 if cx < 503 else 2)
    r = min(range(4), key=lambda i: abs(cy - (100 + 33 * i)))
    if abs(cy - (100 + 33 * r)) > 14: return None
    cols = [373 + 33 * i for i in range(7)] + [614]
    c = min(range(8), key=lambda i: abs(cx - cols[i]))
    return (r, c) if abs(cx - cols[c]) <= 16 and valid(r, c, "abc") else None


def in_suggestions(img):
    """True if the focus is on a search suggestion, a wide white box left of the keyboard, where the search usually opens."""
    sx, sy = img.width() / 960.0, img.height() / 540.0
    ys = []
    for y in range(int(85 * sy), int(250 * sy), 2):
        n = 0
        for x in range(int(90 * sx), int(340 * sx), 4):
            p = img.pixel(x, y)
            if (p >> 16) & 255 >= 235 and (p >> 8) & 255 >= 235 and p & 255 >= 235: n += 1
        if n >= 30: ys.append(y / sy)       # a line almost all white, 250 px wide
    return len(ys) >= 8 and (max(ys) - min(ys)) < 40


class Typist:
    """One instance for each TV, with run called from ONE thread at a time. tv needs button. grab returns an image of the TV screen.
    alive returns False when no more keys may be pressed, since the TV changed or YouTube left the foreground."""
    def __init__(self, tv, grab, delay=0.04, settle=0.12, alive=None):
        self.tv, self.grab, self.delay, self.settle = tv, grab, delay, settle
        self.alive = alive or (lambda: True)
        self.pos = (0, 0); self.mem = None; self.layer = "abc"; self.synced_at = 0.0

    def press(self, key):
        if not self.alive(): raise YTError(tr("interrupted: the TV or the app in the foreground changed"))
        self.tv.button(key); time.sleep(self.delay if key != "ENTER" else self.delay * 1.3)

    def look(self):
        """Position of the focus read from the screen. Waits a bit, since a capture right after a key still shows the previous frame."""
        time.sleep(self.settle); return locate(self.grab())

    def look_img(self):
        time.sleep(self.settle); img = self.grab(); return locate(img), img

    def sync(self, keep_layer=False):
        """Reads where the focus is on the TV screen. Without keep_layer it assumes the layer of letters, the idle state."""
        p, img = self.look_img()
        if p is None and in_suggestions(img):       # from the suggestions, right goes to the keyboard
            self.press("RIGHT"); p = self.look()
        if p is None: raise YTNotOpen(tr("The YouTube search keyboard is not open on the TV"))
        self.pos, self.mem, self.synced_at = p, None, time.time()
        if not keep_layer: self.layer = "abc"
        return p

    def goto(self, dst, verify=True):
        """Moves the focus to dst and reads the screen on arrival, because the TV sometimes drops an arrow. With verify=False it reads
        only after a position error. Returns True if it was checked."""
        for attempt in range(5):
            force = attempt > 0
            if self.pos[0] == 4 and self.mem is None and dst[0] != 4:
                for _ in range(3):                                   # the key it came down from is unknown, so go up and read where it landed
                    self.press("UP"); self.sync(keep_layer=True)
                    if self.pos[0] != 4: break
                else: raise YTError(tr("the focus did not leave the row of buttons"))
                force = True
            plan = path(self.pos, dst, self.layer, self.mem)
            for k in plan:
                self.press(k); self.pos, self.mem = step(self.pos, k, self.layer, self.mem)
            if not (force or verify): return False
            real = self.look()
            if real != dst and real is not None: real = self.look()  # reads again before accepting the error, since the first one may be the previous frame
            if real == dst: return True
            if real is None: raise YTNotOpen(tr("The YouTube search keyboard left the screen"))
            self.pos = real
            if real[0] != 4: self.mem = None
        raise YTError(tr("could not reach the key {key} (focus at {focus})", key=dst, focus=self.pos))

    def tap(self, dst, verify=True):
        """Presses the key dst. Returns True if the position was checked before the OK."""
        ok = self.goto(dst, verify)
        if self.pos == (2, 7) and self.layer == "abc": raise YTError(tr("refused to press the language button"))        # it would change the keyboard language
        self.press("ENTER")
        if dst == SEARCH: self.synced_at = 0.0          # searching hides the keyboard, so the next job reads the screen again
        return ok       # measured on the TV: after SPACE, CLEAR and erase the focus stays on the key

    def toggle(self):
        self.tap(TOGGLE); self.layer = "sym" if self.layer == "abc" else "abc"

    def _type(self, ch):
        if ch == " ": self.tap(SPACE); return
        if cell_of(ch, self.layer) is None: self.toggle()
        self.tap(cell_of(ch, self.layer))

    def run(self, dele=0, ins="", enter=False, resync_after=3.0):
        """Erases `dele` characters, types `ins` and, with `enter`, presses SEARCH. Returns how many characters had no key and were dropped."""
        text, skipped = normalize(ins)
        if time.time() - self.synced_at > resync_after: self.sync()     # someone may have used the remote
        try:
            if dele:
                self.goto(BACK)
                for _ in range(dele): self.press("ENTER")
            for ch in text: self._type(ch)
            if self.layer == "sym": self.toggle()
            if enter: self.tap(SEARCH)
        except Exception:
            self.synced_at = 0.0
            if self.layer == "sym":                                      # tries not to leave the keyboard in the layer of numbers
                try: self.toggle()
                except Exception: pass
            raise
        self.synced_at = 0.0 if enter else time.time()
        return skipped
