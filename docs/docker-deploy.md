# Docker Compose Deployment Guide

Mediagent runs as a single-process FastAPI WebUI + background worker container with SQLite state in `/data` and managed media in `/library`.

## Quick Start

1. Copy the environment template and configure security settings:
   ```bash
   cp .env.example .env
   ```
   Set the paths **inside** the container in the copied file so dependent
   variables expand consistently. Use the separate `*_HOST_DIR` variables
   to select writable host directories.

   ```dotenv
   MEDIAGENT_DATA_DIR=/data
   MEDIAGENT_LIBRARY_DIR=/library
   MEDIAGENT_DB_PATH=/data/mediagent.sqlite3
   MEDIAGENT_DATA_HOST_DIR=./data
   MEDIAGENT_LIBRARY_HOST_DIR=./library
   ```

   Set a strong `MEDIAGENT_API_TOKEN` in `.env` before exposing the service beyond localhost:
   ```dotenv
   MEDIAGENT_API_TOKEN=replace-with-random-token
   MEDIAGENT_BIND_HOST=127.0.0.1
   ```
   For Tailnet-only access, set `MEDIAGENT_BIND_HOST` to your Tailscale IP (for example `100.x.x.x`). The container binds `127.0.0.1` on the host by default.
2. Start the service:
   ```bash
   docker compose up -d
   ```
3. Open `http://<bind-host>:8080` in your browser, enter `MEDIAGENT_API_TOKEN` if configured, and choose **快速設定** to check storage and select sources.

## Security Notes

- When `MEDIAGENT_API_TOKEN` is set, all `/api/*` routes (except `/api/health` and `/api/auth/session`) require either a valid `HttpOnly; SameSite=Strict` session cookie, `Authorization: Bearer <token>`, or `X-API-Key: <token>`.
- `POST /api/jobs` accepts public HTTPS URLs and recognized legacy comic links without embedded credentials and rejects disabled providers with HTTP `409`.
- Unauthenticated `GET /api/health` omits absolute filesystem paths when token auth is enabled.

## Immich External Library Integration

Mount the same host directory (`MEDIAGENT_LIBRARY_HOST_DIR`) into Immich as a read-only External Library. Mediagent owns downloads, deduplication, and explicit tombstone-backed deletion; Immich provides fast photo/video browsing.

## Health Check & Operations

- Health endpoint: `GET http://127.0.0.1:8080/api/health`
- Database backup: stop all writers and copy the entire data directory, including WAL files, or use SQLite online backup.
- Upgrade: pull latest code and run `docker compose up -d --build`.
