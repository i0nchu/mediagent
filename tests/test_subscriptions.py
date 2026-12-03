import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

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
    update_subscription,
)
from mediagent.core.tooling import ToolContext
from mediagent.tools.defaults import create_default_registry


class SubscriptionEngineTests(unittest.TestCase):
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
