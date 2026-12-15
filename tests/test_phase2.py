"""Phase 2 offline verification: guild configs, reminders, /setup, seeding."""

import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase2_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase2.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402


class FakeGuild:
    def __init__(self, guild_id, channels=None):
        self.id = guild_id
        self._channels = channels or {}

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)


class FakeChannel:
    def __init__(self, channel_id, guild, category_id=None):
        self.id = channel_id
        self.guild = guild
        self.category_id = category_id


def reset_all():
    conn = app.db_connect()
    conn.execute("DELETE FROM daily_tasks")
    conn.execute("DELETE FROM guild_configs")
    conn.commit()
    conn.close()

    app.guild_config_cache.clear()
    app.plan_messages.clear()
    app.temp_category_ids.clear()

    for task_id in list(app.task_views):
        app.remove_task_view(task_id)


class TestConfig(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_defaults_and_cache(self):
        config = app.get_guild_config(3003)

        self.assertEqual(config.reminder_mode, "once")
        self.assertEqual(config.ignored_voice_ids, set())
        self.assertEqual(config.presence_voice_ids, {})
        self.assertEqual(config.chat_channel_ids, set())
        self.assertEqual(config.premium, 0)
        self.assertIs(app.get_guild_config(3003), config)

        app.invalidate_guild_config(3003)
        self.assertIsNot(app.get_guild_config(3003), config)

    def test_save_roundtrip(self):
        app.save_guild_config(
            app.GuildConfig(
                guild_id=4004,
                notification_channel_id=10,
                temp_hub_id=11,
                ignored_voice_ids={12, 13},
                presence_voice_ids={14: "StudyWithUs"},
                chat_channel_ids={15},
                reminder_mode="repeat",
                premium=1,
            )
        )

        config = app.get_guild_config(4004)

        self.assertEqual(config.notification_channel_id, 10)
        self.assertEqual(config.temp_hub_id, 11)
        self.assertEqual(config.ignored_voice_ids, {12, 13})
        self.assertEqual(config.presence_voice_ids, {14: "StudyWithUs"})
        self.assertEqual(config.chat_channel_ids, {15})
        self.assertEqual(config.reminder_mode, "repeat")
        self.assertEqual(config.premium, 1)

        conn = app.db_connect()
        row = conn.execute(
            "SELECT ignored_voice_ids, presence_voice_ids, chat_channel_ids "
            "FROM guild_configs WHERE guild_id = 4004"
        ).fetchone()
        conn.close()

        self.assertEqual(json.loads(row[0]), [12, 13])
        self.assertEqual(json.loads(row[1]), {"14": "StudyWithUs"})
        self.assertEqual(json.loads(row[2]), [15])

    def test_no_cross_guild_leakage(self):
        guild_a = FakeGuild(1001)
        guild_b = FakeGuild(2002)

        app.save_guild_config(
            app.GuildConfig(
                guild_id=1001,
                temp_hub_id=111,
                ignored_voice_ids={222},
                presence_voice_ids={333: "StudyWithUs"},
                chat_channel_ids={444},
                reminder_mode="repeat",
            )
        )
        app.save_guild_config(app.GuildConfig(guild_id=2002))

        app.temp_category_ids[1001] = 555

        self.assertTrue(
            app.is_temp_channel(FakeChannel(999, guild_a, 555))
        )
        self.assertFalse(
            app.is_temp_channel(FakeChannel(999, guild_b, 555))
        )
        self.assertTrue(app.is_presence_vc(FakeChannel(333, guild_a)))
        self.assertFalse(app.is_presence_vc(FakeChannel(333, guild_b)))
        self.assertTrue(app.is_ignored_only_vc(FakeChannel(222, guild_a)))
        self.assertFalse(app.is_ignored_only_vc(FakeChannel(222, guild_b)))
        self.assertTrue(app.is_ignored_vc(FakeChannel(111, guild_a)))
        self.assertTrue(app.is_temp_hub(FakeChannel(111, guild_a)))
        self.assertFalse(app.is_temp_hub(FakeChannel(111, guild_b)))

        self.assertEqual(app.get_guild_config(1001).chat_channel_ids, {444})
        self.assertEqual(app.get_guild_config(2002).chat_channel_ids, set())

    def test_reminder_mode_resolution(self):
        app.save_guild_config(
            app.GuildConfig(guild_id=1001, reminder_mode="repeat")
        )

        self.assertEqual(app.resolve_reminder_mode(None), "once")
        self.assertEqual(app.resolve_reminder_mode(9999), "once")
        self.assertEqual(app.resolve_reminder_mode(1001), "repeat")


class TestReminderLogic(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_should_remind(self):
        today = "2026-11-29"

        self.assertFalse(app.should_remind(today, today, "once"))
        self.assertTrue(app.should_remind("2026-11-28", today, "once"))
        self.assertTrue(app.should_remind(None, today, "once"))
        self.assertTrue(app.should_remind(today, today, "repeat"))

    def test_mark_task_reminded(self):
        conn = app.db_connect()
        cursor = conn.execute(
            "INSERT INTO daily_tasks (user_id, guild_id, task_name, time, "
            "is_done) VALUES (?, ?, ?, ?, 0)",
            (7007, 1001, "Math", "06:00"),
        )
        task_id = cursor.lastrowid
        conn.commit()
        conn.close()

        app.mark_task_reminded(task_id, "2026-11-29")

        conn = app.db_connect()
        value = conn.execute(
            "SELECT last_reminded_date FROM daily_tasks WHERE id = ?",
            (task_id,),
        ).fetchone()[0]
        conn.close()

        self.assertEqual(value, "2026-11-29")


class TestPlanScoping(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_plan_is_scoped_per_guild(self):
        tasks_a, old_a = app.save_plan_tasks(
            7007, 1001, "6:00 Math\n7:00 Physics"
        )
        self.assertEqual(old_a, [])
        self.assertEqual(len(tasks_a), 2)

        app.save_plan_tasks(7007, 2002, "8:00 Chemistry")
        app.save_plan_tasks(7007, None, "9:00 DM task")

        conn = app.db_connect()
        counts = dict(
            conn.execute(
                "SELECT guild_id, COUNT(*) FROM daily_tasks "
                "WHERE user_id = 7007 GROUP BY guild_id"
            ).fetchall()
        )
        conn.close()

        self.assertEqual(counts[1001], 2)
        self.assertEqual(counts[2002], 1)
        self.assertEqual(counts[None], 1)

    def test_replan_replaces_only_own_guild(self):
        app.save_plan_tasks(7007, 1001, "6:00 Math\n7:00 Physics")
        app.save_plan_tasks(7007, 2002, "8:00 Chemistry")

        tasks, old_ids = app.save_plan_tasks(7007, 1001, "10:00 English")

        self.assertEqual(len(old_ids), 2)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0][1], "English")

        conn = app.db_connect()
        other = conn.execute(
            "SELECT COUNT(*) FROM daily_tasks "
            "WHERE user_id = 7007 AND guild_id = 2002"
        ).fetchone()[0]
        conn.close()

        self.assertEqual(other, 1)

    def test_new_tasks_have_no_reminder_date(self):
        app.save_plan_tasks(7007, 1001, "6:00 Math")

        conn = app.db_connect()
        value = conn.execute(
            "SELECT last_reminded_date FROM daily_tasks "
            "WHERE user_id = 7007"
        ).fetchone()[0]
        conn.close()

        self.assertIsNone(value)


class TestAutoSeed(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_seeds_legacy_server_once(self):
        guild = FakeGuild(
            5005, {app.LEGACY_TEMP_VC_HUB_ID: object()}
        )

        self.assertTrue(app.seed_legacy_config_for_guild(guild))

        config = app.get_guild_config(5005)

        self.assertEqual(
            config.notification_channel_id,
            app.LEGACY_NOTIFICATION_CHANNEL_ID,
        )
        self.assertEqual(config.temp_hub_id, app.LEGACY_TEMP_VC_HUB_ID)
        self.assertEqual(
            config.ignored_voice_ids, set(app.LEGACY_IGNORED_VOICE_IDS)
        )
        self.assertEqual(
            config.presence_voice_ids, dict(app.LEGACY_PRESENCE_VOICE_IDS)
        )
        self.assertEqual(
            config.chat_channel_ids, set(app.LEGACY_CHAT_CHANNEL_IDS)
        )
        self.assertEqual(config.reminder_mode, "repeat")

        # Second run must not overwrite operator changes.
        config.reminder_mode = "once"
        app.save_guild_config(config)

        self.assertFalse(app.seed_legacy_config_for_guild(guild))
        self.assertEqual(app.get_guild_config(5005).reminder_mode, "once")

    def test_ignores_unrelated_guild(self):
        guild = FakeGuild(6006)

        self.assertFalse(app.seed_legacy_config_for_guild(guild))
        self.assertFalse(app.guild_config_exists(6006))


class TestSetup(unittest.TestCase):
    def test_setup_tree(self):
        setup = app.bot.tree.get_command("setup")

        self.assertIsNotNone(setup)
        self.assertTrue(setup.guild_only)

        names = {child.name for child in setup.commands}

        self.assertLessEqual(
            {"study", "ai", "onboarding", "mode", "show"},
            names,
        )

        study = setup.get_command("study")
        self.assertIsNotNone(study)
        self.assertLessEqual(
            {
                "notification",
                "temp-hub",
                "ignored-vc",
                "presence-vc",
                "reminder-mode",
            },
            {child.name for child in study.commands},
        )

        ai = setup.get_command("ai")
        self.assertIsNotNone(ai)
        self.assertEqual(
            {child.name for child in ai.commands}, {"chat-channel"}
        )

        onboarding = setup.get_command("onboarding")
        self.assertIsNotNone(onboarding)
        self.assertLessEqual(
            {
                "chat-channel",
                "announce-channel",
                "enable",
                "disable",
                "status",
                "backfill",
                "remove-members",
                "remove-all",
            },
            {child.name for child in onboarding.commands},
        )


class TestTaskCompletion(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def _insert_task(self):
        conn = app.db_connect()
        cursor = conn.execute(
            "INSERT INTO daily_tasks (user_id, guild_id, task_name, time, "
            "is_done) VALUES (?, ?, ?, ?, 0)",
            (8008, 1001, "Math", "06:00"),
        )
        task_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return task_id

    def test_complete_task_states(self):
        task_id = self._insert_task()

        self.assertEqual(app.complete_task(task_id, 8008), "done")
        self.assertEqual(app.complete_task(task_id, 8008), "already")
        self.assertEqual(app.complete_task(999999, 8008), "missing")
        self.assertEqual(app.complete_task(task_id, 1111), "missing")

    def test_duplicate_click_keeps_view_registered(self):
        task_id = self._insert_task()
        view = app.register_task_view(task_id, "Math", 8008, 1001)

        app.complete_task(task_id, 8008)

        self.assertIs(app.task_views.get(task_id), view)
        self.assertTrue(view.is_persistent())
        self.assertEqual(view.guild_id, 1001)


class TestMigrations(unittest.TestCase):
    """Purane single-server schema ka multi-server schema me upgrade."""

    def setUp(self):
        self.original_db_path = app.DB_PATH
        self.original_temp_channels = set(app.temp_channel_ids)
        self.legacy_db = os.path.join(TMP_DIR, "legacy_schema.db")

        self._remove_legacy_files()

        conn = sqlite3.connect(self.legacy_db)
        conn.executescript(
            """
            CREATE TABLE study_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                duration REAL,
                session_date TEXT
            );
            CREATE TABLE daily_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                task_name TEXT,
                time TEXT,
                is_done INTEGER
            );
            CREATE TABLE live_sessions (
                user_id INTEGER PRIMARY KEY,
                start_time TEXT
            );
            CREATE TABLE temp_channels (
                channel_id INTEGER PRIMARY KEY,
                owner_id INTEGER,
                created_at TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO daily_tasks (user_id, task_name, time, is_done) "
            "VALUES (?, ?, ?, 0)",
            (4242, "Old plan task", "06:00"),
        )
        conn.execute(
            "INSERT INTO study_sessions (user_id, duration, session_date) "
            "VALUES (?, ?, ?)",
            (4242, 3600.0, "2026-01-01"),
        )
        conn.execute(
            "INSERT INTO live_sessions (user_id, start_time) VALUES (?, ?)",
            (4242, "2026-11-29T05:00:00+05:30"),
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        app.DB_PATH = self.original_db_path
        app.temp_channel_ids = self.original_temp_channels
        self._remove_legacy_files()

    def _remove_legacy_files(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.legacy_db + suffix)
            except FileNotFoundError:
                pass

    def _migrate(self):
        app.DB_PATH = self.legacy_db
        app._init_db_sync()
        return sqlite3.connect(self.legacy_db)

    def test_daily_tasks_columns_added_and_rows_preserved(self):
        conn = self._migrate()
        columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info(daily_tasks)")
        ]
        self.assertEqual(columns.count("guild_id"), 1)
        self.assertEqual(columns.count("last_reminded_date"), 1)

        row = conn.execute(
            "SELECT task_name, guild_id, last_reminded_date "
            "FROM daily_tasks WHERE user_id = 4242"
        ).fetchone()
        conn.close()

        self.assertEqual(row[0], "Old plan task")
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])

    def test_study_sessions_guild_id_added_and_rows_preserved(self):
        conn = self._migrate()
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(study_sessions)")
        }
        self.assertIn("guild_id", columns)

        row = conn.execute(
            "SELECT duration, guild_id FROM study_sessions "
            "WHERE user_id = 4242"
        ).fetchone()
        conn.close()

        self.assertEqual(row[0], 3600.0)
        self.assertIsNone(row[1])

    def test_live_sessions_columns_and_resume_backfill(self):
        conn = self._migrate()
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(live_sessions)")
        }
        self.assertTrue(
            {"mode", "channel_id", "accumulated_seconds", "resumed_at"}
            <= columns
        )

        row = conn.execute(
            "SELECT mode, channel_id, accumulated_seconds, resumed_at, "
            "start_time FROM live_sessions WHERE user_id = 4242"
        ).fetchone()
        conn.close()

        self.assertEqual(row[0], "cam")
        self.assertIsNone(row[1])
        self.assertEqual(row[2], 0)
        self.assertEqual(row[3], row[4])

    def test_guild_configs_created_with_safe_defaults(self):
        conn = self._migrate()
        conn.execute("INSERT INTO guild_configs (guild_id) VALUES (999)")
        row = conn.execute(
            "SELECT reminder_mode, premium, ignored_voice_ids, "
            "presence_voice_ids, chat_channel_ids "
            "FROM guild_configs WHERE guild_id = 999"
        ).fetchone()
        conn.close()

        self.assertEqual(row[0], "once")
        self.assertEqual(row[1], 0)
        self.assertEqual(row[2], "[]")
        self.assertEqual(row[3], "{}")
        self.assertEqual(row[4], "[]")

    def test_migration_is_idempotent_and_enables_wal(self):
        conn = self._migrate()
        conn.close()

        app._init_db_sync()

        conn = sqlite3.connect(self.legacy_db)
        columns = [
            row[1]
            for row in conn.execute("PRAGMA table_info(daily_tasks)")
        ]
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()

        self.assertEqual(columns.count("guild_id"), 1)
        self.assertEqual(columns.count("last_reminded_date"), 1)
        self.assertEqual(mode, "wal")

    def test_synchronous_normal_is_explicit(self):
        with open(
            os.path.join(ROOT, "db.py"), encoding="utf-8"
        ) as source_file:
            source = source_file.read()

        self.assertIn("PRAGMA synchronous=NORMAL", source)


class _FakeDMResponse:
    def __init__(self):
        self.messages = []
        self.edits = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)


class _FakeDMInteraction:
    def __init__(self, user_id):
        self.user = type("FakeUser", (), {"id": user_id})()
        self.response = _FakeDMResponse()


class TestDuplicateDMCallback(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def _insert_task(self):
        conn = app.db_connect()
        cursor = conn.execute(
            "INSERT INTO daily_tasks (user_id, guild_id, task_name, time, "
            "is_done) VALUES (?, ?, ?, ?, 0)",
            (8008, 1001, "Math", "06:00"),
        )
        task_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return task_id

    def test_second_click_is_ephemeral_already_done(self):
        task_id = self._insert_task()
        view = app.register_task_view(task_id, "Math", 8008, 1001)
        callback = view.children[0].callback
        first_click = _FakeDMInteraction(8008)
        second_click = _FakeDMInteraction(8008)

        asyncio.run(callback(first_click))
        asyncio.run(callback(second_click))

        self.assertEqual(len(first_click.response.edits), 1)
        self.assertEqual(first_click.response.messages, [])

        self.assertEqual(second_click.response.edits, [])
        self.assertEqual(len(second_click.response.messages), 1)

        content, kwargs = second_click.response.messages[0]
        self.assertIn("already complete", content)
        self.assertTrue(kwargs["ephemeral"])

    def test_unauthorized_click_is_rejected(self):
        task_id = self._insert_task()
        view = app.register_task_view(task_id, "Math", 8008, 1001)
        interaction = _FakeDMInteraction(9999)

        asyncio.run(view.children[0].callback(interaction))

        self.assertEqual(len(interaction.response.messages), 1)
        content, kwargs = interaction.response.messages[0]
        self.assertIn("not authorized", content)
        self.assertTrue(kwargs["ephemeral"])


class TestSourceHygiene(unittest.TestCase):
    def test_no_old_single_server_constants(self):
        with open(
            os.path.join(ROOT, "i_GENTIC.py"), encoding="utf-8"
        ) as source_file:
            source = source_file.read()

        for name in (
            "STUDY_NOTIFICATION_CHANNEL_ID",
            "TEMP_VC_HUB_ID",
            "IGNORED_VOICE_CHANNEL_IDS",
            "EXCLUDED_VOICE_CHANNEL_IDS",
            "NAMED_PRESENCE_VCS",
            "CHAT_CHANNEL_IDS",
        ):
            self.assertIsNone(
                re.search(rf"\b{name}\b", source),
                name,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
