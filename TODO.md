# Mediagent TODO

## Features

- [x] Short English names for new files, with optional offline visual naming, a verified local model pack and a cancellable SQLite queue.
- [x] Work-scoped preview navigation, resumable item grids and inline managed-file renaming with shared-file impact checks.
- [x] V2 media workspace with separate work and item favorites, live search, loaded-card selection, queue results, batch restore, mobile previews and a privacy screen.
- [x] Upgrade V1 libraries to schema 20 with a read-only preflight, a verified copy, resumable mappings and guarded historical groups.
- [x] Manage shared files with revision-checked work and member operations, preview, undo, crash recovery and retention-aware purge.
- [x] Bound gallery memory with two cursor batches, incremental SQLite cards, mobile data saver and configurable decoder and thumbnail limits.
- [x] SQLite-validated library pages, bounded thumbnail processing, compact HTTP job history and revocable browser sessions.
- [x] Single-process server, optional token authentication, SQLite-backed jobs, provider settings and target subscriptions.

- [x] Exact X/Twitter post URLs in `add`, with public/self-hosted FxEmbed v2 modes, NSFW support, session-authorized protected posts in self-hosted mode, and managed Asset download, deduplication, and provenance; no paid X Developer API.

- [x] Phase 2 Stage 0: consistent operational logging and CLI result semantics
- [x] Phase 2 Stage 1: stable Asset identity and migration foundation
- [x] Phase 2 Stage 2: universal add for URLs and local media
- [x] Phase 2 Stage 3: Asset removal, restore, retention purge, and permanent content tombstones
- [x] Phase 2 Stage 4: Asset tags and library search
- [x] Phase 2 Stage 5: unified add orchestration and durable metadata-only AI tagging
- [x] OpenAI-compatible Agent Core LLM provider
- [x] Instagram multi-session fallback for authenticated exact links
- [x] Unified Telegram inbox intake for links, direct uploads, and forwarded media
- [x] Pornhub exact-video support through a dedicated yt-dlp-backed adapter

## Bugs

- [x] Interrupted transfers and repeated provider cursors could be recorded as complete.
- [x] Retried jobs and subscriptions could receive stale results. A constant queue could starve subscriptions.
- [x] File moves could outlive failed database writes, and deduplication could reuse changed files.
- [x] The library hid alternate sources and showed storage hashes instead of original local filenames.

- [x] Consistent `.env` loading across CLI subcommands, including `library`, `tools`, `link`, and `experimental`, preserving `MEDIAGENT_ENV_FILE` and environment precedence.
- [x] Close SQLite connections explicitly after transactions; running the offline suite on Python 3.13 emits `ResourceWarning: unclosed database` from connections returned by `core.db.connect`.
