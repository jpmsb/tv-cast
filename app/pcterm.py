"""Terminal of this computer for the phone: one shell in a pseudo terminal, shared by the authorized phones.

It has the same access as the user, so the app only opens it after its own permission is turned on at the computer. The shell outlives the page: a phone that locks or loses the network finds it as it was."""
import base64, fcntl, os, pwd, select, shutil, signal, struct, subprocess, termios, threading, time

KEEP = 256 * 1024       # output kept for a phone that comes back


def command():
    """The shell of the user, in a scope of its own, so what it started does not end when TV Cast restarts."""
    sh = pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"; run = ["setsid", "--ctty", sh, "-l"]
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *run] if shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR") else run


class Terminal:
    def __init__(self, cmd=None): self.cmd = cmd; self.cv = threading.Condition(); self.wlock = threading.Lock(); self.p = None; self.fd = -1; self.buf = b""; self.end = 0; self.gen = 0; self.size = (80, 24)

    @property
    def on(self): return self.p is not None

    def open(self, cols=80, rows=24):
        """Starts the shell if there is none. Returns whether it is a new one."""
        with self.cv:
            if self.p: self._resize(cols, rows); return False
            m, s = os.openpty()
            try:
                self.fd = m; self._resize(cols, rows)
                env = {k: v for k, v in os.environ.items() if not k.startswith(("TVCAST_", "PYTHON", "INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID"))}
                self.p = subprocess.Popen(self.cmd or command(), stdin=s, stdout=s, stderr=s, cwd=os.path.expanduser("~"), env={**env, "TERM": "xterm-256color", "COLORTERM": "truecolor"})
            except OSError: os.close(m); self.fd = -1; raise
            finally: os.close(s)
            os.set_blocking(m, False); self.gen += 1; self.buf = b""; self.end = 0
            threading.Thread(target=self._read, args=(self.p, m), daemon=True).start(); return True

    def _read(self, p, fd):
        quiet = 0
        while True:
            if p.poll() is not None:                 # the last output, but not for ever: a program left behind may go on printing
                quiet = quiet or time.monotonic() + 0.5
                if time.monotonic() > quiet: break
            try:
                if not select.select([fd], [], [], 0.5)[0]:
                    if p.poll() is not None: break           # a window opened from the shell may still hold the terminal
                    continue
                d = os.read(fd, 65536)
                if not d: break
            except BlockingIOError: continue
            except (OSError, ValueError): break
            with self.cv: self.buf = (self.buf + d)[-KEEP:]; self.end += len(d); self.cv.notify_all()
        with self.cv:
            if self.p is p: self.p = None; self.fd = -1
            self.cv.notify_all()
        with self.wlock: os.close(fd)             # after a write that may still be going
        p.wait()

    def _resize(self, cols, rows):
        self.size = c, r = max(20, min(400, int(cols))), max(4, min(200, int(rows)))
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", r, c, 0, 0))

    def resize(self, cols, rows):
        with self.cv:
            if self.p and self.fd >= 0: self._resize(cols, rows)

    def write(self, text):
        """False when there is no shell or it does not take what was typed."""
        d = text.encode("utf-8", "replace"); end = time.monotonic() + 3
        with self.wlock:
            with self.cv: fd = self.fd if self.p else -1
            if fd < 0: return False
            try:
                while d:
                    if not select.select([], [fd], [], max(0, end - time.monotonic()))[1]: return False
                    try: d = d[os.write(fd, d):]
                    except BlockingIOError: time.sleep(0.01)
            except (OSError, ValueError): return False
        return True

    def idle(self):
        """Whether the shell itself waits for a command, instead of a program that it runs."""
        with self.cv:
            try: return bool(self.p) and os.tcgetpgrp(self.fd) == self.p.pid
            except OSError: return False

    def wait(self, gen, pos, timeout=15):
        """What came after `pos`: {g, pos, data, on}. `reset` tells the page to start over, because the shell is another one or part of the output is gone. None when nothing came."""
        with self.cv:
            self.cv.wait_for(lambda: self.gen != gen or self.end > pos or not self.p, timeout)
            reset = self.gen != gen or pos > self.end or pos < self.end - len(self.buf)
            if reset: pos = self.end - len(self.buf)
            d = self.buf[len(self.buf) - (self.end - pos):] if self.end > pos else b""
            return {"g": self.gen, "pos": self.end, "data": base64.b64encode(d).decode(), "reset": reset, "on": self.on} if d or reset or not self.p else None

    def close(self):
        """Ends the shell and the program in front of it. The windows opened from it stay."""
        with self.cv: p, fd = self.p, self.fd
        if not p: return
        front = 0
        for n in (signal.SIGHUP, signal.SIGKILL):
            try:
                with self.cv: front = front or (os.tcgetpgrp(fd) if self.p is p else 0)       # the second time the shell may be gone, and then nobody else knows
            except OSError: pass
            try:
                if front > 0 and front != p.pid: os.killpg(front, n)
            except OSError: pass
            try: os.killpg(p.pid, signal.SIGKILL)          # a shell that ends by itself takes along the windows opened from it
            except OSError: pass
            with self.cv:
                if self.cv.wait_for(lambda: self.p is not p, 2) and not _alive(front): return


def _alive(group):
    try: os.killpg(group, 0) if group > 0 else None; return group > 0
    except OSError: return False
