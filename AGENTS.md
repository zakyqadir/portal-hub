# AGENTS.md — portal-hub

Aturan kerja repo ini mengikuti `~/.hermes/SOUL.md` (approval gate: tidak ada kode tanpa persetujuan user,
setiap pekerjaan dicatat di `BACKLOG.md` lebih dulu).

- Bahasa UI: Indonesia. Kode/komentar: Inggris seadanya.
- Tanpa dependency eksternal: **stdlib Python 3.12 saja**. Jangan tambah pip package untuk fitur UI.
- Modul dashboard **tidak** di-hardcode: semua di `modules.json` (dibaca tiap request, tanpa restart).
- Jangan pernah menulis kredensial ke dalam repo. `.env` dan `.secret` gitignored.
- Port 8094 dipegang `D:\Services\_launch\watch2.py` lewat `services.json`; jangan jalankan
  `python app.py` manual berdampingan dengan service (bentrok bind).
- Log: `D:\Services\logs\portal-hub.log`. Restart resmi: `python D:/Services/_launch/manifest.py restart portal-hub`.
