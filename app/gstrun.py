#!/usr/bin/env python3
"""Runs a GStreamer pipeline and accepts keyframe requests over local UDP.

Usage: gstrun.py CONTROL_PORT "pipeline in the gst-launch syntax"
The encoder element must be called `venc`. Any datagram on the control port forces an immediate IDR with SPS and PPS.
Messages go to stderr, and stdout is free.
"""
import os, signal, socket, sys, time
import gi
gi.require_version("Gst", "1.0"); gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo, GLib
from i18n import tr
from vasync import STALLED, sync_before_encoding, watch_stall

Gst.init(None)


def main():
    port, desc = int(sys.argv[1]), sys.argv[2]
    pipe = Gst.parse_launch(desc)
    venc = pipe.get_by_name("venc")
    sync_before_encoding(venc)

    def on_stall():
        print(STALLED, file=sys.stderr, flush=True)
        os._exit(1)      # the parent starts again with the CPU
    watch_stall(venc, on_stall)
    loop = GLib.MainLoop()
    rc = [0]

    # Keyframe requests, at most 1 every 250 ms, since the TV sends PLIs in bursts.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port)); sock.setblocking(False)
    last = [0.0]

    def on_ctl(fd, cond):
        try:
            while True: sock.recv(64)
        except BlockingIOError: pass
        now = time.monotonic()
        if venc is not None and now - last[0] >= 0.25:
            last[0] = now
            venc.send_event(GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0))
            print(tr("forced a keyframe"), file=sys.stderr, flush=True)
        return True
    GLib.io_add_watch(sock.fileno(), GLib.IO_IN, on_ctl)

    def on_msg(bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            print(tr("pipeline error: {error} ({details})", error=err.message, details=dbg), file=sys.stderr, flush=True); rc[0] = 1; loop.quit()
        elif msg.type == Gst.MessageType.EOS:
            loop.quit()
    bus = pipe.get_bus(); bus.add_signal_watch(); bus.connect("message", on_msg)

    for s in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, s, lambda: (loop.quit(), False)[1])

    pipe.set_state(Gst.State.PLAYING)
    loop.run()
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(rc[0])   # without taking the pipeline down, since stopping VA sometimes aborts. The kernel frees everything


if __name__ == "__main__":
    main()
