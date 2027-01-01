"""Optional improvements for Elementum and Elementum Burst, the Kodi add-ons by elgatito. TV Cast does not include the add-ons: it keeps
only the differences, in elementum/patches, and applies them to the installed copy when the user asks. They can always be undone."""
import os, re, tempfile, threading
from pathlib import Path

from i18n import tr

PATCHES = Path(__file__).resolve().parent.parent / "elementum" / "patches"
KODI = Path.home() / ".kodi"
KEPT = Path.home() / ".config" / "tvcast-elementum"      # the differences applied to each add-on, to undo them even after TV Cast changes its own
IDS = ("plugin.video.elementum", "script.elementum.burst")
HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
lock = threading.RLock(); seen = {}


def parse(data):
    """The files of a unified diff as [path, new, hunks]. A hunk has the line where it starts before and after, and the lines before and after."""
    files = []; lines = data.split(b"\n"); i = 0
    if lines and not lines[-1]: lines.pop()
    while i < len(lines):
        if lines[i].startswith(b"--- ") and i + 1 < len(lines) and lines[i + 1].startswith(b"+++ b/"):
            path = lines[i + 1][6:].decode()
            if path.startswith("/") or ".." in path.split("/"): raise ValueError(path)
            files.append([path, lines[i] == b"--- /dev/null", []]); i += 2; continue
        m = HUNK.match(lines[i])
        if not m or not files: raise ValueError(f"line {i + 1}")
        old, new = (int(m[k] or 1) for k in (2, 4)); a, b = [], []; i += 1
        while len(a) < old or len(b) < new:
            if i >= len(lines) or lines[i][:1] not in (b" ", b"-", b"+"): raise ValueError(f"line {i + 1}")
            c, t = lines[i][:1], lines[i][1:]; i += 1
            if c != b"+": a.append(t)
            if c != b"-": b.append(t)
        files[-1][2].append((int(m[1]), int(m[3]), a, b))
    return files


def change(data, hunks, undo=False):
    """The new content, or None if some hunk does not fit. Every line has to match. A hunk may have moved, as long as it fits in one place only."""
    lines = data.split(b"\n"); out = []; pos = shift = 0
    for n, m, a, b in hunks:
        if undo: n, a, b = m, b, a
        at = n - 1 + shift; k = len(a)
        if at < pos or lines[at:at + k] != a:
            hits = [i for i in range(pos, len(lines) - k + 1) if lines[i] == a[0] and lines[i:i + k] == a] if a else []
            if len(hits) != 1: return None
            shift += hits[0] - at; at = hits[0]
        out += lines[pos:at] + b; pos = at + k
    return b"\n".join(out + lines[pos:])


def turn(data, new, hunks, undo=False):
    """What a file becomes, where None is a file that does not exist. Raises ValueError if the differences do not fit."""
    if new:
        text = b"\n".join(hunks[0][3]) + b"\n"
        if data != (text if undo else None): raise ValueError("new file")
        return None if undo else text
    out = None if data is None else change(data, hunks, undo)
    if out is None: raise ValueError("no fit")
    return out


def sides(data, new, old):
    """The original and the improved content of a file, whichever of them it has now. `new` and `old`: its differences in this version of
    TV Cast and in the one that was applied, or None. The original is only accepted if the improvements fit in it."""
    for diff in (old, new, ()):
        if diff is None: continue
        try: base = turn(data, *diff, undo=True) if diff else data; return base, turn(base, *new) if new else base
        except ValueError: continue
    raise ValueError("no fit")


def write(files):
    """Replaces all the files or none of them. None deletes the file."""
    ready = {}; back = {}; done = []
    def stage(f, data):
        fd, t = tempfile.mkstemp(prefix=".tvcast-", dir=f.parent)
        try:
            with os.fdopen(fd, "wb") as o: o.write(data); o.flush(); os.fsync(o.fileno())
            os.chmod(t, f.stat().st_mode & 0o777 if f.exists() else 0o644)
        except OSError: os.unlink(t); raise
        return t
    try:
        for d in {f.parent for f in files}:
            for t in d.glob(".tvcast-*"): t.unlink(missing_ok=True)          # left by an interruption
        for f, data in files.items():
            if f.exists(): back[f] = stage(f, f.read_bytes())
            if data is not None: ready[f] = stage(f, data)
        try:
            for f in files:
                done.append(f)
                if f in ready: os.replace(ready[f], f)
                else: f.unlink(missing_ok=True)
        except OSError:
            for f in done:
                try: os.replace(back[f], f) if f in back else f.unlink(missing_ok=True)
                except OSError: pass
            raise
    finally:
        for t in [*ready.values(), *back.values()]: Path(t).unlink(missing_ok=True)


def there():
    """Whether Elementum itself is installed. Burst may stay without it."""
    return (KODI / "addons" / IDS[0] / "addon.xml").is_file()


def ours(ident): return next(iter(sorted(PATCHES.glob(ident + "-*.patch"), reverse=True)), None)


def check(ident):
    """State of one add-on, with its files without and with the improvements. None if it is not installed; "off" without all of them, "on"
    with them, "old" with the ones of another version of TV Cast, "other" if the installed version does not accept them. Each file counts by
    itself, so an interruption in the middle can always be completed or undone."""
    root = KODI / "addons" / ident; patch = ours(ident); kept = KEPT / (ident + ".patch")
    def sig(f):
        try: s = f.stat(); return s.st_mtime_ns, s.st_size, s.st_ino
        except FileNotFoundError: return None
    try:
        if not patch or not sig(root / "addon.xml"): return None, {}, {}
        text = patch.read_bytes(); was = kept.read_bytes() if sig(kept) else None
        new, old = ({f[0]: (f[1], f[2]) for f in parse(t)} if t else {} for t in (text, was if was != text else None))
        paths = sorted({*new, *old}); key = text, was, root, tuple(sig(root / p) for p in paths)
        if seen.get(ident, (None,))[0] == key: return seen[ident][1]
        base, full, now = {}, {}, {}
        try:
            for p in paths:
                f = (root / p).resolve(); now[f] = f.read_bytes() if f.exists() else None; base[f], full[f] = sides(now[f], new.get(p), old.get(p))
                if p.endswith(".py") and full[f] is not None: compile(full[f], p, "exec", dont_inherit=True)
            r = "on" if now == full else "off" if now == base or not old else "old", {} if now == base else {**base, kept: None}, {} if now == full else {**full, kept: text}
        except (ValueError, SyntaxError): r = "other", {}, {}
        seen[ident] = key, r; return r
    except (OSError, ValueError): return "other", {}, {}


def status():
    """None if Elementum is not installed. Otherwise `state` sums up both add-ons, `can` tells what may be done and `pt` whether Kodi is in
    Brazilian Portuguese, the language the improvements are for."""
    with lock: r = [c for c in map(check, IDS) if c[0]]
    if not r: return None
    state = next(x for x in ("other", "old", "off", "on") if x in [c[0] for c in r])
    return {"state": state, "can": ["apply"] * (state in ("old", "off")) + ["undo"] * any(c[1] for c in r), "pt": portuguese()}


def portuguese():
    try: return b">resource.language.pt_br<" in (KODI / "userdata" / "guisettings.xml").read_bytes()
    except OSError: return False


def run(what):
    """Applies, with "apply", or undoes, with "undo", in both add-ons at once. Raises OSError with the reason if it could not."""
    with lock:
        r = [c for c in map(check, IDS) if c[0]]; files = {f: d for c in r for f, d in c[1 if what == "undo" else 2].items()}
        if not r: raise OSError(tr("Elementum is not installed"))
        if what == "apply" and "other" in [c[0] for c in r]: raise OSError(tr("This version of Elementum does not accept the improvements"))
        KEPT.mkdir(mode=0o700, parents=True, exist_ok=True); seen.clear(); write(files)
