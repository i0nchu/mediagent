# Mediagent V2

Mediagent is a Python 3.12+ media collector with a CLI and an optional
single-process FastAPI WebUI and background worker. It resolves, downloads, packages, deduplicates, manages target
subscriptions, and tracks media with explicit tombstone-backed removal. External
viewers such as Immich remain separate read-only consumers.

## Start with the library

For Docker Compose, follow the [deployment guide](docs/docker-deploy.md).
For a local installation, install [uv](https://docs.astral.sh/uv/) and run

```bash
git clone https://github.com/i0nchu/mediagent.git
cd mediagent
uv sync --locked --extra server --extra video
uv run --locked --extra server --extra video mediagent serve --host 127.0.0.1 --port 8080
```

Open [the library](http://127.0.0.1:8080). The service defaults to `./data`
and `./library` when paths are unset. To customize it, copy `.env.example` to
`.env` and replace the example paths **before** starting. Keep the service
on loopback unless you set `MEDIAGENT_API_TOKEN` and provide a secure connection.
Use a single server process per database.

- **新增下載** accepts up to 100 public media or post URLs, one per line.
  The counter excludes blank lines and duplicates. Correct invalid entries
  in place without losing the rest of the list.
  Use **下載佇列** to retry a failed job or open the collected files.
  Cancelling prevents retries and late job updates. A transfer already in
  progress may still finish writing media.
- **媒體庫** searches names, authors and tags as you type. Use `/` or
  `Ctrl/Cmd + K` to focus search and `N` to add a download. Use **篩選**
  to change the source and sort order. **展映** highlights the first item
  in a collection. The toolbar also offers uniform grid, compact and list
  views. The desktop sidebar starts compact. Use the sidebar icon to
  expand it. The browser remembers this layout choice.
  On phones, tap the magnifier to search and find the layouts under **篩選**.
  In sort, source and subscription menus, use the arrow keys to highlight
  an option, Enter to apply it, or Escape to close without changing the value.
  Switch between **作品** for posts and **項目** for individual results.
- Open a work and click the left or right third of a photo, swipe, or press
  Left/Right to browse **within that work**. Click the center to zoom.
  With a mouse, hovering over a side shows a chevron only when another
  item is available in that direction. Zooming hides both hints.
  Use the skip icons beside the work counter to switch works. The grid icon
  opens all items. Use **回到預覽** to resume. The tab remembers up to
  32 positions in memory until reload or logout. Single items and comic
  chapters have no internal navigation. Opening an item from a results
  list follows that list instead. The strip reuses thumbnails without
  fetching adjacent originals. Press `Z` to zoom and `F` to toggle **收藏**.
  In **檔案資訊與操作**, choose **整件作品** to manage the whole post.
  Add a tag with **+** or Enter. A work's tags apply to its items. A favorite item does not favorite its siblings.
- To rename a managed file, click its name in the info panel, type the new
  name and press Enter. The extension is fixed. Escape or leaving the field
  cancels the edit. For a shared file, the field shows how many items will
  change together, including recoverable ones. Renaming a comic updates
  its CBZ title without renaming the source pages. Escape closes the panel
  before the preview.
- Focus the playback timeline and press Left/Right to seek five seconds.
  Audio and video share volume and speed controls. Video offers fullscreen
  and picture-in-picture when the browser supports them.
- **多選** selects loaded cards. Shift-click selects a range. Automatic
  paging pauses while selecting. Check the item and file counts before
  confirming removal. After removing files, choose
  **復原** in the confirmation message to undo the change. Its timer pauses
  when you focus or hover over the message, open a dialog or switch tabs.
- **已移除** supports bulk restore. A comic chapter, including source pages
  and its CBZ, stays together. A video and its subtitles stay together.
  In a post with independent photos or videos, remove just the selected
  items or remove the entire post. Only whole-work removal blocks new slots.
  Undo affects just the last operation's targets. Restoring the entire
  work also restores earlier removals that are still recoverable.
- **追蹤訂閱** supports Instagram accounts and saved posts with an authorized
  session, and JMComic works. **快速設定** shows storage status and lets you
  choose enabled sources. Configure credentials on the server.
- For CLI-only use, install with `uv sync --locked`. Local paths are
  supported by `mediagent add` and never accepted by the HTTP job queue.

### Privacy and local performance

New sessions start with a dark canvas and **展映** unless you saved a
layout or appearance. Change the appearance in **快速設定**. The workspace
respects reduced motion and skips spatial effects for keyboard navigation.
The logo and Manrope Latin variable font are bundled with the page. Chinese
text uses local fonts. See the [Manrope license](src/mediagent/server/ui/Manrope-OFL.txt).
Press `P` or use the eye icon to hide the workspace and
pause playback.
**快速設定** can also hide it when you switch tabs. Anyone at the keyboard
can reveal it again. Use an operating system lock for unattended devices.
Only layout, appearance and the tab privacy preference are saved in local
storage. Token-protected browser sessions expire after 12 hours, on logout
or on server restart. The server retains at most 64 sessions.

The WebUI sends searches in the body of `POST /api/works/query`.
Choose `view: "works"` or `view: "members"` and optionally a `work_id`.
Each page returns a count unit, matching cards and forward/backward cursors.
A filtered total may be unknown. A cursor is tied to its filters and revision.
On a stale cursor the gallery can resume at an item ID. Normal browsing
retains two batches of up to 48 cards each. Low-memory or metered devices
request at most 24 per batch. Data saver and 2G disable automatic paging.
For a work's preview, use `view: "members"` with `work_id` and `sort: "position"`.
An `anchor_id` seeks a member and returns its current zero-based offset.
`POST /api/works/{work_id}/members/{member_id}/rename` takes the active
`entry_id`, `expected_revision` and a filename with the unchanged extension.
Send `name` only as a basename. To commit, include `dry_run: false` and
`expected_references` matching the card's `references`. A stale revision,
changed reference count or existing destination blocks the rename.

The original `POST /api/assets/search` and `GET /api/assets` retain offset paging. The server limits JSON
requests to 1 MiB. Job results expose counts and asset IDs. Retry inputs
stay in SQLite, and job URLs in the browser omit the query string. The CLI
server disables access logging. Check proxy logging separately.

The legacy asset API revalidates pages against SQLite changes and holds up to
64 compressed and plain response pairs within a 4 MiB payload budget.
`GET /api/status` and `GET /api/assets` support conditional reads with
`If-None-Match`. Hidden tabs stop polling. Thumbnail generation shares
identical requests and runs up to two image decoders and one video decoder
concurrently. With `MEDIAGENT_RESOURCE_MODE=auto`, hosts reporting at most
two CPUs share one decoder. Set `low` to enforce that limit on a small
container or `standard` for the normal limits. Thumbnail cache writes stop
when the startup inventory and new writes reach `MEDIAGENT_THUMBNAIL_CACHE_MIB`
(default 256, zero disables writes). Startup cleanup skips recent files
for 60 seconds, so lowering the budget can take another restart to take effect.
Install `ffmpeg` for video thumbnails. A missing decoder
leaves a placeholder, and the original stays available in the preview
or as a download.

Inputs that require segmented-video extraction require the `video` extra and the
system `ffmpeg` executable.

Pornhub exact-video downloads default to a **16 GiB** limit
(`DEFAULT_MAX_VIDEO_BYTES`). Set `MEDIAGENT_PORNHUB_MAX_MEDIA_BYTES=17179869184`
in `.env` to set an explicit limit (accepted range: 1 MiB–64 GiB, expressed as integer
bytes). An explicit `link sync URL --max-media-bytes BYTES` takes precedence;
process environment variables override `.env`. Size checks also bound staging
usage. The setting does not select a lower quality automatically.

Known size-limit failures report `pornhub_media_too_large` with the actual/limit
bytes and stop automatic link retries. After changing the limit, inspect
`mediagent link backlog --json`, run `mediagent link retry ID`, then run the
next Telegram sync. Standalone links can use `mediagent add URL` again.
Previously exhausted jobs also require explicit retry; changing `.env` alone
does not reopen them. Ensure the service reads the intended `.env` before
its next invocation; existing environment settings retain precedence.

Set the local paths in `.env`:

```dotenv
MEDIAGENT_DATA_DIR=/absolute/path/to/data
MEDIAGENT_LIBRARY_DIR=/absolute/path/to/library
MEDIAGENT_DB_PATH=/absolute/path/to/data/mediagent.sqlite3
```

```bash
uv run mediagent init
uv run mediagent status
```

Agent Core defaults to Ollama. To use an OpenAI-compatible local service such
as llama.cpp, set `MEDIAGENT_LLM_PROVIDER=openai_compatible` and configure
`MEDIAGENT_OPENAI_BASE_URL`, `MEDIAGENT_OPENAI_MODEL`, and the optional API key,
timeout, and maximum output tokens shown in `.env.example`.

### English filenames and optional offline captions

New files get a short English name in the library and on download, such as
`photo-a3f921.jpg` or `video-b821fc.mp4`. The prefix is `photo`, `video`,
`audio`, `comic` or `file`. A collision changes the six hexadecimal digits
without lengthening the name. This works immediately with the CLI alone,
without downloading a model or decoding the media. Comic pages and subtitles
stay with their parent. Existing entries, including shared files, keep their
names through upgrades, repeat imports and recovery.

Open **快速設定 → 離線英文命名** and choose **下載並啟用**. This action takes
effect independently of the provider settings. It downloads a pinned CPU
runtime and two model files from GitHub and Hugging Face into
`MEDIAGENT_DATA_DIR/naming` (approximately 310 MB to download, 320 MB on
disk on Windows). Allow about 700 MB free for a repair. The installer checks
SHA-256 digests before publication. No API key, GPU, external inference service
or additional listening port is needed. Downloads are explicit. Restarting the
server uses the local installation. Keep the data directory private, writable
and on a filesystem that allows the runtime to execute.

- Supported packs cover Windows x64, Linux x64 (glibc 2.34+), Linux ARM64
  (glibc 2.38+) and Apple silicon. Linux hosts need libgomp, libstdc++ and
  OpenSSL 3. The Windows runtime may require the Visual C++ redistributable.
  The pack uses [llama.cpp](https://github.com/ggml-org/llama.cpp/releases/tag/b13865)
  and [SmolVLM 256M Instruct](https://huggingface.co/HuggingFaceTB/SmolVLM-256M-Instruct)
  in [Q8 GGUF format](https://huggingface.co/ggml-org/SmolVLM-256M-Instruct-GGUF/tree/main).
- Only new managed files created **after activation** enter the queue. The
  server processes one at a time, including CLI imports into the same library.
  Files collected while the server is stopped wait for its next start.
  Disabling drops pending work and keeps previous names and the local pack.
  While disabled, new files receive short names. Re-enabling skips files
  from this period.
  To release disk space, disable naming, stop the server and remove just the
  installed model pack under the data directory.
- A short-lived CPU process uses two threads and sees one metadata-free
  preview up to 480 pixels on its longest side. For videos it needs FFmpeg.
  For comics it sees the CBZ cover only. Audio and other nonvisual files
  get a type and a short identifier. Generation has a 45-second timeout.
  An inconclusive caption falls back to an English type and short ID.
  Unsafe files and stale edits are left untouched.
- English names such as `glowing-jellyfish.png` apply to the library and
  downloads. Managed paths, source files, archive contents, IDs and provenance
  stay intact. Local imports remain searchable by original filename. Shared
  files use one name. The model can misidentify subjects, so click the name to
  correct it. A manual rename takes priority and can change the managed path.
- If a model-generated caption is taken, the new name gets a stable six-character
  suffix, for example `glowing-jellyfish-a3f921.png`. The lookup ignores ASCII
  case and groups `.jpg`, `.jpeg` and `.jpe` together. If all seven suffixes
  are taken, the file keeps its previous name and the job counts as failed.

## Media operations

```bash
uv run mediagent add 'https://example.com/media-or-post'
uv run mediagent add /path/to/media-file
uv run mediagent add /path/to/media-directory
uv run mediagent sync SOURCE
uv run mediagent sync jmcomic --no-repair --max-chapters 2 --time-budget 120 --audit-chapters 0 --summary-json
uv run mediagent sync jmcomic --repair --max-chapters 10 --time-budget 300 --summary-json
uv run mediagent sync jmcomic --revalidate-all --max-chapters 10 --time-budget 300 --summary-json
uv run mediagent sync telegram --link-batch-size 5 --link-time-budget 60 --summary-json
uv run mediagent link backlog --json
uv run mediagent link retry 88
uv run mediagent link retry 88 --retry-auth
uv run mediagent status
uv run mediagent status SOURCE
uv run mediagent remove ASSET_ID
uv run mediagent restore ASSET_ID
uv run mediagent tag ASSET_ID favorite landscape
uv run mediagent tag ASSET_ID
uv run mediagent tag
uv run mediagent untag ASSET_ID landscape
uv run mediagent search favorite
uv run mediagent trash purge --dry-run
uv run mediagent trash purge
```

All CLI subcommands, including `library`, `tools`, and `experimental`, read
`.env` from the current directory; existing environment variables take
precedence. Set `MEDIAGENT_ENV_FILE` to use another file (relative paths are
resolved from the current directory), or set it to an empty string to disable
file loading. Use `--dry-run` to preview supported operations and `--json` for
complete machine-readable output.

JMComic Favorites observes each album's complete chapter listing, using
`latest_photo_id` as a hint rather than proof of completion. Healthy tracked
chapters reuse SQLite metadata and local CBZs without requesting chapter pages.
New chapters take priority; failed chapters, local repair and periodic historical
audits remain explicit work. Changes to chapter numbering/titles update SQLite
and ComicInfo while keeping existing archive paths and user-renamed filenames;
new archives use the current canonical layout. Each invocation processes at most 20
chapters with a 300-second cooperative budget. The budget is checked between
albums, chapters and pages; one network request or archive operation can overrun
it. Paused work and downloaded pages resume on later invocations.

`--no-repair` skips known failures and damaged/missing existing chapters while
still downloading new chapters and resuming budget-paused work. Use `--repair`
to retry due failures and repair tracked files. Historical auditing selects at
most two chapters per album after its 24-hour interval, so a 100-chapter album
can take 50 audit rounds to cover; `--audit-chapters 0` disables it. Repeat
`--revalidate-all` (also `--full`) to resume a bounded full
metadata/checksum pass; healthy bytes are reused, and a new pass begins only
after the previous one completes. Full revalidation and `--overwrite` require
repair mode. `--overwrite` deliberately replaces selected files on every
invocation and may repeat earlier chapters when bounded; use revalidation for
a resumable historical check. Schema 16 introduced album/chapter checkpoints without
assuming old Favorites observations mean downloaded media, moving files or
reviving removed/purged content.

## Upgrade a V1 library

V2 uses SQLite schema 20 with WAL. Stop all writers, including scheduled jobs.
Back up your database with its current WAL, managed files and trash together.
Keep the matching V1 release. Set `MEDIAGENT_DB_PATH` to the existing database.
Run the read-only check before launching any other V2 command, then create
a verified copy at an unused path in an existing directory.

```sh
uv run --locked mediagent migrate --dry-run --json
uv run --locked mediagent migrate --output ./data/mediagent-v2.sqlite3 --json
```

The copy command uses SQLite backup, checks the migrated links and prepares
the gallery index. It never moves media. Review the counts and `needs_review`.
Update `MEDIAGENT_DB_PATH` to point to the copy before starting V2. Both
databases reference the same media, so run only one writer. Never run V1
against schema 20. To roll back, preserve any new files and changes first,
then restore the matching program, database and media snapshot together.

Normal initialization on schema 19 saves a sibling
`*.before-v20-*.sqlite3` before an in-place upgrade. Allow room for the backup,
new tables, indexes and WAL. Retrying an interrupted backfill preserves
committed IDs. Resolve unfinished V1 operations in V1 before upgrading.
V2 keeps legacy asset IDs, aliases, provenance, tags and content tombstones.
Ambiguous historical groups remain readable and are marked for review.
The server refuses changes that could affect an unrelated source.

## How works and storage interact

The library shows one card per work by default. Individual items have stable
IDs. Multiple items can reference one managed file (Entry). Entries can
share identical bytes (Blob) while keeping different presentation paths.
The final active reference moves a file to trash. An expired reference
cannot delete bytes still used by another active or recoverable item.

`POST /api/works/actions` accepts an operation ID, an action and targets.
Each target specifies `work_id`, `expected_revision` and `scope` (`work` or
`members`). The latter requires explicit `member_ids`. Use `dry_run: true`
to preview, then resubmit the same targets and revision to confirm.
Retries use the same operation ID. Stale or ambiguous scopes fail closed.
Legacy tools continue to work for unambiguous assets. Use scoped operations
if a legacy write returns `scope_conflict`.

For repeatable local timings run `uv run --locked python -m tests.benchmark_works`
and add `--single-work --sizes 100000` for a large member list. These
synthetic measurements cover metadata and exclude network and decoding.

Local files are copied into the managed library. Directories are scanned
recursively without following symbolic links; original files are left unchanged.
For one imported or downloaded item, the normal output includes its Asset ID;
use `--json` to inspect every Asset ID returned by a batch operation.

For unambiguous legacy CLI targets, remove moves active representations below `.trash/mediagent/`
and records the operation in SQLite. Restore returns all recoverable representations, including when some files in the same Asset remain active.
Purge permanently
deletes removed content older than `MEDIAGENT_TRASH_RETENTION_DAYS` while
retaining its identity tombstone so the same content is not kept again. A new
source without a remote checksum may still transfer bytes before identification.
Asset tags are a simple list shared by manual and automated tagging.
Search matches tags, descriptive metadata, source identity, and filenames; it
lists active Assets by default and accepts `--all` when removed Assets are needed.
Set `MEDIAGENT_AUTO_TAG=true` to generate metadata-only tags after `add` with
the configured LLM. `tag ASSET_ID` runs automatic tagging again; bare `tag`
processes one ready batch of pending jobs. LLM failures never change a
successful download into a failure.
Run `uv run mediagent --help` for the complete command reference.

### X/Twitter post links

`mediagent add 'https://x.com/USER/status/POST_ID'` downloads all native photo,
MP4 video, and animated GIF attachments through FxEmbed v2. Twitter URL aliases
and `/photo/N` or `/video/N` links resolve to the same whole post. Quotes, link
cards, thumbnails, profiles, and timelines are not collected. Downloads use the
normal managed Asset, deduplication, repair, and lifecycle flows.

The default `MEDIAGENT_X_ENDPOINT_MODE=public` uses
`https://api.fxtwitter.com/2` without an X session or paid X Developer API.
NSFW attachments are accepted when that endpoint can access the post; public
availability is not guaranteed. Authentication errors, rate limits, malformed
responses, and incomplete attachments produce explicit failures.

For a session-enabled private FxEmbed endpoint, configure:

```dotenv
MEDIAGENT_X_ENDPOINT_MODE=self_hosted
MEDIAGENT_X_ENDPOINT_URL=http://localhost:8787/api/2
```

Local FxEmbed exposes `/api/2`; a hostname configured for the Twitter API realm
uses `/2`. Atmosphere API hosts use `/2/twitter`, or `/atmosphere/2/twitter`
locally. Configure FxEmbed's hostname routing when using a private service name.
Only these four base paths are accepted. HTTP is allowed only on
loopback/private service addresses, and remote public services require HTTPS.
Endpoint redirects are rejected. Self-hosted mode accepts protected posts only
when the configured endpoint returns them through its account's normal access;
their protected and sensitive flags remain in source metadata. A failed
self-hosted request never switches to a public service.

Keep the dedicated X session on that service. Mediagent sends no X cookies or
OAuth credentials for this operation, including when legacy `X_*` credentials
are configured. Session provisioning, rotation, and endpoint deployment remain
separate from the client. See the [FxEmbed documentation](https://docs.fxembed.com/)
for upstream service configuration.

## Contributing

Follow `AGENT.md`. Open focused pull requests against `main`. CI also runs for V2 pull requests targeting `master`. Run `uv sync --locked --group dev`, `uv run --locked ruff check .`,
`uv run --locked python -m unittest discover -s tests`, `uv lock --check`, and
`git diff --check` before review.

The PR quality workflow checks lint, the lockfile, and changed-line whitespace,
then runs offline tests on Python 3.12 and 3.13 across the base, video, and
server dependency sets. It also builds the distributions.
No production credentials or live accounts are needed.

Codex follows the review rules in `AGENTS.md`. Enable automatic review for this
repository in [Codex Code Review settings](https://app.chatgpt.com/settings/code-review)
after connecting its GitHub repository; this account setting cannot be enabled
by committing a workflow. To request an individual review, comment
`@codex review` on the PR. AI reviews complement the required CI checks and
human approval; they do not merge or deploy changes.
