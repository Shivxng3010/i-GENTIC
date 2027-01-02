"""Phase 1 offline verification for i_GENTIC.

No Discord login, no Gemini network calls. Every test runs against a
throwaway SQLite database in the system temp directory.
"""

import asyncio
import inspect
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase1_")

# Must be set before importing the bot module: it loads .env, validates the
# token, and runs the DB migration at import time.
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase1.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402
from google.genai import types  # noqa: E402
from google.genai.errors import APIError  # noqa: E402


def make_tasks(count):
    return [
        (index, f"Task {index}", "06:00", 0)
        for index in range(1, count + 1)
    ]


def reset_tasks():
    conn = app.db_connect()
    conn.execute("DELETE FROM daily_tasks")
    conn.execute("DELETE FROM guild_configs")
    conn.commit()
    conn.close()

    app.plan_messages.clear()
    app.guild_config_cache.clear()

    for task_id in list(app.task_views):
        app.remove_task_view(task_id)


class _Candidate:
    def __init__(self, finish_reason):
        self.finish_reason = finish_reason


class _FakeResponse:
    def __init__(self, text, finish_reason=None):
        self.text = text
        self.candidates = (
            [_Candidate(finish_reason)] if finish_reason is not None else []
        )


class _FakeModels:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append(
            {"model": model, "contents": contents, "config": config}
        )

        if self.error is not None:
            raise self.error

        return self.response


class _FakeClient:
    def __init__(self, models):
        self.models = models


class TestGemini(unittest.TestCase):
    def _call(self, response=None, error=None):
        models = _FakeModels(response, error)
        client = _FakeClient(models)

        messages = [
            {"role": "system", "content": "SYS PROMPT"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "user", "content": "again"},
        ]

        with mock.patch.object(
            app.ai_chat, "get_gemini_client", return_value=client
        ):
            result = app.generate_chat_reply(messages)

        return result, models

    def test_request_shape_and_reply(self):
        result, models = self._call(_FakeResponse("  namaste  "))

        self.assertEqual(result, "namaste")
        self.assertEqual(len(models.calls), 1)

        call = models.calls[0]
        self.assertEqual(call["model"], "gemini-3.5-flash-lite")
        self.assertEqual(call["config"].system_instruction, "SYS PROMPT")
        self.assertEqual(call["config"].max_output_tokens, 4096)
        self.assertEqual(
            [content.role for content in call["contents"]],
            ["user", "model", "user"],
        )
        self.assertEqual(
            [content.parts[0].text for content in call["contents"]],
            ["hi", "hello", "again"],
        )

    def test_empty_reply_rejected(self):
        with self.assertRaises(ValueError):
            self._call(_FakeResponse("   "))

    def test_truncated_reply_rejected(self):
        with self.assertRaises(ValueError):
            self._call(
                _FakeResponse("partial", types.FinishReason.MAX_TOKENS)
            )

    def test_error_guidance(self):
        cases = [
            (400, "API key not valid", "GEMINI_API_KEY"),
            (401, "unauthorized", "GEMINI_API_KEY"),
            (403, "denied", "permission"),
            (404, "missing", "gemini-3.5-flash-lite"),
            (429, "quota", "rate limit"),
            (500, "boom", "server"),
            (503, "busy", "overloaded"),
            (418, "teapot", "try again later"),
        ]

        for code, message, needle in cases:
            error = APIError(code, {"error": {"message": message}})
            guidance = app.gemini_error_guidance(error)
            self.assertIn(needle.lower(), guidance.lower(), code)


class TestDatabase(unittest.TestCase):
    def test_wal_and_busy_timeout(self):
        conn = app.db_connect()
        self.assertEqual(
            conn.execute("PRAGMA journal_mode").fetchone()[0], "wal"
        )
        self.assertEqual(
            conn.execute("PRAGMA busy_timeout").fetchone()[0], 10000
        )
        conn.close()

    def test_schema(self):
        expected = {
            "study_sessions": {
                "id",
                "user_id",
                "duration",
                "session_date",
                "guild_id",
            },
            "daily_tasks": {
                "id",
                "user_id",
                "task_name",
                "time",
                "is_done",
                "guild_id",
                "last_reminded_date",
            },
            "live_sessions": {
                "user_id",
                "start_time",
                "mode",
                "channel_id",
                "accumulated_seconds",
                "resumed_at",
            },
            "temp_channels": {"channel_id", "owner_id", "created_at"},
        }

        conn = app.db_connect()

        for table, columns in expected.items():
            actual = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table})")
            }
            self.assertEqual(actual, columns, table)

        conn.close()

    def test_fresh_database_starts_in_wal(self):
        path = os.path.join(TMP_DIR, "fresh.db")
        previous = app.DB_PATH
        app.DB_PATH = path

        try:
            app._init_db_sync()
            conn = app.db_connect()
            self.assertEqual(
                conn.execute("PRAGMA journal_mode").fetchone()[0], "wal"
            )
            conn.close()
        finally:
            app.DB_PATH = previous

            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass


class TestPagination(unittest.TestCase):
    def test_thirty_tasks_split_25_5(self):
        pages = app.chunk_tasks(make_tasks(30))
        self.assertEqual([len(page) for page in pages], [25, 5])

    def test_view_accepts_25_and_rejects_26(self):
        view = app.ChecklistView(1, make_tasks(25))
        self.assertEqual(len(view.children), 25)

        with self.assertRaises(ValueError):
            app.ChecklistView(1, make_tasks(26))

    def test_button_label_truncated(self):
        view = app.ChecklistView(1, [(1, "x" * 200, "06:00", 0)])
        self.assertLessEqual(len(view.children[0].label), 80)

    def test_page_footer(self):
        embed = app.make_embed(make_tasks(2), 1, 2)
        self.assertEqual(embed.footer.text, "Page 1/2")


class _FakeMessage:
    def __init__(self, message_id):
        self.id = message_id
        self.edits = []
        self.deleted = False

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

    async def delete(self):
        self.deleted = True


class _FakeChannel:
    def __init__(self, messages):
        self.messages = messages

    async def fetch_message(self, message_id):
        return self.messages[message_id]


class TestPlanSync(unittest.TestCase):
    def setUp(self):
        reset_tasks()

        conn = app.db_connect()

        for index in range(1, 31):
            conn.execute(
                "INSERT INTO daily_tasks (user_id, task_name, time, is_done) "
                "VALUES (?, ?, ?, 0)",
                (9001, f"Task {index}", "06:00"),
            )

        conn.commit()
        conn.close()

    def tearDown(self):
        reset_tasks()

    def test_sync_edits_two_pages_and_deletes_surplus(self):
        messages = {
            101: _FakeMessage(101),
            102: _FakeMessage(102),
            103: _FakeMessage(103),
        }
        channel = _FakeChannel(messages)

        app.plan_messages[(9001, None)] = [(55, 101), (55, 102), (55, 103)]
        view = app.DMTaskView(1, "Task 1", 9001)

        with mock.patch.object(
            app.bot, "get_channel", return_value=channel
        ):
            asyncio.run(view.sync_plan_message())

        self.assertEqual(len(messages[101].edits), 1)
        self.assertEqual(len(messages[102].edits), 1)
        self.assertTrue(messages[103].deleted)

        self.assertEqual(len(messages[101].edits[0]["view"].children), 25)
        self.assertEqual(len(messages[102].edits[0]["view"].children), 5)
        self.assertEqual(
            messages[101].edits[0]["embed"].footer.text, "Page 1/2"
        )
        self.assertEqual(
            messages[102].edits[0]["embed"].footer.text, "Page 2/2"
        )

    def test_sync_without_refs_is_noop(self):
        view = app.DMTaskView(1, "Task 1", 9001)
        asyncio.run(view.sync_plan_message())


class TestPersistentViews(unittest.TestCase):
    def setUp(self):
        reset_tasks()

    def tearDown(self):
        reset_tasks()

    def test_registration_is_idempotent_and_persistent(self):
        view = app.register_task_view(4242, "Persist", 777)

        self.assertTrue(view.is_persistent())
        self.assertIs(
            app.register_task_view(4242, "Persist", 777), view
        )

        store = app.bot._connection._view_store
        self.assertIn((2, "dm_task_4242"), store._views[None])

        app.remove_task_view(4242)
        self.assertNotIn(
            (2, "dm_task_4242"), store._views.get(None, {})
        )

    def test_restart_registers_all_tasks(self):
        conn = app.db_connect()
        conn.execute(
            "INSERT INTO daily_tasks (user_id, task_name, time, is_done) "
            "VALUES (?, ?, ?, 0)",
            (501, "Pending A", "06:00"),
        )
        conn.execute(
            "INSERT INTO daily_tasks (user_id, task_name, time, is_done) "
            "VALUES (?, ?, ?, 0)",
            (502, "Pending B", "07:00"),
        )
        conn.execute(
            "INSERT INTO daily_tasks (user_id, task_name, time, is_done) "
            "VALUES (?, ?, ?, 1)",
            (503, "Done C", "08:00"),
        )
        conn.commit()
        conn.close()

        registered = asyncio.run(app.register_task_views())

        # Done tasks bhi register hote hain taaki duplicate click par
        # ephemeral "already done" mile, timeout na ho.
        self.assertEqual(registered, 3)
        self.assertEqual(len(app.task_views), 3)


class TestSurface(unittest.TestCase):
    def test_commands_and_aliases(self):
        tree = app.bot.tree

        for name in (
            "study",
            "ai",
            "kb",
            "memes",
            "remind",
            "setup",
            "modules",
            "help",
        ):
            self.assertIsNotNone(tree.get_command(name), name)

        study = tree.get_command("study")
        self.assertEqual(
            {child.name for child in study.commands},
            {"stats", "leaderboard", "plan", "friend", "milestones"},
        )

        friend = study.get_command("friend")
        self.assertIsNotNone(friend)
        self.assertEqual(
            {child.name for child in friend.commands},
            {"add", "remove", "list", "message"},
        )

        milestones = study.get_command("milestones")
        self.assertIsNotNone(milestones)
        self.assertEqual(
            {child.name for child in milestones.commands},
            {"list", "add", "remove", "config"},
        )

        for legacy in (
            "plan",
            "mystats",
            "leaderboard",
            "reset",
            "ask",
            "son_pool",
            "friend_add",
            "remove_friend",
            "friend_list",
            "friend_ping_message",
        ):
            self.assertIsNone(app.bot.get_command(legacy), legacy)
            self.assertIsNone(tree.get_command(legacy), legacy)

        self.assertIsNone(app.bot.help_command)

    def test_events_registered(self):
        handler = getattr(app.bot, "on_ready", None)
        self.assertIsNotNone(handler, "on_ready")
        self.assertTrue(inspect.iscoroutinefunction(handler), "on_ready")

        # Event listeners live in cogs now, registered via load_extension.
        for cog_name, events in (
            (
                "VoiceCog",
                (
                    "on_voice_state_update",
                    "on_guild_channel_create",
                    "on_guild_channel_delete",
                ),
            ),
            ("AIChatCog", ("on_message",)),
        ):
            cog = app.bot.get_cog(cog_name)
            self.assertIsNotNone(cog, cog_name)
            listeners = {name for name, _ in cog.get_listeners()}

            for event in events:
                self.assertIn(event, listeners, event)
                self.assertIn(event, app.bot.extra_events)

    def test_prefix(self):
        self.assertEqual(app.bot.command_prefix, "!")

    def test_source_hygiene(self):
        with open(
            os.path.join(ROOT, "i_GENTIC.py"), encoding="utf-8"
        ) as source_file:
            source = source_file.read()
        with open(
            os.path.join(ROOT, "db.py"), encoding="utf-8"
        ) as db_file:
            db_source = db_file.read()

        self.assertNotIn("sqlite3.connect(DB_PATH)", db_source)
        self.assertIn("sqlite3.connect(_config.DB_PATH, timeout=10)", db_source)
        self.assertNotIn("import requests", source)
        self.assertNotIn("OPENAI", source)
        self.assertNotIn("gpt-6-astra", source)
        self.assertIn("bot.run(DISCORD_BOT_TOKEN)", source)
        self.assertIsNone(re.search(r"bot\.run\(\s*[\"']", source))

        token_pattern = (
            r"[A-Za-z0-9_-]{24}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{25,}"
        )
        self.assertIsNone(re.search(token_pattern, source))
        self.assertIsNone(re.search(token_pattern, db_source))


if __name__ == "__main__":
    unittest.main(verbosity=2)
