"""FastAPI HTTP API and single-process service entrypoint for Mediagent."""

from __future__ import annotations

import asyncio
import gzip
import logging
import os
import sqlite3
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from mediagent import __version__
from mediagent.core import assets, db, intake_jobs, providers, subscriptions, work_actions
from mediagent.core.intake_policy import DownloadPolicy
from mediagent.core.tooling import ToolContext
from mediagent.server import asset_media, auth, protocol, public_api, work_catalog
from mediagent.server.catalog import AssetCatalog
from mediagent.server.naming import NamingService
from mediagent.server.worker import BackgroundWorker
from mediagent.tools.add_tools import validate_add_url
from mediagent.tools.defaults import create_default_registry

_logger = logging.getLogger("mediagent.server")


class AuthSessionPayload(BaseModel):
    token: str = Field(..., min_length=1, max_length=4096)


class SubmitJobsPayload(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=100)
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


class NamingPayload(BaseModel):
    enabled: bool = Field(strict=True)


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

    low_power, cache_mib = asset_media.thumbnail_limits(env or {})
    data_dir.mkdir(parents=True, exist_ok=True)
    library_dir.mkdir(parents=True, exist_ok=True)
    db.initialize_database(db_path)
    work_actions.recover(db_path, library_root=library_dir)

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

    catalog = AssetCatalog(db_path)
    thumbs = asset_media.ThumbnailService(
        db_path, library_dir, data_dir, low_power=low_power, cache_mib=cache_mib,
    )
    mutations = asyncio.Lock()
    naming = NamingService(db_path, data_dir, library_dir, low_power=low_power)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        thumbs.start()
        try:
            if enable_worker:
                await worker.start(database_ready=True)
            await naming.start()
            yield
        finally:
            try:
                await naming.stop()
                await worker.stop()
            finally:
                await thumbs.close()
                catalog.close()

    app = FastAPI(title="Mediagent", version=__version__, lifespan=lifespan)
    app.add_middleware(protocol.RequestLimit)
    auth_config = auth.AuthConfig.from_env(active_env)
    app.state.auth_config = auth_config
    app.state.worker = worker
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.library_dir = library_dir
    app.state.env = active_env

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        # FastAPI normally echoes the input, including invalid session tokens.
        return JSONResponse(status_code=422, content={"detail": {
            "code": "invalid_input", "message": "Check the supplied fields and limits.",
        }})

    @app.exception_handler(sqlite3.OperationalError)
    async def database_unavailable(_request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            return JSONResponse(status_code=503, headers={"Retry-After": "1"}, content={
                "detail": {"code": "database_busy", "message": "Database busy. Please retry."},
            })
        return await unhandled_exception_handler(_request, exc)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        _logger.error("Unhandled server exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": {"code": "internal_error", "message": "Internal server error."}},
        )

    @app.middleware("http")
    async def security_and_auth_middleware(request: Request, call_next) -> Response:
        path = request.url.path
        method = request.method.upper()
        mechanism = auth_config.authenticate_request(request)
        if path.startswith("/api/") and not auth.is_public_path(path, method) and not mechanism:
            response: Response = JSONResponse(
                status_code=401,
                content={"detail": {"code": "unauthorized", "message": "Authentication required."}},
            )
        elif mechanism not in {"header", "bearer"} and not auth.is_same_origin_safe(request):
            response = JSONResponse(
                status_code=403,
                content={"detail": {"code": "csrf_rejected", "message": "Cross-origin request rejected."}},
            )
        else:
            response = await call_next(request)
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "private, no-store")
        for header_name, header_value in auth.SECURITY_HEADERS.items():
            response.headers.setdefault(header_name, header_value)
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index_page(request: Request) -> Response:
        from mediagent.server.webui import HTML_BYTES, HTML_ETAG, HTML_GZIP, SCRIPT_HASH

        response = protocol.representation(request, HTML_BYTES, HTML_GZIP, HTML_ETAG, html=True)
        response.headers["Content-Security-Policy"] = auth.SECURITY_HEADERS["Content-Security-Policy"].replace(
            "script-src 'self' 'unsafe-inline'", f"script-src 'sha256-{SCRIPT_HASH}'"
        ) + "; font-src data:"
        return response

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
        auth_config.revoke_session(request.cookies.get(auth.SESSION_COOKIE_NAME))
        response.set_cookie(
            key=auth.SESSION_COOKIE_NAME,
            value=auth_config.session_cookie_value(),
            max_age=auth.SESSION_MAX_AGE_SECONDS,
            httponly=True,
            samesite="strict",
            secure=is_https,
            path="/",
        )
        return {"authenticated": True, "auth_required": True}

    @app.delete("/api/auth/session")
    async def api_delete_session(request: Request, response: Response) -> dict[str, Any]:
        auth_config.revoke_session(request.cookies.get(auth.SESSION_COOKIE_NAME))
        response.delete_cookie(key=auth.SESSION_COOKIE_NAME, path="/", samesite="strict")
        return {"authenticated": False, "auth_required": auth_config.enabled}

    @app.get("/api/health")
    def api_health(request: Request) -> dict[str, Any]:
        if auth_config.enabled and not auth_config.authenticate_request(request):
            return {"status": "ok", "auth_required": True, "authenticated": False, "setup": {}}
        policy = DownloadPolicy.from_env(active_env)
        setup = _setup_status(db_path, library_dir, data_dir)
        return {
            "status": "ok",
            "auth_required": auth_config.enabled,
            "authenticated": True,
            "worker_running": worker.running,
            "recovered_jobs": worker.recovered_jobs,
            **public_api.health_counts(db_path),
            "download_policy": {
                "video_max_bytes": policy.video_max_bytes,
                "image_max_bytes": policy.image_max_bytes,
                "audio_max_bytes": policy.audio_max_bytes,
                "document_max_bytes": policy.document_max_bytes,
            },
            "setup": setup,
        }

    @app.get("/api/status")
    def api_status(request: Request) -> Response:
        revision = catalog.revision()
        etag = f'"{revision}-{int(worker.running)}"'
        if protocol.unchanged(request, etag):
            return Response(status_code=304, headers={"ETag": etag})
        return JSONResponse({
            "worker_running": worker.running,
            "auth_required": auth_config.enabled,
            "revision": revision,
            "works_enabled": True,
            "jobs": public_api.health_counts(db_path)["jobs"],
        }, headers={"ETag": etag})

    @app.get("/api/naming")
    def naming_status() -> dict[str, Any]:
        return naming.status()

    @app.post("/api/naming")
    async def naming_configure(payload: NamingPayload) -> dict[str, Any]:
        return await naming.configure(payload.enabled)

    # --- Setup Wizard ---
    @app.get("/api/setup")
    def api_get_setup() -> dict[str, Any]:
        return _setup_status(db_path, library_dir, data_dir)

    @app.post("/api/setup")
    def api_complete_setup(payload: SetupWizardPayload) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        try:
            registry.apply_setup(db_path, payload.enabled_providers, payload.provider_settings)
        except providers.ProviderRegistryError as exc:
            raise HTTPException(status_code=400, detail=public_api.error_detail(exc.code)) from None
        return {
            "setup": _setup_status(db_path, library_dir, data_dir),
            "providers": [public_api.provider(p) for p in registry.list_providers(db_path=db_path, env=active_env)],
        }

    # --- Intake Jobs ---
    @app.get("/api/jobs")
    def api_list_jobs(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=2**63 - 1),
    ) -> dict[str, Any]:
        return public_api.list_jobs(db_path, status=status, limit=limit, offset=offset)

    @app.post("/api/jobs", status_code=201)
    def api_submit_jobs(payload: SubmitJobsPayload) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        enabled = {p["provider_id"] for p in registry.list_providers(db_path=db_path, env=active_env) if p["enabled"]}
        validated_urls: list[str] = []
        for index, raw_url in enumerate(payload.urls, start=1):
            cleaned = raw_url.strip()
            try:
                if not intake_jobs.is_safe_http_url(cleaned):
                    raise ValueError
                validate_add_url(cleaned)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "invalid_url" if cleaned else "empty_input",
                        "index": index,
                        "message": "Provide a public HTTPS URL without credentials or a fragment.",
                    },
                ) from None
            provider_id = providers.detect_provider_for_url(cleaned)
            if provider_id and provider_id not in enabled:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "provider_disabled",
                        "index": index,
                        "message": f"Provider '{provider_id}' is disabled.",
                        "provider_id": provider_id,
                    },
                )
            validated_urls.append(cleaned)

        try:
            created = intake_jobs.enqueue_jobs(
                db_path, validated_urls, max_attempts=payload.max_attempts, require_http_url=True,
            )
        except intake_jobs.IntakeJobError as exc:
            raise HTTPException(status_code=400, detail=public_api.error_detail(exc.code)) from None
        worker.notify()
        return {"jobs": [public_api.job(item) for item in created], "count": len(created)}

    @app.get("/api/jobs/{job_id}")
    def api_get_job(job_id: str) -> dict[str, Any]:
        try:
            return {"job": public_api.get_job(db_path, job_id)}
        except intake_jobs.IntakeJobError as exc:
            raise HTTPException(status_code=404, detail=public_api.error_detail(exc.code)) from None

    @app.post("/api/jobs/{job_id}/retry")
    def api_retry_job(job_id: str) -> dict[str, Any]:
        try:
            item = intake_jobs.retry_job(db_path, job_id)
            worker.notify()
            return {"job": public_api.job(item)}
        except intake_jobs.IntakeJobError as exc:
            code = 404 if exc.code == "job_not_found" else 409
            raise HTTPException(status_code=code, detail=public_api.error_detail(exc.code)) from None

    @app.post("/api/jobs/{job_id}/cancel")
    def api_cancel_job(job_id: str) -> dict[str, Any]:
        try:
            return {"job": public_api.job(intake_jobs.cancel_job(db_path, job_id))}
        except intake_jobs.IntakeJobError as exc:
            raise HTTPException(status_code=404, detail=public_api.error_detail(exc.code)) from None

    # --- Subscriptions ---
    @app.get("/api/subscriptions")
    def api_list_subscriptions(
        provider: str | None = Query(default=None),
        enabled_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        return public_api.list_subscriptions(db_path, provider=provider, enabled_only=enabled_only)

    @app.post("/api/subscriptions", status_code=201)
    def api_create_subscription(payload: CreateSubscriptionPayload) -> dict[str, Any]:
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
            raise HTTPException(status_code=status_code, detail=public_api.error_detail(exc.code)) from None
        if sub["enabled"]:
            worker.notify()
        return {"subscription": public_api.subscription(sub)}

    @app.patch("/api/subscriptions/{subscription_id}")
    def api_update_subscription(subscription_id: str, payload: UpdateSubscriptionPayload) -> dict[str, Any]:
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
            raise HTTPException(status_code=status_code, detail=public_api.error_detail(exc.code)) from None
        if sub["enabled"]:
            worker.notify()
        return {"subscription": public_api.subscription(sub)}

    @app.delete("/api/subscriptions/{subscription_id}")
    def api_delete_subscription(subscription_id: str) -> dict[str, Any]:
        try:
            removed = subscriptions.delete_subscription(db_path, subscription_id)
        except subscriptions.SubscriptionError as exc:
            raise HTTPException(status_code=404, detail=public_api.error_detail(exc.code)) from None
        return {"removed": public_api.subscription(removed)}

    @app.post("/api/subscriptions/{subscription_id}/run")
    async def api_run_subscription(subscription_id: str) -> dict[str, Any]:
        result = await worker.run_subscription(subscription_id)
        if not result.is_success:
            err = result.error
            status_code = {"subscription_not_found": 404, "subscription_running": 409, "worker_busy": 409}.get(err.code if err else "", 400)
            raise HTTPException(status_code=status_code, detail=public_api.tool_error(err) if err else {"code": "run_failed"})
        return public_api.subscription_result(result.data)

    # --- Providers ---
    @app.get("/api/providers")
    def api_list_providers() -> dict[str, Any]:
        registry = providers.default_provider_registry()
        items = registry.list_providers(db_path=db_path, env=active_env)
        return {"providers": [public_api.provider(p) for p in items], "count": len(items)}

    @app.get("/api/providers/{provider_id}")
    def api_get_provider(provider_id: str) -> dict[str, Any]:
        registry = providers.default_provider_registry()
        try:
            return {"provider": public_api.provider(registry.get_provider_status(provider_id, db_path=db_path, env=active_env))}
        except providers.ProviderRegistryError as exc:
            raise HTTPException(status_code=404, detail=public_api.error_detail(exc.code)) from None

    @app.patch("/api/providers/{provider_id}")
    def api_configure_provider(provider_id: str, payload: ConfigureProviderPayload) -> dict[str, Any]:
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
            raise HTTPException(status_code=status_code, detail=public_api.error_detail(exc.code)) from None
        return {"provider": public_api.provider(updated)}

    # --- Assets, Safe Previews, Filtering & Tombstone-Backed Governance ---
    @app.get("/api/assets")
    def api_list_assets(request: Request, params: protocol.LibraryQuery = Query()) -> Response:
        return _library_response(request, params)

    @app.post("/api/assets/search")
    def api_search_assets(request: Request, params: protocol.LibraryQuery) -> Response:
        # Searches from the WebUI stay out of URLs, referrers and request logs.
        return _library_response(request, params)

    def _library_response(request: Request, params: protocol.LibraryQuery) -> Response:
        page = catalog.page(**params.filters())
        return protocol.representation(request, page.body, page.gzip_body, page.etag)

    @app.post("/api/works/query")
    def list_works(params: protocol.WorkQuery, request: Request) -> Response:
        try:
            page = work_catalog.query_works(db_path, **params.model_dump())
        except ValueError as exc:
            code = str(exc)
            if code == "stale_cursor":
                raise HTTPException(409, detail={"code": code}) from None
            raise HTTPException(400, detail={"code": "invalid_cursor" if code == "invalid_cursor" else "invalid_query"}) from None

        headers = {"Cache-Control": "private, no-store", "Vary": "Accept-Encoding, Authorization, Cookie, X-API-Key"}
        response = JSONResponse(page, headers=headers)
        if len(response.body) >= 1024 and protocol.accepts_gzip(request):
            headers["Content-Encoding"] = "gzip"
            return Response(gzip.compress(response.body, compresslevel=1, mtime=0),
                            headers=headers, media_type="application/json")
        return response

    @app.post("/api/works/actions")
    async def change_works(payload: protocol.WorkAction) -> dict[str, Any]:
        async with mutations:
            try:
                return await run_in_threadpool(
                    work_actions.execute, db_path, library_root=library_dir, **payload.model_dump()
                )
            except ValueError as exc:
                code = str(exc)
                if code in {"revision_conflict", "scope_conflict", "needs_review", "operation_conflict",
                            "operation_pending", "work_removed", "content_unavailable"}:
                    raise HTTPException(409, detail={"code": code}) from None
                if code == "not_found":
                    raise HTTPException(404, detail={"code": code}) from None
                raise HTTPException(400, detail={"code": "invalid_operation"}) from None
            except OSError:
                raise HTTPException(409, detail={"code": "content_unavailable"}) from None

    @app.post("/api/works/{work_id}/members/{member_id}/rename")
    async def rename_member(work_id: str, member_id: str, payload: protocol.MemberRename) -> dict[str, Any]:
        async with mutations:
            try:
                return await run_in_threadpool(
                    work_catalog.rename_member, db_path, library_dir, work_id, member_id, **payload.model_dump()
                )
            except FileExistsError:
                raise HTTPException(409, detail={"code": "filename_conflict"}) from None
            except (OSError, ValueError, sqlite3.IntegrityError) as exc:
                code = str(exc)
                if code == "invalid_filename":
                    raise HTTPException(400, detail={"code": code}) from None
                if code == "not_found":
                    raise HTTPException(404, detail={"code": code}) from None
                if code not in {"revision_conflict", "scope_conflict", "needs_review",
                                "operation_pending", "references_conflict"}:
                    code = "content_unavailable"
                raise HTTPException(409, detail={"code": code}) from None

    def scoped_media(work_id: str, member_id: str) -> tuple[str, str]:
        target = work_catalog.resolve_entry(db_path, work_id, member_id)
        if not target:
            raise HTTPException(404, detail={"code": "not_found"})
        return target

    @app.get("/api/works/{work_id}/members/{member_id}/thumbnail")
    async def member_thumbnail(work_id: str, member_id: str, request: Request) -> Response:
        aid, eid = await run_in_threadpool(scoped_media, work_id, member_id)
        response = await api_asset_thumbnail(aid, request, eid)
        # Decoding can outlive a removal even while a sibling keeps the same Entry active.
        if await run_in_threadpool(scoped_media, work_id, member_id) != (aid, eid):
            raise HTTPException(404, detail={"code": "not_found"})
        return response

    @app.get("/api/works/{work_id}/members/{member_id}/media")
    def member_media(work_id: str, member_id: str, request: Request, download: bool = False) -> StreamingResponse:
        aid, eid = scoped_media(work_id, member_id)
        return api_asset_media(aid, request, eid, download)

    @app.get("/api/assets/{asset_id}/thumbnail")
    async def api_asset_thumbnail(
        asset_id: str, request: Request, entry_id: str | None = Query(default=None),
    ) -> Response:
        try:
            return await thumbs.response(
                asset_id, entry_id=entry_id, if_none_match=request.headers.get("if-none-match"),
            )
        except asset_media.AssetMediaError as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)},
            ) from None

    @app.get("/api/assets/{asset_id}/media")
    def api_asset_media(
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
                headers={"Content-Range": f"bytes */{total}"} if exc.status_code == 416 else None,
            ) from None

        filename = str(info["filename"])
        inline = info["mime_type"] in asset_media.INLINE_TYPES
        if (download or not inline) and "member_id" in request.path_params:
            filename = work_catalog.member_filename(db_path, request.path_params["member_id"], info["entry_id"], filename)
        safe_name = quote(filename, safe="")
        disposition = "attachment" if download or not inline else "inline"
        base_headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{safe_name}",
            "Cache-Control": "private, no-store",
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

    registry = create_default_registry()

    async def _apply(name: str, values: dict[str, Any]):
        context = _tool_context(f"api-{name}-{uuid4().hex[:12]}")
        return await run_in_threadpool(asyncio.run, registry.run(name, values, context))

    def _checked(result) -> dict[str, Any]:
        if not result.is_success:
            err = result.error
            status = 404 if err and "not_found" in err.code else 400
            raise HTTPException(status, detail=public_api.tool_error(err) if err else {"code": "action_failed"})
        return protocol.public_change(result.data)

    @app.patch("/api/assets/{asset_id}/tags")
    async def api_update_asset_tags(asset_id: str, payload: UpdateAssetTagsPayload) -> dict[str, Any]:
        async with mutations:
            return _checked(await _apply("library.asset.tags.update", {
                "asset_id": asset_id, "add": payload.add, "remove": payload.remove,
            }))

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
        if payload.action == "tag" and (payload.entry_ids or not (payload.add_tags or payload.remove_tags)):
            raise HTTPException(422, detail={"code": "invalid_tag_batch", "message": "Supply asset IDs and tag changes."})
        if not payload.asset_ids and not payload.entry_ids:
            raise HTTPException(
                status_code=422,
                detail={"code": "empty_batch", "message": "Provide at least one asset_id or entry_id."},
            )
        succeeded: list[str] = []
        failed: list[dict[str, Any]] = []
        for kind, ids in (("entry", payload.entry_ids), ("asset", payload.asset_ids)):
            field = kind + "_id"
            for key in dict.fromkeys(ids):
                values: dict[str, Any] = {field: key}
                name = f"library.{kind}.{payload.action}"
                if payload.action == "tag":
                    name = "library.asset.tags.update"
                    values.update(add=payload.add_tags, remove=payload.remove_tags)
                elif payload.action == "remove" and payload.reason:
                    values["reason"] = payload.reason
                async with mutations:
                    result = await _apply(name, values)
                if result.is_success:
                    succeeded.append(key)
                else:
                    failed.append({field: key, "code": result.error.code if result.error else "batch_failed"})
        return {"action": payload.action, "succeeded": succeeded, "failed": failed}

    async def _change_state(action: str, asset_id: str, entry_id: str | None, reason: str | None = None):
        async with mutations:
            if entry_id is not None:
                if not await run_in_threadpool(_entry_belongs_to_asset, asset_id, entry_id):
                    raise HTTPException(404, detail={"code": "entry_not_found", "message": "Entry not found."})
                kind, values = "entry", {"entry_id": entry_id}
            else:
                kind, values = "asset", {"asset_id": asset_id}
            if reason:
                values["reason"] = reason
            return _checked(await _apply(f"library.{kind}.{action}", values))

    @app.post("/api/assets/{asset_id}/remove")
    async def api_remove_asset(asset_id: str, payload: RemoveAssetPayload | None = None) -> dict[str, Any]:
        return await _change_state("remove", asset_id, payload and payload.entry_id, payload and payload.reason)

    @app.post("/api/assets/{asset_id}/restore")
    async def api_restore_asset(asset_id: str, payload: RestoreAssetPayload | None = None) -> dict[str, Any]:
        return await _change_state("restore", asset_id, payload and payload.entry_id)

    return app
