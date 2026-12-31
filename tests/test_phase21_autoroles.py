"""Phase 21 offline tests for the community.auto_roles module."""

import asyncio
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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase21_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase21.db")

# Ensure fresh database for each test module by using a unique path
# This is set at module load time
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry
runtime = app.modules_runtime

GUILD_A = 210000000000000001
GUILD_B = 210000000000000002
ROLE_HUMAN_1 = 210000000000001001
ROLE_HUMAN_2 = 210000000000001002
ROLE_HUMAN_3 = 210000000000001003
ROLE_BOT_1 = 210000000000001004
ROLE_BOT_2 = 210000000000001005
ROLE_MANAGED = 210000000000001006
ROLE_HIGH = 210000000000001007
ROLE_CROSS_GUILD = 210000000000001008
ADMIN_ID = 21101
MEMBER_ID = 21102
BOT_MEMBER_ID = 21103
BOT_ID = 21199

AUTOROLE_COMMANDS = {
    "/autorole add",
    "/autorole remove",
    "/autorole list",
    "/autorole toggle",
    "/autorole clear",
}


class FakePermissions:
    def __init__(self, **values):
        defaults = {
            "administrator": False,
            "manage_guild": False,
            "manage_roles": False,
            "view_channel": False,
            "send_messages": False,
            "embed_links": False,
        }
        defaults.update(values)

        for name, value in defaults.items():
            setattr(self, name, value)

    def __getattr__(self, name):
        return False


class FakeRole:
    def __init__(self, role_id, name="Role", managed=False, position=1, guild=None):
        self.id = role_id
        self.name = name
        self.managed = managed
        self.position = position
        self.guild = guild
        self.mention = f"<@&{role_id}>"
        self.is_default = lambda: False

    def __eq__(self, other):
        if isinstance(other, FakeRole):
            return self.id == other.id
        return self.id == other


class FakeMember:
    def __init__(
        self,
        member_id,
        guild=None,
        *,
        bot=False,
        roles=None,
        manage_guild=False,
        administrator=False,
    ):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.roles = list(roles) if roles else []
        self.mention = f"<@{member_id}>"
        self.guild_permissions = FakePermissions(
            manage_guild=manage_guild,
            administrator=administrator,
        )

    async def add_roles(self, *roles, reason=None):
        for role in roles:
            if role not in self.roles:
                self.roles.append(role)


class FakeGuild:
    def __init__(self, guild_id=GUILD_A, name="Phase 21 Guild"):
        self.id = guild_id
        self.name = name
        self.roles = {}
        self.members = []
        self.me = FakeMember(
            BOT_ID,
            self,
            bot=True,
            roles=[],
        )

    def add_role(self, role):
        self.roles[role.id] = role
        return role

    def add_member(self, member):
        member.guild = self
        self.members.append(member)
        return member

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        for m in self.members:
            if m.id == user_id:
                return m
        return None


class FakeBot:
    def __init__(self):
        self.channels = {}

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.messages = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        self.done = True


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
        self.call_count = 0

    def execute(self, sql, params=()):
        statement = sql.lstrip().upper()
        self.call_count += 1

        if self.fail_prefix and statement.startswith(self.fail_prefix):
            raise RuntimeError("injected failure")

        if statement.startswith('SELECT 1 FROM'):
            return FakeCursor(None)
        if statement.startswith('SELECT COUNT'):
            return FakeCursor((0,))
        return FakeCursor()

    def commit(self):
        pass

    def rollback(self):
        self.rollback_calls += 1

    def close(self):
        self.close_calls += 1


def clear_guild_rows(guild_id):
    conn = app.db.db_connect()

    try:
        for table in (
            "guild_auto_roles",
            "guild_auto_roles_settings",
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


def reset_autoroles_runtime():
    for guild_id in (GUILD_A, GUILD_B):
        clear_guild_rows(guild_id)


def enable_module(guild_id, module_id):
    asyncio.run(runtime.set_module_enabled(guild_id, module_id, True))
    app.state.module_enabled_cache.pop(guild_id, None)


class AutoRolesTestCase(unittest.TestCase):
    def setUp(self):
        reset_autoroles_runtime()
        enable_module(GUILD_A, "community.auto_roles")
        self.guild = FakeGuild(GUILD_A)
        self.admin = self.guild.add_member(
            FakeMember(ADMIN_ID, manage_guild=True)
        )
        self.member = self.guild.add_member(FakeMember(MEMBER_ID))
        self.bot_member = self.guild.add_member(
            FakeMember(BOT_MEMBER_ID, bot=True)
        )
        self.bot = FakeBot()
        self.cog = app.autoroles.AutorolesCog(self.bot)
        self.group = app.autoroles.AutorolesCog.autorole_group

        # Set up bot member with manage_roles and top role
        self.guild.me.guild_permissions.manage_roles = True
        self.guild.me.top_role = FakeRole(999999, "BotTop", position=100)
        self.guild.me.roles = [self.guild.me.top_role]

    def tearDown(self):
        reset_autoroles_runtime()

    def interaction(self, user=None):
        return FakeInteraction(self.guild, user or self.admin)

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


class TestAutoRolesRegistryAndTree(AutoRolesTestCase):
    def test_registry_metadata_and_presets(self):
        spec = registry.MODULE_SPECS["community.auto_roles"]
        self.assertTrue(spec.implemented)
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        self.assertTrue(spec.tagline.strip())
        self.assertTrue(spec.emoji.strip())
        self.assertEqual(set(spec.commands), AUTOROLE_COMMANDS)
        self.assertEqual(set(spec.admin_commands), AUTOROLE_COMMANDS)
        self.assertEqual(spec.member_commands, ())

        for command in spec.commands:
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)
            self.assertNotIn("button", description.lower(), command)

        self.assertEqual(registry.PRESET_VERSION, 1)
        self.assertIn(
            "community.auto_roles",
            registry.enabled_modules_for_preset("study"),
        )
        self.assertIn(
            "community.auto_roles",
            registry.enabled_modules_for_preset("community"),
        )
        self.assertIn(
            "community.auto_roles",
            registry.enabled_modules_for_preset("hybrid"),
        )
        self.assertIn(
            "community.auto_roles",
            registry.enabled_modules_for_legacy_seed(),
        )

    def test_extension_loaded_and_offline_binding(self):
        self.assertIn("cogs.autoroles", app.bot.extensions)
        self.assertIs(app.autoroles, sys.modules["cogs.autoroles"])
        self.assertIsNotNone(app.bot.get_cog("AutorolesCog"))

    def test_command_tree_bindings_depth_and_checks(self):
        group = app.bot.tree.get_command("autorole")
        self.assertIsNotNone(group)
        self.assertEqual(group.name, "autorole")
        self.assertTrue(group.guild_only)
        self.assertEqual(len(group.commands), 5)
        cog = app.bot.get_cog("AutorolesCog")

        for command in group.walk_commands():
            if not isinstance(command, app_commands.Command):
                continue

            self.assertIn("/" + command.qualified_name, AUTOROLE_COMMANDS)
            self.assertEqual(len(command.qualified_name.split()), 2)
            self.assertIs(command.binding, cog)
            self.assertEqual(len(command.checks), 1)
            self.assertTrue(command.description.isascii())

    def test_module_disabled_checks_reject_cleanly(self):
        group = app.bot.tree.get_command("autorole")
        other_guild = FakeGuild(GUILD_B)
        other_guild.add_member(self.admin)
        self.admin.guild = other_guild

        for command in group.commands:
            interaction = FakeInteraction(other_guild, self.admin)
            allowed = asyncio.run(command.checks[0](interaction))
            self.assertFalse(allowed, command.qualified_name)
            content, kwargs = interaction.response.messages[0]
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertIn("Auto Roles", content)
            self.assertIn("disabled", content)
            self.assertIn("/modules enable", content)

    def test_every_leaf_rejects_non_admin(self):
        group = app.bot.tree.get_command("autorole")
        non_admin = FakeMember(MEMBER_ID, self.guild)

        for command in group.commands:
            interaction = FakeInteraction(self.guild, non_admin)
            asyncio.run(command.callback(self.cog, interaction))
            content, kwargs = interaction.messages()[0]
            self.assertEqual(
                len(interaction.messages()), 1, command.qualified_name
            )
            self.assertIn("Manage Server", content)
            self.assertTrue(kwargs.get("ephemeral"))

    def test_help_is_admin_only_for_autoroles(self):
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

        self.assertIn("**Auto Roles**", admin_text)
        self.assertIn("/autorole list", admin_text)
        self.assertNotIn("**Auto Roles**", member_text)
        self.assertNotIn("/autorole", member_text)

        for embed in admin_embeds + member_embeds:
            self.assertLessEqual(len(embed), 3600)


class TestAutoRolesDatabase(AutoRolesTestCase):
    def test_schema_columns_primary_key_and_check(self):
        conn = app.db.db_connect()

        try:
            info = conn.execute(
                "PRAGMA table_info(guild_auto_roles)"
            ).fetchall()
        finally:
            conn.close()

        columns = [row[1] for row in info]
        self.assertEqual(
            columns,
            [
                "guild_id",
                "role_id",
                "target",
                "created_at",
            ],
        )
        pk_columns = [row[1] for row in sorted(info, key=lambda item: item[5]) if row[5]]
        self.assertEqual(pk_columns, ["guild_id", "role_id", "target"])

        conn = app.db.db_connect()
        try:
            with self.assertRaises(Exception):
                conn.execute(
                    "INSERT INTO guild_auto_roles "
                    "(guild_id, role_id, target, created_at) VALUES (?, ?, ?, ?)",
                    (GUILD_A, ROLE_HUMAN_1, "bad", "now"),
                )
        finally:
            conn.rollback()
            conn.close()

        # Valid target should succeed
        conn = app.db.db_connect()
        try:
            conn.execute(
                "INSERT INTO guild_auto_roles "
                "(guild_id, role_id, target, created_at) VALUES (?, ?, ?, ?)",
                (GUILD_A, ROLE_HUMAN_1, "bot", "now"),
            )
            conn.commit()
        finally:
            conn.close()

    def test_settings_table_and_enabled_defaults(self):
        # Default enabled = True when no row exists
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_A))
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_B))

        # Explicit toggle
        app.db.set_auto_roles_enabled(GUILD_A, False)
        self.assertFalse(app.db.is_auto_roles_enabled(GUILD_A))
        app.db.set_auto_roles_enabled(GUILD_A, True)
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_A))

        # Guild isolation
        app.db.set_auto_roles_enabled(GUILD_B, False)
        self.assertFalse(app.db.is_auto_roles_enabled(GUILD_B))
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_A))

    def test_add_remove_list_and_guild_isolation(self):
        # Add human role
        result = app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        self.assertEqual(result, "added")

        # Add bot role
        result = app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")
        self.assertEqual(result, "added")

        # Duplicate returns "exists"
        result = app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        self.assertEqual(result, "exists")

        # List
        roles = app.db.get_auto_roles(GUILD_A)
        self.assertEqual(len(roles), 2)
        human = [r for r in roles if r.target == "human"]
        bot = [r for r in roles if r.target == "bot"]
        self.assertEqual(len(human), 1)
        self.assertEqual(len(bot), 1)
        self.assertEqual(human[0].role_id, ROLE_HUMAN_1)
        self.assertEqual(bot[0].role_id, ROLE_BOT_1)

        # Remove
        deleted = app.db.remove_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        self.assertTrue(deleted)
        deleted = app.db.remove_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        self.assertFalse(deleted)

        # Guild isolation
        app.db.add_auto_role(GUILD_B, ROLE_HUMAN_2, "human")
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 1)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_B)), 1)

    def test_target_validation(self):
        # add, remove, get, clear all reject empty string, invalid strings, and None (for add/remove)
        for invalid in ("", "human_bot", "HUMAN", "Bot"):
            with self.assertRaises(ValueError):
                app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, invalid)
            with self.assertRaises(ValueError):
                app.db.remove_auto_role(GUILD_A, ROLE_HUMAN_1, invalid)
            with self.assertRaises(ValueError):
                app.db.get_auto_roles(GUILD_A, invalid)
            with self.assertRaises(ValueError):
                app.db.clear_auto_roles(GUILD_A, invalid)

        # add and remove reject None; get and clear allow None (meaning all targets)
        for func in (app.db.add_auto_role, app.db.remove_auto_role):
            with self.assertRaises(ValueError):
                func(GUILD_A, ROLE_HUMAN_1, None)

        # get and clear accept None (meaning all targets)
        app.db.get_auto_roles(GUILD_A, None)
        app.db.clear_auto_roles(GUILD_A, None)

    def test_25_per_target_cap_inside_transaction(self):
        # Clear any existing roles first
        app.db.clear_auto_roles(GUILD_A)
        app.db.clear_auto_roles(GUILD_B)

        # Add 25 human roles
        for i in range(25):
            role_id = 210000000000002000 + i
            result = app.db.add_auto_role(GUILD_A, role_id, "human")
            self.assertEqual(result, "added", f"Role {i}")

        # 26th should raise
        with self.assertRaises(ValueError) as cm:
            app.db.add_auto_role(GUILD_A, 210000000000002100, "human")
        self.assertIn("25", str(cm.exception))

        # Duplicate upsert doesn't trip cap
        result = app.db.add_auto_role(GUILD_A, 210000000000002000, "human")
        self.assertEqual(result, "exists")

        # Bot target has separate cap
        for i in range(25):
            role_id = 210000000000003000 + i
            result = app.db.add_auto_role(GUILD_A, role_id, "bot")
            self.assertEqual(result, "added", f"Bot role {i}")

    def test_clear_auto_roles_target_scoping(self):
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_2, "human")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_2, "bot")

        # Clear human only
        deleted = app.db.clear_auto_roles(GUILD_A, "human")
        self.assertEqual(deleted, 2)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 2)
        self.assertTrue(all(r.target == "bot" for r in app.db.get_auto_roles(GUILD_A)))

        # Clear bot only
        deleted = app.db.clear_auto_roles(GUILD_A, "bot")
        self.assertEqual(deleted, 2)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 0)

        # Clear all
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")
        deleted = app.db.clear_auto_roles(GUILD_A)
        self.assertEqual(deleted, 2)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 0)

        # Settings enabled flag unchanged
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_A))

    def test_read_uses_finally_close_without_rollback(self):
        conn = FailingConnection("SELECT")
        with mock.patch.object(app.db, "db_connect", return_value=conn):
            with self.assertRaises(RuntimeError):
                app.db.get_auto_roles(GUILD_A)
        self.assertEqual(conn.close_calls, 1)
        self.assertEqual(conn.rollback_calls, 0)

    def test_writes_rollback_and_close_on_injected_failure(self):
        cases = [
            (
                "INSERT",
                lambda: app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human"),
            ),
            (
                "DELETE",
                lambda: app.db.remove_auto_role(GUILD_A, ROLE_HUMAN_1, "human"),
            ),
            (
                "DELETE",
                lambda: app.db.clear_auto_roles(GUILD_A, "human"),
            ),
            (
                "INSERT",
                lambda: app.db.set_auto_roles_enabled(GUILD_A, True),
            ),
        ]

        for prefix, callback in cases:
            conn = FailingConnection(prefix)
            with mock.patch.object(app.db, "db_connect", return_value=conn):
                with self.assertRaises(RuntimeError):
                    callback()
            self.assertEqual(conn.rollback_calls, 1, prefix)
            self.assertEqual(conn.close_calls, 1, prefix)

    def test_toggle_does_not_re_enable_when_adding_roles(self):
        # Disable
        app.db.set_auto_roles_enabled(GUILD_A, False)
        self.assertFalse(app.db.is_auto_roles_enabled(GUILD_A))

        # Add role while disabled
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")

        # Should still be disabled
        self.assertFalse(app.db.is_auto_roles_enabled(GUILD_A))

        # Re-enable
        app.db.set_auto_roles_enabled(GUILD_A, True)
        self.assertTrue(app.db.is_auto_roles_enabled(GUILD_A))


class TestAutoRolesCommands(AutoRolesTestCase):
    def setUp(self):
        super().setUp()
        # Add roles to guild
        self.guild.add_role(FakeRole(ROLE_HUMAN_1, "HumanRole1", position=10, guild=self.guild))
        self.guild.add_role(FakeRole(ROLE_HUMAN_2, "HumanRole2", position=20, guild=self.guild))
        self.guild.add_role(FakeRole(ROLE_BOT_1, "BotRole1", position=5, guild=self.guild))
        self.guild.add_role(FakeRole(ROLE_MANAGED, "ManagedRole", position=10, managed=True, guild=self.guild))
        self.guild.add_role(FakeRole(ROLE_HIGH, "HighRole", position=200, guild=self.guild))
        self.guild.add_role(FakeRole(ROLE_CROSS_GUILD, "CrossGuild", position=10, guild=self.guild))

    def test_add_validates_guild_role(self):
        interaction = self.interaction()
        # Role belonging to a different guild
        other_guild = FakeGuild(GUILD_B)
        cross_role = FakeRole(ROLE_CROSS_GUILD, "Cross", position=10, guild=other_guild)
        self.invoke("add", interaction, cross_role, "human")
        content, _ = self.last_message(interaction)
        self.assertIn("does not belong", content)

    def test_add_rejects_everyone(self):
        interaction = self.interaction()
        # @everyone role belongs to the guild but is_default() returns True
        everyone = FakeRole(0, "@everyone", guild=self.guild)
        everyone.is_default = lambda: True
        self.invoke("add", interaction, everyone, "human")
        content, _ = self.last_message(interaction)
        self.assertIn("@everyone", content)

    def test_add_rejects_managed(self):
        interaction = self.interaction()
        self.invoke("add", interaction, self.guild.get_role(ROLE_MANAGED), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("managed", content.lower())

    def test_add_rejects_higher_than_bot_top_role(self):
        interaction = self.interaction()
        self.invoke("add", interaction, self.guild.get_role(ROLE_HIGH), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("above my highest", content)

    def test_add_rejects_missing_manage_roles(self):
        interaction = self.interaction()
        self.guild.me.guild_permissions.manage_roles = False
        self.invoke("add", interaction, self.guild.get_role(ROLE_HUMAN_1), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("Manage Roles", content)

    def test_add_succeeds_and_reports_added_exists(self):
        interaction = self.interaction()
        self.invoke("add", interaction, self.guild.get_role(ROLE_HUMAN_1), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("Added", content)
        self.assertIn(str(ROLE_HUMAN_1), content)

        interaction = self.interaction()
        self.invoke("add", interaction, self.guild.get_role(ROLE_HUMAN_1), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("already in the human auto-roles", content)

    def test_add_enforces_cap_per_target(self):
        # Clear any existing roles first
        app.db.clear_auto_roles(GUILD_A)

        interaction = self.interaction()
        for i in range(25):
            role = FakeRole(210000000000005000 + i, f"Role{i}", position=5, guild=self.guild)
            self.guild.add_role(role)
            self.invoke("add", interaction, role, "human")

        # 26th should fail
        role = FakeRole(210000000000005025, "Role25", position=5, guild=self.guild)
        self.guild.add_role(role)
        self.invoke("add", interaction, role, "human")
        content, _ = self.last_message(interaction)
        self.assertIn("25", content)

    def test_remove_succeeds_even_for_managed_or_high(self):
        # Add then remove managed
        app.db.add_auto_role(GUILD_A, ROLE_MANAGED, "human")
        interaction = self.interaction()
        self.invoke("remove", interaction, self.guild.get_role(ROLE_MANAGED), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("Removed", content)
        self.assertIn(str(ROLE_MANAGED), content)

        # Add then remove high role
        app.db.add_auto_role(GUILD_A, ROLE_HIGH, "human")
        interaction = self.interaction()
        self.invoke("remove", interaction, self.guild.get_role(ROLE_HIGH), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("Removed", content)
        self.assertIn(str(ROLE_HIGH), content)

        # Remove non-existent
        interaction = self.interaction()
        self.invoke("remove", interaction, self.guild.get_role(ROLE_HUMAN_1), "human")
        content, _ = self.last_message(interaction)
        self.assertIn("was not in the human auto-roles", content)

    def test_list_shows_enabled_paused_deleted_unassignable_and_manage_roles_warning(self):
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_2, "human")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")

        # Add deleted role
        app.db.add_auto_role(GUILD_A, 999999999999999999, "human")

        interaction = self.interaction()
        self.invoke("list", interaction)
        content, kwargs = self.last_message(interaction)
        self.assertTrue(kwargs.get("ephemeral"))
        embed = kwargs["embed"]
        self.assertIn("Auto-roles", embed.title)
        embed_text = embed.description or ""
        for field in embed.fields:
            embed_text += "\n" + field.name + "\n" + field.value
        self.assertIn(str(ROLE_HUMAN_1), embed_text)
        self.assertIn(str(ROLE_HUMAN_2), embed_text)
        self.assertIn(str(ROLE_BOT_1), embed_text)
        self.assertIn("(deleted)", embed_text)

        # Disable -> shows paused
        app.db.set_auto_roles_enabled(GUILD_A, False)
        interaction = self.interaction()
        self.invoke("list", interaction)
        content, kwargs = self.last_message(interaction)
        embed = kwargs["embed"]
        self.assertIn("disabled", (embed.description or "").lower())

        # Remove manage_roles -> warning
        self.guild.me.guild_permissions.manage_roles = False
        app.db.set_auto_roles_enabled(GUILD_A, True)
        interaction = self.interaction()
        self.invoke("list", interaction)
        content, kwargs = self.last_message(interaction)
        embed = kwargs["embed"]
        self.assertIn("manage roles", (embed.description or "").lower())

    def test_toggle_works_with_zero_roles(self):
        interaction = self.interaction()
        self.invoke("toggle", interaction, False)
        content, _ = self.last_message(interaction)
        self.assertIn("disabled", content.lower())

        interaction = self.interaction()
        self.invoke("toggle", interaction, True)
        content, _ = self.last_message(interaction)
        self.assertIn("enabled", content.lower())

    def test_clear_requires_confirm_and_scopes_target(self):
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_2, "human")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")

        interaction = self.interaction()
        self.invoke("clear", interaction, False, "all")
        content, _ = self.last_message(interaction)
        self.assertIn("cancelled", content.lower())
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 3)

        interaction = self.interaction()
        self.invoke("clear", interaction, True, "human")
        content, _ = self.last_message(interaction)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 1)
        self.assertEqual(app.db.get_auto_roles(GUILD_A)[0].target, "bot")

        interaction = self.interaction()
        self.invoke("clear", interaction, True, "all")
        content, _ = self.last_message(interaction)
        self.assertEqual(len(app.db.get_auto_roles(GUILD_A)), 0)


class TestAutoRolesListener(AutoRolesTestCase):
    def setUp(self):
        super().setUp()
        self.guild.add_role(FakeRole(ROLE_HUMAN_1, "HumanRole1", position=10))
        self.guild.add_role(FakeRole(ROLE_HUMAN_2, "HumanRole2", position=20))
        self.guild.add_role(FakeRole(ROLE_BOT_1, "BotRole1", position=5))
        self.guild.add_role(FakeRole(ROLE_MANAGED, "ManagedRole", position=10, managed=True))
        self.guild.add_role(FakeRole(ROLE_HIGH, "HighRole", position=200))

        # Configure auto-roles
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_1, "human")
        app.db.add_auto_role(GUILD_A, ROLE_HUMAN_2, "human")
        app.db.add_auto_role(GUILD_A, ROLE_BOT_1, "bot")

    def test_human_gets_only_human_roles(self):
        human = self.guild.add_member(FakeMember(MEMBER_ID + 100))
        asyncio.run(self.cog.on_member_join(human))
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)
        self.assertNotIn(self.guild.get_role(ROLE_BOT_1), human.roles)

    def test_bot_gets_only_bot_roles(self):
        bot = self.guild.add_member(FakeMember(BOT_MEMBER_ID + 100, bot=True))
        asyncio.run(self.cog.on_member_join(bot))
        self.assertIn(self.guild.get_role(ROLE_BOT_1), bot.roles)
        self.assertNotIn(self.guild.get_role(ROLE_HUMAN_1), bot.roles)

    def test_disabled_module_skips(self):
        asyncio.run(runtime.set_module_enabled(GUILD_A, "community.auto_roles", False))
        app.state.module_enabled_cache.pop(GUILD_A, None)

        human = self.guild.add_member(FakeMember(MEMBER_ID + 200))
        asyncio.run(self.cog.on_member_join(human))
        self.assertEqual(len(human.roles), 0)

    def test_paused_guild_skips(self):
        app.db.set_auto_roles_enabled(GUILD_A, False)

        human = self.guild.add_member(FakeMember(MEMBER_ID + 300))
        asyncio.run(self.cog.on_member_join(human))
        self.assertEqual(len(human.roles), 0)

    def test_deleted_role_skipped(self):
        app.db.add_auto_role(GUILD_A, 999999999999999999, "human")

        human = self.guild.add_member(FakeMember(MEMBER_ID + 400))
        asyncio.run(self.cog.on_member_join(human))
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)
        self.assertEqual(len(human.roles), 2)

    def test_managed_role_skipped(self):
        app.db.add_auto_role(GUILD_A, ROLE_MANAGED, "human")

        human = self.guild.add_member(FakeMember(MEMBER_ID + 500))
        asyncio.run(self.cog.on_member_join(human))
        self.assertNotIn(self.guild.get_role(ROLE_MANAGED), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)

    def test_above_bot_top_role_skipped(self):
        app.db.add_auto_role(GUILD_A, ROLE_HIGH, "human")

        human = self.guild.add_member(FakeMember(MEMBER_ID + 600))
        asyncio.run(self.cog.on_member_join(human))
        self.assertNotIn(self.guild.get_role(ROLE_HIGH), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)

    def test_already_owned_role_skipped(self):
        human = self.guild.add_member(
            FakeMember(MEMBER_ID + 700, roles=[self.guild.get_role(ROLE_HUMAN_1)])
        )
        asyncio.run(self.cog.on_member_join(human))
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)
        self.assertEqual(len(human.roles), 2)

    def test_batch_add_roles_success(self):
        human = self.guild.add_member(FakeMember(MEMBER_ID + 800))
        asyncio.run(self.cog.on_member_join(human))
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)

    def test_batch_forbidden_falls_back_to_per_role(self):
        # First add role that will fail batch but succeed per-role
        self.guild.me.guild_permissions.manage_roles = True

        human = self.guild.add_member(FakeMember(MEMBER_ID + 900))

        # Mock batch add_roles to raise Forbidden, then per-role succeeds
        original_add_roles = human.add_roles

        call_count = {"count": 0}

        async def mock_add_roles(*roles, **kwargs):
            call_count["count"] += 1
            if call_count["count"] == 1:
                raise discord.Forbidden(
                    SimpleNamespace(status=403, reason="Forbidden"),
                    "Missing permissions",
                )
            return await original_add_roles(*roles, **kwargs)

        human.add_roles = mock_add_roles

        asyncio.run(self.cog.on_member_join(human))

        # Both roles should still be assigned via fallback
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)

    def test_batch_http_exception_falls_back_to_per_role(self):
        human = self.guild.add_member(FakeMember(MEMBER_ID + 1000))

        call_count = {"count": 0}
        original_add_roles = human.add_roles

        async def mock_add_roles(*roles, **kwargs):
            call_count["count"] += 1
            if call_count["count"] == 1:
                raise discord.HTTPException(
                    SimpleNamespace(status=500, reason="Server Error"),
                    "Internal error",
                )
            return await original_add_roles(*roles, **kwargs)

        human.add_roles = mock_add_roles

        asyncio.run(self.cog.on_member_join(human))

        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)

    def test_listener_db_reads_use_asyncio_to_thread(self):
        human = self.guild.add_member(FakeMember(MEMBER_ID + 1100))
        called = []
        real_to_thread = asyncio.to_thread

        async def tracking(func, *args, **kwargs):
            called.append(func)
            return await real_to_thread(func, *args, **kwargs)

        with mock.patch.object(
            app.autoroles.asyncio, "to_thread", new=tracking
        ):
            asyncio.run(self.cog.on_member_join(human))

        self.assertIn(runtime.is_module_enabled, called)
        self.assertIn(app.db.is_auto_roles_enabled, called)
        self.assertIn(app.db.get_auto_roles, called)

    def test_coexistence_with_welcome_and_onboarding(self):
        # Ensure welcome and onboarding modules are enabled
        enable_module(GUILD_A, "community.welcome")
        enable_module(GUILD_A, "shared.onboarding")

        human = self.guild.add_member(FakeMember(MEMBER_ID + 1200))

        # All three listeners should run without interfering
        asyncio.run(self.cog.on_member_join(human))

        # Auto-roles should still assign
        self.assertIn(self.guild.get_role(ROLE_HUMAN_1), human.roles)
        self.assertIn(self.guild.get_role(ROLE_HUMAN_2), human.roles)


class TestAutoRolesHelpPagination(AutoRolesTestCase):
    def test_all_enabled_help_embeds_stay_within_three(self):
        """All implemented modules enabled should produce <= 3 embeds."""
        all_enabled = frozenset(
            spec.id for spec in registry.implemented_modules()
        )
        app.set_guild_mode(GUILD_A, "custom", all_enabled)
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)

        guild = FakeGuild(GUILD_A)
        embeds = app.modules_cog._build_help_embeds(guild, all_enabled, True)

        self.assertGreaterEqual(len(embeds), 1)
        self.assertLessEqual(len(embeds), 3)
        for embed in embeds:
            self.assertLessEqual(len(embed), 3600)


if __name__ == "__main__":
    unittest.main()
