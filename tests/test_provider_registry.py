import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mediagent.core import db
from mediagent.core.providers import (
    ProviderRegistryError,
    default_provider_registry,
)
from mediagent.core.tooling import ToolContext
from mediagent.tools.defaults import create_default_registry


class ProviderRegistryTests(unittest.TestCase):
    def test_builtin_registry_lists_all_providers_and_detects_missing_extra(self) -> None:
        registry = default_provider_registry(module_checker=lambda mod: mod != "yt_dlp")
        items = registry.list_providers(env={"INSTAGRAM_PASSWORD": "secret-value"})
        by_id = {item["provider_id"]: item for item in items}

        self.assertEqual(
            set(by_id),
            {"instagram", "jmcomic", "telegram", "x", "pixiv", "reddit", "nhentai", "pornhub"},
        )
        # Missing optional extra degrades gracefully rather than crashing.
        pornhub = by_id["pornhub"]
        self.assertTrue(pornhub["enabled"])
        self.assertFalse(pornhub["dependencies_available"])
        self.assertFalse(pornhub["available"])
        self.assertEqual(pornhub["missing_modules"], ["yt_dlp"])
        self.assertEqual(pornhub["unavailable_reason"], "missing_extra:video")

        # Secret environment variables are reflected only as configured=True, never echoed.
        instagram = by_id["instagram"]
        pw_field = next(f for f in instagram["config_fields"] if f["key"] == "password")
        self.assertTrue(pw_field["configured"])
        self.assertNotIn("value", pw_field)
        self.assertNotIn("secret-value", str(instagram))

    def test_enable_disable_and_non_secret_settings_persist_in_sqlite(self) -> None:
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "mediagent.sqlite3"
            init_first = db.initialize_database(db_path)
            init_second = db.initialize_database(db_path)
            self.assertEqual(init_first["schema_version"], db.SCHEMA_VERSION)
            self.assertFalse(init_second["migrated"])

            registry = default_provider_registry(module_checker=lambda _mod: True)
            self.assertTrue(registry.is_enabled("pornhub", db_path=db_path))

            disabled = registry.set_enabled(db_path, "pornhub", False)
            self.assertFalse(disabled["enabled"])
            self.assertFalse(disabled["available"])
            self.assertEqual(disabled["unavailable_reason"], "disabled")
            self.assertFalse(registry.is_enabled("pornhub", db_path=db_path))

            updated = registry.update_settings(
                db_path,
                "x",
                {"fxembed_base_url": "https://fx.internal.example"},
                enabled=True,
            )
            self.assertTrue(updated["enabled"])
            self.assertEqual(updated["settings"]["fxembed_base_url"], "https://fx.internal.example")

            # Reject secret keys in settings_json.
            with self.assertRaises(ProviderRegistryError) as ctx:
                registry.update_settings(db_path, "x", {"auth_token": "leaked"})
            self.assertEqual(ctx.exception.code, "secret_setting_not_allowed")

            with self.assertRaises(ProviderRegistryError) as unknown_ctx:
                registry.get_provider_status("nonexistent", db_path=db_path)
            self.assertEqual(unknown_ctx.exception.code, "unknown_provider")

    def test_provider_tools_list_status_and_configure(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "data" / "mediagent.sqlite3"
            db.initialize_database(db_path)
            context = ToolContext(
                cwd=root,
                env={"MEDIAGENT_DB_PATH": str(db_path)},
                dry_run=False,
                run_id="provider-tools-test",
                data_dir=root / "data",
                library_dir=root / "library",
                db_path=db_path,
            )
            tools = create_default_registry()

            listed = asyncio.run(tools.run("provider.list", {}, context))
            self.assertTrue(listed.is_success, listed.to_dict())
            self.assertEqual(listed.data["count"], 8)

            configured = asyncio.run(
                tools.run(
                    "provider.configure",
                    {"provider_id": "reddit", "enabled": False, "settings": {"client_id": "abc"}},
                    context,
                )
            )
            self.assertTrue(configured.is_success, configured.to_dict())
            self.assertFalse(configured.data["provider"]["enabled"])
            self.assertEqual(configured.data["provider"]["settings"]["client_id"], "abc")

            status = asyncio.run(tools.run("provider.status", {"provider_id": "reddit"}, context))
            self.assertTrue(status.is_success, status.to_dict())
            self.assertFalse(status.data["provider"]["enabled"])

            bad = asyncio.run(
                tools.run("provider.configure", {"provider_id": "reddit", "settings": {"client_secret": "nope"}}, context)
            )
            self.assertFalse(bad.is_success)
            self.assertEqual(bad.error.code, "secret_setting_not_allowed")


if __name__ == "__main__":
    unittest.main()
