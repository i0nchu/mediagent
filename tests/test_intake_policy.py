import hashlib
import io
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from mediagent.core.http import DownloadIntegrityError, HttpResponse, StreamDownloadResult, StreamSizeLimitExceeded, UrllibHttpClient
from mediagent.core.intake_policy import (
    DEFAULT_MAX_AUDIO_BYTES,
    DEFAULT_MAX_DOCUMENT_BYTES,
    DEFAULT_MAX_IMAGE_BYTES,
    DEFAULT_MAX_VIDEO_BYTES,
    GIB,
    MIB,
    DownloadPolicy,
    DownloadPolicyError,
    FailureKind,
    MediaRole,
    classify_failure,
    classify_media_role,
    is_ingestible_role,
    is_retryable_failure,
    select_ingestible_candidates,
)
from mediagent.core.links import (
    DirectMediaResolver,
    LinkSafetyPolicy,
    ResolveRequest,
    SafeURL,
    URLSafetyError,
    stream_download_follow_redirects,
)
from mediagent.core.tooling import ToolContext
from mediagent.tools import link_tools


class _HeadOnlyHttpClient:
    def __init__(self, *, content_type: str, content_length: int) -> None:
        self.content_type = content_type
        self.content_length = content_length

    def head(self, url: str, **kwargs: Any) -> HttpResponse:
        return HttpResponse(
            200,
            {"content-type": self.content_type, "content-length": str(self.content_length)},
            b"",
            url,
        )


class _StubStreamClient:
    def __init__(self, payload: bytes, *, mime_type: str = "video/mp4", redirect_to: str | None = None) -> None:
        self.payload = payload
        self.mime_type = mime_type
        self.redirect_to = redirect_to
        self.calls: list[tuple[str, int, int]] = []

    def stream_to_file(
        self,
        url: str,
        destination: Path,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        max_bytes: int = 1024 * 1024,
        resume_from: int = 0,
        progress_callback: Any = None,
    ) -> StreamDownloadResult:
        self.calls.append((url, max_bytes, resume_from))
        if self.redirect_to and url != self.redirect_to:
            return StreamDownloadResult(302, {"location": self.redirect_to}, url, 0, None, None, False)
        if len(self.payload) > max_bytes:
            raise StreamSizeLimitExceeded(bytes_read=len(self.payload), max_bytes=max_bytes, content_length=len(self.payload))
        destination.parent.mkdir(parents=True, exist_ok=True)
        resumed = resume_from > 0 and destination.is_file() and destination.stat().st_size == resume_from
        if resumed:
            with destination.open("ab") as handle:
                handle.write(self.payload[resume_from:])
        else:
            destination.write_bytes(self.payload)
        if progress_callback:
            progress_callback(len(self.payload), len(self.payload))
        return StreamDownloadResult(
            status_code=206 if resumed else 200,
            headers={"content-type": self.mime_type, "content-length": str(len(self.payload))},
            url=url,
            bytes_written=len(self.payload),
            total_bytes=len(self.payload),
            sha256=hashlib.sha256(self.payload).hexdigest(),
            resumed=resumed,
        )


class MediaClassificationTests(unittest.TestCase):
    def test_classifies_primary_native_preview_thumbnail_and_decorative_roles(self) -> None:
        self.assertEqual(classify_media_role("https://cdn.example.com/media/video.mp4"), MediaRole.PRIMARY)
        self.assertEqual(
            classify_media_role("https://cdn.example.com/photo.jpg", source_hint="telegram_native"),
            MediaRole.NATIVE_ATTACHMENT,
        )
        self.assertEqual(
            classify_media_role("https://cdn.example.com/preview.jpg", source_hint="message_media_webpage"),
            MediaRole.LINK_PREVIEW,
        )
        self.assertEqual(
            classify_media_role("https://cdn.example.com/thumbnails/123.jpg"),
            MediaRole.THUMBNAIL,
        )
        self.assertEqual(
            classify_media_role("https://cdn.example.com/static/apple-touch-icon.png"),
            MediaRole.DECORATIVE,
        )
        self.assertTrue(is_ingestible_role(MediaRole.PRIMARY))
        self.assertTrue(is_ingestible_role(MediaRole.NATIVE_ATTACHMENT))
        self.assertFalse(is_ingestible_role(MediaRole.LINK_PREVIEW))
        self.assertFalse(is_ingestible_role(MediaRole.THUMBNAIL))
        self.assertFalse(is_ingestible_role(MediaRole.DECORATIVE))

    def test_select_ingestible_candidates_drops_previews_and_never_substitutes_image_for_video(self) -> None:
        candidates = [
            {"url": "https://cdn.example.com/favicon.png", "media_type": "photo"},
            {"url": "https://cdn.example.com/thumbnails/clip.jpg", "media_type": "photo"},
            {"url": "https://cdn.example.com/preview.jpg", "media_type": "photo", "source_hint": "link_preview"},
            {"url": "https://cdn.example.com/clip.mp4", "media_type": "video"},
            {"url": "https://cdn.example.com/native.jpg", "media_type": "photo", "source_hint": "native_attachment"},
        ]
        selected = select_ingestible_candidates(candidates)
        self.assertEqual([c["url"] for c in selected], ["https://cdn.example.com/clip.mp4", "https://cdn.example.com/native.jpg"])
        self.assertEqual([c["media_role"] for c in selected], ["primary", "native_attachment"])

        # Preview/image alone cannot satisfy an expected video target.
        video_only = select_ingestible_candidates(
            [{"url": "https://cdn.example.com/cover.jpg", "media_type": "photo"}],
            expected_media_type="video",
        )
        self.assertEqual(video_only, [])


class DownloadPolicyTests(unittest.TestCase):
    def test_default_media_type_limits_and_env_overrides(self) -> None:
        policy = DownloadPolicy.from_env({})
        self.assertEqual(policy.limit_for("video"), DEFAULT_MAX_VIDEO_BYTES)
        self.assertEqual(policy.limit_for("video"), 16 * GIB)
        self.assertEqual(policy.limit_for("photo"), DEFAULT_MAX_IMAGE_BYTES)
        self.assertEqual(policy.limit_for("audio"), DEFAULT_MAX_AUDIO_BYTES)
        self.assertEqual(policy.limit_for("document"), DEFAULT_MAX_DOCUMENT_BYTES)

        custom = DownloadPolicy.from_env(
            {
                "MEDIAGENT_MAX_VIDEO_BYTES": str(20 * GIB),
                "MEDIAGENT_MAX_IMAGE_BYTES": str(64 * MIB),
            },
            provider_overrides={"custom": {"video": 4 * GIB}},
        )
        self.assertEqual(custom.limit_for("video"), 20 * GIB)
        self.assertEqual(custom.limit_for("image"), 64 * MIB)
        self.assertEqual(custom.limit_for("video", provider="custom"), 4 * GIB)

        explicit = DownloadPolicy.from_env({"MEDIAGENT_MAX_VIDEO_BYTES": str(20 * GIB)}, explicit_max_media_bytes=5 * MIB)
        self.assertEqual(explicit.limit_for("video"), 5 * MIB)

    def test_invalid_env_limit_raises_policy_error(self) -> None:
        with self.assertRaises(DownloadPolicyError):
            DownloadPolicy.from_env({"MEDIAGENT_MAX_VIDEO_BYTES": "not-a-number"})
        with self.assertRaises(DownloadPolicyError):
            DownloadPolicy.from_env({"MEDIAGENT_MAX_VIDEO_BYTES": str(1024)})
        with self.assertRaises(DownloadPolicyError):
            DownloadPolicy.from_env({"MEDIAGENT_MAX_VIDEO_BYTES": str(100 * GIB)})

    def test_direct_media_resolver_uses_media_type_limit_for_head_check(self) -> None:
        five_gib = 5 * GIB
        policy = LinkSafetyPolicy(download_policy=DownloadPolicy.from_env({}))
        video_req = ResolveRequest(
            http_client=_HeadOnlyHttpClient(content_type="video/mp4", content_length=five_gib),
            policy=policy,
            host_resolver=lambda _host: ["93.184.216.34"],
        )
        video_res = DirectMediaResolver().resolve(
            SafeURL("https://example.com/movie.mp4", "https://example.com/movie.mp4", "example.com"),
            video_req,
        )
        self.assertEqual(video_res["status"], "resolved")
        self.assertEqual(video_res["media_type"], "video")

        image_req = ResolveRequest(
            http_client=_HeadOnlyHttpClient(content_type="image/jpeg", content_length=five_gib),
            policy=policy,
            host_resolver=lambda _host: ["93.184.216.34"],
        )
        image_res = DirectMediaResolver().resolve(
            SafeURL("https://example.com/huge.jpg", "https://example.com/huge.jpg", "example.com"),
            image_req,
        )
        self.assertEqual(image_res["status"], "skipped")
        self.assertEqual(image_res["skip_reason"], "too_large")
        self.assertEqual(image_res["details"]["max_media_bytes"], DEFAULT_MAX_IMAGE_BYTES)


class StreamingDownloadTests(unittest.TestCase):
    def test_stream_refuses_wrong_ranges_before_appending_and_restarts_on_full_body(self) -> None:
        url = "https://1.1.1.1/video.mp4"
        with TemporaryDirectory() as directory, patch("mediagent.core.http.build_opener") as opener:
            client = UrllibHttpClient()
            dest = Path(directory) / "video.mp4.partial"
            dest.write_bytes(b"aaa")
            for content_range in (None, "bytes 1-3/4", "bytes 3-5/7", "bytes 3-5/*", "bytes 3-6/7"):
                with self.subTest(content_range=content_range):
                    response = io.BytesIO(b"bbb")
                    response.url = url
                    response.status = 206
                    response.headers = {"Content-Length": "3"}
                    if content_range:
                        response.headers["Content-Range"] = content_range
                    opener.return_value.open.return_value = response
                    with self.assertRaises(DownloadIntegrityError):
                        client.stream_to_file(url, dest, resume_from=3)
                    self.assertEqual(dest.read_bytes(), b"aaa")

            response = io.BytesIO(b"complete")
            response.url = url
            response.status = 200
            response.headers = {"Content-Length": "8"}
            opener.return_value.open.return_value = response
            result = client.stream_to_file(url, dest, resume_from=3)
            self.assertFalse(result.resumed)
            self.assertEqual(dest.read_bytes(), b"complete")

    def test_short_stream_does_not_replace_a_managed_file(self) -> None:
        url = "https://1.1.1.1/video.mp4"
        with TemporaryDirectory() as directory, patch("mediagent.core.http.build_opener") as opener:
            target = Path(directory) / "video.mp4"
            target.write_bytes(b"original")
            context = ToolContext.from_env(env={"MEDIAGENT_LIBRARY_DIR": directory}, cwd=target.parent)
            response = io.BytesIO(b"abc")
            response.url = url
            response.status = 200
            response.headers = {"Content-Type": "video/mp4", "Content-Length": "9"}
            opener.return_value.open.return_value = response
            result = link_tools._download_file_safely(
                context, {}, url=url, target_path=target, overwrite=True, expected_mime_prefix="video/",
            )
            self.assertFalse(result.is_success)
            self.assertEqual(result.error.code, "download_validation_failed")
            self.assertEqual(target.read_bytes(), b"original")
            self.assertFalse(target.with_suffix(".mp4.partial").exists())

    def test_urllib_stream_to_file_supports_chunked_progress_resume_and_size_limit(self) -> None:
        payload = b"0123456789abcdef" * 1024  # 16 KiB

        class _RangeHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                range_header = self.headers.get("Range")
                if range_header and range_header.startswith("bytes="):
                    start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
                    part = payload[start:]
                    self.send_response(206)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                    self.send_header("Content-Length", str(len(part)))
                    self.end_headers()
                    self.wfile.write(part)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/clip.mp4"
            client = UrllibHttpClient()
            with TemporaryDirectory() as directory:
                dest = Path(directory) / "clip.mp4.partial"
                progress: list[tuple[int, int | None]] = []
                full_res = client.stream_to_file(
                    url,
                    dest,
                    max_bytes=len(payload),
                    chunk_size=4096,
                    progress_callback=lambda done, total: progress.append((done, total)),
                )
                self.assertEqual(full_res.status_code, 200)
                self.assertFalse(full_res.resumed)
                self.assertEqual(full_res.bytes_written, len(payload))
                self.assertEqual(full_res.sha256, hashlib.sha256(payload).hexdigest())
                self.assertEqual(dest.read_bytes(), payload)
                self.assertGreaterEqual(len(progress), 4)

                # Simulate interrupted partial file and resume with Range: bytes=4096-
                dest.write_bytes(payload[:4096])
                resumed_res = client.stream_to_file(url, dest, max_bytes=len(payload), resume_from=4096, chunk_size=4096)
                self.assertEqual(resumed_res.status_code, 206)
                self.assertTrue(resumed_res.resumed)
                self.assertEqual(resumed_res.bytes_written, len(payload))
                self.assertEqual(resumed_res.sha256, hashlib.sha256(payload).hexdigest())
                self.assertEqual(dest.read_bytes(), payload)

                # Enforce strict byte limit without buffering oversized files.
                over_dest = Path(directory) / "over.mp4.partial"
                with self.assertRaises(StreamSizeLimitExceeded):
                    client.stream_to_file(url, over_dest, max_bytes=len(payload) - 1, chunk_size=4096)
        finally:
            server.shutdown()
            server.server_close()

    def test_stream_download_follow_redirects_and_safe_link_download_integration(self) -> None:
        payload = b"streamed-video-bytes"
        client = _StubStreamClient(payload, redirect_to="https://1.1.1.1/final/clip.mp4")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "library" / "clip.mp4"
            req = ResolveRequest(http_client=client, policy=LinkSafetyPolicy(download_policy=DownloadPolicy.from_env({})))
            res, final_url = stream_download_follow_redirects(
                "https://1.1.1.1/redirect",
                target.with_name("clip.mp4.partial"),
                request=req,
                max_bytes=1024,
            )
            self.assertEqual(final_url, "https://1.1.1.1/final/clip.mp4")
            self.assertEqual(res.bytes_written, len(payload))

            # Reject redirect to unsafe loopback address.
            unsafe_client = _StubStreamClient(payload, redirect_to="http://127.0.0.1/secret.mp4")
            with self.assertRaises(URLSafetyError):
                stream_download_follow_redirects(
                    "https://1.1.1.1/redirect",
                    target.with_name("bad.partial"),
                    request=ResolveRequest(http_client=unsafe_client),
                    max_bytes=1024,
                )

            # End-to-end _download_file_safely uses streaming path & atomic rename.
            context = ToolContext(
                cwd=root,
                env={},
                dry_run=False,
                run_id="stream-test",
                data_dir=root / "data",
                library_dir=root / "library",
                db_path=root / "data" / "mediagent.sqlite3",
                http_client=_StubStreamClient(payload),
            )
            dl_result = link_tools._download_file_safely(
                context,
                {},
                url="https://1.1.1.1/clip.mp4",
                headers={},
                target_path=target,
                overwrite=True,
                expected_mime_prefix="video/",
                media_type="video",
            )
            self.assertTrue(dl_result.is_success, dl_result.to_dict())
            self.assertEqual(target.read_bytes(), payload)
            self.assertEqual(dl_result.data["policy_limit_bytes"], DEFAULT_MAX_VIDEO_BYTES)
            self.assertEqual(dl_result.data["checksum"], f"sha256:{hashlib.sha256(payload).hexdigest()}")


class FailureTaxonomyTests(unittest.TestCase):
    def test_failure_classification_separates_retryable_from_terminal_errors(self) -> None:
        self.assertEqual(classify_failure("download_failed").kind, FailureKind.TRANSIENT_NETWORK)
        self.assertTrue(is_retryable_failure("download_failed"))
        self.assertTrue(is_retryable_failure("rate_limited"))

        auth = classify_failure("x_post_requires_auth")
        self.assertEqual(auth.kind, FailureKind.AUTH_REQUIRED)
        self.assertFalse(auth.retryable)
        self.assertTrue(auth.user_action_required)

        policy = classify_failure("too_large")
        self.assertEqual(policy.kind, FailureKind.POLICY_LIMIT)
        self.assertFalse(policy.retryable)

        unsupported = classify_failure("unsupported_media_type")
        self.assertEqual(unsupported.kind, FailureKind.UNSUPPORTED_MEDIA)
        self.assertFalse(unsupported.retryable)


if __name__ == "__main__":
    unittest.main()
