"""Phase 12 offline tests: per-member onboarding threads."""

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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase12_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase12.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import discord  # noqa: E402
import i_GENTIC as app  # noqa: E402

GUILD_ID = 820000000000000001
GUILD_B_ID = 820000000000000002
CHAT_PARENT_ID = 820000000000010001
ANNOUNCE_PARENT_ID = 820000000000010002
CHAT_PARENT_B_ID = 820000000000010003
ANNOUNCE_PARENT_B_ID = 820000000000010004
MEMBER_ID = 820000000000030001
OTHER_ID = 820000000000030003
BOT_MEMBER_ID = 820000000000030999
STAFF_ID = 820000000000030002

_next_thread_id = 820000000000050000


def next_thread_id():
    global _next_thread_id
    _next_thread_id += 1
    return _next_thread_id


class FakePermissions:
    def __init__(self, manage_guild=True):
        self.manage_guild = manage_guild
        self.view_channel = True
        self.manage_threads = True
        self.create_private_threads = True
        self.send_messages = True
        self.send_messages_in_threads = True
        self.read_message_history = True


class FakeMember:
    def __init__(self, member_id, guild, bot=False, display_name=None):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.display_name = display_name or f"User {member_id}"
        self.mention = f"<@{member_id}>"
        self.guild_permissions = FakePermissions()
        self.dms = []

    async def send(self, content, **kwargs):
        self.dms.append((content, kwargs))


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id
        self.name = "role"


class FakeTextChannel(discord.TextChannel):
    def __init__(self, channel_id, guild):
        self.id = channel_id
        self.guild = guild
        self._permissions = FakePermissions()
        self.created_threads = []

    @property
    def mention(self):
        return f"<#{self.id}>"

    def permissions_for(self, member):
        return self._permissions

    async def create_thread(self, **kwargs):
        thread = FakeThread(next_thread_id(), self, kwargs["name"])
        self.created_threads.append(kwargs)
        self.guild.threads[thread.id] = thread
        return thread


class FakeThread:
    """Matches discord.py 2.7.1 Thread (no set_permissions method)."""

    def __init__(self, thread_id, parent, name):
        self.id = thread_id
        self.parent = parent
        self.parent_id = parent.id
        self.guild = parent.guild
        self.name = name
        self.archived = False
        self.locked = False
        self.deleted = False
        self.delete_error = None
        self.delete_reasons = []
        self.members = []
        self.sent = []
        self.edits = []

    @property
    def mention(self):
        return f"<#{self.id}>"

    async def add_user(self, member):
        if member not in self.members:
            self.members.append(member)

    async def send(self, content, **kwargs):
        self.sent.append((content, kwargs))

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

        if "archived" in kwargs:
            self.archived = kwargs["archived"]

        if "locked" in kwargs:
            self.locked = kwargs["locked"]

    async def delete(self, *, reason=None):
        if self.delete_error is not None:
            raise self.delete_error

        self.deleted = True
        self.delete_reasons.append(reason)
        self.guild.threads.pop(self.id, None)


class FakeGuild:
    def __init__(self, guild_id):
        self.id = guild_id
        self.name = f"Guild {guild_id}"
        self.channels = {}
        self.threads = {}
        self.members = {}
        self.roles = {}
        self.default_role = FakeRole(guild_id + 1)
        self.me = FakeMember(guild_id + 999, self, bot=True)
        self.premium_tier = 0
        self.roles[self.default_role.id] = self.default_role
        self.roles[self.me.id] = self.me

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    def add_member(self, member):
        self.members[member.id] = member
        return member

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_thread(self, thread_id):
        return self.threads.get(thread_id)

    def get_member(self, member_id):
        return self.members.get(member_id)

    async def fetch_member(self, member_id):
        member = self.members.get(member_id)

        if member is None:
            raise not_found("member")

        return member


class FakeBot:
    def __init__(self, *guilds):
        self.guilds_map = {guild.id: guild for guild in guilds}

    def get_guild(self, guild_id):
        return self.guilds_map.get(guild_id)

    def get_channel(self, channel_id):
        return None

    async def fetch_channel(self, channel_id):
        raise not_found("channel")

    def get_user(self, user_id):
        return None


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.deferred = False

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))

    async def defer(self, ephemeral=False):
        self.deferred = True


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self, guild, member, channel_id=None):
        self.guild = guild
        self.guild_id = guild.id if guild is not None else None
        self.channel_id = channel_id
        self.user = member
        self.client = None
        self.response = FakeResponse()
        self.followup = FakeFollowup()


def not_found(what):
    return discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found"),
        f"Unknown {what}",
    )


def make_permissions(**overrides):
    permissions = FakePermissions()

    for key, value in overrides.items():
        setattr(permissions, key, value)

    return permissions


def reset_all():
    conn = app.db_connect()

    for table in (
        "onboarding_threads",
        "guild_configs",
        "vc_notifications",
        "vc_friends",
        "vc_friend_messages",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()
    app.guild_config_cache.clear()
    app.onboarding_threads._PURGING.clear()
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.modules_runtime.seed_guild(GUILD_ID, legacy=True)


class OnboardingTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()

        self.guild = FakeGuild(GUILD_ID)
        self.chat_parent = self.guild.add_channel(
            FakeTextChannel(CHAT_PARENT_ID, self.guild)
        )
        self.announce_parent = self.guild.add_channel(
            FakeTextChannel(ANNOUNCE_PARENT_ID, self.guild)
        )
        self.member = self.guild.add_member(
            FakeMember(MEMBER_ID, self.guild)
        )
        self.bot = FakeBot(self.guild)

    def tearDown(self):
        reset_all()

    def configure(self, enabled=1, chat_parent=None, announce_parent=None):
        config = app.GuildConfig(
            guild_id=self.guild.id,
            onboarding_chat_channel_id=(
                chat_parent.id
                if chat_parent is not None
                else self.chat_parent.id
            ),
            onboarding_announce_channel_id=(
                announce_parent.id
                if announce_parent is not None
                else self.announce_parent.id
            ),
            onboarding_enabled=enabled,
        )
        app.save_guild_config(config)
        return config

    def ensure(self, member=None, config=None):
        return asyncio.run(
            app.onboarding_threads.ensure_onboarding_threads(
                self.bot, member or self.member, config
            )
        )

    def row(self, user_id=MEMBER_ID, guild_id=GUILD_ID):
        return asyncio.run(
            app.get_onboarding_thread(guild_id, user_id)
        )


class TestDbHelpers(OnboardingTestCase):
    def test_save_and_get_roundtrip(self):
        asyncio.run(
            app.save_onboarding_thread(
                GUILD_ID, MEMBER_ID, chat_thread_id=11,
                announce_thread_id=22,
            )
        )
        self.assertEqual(self.row(), (11, 22))
        self.assertEqual(
            asyncio.run(app.list_onboarding_threads(GUILD_ID)),
            [(MEMBER_ID, 11, 22)],
        )
        self.assertEqual(
            asyncio.run(app.get_onboarding_thread_by_announce(22)),
            (GUILD_ID, MEMBER_ID),
        )

    def test_upsert_keeps_existing_ids(self):
        asyncio.run(
            app.save_onboarding_thread(
                GUILD_ID, MEMBER_ID, chat_thread_id=11
            )
        )
        asyncio.run(
            app.save_onboarding_thread(
                GUILD_ID, MEMBER_ID, announce_thread_id=22
            )
        )
        self.assertEqual(self.row(), (11, 22))

    def test_delete(self):
        asyncio.run(
            app.save_onboarding_thread(
                GUILD_ID, MEMBER_ID, chat_thread_id=11,
                announce_thread_id=22,
            )
        )
        asyncio.run(app.delete_onboarding_thread(GUILD_ID, MEMBER_ID))
        self.assertIsNone(self.row())


class TestEnsureThreads(OnboardingTestCase):
    def test_disabled_creates_nothing(self):
        self.configure(enabled=0)
        chat, announce = self.ensure()
        self.assertIsNone(chat)
        self.assertIsNone(announce)
        self.assertEqual(self.chat_parent.created_threads, [])

    def test_missing_parent_creates_nothing(self):
        config = self.configure()
        config.onboarding_chat_channel_id = 123456789
        app.save_guild_config(config)

        chat, announce = self.ensure()
        self.assertIsNone(chat)
        self.assertIsNone(announce)
        self.assertEqual(self.announce_parent.created_threads, [])

    def test_bots_are_skipped(self):
        self.configure()
        bot_member = FakeMember(BOT_MEMBER_ID, self.guild, bot=True)
        chat, announce = self.ensure(bot_member)
        self.assertIsNone(chat)
        self.assertIsNone(announce)

    def test_creates_both_private_threads(self):
        self.configure()
        chat, announce = self.ensure()

        self.assertIsNotNone(chat)
        self.assertIsNotNone(announce)
        self.assertFalse(hasattr(chat, "set_permissions"))
        self.assertEqual(len(self.chat_parent.created_threads), 1)
        self.assertEqual(len(self.announce_parent.created_threads), 1)

        chat_kwargs = self.chat_parent.created_threads[0]
        self.assertEqual(
            chat_kwargs["type"], discord.ChannelType.private_thread
        )
        self.assertEqual(chat_kwargs["auto_archive_duration"], 4320)
        self.assertFalse(chat_kwargs["invitable"])
        self.assertTrue(chat.name.endswith(" • Chat"))
        self.assertLessEqual(len(chat.name), 100)
        self.assertTrue(announce.name.endswith(" • Announcements"))
        self.assertEqual(
            self.announce_parent.created_threads[0][
                "auto_archive_duration"
            ],
            10080,
        )

        self.assertEqual(chat.members, [self.member])
        self.assertEqual(announce.members, [self.member])
        self.assertEqual(self.row(), (chat.id, announce.id))

    def test_chat_thread_is_unlocked_for_member(self):
        self.configure()
        chat, _ = self.ensure()
        self.assertFalse(chat.locked)
        self.assertIn(self.member, chat.members)

    def test_announce_thread_is_locked(self):
        self.configure()
        _, announce = self.ensure()
        self.assertTrue(announce.locked)
        self.assertIn(self.member, announce.members)

    def test_welcome_messages_ping_only_the_member(self):
        self.configure()
        chat, announce = self.ensure()

        for thread in (chat, announce):
            self.assertEqual(len(thread.sent), 1)
            content, kwargs = thread.sent[0]
            self.assertIn(self.member.mention, content)
            allowed = kwargs["allowed_mentions"]
            self.assertEqual(allowed.users, [self.member])
            self.assertFalse(allowed.everyone)
            self.assertFalse(allowed.roles)

    def test_rejoin_reuses_and_unarchives_threads(self):
        self.configure()
        chat, announce = self.ensure()
        chat.archived = True
        announce.archived = True
        chat.members.clear()
        announce.members.clear()

        chat_again, announce_again = self.ensure()

        self.assertIs(chat_again, chat)
        self.assertIs(announce_again, announce)
        self.assertEqual(len(self.chat_parent.created_threads), 1)
        self.assertEqual(len(self.announce_parent.created_threads), 1)
        self.assertFalse(chat.archived)
        self.assertFalse(announce.archived)
        self.assertIn(self.member, chat.members)
        self.assertIn(self.member, announce.members)

    def test_missing_thread_is_recreated(self):
        self.configure()
        chat, announce = self.ensure()
        del self.guild.threads[chat.id]

        chat_again, announce_again = self.ensure()

        self.assertIsNot(chat_again, chat)
        self.assertIs(announce_again, announce)
        self.assertEqual(len(self.chat_parent.created_threads), 2)
        self.assertEqual(len(self.announce_parent.created_threads), 1)
        self.assertEqual(
            self.row(), (chat_again.id, announce.id)
        )

    def test_lock_failure_does_not_block_thread_creation(self):
        self.configure()

        async def broken_lock(*args, **kwargs):
            raise discord.Forbidden(
                SimpleNamespace(status=403, reason="Forbidden"),
                "Missing Permissions",
            )

        with mock.patch.object(
            FakeThread,
            "edit",
            side_effect=broken_lock,
        ):
            chat, announce = self.ensure()

        self.assertIsNotNone(chat)
        self.assertIsNotNone(announce)
        self.assertIsNotNone(self.row())

    def test_long_display_name_is_capped(self):
        self.configure()
        self.member.display_name = "N" * 200
        chat, _ = self.ensure()
        self.assertLessEqual(len(chat.name), 100)
        self.assertTrue(chat.name.endswith(" • Chat"))


class TestAnnouncements(OnboardingTestCase):
    def test_send_pings_the_member(self):
        self.configure()
        _, announce = self.ensure()

        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_ID, MEMBER_ID, "⏰ Reminder: study"
            )
        )

        self.assertTrue(sent)
        content, kwargs = announce.sent[-1]
        self.assertTrue(content.startswith(self.member.mention))
        self.assertIn("Reminder: study", content)
        allowed = kwargs["allowed_mentions"]
        self.assertEqual(allowed.users, [self.member])
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.roles)

    def test_existing_mention_is_not_duplicated(self):
        self.configure()
        _, announce = self.ensure()
        text = f"{self.member.mention} already mentioned"

        asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_ID, MEMBER_ID, text
            )
        )

        content, _ = announce.sent[-1]
        self.assertEqual(content, text)
        self.assertEqual(content.count(f"<@{MEMBER_ID}>"), 1)

    def test_archived_thread_is_unarchived_before_send(self):
        self.configure()
        _, announce = self.ensure()
        announce.archived = True

        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_ID, MEMBER_ID, "hello"
            )
        )

        self.assertTrue(sent)
        self.assertFalse(announce.archived)
        self.assertEqual(announce.edits[-1], {"archived": False})

    def test_missing_thread_is_not_recreated(self):
        self.configure()
        chat, announce = self.ensure()
        del self.guild.threads[announce.id]

        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_ID, MEMBER_ID, "hello"
            )
        )

        self.assertFalse(sent)
        self.assertEqual(len(self.announce_parent.created_threads), 1)
        self.assertEqual(self.row(), (chat.id, announce.id))

    def test_chat_target_uses_the_chat_thread(self):
        self.configure()
        chat, announce = self.ensure()

        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot,
                GUILD_ID,
                MEMBER_ID,
                "friend ping",
                thread="chat",
            )
        )

        self.assertTrue(sent)
        self.assertEqual(chat.sent[-1][0], f"{self.member.mention} friend ping")
        self.assertEqual(len(announce.sent), 1)

    def test_missing_chat_thread_is_not_created(self):
        self.configure()
        chat, _ = self.ensure()
        del self.guild.threads[chat.id]

        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot,
                GUILD_ID,
                MEMBER_ID,
                "friend ping",
                thread="chat",
            )
        )

        self.assertFalse(sent)
        self.assertEqual(len(self.chat_parent.created_threads), 1)

    def test_returns_false_when_nothing_is_available(self):
        self.configure(enabled=0)
        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_ID, MEMBER_ID, "hello"
            )
        )
        self.assertFalse(sent)

    def test_returns_false_for_unknown_guild(self):
        sent = asyncio.run(
            app.onboarding_threads.send_member_thread_message(
                self.bot, GUILD_B_ID, MEMBER_ID, "hello"
            )
        )
        self.assertFalse(sent)

    def test_archive_on_leave_keeps_rows(self):
        self.configure()
        chat, announce = self.ensure()

        asyncio.run(
            app.onboarding_threads.archive_member_threads(
                self.bot, self.member
            )
        )

        self.assertTrue(chat.archived)
        self.assertTrue(announce.archived)
        self.assertEqual(self.row(), (chat.id, announce.id))

    def test_is_announce_thread_is_guild_scoped(self):
        self.configure()
        _, announce = self.ensure()

        self.assertTrue(
            asyncio.run(
                app.onboarding_threads.is_announce_thread(
                    GUILD_ID, announce.id
                )
            )
        )
        self.assertFalse(
            asyncio.run(
                app.onboarding_threads.is_announce_thread(
                    GUILD_B_ID, announce.id
                )
            )
        )
        self.assertFalse(
            asyncio.run(
                app.onboarding_threads.is_announce_thread(
                    GUILD_ID, 999999
                )
            )
        )


class TestOnboardingCog(OnboardingTestCase):
    def make_cog(self):
        return app.onboarding.OnboardingCog(self.bot)

    def test_join_skips_bots(self):
        self.configure()
        cog = self.make_cog()
        bot_member = FakeMember(BOT_MEMBER_ID, self.guild, bot=True)

        asyncio.run(cog.on_member_join(bot_member))

        self.assertEqual(self.chat_parent.created_threads, [])

    def test_join_respects_disable(self):
        self.configure(enabled=0)
        cog = self.make_cog()

        asyncio.run(cog.on_member_join(self.member))

        self.assertEqual(self.chat_parent.created_threads, [])
        self.assertIsNone(self.row())

    def test_join_creates_threads_when_enabled(self):
        self.configure()
        cog = self.make_cog()

        asyncio.run(cog.on_member_join(self.member))

        self.assertIsNotNone(self.row())
        self.assertEqual(len(self.chat_parent.created_threads), 1)

    def test_leave_archives_threads(self):
        self.configure()
        cog = self.make_cog()
        chat, announce = asyncio.run(
            app.onboarding_threads.ensure_onboarding_threads(
                self.bot, self.member
            )
        )

        asyncio.run(cog.on_member_remove(self.member))

        self.assertTrue(chat.archived)
        self.assertTrue(announce.archived)

    def test_announce_thread_commands_are_blocked(self):
        self.configure()
        cog = self.make_cog()
        _, announce = asyncio.run(
            app.onboarding_threads.ensure_onboarding_threads(
                self.bot, self.member
            )
        )
        interaction = FakeInteraction(
            self.guild, self.member, channel_id=announce.id
        )

        allowed = asyncio.run(cog.interaction_check(interaction))

        self.assertFalse(allowed)
        self.assertEqual(len(interaction.response.messages), 1)
        content, kwargs = interaction.response.messages[0]
        self.assertIn("read-only", content)
        self.assertTrue(kwargs["ephemeral"])

    def test_chat_and_dm_interactions_are_allowed(self):
        self.configure()
        cog = self.make_cog()
        chat, _ = asyncio.run(
            app.onboarding_threads.ensure_onboarding_threads(
                self.bot, self.member
            )
        )

        chat_interaction = FakeInteraction(
            self.guild, self.member, channel_id=chat.id
        )
        self.assertTrue(
            asyncio.run(cog.interaction_check(chat_interaction))
        )

        dm_interaction = FakeInteraction(None, self.member)
        self.assertTrue(
            asyncio.run(cog.interaction_check(dm_interaction))
        )


class TestBackfill(OnboardingTestCase):
    def test_list_vc_watchers_is_guild_scoped(self):
        asyncio.run(app.add_vc_friend(GUILD_ID, MEMBER_ID, 111))
        asyncio.run(app.add_vc_friend(GUILD_ID, OTHER_ID, 111))
        asyncio.run(app.add_vc_friend(GUILD_B_ID, MEMBER_ID, 111))

        self.assertEqual(
            set(asyncio.run(app.list_vc_watchers(GUILD_ID))),
            {MEMBER_ID, OTHER_ID},
        )
        self.assertEqual(
            asyncio.run(app.list_vc_watchers(GUILD_B_ID)), [MEMBER_ID]
        )

    def test_plan_batch_skips_ready_and_respects_headroom(self):
        first = SimpleNamespace(id=1)
        second = SimpleNamespace(id=2)
        third = SimpleNamespace(id=3)
        existing = {1: (11, 22), 2: (33, None)}

        selected, remaining, used = app.onboarding_backfill.plan_batch(
            [first, second, third], existing, headroom=1
        )

        self.assertEqual(selected, [second])
        self.assertEqual(remaining, [third])
        self.assertEqual(used, 1)

    def test_plan_batch_with_zero_headroom(self):
        first = SimpleNamespace(id=1)

        selected, remaining, used = app.onboarding_backfill.plan_batch(
            [first], {}, headroom=0
        )

        self.assertEqual(selected, [])
        self.assertEqual(remaining, [first])
        self.assertEqual(used, 0)

    def test_prepare_backfill_watchers_only(self):
        self.configure()
        self.guild.add_member(FakeMember(OTHER_ID, self.guild))
        asyncio.run(app.add_vc_friend(GUILD_ID, MEMBER_ID, 111))

        result = asyncio.run(
            app.onboarding_backfill.prepare_backfill(
                self.guild, "watchers"
            )
        )

        self.assertEqual([member.id for member in result.selected], [MEMBER_ID])
        self.assertEqual(result.targets, 1)
        self.assertEqual(result.already, 0)

    def test_prepare_backfill_all_puts_watchers_first(self):
        self.configure()
        self.guild.add_member(FakeMember(OTHER_ID, self.guild))
        asyncio.run(app.add_vc_friend(GUILD_ID, MEMBER_ID, 111))

        result = asyncio.run(
            app.onboarding_backfill.prepare_backfill(self.guild, "all")
        )

        self.assertEqual(
            [member.id for member in result.selected],
            [MEMBER_ID, OTHER_ID],
        )
        self.assertEqual(result.needed, 4)

    def test_prepare_backfill_orders_watchers_then_newest_joins(self):
        self.configure()
        other = self.guild.add_member(FakeMember(OTHER_ID, self.guild))
        third = self.guild.add_member(
            FakeMember(OTHER_ID + 1, self.guild)
        )
        self.member.joined_at = SimpleNamespace(timestamp=lambda: 100)
        other.joined_at = SimpleNamespace(timestamp=lambda: 300)
        third.joined_at = SimpleNamespace(timestamp=lambda: 200)
        asyncio.run(app.add_vc_friend(GUILD_ID, MEMBER_ID, 111))

        result = asyncio.run(
            app.onboarding_backfill.prepare_backfill(self.guild, "all")
        )

        self.assertEqual(
            [member.id for member in result.selected],
            [MEMBER_ID, OTHER_ID, OTHER_ID + 1],
        )

    def test_prepare_backfill_skips_ready_members(self):
        self.configure()
        asyncio.run(app.add_vc_friend(GUILD_ID, MEMBER_ID, 111))
        asyncio.run(
            app.onboarding_threads.ensure_onboarding_threads(
                self.bot, self.member
            )
        )

        result = asyncio.run(
            app.onboarding_backfill.prepare_backfill(
                self.guild, "watchers"
            )
        )

        self.assertEqual(result.selected, [])
        self.assertEqual(result.remaining, 0)
        self.assertEqual(result.already, 1)

    def test_run_backfill_is_idempotent_and_sends_dm_summary(self):
        config = self.configure()

        with mock.patch.object(
            app.onboarding_backfill, "ONBOARDING_BACKFILL_DELAY_SECONDS", 0
        ):
            asyncio.run(
                app.onboarding_backfill._run_backfill(
                    self.bot,
                    self.guild,
                    config,
                    [self.member],
                    0,
                    self.member,
                )
            )

        chat_id, announce_id = self.row()
        chat = self.guild.threads[chat_id]
        announce = self.guild.threads[announce_id]
        self.assertEqual(chat.sent, [])
        self.assertEqual(announce.sent, [])
        self.assertIn("finished", self.member.dms[-1][0])

        result = asyncio.run(
            app.onboarding_backfill.prepare_backfill(
                self.guild, "member", self.member
            )
        )
        self.assertEqual(result.selected, [])
        self.assertEqual(result.already, 1)


class TestBackfillCommands(OnboardingTestCase):
    def call(self, scope="watchers", member=None, confirm=False):
        interaction = FakeInteraction(self.guild, self.member)
        interaction.client = self.bot
        asyncio.run(
            app.setup.onboarding_backfill_command.callback(
                interaction, scope, member, confirm
            )
        )
        return interaction

    def test_disabled_onboarding_is_rejected(self):
        self.configure(enabled=0)

        interaction = self.call()

        self.assertIn("disabled", interaction.response.messages[0][0])
        self.assertFalse(interaction.response.deferred)

    def test_backfill_works_on_unboosted_server(self):
        self.configure()
        self.guild.premium_tier = 0

        with mock.patch.object(
            app.onboarding_backfill, "start_backfill", return_value=True
        ) as start:
            interaction = self.call(scope="member", member=self.member)

        self.assertTrue(interaction.response.deferred)
        self.assertIn(
            "Backfill started", interaction.followup.messages[0][0]
        )
        start.assert_called_once()

    def test_all_scope_requires_confirmation(self):
        self.configure()

        interaction = self.call(scope="all")

        self.assertIn("confirm:true", interaction.response.messages[0][0])
        self.assertFalse(interaction.response.deferred)

    def test_member_scope_requires_a_member(self):
        self.configure()

        interaction = self.call(scope="member")

        self.assertIn("member:@user", interaction.response.messages[0][0])
        self.assertFalse(interaction.response.deferred)

    def test_successful_backfill_starts_in_background(self):
        config = self.configure()

        with mock.patch.object(
            app.onboarding_backfill, "start_backfill", return_value=True
        ) as start:
            interaction = self.call(scope="member", member=self.member)

        self.assertTrue(interaction.response.deferred)
        self.assertIn(
            "Backfill started", interaction.followup.messages[0][0]
        )
        args = start.call_args.args
        self.assertIs(args[0], self.bot)
        self.assertIs(args[1], self.guild)
        self.assertEqual(args[2], config)
        self.assertEqual(args[3], [self.member])
        self.assertEqual(args[4], 0)
        self.assertIs(args[5], self.member)

    def test_cap_pending_members_do_not_start_a_task(self):
        self.configure()
        self.guild.threads = {index: object() for index in range(950)}

        with mock.patch.object(
            app.onboarding_backfill, "start_backfill"
        ) as start:
            interaction = self.call(scope="member", member=self.member)

        self.assertTrue(interaction.response.deferred)
        self.assertIn(
            "active-thread cap", interaction.followup.messages[0][0]
        )
        start.assert_not_called()

    def test_omitted_scope_defaults_to_watchers(self):
        config = self.configure()
        result = SimpleNamespace(
            targets=0,
            already=0,
            selected=[],
            remaining=0,
            headroom=950,
            needed=0,
        )
        prepare = mock.AsyncMock(return_value=result)
        interaction = FakeInteraction(self.guild, self.member)
        interaction.client = self.bot

        with mock.patch.object(
            app.onboarding_backfill, "prepare_backfill", new=prepare
        ):
            asyncio.run(
                app.setup.onboarding_backfill_command.callback(interaction)
            )

        prepare.assert_awaited_once_with(
            self.guild, "watchers", None, config
        )
        self.assertIn(
            "No eligible members", interaction.followup.messages[0][0]
        )


class TestRemoveCommands(OnboardingTestCase):
    def call_remove_members(self, members, confirm=False):
        interaction = FakeInteraction(self.guild, self.member)
        interaction.client = self.bot
        padded = list(members) + [None] * (10 - len(members))
        asyncio.run(
            app.setup.onboarding_remove_members.callback(
                interaction,
                padded[0],
                padded[1],
                padded[2],
                padded[3],
                padded[4],
                padded[5],
                padded[6],
                padded[7],
                padded[8],
                padded[9],
                confirm=confirm,
            )
        )
        return interaction

    def call_remove_all(self, confirm=False):
        interaction = FakeInteraction(self.guild, self.member)
        interaction.client = self.bot
        asyncio.run(
            app.setup.onboarding_remove_all.callback(
                interaction, confirm=confirm
            )
        )
        return interaction

    def test_remove_members_requires_confirmation(self):
        self.configure()
        chat, announce = self.ensure()

        interaction = self.call_remove_members([self.member], confirm=False)

        self.assertIn("confirm:true", interaction.response.messages[0][0])
        self.assertFalse(interaction.response.deferred)
        self.assertFalse(chat.deleted)
        self.assertFalse(announce.deleted)
        self.assertIsNotNone(self.row())

    def test_remove_members_deletes_threads_and_cleans_missing_rows(self):
        self.configure()
        other = self.guild.add_member(FakeMember(OTHER_ID, self.guild))
        unregistered = self.guild.add_member(
            FakeMember(OTHER_ID + 1, self.guild)
        )
        chat_a, announce_a = self.ensure(self.member)
        chat_b, announce_b = self.ensure(other)
        del self.guild.threads[chat_b.id]

        interaction = self.call_remove_members(
            [self.member, other, unregistered], confirm=True
        )

        self.assertTrue(interaction.response.deferred)
        reply = interaction.followup.messages[0][0]
        self.assertIn("Members cleaned: **2**", reply)
        self.assertIn("Threads deleted: **3**", reply)
        self.assertIn("already missing (DB cleaned): **1**", reply)
        self.assertIn("Not registered in DB: **1**", reply)
        self.assertTrue(chat_a.deleted)
        self.assertTrue(announce_a.deleted)
        self.assertTrue(announce_b.deleted)
        self.assertIsNone(self.row(MEMBER_ID))
        self.assertIsNone(self.row(OTHER_ID))

    def test_remove_members_keeps_db_row_when_delete_fails(self):
        self.configure()
        chat, announce = self.ensure()
        announce.delete_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )

        interaction = self.call_remove_members([self.member], confirm=True)

        reply = interaction.followup.messages[0][0]
        self.assertIn("Failed (DB record kept for retry): **1**", reply)
        self.assertTrue(chat.deleted)
        self.assertFalse(announce.deleted)
        self.assertEqual(self.row(), (chat.id, announce.id))

    def test_remove_all_requires_confirmation(self):
        self.configure()
        self.ensure()

        interaction = self.call_remove_all(confirm=False)

        self.assertIn("confirm:true", interaction.response.messages[0][0])
        self.assertFalse(interaction.response.deferred)
        self.assertIsNotNone(self.row())

    def test_remove_all_handles_empty_server(self):
        self.configure()

        interaction = self.call_remove_all(confirm=True)

        self.assertTrue(interaction.response.deferred)
        self.assertIn(
            "No registered onboarding threads",
            interaction.followup.messages[0][0],
        )

    def test_remove_all_purges_and_restores_onboarding_state(self):
        self.configure(enabled=1)
        other = self.guild.add_member(FakeMember(OTHER_ID, self.guild))
        chat_a, announce_a = self.ensure(self.member)
        chat_b, announce_b = self.ensure(other)
        stray = FakeThread(next_thread_id(), self.chat_parent, "stray")
        self.guild.threads[stray.id] = stray

        with mock.patch.object(
            app.onboarding_threads, "ONBOARDING_BACKFILL_DELAY_SECONDS", 0
        ):
            asyncio.run(
                app.onboarding_threads._run_onboarding_purge(
                    self.bot,
                    self.guild,
                    [
                        (MEMBER_ID, chat_a.id, announce_a.id),
                        (OTHER_ID, chat_b.id, announce_b.id),
                    ],
                    self.member,
                    previous_enabled=1,
                )
            )

        self.assertTrue(chat_a.deleted)
        self.assertTrue(announce_a.deleted)
        self.assertTrue(chat_b.deleted)
        self.assertTrue(announce_b.deleted)
        self.assertFalse(stray.deleted)
        self.assertIsNone(self.row(MEMBER_ID))
        self.assertIsNone(self.row(OTHER_ID))
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 1)
        self.assertIn("Onboarding purge finished", self.member.dms[-1][0])


class TestSetupCommands(OnboardingTestCase):
    def call(self, command, *args):
        interaction = FakeInteraction(self.guild, self.member)
        asyncio.run(command.callback(interaction, *args))
        return interaction.response.messages

    def test_chat_and_announce_channels_are_saved(self):
        messages = self.call(
            app.setup.onboarding_chat_channel, self.chat_parent
        )
        self.assertIn("chat", messages[0][0].lower())

        messages = self.call(
            app.setup.onboarding_announce_channel, self.announce_parent
        )
        self.assertIn("announcement", messages[0][0].lower())

        config = app.get_guild_config(GUILD_ID)
        self.assertEqual(
            config.onboarding_chat_channel_id, self.chat_parent.id
        )
        self.assertEqual(
            config.onboarding_announce_channel_id,
            self.announce_parent.id,
        )

    def test_enable_requires_both_channels(self):
        self.call(app.setup.onboarding_chat_channel, self.chat_parent)

        messages = self.call(app.setup.onboarding_enable)

        self.assertIn("Set both", messages[0][0])
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 0)

    def test_enable_and_disable(self):
        self.call(app.setup.onboarding_chat_channel, self.chat_parent)
        self.call(
            app.setup.onboarding_announce_channel, self.announce_parent
        )

        self.call(app.setup.onboarding_enable)
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 1)

        self.call(app.setup.onboarding_disable)
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 0)

    def test_enable_works_on_unboosted_server(self):
        self.guild.premium_tier = 0
        self.call(app.setup.onboarding_chat_channel, self.chat_parent)
        self.call(
            app.setup.onboarding_announce_channel, self.announce_parent
        )

        messages = self.call(app.setup.onboarding_enable)

        self.assertIn("enabled", messages[0][0])
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 1)

    def test_enable_blocks_when_bot_lacks_permissions(self):
        self.call(app.setup.onboarding_chat_channel, self.chat_parent)
        self.call(
            app.setup.onboarding_announce_channel, self.announce_parent
        )
        self.chat_parent._permissions = make_permissions(
            manage_threads=False
        )

        messages = self.call(app.setup.onboarding_enable)

        self.assertIn("Manage Threads", messages[0][0])
        self.assertEqual(app.get_guild_config(GUILD_ID).onboarding_enabled, 0)

    def test_status_reports_configuration(self):
        self.configure()
        messages = self.call(app.setup.onboarding_status)
        embed = messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}

        self.assertEqual(fields["Enabled"], "Yes")
        self.assertEqual(fields["Created threads"], "0")
        self.assertIn(str(CHAT_PARENT_ID), fields["Chat parent"])
        self.assertIn("Manage Threads", fields["Staff access"])

    def test_setup_requires_manage_guild(self):
        self.member.guild_permissions = FakePermissions(manage_guild=False)
        messages = self.call(
            app.setup.onboarding_chat_channel, self.chat_parent
        )
        self.assertIn("Manage Server", messages[0][0])
        self.assertIsNone(
            app.get_guild_config(GUILD_ID).onboarding_chat_channel_id
        )


if __name__ == "__main__":
    unittest.main()