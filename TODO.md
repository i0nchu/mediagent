# Mediagent TODO

## Security & Configuration

- [x] Optional `MEDIAGENT_API_TOKEN` auth (Bearer, `X-API-Key`, `HttpOnly; SameSite=Strict` session cookie), CSRF origin checks, security headers, and health path redaction
- [x] Enforce HTTP(S)-only URL submission (no embedded credentials, no local paths) on `POST /api/jobs` and atomic pre-validation
- [x] Align `core/providers.py` env var checks and aliases with actual platform auth modules and `.env.example`
- [x] Enforce provider `is_enabled` guard in `POST /api/jobs` and background worker intake
- [x] Sync package version (`0.3.0`), `README.md`, `docs/docker-deploy.md`, Docker bind default (`127.0.0.1`), CI `uv` pin (`0.13.12`), and Python 3.13 matrix

## Server Stability & Scalability

- [ ] Enable SQLite WAL + `synchronous=NORMAL` in `core/db.py`
- [ ] Move `subscription.run` outside worker `_writer_lock`, prevent subscription starvation, fix worker exception classification, and add bounded shutdown timeout
- [ ] Move `assets.backfill()` out of `GET /api/assets` read path
- [ ] Atomic thumbnail writes, Range non-numeric error handling (416), and thumbnail cache GC
- [ ] DB-side filtering/sorting/pagination preserving multi-file expansion and per-entry lifecycle semantics

## Platform & Architecture Backlog

- [ ] Deprecate Telegram Inbox and hide/internalize CLI behind WebUI-first workflows
- [ ] Complete subscription executors (fix `instagram:account` adapter; add Pixiv/X/nHentai)
- [ ] Instagram `/stories/` link support
- [ ] Reddit split video/audio muxing support
- [ ] Split oversized modules (`telegram_tools.py`, `core/links.py`, `server/webui.py`)

## Completed Foundation

- [x] WebUI visual asset management, thumbnail cache, filters, lightbox, multi-file expansion, and per-entry remove/restore/batch governance
- [x] Unified intake policy, modular providers, target subscriptions, background worker, and Docker Compose deployment
- [x] Exact X/Twitter post URLs (FxEmbed v2 public/self-hosted), Pornhub yt-dlp adapter (16 GiB default), Instagram multi-session fallback, JMComic incremental Favorites
- [x] Consistent `.env` loading and automatic SQLite connection closing
