"""File manager: moving and restoring must never lose data."""
import os; os.environ["TVCAST_LANG"] = "en"      # the tests compare English texts
import errno, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import pcfiles


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(dir="/dev/shm"); self.addCleanup(t.cleanup)
        self.top = Path(os.path.realpath(t.name)); self.home = self.top / "home"
        self.home.mkdir(); (self.top / "mounts").write_text("")
        for p in (mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.home / ".local/share")}), mock.patch.object(pcfiles.Files, "_tell_kde", lambda s: None)):
            p.start(); self.addCleanup(p.stop)
        self.f = self.make()

    def make(self): return pcfiles.Files(home=str(self.home), cache=str(self.top / "cache/thumbs"), mounts=str(self.top / "mounts"))

    def wait(self, r):
        j = self.f.jobs[r["job"]["id"]]; self.assertTrue(j.end.wait(20)); return j


class TrashTest(Base):
    def trashed(self, name, files):
        t = self.home / ".local/share/Trash"; (t / "info").mkdir(parents=True, exist_ok=True); d = t / "files" / name; d.mkdir(parents=True)
        for i in range(files): (d / f"{i}.txt").write_text("x")
        i = t / "info" / (name + ".trashinfo"); i.write_text(f"[Trash Info]\nPath={self.home / name}\nDeletionDate=2026-12-27T10:00:00\n"); return str(i)

    def test_restore_is_refused_while_emptying(self):
        i = self.trashed("photos", 200); ask = self.f.trash_ask(None); real = os.unlink; started = threading.Event()

        def slow(*a, **k): started.set(); time.sleep(.01); return real(*a, **k)
        with mock.patch("os.unlink", slow):
            r = self.f.trash_kill(ask["token"]); self.assertTrue(started.wait(5))
            with self.assertRaises(pcfiles.FileError): self.f.untrash([i])
            self.assertFalse((self.home / "photos").exists())
            j = self.wait(r)
        self.assertEqual((j.state, os.listdir(self.home / ".local/share/Trash/files")), ("ok", []))

    def test_refused_undo_can_be_used_later(self):
        i = self.trashed("docs", 3); self.f.undo["t"] = {i: str(self.home / "docs")}
        with self.f.trashing:
            with self.assertRaises(pcfiles.FileError): self.f.restore("t")
        self.assertEqual(self.f.restore("t"), {"n": 1}); self.assertEqual(len(os.listdir(self.home / "docs")), 3)
        self.assertFalse(self.f.trashing.locked())

    def test_item_from_another_disk_is_explained_and_kept(self):
        i = self.trashed("usb", 2)
        with mock.patch.object(pcfiles, "move_new", side_effect=OSError(errno.EXDEV, "x")):
            with self.assertRaisesRegex(pcfiles.FileError, "another disk"): self.f.untrash([i])
        self.assertTrue(os.path.exists(i)); self.assertFalse(self.f.trashing.locked())


class MoveTest(Base):
    def setUp(self):
        super().setUp(); self.src = self.home / "album"; (self.src / "sub").mkdir(parents=True); (self.home / "to").mkdir()
        for i in range(5): (self.src / "sub" / f"{i}.bin").write_bytes(os.urandom(5000))
        self.before = {p.name: p.read_bytes() for p in (self.src / "sub").iterdir()}
        real = pcfiles.move_new

        def other_disk(a, b):
            if pcfiles.PART not in a: raise OSError(errno.EXDEV, "other disk")
            real(a, b)
        p = mock.patch.object(pcfiles, "move_new", other_disk); p.start(); self.addCleanup(p.stop)

    def content(self, d): return {p.name: p.read_bytes() for p in (d / "sub").iterdir()}

    def test_original_is_removed_only_after_the_disk_is_flushed(self):
        seen = []

        def sync(fd): seen.append((self.content(self.src) == self.before, (self.home / "to/album").exists()))
        with mock.patch.object(pcfiles, "sync_disk", sync): j = self.wait(self.f.transfer("move", [str(self.src)], str(self.home / "to")))
        self.assertEqual((j.state, seen), ("ok", [(True, True)]))
        self.assertFalse(self.src.exists()); self.assertEqual(self.content(self.home / "to/album"), self.before)

    def test_failed_flush_keeps_the_original(self):
        with mock.patch.object(pcfiles, "sync_disk", side_effect=OSError(errno.EIO, "io")): j = self.wait(self.f.transfer("move", [str(self.src)], str(self.home / "to")))
        self.assertEqual(j.state, "err"); self.assertEqual(self.content(self.src), self.before)

    def test_real_flush_and_no_leaked_descriptor(self):
        n = len(os.listdir("/proc/self/fd")); j = self.wait(self.f.transfer("move", [str(self.src)], str(self.home / "to")))
        self.assertEqual((j.state, j.error), ("ok", "")); self.assertLessEqual(len(os.listdir("/proc/self/fd")), n)

    def test_copy_inside_home_does_not_flush(self):
        with mock.patch.object(pcfiles, "sync_disk") as m: j = self.wait(self.f.transfer("copy", [str(self.src)], str(self.home / "to")))
        self.assertEqual((j.state, m.call_count), ("ok", 0)); self.assertEqual(self.content(self.src), self.before)


class RealDiskTest(Base):
    def test_move_between_two_real_disks(self):
        d = tempfile.TemporaryDirectory(dir=ROOT); self.addCleanup(d.cleanup); to = Path(os.path.realpath(d.name))
        if os.stat(to).st_dev == os.stat(self.home).st_dev: self.skipTest("needs two disks")
        src = self.home / "album"; src.mkdir(); (src / "a.bin").write_bytes(b"x" * 100000); (src / "link").symlink_to("a.bin")
        with mock.patch.object(pcfiles.Files, "roots", lambda s: [s.home, str(to)]): j = self.wait(self.f.transfer("move", [str(src)], str(to)))
        self.assertEqual((j.state, j.error), ("ok", "")); self.assertFalse(src.exists())
        self.assertEqual((os.listdir(to), (to / "album/a.bin").stat().st_size, os.readlink(to / "album/link")), (["album"], 100000, "a.bin"))


class SweepTest(Base):
    def test_one_unreachable_leftover_does_not_block_the_rest(self):
        out = self.top / "outside"; out.mkdir(); a = out / ".tvcast-aaa"; b = self.home / ".tvcast-bbb"
        for p in (a, b): p.write_text("x")
        n = self.top / "cache"; n.mkdir(exist_ok=True); (n / "partials.json").write_text(json.dumps([str(a), str(b)]))
        self.f.sweep(); self.assertFalse(b.exists()); self.assertTrue(a.exists())


class ThumbTest(Base):
    def setUp(self):
        super().setUp(); self.v = self.home / "a.mp4"; self.v.write_bytes(b"x" * 100); os.utime(self.v, (1, 1)); self.runs = 0

    def ask(self, result):
        def run(cmd, **k):
            self.runs += 1
            if isinstance(result, Exception): raise result
            if result == 0: Path(cmd[cmd.index("-o") + 1]).write_bytes(b"jpeg")
            return subprocess.CompletedProcess(cmd, result)
        with mock.patch.object(pcfiles.subprocess, "run", run): return self.f.thumb(str(self.v))

    def test_missing_program_is_tried_again_after_it_is_installed(self):
        self.assertIsNone(self.ask(127)); self.assertEqual(self.ask(0), b"jpeg")

    def test_timeout_waits_an_hour_and_then_tries_again(self):
        for r in (subprocess.TimeoutExpired("x", 20), -9):
            with self.subTest(r):
                self.f = self.make(); shutil.rmtree(self.top / "cache", ignore_errors=True); self.runs = 0
                self.assertIsNone(self.ask(r)); self.assertIsNone(self.ask(0)); self.assertEqual(self.runs, 1)
                now = time.time()
                with mock.patch.object(pcfiles.time, "time", lambda: now + 3700): self.assertEqual(self.ask(0), b"jpeg")

    def test_drive_pulled_out_is_not_remembered(self):
        real = subprocess.CompletedProcess([], 1); keep = self.top / "keep"

        def run(cmd, **k): os.rename(self.v, keep); return real
        with mock.patch.object(pcfiles.subprocess, "run", run): self.assertIsNone(self.f.thumb(str(self.v)))
        os.rename(keep, self.v); self.assertEqual(self.ask(0), b"jpeg")

    def test_refused_file_is_not_tried_again(self):
        self.assertIsNone(self.ask(1)); self.assertIsNone(self.ask(0)); self.assertEqual(self.runs, 1)


class FullDiskTest(Base):
    def test_photo_that_could_not_be_saved_is_tried_again(self):
        from PyQt6.QtGui import QImage
        p = self.home / "a.png"; QImage(8, 8, QImage.Format.Format_RGB32).save(str(p)); os.utime(p, (1, 1))
        with mock.patch.object(QImage, "save", lambda *a: False): self.assertIsNone(self.f.thumb(str(p)))
        self.assertTrue(self.f.thumb(str(p)))


class BatchTest(Base):
    def test_many_items_read_the_disks_and_folders_once(self):
        ps = [self.home / f"{i}.txt" for i in range(30)]; [p.write_text("x") for p in ps]; (self.home / "to").mkdir(); n = {"drives": 0, "places": 0}

        def count(k, real):
            def f(s): n[k] += 1; return real(s)
            return f
        with mock.patch.object(pcfiles.Files, "drives", count("drives", pcfiles.Files.drives)), mock.patch.object(pcfiles.Files, "places", count("places", pcfiles.Files.places)):
            j = self.wait(self.f.transfer("move", [str(p) for p in ps], str(self.home / "to")))
        self.assertEqual((j.state, len(os.listdir(self.home / "to")), n["places"]), ("ok", 30, 1)); self.assertLess(n["drives"], 5)

    def test_batch_keeps_every_refusal(self):
        ok = self.home / "ok.txt"; ok.write_text("x"); out = self.top / "out"; out.mkdir(); (out / "a").write_text("x"); (self.home / "link").symlink_to(out)
        (self.home / ".hid").mkdir(); (self.home / ".hid/a").write_text("x"); (self.home / "Videos").mkdir(); (self.home / ".config").mkdir()
        (self.home / ".config/user-dirs.dirs").write_text('XDG_VIDEOS_DIR="$HOME/Videos"\n'); disk = self.home / "disk"; (disk / "in").mkdir(parents=True)
        with mock.patch.object(pcfiles.Files, "roots", lambda s: [s.home, str(disk / "in")]):
            for bad, why in ((out / "a", "not available to the phone"), (self.home / "link/a", "not available to the phone"), (self.home / ".hid/a", "Hidden"), (self.home / ".hid", "Hidden"), (self.home, "not available to the phone"), (self.home / "Videos", "system folder"), (disk, "disk mounted"), (disk / "in", "system folder"), (self.home / "gone", "no longer exists")):
                with self.subTest(bad), self.assertRaisesRegex(pcfiles.FileError, why): self.f.entries([str(ok), str(bad)])
        self.assertTrue(ok.exists())

    def test_unplugged_drive_stops_counting_on_the_next_request(self):
        d = self.top / "usb"; d.mkdir(); (d / "a").write_text("x"); r = [str(self.home), str(d)]
        with mock.patch.object(pcfiles.Files, "roots", lambda s: list(r)):
            self.assertEqual(self.f.entries([str(d / "a")]), [str(d / "a")]); r.pop()
            with self.assertRaises(pcfiles.FileError): self.f.entries([str(d / "a")])


if __name__ == "__main__": unittest.main()
