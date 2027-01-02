import asyncio
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from mediagent.core import db
from mediagent.core.providers import default_provider_registry
from mediagent.core.subscriptions import (
    SubscriptionError,
    SubscriptionExecutionResult,
    create_subscription,
    delete_subscription,
    execute_subscription,
    get_subscription,
    list_due_subscriptions,
    list_subscription_runs,
    list_subscriptions,
    normalize_target,
    recover_interrupted_runs,
    update_subscription,
)
from mediagent.core.tooling import ToolContext, ToolResult
from mediagent.platforms.instagram import auth, client
from mediagent.tools.defaults import create_default_registry


class SubscriptionEngineTests(unittest.TestCase):
    def test_reject_wrong_host_wrong_target_and_nested_credentials(self) -> None:
        for provider, kind, target in (
            ("instagram", "account", "https://example.invalid/user/"),
            ("instagram", "account", "https://a@instagram.com/user/"),
            ("instagram", "account", "https://instagram.com/p/post/"),
            ("jmcomic", "work", "https://example.invalid/album/42/"),
            ("jmcomic", "work", "https://18comic.vip/photo/42/"),
            ("instagram", "work", "anything"),
            ("jmcomic", "favorites", ""),
        ):
            with self.subTest(provider=provider, kind=kind, target=target), self.assertRaises(SubscriptionError):
                normalize_target(provider, kind, target)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            with self.assertRaises(SubscriptionError):
                create_subscription(
                    path, provider="instagram", target_kind="favorites", target="",
                    options={"nested": [{"api_key": "private"}]},
                )
            self.assertFalse(path.exists())

    def test_reentrant_recovered_and_deleted_runs_cannot_commit_stale_cursors(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            sub = create_subscription(path, provider="instagram", target_kind="account", target="@test")
            sub_id = sub["id"]

            async def fresh(_sub):
                return SubscriptionExecutionResult(succeeded=True, next_cursor="new")

            async def interrupted(_sub):
                self.assertEqual(list_due_subscriptions(path), [])
                with self.assertRaises(SubscriptionError) as busy:
                    await execute_subscription(path, sub_id, executor=fresh)
                self.assertEqual(busy.exception.code, "subscription_running")
                self.assertEqual(recover_interrupted_runs(path), 1)
                self.assertEqual(recover_interrupted_runs(path), 0)
                await execute_subscription(path, sub_id, executor=fresh)
                return SubscriptionExecutionResult(succeeded=True, next_cursor="old")

            with self.assertRaises(SubscriptionError) as lost:
                asyncio.run(execute_subscription(path, sub_id, executor=interrupted))
            self.assertEqual(lost.exception.code, "subscription_run_lost")
            self.assertEqual(get_subscription(path, sub_id)["cursor_value"], "new")
            self.assertEqual({run["status"] for run in list_subscription_runs(path, sub_id)}, {"failed", "succeeded"})

            async def removed(_sub):
                delete_subscription(path, sub_id)
                return SubscriptionExecutionResult(succeeded=True, next_cursor="stale")

            with self.assertRaises(SubscriptionError) as missing:
                asyncio.run(execute_subscription(path, sub_id, executor=removed))
            self.assertEqual(missing.exception.code, "subscription_not_found")
            self.assertEqual(list_subscription_runs(path, sub_id), [])

    def test_scheduled_run_rechecks_enabled_state_and_cancellation_clears_running(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            sub = create_subscription(path, provider="instagram", target_kind="favorites", target="")
            sub_id = sub["id"]
            update_subscription(path, sub_id, enabled=False)
            executor = AsyncMock(side_effect=asyncio.CancelledError())
            with self.assertRaises(SubscriptionError) as not_due:
                asyncio.run(execute_subscription(path, sub_id, executor=executor, due_only=True))
            self.assertEqual(not_due.exception.code, "subscription_not_due")
            executor.assert_not_called()
            self.assertEqual(list_subscription_runs(path, sub_id), [])
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(execute_subscription(path, sub_id, executor=executor))
            after = get_subscription(path, sub_id)
            self.assertEqual(after["last_status"], "failed")
            self.assertEqual(after["last_error_code"], "subscription_interrupted")
            self.assertIsNone(after["cursor_value"])

    def test_account_adapter_uses_configured_session_and_rejects_incomplete_pages(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = root / "session.json"
            session.write_text("{}")
            kwargs = dict(
                env={"INSTAGRAM_SESSION_FILE": str(session)}, cwd=root,
                http_client=None, allowed_roots=[root], cursor="page1",
            )
            with patch("instagrapi.Client") as factory:
                api = factory.return_value
                api.user_info_by_username_v1.return_value.pk = 321
                api.private_request.return_value = {
                    "items": [{"code": "AB1"}, {"code": "CD2", "product_type": "clips"}],
                    "next_max_id": "page2",
                }
                urls, cursor = client.get_account_page("test", **kwargs)
                api.load_settings.assert_called_once_with(session)
                self.assertEqual(api.private_request.call_args.args, ("feed/user/321/",))
                self.assertEqual(api.private_request.call_args.kwargs["params"]["max_id"], "page1")
                self.assertEqual(urls, ["https://www.instagram.com/p/AB1/", "https://www.instagram.com/reel/CD2/"])
                self.assertEqual(cursor, "page2")
                for page in (
                    {"items": [{"code": "AB1"}], "next_max_id": "page1"},
                    {"items": [{"code": "AB1"}], "more_available": True},
                    {"items": [{"code": "AB1"}, {}], "next_max_id": "page2"},
                ):
                    api.private_request.return_value = page
                    with self.assertRaises(auth.InstagramPlatformError):
                        client.get_account_page("test", **kwargs)

    def test_favorites_uses_its_own_cursor_and_resumes_the_failed_page(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "state.db"
            session = root / "session.json"
            session.write_text("{}")
            calls = []

            class Feed:
                def instagram_saved_page(self, *, cursor, **kwargs):
                    calls.append(cursor)
                    if len(calls) == 1:
                        return {"items": [], "next_cursor": "page2"}
                    if len(calls) == 2:
                        return {"status": "error"}
                    return {"items": []}

            sub = create_subscription(path, provider="instagram", target_kind="favorites", target="")
            ctx = ToolContext(
                cwd=root, env={"INSTAGRAM_SESSION_FILE": str(session)}, db_path=path,
                data_dir=root, run_id="test", dry_run=False, http_client=Feed(),
            )
            tools = create_default_registry()
            for status in (True, False, True):
                run = asyncio.run(tools.run("subscription.run", {"subscription_id": sub["id"]}, ctx))
                self.assertEqual(run.is_success, status, run.error)
            self.assertEqual(calls, [None, "page2", "page2"])
            self.assertEqual(get_subscription(path, sub["id"])["cursor_value"], "")
            self.assertIsNone(db.get_sync_cursor(path, platform="instagram", cursor_name="saved"))

    def test_account_failed_ingest_preserves_cursor_and_success_at_end_restarts_scan(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "state.db"
            sub = create_subscription(path, provider="instagram", target_kind="account", target="@test")
            ctx = ToolContext(cwd=root, env={}, db_path=path, data_dir=root, run_id="test", dry_run=False)
            tools = create_default_registry()
            args = {"subscription_id": sub["id"]}

            def run():
                return asyncio.run(tools.run("subscription.run", args, ctx))

            urls = ["https://www.instagram.com/p/AB1/"]
            with (
                patch.object(client, "get_account_page", side_effect=[(urls, "next"), (urls, None), (urls, None)]),
                patch("mediagent.tools.defaults.create_default_registry") as registry,
            ):
                ok = ToolResult.success({"summary": {"downloaded": 1}})
                registry.return_value.run = AsyncMock(side_effect=[ok, ToolResult.failure("unavailable", "Failed"), ok])
                self.assertTrue(run().is_success)
                self.assertEqual(get_subscription(path, sub["id"])["cursor_value"], "next")
                failure = run()
                self.assertFalse(failure.is_success)
                self.assertEqual(failure.data["runs"][0]["run"]["status"], "failed")
                self.assertEqual(get_subscription(path, sub["id"])["cursor_value"], "next")
                self.assertTrue(run().is_success)
                self.assertEqual(get_subscription(path, sub["id"])["cursor_value"], "")

    def test_target_normalization_for_instagram_jmcomic_and_favorites(self) -> None:
        ig_at = normalize_target("instagram", "account", "@Creator.One")
        ig_url = normalize_target("instagram", "account", "https://www.instagram.com/Creator.One/")
        self.assertEqual(ig_at.target_id, "creator.one")
        self.assertEqual(ig_url.target_id, "creator.one")
        self.assertEqual(ig_at.source_url, "https://www.instagram.com/creator.one/")

        jm_id = normalize_target("jmcomic", "work", "422866")
        jm_url = normalize_target("jmcomic", "work", "https://18comic.vip/album/422866/some-title")
        self.assertEqual(jm_id.target_id, "422866")
        self.assertEqual(jm_url.target_id, "422866")
        self.assertEqual(jm_id.source_url, "https://18comic.vip/album/422866/")

        fav = normalize_target("instagram", "favorites", "")
        self.assertEqual(fav.target_id, "favorites")

        with self.assertRaises(SubscriptionError):
            normalize_target("jmcomic", "work", "not-a-comic-id")
        with self.assertRaises(SubscriptionError):
            normalize_target("instagram", "invalid_kind", "foo")

    def test_crud_duplicate_guard_due_scheduling_and_schema_idempotence(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "mediagent.sqlite3"
            first_init = db.initialize_database(db_path)
            second_init = db.initialize_database(db_path)
            self.assertEqual(first_init["schema_version"], db.SCHEMA_VERSION)
            self.assertFalse(second_init["migrated"])

            t0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
            sub = create_subscription(
                db_path,
                provider="instagram",
                target_kind="account",
                target="@Artist_A",
                interval_seconds=1800,
                now=t0,
            )
            self.assertEqual(sub["target_id"], "artist_a")
            self.assertEqual(len(list_subscriptions(db_path)), 1)
            self.assertEqual(len(list_due_subscriptions(db_path, now=t0)), 1)

            with self.assertRaises(SubscriptionError) as dup:
                create_subscription(
                    db_path,
                    provider="instagram",
                    target_kind="account",
                    target="https://www.instagram.com/Artist_A/",
                    now=t0,
                )
            self.assertEqual(dup.exception.code, "subscription_exists")

            updated = update_subscription(db_path, sub["id"], enabled=False, interval_seconds=900, now=t0)
            self.assertFalse(updated["enabled"])
            self.assertEqual(updated["interval_seconds"], 900)
            self.assertEqual(list_due_subscriptions(db_path, now=t0), [])

            delete_subscription(db_path, sub["id"])
            self.assertEqual(list_subscriptions(db_path), [])

    def test_execute_subscription_cursor_safety_and_disabled_provider_skip(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "mediagent.sqlite3"
            db.initialize_database(db_path)
            t0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
            sub = create_subscription(
                db_path,
                provider="jmcomic",
                target_kind="work",
                target="422866",
                interval_seconds=600,
                now=t0,
            )

            # Successful run advances cursor and pushes next_run_at forward.
            async def ok_exec(_s: dict) -> SubscriptionExecutionResult:
                return SubscriptionExecutionResult(
                    succeeded=True,
                    items_discovered=3,
                    items_downloaded=2,
                    items_suppressed=1,
                    next_cursor="chap-10",
                )

            after_ok, run_ok = asyncio.run(execute_subscription(db_path, sub["id"], executor=ok_exec, now=t0))
            self.assertEqual(after_ok["cursor_value"], "chap-10")
            self.assertEqual(after_ok["last_status"], "succeeded")
            self.assertEqual(run_ok["items_suppressed"], 1)
            self.assertEqual(list_due_subscriptions(db_path, now=t0 + timedelta(seconds=300)), [])
            self.assertEqual(len(list_due_subscriptions(db_path, now=t0 + timedelta(seconds=600))), 1)

            # Failed run MUST NOT advance cursor.
            async def fail_exec(_s: dict) -> SubscriptionExecutionResult:
                return SubscriptionExecutionResult(
                    succeeded=False,
                    next_cursor="chap-99-should-not-commit",
                    error_code="network_error",
                    error_message="temporary failure",
                )

            after_fail, run_fail = asyncio.run(
                execute_subscription(db_path, sub["id"], executor=fail_exec, now=t0 + timedelta(seconds=600))
            )
            self.assertEqual(after_fail["cursor_value"], "chap-10")
            self.assertEqual(after_fail["last_status"], "failed")
            self.assertEqual(run_fail["error_code"], "network_error")

            # Disabled provider skips cleanly without modifying cursor.
            default_provider_registry().set_enabled(db_path, "jmcomic", False)
            after_skip, run_skip = asyncio.run(
                execute_subscription(db_path, sub["id"], executor=ok_exec, now=t0 + timedelta(seconds=1200))
            )
            self.assertEqual(after_skip["cursor_value"], "chap-10")
            self.assertEqual(run_skip["status"], "skipped")
            self.assertEqual(run_skip["error_code"], "provider_disabled")
            self.assertEqual(len(list_subscription_runs(db_path, sub["id"])), 3)

    def test_subscription_tools_end_to_end(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "data" / "mediagent.sqlite3"
            db.initialize_database(db_path)
            context = ToolContext(
                cwd=root,
                env={"MEDIAGENT_DB_PATH": str(db_path)},
                dry_run=False,
                run_id="sub-tools-test",
                data_dir=root / "data",
                library_dir=root / "library",
                db_path=db_path,
            )
            tools = create_default_registry()

            added = asyncio.run(
                tools.run(
                    "subscription.add",
                    {"provider": "jmcomic", "target_kind": "work", "target": "123456", "interval_seconds": 1200},
                    context,
                )
            )
            self.assertTrue(added.is_success, added.to_dict())
            sub_id = added.data["subscription"]["id"]

            listed = asyncio.run(tools.run("subscription.list", {"provider": "jmcomic"}, context))
            self.assertTrue(listed.is_success)
            self.assertEqual(listed.data["count"], 1)

            for operation, params in (
                ("subscription.update", {"display_name": "Preview"}),
                ("subscription.remove", {}),
            ):
                preview = asyncio.run(tools.run(
                    operation, {"subscription_id": sub_id, **params}, replace(context, dry_run=True),
                ))
                self.assertTrue(preview.is_success)
                self.assertTrue(preview.data["dry_run"])
                self.assertEqual(get_subscription(db_path, sub_id), added.data["subscription"])

            updated = asyncio.run(
                tools.run("subscription.update", {"subscription_id": sub_id, "display_name": "My Comic"}, context)
            )
            self.assertTrue(updated.is_success)
            self.assertEqual(get_subscription(db_path, sub_id)["display_name"], "My Comic")

            removed = asyncio.run(tools.run("subscription.remove", {"subscription_id": sub_id}, context))
            self.assertTrue(removed.is_success)
            self.assertEqual(list_subscriptions(db_path), [])


if __name__ == "__main__":
    unittest.main()
