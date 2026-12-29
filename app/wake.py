"""Turns on the TV by itself, over the network, when the phone opens the remote or when something needs the TV. Both are off until someone
asks for them. The reconnection never turns on the TV, or it would come back right after being turned off."""
import time
from typing import Any

from i18n import tr

MAX = 50.0          # seconds that a request waits for the TV
SETTLE = 5.0        # after turning on, the TV still opens what was there before
AGAIN = 5.0         # between one signal and the next, while waiting
QUIET = 600.0       # after the TV is turned off, opening the remote leaves it off


class Waker:
    """`win` has the TV and its connection. Everything runs in the interface thread, except `need`, which blocks."""
    def __init__(self, win: Any):
        self.win = win; self.open = self.use = False; self.until = self.on_at = self.off_at = self.asked = self.tv_at = -1e9; self.leaving = False; self.n = 0

    def waiting(self) -> bool: return time.monotonic() < self.until

    def for_someone(self) -> bool:
        """Whether something was asked while the TV was off. It is what has to show up then, and not the choice for when the TV turns on."""
        return time.monotonic() - self.asked < MAX + SETTLE + 5

    def connected(self) -> None: self.tv_at = time.monotonic(); self.leaving = False

    def power(self, was_off: bool, state: str, leaving: bool) -> None:
        self.leaving = leaving; now = time.monotonic()
        if leaving: self.off_at = now
        elif state == "on" and was_off: self.on_at = now; self.off_at = -1e9

    def turned_off(self) -> None: self.off_at = time.monotonic()

    def on(self) -> bool:
        """Whether the TV is connected and on. The connection also works for a while in standby."""
        p = self.win._tv_power
        return bool(self.win.tv) and not self.leaving and p != "off" and (p is not None or time.monotonic() - self.tv_at > 6)

    def ready(self) -> bool: return self.on() and time.monotonic() - self.on_at >= SETTLE

    def _start(self) -> str:
        e = self.win.send_wol()
        if not e: self.until = time.monotonic() + MAX; self.win.reconnect_soon()
        return e

    def opened(self) -> bool:
        """The phone opened the remote. True if the TV is being turned on."""
        w = self.win
        if not self.open or self.on() or not w._auto or w.just_lost() or time.monotonic() - self.off_at < QUIET: return False
        return not self._start()

    def _ask(self) -> tuple[int, str]:
        w = self.win; self.n += 1; self.asked = time.monotonic()
        if not w.tv: w._tv_was_off = True
        return self.n, "" if self.on() else self._start()

    def need(self) -> dict | None:
        """Something needs the TV: turns it on and waits. None if it can go on, otherwise what to answer. A newer request takes the place of this one."""
        if not self.use or self.ready(): return None
        n, e = self.win.call_ui(self._ask)
        if e: return {"ok": False, "error": e}
        end = time.monotonic() + MAX; sent = time.monotonic()
        while time.monotonic() < end:
            if n != self.n: return {"ok": False, "error": ""}
            if self.ready(): return None
            if not self.on() and time.monotonic() - sent > AGAIN: self.win.send_wol(); sent = time.monotonic()
            time.sleep(0.2)
        return {"ok": False, "error": tr("The TV did not turn on. Check in its settings whether it can be turned on over the network")}
