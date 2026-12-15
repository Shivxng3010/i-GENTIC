"""Phase 11 offline tests: per-guild VC friend pings."""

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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase11_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase11.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import discord  # noqa: E402
import i_GENTIC as app  # noqa: E402

GUILD_ID = 720000000000000001
GUILD_B_ID = 720000000000000002
TEXT_ID = 720000000000010001
TEXT_B_ID = 720000000000010002
VC_ID = 720000000000020001
VC_B_ID = 720000000000020002
WATCHER_ID = 720000000000030001
WATCHER_B_ID = 720000000000030002
FRIEND_ID = 720000000000030003
OTHER_ID = 720000000000030004

class FakeMember:
    def __init__(self, member_id, guild, bot=False):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.display_name = f"User {member_id}"
        self.mention = f"<@{member_id}>"

    async def send(self, content, **kwargs):
        return None


class FakeTextChannel(discord.TextChannel):
    def __init__(self, channel_id, guild, send_error=None):
        self.id = channel_id
        self.guild = guild
        self.send_error = send_error
        self.sent = []
        self.permissions = SimpleNamespace(
            view_channel=True,
            send_messages=True,
            mention_everyone=False,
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
    def __init__(self, thread_id, guild):
        self.id = thread_id
        self.guild = guild
        self.archived = False
        self.sent = []

    async def send(self, content, **kwargs):
        self.sent.append((content, kwargs))

    async def edit(self, **kwargs):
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


class FakeContext:
    def __init__(self, guild, author):
        self.guild = guild
        self.author = author
        self.sent = []

    async def send(self, content=None, **kwargs):
        self.sent.append((content, kwargs))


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


class TestFriendDb(unittest.TestCase):
    def setUp(self):
        reset_all()

    def test_add_is_idempotent_and_list_roundtrip(self):
        self.assertTrue(
            asyncio.run(
                app.add_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID)
            )
        )
        self.assertFalse(
            asyncio.run(
                app.add_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID)
            )
        )
        self.assertTrue(
            asyncio.run(app.add_vc_friend(GUILD_ID, WATCHER_ID, OTHER_ID))
        )

        friends = asyncio.run(
            app.list_vc_friends(GUILD_ID, WATCHER_ID)
        )
        self.assertEqual(set(friends), {FRIEND_ID, OTHER_ID})

    def test_remove_missing_returns_false(self):
        self.assertFalse(
            asyncio.run(
                app.remove_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID)
            )
        )

        asyncio.run(app.add_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID))

        self.assertTrue(
            asyncio.run(
                app.remove_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID)
            )
        )
        self.assertFalse(
            asyncio.run(
                app.remove_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID)
            )
        )
        self.assertEqual(
            asyncio.run(app.list_vc_friends(GUILD_ID, WATCHER_ID)), []
        )

    def test_watchers_are_guild_and_friend_scoped(self):
        asyncio.run(app.add_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID))
        asyncio.run(
            app.add_vc_friend(GUILD_B_ID, WATCHER_B_ID, FRIEND_ID)
        )

        watchers = asyncio.run(
            app.get_watchers_for_friend(GUILD_ID, FRIEND_ID)
        )
        self.assertEqual(watchers, [(WATCHER_ID, None)])

        watchers_b = asyncio.run(
            app.get_watchers_for_friend(GUILD_B_ID, FRIEND_ID)
        )
        self.assertEqual(watchers_b, [(WATCHER_B_ID, None)])

        self.assertEqual(
            asyncio.run(
                app.get_watchers_for_friend(GUILD_ID, WATCHER_ID)
            ),
            [],
        )

    def test_watcher_join_includes_custom_template(self):
        asyncio.run(app.add_vc_friend(GUILD_ID, WATCHER_ID, FRIEND_ID))
        asyncio.run(
            app.set_vc_friend_message(
                GUILD_ID, WATCHER_ID, "  study now {friend}  "
            )
        )

        watchers = asyncio.run(
            app.get_watchers_for_friend(GUILD_ID, FRIEND_ID)
        )
        self.assertEqual(watchers, [(WATCHER_ID, "study now {friend}")])

    def test_message_defaults_and_reset(self):
        default = app.config.VC_FRIEND_DEFAULT_TEMPLATE

        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            default,
        )

        asyncio.run(
            app.set_vc_friend_message(GUILD_ID, WATCHER_ID, "custom")
        )
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            "custom",
        )

        for reset_value in (None, "", "   ", "default", "RESET"):
            with self.subTest(reset=reset_value):
                asyncio.run(
                    app.set_vc_friend_message(
                        GUILD_ID, WATCHER_ID, reset_value
                    )
                )
                self.assertEqual(
                    asyncio.run(
                        app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
                    ),
                    default,
                )

    def test_message_is_guild_and_user_scoped(self):
        asyncio.run(
            app.set_vc_friend_message(GUILD_ID, WATCHER_ID, "mine")
        )
        asyncio.run(
            app.set_vc_friend_message(
                GUILD_B_ID, WATCHER_B_ID, "theirs"
            )
        )

        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            "mine",
        )
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_B_ID)
            ),
            app.config.VC_FRIEND_DEFAULT_TEMPLATE,
        )
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_B_ID, WATCHER_B_ID)
            ),
            "theirs",
        )


class FriendCommandTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        self.guild = FakeGuild(GUILD_ID)
        self.author = FakeMember(WATCHER_ID, self.guild)
        self.friend = FakeMember(FRIEND_ID, self.guild)
        self.ctx = FakeContext(self.guild, self.author)
        self.cog = app.bot.get_cog("VoiceCog")
        self.assertIsNotNone(self.cog)

    def last(self):
        self.assertTrue(self.ctx.sent)
        return self.ctx.sent[-1][0]

    def friends(self):
        return asyncio.run(
            app.list_vc_friends(GUILD_ID, WATCHER_ID)
        )

    def test_friend_add_rejects_bots_and_self(self):
        bot = FakeMember(FRIEND_ID, self.guild, bot=True)

        asyncio.run(self.cog.friend_add(self.ctx, bot))
        self.assertIn("Bots cannot be added", self.last())

        asyncio.run(self.cog.friend_add(self.ctx, self.author))
        self.assertIn("cannot add yourself", self.last())
        self.assertEqual(self.friends(), [])

    def test_friend_add_and_duplicate(self):
        asyncio.run(self.cog.friend_add(self.ctx, self.friend))

        self.assertIn("Added", self.last())
        self.assertIn(self.friend.mention, self.last())
        self.assertEqual(self.friends(), [FRIEND_ID])

        asyncio.run(self.cog.friend_add(self.ctx, self.friend))
        self.assertIn("already in your friend list", self.last())
        self.assertEqual(self.friends(), [FRIEND_ID])

    def test_remove_friend(self):
        asyncio.run(self.cog.friend_add(self.ctx, self.friend))

        asyncio.run(self.cog.remove_friend(self.ctx, self.friend))
        self.assertIn("Removed", self.last())
        self.assertEqual(self.friends(), [])

        asyncio.run(self.cog.remove_friend(self.ctx, self.friend))
        self.assertIn("is not in your friend list", self.last())

    def test_friend_list_empty_and_populated(self):
        asyncio.run(self.cog.friend_list(self.ctx))
        self.assertIn("no friends", self.last())

        asyncio.run(self.cog.friend_add(self.ctx, self.friend))
        asyncio.run(
            self.cog.friend_add(
                self.ctx, FakeMember(OTHER_ID, self.guild)
            )
        )
        asyncio.run(self.cog.friend_list(self.ctx))

        self.assertIn(f"<@{FRIEND_ID}>", self.last())
        self.assertIn(f"<@{OTHER_ID}>", self.last())
        self.assertIn(
            app.config.VC_FRIEND_DEFAULT_TEMPLATE, self.last()
        )

    def test_ping_message_custom_saves_with_watcher_mention(self):
        asyncio.run(
            self.cog.friend_ping_message(
                self.ctx, message=" Please study {friend} "
            )
        )

        self.assertIn("Ping message saved", self.last())
        template = asyncio.run(
            app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
        )
        self.assertEqual(template, "{user} Please study {friend}")
        self.assertIn(template, self.last())

    def test_ping_message_alias_and_explicit_user(self):
        asyncio.run(
            self.cog.friend_ping_message(
                self.ctx,
                message=(
                    "{user_that_added_friend} {your_friend} in "
                    "{link_of_voice_channel}"
                ),
            )
        )
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            (
                "{user_that_added_friend} {your_friend} in "
                "{link_of_voice_channel}"
            ),
        )

    def test_ping_message_validation_and_reset(self):
        asyncio.run(self.cog.friend_ping_message(self.ctx, message="   "))
        self.assertIn("Please provide a message", self.last())

        too_long = "x" * (
            app.config.VC_FRIEND_MESSAGE_MAX_CHARS + 1
        )
        asyncio.run(
            self.cog.friend_ping_message(self.ctx, message=too_long)
        )
        self.assertIn("characters or fewer", self.last())
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            app.config.VC_FRIEND_DEFAULT_TEMPLATE,
        )

        asyncio.run(
            self.cog.friend_ping_message(self.ctx, message="custom")
        )
        asyncio.run(
            self.cog.friend_ping_message(self.ctx, message="DEFAULT")
        )
        self.assertIn("reset to default", self.last())
        self.assertEqual(
            asyncio.run(
                app.get_vc_friend_message(GUILD_ID, WATCHER_ID)
            ),
            app.config.VC_FRIEND_DEFAULT_TEMPLATE,
        )

    def test_commands_refuse_outside_a_guild(self):
        cases = (
            ("friend_add", self.cog.friend_add, (self.friend,), {}),
            ("remove_friend", self.cog.remove_friend, (self.friend,), {}),
            ("friend_list", self.cog.friend_list, (), {}),
            (
                "friend_ping_message",
                self.cog.friend_ping_message,
                (),
                {"message": "hello"},
            ),
        )

        for name, command, args, kwargs in cases:
            with self.subTest(command=name):
                ctx = FakeContext(None, self.author)
                asyncio.run(command(ctx, *args, **kwargs))
                self.assertIn(
                    "only be used inside a server", ctx.sent[-1][0]
                )


class TestRenderFriendMessage(unittest.TestCase):
    def test_default_template_fills_every_placeholder(self):
        text = app.voice.render_vc_friend_message(
            None, WATCHER_ID, FRIEND_ID, VC_ID
        )

        self.assertEqual(
            text,
            f"<@{WATCHER_ID}> <@{FRIEND_ID}> is in <#{VC_ID}>, "
            "you can also join the VC!",
        )

    def test_alias_placeholders_and_stray_braces(self):
        text = app.voice.render_vc_friend_message(
            "{user_that_added_friend} {your_friend} "
            "{link_of_voice_channel} {unknown}",
            WATCHER_ID,
            FRIEND_ID,
            VC_ID,
        )

        self.assertIn(f"<@{WATCHER_ID}>", text)
        self.assertIn(f"<@{FRIEND_ID}>", text)
        self.assertIn(f"<#{VC_ID}>", text)
        self.assertIn("{unknown}", text)

    def test_missing_watcher_mention_is_prepended(self):
        text = app.voice.render_vc_friend_message(
            "join {channel}", WATCHER_ID, FRIEND_ID, VC_ID
        )
        self.assertEqual(text, f"<@{WATCHER_ID}> join <#{VC_ID}>")

        explicit = app.voice.render_vc_friend_message(
            "{user} join {channel}", WATCHER_ID, FRIEND_ID, VC_ID
        )
        self.assertEqual(explicit.count(f"<@{WATCHER_ID}>"), 1)

    def test_blank_templates_fall_back_to_default(self):
        for value in (None, "", "   ", "\n"):
            with self.subTest(template=value):
                text = app.voice.render_vc_friend_message(
                    value, WATCHER_ID, FRIEND_ID, VC_ID
                )
                self.assertEqual(
                    text,
                    f"<@{WATCHER_ID}> <@{FRIEND_ID}> is in "
                    f"<#{VC_ID}>, you can also join the VC!",
                )


class FriendPingNotifyTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()

        self.guild = FakeGuild(GUILD_ID)
        self.public_text = self.guild.add_channel(
            FakeTextChannel(TEXT_ID, self.guild)
        )
        self.vc = self.guild.add_channel(
            FakeVoiceChannel(VC_ID, self.guild)
        )
        self.friend = FakeMember(FRIEND_ID, self.guild)
        self.vc.add_member(self.friend)
        self.chat_threads = {}
        configure(self.guild, notification_channel_id=TEXT_ID)

        self.cog = app.bot.get_cog("VoiceCog")
        self.assertIsNotNone(self.cog)
        self.bot_patch = mock.patch.object(
            self.cog, "bot", FakeBot(self.guild)
        )
        self.bot_patch.start()

    def tearDown(self):
        self.bot_patch.stop()
        reset_all()

    def watch(self, watcher_id, guild_id=GUILD_ID):
        asyncio.run(
            app.add_vc_friend(guild_id, watcher_id, FRIEND_ID)
        )

        if guild_id != GUILD_ID:
            return

        watcher = FakeMember(watcher_id, self.guild)
        self.guild.members[watcher_id] = watcher
        thread = FakeThread(watcher_id + 1000, self.guild)
        self.guild.threads[thread.id] = thread
        self.chat_threads[watcher_id] = thread
        asyncio.run(
            app.save_onboarding_thread(
                guild_id, watcher_id, chat_thread_id=thread.id
            )
        )

    def ping(self, member=None):
        asyncio.run(
            self.cog.notify_study_start(
                member or self.friend, self.vc
            )
        )

    def sent(self):
        return [
            item
            for thread in self.chat_threads.values()
            for item in thread.sent
        ]

    def messages(self):
        return [content for content, _ in self.sent()]

    def test_every_watcher_is_pinged_without_everyone(self):
        self.watch(WATCHER_ID)
        self.watch(WATCHER_B_ID)

        self.ping()

        self.assertEqual(len(self.sent()), 2)
        messages = self.messages()
        self.assertTrue(
            any(f"<@{WATCHER_ID}>" in text for text in messages)
        )
        self.assertTrue(
            any(f"<@{WATCHER_B_ID}>" in text for text in messages)
        )

        for content, kwargs in self.sent():
            self.assertIn(f"<#{VC_ID}>", content)
            self.assertIn(f"<@{FRIEND_ID}>", content)
            self.assertNotIn("@everyone", content)

            allowed = kwargs["allowed_mentions"]
            expected_watcher = (
                WATCHER_ID
                if f"<@{WATCHER_ID}>" in content
                else WATCHER_B_ID
            )
            self.assertEqual(
                [user.id for user in allowed.users],
                [expected_watcher],
            )
            self.assertNotIn(
                FRIEND_ID, [user.id for user in allowed.users]
            )
            self.assertFalse(allowed.everyone)
            self.assertFalse(allowed.roles)

        self.assertEqual(self.public_text.sent, [])

    def test_friend_mention_never_pings_the_friend(self):
        self.watch(WATCHER_ID)
        asyncio.run(
            app.set_vc_friend_message(
                GUILD_ID,
                WATCHER_ID,
                "{user} {friend} joined {channel}",
            )
        )

        self.ping()

        content, kwargs = self.sent()[0]
        self.assertIn(f"<@{FRIEND_ID}>", content)
        self.assertEqual(
            [user.id for user in kwargs["allowed_mentions"].users],
            [WATCHER_ID],
        )

    def test_no_watchers_sends_nothing(self):
        with self.assertLogs("i_GENTIC", level="DEBUG") as logs:
            self.ping()

        self.assertEqual(self.sent(), [])
        self.assertEqual(self.public_text.sent, [])
        self.assertIn(
            "No friend watchers", "\n".join(logs.output)
        )

    def test_watcher_already_in_the_vc_is_skipped(self):
        self.watch(WATCHER_ID)
        self.vc.add_member(FakeMember(WATCHER_ID, self.guild))

        self.ping()

        self.assertEqual(self.sent(), [])

    def test_claim_prevents_a_second_ping(self):
        self.watch(WATCHER_ID)

        self.ping()
        self.ping()

        self.assertEqual(len(self.sent()), 1)

    def test_custom_template_is_used_per_watcher(self):
        self.watch(WATCHER_ID)
        self.watch(WATCHER_B_ID)
        asyncio.run(
            app.set_vc_friend_message(
                GUILD_ID, WATCHER_ID, "{friend} started {channel}"
            )
        )

        self.ping()

        self.assertEqual(len(self.sent()), 2)
        self.assertIn(
            f"<@{WATCHER_ID}> <@{FRIEND_ID}> started <#{VC_ID}>",
            self.messages(),
        )
        self.assertIn(
            f"<@{WATCHER_B_ID}> <@{FRIEND_ID}> is in <#{VC_ID}>, "
            "you can also join the VC!",
            self.messages(),
        )

    def test_custom_everyone_text_cannot_ping_everyone(self):
        self.watch(WATCHER_ID)
        asyncio.run(
            app.set_vc_friend_message(
                GUILD_ID, WATCHER_ID, "@everyone {friend} is here"
            )
        )

        self.ping()

        content, kwargs = self.sent()[0]
        self.assertIn("@everyone", content)
        self.assertFalse(kwargs["allowed_mentions"].everyone)

    def test_other_guild_watcher_is_not_pinged(self):
        self.watch(WATCHER_B_ID, guild_id=GUILD_B_ID)

        self.ping()

        self.assertEqual(self.sent(), [])
        self.assertEqual(self.public_text.sent, [])

    def test_guild_watchers_are_pinged_independently(self):
        self.watch(WATCHER_ID)
        self.watch(WATCHER_B_ID, guild_id=GUILD_B_ID)

        self.ping()

        self.assertEqual(len(self.sent()), 1)
        self.assertIn(f"<@{WATCHER_ID}>", self.messages()[0])
        self.assertNotIn(f"<@{WATCHER_B_ID}>", self.messages()[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)





