"""Phase 17 offline tests for community.moderation."""

import asyncio
import datetime
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import discord
from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase17_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase17.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry

GUILD_A = 170000000000000001
GUILD_B = 170000000000000002
CHANNEL_A = 170000000000009001
LOG_CHANNEL = 170000000000009002
MODERATOR = 17001
TARGET = 17002
OTHER = 17003
OWNER = 17004
BOT_ID = 17099


class FakePermissions:
    def __init__(self, **values):
        for name in (
            "administrator",
            "manage_guild",
            "moderate_members",
            "manage_messages",
            "kick_members",
            "read_message_history",
            "send_messages",
            "embed_links",
            "view_channel",
        ):
            setattr(self, name, bool(values.get(name, False)))


class FakeMember:
    def __init__(
        self,
        user_id,
        guild=None,
        *,
        position=10,
        bot=False,
        permissions=None,
    ):
        self.id = user_id
        self.guild = guild
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.bot = bot
        self.top_role = SimpleNamespace(position=position)
        self.guild_permissions = permissions or FakePermissions()
        self.timeout_calls = []
        self.timeout_error = None
        self.timed_out = False
        self.timeout_duration = None
        self.dm_sent = []
        self.dm_error = None
        self.kick_calls = []
        self.kick_error = None

    async def kick(self, reason=None):
        self.kick_calls.append(reason)

        if self.kick_error is not None:
            raise self.kick_error

    def is_timed_out(self):
        return self.timed_out

    async def timeout(self, duration, reason=None):
        self.timeout_calls.append((duration, reason))

        if self.timeout_error is not None:
            raise self.timeout_error

        self.timeout_duration = duration
        self.timed_out = duration is not None

    async def send(self, content=None, **kwargs):
        if self.dm_error is not None:
            raise self.dm_error

        self.dm_sent.append((content, kwargs))


class FakeChannel:
    def __init__(
        self,
        channel_id=CHANNEL_A,
        *,
        channel_type=discord.ChannelType.text,
        permissions=None,
    ):
        self.id = channel_id
        self.type = channel_type
        self.name = f"channel-{channel_id}"
        self.mention = f"<#{channel_id}>"
        self.permissions = permissions or FakePermissions(
            manage_messages=True,
            kick_members=True,
            read_message_history=True,
            send_messages=True,
            embed_links=True,
            view_channel=True,
        )
        self.sent = []
        self.send_error = None
        self.purge_error = None
        self.purge_calls = []
        self.messages = []

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append((content, kwargs))
        return SimpleNamespace(id=len(self.sent))

    async def purge(self, limit, check, bulk=True):
        self.purge_calls.append((limit, check, bulk))

        if self.purge_error is not None:
            raise self.purge_error

        deleted = [
            message for message in self.messages[:limit] if check(message)
        ]
        return deleted


class FakeGuild:
    def __init__(self, guild_id=GUILD_A):
        self.id = guild_id
        self.name = f"Phase 17 Guild {guild_id}"
        self.owner_id = OWNER
        self.channels = {}
        self.members = {}
        self.me = FakeMember(
            BOT_ID,
            self,
            position=100,
            bot=True,
            permissions=FakePermissions(
                administrator=True,
                manage_guild=True,
                moderate_members=True,
                manage_messages=True,
                kick_members=True,
            ),
        )

    def add_member(self, member):
        member.guild = self
        self.members[member.id] = member
        return member

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_member(self, user_id):
        return self.members.get(user_id)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.deferred = False
        self.messages = []

    def is_done(self):
        return self.done

    async def defer(self, ephemeral=False):
        self.done = True
        self.deferred = True
        self.defer_ephemeral = ephemeral

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self, guild, user, channel):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.response = FakeResponse()
        self.followup = FakeFollowup()


class FakeMessage:
    def __init__(self, guild, channel, author, content, webhook_id=None):
        self.guild = guild
        self.channel = channel
        self.author = author
        self.content = content
        self.webhook_id = webhook_id
        self.deleted = False
        self.delete_error = None

    async def delete(self):
        if self.delete_error is not None:
            raise self.delete_error

        self.deleted = True


class FakeBot:
    def __init__(self, guild):
        self.guild = guild
        self.user = guild.me

    def get_channel(self, channel_id):
        return self.guild.get_channel(channel_id)


def reset_all():
    conn = app.db_connect()

    for table in (
        "guild_mod_settings",
        "guild_mod_warnings",
        "guild_module_state",
        "guild_modules",
        "guild_configs",
        "guild_entitlements",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.state.guild_entitlement_cache.clear()
    app.state.guild_config_cache.clear()
    app.state.mod_spam_messages.clear()


def enable_moderation(guild_id=GUILD_A):
    app.set_guild_mode(
        guild_id, "custom", {"core", "community.moderation"}
    )


class ModerationTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        enable_moderation()
        self.guild = FakeGuild()
        self.channel = self.guild.add_channel(FakeChannel())
        self.log_channel = self.guild.add_channel(FakeChannel(LOG_CHANNEL))
        self.actor = self.guild.add_member(
            FakeMember(
                MODERATOR,
                position=50,
                permissions=FakePermissions(
                    manage_guild=True,
                    moderate_members=True,
                    manage_messages=True,
                ),
            )
        )
        self.target = self.guild.add_member(FakeMember(TARGET))
        self.other = self.guild.add_member(FakeMember(OTHER, position=20))
        self.cog = app.moderation.ModerationCog(FakeBot(self.guild))
        self.group = app.bot.tree.get_command("mod")

    def tearDown(self):
        reset_all()

    def interaction(self, user=None, channel=None):
        return FakeInteraction(
            self.guild, user or self.actor, channel or self.channel
        )

    def invoke(self, name, interaction, *args):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def settings(self, guild_id=GUILD_A):
        return app.db.get_mod_settings(guild_id)

    def save_settings(self, **changes):
        settings = self.settings()

        for key, value in changes.items():
            setattr(settings, key, value)

        app.db.save_mod_settings(settings)
        return settings

    @staticmethod
    def texts(interaction):
        messages = interaction.response.messages + interaction.followup.messages
        return "\n".join(str(item[0] or "") for item in messages)


class TestRegistryAndBindings(ModerationTestCase):
    def test_spec_presets_and_role_aware_help(self):
        spec = registry.MODULE_SPECS["community.moderation"]
        expected = {
            "/mod warn",
            "/mod warnings",
            "/mod clearwarns",
            "/mod timeout",
            "/mod untimeout",
            "/mod purge",
            "/mod logchannel",
            "/mod honeypot",
            "/mod automod",
        }

        self.assertTrue(spec.implemented)
        self.assertFalse(spec.pro_only)
        self.assertEqual(set(spec.commands), expected)
        self.assertEqual(set(spec.admin_commands), expected)
        self.assertEqual(spec.member_commands, ())
        self.assertIn(
            "community.moderation",
            registry.enabled_modules_for_preset("community"),
        )
        self.assertIn(
            "community.moderation",
            registry.enabled_modules_for_preset("hybrid"),
        )
        self.assertNotIn(
            "community.moderation",
            registry.enabled_modules_for_preset("study"),
        )
        self.assertNotIn(
            "community.moderation",
            registry.enabled_modules_for_legacy_seed(),
        )
        self.assertEqual(app.modules_cog._help_lines(spec, False), [])
        admin_lines = app.modules_cog._help_lines(spec, True)
        self.assertEqual(len(admin_lines), len(expected))

        for command in expected:
            line = next(line for line in admin_lines if command in line)
            self.assertTrue(line.startswith("🔒 "), command)
            self.assertIn(": ", line)
            self.assertTrue(line.endswith("."), command)

    def test_every_leaf_is_bound_and_depth_two(self):
        cog = app.bot.get_cog("ModerationCog")
        self.assertIsNotNone(cog)
        self.assertIsNone(self.group.default_permissions)
        self.assertEqual(
            {command.name for command in self.group.commands},
            {
                "warn",
                "warnings",
                "clearwarns",
                "timeout",
                "untimeout",
                "purge",
                "logchannel",
                "honeypot",
                "automod",
            },
        )

        for command in self.group.walk_commands():
            if isinstance(command, app_commands.Command):
                self.assertEqual(len(command.qualified_name.split()), 2)
                self.assertIsNotNone(command.binding)
                self.assertIs(command.binding, cog, command.qualified_name)

    def test_setup_show_lists_moderation(self):
        self.save_settings(
            mod_log_channel_id=LOG_CHANNEL,
            invite_guard_enabled=True,
            auto_timeout_threshold=4,
        )
        interaction = self.interaction()
        asyncio.run(app.setup.setup_show.callback(interaction))
        embed = interaction.response.messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}

        self.assertIn("Moderation", fields)
        self.assertIn("invites", fields["Moderation"])
        self.assertIn("at 4 warning(s)", fields["Moderation"])


class TestModerationDatabase(ModerationTestCase):
    def test_settings_defaults_round_trip_and_idempotent_init(self):
        settings = self.settings()
        self.assertIsNone(settings.mod_log_channel_id)
        self.assertIsNone(settings.honeypot_channel_id)
        self.assertFalse(settings.invite_guard_enabled)
        self.assertIsNone(settings.auto_timeout_threshold)

        self.save_settings(
            mod_log_channel_id=LOG_CHANNEL,
            honeypot_channel_id=CHANNEL_A,
            invite_guard_enabled=True,
            link_guard_enabled=True,
            spam_guard_enabled=True,
            auto_timeout_threshold=5,
        )
        loaded = self.settings()
        self.assertEqual(loaded.mod_log_channel_id, LOG_CHANNEL)
        self.assertEqual(loaded.honeypot_channel_id, CHANNEL_A)
        self.assertTrue(loaded.invite_guard_enabled)
        self.assertTrue(loaded.link_guard_enabled)
        self.assertTrue(loaded.spam_guard_enabled)
        self.assertEqual(loaded.auto_timeout_threshold, 5)
        self.assertFalse(self.settings(GUILD_B).invite_guard_enabled)

        app.db._init_db_sync()
        self.assertEqual(self.settings().auto_timeout_threshold, 5)
        self.assertEqual(self.settings().honeypot_channel_id, CHANNEL_A)

    def test_warning_transactions_are_guild_scoped_and_clear(self):
        self.assertEqual(
            app.db.add_mod_warning(GUILD_A, TARGET, MODERATOR, "first"), 1
        )
        self.assertEqual(
            app.db.add_mod_warning(GUILD_A, TARGET, MODERATOR, "second"), 2
        )
        self.assertEqual(
            app.db.add_mod_warning(GUILD_A, OTHER, MODERATOR, "other"), 1
        )
        self.assertEqual(
            app.db.add_mod_warning(GUILD_B, TARGET, MODERATOR, "elsewhere"), 1
        )

        rows = app.db.list_mod_warnings(GUILD_A, TARGET)
        self.assertEqual([row.reason for row in rows], ["second", "first"])
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 2)
        self.assertEqual(app.db.clear_mod_warnings(GUILD_A, TARGET), 2)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, OTHER), 1)
        self.assertEqual(app.db.count_mod_warnings(GUILD_B, TARGET), 1)


class TestPermissionAndHierarchySafety(ModerationTestCase):
    def test_permission_denial_has_no_side_effect(self):
        actor = FakeMember(MODERATOR, position=50)
        interaction = self.invoke(
            "warn", self.interaction(actor), self.target, "reason"
        )

        self.assertIn("Moderate Members", self.texts(interaction))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)

    def test_equal_or_higher_target_is_rejected(self):
        actor = FakeMember(
            MODERATOR,
            position=20,
            permissions=FakePermissions(moderate_members=True),
        )
        self.target.top_role.position = 20
        interaction = self.invoke(
            "warn", self.interaction(actor), self.target, "reason"
        )

        self.assertIn("equal or higher role", self.texts(interaction))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)

    def test_owner_bypasses_only_actor_hierarchy(self):
        owner = self.guild.add_member(
            FakeMember(
                OWNER,
                position=1,
                permissions=FakePermissions(moderate_members=True),
            )
        )
        self.target.top_role.position = 90
        self.invoke("warn", self.interaction(owner), self.target, "owner warn")
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 1)

        self.target.top_role.position = 100
        interaction = self.invoke(
            "timeout", self.interaction(owner), self.target, 5, "reason"
        )
        self.assertIn("at or above mine", self.texts(interaction))
        self.assertEqual(self.target.timeout_calls, [])

    def test_owner_and_bot_targets_are_rejected(self):
        owner_target = self.guild.add_member(FakeMember(OWNER, position=1))
        owner_result = self.invoke(
            "warn", self.interaction(), owner_target, "reason"
        )
        bot_result = self.invoke(
            "warn", self.interaction(), self.guild.me, "reason"
        )

        self.assertIn("server owner", self.texts(owner_result))
        self.assertIn("Bots cannot", self.texts(bot_result))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, OWNER), 0)

    def test_administrator_timeout_forbidden_is_clean(self):
        self.target.guild_permissions = FakePermissions(administrator=True)
        self.target.timeout_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "cannot timeout administrator"
        )
        interaction = self.invoke(
            "timeout", self.interaction(), self.target, 10, "reason"
        )

        self.assertIn("Administrator", self.texts(interaction))
        self.assertIn("Discord rejected", self.texts(interaction))


class TestModerationFlows(ModerationTestCase):
    def test_warn_list_and_clear_reset_threshold_count(self):
        warned = self.invoke(
            "warn", self.interaction(), self.target, "First warning"
        )
        self.assertIn("1", self.texts(warned))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 1)

        listed = self.invoke("warnings", self.interaction(), self.target)
        embed = listed.response.messages[0][1]["embed"]
        self.assertIn("First warning", embed.description)
        self.assertIn("1 total", embed.footer.text)

        cleared = self.invoke("clearwarns", self.interaction(), self.target)
        self.assertIn("starts from zero", self.texts(cleared))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)

    def test_manual_and_system_warning_threshold_timeouts(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(auto_timeout_threshold=2)

        self.invoke("warn", self.interaction(), self.target, "manual")
        self.assertEqual(self.target.timeout_calls, [])

        self.invoke("warn", self.interaction(), self.target, "threshold")
        self.assertEqual(len(self.target.timeout_calls), 1)
        self.assertEqual(
            self.target.timeout_duration,
            datetime.timedelta(minutes=app.config.MOD_AUTO_TIMEOUT_MINUTES),
        )

        # More warnings while timed out do not repeatedly extend the timeout.
        self.invoke("warn", self.interaction(), self.target, "already timed out")
        self.assertEqual(len(self.target.timeout_calls), 1)

    def test_timeout_untimeout_and_mod_log_embeds(self):
        self.save_settings(mod_log_channel_id=LOG_CHANNEL)
        timed_out = self.invoke(
            "timeout", self.interaction(), self.target, 15, "spamming"
        )
        self.assertTrue(self.target.timed_out)
        self.assertEqual(
            self.target.timeout_duration, datetime.timedelta(minutes=15)
        )
        self.assertIn("15", self.texts(timed_out))
        self.assertEqual(
            self.log_channel.sent[-1][1]["embed"].title,
            "🛡️ Member timed out",
        )

        self.invoke("untimeout", self.interaction(), self.target, "resolved")
        self.assertFalse(self.target.timed_out)
        self.assertIsNone(self.target.timeout_duration)
        self.assertEqual(
            self.log_channel.sent[-1][1]["embed"].title,
            "🛡️ Member timeout removed",
        )

    def test_timeout_dm_contains_server_duration_and_reason(self):
        self.invoke(
            "timeout", self.interaction(), self.target, 25, "cool down"
        )
        dm_text = self.target.dm_sent[-1][0]

        self.assertIn(self.guild.name, dm_text)
        self.assertIn("timed out", dm_text)
        self.assertIn("25", dm_text)
        self.assertIn("cool down", dm_text)

    def test_untimeout_dm_contains_server_and_optional_reason(self):
        self.invoke(
            "untimeout", self.interaction(), self.target, "appeal accepted"
        )
        dm_text = self.target.dm_sent[-1][0]

        self.assertIn(self.guild.name, dm_text)
        self.assertIn("timeout was removed", dm_text)
        self.assertIn("appeal accepted", dm_text)

        self.invoke("untimeout", self.interaction(), self.target, None)
        self.assertNotIn("Reason:", self.target.dm_sent[-1][0])

    def test_clearwarns_dm_contains_server_and_cleared_count(self):
        app.db.add_mod_warning(GUILD_A, TARGET, MODERATOR, "old warning")
        self.invoke("clearwarns", self.interaction(), self.target)
        dm_text = self.target.dm_sent[-1][0]

        self.assertIn(self.guild.name, dm_text)
        self.assertIn("warnings were cleared", dm_text)
        self.assertIn("Warnings removed: 1", dm_text)

    def test_manual_dm_forbidden_does_not_stop_timeout(self):
        self.target.dm_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "closed DMs"
        )
        interaction = self.invoke(
            "timeout", self.interaction(), self.target, 5, "reason"
        )

        self.assertTrue(self.target.timed_out)
        self.assertIn("Timed out", self.texts(interaction))
        self.assertEqual(self.target.dm_sent, [])

    def test_purge_defers_filters_and_logs_actual_count(self):
        self.save_settings(mod_log_channel_id=LOG_CHANNEL)
        self.channel.messages = [
            SimpleNamespace(author=self.target),
            SimpleNamespace(author=self.other),
            SimpleNamespace(author=self.target),
        ]
        interaction = self.invoke(
            "purge", self.interaction(), 3, self.target
        )

        self.assertTrue(interaction.response.deferred)
        self.assertTrue(interaction.response.defer_ephemeral)
        self.assertEqual(len(self.channel.purge_calls), 1)
        self.assertIn("Deleted **2**", self.texts(interaction))
        embed = self.log_channel.sent[-1][1]["embed"]
        self.assertEqual(embed.title, "🛡️ Messages purged")
        self.assertIn("Deleted: 2", embed.fields[-1].value)

    def test_purge_requires_both_bot_channel_permissions(self):
        self.channel.permissions = FakePermissions(
            manage_messages=False, read_message_history=True
        )
        interaction = self.invoke("purge", self.interaction(), 3, None)
        self.assertIn("Manage Messages", self.texts(interaction))
        self.assertFalse(interaction.response.deferred)
        self.assertEqual(self.channel.purge_calls, [])

        second = self.interaction()
        self.channel.permissions = FakePermissions(
            manage_messages=True, read_message_history=False
        )
        self.invoke("purge", second, 3, None)
        self.assertIn("Read Message History", self.texts(second))
        self.assertFalse(second.response.deferred)

    def test_logchannel_rejects_invalid_channels_and_permissions(self):
        voice = FakeChannel(17101, channel_type=discord.ChannelType.voice)
        rejected = self.invoke("logchannel", self.interaction(), voice)
        self.assertIn("text channel", self.texts(rejected))
        self.assertIsNone(self.settings().mod_log_channel_id)

        no_embeds = FakeChannel(
            17102,
            permissions=FakePermissions(
                send_messages=True, embed_links=False, view_channel=True
            ),
        )
        rejected = self.invoke("logchannel", self.interaction(), no_embeds)
        self.assertIn("Embed Links", self.texts(rejected))
        self.assertIsNone(self.settings().mod_log_channel_id)

        accepted = self.invoke(
            "logchannel", self.interaction(), self.log_channel
        )
        self.assertIn("Moderation logs", self.texts(accepted))
        self.assertEqual(self.settings().mod_log_channel_id, LOG_CHANNEL)
        self.assertEqual(len(self.log_channel.sent), 1)

    def test_logchannel_clear_needs_no_channel_or_permissions(self):
        self.save_settings(mod_log_channel_id=LOG_CHANNEL)
        unavailable = FakeChannel(
            17103,
            channel_type=discord.ChannelType.voice,
            permissions=FakePermissions(),
        )
        interaction = self.invoke(
            "logchannel", self.interaction(channel=unavailable), None, True
        )

        self.assertIsNone(self.settings().mod_log_channel_id)
        self.assertIn("logging is cleared", self.texts(interaction))
        self.assertEqual(self.log_channel.sent, [])

    def test_log_failure_does_not_roll_back_warning(self):
        self.save_settings(mod_log_channel_id=LOG_CHANNEL)
        self.log_channel.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "missing access"
        )
        interaction = self.invoke(
            "warn", self.interaction(), self.target, "still saved"
        )

        self.assertIn("Warned", self.texts(interaction))
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 1)


class TestHoneypot(ModerationTestCase):
    def run_message(self, message):
        asyncio.run(self.cog.on_message(message))

    def test_set_saves_channel_and_logs(self):
        self.save_settings(mod_log_channel_id=LOG_CHANNEL)
        interaction = self.invoke(
            "honeypot", self.interaction(), self.channel
        )

        self.assertEqual(self.settings().honeypot_channel_id, CHANNEL_A)
        text = self.texts(interaction)
        self.assertIn(self.channel.mention, text)
        self.assertIn("read-only", text)
        embed = self.log_channel.sent[-1][1]["embed"]
        self.assertEqual(embed.title, "🛡️ Honeypot channel configured")

    def test_set_rejects_channel_and_remove_together(self):
        interaction = self.invoke(
            "honeypot", self.interaction(), self.channel, True
        )

        self.assertIn("only one", self.texts(interaction))
        self.assertIsNone(self.settings().honeypot_channel_id)

    def test_set_requires_kick_members(self):
        no_kick = FakeChannel(
            17110,
            permissions=FakePermissions(
                view_channel=True,
                manage_messages=True,
                kick_members=False,
            ),
        )
        interaction = self.invoke("honeypot", self.interaction(), no_kick)

        self.assertIn("Kick Members", self.texts(interaction))
        self.assertIsNone(self.settings().honeypot_channel_id)

    def test_remove_clears_channel_and_logs(self):
        self.save_settings(
            honeypot_channel_id=CHANNEL_A,
            mod_log_channel_id=LOG_CHANNEL,
        )
        interaction = self.invoke(
            "honeypot", self.interaction(), None, True
        )

        self.assertIsNone(self.settings().honeypot_channel_id)
        self.assertIn("removed", self.texts(interaction))
        embed = self.log_channel.sent[-1][1]["embed"]
        self.assertEqual(embed.title, "🛡️ Honeypot channel removed")

    def test_status_reports_current_channel(self):
        empty = self.invoke("honeypot", self.interaction())
        self.assertIn("No honeypot channel", self.texts(empty))

        self.save_settings(honeypot_channel_id=CHANNEL_A)
        configured = self.invoke("honeypot", self.interaction())
        text = self.texts(configured)
        self.assertIn(self.channel.mention, text)
        self.assertIn(str(CHANNEL_A), text)

    def test_setup_show_includes_honeypot(self):
        self.save_settings(honeypot_channel_id=CHANNEL_A)
        interaction = self.interaction()
        asyncio.run(app.setup.setup_show.callback(interaction))
        embed = interaction.response.messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}

        self.assertIn("Honeypot", fields["Moderation"])
        self.assertIn(self.channel.mention, fields["Moderation"])

    def test_trigger_deletes_dms_kicks_then_logs(self):
        self.save_settings(
            honeypot_channel_id=CHANNEL_A,
            mod_log_channel_id=LOG_CHANNEL,
        )
        message = FakeMessage(
            self.guild, self.channel, self.target, "spam trap body"
        )
        events = []

        original_delete = message.delete

        async def delete():
            events.append("delete")
            await original_delete()

        message.delete = delete

        original_kick = self.target.kick

        async def kick(reason=None):
            events.append("kick")
            await original_kick(reason)

        self.target.kick = kick

        original_notify = app.moderation._notify_user

        async def notify(member, content, guild_id):
            events.append("dm")
            await original_notify(member, content, guild_id)

        original_log = self.cog._send_mod_log

        async def log(*args, **kwargs):
            events.append("log")
            return await original_log(*args, **kwargs)

        self.cog._send_mod_log = log

        with mock.patch.object(app.moderation, "_notify_user", new=notify):
            self.run_message(message)

        self.assertEqual(events, ["delete", "dm", "kick", "log"])
        self.assertTrue(message.deleted)
        self.assertEqual(
            self.target.kick_calls,
            [f"Triggered honeypot channel #{self.channel.name}"],
        )
        self.assertIn("kicked", self.target.dm_sent[0][0])
        self.assertIn(self.guild.name, self.target.dm_sent[0][0])
        embed = self.log_channel.sent[-1][1]["embed"]
        self.assertEqual(embed.title, "🛡️ Honeypot triggered")
        values = "\n".join(field.value for field in embed.fields)
        self.assertIn(str(TARGET), values)
        self.assertIn(self.channel.mention, values)
        self.assertIn("spam trap body", values)

    def test_bypasses_staff_owner_bots_and_webhooks(self):
        self.save_settings(
            honeypot_channel_id=CHANNEL_A,
            mod_log_channel_id=LOG_CHANNEL,
        )
        staff = self.guild.add_member(
            FakeMember(
                OTHER,
                permissions=FakePermissions(manage_messages=True),
            )
        )
        kicker = self.guild.add_member(
            FakeMember(
                17111,
                permissions=FakePermissions(kick_members=True),
            )
        )
        owner = self.guild.add_member(FakeMember(OWNER))
        cases = [
            FakeMessage(self.guild, self.channel, staff, "staff"),
            FakeMessage(self.guild, self.channel, kicker, "kicker"),
            FakeMessage(self.guild, self.channel, owner, "owner"),
            FakeMessage(self.guild, self.channel, self.guild.me, "bot"),
            FakeMessage(
                self.guild,
                self.channel,
                self.target,
                "webhook",
                webhook_id=1,
            ),
        ]

        for message in cases:
            self.run_message(message)
            self.assertFalse(message.deleted)

        self.assertEqual(self.target.kick_calls, [])
        self.assertEqual(self.log_channel.sent, [])

    def test_kick_respects_role_hierarchy(self):
        self.save_settings(
            honeypot_channel_id=CHANNEL_A,
            mod_log_channel_id=LOG_CHANNEL,
        )
        high = self.guild.add_member(FakeMember(OTHER, position=200))
        message = FakeMessage(self.guild, self.channel, high, "too high")

        self.run_message(message)

        self.assertTrue(message.deleted)
        self.assertEqual(high.kick_calls, [])
        self.assertEqual(len(high.dm_sent), 1)
        embed = self.log_channel.sent[-1][1]["embed"]
        values = "\n".join(field.value for field in embed.fields)
        self.assertIn("not applied", values)

    def test_delete_http_error_still_notifies_and_kicks(self):
        self.save_settings(honeypot_channel_id=CHANNEL_A)
        message = FakeMessage(
            self.guild, self.channel, self.target, "delete failure"
        )
        message.delete_error = discord.HTTPException(
            SimpleNamespace(status=400, reason="Bad Request"),
            "delete failed",
        )

        self.run_message(message)

        self.assertEqual(len(self.target.dm_sent), 1)
        self.assertEqual(len(self.target.kick_calls), 1)


class TestAutomodConfiguration(ModerationTestCase):
    def test_free_pro_rules_show_cta_without_partial_save(self):
        with (
            mock.patch.object(app.config, "UPGRADE_URL", "https://upgrade.test"),
            mock.patch.object(app.config, "SUPPORT_URL", ""),
        ):
            interaction = self.invoke(
                "automod", self.interaction(), True, True, True, 3
            )

        text = self.texts(interaction)
        settings = self.settings()
        self.assertIn("Pro", text)
        self.assertIn("https://upgrade.test", text)
        self.assertFalse(settings.invite_guard_enabled)
        self.assertFalse(settings.link_guard_enabled)
        self.assertFalse(settings.spam_guard_enabled)
        self.assertIsNone(settings.auto_timeout_threshold)

    def test_threshold_zero_clears_and_invalid_value_is_rejected(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.invoke("automod", self.interaction(), None, None, None, 3)
        self.assertEqual(self.settings().auto_timeout_threshold, 3)

        self.invoke("automod", self.interaction(), None, None, None, 0)
        self.assertIsNone(self.settings().auto_timeout_threshold)

        rejected = self.invoke(
            "automod", self.interaction(), None, None, None, 21
        )
        self.assertIn("0", self.texts(rejected))
        self.assertIn("1-20", self.texts(rejected))
        self.assertIsNone(self.settings().auto_timeout_threshold)

    def test_free_invite_rule_can_be_saved(self):
        interaction = self.invoke(
            "automod", self.interaction(), True, None, None, None
        )
        self.assertTrue(self.settings().invite_guard_enabled)
        embed = interaction.response.messages[0][1]["embed"]
        self.assertIn("Automod settings saved", embed.title)


class TestAutomodListener(ModerationTestCase):
    def run_message(self, message):
        asyncio.run(self.cog.on_message(message))

    def test_free_invite_blocking_deletes_and_logs_without_warning(self):
        self.save_settings(
            invite_guard_enabled=True, mod_log_channel_id=LOG_CHANNEL
        )
        message = FakeMessage(
            self.guild,
            self.channel,
            self.target,
            "join https://discord.gg/example",
        )
        self.run_message(message)

        self.assertTrue(message.deleted)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)
        self.assertEqual(
            self.log_channel.sent[-1][1]["embed"].title,
            "🛡️ Automod message blocked",
        )

    def test_pro_rules_stay_dormant_after_downgrade(self):
        self.save_settings(
            link_guard_enabled=True,
            spam_guard_enabled=True,
            auto_timeout_threshold=1,
        )
        message = FakeMessage(
            self.guild, self.channel, self.target, "https://example.com"
        )
        self.run_message(message)

        self.assertFalse(message.deleted)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 0)
        self.assertEqual(app.state.mod_spam_messages, {})

    def test_combined_rules_create_only_one_warning(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(
            invite_guard_enabled=True,
            link_guard_enabled=True,
            auto_timeout_threshold=2,
            mod_log_channel_id=LOG_CHANNEL,
        )
        message = FakeMessage(
            self.guild,
            self.channel,
            self.target,
            "https://discord.gg/example",
        )
        self.run_message(message)

        self.assertTrue(message.deleted)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 1)
        self.assertEqual(self.target.timeout_calls, [])
        embed = self.log_channel.sent[-1][1]["embed"]
        self.assertIn("Discord invite, external link", embed.fields[-1].value)

    def test_spam_guard_triggers_on_sixth_message(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(spam_guard_enabled=True)
        messages = [
            FakeMessage(self.guild, self.channel, self.target, "hello")
            for _ in range(6)
        ]

        for message in messages:
            self.run_message(message)

        self.assertFalse(any(message.deleted for message in messages[:5]))
        self.assertTrue(messages[-1].deleted)
        self.assertEqual(
            len(app.state.mod_spam_messages[(GUILD_A, TARGET)]), 6
        )

    def test_system_warnings_timeout_once_at_threshold(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(
            invite_guard_enabled=True, auto_timeout_threshold=2
        )

        for _ in range(3):
            self.run_message(
                FakeMessage(
                    self.guild,
                    self.channel,
                    self.target,
                    "discord.gg/example",
                )
            )

        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 3)
        self.assertEqual(len(self.target.timeout_calls), 1)
        self.assertEqual(
            self.target.timeout_duration,
            datetime.timedelta(minutes=app.config.MOD_AUTO_TIMEOUT_MINUTES),
        )

    def test_automod_warning_sends_dm_and_auto_deleting_notice(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(
            invite_guard_enabled=True, auto_timeout_threshold=2
        )

        for expected_count in (1, 2):
            self.run_message(
                FakeMessage(
                    self.guild,
                    self.channel,
                    self.target,
                    "discord.gg/example",
                )
            )
            dm_text = self.target.dm_sent[-1][0]
            notice, notice_kwargs = self.channel.sent[-1]
            self.assertIn(self.guild.name, dm_text)
            self.assertIn("Discord invite", dm_text)
            self.assertIn(f"{expected_count}/2", dm_text)
            self.assertIn(self.target.mention, notice)
            self.assertIn("Discord invite", notice)
            self.assertIn(f"{expected_count}/2", notice)
            self.assertEqual(notice_kwargs["delete_after"], 6)

        self.assertIn("Automatic timeout applied", self.target.dm_sent[-1][0])
        self.assertIn(
            "Automatic timeout applied", self.channel.sent[-1][0]
        )

    def test_automod_notification_forbidden_does_not_stop_moderation(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        self.save_settings(
            invite_guard_enabled=True,
            auto_timeout_threshold=3,
            mod_log_channel_id=LOG_CHANNEL,
        )
        forbidden = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "closed"
        )
        self.target.dm_error = forbidden
        first = FakeMessage(
            self.guild, self.channel, self.target, "discord.gg/example"
        )
        self.run_message(first)

        self.assertTrue(first.deleted)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 1)
        self.assertEqual(self.channel.sent[-1][1]["delete_after"], 6)

        self.target.dm_error = None
        self.channel.send_error = forbidden
        second = FakeMessage(
            self.guild, self.channel, self.target, "discord.gg/example"
        )
        self.run_message(second)

        self.assertTrue(second.deleted)
        self.assertEqual(app.db.count_mod_warnings(GUILD_A, TARGET), 2)
        self.assertEqual(len(self.target.dm_sent), 1)
        self.assertEqual(len(self.log_channel.sent), 2)

    def test_staff_bots_and_disabled_module_are_ignored(self):
        self.save_settings(invite_guard_enabled=True)
        staff = self.guild.add_member(
            FakeMember(
                OTHER,
                permissions=FakePermissions(manage_messages=True),
            )
        )
        staff_message = FakeMessage(
            self.guild, self.channel, staff, "discord.gg/example"
        )
        bot_message = FakeMessage(
            self.guild, self.channel, self.guild.me, "discord.gg/example"
        )
        self.run_message(staff_message)
        self.run_message(bot_message)
        self.assertFalse(staff_message.deleted)
        self.assertFalse(bot_message.deleted)

        app.set_guild_mode(GUILD_A, "custom", {"core"})
        disabled_message = FakeMessage(
            self.guild, self.channel, self.target, "discord.gg/example"
        )
        self.run_message(disabled_message)
        self.assertFalse(disabled_message.deleted)

    def test_spam_state_prunes_stale_users_opportunistically(self):
        now = app.moderation.time.monotonic()
        app.state.mod_spam_messages = {
            (GUILD_B, user_id): [now - 100] for user_id in range(5001)
        }

        self.assertFalse(app.moderation._record_spam_message(GUILD_A, TARGET))
        self.assertIn((GUILD_A, TARGET), app.state.mod_spam_messages)
        self.assertLess(len(app.state.mod_spam_messages), 10)


if __name__ == "__main__":
    unittest.main()
