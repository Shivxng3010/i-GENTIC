"""Phase 7 offline tests: reliable first-join VC notifications."""

import asyncio
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase7_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase7.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import discord  # noqa: E402
import i_GENTIC as app  # noqa: E402

GUILD_ID = 710000000000000001
GUILD_B_ID = 710000000000000002
TEXT_ID = 710000000000010001
TEXT_B_ID = 710000000000010002
VC_ID = 710000000000020001
VC_B_ID = 710000000000020002
PRESENCE_ID = 710000000000020003
IGNORED_ID = 710000000000020004
HUB_ID = 710000000000020005
TEMP_ID = 710000000000020006
MEMBER_ID = 710000000000030001
WATCHER_ID = 710000000000030002
CHAT_THREAD_ID = 710000000000050001

TEMP_CATEGORY_ID = 710000000000040001


class FakeMember:
    def __init__(self, member_id, guild, bot=False):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.display_name = f"User {member_id}"
        self.mention = f"<@{member_id}>"
        self.dms = []

    async def send(self, content, **kwargs):
        self.dms.append(content)


class FakeTextChannel(discord.TextChannel):
    def __init__(self, channel_id, guild, send_error=None):
        self.id = channel_id
        self.guild = guild
        self.send_error = send_error
        self.sent = []
        self.permissions = SimpleNamespace(
            view_channel=True,
            send_messages=True,
            mention_everyone=True,
        )

    @property
    def mention(self):
        return f"<#{self.id}>"

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append((content, kwargs))


class FakeThread:
    def __init__(self, thread_id, guild, send_error=None):
        self.id = thread_id
        self.guild = guild
        self.send_error = send_error
        self.archived = False
        self.sent = []
        self.edits = []

    async def send(self, content, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append((content, kwargs))

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

        if "archived" in kwargs:
            self.archived = kwargs["archived"]


class FakeVoiceChannel(discord.VoiceChannel):
    def __init__(self, channel_id, guild, category_id=None):
        self.id = channel_id
        self.guild = guild
        self.category_id = category_id
        self._members = []

    @property
    def members(self):
        return self._members

    @property
    def mention(self):
        return f"<#{self.id}>"

    def add_member(self, member):
        self._members.append(member)

    def remove_member(self, member):
        self._members.remove(member)


class FakeGuild:
    def __init__(self, guild_id):
        self.id = guild_id
        self._channels = {}
        self.voice_channels = []
        self.threads = {}
        self.members = {}
        self.me = FakeMember(guild_id + 999, self, bot=True)

    def add_channel(self, channel):
        self._channels[channel.id] = channel

        if isinstance(channel, discord.VoiceChannel):
            self.voice_channels.append(channel)

        return channel

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)

    def get_thread(self, thread_id):
        return self.threads.get(thread_id)

    def get_member(self, member_id):
        return self.members.get(member_id)

    async def fetch_member(self, member_id):
        member = self.members.get(member_id)

        if member is None:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"),
                "Unknown Member",
            )

        return member


class FakeBot:
    def __init__(self, guild):
        self.guild = guild

    def get_guild(self, guild_id):
        return self.guild if self.guild.id == guild_id else None

    def get_channel(self, channel_id):
        return self.guild.get_channel(channel_id)

    async def fetch_channel(self, channel_id):
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "Unknown Channel",
        )


class FakeVoiceState:
    def __init__(self, channel, self_video=False, self_stream=False):
        self.channel = channel
        self.self_video = self_video
        self.self_stream = self_stream


async def async_noop(*args, **kwargs):
    return None


def reset_all():
    conn = app.db_connect()

    for table in (
        "vc_notifications",
        "vc_friends",
        "vc_friend_messages",
        "live_sessions",
        "study_sessions",
        "guild_configs",
        "ai_usage",
        "feature_usage",
        "onboarding_threads",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()

    app.guild_config_cache.clear()
    app.state.study_vc_members.clear()
    app.state.temp_channel_ids.clear()
    app.state.temp_category_ids.clear()
    app.state.kick_timers.clear()
    app.state.voice_warning_sent.clear()
    app.state.ignored_channel_timers.clear()
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.modules_runtime.seed_guild(GUILD_ID, legacy=True)
    app.modules_runtime.seed_guild(GUILD_B_ID, legacy=True)


def configure(guild, **kwargs):
    app.save_guild_config(app.GuildConfig(guild_id=guild.id, **kwargs))


class VcNotificationTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()

        self.guild = FakeGuild(GUILD_ID)
        self.public_text = self.guild.add_channel(
            FakeTextChannel(TEXT_ID, self.guild)
        )
        self.vc = self.guild.add_channel(
            FakeVoiceChannel(VC_ID, self.guild)
        )
        self.member = FakeMember(MEMBER_ID, self.guild)
        self.watcher = FakeMember(WATCHER_ID, self.guild)
        self.guild.members[WATCHER_ID] = self.watcher
        self.chat = FakeThread(CHAT_THREAD_ID, self.guild)
        self.guild.threads[CHAT_THREAD_ID] = self.chat
        # Legacy local name used by the Phase 7 assertions below; delivery is
        # now exclusively to the watcher's onboarding chat thread.
        self.text = self.chat
        configure(self.guild, notification_channel_id=TEXT_ID)

        # Targeted pings only: watcher must have opted in to this friend and
        # already have a join-time chat thread.
        asyncio.run(
            app.add_vc_friend(GUILD_ID, WATCHER_ID, MEMBER_ID)
        )
        asyncio.run(
            app.save_onboarding_thread(
                GUILD_ID, WATCHER_ID, chat_thread_id=CHAT_THREAD_ID
            )
        )

        self.cog = app.bot.get_cog("VoiceCog")
        self.assertIsNotNone(self.cog)
        self.bot_patch = mock.patch.object(
            self.cog, "bot", FakeBot(self.guild)
        )
        self.bot_patch.start()

        # Keep the 2-minute accountability kick timer out of these tests.
        self.manage_patch = mock.patch.object(
            app.voice.VoiceCog,
            "manage_voice_warning",
            new=async_noop,
        )
        self.manage_patch.start()

    def tearDown(self):
        self.manage_patch.stop()
        self.bot_patch.stop()
        reset_all()

    def dispatch(self, member, before_channel, after_channel):
        asyncio.run(
            self.cog.on_voice_state_update(
                member,
                FakeVoiceState(before_channel),
                FakeVoiceState(after_channel),
            )
        )

    def reconcile(self, guilds):
        with mock.patch.object(
            self.cog, "bot", SimpleNamespace(guilds=guilds)
        ):
            asyncio.run(self.cog.reconcile_notifications())

    def claim(self, guild_id, channel_id, notifier_id=None):
        app.vc_claim_notification(guild_id, channel_id, notifier_id)

    def row(self, guild_id, channel_id):
        return app.vc_get_notification(guild_id, channel_id)


class TestFirstJoin(VcNotificationTestCase):
    def test_first_join_notifies_once_and_persists(self):
        self.vc.add_member(self.member)

        self.dispatch(self.member, None, self.vc)

        self.assertEqual(len(self.text.sent), 1)
        content, kwargs = self.text.sent[0]
        self.assertIn(self.vc.mention, content)
        self.assertIn(self.member.mention, content)
        self.assertIn(f"<@{WATCHER_ID}>", content)
        self.assertNotIn("@everyone", content)
        self.assertFalse(kwargs["allowed_mentions"].everyone)
        self.assertEqual(
            [user.id for user in kwargs["allowed_mentions"].users],
            [WATCHER_ID],
        )
        self.assertEqual(self.public_text.sent, [])
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))

    def test_archived_chat_thread_is_unarchived_before_ping(self):
        self.chat.archived = True
        self.vc.add_member(self.member)

        self.dispatch(self.member, None, self.vc)

        self.assertFalse(self.chat.archived)
        self.assertIn({"archived": False}, self.chat.edits)
        self.assertEqual(len(self.chat.sent), 1)

    def test_second_human_join_does_not_notify(self):
        self.vc.add_member(self.member)
        self.dispatch(self.member, None, self.vc)

        second = FakeMember(MEMBER_ID + 1, self.guild)
        self.vc.add_member(second)
        self.dispatch(second, None, self.vc)

        self.assertEqual(len(self.text.sent), 1)


class TestLeaveAndRejoin(VcNotificationTestCase):
    def test_last_human_leave_clears_state(self):
        self.vc.add_member(self.member)
        self.dispatch(self.member, None, self.vc)
        self.assertIn(VC_ID, app.state.study_vc_members)

        self.vc.remove_member(self.member)
        self.dispatch(self.member, self.vc, None)

        self.assertIsNone(self.row(GUILD_ID, VC_ID))
        self.assertNotIn(VC_ID, app.state.study_vc_members)

    def test_leave_then_rejoin_notifies_again(self):
        self.vc.add_member(self.member)
        self.dispatch(self.member, None, self.vc)

        self.vc.remove_member(self.member)
        self.dispatch(self.member, self.vc, None)
        self.assertIsNone(self.row(GUILD_ID, VC_ID))

        self.vc.add_member(self.member)
        self.dispatch(self.member, None, self.vc)

        self.assertEqual(len(self.text.sent), 2)
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))


class TestRestartReconcile(VcNotificationTestCase):
    def test_reconcile_seeds_occupied_channel_and_skips_reping(self):
        self.vc.add_member(self.member)
        self.reconcile([self.guild])

        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))

        second = FakeMember(MEMBER_ID + 1, self.guild)
        self.vc.add_member(second)
        self.dispatch(second, None, self.vc)

        self.assertEqual(len(self.text.sent), 0)

    def test_reconcile_empty_channel_deletes_stale_row(self):
        self.claim(GUILD_ID, VC_ID, self.member.id)
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))

        self.reconcile([self.guild])

        self.assertIsNone(self.row(GUILD_ID, VC_ID))


class TestChannelRules(VcNotificationTestCase):
    def test_presence_vc_first_join_notifies(self):
        presence = self.guild.add_channel(
            FakeVoiceChannel(PRESENCE_ID, self.guild)
        )
        configure(
            self.guild,
            notification_channel_id=TEXT_ID,
            presence_voice_ids={PRESENCE_ID: "StudyWithUs"},
        )
        presence.add_member(self.member)

        self.dispatch(self.member, None, presence)

        self.assertEqual(len(self.text.sent), 1)
        self.assertIsNotNone(self.row(GUILD_ID, PRESENCE_ID))

    def test_ignored_hub_and_temp_channels_do_not_notify(self):
        configure(
            self.guild,
            notification_channel_id=TEXT_ID,
            temp_hub_id=HUB_ID,
            ignored_voice_ids={IGNORED_ID},
        )
        app.state.temp_category_ids[GUILD_ID] = TEMP_CATEGORY_ID

        hub = self.guild.add_channel(
            FakeVoiceChannel(HUB_ID, self.guild, TEMP_CATEGORY_ID)
        )
        ignored = self.guild.add_channel(
            FakeVoiceChannel(IGNORED_ID, self.guild)
        )
        temp = self.guild.add_channel(
            FakeVoiceChannel(TEMP_ID, self.guild, TEMP_CATEGORY_ID)
        )

        for index, channel in enumerate((hub, ignored, temp)):
            with self.subTest(channel=channel.id):
                member = FakeMember(MEMBER_ID + 10 + index, self.guild)
                channel.add_member(member)

                self.dispatch(member, None, channel)

                self.assertEqual(len(self.text.sent), 0)
                self.assertIsNone(self.row(GUILD_ID, channel.id))


class TestNotificationErrors(VcNotificationTestCase):
    def test_missing_chat_thread_skips_without_channel_fallback(self):
        asyncio.run(
            app.delete_onboarding_thread(GUILD_ID, WATCHER_ID)
        )
        self.vc.add_member(self.member)

        with self.assertLogs("i_GENTIC", level="DEBUG") as logs:
            self.dispatch(self.member, None, self.vc)

        output = "\n".join(logs.output)
        self.assertIn("No existing chat thread", output)
        self.assertEqual(self.chat.sent, [])
        self.assertEqual(self.public_text.sent, [])
        self.assertEqual(self.watcher.dms, [])
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))

    def test_forbidden_send_is_logged_and_claim_kept(self):
        self.chat.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )
        self.vc.add_member(self.member)

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            self.dispatch(self.member, None, self.vc)

        output = "\n".join(logs.output)
        self.assertIn("Onboarding chat message failed", output)
        self.assertEqual(self.public_text.sent, [])
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))

    def test_http_exception_send_is_logged_and_claim_kept(self):
        self.chat.send_error = discord.HTTPException(
            SimpleNamespace(status=500, reason="Server Error"),
            "boom",
        )
        self.vc.add_member(self.member)

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            self.dispatch(self.member, None, self.vc)

        output = "\n".join(logs.output)
        self.assertIn("Onboarding chat message failed", output)
        self.assertEqual(self.public_text.sent, [])
        self.assertIsNotNone(self.row(GUILD_ID, VC_ID))


class TestGuildIsolation(VcNotificationTestCase):
    def test_clear_and_reconcile_do_not_touch_other_guild(self):
        guild_b = FakeGuild(GUILD_B_ID)
        guild_b.add_channel(FakeTextChannel(TEXT_B_ID, guild_b))
        vc_b = guild_b.add_channel(FakeVoiceChannel(VC_B_ID, guild_b))
        configure(guild_b, notification_channel_id=TEXT_B_ID)
        self.claim(GUILD_B_ID, VC_B_ID, 123)

        app.vc_clear_notification(GUILD_ID, VC_ID)
        self.reconcile([self.guild])

        self.assertIsNotNone(self.row(GUILD_B_ID, VC_B_ID))
        self.assertIsNone(self.row(GUILD_ID, VC_ID))


if __name__ == "__main__":
    unittest.main(verbosity=2)
