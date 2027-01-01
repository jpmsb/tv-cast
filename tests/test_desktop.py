"""Desktop window parts, without a screen and without touching the settings."""
import http.client, os, ssl, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests")]
from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLineEdit, QVBoxLayout
import entries, pcfiles, tvcast_qt as qt
from phone import Phone
from webcase import STATE, WebCase

app = QApplication.instance() or QApplication([])


class SliderTest(unittest.TestCase):
    def setUp(self): self.s = qt.SeekSlider(); self.s.setRange(0, 1000); self.s.resize(400, 24); self.s.show()

    def test_click_on_the_track_goes_there(self):
        got = []; self.s.sliderReleased.connect(lambda: got.append(self.s.value())); QTest.mouseClick(self.s, Qt.MouseButton.LeftButton, pos=QPoint(300, 12)); self.assertEqual(len(got), 1); self.assertAlmostEqual(got[0], 750, delta=25)

    def test_keys_are_joined_into_one_request(self):
        got = []; self.s.stepped.connect(lambda: got.append(self.s.value())); self.s.setSingleStep(5)
        for _ in range(3): QTest.keyClick(self.s, Qt.Key.Key_Right)
        self.assertTrue(self.s.waiting()); QTest.qWait(600); self.assertEqual(got, [15])

    def test_updating_the_position_does_not_seek(self):
        got = []; self.s.stepped.connect(lambda: got.append(1)); self.s.setValue(500); QTest.qWait(500); self.assertEqual(got, [])


class ElementumTest(unittest.TestCase):
    def setUp(self):
        self.st = {"state": "off", "part": False, "can": ["apply"], "pt": True}; self.cfg = {}; self.ran = []; w = self.win = mock.Mock(); w.elem_state.side_effect = lambda now=False: self.st; w.elem_run.side_effect = lambda k: (self.ran.append(k), (True, "ok"))[1]
        for k, v in (("load_cfg", lambda: self.cfg), ("save_cfg", lambda **k: self.cfg.update(k))): p = mock.patch.object(qt.tvcast, k, v); p.start(); self.addCleanup(p.stop)
        self.row = qt.ElementumRow(w)

    def press(self, text): b = self.row.ask; next(x for x in b.buttons() if x.text().replace("&", "") == text).click(); QTest.qWait(1); self.assertIsNone(self.row.ask)

    def test_asks_once_and_stays_available(self):
        self.row.offer(); self.assertIn("elgatito", self.row.ask.informativeText()); self.press("Not now"); self.assertEqual((self.cfg, self.ran), ({"elem": "no"}, [])); self.row.offer(); self.assertIsNone(self.row.ask)
        self.assertFalse(self.row.do.isHidden()); self.row.do.click(); self.press("Apply"); self.assertEqual(self.ran, ["apply"])

    def test_asks_again_when_an_update_removed_it(self): self.cfg["elem"] = "yes"; self.row.offer(); self.assertIn("removed", self.row.ask.text()); self.press("Apply"); self.assertEqual(self.ran, ["apply"])

    def test_never_offers_without_reason(self):
        for change in ({"pt": False}, {"state": "on", "can": ["undo"]}, {"state": "other", "can": []}): self.st = {"state": "off", "can": ["apply"], "pt": True, **change}; self.row.offer(); self.assertIsNone(self.row.ask, change)
        self.st = None; self.row.offer(); self.row.refresh(); self.assertIsNone(self.row.ask); self.assertTrue(self.row.isHidden())

    def test_not_now_on_an_update_or_after_the_phone_did_it(self):
        self.cfg["elem"] = "yes"; self.st = {"state": "old", "can": ["apply", "undo"], "pt": True}; self.row.refresh(); self.row.do.click(); self.press("Not now"); self.assertEqual(self.cfg, {"elem": "yes"})
        self.st = {"state": "off", "can": ["apply"], "pt": True}; self.row.do.click(); self.st = {"state": "on", "can": ["undo"], "pt": True}; self.row.refresh(); QTest.qWait(1); self.assertIsNone(self.row.ask); self.assertEqual((self.cfg, self.ran), ({"elem": "yes"}, []))

    def test_installs_when_it_is_not_there(self):
        self.st = {"state": "none", "can": ["install"], "pt": False, "step": "", "why": ""}; self.row.refresh(); self.row.offer(); self.assertIsNone(self.row.ask); self.assertTrue(self.row.undo.isHidden()); self.row.do.click(); self.assertIn("elgatito", self.row.ask.informativeText()); self.press("Not now"); self.assertEqual((self.ran, self.cfg), ([], {}))
        self.row.do.click(); self.press("Install"); self.assertEqual(self.ran, ["install"]); self.st.update(can=[], step="Opening Kodi…"); self.row.refresh(); self.assertEqual(self.row.lbl.text(), "Elementum: Opening Kodi…"); self.assertTrue(self.row.do.isHidden())

    def test_end_of_the_installation_is_told(self):
        w = mock.Mock(playtab=None); self.cfg["elem"] = "yes"; qt.Win._elem_changed(w, False, "No internet"); w.say_toast.assert_called_once_with("No internet"); self.assertEqual(self.cfg, {"elem": "yes"}); qt.Win._elem_changed(w, True, ""); self.assertEqual(w.say_toast.call_args.args, ("Elementum installed",)); self.assertEqual(self.cfg, {"elem": ""})

    def test_burst_alone_does_not_hide_the_installation(self):
        w = mock.Mock(_elem_t=-9); w.eput.step = ""; w.eput.state.return_value = "none"
        for there, want in ((False, "none"), (True, "on")):
            with mock.patch.object(qt.koditv, "available", lambda: True), mock.patch.object(qt.elempatch, "there", lambda: there), mock.patch.object(qt.elempatch, "status", lambda: "on"): self.assertEqual(qt.Win.elem_state(w, True), want)

    def test_undo_is_confirmed(self): self.st = {"state": "on", "can": ["undo"], "pt": True}; self.row.refresh(); self.assertTrue(self.row.do.isHidden()); self.row.undo.click(); self.press("Not now"); self.assertEqual((self.ran, self.cfg), ([], {})); self.row.undo.click(); self.press("Undo"); self.assertEqual(self.ran, ["undo"])

    def test_result_says_when_kodi_has_to_restart(self):
        w = mock.Mock(playtab=None)
        with mock.patch.object(qt.elempatch, "run"), mock.patch.object(qt.koditv, "age", return_value=9.0): self.assertIn("Restart Kodi", qt.Win.elem_run(w, "apply")[1])
        with mock.patch.object(qt.elempatch, "run", side_effect=PermissionError(13, "Permission denied")): self.assertEqual(qt.Win.elem_run(w, "undo"), (False, "Could not change Elementum: Permission denied"))
        self.assertEqual(self.cfg, {"elem": "yes"})


class PanelTest(unittest.TestCase):
    def test_esc_does_not_hide_it(self):
        d = qt.PanelDialog(); e = QLineEdit(); QVBoxLayout(d).addWidget(e); d.show(); QTest.keyClick(e, Qt.Key.Key_Escape); self.assertTrue(d.isVisible())
        self.assertTrue(issubclass(qt.KeyboardDialog, qt.PanelDialog) and issubclass(qt.MouseDialog, qt.PanelDialog))


class ReceiveTest(unittest.TestCase):
    def test_chosen_output_survives_while_it_is_away(self):
        win = mock.Mock(); win.airrx = qt.airrecv.AirReceiver()
        with mock.patch.object(qt.tvcast, "load_cfg", return_value={"airrx": {"audio": "bluez.1"}}), mock.patch.object(qt, "bg"): w = qt.ReceiveWidget(win)
        self.assertEqual(w.opts()["audio"], "bluez.1"); w._sinks([("hdmi", "HDMI")]); self.assertEqual(w.opts()["audio"], "bluez.1")
        w._sinks([("hdmi", "HDMI"), ("bluez.1", "Speaker")]); self.assertEqual((w.audio.currentText(), w.audio.count()), ("Speaker", 4)); self.assertFalse(w._timer.isActive())


class AutostartTest(unittest.TestCase):
    def test_only_an_existing_entry_is_updated(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(qt.Path, "home", return_value=Path(d)):
            f = Path(d) / ".config/autostart" / f"{qt.APP_ID}.desktop"; qt.fix_autostart(); self.assertFalse(f.exists()); f.parent.mkdir(parents=True); f.write_text("old"); qt.fix_autostart(); self.assertEqual(f.read_text(), entries.desktop_entry(True))

    def test_entry_is_valid_with_unusual_paths(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(entries, "APP", '/a b/100%/"$x/tvcast_qt.py'):
            f = Path(d) / "t.desktop"; f.write_text(entries.desktop_entry(True)); r = subprocess.run(["desktop-file-validate", f], capture_output=True, text=True); self.assertNotIn("error", r.stdout, r.stdout)


class AccessibilityTest(unittest.TestCase):
    """The service of the system goes back to what the person had."""
    def setUp(self):
        self.on = False; W = qt.Win
        def service(v=None):
            if v is None: return self.on
            self.on = v; return True
        for k, v in (("pwfocus.service", service), ("ui", lambda f, *a: f(*a))): p = mock.patch.object(qt.pwfocus if "." in k else qt, k.split(".")[-1], v); p.start(); self.addCleanup(p.stop)
        self.w = w = mock.Mock(pw_pref=False, a11y_mine=False); w.call_ui = lambda f: f(); self.set = lambda on: W.set_pwdetect(w, on); self.login = lambda: (setattr(self, "on", False), W._pw_service(w))

    def test_turns_off_only_what_it_turned_on(self):
        self.assertTrue(self.set(True)["ok"]); self.assertTrue(self.on); self.set(False); self.assertFalse(self.on)
        self.on = True; self.set(True); self.set(False); self.assertTrue(self.on)

    def test_works_after_a_new_login(self): self.set(True); self.login(); self.assertTrue(self.on); self.set(False); self.assertFalse(self.on); self.login(); self.assertFalse(self.on)


class PinTest(unittest.TestCase):
    def setUp(self):
        win = mock.Mock(); self.rx = win.airrx; self.rx.available.return_value = True; self.rx.state.return_value = {"running": True, "clients": 0, "device": "", "model": "", "error": ""}
        with mock.patch.object(qt.tvcast, "load_cfg", return_value={"airrx": {"on": True, "pin": "1234"}}), mock.patch.object(qt.QTimer, "singleShot"): self.w = qt.ReceiveWidget(win)
        p = mock.patch.object(qt.tvcast, "save_cfg"); self.save = p.start(); self.addCleanup(p.stop); self.w.apply(); self.rx.restart.reset_mock()

    def put(self, text): self.w.pin.setText(text); self.w.apply()

    def test_incomplete_pin_keeps_the_previous_one(self):
        self.put("123"); self.assertEqual(self.save.call_args.kwargs["airrx"]["pin"], "1234"); self.rx.restart.assert_not_called(); self.assertIn("4 digits", self.w.stat.text())
        self.w.fs.setChecked(not self.w.fs.isChecked()); self.w.apply(); self.assertEqual(self.rx.restart.call_args.args[0]["pin"], "1234")

    def test_clearing_on_the_way_to_a_new_pin(self): self.w.pin.setText(""); self.w.refresh(); self.put("56"); self.assertEqual(self.w.opts()["pin"], "1234"); self.put("5678"); self.assertEqual(self.rx.restart.call_args.args[0]["pin"], "5678")

    def test_empty_means_no_pin(self): self.put(""); self.assertEqual(self.rx.restart.call_args.args[0]["pin"], ""); self.put("12"); self.assertEqual(self.w.opts()["pin"], ""); self.assertIn("no PIN", self.w.stat.text())


class LateSaveTest(unittest.TestCase):
    """Dragging a slider writes the settings once."""
    def setUp(self):
        W = qt.Win; self.w = w = mock.Mock(_late={}, _latetimer=QTimer(), _gsc=None, cast=None, tv=None); w._latetimer.setSingleShot(True); w._latetimer.timeout.connect(lambda: W._save_late(w))
        w.save_later = lambda *a: W.save_later(w, *a); w._save_late = lambda: W._save_late(w); w.player.set_sub_scale = lambda v: setattr(w.player, "sub_scale", v); w.player.set_sub_pos = lambda v: setattr(w.player, "sub_pos", float(v)); self.me = mock.Mock(win=w)
        p = mock.patch.object(qt.tvcast, "save_cfg"); self.save = p.start(); self.addCleanup(p.stop)

    def test_steps_become_one_write(self):
        for n in range(100, 131): qt.PlayWidget.sub_size_changed(self.me, n)
        for n in range(9): qt.PlayWidget.sub_pos_changed(self.me, n)
        self.save.assert_not_called(); QTest.qWait(600); self.save.assert_called_once_with(sub_scale=130, sub_pos=8)

    def test_window_settings_and_phones_too(self):
        self.addCleanup(qt.TH.update, dict(qt.TH))
        for n in range(60, 80): qt.MouseDialog._sens(self.me, n - 50); qt.AppearanceDialog._opacity(self.me, n)
        self.w._save.assert_not_called(); self.assertEqual(qt.TH["opacity"], 79); QTest.qWait(600); self.w._save.assert_called_once(); self.w._web_changed.assert_called_once()

    def test_a_change_from_the_phone_is_not_undone(self): qt.PlayWidget.sub_size_changed(self.me, 120); self.w.player.sub_scale = 0.8; QTest.qWait(600); self.save.assert_called_once_with(sub_scale=80)

    def test_closing_does_not_lose_the_last_step(self): qt.PlayWidget.sub_size_changed(self.me, 120); qt.Win._shutdown(self.w); self.save.assert_called_once_with(sub_scale=120); QTest.qWait(500); self.save.assert_called_once()


class PointerTest(unittest.TestCase):
    def setUp(self):
        self.seen = 0; self.fails = []; win = mock.Mock(); win.tv.mouse = self.mouse
        p = mock.patch.object(qt, "ui"); p.start(); self.addCleanup(p.stop); self.p = qt.PointerPump(win); self.p.start(); self.addCleanup(lambda: (self.p.close(), self.p.join(2)))

    def mouse(self, *a, **k):
        self.seen += 1
        if self.fails and self.fails.pop(0): raise OSError("channel closed")

    def click(self, *fails): self.seen = 0; self.fails = list(fails); self.p.feed(click="left"); time.sleep(0.15); return self.seen

    def test_every_click_has_its_own_second_attempt(self): self.assertEqual([self.click(True, False) for _ in range(3)], [2, 2, 2])

    def test_second_failure_drops_the_click(self): self.assertEqual([self.click(True, True) for _ in range(2)], [2, 2])


class CallTest(unittest.TestCase):
    """Requests of the phone that take longer than the limit."""
    def call(self, fn, before=0.0):
        out = []; p = mock.patch.object(qt, "BR", qt.Bridge()); p.start(); self.addCleanup(p.stop)
        def ask():
            try: out.append(qt.call_ui(fn, 0.1))
            except Exception as e: out.append(e)
        hook = mock.patch.object(sys, "excepthook"); self.hook = hook.start(); self.addCleanup(hook.stop); t = threading.Thread(target=ask); t.start(); time.sleep(before); QTest.qWait(400); t.join(2); return out[0]

    def test_result_and_error(self): self.assertEqual(self.call(lambda: 7), 7); self.assertIsInstance(self.call(lambda: 1 / 0), ZeroDivisionError)

    def test_running_action_is_reported_as_such(self): r = self.call(lambda: time.sleep(0.3)); self.assertIsInstance(r, TimeoutError); self.assertIn("still running", str(r)); self.hook.assert_not_called()

    def test_action_that_did_not_start_is_dropped(self): ran = []; self.assertIsInstance(self.call(lambda: ran.append(1), before=0.3), TimeoutError); self.assertEqual(ran, [])


class WakeTest(unittest.TestCase):
    def test_no_network_warns_and_still_reconnects(self):
        w = mock.Mock(state="err", tv=None, _tv_power=None); w.wake = qt.wake.Waker(w); w.wol = lambda: qt.Win.wol(w); w.send_wol = lambda: qt.Win.send_wol(w); action = Phone(w).action
        with mock.patch.object(qt.tvcast, "load_cfg", return_value={"mac": "00:11:22:33:44:55"}), mock.patch.object(qt, "wake_on_lan", side_effect=OSError(101, "unreachable")) as wake:
            r = action({"do": "power", "what": "wol"}); self.assertEqual(r, {"ok": False, "error": "No network right now"}); w.say_toast.assert_called_once_with("No network right now"); w.reconnect_soon.assert_called_once_with(); self.assertEqual(w.wake.stage(), "")
            wake.side_effect = None; self.assertEqual(action({"do": "power", "what": "wol"}), {"ok": True}); self.assertEqual(w.wake.stage(), "on")


class NewCodeTest(WebCase):
    """The button that takes the access of every phone, with the real server."""
    def setUp(self):
        super().setUp(); self.cfg = {"web_token": self.TOKEN, "pc_key": "p" * 24}; w = self.w = mock.Mock(web=self.web, _cert_ips=[], pc_pref=True, files_pref=True, term_pref=False, https_pref=True); w._net_ips = w._cert_names = lambda: []
        w.phone = p = Phone(w); p.files = pcfiles.Files(home=str(self.tmp), cache=str(self.tmp / "th"), mounts="/dev/null"); p.pc_key = "p" * 24; p.snapshot = lambda: STATE; p.call_ui = lambda f: f(); self.web.core = p; w._open_web = lambda *a: qt.Win._open_web(w, *a); w.new_code = lambda: qt.Win.new_code(w); w.pc_status = lambda: ""; w.web_link = lambda: qt.Win.web_link(w); w.my_ip = lambda: "127.0.0.1"
        for k, v in (("load_cfg", lambda: self.cfg), ("save_cfg", lambda **k: self.cfg.update(k))): q = mock.patch.object(qt.tvcast, k, v); q.start(); self.addCleanup(q.stop)
        self.addCleanup(lambda: w.web and w.web.stop())

    def ask(self, path, key="", cookie=""):
        c = http.client.HTTPSConnection("127.0.0.1", self.w.web.sport, timeout=5, context=ssl._create_unverified_context()); self.addCleanup(c.close); c.request("GET", path, headers={k: v for k, v in (("Authorization", key and "Bearer " + key), ("Cookie", cookie)) if v}); return c.getresponse()

    def test_old_phones_leave_and_the_new_code_works(self):
        f = self.tmp / "a.txt"; f.write_text("x"); p = self.w.phone; t = "/api/files/get/" + "a" * 24 + "/a.txt"; p.files.tickets["a" * 24] = [str(f), time.time()]; self.assertEqual(self.ask(t).status, 200); old, gate = self.ask("/api/events", self.TOKEN), p.gate; self.assertEqual(old.status, 200)
        ports = (self.web.port, self.web.sport); self.assertTrue(self.w.new_code()); new = self.cfg["web_token"]; self.assertNotEqual(new, self.TOKEN); self.assertNotEqual(self.cfg["pc_key"], "p" * 24); self.assertEqual(p.pc_key, self.cfg["pc_key"]); self.assertEqual((self.w.web.port, self.w.web.sport), ports)
        old.read(); self.assertTrue(old.isclosed()); self.assertEqual(self.ask("/api/state", self.TOKEN).status, 401); self.assertEqual(self.ask(t).status, 404); self.assertIsNot(p.gate, gate); r = self.ask("/?t=" + self.TOKEN); self.assertEqual(r.status, 401); self.assertIn(b"open <b>Phone</b>", r.read())
        self.assertEqual(self.ask("/api/state", new).status, 200); r = self.ask(f"/?t={new}&pk={p.pc_key}"); jar = "; ".join(v.split(";")[0] for k, v in r.getheaders() if k == "Set-Cookie"); self.assertEqual(r.status, 200)
        r = self.ask(f"/manifest.webmanifest?t={self.TOKEN}&pk={'p' * 24}", cookie=jar); self.assertEqual(r.status, 200); self.assertIn(p.pc_key.encode(), r.read(), "an installed app keeps the old address and has the new cookies")

    def test_nothing_changes_when_it_is_not_confirmed_or_not_saved(self):
        before = dict(self.cfg); w = qt.QWidget(); w.__dict__.update({k: getattr(self.w, k) for k in ("web", "pc_pref", "files_pref", "term_pref", "https_pref", "web_link", "pc_status", "new_code", "on_web", "set_pc_control", "set_term", "set_files", "copy_web_link")})
        d = qt.PhoneDialog(w); d.renew.click(); self.assertEqual(d.ask.defaultButton().text(), "Cancel"); d.ask.reject(); QTest.qWait(1); self.assertEqual(self.cfg, before); self.assertIs(self.w.web, self.web); self.assertFalse(d.fresh)
        d.show(); d.fresh = True; d.refresh(); QTest.qWait(20); a, b, c = (x.geometry() for x in (d.qr, d.host, d.hint)); self.assertFalse(a.intersects(b) or b.intersects(c), "a text covers the code"); d.close()
        with mock.patch.object(qt.tvcast, "save_cfg", side_effect=OSError("disk full")): self.assertFalse(self.w.new_code())
        self.assertEqual(self.ask("/api/state", self.TOKEN).status, 200); self.w.say_toast.assert_called_once_with("disk full")


class SearchTest(unittest.TestCase):
    def test_deleting_torrents_asks_for_the_key_of_the_computer(self):
        w = mock.Mock(); d = {"do": "kodi", "cmd": "tor", "ids": ["a"], "then": "kill"}; p = Phone(w); self.assertFalse(p.kodi_action({**d, "_pc": False})["ok"]); w.klink.nav.command.assert_not_called()
        p.kodi_action({**d, "_pc": True}); p.kodi_action({**d, "then": "pause", "_pc": False}); self.assertEqual(w.klink.nav.command.call_count, 2)

    def test_the_phone_stops_the_search_and_leaves_the_tv(self):
        for state, times in (("busy", 1), ("ok", 1), ("idle", 0)):
            w = mock.Mock(state=state); Phone(w).action({"do": "disconnect"}); self.assertEqual(w.on_connect.call_count, times, state)


class LanguageTest(unittest.TestCase):
    PT = qt.i18n.texts("pt-BR", "desktop")

    def test_choice_is_saved_and_starts_at_the_current_one(self):
        with mock.patch.object(qt.i18n, "choice", return_value="pt-BR"): win = qt.QWidget(); d = qt.AppearanceDialog(win)
        self.assertEqual([(d.lang.itemText(i), d.lang.itemData(i)) for i in range(3)], [("Automatic", "auto"), ("English", "en"), (self.PT["English"], "pt-BR")]); self.assertEqual(d.lang.currentData(), "pt-BR")
        with mock.patch.object(qt.tvcast, "save_cfg") as save: d.lang.setCurrentIndex(1); d.lang.activated.emit(1); save.assert_called_once_with(lang="en")

    def test_saved_action_label_follows_the_language(self):
        for value, label, shown in (("input:HDMI_1", self.PT["Input: {name}"].format(name="Console: HDMI 1"), "Input: Console: HDMI 1"), ("app:netflix", "App: Netflix", "App: Netflix"), ("mirror", self.PT["Mirror the computer screen"], "Mirror the computer screen"), ("app:x", "", "app:x")):
            w = mock.Mock(onpower=value, onpower_label=label, inputs=[], apps_order=[], launch={}); w.onpower_text = lambda w=w: qt.Win.onpower_text(w)
            self.assertEqual(w.onpower_text(), shown); self.assertEqual(dict(qt.Win.onpower_options(w))[value], shown)


class ErrorTest(unittest.TestCase):
    def test_own_texts_are_shown_as_they_are(self):
        w = mock.Mock(err_seq=0, brand=qt.WebOS); qt.Win._tv_err(w, "The key: 401", True); self.assertEqual(w.err_msg, "The key: 401"); qt.Win._tv_err(w, "401"); self.assertIn("external apps", w.err_msg)

    def test_play_error_carries_its_code(self):
        e = qt.playto.PlayError("Protected"); self.assertEqual(e.reply()["code"], ""); e.code = "drm"; self.assertEqual(e.reply(), {"ok": False, "error": "Protected", "code": "drm"})


class CastOutputTest(unittest.TestCase):
    def test_markers_are_recognized_and_not_shown(self):
        w = mock.Mock(_net_failed=None); w._cast_started = mock.Mock(); w.set_info = mock.Mock(); p = mock.Mock(returncode=0, stdout=["@@STARTED\n", "Casting\n", "[NET] sending stopped after 5.2 s: write tcp 10.0.0.1:7000\n"])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(qt, "CACHE", Path(d)), mock.patch.object(qt, "ui", lambda f, *a: f(*a)): qt.Win._read_cast(w, p)
        w._cast_started.assert_called_once_with(); self.assertEqual(w.set_info.call_args_list[0].args, ("Casting",)); self.assertEqual(w.set_info.call_count, 2); self.assertAlmostEqual(w._net_failed, time.monotonic() - 5.2, delta=1)

    def test_warning_of_the_missing_sound_is_not_covered_by_the_bitrate(self):
        w = mock.Mock(_net_failed=None); p = mock.Mock(returncode=0, stdout=["@@NOSOUND\n", "Casting without sound.\n", "[ABR] rate 8000 -> 6000 kbps\n"])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(qt, "CACHE", Path(d)), mock.patch.object(qt, "ui", lambda f, *a: f(*a)): qt.Win._read_cast(w, p)
        self.assertEqual([c.args[0] for c in w.set_info.call_args_list], ["Casting without sound."])


class SystemThemeTest(unittest.TestCase):
    class App(QObject):
        """A desktop that changes color. Its own palette is what is left when the app drops the one it set."""
        colorSchemeChanged = pyqtSignal(object)
        def __init__(self): super().__init__(); self.scheme, self.color, self.own = "light", "#ffffff", None
        def styleHints(self): return self
        def colorScheme(self): return self.scheme
        def setPalette(self, p): self.own = p if p.isBrushSet(QPalette.ColorGroup.Active, QPalette.ColorRole.Window) else None; self.colorSchemeChanged.emit(self.scheme)
        def palette(self): return self.own or QPalette(QColor(self.color))
        def setStyleSheet(self, _s): pass

    def test_follows_the_desktop_without_a_loop(self):
        a = self.App(); again = mock.Mock(); self.addCleanup(qt.TH.update, dict(qt.TH)); qt.TH["key"] = "auto"
        with mock.patch.object(qt, "_ORIG_PAL", a.palette()), mock.patch.object(qt, "build_qss"):
            qt.apply_theme(a); qt.follow_system(a, again); self.assertFalse(qt.theme_info()["dark"])
            a.scheme, a.color = "dark", "#202326"; a.colorSchemeChanged.emit("dark"); QTest.qWait(800); self.assertTrue(qt.theme_info()["dark"]); again.assert_called_once()
            qt.apply_theme(a, key="ocean"); a.scheme, a.color = "light", "#ffffff"; a.colorSchemeChanged.emit("light"); QTest.qWait(300); self.assertTrue(qt.theme_info()["dark"]); qt.apply_theme(a, key="auto"); self.assertFalse(qt.theme_info()["dark"])


class InstanceTest(unittest.TestCase):
    """Whole processes with a stand-in window. The user id and the folders are fake, so the real app is never reached."""
    CODE = """
import os, sys, time
os.getuid = lambda: 987654
import tvcast_qt as qt
from PyQt6.QtCore import QTimer
log = lambda t: print(t, flush=True)
class Win:
    tray = True
    def __init__(self): log("window"); time.sleep(1); log("ready"); QTimer.singleShot(int(os.environ.get("KEEP", 3000)), qt.QApplication.quit)
    def show(self): log("show")
    def show_front(self): log("front"); QTimer.singleShot(300, qt.QApplication.quit)
    def retheme(self): pass
    def mpris_start(self): pass
    def _shutdown(self): pass
qt.Win = Win; sys.exit(qt.main())
"""
    def setUp(self): d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); self.env = {**os.environ, "HOME": d.name, "TMPDIR": d.name, "XDG_CONFIG_HOME": d.name, "XDG_RUNTIME_DIR": d.name, "PYTHONPATH": os.path.dirname(qt.__file__) + os.pathsep + str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def open(self, *a):
        p = subprocess.Popen([sys.executable, "-W", "ignore", "-c", self.CODE, *a], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout.close())); return p

    def test_opening_twice_during_the_start(self):
        a = self.open("--background"); self.assertEqual(a.stdout.readline(), "window\n"); b = self.open(); self.assertEqual(b.communicate(timeout=20)[0], ""); out = a.communicate(timeout=20)[0]; self.assertEqual(out.split(), ["ready", "front"])

    def test_opening_both_at_once(self):
        got = sorted(p.communicate(timeout=20)[0].count("window") for p in [self.open("--background"), self.open("--background")]); self.assertEqual(got, [0, 1])

    def test_background_does_not_bring_the_window(self):
        self.env["KEEP"] = "25000"; a = self.open("--background"); self.assertEqual([a.stdout.readline() for _ in range(2)], ["window\n", "ready\n"]); self.open("--background").wait(20); self.open().wait(20); self.assertEqual(a.communicate(timeout=20)[0].split(), ["front"])


if __name__ == "__main__": unittest.main()
