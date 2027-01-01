"""The phone page in a real browser. Needs Google Chrome or Chromium."""
import base64, faulthandler, json, os, re, shutil, subprocess, sys, tempfile, threading, time, unittest, urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from webcase import WebCase
import i18n, playto, webui
from tv.ws import WS

CHROME = next(filter(None, map(shutil.which, ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"))), None)


@unittest.skipUnless(CHROME, "no Chrome")
class PageTest(WebCase):
    def close(self):
        self.b.terminate()
        try: self.b.wait(10)
        except subprocess.TimeoutExpired: self.b.kill(); self.b.wait(10)

    def browser(self):
        """Starts the browser and returns its port. The first start on a new machine can take long or stop halfway, so it is tried again."""
        for n in range(3):
            prof = self.tmp / f"chrome{n}"; f = prof / "DevToolsActivePort"; end = time.monotonic() + 30
            self.b = subprocess.Popen([CHROME, "--headless=new", "--remote-debugging-port=0", "--remote-allow-origins=*", f"--user-data-dir={prof}", "--no-first-run", "--disable-gpu", "--window-size=390,844", "about:blank"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            while time.monotonic() < end and self.b.poll() is None:
                if f.exists() and f.read_text().count("\n"): return int(f.read_text().split()[0])
                time.sleep(.05)
            self.close()
        self.fail("the browser did not start")

    def setUp(self):
        faulthandler.dump_traceback_later(180, exit=True, file=sys.__stderr__); self.addCleanup(faulthandler.cancel_dump_traceback_later)          # a test that hangs says where instead of holding the CI for hours
        super().setUp(); port = self.browser(); self.addCleanup(self.close); t = next(x for x in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=15)) if x["type"] == "page")
        self.ws = WS("127.0.0.1", port, t["webSocketDebuggerUrl"].split(str(port), 1)[1]); self.ws.s.settimeout(15); self.n = 0; self.addCleanup(self.ws.kill); self.cdp("Runtime.enable")
        self.cdp("Page.navigate", url=f"http://127.0.0.1:{self.web.port}/?t={self.TOKEN}"); self.until("document.readyState==='complete'&&typeof S!=='undefined'&&!!S&&S.state==='ok'", 30)

    def cdp(self, method, **p):
        self.n += 1; self.ws.send({"id": self.n, "method": method, "params": p}); end = time.monotonic() + 60
        while time.monotonic() < end:
            r = self.ws.recv()
            if r.get("method") == "Runtime.exceptionThrown": self.fail(r["params"]["exceptionDetails"].get("exception", {}).get("description", "page error"))
            if r.get("id") == self.n: return r.get("result", {})
        self.fail("no answer from the browser: " + method)

    def js(self, code):
        r = self.cdp("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r: self.fail(r["exceptionDetails"].get("exception", {}).get("description"))
        return r["result"].get("value")

    def until(self, code, s=8):
        end = time.time() + s
        while time.time() < end:
            if self.js(code): return
            time.sleep(.1)
        self.fail("never true: " + code)

    def no_poll(self):
        """Waits for the question about the player that is on its way and stops the next ones: with nothing playing, the answer closes the sheets of the player."""
        self.until("!plBusy&&(plBusy=true)")

    def test_failures_are_not_covered_by_success(self):
        self.core.reply = {"ok": False, "error": "refused"}; self.js("kodiCmd('to_kodi','done')"); self.assertEqual(self.js("$('#toast').textContent"), "refused")
        self.js("$('#play-sub').innerHTML='<option value=1>x</option>';$('#play-sub').onchange()"); self.assertEqual(self.js("$('#toast').textContent"), "refused")
        self.core.reply = {"ok": True}; self.js("kodiCmd('to_kodi','done')"); self.assertEqual(self.js("$('#toast').textContent"), "done")

    def test_long_text_is_split(self):
        self.js("$('#kb').value='é'.repeat(449)+'😀';kbDiff();kbQ"); self.js("$('#kb').value='';kbDiff();kbQ"); t = [c for c in self.core.calls if c.get("do") == "text"]
        self.assertEqual([len(c.get("insert", "")) for c in t], [200, 200, 50, 0, 0, 0]); self.assertEqual([c.get("delete", 0) for c in t], [0, 0, 0, 200, 200, 50])
        self.core.calls.clear(); self.js("$('#kb').value='abc';kbDiff();$('#kb').value='abd';kbDiff();kbQ"); self.assertEqual([(c["delete"], c["insert"]) for c in self.core.calls if c.get("do") == "text"], [(0, "abc"), (1, "d")])

    def test_silent_connections_are_replaced(self):
        n = self.core.snapshots; self.js("window.old=mainEs;mainT=Date.now()-60000;0"); self.until("mainEs!==old&&Date.now()-mainT<9000"); time.sleep(.5); self.assertGreater(self.core.snapshots, n)

    def test_reconnects_once_after_the_server_comes_back(self):
        self.assertTrue(self.js("mainEs.onerror();mainEs===null&&$('#dot').className.includes('err')")); self.until("!!mainEs&&!$('#dot').className.includes('err')", 6)

    def test_failed_list_request_is_tried_again(self):
        self.core.reply = {"ok": False}; self.js("kG='g';kSt={kind:'list',n:5,cur:0,btns:[]};kIt={};kAsk.clear();kDraw()"); time.sleep(.3); w = lambda: sum(c.get("cmd") == "want" for c in self.core.calls); self.assertEqual(w(), 1); time.sleep(3.3); self.assertEqual(w(), 2)

    def test_screen_lock_is_released_when_live_view_ends(self):
        self.js("window.held=0;Object.defineProperty(navigator,'wakeLock',{value:{request:async()=>{await new Promise(r=>setTimeout(r,150));held++;return{addEventListener(){},release:async()=>{held--}}}}});0")
        self.js("scrLive=true;wake()"); self.assertEqual(self.js("held"), 1); self.js("scrLoop()"); self.until("held===0&&!scrLive", 3)
        self.js("(async()=>{scrLive=true;const p=wake();scrLive=false;await wake();await p;await new Promise(r=>setTimeout(r,300))})()"); self.assertEqual(self.js("held"), 0)

    def test_touchpad_leaves_a_dead_connection(self):
        self.js("mTo='tv';mwsOpen()"); self.until("!!mws&&mws.readyState===1"); self.js("mMove(20,20)"); self.until("mEs>0&&mEt===0")
        self.js("window.dead=mws;mEt=performance.now()-3000;mMove(20,20)"); self.assertTrue(self.js("mws!==dead&&!mq.dx")); time.sleep(.7); self.js("mMove(20,20)"); self.until("!!mws&&mws.readyState===1"); self.assertNotIn("echo", [k for c in self.core.calls for k in c])

    def files(self, names=("b.txt", "a.txt")):
        """Opens a folder on the Files tab with the answers given by the page itself, since the server only accepts files by HTTPS."""
        self.js("""window.asked=[];window.hold={};window.reply={home:{ok:true,places:[{name:"Home",path:"/h",ic:"home"}],drives:[],trash:0}};window.items=%s;window._fetch=fetch;fetch=async(u,o)=>{const d=o&&o.body?JSON.parse(o.body):{};if(d.do!=="files")return _fetch(u,o);asked.push(d);if(hold[d.cmd])await hold[d.cmd];
            const r=d.cmd in reply?reply[d.cmd]:{ok:true,path:d.p,crumbs:[{name:"Home",path:"/h"},{name:"Docs",path:d.p}],items:items.map(x=>({...x})),more:false,write:true};if(r===null)throw new TypeError("offline");return new Response(JSON.stringify(r))};
            fBlocked=()=>false;document.querySelector("nav button[data-tab=files]").click();0""" % json.dumps([{"n": n, "k": "dir" if "." not in n[-5:] else "text", "s": 5, "m": 1700000000} for n in names]))
        self.until("fOk"); self.js("fLoad('/h/docs')"); self.assertEqual(self.js("fP+' '+$('#f-list').children.length"), f"/h/docs {len(names)}")

    def test_failed_file_search_restores_the_heading(self):
        self.files(); before = self.js("$('#f-sub').textContent"); self.js("reply.find={ok:false,error:'refused'};$('#f-q').value='x';fFind()"); self.assertEqual(self.js("$('#f-sub').textContent"), before)

    def test_opening_a_folder_cancels_the_typed_search(self):
        self.files(); self.js("hold.list=new Promise(r=>window.free=r);$('#f-q').value='x';$('#f-q').oninput();fLoad('/h/other','push');0"); time.sleep(.6); self.js("free()"); self.until("fP==='/h/other'", 3); self.assertEqual(self.js("asked.filter(d=>d.cmd==='find').length"), 0)

    def test_unchanged_folder_is_not_redrawn(self):
        self.files(); row = "$('#f-list').children[0]"; self.js(f"window.row={row};fLoad(fP,'keep')"); self.assertTrue(self.js(f"row==={row}")); self.assertEqual(self.js("row._x.n"), "a.txt")
        self.js("items[1].s=9;fLoad(fP,'keep')"); self.assertFalse(self.js(f"row==={row}")); self.assertIn("9 B", self.js(f"{row}.textContent"))
        self.js("reply.find={ok:true,items:[],more:false};$('#f-q').value='x';fFind()"); self.assertEqual(self.js("fIt.length"), 0); self.js("$('#f-q').value='';fLoad(fP,'keep')"); self.assertEqual(self.js("$('#f-list').children.length"), 2)

    def test_file_task_cancelled_offline_is_cancelled_later(self):
        self.files(); self.js("reply.job=null;fJob({id:7,state:'run',op:'copy',n:1,done:0,total:9,name:'a'},fP);fTask.stop();0"); time.sleep(.3); self.assertTrue(self.js("$('#jserr')===null||$('#jserr').classList.contains('hide')||!$('#jserr').offsetHeight"))
        self.js("asked.length=0;reply.job={ok:true,job:{id:7,state:'cancel',op:'copy',n:1,done:0,total:9}};0"); self.until("fTask===null", 4); self.assertTrue(self.js("asked.find(d=>d.cmd==='job').cancel"))

    def test_renaming_a_folder_selects_the_whole_name(self):
        self.files(("Project v1.5 final", "notes.txt")); part = "$('#f-name').value.slice($('#f-name').selectionStart,$('#f-name').selectionEnd)"
        for i, want in ((0, "Project v1.5 final"), (1, "notes")): self.js(f"window.x=fIt[{i}];fOpen(x);fAskName('Rename',x.n,'Save',()=>0)"); self.assertEqual(self.js(part), want); self.js("sheetClose('#sh-fname')"); time.sleep(.3)

    def test_text_for_kodi_is_sent_in_order(self):
        sent = lambda: [(c["text"], c["done"]) for c in self.core.calls if c.get("cmd") == "text"]; gate = threading.Event(); self.addCleanup(gate.set); take = self.core.take
        def slow(d): r = take(d); gate.wait(5); return r
        self.core.kodi_action = slow; put = "$('#k-in').value='%s';kSendText(%s);"; self.js(put % ("m", "false") + put % ("ma", "false") + put % ("mat", "false") + put % ("matrix", "true") + put % ("late", "false") + "0"); time.sleep(.4); self.assertEqual(sent(), [("m", False)])
        gate.set(); self.until("kTxP===null"); self.assertEqual(sent(), [("m", False), ("matrix", True)])
        gate.clear(); self.core.calls.clear(); self.js(put % ("a", "false") + put % ("b", "false") + "kApply({on:true,g:99,msg:[0,''],items:{},st:null,app:'on'});0"); gate.set(); self.until("kTxP===null"); self.assertEqual(sent(), [("a", False)])

    def test_apps_are_built_only_when_shown(self):
        self.js("apply({...S,apps:[{id:'x',title:'One'},{id:'y',title:'Two'}],fg:{id:'y',title:'Two'}})"); count = "document.querySelectorAll('#apps .app').length"; self.assertEqual(self.js(count), 0); self.assertEqual(self.js("$('#fg-t').textContent"), "Two")
        self.js("document.querySelector('nav button[data-tab=apps]').click()"); self.assertEqual(self.js(count), 2); self.assertEqual(self.js("$('#apps .fg').textContent"), "Two"); self.js("apply({...S,apps:S.apps.slice(1)})"); self.assertEqual(self.js(count), 1)

    def test_way_back_stays_in_sight(self):
        top = "(b=>{const r=b.getBoundingClientRect(),e=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return [Math.round(r.top),!!e&&b.contains(e),getComputedStyle(b.closest('.kbar'),'::before').content!=='none'&&getComputedStyle(b.closest('.kbar'),'::before').backgroundColor+getComputedStyle(b.closest('.kbar'),'::before').backgroundImage]})($('%s'))"
        for look in (True, False):
            self.js(f"lookClass('lg',{str(look).lower()});document.querySelector('nav button[data-tab=ctl]').click();$('#h-set').click();document.querySelector('#p-set').style.paddingBottom='900px';scrollTo(0,0)"); time.sleep(.3); a = self.js(top % "#set-bk"); self.js("scrollTo(0,600)"); time.sleep(.4); b = self.js(top % "#set-bk"); hero = self.js("$('.hero').getBoundingClientRect().bottom")
            with self.subTest(glass=look): self.assertTrue(a[1] and b[1]); self.assertFalse(a[2]); self.assertTrue(b[2]); self.assertGreaterEqual(b[0], hero - 1); self.assertLess(b[0], hero + 12)
        self.js("document.querySelector('nav button[data-tab=files]').click()"); time.sleep(.5); self.js("$('#f-up').classList.remove('hide');$('#f-box').style.height='1500px';scrollTo(0,600)"); time.sleep(.4); b = self.js(top % "#f-up"); self.assertTrue(b[1] and b[2])

    def test_game_controller(self):
        sent = lambda: (time.sleep(.3), [c["on"] for c in self.core.calls if c.get("do") == "gamepad" and "on" in c])[1]; look = "[$('#gp-v').textContent,$('#gp-on').checked,$('#gp-s').textContent]"
        self.assertEqual(self.js(look), ["Off", False, ""]); self.js("$('#gp-on').click()"); self.assertEqual(sent(), [True]); self.js("gpT=0;apply({...S,pad:{on:true,text:'Pad: controlling the TV'}})"); self.assertEqual(self.js(look), ["On", True, "Pad: controlling the TV"])
        self.assertFalse(self.js("$('#gp-fr').classList.contains('hide')")); self.js("$('#gp-first').click()"); time.sleep(.3); self.assertEqual(self.core.calls[-1], {**self.core.calls[-1], "do": "gamepad", "first": True}); self.js("gpT=0;apply({...S,pad:{on:true,first:true,text:''}})"); self.assertTrue(self.js("$('#gp-first').checked")); self.js("apply({...S,pad:{on:false,first:true,text:''}})"); self.assertTrue(self.js("$('#gp-fr').classList.contains('hide')")); self.js("apply({...S,pad:{on:true,first:true,text:''}})")
        self.core.reply = {"ok": False, "error": "no"}; self.js("$('#gp-on').click()"); self.assertEqual(sent(), [True, False]); self.assertTrue(self.js("$('#gp-on').checked")); self.js("apply({...S,airrx:null})"); self.assertFalse(self.js("$('#rx-box').classList.contains('hide')")); self.assertTrue(self.js("$('#rx-row').classList.contains('hide')"))

    def test_screens_ask_before_keeping_a_change(self):
        both = {"ok": True, "tv": True, "left": 0, "kodi": False, "use": "both", "side": "left", "main": "tv", "size": "normal", "pc": True, "rects": {"tv": [0, 0, 1423, 800], "pc": [1423, 32, 1366, 768]}}; now = [both]; asked = []; self.core.pc_action = lambda d: (asked.append(d), now[0])[1]
        hid = lambda s: self.js(f"$('{s}').classList.contains('hide')"); on = "[...document.querySelectorAll('#sn-box [data-k]:not(.hide) .on')].map(b=>b.dataset.v)"; box = "[...$('#sn-draw').children].map(e=>e.getBoundingClientRect()).map(r=>[r.left,r.top,r.right,r.bottom])"
        self.js("sheetOpen('#sh-scrs')"); self.until("!!snS"); time.sleep(.5); self.assertEqual(self.js(on), ["both", "left", "tv", "normal"]); self.assertTrue(hid("#sn-ask")); a, b = self.js(box); self.assertLess(a[2], b[0] + 4); self.js("document.querySelector('#sn-box [data-v=left]').click()"); time.sleep(.2); self.assertEqual(len(asked), 1, "the current choice was sent again")
        now[0] = {**both, "side": "above", "left": 2, "rects": {"tv": [0, 0, 1423, 800], "pc": [28, 800, 1366, 768]}}; self.js("document.querySelector('#sn-box [data-v=above]').click()"); self.until("!$('#sn-ask').classList.contains('hide')"); self.assertEqual({k: asked[-1][k] for k in ("cmd", "what", "value")}, {"cmd": "set", "what": "side", "value": "above"}); time.sleep(.5); a, b = self.js(box); self.assertLess(a[3], b[1] + 4); self.assertIn(" s", self.js("$('#sn-n').textContent"))
        now[0] = both; self.until("snS.side==='left'", 6); self.assertTrue(hid("#sn-ask")); now[0] = {**both, "use": "tv", "side": "", "main": "", "rects": {}, "left": 15}; self.js("document.querySelector('#sn-box [data-v=tv]').click()"); self.until("snS.use==='tv'"); self.assertEqual(self.js(on), ["tv", "normal"])
        same = {**both, "use": "same", "side": "", "main": "", "rects": {}, "left": 15}; now[0] = both; self.js("snLoad()"); self.until("snS.use==='both'"); now[0] = same; self.js("$('#sn-same').click()"); self.until("snS.use==='same'"); self.assertEqual(asked[-1]["value"], "same"); self.assertEqual(self.js(on), ["both", "normal"]); n = len(asked); self.js("document.querySelector('#sn-box [data-v=both]').click()"); time.sleep(.2); self.assertEqual(len(asked), n); time.sleep(.5); a, b = self.js(box); self.assertLess(a[2], b[0])
        now[0] = both; self.js("$('#sn-same').click()"); self.until("snS.use==='both'"); self.assertEqual(asked[-1]["value"], "both"); self.assertFalse(self.js("$('#sn-same').checked")); now[0] = {"ok": False, "error": "no"}; self.js("$('#sn-same').click()"); time.sleep(.3); now[0] = both; self.until("snS.ok&&!$('#sn-same').checked", 6)
        now[0] = {**both, "use": "tv", "side": "", "main": "", "rects": {}, "left": 0}; self.js("snLoad()"); self.until("snS.use==='tv'"); self.assertTrue(hid("#sn-sw")); self.js("$('#sn-keep').click()"); self.until("!snB&&$('#sn-ask').classList.contains('hide')"); self.assertEqual(asked[-1]["cmd"], "keep"); now[0] = {"ok": True, "tv": False, "left": 0}; self.js("snLoad()"); self.until("$('#sn-box').classList.contains('hide')"); self.assertIn("HDMI", self.js("$('#sn-i').textContent"))
        now[0] = {"ok": False, "error": "gone"}; self.js("snLoad()"); self.until("$('#sn-i').textContent==='gone'"); now[0] = both; self.until("!$('#sn-box').classList.contains('hide')", 5); self.js("snS={...snS,use:'tv'};document.dispatchEvent(new Event('visibilitychange'))"); self.until("snS.use==='both'")

    def test_an_app_of_the_tv_has_its_state_and_a_way_out(self):
        play = {"v": ""}; self.core.app_action = lambda d: {"ok": True, "app": "n", "play": play["v"]}; row = "$('#tvrow').classList.contains('hide')"; bar = "[...$('#media').children].filter(b=>!b.classList.contains('hide')).map(b=>b.dataset.m)"
        self.js("apply({...S,apps:[{id:'n',title:'Netflix'}],fg:{id:'home',title:'Home'}})"); self.assertTrue(self.js(row)); self.js("apply({...S,fg:{id:'n',title:'Netflix'}})"); self.assertFalse(self.js(row)); self.assertEqual(self.js("$('#tvrow-t').textContent"), "Netflix")
        self.assertEqual(self.js(bar), ["rewind", "play", "pause", "stop", "forward"]); time.sleep(.3); play["v"] = "paused"; self.js("apAsk()"); self.until("AP.play==='paused'"); self.assertEqual(self.js(bar), ["rewind", "play", "forward"]); self.assertEqual(self.js("$('#tvrow-s').textContent"), "Paused on the TV")
        self.js("$('#media [data-m=play]').click()"); self.assertEqual(self.js(bar), ["rewind", "pause", "forward"]); self.js("apAsk()"); time.sleep(.3); self.assertEqual(self.js("AP.play"), "playing")       # the answer of before the tap does not undo it
        self.js("$('#t-tv').click()"); self.assertFalse(self.js(row)); self.js("$('#t-pc').click()"); self.assertTrue(self.js(row)); self.js("$('#t-ctl').click()"); self.core.calls.clear()
        self.js("$('#tvrow-b').click();$('#tvrow-b').click()"); self.assertEqual(self.js("$('#tvrow-b').textContent"), "Leaving…"); time.sleep(.3); self.assertEqual([c.get("id") for c in self.core.calls if c.get("do") == "closeapp"], ["n"])
        self.js("apply({...S,fg:{id:'home',title:'Home'}})"); self.assertTrue(self.js(row)); self.assertEqual(len(self.js(bar)), 5); self.assertTrue(self.js("$('#fgrow').classList.contains('hide')")); self.js("apply({...S,fg:{id:'n',title:'Netflix'}})"); self.assertEqual(self.js("$('#tvrow-b').textContent"), "Exit"); time.sleep(.3)
        self.js("apply({...S,cast:{...S.cast,running:true}})"); self.assertEqual(self.js("$('#tvrow-t').textContent"), "Computer screen"); self.js("apply({...S,cast:{...S.cast,running:false},screen:{pc:true,on:true,back:'Netflix'},fg:{id:'hdmi',title:'HDMI'}});$('#tvrow-b').click()"); self.until("!tvBusy"); self.assertEqual([c["show"] for c in self.core.calls if c.get("do") == "screen"], ["media"])

    def test_the_tv_turns_on_by_itself_only_if_allowed(self):
        does = lambda k: [c for c in self.core.calls if c.get("do") == k]
        self.assertEqual(does("wake"), []); self.core.calls.clear(); self.js("wkIn=false;apply({...S,wake:{open:true,use:false}});apply({...S})"); time.sleep(.3); self.assertEqual(len(does("wake")), 1); self.assertTrue(self.js("$('#wk-open').checked"))
        self.js("$('#wk-use').click()"); time.sleep(.3); self.assertIs(does("wakeset")[0]["use"], True); self.assertNotIn("open", does("wakeset")[0])
        off = "apply({...S,state:'err',screen:{pc:true,on:false,back:''},wake:{open:false,use:%s}})"; card = "$('#q-pc').classList.contains('hide')"
        self.js(off % "false"); self.assertTrue(self.js(card)); self.assertFalse(self.js("wkNeeds({do:'launch'})"))
        self.js(off % "true"); self.assertFalse(self.js(card)); self.assertTrue(self.js("$('#tvrow').classList.contains('hide')"))
        self.assertEqual(self.js("[{do:'launch'},{do:'cast',on:true},{do:'cast',on:false},{do:'screen',show:'pc'},{do:'screen',show:'media'},{do:'files',cmd:'play'},{do:'files',cmd:'ls'},{do:'key'}].map(wkNeeds)"), [True, True, False, True, False, True, False, False])
        self.js("act({do:'launch',id:'x'})"); self.assertIn("Turning on the TV", self.js("$('#toast').textContent"))

    def test_information_of_a_tv_that_is_off(self):
        note = "$('#tvnote').textContent"; asked = []; self.core.tv_info = lambda: asked.append(1) or 1 / 0
        self.js("sheetOpen('#sh-info')"); self.until(note + "==='The TV did not answer. Try again.'"); time.sleep(.4); asked.clear(); self.js("S.state='off';loadInfo()"); time.sleep(.2); self.assertEqual((self.js(note), asked), ("The information appears when the TV is on and connected.", []))

    def test_a_tv_off_but_still_connected_offers_only_to_turn_on(self):
        shown = "['on','off','dark','light','conn'].filter(k=>!$('#pw-'+k).classList.contains('hide')).join()+'|'+['wol','conn'].filter(k=>!$('#off-'+k).classList.contains('hide')).join()"; at = lambda **k: self.js("apply({...S,...%s})" % json.dumps(k))
        at(state="ok"); self.js("$('#h-pw').click();pwS='Active';pwDraw()"); self.assertEqual(self.js(shown).split("|")[0], "off,dark,conn")
        at(state="off", status="The TV is off"); self.assertEqual(self.js(shown), "on,conn|wol"); self.assertEqual(self.js("[$('#offhd').textContent,$('#status').textContent,$('#dot').className.trim(),$('#h-vu').classList.contains('hide'),$('#offcard').classList.contains('hide')]"), ["The TV is off", "The TV is off", "dot", True, False])
        self.js("PL={active:true,held:true,state:'PAUSED',title:'Film',pos:1,dur:9};nowBar()"); self.assertFalse(self.js("$('#now').classList.contains('hide')"), "a video on hold can still be stopped"); self.js("PL=null;nowBar()"); self.js("$('#pw-conn').click()"); time.sleep(.3); self.assertEqual(self.core.calls[-1]["do"], "disconnect")
        self.js("document.querySelector('nav [data-tab=files]').click()"); self.assertTrue(self.js("$('#offcard').classList.contains('hide')")); self.js("document.querySelector('nav [data-tab=ctl]').click()"); at(state="ok"); self.assertTrue(self.js("$('#offcard').classList.contains('hide')&&$('#pw-on').disabled===false"))

    def test_turning_on_the_tv_shows_until_it_ends(self):
        see = "[$('#offhd').textContent,!$('#off-bar').classList.contains('hide'),!$('#off-wol').classList.contains('hide'),$('#off-wol').textContent,$('#status').textContent]"; st = "apply({...S,state:'%s',status:'Off',wake:{open:false,use:false,now:'%s'}})"; going = ["Turning on the TV…", True, False, "Turn on the TV", "Turning on the TV…"]
        self.js(st % ("err", "")); self.assertEqual(self.js(see), ["The TV is not connected", False, True, "Turn on the TV", "Off"]); self.js("$('#off-wol').click()"); self.assertEqual(self.js(see), going); self.js(st % ("err", "on")); time.sleep(1.8); self.assertEqual(self.js(see), going)
        self.assertEqual([c["what"] for c in self.core.calls if c.get("do") == "power"], ["wol"]); self.js(st % ("err", "failed")); self.assertEqual(self.js(see), ["The TV did not turn on", False, True, "Try again", "Off"])
        self.js(st % ("err", "on")); self.js(st % ("ok", "")); self.assertEqual(self.js("[$('#offcard').classList.contains('hide'),$('#toast').textContent]"), [True, "The TV is on"])
        self.core.reply = {"ok": False, "error": "No network right now"}; self.js(st % ("err", "")); self.js("$('#off-wol').click()"); self.until("$('#toast').textContent==='No network right now'"); self.assertEqual(self.js(see)[:3], ["The TV is not connected", False, True])

    def test_airplay_shows_up_as_an_app(self):
        self.core.app_action = lambda d: {"ok": True, "app": "airplay", "play": "paused"}; self.js("apply({...S,apps:[],fg:{id:'airplay',title:'AirPlay',kind:'airplay'}})"); self.until("AP.play==='paused'")
        self.assertEqual(self.js("[$('#tvrow').classList.contains('hide'),$('#tvrow-t').textContent,$('#tvrow-s').textContent,$('#tvrow-b').textContent]"), [False, "AirPlay", "Paused on the TV", "Exit"])
        for air, name, small in (("video", "Video via AirPlay", "Paused on the TV"), ("screen", "Screen via AirPlay", "On the TV now")):
            self.core.app_action = lambda d: {"ok": True, "app": "airplay", "play": "paused", "air": air}; self.js("apAsk()"); self.until(f"AP.air==='{air}'"); self.assertEqual(self.js("[$('#tvrow-t').textContent,$('#fg-t').textContent,$('#tvrow-s').textContent]"), [name, name, small])
        self.js("apply({...S,cast:{...S.cast,running:true}})"); self.assertEqual(self.js("$('#tvrow-t').textContent"), "Computer screen")

    def test_airplay_receiver_status_and_controls_on_the_phone(self):
        text = "$('#rx-s').textContent"; off = "$('#rx-off').classList.contains('hide')"
        self.js("rxState({ok:true,on:true,running:true,name:'PC',pin:false,device:'',error:''})")
        self.assertEqual(self.js(text), "Shows up on the iPhone as “PC”"); self.assertTrue(self.js(off))
        self.js("rxState({ok:true,on:true,running:true,name:'PC',pin:true,device:'',error:''})")
        self.assertEqual(self.js(text), "Shows up on the iPhone as “PC”. The PIN is in the app on the computer")
        self.js("rxState({ok:true,on:true,running:true,name:'PC',pin:false,device:'Living room iPhone',error:''})")
        self.assertEqual(self.js(text), "Connected: Living room iPhone"); self.assertFalse(self.js(off))
        self.core.calls.clear(); self.js("$('#rx-off').click()"); time.sleep(.3)
        self.assertEqual([c.get("cmd") for c in self.core.calls if c.get("do") == "airrx"], ["disconnect"])
        self.core.calls.clear(); self.js("rxState({ok:true,on:true,running:true,name:'PC',pin:false,device:'',error:''});$('#rx-on').click()"); time.sleep(.3)
        self.assertEqual([c.get("on") for c in self.core.calls if c.get("do") == "airrx"], [False])

    def test_leaving_from_the_apps_is_the_same_exit(self):
        self.js("apply({...S,apps:[{id:'n',title:'Netflix'}],fg:{id:'n',title:'Netflix'}});document.querySelector('nav button[data-tab=apps]').click()"); self.assertEqual(self.js("[$('#fgrow').classList.contains('hide'),$('#fg-t').textContent,$('#app-close').textContent]"), [False, "Netflix", "Exit"])
        self.js("$('#app-close').click()"); self.assertEqual(self.js("[$('#app-close').textContent,$('#app-close').disabled]"), ["Leaving…", True]); time.sleep(.3); self.assertEqual([c.get("id") for c in self.core.calls if c.get("do") == "closeapp"], ["n"])

    def test_turning_off_the_tv_takes_two_taps(self):
        off = lambda: [c for c in self.core.calls if c.get("what") == "off"]; label = "$('#pw-off').textContent"; tap = "$('#pw-off').click()"; self.js("$('#h-pw').click();" + tap); self.assertEqual(self.js(label), "Tap again to turn off the TV"); self.js(tap); time.sleep(.45); self.assertEqual(off(), [])
        self.js("sheetClose('#pw-sheet');$('#h-pw').click()"); self.assertEqual(self.js(label), "Turn off the TV"); self.js(tap); time.sleep(.45); self.assertEqual(off(), []); self.js(tap); time.sleep(.3); self.assertEqual(len(off()), 1);

    def test_the_screen_of_the_tv_turns_off_and_on_with_a_tap(self):
        for pick, what, label in (("$('#scr-tg')", "screen_off", "Screen on"), ("$('#scr-tg')", "screen_on", "Screen off"), ("$('#pw-dark')", "screen_off", "Screen on")):
            self.js(pick + ".click()"); self.until(f"$('#scr-tg').textContent==='{label}'", 2); self.assertEqual(self.core.calls[-1]["what"], what)

    def test_the_remote_stops_the_cast(self):
        row = "[$('#tvrow').classList.contains('hide'),$('#tvrow-t').textContent,$('#tvrow-b').textContent]"; cast = lambda **k: self.js("apply({...S,cast:%s})" % json.dumps({"running": True, "stopping": False, "info": "", **k})); cast()
        for t in ("$('#t-ctl')", "$('#t-tv')", "$('#t-pc')"): self.js(t + ".click()"); self.assertEqual(self.js(row), [False, "Computer screen", "Stop"])
        self.js("$('#tvrow-b').click()"); time.sleep(.3); self.assertEqual([(c["do"], c["on"]) for c in self.core.calls if c.get("do") == "cast"], [("cast", False)]); now = "$('#tvrow-s').textContent"; self.assertEqual(self.js(now), "Not on the TV yet"); cast(live=True); self.assertEqual(self.js(now), "On the TV now"); cast(stopping=True); self.assertTrue(self.js("$('#tvrow-b').disabled")); cast(running=False); self.assertNotEqual(self.js(row)[1:], ["Computer screen", "Stop"])

    def test_the_way_back_to_the_tv_depends_on_why_it_is_away(self):
        main = "[...$('#offcard').querySelectorAll('.primary:not(.hide)')].map(b=>b.textContent).join()"; at = lambda **k: self.js("apply({...S,...%s})" % json.dumps(k)); at(state="err"); self.assertEqual(self.js(main), "Turn on the TV"); at(state="idle"); self.assertEqual(self.js(main), "Connect"); at(state="err", ip=""); self.assertEqual(self.js(main), "Connect")
        at(state="err", ip="10.0.0.9", wake={"open": False, "use": False, "now": "failed"}); self.assertEqual(self.js(main), "Try again"); at(state="busy"); self.assertEqual(self.js("$('#offhd').textContent"), "Looking for the TV…"); at(wake={"open": False, "use": False, "now": ""})
        at(state="err", ip="10.0.0.9"); go = lambda t: self.js(f"document.querySelector('nav [data-tab={t}]').click()"); go("cast"); self.assertFalse(self.js("$('#offcard').classList.contains('hide')")); go("files"); self.assertTrue(self.js("$('#offcard').classList.contains('hide')")); self.assertEqual(self.js("$('#conn').textContent"), "Turn on the TV"); self.js("$('#conn').click()"); time.sleep(.3)
        at(state="busy"); self.assertEqual(self.js("$('#conn').textContent"), "Cancel"); self.js("$('#conn').click()"); go("ctl"); self.js("$('#off-conn').click()"); time.sleep(.3); at(state="idle"); self.js("$('#off-conn').click()"); time.sleep(.3)
        self.assertEqual([c.get("what") or c["do"] for c in self.core.calls if c.get("do") in ("power", "connect", "disconnect")], ["wol", "disconnect", "disconnect", "connect"])
        pc = "$('#off-pc').classList.contains('hide')"; at(state="err", screen={"pc": True, "on": False, "back": ""}); self.assertTrue(self.js(pc)); at(wake={"open": False, "use": True, "now": ""}); self.until("!" + pc, 3)

    def test_without_the_computer_the_page_says_so_and_comes_back(self):
        head = "$('#lostcard').classList.contains('hide')?'':$('#losthd').textContent"; self.js("window.real=fetch;window.ES=EventSource;fetch=()=>Promise.reject(new Error('x'));EventSource=function(){this.addEventListener=()=>{};this.close=()=>{};setTimeout(()=>this.onerror&&this.onerror(),50)};mainEs.onerror();0"); self.assertEqual(self.js(head), "")
        self.until(f"({head})==='No contact with the computer'"); self.assertTrue(self.js("$('#offcard').classList.contains('hide')&&document.body.classList.contains('lost')")); self.js("fetch=()=>Promise.resolve({status:401});$('#lost-go').click()"); self.until(f"({head})==='This phone lost access'")
        self.assertTrue(self.js("(mainEs===null)")); self.js("fetch=real;EventSource=ES;$('#lost-go').click()"); self.until(f"({head})===''"); self.assertFalse(self.js("document.body.classList.contains('lost')"))
        self.js("lostSoon(true)"); self.until(f"({head})==='Computer suspended'"); self.js("lostS=Date.now()-9000;lostEnd()"); self.assertEqual(self.js(head), "")

    def test_quick_taps_are_sent_once_each(self):
        x, y = self.js("(b=>[b.x+b.width/2,b.y+b.height/2])(document.querySelectorAll('#dpad button')[3].getBoundingClientRect())"); self.cdp("Emulation.setTouchEmulationEnabled", enabled=True)
        for gap in (.12, .3, .32, .12, .3): self.cdp("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}]); time.sleep(.08); self.cdp("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[]); time.sleep(gap)
        time.sleep(.3); self.assertEqual(sum(c.get("do") == "key" for c in self.core.calls), 5)

    def video(self, **k):
        self.pl = {"active": True, "state": "PLAYING", "kind": "video", "title": "Film", "pos": 600, "dur": 7200, "held": False, **k}; self.core.play_state = lambda: dict(self.pl); self.js("plPoll();0"); self.until("!!PL&&PL.active"); self.core.calls.clear()

    def ctl(self): return [(c["cmd"], c.get("pos")) for c in self.core.calls if c.get("do") == "playctl"]

    def test_pause_shows_before_the_tv_confirms(self):
        self.video(); self.js("$('#play-pp').onclick();0"); self.assertEqual(self.js("PL.state"), "PAUSED"); time.sleep(.4); self.js("plPoll()"); self.assertEqual(self.js("PL.state"), "PAUSED")
        self.js("$('#play-pp').onclick();0"); time.sleep(.3); self.assertEqual([c for c, _ in self.ctl()], ["pause", "play"])
        self.core.reply = {"ok": False}; self.js("$('#play-pp').onclick()"); self.assertEqual(self.js("PL.state"), "PLAYING")

    def test_skips_in_a_row_add_up(self):
        self.video(); self.js("for(let i=0;i<3;i++)$('#play-fw').onclick();0"); self.assertEqual(self.js("$('#play-t1').textContent"), "10:30"); time.sleep(.6); self.assertEqual(self.ctl(), [("seek", 630)]); self.js("plPoll()"); self.assertEqual(self.js("PL.pos"), 630)
        self.pl["pos"] = 631; self.js("plPoll()"); self.assertTrue(self.js("plGoal===null&&PL.pos===631"))

    def test_a_skip_leaves_before_the_pause_that_follows(self):
        self.video(); self.js("$('#play-fw').onclick();$('#play-pp').onclick();0"); time.sleep(.6); self.assertEqual(self.ctl(), [("seek", 610), ("pause", None)])
        self.js("plAsk=plGoal=null;plPoll()"); self.core.calls.clear(); self.js("$('#play-pp').onclick();$('#play-fw').onclick();0"); time.sleep(.6); self.js("plPoll()"); self.assertEqual(self.js("PL.state"), "PAUSED")
        self.js("plAsk=plGoal=null;plPoll()"); self.core.calls.clear(); self.js("$('#play-fw').onclick();kodiCmd('next');0"); time.sleep(.6); self.assertEqual(self.ctl(), [("next", None)])
        self.video(held=True); self.js("for(let i=0;i<3;i++)$('#play-fw').onclick();0"); time.sleep(.6); self.assertEqual(self.ctl(), [("seek", 630)])

    def test_dragging_the_video_shows_where_it_will_land(self):
        self.video(); go = lambda e: self.js(f"(b=>{{b.value=500;b.dispatchEvent(new Event('{e}'))}})($('#play-pos'))"); go("input"); self.assertEqual(self.js("$('#play-t1').textContent"), "1:00:00"); self.js("plPoll()"); self.assertEqual(self.js("$('#play-t1').textContent"), "1:00:00")
        go("change"); time.sleep(.3); self.js("plPoll()"); self.assertEqual(self.js("[$('#play-t1').textContent,$('#play-pos').value]"), ["1:00:00", "500"]); self.assertEqual(self.ctl(), [("seek", 3600)])

    def test_the_reason_a_link_failed_stays_in_the_sheet(self):
        self.core.reply = {"ok": False, "error": "Refused"}; self.js("sheetOpen('#sh-link');plSend('Look: https://a.b/c now')"); self.assertEqual(self.js("$('#play-err').textContent"), "Refused"); self.assertEqual([c["url"] for c in self.core.calls if c.get("do") == "play"], ["https://a.b/c"])
        self.core.reply = {"ok": True}; self.js("plSend('https://a.b/c')"); self.assertEqual(self.js("$('#play-err').textContent"), "")

    def test_an_app_being_opened_says_so_until_the_tv_shows_it(self):
        self.js("document.querySelector('nav button[data-tab=apps]').click();window.L=['p','q'].map(id=>({id,title:id}));apply({...S,apps:L})"); n = "[...document.querySelectorAll('#apps .app span')].map(e=>e.textContent)"
        self.assertEqual(self.js("document.querySelectorAll('#apps .app')[1].click();apply({...S,apps:[L[1],L[0]]});document.querySelectorAll('#apps .app')[0].click();" + n), ["Opening…", "p"]); time.sleep(.3); self.assertEqual(sum(c.get("do") == "launch" for c in self.core.calls), 1)
        self.js("apply({...S,fg:{id:'q',title:'q'}})"); self.assertEqual(self.js(n), ["q", "p"])
        self.assertEqual(self.js("(()=>{const b=()=>document.querySelector('#apps .fg').click();b();b();return " + n + "})()")[0], "Opening…"); time.sleep(.3); self.assertEqual(self.js(n)[0], "q"); self.assertEqual(sum(c.get("do") == "launch" for c in self.core.calls), 2)

    def test_a_dead_connection_is_replaced_when_the_page_comes_back(self):
        self.js("window.old=mainEs;mainT=Date.now()-20000;document.dispatchEvent(new Event('visibilitychange'))"); self.assertTrue(self.js("mainEs!==old")); self.until("mainN>1", 3)
        self.js("mainQ=0;window.old=mainEs;mainEs.onerror();0"); self.until("!!mainEs&&mainEs!==old&&!$('#dot').className.includes('err')", 1.5)

    def test_an_old_page_loads_again_when_nobody_uses_it(self):
        self.js("window.mark=1;S.page='other';pgNew()"); self.assertEqual(self.js("window.mark"), 1); self.js("pgT=Date.now()-30000;sheetOpen('#sh-link');pgNew()"); time.sleep(.5); self.assertEqual(self.js("window.mark"), 1)
        self.js("sheetClose('#sh-link');fClip={op:'move',p:[]};0"); time.sleep(.5); self.js("pgT=Date.now()-30000;pgNew()"); time.sleep(.3); self.assertEqual(self.js("window.mark"), 1); self.js("fClip=null;pgT=Date.now()-30000;S.page='other';pgNew();0"); self.until("window.mark===undefined&&document.readyState==='complete'&&!!S", 6); self.assertTrue(self.js("S.page===PAGE"))

    def test_the_arrow_does_not_end_the_film_of_the_tv(self):
        self.js("kLink=()=>{};document.querySelector('nav button[data-tab=kodi]').click();window.st=tv=>({kind:'play',title:'',path:'',head:'',body:'',focus:'',busy:false,dlg:false,n:0,cur:0,btns:[],lists:[],buttons:[],trail:[],play:{title:'F',pos:1,dur:9,paused:false,buf:false,tv}});window.k=tv=>kApply({on:true,app:'on',g:9,msg:[0,''],items:{},st:st(tv)},true);0"); hid = "$('#k-up').classList.contains('hide')"
        self.js("k(true)"); self.assertTrue(self.js(hid)); self.js("k(false)"); self.assertFalse(self.js(hid)); self.assertFalse(self.js("kWaits()")); self.js("kSt.busy=true;kSt.play=null"); self.assertTrue(self.js("kWaits()")); self.js("kWaT=Date.now()-301000"); self.assertFalse(self.js("kWaits()"))

    def test_lock_screen_card(self):
        self.js("window.M=navigator.mediaSession;window.H={};M.setActionHandler=(k,f)=>{H[k]=f};apply({...S,apps:[{id:'x',title:'Netflix'}],fg:{id:'x',title:'Netflix'}})"); self.assertFalse(self.js("$('#ls-row').classList.contains('hide')||lkRun||!!M.metadata"))
        self.cdp("Runtime.evaluate", expression="$('#ls-on').click()", userGesture=True); self.until("lkRun&&!!M.metadata", 4); self.assertEqual(self.js("[M.metadata.title,M.metadata.artist,M.playbackState]"), ["Netflix", "TV volume: 9", "playing"]); self.core.calls.clear()
        self.js("H.nexttrack()"); time.sleep(.3); self.assertEqual([c["name"] for c in self.core.calls if c.get("do") == "key"], ["VOLUMEUP"] * 2); self.js("AP.play='playing';H.pause();0"); time.sleep(.3); self.assertEqual([c["cmd"] for c in self.core.calls if c.get("do") == "media"], ["pause"]); self.assertEqual(self.js("M.playbackState"), "paused")
        self.js("apply({...S,volume:12})"); time.sleep(.1); self.assertEqual(self.js("M.metadata.artist"), "TV volume: 12"); self.video(); time.sleep(.1); self.assertEqual(self.js("M.metadata.title"), "Film"); self.js("H.seekto({seekTime:900});0"); time.sleep(.3); self.assertEqual(self.ctl(), [("seek", 900)])
        self.js("apply({...S,state:'err',status:'Reconnecting',fg:null})"); time.sleep(.1); self.assertEqual(self.js("[lkRun,M.metadata.artist]"), [True, "Reconnecting"]); self.js("apply({...S,state:'ok',fg:{id:'x',title:'X'}})"); time.sleep(.1); self.assertEqual(self.js("M.metadata.artist"), "TV volume: 12")
        self.js("lkA.pause()"); time.sleep(.2); self.assertTrue(self.js("lkCut&&!M.metadata&&H.pause===null")); self.cdp("Runtime.evaluate", expression="document.body.click()", userGesture=True); self.until("lkRun&&!!M.metadata", 3)
        self.js("apply({...S,state:'off'})"); time.sleep(.1); self.assertTrue(self.js("lkA.paused&&!M.metadata&&!lkRun"))

    def test_every_tap_answers_at_once(self):
        slow = "window.hold=[];fetch=(u,o)=>new Promise(r=>hold.push(Object.assign(r,{b:String(o&&o.body)})));"; done = "for(const r of hold)r(new Response(JSON.stringify({ok:false})));hold=[];new Promise(r=>setTimeout(r,60))"; self.js("window.real=fetch;" + slow + "apply({...S,apps:[{id:'n',title:'N',icon:0}]});document.querySelector('nav [data-tab=apps]').click()")
        app = "document.querySelector('#apps .app span').textContent"; self.js("for(let i=0;i<2;i++)document.querySelector('#apps .app').click()"); self.assertEqual(self.js(f"[{app},hold.filter(r=>r.b.includes('launch')).length]"), ["Opening…", 1]); self.js(done); self.assertEqual(self.js(app), "N")
        go = "[$('#go').textContent,$('#go').disabled]"; self.js("$('#go').click()"); self.assertEqual(self.js(go), ["Starting…", True]); self.js("apply(S)"); self.assertEqual(self.js(go), ["Starting…", True]); self.js(done); self.assertEqual(self.js(go), ["Start casting", False])
        self.js("$('#go').click();apply({...S,cast:{running:true,stopping:false,info:''}})"); self.assertEqual(self.js(go), ["Stop casting", False]); self.js("$('#k-short').children[2].click()"); self.assertTrue(self.js("document.querySelector('#p-kodi .kbar').classList.contains('busy')")); self.js("fetch=real;0")

    def test_the_last_row_never_starts_behind_the_tabs(self):
        self.js("setInterval=()=>0;nowBar1=()=>{};0"); end = "(e=>$('nav').getBoundingClientRect().top-e.getBoundingClientRect().bottom)"
        for tab, last, main, least in (("ctl", "$('#ctlq')", "$('#dpad')", 112), ("mouse", "$('#p-mouse .quick')", "$('#pad2')", 120)):
            self.js(f"document.querySelector('nav [data-tab={tab}]').click()")
            for w, h in ((320, 568), (360, 640), (375, 667), (390, 763), (440, 900)):
                self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=True)
                for look in ("true", "false"):
                    for kb in ("true", "false"):
                        self.js(f"(async()=>{{document.documentElement.classList.toggle('lg',{look});apply({{...S,apps:[{{id:'x',title:'X',icon:0}}],kb:{{focus:{kb},type:'text'}}}});scrollTo(0,0);await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))}})()")
                        self.assertTrue(self.js(f"!$('#kbchip').classList.contains('hide')==={kb}&&!$('#tvrow').classList.contains('hide')")); self.assertGreaterEqual(self.js(end + f"({last})"), 0, (tab, w, h, look, kb)); self.assertGreaterEqual(self.js(main + ".offsetHeight"), least)
        self.js("$('#pc-box0').classList.remove('hide');$('#pc-info').classList.remove('hide');$('#pc-info').textContent='Code';0"); self.until(end + "($('#p-mouse .quick'))>=0", 3); self.js("$('#pc-auth').classList.remove('hide')"); self.until(end + "($('#p-mouse .quick'))>=0", 3)

    def test_the_back_arrow_only_leads_to_where_the_person_came_from(self):
        st = "[Object.keys(sheetEl).join(),!$(Object.keys(sheetEl)[0]+' .bk').classList.contains('hide')]"; tap = lambda q: self.js(f"$('{q}').click()"); steps = self.js("history.length")
        self.no_poll(); self.js("sheetOpen('#sh-sub')"); self.assertEqual(self.js(st), ["#sh-sub", False]); self.js("sheetClose('#sh-sub')"); time.sleep(.3); tap("#h-net"); self.assertEqual(self.js(st), ["#net-sheet", False]); tap("#net-scr"); self.assertEqual(self.js(st), ["#sh-scr", True])
        tap("#sh-scr .bk"); self.assertEqual(self.js(st), ["#net-sheet", False]); tap("#net-scr"); tap("#sh-scr .x"); time.sleep(.3); self.assertEqual(self.js("[Object.keys(sheetEl).length,history.state&&history.state.sheet||'']"), [0, ""]); self.assertLessEqual(self.js("history.length"), steps + 1)

    def test_renaming_can_go_back_to_the_card_of_the_file(self):
        self.files(); self.js("$('.frow').click()"); self.until("!!sheetEl['#sh-file']"); self.js("fAskName('Rename','a.txt','Save',()=>0)"); self.js("$('#sh-fname .bk').click()"); self.assertTrue(self.js("!!sheetEl['#sh-file']&&fCurI&&fCurI.n==='a.txt'")); self.js("sheetClose('#sh-file')"); self.assertIsNone(self.js("fCurI"))

    def test_a_sheet_that_ended_is_not_a_way_back(self):
        self.no_poll(); self.js("sheetOpen('#sh-kplay');sheetOpen('#sh-sub')"); self.assertFalse(self.js("$('#sh-sub .bk').classList.contains('hide')")); self.js("sheetClose('#sh-kplay')"); self.assertTrue(self.js("$('#sh-sub .bk').classList.contains('hide')&&!!sheetEl['#sh-sub']"))

    def test_a_closed_sheet_goes_down_and_a_new_one_does_not_blink(self):
        c = lambda i: self.js(f"[...$('{i}').classList].filter(x=>['hide','out','sw'].includes(x))"); self.js("sheetOpen('#net-sheet')"); self.assertEqual(c("#net-sheet"), []); self.js("sheetOpen('#sh-scr')"); self.assertEqual([c("#net-sheet"), c("#sh-scr")], [["hide"], ["sw"]])
        self.js("sheetClose('#sh-scr')"); self.assertEqual(c("#sh-scr"), ["out", "hide"]); self.until("getComputedStyle($('#sh-scr')).display==='none'", 2)

    def test_back_of_android_goes_one_step_at_a_time(self):
        self.cdp("Network.setUserAgentOverride", userAgent="Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36"); self.js("history.replaceState(null,'',location.pathname+'?t='+encodeURIComponent(T)+'#set')"); self.cdp("Page.reload"); time.sleep(.5); self.until("document.readyState==='complete'&&window.__s==='ready'&&!!S")
        self.assertEqual(self.js("[CW,tab,!!cwW]"), [True, "ctl", False], "settings is never the first screen"); back = lambda: self.js("cwW.close();0"); at = lambda: self.js("[tab,Object.keys(sheetEl).join(),!!cwW]"); n = self.js("history.length")
        self.js("document.querySelector('nav [data-tab=apps]').click();$('#h-set').click();document.querySelector('[data-sheet=sh-look]').click()"); self.assertEqual(at(), ["set", "#sh-look", True]); back(); self.assertEqual(at(), ["set", "", True]); back(); self.assertEqual(at(), ["apps", "", False])
        self.js("$('#h-net').click();$('#net-scr').click()"); back(); self.assertEqual(at(), ["apps", "#net-sheet", True]); back(); self.assertEqual(at(), ["apps", "", False])
        self.files(); self.js("fLoad('')"); self.js("reply.find={ok:true,items:[],more:false};$('#f-q').value='x';fFind()"); self.assertEqual(at(), ["files", "", True]); back(); self.until("$('#f-q').value===''&&!cwW"); self.js("fLoad('/h/docs')")
        self.js("fSelOn()"); back(); self.assertEqual(self.js("[fSel,fP]"), [None, "/h/docs"]); back(); self.until("fP==='/h'"); self.js("fCr.length=1"); back(); self.until("fP===''"); self.assertEqual(at(), ["files", "", False]); self.assertEqual(self.js("history.length"), n)
        self.js("kLink=()=>{};document.querySelector('nav [data-tab=kodi]').click();window.st={kind:'list',title:'Movies',path:'',head:'',body:'',focus:'',busy:false,play:null,dlg:false,home:false,n:1,cur:0,lists:[],btns:[]};window.kd=o=>kApply({on:true,app:'on',g:'g',msg:[0,''],items:{0:['A','','','d',{}]},st:{...st,...o}},true);kes={close(){}};kd({})"); self.core.calls.clear(); back(); time.sleep(.3)
        self.assertEqual([c.get("name") for c in self.core.calls if c.get("cmd") == "act"], ["back"]); self.js("kd({home:true})"); self.assertEqual(at(), ["kodi", "", False])

    def test_the_tabs_come_back_when_the_phone_keyboard_closes(self):
        self.js("document.querySelector('nav [data-tab=apps]').click();document.body.classList.add('typing');window.vh=innerHeight-300;Object.defineProperty(visualViewport,'height',{get:()=>vh});isTxt.call;visualViewport.dispatchEvent(new Event('resize'));0"); on = "document.body.classList.contains('typing')"
        self.assertTrue(self.js(on)); self.js("vh=innerHeight;visualViewport.dispatchEvent(new Event('resize'));0"); self.assertFalse(self.js(on))

    def test_app_search_ignores_accents_and_offers_the_computer(self):
        find = lambda q: self.js(f"$('#q').value={q!r};$('#q').oninput();[...$('#apps').children].map(e=>e.textContent)"); self.js("apply({...S,apps:[{id:'a',title:'Configurações',icon:0},{id:'b',title:'Netflix',icon:0,fav:true}]});document.querySelector('nav [data-tab=apps]').click()")
        self.assertEqual(find("configuracoes"), ["Configurações"]); self.assertEqual(find("zzz"), ["No TV app with this name"]); self.js("$('#pw-pc').classList.remove('hide')"); self.assertEqual(find("zzz"), ["No TV app with this name", "Search on the computer"])
        self.core.pc_action = lambda d: {"ok": True, "apps": [], "favs": [], "wins": []}; self.js("$('#apps .li').click()"); self.until("$('#wins-u').value==='zzz'"); self.js("sheetClose('#sh-wins')"); self.assertEqual(sum("Hold an app" in t for t in find("")), 1)

    def test_the_receiver_in_use_asks_on_the_page(self):
        sent = lambda: (time.sleep(.3), [c["on"] for c in self.core.calls if c.get("do") == "airrx"])[1]; hid = "$('#rx-ask').classList.contains('hide')"; self.js("window.R={ok:true,on:true,running:true,name:'PC',pin:false,device:'Phone',error:''};apply({...S,airrx:R});$('#rx-on').click()")
        self.assertFalse(self.js(hid)); self.assertEqual([sent(), self.js("$('#rx-on').checked")], [[], True]); self.js("$('#rx-keep').click()"); self.assertTrue(self.js(hid)); self.js("$('#rx-on').click();$('#rx-kill').click()"); self.assertEqual(sent(), [False]); self.assertTrue(self.js(hid))

    def test_several_files_go_to_the_trash_with_a_second_tap(self):
        self.files(); self.js("reply.trash={ok:true,undo:'u',n:2};hold.trash=new Promise(r=>window.free=r);fSelOn();fSel.add('/h/docs/a.txt');fSel.add('/h/docs/b.txt');fBar();window.B=()=>$('#f-bar .danger')"); n = "asked.filter(d=>d.cmd==='trash').length"
        self.assertEqual(self.js("B().textContent"), "Trash"); self.js("B().click();0"); self.assertEqual(self.js("B().textContent"), "Tap again"); self.assertEqual(self.js(n), 0); time.sleep(.5); self.js("B().click();0"); self.assertEqual(self.js(n), 1); self.assertTrue(self.js("!B()&&$('#f-bar').textContent.startsWith('Moving to the Trash')"))
        self.js("free();0"); self.until("$('#f-bar').textContent.includes('Undo')")

    def test_the_first_files_screen_searches_the_home_folder(self):
        self.files(); self.js("fLoad('')"); self.assertFalse(self.js("$('#f-q').classList.contains('hide')")); self.js("reply.find={ok:true,items:[{n:'a.txt',k:'text',s:1,m:1700000000,p:'/h/a.txt',in:''}],more:false};$('#f-q').value='a';fFind()"); self.assertEqual(self.js("[asked.at(-1).p,$('#f-list').children.length]"), ["/h", 1])
        self.js("$('.frow').click()"); self.until("!!sheetEl['#sh-file']"); self.assertEqual(self.js("$('#sh-file .shh b').textContent"), "a.txt"); self.js("sheetClose('#sh-file')"); time.sleep(.3); self.js("fLoad(fP,'keep')"); time.sleep(.3); self.assertEqual(self.js("$('#f-list').children.length"), 1); self.js("$('#f-q').value='';fFind()"); self.until("!$('#f-list')||!$('#f-list').querySelector('.frow')")

    def test_every_input_is_one_tap_away_in_its_sheet(self):
        self.js("apply({...S,screen:{pc:true,on:false,back:''},inputs:[{id:'HDMI_1',label:'PC',pc:true,on:false},{id:'HDMI_2',label:'HDMI 2',pc:false,on:false}]})"); shut = "$('#sh-snd').classList.contains('hide')"
        sent = lambda: [(c["do"], c.get("id") or c.get("show")) for c in self.core.calls if c.get("do") in ("input", "screen")]
        tap = lambda n: (self.js("$('#q-inp').click()"), self.assertFalse(self.js(shut)), self.js(f"$('#inp').children[{n}].click()"), self.until(shut), time.sleep(.2))
        tap(1); self.assertEqual(sent(), [("input", "HDMI_2")]); tap(0); self.assertEqual(sent()[1:], [("input", "HDMI_1")]); self.assertEqual(self.js("tab"), "ctl")      # nothing starts selected, so the first one works too
        self.js("apply({...S,inputs:S.inputs.map(i=>({...i,on:i.id==='HDMI_2'}))})"); self.assertEqual(self.js("$('#inp [aria-current]').textContent"), "HDMI 2On the TV now"); tap(1); self.assertEqual(len(sent()), 2)
        self.js("$('#t-ctl').click();apply({...S,screen:{pc:true,on:false,back:''}});$('#q-pc').click()"); self.until("tab==='mouse'&&$('#q-pc').classList.contains('hide')"); self.assertEqual(sent()[2:], [("screen", "pc")])
        self.core.reply = {"ok": False, "error": "no"}; self.js("$('#q-inp').click();$('#inp').children[0].click()"); time.sleep(.4); self.assertFalse(self.js(shut)); self.js("apply({...S,inputs:[]})"); self.assertTrue(self.js("$('#inp-box').classList.contains('hide')"))

    def test_page_works_with_storage_blocked(self):
        self.cdp("Page.enable"); self.cdp("Page.addScriptToEvaluateOnNewDocument", source="window.fresh=1;for(const k of ['localStorage','sessionStorage'])Object.defineProperty(window,k,{get(){throw new DOMException('blocked','SecurityError')}})")
        self.cdp("Page.navigate", url=f"http://127.0.0.1:{self.web.port}/?t={self.TOKEN}&again=1"); self.until("window.fresh===1&&window.__s==='ready'&&!!S&&S.state==='ok'"); self.js("$('#k-view').onclick()")

    def test_page_in_portuguese(self):
        with mock.patch.object(i18n, "LANG", "pt-BR"): self.cdp("Page.navigate", url=f"http://127.0.0.1:{self.web.port}/?t={self.TOKEN}&again=1"); self.until("window.__s==='ready'&&LANG==='pt-BR'&&!!S&&S.state==='ok'")
        self.assertEqual(self.js("[$('#h-net b').textContent,$('#sh-kb').getAttribute('aria-label'),$('#kb').placeholder,$('#m-sensl').textContent,fN2(1),fN2(2),fSz(1500000),tr('{n} item',{n:'{n}'})]"), ["TV LG", "Escrever na TV", "Digite aqui", "1,5×", "1 item", "2 itens", "1,5 MB", "{n} item"])

    def test_every_text_has_a_translation(self):
        page = (webui.WEB_DIR / "index.html").read_text(); body, code = page.split("<body>", 1)[1].split("<script>", 1); used = set(re.findall(r'\btr\("([^"]+)"', code)) | {t for p in re.findall(r'\btrn\("([^"]+)","([^"]+)"', code) for t in p}
        static = {t.strip() for t in re.findall(r">([^<>]+)<", re.sub(r"<!--.*?-->", "", body))} | set(re.findall(r'\b(?:title|aria-label|placeholder|data-t|alt)="([^"]+)"', body)); have = i18n.texts("pt-BR", "web")
        self.assertEqual({t for t in static if re.search(r"[a-z]{2}", t)} - set(have) - {"Enter", "Esc"}, set()); self.assertEqual(used - set(have), set()); self.assertEqual(set(have) - used - static, set())
        fields = lambda t: sorted(re.findall(r"\{(\w+)\}", t)); self.assertEqual([k for k, v in have.items() if fields(k) != fields(v)], [])


class PcKeyboardTest(PageTest):
    """Keys sent to the computer. The real page only sends them by HTTPS, so this one is a copy without that check."""
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory())); shutil.copytree(webui.WEB_DIR, d, dirs_exist_ok=True); page = (d / "index.html").read_text(); guard = 'const pcDo=o=>location.protocol==="https:"?'
        self.assertEqual(page.count(guard), 1); (d / "index.html").write_text(page.replace(guard, "const pcDo=o=>true?").replace('!document.hidden&&location.protocol==="https:"&&mTo', "!document.hidden&&mTo").replace('const pw=location.protocol==="https:"&&', "const pw=").replace('const pcWin=async()=>{if(location.protocol!=="https:"||', "const pcWin=async()=>{if(")); self.enterContext(mock.patch.object(webui, "WEB_DIR", d))
        super().setUp()

    def keys(self):
        self.js("pcQ.then(()=>0)"); r = [(c.get("name") or c.get("insert") or ("enter" if c.get("enter") else c.get("delete")), c.get("mods", [])) for c in self.core.calls if c.get("do") in ("key", "text")]; self.core.calls.clear(); return r

    def test_modifiers(self):
        press = "(t=>[...document.querySelectorAll('#pcbox button,#cutbox button')].find(b=>b.textContent===t).click())"
        self.js(f"{press}('Ctrl');{press}('F5');{press}('F5')"); self.assertEqual(self.keys(), [("f5", ["ctrl"]), ("f5", [])])
        self.js(f"{press}('Ctrl');{press}('Ctrl');{press}('Shift');{press}('Home');{press}('End');{press}('Ctrl');{press}('End')"); self.assertEqual(self.keys(), [("home", ["ctrl", "shift"]), ("end", ["ctrl"]), ("end", [])])
        self.js(f"{press}('Ctrl');$('#pc-kb').value='c';$('#pc-kb').oninput({{isComposing:true}})"); self.assertEqual(self.js("$('#pc-kb').value"), ""); self.js("$('#pc-kb').value='hi';pcDiff()"); self.assertEqual(self.keys(), [("c", ["ctrl"]), ("hi", [])])
        self.js(f"{press}('Ctrl');$('#pc-kb').value='h';pcDiff()"); self.assertEqual(self.keys(), [("backspace", ["ctrl"])])
        self.js(f"{press}('Alt');$('#pc-kb').onkeydown({{key:'Enter',preventDefault(){{}}}});{press}('Ctrl');{press}('Copy');{press}('F1')"); self.assertEqual(self.keys(), [("enter", ["alt"]), ("copy", []), ("f1", [])])
        self.js(f"{press}('Ctrl');{press}('Ctrl');sheetEnd['#sh-pckb']()"); self.assertEqual(self.js("pcMods().length+document.querySelectorAll('#pc-mods .on').length"), 0)

    def test_closing_a_window_names_it_and_waits_for_a_second_tap(self):
        win = [{"id": "1", "t": "Mail", "app": "firefox", "on": True}]; self.core.pc_action = lambda d: (self.core.calls.append(d), {"ok": True, "wins": win, "auth": True})[1]; b = "$('#pc-close')"; closed = lambda: [c for c in self.core.calls if c.get("name") == "close"]
        self.js("window.pcWin0=S;S.screen={pc:true,on:true,back:''};sheetOpen('#sh-cut')"); self.js(b + ".click()"); self.until("$('#pc-cw').textContent==='Close on the computer: “Mail”?'"); self.assertEqual(self.js(b + ".textContent"), "Tap again"); self.assertEqual(closed(), []); time.sleep(.4)
        self.js(b + ".click()"); self.until("$('#sh-cut').classList.contains('hide')"); self.assertEqual(len(closed()), 1); self.assertEqual(self.js("$('#pc-cw').textContent"), ""); self.js("sheetOpen('#sh-cut');" + b + ".click()"); time.sleep(.5); win[0] = {**win[0], "id": "2"}; self.js(b + ".click()"); time.sleep(.4); self.assertEqual(len(closed()), 1)

    def compose(self, *words, field="#pc-kb"):
        self.js(f"document.querySelector('{field}').focus()")
        for w in words: self.cdp("Input.imeSetComposition", text=w, selectionStart=len(w), selectionEnd=len(w))

    def test_composed_words(self):
        self.js("sheetOpen('#sh-pckb')"); ctrl = "$('#pc-mods').children[0].click()"
        self.compose("h", "hey"); self.cdp("Input.insertText", text="hey "); self.assertEqual(self.keys(), [("hey ", [])])
        self.js("pcClear()"); self.compose("hey"); self.js(ctrl); self.compose("heyy"); self.assertEqual(self.keys(), [("hey", []), ("y", ["ctrl"])])
        self.js("$('#pc-kb').blur();pcClear();pcModOff()"); self.keys(); self.compose("hey"); self.js("$('#pc-keys').children[3].click()"); self.assertEqual(self.keys(), [("hey", []), ("enter", [])])

    def test_composed_words_reach_the_tv(self):
        self.js("sheetOpen('#sh-kb')"); self.compose("hey", field="#kb"); self.cdp("Input.insertText", text="hey "); self.js("kbQ.then(()=>0)"); self.assertEqual([c.get("insert") for c in self.core.calls if c.get("do") == "text"], ["hey "])

    def test_whole_words_with_a_modifier(self):
        self.js("$('#pc-mods').children[2].click();$('#pc-kb').value='café';pcDiff()"); self.assertEqual(self.keys(), [("CAFÉ", [])]); self.assertEqual(self.js("pcMods().length"), 0)
        self.js("pcClear();$('#pc-mods').children[0].click();$('#pc-kb').value='hello';pcDiff()"); self.assertEqual(self.keys(), [("hello", [])])

    def test_password_mode(self):
        kind = "$('#pc-kb').type"; self.js("sheetOpen('#sh-pckb');$('#pc-pw').click();$('#pc-kb').value='x1';pcDiff()"); self.assertEqual(self.js(kind), "password"); self.assertEqual(self.keys(), [("x1", [])])
        self.js("$('#pc-kb').onkeydown({key:'Enter',preventDefault(){}})"); self.assertEqual(self.js("$('#pc-kb').value+" + kind), "password"); self.js("$('#pc-kb').value='x';sheetClose('#sh-pckb')"); self.until(kind + "==='text'&&!$('#pc-kb').value")

    def focus_kind(self):
        """The computer side of the detection: changes `now` and the page is told."""
        now = {"kind": 0, "on": True}; self.seen = []

        def take(d):
            if d.get("do") != "pwfocus": self.core.calls.append(d); return {"ok": True}
            self.seen.append(d["kind"]); end = time.time() + 1
            while now["kind"] == d["kind"] and time.time() < end: time.sleep(.02)
            return {"ok": True, "pw": now["kind"] == 1, **now}
        self.core.pc_action = take; self.js("document.querySelector('nav [data-tab=mouse]').click();setTarget('pc')"); return now

    def test_password_field_is_detected(self):
        kind = "$('#pc-kb').type"; now = self.focus_kind()
        self.js("sheetOpen('#sh-pckb');$('#pc-kb').value='amy';pcDiff()"); time.sleep(.3); self.assertEqual(self.js(kind), "text"); now["kind"] = 1; self.until(kind + "==='password'"); self.assertEqual(self.js("$('#pc-kb').value"), "")
        self.js("$('#pc-pw').click()"); time.sleep(1.3); self.assertEqual(self.js(kind), "text"); now["kind"] = 0; time.sleep(.3); now["kind"] = 1; self.until(kind + "==='password'"); self.assertTrue(self.js("$('#pc-pwd').checked"))
        self.js("$('#pc-pw').click()"); hide = "Object.defineProperty(document,'hidden',{value:%s,configurable:true});document.dispatchEvent(new Event('visibilitychange'))"
        self.js(hide % "true"); self.js(hide % "false"); time.sleep(.5); self.assertEqual(self.js(kind), "text"); self.js(hide % "true"); now["kind"] = 0; self.js("pcPw(true)"); self.js(hide % "false"); self.until(kind + "==='text'")
        self.js("window.cut=0;window._f=fetch;fetch=(u,o)=>{if(o&&o.signal)o.signal.addEventListener('abort',()=>cut++);return _f(u,o)};for(let i=0;i<5;i++)pwWatch();0"); self.assertEqual(self.js("cut"), 4)
        self.js("sheetClose('#sh-pckb');document.querySelector('nav [data-tab=kodi]').click()"); time.sleep(1.3); n = len(self.seen); time.sleep(1.2); self.assertEqual(len(self.seen), n)

    def test_the_keyboard_button_tells_that_a_field_waits(self):
        label = "$('#q-kb').textContent+$('#q-kb').classList.contains('offer')"; now = self.focus_kind(); self.assertEqual(self.js(label), "Keyboardfalse")
        now["kind"] = 2; self.until(label + "==='Type heretrue'"); now["kind"] = 1; self.until(label + "==='Passwordtrue'"); self.js("$('#q-kb').disabled=false;$('#q-kb').click()"); self.assertEqual(self.js("document.activeElement.id+$('#pc-kb').type"), "pc-kbpassword")
        now["kind"] = 0; self.until(label + "==='Keyboardfalse'"); self.assertEqual(self.js("$('#pc-kb').type"), "text"); now["on"] = False; now["kind"] = 2; time.sleep(.5); n = len(self.seen); time.sleep(1.3); self.assertEqual(len(self.seen), n)

    TOUCH = """window.T1=(type,...ps)=>{const L=ps.map(([id,x,y])=>new Touch({identifier:id,target:pad,clientX:x,clientY:y}));pad.dispatchEvent(new TouchEvent(type,{cancelable:true,bubbles:true,touches:L,targetTouches:L,changedTouches:L}))};
    window.G=(a,b,n=12)=>{T1('touchstart',...a);for(let k=1;k<=n;k++)T1('touchmove',...a.map((p,i)=>[p[0],p[1]+(b[i][1]-p[1])*k/n,p[2]+(b[i][2]-p[2])*k/n]));T1('touchend')};window.pans=0;const _p=mPan;mPan=(x,y)=>{pans+=Math.hypot(x,y);_p(x,y)};0"""

    def test_a_failed_request_does_not_delay_the_password_field(self):
        now = self.focus_kind(); ok = self.core.pc_action; self.core.pc_action = lambda d: {"ok": False}; self.js("pwStop();pwWatch();0"); time.sleep(.5); self.core.pc_action = ok; now["kind"] = 1
        self.js("$('#q-kb').disabled=false;$('#q-kb').click()"); self.until("$('#pc-kb').type==='password'", 2)

    def test_a_mouse_on_the_touchpad_keeps_the_text_field_and_the_page_its_place(self):
        self.js("document.querySelector('nav [data-tab=mouse]').click();setTarget('pc');document.body.style.minHeight='1400px';scrollTo(0,60);$('#q-kb').disabled=false;$('#q-kb').click()"); time.sleep(.4); x, y = self.js("(r=>[r.x+r.width/2,r.y+r.height/2])(pad.getBoundingClientRect())")
        for t in ("mousePressed", "mouseReleased"): self.cdp("Input.dispatchMouseEvent", type=t, x=x, y=y, button="left", clickCount=1)
        self.assertEqual(self.js("document.activeElement.id"), "pc-kb"); self.js("scrollTo(0,0);sheetClose('#sh-pckb')"); time.sleep(.3); self.assertEqual(self.js("scrollY"), 60)

    def test_two_fingers_scroll_or_enlarge_never_both(self):
        self.js("document.querySelector('nav [data-tab=mouse]').click();setTarget('pc')"); self.js(self.TOUCH.replace("const _p", "window._p")); self.keys()
        def did(a, b): self.js(f"pans=0;G({a},{b})"); time.sleep(.1); return [k for k, m in self.keys()], self.js("pans") > 0
        self.assertEqual(did("[[1,150,300],[2,200,300]]", "[[1,110,300],[2,240,300]]"), (["zoomin"] * 5, False))       # both apart
        self.assertEqual(did("[[1,150,300],[2,200,300]]", "[[1,150,300],[2,265,300]]"), (["zoomin"] * 4, False))       # the thumb stays
        self.assertEqual(did("[[1,100,300],[2,250,300]]", "[[1,140,300],[2,210,300]]"), (["zoomout"] * 4, False)); self.assertEqual(did("[[1,190,300],[2,200,300]]", "[[1,1,300],[2,389,300]]")[0], ["zoomin"] * 6)
        for b in ("[[1,150,220],[2,210,226]]", "[[1,150,360],[2,214,372]]", "[[1,80,300],[2,128,300]]"): self.assertEqual(did("[[1,150,300],[2,200,300]]", b), ([], True), b)
        self.js("mStop();window.cl=[];mClick=c=>cl.push(c);G([[1,150,300],[2,200,300]],[[1,151,300],[2,201,301]],2)"); self.assertEqual(self.js("cl"), ["back"]); self.js("cl=[];G([[1,150,300],[2,200,300]],[[1,120,300],[2,230,300]],3)"); self.assertEqual(self.js("cl"), [])
        self.js("cl=[];T1('touchstart',[1,150,300],[2,200,300]);T1('touchmove',[1,110,300],[2,240,300]);T1('touchend',[1,110,300]);T1('touchstart',[1,110,300],[3,240,300]);pans=0;for(let y=300;y>200;y-=10)T1('touchmove',[1,110,y],[3,240,y]);T1('touchend')"); self.assertTrue(self.js("pans>0&&!cl.length")); self.keys()      # after a pinch, scrolls without lifting everything
        self.js("pans=0;T1('touchstart',[1,150,300],[2,200,300]);T1('touchmove',[1,110,300],[2,240,300]);T1('touchstart',[1,110,300],[2,240,300],[3,200,400]);for(let x=240;x<330;x+=10)T1('touchmove',[1,110,300],[2,x,300],[3,200,400]);T1('touchend')"); self.assertEqual(self.js("pans"), 0); self.keys()
        self.js("mHeld='lock';T1('touchstart',[1,100,300]);T1('touchmove',[1,130,300]);T1('touchstart',[1,130,300],[2,200,300]);for(let x=130;x>20;x-=10)T1('touchmove',[1,x,300],[2,200,300]);T1('touchend');mHeld=''"); self.assertEqual(self.keys(), [])
        self.js("setTarget('tv')"); self.keys(); self.assertEqual(did("[[1,150,300],[2,200,300]]", "[[1,110,300],[2,240,300]]")[0], [])

    def test_pointer_curve(self):
        run = lambda px, ms, hz: self.js(f"(()=>{{const o={{}},n=Math.round({ms}*{hz}/1000),d={px}/n;let s=0;for(let i=1;i<=n;i++)s+=d*mCurve(o,d,0,1000+i*1000/{hz});return s}})()")
        self.assertLess(run(13, 400, 60), 13); self.assertGreater(run(280, 200, 60), 900)
        for px, ms in ((13, 400), (100, 300), (280, 200)): a, b = run(px, ms, 60), run(px, ms, 120); self.assertLess(abs(a - b) / a, .08, (px, a, b))
        self.assertAlmostEqual(self.js("gain(10,0)"), 2); self.assertEqual(self.js("mCurve({ct:5,cv:0},0,0,5)<sens"), True)

    def test_the_touchpad_works_above_the_keyboard(self):
        self.js("document.querySelector('nav [data-tab=mouse]').click()"); self.js(self.TOUCH.replace("const _p", "window._p")); box = "(r=>[r.left,r.top,r.right,r.bottom].map(Math.round))"
        for w, h, kb, least in ((390, 844, 335, 280), (375, 667, 304, 190), (320, 568, 253, 150), (844, 390, 209, 70)):
            self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=True); self.js("setTarget('pc');$('#q-kb').disabled=false;$('#q-kb').click()"); time.sleep(.4); self.js(f"document.documentElement.style.setProperty('--kbh','{kb}px');document.body.classList.add('typing');pcDock();document.body.classList.remove('nopad')"); time.sleep(.2)
            p, sh = self.js(box + "($('#pad2').getBoundingClientRect())"), self.js(box + "($('#sh-pckb .shp').getBoundingClientRect())"); self.assertGreaterEqual(p[3] - p[1], least, w); self.assertLessEqual(p[3], sh[1], w); self.assertEqual(sh[3], h - kb); self.assertGreaterEqual(p[0], 0)
            self.assertEqual(self.js(f"document.elementFromPoint({w // 2},{(p[1] + p[3]) // 2}).closest('#pad2')!==null"), True); self.assertEqual(self.fits("#pcbox"), [], w); self.assertEqual(self.js("[...document.querySelectorAll('#pcbox button')].filter(b=>b.offsetParent).length"), 9)
            self.js(f"G([[1,{w // 2},{p[1] + 20}]],[[1,{w // 2 + 40},{p[1] + 40}]])"); self.assertEqual(self.js("document.activeElement.id+Object.keys(sheetEl)"), "pc-kb#sh-pckb"); self.js(f"document.elementFromPoint(3,{sh[1] - 4}).click()"); self.assertEqual(self.js("Object.keys(sheetEl).length"), 1)
            self.js("$('#pc-x').click();document.documentElement.style.setProperty('--kbh','0px');document.body.classList.remove('typing')"); time.sleep(.4); self.assertEqual(self.js("document.body.classList.contains('dock')+getComputedStyle($('#pad2')).position"), "falserelative")

    def test_scrolling_over_a_key_sends_nothing(self):
        self.js("$('#pc-mods').children[0].click();window.k=$('#pc-keys').children[1];k.dispatchEvent(new PointerEvent('pointerdown',{button:0}));k.dispatchEvent(new PointerEvent('pointercancel'))"); time.sleep(.6); self.assertEqual(self.keys(), []); self.assertEqual(self.js("pcMods().join()"), "ctrl"); self.js("k.click()"); self.assertEqual(self.keys(), [("backspace", ["ctrl"])])

    def test_held_key_keeps_its_modifiers(self):
        self.js("$('#pc-mods').children[0].click();window.k=$('#pc-keys').children[7];k.dispatchEvent(new PointerEvent('pointerdown',{button:0}))"); [time.sleep(.1) for _ in range(60) if sum(c.get("do") == "key" for c in self.core.calls) < 3]; self.js("k.dispatchEvent(new PointerEvent('pointerup'));k.click()"); r = self.keys(); self.assertGreater(len(r), 2); self.assertEqual(set(map(str, r)), {"('right', ['ctrl'])"})

    def fits(self, box): return self.js(f"[...document.querySelectorAll('{box} button')].filter(b=>b.offsetParent&&(b.scrollWidth>b.clientWidth+1||b.offsetHeight<44)).map(b=>b.textContent)")

    def test_layout(self):
        for w, h in ((390, 844), (320, 568), (844, 390)):
            self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=True); self.js("setTarget('pc');sheetOpen('#sh-pckb')"); time.sleep(.4)
            for fn in (0, 1):
                self.assertEqual(self.fits("#pcbox"), [], (w, fn)); self.assertEqual(self.js("[...document.querySelectorAll('#pcbox button')].filter(b=>b.offsetParent).length"), 26 if fn else 14); self.js("$('#pc-fnb').click()")
            self.js("sheetOpen('#sh-cut')"); time.sleep(.4); self.assertEqual(self.fits("#cutbox"), [], w); self.js("sheetClose('#sh-cut')"); time.sleep(.4)

    def test_fn_is_off_at_each_opening(self):
        self.js("sheetOpen('#sh-pckb');$('#pc-fnb').click()"); self.assertEqual(self.js("$('#pc-fnb').getAttribute('aria-pressed')"), "true"); self.js("sheetClose('#sh-pckb')")
        self.assertEqual(self.js("$('#pc-fnb').getAttribute('aria-pressed')+$('#pc-fnb').className+$('#pcbox').className"), "falsekscr")

    def test_shortcuts_close_stay_or_lead_to_the_keyboard(self):
        press = "(t=>[...document.querySelectorAll('#cutbox button')].find(b=>b.textContent===t).click())"; is_open = "Object.keys(sheetEl).join()"
        self.js(f"sheetOpen('#sh-cut');{press}('Select all');{press}('Undo')"); self.assertEqual(self.js(is_open), "#sh-cut"); self.js(f"{press}('Copy')"); self.assertEqual(self.js(is_open), ""); self.assertEqual([k for k, m in self.keys()], ["selectall", "undo", "copy"])
        time.sleep(.3); self.js(f"sheetOpen('#sh-cut');{press}('New tab')"); self.assertEqual(self.js(is_open + "+document.activeElement.id"), "#sh-pckbpc-kb"); self.assertEqual(self.keys(), [("newtab", [])])
        self.js(f"sheetOpen('#sh-cut');{press}('Page back')"); self.assertEqual(self.keys(), [("left", ["alt"])])

    def test_copied_text_goes_both_ways(self):
        self.js("window.P={has:'one\\ntwo',ok:true};Object.defineProperty(navigator,'clipboard',{value:{readText:async()=>{if(!P.ok)throw 1;return P.has},write:async i=>{const b=await i[0].getType('text/plain');if(!P.ok)throw 1;P.got=await b.text()},writeText:async s=>{P.got=s}}});sheetOpen('#sh-cut')"); clip = lambda: [c for c in self.core.calls if c.get("do") == "clip"]; said = "$('#toast').textContent"
        self.js("$('#cl-put').onclick()"); self.assertEqual([(c["op"], c.get("text")) for c in clip()], [("paste", "one\ntwo")]); self.assertEqual(self.js(said), "Pasted on the computer"); self.assertTrue(self.js("!sheetEl['#sh-cut']")); self.core.calls.clear()
        self.core.reply = {"ok": True, "text": "from the computer", "new": True}; self.js("$('#cl-get').onclick()"); self.assertEqual(self.js("[P.got," + said + "]"), ["from the computer", "Copied to the phone"]); self.core.reply["new"] = False; self.js("$('#cl-get').onclick()"); self.assertIn("Nothing new", self.js(said))
        self.js("P.ok=false;P.got='';$('#cl-get').onclick()"); self.assertEqual(self.js("[!!sheetEl['#sh-clip'],clEl.value,clEl.readOnly]"), [True, "from the computer", True]); self.js("$('#cl-go').onclick()"); self.assertEqual(self.js("P.got"), "from the computer"); time.sleep(.4)
        self.core.calls.clear(); self.js("$('#cl-put').onclick()"); self.assertEqual(self.js("[clEl.value,clEl.readOnly]"), ["", False]); self.js("clEl.value='by hand';$('#cl-go').onclick()"); self.assertEqual([c["text"] for c in clip()], ["by hand"]); self.core.calls.clear()
        self.core.reply = {"ok": False, "error": "Refused"}; self.js("P.ok=true;$('#cl-get').onclick()"); self.assertEqual(self.js("[" + said + ",!!sheetEl['#sh-clip']]"), ["Refused", False]); self.core.reply = {"ok": True, "text": ""}; self.js("$('#cl-get').onclick()"); self.assertEqual(self.js(said), "No text is copied on the computer")

    def test_lines_pasted_in_the_field_go_whole(self):
        put = "(s=>{const d=new DataTransfer();d.setData('text/plain',s);const e=new ClipboardEvent('paste',{clipboardData:d,cancelable:true,bubbles:true});$('#pc-kb').dispatchEvent(e);return e.defaultPrevented})(%s)"
        self.js("sheetOpen('#sh-pckb')"); self.assertFalse(self.js(put % "'short'")); self.assertTrue(self.js(put % "'a\\nb'")); time.sleep(.3); self.assertEqual([c["text"] for c in self.core.calls if c.get("do") == "clip"], ["a\nb"]); self.core.calls.clear()
        real = self.core.pc_action; self.core.pc_action = lambda d: (time.sleep(.3) if d.get("do") == "clip" else None, real(d))[1]; self.js("const k=$('#pc-kb');k.value='hello world';pcDiff();k.setSelectionRange(5,6)"); self.js(put % "'a\\nb'"); self.js(put % "'c\\nd'"); self.js("pcKey('enter')"); self.js("pcQ.then(()=>0)"); time.sleep(.2)
        self.assertEqual([(c["do"], c.get("text") or c.get("name") or [c.get("delete", 0), c.get("insert", "")]) for c in self.core.calls if c.get("do") in ("clip", "text", "key")], [("text", [0, "hello world"]), ("text", [6, ""]), ("clip", "a\nb"), ("text", [0, "world"]), ("clip", "c\nd"), ("key", "enter")])
        self.js("pcPw(true)"); self.assertFalse(self.js(put % "'a\\nb'"))

    def test_pinned_shortcuts_stay_open_under_the_touchpad(self):
        press = "(t=>[...document.querySelectorAll('#cutbox button')].find(b=>b.textContent===t).click())"; is_open = "Object.keys(sheetEl).join()+'|'+document.body.classList.contains('dock')+'|'+dockId"
        self.js("document.querySelector('nav [data-tab=mouse]').click();setTarget('pc')"); self.js(self.TOUCH.replace("const _p", "window._p"))
        for w, h, pad in ((390, 844, True), (320, 568, True), (844, 390, False)):
            self.cdp("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=True); self.js("sheetOpen('#sh-cut')"); time.sleep(.4); self.assertEqual(self.js(is_open), "#sh-cut|false|"); self.js("$('#cut-pin').click()"); time.sleep(.2); self.assertEqual(self.js(is_open), "#sh-cut|true|#sh-cut")
            self.assertEqual(self.js("getComputedStyle($('#pad2')).visibility==='visible'"), pad, w); self.assertEqual(self.fits("#cutbox"), [], w)
            if pad: self.assertTrue(self.js("(p=>p.bottom<=$('#sh-cut .shp').getBoundingClientRect().top&&p.height>70&&document.elementFromPoint(p.x+p.width/2,p.y+p.height/2).closest('#pad2')!==null)($('#pad2').getBoundingClientRect())"), w)
            self.keys(); self.js(f"{press}('Copy');{press}('Close tab');{press}('Page back');$('#m-mid').click()"); self.assertEqual([k for k, m in self.keys()], ["copy", "closetab", "left"]); self.assertEqual(self.js(is_open), "#sh-cut|true|#sh-cut")
            self.js("$('#sh-cut .x').click()"); time.sleep(.4); self.assertEqual(self.js(is_open), "|false|"); self.js("sheetOpen('#sh-cut')"); time.sleep(.3); self.assertEqual(self.js(is_open), "#sh-cut|true|#sh-cut")
            self.js(f"{press}('New tab')"); time.sleep(.3); self.assertEqual(self.js(is_open + "+$('#sh-cut').className.includes('docked')"), "#sh-pckb|true|#sh-pckbfalse"); self.js("sheetClose('#sh-pckb')"); time.sleep(.4)
            self.js("sheetOpen('#sh-cut')"); time.sleep(.3); self.js("$('#cut-pin').click()"); self.assertEqual(self.js(is_open), "#sh-cut|false|"); self.js(f"{press}('Copy')"); time.sleep(.4); self.assertEqual(self.js(is_open), "|false|")

    def test_keys_keep_the_phone_keyboard_and_tell_the_state(self):
        self.cdp("Emulation.setTouchEmulationEnabled", enabled=True); self.cdp("Emulation.setFocusEmulationEnabled", enabled=True); self.js("setTarget('pc');sheetOpen('#sh-pckb');$('#pc-kb').focus()"); time.sleep(.4); self.assertTrue(self.js("document.body.classList.contains('typing')")); x, y = self.js("(r=>[r.x+r.width/2,r.y+r.height/2])($('#pc-mini').children[1].getBoundingClientRect())")
        for t in ("mousePressed", "mouseReleased"): self.cdp("Input.dispatchMouseEvent", type=t, x=x, y=y, button="left", clickCount=1)
        self.assertEqual(self.keys(), [("tab", [])]); self.assertEqual(self.js("document.activeElement.id"), "pc-kb")
        hint = "$('#pc-kb').placeholder"; ctrl = "$('#pc-mods').children[0].click()"; self.js(ctrl); self.assertEqual(self.js(hint), "Ctrl + next key"); self.js(ctrl); self.assertEqual(self.js(hint), "Ctrl locked"); self.js(ctrl); self.assertEqual(self.js(hint), "Type here")

    def test_computer_power_in_every_tab_of_an_authorized_phone(self):
        shown = "!$('#pw-pc').classList.contains('hide')"; pc = lambda **k: self.js("apply({...S,pc:%s})" % json.dumps({"enabled": True, "ready": True, "info": "", "term": False, **k})); self.js("$('#h-pw').click()"); self.js("pAuth=false"); pc(); self.assertFalse(self.js(shown)); self.js("pAuth=true;pcState(S.pc)"); self.assertTrue(self.js(shown))
        for k in ("enabled", "ready"): pc(**{k: False}); self.assertFalse(self.js(shown), k)
        pc(); tap = "$('#pc-susp').click()"; name = "$('#pc-susp span span').textContent"; sent = lambda: [c["what"] for c in self.core.calls if c.get("do") == "power"]; self.js(tap); self.assertEqual(self.js(name), "Tap again to suspend"); self.js(tap); time.sleep(.45); self.assertEqual(sent(), [])
        self.js("sheetClose('#pw-sheet');$('#h-pw').click()"); self.assertEqual(self.js(name), "Suspend"); self.js(tap); time.sleep(.45); self.js(tap); time.sleep(.3); self.assertEqual(sent(), ["suspend"]); self.js("$('#pc-lock').click()"); self.until("$('#toast').textContent==='Computer locked'", 2); self.assertEqual(sent(), ["suspend", "lock"])

    def test_gesture_help_leaves_after_some_days_of_use(self):
        shown = lambda: self.js("getComputedStyle($('#m-tip')).display") != "none"; days = lambda n, d="'x'": self.js(f"lsSet('tvtipdpc','{n}|'+{d});mTwo()"); pick = lambda v: self.js(f"$('#m-tiph').value='{v}';$('#m-tiph').onchange({{target:$('#m-tiph')}})")
        touch = "for(const t of ['touchstart','touchend']){const o=new Touch({identifier:1,target:pad,clientX:99,clientY:300});pad.dispatchEvent(new TouchEvent(t,{cancelable:true,bubbles:true,touches:t==='touchstart'?[o]:[],targetTouches:t==='touchstart'?[o]:[],changedTouches:[o]}))}"
        self.js("setTarget('pc');document.querySelector('nav [data-tab=mouse]').click()"); self.assertTrue(shown()); days(2)
        for _ in range(3): self.js(touch)
        self.assertEqual(self.js("tipDays()"), {"n": 3, "now": True}); self.assertTrue(shown()); days(3); self.assertFalse(shown()); self.js("setTarget('tv')"); self.assertTrue(shown()); self.js("setTarget('pc')"); self.assertFalse(shown())
        for v, d, ok in (("7", 6, True), ("7", 7, False), ("", 99, True), ("0", 0, False)): pick(v); days(d); self.assertEqual(shown(), ok, (v, d))
        self.js("$('#m-q').click()"); rows = "[...document.querySelectorAll('#sh-gest .li')].filter(e=>e.offsetParent).map(e=>e.querySelector('.lx span').textContent)"
        self.assertEqual(self.js(rows), ["Move the cursor", "Click", "Right button", "Scroll", "Enlarge or reduce the page", "Drag"]); self.js("setTarget('tv')"); self.assertEqual(self.js(rows), ["Move the cursor", "Click", "Back", "Scroll"])


class ComputerTest(PageTest):
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None
    DEVS = [{"id": "/a", "name": "Headset", "icon": "audio-headphones", "paired": True, "on": True, "near": True, "bat": 70}, {"id": "/b", "name": "Pad", "icon": "input-gaming", "paired": False, "on": False, "near": True, "bat": None}]

    def setUp(self):
        super().setUp(); self.bt = {"ok": True, "ver": 1, "adapter": True, "on": True, "scan": False, "busy": {}, "ask": None, "err": {"n": 0}, "devs": self.DEVS}; self.stat = {"ok": True, "stat": {"host": "pc", "up": 7500, "cpu": 40, "cores": [30, 50], "load": 1.5, "temp": 60, "mem": {"used": 4e9, "total": 8e9, "swap": 0, "swap_total": 0}, "disks": [{"path": "/", "used": 95e9, "total": 100e9}], "net": [1500, 0], "gpu": None, "bat": None, "top": [{"name": "kwin", "cpu": 3.5, "mem": 2e8}]}}
        self.sent = []; self.core.pc_action = self.pc
        self.js("apply({...S,pc:{enabled:true,ready:true,info:'',term:true}});document.querySelector('nav button[data-tab=set]').click()")

    def pc(self, d):
        if d["do"] == "stat": return self.stat
        if d["do"] == "bt" and "cmd" not in d:
            end = time.time() + 3
            while d.get("ver") == self.bt["ver"] and time.time() < end: time.sleep(.03)
            return dict(self.bt)
        self.sent.append({k: v for k, v in d.items() if k in ("cmd", "id", "on", "n", "pin", "op", "text")}); return {"ok": True}

    def turn(self, **k): self.bt = {**self.bt, **k, "ver": self.bt["ver"] + 1}
    def out(self, want): self.until("true"); time.sleep(.25); r, self.sent = self.sent, []; self.assertEqual(r, want)

    def test_status(self):
        self.js("sheetOpen('#sh-stat')"); self.until("!!stE.cpu"); val = lambda k: self.js(f"stE.{k}.b.textContent+'|'+stE.{k}.s.textContent"); self.assertEqual([val(k) for k in ("cpu", "mem", "disk", "net", "up")], ["40%|Load 1.5", "50%|4.0 GB of 8.0 GB", "95%|5.0 GB free", "↓ 2 KB/s|↑ 0 B/s", "2 h 5 min|pc"])
        self.assertTrue(self.js("stE.disk.c.classList.contains('hot')&&!stE.mem.c.classList.contains('hot')&&['swap','gpu','bat','disk2'].every(k=>stE[k].c.classList.contains('hide'))")); self.stat = {"ok": False, "auth": False, "error": "not authorized"}; self.until("!$('#st-auth').classList.contains('hide')"); self.assertEqual(self.js("$('#st-i').textContent"), "not authorized")

    def test_bluetooth(self):
        self.js("sheetOpen('#sh-bt')"); self.until("$('#bt-mine').children.length===1"); self.assertEqual(self.js("$('#bt-mine').textContent+$('#bt-new').textContent"), "HeadsetConnected · battery 70%PadTap to pair")
        self.js("$('#bt-on').click()"); self.out([]); self.assertEqual(self.js("$('#bt-off b').textContent"), "Headset will disconnect"); self.js("$('#bt-keep').click()"); self.assertTrue(self.js("$('#bt-on').checked")); self.js("$('#bt-on').click();$('#bt-kill').click()"); self.out([{"cmd": "power", "on": False}])
        self.js("$('#bt-new').children[0].click()"); self.out([{"cmd": "pair", "id": "/b"}]); self.turn(busy={"/b": "pair"}, ask={"n": 3, "id": "/b", "kind": "confirm", "code": "001234"}); self.until("!$('#bt-ask').classList.contains('hide')"); self.assertEqual(self.js("$('#bt-ask code').textContent"), "001234"); self.js("$('#bt-yes').click()"); self.out([{"cmd": "answer", "n": 3, "on": True, "pin": ""}])
        self.turn(ask=None, busy={}, err={"n": 1, "why": "Failed", "id": "/b", "op": "pair"}); self.until("$('#toast').textContent.startsWith('Pad did not pair')"); self.js("$('#bt-mine').children[0].click()"); self.until("$('#sh-bt1 .shh b').textContent==='Headset'"); self.js("$('#bt1-rm').click()"); self.out([]); self.js("$('#bt1-rm').click()"); self.out([{"cmd": "remove", "id": "/a"}])
        self.turn(devs=self.DEVS[1:]); self.until("$('#sh-bt1').classList.contains('hide')&&!$('#sh-bt').classList.contains('hide')")

    def test_terminal(self):
        self.js("window.ES=EventSource;window.EventSource=function(u){this.u=u;this.close=()=>{this.shut=1};this.addEventListener=()=>{};window.last=this};sheetOpen('#sh-term')"); self.until("!!window.last"); self.assertEqual(self.sent.pop(0)["op"], "open"); say = lambda t, g=1, pos=9, **k: self.js(f"last.onmessage({{data:{json.dumps(json.dumps({'g': g, 'pos': pos, 'data': base64.b64encode(t.encode()).decode(), 'reset': False, 'on': True, **k}))}}})")
        say("hello\r\n$ "); self.until("tm.buffer.active.getLine(0).translateToString(true)==='hello'"); self.js("tm.input('ls');document.querySelector('#tm-k [data-k=up]').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));document.querySelector('#tm-k [data-k=up]').dispatchEvent(new PointerEvent('pointerup',{bubbles:true}))"); time.sleep(.3); self.assertEqual("".join(c["text"] for c in self.sent if c.get("op") == "in"), "ls\x1b[A"); self.sent.clear()
        self.js("document.querySelector('#tm-k [data-k=ctrl]').click();tm.input('d');tm.input('d')"); time.sleep(.3); self.assertEqual("".join(c["text"] for c in self.sent if c.get("op") == "in"), "\x04d"); self.sent.clear()
        self.js("sheetClose('#sh-term')"); self.assertEqual(self.js("last.shut"), 1); time.sleep(.4); self.js("sheetOpen('#sh-term')"); self.until("!last.shut"); self.assertTrue(self.js("last.u.endsWith('&at=1:9')")); self.sent.clear()
        typed = lambda: [c["text"] for c in self.sent if c.get("op") == "in"]; say("\x1b[c", reset=True); time.sleep(.3); self.assertEqual(typed(), []); say("\x1b[c"); self.until("true"); time.sleep(.3); self.assertEqual(len(typed()), 1); self.sent.clear()      # a question in the saved output was already answered
        say("\r\n".join(map(str, range(200)))); time.sleep(.3); self.js("for(const [t,y] of [['touchstart',300],['touchmove',500]]){const o=new Touch({identifier:1,target:$('#tm-box'),clientX:99,clientY:y});$('#tm-box').dispatchEvent(new TouchEvent(t,{cancelable:true,touches:[o]}))}"); self.assertTrue(self.js("tm.buffer.active.viewportY<tm.buffer.active.baseY"))
        end = "document.querySelector('#tm-k [data-k=end]').click()"; self.js(end); self.out([]); time.sleep(.45); self.js(end); self.out([{"op": "close"}]); say("", on=False); self.assertFalse(self.js("$('#tm-end').classList.contains('hide')"))


class AppsTest(PageTest):
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def test_search_open_and_favorites(self):
        def pc(d):
            self.core.calls.append(d); do = d.get("do")
            return {"ok": True, "apps": [["code.desktop", "Visual Studio Code", "editor"], ["firefox.desktop", "Firefox", "navegador internet"], ["set.desktop", "Configurações do sistema", ""]], "favs": ["firefox.desktop"]} if do == "apps" else {"ok": True, "favs": ["firefox.desktop", "code.desktop"]} if do == "appfav" else {"ok": True, "wins": [{"id": "1", "t": "Mail", "app": "firefox", "on": True}]}
        self.core.pc_action = pc; self.js("document.querySelector('nav [data-tab=mouse]').click();$('#t-pc').onclick();sheetOpen('#sh-wins')"); self.until("$('#wins-a').children.length===3&&$('#wins').children.length===1")
        self.assertEqual(self.js("[...$('#wins-f').children].map(b=>b.textContent).join()"), "Firefox")
        find = lambda q: self.js(f"$('#wins-u').value={q!r};$('#wins-u').oninput();[...$('#wins-s').children].map(b=>b.textContent)")
        self.assertEqual(find("mail")[:1], ["MailWindow open now"]); self.js("S.pc={...S.pc,term:true}"); self.assertEqual(find("term")[0], "Terminal"); self.js("S.pc={...S.pc,term:false}")
        self.assertEqual(find("configuracoes"), ["Configurações do sistema", "Search the web for “configuracoes”"]); self.assertEqual(find("navegador")[0], "Firefox"); self.assertEqual(find("studio")[0], "Visual Studio Code"); self.assertEqual(find("example.com"), ["Open example.com"]); self.assertEqual(find("zzz"), ["Search the web for “zzz”"])
        self.assertFalse(self.js("$('#wins-s').classList.contains('hide')||!$('#wins-all').classList.contains('hide')")); find("fire"); self.js("$('#wins-g').click()"); self.until("$('#sh-wins').classList.contains('hide')")
        self.assertEqual([(c["what"], c["id"]) for c in self.core.calls if c.get("do") == "open"], [("app", "firefox.desktop")])
        self.js("sheetOpen('#sh-wins')"); time.sleep(.5); self.assertTrue(self.js("$('#wins-u').value===''&&!$('#wins-all').classList.contains('hide')")); self.js("$('#wins-a').children[0].onpointerdown()"); time.sleep(.9); self.js("$('#wins-a').children[0].onclick()"); time.sleep(.2)
        self.assertEqual(self.js("$('#wins-f').children.length"), 2); self.assertEqual(len([c for c in self.core.calls if c.get("do") == "open"]), 1)


class DownTest(PageTest):
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def test_line_and_sheet(self):
        self.js("""window.X={id:'a'.repeat(40),name:'Coyote Vs. Acme (2026)',kind:'down',use:false,p:42,size:1e9,rate:4e6,eta:720,off:false,held:false};window.D={on:true,app:'on',g:'g',msg:[0,''],items:{},recent:[],down:[X],st:{kind:'list',title:'Home',path:'',head:'',body:'',focus:'',busy:false,play:null,dlg:false,home:true,n:0,cur:0,lists:[],btns:[]}};
        kLink=()=>{};document.querySelector('nav [data-tab=kodi]').click();kApply(D,true)""")
        line = "$('#k-down').classList.contains('hide')?'':$('#k-down b').textContent+'|'+$('#k-down small').textContent"; self.assertEqual(self.js(line), "Downloading Coyote Vs. Acme (2026)|42.0% · Time left: 12 min · 4.0 MB/s")
        self.js("D.down=[X,{...X,id:'b'.repeat(40),rate:1e6}];kApply(D,true)"); self.assertEqual(self.js(line), "2 downloads in progress|5.0 MB/s")
        self.js("$('#k-down').click()"); time.sleep(.4); self.js("$('#to-l').children[1].children[1].click()"); time.sleep(.3); self.assertEqual([(c["ids"][0][0], c["then"]) for c in self.core.calls if c.get("cmd") == "tor"], [("b", "pause")])
        self.js("D.down=[{...X,off:true,held:true,rate:0}];kApply(D,true)"); self.assertEqual(self.js(line), "Coyote Vs. Acme (2026)|Paused · 42.0%"); self.js("D.down=[{...X,off:true}];kApply(D,true)"); self.assertEqual(self.js(line), "Torrents|1 item unfinished · 420.0 MB"); self.js("D.st.home=false;kApply(D,true)"); self.assertEqual(self.js(line), "")
        self.js("D.down=[X];D.st={...D.st,play:{title:'x',pos:1,dur:9,paused:false,tv:false,buf:false,lvl:0,down:{p:1,rate:1,size:1,up:0,seeds:1,eta:1}}};kApply(D,true)"); self.assertEqual(self.js(line), ""); self.js("D.down=[];kApply(D,true)"); self.assertEqual(self.js("$('#to-i').textContent"), "No torrents in Elementum")

    def test_seconds_on_a_button_change_without_replacing_it(self):
        self.js("""window.D={on:true,app:'on',g:'g',msg:[0,''],items:{},recent:[],down:[],st:{kind:'buttons',title:'Home',path:'',head:'Elementum',body:'Keep?',focus:'',busy:false,play:null,dlg:true,home:false,n:0,cur:11,lists:[],btns:[],buttons:[[11,'Yes (15 s)'],[10,'No']]}};
        kLink=()=>{};document.querySelector('nav [data-tab=kodi]').click();kApply(D,true)"""); show = "[...document.querySelectorAll('#k-stage .kact button')].map(b=>b.textContent).join()"; self.assertEqual(self.js(show), "No,Yes (15 s)"); self.shoot("ask")
        self.js("window.B=document.querySelector('#k-stage button[data-i=\"11\"]');D.st={...D.st,buttons:[[11,'Yes (9 s)'],[10,'No']]};kApply(D,false)"); self.assertEqual(self.js(show), "No,Yes (9 s)"); self.assertTrue(self.js("B.isConnected"))
        self.js("B.click()"); time.sleep(.3); self.assertEqual([(c["cmd"], c["i"]) for c in self.core.calls if c.get("cmd") == "btn"], [("btn", 11)])

    def test_deleting(self):
        self.js("""window.X=(c,n,o)=>({id:c.repeat(40),name:n,kind:'done',use:false,p:100,size:5e9,rate:0,eta:null,off:false,held:false,...o});window.D={on:true,app:'on',g:'g',msg:[0,''],items:{},recent:[],free:33e9,down:[X('a','Coyote Vs. Acme (2026)'),X('b','Harry Potter and the Philosopher\\'s Stone S01E02',{kind:'down',p:42,rate:4e6,eta:720}),X('c','Send Help (2026)',{use:true}),X('d','Victorian Psycho (2026)',{kind:'seed'})],
        st:{kind:'list',title:'Home',path:'',head:'',body:'',focus:'',busy:false,play:null,dlg:false,home:true,n:0,cur:0,lists:[],btns:[]}};kLink=()=>{};document.querySelector('nav [data-tab=kodi]').click();kApply(D,true);sheetOpen('#sh-tor')"""); time.sleep(.4)
        acts = "[...$('#to-a').children].map(b=>b.textContent).join()"; tap = lambda t: self.js(f"[...$('#to-a').children].find(b=>b.textContent==={t!r}).click()"); kills = lambda: ["".join(i[0] for i in c["ids"]) for c in self.core.calls if c.get("then") == "kill"]; shut = lambda i: f"$('{i}').classList.contains('hide')"
        self.assertEqual(self.js("$('#to-i').textContent"), "17.1 GB downloaded · 33.0 GB free on the computer"); self.assertEqual(self.js(acts), "Select,Pause all,Delete finished,Delete all"); self.shoot("tor")
        self.js("$('#to-l').children[2].children[2].click()"); self.assertTrue(self.js(shut("#sh-tdel"))); self.core.reply = {"ok": True, "n": 1}
        self.js("$('#to-l').children[0].children[2].click()"); time.sleep(.4); self.assertEqual(self.js("$('#td-t').textContent"), "Delete “Coyote Vs. Acme (2026)”?"); self.js("$('#td-y').click()"); self.assertEqual(kills(), []); time.sleep(1); self.shoot("tdel1"); self.js("$('#td-y').click()"); self.until("$('#toast').textContent==='1 torrent deleted'"); self.assertEqual(kills(), ["a"]); self.assertFalse(self.js(shut("#sh-tor")))
        time.sleep(.6); tap("Delete all"); time.sleep(.4); self.assertEqual(self.js("$('#td-t').textContent"), "Delete 3 torrents?"); self.assertIn("What is in use stays.", self.js("$('#td-i').textContent")); self.js("$('#td-y').click();$('#td-y').click()"); self.assertEqual(kills(), ["a"]); self.shoot("tdel2"); time.sleep(1.4); self.js("$('#td-y').click()"); time.sleep(.8); self.assertEqual(kills(), ["a", "abd"])
        tap("Select"); self.js("$('#to-l').children[0].firstChild.click();$('#to-l').children[3].firstChild.click()"); self.assertEqual(self.js(acts), "Cancel,All,Delete (2)"); self.shoot("tsel"); tap("Delete (2)"); time.sleep(.4); self.js("$('#td-n').click();$('#to-l').children[1].firstChild.click()"); time.sleep(.6); self.assertEqual(self.js(acts), "Cancel,All,Delete (2)"); self.assertEqual(len(kills()), 2)
        self.js("D.down=D.down.slice(1);kApply(D,true)"); self.assertEqual(self.js(acts), "Cancel,All,Delete (1)"); tap("Cancel"); self.js("$('#to-l').children[0].firstChild.click()"); self.until(shut("#sh-tor")); self.assertEqual([c["id"][0] for c in self.core.calls if c.get("then") == "play"], ["b"])
        time.sleep(.4); self.js("sheetOpen('#sh-tor')"); time.sleep(.4); tap("Select"); self.js("sheetClose('#sh-tor')"); time.sleep(.4); self.assertTrue(self.js("toSel===null"))

    def shoot(self, n):
        if d := os.environ.get("SHOTS"): Path(d, n + ".png").write_bytes(base64.b64decode(self.cdp("Page.captureScreenshot")["data"]))


class LookTest(PageTest):
    """The look each phone chooses: Liquid Glass or classic, and the colors."""
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None
    CLS = "['lg','lite'].filter(c=>document.documentElement.classList.contains(c)).join()"

    def reload(self): self.js("window.old=1"); self.cdp("Page.reload"); self.until("!window.old&&document.readyState==='complete'&&window.__s==='ready'&&!!S&&S.state==='ok'")

    def test_glass_is_the_start_and_the_phone_keeps_its_choice(self):
        self.assertEqual(self.js(self.CLS), "lg"); before = self.js("$('#h-net b').textContent&&getComputedStyle(document.documentElement).getPropertyValue('--ac')")
        self.js("document.querySelector('[data-sheet=sh-look]').click();$('#lk-style [data-v=classic]').click();$('#lk-hue [data-v=\"268\"]').click();0")
        self.assertEqual(self.js(f"[{self.CLS},$('#lk-hn').textContent,$('#lk-lr').classList.contains('hide')]"), ["", "Purple", True])
        self.reload(); self.assertEqual(self.js(self.CLS), ""); self.assertNotEqual(self.js("getComputedStyle(document.documentElement).getPropertyValue('--ac')"), before)
        self.js("document.querySelector('[data-sheet=sh-look]').click();$('#lk-def').click();0"); self.assertEqual(self.js(f"[{self.CLS},$('#lk-hn').textContent,$('#lk-def').classList.contains('hide')]"), ["lg", "Same as the computer", True])
        self.assertEqual(self.js("getComputedStyle(document.documentElement).getPropertyValue('--ac')"), before)

    def test_the_background_starts_neutral_and_the_classic_look_keeps_its_own(self):
        bg = "getComputedStyle(document.documentElement).getPropertyValue('--bg1').trim()+' '+$('#lk-bn').textContent"; pick = lambda v: self.js(f"$('#lk-bg [data-v=\"{v}\"]').click();0"); style = lambda v: self.js(f"$('#lk-style [data-v={v}]').click();0")
        self.js("applyTheme({auto:false,dark:true,ac:'#3daee9',veil:'#121420'});document.querySelector('[data-sheet=sh-look]').click();0"); self.assertEqual(self.js(bg), "#000000 Neutral"); style("classic"); self.assertEqual(self.js(bg), "#121420 Match the color")
        style("glass"); pick("match"); self.assertEqual(self.js(bg), "#121420 Match the color"); pick("none"); self.assertEqual(self.js(f"[{bg},$('#lk-def').classList.contains('hide')]"), ["#000000 Neutral", True])

    def test_a_low_sheet_does_not_cut_the_power_actions(self):
        self.cdp("Emulation.setDeviceMetricsOverride", width=844, height=390, deviceScaleFactor=1, mobile=True); self.js("sheetOpen('#pw-sheet')"); self.assertEqual(self.js("[...document.querySelectorAll('.pwg')].filter(e=>e.scrollHeight>e.clientHeight+1).length"), 0)

    def test_the_strip_of_the_title_shows_up_only_over_content(self):
        strip = "getComputedStyle(document.querySelector('.hero'),'::before').opacity"; self.js("$('#h-set').click()"); self.assertEqual(self.js(strip), "0"); self.js("scrollTo(0,200)"); self.until(strip + "==='1'"); self.js("scrollTo(0,0)"); self.until(strip + "==='0'")

    def test_a_pressed_control_keeps_its_text(self):
        self.cdp("DOM.enable"); self.cdp("CSS.enable"); root = self.cdp("DOM.getDocument")["root"]["nodeId"]; self.js("$('#h-set').click()")
        for sel, keep in ((".li[data-sheet=sh-look]", True), ("#set-bk", True), ("#go", False)):
            node = self.cdp("DOM.querySelector", nodeId=root, selector=sel)["nodeId"]; look = f"getComputedStyle(document.querySelector('{sel}')).color"; before = self.js(look); self.cdp("CSS.forcePseudoState", nodeId=node, forcedPseudoClasses=["active"])
            self.assertEqual(self.js(look), before); self.assertEqual(self.js(f"getComputedStyle(document.querySelector('{sel}')).backgroundColor!=='rgb('+cRgb(getComputedStyle(document.documentElement).getPropertyValue('--ac').trim()).join(', ')+')'"), keep); self.cdp("CSS.forcePseudoState", nodeId=node, forcedPseudoClasses=[])

    def test_less_transparency_takes_the_blur_away(self):
        blur = "getComputedStyle(document.querySelector('nav')).backdropFilter"; self.assertIn("blur", self.js(blur))
        self.js("document.querySelector('[data-sheet=sh-look]').click();$('#lk-lite').click();0"); self.assertEqual(self.js(blur), "none"); self.reload(); self.assertEqual(self.js(f"[{self.CLS},{blur}]"), ["lg,lite", "none"])

    def test_no_color_makes_the_text_hard_to_read(self):
        worst = self.js("""(()=>{const low={},put=(k,v)=>low[k]=Math.min(low[k]||99,v),hex=s=>{const p=s.match(/[\\d.]+/g).map(Number);return["#"+p.slice(0,3).map(x=>x.toString(16).padStart(2,"0")).join(""),p[3]]};
          for(const dark of[true,false])for(const lg of[true,false])for(const ac of["#3daee9","#a974ea","#000000","#ffffff"])for(let h=22;h<=330;h+=11)for(const bg of["","none","match","205","180","145","26","325","268"]){
           const o=themeOf({auto:false,dark,ac,veil:dark?"#121420":"#f6f8fc"},String(h),bg,lg),v=o.v,fg=v["--fg"];put("button",cCt(v["--ach"],o.ac));
           for(const [b,g] of[["--bg1","--glow1"],["--bg2","--glow2"]]){const u=cMix(v[b],...hex(v[g]));for(const x of[v[b],u]){put("text",cCt(fg,x));put("soft",cCt(cMix(x,fg,.7),x));put("color",cCt(v["--act"],x));put("fill",cCt(o.ac,x))}}
           if(lg)for(const s of["--gsp","--gn"]){const x=cMix(v["--bg1"],...hex(v[s]));for(const y of[x,cMix(x,"#ffffff",dark?.09:.7)]){put("bar",cCt(fg,y));put("bar soft",cCt(cMix(y,fg,.7),y));put("bar color",cCt(v["--act"],y))}
            const h=cMix(v["--bg1"],...hex(v["--gsp"]));for(const y of[v["--bg1"],h,dark?cMix(h,"#ffffff",.12):cMix(h,"#767680",.16)])put("red",cCt(v["--errt"],y))}}
          return low})()""")
        self.assertGreater(worst.pop("fill"), 2.95); self.assertEqual({k: v for k, v in worst.items() if v < 4.5}, {})


class TvPageTest(PageTest):
    """The page the TV opens to play a video, with a real one."""
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def setUp(self):
        super().setUp(); f = self.tmp / "v.webm"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10:d=120", "-c:v", "libvpx", "-g", "10", f], check=True)
        ms = playto.MediaServer(); ms.start(); self.addCleanup(ms.stop); tok = ms.add(playto.FileSource(str(f), "video/webm"))
        self.page = playto.PageSource([], f"http://127.0.0.1:{ms.port}/{tok}.webm"); self.cdp("Page.navigate", url=f"http://127.0.0.1:{ms.port}/{ms.add(self.page)}")
        self.until("typeof hud==='function'&&v.readyState>1"); self.js("v.muted=true;v.play()"); self.until("started&&!v.paused&&v.currentTime>0"); self.until(self.ON)

    ON = "document.getElementById('n').classList.contains('on')&&document.getElementById('e').classList.contains('on')"

    def clock_leaves(self): self.until(self.ON); self.until("!document.querySelector('.h.on')", 9)

    def test_clock_leaves_when_the_tv_had_already_resumed_the_video(self):
        self.page.send("pause"); self.until("hold&&v.paused"); self.js("v.play()"); self.until("!v.paused"); self.page.send("play"); self.until("!hold"); self.clock_leaves()

    def test_clock_leaves_when_the_tv_does_not_tell_that_it_plays(self):
        self.js("v.onplaying=null;0"); self.page.send("seek", 60); self.until("v.currentTime>=60"); self.clock_leaves()

    def test_current_time_fits_in_the_top_black_bar(self):
        self.cdp("Emulation.setDeviceMetricsOverride", width=1920, height=1080, deviceScaleFactor=1, mobile=False); self.page.send("pause"); self.until("hold&&v.paused&&nt.textContent")
        size = "Object.defineProperty(v,'videoWidth',{value:1920,configurable:true});Object.defineProperty(v,'videoHeight',{value:%d,configurable:true});lay();const r=nw.getBoundingClientRect();return[r.top,r.bottom,r.height]"
        for height, bar in ((804, 138), (872, 104)):
            top, bottom, tall = self.js("(()=>{" + size % height + "})()"); self.assertGreater(top, 0); self.assertLess(bottom, bar); self.assertGreater(tall, bar * .7); self.assertAlmostEqual(top, bar - bottom, delta=1)
        for height in (960, 1080): self.assertGreater(self.js("(()=>{" + size % height + "})()")[0], 30)

    def test_clock_stays_while_paused(self):
        self.page.send("pause"); self.until("hold&&v.paused"); time.sleep(6); self.assertTrue(self.js(self.ON)); self.page.send("play"); self.until("!hold"); self.clock_leaves()


class ElementumTest(PageTest):
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def test_option_in_the_settings(self):
        put = lambda e: self.js(f"window.E={{...S,elem:{e}}};apply(E)"); buttons = "['#el-do','#el-un'].map(b=>$(b).classList.contains('hide')?'':$(b).textContent).join()"; shut = "$('#sh-elem').classList.contains('hide')"
        put("null"); self.assertTrue(self.js("$('#el-box').classList.contains('hide')")); self.js("document.querySelector('nav [data-tab=set]').click()")
        for st, can, text in (("off", "['apply']", "Apply,"), ("on", "['undo']", ",Undo"), ("old", "['apply','undo']", "Update,Undo"), ("other", "[]", ",")):
            put(f"{{state:'{st}',can:{can},part:false,pt:true}}"); self.assertEqual(self.js(buttons), text); self.assertTrue(self.js("$('#el-s').textContent!==''&&$('#el-t').textContent!==''"), st)
        put("{state:'off',can:['apply'],part:false,pt:true}"); self.js("sheetOpen('#sh-elem')"); time.sleep(.4); self.shoot("elem"); self.js("sheetClose('#sh-elem')"); time.sleep(.4); self.shoot("set"); self.js("sheetOpen('#sh-elem')"); time.sleep(.4); self.core.reply = {"ok": False, "error": "Full disk"}; self.js("$('#el-do').click()"); self.until("$('#toast').textContent==='Full disk'"); self.assertFalse(self.js(shut)); self.assertFalse(self.js("$('#el-do').disabled"))
        self.core.reply = {"ok": True, "text": "Applied. Restart Kodi"}; self.js("$('#el-do').click()"); self.until("$('#toast').textContent==='Applied. Restart Kodi'"); self.until(shut); self.assertEqual([c["cmd"] for c in self.core.calls if c.get("do") == "elem"], ["apply", "apply"])
        put("{state:'on',can:['undo'],part:false,pt:true}"); self.js("sheetOpen('#sh-elem')"); time.sleep(.4); self.js("$('#el-un').click()"); self.until(shut); self.assertEqual(self.core.calls[-1]["cmd"], "undo")
        self.js("sheetOpen('#sh-elem')"); time.sleep(.4); put("null"); self.until(shut)
        inst = "[$('#el-n').textContent,$('#el-s').textContent,$('#el-t').textContent,$('#el-in').textContent,$('#el-in').disabled,$('#el-in').classList.contains('hide'),$('#sh-elem .shh b').textContent].join('|')"
        put("{state:'none',can:['install'],pt:false,step:'',why:''}"); self.js("sheetOpen('#sh-elem')"); time.sleep(.4); self.shoot("elem-install"); self.assertEqual(self.js(inst), "Install Elementum|Not installed|Adds movies and TV shows to Kodi.|Install|false|false|Install Elementum"); self.js("$('#el-in').click()"); self.until("$('#el-in').disabled"); self.assertEqual(self.core.calls[-1]["cmd"], "install")
        put("{state:'none',can:[],pt:false,step:'Opening Kodi…',why:''}"); self.shoot("elem-step"); self.assertEqual(self.js(inst), "Install Elementum|Opening Kodi…|Opening Kodi…|Installing…|true|false|Install Elementum"); put("{state:'none',can:[],pt:false,step:'',why:'First update'}"); self.assertIn("First update|Install|false|true", self.js(inst))
        put("{state:'none',can:[],pt:false,step:'Opening Kodi…',why:''}"); put("{state:'none',can:['install'],pt:false,step:'',why:'No internet'}"); self.until("$('#toast').textContent==='No internet'"); self.assertIn("No internet|Install|false|false", self.js(inst))
        put("{state:'none',can:[],pt:false,step:'Opening Kodi…',why:''}"); put("{state:'off',can:['apply'],part:false,pt:true}"); self.until("$('#toast').textContent==='Elementum installed'"); self.assertFalse(self.js(shut)); self.assertEqual(self.js(buttons), "Apply,"); self.assertEqual(self.js("$('#el-n').textContent"), "Improvements for Elementum")

    def shoot(self, n):
        if d := os.environ.get("SHOTS"): Path(d, n + ".png").write_bytes(base64.b64decode(self.cdp("Page.captureScreenshot")["data"]))


class RecentTest(PageTest):
    for _n in [n for n in dir(PageTest) if n.startswith("test_")]: locals()[_n] = None

    def test_card_and_list(self):
        self.js("""window.D={on:true,app:'on',g:'g',msg:[0,''],items:{},recent:[['a'.repeat(16),'Harry Potter','S01E02 · The Vanishing Glass','',2400,3600],['b'.repeat(16),'Coyote vs. Acme','2026','',434,6186]],st:{kind:'list',title:'Home',path:'',head:'',body:'',focus:'',busy:false,play:null,dlg:false,home:true,n:2,cur:0,lists:[],btns:[]}};
        D.items={0:['Movies','','','d',{i:'movies'}],1:['TV shows','','','d',{i:'tv'}]};kLink=()=>{};document.querySelector('nav [data-tab=kodi]').click();kApply(D,true)""")
        self.assertEqual(self.js("$('#k-cont .rcard small').textContent"), "S01E02 · The Vanishing Glass · 20min left"); self.assertEqual(self.js("$('#rec-l').children.length"), 2)
        self.js("window.B0=$('#k-cont .rcard');D.recent=JSON.parse(JSON.stringify(D.recent));D.recent[1][3]='k2';D.recent[0][4]=2460;kApply(D,true)"); self.assertTrue(self.js("B0===$('#k-cont .rcard')&&B0.querySelector('small').textContent.endsWith('19min left')&&$('#rec-l').children[1].querySelector('.im').style.backgroundImage.includes('k2')"))
        self.assertEqual(self.js("[7180,7200,3540,20].map(kLeft).join()"), "2h 0min left,2h 0min left,59min left,1min left")
        self.js("$('#k-cont .rcard').click()"); self.until("$('#toast').textContent==='Opening Harry Potter'"); self.js("$('#k-cont .cap button').click()"); time.sleep(.5); self.js("document.querySelectorAll('#rec-l .rdel')[1].click()"); self.assertIn("Coyote", self.js("$('#toast').textContent")); time.sleep(.5); self.js("document.querySelectorAll('#rec-l .rdel')[1].click()"); time.sleep(.3)
        self.assertEqual([(c["id"][0], c["then"]) for c in self.core.calls if c.get("cmd") == "recent"], [("a", "play"), ("b", "del")])
        if d := os.environ.get("SHOTS"):
            Path(d, "rec2.png").write_bytes(base64.b64decode(self.cdp("Page.captureScreenshot")["data"])); self.js("sheetClose('#sh-recent')"); time.sleep(.5); Path(d, "rec1.png").write_bytes(base64.b64decode(self.cdp("Page.captureScreenshot")["data"]))
        self.js("D.st={...D.st,home:false};kApply(D,true)"); self.assertTrue(self.js("$('#k-cont').classList.contains('hide')"))


if __name__ == "__main__": unittest.main()
