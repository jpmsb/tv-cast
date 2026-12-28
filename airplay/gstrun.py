#!/usr/bin/env python3
"""Minimal gst-launch that can change the bitrate of the encoder during the cast.

Same arguments as gst-launch-1.0, elements separated by "!". Each line "KBPS CPB_KBIT" in the standard input adjusts the video encoder,
unless TVCAST_FIXED_RATE is set. The standard output belongs to the fdsink of the pipeline, so nothing is written to it here.
"""
import os, signal, sys
import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # vasync.py is in the project root
from vasync import STALLED, convert_on_cpu, sync_before_encoding, watch_stall

Gst.init(None)
pipeline = Gst.parse_launchv(convert_on_cpu(sys.argv[1:]))

def encoders():
    it = pipeline.iterate_recurse()
    while True:
        ok, el = it.next()
        if ok != Gst.IteratorResult.OK:
            return
        f = el.get_factory()
        if f and f.get_name() in ("vah264enc", "vah264lpenc", "x264enc"):
            yield el

ENC = next(encoders(), None)
sync_before_encoding(ENC)
MUX = "mp4mux" in sys.argv      # cast through the TV browser
FIXED = bool(os.environ.get("TVCAST_FIXED_RATE"))
loop = GLib.MainLoop()
status, pending = 0, b""

def on_command(fd, cond):
    global pending
    data = os.read(fd, 256) if cond & GLib.IOCondition.IN else b""
    if not data:                      # the parent closed the channel
        loop.quit()
        return False
    *lines, pending = (pending + data).split(b"\n")
    for line in lines:
        try:
            kbps, cpb = (int(x) for x in line.split())
        except ValueError:
            continue
        if ENC and not FIXED and 200 <= kbps <= 100000:
            ENC.set_property("bitrate", kbps)
            name = "cpb-size" if ENC.find_property("cpb-size") else None
            if name and cpb > 0:
                ENC.set_property(name, cpb)
    return True

def on_message(_bus, msg):
    global status
    if msg.type == Gst.MessageType.ERROR:
        err, debug = msg.parse_error()
        print(f"ERROR: from element {msg.src.get_path_string()}: {err.message}\n{debug or ''}", file=sys.stderr, flush=True)
        status = 1
        loop.quit()
    elif msg.type == Gst.MessageType.EOS:
        loop.quit()
    elif msg.type == Gst.MessageType.LATENCY and MUX:   # as gst-launch does, since sound and video are joined here
        pipeline.recalculate_latency()

def on_stall():
    print(STALLED, file=sys.stderr, flush=True)
    os._exit(1)      # the parent starts again with the CPU

watch_stall(ENC, on_stall)
bus = pipeline.get_bus()
bus.add_signal_watch()
bus.connect("message", on_message)
try:
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import GLibUnix
    signal_add = GLibUnix.signal_add
except (ImportError, ValueError, AttributeError):
    signal_add = GLib.unix_signal_add
for s in (signal.SIGINT, signal.SIGTERM):
    signal_add(GLib.PRIORITY_HIGH, s, lambda *_: (loop.quit(), False)[1])
GLib.io_add_watch(0, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, on_command)
if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
    msg = bus.timed_pop_filtered(Gst.SECOND, Gst.MessageType.ERROR)
    if msg:
        on_message(bus, msg)
    else:
        print("ERROR: pipeline failed to start", file=sys.stderr)
    pipeline.set_state(Gst.State.NULL)
    sys.exit(1)
loop.run()
sys.stderr.flush()
os._exit(status)   # without taking the pipeline down, since stopping VA or PipeWire may hang or abort. The kernel frees everything
