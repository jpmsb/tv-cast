#!/usr/bin/env python3
"""Tells whether the focus of this computer is on a text or password field, through the accessibility service.

Only the kind of the field is read, never its content. A separate process does it, because a program that hangs also holds whoever asks it something."""
import subprocess, sys, threading, time

STATUS = ("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled")


def service(on=None):
    """Reads or changes the accessibility service of the session. None when it does not exist."""
    try: r = subprocess.run(["busctl", "--user", *(["get-property", *STATUS] if on is None else ["set-property", *STATUS, "b", "true" if on else "false"])], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError): return None
    return None if r.returncode else r.stdout.strip() == "b true" if on is None else True


class PasswordWatch:
    """The app side: keeps the process running and lets the phones wait for a change. The kind is 0 for none, 1 for password and 2 for text."""
    def __init__(self, cmd=None): self.cmd = cmd or [sys.executable, __file__]; self.cv = threading.Condition(); self.p = None; self.on = False; self.kind = 0

    def start(self):
        with self.cv:
            if self.on: return
            self.on = True; self._run()

    def _run(self):
        self.p = subprocess.Popen(["setpriv", "--pdeathsig", "TERM", "--", *self.cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, start_new_session=True); threading.Thread(target=self._read, args=(self.p,), daemon=True).start()

    def _read(self, p):
        t = time.monotonic()
        for line in p.stdout:
            if line.strip() in ("0", "1", "2"): self._set(p, int(line))
        p.wait(); self._set(p, 0)
        with self.cv:
            again = self.cv.wait_for(lambda: p is not self.p or not self.on, 1 if time.monotonic() - t > 60 else 30)
            if not again: self._run()

    def _set(self, p, v):
        with self.cv:
            if p is self.p and v != self.kind: self.kind = v; self.cv.notify_all()

    def stop(self):
        with self.cv: p, self.p, self.on, self.kind = self.p, None, False, 0; self.cv.notify_all()
        if p: p.terminate()

    def wait(self, was=False, timeout=20, kind=None):
        """Answers when the field is no longer what the phone already knows, or after the timeout. A page from before the text fields only sends `was`, whether it was a password."""
        with self.cv: self.cv.wait_for(lambda: not self.on or (self.kind != kind if kind is not None else (self.kind == 1) != was), timeout); return {"ok": True, "on": self.on, "pw": self.kind == 1, "kind": self.kind}


def main():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib
    now = [None, 0]; St, Role = Atspi.StateType, Atspi.Role
    def kind(x):
        role = x.get_role()
        if role == Role.PASSWORD_TEXT: return 1
        st = x.get_state_set(); return 2 if role != Role.TERMINAL and st.contains(St.EDITABLE) and not st.contains(St.READ_ONLY) else 0
    def say(src, v):
        now[0] = src if v else None
        if v != now[1]: now[1] = v; print(v, flush=True)
    def inside(win):
        x = now[0]
        for _ in range(80):
            if x is None or x == win: return x is not None
            x = x.get_parent()
        return False
    def event(e):
        try:
            if e.type.startswith("window:"):
                if e.type.startswith("window:deactivate") and inside(e.source): say(None, 0)
                else: check()
            elif e.detail1: say(e.source, kind(e.source))
            elif now[0] is not None and e.source == now[0]: say(None, 0)
        except GLib.Error: say(None, 0)
    def check():         # the program may have closed without telling, and Firefox does not tell when the focus goes to a button
        if now[0] is not None:
            try: now[0].clear_cache_single(); ok = now[0].get_state_set().contains(St.FOCUSED)
            except GLib.Error: ok = False
            if not ok: say(None, 0)
        return True
    Atspi.init(); Atspi.set_timeout(1500, 3000); keep = Atspi.EventListener.new(event)
    for n in ("object:state-changed:focused", "window:deactivate"): keep.register(n)
    GLib.timeout_add_seconds(2, check); Atspi.event_main()


if __name__ == "__main__": main()
