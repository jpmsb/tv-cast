"""Web server of TV Cast: the panel of the app in the browser of the phone, over the local network.

The port is open on the local network and can start sending the screen, so:
  - every request needs the secret key, in the cookie, in "Authorization: Bearer" or in ?t= on the first access;
  - actions, sent by POST, need the header X-TVCast, which CORS keeps other sites from sending;
  - the files of the computer only go over HTTPS and with the key of the computer, see pcfiles.py;
  - the Host header must be an IP, localhost or a .local name, against DNS rebinding.
The default is plain HTTP, where the key crosses the home network in clear text: never expose the port to the internet. A second port uses
HTTPS with a self-signed certificate, which browsers require before they give access to the motion sensors of the phone."""
import i18n
from i18n import tr
import base64, hashlib, hmac, ipaddress, json, os, re, socket, ssl, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, quote

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
COOKIE = "tvcast_t"
PC_COOKIE = "tvcast_pc"      # key of the computer, HTTPS only
TLS_DIR = Path(os.path.expanduser("~/.config/tvcast_tls"))


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A client that refuses the certificate, leaves or times out is normal. Real bugs still show up.
        if isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError, TimeoutError, OSError)): return
        super().handle_error(request, client_address)


PRIVATE_NETS = ("10.0.0.0/255.0.0.0", "172.16.0.0/255.240.0.0", "192.168.0.0/255.255.0.0", "127.0.0.1/255.255.255.255")


def _openssl(*args):
    subprocess.run(["openssl", *args], check=True, capture_output=True, timeout=20)


def _make_ca(names):
    """Local certificate authority, valid for 5 years. Its name constraints cover only private networks, localhost, .local names and the name
    of this computer, so even a leaked key could not be used to fake sites of the internet."""
    permitted = ["IP:" + n for n in PRIVATE_NETS] + ["DNS:localhost", "DNS:.local"] + ["DNS:" + n for n in names]
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1825", "-subj", "/CN=" + tr("TV Cast (local network)"),
             "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             "-addext", "subjectKeyIdentifier=hash", "-addext", "nameConstraints=critical," + ",".join("permitted;" + x for x in permitted),
             "-keyout", str(TLS_DIR / "ca.key"), "-out", str(TLS_DIR / "ca.pem"))
    os.chmod(TLS_DIR / "ca.key", 0o600)
    _openssl("x509", "-in", str(TLS_DIR / "ca.pem"), "-outform", "DER", "-out", str(TLS_DIR / "ca.der"))   # the format that Android and iOS install
    (TLS_DIR / "ca_names.txt").write_text("\n".join(names))


def ca_der():
    """Public certificate of the authority in DER, for the phone to install. None if there is none yet."""
    try: return (TLS_DIR / "ca.der").read_bytes()
    except OSError: return None


def _with_seen(ips, meta, keep=8):
    """Adds the addresses of the last certificate, so moving between networks does not make a new one each time."""
    try: seen = [x[3:] for x in meta.read_text().split("|")[0].split(",") if x.startswith("IP:") and x != "IP:127.0.0.1"]
    except OSError: seen = []
    return sorted(set(ips) | set([i for i in seen if i not in ips][:max(0, keep - len(ips))]))


XTERM = ("/xterm/xterm.js", "/xterm/xterm.css", "/xterm/addon-fit.js")
ALIVE = b"event: ka\ndata: 1\n\n"          # a named event, so the page can tell a quiet connection from a dead one
_cert_lock = threading.Lock()


def ensure_cert(ips, names=()):
    with _cert_lock: return _ensure_cert(ips, names)


def _ensure_cert(ips, names):
    """Certificate of the HTTPS server for these IPs and names, signed by the local authority and valid for about 1 year. Made again for a new IP or
    when it is old. With the authority installed on the phone, the browser trusts the page and can install it as an app.
    Returns the paths of the certificate and the key, or None without openssl."""
    def _ip(i):
        try: ipaddress.ip_address(i); return True
        except ValueError: return False
    nets = [ipaddress.ip_network(n) for n in PRIVATE_NETS]
    ips = sorted({i for i in ips if i and _ip(i) and any(ipaddress.ip_address(i) in n for n in nets)})   # anything else breaks the name constraints and invalidates the whole certificate
    names = sorted({n for n in names if n and re.fullmatch(r"[A-Za-z0-9.-]{1,63}", n)})
    cert, key, meta = TLS_DIR / "cert.pem", TLS_DIR / "key.pem", TLS_DIR / "san.txt"
    try:
        TLS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700); os.chmod(TLS_DIR, 0o700)
        old = os.umask(0o077)
        try:
            ca, cakey = TLS_DIR / "ca.pem", TLS_DIR / "ca.key"
            if not (ca.is_file() and cakey.is_file() and (TLS_DIR / "ca.der").is_file()) or time.time() - ca.stat().st_mtime > 1700 * 86400:
                _make_ca([n for n in names if n != "localhost" and not n.endswith(".local")])
            allowed = set((TLS_DIR / "ca_names.txt").read_text().split()) if (TLS_DIR / "ca_names.txt").is_file() else set()
            names = sorted({n for n in names if n == "localhost" or n.endswith(".local") or n in allowed} | {"localhost"})   # only names that the authority allows
            ips = _with_seen(ips, meta)
            want = ",".join(["IP:" + i for i in ips + ["127.0.0.1"]] + ["DNS:" + n for n in names]) + f"|ca={int(ca.stat().st_mtime)}"
            try:
                if cert.is_file() and key.is_file() and meta.read_text() == want and time.time() - cert.stat().st_mtime < 300 * 86400: return str(cert), str(key)
            except OSError: pass
            san = want.split("|")[0]; csr, ext = TLS_DIR / "leaf.csr", TLS_DIR / "leaf.ext"
            ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
                           "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\nsubjectAltName=" + san + "\n")
            _openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-subj", "/CN=TV Cast", "-keyout", str(key) + ".new", "-out", str(csr))
            _openssl("x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(cakey), "-CAcreateserial", "-days", "397", "-extfile", str(ext), "-out", str(cert) + ".new")
            os.replace(str(key) + ".new", key); os.replace(str(cert) + ".new", cert); os.chmod(key, 0o600)
            for f in (csr, ext): f.unlink(missing_ok=True)
            meta.write_text(want); return str(cert), str(key)
        finally: os.umask(old)
    except (OSError, subprocess.SubprocessError): return None


def page_code():
    """Changes with every update of the page, so that a phone that kept it open knows that its own is old."""
    out = [i18n.LANG]
    for f in (WEB_DIR / "index.html", i18n.DIR / i18n.LANG / "web.json"):
        try: st = f.stat(); out += [st.st_mtime_ns, st.st_size]
        except OSError: pass
    return hashlib.sha1(repr(out).encode()).hexdigest()[:12]


def page():
    """The phone page in the language of the app."""
    code = page_code(); s = (WEB_DIR / "index.html").read_text(encoding="utf-8"); t = {} if i18n.LANG == "en" else i18n.texts(i18n.LANG, "web")
    return s.replace('<html lang="en">', f'<html lang="{i18n.LANG}">', 1).replace("<!--i18n-->", f'<script>window.PAGE="{code}";window.I18N=' + json.dumps(t, ensure_ascii=False).replace("<", "\\u003c") + "</script>", 1).encode("utf-8")


TLS_PORT = 8790        # first of the ten ports tried for HTTPS


class WebUI:
    """core needs call_ui, which runs a function in the interface thread, snapshot, action and icon_path."""

    def __init__(self, core, token, port=8780, tls=None):
        self.core, self.token, self.port, self.tls = core, token, port, tls
        self.httpd = None; self.shttpd = None; self.sport = None; self.ctx = None
        self.ver = 0; self.cv = threading.Condition(); self.stopped = False; self.cv_ws = threading.Lock(); self.ws_n = 0

    def snapshot(self): return {**self.core.call_ui(self.core.snapshot), "page": page_code()}

    def start(self):
        for p in range(self.port, self.port + 10):
            try: self.httpd = _Server(("0.0.0.0", p), self._handler()); self.port = p; break
            except OSError: continue
        else: raise OSError(tr("no free port for the web interface"))
        self.stopped = False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        if self.tls:  # HTTP works without it
            try:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.minimum_version = ssl.TLSVersion.TLSv1_2; ctx.load_cert_chain(*self.tls); self.ctx = ctx
                for p in range(TLS_PORT, TLS_PORT + 10):
                    try: sh = _Server(("0.0.0.0", p), self._handler())
                    except OSError: continue
                    # The handshake runs in the thread of each connection, with a timeout, and not in the loop that accepts them.
                    try: sh.socket = ctx.wrap_socket(sh.socket, server_side=True, do_handshake_on_connect=False)
                    except (OSError, ssl.SSLError): sh.server_close(); raise
                    self.shttpd, self.sport = sh, p; threading.Thread(target=sh.serve_forever, daemon=True).start(); break
            except (OSError, ssl.SSLError): self.shttpd = self.sport = None

    def stop(self):
        self.stopped = True
        with self.cv: self.cv.notify_all()
        for attr in ("httpd", "shttpd"):
            srv = getattr(self, attr)
            if srv:
                try: srv.shutdown(); srv.server_close()
                except Exception: pass
                setattr(self, attr, None)
        self.sport = None

    def use_cert(self, tls):
        """New connections get the new certificate. Open ones are not touched."""
        if self.ctx and tls: self.ctx.load_cert_chain(*tls)

    def changed(self):
        with self.cv: self.ver += 1; self.cv.notify_all()

    def _handler(self):
        web = self

        class H(BaseHTTPRequestHandler):
            server_version = "TVCast"
            protocol_version = "HTTP/1.1"  # keeps the connection: the touchpad sends dozens of requests per second
            timeout = 15  # an idle connection does not hold the thread
            def log_message(self, *a): pass

            def setup(self):
                super().setup()
                try: self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # avoids about 40 ms between header and body, from Nagle with delayed ACK
                except OSError: pass

            # ---- security
            def _host_ok(self):
                h = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
                if h in ("localhost", socket.gethostname().lower()) or h.endswith(".local"): return True
                try: ipaddress.ip_address(h); return True
                except ValueError: return False

            def _cookie(self, name):
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == name: return v
                return ""

            def _token(self):
                q = parse_qs(urlparse(self.path).query).get("t", [""])[0]
                a = self.headers.get("Authorization", "")
                return q, (a[7:] if a.startswith("Bearer ") else ""), self._cookie(COOKIE)

            def _authed(self):
                return any(t and hmac.compare_digest(t.encode(), web.token.encode()) for t in self._token())

            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=()):
                if isinstance(body, str): body = body.encode()
                self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
                if not any(k == "Cache-Control" for k, _ in extra): self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                for k, v in extra: self.send_header(k, v)
                if code >= 400: self.close_connection = True         # the body of a POST may be unread and would mix with the next request
                if self.close_connection: self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj, code=200): self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

            def _tls(self): return isinstance(self.connection, ssl.SSLSocket)

            def _pc_ok(self):
                """The key of the computer is not the access key: it is never sent or accepted over HTTP."""
                if not self._tls(): return False
                want = getattr(web.core, "pc_key", "")
                ks = [self.headers.get("X-TVCast-PC"), parse_qs(urlparse(self.path).query).get("pk", [""])[0], self._cookie(PC_COOKIE)]
                return bool(want) and any(k and hmac.compare_digest(k.encode(), want.encode()) for k in ks)

            def _pc_cookie(self): return ("Set-Cookie", f"{PC_COOKIE}={web.core.pc_key}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=31536000")

            def _gate(self):
                api = urlparse(self.path).path.startswith("/api/")
                if web.stopped:
                    self._send(503, tr("phone access turned off")); return False
                if not self._host_ok():
                    self._json({"ok": False, "error": tr("invalid host")}, 403) if api else self._send(403, tr("invalid host")); return False
                if not self._authed():
                    if api: self._json({"ok": False, "error": tr("invalid key: open the app link again"), "code": "bad_key"}, 401); return False
                    self._send(401, "<meta charset=utf-8><meta name=viewport content='width=device-width'><body style='font:16px sans-serif;padding:2em'>"
                                    "<meta name=color-scheme content='light dark'><h2>TV Cast</h2><p>"
                                    + tr("This address does not open TV Cast. On the computer, open <b>Phone</b> and read the code with the camera of the phone.") + "</p><p>"
                                    + tr("If you came from an icon on the iPhone home screen, delete the icon and add it again after reading the code.") + "</p>", "text/html; charset=utf-8")
                    return False
                return True

            # ---- files of the computer
            def _files_ok(self):
                """Whether files are on and this phone may use them over HTTPS. If not, the error is already sent."""
                e = web.core.files_gate(self._tls(), self._pc_ok())
                if e: self._json({**e, "ok": False}, 403)
                return not e

            def _ticket(self, path):
                """Downloads or shows a file. The ticket in the address replaces the key, because the iPhone downloads outside the app, without its cookies."""
                if web.stopped or not self._host_ok() or not self._tls(): return self._send(403, tr("unavailable"))
                f = web.core.files.redeem(path.split("/")[4]) if web.core.files_on() else None
                if not f: return self._send(404, tr("This link expired. Go back to TV Cast and open the file again."))
                import pcfiles
                try: h = open(f, "rb")
                except OSError as e: return self._send(404, pcfiles.why(e))
                with h:
                    self.connection.settimeout(120)              # a phone may pause a download for a while
                    st = os.fstat(h.fileno()); size = st.st_size; tag = f'"{st.st_ino:x}-{size:x}-{st.st_mtime_ns:x}"'; a, b, part = 0, size - 1, False; name = os.path.basename(f)
                    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
                    if self.headers.get("If-Range", tag) != tag: m = None          # the file changed: send all of it
                    if m and (m[1] or m[2]) and size:
                        a, b = (int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)) if m[1] else (max(0, size - int(m[2])), size - 1); part = True
                        if a > b: return self._send(416, b"", extra=(("Content-Range", f"bytes */{size}"),))
                    ct = pcfiles.INLINE.get(os.path.splitext(name)[1].lower()); see = bool(ct) and "dl" not in parse_qs(urlparse(self.path).query, keep_blank_values=True)
                    self.send_response(206 if part else 200); self.send_header("Content-Type", ct if see else "application/octet-stream")
                    self.send_header("Content-Length", str(b - a + 1)); self.send_header("Accept-Ranges", "bytes"); self.send_header("ETag", tag); self.send_header("Last-Modified", self.date_time_string(st.st_mtime))
                    if part: self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
                    self.send_header("Content-Disposition", ("inline" if see else "attachment") + "; filename*=UTF-8''" + quote(name, safe=""))
                    for k, v in (("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin")): self.send_header(k, v)
                    if ct != "application/pdf": self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'")
                    self.end_headers()
                    h.seek(a); left = b - a + 1
                    try:
                        while left > 0 and not web.stopped:
                            d = h.read(min(left, 1 << 18))
                            if not d: break
                            self.wfile.write(d); left -= len(d)
                    except (OSError, TimeoutError): pass
                    if left: self.close_connection = True

            def _upload(self):
                """File from the phone to a folder of the computer. The body is the file itself."""
                import pcfiles
                self.close_connection = True
                q = parse_qs(urlparse(self.path).query)
                try:
                    self.connection.settimeout(120)                  # the phone may pause for a moment
                    n = int(self.headers.get("Content-Length") or -1)
                    if n < 0 or self.headers.get("Transfer-Encoding"): return self._json({"ok": False, "error": tr("file size missing")}, 411)
                    r = web.core.files.receive(q.get("dir", [""])[0], q.get("name", [""])[0], n, lambda k: b"" if web.stopped else self.rfile.read1(k))
                    self._json({"ok": True, **r})
                except pcfiles.FileError as e: self._json({"ok": False, "error": str(e)}, 400)
                except (TimeoutError, ConnectionError): pass
                except ValueError: self._json({"ok": False, "error": tr("invalid request")}, 400)
                except OSError as e: self._json({"ok": False, "error": pcfiles.why(e)}, 500)

            # ---- routes
            def do_GET(self):
                path = urlparse(self.path).path
                if re.fullmatch(r"/api/files/get/[\w-]{20,60}/[^/]*", path): return self._ticket(path)
                if not self._gate(): return
                q = parse_qs(urlparse(self.path).query).get("t", [""])[0]
                if path in ("/", "/share"):
                    # /share is the target of the Android share menu. The GET does nothing: the page asks before it sends.
                    # No redirect, because Safari treats a visit from the camera as coming from another site.
                    # The page also keeps the key and sends it in a header when the cookie does not come.
                    extra = (("Set-Cookie", f"{COOKIE}={web.token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"),) if q else ()
                    if self._pc_ok():   # for the app installed on the iPhone, which cannot see what Safari stored for the page
                        extra += (self._pc_cookie(),)
                    return self._send(200, page(), "text/html; charset=utf-8", extra)
                if path == "/manifest.webmanifest":
                    t = quote(web.token)  # the installed app starts from here, so the start address carries the key
                    pk = f"&pk={quote(web.core.pc_key)}" if self._pc_ok() else ""
                    man = {"name": "TV Cast", "short_name": "TV Cast", "description": tr("Control the TV and the computer from the phone"), "start_url": f"/?t={t}{pk}", "scope": "/",
                           "share_target": {"action": "/share", "method": "GET", "params": {"title": "title", "text": "text", "url": "url"}},
                           "display": "standalone", "orientation": "any", "background_color": "#14161d", "theme_color": "#14161d",
                           "icons": [{"src": f"/pwa/{n}.png?t={t}", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"} for n in (192, 512)]}
                    return self._send(200, json.dumps(man), "application/manifest+json; charset=utf-8")
                if path.startswith("/pwa/") and path.endswith(".png") and path[5:-4].isdigit():
                    return self._send(200, web.core.call_ui(lambda: web.core.pwa_icon(int(path[5:-4]))), "image/png", (("Cache-Control", "max-age=3600"),))
                if path == "/ca.crt":   # the phone installs this to trust the app
                    der = ca_der()
                    if not der: return self._send(404, tr("no certificate"))
                    return self._send(200, der, "application/x-x509-ca-cert", (("Content-Disposition", 'attachment; filename="tvcast-ca.crt"'),))
                if path == "/api/state": return self._json(web.snapshot())
                if path == "/api/events": return self._events()
                if path == "/api/ws": return self._ws()
                if path == "/api/pc/term": return self._term()
                if path in XTERM: return self._send(200, (WEB_DIR / path[1:]).read_bytes(), "text/css" if path.endswith("css") else "text/javascript", (("Cache-Control", "private, max-age=86400"),))
                if path == "/api/kodi/events": return self._kodi_events()
                if path.startswith("/api/kodi/art/"):     # small cover of an item listed in Kodi, 404 while Kodi does not have it
                    jpg = web.core.kodi_art(path[14:])
                    return self._send(200, jpg, "image/png" if jpg[:4] == b"\x89PNG" else "image/jpeg", (("Cache-Control", "private, max-age=86400"),)) if jpg else self._send(404, tr("no image"))
                if path == "/api/screen.jpg":     # picture of the TV screen, 960x540. The page repeats the request to show it live
                    try: jpg = web.core.capture_jpeg(2.0 if "thumb" in parse_qs(urlparse(self.path).query) else 0.12, soft="thumb" in parse_qs(urlparse(self.path).query))
                    except Exception as e: return self._json({"ok": False, "error": str(e)[:120]}, 503)
                    return self._send(200, jpg, "image/jpeg")
                if path == "/api/files/thumb":
                    if not self._files_ok(): return
                    try: jpg = web.core.files.thumb(parse_qs(urlparse(self.path).query).get("p", [""])[0])
                    except Exception: jpg = None
                    return self._send(200, jpg, "image/jpeg", (("Cache-Control", "private, max-age=86400"),)) if jpg else self._send(404, tr("no thumbnail"))
                if path.startswith("/api/pc/icon/"):
                    png = web.core.pc_icon(unquote(path[13:])) if self._pc_ok() else None
                    return self._send(200, png, "image/png", (("Cache-Control", "private, max-age=86400"),)) if png else self._send(404, tr("no icon"))
                if path == "/api/play": return self._json({"ok": True, "play": web.core.play_state()})
                if path == "/api/diag": return self._json({"ok": True, "log": web.core.play_diag()})
                if path == "/api/info":
                    try: return self._json({"ok": True, **web.core.tv_info()})
                    except Exception as e: return self._json({"ok": False, "error": str(e)[:120]}, 503)
                if path.startswith("/icon/"):
                    f = web.core.call_ui(lambda: web.core.icon_path(unquote(path[6:])))
                    if f and os.path.isfile(f): return self._send(200, Path(f).read_bytes(), "image/png", (("Cache-Control", "max-age=86400"),))
                    return self._send(404, tr("no icon"))
                self._send(404, tr("not found"))

            def do_POST(self):
                if not self._gate(): return
                path = urlparse(self.path).path
                if path not in ("/api/do", "/api/files/put"): return self._send(404, tr("not found"))
                if self.headers.get("X-TVCast") != "1": return self._json({"ok": False, "error": tr("missing X-TVCast header")}, 403)
                if path == "/api/files/put": return self._upload() if self._files_ok() else None
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n < 0 or n > (2 << 20 if self._pc_ok() else 65536): return self._send(413, tr("invalid size"))
                    d = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(d, dict): raise ValueError(tr("invalid JSON"))
                except Exception as e: return self._json({"ok": False, "error": str(e)}, 400)
                d["_secure"], d["_pc"], d["_ip"] = self._tls(), self._pc_ok(), self.client_address[0]   # always replace what the client sent
                try:
                    # These stay out of the interface thread: the mouse sends dozens of messages per second, and finding a video to play may take long.
                    res = (web.core.pc_auth(d) if d.get("do") == "pcauth" else web.core.pc_action(d) if d.get("to") == "pc" else web.core.files_action(d) if d.get("do") == "files" else web.core.mouse_action(d) if d.get("do") == "mouse" else web.core.app_action(d) if d.get("do") == "appstate" else web.core.kodi_action(d) if d.get("do") == "kodi" else web.core.play_action(d) if d.get("do") in ("play", "playctl") else web.core.screen_action(d.get("show")) if d.get("do") == "screen"
                           else web.core.wake_for(d) or web.core.call_ui(lambda: web.core.action(d)))
                except Exception as e: res = {"ok": False, "error": str(e)[:200]}
                extra = (self._pc_cookie(),) if res.get("pk") else ()
                self._send(200, json.dumps(res, ensure_ascii=False), "application/json; charset=utf-8", extra)

            def _events(self):
                self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store"); self.send_header("Connection", "close"); self.end_headers()
                self.close_connection = True
                last = -1
                try:
                    while not web.stopped:
                        with web.cv: web.cv.wait_for(lambda: web.ver != last or web.stopped, timeout=15)
                        if web.stopped: break
                        if web.ver != last:
                            last = web.ver
                            self.wfile.write(b"data: " + json.dumps(web.snapshot(), ensure_ascii=False).encode() + b"\n\n")
                        else: self.wfile.write(ALIVE)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError): pass

            def _kodi_events(self):
                """Live screen of Kodi, only what changed since the last event. The add-on reads the screen while someone is here."""
                nav = web.core.kodi_nav()
                if not nav: return self._send(503, tr("Kodi channel unavailable"))
                self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store"); self.send_header("Connection", "close"); self.end_headers()
                self.close_connection = True; nav.watch(); ver, g = -1, None
                try:
                    while not web.stopped:
                        with nav.cv: nav.cv.wait_for(lambda: nav.ver != ver or web.stopped, timeout=5)     # the periodic event also finds out who has left
                        if web.stopped: break
                        if nav.ver == ver: self.wfile.write(ALIVE)
                        else:
                            ver, d = nav.delta(ver, g); g = d["g"]
                            self.wfile.write(b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError): pass
                finally: nav.unwatch()

            def _term(self):
                """Output of the terminal, from where the phone stopped. What is typed comes by POST."""
                if not self._pc_ok() or not web.core.term_on(): return self._json({"ok": False, "error": tr("unavailable")}, 403)
                m = re.fullmatch(r"(\d{1,9}):(\d{1,15})", self.headers.get("Last-Event-ID") or parse_qs(urlparse(self.path).query).get("at", [""])[0]); g, pos = (int(m[1]), int(m[2])) if m else (0, 0)
                self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store"); self.send_header("Connection", "close"); self.end_headers(); self.close_connection = True
                try:
                    while not web.stopped and web.core.term_on():
                        r = web.core.term.wait(g, pos)
                        if web.stopped: break
                        if r: g, pos = r["g"], r["pos"]; self.wfile.write(f"id: {g}:{pos}\ndata: {json.dumps(r)}\n\n".encode())
                        else: self.wfile.write(ALIVE)
                        self.wfile.flush()
                        if r and not r["on"]: break
                except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError): pass

            # ---- WebSocket only for the mouse: movements do not wait for an answer, so the round trip of the Wi-Fi does not matter
            def _ws(self):
                key = self.headers.get("Sec-WebSocket-Key", "")
                if "websocket" not in (self.headers.get("Upgrade") or "").lower() or not key or len(key) > 64:
                    return self._send(400, tr("expected WebSocket"))
                org = self.headers.get("Origin")
                if org and urlparse(org).netloc.lower() != (self.headers.get("Host") or "").lower():
                    return self._send(403, tr("invalid origin"))      # another site open on the phone must not use the mouse
                if web.ws_n >= 8: return self._send(503, tr("too many connections"))
                acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.send_response(101); self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", acc); self.end_headers(); self.close_connection = True
                sock = self.connection; sock.settimeout(60); rf = self.rfile; t_act = time.time()
                def frame(op, data=b""):
                    n = len(data); sock.sendall(bytes([0x80 | op]) + (bytes([n]) if n < 126 else b"\x7e" + n.to_bytes(2, "big")) + data)
                def rd(n):
                    b = rf.read(n)
                    if len(b) < n: raise EOFError
                    return b
                last_err = 0.0
                with web.cv_ws: web.ws_n += 1
                try:
                    while not web.stopped:
                        h = rd(2); op = h[0] & 15; ln = h[1] & 127
                        if ln == 126: ln = int.from_bytes(rd(2), "big")
                        elif ln == 127: ln = int.from_bytes(rd(8), "big")
                        if ln > 4096 or not h[1] & 128: break            # huge or unmasked frame: not our page
                        mask = rd(4); data = bytes(b ^ mask[i & 3] for i, b in enumerate(rd(ln)))
                        if op == 8: break
                        if op == 9: frame(10, data[:100]); continue
                        if time.time() - t_act > 3600: break              # forgotten connection that only pings
                        if op != 1 or not h[0] & 128: continue            # only whole text frames
                        t_act = time.time()
                        try: d = json.loads(data)
                        except ValueError: continue
                        if not isinstance(d, dict) or d.get("do") != "mouse": continue
                        if web.stopped: break
                        if d.pop("echo", None): frame(1, b'{"echo":1}')
                        d["_secure"], d["_pc"] = self._tls(), self._pc_ok()
                        r = web.core.pc_action(d) if d.get("to") == "pc" else web.core.mouse_action(d)
                        if r.get("ok") is False and time.time() - last_err > 3:
                            last_err = time.time(); frame(1, json.dumps({"error": str(r.get("error", ""))[:90]}, ensure_ascii=False).encode())
                except (EOFError, OSError, TimeoutError, ValueError): pass
                finally:
                    with web.cv_ws: web.ws_n -= 1

        return H
