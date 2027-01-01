"""Installs Elementum when TV Cast asks. Kodi itself does the work, from the official repository of Elementum, so the dependencies come
along and the updates arrive later as in any installation made by hand."""
import io
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

import xbmc
import xbmcgui
import xbmcvfs

ELEMENTUM, REPO = "plugin.video.elementum", "repository.elementumorg"
NAME = "Elementum"                                     # how Kodi calls it in the question
PAGE = "https://github.com/ElementumOrg/repository.elementumorg/releases"
SHELF = "http://127.0.0.1:65223/addons.xml"            # the repository is a small server inside Kodi
DAEMON = "http://127.0.0.1:65220/"
NONE, CONFIRM, PROGRESS = 9999, 10100, 10101
LIMIT = 20 << 20
WAIT = 4                                               # short, because Kodi waits for this thread when it closes
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Stop(Exception):
    """The reason is a word that TV Cast turns into a sentence."""


def fetch(check):
    """The latest repository add-on. `check` raises Stop if Kodi is closing. The address of the release page gives the version without using the GitHub API, which is limited by hour."""
    ask = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Kodi"}), timeout=WAIT)
    with ask(PAGE + "/latest") as r:
        tag = r.geturl().rpartition("/tag/")[2]
    if not re.fullmatch(r"v\d+(\.\d+)+", tag):
        raise Stop("down")
    check()
    data = b""
    with ask("%s/download/%s/%s-%s.zip" % (PAGE, tag, REPO, tag[1:])) as r:
        while len(data) <= LIMIT:
            part = r.read(65536)
            if not part:
                break
            data += part
            check()
    return data


def unpack(data, addons):
    """Puts the add-on in place in one step, so that Kodi never sees half of it."""
    if len(data) > LIMIT:
        raise Stop("down")
    tmp = tempfile.mkdtemp(prefix=".tvcast-", dir=addons)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > LIMIT or any(n.split("/")[0] != REPO or ".." in n.split("/") or "\\" in n for n in z.namelist()):
                raise Stop("down")
            z.extractall(tmp)
        with open(os.path.join(tmp, REPO, "addon.xml"), encoding="utf-8") as f:
            if 'id="%s"' % REPO not in f.read():
                raise Stop("down")
        shutil.rmtree(os.path.join(addons, REPO), ignore_errors=True)          # only what Kodi does not recognize gets here
        os.rename(os.path.join(tmp, REPO), os.path.join(addons, REPO))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Install(threading.Thread):
    """`tell` receives each step and, at the end, done or the reason why not."""
    def __init__(self, rpc, tell, mon, busy):
        super().__init__(daemon=True)
        self.rpc, self.tell, self.mon, self.busy = rpc, tell, mon, busy

    def run(self):
        try:
            self.work()
            self.tell(step="done")
        except Stop as e:
            self.tell(err=str(e))
        except (urllib.error.URLError, zipfile.BadZipFile, TimeoutError, ConnectionError) as e:
            xbmc.log("[service.tvcast] elementum: %r" % e, xbmc.LOGWARNING)
            self.tell(err="down")
        except Exception as e:
            xbmc.log("[service.tvcast] elementum: %r" % e, xbmc.LOGERROR)
            self.tell(err="kodi")

    def pause(self, s=0.001):
        if self.mon.waitForAbort(s):
            raise Stop("closed")

    def until(self, test, limit, step=0.5):
        end = time.time() + limit
        while not test():
            if time.time() > end:
                return False
            self.pause(step)
        return True

    def enabled(self, ident):
        """None if Kodi does not know the add-on."""
        r = self.rpc("Addons.GetAddonDetails", addonid=ident, properties=["enabled"])
        return r["addon"]["enabled"] if r else None

    def turn_on(self, ident):
        if not self.enabled(ident):
            self.rpc("Addons.SetAddonEnabled", addonid=ident, enabled=True)
            if not self.until(lambda: self.enabled(ident), 10):
                raise Stop("kodi")

    def work(self):
        if self.enabled(ELEMENTUM) is None:
            if self.busy():
                raise Stop("playing")
            if xbmcgui.getCurrentWindowDialogId() != NONE:
                raise Stop("dialog")
            self.tell(step="repo")
            self.repository()
            self.tell(step="kodi")
            self.addon()
        self.turn_on(ELEMENTUM)
        self.tell(step="start")
        self.until(lambda: self.reach(DAEMON), 60, 1)          # it downloads its own program when it opens for the first time

    def repository(self):
        if self.enabled(REPO) is None:
            addons = xbmcvfs.translatePath("special://home/addons/")
            there = os.path.isdir(os.path.join(addons, REPO))
            for old in (True, False) if there else (False,):           # a damaged copy is replaced
                if not old:
                    unpack(fetch(self.pause), addons)
                xbmc.executebuiltin("UpdateLocalAddons")
                if self.until(lambda: self.enabled(REPO) is not None, 8 if old else 20):
                    break
            else:
                raise Stop("kodi")
        self.turn_on(REPO)
        if not self.until(lambda: self.reach(SHELF, ELEMENTUM), 45, 1.5):
            raise Stop("busy")

    @staticmethod
    def reach(url, has=""):
        try:
            with LOCAL.open(url, timeout=WAIT) as r:
                return not has or has.encode() in r.read(LIMIT)
        except urllib.error.HTTPError:
            return not has
        except (OSError, ValueError):
            return False

    def addon(self):
        """Asks Kodi to install it and answers its question, since the person has already answered the one of TV Cast. Until Kodi reads
        the repository the request does nothing, so it is repeated."""
        xbmc.executebuiltin("UpdateAddonRepos")
        asked = said = seen = told = 0.0
        end = time.time() + 300
        while time.time() < end:
            self.pause(0.5)
            now, dlg = time.time(), xbmcgui.getCurrentWindowDialogId()
            if dlg == PROGRESS:
                seen = now
                end = max(end, now + 60)               # a slow connection may take long
                if now - told > 60:
                    told = now
                    self.tell(step="kodi")
            elif self.enabled(ELEMENTUM) is not None:
                return
            elif dlg == CONFIRM and NAME in [x.strip() for x in xbmc.getInfoLabel("Control.GetLabel(9)").split("\n")]:
                if now - said > 3:
                    said = now
                    xbmc.executebuiltin("SendClick(%d,11)" % CONFIRM)
            elif seen or said:
                if now - max(seen, said) > 15:         # the question or the progress closed and nothing was installed
                    raise Stop("kodi")
            elif dlg == NONE and now - asked > 5:
                if asked and now > end - 240:
                    raise Stop("busy")
                asked = now
                xbmc.executebuiltin("InstallAddon(%s)" % ELEMENTUM)
        raise Stop("kodi")
