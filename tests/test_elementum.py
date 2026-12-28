"""Improvements for Elementum: all or nothing, and undoing gives back the original files. The add-ons here are stand-ins made from the differences."""
import os; os.environ["TVCAST_LANG"] = "en"
import sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import elempatch as ep

MAIN = ep.IDS[0]; NAV = "resources/site-packages/elementum/navigation.py"; NEW = "resources/site-packages/elementum/countries_ptbr.py"


def fake(files):
    """The original lines the differences know, each on its own line number."""
    out = {}
    for path, new, hunks in files:
        if new: continue
        lines = []
        for n, _, a, _ in hunks: lines += [b"# %d" % i for i in range(len(lines), n - 1)] + a
        out[path] = b"\n".join(lines) + b"\n"
    return out


class ElementumTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); t = Path(d.name); self.kodi = t / "kodi"; ep.seen.clear()
        for k, v in (("KODI", self.kodi), ("KEPT", t / "kept")): p = mock.patch.object(ep, k, v); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(ep, "compile", lambda *a, **k: None, create=True); p.start(); self.addCleanup(p.stop)       # the stand-ins are not whole programs
        self.root = self.kodi / "addons" / MAIN

    def install(self, *ids):
        for i in ids or ep.IDS:
            r = self.kodi / "addons" / i
            for path, data in {**fake(ep.parse(ep.ours(i).read_bytes())), "addon.xml": b"<addon/>"}.items(): (r / path).parent.mkdir(parents=True, exist_ok=True); (r / path).write_bytes(data)

    def files(self): return {str(p.relative_to(self.kodi)): p.read_bytes() for p in self.kodi.rglob("*") if p.is_file()}
    def state(self): return (ep.status() or {}).get("state")

    def test_not_installed(self): self.assertIsNone(ep.status()); self.assertRaises(OSError, ep.run, "apply")

    def test_apply_and_undo(self):
        self.install(); before = self.files(); os.chmod(self.root / NAV, 0o755); self.assertEqual((self.state(), ep.status()["can"]), ("off", ["apply"])); ep.run("apply")
        self.assertEqual((self.state(), ep.status()["can"]), ("on", ["undo"])); self.assertIn(b"show_country(item)", (self.root / NAV).read_bytes()); self.assertTrue((self.root / NEW).is_file())
        self.assertEqual((self.root / NAV).stat().st_mode & 0o777, 0o755); ep.run("apply"); self.assertEqual(self.state(), "on"); ep.run("undo"); self.assertEqual(self.files(), before); self.assertEqual(self.state(), "off"); ep.run("undo"); self.assertEqual(self.files(), before)

    def test_the_question_counts_the_seconds(self):
        f = next(f for f in ep.parse(ep.ours(MAIN).read_bytes()) if f[0].endswith("/rpc.py")); lines = [t.decode() for h in f[2] for t in h[3]]; i = next(n for n, t in enumerate(lines) if "def _count_down" in t); body = []
        for t in lines[i:]:
            if body and t.strip() and not t.startswith("        "): break
            body.append(t[4:])
        now = [0.0]; gui = mock.Mock(); g = {"time": mock.Mock(time=lambda: now[0]), "xbmcgui": gui}; exec("\n".join(body), g)
        def wait(s): now[0] += s; return now[0] > 3.5
        g["_count_down"](None, 3, mock.Mock(wait=wait)); self.assertEqual([c.args for c in gui.Window.return_value.setProperty.call_args_list], [("elementum.seconds", "2"), ("elementum.seconds", "1")]); self.assertNotIn("getControl", "\n".join(lines))

    def test_only_one_of_the_addons(self): self.install(ep.IDS[1]); ep.run("apply"); self.assertEqual(self.state(), "on"); self.assertFalse(self.root.exists())

    def test_an_update_that_moves_the_lines(self):
        self.install(); p = self.root / NAV; p.write_bytes(b"# new\n# lines\n" + p.read_bytes()); before = self.files(); self.assertEqual(self.state(), "off"); ep.run("apply"); self.assertEqual(self.state(), "on"); ep.run("undo"); self.assertEqual(self.files(), before)

    def test_an_update_that_changes_the_code_is_left_alone(self):
        self.install(MAIN); p = self.root / NAV; p.write_bytes(p.read_bytes().replace(b"from elementum.osarch import PLATFORM", b"from elementum.osarch import OTHER")); before = self.files()
        self.assertEqual((self.state(), ep.status()["can"]), ("other", [])); self.assertRaises(OSError, ep.run, "apply"); self.assertEqual(self.files(), before)

    def test_an_update_removes_the_improvements(self): self.install(); ep.run("apply"); (self.root / NEW).unlink(); self.install(); self.assertEqual(self.state(), "off"); ep.run("apply"); self.assertEqual(self.state(), "on")

    def test_one_addon_that_does_not_accept(self):
        self.install(); before = self.files(); ep.run("apply"); self.install(MAIN); (self.root / NEW).unlink(); p = self.root / NAV; p.write_bytes(p.read_bytes().replace(b"import PLATFORM", b"import OTHER"))
        self.assertEqual((self.state(), ep.status()["can"]), ("other", ["undo"])); now = self.files(); self.assertRaises(OSError, ep.run, "apply"); self.assertEqual(self.files(), now); ep.run("undo"); self.assertEqual({**self.files(), str(p.relative_to(self.kodi)): 0}, {**before, str(p.relative_to(self.kodi)): 0})

    def test_ambiguous_place(self): h = [(9, 9, [b"a"], [b"b"])]; self.assertIsNone(ep.change(b"a\nx\na\n", h)); self.assertEqual(ep.change(b"x\na\n", h), b"x\nb\n")

    def newer(self, edit):
        d = Path(self.kodi.parent) / "patches"; d.mkdir()
        for p in ep.PATCHES.glob("*.patch"): (d / p.name).write_bytes(edit(p.read_bytes()))
        p = mock.patch.object(ep, "PATCHES", d); p.start(); self.addCleanup(p.stop)

    def test_changed_by_a_new_version_of_tv_cast(self):
        self.install(); before = self.files(); ep.run("apply"); self.newer(lambda b: b.replace(b"+        show_country(item)", b"+        show_country( item )")); self.assertEqual((self.state(), ep.status()["can"]), ("old", ["apply", "undo"]))
        ep.run("apply"); self.assertEqual(self.state(), "on"); self.assertIn(b"show_country( item )", (self.root / NAV).read_bytes()); ep.run("undo"); self.assertEqual(self.files(), before)

    def test_a_change_that_a_new_version_dropped_is_undone_too(self):
        cut = lambda b: b[:b.index(b"--- a/resources/site-packages/elementum/settings_file.py")] if b"settings_file.py" in b else b
        self.install(); before = self.files(); ep.run("apply"); self.newer(cut); self.assertEqual(self.state(), "old"); ep.run("undo"); self.assertEqual((self.files(), self.state()), (before, "off"))
        with mock.patch.object(ep, "PATCHES", ep.Path(ep.__file__).parent.parent / "elementum" / "patches"): ep.run("apply")
        self.assertEqual(self.state(), "old"); ep.run("apply"); self.assertEqual(self.state(), "on"); ep.run("undo"); self.assertEqual(self.files(), before)

    def test_interruption_at_any_point_can_be_completed_or_undone(self):
        class Dead(BaseException): pass
        real = os.replace
        for what in ("apply", "undo", "update"):
            for stop in range(1, 9):
                for then in ("apply", "undo"):
                    with self.subTest(what, stop=stop, then=then):
                        self.doCleanups(); self.setUp(); self.install(); before = self.files(); n = []
                        if what != "apply": ep.run("apply")
                        if what == "update": self.newer(lambda b: b.replace(b"+        show_country(item)", b"+        show_country( item )").replace(b"(TV Cast)", b"(TV Cast 2)"))
                        def die(a, b):
                            n.append(b)
                            if len(n) == stop: raise Dead
                            real(a, b)
                        with mock.patch.object(ep.os, "replace", die), mock.patch.object(ep.Path, "unlink"):
                            try: ep.run("undo" if what == "undo" else "apply")
                            except Dead: pass
                        self.assertNotEqual(self.state(), "other"); ep.run(then); self.assertEqual(self.state(), "on" if then == "apply" else "off"); ep.run("undo"); left = self.files(); self.assertEqual({k: v for k, v in left.items() if ".tvcast-" not in k}, before)

    def test_failure_at_any_point_changes_nothing(self):
        self.install(); before = self.files(); real = os.replace
        for stop in range(1, 8):
            n = []
            def fail(a, b):
                n.append(b)
                if len(n) == stop: raise OSError("full")
                real(a, b)
            with self.subTest(stop), mock.patch.object(ep.os, "replace", fail): self.assertRaises(OSError, ep.run, "apply")
            self.assertEqual(self.files(), before); self.assertEqual(list(ep.KEPT.iterdir()), []); self.assertEqual(self.state(), "off")

    @unittest.skipUnless(os.getuid(), "root writes anywhere")
    def test_a_protected_folder(self):
        self.install(); before = self.files(); d = self.kodi / "addons" / ep.IDS[1] / "resources/language/resource.language.pt_br"; d.chmod(0o500); self.addCleanup(d.chmod, 0o700); self.assertRaises(OSError, ep.run, "apply"); self.assertEqual(self.files(), before); self.assertEqual(self.state(), "off")
        self.root.chmod(0); self.addCleanup(self.root.chmod, 0o700); self.assertEqual(self.state(), "other")

    def test_broken_python_is_never_written(self):
        self.install(MAIN); before = self.files()
        with mock.patch.object(ep, "compile", mock.Mock(side_effect=SyntaxError), create=True): self.assertEqual(self.state(), "other"); self.assertRaises(OSError, ep.run, "apply")
        self.assertEqual(self.files(), before)

    def test_paths_stay_inside_the_addon(self):
        for p in (b"../x", b"/etc/x"): self.assertRaises(ValueError, ep.parse, b"--- a/x\n+++ b/" + p + b"\n@@ -1 +1 @@\n-a\n+b\n")

    def test_language_of_kodi(self):
        self.install(); self.assertFalse(ep.status()["pt"]); f = self.kodi / "userdata" / "guisettings.xml"; f.parent.mkdir(); f.write_text('<setting id="locale.language">resource.language.pt_br</setting>'); self.assertTrue(ep.status()["pt"])


if __name__ == "__main__": unittest.main()
