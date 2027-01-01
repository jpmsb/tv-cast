"""Installs Elementum in the Kodi of this computer, when the user asks. The TV Cast add-on does the work inside Kodi, in
kodi/service.tvcast/elementum_install.py. Here are the request, what the screens show meanwhile and the reason when it fails."""
import threading, time

import kodilink, koditv
from i18n import tr

OPEN, ANSWER, QUIET = 60, 15, 330      # seconds for Kodi to open and connect, for the add-on to take the request and for it to tell something new


class Install:
    """`nav`: the mirror of Kodi, which has the connection. `changed`: called when the state changes, with True when Elementum has just been installed and the reason when it failed."""
    def __init__(self, nav, changed):
        self.nav = nav; self.changed = changed; self.cv = threading.Condition(); self.step = self.err = ""; self.n = 0; self.end = None; nav.on_elem = self.take

    def state(self):
        """What the screens show while Elementum is not installed."""
        with self.cv: step, err = self.step, self.err
        why = "" if step or kodilink.installed() else tr("First install or update the TV Cast add-on for Kodi, in the Play media tab on the computer.")
        return {"state": "none", "can": [] if step or why else ["install"], "pt": False, "step": {"open": tr("Opening Kodi…"), "repo": tr("Getting the official repository…"), "kodi": tr("Kodi is installing it…"),
                "start": tr("Opening Elementum for the first time…")}.get(step, ""), "why": why or err}

    def start(self):
        """Returns the error, or an empty text when the request was accepted."""
        why = "" if self.step else self.state()["why"] if not kodilink.installed() else ""
        if why: return why
        with self.cv:
            if self.step: return ""
            self.step, self.err, self.end, self.n = "open", "", None, 0
        threading.Thread(target=self._work, daemon=True).start(); self.changed(False, ""); return ""

    def take(self, d):
        """What the add-on tells. Without a request from here it does not matter."""
        with self.cv:
            if not self.step: return
            self.n += 1
            if "err" in d: self.end = str(d["err"]) or "kodi"
            elif d.get("step") == "done": self.end = ""
            elif d.get("step") in ("repo", "kodi", "start"): self.step = d["step"]
            self.cv.notify_all()
        self.changed(False, "")

    def _work(self):
        try: err = self._ask()
        except Exception as e: err = str(e)[:200]
        with self.cv: self.step, self.err = "", err
        self.changed(not err, err)

    def _connect(self, limit, launch):
        """Waits for the add-on, opening Kodi if asked to. Returns the error."""
        end = time.monotonic() + limit
        while not self.nav.conn:
            if self.nav.want is None and koditv.age() is None:
                if not launch: return self.reason("closed") if launch is None else tr("Kodi did not open")
                r = self.nav.command({"cmd": "launch"}); launch = False; end = time.monotonic() + limit
                if not r["ok"]: return r["error"]
            if time.monotonic() > end: return tr("The TV Cast add-on did not answer. In Kodi, turn it on in Add-ons > My add-ons > Services > TV Cast")
            time.sleep(0.5)
        return ""

    def _ask(self):
        """Follows the installation until the end. If the connection drops and Kodi is still open, it asks again and the add-on tells where it is."""
        launch = True
        while self.end is None:
            err = self._connect(OPEN, launch)
            if err: return err
            launch = None; conn = self.nav.conn; n = self.n
            if not self.nav.tell(install="elementum"): time.sleep(0.5); continue
            wait = time.monotonic() + ANSWER
            with self.cv:
                while self.end is None and self.nav.conn is conn:
                    self.cv.wait(1)
                    if self.n != n: n = self.n; wait = time.monotonic() + QUIET
                    elif self.end is None and time.monotonic() > wait: return self.reason("kodi") if n else tr("Restart Kodi to finish updating the TV Cast add-on, then try again")
        return self.reason(self.end) if self.end else ""

    @staticmethod
    def reason(word):
        return {"down": tr("Could not download the official repository. Check the internet connection and try again"),
                "busy": tr("The official repository did not answer. GitHub limits the requests per hour, so try again later"),
                "playing": tr("Stop the video before installing"), "dialog": tr("Close the window that is open in Kodi and try again"),
                "closed": tr("Kodi closed before the end. Try again")}.get(word, tr("Kodi did not install Elementum. Try again"))
