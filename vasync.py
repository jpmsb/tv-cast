"""Protections for encoding with the GPU through VA-API, used by both gstrun.py files."""
import ctypes, select, sys, time
from gi.repository import GLib, Gst
from i18n import tr


def is_va(enc):
    return bool(enc) and enc.get_factory().get_name().startswith("va")


def upstream(el):
    """Elements linked before `el`, from the nearest one to the source."""
    while pad := el.get_static_pad("sink"):
        peer = pad.get_peer()
        if not peer or not (el := peer.get_parent_element()):
            return
        yield el


def convert_on_cpu(args):
    """Replaces the color conversion of the GPU, vapostproc, with the CPU one, after the frame rate is reduced.

    On Broadwell, with the GPU busy with another program, vapostproc could hang forever in vaEndPicture inside the iHD driver,
    without a hang in the kernel log. If the pipeline is not the expected one, nothing changes."""
    stages, cur = [], []
    for a in [*args, "!"]:
        if a == "!": stages.append(cur); cur = []
        else: cur.append(a)
    i = next((i for i, s in enumerate(stages) if s and s[0] == "vapostproc"), None)
    if i is None or len(stages) < i + 4 or stages[i + 2][0] != "videorate" or not all(
            stages[j][0].startswith("video/x-raw(memory:VAMemory)") for j in (i + 1, i + 3)):
        return list(args)
    out = stages[i + 3][0].replace("(memory:VAMemory)", "")
    rate = next((f for f in out.split(",") if f.startswith("framerate=")), None)
    if not rate:
        return list(args)
    stages[i:i + 4] = [stages[i + 2], [f"video/x-raw,{rate}"], ["videoconvert", "n-threads=2"], ["videoscale", "add-borders=true"], [out]]
    return [a for s in stages for a in (*s, "!")][:-1]


def watch_stall(enc, on_stall, limit=4.0):
    """Calls on_stall if pictures arrive but the GPU encoder gives nothing for `limit` seconds."""
    if not is_va(enc):
        return
    waiting = [None]        # since when a picture waits for the encoder

    def arrived(*_):
        if waiting[0] is None: waiting[0] = time.monotonic()
        return Gst.PadProbeReturn.OK

    def encoded(*_):
        waiting[0] = None
        return Gst.PadProbeReturn.OK

    def check():
        since = waiting[0]
        if since is None: return True
        if not select.select([], [1], [], 0)[1]:    # full output: the network or the TV is what stopped, not the encoder
            waiting[0] = None
            return True
        if time.monotonic() - since < limit: return True
        on_stall()
        return False
    source = None
    for source in upstream(enc): pass
    if source is None: return
    source.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, arrived)
    enc.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, encoded)
    GLib.timeout_add(500, check)


STALLED = tr("ERROR: vah264enc: the video stopped coming out of the GPU")       # tvcast_qt.py looks for ERROR and vah264enc


def sync_before_encoding(enc):
    """Waits for the GPU to finish each picture before it goes to the encoder.

    With the GPU busy with another program, such as WebGPU or a game, a gray and pink frame came out at times: the picture seemed
    to reach the encoder incomplete. If something is missing here, the cast goes on without the wait."""
    if not (is_va(enc) and any(e.get_factory().get_name() == "vapostproc" for e in upstream(enc))):
        return      # with the conversion on the CPU there is no GPU work to wait for
    try:
        va, gva = ctypes.CDLL("libva.so.2"), ctypes.CDLL("libgstva-1.0.so.0")
        surface, peek, dpy = gva.gst_va_buffer_get_surface, gva.gst_va_buffer_peek_display, gva.gst_va_display_get_va_dpy
        for f, res in ((surface, ctypes.c_uint), (peek, ctypes.c_void_p), (dpy, ctypes.c_void_p)):
            f.restype, f.argtypes = res, [ctypes.c_void_p]
        va.vaSyncSurface.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    except (OSError, AttributeError) as e:
        print(tr("warning: no GPU synchronization ({error})", error=e), file=sys.stderr, flush=True)
        return
    warned = False

    def probe(_pad, info):
        nonlocal warned
        buf = hash(info.get_buffer())       # address of the GstBuffer
        disp, surf = peek(buf), surface(buf)
        rc = va.vaSyncSurface(dpy(disp), surf) if disp and surf != 0xffffffff else -1
        if rc and not warned:
            warned = True
            print(tr("warning: GPU synchronization failed ({code})", code=rc), file=sys.stderr, flush=True)
        return Gst.PadProbeReturn.OK
    enc.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, probe)
