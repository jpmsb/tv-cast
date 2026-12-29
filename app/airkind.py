"""Tells whether what reaches the TV over AirPlay is the screen of the device or a video sent by an app. The TV does not say it, so it
comes from what differs between them, and it stays empty while nothing decides."""
import threading, time
from typing import Callable

LOOKS, EVERY = 8, 4.0       # captures of the screen for each session, and the seconds between them
LIT = bytes(v > 24 for v in range(256))


def shape(gray: bytes, w: int, h: int, stride: int) -> str:
    """What a picture in 8-bit gray looks like: black, phone for one held upright, or empty."""
    rows = [(y, r.find(1), r.rfind(1)) for y in range(0, h, 4) if 1 in (r := gray[y * stride:y * stride + w].translate(LIT))]
    if not rows: return "black"
    left, right = min(r[1] for r in rows), max(r[2] for r in rows) + 1
    return "phone" if 0.43 <= (right - left) / h <= 0.48 and abs(left + right - w) < w * 0.03 and rows[-1][0] - rows[0][0] >= h * 0.9 else ""


class AirKind:
    def __init__(self): self.lock = threading.Lock(); self.reset()

    def reset(self) -> None: self.ids: set[str] = set(); self.kind = ""; self.sure = False; self.pairs = self.black = self.looks = 0; self.at = 0.0

    def feed(self, play: str, ids: tuple[str, ...], look: Callable[[], str]) -> str:
        """`look` gives the shape of the picture on the TV. It takes long, so it runs in another thread and counts for the next time."""
        with self.lock:
            new = set(ids)
            if not new & self.ids: self.reset()
            self.ids = new; self.pairs = self.pairs + 1 if len(new) > 1 else 0
            if not self.sure:
                if play == "paused" and len(new) == 1: self.kind, self.sure = "video", True       # a mirrored screen never pauses
                elif self.pairs > 1: self.kind, self.sure = "screen", True                        # the sound of a mirrored screen comes apart
            now = time.monotonic()
            if new and play == "playing" and not self.kind and self.looks < LOOKS and now - self.at >= EVERY:
                self.looks += 1; self.at = now; threading.Thread(target=self._look, args=(look, new), daemon=True).start()
            return self.kind

    def _look(self, look, ids):
        try: s = look()
        except Exception: return
        with self.lock:
            if self.kind or not ids & self.ids: return
            self.black = self.black + 1 if s == "black" else 0
            if s == "phone": self.kind = "screen"
            elif self.black > 1: self.kind = "video"       # the TV hides protected videos from the capture
