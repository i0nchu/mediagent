"""Command-line bridge for Mediagent tools."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

from mediagent.agent import AgentRunner
from mediagent.agent.llm import build_llm_client
from mediagent.agent.skills import default_skill_registry
from mediagent.core.config import EnvFileError, load_env_file
from mediagent.core.operational_logging import OperationLogger, await_with_heartbeat, sanitize_log_text
from mediagent.core.redaction import redact_secrets
from mediagent.core.tooling import ErrorCategory, ToolContext, ToolRegistryError, ToolResult
from mediagent.tools.defaults import create_default_registry


EXIT_SUCCESS = 0
EXIT_RUNTIME_FAILURE = 1
EXIT_VALIDATION_ERROR = 2
MAX_LOGGED_WARNINGS = 3

VALIDATION_ERROR_CATEGORIES = {
    ErrorCategory.VALIDATION.value,
    ErrorCategory.AUTH.value,
    ErrorCategory.PERMISSION.value,
    ErrorCategory.FILESYSTEM.value,
    ErrorCategory.DATABASE.value,
}

SOURCE_SYNC_TOOLS = {
    "pixiv": "pixiv.bookmarks.sync",
    "telegram": "telegram.inbox.sync",
    "jmcomic": "jmcomic.favorites.sync",
    "nhentai": "nhentai.favorites.sync",
    "instagram": "instagram.saved.sync",
}
SOURCE_STATUS_TOOLS = {
    "pixiv": "pixiv.auth.status",
    "telegram": "telegram.auth.status",
    "jmcomic": "jmcomic.auth.status",
    "nhentai": "nhentai.auth.status",
    "instagram": "instagram.auth.status",
    "reddit": "reddit.auth.status",
    "x": "x.auth.status",
}


def main(argv: list[str] | None = None) -> None:
    raise SystemExit(run(argv))


def run(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "experimental":
        return handle_experimental(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "handler"):
        parser.print_help()
        return EXIT_VALIDATION_ERROR
    return _run_configured_command(args, argv)


def _run_configured_command(args: argparse.Namespace, argv: list[str]) -> int:
    try:
        _load_command_env()
    except EnvFileError as exc:
        return emit_tool_failure(
            tool=argv[0],
            code="invalid_env_file",
            message=str(exc),
            json_output="--json" in argv or "--summary-json" in argv,
            compact_human=True,
        )
    return args.handler(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mediagent",
        description="Collect links and configured media sources into one managed library.",
    )
    subcommands = parser.add_subparsers(dest="command")

    initialize = subcommands.add_parser(
        "init",
        help="Initialize or upgrade the configured SQLite database.",
    )
    initialize.add_argument("--dry-run", action="store_true", help="Preview without changing SQLite.")
    initialize.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    initialize.set_defaults(handler=handle_init)

    migrate = subcommands.add_parser("migrate", help="Inspect a V1 library or upgrade a consistent SQLite copy.")
    migration_mode = migrate.add_mutually_exclusive_group(required=True)
    migration_mode.add_argument("--output", type=Path, help="New database file, never an existing path.")
    migration_mode.add_argument("--dry-run", action="store_true", help="Check the configured database read-only.")
    migrate.add_argument("--json", action="store_true", help="Print machine-readable counts.")
    migrate.set_defaults(handler=handle_migrate)

    add = subcommands.add_parser("add", help="Add a URL, local media file, or directory.")
    add.add_argument("input", help="URL, local media file, or directory to add.")
    add.add_argument("--overwrite", action="store_true", help="Replace an existing target file.")
    add.add_argument(
        "--repair",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Repair missing/failed tracked content (default: enabled).",
    )
    add.add_argument("--dry-run", action="store_true", help="Preview without writing files or SQLite.")
    add.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    add.set_defaults(handler=handle_add)

    remove = subcommands.add_parser("remove", help="Move one Asset into managed trash.")
    remove.add_argument("asset_id", help="Stable Mediagent Asset identifier.")
    remove.add_argument("--reason", default=None, help="Optional removal reason.")
    remove.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    remove.set_defaults(handler=handle_asset_remove)

    restore = subcommands.add_parser("restore", help="Restore the removed files of one Asset.")
    restore.add_argument("asset_id", help="Stable Mediagent Asset identifier.")
    restore.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    restore.set_defaults(handler=handle_asset_restore)

    tag = subcommands.add_parser("tag", help="Add manual tags or run configured automatic tagging.")
    tag.add_argument("asset_id", nargs="?", help="Stable Asset identifier; omit to retry pending jobs.")
    tag.add_argument("tags", nargs="*", help="Manual tags; omit to generate tags with the configured LLM.")
    tag.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    tag.set_defaults(handler=handle_asset_tag)

    untag = subcommands.add_parser("untag", help="Remove tags from one Asset.")
    untag.add_argument("asset_id", help="Stable Mediagent Asset identifier.")
    untag.add_argument("tags", nargs="+", help="One or more tags to remove.")
    untag.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    untag.set_defaults(handler=handle_asset_untag)

    search = subcommands.add_parser("search", help="Search managed Assets.")
    search.add_argument("terms", nargs="*", help="Terms matched across tags, metadata, sources, and filenames.")
    search.add_argument("--all", action="store_true", help="Include removed and permanently purged Assets.")
    search.add_argument("--limit", type=int, default=50, help="Maximum results (default: 50; maximum: 200).")
    search.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    search.set_defaults(handler=handle_asset_search)

    trash = subcommands.add_parser("trash", help="Manage retained removed content.")
    trash_commands = trash.add_subparsers(dest="trash_command")
    trash_purge = trash_commands.add_parser("purge", help="Permanently purge content past retention.")
    trash_purge.add_argument("--dry-run", action="store_true", help="Preview without deleting content.")
    trash_purge.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    trash_purge.set_defaults(handler=handle_trash_purge)

    sync = subcommands.add_parser("sync", help="Synchronize one configured source.")
    sync.add_argument(
        "source",
        choices=tuple(SOURCE_SYNC_TOOLS),
        help="Configured source to synchronize.",
    )
    sync.add_argument(
        "--folder",
        action="append",
        default=[],
        help="JMComic favorite folder name or ID; repeatable.",
    )
    sync.add_argument("--full", action="store_true", help="Request a complete source scan when supported.")
    sync.add_argument("--overwrite", action="store_true", help="Replace existing target files.")
    sync.add_argument("--link-batch-size", type=int, default=None, help="Telegram: maximum external links to deliver per run (0..100; default: 20).")
    sync.add_argument("--link-time-budget", type=float, default=None, help="Telegram: stop starting external links after this many seconds (1..3600; default: 60).")
    sync.add_argument("--max-chapters", type=int, default=None, help="JMComic: maximum chapters processed per invocation (default: 20).")
    sync.add_argument("--time-budget", type=float, default=None, help="JMComic: cooperative sync budget in seconds (default: 300).")
    sync.add_argument("--audit-chapters", type=int, default=None, help="JMComic: maximum historical chapters to audit per run; 0 disables periodic auditing.")
    sync.add_argument("--revalidate-all", action="store_true", help="JMComic: resume a full historical metadata and local-file validation pass.")
    sync.add_argument(
        "--repair",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Retry failures and repair missing tracked files (default: enabled).",
    )
    sync_output = sync.add_mutually_exclusive_group()
    sync_output.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    sync_output.add_argument("--summary-json", action="store_true", help="Emit compact machine-readable JSON.")
    sync.add_argument("--dry-run", action="store_true", help="Preview without writing files or SQLite.")
    sync.set_defaults(handler=handle_source_sync)

    status = subcommands.add_parser(
        "status",
        help="Check core configuration or one source session.",
    )
    status.add_argument(
        "source",
        nargs="?",
        choices=tuple(SOURCE_STATUS_TOOLS),
        help="Optional source name.",
    )
    status.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    status.set_defaults(handler=handle_status)

    link = subcommands.add_parser("link", help="Resolve and download explicit media links.")
    link_commands = link.add_subparsers(dest="link_command")

    link_sync = link_commands.add_parser("sync", help="Resolve and download one explicit URL.")
    link_sync.add_argument("url", help="Explicit URL to resolve and download.")
    link_sync.add_argument("--db-path", default=None, help="SQLite database path. Defaults to MEDIAGENT_DB_PATH.")
    link_sync.add_argument("--library-root", default=None, help="Output library root. Defaults to configured library root.")
    link_sync.add_argument("--target-dir", default=None, help=argparse.SUPPRESS)
    link_sync.add_argument("--write-sidecar-metadata", action="store_true", help="Write JSON sidecar metadata files.")
    link_sync.add_argument("--overwrite", action="store_true", help="Overwrite existing known target files.")
    link_sync.add_argument("--retry-failed", action="store_true", help="Retry media items currently marked failed.")
    link_sync.add_argument("--repair-missing-files", action="store_true", help="Redownload tracked files that are missing or unhealthy.")
    link_sync.add_argument("--max-html-bytes", type=int, default=None, help=argparse.SUPPRESS)
    link_sync.add_argument("--max-media-bytes", type=int, default=None, help="Explicit download size limit in bytes; overrides the Pornhub environment setting.")
    link_sync.add_argument("--timeout-seconds", type=float, default=None, help=argparse.SUPPRESS)
    link_sync.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    link_sync.add_argument("--dry-run", action="store_true", help="Run without tool side effects.")
    link_sync.set_defaults(handler=handle_link_sync)

    link_backlog = link_commands.add_parser("backlog", help="Inspect Telegram external-link backlog without network access.")
    link_backlog.add_argument("--json", action="store_true")
    link_backlog.set_defaults(handler=handle_link_backlog)
    link_retry = link_commands.add_parser("retry", help="Explicitly grant selected failed links another bounded retry budget.")
    link_retry.add_argument("link_ids", type=int, nargs="+")
    link_retry.add_argument("--retry-auth", action="store_true", help="Retry only authentication-blocked links after repairing the session.")
    link_retry.add_argument("--dry-run", action="store_true")
    link_retry.add_argument("--json", action="store_true")
    link_retry.set_defaults(handler=handle_link_retry)

    library = subcommands.add_parser("library", help="Manage Mediagent-tracked library content.")
    library_commands = library.add_subparsers(dest="library_command")

    library_dedupe = library_commands.add_parser("deduplicate", help="Globally deduplicate tracked file content.")
    library_dedupe.add_argument("--db-path", default=None, help="SQLite database path. Defaults to MEDIAGENT_DB_PATH.")
    library_dedupe.add_argument("--library-root", default=None, help="Managed library root.")
    library_dedupe.add_argument("--dry-run", action="store_true", help="Hash and report without changing files or SQLite.")
    library_dedupe.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    library_dedupe.set_defaults(handler=handle_library_deduplicate)

    library_reconcile_trash = library_commands.add_parser(
        "reconcile-trash",
        help="Import verified pre-v10 trash as removed library state.",
    )
    library_reconcile_trash.add_argument(
        "--db-path",
        default=None,
        help="SQLite database path. Defaults to MEDIAGENT_DB_PATH.",
    )
    library_reconcile_trash.add_argument("--library-root", default=None, help="Managed library root.")
    library_reconcile_trash.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify and report legacy trash without changing SQLite.",
    )
    library_reconcile_trash.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    library_reconcile_trash.set_defaults(handler=handle_library_reconcile_trash)

    library_trash = library_commands.add_parser("trash", help="Inspect or prepare Mediagent managed trash.")
    library_trash_commands = library_trash.add_subparsers(dest="library_trash_command")
    for command, help_text, handler in (
        ("status", "Inspect managed-trash ownership and permissions.", handle_library_trash_status),
        ("prepare", "Create and validate the .trash/mediagent namespace.", handle_library_trash_prepare),
    ):
        trash_command = library_trash_commands.add_parser(command, help=help_text)
        trash_command.add_argument("--library-root", default=None, help="Managed library root.")
        trash_command.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
        if command == "prepare":
            trash_command.add_argument("--dry-run", action="store_true", help="Inspect without creating directories.")
        trash_command.set_defaults(handler=handler)

    library_remove = library_commands.add_parser("remove", help="Move one managed library entry to Mediagent trash.")
    _add_library_selector_arguments(library_remove)
    library_remove.add_argument("--reason", default=None, help="Optional audit reason.")
    library_remove.add_argument("--external-ref", default=None, help="Optional external-system identifier.")
    library_remove.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    library_remove.set_defaults(handler=handle_library_remove)

    library_restore = library_commands.add_parser("restore", help="Restore one removed managed library entry.")
    _add_library_selector_arguments(library_restore, include_path=True)
    library_restore.add_argument("--removal-id", default=None, help="Removal operation identifier.")
    library_restore.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    library_restore.set_defaults(handler=handle_library_restore)

    library_rename = library_commands.add_parser("rename", help="Rename one active managed library entry.")
    _add_library_selector_arguments(library_rename)
    library_rename.add_argument("--name", required=True, help="New display/file name; the existing extension is retained.")
    library_rename.add_argument("--external-ref", default=None, help="Optional external-system identifier.")
    library_rename.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    library_rename.set_defaults(handler=handle_library_rename)

    tools = subcommands.add_parser("tools", help="Inspect and run agent-callable tools.")
    tool_commands = tools.add_subparsers(dest="tools_command")

    tools_list = tool_commands.add_parser("list", help="List registered tools.")
    tools_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    tools_list.add_argument(
        "--include-experimental",
        action="store_true",
        help="Include undocumented experimental tools.",
    )
    tools_list.set_defaults(handler=handle_tools_list)

    tools_inspect = tool_commands.add_parser("inspect", help="Inspect a registered tool.")
    tools_inspect.add_argument("tool", help="Tool name.")
    tools_inspect.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    tools_inspect.add_argument("--allow-experimental", action="store_true", help=argparse.SUPPRESS)
    tools_inspect.set_defaults(handler=handle_tools_inspect)

    tools_run = tool_commands.add_parser("run", help="Run a registered tool.")
    tools_run.add_argument("tool", help="Tool name.")
    tools_run.add_argument(
        "--input",
        default=None,
        help="Path to JSON input. Use '-' to read stdin. Defaults to an empty object.",
    )
    tool_output = tools_run.add_mutually_exclusive_group()
    tool_output.add_argument("--json", action="store_true", help="Emit complete machine-readable JSON.")
    tool_output.add_argument(
        "--summary-json",
        action="store_true",
        help="Emit a compact machine-readable summary suitable for recurring service logs.",
    )
    tools_run.add_argument("--dry-run", action="store_true", help="Run without tool side effects.")
    tools_run.add_argument("--allow-experimental", action="store_true", help=argparse.SUPPRESS)
    tools_run.set_defaults(handler=handle_tools_run)

    agent = subcommands.add_parser("agent", help="Run LLM-guided Mediagent skills.")
    agent_commands = agent.add_subparsers(dest="agent_command")

    agent_run = agent_commands.add_parser("run", help="Run a natural-language task through Agent Core.")
    agent_run.add_argument("task", help="Natural-language task.")
    agent_run.add_argument("--skill", default=None, help="Force a specific SKILL.")
    agent_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    agent_run.add_argument("--dry-run", action="store_true", help="Preview tool calls without side effects.")
    agent_run.add_argument("--execute", action="store_true", help="Execute mode is the default; kept for compatibility.")
    agent_run.add_argument("--max-steps", type=int, default=4, help="Maximum LLM/tool steps.")
    agent_run.add_argument("--allow-experimental", action="store_true", help="Allow experimental tools in SKILL allowlists.")
    agent_run.set_defaults(handler=handle_agent_run)

    agent_skills = agent_commands.add_parser("skills", help="Inspect local Agent Core SKILL files.")
    agent_skill_commands = agent_skills.add_subparsers(dest="agent_skills_command")

    agent_skills_list = agent_skill_commands.add_parser("list", help="List built-in SKILL files.")
    agent_skills_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    agent_skills_list.set_defaults(handler=handle_agent_skills_list)

    agent_skills_inspect = agent_skill_commands.add_parser("inspect", help="Inspect a built-in SKILL.")
    agent_skills_inspect.add_argument("skill", help="SKILL name.")
    agent_skills_inspect.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    agent_skills_inspect.set_defaults(handler=handle_agent_skills_inspect)

    serve = subcommands.add_parser("serve", help="Run the Mediagent WebUI and background worker service.")
    serve.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080).")
    serve.add_argument("--no-worker", action="store_true", help="Serve HTTP API/UI without starting the background worker.")
    serve.set_defaults(handler=handle_serve)

    return parser


def handle_tools_list(args: argparse.Namespace) -> int:
    registry = create_default_registry()
    specs = [spec.to_dict() for spec in registry.list(include_experimental=args.include_experimental)]
    if args.json:
        print_json({"tools": specs})
    else:
        for spec in specs:
            print(f"{spec['name']}\t{spec['description']}")
    return EXIT_SUCCESS


def handle_migrate(args: argparse.Namespace) -> int:
    import sqlite3

    from mediagent.core import db, work_migration

    context = ToolContext.from_env(dry_run=args.dry_run, cwd=Path.cwd())
    source = context.db_path or ((context.data_dir or Path.cwd() / "data") / "mediagent.sqlite3")
    try:
        report = work_migration.inspect(source)
        if not args.dry_run:
            work_migration.snapshot(source, args.output)
            db.initialize_database(args.output, recovery_copy=False)
            # Prebuild on the isolated copy so the first reader need not index the library.
            from mediagent.server import work_catalog

            work_catalog.refresh(args.output)
            with db.connect(args.output) as connection:
                work_migration.verify(connection)
                for table in ("works", "work_members", "library_entries", "content_blobs"):
                    report[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                report["needs_review"] = connection.execute("SELECT COUNT(*) FROM works WHERE review").fetchone()[0]
        report["dry_run"] = bool(args.dry_run)
    except (ValueError, sqlite3.Error, OSError) as error:
        return emit_tool_failure(
            tool="migrate", code="migration_failed",
            message=str(error) if isinstance(error, ValueError) else "Cannot read the database or create a verified copy.",
            json_output=args.json, compact_human=True,
        )
    if args.json:
        print_json(report)
    else:
        for key, value in report.items():
            print(f"{key}: {value}")
    return EXIT_SUCCESS


def handle_init(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="core.db.init",
        input_data={},
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
        compact_human=True,
    )


def handle_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from mediagent.server import auth as server_auth
        from mediagent.server.app import create_app
    except ImportError:
        print(
            "Mediagent server dependencies are not installed. "
            "Install the optional extra with: uv sync --extra server",
            file=sys.stderr,
        )
        return EXIT_VALIDATION_ERROR

    context = ToolContext.from_env(dry_run=False, cwd=Path.cwd())
    if server_auth.is_non_loopback_host(args.host) and not server_auth.AuthConfig.from_env(context.env).enabled:
        print(
            f"WARNING: Binding {args.host}:{args.port} without {server_auth.API_TOKEN_ENV} configured. "
            "WebUI and API requests are unauthenticated.",
            file=sys.stderr,
        )
    data_dir = context.data_dir or (Path.cwd() / "data")
    library_dir = context.library_dir or (Path.cwd() / "library")
    db_path = context.db_path or (data_dir / "mediagent.sqlite3")
    app = create_app(
        db_path=db_path,
        data_dir=data_dir,
        library_dir=library_dir,
        cwd=context.cwd,
        env=context.env,
        enable_worker=not bool(args.no_worker),
    )
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    return EXIT_SUCCESS


def handle_add(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="media.add",
        input_data={
            "input": args.input,
            "overwrite": args.overwrite,
            "repair": args.repair,
        },
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
        compact_human=True,
    )


def handle_asset_remove(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.asset.remove",
        input_data={
            "asset_id": args.asset_id,
            **({"reason": args.reason} if args.reason else {}),
        },
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_asset_restore(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.asset.restore",
        input_data={"asset_id": args.asset_id},
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_asset_tag(args: argparse.Namespace) -> int:
    if not args.tags:
        return run_tool_command(
            tool="library.asset.tags.auto",
            input_data={
                **({"asset_ids": [args.asset_id], "force": True} if args.asset_id else {}),
            },
            json_output=args.json,
            summary_json=False,
            dry_run=False,
            compact_human=True,
        )
    return run_tool_command(
        tool="library.asset.tags.update",
        input_data={"asset_id": args.asset_id, "add": args.tags},
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_asset_untag(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.asset.tags.update",
        input_data={"asset_id": args.asset_id, "remove": args.tags},
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_asset_search(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.asset.search",
        input_data={
            "terms": args.terms,
            "include_inactive": args.all,
            "limit": args.limit,
        },
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_trash_purge(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.trash.purge",
        input_data={},
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
        compact_human=True,
    )


def handle_source_sync(args: argparse.Namespace) -> int:
    jm_options = args.revalidate_all or any(value is not None for value in (args.max_chapters, args.time_budget, args.audit_chapters))
    if (args.source != "jmcomic" and jm_options) or (
        args.source == "jmcomic" and not args.repair and (args.revalidate_all or args.full or args.overwrite)
    ):
        return emit_tool_failure(
            tool=SOURCE_SYNC_TOOLS[args.source], code="unsupported_source_option",
            message="Chapter budgets and revalidation require jmcomic; full revalidation/overwrite cannot be combined with --no-repair.",
            json_output=args.json or args.summary_json, summary_json=args.summary_json,
            dry_run=args.dry_run, compact_human=True,
        )
    if args.source != "telegram" and (args.link_batch_size is not None or args.link_time_budget is not None):
        return emit_tool_failure(
            tool=SOURCE_SYNC_TOOLS[args.source], code="unsupported_source_option",
            message="Link batch/time options are only supported for telegram.",
            json_output=args.json or args.summary_json, summary_json=args.summary_json,
            dry_run=args.dry_run, compact_human=True,
        )
    if args.folder and args.source != "jmcomic":
        return emit_tool_failure(
            tool=SOURCE_SYNC_TOOLS[args.source],
            code="unsupported_source_option",
            message="--folder is only supported for the jmcomic source.",
            details={"source": args.source},
            json_output=args.json or args.summary_json,
            summary_json=args.summary_json,
            dry_run=args.dry_run,
            compact_human=True,
        )
    input_data: dict[str, Any] = {
        "overwrite": args.overwrite,
        "retry_failed": args.repair,
        "repair_missing_files": args.repair,
    }
    if args.full and args.source in {"pixiv", "telegram", "instagram"}:
        input_data["full_sync"] = True
    if args.source == "pixiv":
        input_data.update({"package_comics": True, "include_ugoira_metadata": True})
    if args.folder:
        input_data["folders"] = args.folder
    if args.link_batch_size is not None:
        input_data["link_batch_size"] = args.link_batch_size
    if args.link_time_budget is not None:
        input_data["link_time_budget_seconds"] = args.link_time_budget
    if args.source == "jmcomic":
        if args.revalidate_all or args.full:
            input_data["revalidate_all"] = True
        for name in ("max_chapters", "audit_chapters"):
            if getattr(args, name) is not None:
                input_data[name] = getattr(args, name)
        if args.time_budget is not None:
            input_data["time_budget_seconds"] = args.time_budget
    return run_tool_command(
        tool=SOURCE_SYNC_TOOLS[args.source],
        input_data=input_data,
        json_output=args.json,
        summary_json=args.summary_json,
        dry_run=args.dry_run,
        compact_human=True,
    )


def handle_status(args: argparse.Namespace) -> int:
    if args.source:
        tool = SOURCE_STATUS_TOOLS[args.source]
        input_data: dict[str, Any] = {}
    else:
        tool = "core.env.check"
        required = ["MEDIAGENT_DATA_DIR", "MEDIAGENT_DB_PATH"]
        library_paths = sorted(
            name
            for name in os.environ
            if name.startswith("MEDIAGENT_") and name.endswith("_LIBRARY_DIR")
        )
        inspected_paths = list(dict.fromkeys([*required, "MEDIAGENT_LIBRARY_DIR", *library_paths]))
        input_data = {"required": required, "path_vars": inspected_paths}
    return run_tool_command(
        tool=tool,
        input_data=input_data,
        json_output=args.json,
        summary_json=False,
        dry_run=False,
        compact_human=True,
    )


def handle_link_backlog(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="link.backlog", input_data={}, json_output=args.json, summary_json=False,
        dry_run=False, compact_human=False,
    )


def handle_link_retry(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="link.retry", input_data={"link_ids": args.link_ids, "retry_auth": args.retry_auth},
        json_output=args.json, summary_json=False, dry_run=args.dry_run, compact_human=False,
    )


def handle_tools_inspect(args: argparse.Namespace) -> int:
    registry = create_default_registry()
    try:
        spec = registry.inspect(args.tool, allow_experimental=args.allow_experimental).to_dict()
    except ToolRegistryError as exc:
        return print_error(exc.error.to_dict(), json_output=args.json, exit_code=exc.exit_code)
    if args.json:
        print_json({"tool": spec})
    else:
        print(f"{spec['name']}")
        print(f"  description: {spec['description']}")
        print(f"  permissions: {', '.join(spec['permissions'])}")
        print(f"  dry_run_supported: {spec['dry_run_supported']}")
    return EXIT_SUCCESS


def handle_tools_run(args: argparse.Namespace) -> int:
    try:
        input_data = read_input(args.input)
    except (OSError, ValueError) as exc:
        return print_tool_input_error(
            tool=args.tool,
            input_path=args.input,
            exc=exc,
            json_output=args.json,
            summary_json=args.summary_json,
            dry_run=args.dry_run,
        )

    return run_tool_command(
        tool=args.tool,
        input_data=input_data,
        json_output=args.json,
        summary_json=args.summary_json,
        dry_run=args.dry_run,
        allow_experimental=args.allow_experimental,
    )


def handle_link_sync(args: argparse.Namespace) -> int:
    comic_link = _is_comic_link(args.url)
    input_data: dict[str, Any] = {
        "url": args.url,
        "overwrite": args.overwrite,
    }
    if not comic_link or args.retry_failed:
        input_data["retry_failed"] = args.retry_failed
    if not comic_link or args.repair_missing_files:
        input_data["repair_missing_files"] = args.repair_missing_files
    if not comic_link:
        input_data["write_sidecar_metadata"] = args.write_sidecar_metadata
    optional_fields = {
        "db_path": args.db_path,
        "library_root": args.library_root,
        "target_dir": None if comic_link else args.target_dir,
        "max_html_bytes": None if comic_link else args.max_html_bytes,
        "max_media_bytes": args.max_media_bytes,
        "timeout_seconds": args.timeout_seconds,
    }
    input_data.update({key: value for key, value in optional_fields.items() if value is not None})
    return run_tool_command(
        tool="comic.link.sync" if comic_link else "link.media.sync",
        input_data=input_data,
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
    )


def _add_library_selector_arguments(parser: argparse.ArgumentParser, *, include_path: bool = True) -> None:
    selector = parser.add_mutually_exclusive_group()
    if include_path:
        selector.add_argument("--path", default=None, help="Managed library file path.")
    selector.add_argument("--entry-id", default=None, help="Stable Mediagent library entry identifier.")
    parser.add_argument("--db-path", default=None, help="SQLite database path. Defaults to MEDIAGENT_DB_PATH.")
    parser.add_argument("--library-root", default=None, help="Managed library root.")


def _library_input(args: argparse.Namespace, *names: str) -> dict[str, Any]:
    return {name: getattr(args, name) for name in names if getattr(args, name, None) is not None}


def handle_library_deduplicate(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.content.deduplicate",
        input_data=_library_input(args, "db_path", "library_root"),
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
    )


def handle_library_reconcile_trash(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.trash.reconcile",
        input_data=_library_input(args, "db_path", "library_root"),
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
    )


def handle_library_trash_status(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.trash.status",
        input_data=_library_input(args, "library_root"),
        json_output=args.json,
        summary_json=False,
        dry_run=False,
    )


def handle_library_trash_prepare(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.trash.prepare",
        input_data=_library_input(args, "library_root"),
        json_output=args.json,
        summary_json=False,
        dry_run=args.dry_run,
    )


def handle_library_remove(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.entry.remove",
        input_data=_library_input(args, "db_path", "library_root", "path", "entry_id", "reason", "external_ref"),
        json_output=args.json,
        summary_json=False,
        dry_run=False,
    )


def handle_library_restore(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.entry.restore",
        input_data=_library_input(args, "db_path", "library_root", "path", "entry_id", "removal_id"),
        json_output=args.json,
        summary_json=False,
        dry_run=False,
    )


def handle_library_rename(args: argparse.Namespace) -> int:
    return run_tool_command(
        tool="library.entry.rename",
        input_data=_library_input(args, "db_path", "library_root", "path", "entry_id", "name", "external_ref"),
        json_output=args.json,
        summary_json=False,
        dry_run=False,
    )


def _is_comic_link(url: str) -> bool:
    from mediagent.tools.comic_tools import comic_link_provider

    return comic_link_provider(url) is not None


def handle_agent_skills_list(args: argparse.Namespace) -> int:
    registry = default_skill_registry()
    skills = [skill.summary() for skill in registry.list()]
    if args.json:
        print_json({"skills": skills})
    else:
        for skill in skills:
            print(f"{skill['name']}\t{skill['description']}")
    return EXIT_SUCCESS


def handle_agent_skills_inspect(args: argparse.Namespace) -> int:
    registry = default_skill_registry()
    try:
        skill = registry.get(args.skill)
    except KeyError as exc:
        return print_error(
            {"code": "unknown_skill", "message": str(exc), "details": {"skill": args.skill}},
            json_output=args.json,
            exit_code=EXIT_VALIDATION_ERROR,
        )
    if args.json:
        print_json({"skill": skill.to_dict()})
    else:
        print(f"{skill.name}")
        print(f"  description: {skill.description}")
        print(f"  allowed_tools: {', '.join(skill.allowed_tools)}")
        print(f"  default_dry_run: {skill.default_dry_run}")
        print(f"  risk_level: {skill.risk_level}")
        print(f"  requires_initial_tool_call: {skill.requires_initial_tool_call}")
        print(f"  supports_unbounded: {skill.supports_unbounded}")
        if skill.supported_intents:
            print(f"  supported_intents: {', '.join(skill.supported_intents)}")
        if skill.unsupported_intents:
            print(f"  unsupported_intents: {', '.join(skill.unsupported_intents)}")
        print()
        print(skill.body)
    return EXIT_SUCCESS


def handle_agent_run(args: argparse.Namespace) -> int:
    if args.dry_run and args.execute:
        return print_error(
            {
                "code": "invalid_agent_mode",
                "message": "Use either --dry-run or --execute, not both.",
                "details": {},
            },
            json_output=args.json,
            exit_code=EXIT_VALIDATION_ERROR,
        )
    try:
        llm_client = build_llm_client()
    except ValueError as exc:
        return print_error(
            {"code": "invalid_llm_config", "message": str(exc), "details": {}},
            json_output=args.json,
            exit_code=EXIT_VALIDATION_ERROR,
        )
    execute = not args.dry_run
    operation_log = OperationLogger.create("agent.run", env=os.environ)
    context = ToolContext.from_env(dry_run=args.dry_run, operation_log=operation_log)
    runner = AgentRunner.default(
        llm_client,
        max_steps=args.max_steps,
        allow_experimental=args.allow_experimental,
    )
    operation_log.started(dry_run=args.dry_run)
    started_at = time.monotonic()
    result = asyncio.run(
        await_with_heartbeat(
            runner.run(
                task=args.task,
                context=context,
                skill_name=args.skill,
                execute=execute,
            ),
            operation_log,
        )
    )
    elapsed_seconds = time.monotonic() - started_at
    if result.is_success:
        operation_log.completed(elapsed_seconds=elapsed_seconds)
    else:
        operation_log.failed(
            elapsed_seconds=elapsed_seconds,
            reason=result.error.message if result.error else "The agent operation did not complete.",
            next_action="Review the command result and try again.",
        )
    payload = result.to_dict()
    if args.json:
        print_json(payload)
    else:
        print_agent_human_result(payload)
    if result.is_success:
        return EXIT_SUCCESS
    if result.status.value == "needs_user":
        return EXIT_VALIDATION_ERROR
    return EXIT_RUNTIME_FAILURE


def run_tool_command(
    *,
    tool: str,
    input_data: dict[str, Any],
    json_output: bool,
    summary_json: bool,
    dry_run: bool,
    allow_experimental: bool = False,
    compact_human: bool = False,
) -> int:
    registry = create_default_registry()
    operation_log = OperationLogger.create(tool, env=os.environ)
    context = ToolContext.from_env(dry_run=dry_run, operation_log=operation_log)
    started_at = time.monotonic()
    operation_log.started(dry_run=dry_run)
    try:
        result = asyncio.run(
            await_with_heartbeat(
                registry.run(
                    tool,
                    input_data,
                    context,
                    allow_experimental=allow_experimental,
                ),
                operation_log,
            )
        )
    except ToolRegistryError as exc:
        result = ToolResult.failure(
            exc.error.code,
            exc.error.message,
            category=exc.error.category,
            details=exc.error.details,
        )
    payload = {
        "tool": tool,
        "run_id": context.run_id,
        **result.to_dict(),
    }
    elapsed_seconds = time.monotonic() - started_at
    log_tool_warnings(operation_log, result.warnings)
    if result.is_success:
        operation_log.completed(
            elapsed_seconds=elapsed_seconds,
            warning_count=len(result.warnings),
        )
    else:
        operation_log.failed(
            elapsed_seconds=elapsed_seconds,
            reason=result.error.message if result.error else "The operation did not complete.",
            next_action=_failure_next_action(result.error.category if result.error else ErrorCategory.RUNTIME),
        )
    present_tool_result(
        payload,
        json_output=json_output,
        summary_json=summary_json,
        compact_human=compact_human,
    )
    return tool_result_exit_code(result)


def log_tool_warnings(operation_log: OperationLogger, warnings: list[str]) -> None:
    for warning in warnings[:MAX_LOGGED_WARNINGS]:
        operation_log.warning(warning)
    remaining = len(warnings) - MAX_LOGGED_WARNINGS
    if remaining > 0:
        operation_log.warning(
            f"{remaining} additional warning{'s were' if remaining != 1 else ' was'} omitted from the log. "
            "Use JSON output to inspect the complete result."
        )


def present_tool_result(
    payload: dict[str, Any],
    *,
    json_output: bool,
    summary_json: bool,
    compact_human: bool,
) -> None:
    """Render one tool result without changing its outcome semantics."""

    if summary_json:
        print_json(_summary_tool_payload(payload))
    elif json_output:
        print_json(payload)
    elif compact_human:
        print_compact_human_result(payload)
    else:
        print_human_result(payload)


def tool_result_exit_code(result: ToolResult) -> int:
    """Keep the established public exit mapping explicit and testable."""

    if result.is_success:
        return EXIT_SUCCESS
    if result.error and result.error.category.value in VALIDATION_ERROR_CATEGORIES:
        return EXIT_VALIDATION_ERROR
    return EXIT_RUNTIME_FAILURE


def _failure_next_action(category: ErrorCategory) -> str:
    return {
        ErrorCategory.VALIDATION: "Correct the command input and try again.",
        ErrorCategory.AUTH: "Check the configured credentials or session and try again.",
        ErrorCategory.PERMISSION: "Check file ownership and permissions, then try again.",
        ErrorCategory.NETWORK: "Check network access and try again.",
        ErrorCategory.RATE_LIMIT: "Wait before trying the command again.",
        ErrorCategory.FILESYSTEM: "Check the configured paths and permissions, then try again.",
        ErrorCategory.DATABASE: "Check database availability and try again.",
        ErrorCategory.RUNTIME: "Review the command result and try again.",
    }[category]


def _summary_tool_payload(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    compact_data = {
        key: data[key]
        for key in (
            "provider",
            "collection",
            "policy",
            "target_policy",
            "complete",
            "intake_complete",
            "budget_exhausted",
            "revalidation_active",
            "pages_fetched",
            "expected_total",
            "favorites_seen",
            "following",
            "auth_recovery_attempted",
            "auth_recovered",
            "session_checkpointed",
            "session_checkpoints",
            "dry_run",
            "snapshot",
            "summary",
        )
        if key in data
    }
    return {
        "tool": payload.get("tool"),
        "run_id": payload.get("run_id"),
        "status": payload.get("status"),
        "data": compact_data,
        "artifact_count": len(payload.get("artifacts") or []),
        "warnings": payload.get("warnings") or [],
        "rate_limit": payload.get("rate_limit"),
        "error": payload.get("error"),
    }


def print_tool_input_error(
    *,
    tool: str,
    input_path: str | None,
    exc: OSError | ValueError,
    json_output: bool,
    summary_json: bool,
    dry_run: bool,
) -> int:
    message = str(exc)
    if isinstance(exc, OSError):
        message = f"Could not read tool input: {message}"
    return emit_tool_failure(
        tool=tool,
        code="invalid_input_file",
        message=message,
        details={
            "exception_type": type(exc).__name__,
            "input": input_path,
        },
        json_output=json_output,
        summary_json=summary_json,
        dry_run=dry_run,
    )


def emit_tool_failure(
    *,
    tool: str,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    category: ErrorCategory = ErrorCategory.VALIDATION,
    json_output: bool,
    summary_json: bool = False,
    dry_run: bool = False,
    compact_human: bool = False,
) -> int:
    """Emit one structured preflight failure through the normal result boundary."""

    result = ToolResult.failure(
        code,
        message,
        category=category,
        details=details,
    )
    operation_log = OperationLogger.create(tool, env=os.environ)
    context = ToolContext.from_env(dry_run=dry_run, operation_log=operation_log)
    payload = {
        "tool": tool,
        "run_id": context.run_id,
        **result.to_dict(),
    }
    operation_log.failed(
        elapsed_seconds=0.0,
        reason=message,
        next_action=_failure_next_action(category),
    )
    present_tool_result(
        payload,
        json_output=json_output,
        summary_json=summary_json,
        compact_human=compact_human,
    )
    return tool_result_exit_code(result)


def _load_command_env() -> None:
    configured = os.environ.get("MEDIAGENT_ENV_FILE")
    if configured == "":
        return
    env_path = Path(configured).expanduser() if configured else Path.cwd() / ".env"
    if not env_path.is_absolute():
        env_path = Path.cwd() / env_path
    load_env_file(env_path.resolve())


def handle_experimental_telegram_sync_links(args: argparse.Namespace) -> int:
    args.tool = "telegram.inbox.sync_links"
    args.allow_experimental = True
    return handle_tools_run(args)


def handle_experimental(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "telegram" and argv[1] == "sync-links":
        parser = argparse.ArgumentParser(prog="mediagent experimental telegram sync-links")
        parser.add_argument(
            "--input",
            default=None,
            help="Path to JSON input. Use '-' to read stdin. Defaults to an empty object.",
        )
        parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
        parser.add_argument("--dry-run", action="store_true", help="Run without tool side effects.")
        parser.set_defaults(handler=handle_experimental_telegram_sync_links, summary_json=False)
        args = parser.parse_args(argv[2:])
        return _run_configured_command(args, ["experimental", *argv])
    return print_error(
        {
            "code": "unknown_experimental_command",
            "message": "Unknown experimental command.",
            "details": {},
        },
        json_output="--json" in argv,
        exit_code=EXIT_VALIDATION_ERROR,
    )


def read_input(path: str | None) -> dict[str, Any]:
    if path is None:
        return {}
    if path == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Tool input must be a JSON object.")
    return data


def print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def print_error(error: dict[str, Any], *, json_output: bool, exit_code: int) -> int:
    if json_output:
        print_json({"status": "failure", "error": redact_secrets(error)})
    else:
        print(f"error: {sanitize_log_text(error['message'])}", file=sys.stderr)
    return exit_code


def print_human_result(payload: dict[str, Any]) -> None:
    print(f"status: {payload['status']}")
    if payload.get("data"):
        print(json.dumps(payload["data"], ensure_ascii=False, indent=2, sort_keys=True))


def print_compact_human_result(payload: dict[str, Any]) -> None:
    source_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    tool = str(payload.get("tool") or "")
    if payload.get("status") == "success":
        print(_compact_success_message(tool, source_data))
        if tool == "library.asset.search":
            _print_asset_search_results(source_data)
            return
        metric_line = _compact_metric_line(source_data)
        if metric_line:
            print(metric_line)
        asset_ids = source_data.get("asset_ids")
        if isinstance(asset_ids, list) and len(asset_ids) == 1:
            print(f"Asset ID: {asset_ids[0]}")
        elif isinstance(asset_ids, list) and len(asset_ids) > 1:
            print("Asset IDs are available in JSON output.")
    else:
        print("The operation did not complete.")


def _compact_success_message(tool: str, data: dict[str, Any]) -> str:
    if tool == "core.db.init":
        schema = data.get("schema_version")
        if data.get("would_initialize"):
            return f"Database initialization is ready to use schema {schema}."
        return f"Database schema {schema} is ready."
    if tool == "core.env.check":
        return "Configuration is ready."
    if tool == "library.asset.remove":
        return (
            "The Asset is already in trash."
            if data.get("result") == "already_removed"
            else "The Asset was moved to trash."
        )
    if tool == "library.asset.restore":
        return (
            "The Asset is already active."
            if data.get("result") == "already_active"
            else "The Asset was restored."
        )
    if tool == "library.trash.purge":
        if data.get("dry_run"):
            return (
                f"Trash purge preview found {int(data.get('assets_ready') or 0)} "
                "Assets ready for permanent removal."
            )
        return f"Permanently purged {int(data.get('assets_purged') or 0)} Assets."
    if tool == "library.asset.tags.update":
        added = len(data.get("tags_added") or [])
        removed = len(data.get("tags_removed") or [])
        if added and removed:
            return f"Updated {added + removed} tags on the Asset."
        if added:
            return f"Added {added} tag{'s' if added != 1 else ''} to the Asset."
        if removed:
            return f"Removed {removed} tag{'s' if removed != 1 else ''} from the Asset."
        return "The Asset tags were already up to date."
    if tool == "library.asset.tags.auto":
        tagging = data.get("tagging") if isinstance(data.get("tagging"), dict) else {}
        tagged = int(tagging.get("tagged") or 0)
        unchanged = int(tagging.get("unchanged") or 0)
        if tagged:
            return f"Generated tags for {tagged} Asset{'s' if tagged != 1 else ''}."
        if unchanged:
            return f"Verified tags for {unchanged} Asset{'s' if unchanged != 1 else ''}."
        return "No automatic tagging jobs were ready."
    if tool == "library.asset.search":
        return f"Found {int(data.get('count') or 0)} Assets."
    if tool.endswith(".auth.status"):
        return _authentication_status_message(data)
    return "The operation completed successfully."


def _authentication_status_message(data: dict[str, Any]) -> str:
    status = data.get("auth_status")
    if isinstance(status, dict):
        status = status.get("status")
    if data.get("authenticated") is True or data.get("usable") is True or status == "usable":
        return "Authentication is ready."
    if data.get("reusable") is True:
        if data.get("remote_verified") is False:
            return "A reusable session is available but has not been verified remotely."
        return "A reusable authentication session is available."
    messages = {
        "credentials_available_login_required": "Credentials are configured, but login is required.",
        "session_available_unverified": "A session is available but has not been verified remotely.",
        "session_missing": "Authentication is configured, but the session file is missing.",
        "unconfigured": "Authentication is not configured.",
        "expired": "The authentication session has expired.",
        "invalid": "The authentication session is invalid.",
    }
    if isinstance(status, str) and status in messages:
        return messages[status]
    session = data.get("session")
    if isinstance(session, dict):
        nested_status = session.get("status")
        if nested_status == "usable":
            return "Authentication is ready."
        if isinstance(nested_status, str) and nested_status in messages:
            return messages[nested_status]
    return "The authentication check completed, but readiness was not confirmed."


def _print_asset_search_results(data: dict[str, Any]) -> None:
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        paths = asset.get("paths") if isinstance(asset.get("paths"), list) else []
        first_path = paths[0].get("path") if paths and isinstance(paths[0], dict) else ""
        label = asset.get("title") or (Path(str(first_path)).name if first_path else "Untitled")
        tags = ", ".join(str(tag) for tag in asset.get("tags") or [])
        suffix = f" | {_one_line(tags)}" if tags else ""
        print(
            f"{_one_line(asset.get('asset_id'))} | {_one_line(asset.get('state'))} | "
            f"{_one_line(asset.get('media_type'))} | {_one_line(label)}{suffix}"
        )


def _one_line(value: Any, *, max_length: int = 160) -> str:
    characters: list[str] = []
    for character in str(value or ""):
        category = unicodedata.category(character)
        if category == "Cc":
            characters.append(" ")
        elif not category.startswith("C"):
            characters.append(character)
    safe = "".join(characters)
    text = " ".join(safe.split())
    return text if len(text) <= max_length else f"{text[: max_length - 3]}..."


def _compact_metric_line(data: dict[str, Any]) -> str | None:
    summary = data.get("summary")
    if not isinstance(summary, dict):
        return None
    preferred = (
        "imported",
        "adopted",
        "existing",
        "repaired",
        "blocked",
        "unsupported",
        "downloaded",
        "queued",
        "skipped",
        "failed",
        "partial",
        "repaired",
        "targets_processed",
        "targets_failed",
        "files_moved",
        "bytes_reclaimed",
        "links_pending",
        "links_blocked",
        "links_failed",
        "chapters_processed",
        "chapters_pending",
        "chapters_requested",
        "albums_requested",
        "budget_exhausted",
    )
    metrics = [
        f"{key.replace('_', ' ').capitalize()}: {summary[key]}"
        for key in preferred
        if isinstance(summary.get(key), int | float)
    ]
    return "; ".join(metrics) + "." if metrics else None


def print_agent_human_result(payload: dict[str, Any]) -> None:
    print(f"status: {payload['status']}")
    print(f"skill: {payload.get('skill')}")
    print(f"dry_run: {payload.get('dry_run')}")
    if payload.get("message"):
        print(payload["message"])
    for step in payload.get("steps") or []:
        action = step.get("action") or {}
        print(f"step {step.get('index')}: {action.get('action')}")
        if action.get("tool"):
            print(f"  tool: {action['tool']}")
        if step.get("tool_result"):
            print(json.dumps(step["tool_result"], ensure_ascii=False, indent=2, sort_keys=True))
