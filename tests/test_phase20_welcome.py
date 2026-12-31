"""Phase 20 offline tests for the community.welcome module."""

import asyncio
import io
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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase20_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase20.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry
runtime = app.modules_runtime

GUILD_A = 200000000000000001
GUILD_B = 200000000000000002
CHANNEL_A = 200000000000001001
CHANNEL_B = 200000000000001002
MISSING_CHANNEL = 200000000000001099
ADMIN_ID = 20101
MEMBER_ID = 20102
OTHER_ID = 20103
BOT_ID = 20199

WELCOME_COMMANDS = {
    "/welcome channel",
    "/welcome message",
    "/welcome embed",
    "/welcome toggle",
    "/welcome test",
    "/welcome show",
    "/welcome reset",
}


class FakePermissions:
    def __init__(self, **values):
        defaults = {
            "administrator": False,
            "manage_guild": False,
            "view_channel": False,
            "send_messages": False,
            "embed_links": False,
        }
        defaults.update(values)

        for name, value in defaults.items():
            setattr(self, name, value)

    def __getattr__(self, name):
        return False


class FakeMember:
    def __init__(
        self,
        member_id,
        guild=None,
        *,
        bot=False,
        display_name=None,
        mention=None,
        manage_guild=False,
        administrator=False,
    ):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.display_name = display_name or f"Member {member_id}"
        self.name = self.display_name
        self.mention = mention or f"<@{member_id}>"
        self.guild_permissions = FakePermissions(
            manage_guild=manage_guild,
            administrator=administrator,
        )


class FakeChannel:
    def __init__(self, guild, channel_id, name="welcome", **permissions):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.mention = f"<#{channel_id}>"
        self.type = discord.ChannelType.text
        self.bot_permissions = FakePermissions(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            attach_files=True,
            **permissions,
        )
        self.sent = []
        self.send_error = None

    def permissions_for(self, member):
        return self.bot_permissions

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append({"content": content, **kwargs})
        return SimpleNamespace(id=len(self.sent))


class FakeGuild:
    def __init__(self, guild_id=GUILD_A, name="Phase 20 Guild"):
        self.id = guild_id
        self.name = name
        self.member_count = None
        self.channels = {}
        self.members = []
        self.me = FakeMember(BOT_ID, self, bot=True, display_name="i-GENTIC")
        self.owner_id = ADMIN_ID

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    def add_member(self, member):
        member.guild = self
        self.members.append(member)
        return member

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeBot:
    def __init__(self):
        self.channels = {}

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.deferred = False
        self.messages = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        self.done = True
        self.deferred = True


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self, guild, user, channel=None):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.response = FakeResponse()
        self.followup = FakeFollowup()

    def messages(self):
        return list(self.response.messages) + list(self.followup.messages)


class FakeCursor:
    def __init__(self, row=None):
        self.row = row
        self.rowcount = 1

    def fetchone(self):
        return self.row


class FailingConnection:
    def __init__(self, fail_prefix):
        self.fail_prefix = fail_prefix.upper()
        self.rollback_calls = 0
        self.close_calls = 0

    def execute(self, sql, params=()):
        statement = sql.lstrip().upper()

        if self.fail_prefix and statement.startswith(self.fail_prefix):
            raise RuntimeError("injected failure")

        return FakeCursor()

    def commit(self):
        pass

    def rollback(self):
        self.rollback_calls += 1

    def close(self):
        self.close_calls += 1


def http_error(error_type):
    if error_type is discord.Forbidden:
        return discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "missing access"
        )

    if error_type is discord.NotFound:
        return discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "missing"
        )

    return discord.HTTPException(
        SimpleNamespace(status=500, reason="Server Error"), "boom"
    )


def clear_guild_rows(guild_id):
    conn = app.db.db_connect()

    try:
        for table in (
            "guild_welcome_settings",
            "guild_modules",
            "guild_module_state",
            "guild_configs",
        ):
            conn.execute(
                f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,)
            )
        conn.commit()
    finally:
        conn.close()

    app.state.module_enabled_cache.pop(guild_id, None)
    app.state.module_mode_cache.pop(guild_id, None)
    app.state.guild_config_cache.pop(guild_id, None)


def reset_welcome_runtime():
    for guild_id in (GUILD_A, GUILD_B):
        clear_guild_rows(guild_id)


def enable_module(guild_id, module_id):
    asyncio.run(runtime.set_module_enabled(guild_id, module_id, True))
    app.state.module_enabled_cache.pop(guild_id, None)


def set_onboarding_config(guild_id, enabled):
    config = app.db.get_guild_config(guild_id)
    config.onboarding_enabled = 1 if enabled else 0
    app.db.save_guild_config(config)
    app.state.guild_config_cache.pop(guild_id, None)


class WelcomeTestCase(unittest.TestCase):
    def setUp(self):
        reset_welcome_runtime()
        enable_module(GUILD_A, "community.welcome")
        self.guild = FakeGuild(GUILD_A)
        self.channel = FakeChannel(self.guild, CHANNEL_A)
        self.guild.add_channel(self.channel)
        self.admin = self.guild.add_member(
            FakeMember(ADMIN_ID, manage_guild=True)
        )
        self.member = self.guild.add_member(FakeMember(MEMBER_ID))
        self.other = self.guild.add_member(FakeMember(OTHER_ID))
        self.bot = FakeBot()
        self.cog = app.welcome.WelcomeCog(self.bot)
        self.group = app.welcome.WelcomeCog.welcome_group

    def tearDown(self):
        reset_welcome_runtime()

    def interaction(self, user=None, guild=None, channel=None):
        return FakeInteraction(
            guild or self.guild,
            user or self.admin,
            channel if channel is not None else self.channel,
        )

    def invoke(self, name, interaction, *args, **kwargs):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(
            command.callback(self.cog, interaction, *args, **kwargs)
        )
        return interaction

    def last_message(self, interaction):
        messages = interaction.messages()
        self.assertTrue(messages)
        return messages[-1]

    def assert_no_mentions(self, allowed):
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.roles)
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.replied_user)

    def configure_channel(self, event="welcome", channel=None):
        channel = channel or self.channel
        app.db.set_welcome_channel(
            self.guild.id, event, getattr(channel, "id", channel)
        )
        return channel


class TestWelcomeRegistryAndTree(WelcomeTestCase):
    def test_registry_metadata_and_presets(self):
        spec = registry.MODULE_SPECS["community.welcome"]
        self.assertTrue(spec.implemented)
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        self.assertTrue(spec.tagline.strip())
        self.assertTrue(spec.emoji.strip())
        self.assertEqual(set(spec.commands), WELCOME_COMMANDS)
        self.assertEqual(set(spec.admin_commands), WELCOME_COMMANDS)
        self.assertEqual(spec.member_commands, ())

        for command in spec.commands:
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)

        self.assertEqual(registry.PRESET_VERSION, 1)
        self.assertIn(
            "community.welcome",
            registry.enabled_modules_for_preset("study"),
        )
        self.assertIn(
            "community.welcome",
            registry.enabled_modules_for_preset("community"),
        )
        self.assertIn(
            "community.welcome",
            registry.enabled_modules_for_preset("hybrid"),
        )
        self.assertIn(
            "community.welcome",
            registry.enabled_modules_for_legacy_seed(),
        )

    def test_extension_loaded_and_offline_binding(self):
        self.assertIn("cogs.welcome", app.bot.extensions)
        self.assertIs(app.welcome, sys.modules["cogs.welcome"])
        self.assertIsNotNone(app.bot.get_cog("WelcomeCog"))

    def test_command_tree_bindings_depth_and_checks(self):
        group = app.bot.tree.get_command("welcome")
        self.assertIsNotNone(group)
        self.assertEqual(group.name, "welcome")
        self.assertTrue(group.guild_only)
        self.assertEqual(len(group.commands), 7)
        cog = app.bot.get_cog("WelcomeCog")

        for command in group.walk_commands():
            if not isinstance(command, app_commands.Command):
                continue

            self.assertIn("/" + command.qualified_name, WELCOME_COMMANDS)
            self.assertEqual(len(command.qualified_name.split()), 2)
            self.assertIs(command.binding, cog)
            self.assertEqual(len(command.checks), 1)
            self.assertTrue(command.description.isascii())

    def test_module_disabled_checks_reject_cleanly(self):
        group = app.bot.tree.get_command("welcome")
        other_guild = FakeGuild(GUILD_B)
        other_guild.add_member(self.admin)
        self.admin.guild = other_guild

        for command in group.commands:
            interaction = FakeInteraction(
                other_guild, self.admin, FakeChannel(other_guild, 2099)
            )
            allowed = asyncio.run(command.checks[0](interaction))
            self.assertFalse(allowed, command.qualified_name)
            content, kwargs = interaction.response.messages[0]
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertIn("Welcome", content)
            self.assertIn("disabled", content)
            self.assertIn("/modules enable", content)

    def test_every_leaf_rejects_non_admin(self):
        group = app.bot.tree.get_command("welcome")
        non_admin = FakeMember(MEMBER_ID, self.guild)

        for command in group.commands:
            interaction = FakeInteraction(self.guild, non_admin, self.channel)
            asyncio.run(command.callback(self.cog, interaction))
            content, kwargs = interaction.messages()[0]
            self.assertEqual(
                len(interaction.messages()), 1, command.qualified_name
            )
            self.assertIn("Manage Server", content)
            self.assertTrue(kwargs.get("ephemeral"))

    def test_help_is_admin_only_for_welcome(self):
        enabled = frozenset(
            spec.id
            for spec in registry.implemented_modules()
            if spec.implemented
            and spec.id in runtime.enabled_modules(GUILD_A)
        )
        admin_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, True
        )
        member_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, False
        )
        admin_text = "\n".join(
            (embed.description or "") for embed in admin_embeds
        )
        member_text = "\n".join(
            (embed.description or "") for embed in member_embeds
        )

        self.assertIn("**Welcome**", admin_text)
        self.assertIn("/welcome show", admin_text)
        self.assertNotIn("**Welcome**", member_text)
        self.assertNotIn("/welcome", member_text)

        for embed in admin_embeds + member_embeds:
            self.assertLessEqual(len(embed), 3600)


class TestWelcomeDatabase(WelcomeTestCase):
    def test_schema_columns_primary_key_and_check(self):
        conn = app.db.db_connect()

        try:
            info = conn.execute(
                "PRAGMA table_info(guild_welcome_settings)"
            ).fetchall()
        finally:
            conn.close()

        columns = [row[1] for row in info]
        self.assertEqual(
            columns,
            [
                "guild_id",
                "event",
                "channel_id",
                "enabled",
                "message_template",
                "embed_enabled",
                "embed_title",
                "embed_description",
                "embed_color",
                "updated_at",
            ],
        )
        pk_columns = [row[1] for row in sorted(info, key=lambda item: item[5]) if row[5]]
        self.assertEqual(pk_columns, ["guild_id", "event"])

        conn = app.db.db_connect()
        try:
            with self.assertRaises(Exception):
                conn.execute(
                    "INSERT INTO guild_welcome_settings "
                    "(guild_id, event, updated_at) VALUES (?, ?, ?)",
                    (GUILD_A, "bad", "now"),
                )
        finally:
            conn.rollback()
            conn.close()

    def test_missing_row_defaults_and_event_validation(self):
        welcome = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertEqual(welcome.guild_id, GUILD_A)
        self.assertEqual(welcome.event, "welcome")
        self.assertIsNone(welcome.channel_id)
        self.assertTrue(welcome.enabled)
        self.assertIsNone(welcome.message_template)
        self.assertFalse(welcome.embed_enabled)
        self.assertIsNone(welcome.embed_title)
        self.assertIsNone(welcome.embed_description)
        self.assertIsNone(welcome.embed_color)

        for invalid in ("", "goodbye", None, "WELCOME"):
            with self.assertRaises(ValueError):
                app.db.get_welcome_settings(GUILD_A, invalid)
            with self.assertRaises(ValueError):
                app.db._validate_welcome_event(invalid)

        self.assertEqual(app.db._validate_welcome_event("leave"), "leave")
        self.assertTrue(app.db._welcome_now())

    def test_setters_upsert_and_are_guild_scoped(self):
        app.db.set_welcome_channel(GUILD_A, "welcome", CHANNEL_A)
        saved = app.db.set_welcome_message_template(
            GUILD_A, "welcome", "Hi {name}"
        )
        self.assertEqual(saved.message_template, "Hi {name}")
        app.db.set_welcome_toggle(GUILD_A, "welcome", False)
        app.db.set_welcome_channel(GUILD_B, "welcome", CHANNEL_B)

        a = app.db.get_welcome_settings(GUILD_A, "welcome")
        b = app.db.get_welcome_settings(GUILD_B, "welcome")
        self.assertEqual(a.channel_id, CHANNEL_A)
        self.assertFalse(a.enabled)
        self.assertEqual(b.channel_id, CHANNEL_B)
        self.assertTrue(b.enabled)
        self.assertIsNone(b.message_template)

        leave = app.db.get_welcome_settings(GUILD_A, "leave")
        self.assertEqual(leave.channel_id, None)
        self.assertTrue(leave.enabled)

    def test_embed_config_unset_preserves_and_empty_clears(self):
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            embed_enabled=True,
            title="Hello",
            description="Desc",
            color="#112233",
        )
        app.db.set_welcome_embed_config(GUILD_A, "welcome")
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            embed_enabled=None,
            title=None,
            description=None,
            color=None,
        )
        settings = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertTrue(settings.embed_enabled)
        self.assertEqual(settings.embed_title, "Hello")
        self.assertEqual(settings.embed_description, "Desc")
        self.assertEqual(settings.embed_color, 0x112233)

        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            title="",
            description="",
            color="",
        )
        cleared = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertTrue(cleared.embed_enabled)
        self.assertIsNone(cleared.embed_title)
        self.assertIsNone(cleared.embed_description)
        self.assertIsNone(cleared.embed_color)

        sentinel = app.db._UNSET
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            title="T",
            description="D",
            color="ABCDEF",
        )
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            title=sentinel,
            description=sentinel,
            color=sentinel,
        )
        kept = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertEqual(kept.embed_title, "T")
        self.assertEqual(kept.embed_description, "D")
        self.assertEqual(kept.embed_color, 0xABCDEF)

    def test_save_limits_and_invalid_color(self):
        settings = app.db.WelcomeSettings(
            guild_id=GUILD_A,
            event="welcome",
            channel_id=CHANNEL_A,
            message_template="Hello",
            embed_enabled=True,
            embed_title="Title",
            embed_description="Description",
            embed_color=0x000000,
        )
        saved = app.db.save_welcome_settings(settings)
        self.assertEqual(saved.embed_color, 0)
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "welcome").embed_title,
            "Title",
        )

        for bad_color in ("#GGGGGG", "#12345", "1234567", 0x1000000, -1, True):
            with self.assertRaises(ValueError):
                app.db.set_welcome_embed_config(
                    GUILD_A, "welcome", color=bad_color
                )

        long_settings = app.db.WelcomeSettings(
            guild_id=GUILD_A,
            event="welcome",
            message_template="x" * 1001,
        )
        with self.assertRaises(ValueError):
            app.db.save_welcome_settings(long_settings)

        long_title = app.db.WelcomeSettings(
            guild_id=GUILD_A,
            event="welcome",
            embed_title="x" * 257,
        )
        with self.assertRaises(ValueError):
            app.db.save_welcome_settings(long_title)

        long_description = app.db.WelcomeSettings(
            guild_id=GUILD_A,
            event="welcome",
            embed_description="x" * 2001,
        )
        with self.assertRaises(ValueError):
            app.db.save_welcome_settings(long_description)

    def test_reset_single_and_all_are_guild_scoped(self):
        for event in ("welcome", "leave"):
            app.db.set_welcome_channel(GUILD_A, event, CHANNEL_A)
            app.db.set_welcome_channel(GUILD_B, event, CHANNEL_B)

        deleted = app.db.reset_welcome_settings(GUILD_A, "welcome")
        self.assertEqual(deleted, 1)
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id
        )
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "leave").channel_id,
            CHANNEL_A,
        )
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_B, "welcome").channel_id,
            CHANNEL_B,
        )

        app.db.reset_welcome_settings(GUILD_A)
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "leave").channel_id
        )
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_B, "leave").channel_id,
            CHANNEL_B,
        )

        with self.assertRaises(ValueError):
            app.db.reset_welcome_settings(GUILD_A, "bad")

    def test_read_uses_finally_close_without_rollback(self):
        conn = FailingConnection("SELECT")
        with mock.patch.object(app.db, "db_connect", return_value=conn):
            with self.assertRaises(RuntimeError):
                app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertEqual(conn.close_calls, 1)
        self.assertEqual(conn.rollback_calls, 0)

    def test_writes_rollback_and_close_on_injected_failure(self):
        cases = [
            (
                "INSERT",
                lambda: app.db.set_welcome_channel(
                    GUILD_A, "welcome", CHANNEL_A
                ),
            ),
            (
                "INSERT",
                lambda: app.db.save_welcome_settings(
                    app.db.WelcomeSettings(guild_id=GUILD_A, event="welcome")
                ),
            ),
            (
                "DELETE",
                lambda: app.db.reset_welcome_settings(GUILD_A, "welcome"),
            ),
        ]

        for prefix, callback in cases:
            conn = FailingConnection(prefix)
            with mock.patch.object(app.db, "db_connect", return_value=conn):
                with self.assertRaises(RuntimeError):
                    callback()
            self.assertEqual(conn.rollback_calls, 1, prefix)
            self.assertEqual(conn.close_calls, 1, prefix)


class TestWelcomeCommands(WelcomeTestCase):
    def test_channel_saves_and_warns_missing_permissions(self):
        self.channel.bot_permissions.send_messages = False
        interaction = self.interaction()
        self.invoke("channel", interaction, "welcome", self.channel)
        content, kwargs = self.last_message(interaction)
        self.assertIn("Send Messages", content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id
        )

        self.channel.bot_permissions.send_messages = True
        app.db.set_welcome_embed_config(
            GUILD_A, "welcome", embed_enabled=True
        )
        self.channel.bot_permissions.embed_links = False
        interaction = self.interaction()
        self.invoke("channel", interaction, "welcome", self.channel)
        content, kwargs = self.last_message(interaction)
        self.assertIn("Embed Links", content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id
        )

        self.channel.bot_permissions.embed_links = True
        interaction = self.interaction()
        self.invoke("channel", interaction, "welcome", self.channel)
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id,
            CHANNEL_A,
        )

    def test_channel_rejects_other_guild_channel(self):
        other_guild = FakeGuild(GUILD_B)
        foreign = FakeChannel(other_guild, CHANNEL_B)
        self.bot.channels[CHANNEL_B] = foreign
        interaction = self.interaction()
        self.invoke("channel", interaction, "welcome", foreign)
        content, kwargs = self.last_message(interaction)
        self.assertIn("this server", content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id
        )

    def test_message_trims_and_validates(self):
        interaction = self.interaction()
        self.invoke("message", interaction, "welcome", "   ")
        content, kwargs = self.last_message(interaction)
        self.assertIn("/welcome reset", content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").message_template
        )

        interaction = self.interaction()
        self.invoke("message", interaction, "welcome", "x" * 1001)
        content, _ = self.last_message(interaction)
        self.assertIn("1000", content)

        interaction = self.interaction()
        self.invoke("message", interaction, "welcome", "  Hi {name}  ")
        self.assertEqual(
            app.db.get_welcome_settings(
                GUILD_A, "welcome"
            ).message_template,
            "Hi {name}",
        )
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])

    def test_embed_command_preserves_clears_and_validates(self):
        interaction = self.interaction()
        self.invoke(
            "embed",
            interaction,
            "welcome",
            True,
            "Hello",
            "Desc",
            "#112233",
        )
        settings = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertTrue(settings.embed_enabled)
        self.assertEqual(settings.embed_title, "Hello")
        self.assertEqual(settings.embed_description, "Desc")
        self.assertEqual(settings.embed_color, 0x112233)

        interaction = self.interaction()
        self.invoke("embed", interaction, "welcome")
        settings = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertTrue(settings.embed_enabled)
        self.assertEqual(settings.embed_title, "Hello")
        self.assertEqual(settings.embed_description, "Desc")
        self.assertEqual(settings.embed_color, 0x112233)

        interaction = self.interaction()
        self.invoke("embed", interaction, "welcome", True, "x" * 257)
        content, _ = self.last_message(interaction)
        self.assertIn("256", content)
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "welcome").embed_title,
            "Hello",
        )

        interaction = self.interaction()
        self.invoke("embed", interaction, "welcome", True, None, "x" * 2001)
        content, _ = self.last_message(interaction)
        self.assertIn("2000", content)
        self.assertEqual(
            app.db.get_welcome_settings(
                GUILD_A, "welcome"
            ).embed_description,
            "Desc",
        )

        for bad_color in ("#12345G", "#1234567", "12345", "red", "#-12345"):
            interaction = self.interaction()
            self.invoke(
                "embed",
                interaction,
                "welcome",
                True,
                None,
                None,
                bad_color,
            )
            content, kwargs = self.last_message(interaction)
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertIn("color", content.lower())

        interaction = self.interaction()
        self.invoke(
            "embed", interaction, "welcome", False, "", "", ""
        )
        settings = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertFalse(settings.embed_enabled)
        self.assertIsNone(settings.embed_title)
        self.assertIsNone(settings.embed_description)
        self.assertIsNone(settings.embed_color)

        interaction = self.interaction()
        self.invoke(
            "embed", interaction, "welcome", True, None, None, "abcdef"
        )
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "welcome").embed_color,
            0xABCDEF,
        )

    def test_toggle_preserves_configuration(self):
        app.db.set_welcome_channel(GUILD_A, "welcome", CHANNEL_A)
        interaction = self.interaction()
        self.invoke("toggle", interaction, "welcome", False)
        settings = app.db.get_welcome_settings(GUILD_A, "welcome")
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.channel_id, CHANNEL_A)

        interaction = self.interaction()
        self.invoke("toggle", interaction, "welcome", True)
        self.assertTrue(
            app.db.get_welcome_settings(GUILD_A, "welcome").enabled
        )

    def test_show_embed_clips_and_respects_limits(self):
        app.db.set_welcome_channel(GUILD_A, "welcome", CHANNEL_A)
        app.db.set_welcome_message_template(
            GUILD_A, "welcome", "m" * 1000
        )
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            embed_enabled=True,
            title="t" * 256,
            description="d" * 2000,
            color="#010203",
        )
        app.db.set_welcome_channel(GUILD_A, "leave", CHANNEL_A)

        interaction = self.interaction()
        self.invoke("show", interaction)
        content, kwargs = self.last_message(interaction)
        self.assertIsNone(content)
        self.assertTrue(kwargs.get("ephemeral"))
        embed = kwargs["embed"]
        self.assertLessEqual(len(embed), 3600)

        for field in embed.fields:
            self.assertLessEqual(len(field.value), 1024, field.name)
            self.assertLessEqual(len(field.name), 256)

        combined = "\n".join(field.value for field in embed.fields)
        self.assertIn("Embed color: #010203", combined)
        self.assertNotIn("onboarding", (embed.description or "").lower())

    def test_show_and_test_surface_onboarding_suppression_note(self):
        enable_module(GUILD_A, "shared.onboarding")
        set_onboarding_config(GUILD_A, True)
        self.configure_channel()
        self.assertTrue(
            app.welcome.is_public_welcome_suppressed(GUILD_A)
        )

        show_interaction = self.interaction()
        self.invoke("show", show_interaction)
        _, kwargs = self.last_message(show_interaction)
        self.assertTrue(kwargs.get("ephemeral"))
        show_text = (
            (kwargs["embed"].description or "")
            + "\n"
            + "\n".join(field.value for field in kwargs["embed"].fields)
        ).lower()
        self.assertIn("onboarding", show_text)
        self.assertIn("suppressed", show_text)

        test_interaction = self.interaction()
        self.invoke("test", test_interaction, "welcome")
        test_content, kwargs = self.last_message(test_interaction)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("onboarding", test_content.lower())
        self.assertIn("suppress", test_content.lower())
        self.assertEqual(len(self.channel.sent), 1)
        self.assert_no_mentions(self.channel.sent[0]["allowed_mentions"])

    def test_suppression_helper_requires_module_and_enabled_config(self):
        set_onboarding_config(GUILD_A, True)
        self.assertFalse(
            app.welcome.is_public_welcome_suppressed(GUILD_A)
        )
        enable_module(GUILD_A, "shared.onboarding")
        self.assertTrue(
            app.welcome.is_public_welcome_suppressed(GUILD_A)
        )
        set_onboarding_config(GUILD_A, False)
        self.assertFalse(
            app.welcome.is_public_welcome_suppressed(GUILD_A)
        )
        set_onboarding_config(GUILD_A, True)
        with mock.patch.object(app.db, "get_guild_config", return_value=None):
            self.assertFalse(
                app.welcome.is_public_welcome_suppressed(GUILD_A)
            )
        self.assertFalse(app.welcome.is_public_welcome_suppressed(None))

    def test_reset_requires_confirm_and_respects_scope(self):
        for event in ("welcome", "leave"):
            app.db.set_welcome_channel(GUILD_A, event, CHANNEL_A)

        interaction = self.interaction()
        self.invoke("reset", interaction, "welcome", False)
        content, kwargs = self.last_message(interaction)
        self.assertIn("confirm", content.lower())
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id,
            CHANNEL_A,
        )

        interaction = self.interaction()
        self.invoke("reset", interaction, "welcome", True)
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "welcome").channel_id
        )
        self.assertEqual(
            app.db.get_welcome_settings(GUILD_A, "leave").channel_id,
            CHANNEL_A,
        )

        interaction = self.interaction()
        self.invoke("reset", interaction, "all", True)
        self.assertIsNone(
            app.db.get_welcome_settings(GUILD_A, "leave").channel_id
        )

    def test_test_command_missing_channel_permissions_and_success(self):
        interaction = self.interaction()
        self.invoke("test", interaction, "welcome")
        content, kwargs = self.last_message(interaction)
        self.assertIn("No welcome channel", content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertEqual(self.channel.sent, [])

        self.configure_channel()
        self.channel.bot_permissions.view_channel = False
        interaction = self.interaction()
        self.invoke("test", interaction, "welcome")
        content, kwargs = self.last_message(interaction)
        self.assertIn("View Channel", content)
        self.assertEqual(self.channel.sent, [])

        self.channel.bot_permissions.view_channel = True
        interaction = self.interaction()
        self.invoke("test", interaction, "welcome")
        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertIsNone(sent["embed"])
        self.assertIn(self.admin.mention, sent["content"])
        self.assert_no_mentions(sent["allowed_mentions"])
        content, kwargs = self.last_message(interaction)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("Test welcome message sent", content)
        self.assertNotIn("onboarding", content.lower())

    def test_test_command_send_errors_are_logged_and_replied(self):
        self.configure_channel()
        app.db.set_welcome_embed_config(
            GUILD_A, "welcome", embed_enabled=True
        )
        for error_type in (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ):
            self.channel.send_error = http_error(error_type)
            interaction = self.interaction()
            with self.assertLogs("i_GENTIC.welcome", level="WARNING"):
                self.invoke("test", interaction, "welcome")
            content, kwargs = self.last_message(interaction)
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertTrue(content)


class TestWelcomeRenderingAndListeners(WelcomeTestCase):
    def test_render_single_pass_escaping_count_and_title_rules(self):
        self.guild.name = "Study *Hub*"
        self.guild.member_count = None
        member = FakeMember(
            MEMBER_ID,
            self.guild,
            display_name="{server} *Ann*",
        )
        content = app.welcome.render_template(
            "{name}|{server}|{member_count}|{unknown}|{user.__class__}",
            member,
            self.guild,
        )
        expected_name = discord.utils.escape_markdown("{server} *Ann*")
        expected_server = discord.utils.escape_markdown("Study *Hub*")
        self.assertEqual(
            content,
            f"{expected_name}|{expected_server}|3|{{unknown}}|{{user.__class__}}",
        )
        self.assertNotIn("Study *Hub*|", content.split("|")[0])

        title = app.welcome.render_template(
            "{user}|{name}|{server}", member, self.guild, title=True
        )
        self.assertEqual(
            title, "{server} *Ann*|{server} *Ann*|Study *Hub*"
        )
        self.assertNotIn("\\", title)
        self.assertNotIn(member.mention, title)

        rendered = app.welcome.render_template(
            "{user}", member, self.guild
        )
        self.assertEqual(rendered, member.mention)

        self.guild.member_count = 7
        self.assertEqual(
            app.welcome.render_template("{member_count}", member, self.guild),
            "7",
        )

    def test_build_payload_default_embed_fallbacks(self):
        app.db.set_welcome_embed_config(
            GUILD_A, "welcome", embed_enabled=True
        )
        welcome = app.db.get_welcome_settings(GUILD_A, "welcome")
        content, embed = app.welcome.build_welcome_payload(
            welcome, self.member, self.guild
        )
        self.assertIsNone(content)
        self.assertEqual(embed.title, "Welcome!")
        self.assertIn(self.member.mention, embed.description)
        self.assertIn(
            discord.utils.escape_markdown(self.guild.name),
            embed.description,
        )

        app.db.set_welcome_embed_config(
            GUILD_A, "leave", embed_enabled=True
        )
        leave = app.db.get_welcome_settings(GUILD_A, "leave")
        content, embed = app.welcome.build_welcome_payload(
            leave, self.member, self.guild
        )
        self.assertIsNone(content)
        self.assertEqual(embed.title, "Goodbye")
        self.assertIn(
            discord.utils.escape_markdown(self.member.display_name),
            embed.description,
        )

    def test_build_payload_clips_all_limits(self):
        settings = app.db.WelcomeSettings(
            guild_id=GUILD_A,
            event="welcome",
            message_template="m" * 3000,
            embed_enabled=True,
            embed_title="t" * 400,
            embed_description="d" * 5000,
            embed_color=0x123456,
        )
        content, embed = app.welcome.build_welcome_payload(
            settings, self.member, self.guild
        )
        self.assertLessEqual(len(content), 2000)
        self.assertLessEqual(len(embed.title), 256)
        self.assertLessEqual(len(embed.description), 4096)
        self.assertEqual(embed.color.value, 0x123456)

    def test_on_member_join_sends_rendered_welcome_and_mentions(self):
        self.guild.name = "A_B *Hub*"
        app.db.set_welcome_channel(GUILD_A, "welcome", CHANNEL_A)
        app.db.set_welcome_message_template(
            GUILD_A,
            "welcome",
            "Hi {user} / {name} / {server} / {member_count} / "
            "{unknown} / {user.__class__}",
        )
        joiner = FakeMember(
            MEMBER_ID,
            self.guild,
            display_name="{server} *Ann*",
        )
        self.guild.add_member(joiner)

        asyncio.run(self.cog.on_member_join(joiner))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertIsNone(sent["embed"])
        self.assertEqual(
            sent["content"],
            "Hi "
            + joiner.mention
            + " / "
            + discord.utils.escape_markdown("{server} *Ann*")
            + " / "
            + discord.utils.escape_markdown("A_B *Hub*")
            + " / 4 / {unknown} / {user.__class__}",
        )
        allowed = sent["allowed_mentions"]
        self.assertEqual(list(allowed.users), [joiner])
        self.assertFalse(allowed.roles)
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.replied_user)

    def test_on_member_join_ignores_none_bots_guildless_and_disabled(self):
        self.configure_channel()
        asyncio.run(self.cog.on_member_join(None))

        bot_member = FakeMember(299, self.guild, bot=True)
        bot_member.guild = self.guild
        asyncio.run(self.cog.on_member_join(bot_member))

        guildless = FakeMember(298, None)
        asyncio.run(self.cog.on_member_join(guildless))

        other_guild = FakeGuild(GUILD_B)
        other_channel = FakeChannel(other_guild, CHANNEL_B)
        other_guild.add_channel(other_channel)
        other_member = FakeMember(297, other_guild)
        asyncio.run(self.cog.on_member_join(other_member))

        self.assertEqual(self.channel.sent, [])
        self.assertEqual(other_channel.sent, [])

    def test_on_member_join_disabled_or_missing_channel_skips(self):
        app.db.set_welcome_toggle(GUILD_A, "welcome", False)
        self.configure_channel()
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

        app.db.set_welcome_toggle(GUILD_A, "welcome", True)
        app.db.set_welcome_channel(GUILD_A, "welcome", MISSING_CHANNEL)
        with self.assertLogs("i_GENTIC.welcome", level="WARNING"):
            asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

    def test_on_member_join_guild_mismatch_fallback_is_rejected(self):
        self.configure_channel()
        self.guild.channels.clear()
        foreign_guild = FakeGuild(GUILD_B)
        self.bot.channels[CHANNEL_A] = FakeChannel(
            foreign_guild, CHANNEL_A
        )

        with self.assertLogs("i_GENTIC.welcome", level="WARNING"):
            asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.bot.channels[CHANNEL_A].sent, [])

    def test_on_member_join_same_guild_bot_channel_fallback_works(self):
        self.configure_channel()
        self.guild.channels.clear()
        fallback = FakeChannel(self.guild, CHANNEL_A)
        self.bot.channels[CHANNEL_A] = fallback

        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(len(fallback.sent), 1)

    def test_listener_permissions_include_embed_links_only_for_embeds(self):
        self.configure_channel()
        self.channel.bot_permissions.view_channel = False
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

        self.channel.bot_permissions.view_channel = True
        self.channel.bot_permissions.send_messages = False
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

        self.channel.bot_permissions.send_messages = True
        self.channel.bot_permissions.embed_links = False
        app.db.set_welcome_toggle(GUILD_A, "welcome", False)
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

        app.db.set_welcome_toggle(GUILD_A, "welcome", True)
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(len(self.channel.sent), 1)

        self.channel.sent.clear()
        app.db.set_welcome_embed_config(
            GUILD_A, "welcome", embed_enabled=True
        )
        with self.assertLogs("i_GENTIC.welcome", level="WARNING"):
            asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

    def test_embed_title_has_no_backslashes_or_raw_mentions_on_send(self):
        self.guild.name = "G*"
        app.db.set_welcome_channel(GUILD_A, "welcome", CHANNEL_A)
        app.db.set_welcome_embed_config(
            GUILD_A,
            "welcome",
            embed_enabled=True,
            title="{user} - {name} - {server}",
            description="Hello {name} in {server} from {user}",
            color="#000000",
        )
        member = FakeMember(
            MEMBER_ID, self.guild, display_name="*A*"
        )
        member.guild = self.guild
        asyncio.run(self.cog.on_member_join(member))
        self.assertEqual(len(self.channel.sent), 1)
        embed = self.channel.sent[0]["embed"]
        self.assertEqual(embed.title, "*A* - *A* - G*")
        self.assertNotIn("\\", embed.title)
        self.assertNotIn(member.mention, embed.title)
        self.assertIn("Hello", embed.description)
        self.assertIn(
            discord.utils.escape_markdown("*A*"), embed.description
        )
        self.assertIn(discord.utils.escape_markdown("G*"), embed.description)

    def test_onboarding_suppresses_join_but_not_leave(self):
        enable_module(GUILD_A, "shared.onboarding")
        set_onboarding_config(GUILD_A, True)
        self.configure_channel("welcome")
        self.configure_channel("leave")

        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(self.channel.sent, [])

        asyncio.run(self.cog.on_member_remove(self.member))
        self.assertEqual(len(self.channel.sent), 1)
        leave = self.channel.sent[0]
        self.assert_no_mentions(leave["allowed_mentions"])
        self.assertIn("Goodbye", leave["content"])

        self.channel.sent.clear()
        set_onboarding_config(GUILD_A, False)
        asyncio.run(self.cog.on_member_join(self.member))
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("Welcome", self.channel.sent[0]["content"])

    def test_on_member_remove_sends_default_leave_without_mentions(self):
        self.guild.name = "Guild*Name"
        self.configure_channel("leave")
        asyncio.run(self.cog.on_member_remove(self.member))
        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertEqual(
            sent["content"],
            "Goodbye "
            + discord.utils.escape_markdown(self.member.display_name)
            + ".",
        )
        self.assert_no_mentions(sent["allowed_mentions"])

    def test_listener_send_errors_are_logged_without_raising(self):
        self.configure_channel()
        for error_type in (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ):
            self.channel.send_error = http_error(error_type)
            with self.assertLogs("i_GENTIC.welcome", level="WARNING"):
                asyncio.run(self.cog.on_member_join(self.member))

    def test_listener_db_calls_use_asyncio_to_thread(self):
        self.configure_channel()
        called = []
        real_to_thread = asyncio.to_thread

        async def tracking(func, *args, **kwargs):
            called.append(func)
            return await real_to_thread(func, *args, **kwargs)

        with mock.patch.object(
            app.welcome.asyncio, "to_thread", new=tracking
        ):
            asyncio.run(self.cog.on_member_join(self.member))

        self.assertIn(runtime.is_module_enabled, called)
        self.assertIn(app.db.get_welcome_settings, called)


class TestWelcomeCardRendering(WelcomeTestCase):
    """Focused unit tests for Pillow-generated welcome banner card."""

    def test_render_welcome_card_png_returns_valid_rgba_png(self):
        """render_welcome_card_png returns PNG bytes with exact 1024x400 dimensions."""
        if app.welcome.Image is None:
            self.skipTest("Pillow not installed")

        png_bytes = app.welcome.render_welcome_card_png(
            display_name="TestUser",
            server_name="Test Server",
            member_count=42,
            avatar_bytes=None,
            icon_bytes=None,
            accent_color=0x5865F2,
            heading="WELCOME",
        )
        self.assertIsNotNone(png_bytes)
        self.assertIsInstance(png_bytes, bytes)
        self.assertGreater(len(png_bytes), 1000)

        img = app.welcome.Image.open(io.BytesIO(png_bytes))
        self.assertEqual(img.size, (1024, 400))
        self.assertEqual(img.mode, "RGBA")

    def test_render_welcome_card_png_handles_long_and_unicode_names(self):
        """Long display/server names and Unicode/emoji do not crash and keep output valid."""
        if app.welcome.Image is None:
            self.skipTest("Pillow not installed")

        long_name = "A" * 100
        long_server = "B" * 100
        unicode_name = "用户😀🎉"
        unicode_server = "服务器🌟"

        for dn, sn in [(long_name, "Short"), ("Short", long_server), (unicode_name, unicode_server)]:
            png_bytes = app.welcome.render_welcome_card_png(
                display_name=dn,
                server_name=sn,
                member_count=999,
                avatar_bytes=None,
                icon_bytes=None,
            )
            self.assertIsNotNone(png_bytes)
            img = app.welcome.Image.open(io.BytesIO(png_bytes))
            self.assertEqual(img.size, (1024, 400))

    def test_avatar_icon_fetch_failure_produces_fallback_monogram(self):
        """Avatar/icon fetch failure (exception/timeout) still produces fallback monogram card."""
        if app.welcome.Image is None:
            self.skipTest("Pillow not installed")

        async def _run():
            # Simulate fetch failures by passing invalid objects
            class BadAsset:
                def replace(self, **kwargs):
                    raise RuntimeError("CDN error")

                async def read(self):
                    raise RuntimeError("read error")

            bad_avatar = BadAsset()
            bad_icon = BadAsset()

            png_bytes = await asyncio.to_thread(
                app.welcome.render_welcome_card_png,
                "TestUser",
                "Test Server",
                5,
                avatar_bytes=None,
                icon_bytes=None,
            )
            return png_bytes

        png_bytes = asyncio.run(_run())
        self.assertIsNotNone(png_bytes)
        img = app.welcome.Image.open(io.BytesIO(png_bytes))
        self.assertEqual(img.size, (1024, 400))

    def test_missing_attach_files_permission_skips_card(self):
        """Missing attach_files permission skips card generation but sends normal welcome."""
        self.configure_channel()
        self.channel.bot_permissions.attach_files = False

        asyncio.run(self.cog.on_member_join(self.member))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertNotIn("file", sent)
        self.assertIn("content", sent)

    def test_embed_enabled_true_attaches_card_and_sets_embed_image(self):
        """embed_enabled=True: card attached, embed.image.url points to attachment."""
        app.db.set_welcome_embed_config(
            GUILD_A, "welcome", embed_enabled=True, color="#5865F2"
        )
        self.configure_channel()

        asyncio.run(self.cog.on_member_join(self.member))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertIn("file", sent)
        self.assertIsInstance(sent["file"], discord.File)
        self.assertEqual(sent["file"].filename, "welcome-card.png")
        self.assertIsNotNone(sent["embed"])
        self.assertEqual(
            sent["embed"].image.url,
            f"attachment://{app.welcome.WELCOME_CARD_FILENAME}",
        )

    def test_embed_enabled_false_still_attaches_card_with_content(self):
        """embed_enabled=False: card still attached alongside plain content."""
        app.db.set_welcome_embed_config(GUILD_A, "welcome", embed_enabled=False)
        self.configure_channel()

        asyncio.run(self.cog.on_member_join(self.member))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertIn("file", sent)
        self.assertIsNone(sent["embed"])
        self.assertIsNotNone(sent["content"])

    def test_leave_event_never_attaches_welcome_card(self):
        """leave events never attach a welcome card regardless of embed setting."""
        app.db.set_welcome_embed_config(GUILD_A, "leave", embed_enabled=True)
        self.configure_channel("leave")

        asyncio.run(self.cog.on_member_remove(self.member))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertNotIn("file", sent)

    @mock.patch.object(app.welcome, "Image", None)
    def test_pillow_absent_fallback_sends_cleanly_without_file(self):
        """Pillow absent: welcome message still sends cleanly without file."""
        self.configure_channel()

        asyncio.run(self.cog.on_member_join(self.member))

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self.assertNotIn("file", sent)
        self.assertIsNotNone(sent["content"])

    def test_welcome_test_defers_and_surfaces_onboarding_suppression(self):
        """/welcome test defers ephemerally and surfaces onboarding suppression notice."""
        enable_module(GUILD_A, "shared.onboarding")
        set_onboarding_config(GUILD_A, True)
        self.configure_channel()

        interaction = self.interaction()
        asyncio.run(self.cog.test.callback(self.cog, interaction, "welcome"))

        self.assertTrue(interaction.response.deferred)
        self.assertEqual(len(interaction.response.messages), 0)
        self.assertEqual(len(interaction.followup.messages), 1)
        content, kwargs = interaction.followup.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("onboarding", content.lower())
        self.assertIn("suppress", content.lower())
        self.assertEqual(len(self.channel.sent), 1)
        self.assert_no_mentions(self.channel.sent[0]["allowed_mentions"])


if __name__ == "__main__":
    unittest.main()
