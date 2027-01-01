"""Installer: works only inside the folder of the user, keeps what is not its own and never leaves half a copy."""
import os; os.environ["TVCAST_LANG"] = "en"
import argparse, contextlib, io, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import elempatch, installer as ins, tvcast


class RunningTest(unittest.TestCase):
    def test_only_the_app_itself_counts(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ins, "TARGET", Path(d)):
            f = Path(d) / "app/tvcast_qt.py"; f.parent.mkdir(); f.write_text("import time; print(1, flush=True); time.sleep(30)"); other = Path(d) / "dev"; other.mkdir(); (other / f.name).write_text(f.read_text())
            ps = [subprocess.Popen(c, cwd=w, stdout=subprocess.PIPE) for c, w in (([sys.executable, str(f), "--background"], "/"), ([sys.executable, "-B", f.name], f.parent), (["tail", "-f", str(f)], "/"), ([sys.executable, str(other / f.name)], "/"))]
            try:
                for p in ps: p.stdout.read(1)
                self.assertEqual({p for p, _ in ins.running()}, {ps[0].pid, ps[1].pid}); self.assertIn(ps[3].pid, {p for p, _ in ins.running(False)}); self.assertTrue(ins.stop()); self.assertIsNone(ps[2].poll()); self.assertIsNone(ps[3].poll())
            finally:
                for p in ps: p.kill(); p.wait(); p.stdout.close()


class RunsTest(unittest.TestCase):
    def test_other_processor_and_missing_library(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x"; f.write_bytes(Path("/bin/true").read_bytes()); f.chmod(0o755); self.assertTrue(ins.runs(f))
            b = bytearray(f.read_bytes()); b[18:20] = b"\x00\x99"; f.write_bytes(b); self.assertFalse(ins.runs(f)); f.write_bytes(Path("/bin/true").read_bytes().replace(b"libc.so.6", b"libq.so.6")); self.assertFalse(ins.runs(f))


class InstallerTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); self.home = h = Path(d.name); self.src = h / "download"; self.target = h / ".local/share/tvcast"; self.built = []; self.answers = {}
        for f in ("app/tvcast_qt.py", "app/installer.py", "web/index.html", "kodi/a.py", "kodi/addon.xml", "kodi/__pycache__/a.pyc", *(f"{p}/{n}" for p, v in ins.PARTS.items() for n in v[1])): (self.src / f).parent.mkdir(parents=True, exist_ok=True); (self.src / f).write_text("1")
        for o, k, v in ((ins, "SRC", self.src), (ins, "TARGET", self.target), (ins, "NEW", self.target.with_name(".tvcast-new")), (ins, "OLD", self.target.with_name(".tvcast-old")), (ins, "elsewhere", lambda: False), (ins, "COMMAND", h / ".local/bin/tvcast"), (ins, "CONFIG", [h / ".config/tvcast.json"]), (tvcast, "CFG", h / ".config/tvcast.json"), (elempatch, "KODI", h / ".kodi"), (ins, "check", lambda: []), (ins, "firewall", lambda: None), (ins, "runs", lambda f: True), (ins, "running", lambda installed=True: []),
                        (ins, "command", lambda *n: "uxplay" not in n), (ins, "ask", lambda text, default, auto=False: next((v for k, v in self.answers.items() if k in text), default)), (ins.Path, "home", lambda: h), (ins.subprocess, "run", self.build), (ins.subprocess, "Popen", mock.Mock()), (ins.kodilink, "SRC", self.src / "kodi")):
            p = mock.patch.object(o, k, v); p.start(); self.addCleanup(p.stop)
        self.args = argparse.Namespace(yes=True, check=False)

    def build(self, cmd, **k): part = Path(cmd[1]).parent; self.built.append(part.name); (part / ins.PARTS[part.name][0]).write_text("binary"); return mock.Mock(returncode=0)

    def go(self, f=None):
        with contextlib.redirect_stdout(io.StringIO()) as out: r = (f or ins.install)(self.args)
        self.out = out.getvalue(); return r

    def files(self): return {str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file() and self.src not in p.parents}

    def test_install_and_remove_leave_nothing_behind(self):
        self.assertEqual(self.go(), 0); f = self.files(); self.assertLessEqual({".local/share/tvcast/app/tvcast_qt.py", ".local/share/applications/local.tvcast.desktop", ".config/autostart/local.tvcast.desktop", ".local/bin/tvcast", ".kodi/addons/service.tvcast/a.py"}, f); self.assertFalse([x for x in f if "__pycache__" in x])
        self.assertEqual(self.built, ["rtc"]); self.assertIn(str(self.target), (self.home / ".local/bin/tvcast").read_text()); self.assertIn(str(self.target), (self.home / ".config/autostart/local.tvcast.desktop").read_text())
        self.assertEqual(self.go(ins.uninstall), 0); self.assertEqual({x for x in self.files() if "tvcast.lock" not in x}, {".config/tvcast.json"}); self.go(); self.answers = {"Delete the settings": True}; self.go(ins.uninstall); self.assertFalse((self.home / ".config/tvcast.json").exists())

    def test_update_keeps_the_built_parts_while_the_sources_are_the_same(self):
        self.go(); (self.src / "app/new.py").write_text("2"); (self.src / "kodi/a.py").unlink(); (self.src / "kodi/b.py").write_text("3"); self.go(); self.assertEqual(self.built, ["rtc"]); self.assertTrue((self.target / "app/new.py").exists()); self.assertFalse((self.target / "kodi/a.py").exists())
        (self.src / "rtc/main.go").write_text("2"); self.go(); self.assertEqual(self.built, ["rtc", "rtc"])

    def test_choices_are_kept(self):
        tvcast.save_cfg(gui={"autostart": False, "x": 1}); self.go(); self.assertEqual(tvcast.load_cfg()["gui"], {"autostart": False, "x": 1, "files": False}); self.assertFalse((self.home / ".config/autostart/local.tvcast.desktop").exists())

    def test_files_are_asked_once_and_start_off(self):
        saved = lambda: tvcast.load_cfg()["gui"]["files"]; self.go(); self.assertIs(saved(), False); self.answers = {"files of this computer": True}; self.go(); self.assertIs(saved(), False)
        tvcast.CFG.unlink(); self.go(); self.assertIs(saved(), True); self.answers = {}; self.go(); self.assertIs(saved(), True)

    def test_never_takes_the_place_of_something_else(self):
        self.target.mkdir(parents=True); (self.target / "mine").write_text("x"); self.assertRaises(OSError, self.go); self.assertEqual((self.target / "mine").read_text(), "x"); self.assertEqual(self.go(ins.uninstall), 1); self.assertTrue((self.target / "mine").exists())
        (self.target / "mine").unlink(); self.target.rmdir(); c = self.home / ".local/bin/tvcast"; c.parent.mkdir(parents=True); c.write_text("other"); self.go(); self.assertEqual(c.read_text(), "other"); self.go(ins.uninstall); self.assertEqual(c.read_text(), "other")

    def test_interruption_keeps_a_whole_copy(self):
        self.go(); (self.src / "app/tvcast_qt.py").write_text("2")
        with mock.patch.object(ins, "reuse", side_effect=KeyboardInterrupt): self.assertRaises(KeyboardInterrupt, self.go)
        self.assertEqual((self.target / "app/tvcast_qt.py").read_text(), "1"); self.target.rename(ins.OLD); self.go(); self.assertEqual((self.target / "app/tvcast_qt.py").read_text(), "2"); self.assertEqual([p.name for p in self.target.parent.iterdir() if "tvcast" in p.name], ["tvcast"])

    def test_a_part_that_does_not_build_does_not_stop_the_rest(self):
        with mock.patch.object(ins.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")): self.assertEqual(self.go(), 0)
        self.assertIn("could not be built", self.out)

    def test_app_that_does_not_close(self):
        self.go()
        with mock.patch.object(ins, "running", return_value=[(1, Path("x"))]), mock.patch.object(ins, "stop", return_value=False): self.assertEqual((self.go(), self.go(ins.uninstall)), (1, 1))
        self.assertTrue((self.target / "app/tvcast_qt.py").exists())

    def test_links_and_folders_of_the_user_are_left_alone(self):
        dev = self.home / "dev"; dev.mkdir(); (dev / "addon.xml").write_text("mine"); a = self.home / ".kodi/addons/service.tvcast"; a.parent.mkdir(parents=True); a.symlink_to(dev); c = self.home / ".local/bin/tvcast"; c.parent.mkdir(parents=True); c.symlink_to(self.home / "gone")
        self.assertEqual(self.go(), 0); self.assertEqual((dev / "addon.xml").read_text(), "mine"); self.assertFalse((self.home / "gone").exists()); self.assertEqual(self.go(ins.uninstall), 0); self.assertTrue(a.is_symlink() and c.is_symlink() and (dev / "addon.xml").exists())
        for d in (ins.OLD, ins.NEW): d.mkdir(); (d / "mine").write_text("x"); self.assertRaises(OSError, self.go); self.assertTrue((d / "mine").exists()); (d / "mine").unlink(); d.rmdir()
        self.target.symlink_to(dev); self.assertRaises(OSError, self.go); self.assertEqual(self.go(ins.uninstall), 1); self.assertTrue((dev / "addon.xml").exists())

    @unittest.skipUnless(os.getuid(), "root deletes anything")
    def test_removal_that_fails_can_be_repeated(self):
        self.go(); d = self.target / "web"; d.chmod(0o500); self.assertRaises(OSError, self.go, ins.uninstall); self.assertTrue((self.target / ins.MARK).exists()); d.chmod(0o700); self.assertEqual(self.go(ins.uninstall), 0); self.assertFalse(self.target.exists())

    def test_old_binary_in_the_download_is_not_trusted(self):
        b = self.src / "rtc/tvcast-rtc"; b.write_text("old"); os.utime(b, (1, 1)); self.go(); self.assertEqual(self.built, ["rtc"]); self.assertEqual((self.target / "rtc/tvcast-rtc").read_text(), "binary")

    def test_ready_programs_come_with_the_package_unless_they_do_not_run_here(self):
        for p, (name, *_) in ins.PARTS.items(): (self.src / p / name).write_text("ready"); (self.src / p / (name + ".sources")).write_text(ins.sources(self.src, p)); (self.src / p / f"LICENSE.{name}").write_text("L")
        self.go(); self.assertEqual(self.built, []); self.assertEqual({(self.target / p / v[0]).read_text() for p, v in ins.PARTS.items()}, {"ready"}); self.assertTrue((self.target / "airplay-rx/LICENSE.uxplay").exists())
        with mock.patch.object(ins, "runs", lambda f: "airplay-rx" not in str(f)): self.go()
        self.assertEqual(self.built, []); self.assertFalse((self.target / "airplay-rx/uxplay").exists()); self.assertTrue((self.target / "airplay/doubletake").exists())

    def test_update_takes_the_program_of_the_new_package(self):
        f = self.src / "rtc/tvcast-rtc"; f.write_text("first"); (self.src / "rtc/tvcast-rtc.sources").write_text(ins.sources(self.src, "rtc")); self.go(); f.write_text("rebuilt"); self.go(); self.assertEqual((self.target / "rtc/tvcast-rtc").read_text(), "rebuilt"); self.assertEqual(self.built, [])

    def test_check_never_asks_or_installs(self):
        self.args = argparse.Namespace(yes=False, check=True)
        with mock.patch.object(ins, "check", return_value=[("x", True, {})]), mock.patch.object(ins, "ask", side_effect=AssertionError): self.assertEqual(self.go(), 1)
        with mock.patch.object(ins, "ask", side_effect=AssertionError): self.assertEqual(self.go(), 0)
        self.assertEqual(self.files(), set())

    def test_failure_opens_the_app_again(self):
        self.go(); ins.subprocess.Popen.reset_mock()
        with mock.patch.object(ins, "running", return_value=[(1, Path("x"))]), mock.patch.object(ins, "stop", return_value=True), mock.patch.object(ins, "copy", side_effect=OSError("full")): self.assertRaises(OSError, self.go)
        ins.subprocess.Popen.assert_called_once()

    def test_entry_removed_by_the_user_stays_removed(self): self.go(); f = self.home / ".config/autostart/local.tvcast.desktop"; f.unlink(); self.go(); self.assertFalse(f.exists())

    def test_what_undoes_elementum_is_kept_while_it_is_needed(self):
        self.go(); k = self.home / ".config/tvcast-elementum"; k.mkdir(); self.answers = {"Delete the settings": True, "Undo the improvements": False}
        with mock.patch.object(ins, "CONFIG", [k]), mock.patch.object(elempatch, "KEPT", k), mock.patch.object(elempatch, "status", return_value={"state": "on", "can": ["undo"], "pt": True}): self.go(ins.uninstall)
        self.assertTrue(k.exists())

    def test_package_command_of_each_system(self):
        real = Path.read_text
        for ident, like, start in (("opensuse-tumbleweed", "opensuse suse", "sudo zypper install python3-PyQt6"), ("fedora", "", "sudo dnf install python3-pyqt6"), ("ubuntu", "debian", "sudo apt install python3-pyqt6"), ("arch", "", "sudo pacman -Syu --needed python-pyqt6"), ("other", "", "")):
            with mock.patch.object(ins.Path, "read_text", lambda s, *a, **k: f'ID="{ident}"\nID_LIKE="{like}"\n' if str(s) == "/etc/os-release" else real(s, *a, **k)):
                with mock.patch.object(ins, "python", return_value=True), mock.patch.object(ins, "typelib", return_value=True), mock.patch.object(ins, "element", return_value=True), mock.patch.object(ins, "ffmpeg", return_value=True): p = ins.needs()
                with mock.patch.object(ins, "pick", lambda names: names): self.assertTrue(ins.get([x[4] for x in p]).startswith(start), ident)

    def test_a_package_that_changed_name_does_not_spoil_the_command(self):
        apt = lambda out: mock.patch.object(ins.subprocess, "run", return_value=mock.Mock(stdout=out))
        with apt("Package: ffmpeg\n\nPackage: b\n"): self.assertEqual(ins.pick(["ffmpeg", "a|b", "c"]), ["ffmpeg", "b", "c"])
        with apt(""): self.assertEqual(ins.pick(["a|b"]), ["a"])
        with apt("Package: b\n"): self.assertEqual(ins.pick(["b", "x|y|"]), ["b"]); self.assertEqual(ins.pick(["x|b|"]), ["b"])
        with mock.patch.object(ins.subprocess, "run", side_effect=FileNotFoundError): self.assertEqual(ins.pick(["a|b"]), ["a"])

    def test_scripts(self):
        for f in ("install.sh", "uninstall.sh", "rtc/build.sh", "airplay/build.sh", "airplay-rx/build.sh"): self.assertTrue(os.access(ROOT / f, os.X_OK), f); self.assertEqual(os.system(f"sh -n '{ROOT / f}'"), 0)


class SoundLibraryTest(unittest.TestCase):
    def test_missing_sound_library_is_optional_and_told_apart_on_debian(self):
        for ident, told in (("debian", True), ("fedora", False)):
            with mock.patch.object(ins, "library", return_value=False), mock.patch.object(ins, "system", return_value=[ident]), mock.patch.object(ins, "pick", lambda names: [n.split("|")[0] for n in names if n[-1] != "|"]), mock.patch("builtins.print") as out: ins.check()
            text = "\n".join(str(c.args[0]) for c in out.call_args_list if c.args); self.assertIn("- fdk-aac: sound over AirPlay (missing, optional)", text); self.assertEqual("non-free" in text, told); self.assertNotIn("|", text)
        self.assertFalse(ins.library("libtvcast-missing.so.1")); self.assertTrue(ins.library("libc.so.6"))


class OfferTest(unittest.TestCase):
    """The commands for what is missing, which only run when the user agrees."""
    LACK = [("FFmpeg", True, dict.fromkeys(("suse", "fedora", "debian", "arch"), "ffmpeg")), ("Kodi", False, dict.fromkeys(("suse", "fedora", "debian", "arch"), "kodi"))]

    def setUp(self):
        self.ran, self.asked, self.answers, self.codes, self.repos, self.off, self.fixed = [], [], {}, {}, {}, {}, False
        for k, v in (("os_release", lambda: self.release), ("repository", lambda n, on=True: (self.repos if on else self.off).get(n, "")), ("image", lambda: self.fixed), ("command", lambda *n: "sudo" in n or self.reduced and "ffmpeg" in n), ("ask", self.ask), ("pick", lambda n: n)): p = mock.patch.object(ins, k, v); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(ins.subprocess, "Popen", lambda c: self.ran.append(" ".join(c)) or mock.Mock(wait=lambda: self.codes.get(" ".join(c[1:3]), self.codes.get(c[1], 0)))); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(ins.sys, "stdin", mock.Mock(isatty=lambda: True)); p.start(); self.addCleanup(p.stop); self.on("fedora", VERSION_ID="45")

    def on(self, ident, reduced=False, **k): self.release, self.reduced = {"ID": ident, **k}, reduced; self.ran.clear(); self.asked.clear()
    def ask(self, text, default, auto=False, eof=None): self.asked.append((text, default)); return next((v for k, v in self.answers.items() if k in text), default)

    def offer(self, *a):
        with contextlib.redirect_stdout(io.StringIO()): return ins.offer(self.LACK, *a)

    def test_nothing_runs_without_a_person_to_ask(self):
        self.answers = {"": True}; self.assertFalse(self.offer(True))
        with mock.patch.object(ins.sys, "stdin", mock.Mock(isatty=lambda: False)): self.assertFalse(self.offer())
        with mock.patch.object(ins, "command", lambda *n: False): self.assertFalse(self.offer())
        self.assertEqual((self.ran, self.asked), ([], []))

    def test_refusing_runs_nothing(self): self.answers = {"what is missing": False}; self.assertFalse(self.offer()); self.assertEqual(self.ran, [])

    def test_repository_of_others_needs_an_explicit_yes(self):
        self.assertFalse(self.offer()); self.assertEqual(self.ran, []); self.assertEqual(self.asked[-1][1], False); self.answers = {"repository": True}; self.assertTrue(self.offer())
        self.assertEqual(self.ran, ["sudo dnf install https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-45.noarch.rpm", "sudo dnf install --allowerasing ffmpeg kodi"])
        self.ran.clear(); self.codes = {"dnf": 1}; self.offer(); self.assertEqual(len(self.ran), 1); self.on("fedora-based", ID_LIKE="fedora"); self.assertFalse(self.offer()); self.assertEqual(self.ran, [])

    def test_repository_only_holds_back_what_comes_from_it(self):
        with mock.patch.object(self, "LACK", [("PyQt6", True, {"fedora": "pyqt"}), self.LACK[1]]):
            self.offer(); self.assertEqual(self.ran, ["sudo dnf install pyqt"]); self.on("fedora-based", ID_LIKE="fedora"); self.offer(); self.assertEqual(self.ran, ["sudo dnf install pyqt"])
            self.on("fedora", VERSION_ID="45"); self.answers = {"optional": False}; self.offer(); self.assertEqual(self.ran, ["sudo dnf install pyqt"]); self.assertNotIn("repository", " ".join(t for t, _ in self.asked))

    def test_repository_that_is_off_is_turned_on(self):
        self.answers = {"repository": True}; self.off = {"packman": "my packman", "rpmfusion-free": "rpmfusion-free"}; self.offer(); self.assertEqual(self.ran[0], "sudo dnf config-manager setopt rpmfusion-free.enabled=1")
        self.on("opensuse-leap", True, ID_LIKE="suse opensuse"); self.offer(); self.assertEqual(self.ran, ["sudo zypper modifyrepo --enable my packman", "sudo zypper dist-upgrade --from my packman --allow-vendor-change", "sudo zypper install ffmpeg kodi"])

    def test_system_that_comes_as_an_image_gets_no_commands(self): self.fixed = True; self.assertFalse(self.offer()); self.assertEqual((self.asked, ins.steps(self.LACK), ins.missing_repository(self.LACK)), ([], [], ""))

    def test_source_of_apt_that_fails_does_not_stop_the_rest(self): self.on("ubuntu", ID_LIKE="debian"); self.codes = {"apt update": 100}; self.offer(); self.assertEqual(self.ran, ["sudo apt update", "sudo apt install ffmpeg kodi"])

    def test_leaving_during_a_command_waits_for_it_and_ends(self):
        p = mock.Mock(wait=mock.Mock(side_effect=[KeyboardInterrupt, 0]))
        with mock.patch.object(ins.subprocess, "Popen", return_value=p), contextlib.redirect_stdout(io.StringIO()): self.assertRaises(KeyboardInterrupt, ins.run, "sudo x")
        self.assertEqual(p.wait.call_count, 2)

    def test_reduced_ffmpeg_is_replaced(self):
        self.repos = {"packman": "my packman"}; self.on("opensuse-tumbleweed", True, ID_LIKE="opensuse suse"); self.offer(); self.assertEqual(self.ran, ["sudo zypper dist-upgrade --from my packman --allow-vendor-change", "sudo zypper install ffmpeg kodi"])
        self.on("opensuse-tumbleweed", ID_LIKE="opensuse suse"); self.codes = {"zypper": 107}; self.offer(); self.assertEqual(self.ran, ["sudo zypper install ffmpeg kodi"])

    def test_optional_parts_can_be_left_out(self):
        self.on("debian"); self.answers = {"optional": False}; self.offer(); self.assertEqual(self.ran, ["sudo apt update", "sudo apt install ffmpeg"]); self.assertIn("Kodi", self.asked[-1][0])
        self.on("arch"); self.answers = {}; self.offer(); self.assertEqual(self.ran, ["sudo pacman -Syu --needed ffmpeg kodi"])
        with mock.patch.object(self, "LACK", self.LACK[1:]): self.assertFalse(self.offer())

    def test_install_starts_again_after_the_commands_and_asks_only_once(self):
        a = argparse.Namespace(yes=False, check=False)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(ins, "check", return_value=self.LACK), mock.patch.object(ins, "offer", return_value=True) as offer, mock.patch.object(ins.os, "execve", side_effect=SystemExit) as again:
            self.assertRaises(SystemExit, ins.install, a); self.assertEqual(again.call_args.args[2]["TVCAST_OFFERED"], "1"); self.answers = {"without what is missing": False}
            with mock.patch.dict(os.environ, TVCAST_OFFERED="1"): self.assertEqual(ins.install(a), 1); self.assertNotIn("TVCAST_OFFERED", os.environ)
        offer.assert_called_once()


class AskTest(unittest.TestCase):
    def test_end_of_the_input_is_not_a_yes_when_told_so(self):
        with mock.patch.object(ins.sys, "stdin", mock.Mock(isatty=lambda: True)), mock.patch("builtins.input", side_effect=EOFError), contextlib.redirect_stdout(io.StringIO()): self.assertIs(ins.ask("x", True), True); self.assertIs(ins.ask("x", True, eof=False), False)


class TypelibTest(unittest.TestCase):
    def test_empty_folder_of_gi_counts_as_missing(self):
        with mock.patch.dict(sys.modules, gi=type(sys)("gi")): self.assertFalse(ins.typelib(Gst="1.0"))


class RepositoryTest(unittest.TestCase):
    def test_only_one_that_is_on_counts(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.repo"; real = ins.Path
            with mock.patch.object(ins, "Path", lambda p: real(d) if "yum" in str(p) else real(d) / "none" if "zypp" in str(p) else real(p)):
                for text, want in (("[extra]\nenabled=1\nbaseurl=https://x/Packman/suse\n", "extra"), ("[packman]\nenabled=0\n", ""), ("[packman]\nname=%x\n", "packman"), ("[packman-debuginfo]\nenabled=1\n", ""), ("broken", ""), ("[other]\nenabled=1\n", "")): f.write_text(text); self.assertEqual(ins.repository("packman"), want, text)
                f.write_text("[packman]\nenabled=0\n"); self.assertEqual(ins.repository("packman", False), "packman"); f.write_text("[packman]\nenabled=On\n"); self.assertEqual((ins.repository("packman", False), ins.repository("packman")), ("", "packman"))


if __name__ == "__main__": unittest.main()
