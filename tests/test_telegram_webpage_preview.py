import asyncio
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from telethon.tl import types
from telethon.tl.custom.message import Message

from mediagent.core import db, link_delivery_jobs
from mediagent.core.http import HttpResponse
from mediagent.core.tooling import ToolContext
from mediagent.platforms.telegram import auth as telegram_auth
from mediagent.platforms.telegram import client as telegram_client
from mediagent.tools.defaults import create_default_registry


NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def _tl_photo(photo_id: int = 9001) -> types.Photo:
    return types.Photo(
        id=photo_id,
        access_hash=0,
        file_reference=b"",
        date=NOW,
        sizes=[],
        dc_id=1,
    )


def _tl_document(
    document_id: int = 9002,
    *,
    mime_type: str = "video/mp4",
    size: int = 2048,
    attributes: list[Any] | None = None,
) -> types.Document:
    return types.Document(
        id=document_id,
        access_hash=0,
        file_reference=b"",
        date=NOW,
        mime_type=mime_type,
        size=size,
        dc_id=1,
        attributes=attributes or [],
    )


def _tl_user_entity(user_id: int = 42, username: str = "media_user") -> types.User:
    return types.User(id=user_id, is_self=True, first_name="Media", last_name="User", username=username)


def _tl_channel_entity(channel_id: int = 777, username: str = "source_chan", title: str = "Source Channel") -> types.Channel:
    return types.Channel(
        id=channel_id,
        title=title,
        photo=types.ChatPhotoEmpty(),
        date=NOW,
        broadcast=True,
        username=username,
    )


def _tl_webpage_message(
    message_id: int,
    text: str,
    *,
    photo: types.Photo | None = None,
    document: types.Document | None = None,
    fwd_from: types.MessageFwdHeader | None = None,
) -> Message:
    page = types.WebPage(
        id=message_id + 1000,
        url="https://1.1.1.1/watch/fixture",
        display_url="1.1.1.1",
        hash=0,
        photo=photo,
        document=document,
    )
    return Message(
        id=message_id,
        peer_id=types.PeerUser(42),
        date=NOW,
        message=text,
        media=types.MessageMediaWebPage(webpage=page),
        fwd_from=fwd_from,
    )


def _tl_native_photo_message(
    message_id: int,
    text: str = "",
    *,
    photo_id: int = 5001,
    grouped_id: int | None = None,
) -> Message:
    return Message(
        id=message_id,
        peer_id=types.PeerUser(42),
        date=NOW,
        message=text,
        media=types.MessageMediaPhoto(photo=_tl_photo(photo_id)),
        grouped_id=grouped_id,
    )


class _StubTelethonSession:
    def __init__(
        self,
        *,
        entities: dict[Any, Any],
        messages_by_entity_id: dict[int, list[Message]],
        download_bytes_by_msg_id: dict[int, bytes] | None = None,
    ) -> None:
        self.entities = entities
        self.messages_by_entity_id = messages_by_entity_id
        self.download_bytes_by_msg_id = download_bytes_by_msg_id or {}
        self.download_calls: list[int] = []

    async def get_entity(self, selector: Any) -> Any:
        if selector in self.entities:
            return self.entities[selector]
        raise ValueError(f"Unknown selector: {selector}")

    async def iter_messages(self, entity: Any, *, min_id: int = 0, limit: int | None = None, reverse: bool = True):
        messages = [
            msg
            for msg in self.messages_by_entity_id.get(entity.id, [])
            if int(msg.id) > int(min_id or 0)
        ]
        messages.sort(key=lambda msg: int(msg.id), reverse=not reverse)
        if limit is not None:
            messages = messages[:limit]
        for msg in messages:
            yield msg

    async def get_messages(self, entity: Any, *, ids: list[int]) -> list[Message | None]:
        by_id = {int(msg.id): msg for msg in self.messages_by_entity_id.get(entity.id, [])}
        return [by_id.get(int(msg_id)) for msg_id in ids]

    async def download_media(self, raw_message: Any, *, file: str, progress_callback: Any = None) -> str:
        msg_id = int(raw_message.id)
        self.download_calls.append(msg_id)
        payload = self.download_bytes_by_msg_id[msg_id]
        target = Path(file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        if progress_callback:
            progress_callback(len(payload), len(payload))
        return str(target)


class _HybridTelethonAndHttpClient(telegram_client.TelethonTelegramClient):
    """Real TelethonTelegramClient with a stubbed Telethon transport and offline HTTP responses."""

    def __init__(
        self,
        config: telegram_auth.TelegramConfig,
        session: _StubTelethonSession,
        *,
        external_mode: str = "success",
    ) -> None:
        super().__init__(config)
        self._session = session
        self.external_mode = external_mode

    @asynccontextmanager
    async def _connected_client(self, config: telegram_auth.TelegramConfig):
        yield self._session

    def head(self, url: str, **kwargs: Any) -> HttpResponse:
        if self.external_mode == "timeout":
            raise TimeoutError("synthetic external timeout")
        return HttpResponse(200, {"content-type": "video/mp4", "content-length": "14"}, b"", url)

    def get_limited(self, url: str, **kwargs: Any) -> HttpResponse:
        if self.external_mode in {"timeout", "download_failed"}:
            raise TimeoutError("synthetic external download failure")
        return HttpResponse(200, {"content-type": "video/mp4"}, b"external-video", url)


def _asset_count(db_path: Path) -> int:
    connection = db.connect(db_path)
    try:
        row = connection.execute("SELECT COUNT(*) AS total FROM assets").fetchone()
        return int(row["total"]) if row else 0
    finally:
        connection.close()


def _build_context(directory: str, client: Any) -> tuple[ToolContext, Path, Path]:
    root = Path(directory)
    data_dir = root / "data"
    library_dir = root / "library"
    db_path = data_dir / "mediagent.sqlite3"
    session_path = data_dir / "telegram.session"
    data_dir.mkdir(parents=True, exist_ok=True)
    session_path.write_bytes(b"session")
    context = ToolContext(
        cwd=root,
        env={
            "MEDIAGENT_DATA_DIR": str(data_dir),
            "MEDIAGENT_LIBRARY_DIR": str(library_dir),
            "MEDIAGENT_DB_PATH": str(db_path),
            "TELEGRAM_API_ID": "123456",
            "TELEGRAM_API_HASH": "test-api-hash",
            "TELEGRAM_SESSION_PATH": str(session_path),
            "MEDIAGENT_TELEGRAM_INBOX_CHAT": "saved_messages",
        },
        dry_run=False,
        run_id="test-webpage-preview",
        data_dir=data_dir,
        library_dir=library_dir,
        db_path=db_path,
        http_client=client,
    )
    return context, library_dir, db_path


class TelegramWebPagePreviewTests(unittest.TestCase):
    def test_tl_webpage_preview_photo_and_document_are_not_native_media(self) -> None:
        photo = _tl_photo(9001)
        doc = _tl_document(
            9002,
            mime_type="video/mp4",
            attributes=[types.DocumentAttributeVideo(duration=12, w=640, h=360)],
        )
        photo_msg = _tl_webpage_message(10, "https://1.1.1.1/watch/a", photo=photo)
        doc_msg = _tl_webpage_message(11, "https://1.1.1.1/watch/b", document=doc)
        entity = _tl_user_entity()

        # Verify Telethon's convenience properties really do surface web preview media.
        self.assertIs(photo_msg.photo, photo)
        self.assertIs(doc_msg.document, doc)

        self.assertIsNone(telegram_client._media_to_dict(photo_msg))
        self.assertIsNone(telegram_client._media_to_dict(doc_msg))

        photo_dict = telegram_client._message_to_dict(photo_msg, entity=entity)
        doc_dict = telegram_client._message_to_dict(doc_msg, entity=entity)
        self.assertEqual(photo_dict["media"], [])
        self.assertEqual(photo_dict["text"], "https://1.1.1.1/watch/a")
        self.assertEqual(doc_dict["media"], [])
        self.assertEqual(doc_dict["text"], "https://1.1.1.1/watch/b")

    def test_tl_empty_media_and_service_chat_edit_photo_are_ignored(self) -> None:
        empty_photo_msg = Message(
            id=12,
            peer_id=types.PeerUser(42),
            date=NOW,
            message="",
            media=types.MessageMediaPhoto(photo=types.PhotoEmpty(id=1)),
        )
        empty_doc_msg = Message(
            id=13,
            peer_id=types.PeerUser(42),
            date=NOW,
            message="",
            media=types.MessageMediaDocument(document=types.DocumentEmpty(id=2)),
        )
        service_msg = types.MessageService(
            id=14,
            peer_id=types.PeerUser(42),
            date=NOW,
            action=types.MessageActionChatEditPhoto(photo=_tl_photo(9003)),
        )
        self.assertIsNone(telegram_client._media_to_dict(empty_photo_msg))
        self.assertIsNone(telegram_client._media_to_dict(empty_doc_msg))
        self.assertIsNone(telegram_client._media_to_dict(service_msg))

    def test_tl_native_photo_video_audio_and_document_are_preserved(self) -> None:
        photo_msg = _tl_native_photo_message(20, "https://1.1.1.1/video.mp4", photo_id=501)
        video_msg = Message(
            id=21,
            peer_id=types.PeerUser(42),
            date=NOW,
            message="clip https://1.1.1.1/extra.mp4",
            media=types.MessageMediaDocument(
                document=_tl_document(
                    502,
                    mime_type="video/mp4",
                    size=4096,
                    attributes=[
                        types.DocumentAttributeVideo(duration=5, w=1280, h=720),
                        types.DocumentAttributeFilename(file_name="clip.mp4"),
                    ],
                )
            ),
        )
        audio_msg = Message(
            id=22,
            peer_id=types.PeerUser(42),
            date=NOW,
            message="",
            media=types.MessageMediaDocument(
                document=_tl_document(
                    503,
                    mime_type="audio/mpeg",
                    size=1024,
                    attributes=[
                        types.DocumentAttributeAudio(duration=30),
                        types.DocumentAttributeFilename(file_name="track.mp3"),
                    ],
                )
            ),
        )
        doc_msg = Message(
            id=23,
            peer_id=types.PeerUser(42),
            date=NOW,
            message="",
            media=types.MessageMediaDocument(
                document=_tl_document(
                    504,
                    mime_type="image/png",
                    size=512,
                    attributes=[types.DocumentAttributeFilename(file_name="raw.png")],
                )
            ),
        )

        self.assertEqual(
            telegram_client._media_to_dict(photo_msg),
            {"id": 501, "kind": "photo", "mime_type": "image/jpeg"},
        )
        self.assertEqual(
            telegram_client._media_to_dict(video_msg),
            {"id": 502, "kind": "video", "mime_type": "video/mp4", "file_name": "clip.mp4", "size_bytes": 4096},
        )
        self.assertEqual(
            telegram_client._media_to_dict(audio_msg),
            {"id": 503, "kind": "audio", "mime_type": "audio/mpeg", "file_name": "track.mp3", "size_bytes": 1024},
        )
        self.assertEqual(
            telegram_client._media_to_dict(doc_msg),
            {"id": 504, "kind": "document", "mime_type": "image/png", "file_name": "raw.png", "size_bytes": 512},
        )

    def test_download_media_rejects_webpage_preview_directly(self) -> None:
        with TemporaryDirectory() as directory:
            me = _tl_user_entity()
            preview_msg = _tl_webpage_message(10, "https://1.1.1.1/watch.mp4", photo=_tl_photo(9001))
            session = _StubTelethonSession(entities={42: me}, messages_by_entity_id={42: [preview_msg]})
            config = telegram_auth.TelegramConfig(api_id=123456, api_hash="hash", session_path=Path(directory) / "s", phone_number=None)
            client = _HybridTelethonAndHttpClient(config, session)

            with self.assertRaises(telegram_client.TelegramClientError):
                asyncio.run(
                    client.telegram_download_media(
                        config,
                        download_ref={"chat_id": "42", "message_id": "10", "media_id": "9001"},
                        partial_path=str(Path(directory) / "out.jpg.partial"),
                        timeout_seconds=5.0,
                    )
                )
            self.assertEqual(session.download_calls, [])

    def test_inbox_sync_url_with_webpage_preview_downloads_only_external_media(self) -> None:
        with TemporaryDirectory() as directory:
            me = _tl_user_entity()
            preview_msg = _tl_webpage_message(10, "https://1.1.1.1/video.mp4", photo=_tl_photo(9001))
            session = _StubTelethonSession(entities={"me": me, 42: me}, messages_by_entity_id={42: [preview_msg]})
            config = telegram_auth.TelegramConfig(api_id=123456, api_hash="hash", session_path=Path(directory) / "s", phone_number=None)
            client = _HybridTelethonAndHttpClient(config, session, external_mode="success")
            context, library_dir, db_path = _build_context(directory, client)

            result = asyncio.run(
                create_default_registry().run("telegram.inbox.sync", {"chat": "saved_messages", "attempts": 1}, context)
            )
            self.assertTrue(result.is_success, result.to_dict())
            self.assertEqual(session.download_calls, [])
            self.assertEqual(result.data["summary"]["direct_downloaded"], 0)
            self.assertEqual(result.data["summary"]["link_downloaded"], 1)
            self.assertEqual(result.data["summary"]["links_succeeded"], 1)

            saved_files = [p for p in library_dir.rglob("*") if p.is_file()]
            self.assertEqual(len(saved_files), 1)
            self.assertEqual(saved_files[0].suffix, ".mp4")
            self.assertEqual(_asset_count(db_path), 1)
            self.assertEqual(len(result.data["asset_ids"]), 1)

    def test_inbox_sync_url_with_webpage_preview_and_external_failure_leaves_no_preview_asset(self) -> None:
        with TemporaryDirectory() as directory:
            me = _tl_user_entity()
            preview_msg = _tl_webpage_message(10, "https://1.1.1.1/video.mp4", photo=_tl_photo(9001))
            session = _StubTelethonSession(entities={"me": me, 42: me}, messages_by_entity_id={42: [preview_msg]})
            config = telegram_auth.TelegramConfig(api_id=123456, api_hash="hash", session_path=Path(directory) / "s", phone_number=None)
            client = _HybridTelethonAndHttpClient(config, session, external_mode="download_failed")
            context, library_dir, db_path = _build_context(directory, client)

            result = asyncio.run(
                create_default_registry().run("telegram.inbox.sync", {"chat": "saved_messages", "attempts": 1}, context)
            )
            self.assertTrue(result.is_success, result.to_dict())
            self.assertEqual(session.download_calls, [])
            self.assertEqual(result.data["summary"]["direct_downloaded"], 0)
            self.assertEqual(result.data["summary"]["links_succeeded"], 0)
            self.assertEqual(link_delivery_jobs.summary(db_path)["deferred"], 1)
            self.assertEqual([p for p in library_dir.rglob("*") if p.is_file()], [])
            self.assertEqual(_asset_count(db_path), 0)
            self.assertEqual(result.data["asset_ids"], [])

    def test_inbox_sync_native_photo_with_caption_url_keeps_both(self) -> None:
        with TemporaryDirectory() as directory:
            me = _tl_user_entity()
            native_msg = _tl_native_photo_message(10, "https://1.1.1.1/video.mp4", photo_id=5001)
            session = _StubTelethonSession(
                entities={"me": me, 42: me, "media_user": me},
                messages_by_entity_id={42: [native_msg]},
                download_bytes_by_msg_id={10: b"native-jpeg-bytes"},
            )
            config = telegram_auth.TelegramConfig(api_id=123456, api_hash="hash", session_path=Path(directory) / "s", phone_number=None)
            client = _HybridTelethonAndHttpClient(config, session, external_mode="success")
            context, library_dir, db_path = _build_context(directory, client)

            result = asyncio.run(
                create_default_registry().run("telegram.inbox.sync", {"chat": "saved_messages", "attempts": 1}, context)
            )
            self.assertTrue(result.is_success, result.to_dict())
            self.assertEqual(session.download_calls, [10])
            self.assertEqual(result.data["summary"]["direct_downloaded"], 1)
            self.assertEqual(result.data["summary"]["link_downloaded"], 1)
            self.assertEqual(_asset_count(db_path), 2)
            self.assertEqual(len(result.data["asset_ids"]), 2)
            self.assertEqual(sorted(p.suffix for p in library_dir.rglob("*") if p.is_file()), [".jpg", ".mp4"])

    def test_forwarded_nested_link_album_cursor_and_repeat_sync_regression(self) -> None:
        with TemporaryDirectory() as directory:
            me = _tl_user_entity()
            channel = _tl_channel_entity()
            fwd_preview = _tl_webpage_message(
                10,
                "https://1.1.1.1/fwd-video.mp4",
                photo=_tl_photo(9101),
                fwd_from=types.MessageFwdHeader(date=NOW, from_id=types.PeerChannel(channel.id), channel_post=88),
            )
            nested_link_msg = Message(
                id=11,
                peer_id=types.PeerUser(42),
                date=NOW,
                message="check https://t.me/source_chan/89",
            )
            album_1 = _tl_native_photo_message(12, "album", photo_id=6001, grouped_id=700)
            album_2 = _tl_native_photo_message(13, "", photo_id=6002, grouped_id=700)

            linked_channel_msg = _tl_webpage_message(
                89,
                "https://1.1.1.1/nested-video.mp4",
                photo=_tl_photo(9102),
            )
            linked_channel_msg.peer_id = types.PeerChannel(channel.id)

            session = _StubTelethonSession(
                entities={"me": me, 42: me, "media_user": me, "source_chan": channel, channel.id: channel},
                messages_by_entity_id={
                    42: [fwd_preview, nested_link_msg, album_1, album_2],
                    channel.id: [linked_channel_msg],
                },
                download_bytes_by_msg_id={12: b"album-photo-1", 13: b"album-photo-2"},
            )
            config = telegram_auth.TelegramConfig(api_id=123456, api_hash="hash", session_path=Path(directory) / "s", phone_number=None)
            client = _HybridTelethonAndHttpClient(config, session, external_mode="success")
            context, _, db_path = _build_context(directory, client)

            with patch.object(
                client,
                "get_limited",
                side_effect=lambda url, **kw: HttpResponse(200, {"content-type": "video/mp4"}, f"video:{url}".encode(), url),
            ):
                first = asyncio.run(
                    create_default_registry().run("telegram.inbox.sync", {"chat": "saved_messages", "attempts": 1}, context)
                )
            self.assertTrue(first.is_success, first.to_dict())
            # Only the 2 native album photos were downloaded from Telegram (neither web preview was).
            self.assertEqual(session.download_calls, [12, 13])
            self.assertEqual(first.data["summary"]["direct_downloaded"], 2)
            self.assertEqual(first.data["summary"]["link_downloaded"], 2)
            self.assertEqual(first.data["summary"]["links_succeeded"], 2)
            self.assertEqual(
                db.get_sync_cursor(db_path, platform="telegram", cursor_name="inbox:saved_messages")["cursor_value"],
                "13",
            )

            # Repeat sync is idempotent and performs no additional downloads.
            second = asyncio.run(
                create_default_registry().run("telegram.inbox.sync", {"chat": "saved_messages", "attempts": 1}, context)
            )
            self.assertTrue(second.is_success, second.to_dict())
            self.assertEqual(session.download_calls, [12, 13])
            self.assertEqual(second.data["summary"]["direct_downloaded"], 0)
            self.assertEqual(second.data["summary"]["link_downloaded"], 0)


if __name__ == "__main__":
    unittest.main()
