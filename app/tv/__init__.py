"""What the app needs from a TV, whatever the brand. Each brand is a class in its own file, such as webos.py.

The requests take a last argument `cb`, called as cb(answer, error) from another thread, where error is None if it worked.
They raise OSError when the connection is gone."""
import abc, queue, socket, subprocess, threading, time
from collections.abc import Callable
from typing import Any

from i18n import tr

Answer = Callable[[Any, Any], None]

# names of the keys of a remote, sent by the window and by the phone
KEYS = {"UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "EXIT", "MENU", "RED", "GREEN", "YELLOW", "BLUE",
        "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP", "CHANNELDOWN", "INFO",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "DASH", "ASTERISK", "LIST", "GUIDE", "CC"}
MEDIA = ("rewind", "play", "pause", "stop", "fastForward")


class NoAnswer(TimeoutError): pass


def search_socket(timeout: float) -> socket.socket:
    """For the search of the TV on the network. The TV answers to the port that asked, so it is a known one, for those who use a firewall."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(timeout)
    for port in range(8765, 8775):
        try: s.bind(("", port)); break
        except OSError: pass
    return s


def my_ip(ip: str) -> str:
    """Address of this computer on the network of the TV."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s: s.connect((ip, 9)); return s.getsockname()[0]


def wake_on_lan(mac: str) -> None:
    p = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(b"\xff" * 6 + p * 16, ("255.255.255.255", 9))


def mac_of(ip: str) -> str:
    """Empty if this computer has not talked to it recently."""
    try: words = subprocess.run(["ip", "neigh", "show", ip], capture_output=True, text=True).stdout.split()
    except OSError: return ""
    return next((w for w in words if len(w) == 17 and w.count(":") == 5), "")


class TV(abc.ABC):
    SOUND_OUT: dict[str, str] = {}          # sound outputs: id and name
    POWER: dict[str, str] = {}              # names of the values that info returns
    SOUND_MODE: dict[str, str] = {}
    APPS: dict[str, str] = {}               # names of the apps and screens that the list of apps leaves out

    def __init__(self, ip: str, load: Callable[[], dict] = dict, save: Callable[..., None] = lambda **k: None):
        """`load` and `save` read and write the settings of the app, where the pairing is kept."""
        self.ip = ip; self.load = load; self.save = save
        self.on_close: Callable[[], None] | None = None; self.closed = False
        self._keys: queue.Queue = queue.Queue(); self._key_thread: threading.Thread | None = None
        self._pic_lock = threading.Lock(); self._pic = (0.0, b"", ""); self._info_lock = threading.Lock(); self._info: tuple[float, dict] = (0.0, {})

    # ---- connection
    @staticmethod
    @abc.abstractmethod
    def find(timeout: float = 4) -> str | None: """Looks for a TV on the network and returns its IP."""

    @staticmethod
    @abc.abstractmethod
    def reachable(ip: str, timeout: float = 2) -> bool: """Whether there is a TV turned on at this address."""

    @abc.abstractmethod
    def connect(self) -> None: """Blocks until the TV accepts. The first time, it waits for the person to accept on the screen."""

    @abc.abstractmethod
    def close(self) -> None: ...

    @staticmethod
    @abc.abstractmethod
    def explain(error: Any) -> str: """An error of the TV in plain language."""

    # ---- what is on the screen
    @staticmethod
    @abc.abstractmethod
    def kind(app: str) -> str: """What an app is: home, hdmi, browser, airplay, youtube or app."""

    @staticmethod
    @abc.abstractmethod
    def port_of(app: str) -> int: """Number of the HDMI input on the screen, or 0 if it is something else."""

    @staticmethod
    @abc.abstractmethod
    def input_of(port: int) -> str: """Id of an HDMI input, as in the list of inputs."""

    # ---- notices, one now and one at every change, from another thread
    @abc.abstractmethod
    def watch_app(self, cb: Callable[[str], None]) -> None: """The app on the screen."""

    @abc.abstractmethod
    def watch_power(self, cb: Callable[[str, bool], None]) -> None: """State, as on, off, other or empty if unknown, and whether it is turning off or already is."""

    @abc.abstractmethod
    def watch_keyboard(self, cb: Callable[[bool, str], None]) -> None: """Whether a text field has the focus, and its type."""

    @abc.abstractmethod
    def watch_volume(self, cb: Callable[[int | None, bool | None], None]) -> None: """Volume and mute, None for what did not come."""

    # ---- lists
    @abc.abstractmethod
    def inputs(self, cb: Callable[[list[dict]], None]) -> None: """Each one with id and label."""

    @abc.abstractmethod
    def apps(self, cb: Callable[[list[dict]], None]) -> None: """Each one with id, title and icon, which is an address for the function icon."""

    @abc.abstractmethod
    def icon(self, url: str) -> bytes: ...

    # ---- requests
    @abc.abstractmethod
    def launch(self, app: str, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def open_browser(self, cb: Answer | None = None) -> Any: """Brings the browser back with the page it had."""

    @abc.abstractmethod
    def close_browser(self, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def close_app(self, app: str, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def open_url(self, url: str, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def set_input(self, id: str, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def set_volume(self, volume: int, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def set_mute(self, on: bool, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def set_sound_output(self, id: str, cb: Answer | None = None) -> Any: """One of SOUND_OUT."""

    @abc.abstractmethod
    def media(self, command: str, cb: Answer | None = None) -> Any: """One of MEDIA."""

    @abc.abstractmethod
    def screen(self, on: bool, cb: Answer | None = None) -> Any: """Turns only the screen on or off, and the sound goes on."""

    @abc.abstractmethod
    def turn_off(self, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def toast(self, text: str, cb: Answer | None = None) -> Any: """Shows a message on the screen."""

    @abc.abstractmethod
    def erase(self, count: int, cb: Answer | None = None) -> Any: """Erases characters in the text field that has the focus."""

    @abc.abstractmethod
    def write(self, text: str, cb: Answer | None = None) -> Any: ...

    @abc.abstractmethod
    def enter(self, cb: Answer | None = None) -> Any: """Enter of the keyboard, not the OK of the remote."""

    @abc.abstractmethod
    def button(self, name: str) -> None: """Presses one of KEYS, waiting for it to be sent."""

    @abc.abstractmethod
    def mouse(self, dx: int = 0, dy: int = 0, click: bool = False, scroll: int = 0) -> None: """Moves the cursor by pixels, clicks and scrolls by notches, positive for down."""

    # ---- readings, which block
    @abc.abstractmethod
    def volume(self) -> tuple[int | None, bool | None]: ...

    @abc.abstractmethod
    def playing(self, app: str) -> tuple[str, tuple[str, ...]]: """What an app does with its video, as playing, paused or empty if the TV does not tell, and the ids of what it plays."""

    @abc.abstractmethod
    def capture(self, timeout: float = 6) -> bytes: """Picture of the screen, as JPEG."""

    @abc.abstractmethod
    def info(self) -> dict: """What the TV tells: model, power, sound_output, volume, mute, sound_mode, av_sync, picture, country and tz."""

    def forget(self, request: Any) -> None:
        """The answer of this request is no longer wanted."""

    def sync(self, request: Callable[..., Any], *args, timeout: float = 5) -> tuple[Any, Any]:
        """Makes a request and waits, so not for the interface thread. Returns the answer and the error."""
        ev = threading.Event(); out: list = []
        i = request(*args, cb=lambda p, e: (out.append((p, e)), ev.set()))
        if ev.wait(timeout) and out: return out[0]
        self.forget(i); return None, NoAnswer(tr("the TV did not answer"))

    # ---- the same for every brand
    def key(self, name: str, on_err: Callable[[Exception], None] | None = None) -> None:
        """Queues a remote key: they go out one at a time, in the order of the requests. A key that waited more than 2 s for a slow TV
        is dropped, instead of going out late and in a burst. on_err receives any failure."""
        self._keys.put((name, time.time(), on_err))
        if self._key_thread is None or not self._key_thread.is_alive():
            self._key_thread = threading.Thread(target=self._key_loop, daemon=True); self._key_thread.start()

    def _key_loop(self):
        while not self.closed:
            try: name, t, cb = self._keys.get(timeout=30)
            except queue.Empty: return              # the next key starts it again
            if name is None: return
            try:
                if time.time() - t > 2: raise OSError(tr("the TV was slow and the key was dropped"))
                self.button(name)
            except Exception as e:
                if cb:
                    try: cb(e)
                    except Exception: pass

    def stop_keys(self) -> None: self.closed = True; self._keys.put((None, 0, None))

    def picture(self, max_age: float = 0.12) -> bytes:
        """The capture, where very close requests reuse the previous one."""
        if not self._pic_lock.acquire(timeout=8): raise OSError(tr("the TV is busy with another capture"))
        try:
            t, jpg, err = self._pic
            if jpg and time.time() - t < max_age: return jpg
            if err and time.time() - t < 3: raise OSError(err)        # it has just failed, so do not insist at every request
            try: jpg = self.capture()
            except OSError as e: self._pic = (time.time(), b"", str(e)); raise
            self._pic = (time.time(), jpg, ""); return jpg
        finally: self._pic_lock.release()

    def details(self) -> dict:
        """The info, one reading at a time, where requests in a row reuse the result of a few seconds ago."""
        with self._info_lock:
            t, d = self._info
            if not d or time.time() - t >= 2.5: d = self.info(); self._info = (time.time(), d)
            return dict(d)
