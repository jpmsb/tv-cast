"""Computer control: comes back after a failure, but never insists after a refusal."""
import os; os.environ["TVCAST_LANG"] = "en"; os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")      # the tests compare English texts
import json, subprocess, sys, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import pcremote


class HelperTest(unittest.TestCase):
    def run_with(self, line, allowed=True):
        n = []; real = subprocess.Popen

        def popen(cmd, **k): n.append(1); return real(["sh", "-c", f"echo '{line}'" if len(n) < 2 else "echo @@ready; exec sleep 9"], **k)
        c = pcremote.PcControl(); self.addCleanup(c.stop)
        with mock.patch.object(c, "RETRY", (.1, .1, .1)), mock.patch.object(c, "allowed", lambda: allowed), mock.patch("subprocess.Popen", popen): c.start(); time.sleep(.6)
        return len(n), c.ready, c.error

    def test_comes_back_after_a_failure(self): self.assertEqual(self.run_with("@@error portal"), (2, True, ""))
    def test_refusal_is_final(self): self.assertEqual(self.run_with("@@refused no"), (1, False, "no"))
    def test_does_not_ask_without_a_saved_permission(self): self.assertEqual(self.run_with("@@error portal", False)[0], 1)


WORLD = """var calls = [], reply = "", TV = {name: "HDMI-A-1", geometry: {x: 0, y: 0, width: 1423, height: 800}}, NB = {name: "eDP-1", geometry: {x: 1423, y: 32, width: 1366, height: 768}};
var wins = ["brought", "opened"].map(i => ({internalId: i, resourceClass: i, normalWindow: true, output: TV, frameGeometry: {x: 0, y: 0, width: 900, height: 600}, setMaximize: () => {}}));
var KWin = {}, callDBus = (...a) => { reply = a[a.length - 1]; }, workspace = {screens: [TV, NB], cursorPos: {x: 5, y: 5}, windowList: () => wins, stackingOrder: wins, clientArea: () => ({width: 1, height: 1}), sendClientToScreen: (w, s) => { w.output = s; }};"""


class WindowsTest(unittest.TestCase):
    def leave(self, both, **k):
        from PyQt6.QtQml import QJSEngine
        from PyQt6.QtWidgets import QApplication
        type(self).app = QApplication.instance() or QApplication([]); e = QJSEngine(); self.assertFalse(e.evaluate(WORLD + ("" if both else "workspace.screens = [TV];")).isError()); a = {"op": "leave", "tv": "HDMI-A-1", "n": 1, "olds": [{"id": "brought", "scr": "eDP-1", "max": False, "min": False, "g": [1500, 50, 900, 600]}], **k}
        r = e.evaluate("(() => {" + pcremote.KWIN.replace("@TO@", "x").replace("@A@", json.dumps(a)) + "})()"); self.assertFalse(r.isError(), r.toString()); return json.loads(e.evaluate("reply").toString()), e.evaluate("wins.map(w => w.output.name).join()").toString()

    def test_windows_leave_the_tv(self):
        self.assertEqual(self.leave(True)[1], "eDP-1,HDMI-A-1"); self.assertEqual(self.leave(True, all=True)[1], "eDP-1,eDP-1"); r, where = self.leave(False, all=True); self.assertIsNone(r["nb"]); self.assertEqual(where, "HDMI-A-1,HDMI-A-1")


class ComboTest(unittest.TestCase):
    def key(self, name, *mods): return pcremote.parse({"do": "key", "name": name, "mods": list(mods)})["key"]

    def test_modifiers_come_first_in_a_fixed_order(self):
        self.assertEqual(self.key("c", "ctrl"), [0xffe3, ord("c")]); self.assertEqual(self.key("escape", "shift", "ctrl"), [0xffe3, 0xffe1, 0xff1b]); self.assertEqual(self.key("C", "ctrl"), [0xffe3, ord("c")])

    def test_shift_alone_gives_the_capital_letter(self):
        self.assertEqual([self.key(c, "shift") for c in "ãÃa"], [[0xc3], [0xc3], [ord("A")]]); self.assertEqual(self.key("1", "shift"), [0xffe1, ord("1")]); self.assertEqual(self.key("a", "ctrl", "shift"), [0xffe3, 0xffe1, ord("a")])

    def test_function_keys(self): self.assertEqual([self.key(f"f{n}")[0] for n in (1, 4, 11, 12)], [0xffbe, 0xffc1, 0xffc8, 0xffc9])

    def test_old_requests_still_work(self): self.assertEqual(pcremote.parse({"do": "key", "name": "copy"})["key"], [0xffe3, ord("c")]); self.assertEqual(self.key("redo"), [0xffe3, 0xffe1, ord("z")])

    def test_page_size(self): self.assertEqual([self.key(n) for n in ("zoomin", "zoomout", "zoomreset")], [[0xffe3, ord(c)] for c in "=-0"])

    def test_page_size_never_edits_a_document(self):
        c = pcremote.PcControl(); c.ready = True; sent = []; c._write = sent.append; app = ["libreoffice-writer"]; asked = []; c.screen = lambda op: asked.append(op) or {"ok": True, "wins": [{"app": app[0], "on": True}]}; do = lambda n: c.handle({"do": "key", "name": n})["ok"]
        self.assertEqual([do(n) for n in ("zoomin", "zoomout", "zoomreset")], [True, True, False]); self.assertEqual(sent, [{"zoom": -1}, {"zoom": 1}]); self.assertEqual(len(asked), 1)
        app[0] = "firefox"; c.off_t = -9; sent.clear(); self.assertTrue(do("zoomout") and do("zoomreset")); self.assertEqual(sent, [{"key": [0xffe3, ord("-")]}, {"key": [0xffe3, ord("0")]}])

    def test_what_is_refused(self):
        for name, mods in (("cc", []), ("", ["ctrl"]), (None, []), ("c", ["hyper"]), ("c", "ctrl"), ("c", [["ctrl"]]), ("copy", ["alt"]), ("\x07", ["ctrl"]), ("f3", ["alt", "ctrl"])):
            with self.assertRaises(ValueError, msg=(name, mods)): pcremote.parse({"do": "key", "name": name, "mods": mods})
        self.assertTrue(self.key("f4", "alt"))


class OpenTest(unittest.TestCase):
    """Opening programs: only what the menu lists, on the screen in use."""
    def setUp(self):
        self.c = c = pcremote.PcControl(); self.ran = []; self.asked = []; self.wins = [{"id": "{11111111-a}", "app": "firefox"}]; self.after = []
        c.apps = mock.Mock(get=lambda i: {"firefox.desktop": {"id": "firefox.desktop", "wm": ""}, "odd.desktop": {"id": "odd.desktop", "wm": ""}, "code.desktop": {"id": "code.desktop", "wm": "Code"}}.get(i))
        def run(cmd, **k): self.ran.append(cmd); self.wins = self.wins + self.after; return mock.Mock(stdout="firefox.desktop")
        def screen(op, **k): self.asked.append((op, k.get("id"))); return {"ok": True, "wins": self.wins}
        c.screen = screen; c.tv_out = lambda: "HDMI-A-1"; p = mock.patch.object(pcremote.subprocess, "run", run); p.start(); self.addCleanup(p.stop)

    def app(self, i): return self.c.handle({"do": "open", "what": "app", "id": i})

    def test_open_program_comes_to_the_front(self): self.assertTrue(self.app("firefox.desktop")["ok"]); self.assertEqual((self.ran, self.asked[-1]), ([], ("bring", "{11111111-a}")))

    def test_stays_on_the_computer_when_the_tv_shows_something_else(self): self.c.tv_on = lambda: False; self.app("firefox.desktop"); self.assertEqual(self.asked[-1][0], "show")

    def test_new_program_by_its_window_class(self):
        self.after = [{"id": "n", "app": "Code"}]; self.assertTrue(self.app("code.desktop")["ok"]); self.assertEqual(self.ran, [["kstart", "--application", "code"]]); self.assertEqual(self.asked[-1], ("bring", "n"))

    def test_program_whose_window_has_another_name(self): self.after = [{"id": "n", "app": "java"}]; self.assertTrue(self.app("odd.desktop")["ok"]); self.assertEqual(self.asked[-1], ("bring", "n"))

    def test_what_is_not_in_the_menu_is_refused(self):
        for i in ("rm -rf", "../x.desktop", None, ["firefox.desktop"][0] + ";", ""): self.assertFalse(self.app(i)["ok"])
        self.assertFalse(self.c.handle({"do": "open", "what": "web"})["ok"]); self.assertEqual((self.ran, self.asked), ([], []))


class ProgramsTest(unittest.TestCase):
    def test_reads_again_only_after_a_change(self):
        import json, pcapps
        n = []; out = [{"id": "a.desktop", "name": "A", "find": "", "wm": "", "icon": ""}]; mark = [1]; p = pcapps.Programs(); p._mark = lambda: list(mark)
        with mock.patch.object(pcapps.subprocess, "run", lambda *a, **k: n.append(1) or mock.Mock(stdout=json.dumps(out))): p.all(); p.all(); self.assertEqual(len(n), 1); mark.append(2); self.assertEqual(p.get("a.desktop")["name"], "A"); self.assertEqual(len(n), 2); self.assertIsNone(p.get({}))


if __name__ == "__main__": unittest.main()
