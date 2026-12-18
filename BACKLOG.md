# BACKLOG — portal-hub

Satu portal (`control.mataharijakarta.cloud`) untuk membuka 8 modul dashboard tanpa pindah tab.
Login = NIK + PIN `core_employee_master` (Supabase). Modul dibaca dari `modules.json`, diisi bertahap.

Format baris `modules.json`:

```json
{ "id": "snt_ledger", "label": "Transaction & Conversion Ledger",
  "app": "Shop and Talk", "url": "https://script.google.com/macros/s/AKfy…/exec?view=ledger",
  "mode": "frame" }
```

`mode`: `frame` (iframe di dalam portal) atau `tab` (buka tab baru).

| ID | Judul | Status | Catatan |
|---|---|---|---|
| **FEAT-001** | Portal shell: login NIK+PIN, rail modul, iframe lazy, deploy 8094 + tunnel (tanpa Caddy) | ✅ Done (6 Des 2026) | modul kosong dulu, `modules.json` masih `[]` |
| **FEAT-002** | Modul Shop and Talk (Ledger + Target Productivity) | 🔵 Backlog | `AKfycbw5XVR1…` @196, 200 anonim, ada `switchView()` → butuh param `view` di `Main.gs` |
| **FEAT-003** | Modul Action Tracker (Store Action Item + Remediation SLA) | 🔵 Backlog | `AKfycbxmCaTL…` 200 anonim, ada `switchTab()` → butuh param `view` |
| **FEAT-004** | Modul Bazaar Calendar (Kalender Bazaar) | ✅ Done (6 Des 2026) | portal → `https://bazaar.mataharijakarta.cloud/planner` (`mode: frame`); login bazaar tetap sendiri di dalam iframe |
| **FEAT-005** | Modul Sosmed Tracker (Weekly Matrix + Performance Summary) | 🔵 Backlog | lokal `:8000`, tab client-side → butuh `?page=` di `web_app.py` |
| **FEAT-006** | Modul Location Tracker (Operations Dashboard) | 🔵 Backlog | URL deployment belum ditemukan (`AKfycbyb_Z-Ky…` = Patrol Scanner); sementara `mode: tab` |
| **FEAT-007** | RBAC per modul dari `core_role_access` | 🔵 Backlog | v1: semua modul tampil untuk user yang login |
| **REV-001** | SSO ke app di dalam portal | 🔵 Backlog | v1: tiap app tetap login sendiri (sosmed, bazaar, GAS) |
| **BUG-001** | `manifest.py restart` cuma *start*: proses lama tetap pegang port, jadi kode baru tidak pernah live | ✅ Fixed (6 Des 2026) | `stop_port()` kill semua listener dulu; `no_kill` dihormati |
| **BUG-002** | Dua proses bisa LISTEN di port yang sama → request dilayani acak oleh kode lama/baru | ✅ Fixed (6 Des 2026) | `PortalServer.allow_reuse_address = False` + gagal keras kalau bind ditolak |
| **REV-002** | Pesan login dibedakan ("NIK tidak terdaftar atau tidak aktif" vs "PIN salah") + NIK dicari `ilike` (huruf kecil & spasi tetap ketemu) | ✅ Done (6 Des 2026) | alasan: user tidak bisa tahu mana yang salah |
| **BUG-003** | bazaar-calendar: `GET /calendar` **404** — `app/calendar_view.py` ada di HEAD tapi router-nya tidak pernah `include_router` di `app/main.py`, dan tidak ada di nav | 🔵 Backlog (temuan 6 Des 2026) | FEAT-024 "Kalender Bazaar" praktis mati; modul portal sementara diarahkan ke `/planner` |
| **FEAT-008** | **SSO fase 1**: portal jadi issuer token handoff (`SSO_SECRET`, umur 90 dtk) → `GET /sso/<module_id>` di portal 303 ke app `/sso?token=&next=`; app menukar token jadi sesinya sendiri | ✅ Done (6 Des 2026) | bazaar (`bz_session`) + sosmed (`smt_session`) sudah tanpa layar login; logout = portal saja (sesi app expired 8 jam) |
| **FEAT-009** | **Embed mode**: app menyembunyikan header/nav-nya saat `?embed=1`, portal yang pegang navigasi. Bazaar: `body.embed header{display:none}`. Sosmed: `html.embed header` + tab bar `.ph-embed-hide` + `?page=` untuk buka tab tertentu | ✅ Done (6 Des 2026) | modul jadi 3: Kalender Bazaar, Weekly Matrix, Performance Summary; akses langsung tanpa `embed` tetap utuh |
| **FEAT-010** | Modul **Operations Dashboard** | ✅ Done (6 Des 2026) | sudah pindah ke app sendiri, sekarang di **`/tracker/`** (bukan subdomain lagi) |
| **FEAT-011** | **Path proxy**: portal meneruskan `/tracker/*` → `127.0.0.1:8095` dan `/checklist/*` → `127.0.0.1:8096` (path diteruskan apa adanya, app tahu `APP_BASE`), cookie & 303 ikut diteruskan; `handoff_url` mendukung url modul relatif | ✅ Done (7 Des 2026) | registry di `proxy.json`; app child wajib punya `APP_BASE` |
| **FEAT-012** | Modul **Store Checklist Dashboard** → `/checklist/?embed=1` | ✅ Done (7 Des 2026) | app baru `checklist-dashboard` (port 8096), read-only, angka = SQL (1531 walkthrough, 99% rata-rata skor, 2352 defect) |
| **FEAT-013** | **Hamburger rail**: tombol ☰ di bar atas menyembunyikan/menampilkan kolom kiri (`.shell.rail-off .rail{display:none}`), pilihan diingat di `localStorage['ph_rail']`, `aria-expanded` ikut disetel | ✅ Done (7 Des 2026) | kolom kiri 236px → konten melebar penuh; state bertahan setelah reload |
| **FEAT-014** | **Toggle tema terang/gelap** di bar atas (ikon ☾/☀), pilihan disimpan di `localStorage['ph_theme']` dan dibagikan ke semua app lewat cookie `ph_theme` (`Domain=.mataharijakarta.cloud`) | ✅ Done (7 Des 2026) | bazaar `body.embed.theme-*`, sosmed `EMBED_DARK/EMBED_LIGHT`, tracker & checklist `data-theme` di `<html>` |

## Verifikasi FEAT-001 (6 Des 2026)

Uji fungsional (stub PostgREST, tanpa menyentuh data produksi) — 14/14 PASS:
`~/.hermes/cache/scratch/portal_auth_test.py` → health 200, form punya NIK+PIN, PIN salah 401,
PIN benar 303 + cookie HttpOnly/SameSite=Lax, shell 200 dengan nama user, rail memuat 2 modul,
modul `mode: tab` ditandai ↗, iframe lazy (tidak ada `src` di HTML awal), `GET /api/modules` 200,
logout 303 + `Max-Age=0`, tanpa sesi → 303 `/login`.

Produksi:
- `GET /health` → `{"status":"ok","auth":"supabase","modules":0}`
- `POST /login` NIK 000000 → 401 (PostgREST terjangkau, kredensial ditolak); 5× gagal → 429 lockout
- `GET /api/modules` tanpa sesi → **401 JSON** (bug awal: ikut 303, sudah diperbaiki)
- Publik `https://control.mataharijakarta.cloud/login` → 200, `/` → 303 `/login`
- Service dimatikan → watch2 menghidupkan sendiri (`LAUNCH portal-hub pid=…` di `watchdog.log`)

Jebakan yang kena: `manifest.py restart retail-tunnel` **tidak** mematikan proses cloudflared lama
(metrics 20244 masih dipegang) → ingress baru tidak pernah dipakai dan hub 404. Urutan benar:
kill PID cloudflared pemakai `retaildashboard.yml` dulu, baru `manifest.py restart retail-tunnel`.

Login nyata belum diuji dengan PIN user (tidak boleh diketik lewat chat) — user mengetes sendiri.

## BUG-001 / BUG-002 (6 Des 2026) — "tidak bisa login" akarnya dua

1. **`manifest.py restart NAME` hanya `spawn`, tidak pernah mematikan proses lama.** Proses baru gagal
   bind dan mati diam-diam (stderr-nya cuma ke log), jadi kode lama tetap melayani. Sekarang
   `restart()` memanggil `stop_port(port)` (kill **semua** listener, hormati `no_kill`) sebelum spawn,
   dan balas `error=port … masih dipegang` kalau gagal.
2. **Dua proses bisa LISTEN di port yang sama di Windows** (SO_REUSEADDR dari `http.server`):
   terbukti `netstat` menampilkan pid 21700 **dan** 23616 di `127.0.0.1:8094` sekaligus, dan request
   dilayani acak oleh salah satunya. `PortalServer.allow_reuse_address = False` + `try/except OSError`
   → proses kedua sekarang mati keras dengan `FATAL: tidak bisa bind …`.

Konsekuensi: pesan error lama ("NIK atau PIN salah") bisa berasal dari kode sebelum patch.
Sekarang pesan dibedakan: `NIK tidak terdaftar atau tidak aktif.` vs `PIN salah.`, dan NIK dicari
`ID=ilike.<NIK-uppercase>` supaya huruf kecil / spasi ikut ketemu. Bukti: `POST /login`
`nik=m223247&pin=0000` → "PIN salah." (NIK dikenali), `nik=000000` → "NIK tidak terdaftar".

Data master (dicek via SQL, password tidak dicetak): **M223247 = Zaky Abdul Qadir, ROLE RM,
Store_Code 302, is_active true, `Password` 4 karakter plaintext**.

## FEAT-004 — modul Bazaar masuk portal (6 Des 2026) — LIVE

- `modules.json` sekarang 1 baris: `bz_calendar` → `https://bazaar.mataharijakarta.cloud/planner`,
  `mode: frame`. Dibaca tanpa restart (`/health` → `"modules": 1`).
- Bukti render: iframe benar-benar memuat bazaar — di dalam portal muncul nav Bazaar (Planner,
  Daily sales, Dashboard, Locations) + form Sign in bazaar. Screenshot `Documents/portal-hub-bazaar.png`.
  Frame tree CDP tidak menampilkan child frame untuk iframe sandbox, jadi verifikasi pakai screenshot.
- **Login bazaar tetap terpisah**: `/planner` tanpa cookie bazaar → 303 `/login?next=/planner`, jadi
  user sign in sekali di dalam iframe (cookie `bz_session` same-site, aman di dalam frame).
- **Temuan (belum diperbaiki, BUG-003)**: `GET /calendar` **404** di produksi — `app/calendar_view.py`
  (FEAT-024 "Kalender Bazaar") ada di HEAD `00d788f` tapi `include_router(calendar_view.router)` tidak
  pernah ditambahkan di `app/main.py`, dan link-nya tidak ada di nav (`base.html`). Jadi halaman
  kalender bulanan/mingguan/harian itu praktis mati; yang dipakai sehari-hari adalah `/planner`.
  Perbaikan = 1 baris include + 1 link nav di repo bazaar-calendar (belum disetujui).

## Verifikasi FEAT-008 — SSO fase 1 (6 Des 2026)

Uji token nyata (`~/.hermes/cache/scratch/sso_test.py`), profil dibangun app masing-masing dari
`core_employee_master` (NIK M223247), bukan dari klaim portal — 19/19 cek lokal PASS:

- bazaar `GET /sso?token=<valid>&next=/planner` → **303 `/planner`** + `Set-Cookie bz_session`;
  `GET /planner` dengan cookie itu → **200** ("Bazaar planner").
- sosmed `GET /sso?token=<valid>` → **303** + `smt_session`; `GET /` dengan cookie → **200** (SPA, akun 12 toko).
- token ngawur / kedaluwarsa / secret salah → **303 `/login`** di kedua app.
- portal `GET /sso/bz_calendar` tanpa sesi → 303 `/login`; dengan sesi → 303 ke
  `https://bazaar.mataharijakarta.cloud/sso?token=…&next=%2Fplanner`; `smt_weekly` → ke host sosmed.
- E2E browser lewat `https://control.mataharijakarta.cloud` (cookie `ph_session` uji): klik rail
  **Kalender Bazaar** → `bz_session` terbentuk, iframe menampilkan planner; klik **Social Media Tracker**
  → `smt_session` terbentuk, iframe menampilkan SPA. Tidak ada layar login.
  Screenshot: `Documents/portal-hub-sso-bazaar.png`, `portal-hub-sso-sosmed.png`.

Jebakan yang kena:

1. **Padding base64**. Portal membuang `=` di body token; `read_sso` di app wajib
   `urlsafe_b64decode(body + "=" * (-len(body) % 4))`. Tanpa itu semua token valid ditolak (gejala:
   selalu 303 `/login` padahal token benar).
2. **Third-party cookie**. Uji lewat `http://127.0.0.1:8094` GAGAL (cookie app tidak tersimpan, Chrome
   memblokir cookie pihak ketiga). Harus lewat `https://control.mataharijakarta.cloud` — beda origin tapi
   **satu site** (`*.mataharijakarta.cloud`), itu kondisi pemakaian nyata.
3. **Cloudflare 1010** memblokir `urllib`/curl tanpa User-Agent browser di domain publik — error 403 itu
   bukan dari app. Uji publik pakai browser, bukan curl.
4. `taskkill /F` kadang ditolak walau proses milik user sendiri (bazaar pid 6616); `Stop-Process -Force`
   berhasil. `manifest.py stop_port()` sekarang punya fallback itu.

## Verifikasi FEAT-009 — embed mode (6 Des 2026)

- bazaar `GET /planner?embed=1` (dengan `bz_session`) → 200, body `class="embed"`, CSS
  `body.embed header{display:none}` ada; tanpa `embed` header tetap tampil.
- sosmed `GET /?embed=1&page=weekly` → 200, `<html class="dark embed">`, style `html.embed header`
  terpasang, tab bar diberi `ph-embed-hide`, dan inisialisasi `tab('weekly')` +
  `localStorage.activeTrackerTab='weekly'` (supaya `window.onload` tidak mengembalikan tab lama).
  `page=summary` → `tab('summary')`. Tanpa `embed` halaman utuh seperti biasa.
- E2E browser lewat `control.mataharijakarta.cloud`: Kalender Bazaar tampil **tanpa** nav Planner/Daily
  sales/Dashboard/Locations dan tanpa nama user; Weekly Matrix & Performance Summary tampil **tanpa**
  header sosmed dan tanpa tab bar, tab yang benar aktif. Screenshot:
  `Documents/portal-embed-bazaar.png`, `portal-embed-weekly.png`, `portal-embed-summary.png`.
- Catatan: chrome hanya disembunyikan (CSS), bukan diblokir — URL halaman lain tetap hidup kalau
  dibuka langsung; pembatasan keras tetap urusan RBAC `core_role_access` per app.





| **FEAT-025** | **SSO fase 2 — kuki sesi bersama** `mds_session` (Domain=.mataharijakarta.cloud, 12 jam, HMAC `SSO_SECRET`): login/ganti-password sukses menerbitkannya dari portal; membuka portal dengan kuki itu = auto-login (bootstrap di /login, is_active + must_change dihitung ulang dari master); logout menyapu kuki lintas subdomain. Sekalian BUG-004: cabang `hub.mataharijakarta.cloud` di `_origin` melempar NameError (`headers` tak terdefinisi) — kini redirect bersih ke control. | ✅ Done (18 Des 2026) | uji lokal 8199 15/15 (`scratch/mds_portal_test2.py`); format token sama dengan handoff FEAT-008 sehingga app tujuan cukup menambah bootstrap — tidak perlu parser baru |
