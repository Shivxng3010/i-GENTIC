"""Phase 23 offline tests for self-role buttons and the /iam command."""

import asyncio
import os
import sqlite3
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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase23_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase23.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402
from cogs.self_roles import (  # noqa: E402
    SelfrolePanelView,
    _build_classic_messages,
    _build_v2_views,
    _iam_role_autocomplete,
)

registry = app.module_registry
runtime = app.modules_runtime

MODULE_ID = "community.reaction_roles"
GUILD_A = 230000000000000001
GUILD_B = 230000000000000002
ADMIN_ID = 23101
MEMBER_ID = 23102
BOT_ID = 23199
ROLE_A = 230000000000002001
ROLE_B = 230000000000002002
ROLE_C = 230000000000002003
ROLE_D = 230000000000002004
ROLE_MANAGED = 230000000000002005
ROLE_HIGH = 230000000000002006
ROLE_MISSING = 230000000000002099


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
        self.is_default = lambda: role_id == 0

    def __eq__(self, other):
        if isinstance(other, FakeRole):
            return self.id == other.id
        return self.id == other

    def __hash__(self):
        return hash(self.id)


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


class FakeGuild:
    def __init__(self, guild_id=GUILD_A, name="Phase 23 Guild"):
        self.id = guild_id
        self.name = name
        self.roles = {}
        self.members = []
        self.channels = {}
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.owner_id = 23100

    def add_role(self, role):
        role.guild = self
        self.roles[role.id] = role
        return role

    def add_member(self, member):
        member.guild = self
        self.members.append(member)
        return member

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        for member in self.members:
            if member.id == user_id:
                return member
        return None

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeBot:
    def __init__(self):
        self.channels = {}
        self.guilds = {}

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_guild(self, guild_id):
        return self.guilds.get(guild_id)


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
        self.type = discord.InteractionType.application_command
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.data = {}

    def messages(self):
        return list(self.response.messages) + list(self.followup.messages)


def make_discord_member(member_id, roles=None):
    """Autospec'd Member (passes isinstance) whose role lists update in place."""
    member = mock.create_autospec(discord.Member, instance=True)
    member.id = member_id
    member.mention = f"<@{member_id}>"
    member.roles = list(roles or [])

    async def add_roles(*roles, reason=None):
        for role in roles:
            if role not in member.roles:
                member.roles.append(role)

    async def remove_roles(*roles, reason=None):
        for role in roles:
            if role in member.roles:
                member.roles.remove(role)

    member.add_roles = mock.AsyncMock(side_effect=add_roles)
    member.remove_roles = mock.AsyncMock(side_effect=remove_roles)
    return member


def clear_guild_rows(guild_id):
    conn = app.db.db_connect()
    try:
        for table in (
            "guild_selfrole_panels",
            "guild_selfrole_menus",
            "guild_selfrole_options",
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


def reset_runtime():
    for guild_id in (GUILD_A, GUILD_B):
        clear_guild_rows(guild_id)


def enable_module(guild_id, module_id=MODULE_ID):
    asyncio.run(runtime.set_module_enabled(guild_id, module_id, True))
    app.state.module_enabled_cache.pop(guild_id, None)


def disable_module(guild_id, module_id=MODULE_ID):
    asyncio.run(runtime.set_module_enabled(guild_id, module_id, False))
    app.state.module_enabled_cache.pop(guild_id, None)


class Phase23TestCase(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        enable_module(GUILD_A)
        self.guild = FakeGuild(GUILD_A)
        self.role_a = self.guild.add_role(FakeRole(ROLE_A, "Gaming", position=10))
        self.role_b = self.guild.add_role(FakeRole(ROLE_B, "Study", position=20))
        self.role_c = self.guild.add_role(FakeRole(ROLE_C, "Music", position=15))
        self.role_d = self.guild.add_role(FakeRole(ROLE_D, "Art", position=12))
        self.managed_role = self.guild.add_role(
            FakeRole(ROLE_MANAGED, "Managed", position=10, managed=True)
        )
        self.high_role = self.guild.add_role(
            FakeRole(ROLE_HIGH, "HighRole", position=200)
        )
        self.guild.me.guild_permissions.manage_roles = True
        self.guild.me.top_role = FakeRole(999999, "BotTop", position=100, guild=self.guild)
        self.admin = self.guild.add_member(FakeMember(ADMIN_ID, manage_guild=True))
        self.member = self.guild.add_member(FakeMember(MEMBER_ID))
        self.bot = FakeBot()
        self.cog = app.self_roles.SelfRolesCog(self.bot)
        self.group = app.self_roles.SelfRolesCog.selfrole_group

    def tearDown(self):
        reset_runtime()

    def interaction(self, user=None, guild=None):
        return FakeInteraction(guild or self.guild, user or self.admin)

    def invoke(self, name, interaction, *args, **kwargs):
        command = self.group
        for part in name.split():
            command = command.get_command(part)
            self.assertIsNotNone(command, f"Command not found: {part}")
        asyncio.run(command.callback(self.cog, interaction, *args, **kwargs))
        return interaction

    def invoke_iam(self, interaction, role):
        command = app.bot.tree.get_command("iam")
        self.assertIsNotNone(command)
        asyncio.run(command.callback(self.cog, interaction, role))
        return interaction

    def last_message(self, interaction):
        messages = interaction.messages()
        self.assertTrue(messages)
        return messages[-1]

    def reply_text(self, interaction):
        content, _ = self.last_message(interaction)
        return content

    def make_panel(self, guild_id=GUILD_A, title="Panel"):
        return app.db.create_selfrole_panel(guild_id, title)

    def make_menu(
        self,
        panel,
        name="Menu",
        *,
        mode="toggle",
        display="dropdown",
        options=(),
        guild_id=GUILD_A,
    ):
        menu = app.db.create_selfrole_menu(
            guild_id, panel.panel_id, name, mode=mode, display=display
        )
        created = []
        for role, label in options:
            created.append(
                app.db.create_selfrole_option(guild_id, menu.menu_id, role.id, label)
            )
        return menu, created

    def options_by_menu(self, panel, guild_id=GUILD_A):
        menus = app.db.list_selfrole_menus(panel.panel_id, guild_id)
        return menus, {
            menu.menu_id: app.db.list_selfrole_options(menu.menu_id, guild_id)
            for menu in menus
        }


class TestPhase23RegistryAndTree(Phase23TestCase):
    def test_registry_exposes_iam_as_member_command(self):
        spec = registry.MODULE_SPECS[MODULE_ID]
        self.assertIn("/iam", spec.commands)
        self.assertNotIn("/iam", spec.admin_commands)
        self.assertEqual(spec.member_commands, ("/iam",))
        self.assertEqual(set(spec.admin_commands), set(spec.commands) - {"/iam"})
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        self.assertIn("button", spec.description.lower())

        for command in ("/iam", "/selfrole menu add", "/selfrole menu edit"):
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)

    def test_iam_tree_binding_checks_and_autocomplete(self):
        command = app.bot.tree.get_command("iam")
        self.assertIsInstance(command, app_commands.Command)
        self.assertNotIsInstance(command, app_commands.Group)
        self.assertEqual(command.qualified_name, "iam")
        self.assertTrue(command.guild_only)
        self.assertIs(command.binding, app.bot.get_cog("SelfRolesCog"))
        self.assertEqual(len(command.checks), 1)
        self.assertTrue(command.description.isascii())

        param = command.get_parameter("role")
        self.assertIsNotNone(param)
        self.assertTrue(param.required)
        self.assertTrue(param.autocomplete)
        self.assertIs(
            command._params["role"].autocomplete,
            _iam_role_autocomplete,
        )

    def test_selfrole_group_and_menu_display_choices(self):
        group = app.bot.tree.get_command("selfrole")
        self.assertEqual(
            [child.name for child in group.commands],
            ["panel", "menu", "option"],
        )
        cog = app.bot.get_cog("SelfRolesCog")
        leaves = []
        for subgroup in group.commands:
            for child in subgroup.commands:
                if isinstance(child, app_commands.Command):
                    leaves.append(child)
        self.assertEqual(len(leaves), 13)
        for command in leaves:
            self.assertEqual(len(command.qualified_name.split()), 3)
            self.assertIs(command.binding, cog)
            self.assertEqual(len(command.checks), 1)
            self.assertTrue(command.description.isascii())

        menu_group = group.get_command("menu")
        for name in ("add", "edit"):
            command = menu_group.get_command(name)
            display_param = next(
                p for p in command.parameters if p.name == "display"
            )
            self.assertFalse(display_param.required)
            self.assertEqual(
                [choice.value for choice in display_param.choices],
                ["dropdown", "buttons"],
            )

    def test_iam_module_check_blocks_when_disabled(self):
        command = app.bot.tree.get_command("iam")
        predicate = command.checks[0]

        allowed = asyncio.run(predicate(self.interaction(self.member)))
        self.assertTrue(allowed)

        disable_module(GUILD_A)
        interaction = self.interaction(self.member)
        allowed = asyncio.run(predicate(interaction))
        self.assertFalse(allowed)
        content, kwargs = interaction.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("Self Roles", content)
        self.assertIn("disabled", content)
        self.assertIn("/modules enable", content)

    def test_help_shows_iam_only_when_selfroles_enabled(self):
        all_enabled = frozenset(
            spec.id for spec in registry.implemented_modules()
        )
        with_module = "\n".join(
            (embed.description or "")
            for embed in app.modules_cog._build_help_embeds(
                self.guild, all_enabled, False
            )
        )
        self.assertIn("**Self Roles**", with_module)
        self.assertIn("/iam", with_module)
        self.assertNotIn("/selfrole", with_module)

        without_module = "\n".join(
            (embed.description or "")
            for embed in app.modules_cog._build_help_embeds(
                self.guild, all_enabled - {MODULE_ID}, False
            )
        )
        self.assertNotIn("**Self Roles**", without_module)
        self.assertNotIn("/iam", without_module)


class TestPhase23Database(Phase23TestCase):
    def test_menu_display_defaults_and_roundtrip(self):
        panel = self.make_panel()
        default_menu = app.db.create_selfrole_menu(
            GUILD_A, panel.panel_id, "Default"
        )
        self.assertEqual(default_menu.display, "dropdown")

        button_menu = app.db.create_selfrole_menu(
            GUILD_A, panel.panel_id, "Buttons", display="buttons"
        )
        self.assertEqual(button_menu.display, "buttons")
        self.assertEqual(
            app.db.get_selfrole_menu(button_menu.menu_id, GUILD_A).display,
            "buttons",
        )
        listed = app.db.list_selfrole_menus(panel.panel_id, GUILD_A)
        self.assertEqual(
            [menu.display for menu in listed],
            ["dropdown", "buttons"],
        )

    def test_menu_display_update_and_partial_preservation(self):
        panel = self.make_panel()
        menu = app.db.create_selfrole_menu(GUILD_A, panel.panel_id, "Menu")

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, display="buttons"
        )
        self.assertEqual(updated.display, "buttons")

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, placeholder="Pick a role"
        )
        self.assertEqual(updated.display, "buttons")
        self.assertEqual(updated.placeholder, "Pick a role")

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, display="dropdown"
        )
        self.assertEqual(updated.display, "dropdown")
        self.assertEqual(updated.placeholder, "Pick a role")

    def test_menu_display_validation_and_guild_isolation(self):
        panel = self.make_panel()
        with self.assertRaises(ValueError):
            app.db.create_selfrole_menu(
                GUILD_A, panel.panel_id, "Bad", display="reactions"
            )
        self.assertEqual(app.db.list_selfrole_menus(panel.panel_id, GUILD_A), [])

        menu = app.db.create_selfrole_menu(
            GUILD_A, panel.panel_id, "Menu", display="buttons"
        )
        for invalid in ("select", "BUTTONS", "", None):
            with self.assertRaises(ValueError):
                app.db.update_selfrole_menu_config(
                    GUILD_A, menu.menu_id, display=invalid
                )
        self.assertEqual(
            app.db.get_selfrole_menu(menu.menu_id, GUILD_A).display,
            "buttons",
        )

        self.assertIsNone(
            app.db.update_selfrole_menu_config(
                GUILD_B, menu.menu_id, display="dropdown"
            )
        )
        self.assertEqual(
            app.db.get_selfrole_menu(menu.menu_id, GUILD_A).display,
            "buttons",
        )
        with self.assertRaises(ValueError):
            app.db.create_selfrole_menu(
                GUILD_B, panel.panel_id, "Wrong Guild"
            )

    def test_list_guild_selfrole_options_orders_and_isolates(self):
        panel = self.make_panel()
        menu1, opts1 = self.make_menu(
            panel,
            "First",
            options=[(self.role_a, "Gaming"), (self.role_b, "Study")],
        )
        menu2, opts2 = self.make_menu(
            panel,
            "Second",
            options=[(self.role_c, "Music")],
        )
        other_panel = self.make_panel(GUILD_B, "Other")
        _, other_opts = self.make_menu(
            other_panel,
            "Other Menu",
            options=[(self.role_a, "Other Gaming")],
            guild_id=GUILD_B,
        )

        app.db.reorder_selfrole_menus(
            GUILD_A, panel.panel_id, [menu2.menu_id, menu1.menu_id]
        )
        app.db.reorder_selfrole_options(
            GUILD_A,
            menu1.menu_id,
            [opts1[1].option_id, opts1[0].option_id],
        )

        options_a = app.db.list_guild_selfrole_options(GUILD_A)
        self.assertEqual(
            [option.option_id for option in options_a],
            [
                opts2[0].option_id,
                opts1[1].option_id,
                opts1[0].option_id,
            ],
        )
        self.assertTrue(
            all(option.guild_id == GUILD_A for option in options_a)
        )

        options_b = app.db.list_guild_selfrole_options(GUILD_B)
        self.assertEqual(
            [option.option_id for option in options_b],
            [other_opts[0].option_id],
        )

    def test_legacy_db_migration_adds_display_column(self):
        scratch_dir = tempfile.mkdtemp(prefix="igentic_phase23_migrate_")
        scratch_db = os.path.join(scratch_dir, "legacy.db")
        conn = sqlite3.connect(scratch_db)
        try:
            conn.execute(
                """
                CREATE TABLE guild_selfrole_menus (
                    menu_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    panel_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    placeholder TEXT,
                    mode TEXT NOT NULL DEFAULT 'toggle'
                        CHECK (mode IN ('toggle', 'single')),
                    min_values INTEGER NOT NULL DEFAULT 0,
                    max_values INTEGER,
                    position INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO guild_selfrole_menus "
                "(menu_id, panel_id, guild_id, name, created_at, updated_at) "
                "VALUES (1, 1, ?, 'Legacy Menu', 'now', 'now')",
                (GUILD_A,),
            )
            conn.commit()
        finally:
            conn.close()

        original_path = app.db._config.DB_PATH
        try:
            app.db._config.DB_PATH = scratch_db
            app.db._init_db_sync()
            app.db._init_db_sync()

            conn = app.db.db_connect()
            try:
                info = conn.execute(
                    "PRAGMA table_info(guild_selfrole_menus)"
                ).fetchall()
            finally:
                conn.close()
            columns = {row[1]: row for row in info}
            self.assertIn("display", columns)
            self.assertIn("show_counts", columns)
            self.assertEqual(info[-1][1], "show_counts")
            self.assertIn("dropdown", str(columns["display"][4]))
            self.assertEqual(columns["show_counts"][4], "0")
            legacy_menu = app.db.get_selfrole_menu(1, GUILD_A)
            self.assertEqual(legacy_menu.display, "dropdown")
            self.assertEqual(legacy_menu.show_counts, 0)

            panel = app.db.create_selfrole_panel(GUILD_A, "Scratch Panel")
            button_menu = app.db.create_selfrole_menu(
                GUILD_A, panel.panel_id, "Buttons", display="buttons"
            )
            self.assertEqual(button_menu.display, "buttons")

            conn = app.db.db_connect()
            try:
                cursor = conn.execute(
                    "INSERT INTO guild_selfrole_menus "
                    "(panel_id, guild_id, name, created_at, updated_at) "
                    "VALUES (?, ?, 'Raw Legacy', 'now', 'now')",
                    (panel.panel_id, GUILD_A),
                )
                raw_menu_id = cursor.lastrowid
                conn.commit()
            finally:
                conn.close()
            self.assertEqual(
                app.db.get_selfrole_menu(raw_menu_id, GUILD_A).display,
                "dropdown",
            )
        finally:
            app.db._config.DB_PATH = original_path


class TestPhase23Builders(Phase23TestCase):
    def action_rows(self, view):
        container = view.children[0]
        return [
            child
            for child in container.children
            if isinstance(child, discord.ui.ActionRow)
        ]

    def test_v2_buttons_render_five_per_row_with_custom_ids(self):
        extra = [
            self.guild.add_role(
                FakeRole(230000000000003000 + index, f"Extra{index}")
            )
            for index in range(2)
        ]
        panel = self.make_panel(title="Button Panel")
        menu, created = self.make_menu(
            panel,
            "Pick Roles",
            display="buttons",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
                (self.role_d, "Art"),
                (extra[0], "Extra0"),
                (extra[1], "Extra1"),
            ],
        )
        menus, options_by_menu = self.options_by_menu(panel)

        views = _build_v2_views(panel, menus, self.guild, options_by_menu)
        self.assertEqual(len(views), 1)
        rows = self.action_rows(views[0])
        self.assertEqual([len(row.children) for row in rows], [5, 1])

        buttons = [child for row in rows for child in row.children]
        self.assertTrue(
            all(isinstance(button, discord.ui.Button) for button in buttons)
        )
        self.assertEqual(
            [button.custom_id for button in buttons],
            [
                f"sr_btn:{panel.panel_id}:{menu.menu_id}:{option.option_id}"
                for option in created
            ],
        )
        self.assertEqual(
            [button.label for button in buttons],
            ["Gaming", "Study", "Music", "Art", "Extra0", "Extra1"],
        )
        self.assertTrue(
            all(
                button.style == discord.ButtonStyle.secondary
                for button in buttons
            )
        )

    def test_v2_buttons_chunk_into_multiple_views_at_25(self):
        panel = self.make_panel(title="Big Button Panel")
        options = [
            (
                FakeRole(230000000000004000 + index, f"Role{index}"),
                f"Role{index}",
            )
            for index in range(30)
        ]
        menu, created = self.make_menu(
            panel, "Thirty Roles", display="buttons", options=options
        )
        menus, options_by_menu = self.options_by_menu(panel)

        views = _build_v2_views(panel, menus, self.guild, options_by_menu)
        self.assertEqual(len(views), 2)
        rows_by_view = [self.action_rows(view) for view in views]
        self.assertEqual([len(rows) for rows in rows_by_view], [5, 1])
        for rows in rows_by_view:
            for row in rows:
                self.assertEqual(len(row.children), 5)

        buttons = [
            child
            for rows in rows_by_view
            for row in rows
            for child in row.children
        ]
        self.assertEqual(len(buttons), 30)
        expected_ids = [
            f"sr_btn:{panel.panel_id}:{menu.menu_id}:{option.option_id}"
            for option in created
        ]
        self.assertEqual([button.custom_id for button in buttons], expected_ids)
        self.assertEqual(len(set(expected_ids)), 30)
        self.assertEqual(
            [button.label for button in buttons],
            [f"Role{index}" for index in range(30)],
        )

    def test_button_label_truncated_and_emoji_kept(self):
        panel = self.make_panel(title="Long Label")
        long_label = "x" * 100
        menu = app.db.create_selfrole_menu(
            GUILD_A, panel.panel_id, "Buttons", display="buttons"
        )
        app.db.create_selfrole_option(
            GUILD_A,
            menu.menu_id,
            ROLE_A,
            long_label,
            emoji="\U0001F3AE",
        )
        menus, options_by_menu = self.options_by_menu(panel)

        views = _build_v2_views(panel, menus, self.guild, options_by_menu)
        rows = self.action_rows(views[0])
        self.assertEqual(len(rows), 1)
        button = rows[0].children[0]
        self.assertEqual(button.label, "x" * 80)
        self.assertIsNotNone(button.emoji)

    def test_classic_view_includes_button_items(self):
        extra = [
            self.guild.add_role(
                FakeRole(230000000000003100 + index, f"Extra{index}")
            )
            for index in range(2)
        ]
        panel = self.make_panel(title="Classic Buttons")
        menu, created = self.make_menu(
            panel,
            "Pick Roles",
            display="buttons",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
                (self.role_d, "Art"),
                (extra[0], "Extra0"),
                (extra[1], "Extra1"),
            ],
        )
        menus, options_by_menu = self.options_by_menu(panel)

        messages = _build_classic_messages(
            self.bot, panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(len(messages), 1)
        embed, view = messages[0]
        overview = "\n".join(field.value for field in embed.fields)
        self.assertIn(f"<@&{ROLE_A}>", overview)
        self.assertIsInstance(view, SelfrolePanelView)
        self.assertEqual(len(view.children), 6)
        self.assertTrue(
            all(isinstance(child, discord.ui.Button) for child in view.children)
        )
        self.assertEqual(
            [child.custom_id for child in view.children],
            [
                f"sr_btn:{panel.panel_id}:{menu.menu_id}:{option.option_id}"
                for option in created
            ],
        )

    def test_mixed_dropdown_and_button_menus_preserve_order(self):
        panel = self.make_panel(title="Mixed Panel")
        buttons_menu, buttons_created = self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
                (self.role_d, "Art"),
                (
                    self.guild.add_role(
                        FakeRole(230000000000003200, "ExtraOne")
                    ),
                    "ExtraOne",
                ),
                (
                    self.guild.add_role(
                        FakeRole(230000000000003201, "ExtraTwo")
                    ),
                    "ExtraTwo",
                ),
            ],
        )
        select_menu, select_created = self.make_menu(
            panel,
            "Dropdown",
            display="dropdown",
            options=[(self.role_a, "Gaming"), (self.role_b, "Study")],
        )
        menus, options_by_menu = self.options_by_menu(panel)

        views = _build_v2_views(panel, menus, self.guild, options_by_menu)
        self.assertEqual(len(views), 1)
        rows = self.action_rows(views[0])
        self.assertEqual(len(rows), 3)
        self.assertTrue(
            all(
                isinstance(child, discord.ui.Button)
                for child in rows[0].children + rows[1].children
            )
        )
        self.assertEqual(
            [child.custom_id for child in rows[0].children + rows[1].children],
            [
                f"sr_btn:{panel.panel_id}:{buttons_menu.menu_id}:{opt.option_id}"
                for opt in buttons_created
            ],
        )
        select = rows[2].children[0]
        self.assertIsInstance(select, discord.ui.Select)
        self.assertEqual(
            select.custom_id,
            f"sr_sel:{panel.panel_id}:{select_menu.menu_id}:0",
        )
        self.assertEqual(
            [option.value for option in select.options],
            [str(opt.option_id) for opt in select_created],
        )

        messages = _build_classic_messages(
            self.bot, panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(len(messages), 1)
        _, view = messages[0]
        self.assertEqual(
            [type(child) for child in view.children],
            [discord.ui.Button] * 6 + [discord.ui.Select],
        )


    def test_classic_buttons_chunk_into_multiple_views_at_25(self):
        panel = self.make_panel(title="Classic Big")
        options = [
            (
                FakeRole(230000000000004100 + index, f"Role{index}"),
                f"Role{index}",
            )
            for index in range(30)
        ]
        menu, created = self.make_menu(
            panel, "Thirty Roles", display="buttons", options=options
        )
        menus, options_by_menu = self.options_by_menu(panel)

        messages = _build_classic_messages(
            self.bot, panel, menus, self.guild, options_by_menu
        )

        self.assertEqual(len(messages), 2)
        views = [view for _, view in messages]
        self.assertEqual([len(view.children) for view in views], [25, 5])
        self.assertEqual(
            [
                child.custom_id
                for view in views
                for child in view.children
            ],
            [
                f"sr_btn:{panel.panel_id}:{menu.menu_id}:{option.option_id}"
                for option in created
            ],
        )


class TestPhase23ButtonInteractions(Phase23TestCase):
    def make_button_panel(self, mode="toggle", options=None):
        if options is None:
            options = [(self.role_a, "Gaming"), (self.role_b, "Study")]
        panel = self.make_panel()
        menu, created = self.make_menu(
            panel,
            "Buttons",
            mode=mode,
            display="buttons",
            options=options,
        )
        return panel, menu, created

    def click_button(self, panel, menu, option, member=None):
        if member is None:
            member = make_discord_member(MEMBER_ID + 500)
        interaction = self.interaction(member)
        asyncio.run(
            self.cog.handle_selfrole_button(
                interaction,
                panel.panel_id,
                menu.menu_id,
                option.option_id,
            )
        )
        return interaction, member

    def reply_text(self, interaction):
        content, _ = self.last_message(interaction)
        return content

    def test_button_toggle_adds_then_removes_role(self):
        panel, menu, options = self.make_button_panel()
        interaction, member = self.click_button(panel, menu, options[0])

        self.assertIn(f"Added: <@&{ROLE_A}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)
        member.add_roles.assert_awaited_once_with(
            self.role_a, reason="Self-role panel"
        )
        member.remove_roles.assert_not_awaited()

        interaction, member = self.click_button(
            panel, menu, options[0], member=member
        )
        self.assertIn(f"Removed: <@&{ROLE_A}>", self.reply_text(interaction))
        self.assertNotIn(self.role_a, member.roles)
        member.remove_roles.assert_awaited_once_with(
            self.role_a, reason="Self-role panel"
        )

    def test_toggle_button_leaves_unclicked_roles_untouched(self):
        panel, menu, options = self.make_button_panel()
        member = make_discord_member(MEMBER_ID + 501, roles=[self.role_b])

        interaction, member = self.click_button(
            panel, menu, options[0], member=member
        )
        self.assertIn(f"Added: <@&{ROLE_A}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)
        self.assertIn(self.role_b, member.roles)
        member.remove_roles.assert_not_awaited()

        interaction, member = self.click_button(
            panel, menu, options[1], member=member
        )
        self.assertIn(f"Removed: <@&{ROLE_B}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)
        self.assertNotIn(self.role_b, member.roles)
        member.remove_roles.assert_awaited_once_with(
            self.role_b, reason="Self-role panel"
        )

    def test_single_button_adds_selected_and_removes_siblings(self):
        panel, menu, options = self.make_button_panel(
            mode="single",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
            ],
        )
        member = make_discord_member(
            MEMBER_ID + 502, roles=[self.role_a, self.role_c]
        )

        interaction, member = self.click_button(
            panel, menu, options[1], member=member
        )
        text = self.reply_text(interaction)
        self.assertIn(f"Added: <@&{ROLE_B}>", text)
        self.assertIn(f"Removed: <@&{ROLE_A}>, <@&{ROLE_C}>", text)
        self.assertEqual(len(member.roles), 1)
        self.assertIn(self.role_b, member.roles)
        member.remove_roles.assert_awaited_once_with(
            self.role_a, self.role_c, reason="Self-role panel"
        )

        interaction, member = self.click_button(
            panel, menu, options[1], member=member
        )
        self.assertEqual(self.reply_text(interaction), "No changes.")
        self.assertEqual(len(member.roles), 1)
        self.assertIn(self.role_b, member.roles)

    def test_on_interaction_routes_button_custom_id(self):
        panel, menu, options = self.make_button_panel()
        member = make_discord_member(MEMBER_ID + 503)
        interaction = self.interaction(member)
        interaction.type = discord.InteractionType.component
        interaction.data = {
            "custom_id": (
                f"sr_btn:{panel.panel_id}:{menu.menu_id}:"
                f"{options[0].option_id}"
            )
        }

        asyncio.run(self.cog.on_interaction(interaction))

        self.assertIn(f"Added: <@&{ROLE_A}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)

    def test_on_interaction_ignores_irrelevant_payloads(self):
        panel, menu, options = self.make_button_panel()
        valid_id = (
            f"sr_btn:{panel.panel_id}:{menu.menu_id}:{options[0].option_id}"
        )
        cases = (
            (discord.InteractionType.application_command, {"custom_id": valid_id}),
            (discord.InteractionType.component, None),
            (discord.InteractionType.component, []),
            (discord.InteractionType.component, {}),
            (discord.InteractionType.component, {"custom_id": 123}),
            (discord.InteractionType.component, {"custom_id": ""}),
            (discord.InteractionType.component, {"custom_id": "sr_btn:abc"}),
            (discord.InteractionType.component, {"custom_id": "sr_btn:1:2"}),
            (discord.InteractionType.component, {"custom_id": "sr_other:1:2:3"}),
        )

        for interaction_type, data in cases:
            with self.subTest(interaction_type=interaction_type, data=data):
                member = make_discord_member(MEMBER_ID + 504)
                interaction = self.interaction(member)
                interaction.type = interaction_type
                interaction.data = data
                asyncio.run(self.cog.on_interaction(interaction))
                self.assertEqual(interaction.messages(), [])
                self.assertEqual(member.roles, [])
                member.add_roles.assert_not_awaited()

    def test_button_rejects_unknown_and_mismatched_targets(self):
        panel, menu, options = self.make_button_panel()
        _, other_menu, other_options = self.make_button_panel()
        member = make_discord_member(MEMBER_ID + 510)
        cases = (
            (
                panel.panel_id + 99999,
                menu.menu_id,
                options[0].option_id,
                "Panel not found.",
            ),
            (
                panel.panel_id,
                other_menu.menu_id,
                other_options[0].option_id,
                "Menu not found.",
            ),
            (
                panel.panel_id,
                999999999,
                options[0].option_id,
                "Menu not found.",
            ),
            (
                panel.panel_id,
                menu.menu_id,
                999999999,
                "That role option is no longer available.",
            ),
        )
        for panel_id, menu_id, option_id, expected in cases:
            with self.subTest(expected=expected, menu_id=menu_id):
                interaction = self.interaction(member)
                asyncio.run(
                    self.cog.handle_selfrole_button(
                        interaction, panel_id, menu_id, option_id
                    )
                )
                self.assertEqual(self.reply_text(interaction), expected)

        self.assertEqual(member.add_roles.await_count, 0)
        self.assertEqual(member.remove_roles.await_count, 0)

    def test_button_rejects_cross_guild_panel_or_menu(self):
        panel_a, _, _ = self.make_button_panel()
        panel_b = self.make_panel(GUILD_B, "Panel B")
        menu_b, options_b = self.make_menu(
            panel_b,
            "Buttons B",
            display="buttons",
            options=[(self.role_a, "Gaming")],
            guild_id=GUILD_B,
        )
        member = make_discord_member(MEMBER_ID + 511)
        cases = (
            (
                panel_b.panel_id,
                menu_b.menu_id,
                options_b[0].option_id,
                "Panel not found.",
            ),
            (
                panel_a.panel_id,
                menu_b.menu_id,
                options_b[0].option_id,
                "Menu not found.",
            ),
        )
        for panel_id, menu_id, option_id, expected in cases:
            with self.subTest(expected=expected, panel_id=panel_id):
                interaction = self.interaction(member)
                asyncio.run(
                    self.cog.handle_selfrole_button(
                        interaction, panel_id, menu_id, option_id
                    )
                )
                self.assertEqual(self.reply_text(interaction), expected)

        self.assertEqual(member.add_roles.await_count, 0)
        self.assertEqual(member.remove_roles.await_count, 0)

    def test_button_rejects_disabled_module_and_non_member(self):
        panel, menu, options = self.make_button_panel()
        discord_member = make_discord_member(MEMBER_ID + 512)

        disable_module(GUILD_A)
        interaction, _ = self.click_button(
            panel, menu, options[0], member=discord_member
        )
        self.assertEqual(
            self.reply_text(interaction), "Self roles module is disabled."
        )

        enable_module(GUILD_A)
        interaction = self.interaction(self.member)
        asyncio.run(
            self.cog.handle_selfrole_button(
                interaction,
                panel.panel_id,
                menu.menu_id,
                options[0].option_id,
            )
        )
        self.assertEqual(self.reply_text(interaction), "Could not resolve member.")

        self.assertEqual(discord_member.add_roles.await_count, 0)
        self.assertEqual(discord_member.remove_roles.await_count, 0)

    def test_button_rejects_missing_bot_member_permissions_or_top_role(self):
        panel, menu, options = self.make_button_panel()
        member = make_discord_member(MEMBER_ID + 513)
        original_me = self.guild.me

        self.guild.me = None
        interaction, _ = self.click_button(
            panel, menu, options[0], member=member
        )
        self.assertEqual(
            self.reply_text(interaction), "Bot member not cached."
        )
        self.guild.me = original_me

        self.guild.me.guild_permissions.manage_roles = False
        interaction, _ = self.click_button(
            panel, menu, options[0], member=member
        )
        self.assertEqual(
            self.reply_text(interaction), "I lack **Manage Roles** permission."
        )
        self.guild.me.guild_permissions.manage_roles = True

        original_top = self.guild.me.top_role
        self.guild.me.top_role = None
        interaction, _ = self.click_button(
            panel, menu, options[0], member=member
        )
        self.assertEqual(
            self.reply_text(interaction),
            "Could not determine the bot's top role.",
        )
        self.guild.me.top_role = original_top
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()

    def test_button_module_check_failure_replies_cleanly(self):
        panel, menu, options = self.make_button_panel()
        with mock.patch.object(
            runtime, "is_module_enabled", side_effect=RuntimeError("boom")
        ):
            interaction, member = self.click_button(panel, menu, options[0])

        self.assertEqual(self.reply_text(interaction), "Module check failed.")
        member.add_roles.assert_not_awaited()

    def test_button_skips_managed_high_and_deleted_roles(self):
        panel = self.make_panel()
        ghost = FakeRole(ROLE_MISSING, "Ghost")
        menu, options = self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[
                (self.managed_role, "Managed"),
                (self.high_role, "High"),
                (ghost, "Ghost Label"),
            ],
        )
        member = make_discord_member(MEMBER_ID + 514)
        cases = (
            (options[0], f"Skipped: <@&{ROLE_MANAGED}>"),
            (options[1], f"Skipped: <@&{ROLE_HIGH}>"),
            (options[2], "Skipped: Ghost Label"),
        )

        for option, expected in cases:
            with self.subTest(expected=expected):
                interaction, _ = self.click_button(
                    panel, menu, option, member=member
                )
                self.assertEqual(self.reply_text(interaction), expected)

        self.assertEqual(member.roles, [])
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()

    def test_button_batch_failure_falls_back_per_role_and_reports_failed(self):
        panel, menu, options = self.make_button_panel(
            mode="single",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
            ],
        )
        member = make_discord_member(
            MEMBER_ID + 515, roles=[self.role_a, self.role_c]
        )
        forbidden = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )
        member.add_roles = mock.AsyncMock(return_value=None)
        member.remove_roles = mock.AsyncMock(
            side_effect=[forbidden, None, forbidden]
        )

        interaction, _ = self.click_button(
            panel, menu, options[1], member=member
        )

        self.assertEqual(
            self.reply_text(interaction).splitlines(),
            [
                f"Added: <@&{ROLE_B}>",
                f"Removed: <@&{ROLE_A}>",
                f"Failed: <@&{ROLE_C}>",
            ],
        )
        self.assertEqual(member.remove_roles.await_count, 3)
        first_call = member.remove_roles.await_args_list[0]
        self.assertEqual(
            first_call.args, (self.role_a, self.role_c)
        )
        self.assertEqual(first_call.kwargs.get("reason"), "Self-role panel")

    def test_button_unexpected_error_replies_cleanly(self):
        panel, menu, options = self.make_button_panel()
        with mock.patch.object(
            app.db, "get_selfrole_panel", side_effect=RuntimeError("boom")
        ):
            interaction, member = self.click_button(panel, menu, options[0])

        self.assertEqual(
            self.reply_text(interaction),
            "An error occurred while updating roles.",
        )
        member.add_roles.assert_not_awaited()


class TestPhase23IamCommand(Phase23TestCase):
    def setup_menu(self, mode="toggle", options=None, guild_id=GUILD_A):
        if options is None:
            options = [(self.role_a, "Gaming"), (self.role_b, "Study")]
        panel = self.make_panel(guild_id)
        menu, created = self.make_menu(
            panel, "Menu", mode=mode, options=options, guild_id=guild_id
        )
        return panel, menu, created

    def run_iam(self, member, role):
        interaction = self.interaction(member)
        self.invoke_iam(interaction, role)
        return interaction

    def test_iam_toggle_grants_and_removes_configured_role(self):
        _, _, options = self.setup_menu()
        member = make_discord_member(MEMBER_ID + 601)

        interaction = self.run_iam(member, str(options[0].option_id))
        text, kwargs = self.last_message(interaction)
        self.assertIn(f"Added: <@&{ROLE_A}>", text)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn(self.role_a, member.roles)
        member.add_roles.assert_awaited_once_with(
            self.role_a, reason="Self-role panel"
        )

        interaction = self.run_iam(member, str(options[0].option_id))
        text, _ = self.last_message(interaction)
        self.assertIn(f"Removed: <@&{ROLE_A}>", text)
        self.assertNotIn(self.role_a, member.roles)
        member.remove_roles.assert_awaited_once_with(
            self.role_a, reason="Self-role panel"
        )

    def test_iam_toggle_does_not_touch_other_roles(self):
        _, _, options = self.setup_menu()
        member = make_discord_member(MEMBER_ID + 602, roles=[self.role_b])

        interaction = self.run_iam(member, str(options[0].option_id))
        self.assertIn(f"Added: <@&{ROLE_A}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)
        self.assertIn(self.role_b, member.roles)
        member.remove_roles.assert_not_awaited()

        interaction = self.run_iam(member, str(options[1].option_id))
        self.assertIn(f"Removed: <@&{ROLE_B}>", self.reply_text(interaction))
        self.assertIn(self.role_a, member.roles)
        self.assertNotIn(self.role_b, member.roles)

    def test_iam_single_mode_switches_and_keeps_selected(self):
        _, _, options = self.setup_menu(
            mode="single",
            options=[
                (self.role_a, "Gaming"),
                (self.role_b, "Study"),
                (self.role_c, "Music"),
            ],
        )
        member = make_discord_member(MEMBER_ID + 603, roles=[self.role_a])

        interaction = self.run_iam(member, str(options[1].option_id))
        text = self.reply_text(interaction)
        self.assertIn(f"Added: <@&{ROLE_B}>", text)
        self.assertIn(f"Removed: <@&{ROLE_A}>", text)
        self.assertEqual(len(member.roles), 1)
        self.assertIn(self.role_b, member.roles)
        member.remove_roles.assert_awaited_once_with(
            self.role_a, reason="Self-role panel"
        )

        interaction = self.run_iam(member, str(options[1].option_id))
        self.assertEqual(self.reply_text(interaction), "No changes.")
        self.assertEqual(len(member.roles), 1)
        self.assertIn(self.role_b, member.roles)
        member.add_roles.assert_awaited_once()
        member.remove_roles.assert_awaited_once()

    def test_iam_rejects_arbitrary_non_numeric_cross_guild_and_unknown(self):
        _, _, options = self.setup_menu()
        _, _, other_options = self.setup_menu(guild_id=GUILD_B)
        member = make_discord_member(MEMBER_ID + 604)
        cases = (
            (
                str(ROLE_A),
                "That role is not available for self-assignment.",
            ),
            (
                "Gaming",
                "Pick a self-assignable role from the autocomplete list.",
            ),
            (
                "",
                "Pick a self-assignable role from the autocomplete list.",
            ),
            (
                str(other_options[0].option_id),
                "That role is not available for self-assignment.",
            ),
            (
                "999999999",
                "That role is not available for self-assignment.",
            ),
        )

        for role_value, expected in cases:
            with self.subTest(role_value=role_value):
                interaction = self.run_iam(member, role_value)
                self.assertEqual(self.reply_text(interaction), expected)

        self.assertEqual(member.add_roles.await_count, 0)
        self.assertEqual(member.remove_roles.await_count, 0)
        self.assertEqual(member.roles, [])

    def test_iam_returns_clean_missing_bot_permission_and_member_errors(self):
        _, menu, options = self.setup_menu()
        option_id = str(options[0].option_id)
        member = make_discord_member(MEMBER_ID + 605)

        interaction = FakeInteraction(None, member)
        self.invoke_iam(interaction, option_id)
        self.assertEqual(
            self.reply_text(interaction),
            "This command can only be used in a server.",
        )

        interaction = self.run_iam(self.member, option_id)
        self.assertEqual(self.reply_text(interaction), "Could not resolve member.")

        original_me = self.guild.me
        self.guild.me = None
        interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction), "Bot member not cached."
        )
        self.guild.me = original_me

        self.guild.me.guild_permissions.manage_roles = False
        interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction), "I lack **Manage Roles** permission."
        )
        self.guild.me.guild_permissions.manage_roles = True

        original_top = self.guild.me.top_role
        self.guild.me.top_role = None
        interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction),
            "Could not determine the bot's top role.",
        )
        self.guild.me.top_role = original_top
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()

    def test_iam_skips_managed_high_and_deleted_roles(self):
        panel = self.make_panel()
        ghost = FakeRole(ROLE_MISSING, "Ghost")
        _, options = self.make_menu(
            panel,
            "Menu",
            options=[
                (self.managed_role, "Managed"),
                (self.high_role, "High"),
                (ghost, "Ghost Label"),
            ],
        )
        member = make_discord_member(MEMBER_ID + 606)
        cases = (
            (options[0], f"Skipped: <@&{ROLE_MANAGED}>"),
            (options[1], f"Skipped: <@&{ROLE_HIGH}>"),
            (options[2], "Skipped: Ghost Label"),
        )

        for option, expected in cases:
            with self.subTest(expected=expected):
                interaction = self.run_iam(member, str(option.option_id))
                self.assertEqual(self.reply_text(interaction), expected)

        self.assertEqual(member.roles, [])
        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()

    def test_iam_db_failures_reply_cleanly(self):
        _, _, options = self.setup_menu()
        member = make_discord_member(MEMBER_ID + 607)
        option_id = str(options[0].option_id)

        with mock.patch.object(
            app.db, "get_selfrole_option", side_effect=RuntimeError("boom")
        ):
            interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction), "Failed to load that role option."
        )

        with mock.patch.object(
            app.db, "get_selfrole_menu", side_effect=RuntimeError("boom")
        ):
            interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction), "Failed to load that role option."
        )

        with mock.patch.object(app.db, "get_selfrole_menu", return_value=None):
            interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction),
            "That role is not available for self-assignment.",
        )

        with mock.patch.object(
            app.db, "list_selfrole_options", side_effect=RuntimeError("boom")
        ):
            interaction = self.run_iam(member, option_id)
        self.assertEqual(
            self.reply_text(interaction),
            "An error occurred while updating roles.",
        )

        member.add_roles.assert_not_awaited()
        member.remove_roles.assert_not_awaited()

    def test_iam_batch_failure_reports_failed_role(self):
        _, _, options = self.setup_menu()
        member = make_discord_member(MEMBER_ID + 608)
        forbidden = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )
        member.add_roles = mock.AsyncMock(side_effect=[forbidden, forbidden])

        interaction = self.run_iam(member, str(options[0].option_id))

        self.assertEqual(
            self.reply_text(interaction), f"Failed: <@&{ROLE_A}>"
        )
        self.assertEqual(member.add_roles.await_count, 2)


class TestPhase23IamAutocomplete(Phase23TestCase):
    def autocomplete(self, guild, current=""):
        interaction = FakeInteraction(guild, self.member)
        return asyncio.run(_iam_role_autocomplete(interaction, current))

    def setup_autocomplete_options(self):
        panel = self.make_panel()
        _, first = self.make_menu(
            panel,
            "First",
            options=[
                (self.role_a, "Gamer"),
                (self.role_b, "Study Club"),
                (FakeRole(ROLE_MISSING, "Ghost"), "Ghost"),
            ],
        )
        _, second = self.make_menu(
            panel,
            "Second",
            options=[
                (self.role_a, "Alt Gamer"),
                (self.role_c, "Audio"),
            ],
        )
        return first, second

    def test_autocomplete_lists_label_role_dedupes_and_skips_missing(self):
        first, second = self.setup_autocomplete_options()

        choices = self.autocomplete(self.guild, "")

        self.assertEqual(
            [(choice.name, choice.value) for choice in choices],
            [
                ("Gamer (@Gaming)", str(first[0].option_id)),
                ("Study Club (@Study)", str(first[1].option_id)),
                ("Audio (@Music)", str(second[1].option_id)),
            ],
        )
        self.assertTrue(
            all(isinstance(choice, app_commands.Choice) for choice in choices)
        )

        filtered_choices = self.autocomplete(self.guild, "GAM")
        self.assertEqual(
            [(choice.name, choice.value) for choice in filtered_choices],
            [("Gamer (@Gaming)", str(first[0].option_id))],
        )
        role_name_choices = self.autocomplete(self.guild, "  music ")
        self.assertEqual(
            [(choice.name, choice.value) for choice in role_name_choices],
            [("Audio (@Music)", str(second[1].option_id))],
        )
        duplicate_filter_choices = self.autocomplete(self.guild, "gamer")
        self.assertEqual(
            [(choice.name, choice.value) for choice in duplicate_filter_choices],
            [("Gamer (@Gaming)", str(first[0].option_id))],
        )
        self.assertEqual(self.autocomplete(self.guild, "missing"), [])

    def test_autocomplete_gates_module_and_handles_errors(self):
        self.setup_autocomplete_options()

        self.assertEqual(self.autocomplete(None, ""), [])

        disable_module(GUILD_A)
        self.assertEqual(self.autocomplete(self.guild, ""), [])
        enable_module(GUILD_A)

        guild_b = FakeGuild(GUILD_B)
        guild_b.add_role(FakeRole(ROLE_A, "Gaming"))
        panel_b = self.make_panel(GUILD_B, "Panel B")
        menu_b, options_b = self.make_menu(
            panel_b,
            "Menu B",
            options=[(FakeRole(ROLE_A, "Gaming"), "Gaming")],
            guild_id=GUILD_B,
        )
        self.assertEqual(self.autocomplete(guild_b, ""), [])
        enable_module(GUILD_B)
        choices_b = self.autocomplete(guild_b, "")
        self.assertEqual(
            [(choice.name, choice.value) for choice in choices_b],
            [("Gaming (@Gaming)", str(options_b[0].option_id))],
        )

        with mock.patch.object(
            runtime, "is_module_enabled", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(self.autocomplete(self.guild, ""), [])

        with mock.patch.object(
            app.db,
            "list_guild_selfrole_options",
            side_effect=RuntimeError("boom"),
        ):
            self.assertEqual(self.autocomplete(self.guild, ""), [])

    def test_autocomplete_caps_at_25_and_truncates_long_names(self):
        panel = self.make_panel()
        roles = [
            self.guild.add_role(
                FakeRole(230000000000005000 + index, f"Role{index:02d}")
            )
            for index in range(30)
        ]
        _, created = self.make_menu(
            panel,
            "Many Roles",
            options=[
                (role, f"Choice{index:02d}")
                for index, role in enumerate(roles)
            ],
        )

        choices = self.autocomplete(self.guild, "")
        self.assertEqual(len(choices), 25)
        self.assertEqual(
            [choice.value for choice in choices],
            [str(option.option_id) for option in created[:25]],
        )
        self.assertEqual(
            [choice.name for choice in choices[:2]],
            ["Choice00 (@Role00)", "Choice01 (@Role01)"],
        )
        self.assertTrue(all(len(choice.name) <= 100 for choice in choices))

        app.db.update_selfrole_option(
            GUILD_A, created[0].option_id, label="L" * 95
        )
        roles[0].name = "R" * 50
        long_choices = self.autocomplete(self.guild, "LLL")
        self.assertEqual(len(long_choices), 1)
        expected_name = f"{'L' * 95} (@{'R' * 50})"[:100]
        self.assertEqual(long_choices[0].name, expected_name)
        self.assertEqual(len(long_choices[0].name), 100)


class TestPhase23MenuDisplayCommands(Phase23TestCase):
    def test_menu_add_defaults_to_dropdown_and_accepts_buttons(self):
        panel = self.make_panel()

        interaction = self.invoke(
            "menu add", self.interaction(), panel.panel_id, "Default Menu"
        )
        text, kwargs = self.last_message(interaction)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("Added menu **Default Menu**", text)

        interaction = self.invoke(
            "menu add",
            self.interaction(),
            panel.panel_id,
            "Button Menu",
            display="buttons",
        )
        text, _ = self.last_message(interaction)
        self.assertIn("Added menu **Button Menu**", text)

        menus = app.db.list_selfrole_menus(panel.panel_id, GUILD_A)
        self.assertEqual(
            [(menu.name, menu.display) for menu in menus],
            [("Default Menu", "dropdown"), ("Button Menu", "buttons")],
        )

        interaction = self.invoke(
            "menu add",
            self.interaction(),
            panel.panel_id,
            "Invalid Menu",
            display="select",
        )
        self.assertEqual(
            self.reply_text(interaction),
            "display must be 'dropdown' or 'buttons'.",
        )
        self.assertEqual(
            len(app.db.list_selfrole_menus(panel.panel_id, GUILD_A)), 2
        )

    def test_menu_edit_changes_display_and_preserves_other_settings(self):
        panel = self.make_panel()
        menu = app.db.create_selfrole_menu(
            GUILD_A,
            panel.panel_id,
            "Menu",
            placeholder="Pick a role",
            mode="toggle",
        )

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, display="buttons"
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.display, "buttons")
        self.assertEqual(updated.placeholder, "Pick a role")
        self.assertEqual(updated.mode, "toggle")

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, placeholder="New"
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.display, "buttons")
        self.assertEqual(updated.placeholder, "New")

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, display="dropdown"
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.display, "dropdown")
        self.assertEqual(updated.placeholder, "New")

    def test_menu_edit_rejects_invalid_display_and_missing_menu(self):
        panel = self.make_panel()
        menu = app.db.create_selfrole_menu(GUILD_A, panel.panel_id, "Menu")

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, display="select"
        )
        self.assertEqual(
            self.reply_text(interaction),
            "display must be 'dropdown' or 'buttons'.",
        )
        self.assertEqual(
            app.db.get_selfrole_menu(menu.menu_id, GUILD_A).display,
            "dropdown",
        )

        interaction = self.invoke(
            "menu edit", self.interaction(), 999999999, display="buttons"
        )
        self.assertEqual(self.reply_text(interaction), "Menu not found.")
