import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mediagent.core import db
from mediagent.core.providers import (
    ProviderRegistryError,
    default_provider_registry,
    detect_provider_for_url,
)
from mediagent.core.tooling import ToolContext
from mediagent.tools.defaults import create_default_registry


class ProviderRegistryTests(unittest.TestCase):
    def test_builtin_registry_lists_all_providers_and_detects_missing_extra(self) -> None:
        registry = default_provider_registry(module_checker=lambda mod: mod != "yt_dlp")
        items = registry.list_providers(
            env={
                "INSTAGRAM_SECRET": "secret-value",
                "JMCOMIC_SESSION_FILE": "/tmp/jm.session",
                "MEDIAGENT_X_ENDPOINT_URL": "https://fx.example/api/2",
                "REDDIT_CLIENT_SECRET": "r-secret",
                "REDDIT_REFRESH_TOKEN": "r-refresh",
                "NHENTAI_COOKIE_FILE": "/tmp/nh.cookies",
            }
        )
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

        # Compat aliases match and report matched_env_var without hiding canonical env_var.
        jm_session = next(f for f in by_id["jmcomic"]["config_fields"] if f["key"] == "session_path")
        self.assertTrue(jm_session["configured"])
        self.assertEqual(jm_session["env_var"], "MEDIAGENT_JMCOMIC_SESSION_FILE")
        self.assertEqual(jm_session["matched_env_var"], "JMCOMIC_SESSION_FILE")

        # X uses actual FxEmbed endpoint env var.
        x_url = next(f for f in by_id["x"]["config_fields"] if f["key"] == "fxembed_base_url")
        self.assertTrue(x_url["configured"])
        self.assertEqual(x_url["env_var"], "MEDIAGENT_X_ENDPOINT_URL")

        # Reddit refresh needs an app ID and user agent. A client secret is optional.
        self.assertFalse(by_id["reddit"]["auth_configured"])
        reddit_with_ua = registry.get_provider_status(
            "reddit",
            env={
                "REDDIT_CLIENT_ID": "r-client",
                "REDDIT_REFRESH_TOKEN": "r-refresh",
                "REDDIT_USER_AGENT": "mediagent-test/0.3",
            },
        )
        self.assertTrue(reddit_with_ua["auth_configured"])

        # nHentai secret cookie file alias never leaks its value.
        nh_cookie = next(f for f in by_id["nhentai"]["config_fields"] if f["key"] == "cookie")
        self.assertTrue(nh_cookie["configured"])
        self.assertNotIn("value", nh_cookie)

    def test_auth_configuration_checks_alternative_inputs_without_verifying_credentials(self) -> None:
        registry = default_provider_registry(module_checker=lambda _mod: True)
        user_agent = {"REDDIT_USER_AGENT": "mediagent-test/0.3"}
        telegram = {"TELEGRAM_API_HASH": "secret-value", "MEDIAGENT_DATA_DIR": "/data"}
        profiles = {"MEDIAGENT_INSTAGRAM_PROFILES": "alpha-1, beta"}
        endpoint = {"MEDIAGENT_X_ENDPOINT_URL": "http://localhost:8787/api/2"}
        for name, env, expected in (
            ("instagram", {"INSTAGRAM_SECRET": "secret-value"}, False),
            ("instagram", {"INSTAGRAM_ACCOUNT": "alice", "INSTAGRAM_SECRET": "secret-value"}, False),
            ("instagram", {"INSTAGRAM_ACCOUNT": "alice", "INSTAGRAM_SECRET": "secret-value",
                           "MEDIAGENT_DATA_DIR": "/data"}, True),
            ("instagram", {"INSTAGRAM_SESSION_FILE": "configured.json"}, True),
            ("instagram", {**profiles, "MEDIAGENT_INSTAGRAM_PROFILE_ALPHA_1_SESSION_FILE": "a.json"}, False),
            ("instagram", {**profiles, "MEDIAGENT_INSTAGRAM_PROFILE_ALPHA_1_SESSION_FILE": "a.json",
                           "MEDIAGENT_INSTAGRAM_PROFILE_BETA_SESSION_FILE": "b.json"}, True),
            ("instagram", {"MEDIAGENT_INSTAGRAM_PROFILES": "broken name"}, False),
            ("jmcomic", {"JMCOMIC_PASSWORD": "secret-value"}, False),
            ("jmcomic", {"18COMIC_USERNAME": "u", "JMCOMIC_PASSWORD": "secret-value"}, True),
            ("jmcomic", {"MEDIAGENT_JMCOMIC_COOKIE_FILE": "cookies.txt"}, True),
            ("jmcomic", {"19COMIC_SESSION_FILE": "session.json"}, True),
            ("nhentai", {"MEDIAGENT_NHENTAI_SESSION_FILE": "session.json"}, True),
            ("nhentai", {"NHENTAI_COOKIE_FILE": "cookies.txt"}, True),
            ("telegram", {**telegram, "TELEGRAM_API_ID": "oops"}, False),
            ("telegram", {**telegram, "TELEGRAM_API_ID": "123"}, True),
            ("telegram", {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "secret-value"}, False),
            ("pixiv", {"PIXIV_CREDENTIALS_FILE": "pixiv.json"}, True),
            ("pixiv", {"PIXIV_REFRESH_TOKEN": "secret-value"}, True),
            ("pixiv", {"PIXIV_ACCESS_TOKEN": "secret-value"}, False),
            ("pixiv", {"PIXIV_ACCESS_TOKEN": "secret-value", "PIXIV_TOKEN_EXPIRES_AT": "2099-01-01"}, True),
            ("reddit", {**user_agent, "REDDIT_REFRESH_TOKEN": "secret-value", "REDDIT_CLIENT_SECRET": "x"}, False),
            ("reddit", {**user_agent, "REDDIT_CREDENTIALS_FILE": "oauth.json"}, True),
            ("reddit", {**user_agent, "REDDIT_ACCESS_TOKEN": "secret-value"}, True),
            ("reddit", {"REDDIT_ACCESS_TOKEN": "secret-value"}, False),
            ("x", {}, True),
            ("x", endpoint, False),
            ("x", {"MEDIAGENT_X_ENDPOINT_MODE": "self_hosted", "X_ACCESS_TOKEN": "secret-value"}, False),
            ("x", {"MEDIAGENT_X_ENDPOINT_MODE": "self_hosted",
                   "MEDIAGENT_X_ENDPOINT_URL": "http://user:secret-value@localhost:8787/api/2"}, False),
            ("x", {**endpoint, "MEDIAGENT_X_ENDPOINT_MODE": "self_hosted"}, True),
        ):
            with self.subTest(provider=name, keys=list(env)):
                status = registry.get_provider_status(name, env=env)
                self.assertIs(status["auth_configured"], expected)
                self.assertTrue(status["available"])
                self.assertNotIn("secret-value", str(status))

    def test_telegram_inbox_precedence_matches_runtime(self) -> None:
        registry = default_provider_registry()
        status = registry.get_provider_status("telegram", env={
            "MEDIAGENT_TELEGRAM_INBOX_CHAT": "generic",
            "MEDIAGENT_TELEGRAM_INBOX_CHAT_ID": " -123 ",
            "MEDIAGENT_TELEGRAM_INBOX_CHAT_USERNAME": "username",
        })
        inbox = next(f for f in status["config_fields"] if f["key"] == "inbox_chat")
        self.assertEqual(inbox["value"], "-123")

    def test_detect_provider_for_url(self) -> None:
        self.assertEqual(detect_provider_for_url("https://www.instagram.com/p/ABC/"), "instagram")
        self.assertEqual(detect_provider_for_url("https://x.com/user/status/123"), "x")
        self.assertEqual(detect_provider_for_url("https://www.pixiv.net/artworks/42"), "pixiv")
        self.assertEqual(detect_provider_for_url("https://www.reddit.com/r/pics/comments/abc/"), "reddit")
        self.assertEqual(detect_provider_for_url("https://18comic.vip/album/123/"), "jmcomic")
        self.assertEqual(detect_provider_for_url("https://nhentai.net/g/123/"), "nhentai")
        self.assertEqual(detect_provider_for_url("https://www.pornhub.com/view_video.php?viewkey=1"), "pornhub")
        self.assertEqual(detect_provider_for_url("https://t.me/channel/1"), "telegram")
        self.assertIsNone(detect_provider_for_url("https://example.invalid/image.png"))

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

            # SQLite preferences alone are not visible to the auth adapters.
            saved = registry.update_settings(db_path, "pixiv", {"session_path": "stored.json"})
            self.assertFalse(saved["auth_configured"])
            self.assertFalse(next(f for f in saved["config_fields"] if f["key"] == "session_path")["configured"])

            # Reject secret keys in settings_json.
            with self.assertRaises(ProviderRegistryError) as ctx:
                registry.update_settings(db_path, "x", {"auth_token": "leaked"})
            self.assertEqual(ctx.exception.code, "secret_setting_not_allowed")
            with self.assertRaises(ProviderRegistryError):
                registry.update_settings(db_path, "x", {"fxembed_base_url": "https://user:password@host/2"})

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
