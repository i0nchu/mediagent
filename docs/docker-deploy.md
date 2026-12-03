# Docker Compose Deployment Guide

Mediagent runs as a single-process FastAPI WebUI + background worker container with SQLite state in `/data` and managed media in `/library`.

## Quick Start (3 Steps)

1. Copy the environment template (optional — sensible defaults work out of the box):
   ```bash
   cp .env.example .env
   ```
2. Start the service:
   ```bash
   docker compose up -d
   ```
3. Open `http://localhost:8080` in your browser and complete the **First-Run Setup Wizard**.

## Immich External Library Integration

Mount the same host directory (`MEDIAGENT_LIBRARY_HOST_DIR`) into Immich as a read-only External Library. Mediagent owns downloads, deduplication, and explicit tombstone-backed deletion; Immich provides fast photo/video browsing.

## Health Check & Operations

- Health endpoint: `GET http://localhost:8080/api/health`
- Database backup: copy `./data/mediagent.sqlite3` while the container is stopped or via SQLite online backup.
- Upgrade: pull latest code and run `docker compose up -d --build`.
