"""Play on the TV: sends a video, sound or image for the TV to play by itself, without mirroring the screen.

Three ways, chosen by the address received in Player.start:
  * Media file or address: the PC serves the content through MediaServer, with Range so it can seek, and the TV plays it with
    its DLNA receiver, AVTransport. Formats the TV rejects, such as WebM, HLS and DASH, go through ffmpeg on the PC.
  * Pages such as YouTube, Vimeo and news: yt-dlp finds the media. The YouTube app of the TV is not used because it shows ads.
  * Videos with subtitles, videos found in a page and requests from Kodi: they play in our own page, opened in the TV browser.
Play, pause, stop and position go through SOAP/UPnP. For the volume use SSAP: the DLNA one stays at 0 on this TV.
"""
import os, re, json, select, html, hashlib, unicodedata, time, uuid, socket, shutil, threading, subprocess, mimetypes, ipaddress, http.client, http.server, socketserver
import urllib.request, urllib.parse, urllib.error
from pathlib import Path
import i18n, tvcast
from i18n import tr, trn
from tv import search_socket

OWN = i18n.LANG.split("-")[0].lower()       # language of the app without the region
DEC = tr("1.5")[1]                          # decimal mark
SUB_TAG = r"pt|pb|por|bra" if OWN == "pt" else rf"[._-]{OWN}"      # subtitle files in the language of the app

YT_ID = re.compile(r"^[\w-]{11}$")
VIDEO_EXT = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska", ".mov": "video/mp4", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
             ".mts": "video/mp2t", ".avi": "video/x-msvideo", ".wmv": "video/x-ms-wmv", ".mpg": "video/mpeg", ".mpeg": "video/mpeg"}
AUDIO_EXT = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/vnd.dlna.adts", ".flac": "audio/flac", ".wav": "audio/wav", ".ogg": "audio/x-ogg", ".wma": "audio/x-ms-wma"}
IMAGE_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".bmp": "image/bmp"}
FFMPEG_EXT = {".webm", ".m3u8", ".mpd", ".flv", ".opus", ".ogv", ".gif", ".webp"}   # the TV rejects these, so ffmpeg converts them
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


class PlayError(Exception):
    """Error with a message ready for the user. `code` identifies the ones that other code has to recognise."""
    def __init__(self, text="", code=""): super().__init__(text); self.code = code
    def reply(self): return {"ok": False, "error": str(self), "code": self.code}


def youtube_id(url):
    """Video ID of a YouTube link of any kind: watch, youtu.be, shorts, embed, live, music. Otherwise None."""
    try: u = urllib.parse.urlparse(url)
    except ValueError: return None
    h = (u.hostname or "").lower()
    if h in ("youtu.be", "www.youtu.be"): vid = u.path.strip("/").split("/")[0]
    elif h == "youtube.com" or h.endswith(".youtube.com") or h == "youtube-nocookie.com" or h.endswith(".youtube-nocookie.com"):
        q = urllib.parse.parse_qs(u.query); parts = [p for p in u.path.split("/") if p]
        if u.path.startswith("/watch"): vid = (q.get("v") or [""])[0]
        elif parts and parts[0] in ("shorts", "embed", "live", "v"): vid = parts[1] if len(parts) > 1 else ""
        else: return None
    else: return None
    return vid if YT_ID.match(vid or "") else None


# ===================================================================== media server of the PC, which the TV downloads from
class Source:
    """Something the TV can ask for: a local file, a proxy to a remote address or the output of ffmpeg."""
    seekable = True; mime = "video/mp4"; title = ""; kind = "direct"; start = 0.0; duration = 0.0; sub = None; sub_tok = None      # sub: path of the .srt

    def close(self): pass


class FileSource(Source):
    def __init__(self, path, mime):
        self.path = path; self.mime = mime; self.size = os.path.getsize(path)


SRT_T = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")

def shift_srt(text, off):
    """Moves the subtitles `off` seconds earlier, since the stream restarts from zero after a seek, and drops the lines already past."""
    def fmt(t): ms = max(0, round(t * 1000)); return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    out = []; ms = list(SRT_T.finditer(text))
    for i, m in enumerate(ms):
        g = m.groups(); a, b = (int(g[k]) * 3600 + int(g[k + 1]) * 60 + int(g[k + 2]) + int(g[k + 3].ljust(3, "0")) / 1000 - off for k in (0, 4))
        body = text[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(text)]
        body = body[body.find("\n") + 1:] if "\n" in body else ""         # rest of the timing line, X1/Y1 position
        if i + 1 < len(ms): body = re.sub(r"\n?[ \t]*\d+[ \t]*\n?$", "", body)   # number of the next cue
        body = re.sub(r"\n(?:[ \t]*\n)+", "\n", body.strip())          # a blank line would end the cue early
        if b > 0 and body: out.append(f"{len(out) + 1}\n{fmt(a)} --> {fmt(b)}\n{body}\n")
    return "\n".join(out)

def read_srt(path):
    if "://" in path:
        try:
            rq = urllib.request.Request(path, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(rq, timeout=15) as r:
                raw = r.read(5_000_001)
        except Exception: raise PlayError(tr("Could not download these subtitles"))
    else:
        raw = Path(path).read_bytes()
    if len(raw) > 5_000_000: raise PlayError(tr("The subtitle file is too big"))
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"): text = raw.decode("utf-16", "replace")
    else:
        try: text = raw.decode("utf-8-sig")
        except UnicodeDecodeError: text = raw.decode("cp1252", "replace")       # common in older subtitle files
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not SRT_T.search(text): raise PlayError(tr("This file does not look like .srt subtitles"))
    return text

def find_srt(video):
    """Subtitles next to the video, film.srt or film.<language>.srt, preferring the language of the app."""
    v = Path(video); stem = v.stem.lower(); found = []
    try: files = list(v.parent.iterdir())
    except OSError: return None
    for f in files:
        n = f.name.lower()
        if not n.endswith(".srt") or not f.is_file(): continue
        tag = n[len(stem):-4] if n.startswith(stem) else None
        if tag is None or (tag and not re.fullmatch(r"([._-][a-z]{2,10}){1,3}", tag)): continue
        own = re.search(SUB_TAG, tag)
        found.append((0 if own else 1 if not tag else 2, n, str(f)))
    return min(found)[2] if found else None

def key_before(path, pos, headers=None, wait=10):
    """Time of the keyframe where ffmpeg really restarts with -c copy, up to a few seconds before the requested point."""
    try:
        o = subprocess.run(["ffprobe", "-v", "error", *(["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())] if headers else []), "-select_streams", "v:0", "-read_intervals", f"{pos:.2f}%+#1", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=wait).stdout
        t = float(o.split()[0].strip(",")); return t if 0 <= t <= pos + 1 else pos
    except subprocess.TimeoutExpired:
        if wait > 10: raise PlayError("this part has not arrived yet")       # an approximate point would put the subtitles out of sync, so the page asks again
        return pos
    except Exception: return pos

class SubSource(Source):
    mime = "text/srt"; kind = "sub"; seekable = False
    def __init__(self, text): self.data = text.encode("utf-8")

def srt_cues(text):
    """[[start, end, text], ...] without markup such as <i> or {\\an8}, for the page to draw."""
    out = []
    for blk in shift_srt(text, 0.0).split("\n\n"):
        m = SRT_T.search(blk)
        if not m: continue
        g = m.groups(); a, b = (int(g[k]) * 3600 + int(g[k + 1]) * 60 + int(g[k + 2]) + int(g[k + 3]) / 1000 for k in (0, 4))
        t = html.unescape(re.sub(r"<[^>\n]{1,60}>|\{[^}\n]*\}", "", blk[m.end():])).strip()
        if t: out.append([a, b, t])
    return out

# Page opened in the TV browser, which decodes the original file. We draw the subtitles, on the black bar at the bottom.
SUB_DELAY_MAX = 600      # largest delay or advance of the subtitles, in seconds
WEB_PAGE = """<!doctype html><meta charset=utf-8><title>TV Cast</title><style>html,body{margin:0;background:#000;overflow:hidden;height:100%;cursor:none}
video{position:fixed;left:0;top:0;width:100%;height:100%}#s{position:fixed;left:4%;right:4%;text-align:center;color:#fff;font-family:sans-serif;line-height:1.18;white-space:pre-line;
text-shadow:-2px -2px 2px #000,2px -2px 2px #000,-2px 2px 2px #000,2px 2px 2px #000}
.g{color:#fff;text-shadow:0 0 .9vh rgba(0,0,0,.5),0 .15vh .35vh rgba(0,0,0,.55);background:linear-gradient(168deg,rgba(255,255,255,.2),rgba(255,255,255,.03) 38%,rgba(255,255,255,0) 62%,rgba(255,255,255,.1)),rgba(20,24,36,.4);box-shadow:0 1.2vh 4vh rgba(0,0,0,.28),0 .2vh .7vh rgba(0,0,0,.2)}
.g::before,.g::after{content:"";position:absolute;left:0;right:0;top:0;bottom:0;border-radius:inherit;pointer-events:none}
.g::before{padding:.2vh;background:conic-gradient(from -52deg,rgba(255,255,255,.98),rgba(255,255,255,.55) 34deg,rgba(255,255,255,.16) 92deg,rgba(255,255,255,.3) 140deg,rgba(255,255,255,.9) 182deg,rgba(255,255,255,.42) 220deg,rgba(255,255,255,.14) 275deg,rgba(255,255,255,.5) 330deg,rgba(255,255,255,.98));-webkit-mask:linear-gradient(#000,#000) content-box,linear-gradient(#000,#000);-webkit-mask-composite:xor}
.g::after{box-shadow:inset .5vh .7vh 1vh -.5vh rgba(255,255,255,.62),inset -.5vh -.7vh 1vh -.5vh rgba(255,255,255,.46),inset 1.1vh 0 1.7vh -1.1vh rgba(130,195,255,.5),inset -1.1vh 0 1.7vh -1.1vh rgba(255,178,128,.38),inset 0 0 1.5vh rgba(255,255,255,.17),inset 0 -1.4vh 2.2vh -1.5vh rgba(0,0,0,.4)}
.h{position:fixed;font:700 6vh sans-serif;opacity:0;transform:scale(.86);transition:opacity .28s,transform .5s cubic-bezier(.25,1.45,.45,1);white-space:nowrap}.h.on{opacity:1;transform:none}
#nb{position:fixed;top:3.6vh;left:0;right:0;display:flex;align-items:center;justify-content:center;text-align:center}#n{position:relative;line-height:1.05;padding:.25em .77em .3em;border-radius:.82em}#n small{display:block;font:500 .417em/1.15 sans-serif;margin-top:.2em;opacity:.95}
#e{right:4vw;font-size:4.6vh;line-height:1;padding:1.9vh 3.6vh;border-radius:5vh}
#d{left:4vw;font-size:3vh;line-height:1.25;padding:1.9vh 3.2vh 2vh;border-radius:3.2vh}#d small{display:block;font:500 2.5vh sans-serif;opacity:.95}#d u{display:block;height:.7vh;margin:1.1vh 0 1.2vh;border-radius:.35vh;background:rgba(255,255,255,.28);overflow:hidden}#d b{display:block;height:100%;border-radius:.35vh;background:#fff}
#w{position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);box-sizing:border-box;min-width:25vh;max-width:80vw;padding:3.4vh 3.4vh 2.8vh;border-radius:3.4vh;text-align:center;color:#ebebf0;font:500 2.7vh sans-serif;background:rgba(30,30,32,.8);opacity:0;transition:opacity .25s}#w.on{opacity:1}#w.bare{background:none}
#wb{position:relative;width:6.4vh;height:6.4vh;margin:0 auto 2.2vh}#wb i{position:absolute;left:2.85vh;top:0;width:.7vh;height:1.9vh;border-radius:.35vh;background:#fff;transform-origin:.35vh 3.2vh}#w.on #wb{animation:k .9s steps(8) infinite}#w.bad #wb{display:none}#w.bad{font-size:3.4vh}@keyframes k{to{transform:rotate(360deg)}}</style><video id=v playsinline autoplay></video><div id=s></div><div id=nb><div id=n class="h g"><span id=nt></span><small>@NOW@</small></div></div><div id=e class="h g"></div><div id=d class="h g"><span id=dt></span><u><b id=db></b></u><small id=dn></small></div><div id=w><div id=wb></div><span id=wt></span></div><script>
const F=@CFG@,L=@TEXTS@;let C=@CUES@,base=0,tries=0;const v=document.getElementById('v'),s=document.getElementById('s');let end=false,err='',cur=null,busy=false,over=false,timer=0;
// last/hold: intended position and pause. The browser resets its own when the video reloads, so these are the ones that count
let last=F.start,hold=false,loading=true,retry=0;
function T(){return loading||v.error?last:last=base+v.currentTime}
function D(){return F.remux?F.dur:(isFinite(v.duration)?v.duration:F.dur)}
// Clock over the video: 5 s when starting, seeking and resuming, and all the time while paused. skew: PC clock in local time minus the TV clock
const nw=document.getElementById('n'),nt=document.getElementById('nt'),en=document.getElementById('e'),dd=document.getElementById('d');let dl=null,skew=null,until=0,want=true,endT=0,at=0;
function show(){want=true;until=Date.now()+5000}
// starts the 5 s when the video moves: the TV may resume it by itself, and then no new playing event comes
function moves(){if(want){want=false;until=Date.now()+5000}}
function hm(t){return new Date(t).toISOString().slice(11,16)}
function hud(){const c=v.currentTime;if(c>at&&started&&!loading&&!hold&&!v.paused&&!v.seeking)moves();at=c;const now=Date.now()+(skew||0),on=skew!==null&&started&&!over&&!end&&(hold||v.paused||want||Date.now()<until),d=D();
nw.className=on?'h g on':'h g';en.className=on&&d?'h g on':'h g';const od=on&&dl&&(hold||v.paused);dd.className=od?'h g on':'h g';if(!on)return;if(od)up(dd);nt.textContent=hm(now);if(!d)return;
const x=now+Math.max(0,d-T())*1000;if(Math.abs(x-endT)>3000)endT=x;en.textContent=L.ends.replace('{time}',hm(endT));
up(en)}
// moves the panel up when the subtitles are in its place
function up(x){const H=innerHeight;let b=.04*H;if(s.textContent){const g=document.createRange();g.selectNodeContents(s);const q=g.getBoundingClientRect(),l=x.offsetLeft;
if(q.right>l-.02*H&&q.left<l+x.offsetWidth+.02*H&&q.top<H-b&&q.bottom>H-b-x.offsetHeight)b=H-q.top+.01*H}x.style.bottom=b+'px'}
function P(on){if(on&&(hold||v.paused))show();hold=!on;if(on)v.play().catch(()=>{});else v.pause()}
// swap: the source was changed and the old video is still on, so what it says no longer counts. ver: which source the page already knows
let swap=false,ver=0,noaud=false;
// turns on only the chosen sound track, without reopening the video. done: everything should be loaded by now; without the tracks, the PC sends another stream
function aud(done){if(!F.naud)return;const a=v.audioTracks;const n=!a?-1:a.length===F.naud[0]?F.aud:a.length===F.naud[1]?F.naud[2]:-1;if(n<0){if(done)noaud=true;return}noaud=false;if(!a[n].enabled)a[n].enabled=true;for(let i=0;i<a.length;i++)if(i!==n&&a[i].enabled)a[i].enabled=false}
function open(src){swap=false;v.src=src;if(hold)v.pause()}
const wb=document.getElementById('w'),wt=document.getElementById('wt');for(let i=0;i<8;i++){const x=wb.firstChild.appendChild(document.createElement('i'));x.style.opacity=.2+i*.1;x.style.transform='rotate('+i*45+'deg)'}let logs=[],alt=false,since=Date.now();
function say(){const b=(loading||buffering)&&!over&&!hold&&!end;if(!b)since=Date.now();const bad=err&&!started,x=bad?L.bad:b&&Date.now()-since>700?(started?L.load:L.open):'';if(x)wt.textContent=x;wb.className=(x?'on':'')+(started?'':' bare')+(bad?' bad':'')}
function again(why){clearTimeout(retry);if(over)return;logs.push(why+(F.alt?(alt?' [mp4]':' [mkv]'):''));if(F.alt&&!started)alt=!alt;if(tries++<(started?8:4)){loading=true;retry=setTimeout(()=>go(last),1800)}else{err=why;tick()}}
async function go(t){t=Math.max(0,D()?Math.min(t,D()-2):t);last=t;clearTimeout(retry);if(!F.remux){if(loading||v.error){loading=true;open(F.url)}else v.currentTime=t;return}
const n=go.n=(go.n||0)+1;loading=true;let k;try{k=(await(await fetch(F.url+'?key='+t)).json()).key}catch(e){if(n==go.n)again('network error');return}
if(n!=go.n||over)return;base=k;open(F.url+'?ss='+k+'&n='+n+(alt?'&f=mp4':''))}
function full(){return !!(document.fullscreenElement||document.webkitFullscreenElement)}
function lay(){const W=innerWidth,H=innerHeight,bar=v.videoWidth?Math.max(0,(H-W*v.videoHeight/v.videoWidth)/2):0;
let f=Math.min(.05*H,(bar-.014*H)/2.36);if(f<.034*H)f=.05*H;f=Math.min(.14*H,f*(F.scale||1));s.style.fontSize=f+'px';s.style.bottom=(.008*H+(F.subpos||0)/100*H)+'px';
// the current time goes inside the top black bar, smaller if needed. Without a bar where it is readable, it stays over the picture
const b=nw.parentNode.style,z=Math.min(.06*H,(bar-.018*H)/2.17),fit=z>=.034*H;nw.style.fontSize=(fit?z:.06*H)+'px';b.top=fit?0:'';b.height=fit?bar+'px':'';nw.style.boxShadow=fit?'none':''}
function sub(){const t=T()-(F.delay||0);let x='';for(const c of C)if(c[0]<=t&&t<c[1])x+=(x?'\\n':'')+c[2];if(x!==cur){cur=x;s.textContent=x}}
function tog(){P(v.paused)}
function jump(d){show();go(T()+d)}
function ok(){if(full())return tog();const p=document.documentElement;const r=(p.requestFullscreen||p.webkitRequestFullscreen).call(p);if(r&&r.catch)r.catch(()=>{})}
document.onclick=ok;document.onkeydown=e=>{const k=e.keyCode;if(k==13)ok();else if(k==37||k==412)jump(-10);else if(k==39||k==417)jump(10);else if(k==415)P(true);else if(k==19)P(false);else if(k==413)stop();else return;e.preventDefault()};
function stop(){end=over=true;v.pause();v.removeAttribute('src');v.load();s.textContent='';tick();setTimeout(()=>window.close(),300)}
let cut=-1,buffering=false;v.onended=()=>{if(swap)return;const t=T();if(F.remux&&F.dur&&t<F.dur-5&&Math.abs(t-cut)>3){cut=t;return again('stream cut')}end=true;tick()};let started=false,gone=0;v.onplaying=()=>{if(!swap)aud(true);started=true;buffering=false;moves()};
v.onwaiting=()=>{if(started&&!hold)buffering=true};v.oncanplay=()=>{if(started)buffering=false};
v.onerror=()=>{if(over||swap)return;const w=('error '+(v.error&&v.error.code)+' '+(v.error&&v.error.message||'')).trim();again(w)};
v.onloadedmetadata=()=>{if(swap)return;lay();aud(false);if(loading){if(!F.remux&&last>0)v.currentTime=last;loading=false}};v.ontimeupdate=()=>{if(v.currentTime>1&&!v.error)tries=0};onresize=lay;
async function tick(){if(busy)return;busy=true;const ab=window.AbortController?new AbortController():null,lim=ab&&setTimeout(()=>ab.abort(),5000);try{const r=await fetch(location.pathname,{method:'POST',signal:ab?ab.signal:undefined,body:JSON.stringify({log:logs.splice(0),pos:T(),dur:D()||0,
paused:hold||(v.paused&&v.readyState>2),ready:swap||loading?0:v.readyState,ver,full:full(),noaud:noaud&&!swap,end,err,buf:buffering,load:loading&&started&&!hold,clk:skew===null})});gone=r.status==404?gone+1:0;if(gone&&over)clearInterval(timer);else if(gone==3)setTimeout(stop,0);if(r.ok)for(const c of await r.json()){if(c[0]=='play')P(true);else if(c[0]=='pause')P(false);else if(c[0]=='seek'){show();go(c[1])}else if(c[0]=='aud'){F.aud=c[1];F.naud=c[2];if(!loading)aud(true)}else if(c[0]=='src'){F.aud=c[5];F.naud=c[6];const t=T();show();F.url=c[1];F.remux=c[2];F.dur=c[3]||F.dur;ver=c[4];go.n=(go.n||0)+1;tries=0;base=0;last=t;loading=swap=true;err='';end=false;go(t)}else if(c[0]=='clock')skew=c[1]*1000-Date.now();else if(c[0]=='dl'){dl=c[1];if(dl){document.getElementById('dt').textContent=dl[1];document.getElementById('dn').textContent=dl[2];document.getElementById('db').style.width=dl[0]+'%'}}else if(c[0]=='cues'){C=c[1];cur=null}else if(c[0]=='scale'){F.scale=c[1];lay()}else if(c[0]=='delay'){F.delay=c[1];cur=null}else if(c[0]=='subpos'){F.subpos=c[1];lay()}else if(c[0]=='stop')setTimeout(stop,0)}}catch(e){}busy=false}
setInterval(sub,100);setInterval(hud,250);setInterval(say,250);timer=setInterval(tick,500);lay();go(F.start);</script>""".replace("@NOW@", html.escape(tr("Current time"))).replace("@TEXTS@", json.dumps({"ends": tr("Ends at {time}"), "bad": tr("The TV could not open this video"), "load": tr("Loading…"), "open": tr("Opening the video…")}).replace("<", "\\u003c"))

# For an address that is no longer valid, as when the video is stopped before the TV opens the page. It closes itself where the browser allows it
GONE_PAGE = """<!doctype html><meta charset=utf-8><title>TV Cast</title><style>html,body{margin:0;height:100%;background:#000;color:#ebebf0;font-family:sans-serif;cursor:none}body{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}b{font-size:5vh}p{font-size:3vh;opacity:.75;margin:2vh 8vw}</style><b>TV Cast</b><p>@TEXT@</p><script>setTimeout(()=>window.close(),300)</script>""".replace("@TEXT@", html.escape(tr("This video was closed. Choose another one on the phone or on the computer.")))

def down_clean(d):
    """Only the expected numbers of the download progress sent by the Kodi add-on, or None."""
    if not isinstance(d, dict): return None
    n = lambda k: float(d[k]) if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) and 0 <= d[k] < 1e15 else 0.0
    return {"p": min(100.0, n("p")), "size": int(n("size")), "rate": int(n("rate")), "up": int(n("up")), "seeds": int(n("seeds")), "peers": int(n("peers")),
            "eta": int(n("eta")) if d.get("eta") is not None else None, "done": d.get("done") is True}

def down_lines(d):
    """[percentage, top line, bottom line] of the panel on the TV, or None."""
    d = down_clean(d)
    if not d: return None
    if d["done"]: return [100, tr("Download finished"), ""]
    dec = lambda v: f"{v:.1f}".replace(".", DEC)
    amount = lambda b: dec(b / 1e9) + " GB" if b >= 1e9 else dec(b / 1e6) + " MB" if b >= 1e6 else f"{int(b / 1e3)} kB" if b >= 1e3 else f"{int(b)} B"
    p = d["p"]; b = []
    if d["eta"] is not None:
        m = int(d["eta"] / 60 + .5); b.append(tr("Time left: {time}", time=tr("more than a day") if d["eta"] >= 86400 else tr("less than 1 min") if m < 1 else f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"))
    s = d["seeds"]; b += [tr("Uploading {rate}/s", rate=amount(d["up"])), trn("{n} source", "{n} sources", s)]
    return [round(p, 1), tr("{rate}/s of {size} ({pct}%)", rate=amount(d["rate"]), size=amount(d["size"]), pct=dec(p)), " · ".join(b)]

class PageSource(Source):
    """The page above. Every 0.5 s it sends its state and receives the pending commands."""
    mime = "text/html; charset=utf-8"; kind = "page"; seekable = False
    def __init__(self, cues, url, start=0.0, remux=False, dur=0.0, scale=1.0, delay=0.0, subpos=0.0, alt=False, aud=None, naud=None):
        self.cfg = {"url": url, "start": start, "remux": remux, "dur": dur, "scale": scale, "delay": delay, "subpos": subpos, "alt": alt, "aud": aud, "naud": naud}; self.cues = cues; self._build()
        self.cmds = []; self.logs = []; self.last = None; self.seen = 0.0; self.ver = 0; self.lock = threading.Lock()
        self.has_subs = bool(cues); self.held = self.away = False; self.resume = False; self.grace = self.lost = 0.0       # held: the TV shows the HDMI input and froze the page; resume: it was playing
    def _build(self):
        js = lambda o: json.dumps(o).replace("<", "\\u003c")
        self.data = WEB_PAGE.replace("@CFG@", js(self.cfg)).replace("@CUES@", js(self.cues)).encode("utf-8")
    def reopen(self, pos, play):
        """Rebuilds the page at `pos`, with everything that changed since it opened, for when the TV discarded it."""
        with self.lock:
            self.cfg["start"] = pos; self._build(); self.ver = 0; self.last = None; self.cmds = [] if play else [("pause",)]; self.down = None
    def post(self, d):
        num = lambda k: float(d[k]) if isinstance(d.get(k), (int, float)) and 0 <= d[k] < 1e6 else 0.0
        with self.lock:
            if num("ver") == self.ver: self.last = {**{k: num(k) for k in ("pos", "dur", "ready")}, **{k: bool(d.get(k)) for k in ("paused", "full", "end", "buf", "load", "noaud")}, "err": str(d.get("err") or "")[:160]}
            if isinstance(d.get("log"), list): self.logs += [str(x)[:200] for x in d["log"][:5]]
            self.seen = time.time(); c, self.cmds = self.cmds, []
        if d.get("clk"): c = c + [("clock", self.seen + time.localtime(self.seen).tm_gmtoff)]      # the time comes from the PC, since the TV clock may be wrong
        return c
    def send(self, *c):
        with self.lock:
            self.cmds.append(c); k = c[0] if c else ""
            if k == "src": self.cfg.update(url=c[1], remux=c[2], dur=c[3] or self.cfg["dur"], aud=c[5], naud=c[6])
            elif k == "aud": self.cfg.update(aud=c[1], naud=c[2])
            elif k == "cues": self.cues = c[1]
            elif k in ("scale", "delay", "subpos"): self.cfg[k] = c[1]
            if c and c[0] == "cues": self.has_subs = bool(c[1]) if len(c) > 1 else False

class ProxySource(Source):
    def __init__(self, url, mime, headers=None):
        self.url = url; self.mime = mime; self.headers = headers or {}


class FfmpegSource(Source):
    seekable = False; mime = "video/mp2t"

    def __init__(self, inputs, args, start=0.0):
        self.inputs = inputs; self.args = args; self.start = start      # inputs: list of url and headers
        self._track()

    def _track(self): self.live = set(); self.procs = set(); self.closes = 0; self.closed = False
    def close(self):
        """Release what is running now. The source stays usable, since it may be offered to the TV again."""
        self.closed = True; self.closes += 1
        for c in list(self.live):
            try: c.shutdown(socket.SHUT_RDWR)
            except OSError: pass
        for p in list(self.procs): p.kill()

    def cmd(self):
        c = ["ffmpeg", "-nostdin", "-loglevel", "error"]
        for url, hdr in self.inputs:
            if hdr: c += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in hdr.items())]
            if self.start > 0: c += ["-ss", f"{self.start:.2f}"]
            c += ["-i", url]
        return c + self.args + ["-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-mpegts_flags", "+resend_headers", "-f", "mpegts", "pipe:1"]


class RemuxSource(FfmpegSource):
    """File of the PC or link from Kodi whose sound or container the TV browser rejects: the video is copied, not reencoded, and the sound is converted if needed.
    The stream has no position: to seek, the page asks /token.mkv?key=<s> for the keyframe where it can start and opens ?ss=<s>."""
    mime = "video/x-matroska"
    def __init__(self, path, audio=None, acopy=False, t0=0.0):
        super().__init__([(path, {})], []); self.path = path; self.t0 = t0
        snd = [] if audio is None else ["-map", f"0:a:{audio}"] + (["-c:a", "copy"] if acopy else ["-c:a", "ac3", "-b:a", "640k"])
        self.args = ["-map", "0:v:0", *snd, "-c:v", "copy"]
    def key(self, pos):         # in a torrent the requested part may still be downloading, so wait longer
        net = ({"User-Agent": UA}, 30) if "://" in self.path else ()
        return max(0.0, key_before(self.path, pos + self.t0, *net) - self.t0) if pos > 0 else 0.0
    def cmd(self, ss=0.0):
        return ["ffmpeg", "-nostdin", "-loglevel", "error", *(["-user_agent", UA] if "://" in self.path else []), *(["-ss", f"{ss + 0.2:.3f}", "-noaccurate_seek"] if ss > 0 else []), "-i", self.path, *self.args,
                "-sn", "-dn", "-map_chapters", "-1", "-avoid_negative_ts", "make_zero", "-f", "matroska", "pipe:1"]


class RelaySource(Source):
    """Remote file read in chunks, only for ffmpeg on this PC: on a continuous connection YouTube limits the speed to little more than that of the video."""
    kind = "relay"
    def __init__(self, url, headers, size, chunk): self.url = url; self.headers = headers or {}; self.size = size; self.chunk = chunk


class LinkRemux(RemuxSource):
    """Video of a link, from YouTube or another site, for the page: picture and sound, from one or two addresses, joined without reencoding."""
    def __init__(self, inputs, args):
        FfmpegSource.__init__(self, inputs, args); self.path = inputs[0][0]; self.t0 = 0.0
    def key(self, pos): return max(0.0, key_before(self.inputs[0][0], pos, self.inputs[0][1])) if pos > 0 else 0.0
    log = staticmethod(lambda m: None); renew = None          # renew: replaces `inputs` with new addresses of the same video
    def cmd(self, ss=0.0, mp4=False):
        c = FfmpegSource(self.inputs, self.args, start=ss + 0.05 if ss > 0 else 0.0).cmd()      # slightly after the keyframe, so that it starts from it
        return c[:c.index("-muxdelay")] + ["-sn", "-dn", "-map_chapters", "-1", "-avoid_negative_ts", "make_zero",
                *(["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4"] if mp4 else ["-f", "matroska"]), "pipe:1"]


SND_OK = {"aac", "ac3", "eac3", "flac", "opus", "mp3"}                # sound the TV browser plays. DTS was tested and is silent
BOX_OK = {".mkv": "video/x-matroska", ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm"}
SUB_TXT = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}

def probe(path):
    """Tracks of the file: {"dur", "t0", "v": codec, "a": [{codec, default, ch}], "s": [{codec, lang}]}."""
    try:
        cmd = ["ffprobe", "-v", "error"] + (["-user_agent", UA] if "://" in path else []) + [
            "-show_entries", "format=duration,start_time:stream=codec_type,codec_name,channels:stream_disposition=default,attached_pic:stream_tags=language",
            "-of", "json", path]
        o = json.loads(subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout)
    except (subprocess.TimeoutExpired, ValueError, OSError): raise PlayError(tr("Could not read this video"))
    def num(x):
        try: return max(0.0, float(x))
        except (TypeError, ValueError): return 0.0
    st = o.get("streams") or []; by = lambda k: [s for s in st if s.get("codec_type") == k]; dis = lambda s, k: bool((s.get("disposition") or {}).get(k))
    vid = [s for s in by("video") if not dis(s, "attached_pic")]
    aud = by("audio")
    if not vid and not aud: raise PlayError(tr("This file has no media"))
    f = o.get("format") or {}
    return {"dur": num(f.get("duration")), "t0": num(f.get("start_time")), "v": vid[0].get("codec_name", "") if vid else "",
            "a": [{"codec": s.get("codec_name", ""), "default": dis(s, "default"), "ch": s.get("channels") or 2} for s in aud],
            "s": [{"codec": s.get("codec_name", ""), "lang": ((s.get("tags") or {}).get("language") or "").lower()} for s in by("subtitle")]}

def cues_of(path, emb=None, reg=None):
    """Lines of the subtitles in a text file, when emb=None, or in track `emb` inside the video. `reg` keeps the process, so it can be cancelled."""
    if emb is None and path.lower().split("?")[0].endswith(".srt"): return srt_cues(read_srt(path))
    if "://" not in path and not os.path.isfile(path): raise PlayError(tr("Subtitles not found"))
    cmd = ["nice", "-n", "10", "ffmpeg", "-nostdin", "-loglevel", "error"] + (["-user_agent", UA] if "://" in path else []) + [
        "-i", path, "-map", f"0:s:{emb or 0}", "-c:s", "srt", "-f", "srt", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if reg is not None: reg.add(p)
    try: out = p.communicate(timeout=600)[0]
    except subprocess.TimeoutExpired: p.kill(); p.wait(); out = b""
    finally:
        if reg is not None: reg.discard(p)
    c = srt_cues(out.decode("utf-8", "replace"))
    if not c: raise PlayError(tr("Could not read these subtitles"))
    return c


class SubParts:
    """Lines of embedded subtitles, read in parts: first around what is on the screen, then the rest. Keeps what it has read."""
    BACK = 30                                              # reads from a bit earlier, to catch a line that has already started
    def __init__(self, media, emb, dur, t0): self.media = media; self.emb = emb; self.dur = dur; self.t0 = t0; self.cov = []; self.c = {}; self.warned = False; self.lock = threading.Lock()
    def cues(self):
        with self.lock: return sorted(self.c.values())
    def gap(self, pos):
        """First unread range from `pos` on, as start and end. If everything after it was read, the one missing before it. None when nothing is missing."""
        with self.lock: cov = sorted(self.cov)
        out = []; a = 0.0
        for x, y in cov:
            if x > a + 0.01: out.append((a, x))
            a = max(a, y)
        if a < self.dur: out.append((a, self.dur))
        for a, b in out:
            if b > pos: return max(a, min(pos, b)), b
        return out[0] if out else None
    def cmd(self, a, b):
        start = max(0.0, a - self.BACK) + self.t0
        return ["nice", "-n", "10", "ffmpeg", "-nostdin", "-loglevel", "error", *(["-user_agent", UA] if "://" in self.media else []), *(["-ss", f"{start:.3f}"] if a > self.BACK else []), "-copyts", "-i", self.media,
                "-map", f"0:s:{self.emb}", *(["-to", f"{b + self.t0:.3f}"] if b < self.dur else []), "-c:s", "srt", "-flush_packets", "1", "-f", "srt", "pipe:1"]
    def put_part(self, a, text):
        """Lines that already came out of a read still in progress: they count up to the start of the last one."""
        new = [[round(x - self.t0, 3), round(y - self.t0, 3), t] for x, y, t in srt_cues(text)]
        if not new: return
        e = max(x for x, _, _ in new)
        with self.lock:
            self.c.update({(x, t): [x, y, t] for x, y, t in new})
            if e > a: self.cov = [c for c in self.cov if c[0] != a or c[1] > e] + [(a, e)]
    def put(self, a, b, text):
        new = [[round(x - self.t0, 3), round(y - self.t0, 3), t] for x, y, t in srt_cues(text)]
        with self.lock:
            self.c.update({(x, t): [x, y, t] for x, y, t in new}); self.cov.append((a, b if b < self.dur else self.dur + 1))


def _private(addr):
    try: return ipaddress.ip_address(addr.split("%")[0]).is_private
    except ValueError: return False


class MediaServer:
    """HTTP from the PC to the TV: only answers private addresses of the local network, and only what was registered under a random 128 bit name."""
    def __init__(self):
        self.items = {}; self.lock = threading.Lock(); self.srv = None; self.port = 0
        self.procs = set(); self.relays = []; self.last_error = ""

    def start(self):
        if self.srv: return
        ms = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"; timeout = 60
            def log_message(self, fmt, *a):
                if os.environ.get("TVCAST_PLAY_DEBUG"): print("[media]", self.client_address[0], self.command, self.path[:12], self.headers.get("Range"), fmt % a if a else fmt, flush=True)

            def _src(self):
                if not _private(self.client_address[0]): self.send_error(403); return None
                tok = urllib.parse.urlparse(self.path).path.strip("/").split("/")[0].split(".")[0]      # also accepts /token.mp4, since some TVs look at the extension
                with ms.lock: s = ms.items.get(tok)
                if s is None:
                    if self.command == "GET" and "text/html" in self.headers.get("Accept", ""):          # opened as a page, not as a video
                        b = GONE_PAGE.encode(); self.send_response(200); self.send_header("Content-Type", PageSource.mime); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
                    else: self.send_error(404)
                    return None
                return s

            def _head(self, code, s, extra, length, mime=None):
                self.send_response(code); self.send_header("Content-Type", mime or s.mime); self.send_header("Server", "TVCast")
                self.send_header("transferMode.dlna.org", "Interactive" if s.kind == "image" else "Streaming")
                op = "01" if s.seekable else "00"
                self.send_header("contentFeatures.dlna.org", f"DLNA.ORG_OP={op};DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
                if s.seekable: self.send_header("Accept-Ranges", "bytes")
                if getattr(s, "sub_url", None): self.send_header("CaptionInfo.ex", s.sub_url)
                for k, v in extra: self.send_header(k, v)
                if length is not None: self.send_header("Content-Length", str(length))
                else: self.send_header("Connection", "close"); self.close_connection = True
                self.end_headers()

            def do_HEAD(self): self._go(False)
            def do_GET(self): self._go(True)
            def do_POST(self):
                s = self._src()
                if s is None: return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if not isinstance(s, PageSource) or not 0 < n <= 4000: raise ValueError
                    d = json.loads(self.rfile.read(n))
                    if not isinstance(d, dict): raise ValueError
                except (ValueError, OSError): self.send_error(400); return
                o = json.dumps(s.post(d)).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(o))); self.end_headers(); self.wfile.write(o)

            def _go(self, body):
                s = self._src()
                if s is None: return
                try:
                    if isinstance(s, (SubSource, PageSource)):
                        self._head(200, s, [], len(s.data))
                        if body: self.wfile.write(s.data)
                    elif isinstance(s, RelaySource): self._relay(s, body)
                    elif isinstance(s, FileSource): self._file(s, body)
                    elif isinstance(s, ProxySource): self._proxy(s, body)
                    elif isinstance(s, RemuxSource) and body and "key=" in urllib.parse.urlparse(self.path).query:
                        try: k = s.key(min(1e6, float(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["key"][0])))
                        except (KeyError, ValueError): self.send_error(400); return
                        except PlayError: self.send_error(503); return
                        o = json.dumps({"key": k}).encode(); self.send_response(200); self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(o))); self.end_headers(); self.wfile.write(o)
                    elif isinstance(s, FfmpegSource): self._ffmpeg(s, body)
                except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout): self.close_connection = True
                except OSError: self.close_connection = True

            def _range(self, size):
                r = self.headers.get("Range")
                if not r: return None
                m = re.match(r"bytes=(\d*)-(\d*)$", r.strip())
                if not m or (not m.group(1) and not m.group(2)): return None
                if m.group(1):
                    a = int(m.group(1)); b = int(m.group(2)) if m.group(2) else size - 1
                else:
                    n = int(m.group(2)); a = max(0, size - n); b = size - 1
                return (a, min(b, size - 1)) if a < size and a <= b else False

            def _file(self, s, body):
                rg = self._range(s.size)
                if rg is False:
                    self.send_response(416); self.send_header("Content-Range", f"bytes */{s.size}"); self.send_header("Content-Length", "0"); self.end_headers(); return
                a, b = rg if rg else (0, s.size - 1)
                self._head(206 if rg else 200, s, [("Content-Range", f"bytes {a}-{b}/{s.size}")] if rg else [], b - a + 1)
                if not body: return
                with open(s.path, "rb") as f:
                    f.seek(a); left = b - a + 1
                    while left > 0:
                        d = f.read(min(256 * 1024, left))
                        if not d: break
                        self.wfile.write(d); left -= len(d)

            def _relay(self, s, body):
                if not ipaddress.ip_address(self.client_address[0]).is_loopback: self.send_error(403); return
                rg = self._range(s.size)
                if rg is False: self.send_response(416); self.send_header("Content-Length", "0"); self.end_headers(); return
                a, b = rg if rg else (0, s.size - 1)
                self._head(206 if rg else 200, s, [("Content-Range", f"bytes {a}-{b}/{s.size}")] if rg else [], b - a + 1)
                if not body: return
                self.connection.settimeout(None)                 # video paused: ffmpeg stops reading and this waits; when it ends, it closes the connection
                fails = 0
                while a <= b and fails < 4:
                    end = min(b, a + s.chunk - 1); req = urllib.request.Request(s.url, headers={"User-Agent": UA, **s.headers, "Range": f"bytes={a}-{end}"})
                    try: up = urllib.request.urlopen(req, timeout=20)
                    except urllib.error.HTTPError as e:
                        ms.last_error = f"the site refused the read (HTTP {e.code})"; fails += 1; time.sleep(0.5 * fails); continue
                    except Exception: fails += 1; time.sleep(0.5 * fails); continue
                    with up:
                        if up.status != 206: return              # the requested range was ignored, so it cannot continue from the right point
                        while a <= end:
                            try: d = up.read(min(64 * 1024, end - a + 1))
                            except Exception: d = b""            # dropped in the middle of the chunk: ask again from here
                            if not d: fails += 1; break
                            self.wfile.write(d); a += len(d); fails = 0

            def _proxy(self, s, body):
                h = {"User-Agent": UA, **s.headers}
                if self.headers.get("Range"): h["Range"] = self.headers["Range"]
                req = urllib.request.Request(s.url, headers=h)
                try: up = urllib.request.urlopen(req, timeout=20)
                except urllib.error.HTTPError as e:
                    if e.code == 416: self.send_response(416); self.send_header("Content-Length", "0"); self.end_headers(); return
                    self.send_error(502); return
                except Exception: self.send_error(502); return
                with up:
                    code = up.status; length = up.headers.get("Content-Length")
                    extra = [("Content-Range", up.headers["Content-Range"])] if up.headers.get("Content-Range") else []
                    if not up.headers.get("Accept-Ranges") and code == 200: s.seekable = False
                    self._head(code if code in (200, 206) else 200, s, extra, int(length) if length and length.isdigit() else None)
                    if not body: return
                    while True:
                        d = up.read(256 * 1024)
                        if not d: break
                        self.wfile.write(d)

            def _ffmpeg(self, s, body):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); link = isinstance(s, LinkRemux); mp4 = link and q.get("f") == ["mp4"]
                self._head(200, s, [], None, "video/mp4" if mp4 else None)
                if not body: return
                rx = isinstance(s, RemuxSource); ss = 0.0; sent = retried = 0; t0 = time.time()
                if rx:
                    try: ss = min(max(0.0, float(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("ss", ["0"])[0])), 1e6)
                    except ValueError: pass
                # A paused TV stops reading for as long as the pause lasts, so there is no write timeout.
                self.connection.settimeout(None); closes = s.closes; s.live.add(self.connection); p = None
                def spawn():
                    p = subprocess.Popen(s.cmd(ss, True) if mp4 else s.cmd(ss) if rx else s.cmd(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
                    ms.procs.add(p); s.procs.add(p)
                    if s.closes != closes: p.kill()
                    return p
                def forget(p):
                    try: p.wait(2)
                    except subprocess.TimeoutExpired: p.kill()
                    ms.procs.discard(p); s.procs.discard(p)
                try:
                    p = spawn()
                    while True:
                        d = self._pull(p)
                        if not d:
                            if sent or not link or retried or s.closed or not s.renew: break
                            retried = 1; s.log("the site delivered nothing at this address: asking for another" + (f" ({ms.last_error})" if ms.last_error else "")); forget(p)
                            try: s.renew()
                            except Exception as e: s.log("could not get another address: " + str(e)); break
                            if s.closed: break
                            p = spawn(); continue
                        self.wfile.write(d); s.sent = getattr(s, "sent", 0) + len(d); sent += len(d)
                finally:
                    s.live.discard(self.connection)
                    if p:
                        if link: s.log(f"TV read: {'mp4' if mp4 else 'mkv'} from {ss:.0f} s, {sent / 1e6:.1f} MB in {time.time() - t0:.1f} s" + (f", ffmpeg exited with {p.returncode}" if p.poll() else ""))
                        p.kill(); forget(p); p.stdout.close()

            def _pull(self, p):
                """Next chunk from ffmpeg. While the source is silent, notices that the TV hung up."""
                w = select.poll(); w.register(p.stdout, select.POLLIN)
                while not w.poll(3000):
                    try:
                        if not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT): raise ConnectionResetError
                    except BlockingIOError: pass
                return p.stdout.read(188 * 700)

        class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True; allow_reuse_address = True; request_queue_size = 16
        for port in (*range(8770, 8780), 0):                 # a known range, for those who use a firewall
            try: self.srv = Srv(("0.0.0.0", port), H); break
            except OSError:
                if not port: raise
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def add(self, src):
        self.start(); tok = uuid.uuid4().hex
        with self.lock: self.items[tok] = src
        return tok

    def relay(self, url, headers, size, chunk):
        """Local address that reads `url` in chunks. Keeps the last 8, since seeking in the video uses the same ones."""
        with self.lock:
            tok = next((k for k in self.relays if self.items[k].url == url), None)
        if tok is None: tok = self.add(RelaySource(url, headers, size, chunk))
        with self.lock:
            self.relays = [k for k in self.relays if k != tok] + [tok]
            for k in self.relays[:-8]: self.items.pop(k, None)
            self.relays = self.relays[-8:]
        return f"http://127.0.0.1:{self.port}/{tok}"

    def drop(self, tok):
        with self.lock:
            s = self.items.pop(tok, None)
            if s and s.sub_tok: self.items.pop(s.sub_tok, None)
        if s: s.close()

    def stop(self):
        for p in list(self.procs):
            try: p.kill()
            except Exception: pass
        if self.srv: self.srv.shutdown(); self.srv.server_close(); self.srv = None


class ImageMark(FileSource):
    seekable = False


# ===================================================================== DLNA receiver of the TV
class Dlna:
    """UPnP AVTransport control of the DLNA receiver of the TV. The port and paths come from the device description."""
    def __init__(self, ip):
        self.ip = ip; self.ctl = None; self.lock = threading.Lock()

    def _discover(self):
        """Finds the MediaRenderer of the TV by SSDP, filtering by its IP, since the network may have other receivers."""
        s = search_socket(1.0)
        msg = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\nMX: 1\r\n'
               'ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n').encode()
        loc = None
        try:
            for _ in range(2):
                s.sendto(msg, ("239.255.255.250", 1900)); end = time.time() + 2.5
                while time.time() < end and not loc:
                    try: d, a = s.recvfrom(4096)
                    except OSError: continue
                    m = re.search(rb"(?i)\r\nLOCATION: *([^\r]+)", d)
                    if m and a[0] == self.ip: loc = m.group(1).decode()
                if loc: break
        except OSError: pass
        finally: s.close()
        if not loc: raise PlayError(tr("The TV did not answer as a media receiver (DLNA). Is it on and in the same network?"))
        u = urllib.parse.urlparse(loc)
        if u.hostname != self.ip: raise PlayError(tr("Unexpected address of the media receiver"))
        try: x = urllib.request.urlopen(loc, timeout=5).read(300000).decode("utf-8", "replace")
        except (OSError, ValueError, http.client.HTTPException): raise PlayError(tr("The TV did not answer the playback command"))
        for m in re.finditer(r"<service>(.*?)</service>", x, re.S):
            t = re.search(r"<serviceType>urn:schemas-upnp-org:service:AVTransport:1", m.group(1)); c = re.search(r"<controlURL>([^<]+)", m.group(1))
            if t and c: return f"{u.scheme}://{u.netloc}" + urllib.parse.urljoin("/", c.group(1))
        raise PlayError(tr("The TV does not offer playback control (AVTransport)"))

    def soap(self, act, body="", timeout=8, retry=True):    # retry=False in slow commands such as Play: repeating does not help and doubles the wait
        with self.lock:
            if not self.ctl: self.ctl = self._discover()
            url = self.ctl
        env = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
               f'<u:{act} xmlns:u="urn:schemas-upnp-org:service:AVTransport:1"><InstanceID>0</InstanceID>{body}</u:{act}></s:Body></s:Envelope>')
        rq = urllib.request.Request(url, env.encode(), {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"urn:schemas-upnp-org:service:AVTransport:1#{act}"'})
        try: return urllib.request.urlopen(rq, timeout=timeout).read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            t = e.read().decode("utf-8", "replace"); c = re.search(r"<errorCode>(\d+)", t)
            code = c.group(1) if c else str(e.code)
            raise PlayError({"701": tr("The TV is still loading: try again in a moment"),
                             "714": tr("The TV does not accept this media format"), "716": tr("The TV could not open this content"),
                             "715": tr("The TV could not open this content"), "718": tr("Invalid command for the TV")}.get(code) or tr("The TV refused the command {act} (error {code})", act=act, code=code), "busy" if code == "701" else "")
        except (OSError, http.client.HTTPException):
            if retry: self.ctl = None; return self.soap(act, body, timeout, False)    # the port may have changed after the TV restarted
            raise PlayError(tr("The TV did not answer the playback command"))

    @staticmethod
    def tag(x, t):
        m = re.search(f"<{t}>(.*?)</{t}>", x, re.S); return html.unescape(m.group(1)) if m else ""

    @staticmethod
    def didl(url, title, mime, kind, duration=0, sub=None):
        d = int(duration or 0); dur = f' duration="{d // 3600}:{d // 60 % 60:02d}:{d % 60:02d}"' if d > 0 and kind != "image" else ""   # the TV shows the duration in its progress bar
        cls = {"image": "object.item.imageItem", "audio": "object.item.audioItem.musicTrack"}.get(kind, "object.item.videoItem")
        pv = f' pv:subtitleFileType="SRT" pv:subtitleFileUri="{html.escape(sub)}"' if sub else ""      # each maker reads the subtitles in its own way, so send all of them
        cap = (f'<res protocolInfo="http-get:*:text/srt:*">{html.escape(sub)}</res><sec:CaptionInfo sec:type="srt">{html.escape(sub)}</sec:CaptionInfo>'
               f'<sec:CaptionInfoEx sec:type="srt">{html.escape(sub)}</sec:CaptionInfoEx>') if sub else ""
        ns = ' xmlns:pv="http://www.pv.com/pvns/" xmlns:sec="http://www.sec.co.kr/"' if sub else ""
        return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"' + ns + '>'
                f'<item id="0" parentID="-1" restricted="1"><dc:title>{html.escape(title or "TV Cast")}</dc:title><upnp:class>{cls}</upnp:class>'
                f'<res protocolInfo="http-get:*:{mime}:*"{dur}{pv}>{html.escape(url)}</res>{cap}</item></DIDL-Lite>')

    def load(self, url, title, mime, kind, duration=0, sub=None):
        self.soap("SetAVTransportURI", f"<CurrentURI>{html.escape(url)}</CurrentURI><CurrentURIMetaData>{html.escape(self.didl(url, title, mime, kind, duration, sub))}</CurrentURIMetaData>")

    def play(self): self.soap("Play", "<Speed>1</Speed>", timeout=30, retry=False)         # the TV only answers after opening the file
    def pause(self): self.soap("Pause")
    def stop(self): self.soap("Stop")

    def seek(self, sec):
        sec = max(0, int(sec)); self.soap("Seek", f"<Unit>REL_TIME</Unit><Target>{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}</Target>")

    @staticmethod
    def secs(t):
        m = re.match(r"^(\d+):(\d+):(\d+)", t or "")
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else 0.0

    def status(self):
        ti = self.soap("GetTransportInfo", timeout=5); pi = self.soap("GetPositionInfo", timeout=5)
        return self.tag(ti, "CurrentTransportState"), float(self.secs(self.tag(pi, "RelTime"))), float(self.secs(self.tag(pi, "TrackDuration")))


# ===================================================================== resolving the address
def _head_info(url, headers=None):
    """Content type, content range and whether it accepts Range, for a remote address. All empty when it fails."""
    try:
        rq = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0", **(headers or {})})
        with urllib.request.urlopen(rq, timeout=12) as r:
            ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            return ct, r.headers.get("Content-Range"), r.status == 206
    except Exception: return None, None, False


_found = {}; FOUND_TTL = 3600; BUSY_WAIT = 120      # answers of yt-dlp by address, to avoid asking the site again, since it blocks who asks too much

def _is_page(url):
    """Links already known to need yt-dlp, so the site is not asked for the content type first."""
    return bool(youtube_id(url)) or url in _found

def _ytdlp(url, fresh=False):
    """What yt-dlp found at `url`. fresh: asks again, ignoring the stored answer."""
    if not shutil.which("yt-dlp"): raise PlayError(tr("This site needs yt-dlp installed on the computer."))
    host = (urllib.parse.urlparse(url).hostname or "").removeprefix("www.").replace("youtu.be", "youtube.com"); now = time.time()
    t, out = _found.get(url, (0, ""))
    if out and not fresh and now - t < FOUND_TTL: return json.loads(out)
    busy = PlayError(tr("YouTube blocked the requests of this computer for a while (too many attempts in a row). Wait a few minutes and try again.") if host.endswith("youtube.com") else tr("The site blocked the requests of this computer for a while (too many attempts in a row). Wait a few minutes and try again."))
    if now - _found.get("!" + host, (0, ""))[0] < BUSY_WAIT: raise busy          # insisting only makes the block longer
    js = ["--js-runtimes", "node"] if shutil.which("node") and not shutil.which("deno") else []      # without this YouTube offers fewer formats
    try:
        for opt in ([js, []] if js else [[]]):
            p = subprocess.run(["yt-dlp", "-J", "--no-playlist", "--no-warnings", "--socket-timeout", "15", *opt, url], capture_output=True, text=True, timeout=60)
            if "no such option" not in (p.stderr or ""): break                   # old yt-dlp
    except subprocess.TimeoutExpired: raise PlayError(tr("The site took too long to describe the video."))
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()[-1:] or [""]
        if re.search(r"DRM|protected", p.stderr or "", re.I): raise PlayError(tr("This video is protected (DRM) and cannot be sent directly: use screen mirroring."), "drm")
        if re.search(r"not a bot|HTTP Error 429|Too Many Requests", p.stderr or ""): _found["!" + host] = (time.time(), ""); raise busy
        if "Unsupported URL" in (p.stderr or ""): raise PlayError(tr("This page has no video that can be sent to the TV."))
        raise PlayError(tr("Could not find a video in this page: {error}", error=re.sub(r"^ERROR: ?(\[[^\]]+\] )?", "", err[0])[:120]) if err[0] else tr("Could not find a video in this page."))
    try: info = json.loads(p.stdout)
    except ValueError: raise PlayError(tr("Unexpected answer from yt-dlp"))
    if not info.get("is_live"):
        while len(_found) > 12: _found.pop(next(iter(_found)))
        _found.pop(url, None); _found[url] = (now, p.stdout)
    return info


def _names(text): return dict(x.split(": ") for x in text.split(", "))

LANGS = _names(tr("af: Afrikaans, am: Amharic, ar: Arabic, bg: Bulgarian, bn: Bengali, ca: Catalan, cs: Czech, da: Danish, de: German, el: Greek, en: English, es: Spanish, et: Estonian, fa: Persian, fi: Finnish, fil: Filipino, fr: French, gu: Gujarati, he: Hebrew, iw: Hebrew, hi: Hindi, hr: Croatian, hu: Hungarian, id: Indonesian, it: Italian, ja: Japanese, kn: Kannada, ko: Korean, lt: Lithuanian, lv: Latvian, ml: Malayalam, mr: Marathi, ms: Malay, nl: Dutch, no: Norwegian, pa: Punjabi, pl: Polish, pt: Portuguese, ro: Romanian, ru: Russian, sk: Slovak, sl: Slovenian, sr: Serbian, sv: Swedish, sw: Swahili, ta: Tamil, te: Telugu, th: Thai, tr: Turkish, uk: Ukrainian, ur: Urdu, vi: Vietnamese, zh: Chinese"))
REGIONS = _names(tr("BR: Brazil, PT: Portugal, US: US, GB: UK, IN: India, ES: Spain, MX: Mexico, 419: Latin America, Hans: simplified, Hant: traditional"))

def _aud_formats(info):
    return [f for f in info.get("formats", []) if f.get("url") and f.get("protocol") in ("https", "http") and f.get("vcodec") in (None, "none")
            and f.get("acodec") not in (None, "none") and str(f.get("acodec")).startswith("mp4a")]

def _aud_rank(f):
    """Order of preference: original track, marked by yt-dlp in language_preference, without volume compression, called DRC, and highest quality."""
    return (f.get("language_preference") or 0, "drc" not in str(f.get("format_id") or ""), f.get("abr") or f.get("tbr") or 0)

def audio_tracks(info):
    """Sound tracks in different languages: [{id, name}], the original first and the ones in the language of the app next. Empty if there is nothing to choose."""
    best = {}
    for f in _aud_formats(info):
        k = f.get("language")
        if isinstance(k, str) and k and (k not in best or _aud_rank(f) > _aud_rank(best[k])): best[k] = f
    if len(best) < 2: return []
    top = max(best.values(), key=_aud_rank); pref = lambda f: f.get("language_preference") or 0
    orig = top["language"] if sum(pref(f) == pref(top) for f in best.values()) == 1 else ""
    out = []
    for k, f in best.items():
        p = k.split("-"); desc = "desc" in p[1:]; reg = next((x for x in p[1:] if x != "desc"), "")
        name = LANGS.get(p[0].lower()) or re.sub(r" original| \(default\)", "", str(f.get("format_note") or "").split(",")[0]).strip() or k
        if reg and LANGS.get(p[0].lower()): name += f" ({REGIONS.get(reg, reg)})"
        if desc: name = tr("{name} · audio description", name=name)
        if k == orig: name = tr("{name} · original", name=name)
        out.append({"id": k, "name": name[:80]})
    return sorted(out, key=lambda x: (x["id"] != orig, not x["id"].lower().startswith(OWN), unicodedata.normalize("NFD", x["name"])))


def _pick(info, lang=None):
    """Picks the best way to play what yt-dlp found: a single compatible file, through the proxy, or joining and converting with ffmpeg.
    `lang`: language of the sound asked by the person. Without it, the original track."""
    fm = [f for f in info.get("formats", []) if f.get("url") and f.get("protocol") in ("https", "http")]
    def h(f): return f.get("height") or 0
    def av(f): return f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")
    prog = [f for f in fm if av(f) and f.get("ext") == "mp4" and str(f.get("vcodec", "")).startswith("avc1") and h(f) <= 1080]
    vid = [f for f in fm if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none") and str(f.get("vcodec")).startswith("avc1") and h(f) <= 1080]
    aud = _aud_formats(info)
    if lang is not None:
        aud = [f for f in aud if f.get("language") == lang]
        if not aud: raise PlayError(tr("This audio track is not available"))
    bp = max(prog, key=lambda f: (h(f), f.get("tbr") or 0), default=None)
    bv = max(vid, key=lambda f: (h(f), f.get("tbr") or 0), default=None); ba = max(aud, key=_aud_rank, default=None)
    hd = lambda f: f.get("http_headers") or {}
    if bv and ba and h(bv) > (h(bp) if bp else 0):                       # the best quality comes in separate parts: join without reencoding
        return FfmpegSource([(bv["url"], hd(bv)), (ba["url"], hd(ba))], ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy"])
    if bp and lang is not None and bp.get("language") != lang:           # the single file has another language: keep its picture with the requested sound
        return FfmpegSource([(bp["url"], hd(bp)), (ba["url"], hd(ba))], ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy"])
    if bp: return ProxySource(bp["url"], "video/mp4", hd(bp))
    anyf = max([f for f in fm if f.get("vcodec") not in (None, "none")] or fm, key=lambda f: (h(f), f.get("tbr") or 0), default=None)
    if anyf is None:
        u = info.get("url")
        if u: return FfmpegSource([(u, info.get("http_headers") or {})], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"])
        raise PlayError(tr("Found no version of the video that can be sent."))
    ins = [(anyf["url"], hd(anyf))]
    if ba and (anyf.get("acodec") in (None, "none") or lang is not None): ins.append((ba["url"], hd(ba)))
    args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]
    if len(ins) > 1: args = ["-map", "0:v:0", "-map", "1:a:0"] + args
    return FfmpegSource(ins, args)


class _Tagged:
    """Registers the process that reads the subtitles with the others, so it ends with the app, marked so it can be cancelled."""
    def __init__(self, procs): self.procs = procs
    def add(self, p): p.tvsub = True; self.procs.add(p)
    def discard(self, p): self.procs.discard(p)


# ===================================================================== the player
class Cancelled(PlayError):
    """A newer request took over. There is nothing to report."""


class Player:
    """State and commands of "Play on the TV". `tv` gives the connected TV or raises PlayError; `tv_ip` and `my_ip` give the addresses."""
    BUFFER_FALLBACK = 12.0       # seconds of continuous buffering without subtitles until "auto" changes to the native player
    TELL_EVERY = 3.0
    def __init__(self, tv_ip, my_ip, tv, on_change=None, tvkey=None, sub_scale=1.0, sub_delay=0.0, sub_pos=0.0, play_mode="auto"):
        self.tvkey = tvkey                      # remote key: the browser only goes full screen with an OK from "the user"
        self.tv_ip = tv_ip; self.my_ip = my_ip; self.get_tv = tv; self.on_change = on_change or (lambda: None)
        self.sub_scale = float(sub_scale) if isinstance(sub_scale, (int, float)) and not isinstance(sub_scale, bool) and 0.5 <= sub_scale <= 2 else 1.0
        self.sub_delay = float(sub_delay) if isinstance(sub_delay, (int, float)) and not isinstance(sub_delay, bool) and abs(sub_delay) <= SUB_DELAY_MAX else 0.0
        self.sub_pos = float(sub_pos) if isinstance(sub_pos, (int, float)) and not isinstance(sub_pos, bool) and 0 <= sub_pos <= 40 else 0.0
        self.play_mode = play_mode if play_mode in ("auto", "page", "native") else "auto"
        self.srv = MediaServer(); self.dlna = None; self.dlna_ip = None
        self.lock = threading.RLock(); self.gen = 0; self.req = 0; self.cur = None; self.tok = None
        self.st = dict(active=False, state="IDLE", title="", pos=0.0, dur=0.0, kind="", error=""); self.told = None; self.told_at = 0.0
        self.sess = 0; self.prog = {"sess": 0, "pos": 0.0, "dur": 0.0, "end": False}; self.note = ""      # sess: request made by start_file, from Kodi
        self.origin = ""; self.plugin = ""; self.kodi_subs = []; self.kodi_sub = {}; self.kodi_cmd = None; self.kodi_cmd_n = 0
        self.kodi_has_next = False; self.kodi_has_prev = False; self.kodi_media = ""; self.diag_log = []; self.probed = None; self.no_aud = False; self.subs = {}
        self.sub_media = ""; self.on_media = None        # which video the subtitle delay belongs to, as a hash and not the address, and who stores it
        self.park_play = True; self.park_tv = False
        self.bye = ""             # why the video on hold was ended, for the phone to tell
        self.parked = None        # native player: point where the video was put on hold while the TV shows the computer
        self.down_tv = False; self.down = None; self.down_at = 0.0        # download progress of Elementum: whether it shows on the TV, the last one received and when

    # ---- state
    def state(self):
        with self.lock:
            out = dict(self.st)
            out["sub_scale"] = int(round(self.sub_scale * 100)); out["sub_delay"] = round(self.sub_delay, 2); out["sub_pos"] = int(round(self.sub_pos))
            out["play_mode"] = self.play_mode; out["down_tv"] = self.down_tv; out["bye"] = self.bye; out["held"] = bool(out["active"] and self.held())
            src = self.cur[1] if self.cur and self.cur[0] in ("dlna", "web") and out["active"] else None
            out["audios"] = [dict(x) for x in getattr(src, "tracks", [])]; out["audio"] = getattr(src, "track", "")
            if self.sess:
                out["origin"] = self.origin or "Kodi"; out["plugin"] = self.plugin
                out["subs"] = [dict(x) for x in self.kodi_subs]; out["sub"] = dict(self.kodi_sub)
                out["has_next"] = self.kodi_has_next; out["has_prev"] = self.kodi_has_prev; out["media"] = self.kodi_media
                out["down"] = dict(self.down) if self.down and out["active"] and time.time() - self.down_at < 10 else None
            else:
                out["origin"] = ""; out["plugin"] = ""; out["subs"] = []; out["sub"] = {}
                out["has_next"] = False; out["has_prev"] = False; out["media"] = ""; out["down"] = None
            return out

    @staticmethod
    def _redact(text):
        def repl(m):
            try:
                u = urllib.parse.urlparse(m.group(0)); path = u.path.rsplit("/", 1)[-1]; host = u.hostname or ""
                return f"{u.scheme}://{host}/…/{path}" if u.path.count("/") > 1 else f"{u.scheme}://{host}/{path}"
            except Exception:
                return "[url]"
        return re.sub(r"https?://[^\s\"']+", repl, str(text))

    def log(self, msg):
        with self.lock:
            self.diag_log.append((time.strftime("%H:%M:%S"), self._redact(msg)[:300]))
            if len(self.diag_log) > 200: del self.diag_log[:-200]

    def diag(self):
        with self.lock:
            return [f"{t} {m}" for t, m in self.diag_log]

    def set_kodi_meta(self, subs=None, cur=None, origin=None, plugin=None, has_next=None, has_prev=None, media=None):
        """Subtitle list and current one, sent by the Kodi add-on with each state request."""
        with self.lock:
            if isinstance(subs, list):
                self.kodi_subs = [{"index": int(x.get("index", i)) if isinstance(x, dict) and isinstance(x.get("index"), int) else i,
                                   "name": str(x.get("name") or "")[:200] if isinstance(x, dict) else "",
                                   "lang": str(x.get("lang") or "")[:40] if isinstance(x, dict) else ""} for i, x in enumerate(subs) if isinstance(x, dict)]
            if isinstance(cur, dict):
                self.kodi_sub = {k: cur.get(k) for k in ("on", "index", "total", "lang", "name") if k in cur}
            if origin is not None: self.origin = str(origin or "")[:60]
            if plugin is not None: self.plugin = str(plugin or "")[:120]
            if isinstance(has_next, bool): self.kodi_has_next = has_next
            if isinstance(has_prev, bool): self.kodi_has_prev = has_prev
            if isinstance(media, str): self.kodi_media = media[:20]

    def set_down(self, d=None, tv=None):
        """`d`: download progress, for the phone. `tv`: turns on or off the panel in the TV page, which only shows while the video is paused."""
        with self.lock:
            if tv is None: self.down = down_clean(d); self.down_at = time.time()
            else: self.down_tv = bool(tv)
            page = self.cur[2] if self.cur and self.cur[0] == "web" else None; want = down_lines(self.down) if self.down_tv and self.st["state"] == "PAUSED" else None
            if page is None or getattr(page, "down", None) == want: return
            page.down = want
        page.send("dl", want)

    def take_kodi_cmd(self):
        with self.lock:
            c, self.kodi_cmd = self.kodi_cmd, None
            return c

    def queue_kodi_cmd(self, **cmd):
        with self.lock:
            if not self.sess: raise PlayError(tr("Changing the subtitles only works in playback started by Kodi"))
            self.kodi_cmd_n += 1; self.kodi_cmd = {"id": self.kodi_cmd_n, **cmd}
            self.log("command for Kodi: " + ", ".join(f"{k}={v}" for k, v in cmd.items()))

    def select_kodi_sub(self, index):
        """Request from the app or the phone: choose the subtitles in the session playing through the Kodi add-on."""
        try: idx = int(index)
        except (TypeError, ValueError): raise PlayError(tr("Invalid subtitles"))
        if idx < -1 or idx > 500: raise PlayError(tr("Invalid subtitles"))
        self.queue_kodi_cmd(sub=idx)

    def kodi_handoff(self):
        self.queue_kodi_cmd(handoff=True)

    def kodi_next(self):
        self.queue_kodi_cmd(next=True)

    def kodi_prev(self):
        self.queue_kodi_cmd(prev=True)

    def _store(self, kw):
        self.st.update(kw)
        if self.sess and self.st["active"] and kw.get("pos") and self.st["state"] in ("PLAYING", "PAUSED"): self.prog.update(pos=self.st["pos"], dur=self.st["dur"] or self.prog["dur"])

    def _set(self, _gen=None, **kw):
        """`_gen`: request the change belongs to. If another one took its place, the change is dropped."""
        with self.lock:
            if _gen is not None and _gen != self.gen: return
            self._store(kw)
        self._tell()

    def _tell(self):
        self.told = self.state(); self.told_at = time.time()
        try: self.on_change()
        except Exception: pass

    def _follow(self, gen, **kw):
        """`_set` for the loops that watch the TV. When nothing changed it only tells the interface every few seconds."""
        with self.lock:
            if gen != self.gen: return
            self._store(kw)
            if self.state() == self.told and time.time() - self.told_at < self.TELL_EVERY: return
        self._tell()

    def _dl(self):
        # The native player answers on its own port, so it can still be followed while the control connection comes back.
        ip = self.tv_ip() or (self.dlna_ip if self.cur and self.cur[0] == "dlna" else "")
        if not ip: raise PlayError(tr("Not connected to the TV"))
        if self.dlna is None or self.dlna_ip != ip: self.dlna = Dlna(ip); self.dlna_ip = ip
        return self.dlna

    # ---- input
    def start(self, target, title="", local=False, sub=None):
        """Starts playing `target`, a link or, with local=True, the path of a file. Blocks until the TV starts or fails."""
        target = (target or "").strip()
        if not target or len(target) > 2000: raise PlayError(tr("Invalid address"))
        src = None; gen = None
        with self.lock: self.req += 1; req = self.req
        try:
            # resolve BEFORE touching what is playing, so a bad link does not interrupt the current video
            src = self._source(target, local)
            if local and src.kind in ("direct", "resolved"):
                src.sub = sub or find_srt(src.path if isinstance(src, FileSource) else src.inputs[0][0])
                if src.sub: read_srt(src.sub)            # bad subtitles: say so before interrupting what is playing
                if src.sub and type(src) is FileSource: self._checked(src)
            if title: src.title = title
            elif not src.title: src.title = self._guess_title(target)
            self.log(f"playback requested by the app: {self._guess_title(target) if not local else Path(target).name}")
            with self.lock:
                if req != self.req: raise Cancelled(tr("Canceled"))
                self.gen += 1; gen = self.gen; self.sess = 0
                self.origin = ""; self.plugin = ""; self.kodi_subs = []; self.kodi_sub = {}; self.kodi_cmd = None
                self.kodi_has_next = False; self.kodi_has_prev = False; self.kodi_media = ""
            self._new_media(target); self.paused_at = None; self._stop_current(quiet=True)
            self._set(active=True, state="LOADING", title=title or (src.title if src else "") or target[:80], pos=0.0, dur=0.0, kind="", error="")
            if src.sub and self.tvkey and isinstance(src, FileSource):
                pg = getattr(src, "for_page", src); pg.sub = src.sub; pg.title = src.title
                return self._web_play(pg, gen, srt_cues(read_srt(src.sub)))      # subtitles on the black bar
            pg = self._link_page(src) if self.tvkey and not local else None      # the native player of the TV freezes or rejects these streams, so they go to our page
            if pg: pg.target = target; pg.renew = lambda: self._renew(target, pg); return self._web_play(pg, gen, [])
            pg = self._direct_page(src) if self.play_mode == "page" and self.tvkey else None
            if gen != self.gen: raise PlayError(tr("Canceled"))
            if pg: return self._web_play(pg, gen, [])
            return self._dlna_play(src, gen)
        except Cancelled: raise
        except PlayError as e:
            self._fail(str(e), gen if gen or req == self.req else -1); raise
        except Exception as e:
            msg = tr("Unexpected failure: {error}", error=str(e)[:100]); self._fail(msg, gen if gen or req == self.req else -1); raise PlayError(msg)

    def _file_source(self, path, i, n, native=False):
        """Local video as the TV browser can play it: the original file, or a remux when it rejects the sound or the container."""
        au = i["a"]; ext = Path(path).suffix.lower(); good = not au or au[n]["codec"] in SND_OK; first = not au or (n == 0 and not any(a["default"] for a in au[1:]))
        if ext in BOX_OK and good and (first or not self.no_aud and not native): return self._with_aud(FileSource(path, BOX_OK[ext]), n, au, None if first else (path, n, True, i["t0"]))
        return RemuxSource(path, n if au else None, good, i["t0"])

    def _checked(self, src):
        """Prepares the version of a local file for the page, which is used when there is a subtitle. The native player gets the original."""
        try: i = probe(src.path)
        except PlayError: return
        if not i["v"]: return
        new = self._file_source(src.path, i, next((k for k, a in enumerate(i["a"]) if a["default"]), 0)); new.title = src.title; new.kind = src.kind; new.duration = i["dur"]; src.for_page = new

    def start_file(self, path, title="", pos=0.0, audio=None, sub=None, sess=1, origin="Kodi", plugin=""):
        """Request from Kodi: plays a file of the PC, always in our page, from `pos`. `audio`: number of the sound track.
        `sub`: None, ["file", path] or ["emb", number of the subtitle track], as a tuple. Follow it with file_state."""
        self.log(f"Kodi requested a local file: {Path(path).name} (session {sess})")
        with self.lock:
            self.req += 1; self.gen += 1; gen = self.gen; self.sess = sess; self.prog = {"sess": sess, "pos": pos, "dur": 0.0, "end": False}; self.note = ""
            self.origin = str(origin or "Kodi")[:60]; self.plugin = str(plugin or "")[:120]; self.kodi_subs = []; self.kodi_sub = {}; self.kodi_cmd = None
            self.kodi_has_next = False; self.kodi_has_prev = False; self.kodi_media = ""
        self._new_media(path); self.paused_at = None
        with self.lock: was = self.cur
        same = bool(was and was[0] == "web" and getattr(was[1], "path", None) == path and time.time() - was[2].seen < 5)
        self._set(active=True, state=self.st["state"] if same else "LOADING", title=(title or Path(path).stem)[:200], pos=float(pos or 0) if same else 0.0, dur=self.st["dur"] if same else 0.0, kind="", error="")
        try:
            if not os.path.isfile(path): raise PlayError(tr("File not found"))
            i = probe(path); au = i["a"]; ext = Path(path).suffix.lower(); audio_only = not i["v"]
            n = audio if isinstance(audio, int) and 0 <= audio < len(au) else next((k for k, a in enumerate(au) if a["default"]), 0)
            good = not au or au[n]["codec"] in SND_OK
            first = not au or (n == 0 and not any(a["default"] for a in au[1:]))        # would the TV choose this track by itself?
            if audio_only:
                begin = max(0.0, min(pos, i["dur"] - 5)) if i["dur"] else max(0.0, pos)
                if ext in AUDIO_EXT and good and first: src = FileSource(path, AUDIO_EXT[ext])
                else: src = FfmpegSource([(path, {})], ["-map", f"0:a:{n}" if au else "0:a:0", "-c:a", "aac", "-b:a", "256k"], start=begin)
                src.kind = "audio"; src.title = title or Path(path).stem; src.duration = i["dur"]; src.begin = begin
                self._stop_current(quiet=True)
                if gen != self.gen: return
                self._dlna_play(src, gen)
                return
            native = self.play_mode == "native" and not sub
            src = self._file_source(path, i, n, native)
            src.kind = "direct"; src.title = title or Path(path).stem; src.duration = i["dur"]; src.begin = max(0.0, min(pos, i["dur"] - 5)) if i["dur"] else max(0.0, pos)
            native = native and isinstance(src, FileSource)
            if native and src.begin > 2:
                old = src; src = FfmpegSource([(old.path, {})], ["-c", "copy"], start=old.begin)
                src.title = old.title; src.kind = old.kind; src.duration = old.duration; src.sub = old.sub; src.begin = old.begin
            if native or not same or not self._web_switch(was, src, gen):
                self._stop_current(quiet=True)
                if gen != self.gen: return
                if native:
                    self.log("native player (native mode)")
                    self._dlna_play(src, gen)
                    return
                self._web_play(src, gen, [])
        except Exception as e:
            if gen == self.gen: self._stop_current(); self._fail(str(e) if isinstance(e, PlayError) else tr("Unexpected failure: {error}", error=str(e)[:100]), gen)
            return
        self.set_sub(sub, i)

    def _kodi_source(self, target):
        """Source for remote media requested by Kodi: direct link, HLS/DASH, page or stream of an add-on."""
        u = urllib.parse.urlparse(target)
        if u.scheme not in ("http", "https") or not u.hostname: raise PlayError(tr("Invalid address"))
        ext = Path(urllib.parse.unquote(u.path)).suffix.lower()
        def ffmpeg():
            return FfmpegSource([(target, {})], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"])
        if ext in IMAGE_EXT:
            s = ProxySource(target, IMAGE_EXT[ext]); s.kind = "image"; s.seekable = False; return s
        if ext in VIDEO_EXT:
            s = ProxySource(target, VIDEO_EXT[ext]); s.kind = "direct"; return s
        if ext in AUDIO_EXT:
            s = ProxySource(target, AUDIO_EXT[ext]); s.kind = "audio"; return s
        if ext in FFMPEG_EXT:
            s = ffmpeg(); s.kind = "resolved"; return s
        ct = "text/html" if _is_page(target) else _head_info(target)[0]
        if ct and ct in ("video/mp4", "video/x-matroska", "video/mp2t", "video/mpeg", "audio/mpeg", "audio/mp4", "audio/flac", "audio/wav", "audio/x-wav"):
            s = ProxySource(target, ct); s.kind = "audio" if ct.startswith("audio/") else "direct"; return s
        if ct and ct.startswith("image/") and ct in ("image/jpeg", "image/png", "image/bmp"):
            s = ProxySource(target, ct); s.kind = "image"; s.seekable = False; return s
        if ct and ct.startswith(("text/html", "application/xhtml")):
            info = _ytdlp(target); s = _pick(info); s.kind = "resolved"; s.title = info.get("title") or ""; s.duration = float(info.get("duration") or 0); return self._fast(s, info)
        s = ffmpeg(); s.kind = "resolved"; return s      # stream without a known extension or type, common in add-ons

    @staticmethod
    def _with_attrs(new, old):
        new.title = old.title; new.kind = old.kind; new.duration = old.duration; new.sub = old.sub; new.begin = getattr(old, "begin", 0.0)
        return new

    @staticmethod
    def _sub_file(f):
        """Subtitles named by Kodi: an existing local file or an http or https URL, such as the ones served by Elementum."""
        if not isinstance(f, str): return None
        if "://" in f:
            return f if f.startswith(("http://", "https://")) and urllib.parse.urlparse(f).path.lower().endswith((".srt", ".ass", ".ssa", ".vtt")) else None
        return f if os.path.isabs(f) and f.lower().endswith((".srt", ".ass", ".ssa", ".vtt")) and os.path.isfile(f) else None

    @staticmethod
    def _range_ok(src):
        """Checks that the stream server accepts Range, which the page needs to resume and seek."""
        try:
            _ct, _cr, ok = _head_info(src.url, src.headers)
        except Exception:
            ok = False
        src.seekable = bool(ok)
        return src.seekable

    def _remote_page(self, src, audio):
        """Link from Kodi for the page, with the sound track `audio`: the link itself, if the TV would play that track anyway, or the video copied
        with it, converted if the TV browser does not play the format. None if only the player of the TV can do it."""
        want = audio if isinstance(audio, int) and audio >= 0 else None
        i, rng = self.probed[1:] if self.probed and self.probed[0] == src.url else (None, False)          # changing the track does not need to read the video again
        try: i = i or probe(src.url)
        except PlayError: return None if want else src
        self.probed = (src.url, i, rng) if i["dur"] else None
        au = i["a"]; n = want if want is not None and want < len(au) else next((k for k, a in enumerate(au) if a["default"]), 0)
        good = not au or au[n]["codec"] in SND_OK
        first = not au or (n == 0 and not any(a["default"] for a in au[1:]))
        if good and (first or not self.no_aud): return self._with_aud(src, n, au, None if first or not (i["dur"] or src.duration) else (src.url, n, True, i["t0"]))
        dur = i["dur"] or src.duration
        if not dur or not (rng or self._range_ok(src)): return None
        src.seekable = True; self.probed = (src.url, i, True)
        self.log(f"sound track {n + 1} of {len(au)} ({au[n]['codec']}{'' if good else ', converted'}), in the page")
        new = self._with_attrs(RemuxSource(src.url, n, good, i["t0"]), src); new.duration = dur; return new

    @staticmethod
    def _with_aud(src, n, au, mux):
        """The original file, with the page turning on the sound track `n`. `mux`: how to build a stream with only that track, if the TV browser does not allow it."""
        if len(au) > 1:
            ok = [k for k, a in enumerate(au) if a["codec"] in SND_OK]          # the browser may leave out of its list the ones it cannot play
            src.aud = n; src.naud = [len(au), len(ok), ok.index(n)]; src.mux = mux
        return src

    def _web_switch(self, was, new, gen):
        """Changes the sound track of the video already in the page: at once, if it is the original file, or with another stream. False if the page is no longer usable."""
        old, page = was[1], was[2]
        if isinstance(old, RemuxSource) or isinstance(new, RemuxSource) or getattr(new, "aud", None) is None: return self._web_swap(was, new, gen)
        self._kill_sub()
        with self.lock:
            if gen != self.gen or self.cur is not was or not self.tok or not self._page_alive(page): return False
            new.sub_tok = old.sub_tok; self.cur = ("web", new, page)
            with self.srv.lock: self.srv.items[self.tok] = new
        page.send("aud", new.aud, new.naud); self.log(f"sound track {new.aud + 1} of {new.naud[0]}, without reopening the video")
        threading.Thread(target=self._web_poll, args=(gen, new, page), daemon=True).start(); return True

    def _page_alive(self, page):
        st = page.last; return time.time() - page.seen < 5 and not (st and (st["end"] or st["err"]))

    def _web_keep(self, was, gen):
        """The new sound track could not be prepared: the video already in the page goes on as it was."""
        with self.lock:
            if gen != self.gen or self.cur is not was or not self._page_alive(was[2]): return False
            self.note = tr("Could not change the sound track. Try again.")
        self.log("sound track not prepared: keeping the previous one")
        threading.Thread(target=self._web_poll, args=(gen, was[1], was[2]), daemon=True).start(); return True

    def _web_swap(self, was, new, gen, back=True):
        """Changes what the open page is playing, without closing it: it restarts from where it is. `back`: on failure, return to the previous source."""
        old, page = was[1], was[2]; self._kill_sub()
        with self.lock:
            if gen != self.gen or self.cur is not was or not self.tok or not self._page_alive(page): return False
            page.ver += 1; page.last = None              # from here on only what the page says about the new source counts
            new.sub_tok = old.sub_tok; self.cur = ("web", new, page); tok = self.tok
            with self.srv.lock: self.srv.items[tok] = new
        page.send("src", f"http://{self.my_ip()}:{self.srv.port}/{tok}{self._page_ext(new)}", isinstance(new, RemuxSource), new.duration, page.ver, getattr(new, "aud", None), getattr(new, "naud", None))
        new.prev = old if back else None
        t = threading.Timer(2, old.close); t.daemon = True; t.start()          # once the page has let go of the old stream
        self.log("changing it in the open page"); self._set(gen, kind=new.kind)
        threading.Thread(target=self._web_poll, args=(gen, new, page), daemon=True).start(); return True

    def _remote_ffmpeg(self, src, audio, start):
        """Remote source as an ffmpeg stream, to change the audio track or start in the middle."""
        au = audio if isinstance(audio, int) and audio > 0 else None
        if isinstance(src, FfmpegSource):
            args = list(src.args)
            if au is not None and "-map" not in args: args = ["-map", "0:v:0", "-map", f"0:a:{au}"] + args
            new = FfmpegSource(src.inputs, args, start=start or src.start)
        elif isinstance(src, ProxySource):
            args = ["-map", "0:v:0", "-map", f"0:a:{au}", "-c:v", "copy", "-c:a", "aac", "-b:a", "640k"] if au is not None else ["-c", "copy"]
            new = FfmpegSource([(src.url, src.headers)], args, start=start)
        else:
            new = FfmpegSource([(src.path, {})], ["-c", "copy"], start=start)
        return self._with_attrs(new, src)

    def start_remote(self, url, title="", pos=0.0, audio=None, sub=None, sess=1, dur=0.0, origin="Kodi", plugin=""):
        """Request from Kodi for media that is not a local file: a link or stream, including those of add-ons.
        `sub` can be the request from Kodi, {"on", "index", "total", "lang", "file"}, or subtitles already resolved, as in start_file. Follow it with file_state."""
        url = (url or "").strip()
        self.log(f"Kodi requested remote media: {self._guess_title(url)} (session {sess}, duration {dur:.0f}s)")
        with self.lock:
            self.req += 1; self.gen += 1; gen = self.gen; self.sess = sess; self.prog = {"sess": sess, "pos": pos, "dur": dur, "end": False}; self.note = ""
            self.origin = str(origin or "Kodi")[:60]; self.plugin = str(plugin or "")[:120]; self.kodi_subs = []; self.kodi_sub = {}; self.kodi_cmd = None
            self.kodi_has_next = False; self.kodi_has_prev = False; self.kodi_media = ""
        self._new_media(url); self.paused_at = None
        with self.lock: was = self.cur
        same = bool(was and was[0] == "web" and getattr(was[1], "url", getattr(was[1], "path", None)) == url and time.time() - was[2].seen < 5)      # only another sound track of what is already in the page
        self._set(active=True, state=self.st["state"] if same else "LOADING", title=(title or self._guess_title(url))[:200], pos=float(pos or 0) if same else 0.0, dur=dur, kind="", error="")
        try:
            if not url.startswith(("http://", "https://")) or len(url) > 2000: raise PlayError(tr("Invalid address"))
            src = self._kodi_source(url)
            src.title = title or src.title or self._guess_title(url)
            if not src.duration and dur > 0: src.duration = float(dur)
            self.log(f"remote source: {type(src).__name__} {getattr(src, 'mime', '')} ({src.kind})")
            f = None
            if isinstance(sub, dict):
                f = self._sub_file(sub.get("file"))
                if f: src.sub = f
            elif isinstance(sub, tuple): f = sub[1] if sub[0] == "file" else None
            start = max(0.0, float(pos or 0))
            wants_sub = bool(f or (isinstance(sub, dict) and sub.get("on")) or (isinstance(sub, tuple) and sub))
            direct_web = isinstance(src, ProxySource) and src.kind != "audio" and src.mime in ("video/mp4", "video/x-matroska")
            pg = self._remote_page(src, audio) if direct_web and (self.play_mode != "native" or wants_sub) else None
            if pg is None or pg is src and start > 2 and not same and not self._range_ok(src): direct_web = False
            if same and not direct_web and (self.play_mode != "native" or wants_sub) and self._web_keep(was, gen): return
            want_web = direct_web and (self.play_mode != "native" or wants_sub)
            self.log(f"decision: {'page' if want_web else 'native player/DLNA'} (mode={self.play_mode}, resume={start:.0f}s, subtitles={'yes' if wants_sub else 'no'})")
            if gen != self.gen: return
            if want_web: src = pg; src.begin = start; src.duration = src.duration or 0
            if not (want_web and same and self._web_switch(was, src, gen)):
                self._stop_current(quiet=True)
                if gen != self.gen: return
                if want_web: self._web_play(src, gen, [])
            if want_web:
                if isinstance(sub, dict) and (f or sub.get("on")): self.set_remote_sub(url, sub)
                elif isinstance(sub, tuple): self.set_sub(sub)
            else:
                if isinstance(src, FfmpegSource):
                    if start > 0: src.start = start
                    if isinstance(audio, int) and audio > 0: src = self._remote_ffmpeg(src, audio, src.start)
                elif start > 2 or (isinstance(audio, int) and audio > 0):
                    src = self._remote_ffmpeg(src, audio, start)
                self._dlna_play(src, gen)
        except Exception as e:
            if gen == self.gen:
                self._stop_current(); self._fail(str(e) if isinstance(e, PlayError) else tr("Unexpected failure: {error}", error=str(e)[:100]), gen)

    def set_remote_sub(self, media, d):
        """Subtitles chosen in Kodi for remote media: a downloaded local file or a track embedded in the stream."""
        with self.lock: cur, gen = self.cur, self.gen
        if not isinstance(d, dict): return
        self.log(f"subtitles requested by Kodi: on={bool(d.get('on'))} index={d.get('index')} file={'yes' if d.get('file') else 'no'}")
        f = self._sub_file(d.get("file"))
        if f:
            if cur and cur[0] == "web": self.set_sub(("file", f))
            else:
                with self.lock: self.note = tr("The subtitles cannot be changed in this format")
            return
        if not cur or cur[0] != "web":
            with self.lock: self.note = tr("The subtitles cannot be changed in this format")
            return
        if not d.get("on"): self.set_sub(None); return
        idx, total = d.get("index"), d.get("total")
        if not isinstance(idx, int) or not isinstance(total, int) or not 0 <= idx < total: return
        src = cur[1]
        target = src.url if isinstance(src, ProxySource) else src.path
        def work():
            try: info = self._probe(target); emb = len(info["s"])
            except PlayError: return
            if gen != self.gen: return
            ext = max(0, total - emb)
            if idx < ext:
                with self.lock: self.note = tr("These subtitles are not available for the TV")
                return
            k = idx - ext
            if k >= emb: return
            self.set_sub(("emb", k), info)
        threading.Thread(target=work, daemon=True).start()

    def set_sub(self, sub, info=None):
        """Changes the subtitles of the video in the page. The reading, slow in big videos, runs apart without holding the video."""
        with self.lock: cur = self.cur; gen = self.gen; self.sub_n = n = getattr(self, "sub_n", 0) + 1; self.note = ""
        if not cur or cur[0] != "web":
            if sub: self.note = tr("The subtitles cannot be changed in this format")
            return
        self._kill_sub()
        if not sub: cur[2].send("cues", []); return
        def work():
            try:
                self.note = tr("Reading the subtitles…")
                if sub[0] == "emb":
                    media = cur[1].url if isinstance(cur[1], ProxySource) else cur[1].path
                    i = info or self._probe(media); s = i["s"]
                    if not 0 <= sub[1] < len(s): raise PlayError(tr("Subtitles not found"))
                    if s[sub[1]]["codec"] not in SUB_TXT: raise PlayError(tr("These subtitles are images and cannot be shown on the TV"))
                    if i["dur"]: return self._sub_parts(cur, gen, n, self._sub_store(media, sub[1], i))
                    c = cues_of(media, sub[1], _Tagged(self.srv.procs))
                else: c = cues_of(sub[1], None, _Tagged(self.srv.procs))
                msg = ""
            except (PlayError, OSError) as e: c = None; msg = str(e)
            with self.lock:
                if gen != self.gen or n != self.sub_n: return
                self.note = msg
                if c is not None:
                    cur[2].send("cues", c)
                    if sub[0] == "file" and sub[1].lower().split("?")[0].endswith(".srt"): cur[1].sub = sub[1]     # also used by DLNA, if the page fails
                self.log("subtitles applied on the TV" if c is not None else f"subtitles not applied: {msg}")
        threading.Thread(target=work, daemon=True).start()

    def _probe(self, media): return self.probed[1] if self.probed and self.probed[0] == media else probe(media)

    def _sub_store(self, media, emb, i):
        try: st = os.stat(media); ver = (st.st_mtime, st.st_size)
        except OSError: ver = i["dur"]
        k = (media, emb, ver); p = self.subs.pop(k, None) or SubParts(media, emb, i["dur"], i["t0"]); self.subs[k] = p
        while len(self.subs) > 20: self.subs.pop(next(iter(self.subs)))
        return p

    def _sub_parts(self, cur, gen, n, p):
        """Reads the embedded subtitles around the current point, shows them and completes the rest. If the file arrives slowly, as in a torrent, reads only a bit ahead of the video."""
        live = lambda: gen == self.gen and n == self.sub_n
        def here():
            st = cur[2].last; return st["pos"] if st and st["ready"] else float(getattr(cur[1], "begin", 0) or 0)
        def note(m):
            with self.lock:
                if live(): self.note = m
        def show():
            with self.lock:
                if live(): cur[2].send("cues", p.cues()); cur[2].has_subs = True
        t0 = time.time(); fast = False; slow = False; fails = 0; shown = False
        if p.cov: show(); shown = True; self.log("subtitles applied on the TV (already read)")
        while live():
            pos = max(0.0, here()); g = p.gap(pos)
            if g is None: break
            a, b = g; near = a <= pos + 5 and b > pos
            if near: note(tr("Reading the subtitles…"))
            elif not fast and (a > pos + 600 or b <= pos): note(""); time.sleep(1); continue      # slow: what is missing is far from what is being watched
            else: note("")
            if not fast: b = min(b, a + 300)
            t = time.time(); pr = subprocess.Popen(p.cmd(a, b), stdout=subprocess.PIPE, stderr=subprocess.PIPE); reg = _Tagged(self.srv.procs); reg.add(pr); out = None
            buf = bytearray(); errs = []; used = 0; sent = 0.0          # the lines show up as they are read: in a torrent the whole part can take minutes
            rd = threading.Thread(target=lambda: [buf.extend(x) for x in iter(lambda: pr.stdout.read1(65536), b"")], daemon=True); rd.start()
            re_ = threading.Thread(target=lambda: errs.append(pr.stderr.read()), daemon=True); re_.start()
            try:
                while live():
                    rd.join(0.4)
                    if not rd.is_alive(): pr.wait(); re_.join(); out, err = bytes(buf), b"".join(errs); break
                    else:
                        k = buf.rfind(b"\n\n") + 2
                        if k > max(used, 1) and time.time() - sent > 3:
                            p.put_part(a, bytes(buf[:k]).decode("utf-8", "replace")); used = k; sent = time.time(); show()
                            if not shown: shown = True; self.log(f"subtitles applied on the TV ({time.time() - t0:.1f} s, still reading)")
                            g = p.gap(here())
                            if not g or g[0] > here() + 5: note("")
                        h = here(); w = p.gap(h)
                        if w and w[0] <= h + 5 and w[1] > h and not a - 1 <= h < b: break          # the person jumped to an unread part, which goes first
                        if time.time() - t > 5: fast = False
                        if time.time() - t > 10 and b - a > 301: slow = True; break          # part too long for this speed: go on in pieces, near the video
            finally:
                if pr.poll() is None: pr.kill()
                pr.wait(); rd.join(2); re_.join(2); pr.stdout.close(); pr.stderr.close(); reg.discard(pr)
                k = buf.rfind(b"\n\n") + 2
                if out is None and k > max(used, 1): p.put_part(a, bytes(buf[:k]).decode("utf-8", "replace"))      # interrupted: what already came is kept
            if not live(): return
            if out is None: fast = fast and not slow; continue
            # A damaged local file warns on every read, so one retry is enough. On a link a warning may mean missing lines.
            warned = err and ("://" in p.media or not out or not p.warned); p.warned = p.warned or bool(err)
            if (pr.returncode or warned) and fails < 3: fails += 1; time.sleep(1.5 * fails); continue
            if pr.returncode and not out:
                note(tr("Could not read these subtitles")); self.log("subtitles not applied: the read failed"); return
            fails = 0; fast = not slow and (time.time() - t < 5 or fast); p.put(a, b, out.decode("utf-8", "replace")); show()
            if not shown: shown = True; self.log(f"subtitles applied on the TV ({time.time() - t0:.1f} s)")
        if live():
            c = len(p.cues()); note("" if c else tr("Could not read these subtitles")); self.log(f"subtitles complete: {c} lines, {time.time() - t0:.1f} s")

    def _kill_sub(self):
        for p in list(self.srv.procs):
            if getattr(p, "tvsub", False): p.kill()

    def paths(self):
        """The files or addresses of what is on the TV."""
        with self.lock: src = self.cur[1] if self.cur else None
        c = getattr(src, "cfg", None) or {}; return [str(p) for p in (getattr(src, "path", None), c.get("url"), c.get("remux")) if isinstance(p, (str, Path))]

    def file_state(self):
        """State for Kodi: the current one while it plays; afterwards, the last known position and whether the video reached the end."""
        with self.lock:
            on = bool(self.sess and self.st["active"])
            return {"sess": self.prog["sess"], "active": on, "state": self.st["state"] if on else "STOPPED", "pos": self.prog["pos"], "dur": self.prog["dur"],
                    "end": self.prog["end"], "error": self.st["error"] if self.sess else "", "note": self.note, "taken": not self.sess}

    def _fail(self, msg, gen=None):
        """Failure to start: if nothing was playing it becomes idle with the error; otherwise it keeps playing and only records the error."""
        with self.lock: still = gen is None and (self.cur is not None or (self.sess and self.st["active"]))
        if still: self._set(error=msg)
        else: self._set(gen, active=False, state="IDLE", error=msg)

    @staticmethod
    def _guess_title(target):
        u = urllib.parse.urlparse(target); name = Path(urllib.parse.unquote(u.path)).stem
        return name if name and not re.fullmatch(r"[0-9a-f]{16,}", name) else (u.hostname or target[:60])

    def _source(self, target, local):
        if local:            # only the PC app asks for local files, through local=True in start; network requests never get here with local
            path = urllib.parse.unquote(urllib.parse.urlparse(target).path) if target.startswith("file://") else target
            if not os.path.isfile(path): raise PlayError(tr("File not found"))
            ext = Path(path).suffix.lower()
            if ext in VIDEO_EXT: s = FileSource(path, VIDEO_EXT[ext]); s.kind = "direct"
            elif ext in AUDIO_EXT: s = FileSource(path, AUDIO_EXT[ext]); s.kind = "audio"
            elif ext in IMAGE_EXT: s = ImageMark(path, IMAGE_EXT[ext]); s.kind = "image"
            else:
                s = FfmpegSource([(path, {})], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]); s.kind = "resolved"
            s.title = Path(path).stem; return s
        u = urllib.parse.urlparse(target)
        if u.scheme not in ("http", "https") or not u.hostname: raise PlayError(tr("Only http(s) links or files of the computer"))
        ext = Path(urllib.parse.unquote(u.path)).suffix.lower()
        if ext in IMAGE_EXT:
            s = ProxySource(target, IMAGE_EXT[ext]); s.kind = "image"; s.seekable = False; return s
        if ext in VIDEO_EXT or ext in AUDIO_EXT:
            mime = VIDEO_EXT.get(ext) or AUDIO_EXT[ext]; s = ProxySource(target, mime); s.kind = "audio" if ext in AUDIO_EXT else "direct"; return s
        if ext in FFMPEG_EXT:
            s = FfmpegSource([(target, {})], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]); s.kind = "resolved"; return s
        ct = None if _is_page(target) else _head_info(target)[0]
        if ct and ct.startswith(("video/", "audio/")) and ct in ("video/mp4", "video/x-matroska", "video/mp2t", "video/mpeg", "audio/mpeg", "audio/mp4", "audio/flac", "audio/wav", "audio/x-wav"):
            s = ProxySource(target, ct); s.kind = "audio" if ct.startswith("audio/") else "direct"; return s
        if ct and ct.startswith("image/") and ct in ("image/jpeg", "image/png", "image/bmp"):
            s = ProxySource(target, ct); s.kind = "image"; s.seekable = False; return s
        info = _ytdlp(target); s = _pick(info); s.kind = "resolved"; s.title = info.get("title") or ""; s.duration = float(info.get("duration") or 0)
        s.tracks = audio_tracks(info)
        if s.tracks:
            top = max((f for f in _aud_formats(info) if f.get("language")), key=_aud_rank); s.info = info; s.track = top["language"]
            if isinstance(s, ProxySource): s.track = next((f.get("language") for f in info["formats"] if f.get("url") == s.url), None) or s.track
        return self._fast(s, info)

    @staticmethod
    def _carry(new, src):
        """Same video in another stream, at another point or with another track: takes along what is known about it."""
        new.title = src.title; new.kind = src.kind; new.duration = src.duration; new.sub = src.sub
        for k in ("tracks", "track", "info"):
            if hasattr(src, k): setattr(new, k, getattr(src, k))
        if new.start > 0 and len(getattr(new, "inputs", [])) > 1 and "copy" in new.args:
            # Picture and sound at separate addresses: the picture restarts at the previous keyframe and the sound at the exact point, up to 5 s silent.
            # With both starting from the keyframe, the sound comes in together and the position shown is the real one.
            new.start = key_before(new.inputs[0][0], new.start, new.inputs[0][1]) + 0.05
        return new

    def _fast(self, src, info):
        """Replaces the addresses that the site wants read in chunks, http_chunk_size in yt-dlp, with a local relay that does it."""
        fm = {f.get("url"): f for f in info.get("formats", [])}
        def loc(u, h):
            f = fm.get(u) or {}; n = (f.get("downloader_options") or {}).get("http_chunk_size"); size = f.get("filesize")
            return (self.srv.relay(u, h, size, n), {}) if isinstance(n, int) and n >= 65536 and isinstance(size, int) and size > 0 else (u, h)
        if isinstance(src, FfmpegSource): src.inputs = [loc(u, h) for u, h in src.inputs]
        elif isinstance(src, ProxySource): src.url, src.headers = loc(src.url, src.headers)
        return src

    def _direct_page(self, src):
        """Page mode: direct video, a link or a file of the PC, that the TV browser plays. None if the player of the TV is better."""
        rem = isinstance(src, ProxySource)
        if src.kind != "direct" or not (rem and src.mime in ("video/mp4", "video/x-matroska") or isinstance(src, FileSource) and Path(src.path).suffix.lower() in BOX_OK): return None
        try: i = probe(src.url if rem else src.path)
        except PlayError: return None
        au = i["a"]; n = next((k for k, a in enumerate(au) if a["default"]), 0)
        if not i["dur"] or i["v"] not in ("h264", "hevc", "vp9", "av1"): return None
        if au and (n or au[n]["codec"] not in SND_OK):          # sound that the browser does not play, or the default track is not the first
            if rem: return None
            new = RemuxSource(src.path, n, au[n]["codec"] in SND_OK, i["t0"]); new.title, new.kind, new.sub = src.title, src.kind, src.sub; src = new
        elif rem and not self._range_ok(src): return None
        src.duration = i["dur"]; src.begin = 0.0; return src

    def _link_page(self, src):
        """Version for the page of a video found by yt-dlp. None if it must be reencoded or is not a video."""
        if src.kind != "resolved": return None
        if isinstance(src, FfmpegSource) and "copy" in src.args: new = LinkRemux(src.inputs, src.args)
        elif isinstance(src, ProxySource) and src.mime == "video/mp4": new = LinkRemux([(src.url, src.headers)], ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"])
        else: return None
        new.log = self.log; return self._carry(new, src)

    def _renew(self, target, cur):
        """The address given by the site sometimes does not work: finds the video again and changes only where `cur` reads from, with the same sound track."""
        if time.time() - getattr(cur, "renewed", 0) < 60: raise PlayError("another one was requested a moment ago")
        cur.renewed = time.time(); _found.pop(target, None)
        src = self._source(target, False); lang = getattr(cur, "track", "")
        if lang and lang != getattr(src, "track", "") and getattr(src, "info", None): src = self._fast(_pick(src.info, lang), src.info); src.kind = "resolved"
        new = self._link_page(src)
        if new is None: raise PlayError("the format changed")
        cur.path, cur.inputs, cur.args = new.path, new.inputs, new.args

    def set_audio(self, lang):
        """Changes the sound track of the link that is playing, from the current point."""
        with self.lock: cur = self.cur; at = self.st["pos"]; paused = getattr(self, "paused_at", None)
        src = cur[1] if cur and cur[0] in ("dlna", "web") else None; tracks = getattr(src, "tracks", [])
        if not tracks: raise PlayError(tr("This video has no other audio tracks"))
        name = next((x["name"] for x in tracks if x["id"] == lang), None)
        if name is None: raise PlayError(tr("Invalid audio track"))
        if lang == src.track: return
        new = self._fast(_pick(src.info, lang), src.info)
        if cur[0] == "web":                     # the page stays open: only what its address delivers changes, and it restarts from the current point
            new.kind = "resolved"; new = self._link_page(new)
            if new is None: raise PlayError(tr("This audio track cannot be used in this video"))
            if src.renew: new.target = src.target; new.renew = lambda: self._renew(new.target, new)
            self._carry(new, src); new.track = lang; new.sub_tok = src.sub_tok; new.begin = at
            with self.lock:
                if self.cur is not cur: raise PlayError(tr("The video changed: try again"))
                self.cur = ("web", new, cur[2]); tok = self.tok
                with self.srv.lock: self.srv.items[tok] = new
            self.log("audio track: " + name); cur[2].send("seek", at); src.close(); return
        if isinstance(new, ProxySource): new = FfmpegSource([(new.url, new.headers)], ["-c", "copy"])
        if paused is not None or self.parked is not None:                  # paused with the stream stopped: the new track comes in when the person resumes
            self._carry(new, src); new.track = lang
            with self.lock:
                if self.cur is cur: self.cur = ("dlna", new)
            return
        if src.duration and at >= src.duration: at = src.duration - 2
        new.start = max(0.0, at); self._carry(new, src); new.track = lang; self.log("audio track: " + name)
        with self.lock:
            if self.cur is not cur: raise PlayError(tr("The video changed: try again"))
            self.gen += 1; gen = self.gen
        try: self._dlna_play(new, gen, jump=True)
        except PlayError as e: self._fail(str(e), gen); raise

    def _dlna_play(self, src, gen, jump=False):
        dl = self._dl()
        if not self.my_ip(): raise PlayError(tr("Not connected to the TV"))
        tok = self.srv.add(src)
        self.log(f"opening in DLNA: {src.title or 'media'} ({src.kind})")
        ext = {"video/mp4": ".mp4", "video/x-matroska": ".mkv", "video/mp2t": ".ts", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "image/jpeg": ".jpg", "image/png": ".png"}.get(src.mime, "")
        url = f"http://{self.my_ip()}:{self.srv.port}/{tok}{ext}"
        sub = None
        if src.sub:
            off = 0.0
            if getattr(src, "start", 0): off = key_before(src.inputs[0][0], src.start) if "copy" in src.args else src.start
            try:
                src.sub_tok = self.srv.add(SubSource(shift_srt(read_srt(src.sub), off)))
                sub = src.sub_url = f"http://{self.my_ip()}:{self.srv.port}/{src.sub_tok}.srt"
            except (OSError, PlayError): pass               # the subtitles vanished in the middle of the film: go on without them
        kind = "image" if src.kind == "image" else "audio" if src.kind == "audio" else "video"
        try:
            if not jump:                        # jumping inside the same video changes directly, without Stop, which is faster
                try: dl.stop()                  # the TV may be playing something from another session of the app, so start clean
                except PlayError: pass
            for attempt in range(8):               # right after a Stop it is still "transitioning", error 701: wait a bit
                try: dl.load(url, tr("{title} (from {time})", title=src.title or "TV Cast", time=f"{int(src.start) // 60}:{int(src.start) % 60:02d}") if getattr(src, "start", 0) else src.title or "TV Cast", src.mime, kind, max(0.0, (src.duration or 0) - (getattr(src, "start", 0) or 0)), sub); break
                except PlayError as e:
                    if e.code != "busy" or attempt == 7: raise
                    time.sleep(0.8)
        except Exception:
            self.srv.drop(tok); raise
        with self.lock:
            if gen != self.gen: self.srv.drop(tok); raise PlayError(tr("Canceled"))
            old, self.tok = self.tok, tok; self.cur = ("dlna", src)
        if old: self.srv.drop(old)
        if jump: self._set(active=True, state="LOADING", pos=float(getattr(src, "start", 0) or 0), dur=src.duration or self.st["dur"], error="")   # keeps title and duration, so they do not flash to zero
        else: self._set(active=True, state="LOADING", title=src.title or self.st["title"], kind=src.kind, dur=0.0, pos=0.0, error="")
        threading.Thread(target=self._start_play, args=(dl, gen, src), daemon=True).start()
        threading.Thread(target=self._poll, args=(gen,), daemon=True).start()
        return {"kind": src.kind, "title": src.title, "sub": os.path.basename(src.sub) if sub else ""}

    @staticmethod
    def _page_ext(src):
        if isinstance(src, RemuxSource): return ".mkv"
        if isinstance(src, FileSource): return Path(src.path).suffix.lower()
        ext = Path(urllib.parse.unquote(urllib.parse.urlparse(src.url).path)).suffix.lower()
        return ext if ext and len(ext) <= 8 else {"video/mp4": ".mp4", "video/x-matroska": ".mkv", "video/webm": ".webm", "audio/mp4": ".m4a", "audio/mpeg": ".mp3"}.get(getattr(src, "mime", ""), ".mp4")

    def _web_play(self, src, gen, cues):
        """Plays the file in our page, in the TV browser. If it does not open or rejects the format, goes back to DLNA."""
        self._web_started_logged = False
        base = f"http://{self.my_ip()}:"; tok = self.srv.add(src); rx = isinstance(src, RemuxSource); ext = self._page_ext(src)
        page = PageSource(cues, f"{base}{self.srv.port}/{tok}{ext}", getattr(src, "begin", 0.0), rx, src.duration, self.sub_scale, self.sub_delay, self.sub_pos, isinstance(src, LinkRemux), getattr(src, "aud", None), getattr(src, "naud", None)); src.sub_tok = self.srv.add(page)      # goes away together with the video
        self.log(f"opening the page on the TV: {ext or 'media'} ({'remux' if rx else 'direct'})")
        with self.lock:
            if gen != self.gen: self.srv.drop(tok); raise PlayError(tr("Canceled"))
            self.tok = tok; self.cur = ("web", src, page)
        self._set(active=True, state="LOADING", title=src.title, kind=src.kind, dur=0.0, pos=0.0, error="")
        try: self.get_tv().open_url(f"{base}{self.srv.port}/{src.sub_tok}")
        except Exception:
            with self.lock: self.cur = None; self.tok = None
            self.srv.drop(tok); raise
        threading.Thread(target=self._web_poll, args=(gen, src, page), daemon=True).start()
        return {"kind": src.kind, "title": src.title, "sub": os.path.basename(src.sub) if src.sub else ""}

    def set_sub_scale(self, scale):
        """Size of the subtitles in the TV page, 0.5 to 2.0 times the automatic one. Applies at once if it is playing."""
        try: scale = float(scale)
        except (TypeError, ValueError): return
        if not 0.5 <= scale <= 2: return
        with self.lock:
            self.sub_scale = scale; cur = self.cur
        if cur and cur[0] == "web": cur[2].send("scale", scale)

    def _new_media(self, target):
        """The subtitle delay belongs to each video: another one starts at zero. Changing the audio or resuming the same video keeps it."""
        k = hashlib.sha256(str(target).encode("utf-8", "replace")).hexdigest()[:16]
        with self.lock:
            if k == self.sub_media: return
            self.sub_media = k; had = self.sub_delay
        if had: self.set_sub_delay(0); self.log("different video: subtitle delay back to zero")
        if self.on_media: self.on_media()

    def set_sub_delay(self, delay):
        """Subtitle delay in seconds, up to SUB_DELAY_MAX either way. Positive shows them later. Applies at once in page mode."""
        try: delay = float(delay)
        except (TypeError, ValueError): return
        if not abs(delay) <= SUB_DELAY_MAX: return
        delay = round(delay, 2)
        with self.lock:
            self.sub_delay = delay; cur = self.cur
        if cur and cur[0] == "web": cur[2].send("delay", delay)

    def set_sub_pos(self, pos):
        """Vertical position of the subtitles: from 0, the default at the bottom, to 40, in % of the screen height upwards."""
        try: pos = float(pos)
        except (TypeError, ValueError): return
        if not 0 <= pos <= 40: return
        pos = round(pos, 1)
        with self.lock:
            self.sub_pos = pos; cur = self.cur
        if cur and cur[0] == "web": cur[2].send("subpos", pos)

    def set_play_mode(self, mode):
        """Playback preference for Kodi sessions: auto, page for subtitles and adjustments, or native for smoothness."""
        if mode not in ("auto", "page", "native"): return False
        with self.lock: self.play_mode = mode
        self.log(f"playback mode: {mode}")
        return True

    def _web_fallback(self, gen, src, page, reason):
        """The page failed or buffered too much: releases it and tries the native player from the current point."""
        # Read the position before "stop": the page goes back to zero after it.
        st = page.last; at = st["pos"] if st and st["pos"] > 0 else getattr(src, "begin", 0.0)
        if isinstance(src, LinkRemux):
            self.log("the TV did not open the link: " + reason); page.send("stop")
            with self.lock:
                if gen != self.gen: return
                self.gen += 1; g = self.gen; self.cur = None; tok, self.tok = self.tok, None
            self._drop_later(tok); self._set(g, active=False, state="IDLE", pos=0.0, error=tr("The TV could not open this video. Try again.")); return
        self.log("changing from the page to DLNA: " + reason)
        page.send("stop"); time.sleep(1.0)
        with self.lock:
            if gen != self.gen: return
            self.gen += 1; g = self.gen; self.cur = None; tok, self.tok = self.tok, None
        if tok: self.srv.drop(tok)
        self.sub_n = getattr(self, "sub_n", 0) + 1; busy = bool(self.note); self._kill_sub(); self.note = tr("No embedded subtitles in this format") if busy else ""
        src.sub_tok = None
        aud = getattr(src, "aud", None); cp = (["-map", "0:v:0", "-map", f"0:a:{aud}"] if aud else []) + ["-c", "copy"]
        if isinstance(src, ProxySource):
            new = FfmpegSource([(src.url, src.headers)], cp, start=at) if at > 2 or aud else src
        elif isinstance(src, RemuxSource) or at > 0 or aud:           # DLNA on this TV does not seek by itself, so the stream starts at the point
            new = FfmpegSource([(src.path, {})], src.args if isinstance(src, RemuxSource) else cp, start=at)
        else:
            new = src
        new.title = src.title; new.kind = src.kind; new.duration = src.duration; new.sub = src.sub; new.begin = at; src = new
        try: self._dlna_play(src, g)
        except Exception as e: self._fail(str(e), g)

    def _web_poll(self, gen, src, page):
        t0 = time.time(); started = False; oks = 0; t_ok = 0.0
        buf_since = None
        while gen == self.gen:
            time.sleep(0.5); st = page.last; now = time.time()
            with self.lock:
                if gen != self.gen: return
                logs, page.logs = page.logs, []
                for x in logs: self.log("the TV refused: " + x)
                if self.cur and self.cur[0] == "web": src = self.cur[1]      # the sound track may have been changed
            if st and st["noaud"]:
                self.no_aud = True; mux = getattr(src, "mux", None)
                if mux:                                 # the TV browser does not let us choose the track: send a stream with only that one
                    src.mux = None; new = self._with_attrs(RemuxSource(*mux), src); new.begin = st["pos"]
                    self.log("the TV does not change the sound track by itself: sending another stream")
                    if self._web_swap(self.cur, new, gen): return
            prev = getattr(src, "prev", None)
            if started and prev: src.prev = None
            if not started and not page.held and ((st and st["err"]) or now - t0 > (90 if prev else 40)):        # it did not open, or the TV does not play this format in the browser
                if prev:                                # it was only another sound track: go back to the one that was playing
                    prev.closed = False
                    if st: st["err"] = ""
                    if self._web_swap(self.cur, prev, gen, back=False):
                        self.log("the new sound track did not open: going back to the previous one"); self.note = tr("This sound track did not open on the TV: back to the previous one"); return
                self._web_fallback(gen, src, page, "the page did not open on the TV (" + ((st or {}).get("err") or "timed out") + ")")
                return
            if page.held:                            # frozen while the TV shows the computer: counts neither as closed nor as stuttering
                t0 += 0.5; buf_since = None
                if page.lost and now - page.lost > 90: page.held = False; page.seen = page.grace = 0.0      # the TV left the network, turned off
                continue
            gone = now - max(page.seen, page.grace) > 15
            if not st and not (started and gone): continue
            st = st or {"end": False, "err": ""}
            if st["end"] or st["err"] or gone:               # ended, failed in the middle or the browser was closed
                with self.lock:
                    if gen != self.gen: return
                    self.gen += 1; self.cur = None; tok, self.tok = self.tok, None
                    if page.away: self._bye()
                self._kill_sub()
                if st["end"] or st["err"]: page.send("stop")
                if st["end"]: self._ended()
                self._drop_later(tok)
                self._set(gen + 1, active=False, state="STOPPED", pos=0.0, error=tr("The TV stopped playing the video") if st["err"] else ""); return
            if st["ready"] >= 2 and st["dur"] > 0: started = True
            if started and not getattr(self, "_web_started_logged", False):
                self._web_started_logged = True; self.log("the page started playing on the TV")
            if not st["full"] and oks < 5 and now - t_ok > 4:    # clicks OK until the page is full screen, from the start, otherwise the browser bar shows at the top
                oks += 1; t_ok = now
                try: self.tvkey("ENTER")
                except Exception: pass
            state = "LOADING" if not started else "PAUSED" if st["paused"] else "BUFFERING" if st.get("buf") else "PLAYING"
            if state == "BUFFERING":
                if buf_since is None: buf_since = now
                elif now - buf_since >= self.BUFFER_FALLBACK and self.play_mode == "auto" and not isinstance(src, LinkRemux) and not getattr(page, "has_subs", False) and not getattr(src, "sub", None):
                    self._web_fallback(gen, src, page, "long buffering without subtitles")
                    return
            else:
                buf_since = None
            if st["load"] and state == "PLAYING": state = "BUFFERING"             # restarting at another point, which does not count as stuttering
            self._follow(gen, state=state, pos=st["pos"], dur=st["dur"])

    def _ended(self):
        with self.lock:
            if self.sess and self.prog["pos"] >= 0.9 * self.prog["dur"]: self.prog["end"] = True      # a stream cut in the middle does not count as watched

    def _drop_later(self, tok, wait=4):          # gives the page time to fetch the "stop", longer if the TV is still opening it
        if tok: t = threading.Timer(wait, self.srv.drop, (tok,)); t.daemon = True; t.start()

    def _start_play(self, dl, gen, src):
        try: dl.play()
        except PlayError as e:
            if gen != self.gen: return
            # the LG often starts by itself when it gets the address and then refuses Play with 501: it is a failure only if it is not playing or opening
            time.sleep(1.5)
            try: stt = dl.status()[0]
            except PlayError: stt = ""
            if gen == self.gen and stt not in ("PLAYING", "TRANSITIONING", "LG_TRANSITIONING", "PAUSED_PLAYBACK"):
                self._set(gen, active=False, state="IDLE", error=str(e))

    # ---- following
    def _poll(self, gen):
        seen_play = False; t0 = time.time(); fails = 0; last_t = time.time()
        while gen == self.gen:
            time.sleep(1.0)
            if gen != self.gen: return
            try: stt, pos, dur = self._dl().status(); fails = 0
            except PlayError as e:
                fails += 1
                if fails < 5: continue
                with self.lock:
                    if gen != self.gen: return
                    self.gen += 1; g = self.gen; self.cur = None; tok, self.tok = self.tok, None
                if tok: self.srv.drop(tok)
                self._set(g, active=False, state="IDLE", error=str(e)); return
            src = self.cur[1] if self.cur and self.cur[0] == "dlna" else None
            off = src.start if src else 0.0
            mp = {"PLAYING": "PLAYING", "PAUSED_PLAYBACK": "PAUSED", "STOPPED": "STOPPED", "NO_MEDIA_PRESENT": "STOPPED"}
            state = mp.get(stt, "LOADING")
            if state == "PLAYING": seen_play = True
            if state == "LOADING" and not seen_play and time.time() - t0 > 75:      # the TV got stuck opening, or showed an error message
                with self.lock:
                    if gen != self.gen: return
                    self.gen += 1; g = self.gen; self.cur = None; tok, self.tok = self.tok, None
                self.log("the TV did not open the video in the native player")
                try: self._dl().stop()
                except PlayError: pass
                if tok: self.srv.drop(tok)
                self._set(g, active=False, state="IDLE", pos=0.0, error=tr("The TV could not open this video")); return
            if state == "STOPPED" and not seen_play and time.time() - t0 <= 45: state = "LOADING"      # still opening the file
            if state == "LOADING" and isinstance(src, FfmpegSource) and getattr(src, "sent", 0) > 600_000: state = "PLAYING"   # in TS streams the TV keeps "transitioning" even while playing
            if state == "STOPPED" and (seen_play or time.time() - t0 > 45):
                if gen == self.gen:
                    if self.prog["dur"] and self.prog["dur"] - self.prog["pos"] < 20: self._ended()
                    self._set(gen, active=False, state="STOPPED", pos=0.0)
                    with self.lock: tok, self.tok = self.tok, None
                    if tok: self.srv.drop(tok)
                return
            if isinstance(src, FfmpegSource) and not (dur > 0 and stt in ("PLAYING", "PAUSED_PLAYBACK")):      # the TV did not give the position: count the time playing, without the pauses
                if state == "PLAYING": src.acc = getattr(src, "acc", 0.0) + (time.time() - last_t)
                self._follow(gen, state=state, pos=off + getattr(src, "acc", 0.0), dur=src.duration or self.st["dur"])
            elif isinstance(src, FfmpegSource):    # the TV gives it, thanks to the duration in the DIDL: its position plus the point where the stream started
                self._follow(gen, state=state, pos=off + pos, dur=(src.duration or off + dur))
            else:
                if dur and src is not None: src.duration = dur
                self._follow(gen, state=state, pos=pos, dur=dur or self.st["dur"])
            if state in ("PLAYING", "PAUSED") and not self.st["active"] and gen == self.gen: self._set(gen, active=True, error="")
            last_t = time.time()

    # ---- the TV showing the computer through HDMI: the video stays on hold, paused, until it comes back
    def _page(self): cur = self.cur; return cur[2] if cur and cur[0] == "web" else None

    def tv_back(self):
        """The TV turned on again before the limit of a video on hold."""
        pg = self._page()
        if pg: pg.lost = 0.0

    def held(self): pg = self._page(); return self.parked is not None or bool(pg and pg.held)

    def park(self):
        """Before the TV goes to the computer: pauses and keeps the point. Waits up to 1.5 s for the page to confirm the pause."""
        cur, pg = self.cur, self._page()
        if pg and not pg.held:
            if self.st["state"] == "PAUSED": pg.resume = False; return
            pg.resume = True; pg.send("pause"); t = time.time()
            while time.time() - t < 1.5 and pg is self._page() and not (pg.last and pg.last["paused"]): time.sleep(0.05)
        elif cur and cur[0] == "dlna" and self.parked is None and self.st["active"]:
            with self.lock: self.gen += 1; tok, self.tok = self.tok, None; self.parked = self.st["pos"]; self.park_play = self.st["state"] != "PAUSED"; self.park_tv = False
            try: self._dl().stop()
            except PlayError: pass
            if tok: self.srv.drop(tok)
            self._set(state="PAUSED", pos=self.parked)

    def unpark(self):
        """The video did not leave the TV after all, since the change failed: goes on as it was."""
        pg = self._page()
        if pg and not pg.held and pg.resume: pg.resume = False; pg.send("play")
        elif self.parked is not None: self.back()

    def tv_app(self, kind):
        """The TV changed app or input, with the kinds of TV.kind. On HDMI it freezes the page of the video, which stays alive and returns at the same frame."""
        pg = self._page(); hdmi = kind == "hdmi"
        if not pg:
            if self.parked is not None and hdmi: self.park_tv = True
            elif self.parked is not None and self.park_tv: self.park_tv = False; threading.Thread(target=self._park_end, args=(self.gen,), daemon=True).start()
            return
        pg.lost = 0.0
        if hdmi and not pg.held:
            if self.st["state"] in ("PLAYING", "BUFFERING"): pg.resume = True          # changed with the TV remote, without pausing first
            pg.held = True; pg.away = False; self.log("the TV went to HDMI: video on hold"); self._set(state="PAUSED")
        elif not hdmi and (pg.held or pg.away):
            pg.grace = time.time()
            if kind != "browser":                  # if the browser does not return in 15 s, the video ends
                if pg.held: pg.away = True; pg.held = False; self.log("the TV left HDMI for another app")
                return
            play, pg.resume = pg.resume, False; pg.held = pg.away = False
            if play: pg.send("play")
            threading.Thread(target=self._thaw, args=(self.gen, pg, play), daemon=True).start()

    def _park_end(self, gen):
        """Native player: the TV went from HDMI to another app. As in the page, the video ends if it does not return in 15 s."""
        t = time.time()
        while time.time() - t < 15:
            time.sleep(0.2)
            if gen != self.gen or self.parked is None or self.park_tv: return
        with self.lock:
            if gen != self.gen or self.parked is None: return
            self.gen += 1; gen = self.gen; self.cur = None; self.parked = None; self._bye()
        self._set(gen, active=False, state="STOPPED", pos=0.0)

    def _bye(self):
        if self.st.get("kind") == "image": return
        p = int(self.st["pos"]); self.bye = time.strftime("%H:%M ") + tr("What was on hold stopped at {pos}, because the TV opened another app", pos=f"{p // 3600}:{p // 60 % 60:02d}:{p % 60:02d}"); self.log("video on hold ended: the TV opened another app")

    def _pause_soon(self, gen):
        t = time.time()
        while time.time() - t < 25 and gen == self.gen:
            time.sleep(0.3)
            if self.st["state"] == "PLAYING":
                try: self.control("pause")
                except PlayError: pass
                return

    def _thaw(self, gen, pg, play):
        """Back in the browser: if the TV threw the page away for lack of memory, opens another at the same point."""
        t = pg.grace
        while time.time() - t < 6:
            time.sleep(0.2)
            if pg.seen > t: self.log("the page came back"); return
            if gen != self.gen or pg is not self._page() or pg.held: return
        with self.lock:
            if gen != self.gen or pg is not self._page(): return
            src = self.cur[1]; pos = self.st["pos"]
        pg.reopen(pos, play); pg.grace = time.time(); self.log(f"the page did not come back: opening it again at {pos:.0f}s")
        try: self.get_tv().open_url(f"http://{self.my_ip()}:{self.srv.port}/{src.sub_tok}")
        except Exception: pass

    def back(self, play=None):
        """Brings the video on hold back to the TV. `play`: whether to play; without it, as it was before. False if there is none on hold."""
        pg = self._page()
        if pg and pg.held:
            if play is not None: pg.resume = play
            self.get_tv().open_browser(); return True
        if self.parked is None: return False
        pos, self.parked = self.parked, None; src = self.cur[1] if self.cur else None
        if src is None: return False
        if src.kind == "image":
            with self.lock: self.gen += 1; gen = self.gen
            self._dlna_play(src, gen)
        else:
            self.control("seek", pos)
            if not (self.park_play if play is None else play): threading.Thread(target=self._pause_soon, args=(self.gen,), daemon=True).start()
        return True

    # ---- commands
    def control(self, cmd, pos=None):
        cur = self.cur
        if cmd == "stop": return self.stop()
        if not cur: raise PlayError(tr("Nothing is playing on the TV"))
        if self.held():
            pg = self._page()
            if cmd == "play": self.back(True); return
            if cmd == "pause":
                self.park_play = False
                if pg: pg.resume = False
                return
            if cmd == "seek" and not pg:
                try: pos = float(pos)
                except (TypeError, ValueError): raise PlayError(tr("Invalid position"))
                if not (0 <= pos < 1e6): raise PlayError(tr("Invalid position"))
                self.parked = pos; self._set(pos=pos); return
        if cur[0] == "web":
            if cmd in ("play", "pause"): cur[2].send(cmd); return
            if cmd != "seek": raise PlayError(tr("Invalid command"))
            try: pos = float(pos)
            except (TypeError, ValueError): raise PlayError(tr("Invalid position"))
            if not (0 <= pos < 1e6): raise PlayError(tr("Invalid position"))
            pos = min(pos, max(0.0, self.st["dur"] - 2)) if self.st["dur"] else pos; cur[2].send("seek", pos)
            if cur[2].held: self._set(pos=pos)       # the page is frozen and only goes to the point when it comes back
            return
        dl = self._dl(); src = cur[1]
        if isinstance(src, FfmpegSource) and cmd in ("pause", "play") and getattr(self, "paused_at", None) is not None:
            # The TV refused to pause this stream, so it was "paused" by stopping: playing restarts from the point kept.
            if cmd == "pause": return
            pos = self.paused_at; self.paused_at = None
            new = FfmpegSource(src.inputs, src.args, start=pos); self._carry(new, src)
            with self.lock: self.gen += 1; gen = self.gen
            try: self._dlna_play(new, gen, jump=True)
            except PlayError as e:
                if gen == self.gen: self.paused_at = pos; self._set(gen, state="PAUSED", pos=pos, error=str(e))
                raise
            return
        if isinstance(src, FfmpegSource) and cmd == "pause":
            # The TV refuses to pause while it is still opening the stream, which takes a few seconds.
            gen = self.gen; end = time.time() + 8
            while True:
                try: dl.pause(); return
                except PlayError as e:
                    if e.code != "busy": raise
                if time.time() > end: break
                time.sleep(0.5)
                if gen != self.gen: return
            # the TV does not allow pausing without knowing the duration of the stream: stop and keep the point
            pos = self.st["pos"]
            with self.lock: self.gen += 1; tok, self.tok = self.tok, None
            try: dl.stop()
            except PlayError: pass
            if tok: self.srv.drop(tok)
            self.paused_at = pos; self._set(state="PAUSED", pos=pos); return
        if cmd == "pause": dl.pause()
        elif cmd == "play": dl.play()
        elif cmd == "seek":
            # This TV accepts the DLNA Seek but ignores it: tested, the position does not change. So a jump restarts the stream at the requested point with ffmpeg.
            try: pos = float(pos)
            except (TypeError, ValueError): raise PlayError(tr("Invalid position"))
            if not (0 <= pos < 1e6): raise PlayError(tr("Invalid position"))
            if src.kind == "image": raise PlayError(tr("Images have no position"))
            dur = self.st["dur"]
            if dur and pos >= dur: pos = max(0.0, dur - 2)
            if isinstance(src, FfmpegSource): new = FfmpegSource(src.inputs, src.args, start=pos)
            elif isinstance(src, FileSource): new = FfmpegSource([(src.path, {})], ["-c", "copy"], start=pos)
            elif isinstance(src, ProxySource): new = FfmpegSource([(src.url, src.headers)], ["-c", "copy"], start=pos)
            else: raise PlayError(tr("This content does not allow seeking"))
            self._carry(new, src); new.duration = src.duration or dur
            with self.lock: self.gen += 1; gen = self.gen; tok = self.tok
            self.paused_at = None
            try: self._dlna_play(new, gen, jump=True)
            except PlayError as e:
                with self.lock: kept = gen == self.gen and tok and self.tok == tok
                if not kept: self._fail(str(e), gen); raise
                self._set(gen, error=str(e)); threading.Thread(target=self._poll, args=(gen,), daemon=True).start(); raise      # the old stream is still there
            return
        else: raise PlayError(tr("Invalid command"))

    def stop(self):
        self._kill_sub(); held = self.held()
        with self.lock:
            self.req += 1; self.gen += 1; cur, self.cur = self.cur, None; tok, self.tok = self.tok, None; self.parked = None
        if cur and cur[0] == "dlna":
            try: self._dl().stop()
            except PlayError: pass
        elif cur and cur[0] == "web":
            if held:                                 # while frozen it would not hear the "stop"
                try: self.get_tv().close_browser()
                except PlayError: pass
            cur[2].send("stop"); self._drop_later(tok, 4 if cur[2].seen else 30); tok = None
        if tok: self.srv.drop(tok)
        self._set(active=False, state="IDLE" if cur else self.st["state"], pos=0.0)

    def _stop_current(self, quiet=False):
        """Before starting something else: stops what is playing, without closing the app of the TV, so the change is fast."""
        self._kill_sub()
        with self.lock: cur, self.cur = self.cur, None; tok, self.tok = self.tok, None; self.parked = None
        if cur and cur[0] == "dlna":
            try: self._dl().stop()
            except PlayError: pass
        elif cur and cur[0] == "web":                # the page releases the decoder before the next video, since the TV has only one
            pg = cur[2]; pg.send("stop"); t0 = time.time()
            if t0 - pg.seen < 3:
                while time.time() - t0 < 4 and not (pg.last and pg.last["end"]): time.sleep(0.1)
            time.sleep(1.5)
        if tok: self.srv.drop(tok)

    def reset(self, asked=False):
        """The connection to the TV dropped: forgets what was playing, without talking to the TV. `asked`: the person asked to disconnect."""
        cur = self.cur
        if cur and cur[0] == "dlna" and self.parked is None and not asked: return       # _poll finds out whether it is still playing
        if cur and cur[0] == "web" and cur[2].held: cur[2].lost = time.time(); return       # on HDMI the page is frozen: wait for the TV to show up again
        if cur and cur[0] == "web" and time.time() - cur[2].seen < 5: return      # the page talks directly to the PC, so the video goes on even if the control of the TV drops and returns
        self._kill_sub()
        with self.lock: self.gen += 1; self.req += asked; self.cur = None; tok, self.tok = self.tok, None; self.parked = None
        if tok: self.srv.drop(tok)
        self._set(active=False, state="IDLE", pos=0.0)

    def shutdown(self):
        self.gen += 1
        try: self.srv.stop()
        except Exception: pass
