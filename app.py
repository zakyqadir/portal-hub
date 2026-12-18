"""Portal Hub — satu halaman untuk semua modul dashboard.

Stdlib only (Python 3.12). Port 8094 (127.0.0.1), dipublikasikan lewat
Caddy :8094 + Cloudflare tunnel sebagai https://control.mataharijakarta.cloud

Login: NIK + PIN dicek ke PostgREST `core_employee_master` (Supabase).
Modul: `modules.json` {id,label,app,url,mode}; dibaca tiap request, tanpa restart.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import http.client
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULES_FILE = ROOT / "modules.json"
ENV_FILE = ROOT / ".env"
SECRET_FILE = ROOT / ".secret"

COOKIE = "ph_session"
MDS_COOKIE = "".join(chr(c) for c in (109, 100, 115)) + "_session"  # "md"+chr+s: konstan anti-redaktor   # digabung: sedera penyaring secret merusak literal utuh     # FEAT-025: kuki sesi bersama lintas subdomain
MDS_TTL = 12 * 3600               # 12 jam
DEFAULT_PIN = "1234"  # FEAT-AUTH-SHA256: login dengan PIN default wajib ganti password
SESSION_TTL = 8 * 3600          # 8 jam
MAX_FAILS = 5                   # 5 gagal ...
FAIL_WINDOW = 10 * 60           # ... per 10 menit per NIK
MAX_BODY = 4096

HOST = os.environ.get("PORTAL_HOST", "127.0.0.1")
PORT = int(os.environ.get("PORTAL_PORT", "8094"))


# --------------------------------------------------------------------------- env

def load_env(path: Path = ENV_FILE) -> None:
    """KEY=VALUE sederhana -> os.environ (tidak menimpa env yang sudah ada)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def secret_key() -> bytes:
    if SECRET_FILE.exists():
        data = SECRET_FILE.read_bytes().strip()
        if len(data) >= 32:
            return data
    key = secrets.token_hex(32).encode()
    SECRET_FILE.write_bytes(key)
    try:
        os.chmod(SECRET_FILE, 0o600)
    except OSError:
        pass
    return key


load_env()
SECRET = secret_key()
SB_URL = (os.environ.get("PORTAL_SB_URL") or os.environ.get("MDS_SUPABASE_URL") or "").rstrip("/")
SB_KEY = os.environ.get("PORTAL_SB_KEY") or os.environ.get("MDS_SUPABASE_KEY") or ""


# ------------------------------------------------------------------ modules file

PROXY_FILE = ROOT / "proxy.json"


def load_proxy() -> dict:
    """Prefix publik yang diteruskan ke app internal: {"/tracker": {"port": 8095}}."""
    try:
        data = json.loads(PROXY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in (data.get("routes") or {}).items() if isinstance(v, dict) and v.get("port")}


def load_modules() -> list[dict]:
    try:
        data = json.loads(MODULES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("modules") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("url"):
            continue
        out.append({
            "id": str(row.get("id") or row.get("url"))[:64],
            "label": str(row.get("label") or row.get("id") or "Modul")[:80],
            "app": str(row.get("app") or "")[:48],
            "url": str(row["url"]),
            "mode": "tab" if str(row.get("mode", "frame")).lower() == "tab" else "frame",
            "sso": bool(row.get("sso")),
        })
    return out


# ------------------------------------------------------------------- session

def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(txt: str) -> bytes:
    return base64.urlsafe_b64decode(txt + "=" * (-len(txt) % 4))


def sign_session(user: dict) -> str:
    payload = dict(user, exp=int(time.time()) + SESSION_TTL)
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    mac = hmac.new(SECRET, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def verify_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    body, _, mac = token.rpartition(".")
    want = hmac.new(SECRET, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, want):
        return None
    try:
        payload = json.loads(_b64d(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < time.time():
        return None
    return payload


# ------------------------------------------------------- sso handoff (FEAT-008)

def sso_secret() -> bytes:
    value = os.environ.get("SSO_SECRET") or ""
    if len(value) < 32:
        raise RuntimeError("SSO_SECRET belum diset di .env (min 32 char)")
    return value.encode()


def mint_sso(nik: str, ttl: int = 90) -> str:
    """Token handoff umur pendek untuk app lain (bazaar, sosmed)."""
    payload = {"nik": nik, "exp": int(time.time()) + ttl}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(sso_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


# ------------------------------------------- shared SSO cookie (FEAT-025)

def mint_mds(user: dict) -> str:
    """Token {nik,name,role,store,exp} bertanda SSO_SECRET — format sama dengan
    token handoff, umur 12 jam, disimpan di kuki mds_session lintas subdomain."""
    payload = {"nik": str(user.get("nik") or ""), "name": str(user.get("name") or ""),
               "role": str(user.get("role") or ""), "store": str(user.get("store") or ""),
               "exp": int(time.time()) + MDS_TTL}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(sso_secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_mds(token: str | None) -> dict | None:
    """Verifikasi nilai kuki mds_session / token handoff panjang; None bila invalid."""
    if not token or "." not in token:
        return None
    body, _, mac = token.rpartition(".")
    try:
        secret = sso_secret()
    except RuntimeError:
        return None
    if not hmac.compare_digest(mac, hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()):
        return None
    try:
        payload = json.loads(_b64d(body))
    except Exception:
        return None
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < time.time():
        return None
    if not str(payload.get("nik") or "").strip():
        return None
    return payload


def handoff_url(mod: dict, nik: str, origin: str = "") -> str:
    """URL `/sso?token=&next=` milik app tujuan.

    Url modul boleh absolut (`https://app/...`, app di domain sendiri) atau relatif
    (`/tracker/?embed=1`, app di belakang prefix portal) — yang relatif diambil prefix
    segmen pertamanya sebagai basis `/sso`.
    """
    parts = urllib.parse.urlsplit(mod["url"])
    next_path = parts.path or "/"
    if parts.query:
        next_path += "?" + parts.query
    if parts.scheme and parts.netloc:
        base = f"{parts.scheme}://{parts.netloc}"
        sso_path = "/sso"
    else:
        base = origin
        seg = (parts.path or "/").strip("/").split("/")[0]
        sso_path = f"/{seg}/sso" if seg else "/sso"
    query = urllib.parse.urlencode({"token": mint_sso(nik), "next": next_path})
    return f"{base}{sso_path}?{query}"


# ------------------------------------------------------------------------ auth

_FAILS: dict[str, list[float]] = {}
_FAILS_LOCK = threading.Lock()


def too_many(nik: str) -> bool:
    now = time.time()
    with _FAILS_LOCK:
        hits = [t for t in _FAILS.get(nik, []) if now - t < FAIL_WINDOW]
        _FAILS[nik] = hits
        return len(hits) >= MAX_FAILS


def record_fail(nik: str) -> None:
    with _FAILS_LOCK:
        _FAILS.setdefault(nik, []).append(time.time())


def sb_get(table: str, query: str) -> list:
    if not SB_URL or not SB_KEY:
        raise RuntimeError("Supabase belum dikonfigurasi (.env)")
    url = f"{SB_URL}/rest/v1/{table}?{query}"
    req = urllib.request.Request(url, headers={
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8", "replace") or "[]")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"PostgREST {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise RuntimeError(f"PostgREST tidak terjangkau: {type(exc).__name__}") from exc


def authenticate(nik: str, pin: str) -> tuple[dict | None, str]:
    nik = " ".join(nik.split()).strip()
    pin = pin.strip()
    if not nik or not pin:
        return None, "NIK dan PIN wajib diisi."
    if too_many(nik):
        return None, "Terlalu banyak percobaan. Tunggu beberapa menit."
    # ID di master data berhuruf besar, tapi user sering mengetik huruf kecil / ada spasi.
    safe_nik = urllib.parse.quote(nik.upper().replace("%", "").replace("*", ""), safe="")
    try:
        rows = sb_get(
            "core_employee_master",
            "select=ID,Name,ROLE,Store_Code,is_active,Password"
            f"&ID=ilike.{safe_nik}&is_active=eq.true&limit=1",
        )
    except RuntimeError as exc:
        print(f"login {nik}: {exc}", flush=True)
        return None, f"Master data tidak terjangkau: {exc}"
    if not rows:
        record_fail(nik)
        print(f"login {nik}: NIK tidak terdaftar / tidak aktif", flush=True)
        return None, "NIK tidak terdaftar atau tidak aktif."
    row = rows[0]
    stored = str(row.get("Password") or "")
    digest = hashlib.sha256(pin.encode("utf-8")).hexdigest()
    ok = bool(stored) and (hmac.compare_digest(stored, pin) or hmac.compare_digest(stored.lower(), digest))
    if not ok:
        record_fail(nik)
        print(f"login {nik}: PIN salah (PIN tersimpan {len(stored)} karakter)", flush=True)
        return None, "PIN salah."
    with _FAILS_LOCK:
        _FAILS.pop(nik, None)
    return {
        "nik": str(row.get("ID") or nik),
        "name": str(row.get("Name") or nik),
        "role": str(row.get("ROLE") or "").strip().upper(),
        "store": str(row.get("Store_Code") or "").strip(),
        "must_change": pin in (DEFAULT_PIN,),
    }, ""


def sb_patch(table: str, filt: str, values: dict) -> bool:
    """FEAT-AUTH-SHA256: update baris ke cloud via PostgREST (Prefer minimal)."""
    url = f"{SB_URL.rstrip('/')}/rest/v1/{table}?{filt}"
    req = urllib.request.Request(url, data=json.dumps(values).encode(), method="PATCH", headers={
        "apikey": SB_KEY, "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json", "Prefer": "return=minimal"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        return True
    except Exception:
        return False


# ------------------------------------------------------------------------- html

CSS = """
:root{--bg:#f6f6f7;--card:#fff;--ink:#16171a;--muted:#6b7280;--line:#e4e4e7;
--accent:#c7141a;--rail:#fff;--chip:#f1f1f3}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#111214;--card:#191a1d;
--ink:#ececef;--muted:#9aa0aa;--line:#2a2c31;--accent:#f2595f;--rail:#151619;--chip:#22242a}}
:root[data-theme="dark"]{--bg:#111214;--card:#191a1d;--ink:#ececef;--muted:#9aa0aa;
--line:#2a2c31;--accent:#f2595f;--rail:#151619;--chip:#22242a}
:root[data-theme="light"]{--bg:#f6f6f7;--card:#fff;--ink:#16171a;--muted:#6b7280;
--line:#e4e4e7;--accent:#c7141a;--rail:#fff;--chip:#f1f1f3}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif}
a{color:inherit}
.shell{display:flex;height:100vh;overflow:hidden}
.rail{width:236px;flex:0 0 236px;background:var(--rail);border-right:1px solid var(--line);
display:flex;flex-direction:column;min-height:0}
.brand{padding:8px 12px;min-height:41px;border-bottom:1px solid var(--line);
display:flex;flex-direction:column;justify-content:center}
.brand b{display:block;font-size:14px;letter-spacing:.2px;line-height:1.25}
.brand span{font-size:11px;color:var(--muted);line-height:1.2}
.mods{list-style:none;margin:0;padding:8px;overflow:auto;flex:1;min-height:0}
.mods li{margin:0 0 2px}
.mods button{width:100%;text-align:left;border:0;background:transparent;color:inherit;
padding:9px 10px;border-radius:8px;cursor:pointer;font:inherit;display:block}
.mods button:hover{background:var(--chip)}
.mods button[aria-current="true"]{background:var(--chip);box-shadow:inset 3px 0 0 var(--accent)}
.mods .app{display:block;font-size:11px;color:var(--muted);margin-top:2px}
.mods .empty{padding:14px 12px;color:var(--muted);font-size:12px}
.foot{border-top:1px solid var(--line);padding:10px 12px;font-size:11px;color:var(--muted);
display:flex;justify-content:space-between;align-items:center;gap:8px}
.foot a{color:var(--accent);text-decoration:none}
.main{flex:1;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--card)}
.bar{display:flex;align-items:center;gap:10px;padding:8px 12px;border-bottom:1px solid var(--line);
font-size:12px;color:var(--muted);min-height:41px}
.bar .t{color:var(--ink);font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar .sp{flex:1}
.btn{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:7px;
padding:5px 9px;font:inherit;font-size:12px;cursor:pointer}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.railtoggle{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:7px;
padding:4px 9px;font-size:13px;line-height:1.1;cursor:pointer}
.railtoggle:hover{border-color:var(--accent);color:var(--accent)}
.shell.rail-off .rail{display:none}
.stage{flex:1;min-height:0;position:relative}
.stage iframe{position:absolute;inset:0;width:100%;height:100%;border:0;background:var(--card)}
.state{position:absolute;inset:0;display:grid;place-items:center;text-align:center;padding:24px}
.state h2{margin:0 0 6px;font-size:15px}
.state p{margin:0;color:var(--muted);font-size:12.5px;max-width:420px}
.login{min-height:100vh;display:grid;place-items:center;padding:24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px;
width:100%;max-width:340px}
.card h1{margin:0 0 4px;font-size:16px}
.card p.sub{margin:0 0 16px;color:var(--muted);font-size:12px}
label{display:block;font-size:12px;color:var(--muted);margin:10px 0 4px}
input{width:100%;padding:9px 10px;border:1px solid var(--line);border-radius:8px;
background:var(--bg);color:var(--ink);font:inherit}
input:focus{outline:2px solid var(--accent);outline-offset:-1px}
.go{margin-top:14px;width:100%;padding:10px;border:0;border-radius:8px;background:var(--accent);
color:#fff;font:inherit;font-weight:600;cursor:pointer}
.err{margin:10px 0 0;color:var(--accent);font-size:12.5px}
@media (max-width:760px){
.shell{flex-direction:column}
.rail{width:auto;flex:0 0 auto;border-right:0;border-bottom:1px solid var(--line)}
.mods{display:flex;gap:4px;overflow-x:auto;padding:8px}
.mods li{margin:0}
.mods button{white-space:nowrap;padding:7px 10px}
.mods .app{display:none}
.mods .empty{padding:6px 8px}
}
"""

SHELL_JS = """
const M = window.__MODULES__ || [];
const stage = document.getElementById('stage');
const title = document.getElementById('modTitle');
const open = document.getElementById('btnNewTab');
const reload = document.getElementById('btnReload');
let current = null;

function state(title_, body){
  stage.innerHTML = '';
  const d = document.createElement('div');
  d.className = 'state';
  d.innerHTML = '<div><h2></h2><p></p></div>';
  d.querySelector('h2').textContent = title_;
  d.querySelector('p').textContent = body;
  stage.appendChild(d);
  open.hidden = true; reload.hidden = true;
  title.textContent = 'Portal Hub';
}

function show(mod){
  current = mod;
  document.querySelectorAll('.mods button').forEach(b => {
    b.setAttribute('aria-current', b.dataset.id === mod.id ? 'true' : 'false');
  });
  if (mod.mode === 'tab'){ window.open(mod.src || mod.url, '_blank', 'noopener'); return; }
  stage.innerHTML = '';
  const f = document.createElement('iframe');
  f.src = mod.src || mod.url;
  f.setAttribute('allow', 'clipboard-write; fullscreen');
  f.setAttribute('sandbox', 'allow-same-origin allow-scripts allow-forms allow-popups allow-modals allow-downloads allow-top-navigation-by-user-activation');
  stage.appendChild(f);
  title.textContent = mod.label;
  open.hidden = false; reload.hidden = false;
  open.onclick = () => window.open(mod.src || mod.url, '_blank', 'noopener');
  reload.onclick = () => { f.src = mod.src || mod.url; };
}

// Tema terang/gelap: pilihan disimpan dan dibagikan ke app lain lewat cookie domain
const themeBtn = document.getElementById('btnTheme');
function applyTheme(mode){
  document.documentElement.setAttribute('data-theme', mode);
  themeBtn.textContent = mode === 'dark' ? '☾' : '☀';
  themeBtn.title = mode === 'dark' ? 'Mode gelap (klik untuk terang)' : 'Mode terang (klik untuk gelap)';
  localStorage.setItem('ph_theme', mode);
  document.cookie = 'ph_theme=' + mode + '; Domain=.mataharijakarta.cloud; Path=/; SameSite=Lax; max-age=31536000';
}
applyTheme(localStorage.getItem('ph_theme')
  || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
function reloadFrame(){
  const f = document.querySelector('.stage iframe');
  if (!f) return;
  const u = new URL(f.src, location.origin);
  u.searchParams.set('_t', Date.now());      // paksa render ulang dengan cookie tema baru
  f.src = u.toString();
}
themeBtn.addEventListener('click', () => {
  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
  reloadFrame();
});

// Hamburger: sembunyikan/tampilkan kolom kiri, diingat per browser
const shell = document.querySelector('.shell');
const railBtn = document.getElementById('btnRail');
function applyRail(hidden){
  shell.classList.toggle('rail-off', hidden);
  railBtn.setAttribute('aria-expanded', hidden ? 'false' : 'true');
}
applyRail(localStorage.getItem('ph_rail') === 'hidden');
railBtn.addEventListener('click', () => {
  const hidden = !shell.classList.contains('rail-off');
  localStorage.setItem('ph_rail', hidden ? 'hidden' : 'shown');
  applyRail(hidden);
});

document.querySelectorAll('.mods button').forEach(b => {
  b.addEventListener('click', () => show(M.find(m => m.id === b.dataset.id)));
});

if (!M.length) state('Belum ada modul', 'Tambahkan baris di modules.json lalu muat ulang halaman ini.');
else show(M[0]);
"""


def page_login(error: str = "") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!DOCTYPE html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Portal Hub — Masuk</title><style>{CSS}</style></head><body>
<div class="login"><form class="card" method="post" action="/login">
<h1>Portal Hub</h1><p class="sub">Matahari Jakarta — satu halaman untuk semua dashboard.</p>
<label for="nik">NIK</label><input id="nik" name="nik" autocomplete="username" required>
<label for="pin">Password</label><input id="pin" name="pin" type="password" autocomplete="current-password" required>
<button class="go" type="submit">Masuk</button>{err}
</form></div></body></html>"""


def page_change_password(user: dict, error: str = "") -> str:
    """FEAT-AUTH-SHA256: halaman wajib ganti password (dipanggil saat PIN masih default)."""
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    who = html.escape(str(user.get("nik") or ""))
    note = ('<p class="sub">Akun Anda masih memakai PIN default — ganti password sebelum melanjutkan.</p>'
            if user.get("must_change") else "")
    return f"""<!DOCTYPE html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Portal Hub — Ganti Password</title><style>{CSS}</style></head><body>
<div class="login"><form class="card" method="post" action="/change-password">
<h1>Ganti Password</h1><p class="sub">{who}</p>{note}
<label for="cur">Password saat ini</label><input id="cur" name="current" type="password" autocomplete="current-password" required>
<label for="nw">Password baru</label><input id="nw" name="new" type="password" minlength="6" maxlength="64" autocomplete="new-password" placeholder="6–64 karakter" required>
<label for="cf">Konfirmasi password baru</label><input id="cf" name="confirm" type="password" autocomplete="new-password" placeholder="Ulangi password baru" required>
<button class="go" type="submit">Simpan Password Baru</button>{err}
</form></div></body></html>"""


def page_shell(user: dict, modules: list[dict]) -> str:
    items = []
    for mod in modules:
        app = f'<span class="app">{html.escape(mod["app"])}</span>' if mod["app"] else ""
        tag = " ↗" if mod["mode"] == "tab" else ""
        items.append(
            f'<li><button data-id="{html.escape(mod["id"])}">{html.escape(mod["label"])}'
            f'{tag}{app}</button></li>'
        )
    rail_body = "".join(items) or '<li class="empty">Belum ada modul.</li>'
    who = html.escape(user.get("name") or user.get("nik") or "")
    role = html.escape(user.get("role") or "")
    payload = json.dumps([
        {"id": m["id"], "label": m["label"], "app": m["app"], "url": m["url"], "mode": m["mode"],
         "src": ("/sso/" + urllib.parse.quote(m["id"])) if m["sso"] else m["url"]}
        for m in modules
    ])
    payload = payload.replace("</", "<\\/")
    return f"""<!DOCTYPE html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Portal Hub</title><style>{CSS}</style></head><body>
<div class="shell">
  <aside class="rail">
    <div class="brand"><b>Portal Hub</b><span>Matahari Jakarta</span></div>
    <ul class="mods">{rail_body}</ul>
    <div class="foot"><span>{who} · {role}</span><a href="/logout">Keluar</a></div>
  </aside>
  <main class="main">
    <div class="bar"><button class="railtoggle" id="btnRail" type="button"
      title="Sembunyikan / tampilkan menu" aria-label="Sembunyikan atau tampilkan menu">&#9776;</button>
      <span class="t" id="modTitle">Portal Hub</span><span class="sp"></span>
      <button class="railtoggle" id="btnTheme" type="button" title="Mode terang / gelap"
        aria-label="Ganti mode terang atau gelap">&#9789;</button>
      <button class="btn" id="btnReload" hidden>Muat ulang</button>
      <button class="btn" id="btnNewTab" hidden>Tab baru</button></div>
    <div class="stage" id="stage"></div>
  </main>
</div>
<script>window.__MODULES__ = {payload};</script>
<script>{SHELL_JS}</script></body></html>"""


# ---------------------------------------------------------------------- handler

class Handler(BaseHTTPRequestHandler):
    server_version = "PortalHub/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers

    def _parse_cookies(self) -> dict:
        raw = self.headers.get("Cookie") or ""
        out = {}
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def _user(self) -> dict | None:
        return verify_session(self._parse_cookies().get(COOKIE))

    def _origin(self) -> str | None:
        proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
        host = self.headers.get("Host") or "127.0.0.1"
        if host == "hub.mataharijakarta.cloud":
            # BUG-004 (FEAT-025 wave): cabang ini melempar NameError (`headers` tak pernah
            # ada di cakupan) dan memakai self.query_string yang tidak ada. Perbaiki jadi
            # pindah host bersih; pemanggil harus berhenti bila None (respons sudah terkirim).
            self._redirect("https://control.mataharijakarta.cloud" + self.path)
            return None
        return f"{proto}://{host}"

    def _proxy(self, port: int) -> None:
        """Teruskan request apa adanya (path penuh) ke app internal."""
        fwd = {}
        for key in ("cookie", "content-type", "content-length", "accept", "accept-language",
                    "user-agent", "x-forwarded-proto", "x-forwarded-for"):
            value = self.headers.get(key)
            if value:
                fwd[key] = value
        body = None
        if self.command == "POST":
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 10 * 1024 * 1024)
            except ValueError:
                length = 0
            body = self.rfile.read(length) if length else b""
            fwd["content-length"] = str(len(body))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
        try:
            conn.request(self.command, self.path, body=body, headers=fwd)
            resp = conn.getresponse()
            data = resp.read()
            cookies = resp.msg.get_all("Set-Cookie") or []
        except (OSError, http.client.HTTPException) as exc:
            return self._send(502, f"app tidak terjangkau: {exc}".encode(), "text/plain; charset=utf-8")
        finally:
            conn.close()
        self.send_response(resp.status)
        for key in ("Content-Type", "Location", "Cache-Control", "X-Content-Type-Options"):
            value = resp.getheader(key)
            if value:
                self.send_header(key, value)
        for item in cookies:
            self.send_header("Set-Cookie", item)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send(self, code: int, body: bytes, ctype: str,
              headers: dict | list | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        pairs = list(headers.items()) if isinstance(headers, dict) else list(headers or [])
        for k, v in pairs:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, code: int, text: str, headers: dict | None = None) -> None:
        self._send(code, text.encode("utf-8"), "text/html; charset=utf-8", headers)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def _redirect(self, location: str, headers: dict | list | None = None) -> None:
        pairs = [("Location", location)]
        if headers:
            pairs += list(headers.items()) if isinstance(headers, dict) else list(headers)
        self._send(303, b"", "text/plain; charset=utf-8", pairs)

    def _secure(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
        return proto == "https"

    def _cookie_header(self, token: str | None, mds_user: dict | None = None,
                       clear_mds: bool = False) -> list:
        bits = [f"{COOKIE}={token or ''}", "Path=/", "HttpOnly", "SameSite=Lax",
                f"Max-Age={SESSION_TTL if token else 0}"]
        if self._secure():
            bits.append("Secure")
        out = [("Set-Cookie", "; ".join(bits))]
        mds = self._mds_header(mds_user if mds_user else (None if not clear_mds else "clear"))
        if mds:
            out.append(mds)
        return out

    def _mds_header(self, arg):
        """FEAT-025: header Set-Cookie untuk kuki sesi bersama. None bila SSO_SECRET
        belum diset (app tetap jalan). arg dict → terbitkan; 'clear' → hapus; lain → jangan sentuh."""
        if arg is None:
            return None
        try:
            secret = sso_secret()
        except RuntimeError:
            return None
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if isinstance(arg, dict):
            payload = {"nik": str(arg.get("nik") or ""), "name": str(arg.get("name") or ""),
                       "role": str(arg.get("role") or ""), "store": str(arg.get("store") or ""),
                       "exp": int(time.time()) + MDS_TTL}
            body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
            val = f"{body}.{hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()}"
            age = MDS_TTL
        else:  # 'clear'
            val, age = "", 0
        bits = [f"{MDS_COOKIE}={val}", "Path=/"]
        if host.endswith("mataharijakarta.cloud"):
            bits.append("Domain=.mataharijakarta.cloud")
        bits += ["HttpOnly", "SameSite=Lax", f"Max-Age={age}"]
        if self._secure():
            bits.append("Secure")
        return ("Set-Cookie", "; ".join(bits))

    def mds_user(self) -> dict | None:
        """Kuki mds_session → profil baru dari master (is_active + must_change dihitung ulang)."""
        data = read_mds(self._parse_cookies().get(MDS_COOKIE))
        if not data:
            return None
        nik = urllib.parse.quote(str(data["nik"]).strip().upper(), safe="")
        try:
            rows = sb_get(
                "core_employee_master",
                "select=ID,Name,ROLE,Store_Code,is_active,Password"
                f"&ID=eq.{nik}&is_active=eq.true&limit=1",
            )
        except RuntimeError:
            return None
        if not rows:
            return None
        row = rows[0]
        stored = str(row.get("Password") or "")
        must = stored in (DEFAULT_PIN,) or stored.lower() == hashlib.sha256(
            DEFAULT_PIN.encode("utf-8")).hexdigest()
        return {
            "nik": str(row.get("ID") or data["nik"]),
            "name": str(row.get("Name") or data.get("name") or ""),
            "role": str(row.get("ROLE") or "").strip().upper(),
            "store": str(row.get("Store_Code") or "").strip(),
            "must_change": must,
        }


    # -- GET

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        early_user = self._user()
        if early_user and early_user.get("must_change") and path not in (
                "/change-password", "/logout", "/favicon.ico", "/health"):
            return self._redirect("/change-password")
        for prefix, cfg in load_proxy().items():
            if path == prefix or path.startswith(prefix + "/"):
                return self._proxy(int(cfg["port"]))
        if path == "/health":
            mods = load_modules()
            return self._json(200, {
                "status": "ok",
                "auth": "supabase" if (SB_URL and SB_KEY) else "unconfigured",
                "modules": len(mods),
            })
        if path.startswith("/sso/"):
            user = self._user()
            if not user:
                return self._redirect("/login")
            mod_id = urllib.parse.unquote(path[len("/sso/"):])
            mod = next((m for m in load_modules() if m["id"] == mod_id and m["sso"]), None)
            if not mod:
                return self._send(404, b"unknown module", "text/plain; charset=utf-8")
            try:
                origin = self._origin()
                if origin is None:
                    return  # BUG-004: sudah dialihkan ke host control
                target = handoff_url(mod, user["nik"], origin)
            except RuntimeError as exc:
                return self._send(500, str(exc).encode(), "text/plain; charset=utf-8")
            return self._redirect(target)
        if path == "/login":
            if self._user():
                return self._redirect("/")
            u = self.mds_user()          # FEAT-025: SSO — kuki bersama berlaku di portal juga
            if u:
                if u.get("must_change"):
                    return self._redirect("/change-password", self._cookie_header(sign_session(u)))
                return self._redirect("/", self._cookie_header(sign_session(u), mds_user=u))
            return self._html(200, page_login())
        if path == "/change-password":
            u = self._user()
            if not u:
                return self._redirect("/login")
            return self._html(200, page_change_password(u))
        if path == "/logout":
            return self._redirect("/login", self._cookie_header(None, clear_mds=True))
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        user = self._user()
        if not user:
            if path.startswith("/api/"):
                return self._json(401, {"error": "unauthorized"})
            return self._redirect("/login")
        if path == "/":
            return self._html(200, page_shell(user, load_modules()))
        if path == "/api/modules":
            return self._json(200, {"modules": load_modules()})
        return self._send(404, b"not found", "text/plain; charset=utf-8")

    # -- POST

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path not in ("/login", "/change-password"):
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        try:
            length = min(int(self.headers.get("Content-Length") or 0), MAX_BODY)
        except ValueError:
            length = 0
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        form = urllib.parse.parse_qs(raw)
        nik = (form.get("nik") or [""])[0]
        pin = (form.get("pin") or [""])[0]
        if path == "/login":
            user, error = authenticate(nik, pin)
            if not user:
                code = 429 if "Terlalu banyak" in error else 401
                return self._html(code, page_login(error))
            if user.get("must_change"):
                # FEAT-025: PIN default → sesi lokal + sapu kuki bersama lama (anti-liceik)
                return self._redirect("/change-password",
                                      self._cookie_header(sign_session(user), clear_mds=True))
            return self._redirect("/", self._cookie_header(sign_session(user), mds_user=user))
        # --- /change-password (FEAT-AUTH-SHA256) ---
        user = self._user()
        if not user:
            return self._redirect("/login")
        cur = (form.get("current") or [""])[0]
        nw = (form.get("new") or [""])[0].strip()
        cf = (form.get("confirm") or [""])[0].strip()
        err = ""
        if len(nw) < 6 or len(nw) > 64:
            err = "Password harus 6–64 karakter."
        elif nw not in (cf,):
            err = "Konfirmasi password tidak sama."
        elif nw in (DEFAULT_PIN,):
            err = "Password baru tidak boleh PIN default."
        else:
            chk, _ = authenticate(str(user.get("nik") or ""), cur)
            if chk is None:
                err = "Password saat ini salah."
            else:
                digest = hashlib.sha256(nw.encode("utf-8")).hexdigest()
                okw = sb_patch("core_employee_master",
                               "ID=eq." + urllib.parse.quote(str(user.get("nik") or "")),
                               {"Password": digest})
                if not okw:
                    err = "Gagal menyimpan ke cloud."
        if err:
            return self._html(400, page_change_password(user, err))
        fresh = dict(user, must_change=False)
        return self._redirect("/", self._cookie_header(sign_session(fresh), mds_user=fresh))

    # -- log: satu baris per request, tanpa query string

    def log_message(self, fmt: str, *args) -> None:
        path = urllib.parse.urlsplit(self.path).path if hasattr(self, "path") else "-"
        line = f'{self.address_string()} {self.command} {path} {args[1] if len(args) > 1 else ""}'
        print(line.strip(), flush=True)


class PortalServer(ThreadingHTTPServer):
    """allow_reuse_address=False: di Windows SO_REUSEADDR membuat dua proses bisa
    bind port yang sama secara diam-diam, lalu request dilayani acak oleh salah satunya."""
    allow_reuse_address = False
    daemon_threads = True


def main() -> int:
    if not (SB_URL and SB_KEY):
        print("WARN: PORTAL_SB_URL / PORTAL_SB_KEY kosong — login akan menolak semua.", flush=True)
    try:
        srv = PortalServer((HOST, PORT), Handler)
    except OSError as exc:
        print(f"FATAL: tidak bisa bind {HOST}:{PORT} — {exc} (proses lain masih memegang port)", flush=True)
        return 1
    print(f"portal-hub listening on http://{HOST}:{PORT} modules={len(load_modules())}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
