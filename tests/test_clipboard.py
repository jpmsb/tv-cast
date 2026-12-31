"""Copied text between the phone and the computer."""
import os; os.environ["TVCAST_LANG"] = "en"; os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")      # the tests compare English texts
import sys, threading, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import pcclip, pcremote
from phone import Phone


class ClipboardTest(unittest.TestCase):
    def setUp(self):
        self.has = "old"; self.keys = []; self.selected = None; self.c = pcclip.Clipboard()
        def call(name, *a):
            if name == "setClipboardContents": self.has = a[0]
            return self.has
        self.c._call = call

    def press(self, name):
        self.keys.append((name, self.has))
        if name == "copy" and self.selected is not None: self.has = self.selected

    def test_the_text_is_there_before_the_key(self):
        self.c.paste("one\r\ntwo\0", self.press); self.assertEqual(self.keys, [("paste", "one\ntwo")])

    def test_what_cannot_be_pasted(self):
        for bad in ("", None, 5, "\0", "\ud800", "x" * (pcclip.MAX + 1)): self.assertRaises(ValueError, self.c.paste, bad, self.press)
        self.assertEqual((self.keys, self.has), ([], "old"))

    def test_the_selection_or_the_last_text(self):
        self.selected = "new"; self.assertEqual(self.c.copy(self.press), ("new", True)); self.selected = None; self.assertEqual(self.c.copy(self.press), ("new", False))

    def test_an_image_is_not_a_text(self): self.has = "▨ 1920x1080 32bpp"; self.assertEqual(self.c.read(), "")

    def test_a_clipboard_that_does_not_take_the_text_pastes_nothing(self):
        self.c._call = lambda name, *a: "other"
        with mock.patch.object(pcclip.time, "monotonic", side_effect=range(99)): self.assertRaises(OSError, self.c.paste, "x", self.press)
        self.assertEqual(self.keys, [])

    def test_the_invisible_mark_at_the_start_leaves(self):
        self.c.paste("\ufeffhi", self.press); self.assertEqual(self.has, "hi"); self.assertRaises(ValueError, self.c.paste, "\ufeff", self.press)

    def test_two_phones_at_the_same_time(self):
        def press(name): time.sleep(.05); self.keys.append(self.has)
        ts = [threading.Thread(target=self.c.paste, args=(x, press)) for x in "ab"]; [t.start() for t in ts]; [t.join() for t in ts]; self.assertEqual(sorted(self.keys), ["a", "b"])

    def test_a_terminal_does_not_get_ctrl_c(self):
        c = pcremote.PcControl(); c.ready = True; sent = []; c._write = sent.append; app = [""]; c.screen = lambda op: {"ok": True, "act": app[0], "wins": []}
        for a in ("org.kde.konsole", "XTerm", "firefox"): app[0] = a; c.handle({"do": "key", "name": "copy"}); c.handle({"do": "key", "name": "paste"})
        self.assertEqual([x["key"] for x in sent], [[0xffe3, 0xffe1, ord("c")], [0xffe3, 0xffe1, ord("v")], [0xffe1, 0xff63], [0xffe3, ord("c")], [0xffe3, ord("v")]])

    def test_only_an_authorized_phone(self):
        w = mock.Mock(); w.pc.handle.return_value = {"ok": True}; w.pc.active.return_value = "firefox"; w.pc.error = ""; p = Phone(w); p.clip = self.c; d = {"do": "clip", "op": "copy", "_secure": True}
        self.assertFalse(p.pc_action({**d, "_pc": False})["ok"]); w.pc.handle.assert_not_called(); self.assertEqual(p.pc_action({**d, "_pc": True})["text"], "old"); self.assertFalse(p.pc_action({**d, "op": "paste", "_pc": True})["ok"])
        w.pc.handle.return_value = {"ok": False, "error": "off"}; self.assertEqual(p.pc_action({**d, "op": "paste", "text": "x", "_pc": True})["error"], "off")
        w.pc.handle.reset_mock(); w.pc.active.return_value = "xterm"; self.assertTrue(p.pc_action({**d, "_pc": True})["ok"]); w.pc.active.return_value = None; self.assertFalse(p.pc_action({**d, "_pc": True})["ok"]); w.pc.handle.assert_not_called()


if __name__ == "__main__": unittest.main()
