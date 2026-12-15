"""Phase 3 offline verification: hybrid commands, AI limit, images, retry."""

import asyncio
import datetime
import inspect
import os
import re
import sys
import tempfile
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

from discord.ext import commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase3_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase3.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402
from google.genai.errors import APIError  # noqa: E402


def reset_all():
    conn = app.db_connect()
    conn.execute("DELETE FROM ai_usage")
    conn.execute("DELETE FROM daily_tasks")
    conn.execute("DELETE FROM guild_configs")
    conn.commit()
    conn.close()

    app.chat_histories.clear()
    app.chat_busy.clear()
    app.guild_config_cache.clear()


class _AsyncContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeChannel:
    def __init__(self, channel_id):
        self.id = channel_id
        self.replies = []

    def typing(self):
        return _AsyncContext()


class FakeMessage:
    def __init__(
        self,
        content="",
        *,
        author_id=7001,
        channel_id=9001,
        attachments=(),
        reference=None,
        referred_user=None,
        guild=None,
    ):
        self.content = content
        self.author = SimpleNamespace(
            id=author_id, bot=False, display_name=f"user{author_id}"
        )
        self.webhook_id = None
        self.channel = FakeChannel(channel_id)
        self.attachments = list(attachments)
        self.reference = reference
        self.referred_user = referred_user
        self.guild = guild

    async def reply(self, text, **kwargs):
        self.channel.replies.append(text)


class FakeAttachment:
    def __init__(self, mime_type, size, data):
        self.content_type = mime_type
        self.size = size
        self._data = data

    async def read(self):
        return self._data


def run_chat_turn(message, generate=None, extra=()):
    """Drive the registered on_message handler without Discord or network."""
    if generate is None:
        generate = mock.Mock(return_value="OK")

    ctx = SimpleNamespace(prefix=None)

    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(
                app.bot,
                "get_context",
                new=mock.AsyncMock(return_value=ctx),
            )
        )
        stack.enter_context(
            mock.patch.object(app.ai_chat, "bot_user_id", return_value=999)
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat, "generate_chat_reply", new=generate
            )
        )

        for patcher in extra:
            stack.enter_context(patcher)

        cog = app.bot.get_cog("AIChatCog")
        asyncio.run(cog.on_message(message))

    return generate


def reference_to(user_id):
    return SimpleNamespace(
        resolved=SimpleNamespace(author=SimpleNamespace(id=user_id))
    )


class TestHybridCommands(unittest.TestCase):
    def test_canonical_tree_registered(self):
        names = {command.name for command in app.bot.tree.get_commands()}

        self.assertTrue(
            {
                "study",
                "ai",
                "kb",
                "memes",
                "remind",
                "setup",
                "modules",
                "help",
            }
            <= names
        )

        for legacy in (
            "reset",
            "mystats",
            "leaderboard",
            "plan",
            "ask",
            "son_pool",
            "friend_add",
            "remove_friend",
            "friend_list",
            "friend_ping_message",
        ):
            self.assertIsNone(app.bot.get_command(legacy), legacy)
            self.assertIsNone(app.bot.tree.get_command(legacy), legacy)

    def test_plan_slash_option_is_schedule(self):
        study = app.bot.tree.get_command("study")
        self.assertIsNotNone(study)
        plan = study.get_command("plan")
        self.assertIsNotNone(plan)

        params = list(inspect.signature(plan.callback).parameters)
        self.assertIn("schedule", params)
        self.assertNotIn("schedule_text", params)


class TestAIUsage(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_ai_usage_table_exists(self):
        conn = app.db_connect()
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(ai_usage)")
        }
        conn.close()

        self.assertEqual(columns, {"user_id", "usage_date", "count"})

    def test_increment_is_per_user_and_per_day(self):
        today = "2026-11-29"
        yesterday = "2026-11-28"

        self.assertEqual(app.get_ai_usage(7001, today), 0)

        app.increment_ai_usage(7001, today)
        app.increment_ai_usage(7001, today)
        app.increment_ai_usage(7001, yesterday)
        app.increment_ai_usage(7002, today)

        self.assertEqual(app.get_ai_usage(7001, today), 2)
        self.assertEqual(app.get_ai_usage(7001, yesterday), 1)
        self.assertEqual(app.get_ai_usage(7002, today), 1)

    def test_cleanup_removes_only_old_rows(self):
        conn = app.db_connect()
        conn.execute(
            "INSERT INTO ai_usage (user_id, usage_date, count) "
            "VALUES (?, ?, ?)",
            (7001, "2020-01-01", 3),
        )
        conn.execute(
            "INSERT INTO ai_usage (user_id, usage_date, count) "
            "VALUES (?, ?, ?)",
            (7001, "2099-01-01", 1),
        )
        conn.commit()
        conn.close()

        app.cleanup_ai_usage(retention_days=30)

        conn = app.db_connect()
        rows = conn.execute(
            "SELECT usage_date FROM ai_usage"
        ).fetchall()
        conn.close()

        self.assertEqual([row[0] for row in rows], ["2099-01-01"])

    def test_limit_reset_text(self):
        morning = datetime.datetime(
            2026, 11, 29, 10, 0, tzinfo=app.IST
        )
        late = datetime.datetime(
            2026, 11, 29, 23, 30, tzinfo=app.IST
        )

        self.assertEqual(app.ai_limit_reset_text(morning), "14g 0m")
        self.assertEqual(app.ai_limit_reset_text(late), "30m")


class TestReplyDetection(unittest.TestCase):
    def test_no_reference(self):
        self.assertFalse(app.is_human_reply(FakeMessage("hi"), 999))

    def test_reply_to_bot(self):
        message = FakeMessage("hi", reference=reference_to(999))
        self.assertFalse(app.is_human_reply(message, 999))

    def test_reply_to_human_resolved(self):
        message = FakeMessage("hi", reference=reference_to(111))
        self.assertTrue(app.is_human_reply(message, 999))

    def test_reply_to_human_via_referred_user(self):
        message = FakeMessage(
            "hi",
            reference=SimpleNamespace(resolved=None),
            referred_user=SimpleNamespace(id=111),
        )
        self.assertTrue(app.is_human_reply(message, 999))

    def test_unresolved_reference_is_skipped_to_save_quota(self):
        message = FakeMessage(
            "hi", reference=SimpleNamespace(resolved=None)
        )
        self.assertTrue(app.is_human_reply(message, 999))


class TestChatGuards(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_human_reply_does_not_trigger_ai(self):
        message = FakeMessage("bro ok", reference=reference_to(111))

        generate = run_chat_turn(message)

        generate.assert_not_called()
        self.assertEqual(message.channel.replies, [])

    def test_reply_to_bot_triggers_ai(self):
        message = FakeMessage("bot help", reference=reference_to(999))

        generate = run_chat_turn(message)

        generate.assert_called_once()

    def test_guild_chat_channel_uses_real_guild_config(self):
        # get_guild_config is deliberately NOT patched: a missing import in
        # cogs/ai_chat.py must raise here instead of silently passing.
        guild = SimpleNamespace(id=4242)
        app.modules_runtime.seed_guild(4242, legacy=True)
        app.save_guild_config(
            app.GuildConfig(guild_id=4242, chat_channel_ids={9001})
        )
        message = FakeMessage("hi", guild=guild)

        generate = run_chat_turn(message)

        generate.assert_called_once()
        self.assertEqual(message.channel.replies, ["OK"])

    def test_guild_channel_not_configured_is_ignored(self):
        guild = SimpleNamespace(id=4242)
        app.save_guild_config(app.GuildConfig(guild_id=4242))
        message = FakeMessage("hi", guild=guild)

        generate = run_chat_turn(message)

        generate.assert_not_called()
        self.assertEqual(message.channel.replies, [])

    def test_limit_blocks_before_ai_without_increment(self):
        message = FakeMessage("hi")
        increment = mock.Mock()
        blocked = app.QuotaStatus(
            allowed=False,
            used=15,
            limit=15,
            reset_text="1m",
            tier="free",
        )

        generate = run_chat_turn(
            message,
            extra=[
                mock.patch.object(
                    app.ai_chat, "check_quota", return_value=blocked
                ),
                mock.patch.object(app.ai_chat, "record_usage", new=increment),
            ],
        )

        generate.assert_not_called()
        increment.assert_not_called()
        self.assertTrue(
            any("limit" in reply.lower() for reply in message.channel.replies)
        )

    def test_failed_ai_does_not_increment(self):
        message = FakeMessage("hi")
        error = APIError(503, {"error": {"message": "overloaded"}})
        increment = mock.Mock()
        generate = mock.Mock(side_effect=error)

        run_chat_turn(
            message,
            generate=generate,
            extra=[
                mock.patch.object(app.ai_chat, "record_usage", new=increment),
                mock.patch.object(app.ai_chat.time, "sleep"),
            ],
        )

        increment.assert_not_called()
        self.assertTrue(
            any(
                "overload" in reply.lower()
                for reply in message.channel.replies
            )
        )

    def test_successful_ai_increments_once(self):
        message = FakeMessage("hi")
        increment = mock.Mock()

        generate = run_chat_turn(
            message,
            extra=[
                mock.patch.object(app.ai_chat, "record_usage", new=increment)
            ],
        )

        generate.assert_called_once()
        increment.assert_called_once()
        self.assertEqual(increment.call_args[0][0], 7001)


class TestMultimodal(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_attachment_validation(self):
        attachments = [
            FakeAttachment("image/png", 3, b"aaa"),
            FakeAttachment("image/jpeg", 5 * 1024 * 1024, b"big"),
            FakeAttachment("text/plain", 3, b"txt"),
            FakeAttachment("image/webp", 3, b"www"),
            FakeAttachment("image/gif", 3, b"ggg"),
            FakeAttachment("image/png", 3, b"fourth"),
        ]

        images, skipped = asyncio.run(
            app.prepare_image_attachments(attachments)
        )

        self.assertEqual(
            [image["mime_type"] for image in images],
            ["image/png", "image/webp", "image/gif"],
        )
        self.assertEqual(
            [image["data"] for image in images],
            [b"aaa", b"www", b"ggg"],
        )
        self.assertEqual(skipped, 3)

    def test_parts_include_image_bytes(self):
        _, contents = app.split_chat_messages(
            [
                {
                    "role": "user",
                    "content": "what is this",
                    "images": [
                        {"data": b"abc", "mime_type": "image/png"}
                    ],
                }
            ]
        )

        parts = contents[0].parts

        self.assertEqual(parts[0].text, "what is this")
        self.assertEqual(parts[1].inline_data.mime_type, "image/png")
        self.assertEqual(parts[1].inline_data.data, b"abc")

    def test_empty_caption_fallback(self):
        _, one = app.split_chat_messages(
            [
                {
                    "role": "user",
                    "content": "",
                    "images": [
                        {"data": b"a", "mime_type": "image/png"}
                    ],
                }
            ]
        )
        self.assertEqual(one[0].parts[0].text, app.IMAGE_ONLY_CAPTION)

        _, two = app.split_chat_messages(
            [
                {
                    "role": "user",
                    "content": "",
                    "images": [
                        {"data": b"a", "mime_type": "image/png"},
                        {"data": b"b", "mime_type": "image/jpeg"},
                    ],
                }
            ]
        )
        self.assertEqual(two[0].parts[0].text, app.MULTI_IMAGE_CAPTION)

    def test_image_only_message_reaches_ai_without_storing_blob(self):
        message = FakeMessage(
            "",
            attachments=[FakeAttachment("image/png", 3, b"abc")],
        )

        generate = run_chat_turn(message)
        sent = generate.call_args[0][0][-1]

        self.assertEqual(sent["content"], "")
        self.assertEqual(sent["images"][0]["data"], b"abc")

        key = (message.channel.id, message.author.id)
        self.assertNotIn("images", app.chat_histories[key][0])

    def test_skipped_image_sends_brief_note(self):
        message = FakeMessage(
            "hi",
            attachments=[FakeAttachment("text/plain", 3, b"x")],
        )

        run_chat_turn(message)

        self.assertTrue(
            any("skip" in reply.lower() for reply in message.channel.replies)
        )


class _Models:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def generate_content(self, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)

        if isinstance(outcome, Exception):
            raise outcome

        return outcome


def _ok(text="ok"):
    return SimpleNamespace(text=text, candidates=[])


class TestGeminiRetry(unittest.TestCase):
    def _call(self, models):
        client = SimpleNamespace(models=models)

        with mock.patch.object(
            app.ai_chat, "get_gemini_client", return_value=client
        ), mock.patch.object(app.ai_chat.time, "sleep") as sleep:
            try:
                result = app.generate_chat_reply(
                    [{"role": "user", "content": "hi"}]
                )
                return result, sleep
            except APIError as error:
                return error, sleep

    def test_transient_503_retried_then_success(self):
        error = APIError(503, {"error": {"message": "model overloaded"}})
        models = _Models([error, error, _ok()])

        result, sleep = self._call(models)

        self.assertEqual(result, "ok")
        self.assertEqual(models.calls, 3)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list], [1, 2]
        )

    def test_permanent_503_raises_after_two_retries(self):
        error = APIError(503, {"error": {"message": "overloaded"}})
        models = _Models([error, error, error])

        result, sleep = self._call(models)

        self.assertIsInstance(result, APIError)
        self.assertEqual(models.calls, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_non_transient_error_not_retried(self):
        error = APIError(400, {"error": {"message": "bad request"}})
        models = _Models([error])

        result, sleep = self._call(models)

        self.assertIsInstance(result, APIError)
        self.assertEqual(models.calls, 1)
        sleep.assert_not_called()


class TestSourceHygiene(unittest.TestCase):
    def test_phase3_features_present(self):
        with open(
            os.path.join(ROOT, "i_GENTIC.py"), encoding="utf-8"
        ) as source_file:
            source = source_file.read()
        with open(
            os.path.join(ROOT, "db.py"), encoding="utf-8"
        ) as db_file:
            db_source = db_file.read()
        with open(
            os.path.join(ROOT, "cogs", "ai_chat.py"), encoding="utf-8"
        ) as ai_file:
            ai_source = ai_file.read()
        with open(
            os.path.join(ROOT, "cogs", "study.py"), encoding="utf-8"
        ) as study_file:
            study_source = study_file.read()

        self.assertIn("study_group.command", study_source)
        self.assertIn("PRIMARY KEY (user_id, usage_date)", db_source)
        self.assertIn("Part.from_bytes", ai_source)
        self.assertIn("ai_group.command", ai_source)
        self.assertNotIn("schedule_text: str", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
