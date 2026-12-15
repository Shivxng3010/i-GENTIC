"""Phase 8 offline tests: persistent task reminders."""

import asyncio
import datetime
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase8_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase8.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import discord  # noqa: E402
import i_GENTIC as app  # noqa: E402

GUILD_ID = 810000000000000001
CHANNEL_ID = 810000000000020001
USER_ID = 810000000000030001


def http_error(error_cls, status, reason, message):
    return error_cls(
        SimpleNamespace(status=status, reason=reason),
        message,
    )


class FakeChannel:
    def __init__(self, channel_id, send_error=None):
        self.id = channel_id
        self.send_error = send_error
        self.sent = []

    async def send(self, content, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append((content, kwargs))


class FakeUser:
    def __init__(self, user_id, dm_error=None):
        self.id = user_id
        self.dm_error = dm_error
        self.dms = []

    async def send(self, content, **kwargs):
        if self.dm_error is not None:
            raise self.dm_error

        self.dms.append((content, kwargs))


class FakeBot:
    def __init__(self, channels=None, users=None):
        self.channels = channels or {}
        self.users = users or {}
        self.fetched_channels = []

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_channel(self, channel_id):
        self.fetched_channels.append(channel_id)
        channel = self.channels.get(channel_id)

        if channel is None:
            raise http_error(
                discord.NotFound, 404, "Not Found", "Unknown Channel"
            )

        return channel

    def get_user(self, user_id):
        return self.users.get(user_id)

    async def fetch_user(self, user_id):
        user = self.users.get(user_id)

        if user is None:
            raise http_error(
                discord.NotFound, 404, "Not Found", "Unknown User"
            )

        return user


class FakeResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self):
        self.guild = SimpleNamespace(id=GUILD_ID)
        self.channel_id = CHANNEL_ID
        self.user = SimpleNamespace(id=USER_ID)
        self.response = FakeResponse()


def reset_all():
    conn = app.db_connect()
    conn.execute("DELETE FROM task_reminders")
    conn.commit()
    conn.close()

    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.modules_runtime.seed_guild(GUILD_ID, legacy=True)


def iso_in(minutes):
    due = datetime.datetime.now(app.IST) + datetime.timedelta(minutes=minutes)
    return due.isoformat()


def create_reminder(
    task_text="Revise physics",
    due_in=-1,
    guild_id=GUILD_ID,
    channel_id=CHANNEL_ID,
    user_id=USER_ID,
):
    reminder_id = app.create_task_reminder(
        guild_id,
        channel_id,
        user_id,
        task_text,
        iso_in(due_in),
    )
    return reminder_id


def status_of(reminder_id):
    row = app.get_task_reminder(reminder_id)
    return row[7] if row else None


class ReminderTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        self.cog = app.bot.get_cog("ReminderCog")
        self.assertIsNotNone(self.cog)

    def tearDown(self):
        reset_all()

    def run_once(self, fake_bot):
        with mock.patch.object(self.cog, "bot", fake_bot):
            asyncio.run(self.cog.process_due_reminders_once())


class TestParseDuration(unittest.TestCase):
    def test_minutes(self):
        self.assertEqual(app.parse_duration("25m"), 25)
        self.assertEqual(app.parse_duration("45"), 45)
        self.assertEqual(app.parse_duration(" 45 "), 45)
        self.assertEqual(app.parse_duration("120m"), 120)

    def test_hours_and_combined(self):
        self.assertEqual(app.parse_duration("2h"), 120)
        self.assertEqual(app.parse_duration("1h 30m"), 90)
        self.assertEqual(app.parse_duration("1h30m"), 90)
        self.assertEqual(app.parse_duration("2h15m"), 135)

    def test_days_and_combined(self):
        self.assertEqual(app.parse_duration("2d"), 2880)
        self.assertEqual(app.parse_duration("1d 4h"), 1680)
        self.assertEqual(app.parse_duration("1d 2h 30m"), 1590)
        self.assertEqual(app.parse_duration("1d30m"), 1470)
        self.assertEqual(app.parse_duration("0d 2h"), 120)

    def test_hhmm(self):
        self.assertEqual(app.parse_duration("1:30"), 90)
        self.assertEqual(app.parse_duration("0:45"), 45)
        self.assertEqual(app.parse_duration("10:05"), 605)

    def test_invalid_and_non_positive(self):
        for value in (
            "",
            "   ",
            None,
            "0",
            "0m",
            "0h",
            "0d",
            "0:00",
            "-5m",
            "abc",
            "1:60",
            "1.5h",
            "1h 30",
            "1:5",
            "30m 1h",
            "1d 30",
            "30m 1d",
            "d",
            "1dd",
        ):
            with self.subTest(value=value):
                self.assertIsNone(app.parse_duration(value))

    def test_cap(self):
        maximum = app.reminders.MAX_DURATION_MINUTES
        self.assertEqual(app.parse_duration(f"{maximum}m"), maximum)
        self.assertIsNone(app.parse_duration(f"{maximum + 1}m"))
        self.assertIsNone(
            app.parse_duration(f"{maximum // (60 * 24) + 1}d")
        )


class TestParseDueDatetime(unittest.TestCase):
    def setUp(self):
        self.now = datetime.datetime(
            2026, 12, 12, 10, 0, tzinfo=app.IST
        )

    def test_iso_date_and_time(self):
        due = app.reminders.parse_due_datetime(
            "2026-12-20", "18:30", self.now
        )
        self.assertEqual(
            due,
            datetime.datetime(
                2026, 12, 20, 18, 30, tzinfo=app.IST
            ),
        )

    def test_today_and_tomorrow(self):
        due = app.reminders.parse_due_datetime(
            "today", "11:00", self.now
        )
        self.assertEqual(due.date(), self.now.date())
        self.assertEqual((due.hour, due.minute), (11, 0))

        due = app.reminders.parse_due_datetime(
            "tomorrow", "09:05", self.now
        )
        self.assertEqual(
            due.date(), self.now.date() + datetime.timedelta(days=1)
        )
        self.assertEqual((due.hour, due.minute), (9, 5))

    def test_dmy_date_and_time(self):
        due = app.reminders.parse_due_datetime(
            "30-10-2027", "12:00", self.now
        )
        self.assertEqual(
            due,
            datetime.datetime(
                2027, 10, 30, 12, 0, tzinfo=app.IST
            ),
        )

        short = app.reminders.parse_due_datetime(
            "1-1-2027", "00:00", self.now
        )
        self.assertEqual(
            short,
            datetime.datetime(
                2027, 1, 1, 0, 0, tzinfo=app.IST
            ),
        )

    def test_invalid_formats(self):
        for date_value, time_value in (
            ("2026-02-30", "10:00"),
            ("31-02-2027", "10:00"),
            ("32-10-2027", "10:00"),
            ("30-13-2027", "10:00"),
            ("30/10/2027", "10:00"),
            ("30-10-27", "10:00"),
            ("2026/12/20", "10:00"),
            ("2026-12-20", "24:00"),
            ("2026-12-20", "18:60"),
            ("2026-12-20", "6pm"),
            ("2026-12-20", "1:5"),
            ("", "10:00"),
            ("2026-12-20", ""),
        ):
            with self.subTest(date=date_value, time=time_value):
                self.assertIsNone(
                    app.reminders.parse_due_datetime(
                        date_value, time_value, self.now
                    )
                )

    def test_past_and_equal_rejected(self):
        self.assertIsNone(
            app.reminders.parse_due_datetime(
                "today", "09:59", self.now
            )
        )
        self.assertIsNone(
            app.reminders.parse_due_datetime(
                "today", "10:00", self.now
            )
        )

    def test_more_than_one_year_rejected(self):
        maximum = app.reminders.MAX_DURATION_MINUTES
        max_due = self.now + datetime.timedelta(minutes=maximum)

        self.assertIsNotNone(
            app.reminders.parse_due_datetime(
                max_due.date().isoformat(),
                "10:00",
                self.now,
            )
        )
        self.assertIsNone(
            app.reminders.parse_due_datetime(
                max_due.date().isoformat(),
                "10:01",
                self.now,
            )
        )


class TestReminderPersistence(ReminderTestCase):
    def test_create_and_list_are_guild_and_user_scoped(self):
        reminder_id = create_reminder()

        rows = app.list_pending_task_reminders(GUILD_ID, USER_ID)
        self.assertEqual([row[0] for row in rows], [reminder_id])
        self.assertEqual(rows[0][1], "Revise physics")

        self.assertEqual(
            app.list_pending_task_reminders(GUILD_ID, USER_ID + 1), []
        )
        self.assertEqual(
            app.list_pending_task_reminders(GUILD_ID + 1, USER_ID), []
        )

    def test_list_orders_by_due_at(self):
        later = create_reminder(task_text="Later", due_in=60)
        sooner = create_reminder(task_text="Sooner", due_in=10)

        rows = app.list_pending_task_reminders(GUILD_ID, USER_ID)
        self.assertEqual([row[0] for row in rows], [sooner, later])

    def test_cancel_is_owner_scoped_and_idempotent(self):
        reminder_id = create_reminder()

        self.assertFalse(
            app.cancel_task_reminder(reminder_id, GUILD_ID, USER_ID + 1)
        )
        self.assertFalse(
            app.cancel_task_reminder(reminder_id, GUILD_ID + 1, USER_ID)
        )
        self.assertTrue(
            app.cancel_task_reminder(reminder_id, GUILD_ID, USER_ID)
        )
        self.assertFalse(
            app.cancel_task_reminder(reminder_id, GUILD_ID, USER_ID)
        )

        self.assertEqual(
            app.list_pending_task_reminders(GUILD_ID, USER_ID), []
        )
        self.assertEqual(status_of(reminder_id), "cancelled")

    def test_mark_sent_is_atomic(self):
        reminder_id = create_reminder()

        self.assertTrue(app.mark_task_reminder_sent(reminder_id))
        self.assertFalse(app.mark_task_reminder_sent(reminder_id))
        self.assertEqual(status_of(reminder_id), "sent")

        self.assertTrue(app.mark_task_reminder_failed(reminder_id))
        self.assertEqual(status_of(reminder_id), "failed")


class TestDueDelivery(ReminderTestCase):
    def test_due_reminder_fires_once(self):
        reminder_id = create_reminder(due_in=-1)
        channel = FakeChannel(CHANNEL_ID)
        user = FakeUser(USER_ID)
        fake_bot = FakeBot({CHANNEL_ID: channel}, {USER_ID: user})

        self.run_once(fake_bot)

        self.assertEqual(len(channel.sent), 1)
        content, kwargs = channel.sent[0]
        self.assertIn(f"<@{USER_ID}>", content)
        self.assertIn("Revise physics", content)
        self.assertFalse(kwargs["allowed_mentions"].everyone)
        self.assertFalse(kwargs["allowed_mentions"].roles)
        self.assertEqual(status_of(reminder_id), "sent")

        self.run_once(fake_bot)
        self.assertEqual(len(channel.sent), 1)

    def test_overdue_reminder_fires_after_restart(self):
        reminder_id = create_reminder(task_text="Overdue task", due_in=-180)
        channel = FakeChannel(CHANNEL_ID)
        fake_bot = FakeBot({CHANNEL_ID: channel}, {})

        self.run_once(fake_bot)

        self.assertEqual(len(channel.sent), 1)
        self.assertIn("Overdue task", channel.sent[0][0])
        self.assertEqual(status_of(reminder_id), "sent")

    def test_future_reminder_does_not_fire(self):
        reminder_id = create_reminder(due_in=30)
        channel = FakeChannel(CHANNEL_ID)
        fake_bot = FakeBot({CHANNEL_ID: channel}, {})

        self.run_once(fake_bot)

        self.assertEqual(channel.sent, [])
        self.assertEqual(status_of(reminder_id), "pending")

    def test_cancelled_reminder_never_fires(self):
        reminder_id = create_reminder(due_in=-1)
        app.cancel_task_reminder(reminder_id, GUILD_ID, USER_ID)
        channel = FakeChannel(CHANNEL_ID)
        fake_bot = FakeBot({CHANNEL_ID: channel}, {})

        self.run_once(fake_bot)

        self.assertEqual(channel.sent, [])
        self.assertEqual(status_of(reminder_id), "cancelled")


class TestFallbacks(ReminderTestCase):
    def test_channel_forbidden_falls_back_to_dm(self):
        reminder_id = create_reminder(due_in=-1)
        channel = FakeChannel(
            CHANNEL_ID,
            send_error=http_error(
                discord.Forbidden, 403, "Forbidden", "Missing Permissions"
            ),
        )
        user = FakeUser(USER_ID)
        fake_bot = FakeBot({CHANNEL_ID: channel}, {USER_ID: user})

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            self.run_once(fake_bot)

        self.assertIn("falling back to DM", "\n".join(logs.output))
        self.assertEqual(len(user.dms), 1)
        self.assertIn("Revise physics", user.dms[0][0])
        self.assertEqual(status_of(reminder_id), "sent")

    def test_missing_channel_falls_back_to_dm(self):
        reminder_id = create_reminder(due_in=-1)
        user = FakeUser(USER_ID)
        fake_bot = FakeBot({}, {USER_ID: user})

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            self.run_once(fake_bot)

        self.assertIn("unavailable", "\n".join(logs.output))
        self.assertEqual(fake_bot.fetched_channels, [CHANNEL_ID])
        self.assertEqual(len(user.dms), 1)
        self.assertEqual(status_of(reminder_id), "sent")

    def test_channel_and_dm_failure_marks_failed(self):
        reminder_id = create_reminder(due_in=-1)
        channel = FakeChannel(
            CHANNEL_ID,
            send_error=http_error(
                discord.Forbidden, 403, "Forbidden", "Missing Permissions"
            ),
        )
        user = FakeUser(
            USER_ID,
            dm_error=http_error(
                discord.Forbidden, 403, "Forbidden", "Cannot send messages"
            ),
        )
        fake_bot = FakeBot({CHANNEL_ID: channel}, {USER_ID: user})

        with self.assertLogs("i_GENTIC", level="WARNING"):
            self.run_once(fake_bot)

        self.assertEqual(user.dms, [])
        self.assertEqual(status_of(reminder_id), "failed")


class TestAtCommand(ReminderTestCase):
    def invoke_at(self, date_value, time_value, task):
        group = app.bot.tree.get_command("remind")
        command = group.get_command("at")
        self.assertIsNotNone(command)
        interaction = FakeInteraction()

        asyncio.run(
            command.callback(
                self.cog,
                interaction,
                date_value,
                time_value,
                task,
            )
        )
        return interaction

    def test_future_at_reminder_is_stored(self):
        interaction = self.invoke_at(
            "tomorrow", "23:59", "Math revision"
        )

        rows = app.list_pending_task_reminders(GUILD_ID, USER_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "Math revision")
        self.assertEqual(len(interaction.response.messages), 1)

        content, kwargs = interaction.response.messages[0]
        self.assertIn("Reminder #", content)
        self.assertTrue(kwargs.get("ephemeral"))

    def test_invalid_at_reminder_is_rejected(self):
        interaction = self.invoke_at("2020-01-01", "10:00", "Old task")

        self.assertEqual(
            app.list_pending_task_reminders(GUILD_ID, USER_ID), []
        )
        self.assertIn(
            "Invalid date/time", interaction.response.messages[0][0]
        )


class TestCommandSurface(unittest.TestCase):
    def test_remind_group_and_subcommands(self):
        group = app.bot.tree.get_command("remind")
        self.assertIsNotNone(group)
        self.assertEqual(
            {child.name for child in group.commands},
            {"add", "at", "list", "cancel"},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
