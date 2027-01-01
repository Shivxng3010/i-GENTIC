"""Phase 24 offline tests for Carl-bot-style self-role polish."""

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest import mock

import discord
from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase24_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase24.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

self_roles = app.self_roles
registry = app.module_registry
runtime = app.modules_runtime

MODULE_ID = "community.reaction_roles"
GUILD_A = 240000000000000001
GUILD_B = 240000000000000002
CHANNEL_ID = 24000000000000100
ADMIN_ID = 24101
MEMBER_ID = 24102
BOT_ID = 24199
BOT_TOP_ROLE_ID = 240000000000009999
ROLE_A = 240000000000002001
ROLE_B = 240000000000002002
ROLE_C = 240000000000002003
ROLE_MANAGED = 240000000000002005
ROLE_HIGH = 240000000000002006
ROLE_MISSING = 240000000000002099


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
    def __init__(
        self,
        role_id,
        name="Role",
        managed=False,
        position=1,
        guild=None,
        members=(),
    ):
        self.id = role_id
        self.name = name
        self.managed = managed
        self.position = position
        self.guild = guild
        self.mention = f"<@&{role_id}>"
        self._members = members
        self.is_default = lambda: role_id == 0

    @property
    def members(self):
        if isinstance(self._members, BaseException):
            raise self._members
        if self._members is None:
            raise AttributeError("role members unavailable")
        return self._members

    @members.setter
    def members(self, value):
        self._members = value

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
    def __init__(self, guild_id=GUILD_A, name="Phase 24 Guild"):
        self.id = guild_id
        self.name = name
        self.roles = {}
        self.members = []
        self.channels = {}
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.owner_id = 24100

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
    def __init__(self, guilds=()):
        self.guilds = list(guilds)
        self.channels = {}
        self._guild_map = {guild.id: guild for guild in self.guilds}

    def get_guild(self, guild_id):
        return self._guild_map.get(guild_id)

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


def not_found_error():
    return discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"
    )


class FakeMessage:
    def __init__(self, message_id, *, fetch_missing=False, edit_error=None):
        self.id = message_id
        self.fetch_missing = fetch_missing
        self.edit_error = edit_error
        self.edits = []

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)
        return self


class FakeChannel:
    def __init__(self, guild, channel_id=CHANNEL_ID):
        self.guild = guild
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.messages = {}
        self.fetch_calls = []
        self.sent = []

    async def fetch_message(self, message_id):
        self.fetch_calls.append(message_id)
        message = self.messages.get(message_id)
        if message is None or message.fetch_missing:
            raise not_found_error()
        return message

    async def send(self, content=None, **kwargs):
        message = FakeMessage(len(self.sent) + 1)
        self.sent.append({"content": content, **kwargs})
        return message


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
            conn.execute(f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,))
        conn.commit()
    finally:
        conn.close()

    for cache_name in (
        "module_enabled_cache",
        "module_mode_cache",
        "guild_config_cache",
    ):
        cache = getattr(app.state, cache_name, None)
        if cache is not None:
            cache.pop(guild_id, None)


def reset_runtime():
    for guild_id in (GUILD_A, GUILD_B):
        clear_guild_rows(guild_id)


def enable_module(guild_id, module_id=MODULE_ID):
    asyncio.run(runtime.set_module_enabled(guild_id, module_id, True))
    app.state.module_enabled_cache.pop(guild_id, None)


class Phase24TestCase(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        enable_module(GUILD_A)
        self.guild = FakeGuild(GUILD_A)
        self.role_a = self.guild.add_role(FakeRole(ROLE_A, "Gaming", position=10))
        self.role_b = self.guild.add_role(FakeRole(ROLE_B, "Study", position=20))
        self.role_c = self.guild.add_role(FakeRole(ROLE_C, "Music", position=15))
        self.managed_role = self.guild.add_role(
            FakeRole(ROLE_MANAGED, "Managed", position=10, managed=True)
        )
        self.high_role = self.guild.add_role(
            FakeRole(ROLE_HIGH, "HighRole", position=200)
        )
        self.guild.me.guild_permissions.manage_roles = True
        self.guild.me.top_role = FakeRole(
            BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self.guild
        )
        self.guild.me.roles = [self.guild.me.top_role]
        self.admin = self.guild.add_member(FakeMember(ADMIN_ID, manage_guild=True))
        self.channel = FakeChannel(self.guild)
        self.guild.channels[self.channel.id] = self.channel
        self.bot = FakeBot([self.guild])
        self.cog = self_roles.SelfRolesCog(self.bot)
        self.group = self_roles.SelfRolesCog.selfrole_group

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

    def last_message(self, interaction):
        messages = interaction.messages()
        self.assertTrue(messages)
        return messages[-1]

    def reply_text(self, interaction):
        content, _ = self.last_message(interaction)
        return content

    def make_panel(self, guild_id=GUILD_A, title="Panel", **kwargs):
        return app.db.create_selfrole_panel(guild_id, title, **kwargs)

    def make_menu(
        self,
        panel,
        name="Menu",
        *,
        mode="toggle",
        display="dropdown",
        show_counts=False,
        options=(),
        guild_id=GUILD_A,
    ):
        menu = app.db.create_selfrole_menu(
            guild_id,
            panel.panel_id,
            name,
            mode=mode,
            display=display,
            show_counts=show_counts,
        )
        created = []
        for option in options:
            role, label = option[0], option[1]
            emoji = option[2] if len(option) > 2 else None
            created.append(
                app.db.create_selfrole_option(
                    guild_id, menu.menu_id, role.id, label, emoji=emoji
                )
            )
        return menu, created

    def options_by_menu(self, panel, guild_id=GUILD_A):
        menus = app.db.list_selfrole_menus(panel.panel_id, guild_id)
        return menus, {
            menu.menu_id: app.db.list_selfrole_options(menu.menu_id, guild_id)
            for menu in menus
        }

    def action_rows(self, view):
        container = view.children[0]
        return [
            child
            for child in container.children
            if isinstance(child, discord.ui.ActionRow)
        ]

    def text_contents(self, view):
        container = view.children[0]
        return [
            child.content
            for child in container.children
            if isinstance(child, discord.ui.TextDisplay)
        ]

    def post_panel(
        self,
        panel,
        message_ids=(101,),
        *,
        render_mode="v2",
        messages=None,
    ):
        app.db.set_selfrole_panel_message_ids(
            panel.guild_id,
            panel.panel_id,
            list(message_ids),
            render_mode,
            self.channel.id,
        )
        if messages is None:
            messages = {
                msg_id: FakeMessage(msg_id) for msg_id in message_ids
            }
        self.channel.messages = messages
        return messages


class TestPhase24RegistryAndCommands(Phase24TestCase):
    def test_registry_descriptions_mention_counts(self):
        spec = registry.MODULE_SPECS[MODULE_ID]
        self.assertEqual(spec.description, spec.description.strip())
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        self.assertIn("count", spec.description.lower())
        self.assertIn("button", spec.description.lower())
        for command in ("/selfrole menu add", "/selfrole menu edit"):
            description = spec.description_for(command)
            self.assertTrue(description)
            self.assertTrue(description.isascii(), command)
        self.assertIn("count", spec.description_for("/selfrole menu edit").lower())

    def test_menu_add_show_counts_defaults_false_and_accepts_true(self):
        panel = self.make_panel()
        interaction = self.invoke(
            "menu add", self.interaction(), panel.panel_id, "Default Menu"
        )
        self.assertIn("Added menu **Default Menu**", self.reply_text(interaction))

        interaction = self.invoke(
            "menu add",
            self.interaction(),
            panel.panel_id,
            "Counted Menu",
            display="buttons",
            show_counts=True,
        )
        self.assertIn("Added menu **Counted Menu**", self.reply_text(interaction))

        menus = app.db.list_selfrole_menus(panel.panel_id, GUILD_A)
        self.assertEqual(
            [(menu.name, menu.display, menu.show_counts) for menu in menus],
            [
                ("Default Menu", "dropdown", 0),
                ("Counted Menu", "buttons", 1),
            ],
        )

    def test_menu_edit_show_counts_unset_true_false_and_missing(self):
        panel = self.make_panel()
        menu = app.db.create_selfrole_menu(
            GUILD_A,
            panel.panel_id,
            "Menu",
            placeholder="Pick a role",
            display="buttons",
        )
        self.assertEqual(menu.show_counts, 0)

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, placeholder="New"
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.placeholder, "New")
        self.assertEqual(updated.display, "buttons")
        self.assertEqual(updated.show_counts, 0)

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, show_counts=True
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.show_counts, 1)
        self.assertEqual(updated.display, "buttons")
        self.assertEqual(updated.placeholder, "New")

        interaction = self.invoke(
            "menu edit", self.interaction(), menu.menu_id, show_counts=False
        )
        self.assertIn("Updated menu **Menu**", self.reply_text(interaction))
        updated = app.db.get_selfrole_menu(menu.menu_id, GUILD_A)
        self.assertEqual(updated.show_counts, 0)
        self.assertEqual(updated.display, "buttons")

        interaction = self.invoke(
            "menu edit",
            self.interaction(),
            999999999,
            show_counts=True,
        )
        self.assertEqual(self.reply_text(interaction), "Menu not found.")

    def test_menu_commands_are_ascii_and_show_counts_parameter_optional(self):
        group = app.bot.tree.get_command("selfrole")
        for leaf_name in ("menu add", "menu edit"):
            parent, child = leaf_name.split()
            command = group.get_command(parent).get_command(child)
            self.assertIsInstance(command, app_commands.Command)
            self.assertTrue(command.description.isascii())
            params = {param.name: param for param in command.parameters}
            self.assertIn("show_counts", params)
            self.assertTrue(params["show_counts"].required is False)


class TestPhase24Database(Phase24TestCase):
    def test_schema_show_counts_column_is_last_with_zero_default(self):
        conn = app.db.db_connect()
        try:
            info = conn.execute(
                "PRAGMA table_info(guild_selfrole_menus)"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(info[-1][1], "show_counts")
        self.assertEqual(info[-1][4], "0")
        self.assertEqual(
            [row[1] for row in info[-2:]],
            ["display", "show_counts"],
        )

    def test_show_counts_create_update_partial_and_validation(self):
        panel = self.make_panel()
        menu = app.db.create_selfrole_menu(GUILD_A, panel.panel_id, "Menu")
        self.assertEqual(menu.show_counts, 0)

        counted = app.db.create_selfrole_menu(
            GUILD_A, panel.panel_id, "Counted", show_counts=True
        )
        self.assertEqual(counted.show_counts, 1)
        self.assertEqual(
            app.db.get_selfrole_menu(counted.menu_id, GUILD_A).show_counts, 1
        )

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, show_counts=True
        )
        self.assertEqual(updated.show_counts, 1)

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, placeholder="Pick"
        )
        self.assertEqual(updated.show_counts, 1)
        self.assertEqual(updated.placeholder, "Pick")

        updated = app.db.update_selfrole_menu_config(
            GUILD_A, menu.menu_id, show_counts=False
        )
        self.assertEqual(updated.show_counts, 0)
        self.assertEqual(updated.placeholder, "Pick")

        for invalid in ("yes", None, 2, -1):
            with self.assertRaises(ValueError):
                app.db.create_selfrole_menu(
                    GUILD_A, panel.panel_id, "Bad", show_counts=invalid
                )
            with self.assertRaises(ValueError):
                app.db.update_selfrole_menu_config(
                    GUILD_A, menu.menu_id, show_counts=invalid
                )
        self.assertEqual(
            app.db.get_selfrole_menu(menu.menu_id, GUILD_A).show_counts, 0
        )

        self.assertIsNone(
            app.db.update_selfrole_menu_config(
                GUILD_B, menu.menu_id, show_counts=True
            )
        )
        self.assertEqual(
            app.db.get_selfrole_menu(menu.menu_id, GUILD_A).show_counts, 0
        )

    def test_legacy_display_db_migration_adds_show_counts_idempotently(self):
        scratch_dir = tempfile.mkdtemp(prefix="igentic_phase24_migrate_")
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
                    updated_at TEXT NOT NULL,
                    display TEXT NOT NULL DEFAULT 'dropdown'
                )
                """
            )
            conn.execute(
                "INSERT INTO guild_selfrole_menus "
                "(menu_id, panel_id, guild_id, name, display, created_at, updated_at) "
                "VALUES (1, 1, ?, 'Legacy Counts Menu', 'buttons', 'now', 'now')",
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
            self.assertEqual(info[-1][1], "show_counts")
            self.assertEqual(info[-1][4], "0")
            legacy = app.db.get_selfrole_menu(1, GUILD_A)
            self.assertEqual(legacy.display, "buttons")
            self.assertEqual(legacy.show_counts, 0)

            panel = app.db.create_selfrole_panel(GUILD_A, "Scratch Panel")
            counted = app.db.create_selfrole_menu(
                GUILD_A,
                panel.panel_id,
                "Counted",
                display="buttons",
                show_counts=True,
            )
            self.assertEqual(counted.show_counts, 1)
            self.assertEqual(counted.display, "buttons")
        finally:
            app.db._config.DB_PATH = original_path


class TestPhase24RenderingAndCopy(Phase24TestCase):
    def test_per_menu_sections_include_headings_emojis_and_roles(self):
        panel = self.make_panel(title="Roles")
        self.make_menu(
            panel,
            "Gaming",
            options=[(self.role_a, "Gaming", "\U0001F3AE")],
        )
        self.make_menu(
            panel,
            "Study",
            display="buttons",
            options=[(self.role_b, "Study", "\U0001F4DA")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        overview = self_roles._format_panel_overview(
            panel, menus, self.guild, options_by_menu
        )
        self.assertIn("### Gaming", overview)
        self.assertIn("### Study", overview)
        self.assertIn(f"\U0001F3AE <@&{ROLE_A}>", overview)
        self.assertIn(f"\U0001F4DA <@&{ROLE_B}>", overview)
        self.assertNotIn("(0)", overview)

        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        texts = "\n".join(self.text_contents(views[0]))
        self.assertIn("### Gaming", texts)
        self.assertIn("### Study", texts)

    def test_show_counts_is_opt_in_per_menu_and_pairs_button_labels(self):
        self.role_a.members = [FakeMember(1), FakeMember(2)]
        self.role_b.members = [FakeMember(3)]
        panel = self.make_panel(title="Counted")
        self.make_menu(
            panel,
            "Counted Buttons",
            display="buttons",
            show_counts=True,
            options=[
                (self.role_a, "Gaming", "\U0001F3AE"),
                (self.role_b, "Study", "\U0001F4DA"),
            ],
        )
        self.make_menu(
            panel,
            "Normal Buttons",
            display="buttons",
            show_counts=False,
            options=[(self.role_c, "Music")],
        )
        menus, options_by_menu = self.options_by_menu(panel)

        overview = self_roles._format_panel_overview(
            panel, menus, self.guild, options_by_menu
        )
        self.assertIn(f"\U0001F3AE <@&{ROLE_A}> (2)", overview)
        self.assertIn(f"\U0001F4DA <@&{ROLE_B}> (1)", overview)
        self.assertNotIn(f"<@&{ROLE_C}> (", overview)

        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        buttons = [
            child
            for row in self.action_rows(views[0])
            for child in row.children
            if isinstance(child, discord.ui.Button)
        ]
        labels = {button.custom_id.rsplit(":", 1)[-1]: button.label for button in buttons}
        options = options_by_menu[menus[0].menu_id]
        self.assertEqual(labels[str(options[0].option_id)], "2")
        self.assertEqual(labels[str(options[1].option_id)], "1")
        normal_option = options_by_menu[menus[1].menu_id][0]
        self.assertEqual(labels[str(normal_option.option_id)], "Music")
        first_button = buttons[0]
        self.assertIsNotNone(first_button.emoji)

    def test_button_labels_use_label_and_count_without_role_list(self):
        self.role_a.members = [FakeMember(1), FakeMember(2)]
        panel = self.make_panel(title="No Overview", show_overview=False)
        self.make_menu(
            panel,
            "Gaming",
            display="buttons",
            show_counts=True,
            options=[(self.role_a, "Gaming", "\U0001F3AE")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        self.assertIsNone(
            self_roles._format_panel_overview(
                panel, menus, self.guild, options_by_menu
            )
        )
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        buttons = [
            child
            for row in self.action_rows(views[0])
            for child in row.children
        ]
        self.assertEqual([button.label for button in buttons], ["Gaming (2)"])

    def test_long_button_label_keeps_count_suffix(self):
        self.role_a.members = [FakeMember(1), FakeMember(2), FakeMember(3)]
        panel = self.make_panel(title="Long", show_overview=False)
        self.make_menu(
            panel,
            "Long",
            display="buttons",
            show_counts=True,
            options=[(self.role_a, "x" * 100)],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        button = self.action_rows(views[0])[0].children[0]
        self.assertEqual(len(button.label), 80)
        self.assertTrue(button.label.endswith(" (3)"))

    def test_dropdown_select_labels_include_counts_when_enabled(self):
        self.role_a.members = [FakeMember(1), FakeMember(2)]
        panel = self.make_panel(title="Dropdown Counts")
        self.make_menu(
            panel,
            "Dropdown",
            show_counts=True,
            options=[(self.role_a, "Gaming")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        select = self.action_rows(views[0])[0].children[0]
        self.assertIsInstance(select, discord.ui.Select)
        self.assertEqual([option.label for option in select.options], ["Gaming (2)"])

    def test_role_member_count_handles_unavailable_and_broken_members(self):
        self.role_a.members = AttributeError("uncached")
        member1 = FakeMember(1, roles=[self.role_a])
        member2 = FakeMember(2, roles=[self.role_a])
        self.guild.members.extend([member1, member2])
        self.assertEqual(
            self_roles._role_member_count(self.guild, ROLE_A), 2
        )

        self.role_b.members = RuntimeError("cache unavailable")
        self.assertEqual(
            self_roles._role_member_count(self.guild, ROLE_B), 0
        )
        self.assertEqual(
            self_roles._role_member_count(None, ROLE_C), 0
        )
        self.assertEqual(
            self_roles._role_member_count(self.guild, ROLE_MISSING), 0
        )

    def test_dynamic_default_copy_varies_by_displays_and_modes(self):
        dropdown_toggle = SimpleNamespace(
            menu_id=1, display="dropdown", mode="toggle"
        )
        buttons_toggle = SimpleNamespace(
            menu_id=2, display="buttons", mode="toggle"
        )
        single = SimpleNamespace(menu_id=3, display="buttons", mode="single")

        self.assertEqual(
            self_roles._default_panel_description([dropdown_toggle]),
            "Pick your roles from the dropdowns below.",
        )
        self.assertEqual(
            self_roles._default_panel_footer([dropdown_toggle]),
            "Select a dropdown option again to remove it.",
        )
        self.assertNotIn(
            "dropdown", self_roles._default_panel_description([buttons_toggle]).lower()
        )
        self.assertEqual(
            self_roles._default_panel_description([buttons_toggle]),
            "Pick your roles from the buttons below.",
        )
        self.assertEqual(
            self_roles._default_panel_footer([buttons_toggle]),
            "Click a role button again to remove it.",
        )
        self.assertEqual(
            self_roles._default_panel_description([dropdown_toggle, buttons_toggle]),
            "Pick your roles from the dropdowns and buttons below.",
        )
        mixed_footer = self_roles._default_panel_footer(
            [dropdown_toggle, buttons_toggle]
        )
        self.assertIn("dropdown option again", mixed_footer)
        self.assertIn("role button again", mixed_footer)
        self.assertEqual(
            self_roles._default_panel_footer([single]),
            "Single-select menus replace your previous choice.",
        )
        self.assertEqual(
            self_roles._default_panel_description([]),
            "No role options are configured yet.",
        )
        self.assertIsNone(self_roles._default_panel_footer([]))

    def test_custom_copy_is_preserved_and_db_is_never_overwritten(self):
        panel = self.make_panel(
            title="Custom",
            description="Use the custom description.",
            footer_text="Custom footer",
        )
        self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[(self.role_a, "Gaming")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        embed = self_roles._build_classic_embed(
            panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(embed.description, "Use the custom description.")
        self.assertEqual(embed.footer.text, "Custom footer")
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        joined = "\n".join(self.text_contents(views[0]))
        self.assertIn("Use the custom description.", joined)
        self.assertIn("Custom footer", joined)
        self.assertNotIn("Pick your roles", joined)

        stored = app.db.get_selfrole_panel(panel.panel_id, GUILD_A)
        self.assertEqual(stored.description, "Use the custom description.")
        self.assertEqual(stored.footer_text, "Custom footer")

    def test_empty_description_and_footer_use_dynamic_copy_without_db_write(self):
        panel = self.make_panel(title="Default Copy")
        self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[(self.role_a, "Gaming")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        embed = self_roles._build_classic_embed(
            panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(
            embed.description, "Pick your roles from the buttons below."
        )
        self.assertEqual(
            embed.footer.text, "Click a role button again to remove it."
        )
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        joined = "\n".join(self.text_contents(views[0]))
        self.assertIn("Pick your roles from the buttons below.", joined)
        self.assertIn("Click a role button again to remove it.", joined)
        stored = app.db.get_selfrole_panel(panel.panel_id, GUILD_A)
        self.assertIsNone(stored.description)
        self.assertIsNone(stored.footer_text)

    def test_classic_embed_and_view_reflect_counts_and_dynamic_copy(self):
        self.role_a.members = [FakeMember(1), FakeMember(2)]
        panel = self.make_panel(title="Classic")
        self.make_menu(
            panel,
            "Gaming",
            display="buttons",
            show_counts=True,
            options=[(self.role_a, "Gaming", "\U0001F3AE")],
        )
        menus, options_by_menu = self.options_by_menu(panel)
        embed = self_roles._build_classic_embed(
            panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(
            embed.description, "Pick your roles from the buttons below."
        )
        self.assertEqual(
            embed.footer.text, "Click a role button again to remove it."
        )
        field_text = "\n".join(field.value for field in embed.fields)
        self.assertIn("### Gaming", field_text)
        self.assertIn(f"\U0001F3AE <@&{ROLE_A}> (2)", field_text)

        messages = self_roles._build_classic_messages(
            self.bot, panel, menus, self.guild, options_by_menu
        )
        self.assertEqual(len(messages), 1)
        _, view = messages[0]
        button = view.children[0]
        self.assertEqual(button.label, "2")
        self.assertIsNotNone(button.emoji)

    def test_v2_component_budget_and_action_rows_enforced_across_messages(self):
        panel = self.make_panel(title="Budget")
        many_roles = []
        for index in range(25):
            role = self.guild.add_role(
                FakeRole(240000000000005000 + index, f"Role{index}")
            )
            many_roles.append(role)
        self.make_menu(
            panel,
            "Huge Buttons",
            display="buttons",
            options=[(role, role.name) for role in many_roles],
        )
        for index in range(5):
            self.make_menu(
                panel,
                f"Extra{index}",
                display="buttons" if index % 2 else "dropdown",
                options=[(self.role_a, f"Option{index}")],
            )
        menus, options_by_menu = self.options_by_menu(panel)
        views = self_roles._build_v2_views(
            panel, menus, self.guild, options_by_menu
        )
        self.assertGreaterEqual(len(views), 2)
        expected_ids = [
            f"sr_btn:{panel.panel_id}:{menus[0].menu_id}:{option.option_id}"
            for option in options_by_menu[menus[0].menu_id]
        ]
        seen_ids = []
        select_count = 0
        for index, view in enumerate(views):
            self.assertLessEqual(
                self_roles._v2_view_component_count(view),
                self_roles._MAX_V2_COMPONENTS,
            )
            rows = self.action_rows(view)
            self.assertLessEqual(len(rows), self_roles._MAX_ACTION_ROWS)
            for row in rows:
                self.assertLessEqual(len(row.children), 5)
            for row in rows:
                for child in row.children:
                    if isinstance(child, discord.ui.Button):
                        seen_ids.append(child.custom_id)
                    elif isinstance(child, discord.ui.Select):
                        select_count += 1
            footer_texts = [
                text for text in self.text_contents(view) if text.startswith("-#")
            ]
            if index < len(views) - 1:
                self.assertEqual(footer_texts, [])
            else:
                self.assertEqual(len(footer_texts), 1)
        self.assertEqual(seen_ids[: len(expected_ids)], expected_ids)
        self.assertEqual(len(seen_ids), 25 + 2)
        self.assertEqual(select_count, 3)
        all_text = "\n".join(
            text for view in views for text in self.text_contents(view)
        )
        for index in range(5):
            self.assertIn(f"### Extra{index}", all_text)


class TestPhase24RefreshAndDebounce(Phase24TestCase):
    def test_refresh_reuses_multi_message_ids_and_skips_not_found(self):
        panel = self.make_panel(title="Multi Message")
        roles = [
            self.guild.add_role(FakeRole(240000000000006000 + index, f"R{index}"))
            for index in range(30)
        ]
        self.make_menu(
            panel,
            "Big",
            display="buttons",
            options=[(role, role.name) for role in roles],
        )
        messages = self.post_panel(
            panel,
            message_ids=(301, 302),
            messages={
                301: FakeMessage(301),
                302: FakeMessage(302, fetch_missing=True),
            },
        )
        edited = asyncio.run(
            self.cog._refresh_persisted_panel(GUILD_A, panel.panel_id)
        )
        self.assertEqual(edited, 1)
        self.assertEqual(self.channel.fetch_calls, [301, 302])
        self.assertEqual(len(messages[301].edits), 1)
        self.assertIn("view", messages[301].edits[0])
        self.assertEqual(messages[302].edits, [])

        messages[302].fetch_missing = False
        edited = asyncio.run(
            self.cog._refresh_persisted_panel(GUILD_A, panel.panel_id)
        )
        self.assertEqual(edited, 2)
        self.assertEqual(len(messages[301].edits), 2)
        self.assertEqual(len(messages[302].edits), 1)
        self.assertIsInstance(
            messages[301].edits[0]["view"], discord.ui.LayoutView
        )
        self.assertIsInstance(
            messages[302].edits[0]["view"], discord.ui.LayoutView
        )

    def test_refresh_handles_not_found_on_edit_and_classic_payload(self):
        panel = self.make_panel(title="Classic Refresh")
        self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[(self.role_a, "Gaming")],
        )
        messages = self.post_panel(
            panel,
            message_ids=(401, 402),
            render_mode="classic",
            messages={
                401: FakeMessage(401),
                402: FakeMessage(402, edit_error=not_found_error()),
            },
        )
        edited = asyncio.run(
            self.cog._refresh_persisted_panel(GUILD_A, panel.panel_id)
        )
        self.assertEqual(edited, 1)
        self.assertIn("embed", messages[401].edits[0])
        self.assertIn("view", messages[401].edits[0])
        self.assertEqual(
            messages[401].edits[0]["embed"].description,
            "Pick your roles from the buttons below.",
        )
        self.assertEqual(messages[402].edits, [])

    def test_refresh_noop_for_unposted_and_deleted_panel(self):
        panel = self.make_panel(title="Unposted")
        self.assertEqual(
            asyncio.run(
                self.cog._refresh_persisted_panel(GUILD_A, panel.panel_id)
            ),
            0,
        )
        self.assertEqual(
            asyncio.run(self.cog._refresh_persisted_panel(GUILD_A, 999999)),
            0,
        )

    def test_debounced_refresh_coalesces_per_panel(self):
        async def scenario():
            self.cog._refresh_persisted_panel = mock.AsyncMock(return_value=1)
            first = self.cog.schedule_panel_refresh(GUILD_A, 111, delay=0.02)
            second = self.cog.schedule_panel_refresh(GUILD_A, 111, delay=0.02)
            third = self.cog.schedule_panel_refresh(GUILD_A, 111, delay=0.02)
            other = self.cog.schedule_panel_refresh(GUILD_A, 222, delay=0.02)
            self.assertIs(first, second)
            self.assertIs(second, third)
            self.assertIsNot(first, other)
            await asyncio.gather(first, other)

            calls = Counter(
                (call.args[0], call.args[1])
                for call in self.cog._refresh_persisted_panel.await_args_list
            )
            self.assertEqual(calls[(GUILD_A, 111)], 1)
            self.assertEqual(calls[(GUILD_A, 222)], 1)
            self.assertNotIn((GUILD_A, 111), self.cog._panel_refresh_tasks)
            self.assertNotIn((GUILD_A, 222), self.cog._panel_refresh_tasks)

        asyncio.run(scenario())

    def test_debounced_refresh_runs_again_when_change_arrives_during_refresh(self):
        async def scenario():
            started = asyncio.Event()
            release = asyncio.Event()
            calls = []

            async def slow_refresh(guild_id, panel_id):
                calls.append((guild_id, panel_id))
                if len(calls) == 1:
                    started.set()
                    await release.wait()
                return 1

            self.cog._refresh_persisted_panel = slow_refresh
            task = self.cog.schedule_panel_refresh(GUILD_A, 333, delay=0.01)
            await started.wait()
            self.cog.schedule_panel_refresh(GUILD_A, 333, delay=0.01)
            release.set()
            await task
            self.assertEqual(calls, [(GUILD_A, 333), (GUILD_A, 333)])

        asyncio.run(scenario())

    def test_button_select_and_iam_schedule_refresh_after_role_changes(self):
        panel = self.make_panel(title="Posted")
        buttons_menu, button_options = self.make_menu(
            panel,
            "Buttons",
            display="buttons",
            options=[(self.role_a, "Gaming"), (self.role_b, "Study")],
        )
        select_menu, select_options = self.make_menu(
            panel,
            "Dropdown",
            options=[(self.role_c, "Music")],
        )
        self.post_panel(panel, message_ids=(501,))
        self.cog.schedule_panel_refresh = mock.MagicMock(return_value=None)

        member = make_discord_member(MEMBER_ID + 1)
        interaction = self.interaction(member)
        asyncio.run(
            self.cog.handle_selfrole_button(
                interaction,
                panel.panel_id,
                buttons_menu.menu_id,
                button_options[0].option_id,
            )
        )
        self.cog.schedule_panel_refresh.assert_called_with(
            GUILD_A, panel.panel_id
        )

        self.cog.schedule_panel_refresh.reset_mock()
        member2 = make_discord_member(MEMBER_ID + 2)
        interaction2 = self.interaction(member2)
        interaction2.data = {"values": [str(select_options[0].option_id)]}
        asyncio.run(
            self.cog.handle_selfrole_select(
                interaction2,
                panel.panel_id,
                select_menu.menu_id,
                0,
            )
        )
        self.cog.schedule_panel_refresh.assert_called_with(
            GUILD_A, panel.panel_id
        )

        self.cog.schedule_panel_refresh.reset_mock()
        member3 = make_discord_member(MEMBER_ID + 3)
        interaction3 = self.interaction(member3)
        command = app.bot.tree.get_command("iam")
        asyncio.run(
            command.callback(
                self.cog,
                interaction3,
                str(button_options[1].option_id),
            )
        )
        self.cog.schedule_panel_refresh.assert_called_with(
            GUILD_A, panel.panel_id
        )

    def test_no_refresh_when_role_diff_makes_no_changes_or_panel_unposted(self):
        panel = self.make_panel(title="Single")
        menu, options = self.make_menu(
            panel,
            "Single",
            mode="single",
            display="buttons",
            options=[(self.role_a, "Gaming")],
        )
        member = make_discord_member(MEMBER_ID + 10, roles=[self.role_a])
        interaction = self.interaction(member)
        self.cog.schedule_panel_refresh = mock.MagicMock(return_value=None)
        asyncio.run(
            self.cog.handle_selfrole_button(
                interaction, panel.panel_id, menu.menu_id, options[0].option_id
            )
        )
        self.cog.schedule_panel_refresh.assert_not_called()

        # Unposted panels never schedule background edits.
        del self.cog.schedule_panel_refresh
        member2 = make_discord_member(MEMBER_ID + 11)
        interaction2 = self.interaction(member2)
        asyncio.run(
            self.cog.handle_selfrole_button(
                interaction2, panel.panel_id, menu.menu_id, options[0].option_id
            )
        )
        self.assertEqual(self.cog._panel_refresh_tasks, {})

    def test_periodic_refresh_only_touches_count_enabled_posted_panels(self):
        counted_panel = self.make_panel(title="Counted")
        self.make_menu(
            counted_panel,
            "Buttons",
            display="buttons",
            show_counts=True,
            options=[(self.role_a, "Gaming")],
        )
        self.post_panel(
            counted_panel,
            message_ids=(601,),
            messages={601: FakeMessage(601)},
        )

        plain_panel = self.make_panel(title="Plain")
        self.make_menu(
            plain_panel,
            "Buttons",
            display="buttons",
            show_counts=False,
            options=[(self.role_b, "Study")],
        )
        app.db.set_selfrole_panel_message_ids(
            GUILD_A, plain_panel.panel_id, [602], "v2", self.channel.id
        )
        self.channel.messages[602] = FakeMessage(602)

        unposted_panel = self.make_panel(title="Unposted Counted")
        self.make_menu(
            unposted_panel,
            "Buttons",
            display="buttons",
            show_counts=True,
            options=[(self.role_c, "Music")],
        )

        refreshed = asyncio.run(self.cog.refresh_count_enabled_panels())
        self.assertEqual(refreshed, 1)
        self.assertEqual(self.channel.fetch_calls, [601])
        self.assertEqual(len(self.channel.messages[601].edits), 1)
        self.assertEqual(self.channel.messages[602].edits, [])

    def test_on_ready_starts_loop_and_cog_unload_cancels_loop_and_debounce(self):
        async def scenario():
            await self.cog.on_ready()
            self.assertTrue(self.cog.count_refresh_loop.is_running())
            task = self.cog.schedule_panel_refresh(GUILD_A, 777, delay=10)
            self.assertIsNotNone(task)
            self.assertFalse(task.done())

            await self.cog.cog_unload()
            await asyncio.sleep(0)
            self.assertTrue(task.cancelled())
            self.assertEqual(self.cog._panel_refresh_tasks, {})
            self.assertEqual(self.cog._panel_refresh_generation, {})
            self.assertFalse(self.cog.count_refresh_loop.is_running())
            self.assertIsNone(
                self.cog.schedule_panel_refresh(GUILD_A, 777, delay=0.01)
            )

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
