"""Offline tests for entitlements, quotas, and multi-instance readiness."""

import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase5_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase5.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402


def reset_all():
    conn = app.db_connect()
    conn.execute("DELETE FROM ai_usage")
    conn.execute("DELETE FROM feature_usage")
    conn.execute("DELETE FROM daily_tasks")
    conn.execute("DELETE FROM guild_configs")
    conn.commit()
    conn.close()

    app.guild_config_cache.clear()
    app.chat_histories.clear()
    app.chat_busy.clear()


@contextmanager
def config_overrides(**values):
    patches = [mock.patch.object(app.config, key, value) for key, value in values.items()]

    with ExitStack() as stack:
        for patcher in patches:
            stack.enter_context(patcher)
        yield


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Channel:
    id = 9001

    def typing(self):
        return _Typing()


class _Message:
    def __init__(self):
        self.author = SimpleNamespace(id=7001, bot=False)
        self.webhook_id = None
        self.guild = None
        self.channel = _Channel()
        self.content = "hi"
        self.attachments = []
        self.reference = None
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append(text)


def run_chat_turn(message):
    ctx = SimpleNamespace(prefix=None)

    with mock.patch.object(
        app.bot, "get_context", new=mock.AsyncMock(return_value=ctx)
    ), mock.patch.object(
        app.ai_chat, "bot_user_id", return_value=999
    ), mock.patch.object(
        app.ai_chat,
        "generate_chat_reply",
        new=mock.Mock(return_value="OK"),
    ) as generate:
        asyncio.run(app.bot.get_cog("AIChatCog").on_message(message))

    return generate


class TestEntitlements(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_default_is_free_in_saas_mode(self):
        with config_overrides(INSTANCE_MODE="saas"):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.tier, "free")
        self.assertEqual(entitlement.mode, "saas")
        self.assertFalse(entitlement.is_pro)
        self.assertEqual(
            entitlement.limits["ai_messages"], app.AI_DAILY_LIMIT_FREE
        )

    def test_pro_tier_uses_pro_limits(self):
        app.save_guild_config(
            app.GuildConfig(guild_id=1001, plan_tier="pro")
        )

        with config_overrides(INSTANCE_MODE="saas"):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.tier, "pro")
        self.assertTrue(entitlement.is_pro)
        self.assertEqual(
            entitlement.limits["ai_messages"], app.AI_DAILY_LIMIT_PRO
        )

    def test_active_premium_until_grants_pro(self):
        app.save_guild_config(
            app.GuildConfig(
                guild_id=1001,
                plan_tier="free",
                premium_until="2099-12-31",
            )
        )

        with config_overrides(INSTANCE_MODE="saas"):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.tier, "pro")

    def test_expired_premium_until_falls_back_to_free(self):
        app.save_guild_config(
            app.GuildConfig(
                guild_id=1001,
                plan_tier="pro",
                premium_until="2020-01-01",
            )
        )

        with config_overrides(INSTANCE_MODE="saas"):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.tier, "free")

    def test_white_label_uses_configured_default_tier(self):
        with config_overrides(
            INSTANCE_MODE="white_label", DEFAULT_TIER="pro"
        ):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.mode, "white_label")
        self.assertEqual(entitlement.tier, "pro")

        with config_overrides(
            INSTANCE_MODE="white_label", DEFAULT_TIER="free"
        ):
            entitlement = app.get_entitlement(1001, 7001)

        self.assertEqual(entitlement.tier, "free")

    def test_feature_limit_falls_back_to_default(self):
        entitlement = app.get_entitlement(1001, 7001)
        self.assertEqual(app.feature_limit(entitlement, "unknown", 7), 7)


class TestQuotas(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_record_usage_updates_both_counters(self):
        app.record_usage(7001, "ai_messages", 1001)

        self.assertEqual(app.get_feature_usage("user", 7001, "ai_messages"), 1)
        self.assertEqual(app.get_ai_usage(7001), 1)

        status = app.check_quota(7001, "ai_messages", 1001)
        self.assertEqual(status.used, 1)
        self.assertEqual(status.limit, app.AI_DAILY_LIMIT_FREE)

    def test_free_quota_blocks_at_limit_and_pro_allows_more(self):
        with config_overrides(
            INSTANCE_MODE="saas",
            AI_DAILY_LIMIT_FREE=2,
            AI_DAILY_LIMIT_PRO=4,
        ):
            for _ in range(2):
                app.record_usage(7001, "ai_messages", 1001)

            status = app.check_quota(7001, "ai_messages", 1001)
            self.assertFalse(status.allowed)
            self.assertEqual(status.used, 2)
            self.assertEqual(status.limit, 2)

            app.save_guild_config(
                app.GuildConfig(guild_id=1001, plan_tier="pro")
            )
            status = app.check_quota(7001, "ai_messages", 1001)
            self.assertTrue(status.allowed)
            self.assertEqual(status.limit, 4)

            app.record_usage(7001, "ai_messages", 1001)
            self.assertEqual(
                app.check_quota(7001, "ai_messages", 1001).used, 3
            )

    def test_legacy_ai_usage_counts_toward_quota(self):
        for _ in range(app.AI_DAILY_LIMIT_FREE):
            app.increment_ai_usage(7001)

        status = app.check_quota(7001, "ai_messages")
        self.assertFalse(status.allowed)
        self.assertEqual(status.used, app.AI_DAILY_LIMIT_FREE)

    def test_cleanup_removes_old_feature_usage_rows(self):
        today = app.ai_usage_date()
        app.record_usage(7001, "ai_messages", 1001, "2020-01-01")
        app.record_usage(7001, "ai_messages", 1001, today)

        app.cleanup_ai_usage(retention_days=30)

        conn = app.db_connect()
        try:
            dates = {
                row[0]
                for row in conn.execute("SELECT usage_date FROM feature_usage")
            }
        finally:
            conn.close()

        self.assertEqual(dates, {today})


class TestTierMigrations(unittest.TestCase):
    def test_legacy_guild_configs_gain_tier_columns(self):
        previous_db_path = app.DB_PATH
        previous_temp_channels = set(app.temp_channel_ids)
        legacy_db = os.path.join(TMP_DIR, "legacy_tier.db")

        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE guild_configs (
                guild_id INTEGER PRIMARY KEY,
                notification_channel_id INTEGER,
                temp_hub_id INTEGER,
                ignored_voice_ids TEXT NOT NULL DEFAULT '[]',
                presence_voice_ids TEXT NOT NULL DEFAULT '{}',
                chat_channel_ids TEXT NOT NULL DEFAULT '[]',
                reminder_mode TEXT NOT NULL DEFAULT 'once',
                premium INTEGER NOT NULL DEFAULT 0,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO guild_configs (guild_id, premium) VALUES (55, 1)"
        )
        conn.commit()
        conn.close()

        try:
            app.DB_PATH = legacy_db
            app._init_db_sync()
            app.guild_config_cache.clear()

            conn = sqlite3.connect(legacy_db)
            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(guild_configs)")
            }
            row = conn.execute(
                "SELECT premium, plan_tier FROM guild_configs WHERE guild_id = 55"
            ).fetchone()

            feature_table = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
                "AND name = 'feature_usage'"
            ).fetchone()[0]
            conn.close()

            self.assertIn("plan_tier", columns)
            self.assertIn("premium_until", columns)
            self.assertEqual(row[0], 1)
            self.assertEqual(row[1], "pro")
            self.assertEqual(feature_table, 1)

            # Idempotent: a second migration must not duplicate columns.
            app._init_db_sync()
            conn = sqlite3.connect(legacy_db)
            columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(guild_configs)")
            ]
            conn.close()
            self.assertEqual(columns.count("plan_tier"), 1)
            self.assertEqual(columns.count("premium_until"), 1)
        finally:
            app.DB_PATH = previous_db_path
            app.temp_channel_ids = previous_temp_channels
            app.guild_config_cache.clear()


class TestAIQuotaIntegration(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_free_quota_exhaustion_blocks_ai_chat(self):
        with config_overrides(AI_DAILY_LIMIT_FREE=1):
            app.record_usage(7001, "ai_messages")
            message = _Message()
            generate = run_chat_turn(message)

        generate.assert_not_called()
        self.assertTrue(
            any("limit" in reply.lower() for reply in message.replies)
        )


class TestMultiInstance(unittest.TestCase):
    def test_db_path_override_isolates_instances(self):
        previous_db_path = app.DB_PATH
        previous_temp_channels = set(app.temp_channel_ids)
        db_a = os.path.join(TMP_DIR, "instance_a.db")
        db_b = os.path.join(TMP_DIR, "instance_b.db")

        try:
            app.DB_PATH = db_a
            app._init_db_sync()
            app.save_guild_config(
                app.GuildConfig(guild_id=777, reminder_mode="repeat")
            )

            app.DB_PATH = db_b
            app._init_db_sync()
            app.guild_config_cache.clear()
            config_b = app.get_guild_config(777)

            self.assertEqual(config_b.reminder_mode, "once")
            self.assertFalse(app.guild_config_exists(777))
        finally:
            app.DB_PATH = previous_db_path
            app.temp_channel_ids = previous_temp_channels
            app.guild_config_cache.clear()

    def test_legacy_seed_skipped_for_white_label_and_opt_out(self):
        guild = SimpleNamespace(id=5005, get_channel=lambda channel_id: object())

        with config_overrides(INSTANCE_MODE="white_label"):
            self.assertEqual(app.auto_seed_legacy_configs([guild]), [])

        with config_overrides(INSTANCE_MODE="saas", SKIP_LEGACY_SEED=True):
            self.assertEqual(app.auto_seed_legacy_configs([guild]), [])

    def test_env_file_selects_instance_settings(self):
        env_file = os.path.join(TMP_DIR, "client.env")
        client_db = os.path.join(TMP_DIR, "client.db")

        with open(env_file, "w", encoding="utf-8") as handle:
            handle.write("DISCORD_BOT_TOKEN=test-token-from-file\n")
            handle.write("GEMINI_API_KEY=test-gemini-from-file\n")
            handle.write("IGENTIC_INSTANCE_ID=client-a\n")
            handle.write("IGENTIC_COMMAND_PREFIX=~\n")
            handle.write(f"IGENTIC_DB_PATH={client_db}\n")

        child_env = os.environ.copy()
        for key in (
            "DISCORD_BOT_TOKEN",
            "GEMINI_API_KEY",
            "IGENTIC_INSTANCE_ID",
            "IGENTIC_COMMAND_PREFIX",
            "IGENTIC_DB_PATH",
        ):
            child_env.pop(key, None)
        child_env["IGENTIC_ENV_FILE"] = env_file

        code = (
            "import config; print(config.INSTANCE_ID); print(config.COMMAND_PREFIX); "
            "print(config.DB_PATH)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=child_env,
            capture_output=True,
            text=True,
            check=True,
        )
        lines = result.stdout.strip().splitlines()

        self.assertEqual(lines[0], "client-a")
        self.assertEqual(lines[1], "~")
        self.assertEqual(lines[2], client_db)


class TestConfiguredProGuilds(unittest.TestCase):
    PRO_GUILDS = (1538888634835673168, 1544032495895314595)
    UNLIMITED_GUILD = 1544032495895314595

    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_operator_servers_are_pro_by_default(self):
        for guild_id in self.PRO_GUILDS:
            with self.subTest(guild_id=guild_id):
                self.assertIn(guild_id, app.PRO_GUILD_IDS)
                entitlement = app.get_entitlement(guild_id, 7001)
                self.assertEqual(entitlement.tier, "pro")
                expected = (
                    None
                    if guild_id in app.AI_UNLIMITED_GUILD_IDS
                    else app.AI_DAILY_LIMIT_PRO
                )
                self.assertEqual(entitlement.limits["ai_messages"], expected)

    def test_unlisted_guild_stays_free(self):
        entitlement = app.get_entitlement(9999, 7001)
        self.assertEqual(entitlement.tier, "free")
        self.assertEqual(
            entitlement.limits["ai_messages"], app.AI_DAILY_LIMIT_FREE
        )

    def test_quota_uses_pro_limit_for_configured_guilds(self):
        with config_overrides(
            INSTANCE_MODE="saas",
            AI_DAILY_LIMIT_FREE=2,
            AI_DAILY_LIMIT_PRO=5,
        ):
            for guild_id in self.PRO_GUILDS:
                status = app.check_quota(7001, "ai_messages", guild_id)
                self.assertTrue(status.allowed)
                expected = (
                    0
                    if guild_id in app.AI_UNLIMITED_GUILD_IDS
                    else 5
                )
                self.assertEqual(status.limit, expected)

            self.assertEqual(
                app.check_quota(7001, "ai_messages", 9999).limit, 2
            )

    def test_unlimited_ai_guild_ignores_daily_cap(self):
        with config_overrides(
            INSTANCE_MODE="saas",
            AI_DAILY_LIMIT_PRO=2,
        ):
            for _ in range(5):
                app.record_usage(7001, "ai_messages", self.UNLIMITED_GUILD)

            status = app.check_quota(
                7001, "ai_messages", self.UNLIMITED_GUILD
            )
            self.assertTrue(status.allowed)

            capped = app.check_quota(
                7001, "ai_messages", self.PRO_GUILDS[0]
            )
            self.assertFalse(capped.allowed)

    def test_configured_pro_overrides_saved_free_tier(self):
        app.save_guild_config(
            app.GuildConfig(guild_id=self.PRO_GUILDS[0], plan_tier="free")
        )

        entitlement = app.get_entitlement(self.PRO_GUILDS[0], 7001)
        self.assertEqual(entitlement.tier, "pro")

    def test_set_guild_plan_tier_updates_db_and_cache(self):
        guild_id = self.PRO_GUILDS[1]
        app.save_guild_config(
            app.GuildConfig(
                guild_id=guild_id,
                plan_tier="pro",
                premium_until="2099-12-31",
            )
        )

        updated = app.set_guild_plan_tier(
            guild_id, "free", premium_until=""
        )
        self.assertEqual(updated.plan_tier, "free")
        self.assertEqual(updated.premium, 0)
        self.assertIsNone(updated.premium_until)
        self.assertIs(app.get_guild_config(guild_id), updated)

        with self.assertRaises(ValueError):
            app.set_guild_plan_tier(guild_id, "invalid")

    def test_guild_id_parser_ignores_bad_entries(self):
        parsed = app.config._parse_guild_ids(
            " 123, ,abc,456,, 789x , 42 "
        )
        self.assertEqual(parsed, frozenset({123, 456, 42}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
