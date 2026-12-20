"""FastAPI HTTP API and single-process service entrypoint for Mediagent."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from mediagent.core import assets, db, intake_jobs, providers, subscriptions
from mediagent.core.intake_policy import DownloadPolicy
from mediagent.core.tooling import ToolContext
from mediagent.server import asset_media, auth
from mediagent.server.worker import BackgroundWorker
from mediagent.tools.defaults import create_default_registry

_logger = logging.getLogger("mediagent.server")


class AuthSessionPayload(BaseModel):
    token: str = Field(..., min_length=1)


class SubmitJobsPayload(BaseModel):
    urls: list[str] = Field(..., min_length=1)
    max_attempts: int = Field(default=3, ge=1, le=10)


class CreateSubscriptionPayload(BaseModel):
    provider: str
    target_kind: str
    target: str
    display_name: str | None = None
    interval_seconds: int = Field(default=3600, ge=60)
    enabled: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class UpdateSubscriptionPayload(BaseModel):
    display_name: str | None = None
    interval_seconds: int | None = Field(default=None, ge=60)
    enabled: bool | None = None
    options: dict[str, Any] | None = None


class ConfigureProviderPayload(BaseModel):
    enabled: bool | None = None
    settings: dict[str, Any] | None = None


class RemoveAssetPayload(BaseModel):
    reason: str | None = None
    entry_id: str | None = None


class RestoreAssetPayload(BaseModel):
    entry_id: str | None = None


class UpdateAssetTagsPayload(BaseModel):
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


class BatchAssetsPayload(BaseModel):
    action: str = Field(..., pattern="^(tag|remove|restore)$")
    asset_ids: list[str] = Field(default_factory=list, max_length=100)
    entry_ids: list[str] = Field(default_factory=list, max_length=100)
    add_tags: list[str] = Field(default_factory=list)
    remove_tags: list[str] = Field(default_factory=list)
    reason: str | None = None


class SetupWizardPayload(BaseModel):
    enabled_providers: list[str] | None = None
    provider_settings: dict[str, dict[str, Any]] = Field(default_factory=dict)


def _setup_status(db_path: Path, library_dir: Path, data_dir: Path) -> dict[str, Any]:
    with db.connect(db_path) as connection:
        row = connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'phase3_setup_completed'"
        ).fetchone()
    completed = bool(row and row["value"] == "1")
    return {
        "completed": completed,
        "data_dir": str(data_dir),
        "library_dir": str(library_dir),
        "data_dir_writable": data_dir.exists() and os.access(data_dir, os.W_OK),
        "library_dir_writable": library_dir.exists() and os.access(library_dir, os.W_OK),
    }


def _mark_setup_completed(db_path: Path) -> None:
    with db.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO schema_meta (key, value)
            VALUES ('phase3_setup_completed', '1')
            ON CONFLICT(key) DO UPDATE SET value = '1'
            """
        )


def create_app(
    *,
    db_path: Path,
    data_dir: Path,
    library_dir: Path,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    http_client: Any | None = None,
    enable_worker: bool = True,
    poll_interval_seconds: float = 2.0,
) -> FastAPI:
    """Create a FastAPI application backed by SQLite and an in-process worker."""

    data_dir.mkdir(parents=True, exist_ok=True)
    library_dir.mkdir(parents=True, exist_ok=True)
    db.initialize_database(db_path)

    active_cwd = cwd or Path.cwd()
    active_env = {
        **dict(env or {}),
        "MEDIAGENT_DATA_DIR": str(data_dir),
        "MEDIAGENT_LIBRARY_DIR": str(library_dir),
        "MEDIAGENT_DB_PATH": str(db_path),
    }
    worker = BackgroundWorker(
        db_path=db_path,
        data_dir=data_dir,
        library_dir=library_dir,
        cwd=active_cwd,
        env=active_env,
        http_client=http_client,
        poll_interval_seconds=poll_interval_seconds,
    )

    def _tool_context(run_id: str) -> ToolContext:
        return ToolContext(
            cwd=active_cwd,
            env=active_env,
            dry_run=False,
            run_id=run_id,
            data_dir=data_dir,
            library_dir=library_dir,
            db_path=db_path,
            http_client=http_client,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            with db.connect(db_path) as connection:
                if assets.needs_backfill(connection):
                    assets.backfill(connection)
        except Exception:
            _logger.exception("Asset backfill on startup failed")
        try:
            asset_media.cleanup_thumbnail_cache(db_path, library_dir, data_dir, grace_seconds=60.0)
        except Exception:
            _logger.exception("Thumbnail cache cleanup on startup failed")
        if enable_worker:
            await worker.start()
        try:
            yield
        finally:
            if enable_worker:
                await worker.stop()

    app = FastAPI(title="Mediagent", version="0.3.0", lifespan=lifespan)
    auth_config = auth.AuthConfig.from_env(active_env)
    app.state.auth_config = auth_config
    app.state.worker = worker
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.library_dir = library_dir
    app.state.env = active_env

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        _logger.exception("Unhandled server exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": {"code": "internal_error", "message": "Internal server error."}},
        )

    @app.middleware("http")
    async def security_and_auth_middleware(request: Request, call_next) -> Response:
        path = request.url.path
        method = request.method.upper()
        if path.startswith("/api/") and not auth.is_public_path(path, method):
            mechanism = auth_config.authenticate_request(request)
            if mechanism is None:
                response: Response = JSONResponse(
                    status_code=401,
                    content={"detail": {"code": "unauthorized", "message": "Authentication required."}},
                )
                for header_name, header_value in auth.SECURITY_HEADERS.items():
                    response.headers.setdefault(header_name, header_value)
                return response
            if mechanism == "cookie" and not auth.is_same_origin_safe(request):
                response = JSONResponse(
                    status_code=403,
                    content={"detail": {"code": "csrf_rejected", "message": "Cross-origin request rejected."}},
                )
                for header_name, header_value in auth.SECURITY_HEADERS.items():
                    response.headers.setdefault(header_name, header_value)
                return response
        elif path == "/api/auth/session" and method == "POST" and not auth.is_same_origin_safe(request):
            response = JSONResponse(
                status_code=403,
                content={"detail": {"code": "csrf_rejected", "message": "Cross-origin request rejected."}},
            )
            for header_name, header_value in auth.SECURITY_HEADERS.items():
                response.headers.setdefault(header_name, header_value)
            return response

        response = await call_next(request)
        for header_name, header_value in auth.SECURITY_HEADERS.items():
            response.headers.setdefault(header_name, header_value)
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> HTMLResponse:
        from mediagent.server.webui import render_webui_html

        return HTMLResponse(content=render_webui_html())

    @app.post("/api/auth/session")
    async def api_create_session(payload: AuthSessionPayload, request: Request, response: Response) -> dict[str, Any]:
        if not auth_config.enabled:
            return {"authenticated": True, "auth_required": False}
        if not auth_config.verify_token(payload.token):
            raise HTTPException(
                status_code=401,
                detail={"code": "invalid_token", "message": "Invalid API token."},
            )
        is_https = request.url.scheme == "https" or (
            (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower() == "https"
        )
        response.set_cookie(
            key=auth.SESSION_COOKIE_NAME,
            value=auth_config.session_cookie_value(),
            httponly=True,
            samesite="strict",
            secure=is_https,
            path="/",
        )
        return {"authenticated": True, "auth_required": True}

    @app.delete("/api/auth/session")
    async def api_delete_session(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=auth.SESSION_COOKIE_NAME, path="/", samesite="strict")
        return {"authenticated": False, "auth_required": auth_config.enabled}

    @app.get("/api/health")
    async def api_health(request: Request) -> dict[str, Any]:
        policy = DownloadPolicy.from_env(active_env)
        authenticated = auth_config.authenticate_request(request) is not None
        setup = _setup_status(db_path, library_dir, data_dir)
        if auth_config.enabled and not authenticated:
            setup = {
                "completed": setup["completed"],
                "data_dir_writable": setup["data_dir_writable"],
                "library_dir_writable": setup["library_dir_writable"],
            }
        return {
            "status": "ok",
            "auth_required": auth_config.enabled,
            "authenticated": authenticated,
            "schema_version": db.get_schema_version(db_path),
            "worker_running": worker.running,
            "recovered_jobs": worker.recovered_jobs,
            "jobs": intake_jobs.summary(db_path),
            "subscriptions": len(subscriptions.list_subscriptions(db_path)),
            "download_policy": {
                "video_max_bytes": policy.video_max_bytes,
                "image_max_bytes": policy.image_max_bytes,
                "audio_max_bytes": policy.audio_max_bytes,
                "document_max_bytes": policy.document_max_bytes,
            },
            "setup": setup,
        }

    # --- Setup Wizard ---
    @app.get("/api/setup")
    async def api_get_setup() -> dict[str, Any]:
        return _setup_status(db_path, library_dir, data_dir)

    @app.post("/api/setup")
    async def api_complete_setup(payload: SetupWizardPayload) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        if payload.enabled_providers is not None:
            enabled_set = {item.strip().lower() for item in payload.enabled_providers}
            for provider_id in registry.provider_ids():
                registry.set_enabled(db_path, provider_id, provider_id in enabled_set, env=active_env)
        for provider_id, settings in payload.provider_settings.items():
            try:
                registry.update_settings(db_path, provider_id, settings, env=active_env)
            except providers.ProviderRegistryError as exc:
                raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from None
        _mark_setup_completed(db_path)
        return {
            "setup": _setup_status(db_path, library_dir, data_dir),
            "providers": registry.list_providers(db_path=db_path, env=active_env),
        }

    # --- Intake Jobs ---
    @app.get("/api/jobs")
    async def api_list_jobs(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = intake_jobs.list_jobs(db_path, status=status, limit=limit)
        return {"jobs": items, "summary": intake_jobs.summary(db_path)}

    @app.post("/api/jobs", status_code=201)
    async def api_submit_jobs(payload: SubmitJobsPayload) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        validated_urls: list[str] = []
        for raw_url in payload.urls:
            cleaned = raw_url.strip()
            if not cleaned:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "empty_input", "message": "URL must not be empty."},
                )
            if not intake_jobs.is_safe_http_url(cleaned):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "invalid_url",
                        "message": "Only http:// or https:// URLs without embedded credentials are accepted.",
                    },
                )
            provider_id = providers.detect_provider_for_url(cleaned)
            if provider_id and not registry.is_enabled(provider_id, db_path=db_path):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "provider_disabled",
                        "message": f"Provider '{provider_id}' is disabled.",
                        "provider_id": provider_id,
                    },
                )
            validated_urls.append(cleaned)

        created: list[dict[str, Any]] = []
        for cleaned in validated_urls:
            try:
                created.append(
                    intake_jobs.enqueue_job(
                        db_path,
                        cleaned,
                        max_attempts=payload.max_attempts,
                        require_http_url=True,
                    )
                )
            except intake_jobs.IntakeJobError as exc:
                raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from None
        return {"jobs": created, "count": len(created)}

    @app.get("/api/jobs/{job_id}")
    async def api_get_job(job_id: str) -> dict[str, Any]:
        try:
            return {"job": intake_jobs.get_job(db_path, job_id)}
        except intake_jobs.IntakeJobError as exc:
            raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from None

    @app.post("/api/jobs/{job_id}/retry")
    async def api_retry_job(job_id: str) -> dict[str, Any]:
        try:
            return {"job": intake_jobs.retry_job(db_path, job_id)}
        except intake_jobs.IntakeJobError as exc:
            code = 404 if exc.code == "job_not_found" else 409
            raise HTTPException(status_code=code, detail={"code": exc.code, "message": str(exc)}) from None

    @app.post("/api/jobs/{job_id}/cancel")
    async def api_cancel_job(job_id: str) -> dict[str, Any]:
        try:
            return {"job": intake_jobs.cancel_job(db_path, job_id)}
        except intake_jobs.IntakeJobError as exc:
            raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from None

    # --- Subscriptions ---
    @app.get("/api/subscriptions")
    async def api_list_subscriptions(
        provider: str | None = Query(default=None),
        enabled_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        items = subscriptions.list_subscriptions(db_path, provider=provider, enabled_only=enabled_only)
        return {"subscriptions": items, "count": len(items)}

    @app.post("/api/subscriptions", status_code=201)
    async def api_create_subscription(payload: CreateSubscriptionPayload) -> dict[str, Any]:
        try:
            sub = subscriptions.create_subscription(
                db_path,
                provider=payload.provider,
                target_kind=payload.target_kind,
                target=payload.target,
                display_name=payload.display_name,
                interval_seconds=payload.interval_seconds,
                enabled=payload.enabled,
                options=payload.options,
            )
        except subscriptions.SubscriptionError as exc:
            status_code = 409 if exc.code == "subscription_exists" else 400
            raise HTTPException(status_code=status_code, detail={"code": exc.code, "message": str(exc)}) from None
        return {"subscription": sub}

    @app.patch("/api/subscriptions/{subscription_id}")
    async def api_update_subscription(subscription_id: str, payload: UpdateSubscriptionPayload) -> dict[str, Any]:
        try:
            sub = subscriptions.update_subscription(
                db_path,
                subscription_id,
                display_name=payload.display_name,
                interval_seconds=payload.interval_seconds,
                enabled=payload.enabled,
                options=payload.options,
            )
        except subscriptions.SubscriptionError as exc:
            status_code = 404 if exc.code == "subscription_not_found" else 400
            raise HTTPException(status_code=status_code, detail={"code": exc.code, "message": str(exc)}) from None
        return {"subscription": sub}

    @app.delete("/api/subscriptions/{subscription_id}")
    async def api_delete_subscription(subscription_id: str) -> dict[str, Any]:
        try:
            removed = subscriptions.delete_subscription(db_path, subscription_id)
        except subscriptions.SubscriptionError as exc:
            raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from None
        return {"removed": removed}

    @app.post("/api/subscriptions/{subscription_id}/run")
    async def api_run_subscription(subscription_id: str) -> dict[str, Any]:
        registry = create_default_registry()
        result = await registry.run(
            "subscription.run",
            {"subscription_id": subscription_id},
            _tool_context(f"api-sub-{subscription_id[:8]}"),
        )
        if not result.is_success:
            err = result.error
            status_code = 404 if (err and err.code == "subscription_not_found") else 400
            raise HTTPException(status_code=status_code, detail=err.to_dict() if err else {"code": "run_failed"})
        return result.data

    # --- Providers ---
    @app.get("/api/providers")
    async def api_list_providers() -> dict[str, Any]:
        registry = providers.default_provider_registry()
        items = registry.list_providers(db_path=db_path, env=active_env)
        return {"providers": items, "count": len(items)}

    @app.get("/api/providers/{provider_id}")
    async def api_get_provider(provider_id: str) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        try:
            return {"provider": registry.get_provider_status(provider_id, db_path=db_path, env=active_env)}
        except providers.ProviderRegistryError as exc:
            raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from None

    @app.patch("/api/providers/{provider_id}")
    async def api_configure_provider(provider_id: str, payload: ConfigureProviderPayload) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        try:
            if payload.settings is not None:
                updated = registry.update_settings(
                    db_path,
                    provider_id,
                    payload.settings,
                    enabled=payload.enabled,
                    env=active_env,
                )
            elif payload.enabled is not None:
                updated = registry.set_enabled(db_path, provider_id, payload.enabled, env=active_env)
            else:
                updated = registry.get_provider_status(provider_id, db_path=db_path, env=active_env)
        except providers.ProviderRegistryError as exc:
            status_code = 404 if exc.code == "unknown_provider" else 400
            raise HTTPException(status_code=status_code, detail={"code": exc.code, "message": str(exc)}) from None
        return {"provider": updated}

    # --- Assets, Safe Previews, Filtering & Tombstone-Backed Governance ---
    @app.get("/api/assets")
    async def api_list_assets(
        query: str | None = Query(default=None),
        media_type: str | None = Query(default=None),
        platform: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        state: str | None = Query(default=None),
        include_removed: bool = Query(default=False),
        sort: str = Query(default="newest"),
        limit: int = Query(default=48, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        resolved_state = state if state else ("all" if include_removed else "active")
        return asset_media.query_assets(
            db_path,
            query=query,
            media_type=media_type,
            platform=platform,
            tag=tag,
            state=resolved_state,
            sort=sort,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/assets/{asset_id}/thumbnail")
    async def api_asset_thumbnail(
        asset_id: str,
        entry_id: str | None = Query(default=None),
    ) -> FileResponse:
        try:
            thumb_path, mime_type = asset_media.get_or_create_thumbnail(
                db_path, library_dir, data_dir, asset_id, entry_id=entry_id
            )
        except asset_media.AssetMediaError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": str(exc)},
            ) from None
        return FileResponse(
            path=thumb_path,
            media_type=mime_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/assets/{asset_id}/media")
    async def api_asset_media(
        asset_id: str,
        request: Request,
        entry_id: str | None = Query(default=None),
        download: bool = Query(default=False),
    ) -> StreamingResponse:
        try:
            info = asset_media.resolve_safe_asset_file(
                db_path, library_dir, asset_id, entry_id=entry_id, require_active=True
            )
            total = int(info["size_bytes"])
            byte_range = asset_media.parse_byte_range(request.headers.get("range"), total)
        except asset_media.AssetMediaError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": str(exc)},
            ) from None

        safe_name = str(info["filename"]).replace('"', "").replace("\r", "").replace("\n", "")
        disposition = "attachment" if download else "inline"
        base_headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'{disposition}; filename="{safe_name}"',
            "Cache-Control": "private, max-age=300",
        }
        if byte_range is None:
            return StreamingResponse(
                asset_media.iter_file_range(info["path"], 0, max(0, total - 1)) if total > 0 else iter(()),
                status_code=200,
                media_type=str(info["mime_type"]),
                headers={**base_headers, "Content-Length": str(total)},
            )
        start, end = byte_range
        length = end - start + 1
        return StreamingResponse(
            asset_media.iter_file_range(info["path"], start, end),
            status_code=206,
            media_type=str(info["mime_type"]),
            headers={
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(length),
            },
        )

    @app.patch("/api/assets/{asset_id}/tags")
    async def api_update_asset_tags(asset_id: str, payload: UpdateAssetTagsPayload) -> dict[str, Any]:
        registry = create_default_registry()
        result = await registry.run(
            "library.asset.tags.update",
            {"asset_id": asset_id, "add": payload.add, "remove": payload.remove},
            _tool_context(f"api-tags-{asset_id[:8]}"),
        )
        if not result.is_success:
            err = result.error
            status_code = 404 if (err and "not_found" in err.code) else 400
            raise HTTPException(status_code=status_code, detail=err.to_dict() if err else {"code": "tags_failed"})
        return result.data

    def _entry_belongs_to_asset(asset_id: str, entry_id: str) -> bool:
        with db.connect(db_path) as connection:
            canonical_id = assets.resolve_asset_id(connection, asset_id)
            if canonical_id is None:
                return False
            row = connection.execute(
                """
                SELECT 1 FROM asset_representations
                WHERE asset_id = ? AND library_entry_id = ?
                LIMIT 1
                """,
                (canonical_id, entry_id),
            ).fetchone()
            return row is not None

    @app.post("/api/assets/batch")
    async def api_batch_assets(payload: BatchAssetsPayload) -> dict[str, Any]:
        if not payload.asset_ids and not payload.entry_ids:
            raise HTTPException(
                status_code=422,
                detail={"code": "empty_batch", "message": "Provide at least one asset_id or entry_id."},
            )
        registry = create_default_registry()
        succeeded: list[str] = []
        failed: list[dict[str, Any]] = []
        if payload.action in {"remove", "restore"} and payload.entry_ids:
            for entry_id in payload.entry_ids:
                if payload.action == "remove":
                    tool_input: dict[str, Any] = {"entry_id": entry_id}
                    if payload.reason:
                        tool_input["reason"] = payload.reason
                    res = await registry.run(
                        "library.entry.remove",
                        tool_input,
                        _tool_context(f"api-batch-erm-{entry_id[:8]}"),
                    )
                else:
                    res = await registry.run(
                        "library.entry.restore",
                        {"entry_id": entry_id},
                        _tool_context(f"api-batch-erst-{entry_id[:8]}"),
                    )
                if res.is_success:
                    succeeded.append(entry_id)
                else:
                    err = res.error
                    failed.append({"entry_id": entry_id, "code": err.code if err else "batch_failed"})
        for asset_id in payload.asset_ids:
            if payload.action == "tag":
                res = await registry.run(
                    "library.asset.tags.update",
                    {"asset_id": asset_id, "add": payload.add_tags, "remove": payload.remove_tags},
                    _tool_context(f"api-batch-tag-{asset_id[:8]}"),
                )
            elif payload.action == "remove":
                tool_input = {"asset_id": asset_id}
                if payload.reason:
                    tool_input["reason"] = payload.reason
                res = await registry.run(
                    "library.asset.remove",
                    tool_input,
                    _tool_context(f"api-batch-rm-{asset_id[:8]}"),
                )
            else:
                res = await registry.run(
                    "library.asset.restore",
                    {"asset_id": asset_id},
                    _tool_context(f"api-batch-rst-{asset_id[:8]}"),
                )
            if res.is_success:
                succeeded.append(asset_id)
            else:
                err = res.error
                failed.append({"asset_id": asset_id, "code": err.code if err else "batch_failed"})
        return {"action": payload.action, "succeeded": succeeded, "failed": failed}

    @app.post("/api/assets/{asset_id}/remove")
    async def api_remove_asset(asset_id: str, payload: RemoveAssetPayload | None = None) -> dict[str, Any]:
        registry = create_default_registry()
        if payload and payload.entry_id:
            if not _entry_belongs_to_asset(asset_id, payload.entry_id):
                raise HTTPException(
                    status_code=404,
                    detail={"code": "entry_not_found", "message": "Library entry does not belong to asset."},
                )
            tool_input: dict[str, Any] = {"entry_id": payload.entry_id}
            if payload.reason:
                tool_input["reason"] = payload.reason
            result = await registry.run(
                "library.entry.remove",
                tool_input,
                _tool_context(f"api-remove-entry-{payload.entry_id[:8]}"),
            )
        else:
            tool_input = {"asset_id": asset_id}
            if payload and payload.reason:
                tool_input["reason"] = payload.reason
            result = await registry.run("library.asset.remove", tool_input, _tool_context(f"api-remove-{asset_id[:8]}"))
        if not result.is_success:
            err = result.error
            status_code = 404 if (err and "not_found" in err.code) else 400
            raise HTTPException(status_code=status_code, detail=err.to_dict() if err else {"code": "remove_failed"})
        return result.data

    @app.post("/api/assets/{asset_id}/restore")
    async def api_restore_asset(asset_id: str, payload: RestoreAssetPayload | None = None) -> dict[str, Any]:
        registry = create_default_registry()
        if payload and payload.entry_id:
            if not _entry_belongs_to_asset(asset_id, payload.entry_id):
                raise HTTPException(
                    status_code=404,
                    detail={"code": "entry_not_found", "message": "Library entry does not belong to asset."},
                )
            result = await registry.run(
                "library.entry.restore",
                {"entry_id": payload.entry_id},
                _tool_context(f"api-restore-entry-{payload.entry_id[:8]}"),
            )
        else:
            result = await registry.run(
                "library.asset.restore",
                {"asset_id": asset_id},
                _tool_context(f"api-restore-{asset_id[:8]}"),
            )
        if not result.is_success:
            err = result.error
            status_code = 404 if (err and "not_found" in err.code) else 400
            raise HTTPException(status_code=status_code, detail=err.to_dict() if err else {"code": "restore_failed"})
        return result.data

    return app
