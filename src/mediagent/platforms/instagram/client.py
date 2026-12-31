"""One-page Instagram feed clients."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mediagent.core.filesystem import ensure_inside
from mediagent.platforms.instagram import auth, links


def get_account_page(
    username: str,
    *,
    cursor: str | None,
    env: Any,
    cwd: Path,
    http_client: Any | None,
    allowed_roots: list[Path],
    timeout: float = 30.0,
) -> tuple[list[str], str | None]:
    """Return a complete page of canonical post URLs using the configured session."""

    try:
        if not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username) or ".." in username:
            raise ValueError
        fetcher = getattr(http_client, "fetch_instagram_account_urls", None)
        if fetcher is not None:
            values, next_cursor = fetcher(username, cursor=cursor)
            urls = list(values)
            for url in urls:
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https" or parsed.netloc not in links.INSTAGRAM_HOSTS
                    or not re.fullmatch(r"/(?:p|reel|tv)/[A-Za-z0-9_-]{1,64}/?", parsed.path)
                    or parsed.query or parsed.fragment
                ):
                    raise ValueError
        else:
            path = auth.session_file_path(env=env, cwd=cwd)
            if path is not None:
                ensure_inside(path, allowed_roots)
            if path is None or not path.is_file():
                raise auth.InstagramPlatformError("instagram_session_missing", "Instagram session is missing.")
            from instagrapi import Client

            client = Client()
            client.request_timeout = timeout
            client.delay_range = [1, 3]
            client.load_settings(path)
            user_id = int(client.user_info_by_username_v1(username).pk)
            # The paginated convenience wrapper may truncate the returned
            # page or convert parsing errors to EOF. Preserve the raw boundary.
            page = client.private_request(
                f"feed/user/{user_id}/",
                params={"max_id": cursor or "", "count": 33, "rank_token": client.rank_token, "ranked_content": "true"},
            )
            if page.get("status", "ok") != "ok" or not isinstance(page.get("items"), list):
                raise ValueError
            next_cursor = page.get("next_max_id")
            if page.get("more_available") and not next_cursor:
                raise ValueError
            urls = []
            for media in page["items"]:
                code = media.get("code")
                if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", code):
                    raise ValueError
                kind = "reel" if media.get("product_type") == "clips" else "p"
                urls.append(links.instagram_canonical_url(code, kind=kind))
        if next_cursor and (not urls or str(next_cursor) == cursor):
            raise ValueError
        return urls, str(next_cursor) if next_cursor else None
    except auth.InstagramPlatformError:
        raise
    except Exception as exc:
        code = auth.classify_exception(exc, default_code="instagram_account_collect_failed")
        raise auth.InstagramPlatformError(code, "Instagram account feed request failed.") from exc


def get_saved_page(
    *,
    env: Any,
    cwd: Path,
    http_client: Any | None = None,
    session_file: str | None = None,
    cursor: str | None = None,
    amount: int = 50,
    timeout: float = 30.0,
) -> tuple[list[Any], str | None]:
    """Read exactly one saved-feed page and preserve its opaque cursor."""
    path = auth.session_file_path(env=env, cwd=cwd, session_file=session_file)
    if path is None or not path.exists():
        raise auth.InstagramPlatformError("instagram_session_missing", "Instagram saved session is missing.")
    try:
        if hasattr(http_client, "instagram_saved_page"):
            value = http_client.instagram_saved_page(
                session_file=str(path), cursor=cursor, amount=amount, timeout=timeout
            )
            if not isinstance(value, dict):
                raise ValueError("invalid saved-page payload")
            status = str(value.get("status") or "ok")
            if status not in {"ok", "success"}:
                code = str(value.get("error_code") or "instagram_saved_collect_failed")
                raise auth.InstagramPlatformError(code, "Instagram saved-feed request failed.")
            items = value.get("items") or []
            return list(items), str(value["next_cursor"]) if value.get("next_cursor") is not None else None

        from instagrapi import Client

        client = Client()
        client.request_timeout = timeout
        client.delay_range = [1, 3]
        client.load_settings(path)
        medias, next_cursor = client.collection_medias_v1_chunk("saved", max_id=cursor or "")
        # Instagram controls the private feed page size. Truncating here while
        # returning the page cursor would skip the unreturned posts forever.
        return list(medias), str(next_cursor) if next_cursor else None
    except auth.InstagramPlatformError:
        raise
    except Exception as exc:  # pragma: no cover - exercised through fake clients
        code = auth.classify_exception(exc, default_code="instagram_saved_collect_failed")
        raise auth.InstagramPlatformError(
            code,
            "Instagram saved-feed request failed.",
            details={"exception_type": type(exc).__name__},
            cause=exc,
        ) from exc
