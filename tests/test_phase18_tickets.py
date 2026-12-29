"""Phase 18 offline tests for the community.tickets module (Step 1)."""

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

import discord
from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase18_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase18.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry

GUILD_A = 180000000000000001
GUILD_B = 180000000000000002
CATEGORY_ID = 180000000000005001
PANEL_CHANNEL_ID = 180000000000005002
LOG_CHANNEL_ID = 180000000000005003
SUPPORT_ROLE_ID = 18101
ACTOR_ID = 18201
OPENER_ID = 18202
SUPPORT_ID = 18203
STAFF_ID = 18204
OUTSIDER_ID = 18205
BOT_ID = 18299


class FakePermissions:
    def __init__(self, **values):
        for name in (
            "administrator",
            "manage_guild",
            "manage_channels",
            "view_channel",
            "send_messages",
            "embed_links",
            "read_message_history",
            "attach_files",
        ):
            setattr(self, name, bool(values.get(name, False)))


class FakeRole:
    def __init__(self, role_id, name="Support", position=1):
        self.id = role_id
        self.name = name
        self.position = position
        self.mention = f"<@&{role_id}>"


class FakeMember:
    def __init__(
        self,
        user_id,
        guild=None,
        *,
        bot=False,
        permissions=None,
        roles=None,
    ):
        self.id = user_id
        self.guild = guild
        self.bot = bot
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.guild_permissions = permissions or FakePermissions()
        self.roles = list(roles or [])
        self.top_role = (
            self.roles[-1] if self.roles else SimpleNamespace(id=0, position=0)
        )

    def get_role(self, role_id):
        for role in self.roles:
            if getattr(role, "id", None) == role_id:
                return role

        return None


class FakeMessage:
    def __init__(self, message_id, jump_url, *, embed=None):
        self.id = message_id
        self.jump_url = jump_url
        self.embeds = [embed] if embed is not None else []
        self.edits = []
        self.edit_error = None

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error

        self.edits.append(kwargs)

        if "embed" in kwargs:
            embed = kwargs["embed"]
            self.embeds = [embed] if embed is not None else []

        return self


class FakeChannel:
    def __init__(
        self,
        guild,
        channel_id,
        name="channel",
        *,
        permissions=None,
        category=None,
    ):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.mention = f"<#{channel_id}>"
        self.jump_url = (
            f"https://discord.com/channels/{guild.id}/{channel_id}"
        )
        self.category = category
        self.permissions = permissions or FakePermissions(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
            attach_files=True,
        )
        self.sent = []
        self.send_error = None
        self.set_permissions_calls = []
        self.set_permissions_error = None
        self.delete_calls = []
        self.delete_error = None
        self.deleted = False
        self.edit_calls = []
        self.edit_error = None

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        message_id = self.guild.next_message_id()
        message = FakeMessage(
            message_id,
            f"https://discord.com/channels/{self.guild.id}/{self.id}/{message_id}",
            embed=kwargs.get("embed"),
        )
        self.sent.append(
            {"content": content, "kwargs": kwargs, "message": message}
        )
        return message

    async def edit(self, *, name=None, reason=None, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error

        call = {"name": name, "reason": reason}
        call.update(kwargs)
        self.edit_calls.append(call)

        if name is not None:
            self.name = name

        return self

    async def set_permissions(self, target, *, reason=None, **permissions):
        if self.set_permissions_error is not None:
            raise self.set_permissions_error

        self.set_permissions_calls.append(
            {"target": target, "permissions": permissions, "reason": reason}
        )

    async def delete(self, reason=None):
        if self.delete_error is not None:
            raise self.delete_error

        self.delete_calls.append(reason)
        self.deleted = True
        self.guild.events.append(("channel.delete", self.id))


class FakeCategory(FakeChannel):
    def __init__(self, guild, channel_id=CATEGORY_ID, permissions=None):
        super().__init__(
            guild,
            channel_id,
            "Tickets",
            permissions=permissions
            or FakePermissions(
                view_channel=True,
                manage_channels=True,
                send_messages=True,
                embed_links=True,
                read_message_history=True,
            ),
        )
        self.created_channels = []
        self.create_error = None

    async def create_text_channel(self, name, overwrites=None, reason=None):
        if self.create_error is not None:
            raise self.create_error

        channel = FakeChannel(self.guild, self.guild.next_channel_id(), name)
        channel.category = self
        self.created_channels.append(
            {
                "name": name,
                "overwrites": overwrites or {},
                "reason": reason,
                "channel": channel,
            }
        )
        self.guild.add_channel(channel)
        return channel


class FakeGuild:
    def __init__(self, guild_id=GUILD_A):
        self.id = guild_id
        self.name = f"Phase 18 Guild {guild_id}"
        self.owner_id = ACTOR_ID
        self.channels = {}
        self.roles = {}
        self.members = {}
        self.events = []
        self._next_channel_id = 180000000000010000
        self._next_message_id = 180000000000020000
        self.default_role = FakeRole(guild_id, "@everyone", position=0)
        self.roles[guild_id] = self.default_role
        self.me = FakeMember(
            BOT_ID,
            self,
            bot=True,
            permissions=FakePermissions(
                administrator=True,
                manage_guild=True,
                manage_channels=True,
                view_channel=True,
                send_messages=True,
                embed_links=True,
                read_message_history=True,
            ),
        )
        self.members[BOT_ID] = self.me

    def next_channel_id(self):
        self._next_channel_id += 1
        return self._next_channel_id

    def next_message_id(self):
        self._next_message_id += 1
        return self._next_message_id

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    def add_role(self, role):
        self.roles[role.id] = role
        return role

    def add_member(self, member):
        member.guild = self
        self.members[member.id] = member
        return member

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        return self.members.get(user_id)


class FakeResponse:
    def __init__(self, events=None):
        self.done = False
        self.messages = []
        self.edits = []
        self.events = events if events is not None else []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))
        self.events.append(("response.send_message", content))

    async def edit_message(self, content=None, **kwargs):
        self.done = True
        self.edits.append((content, kwargs))
        self.events.append(("response.edit_message", content))


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self, guild, user, channel, client=None, message=None):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.client = client
        self.message = message
        self.response = FakeResponse(guild.events)
        self.followup = FakeFollowup()


class FakeBot:
    def __init__(self, guild):
        self.guild = guild
        self.user = guild.me
        self.added_views = []

    def get_channel(self, channel_id):
        return self.guild.get_channel(channel_id)

    def add_view(self, view):
        self.added_views.append(view)


def reset_all():
    conn = app.db_connect()

    for table in (
        "ticket_blacklist",
        "tickets",
        "ticket_panels",
        "ticket_settings",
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


def enable_tickets(guild_id=GUILD_A):
    app.set_guild_mode(guild_id, "custom", {"core", "community.tickets"})
    app.state.module_enabled_cache.pop(guild_id, None)


def button_for(view, custom_id):
    for child in view.children:
        if child.custom_id == custom_id:
            return child

    raise AssertionError(f"button {custom_id} not found")


def button_by_label(view, label):
    for child in view.children:
        if getattr(child, "label", None) == label:
            return child

    raise AssertionError(f"button {label} not found")


def embed_total_chars(embed):
    total = len(embed.title or "") + len(embed.description or "")
    total += len(getattr(embed.footer, "text", None) or "")
    total += len(getattr(embed.author, "name", None) or "")
    total += len(getattr(embed.image, "url", None) or "")
    total += len(getattr(embed.thumbnail, "url", None) or "")

    for field in embed.fields:
        total += len(field.name or "") + len(field.value or "")

    return total


def embed_text(embed):
    parts = [embed.title or "", embed.description or ""]

    for field in embed.fields:
        parts.append(f"{field.name}: {field.value}")

    return "\n".join(parts)


class TicketsTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        enable_tickets()
        self.guild = FakeGuild()
        self.category = self.guild.add_channel(
            FakeCategory(self.guild, CATEGORY_ID)
        )
        self.panel_channel = self.guild.add_channel(
            FakeChannel(self.guild, PANEL_CHANNEL_ID, "open-a-ticket")
        )
        self.log_channel = self.guild.add_channel(
            FakeChannel(self.guild, LOG_CHANNEL_ID, "ticket-logs")
        )
        self.support_role = self.guild.add_role(
            FakeRole(SUPPORT_ROLE_ID, "Support")
        )
        self.actor = self.guild.add_member(
            FakeMember(
                ACTOR_ID,
                permissions=FakePermissions(manage_guild=True),
            )
        )
        self.opener = self.guild.add_member(FakeMember(OPENER_ID))
        self.support = self.guild.add_member(
            FakeMember(SUPPORT_ID, roles=[self.support_role])
        )
        self.staff = self.guild.add_member(
            FakeMember(
                STAFF_ID,
                permissions=FakePermissions(manage_channels=True),
            )
        )
        self.outsider = self.guild.add_member(FakeMember(OUTSIDER_ID))
        self.bot = FakeBot(self.guild)
        self.cog = app.tickets.TicketsCog(self.bot)
        self.group = app.bot.tree.get_command("ticket")

    def tearDown(self):
        reset_all()

    def interaction(self, user=None, channel=None, message=None):
        return FakeInteraction(
            self.guild,
            user or self.actor,
            channel or self.panel_channel,
            client=self.bot,
            message=message,
        )

    def invoke(self, name, interaction, *args):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def invoke_blacklist(self, name, interaction, *args):
        subgroup = self.group.get_command("blacklist")
        self.assertIsNotNone(subgroup, "blacklist")
        command = subgroup.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def configure(self, *, log_channel=True, max_open_per_user=None):
        interaction = self.interaction(self.actor, self.panel_channel)
        args = [
            self.category,
            self.support_role,
            self.log_channel if log_channel else None,
        ]

        if max_open_per_user is not None:
            args.append(max_open_per_user)

        self.invoke("setup", interaction, *args)
        return interaction

    def post_panel(
        self, *, button_label="Open Ticket", max_open_per_user=None
    ):
        self.configure(max_open_per_user=max_open_per_user)
        interaction = self.interaction(self.actor, self.panel_channel)
        self.invoke(
            "panel",
            interaction,
            self.panel_channel,
            "Support Tickets",
            "Click below and our team will help you.",
            button_label,
        )
        panel = app.db.list_ticket_panels(GUILD_A)[-1]
        view = self.panel_channel.sent[-1]["kwargs"]["view"]
        return panel, view, interaction

    def request_close(self, control_view, user, channel):
        message = channel.sent[0]["message"]
        interaction = self.interaction(user, channel, message=message)
        asyncio.run(control_view.close_button.callback(interaction))
        view = interaction.response.messages[-1][1]["view"]
        return interaction, view

    def confirm_close(self, confirm_view, user, channel):
        interaction = self.interaction(user, channel)
        asyncio.run(confirm_view.confirm_button.callback(interaction))
        return interaction

    def open_ticket(self, panel_view=None, user=None):
        if panel_view is None:
            _, panel_view, _ = self.post_panel()

        interaction = self.interaction(user or self.opener, self.panel_channel)
        asyncio.run(panel_view.open_button.callback(interaction))
        panel = app.db.get_ticket_panel(panel_view.panel_id)
        tickets = app.db.list_tickets(GUILD_A)
        ticket = tickets[-1]
        channel = self.guild.get_channel(ticket.channel_id)
        control_view = channel.sent[0]["kwargs"]["view"]
        return ticket, channel, control_view, interaction, panel

    @staticmethod
    def texts(interaction):
        messages = interaction.response.messages + interaction.followup.messages
        return "\n".join(str(item[0] or "") for item in messages)

    @staticmethod
    def latest_embed(channel):
        return channel.sent[-1]["kwargs"]["embed"]


class TestRegistryAndBindings(TicketsTestCase):
    def test_spec_metadata_presets_and_help_lines(self):
        spec = registry.MODULE_SPECS["community.tickets"]
        expected = {
            "/ticket setup",
            "/ticket panel",
            "/ticket add",
            "/ticket remove",
            "/ticket rename",
            "/ticket blacklist add",
            "/ticket blacklist remove",
            "/ticket blacklist list",
        }

        self.assertTrue(spec.implemented)
        self.assertFalse(spec.pro_only)
        self.assertEqual(set(spec.commands), expected)
        self.assertEqual(set(spec.admin_commands), expected)
        self.assertEqual(spec.member_commands, ())
        self.assertTrue(spec.emoji.strip())
        self.assertTrue(spec.tagline.isascii())
        self.assertTrue(spec.tagline.strip())

        for command in expected:
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)

        self.assertIn(
            "community.tickets",
            registry.enabled_modules_for_preset("community"),
        )
        self.assertIn(
            "community.tickets",
            registry.enabled_modules_for_preset("hybrid"),
        )
        self.assertNotIn(
            "community.tickets",
            registry.enabled_modules_for_preset("study"),
        )
        self.assertNotIn(
            "community.tickets",
            registry.enabled_modules_for_legacy_seed(),
        )
        self.assertEqual(app.modules_cog._help_lines(spec, False), [])
        admin_lines = app.modules_cog._help_lines(spec, True)
        self.assertEqual(len(admin_lines), len(expected))

        for line in admin_lines:
            self.assertTrue(line.startswith("🔒 "), line)
            self.assertTrue(line.endswith("."), line)

    def test_ticket_group_leaves_bound_and_depth_three(self):
        cog = app.bot.get_cog("TicketsCog")
        self.assertIsNotNone(cog)
        self.assertIsNotNone(self.group)
        self.assertIsNone(self.group.default_permissions)
        self.assertEqual(
            {command.name for command in self.group.commands},
            {"setup", "panel", "add", "remove", "rename", "blacklist"},
        )
        blacklist = self.group.get_command("blacklist")
        self.assertIsNotNone(blacklist)
        self.assertEqual(
            {command.name for command in blacklist.commands},
            {"add", "remove", "list"},
        )

        expected = {
            "ticket setup",
            "ticket panel",
            "ticket add",
            "ticket remove",
            "ticket rename",
            "ticket blacklist add",
            "ticket blacklist remove",
            "ticket blacklist list",
        }
        actual = set()

        for command in self.group.walk_commands():
            if isinstance(command, app_commands.Command):
                self.assertLessEqual(len(command.qualified_name.split()), 3)
                self.assertIsNotNone(command.binding)
                self.assertIs(command.binding, cog, command.qualified_name)
                actual.add(command.qualified_name)

        self.assertEqual(actual, expected)

    def test_help_embeds_stay_under_budget_with_tickets(self):
        enabled = frozenset(
            spec.id for spec in registry.implemented_modules()
        )
        embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, True
        )

        self.assertGreaterEqual(len(embeds), 1)
        self.assertLessEqual(len(embeds), 3)

        for embed in embeds:
            self.assertLessEqual(embed_total_chars(embed), 3600)
            self.assertLessEqual(len(embed), 3600)
            self.assertLessEqual(len(embed.description or ""), 4096)

        combined = "\n".join(embed_text(embed) for embed in embeds)

        for command in (
            "/ticket add",
            "/ticket remove",
            "/ticket rename",
            "/ticket blacklist add",
            "/ticket blacklist remove",
            "/ticket blacklist list",
        ):
            self.assertIn(command, combined)


class TestTicketDatabase(TicketsTestCase):
    def test_migrations_create_expected_columns(self):
        expected = {
            "ticket_settings": {
                "guild_id",
                "category_id",
                "support_role_id",
                "log_channel_id",
                "ticket_counter",
                "max_open_per_user",
                "updated_at",
            },
            "ticket_panels": {
                "panel_id",
                "guild_id",
                "channel_id",
                "message_id",
                "title",
                "description",
                "button_label",
                "created_by",
                "created_at",
            },
            "tickets": {
                "ticket_id",
                "guild_id",
                "ticket_number",
                "channel_id",
                "panel_id",
                "opener_id",
                "status",
                "created_at",
                "closed_at",
                "closed_by",
                "claimed_by",
                "claimed_at",
            },
            "ticket_blacklist": {
                "guild_id",
                "user_id",
                "reason",
                "added_by",
                "added_at",
            },
        }
        conn = app.db_connect()

        for table, columns in expected.items():
            actual = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            self.assertEqual(actual, columns, table)

        blacklist_pk = [
            row[1]
            for row in sorted(
                conn.execute("PRAGMA table_info(ticket_blacklist)").fetchall(),
                key=lambda row: row[5],
            )
            if row[5]
        ]
        self.assertEqual(blacklist_pk, ["guild_id", "user_id"])
        conn.close()

    def test_step1_to_step2_migration_is_idempotent(self):
        legacy_path = os.path.join(TMP_DIR, "legacy_step1.db")

        if os.path.exists(legacy_path):
            os.remove(legacy_path)

        conn = sqlite3.connect(legacy_path)

        try:
            conn.execute(
                "CREATE TABLE ticket_settings ("
                "guild_id INTEGER PRIMARY KEY, category_id INTEGER, "
                "support_role_id INTEGER, log_channel_id INTEGER, "
                "ticket_counter INTEGER NOT NULL DEFAULT 0, "
                "updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE ticket_panels ("
                "panel_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, "
                "message_id INTEGER, title TEXT NOT NULL, "
                "description TEXT NOT NULL, button_label TEXT NOT NULL, "
                "created_by INTEGER, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE tickets ("
                "ticket_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "guild_id INTEGER NOT NULL, ticket_number INTEGER NOT NULL, "
                "channel_id INTEGER NOT NULL UNIQUE, panel_id INTEGER, "
                "opener_id INTEGER NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'open' "
                "CHECK (status IN ('open', 'closed')), "
                "created_at TEXT NOT NULL, closed_at TEXT, closed_by INTEGER)"
            )
            conn.execute(
                "INSERT INTO ticket_settings VALUES (?, ?, ?, ?, ?, ?)",
                (GUILD_A, CATEGORY_ID, SUPPORT_ROLE_ID, LOG_CHANNEL_ID, 7, "old"),
            )
            conn.execute(
                "INSERT INTO ticket_panels (guild_id, channel_id, message_id, "
                "title, description, button_label, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (GUILD_A, PANEL_CHANNEL_ID, 1, "Old", "Old panel", "Open", 1, "old"),
            )
            conn.execute(
                "INSERT INTO tickets (guild_id, ticket_number, channel_id, "
                "panel_id, opener_id, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (GUILD_A, 7, 50001, 1, OPENER_ID, "open", "old"),
            )
            conn.commit()
        finally:
            conn.close()

        old_path = app.db._config.DB_PATH
        app.db._config.DB_PATH = legacy_path

        try:
            app.db._init_db_sync()
            app.db._init_db_sync()
            conn = sqlite3.connect(legacy_path)

            try:
                settings_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(ticket_settings)"
                    ).fetchall()
                }
                ticket_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(tickets)"
                    ).fetchall()
                }
                blacklist_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(ticket_blacklist)"
                    ).fetchall()
                }
                settings_row = conn.execute(
                    "SELECT ticket_counter, max_open_per_user "
                    "FROM ticket_settings WHERE guild_id = ?",
                    (GUILD_A,),
                ).fetchone()
                ticket_row = conn.execute(
                    "SELECT ticket_number, claimed_by, claimed_at "
                    "FROM tickets WHERE ticket_number = 7"
                ).fetchone()
                panel_row = conn.execute(
                    "SELECT button_label FROM ticket_panels WHERE panel_id = 1"
                ).fetchone()
            finally:
                conn.close()
        finally:
            app.db._config.DB_PATH = old_path

        self.assertIn("max_open_per_user", settings_columns)
        self.assertIn("claimed_by", ticket_columns)
        self.assertIn("claimed_at", ticket_columns)
        self.assertEqual(
            blacklist_columns,
            {"guild_id", "user_id", "reason", "added_by", "added_at"},
        )
        self.assertEqual(settings_row, (7, 1))
        self.assertEqual(ticket_row, (7, None, None))
        self.assertEqual(panel_row, ("Open",))

    def test_settings_round_trip_and_atomic_counter_increment(self):
        self.assertIsNone(app.db.get_ticket_settings(GUILD_A))
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
                log_channel_id=LOG_CHANNEL_ID,
            )
        )
        settings = app.db.get_ticket_settings(GUILD_A)

        self.assertEqual(settings.category_id, CATEGORY_ID)
        self.assertEqual(settings.support_role_id, SUPPORT_ROLE_ID)
        self.assertEqual(settings.log_channel_id, LOG_CHANNEL_ID)
        self.assertEqual(settings.ticket_counter, 0)
        self.assertEqual(settings.max_open_per_user, 1)

        self.assertEqual(app.db.increment_ticket_counter(GUILD_A), 1)
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
                log_channel_id=None,
                max_open_per_user=3,
            )
        )
        updated_settings = app.db.get_ticket_settings(GUILD_A)
        self.assertEqual(updated_settings.ticket_counter, 1)
        self.assertEqual(updated_settings.max_open_per_user, 3)
        self.assertEqual(app.db.increment_ticket_counter(GUILD_A), 2)
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 2
        )
        self.assertIsNone(app.db.get_ticket_settings(GUILD_B))

        with self.assertRaises(ValueError):
            app.db.increment_ticket_counter(GUILD_B)

    def test_panel_and_ticket_helpers(self):
        panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            9001,
            "Support",
            "Need help?",
            "Open Ticket",
            ACTOR_ID,
        )
        panel = app.db.get_ticket_panel(panel_id)

        self.assertEqual(panel.title, "Support")
        self.assertEqual(panel.description, "Need help?")
        self.assertEqual(panel.button_label, "Open Ticket")
        self.assertEqual(panel.message_id, 9001)
        self.assertTrue(app.db.set_ticket_panel_message(panel_id, 9002))
        self.assertEqual(app.db.get_ticket_panel(panel_id).message_id, 9002)
        self.assertEqual(len(app.db.list_ticket_panels(GUILD_A)), 1)
        self.assertEqual(app.db.list_ticket_panels(GUILD_B), [])

        ticket_id = app.db.create_ticket(
            GUILD_A, 1, 50001, panel_id, OPENER_ID
        )
        ticket = app.db.get_ticket(ticket_id)

        self.assertEqual(ticket.ticket_number, 1)
        self.assertEqual(ticket.status, "open")
        self.assertEqual(
            app.db.get_ticket_by_channel(50001).ticket_id, ticket_id
        )
        self.assertEqual(len(app.db.list_tickets(GUILD_A, "open")), 1)
        self.assertTrue(app.db.close_ticket(ticket_id, STAFF_ID))
        closed = app.db.get_ticket(ticket_id)

        self.assertEqual(closed.status, "closed")
        self.assertEqual(closed.closed_by, STAFF_ID)
        self.assertIsNotNone(closed.closed_at)
        self.assertFalse(app.db.mark_ticket_closed(ticket_id, STAFF_ID))
        self.assertFalse(app.db.close_ticket(999999, STAFF_ID))
        self.assertEqual(app.db.list_tickets(GUILD_A, "closed"), [closed])

        self.assertTrue(app.db.delete_ticket_panel(panel_id))
        self.assertIsNone(app.db.get_ticket_panel(panel_id))
        self.assertFalse(app.db.delete_ticket_panel(panel_id))

    def test_claim_unclaim_reopen_and_open_ticket_listing(self):
        panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            9001,
            "Support",
            "Need help?",
            "Open Ticket",
            ACTOR_ID,
        )
        first_id = app.db.create_ticket(
            GUILD_A, 1, 50101, panel_id, OPENER_ID
        )
        second_id = app.db.create_ticket(
            GUILD_A, 2, 50102, panel_id, OPENER_ID
        )
        third_id = app.db.create_ticket(
            GUILD_A, 3, 50103, panel_id, OUTSIDER_ID
        )
        closed_id = app.db.create_ticket(
            GUILD_A, 4, 50104, panel_id, OPENER_ID
        )
        self.assertTrue(app.db.close_ticket(closed_id, STAFF_ID))

        open_for_opener = app.db.list_open_tickets_for_user(
            GUILD_A, OPENER_ID
        )
        self.assertEqual(
            [ticket.ticket_id for ticket in open_for_opener],
            [first_id, second_id],
        )
        self.assertEqual(
            [ticket.ticket_id for ticket in app.db.list_open_tickets_for_user(
                GUILD_A, OUTSIDER_ID
            )],
            [third_id],
        )
        self.assertEqual(
            app.db.list_open_tickets_for_user(GUILD_B, OPENER_ID), []
        )

        self.assertTrue(app.db.claim_ticket(first_id, SUPPORT_ID))
        self.assertFalse(app.db.claim_ticket(first_id, STAFF_ID))
        claimed = app.db.get_ticket(first_id)
        self.assertEqual(claimed.claimed_by, SUPPORT_ID)
        self.assertIsNotNone(claimed.claimed_at)
        self.assertTrue(app.db.unclaim_ticket(first_id))
        self.assertFalse(app.db.unclaim_ticket(first_id))
        unclaimed = app.db.get_ticket(first_id)
        self.assertIsNone(unclaimed.claimed_by)
        self.assertIsNone(unclaimed.claimed_at)

        self.assertTrue(app.db.reopen_ticket(closed_id))
        reopened = app.db.get_ticket(closed_id)
        self.assertEqual(reopened.status, "open")
        self.assertIsNone(reopened.closed_at)
        self.assertIsNone(reopened.closed_by)
        self.assertFalse(app.db.reopen_ticket(closed_id))
        self.assertFalse(app.db.reopen_ticket(999999))

    def test_blacklist_crud_helpers(self):
        self.assertIsNone(app.db.get_ticket_blacklist_entry(GUILD_A, OPENER_ID))
        self.assertFalse(app.db.is_ticket_blacklisted(GUILD_A, OPENER_ID))

        self.assertTrue(
            app.db.add_ticket_blacklist(
                GUILD_A, OPENER_ID, "First reason", ACTOR_ID
            )
        )
        entry = app.db.get_ticket_blacklist_entry(GUILD_A, OPENER_ID)
        self.assertEqual(entry.reason, "First reason")
        self.assertEqual(entry.added_by, ACTOR_ID)
        self.assertTrue(entry.added_at)
        self.assertTrue(app.db.is_ticket_blacklisted(GUILD_A, OPENER_ID))
        self.assertFalse(app.db.is_ticket_blacklisted(GUILD_B, OPENER_ID))

        self.assertTrue(
            app.db.add_ticket_blacklist(
                GUILD_A, OPENER_ID, "Updated reason", STAFF_ID
            )
        )
        updated = app.db.get_ticket_blacklist_entry(GUILD_A, OPENER_ID)
        self.assertEqual(updated.reason, "Updated reason")
        self.assertEqual(updated.added_by, STAFF_ID)
        app.db.add_ticket_blacklist(GUILD_B, OUTSIDER_ID, None, ACTOR_ID)
        app.db.add_ticket_blacklist(GUILD_A, OUTSIDER_ID, "Spam", ACTOR_ID)

        listed = app.db.list_ticket_blacklist(GUILD_A)
        self.assertEqual(
            {item.user_id for item in listed}, {OPENER_ID, OUTSIDER_ID}
        )
        self.assertEqual(len(app.db.list_ticket_blacklist(GUILD_B)), 1)
        self.assertTrue(app.db.remove_ticket_blacklist(GUILD_A, OPENER_ID))
        self.assertFalse(app.db.remove_ticket_blacklist(GUILD_A, OPENER_ID))
        self.assertIsNone(app.db.get_ticket_blacklist_entry(GUILD_A, OPENER_ID))


class TestTicketSetupAndPanel(TicketsTestCase):
    def test_setup_saves_settings_ephemerally(self):
        interaction = self.configure()
        settings = app.db.get_ticket_settings(GUILD_A)

        self.assertEqual(settings.category_id, CATEGORY_ID)
        self.assertEqual(settings.support_role_id, SUPPORT_ROLE_ID)
        self.assertEqual(settings.log_channel_id, LOG_CHANNEL_ID)
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertIn("Ticket settings saved", self.texts(interaction))
        self.assertIn(self.support_role.mention, self.texts(interaction))

    def test_setup_optional_log_channel(self):
        interaction = self.configure(log_channel=False)
        settings = app.db.get_ticket_settings(GUILD_A)

        self.assertIsNone(settings.log_channel_id)
        self.assertIn("Ticket settings saved", self.texts(interaction))

    def test_setup_missing_bot_permissions_saves_nothing(self):
        self.category.permissions = FakePermissions(
            view_channel=True,
            manage_channels=False,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
        )
        interaction = self.configure()

        self.assertIsNone(app.db.get_ticket_settings(GUILD_A))
        self.assertIn("Manage Channels", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])

    def test_setup_requires_manage_guild(self):
        interaction = self.interaction(self.outsider, self.panel_channel)
        self.invoke(
            "setup",
            interaction,
            self.category,
            self.support_role,
            self.log_channel,
        )

        self.assertIsNone(app.db.get_ticket_settings(GUILD_A))
        self.assertIn("Manage Server", self.texts(interaction))

    def test_setup_max_open_defaults_and_preserves_saved_value(self):
        self.configure()
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).max_open_per_user, 1
        )

        explicit = self.interaction(self.actor, self.panel_channel)
        self.invoke(
            "setup",
            explicit,
            self.category,
            self.support_role,
            self.log_channel,
            3,
        )
        settings = app.db.get_ticket_settings(GUILD_A)
        self.assertEqual(settings.max_open_per_user, 3)
        self.assertEqual(settings.ticket_counter, 0)
        self.assertIn("3", self.texts(explicit))

        app.db.increment_ticket_counter(GUILD_A)
        preserved = self.configure()
        settings = app.db.get_ticket_settings(GUILD_A)
        self.assertEqual(settings.max_open_per_user, 3)
        self.assertEqual(settings.ticket_counter, 1)
        self.assertIn("3", self.texts(preserved))

    def test_panel_requires_setup_first(self):
        interaction = self.interaction(self.actor, self.panel_channel)
        self.invoke(
            "panel",
            interaction,
            self.panel_channel,
            "Support",
            "Need help?",
        )

        self.assertIn("/ticket setup", self.texts(interaction))
        self.assertEqual(self.panel_channel.sent, [])
        self.assertEqual(app.db.list_ticket_panels(GUILD_A), [])
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])

    def test_panel_posts_embed_button_row_and_jump_link(self):
        panel, view, interaction = self.post_panel(
            button_label="Get Help"
        )
        sent = self.panel_channel.sent[-1]
        embed = sent["kwargs"]["embed"]
        message = sent["message"]

        self.assertEqual(embed.title, "Support Tickets")
        self.assertEqual(
            embed.description, "Click below and our team will help you."
        )
        self.assertIsInstance(view, app.tickets.TicketPanelView)
        self.assertEqual(view.open_button.label, "Get Help")
        self.assertEqual(
            view.open_button.custom_id, f"ticket_open:{panel.panel_id}"
        )
        self.assertEqual(panel.channel_id, PANEL_CHANNEL_ID)
        self.assertEqual(panel.message_id, message.id)
        self.assertEqual(panel.button_label, "Get Help")
        self.assertEqual(panel.created_by, ACTOR_ID)
        self.assertIn(message.jump_url, self.texts(interaction))
        self.assertIn("Ticket panel posted", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertIn(view, self.bot.added_views)


class TestTicketOpening(TicketsTestCase):
    def test_open_creates_private_channel_overwrites_row_welcome_and_log(self):
        panel, panel_view, _ = self.post_panel()
        ticket, channel, control_view, interaction, _ = self.open_ticket(
            panel_view
        )
        call = self.category.created_channels[0]
        overwrites = call["overwrites"]

        self.assertEqual(call["name"], "ticket-0001")
        self.assertEqual(channel.name, "ticket-0001")
        self.assertFalse(
            overwrites[self.guild.default_role].view_channel
        )

        for target in (self.opener, self.support_role, self.guild.me):
            self.assertIs(overwrites[target].view_channel, True)
            self.assertIs(overwrites[target].send_messages, True)
            self.assertIs(overwrites[target].read_message_history, True)
            self.assertIs(overwrites[target].attach_files, True)

        self.assertEqual(channel.category, self.category)
        self.assertEqual(ticket.ticket_number, 1)
        self.assertEqual(ticket.guild_id, GUILD_A)
        self.assertEqual(ticket.channel_id, channel.id)
        self.assertEqual(ticket.panel_id, panel.panel_id)
        self.assertEqual(ticket.opener_id, OPENER_ID)
        self.assertEqual(ticket.status, "open")

        welcome = channel.sent[0]
        welcome_embed = welcome["kwargs"]["embed"]
        self.assertIn(self.opener.mention, welcome_embed.description)
        self.assertIn(self.support_role.mention, welcome_embed.description)
        self.assertIsInstance(control_view, app.tickets.TicketControlView)
        self.assertEqual(
            control_view.close_button.custom_id,
            f"ticket_close:{ticket.ticket_id}",
        )
        self.assertEqual(
            control_view.delete_button.custom_id,
            f"ticket_delete:{ticket.ticket_id}",
        )
        self.assertIn(control_view, self.bot.added_views)
        self.assertIn(channel.mention, self.texts(interaction))
        self.assertIn(channel.jump_url, self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        log_embed = self.latest_embed(self.log_channel)
        self.assertIn("Ticket created", log_embed.title)
        self.assertIn("#0001", log_embed.fields[0].value)

    def test_second_ticket_gets_next_number(self):
        _, panel_view, _ = self.post_panel(max_open_per_user=2)
        first, _, _, _, _ = self.open_ticket(panel_view)
        second, _, _, _, _ = self.open_ticket(panel_view)

        self.assertEqual(first.ticket_number, 1)
        self.assertEqual(second.ticket_number, 2)
        self.assertEqual(
            [call["name"] for call in self.category.created_channels],
            ["ticket-0001", "ticket-0002"],
        )

    def test_open_ignores_bots(self):
        _, panel_view, _ = self.post_panel()
        bot_member = FakeMember(18888, self.guild, bot=True)
        interaction = self.interaction(bot_member, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(interaction))

        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])
        self.assertFalse(interaction.response.is_done())

    def test_open_cleans_up_when_category_or_role_was_deleted(self):
        _, panel_view, _ = self.post_panel()
        del self.guild.channels[CATEGORY_ID]
        first = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(first))

        self.assertIn("category", self.texts(first).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 0
        )

        self.guild.add_channel(self.category)
        del self.guild.roles[SUPPORT_ROLE_ID]
        second = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(second))

        self.assertIn("support role", self.texts(second).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])

    def test_module_disabled_guard_blocks_panel_open(self):
        _, panel_view, _ = self.post_panel()
        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        interaction = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(interaction))

        self.assertIn("disabled", self.texts(interaction).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 0
        )
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])

    def test_blacklisted_user_blocked_with_reason(self):
        _, panel_view, _ = self.post_panel()
        app.db.add_ticket_blacklist(
            GUILD_A, OPENER_ID, "Repeated abuse", ACTOR_ID
        )
        interaction = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(interaction))

        self.assertIn("blacklisted", self.texts(interaction).lower())
        self.assertIn("Repeated abuse", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 0
        )

        app.db.add_ticket_blacklist(GUILD_A, OPENER_ID, None, ACTOR_ID)
        no_reason = self.interaction(self.opener, self.panel_channel)
        asyncio.run(panel_view.open_button.callback(no_reason))

        self.assertIn("blacklisted", self.texts(no_reason).lower())
        self.assertNotIn("Reason:", self.texts(no_reason))
        self.assertEqual(self.category.created_channels, [])

    def test_max_open_guard_ignores_manually_deleted_channels(self):
        _, panel_view, _ = self.post_panel()
        first, first_channel, _, _, _ = self.open_ticket(panel_view)
        blocked = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(blocked))

        text = self.texts(blocked)
        self.assertIn("at most 1", text)
        self.assertIn(first_channel.mention, text)
        self.assertIn(first_channel.jump_url, text)
        self.assertTrue(blocked.response.messages[0][1]["ephemeral"])
        self.assertEqual(len(self.category.created_channels), 1)
        self.assertEqual(len(app.db.list_tickets(GUILD_A)), 1)
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 1
        )

        del self.guild.channels[first_channel.id]
        allowed = self.interaction(self.opener, self.panel_channel)
        asyncio.run(panel_view.open_button.callback(allowed))

        tickets = app.db.list_tickets(GUILD_A)
        self.assertEqual(len(tickets), 2)
        self.assertEqual(
            [ticket.ticket_number for ticket in tickets], [1, 2]
        )
        self.assertEqual(len(self.category.created_channels), 2)
        self.assertEqual(
            self.category.created_channels[-1]["name"], "ticket-0002"
        )
        second_channel = self.category.created_channels[-1]["channel"]
        self.assertIn(second_channel.mention, self.texts(allowed))

    def test_max_open_per_user_allows_configured_limit(self):
        _, panel_view, _ = self.post_panel(max_open_per_user=2)
        self.open_ticket(panel_view)
        self.open_ticket(panel_view)
        blocked = self.interaction(self.opener, self.panel_channel)

        asyncio.run(panel_view.open_button.callback(blocked))

        text = self.texts(blocked)
        self.assertIn("at most 2", text)
        self.assertEqual(len(self.category.created_channels), 2)
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 2
        )


class TestTicketControls(TicketsTestCase):
    def test_close_confirm_edits_original_and_double_close_guard(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        control_message = channel.sent[0]["message"]

        unauthorized = self.interaction(
            self.outsider, channel, message=control_message
        )
        asyncio.run(control_view.close_button.callback(unauthorized))

        self.assertIn("Only the ticket opener", self.texts(unauthorized))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(channel.set_permissions_calls, [])
        self.assertEqual(control_message.edits, [])

        close_interaction, confirm_view = self.request_close(
            control_view, self.opener, channel
        )

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(
            close_interaction.response.messages[-1][1]["ephemeral"], True
        )
        self.assertIsInstance(
            confirm_view, app.tickets.TicketCloseConfirmView
        )
        self.assertEqual(
            {child.label for child in confirm_view.children},
            {"Confirm Close", "Cancel"},
        )
        self.assertEqual(control_message.edits, [])
        self.assertEqual(channel.set_permissions_calls, [])

        confirm_interaction = self.confirm_close(
            confirm_view, self.opener, channel
        )
        closed = app.db.get_ticket(ticket.ticket_id)

        self.assertEqual(closed.status, "closed")
        self.assertEqual(closed.closed_by, OPENER_ID)
        self.assertIsNotNone(closed.closed_at)
        self.assertEqual(
            channel.set_permissions_calls[-1]["target"], self.opener
        )
        self.assertIs(
            channel.set_permissions_calls[-1]["permissions"]["send_messages"],
            False,
        )
        self.assertIs(
            channel.set_permissions_calls[-1]["permissions"]["view_channel"],
            True,
        )

        self.assertEqual(len(control_message.edits), 1)
        original_edit = control_message.edits[-1]
        self.assertIn("Closed", original_edit["embed"].title)
        self.assertIn("Status: Closed by", embed_text(original_edit["embed"]))
        self.assertIn(self.opener.mention, embed_text(original_edit["embed"]))
        self.assertEqual(len(control_message.embeds), 1)
        self.assertEqual(
            control_message.embeds[0].title, original_edit["embed"].title
        )
        closed_view = original_edit["view"]
        self.assertIsInstance(closed_view, app.tickets.TicketControlView)
        self.assertEqual(closed_view.status, "closed")
        self.assertEqual(closed_view.close_button.label, "Reopen Ticket")
        self.assertEqual(
            closed_view.close_button.custom_id,
            f"ticket_reopen:{ticket.ticket_id}",
        )
        self.assertEqual(closed_view.claim_button.label, "Claim")
        self.assertEqual(len(confirm_interaction.response.edits), 1)
        ephemeral_edit = confirm_interaction.response.edits[-1]
        self.assertIn("closed", str(ephemeral_edit[0]).lower())
        self.assertIsNone(ephemeral_edit[1]["view"])
        self.assertIn("Ticket closed", self.latest_embed(self.log_channel).title)

        log_count = len(self.log_channel.sent)
        permission_count = len(channel.set_permissions_calls)
        second = self.interaction(self.opener, channel, message=control_message)
        asyncio.run(control_view.close_button.callback(second))

        self.assertIn("already closed", self.texts(second).lower())
        self.assertEqual(len(self.log_channel.sent), log_count)
        self.assertEqual(len(channel.set_permissions_calls), permission_count)
        self.assertEqual(len(control_message.edits), 1)
        self.assertEqual(second.response.edits, [])

        repeat_confirm = self.confirm_close(
            confirm_view, self.opener, channel
        )
        self.assertIn("already closed", repeat_confirm.response.edits[-1][0].lower())
        self.assertEqual(len(self.log_channel.sent), log_count)
        self.assertEqual(len(channel.set_permissions_calls), permission_count)
        self.assertEqual(len(control_message.edits), 1)

    def test_close_cancel_and_confirm_recheck_auth(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        control_message = channel.sent[0]["message"]

        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        cancel_interaction = self.interaction(self.opener, channel)
        asyncio.run(confirm_view.cancel_button.callback(cancel_interaction))

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(channel.set_permissions_calls, [])
        self.assertEqual(control_message.edits, [])
        cancel_text = str(cancel_interaction.response.edits[-1][0]).lower()
        self.assertIn("cancelled", cancel_text)
        self.assertIn("still open", cancel_text)

        _, second_confirm = self.request_close(
            control_view, self.opener, channel
        )
        outsider_confirm = self.confirm_close(
            second_confirm, self.outsider, channel
        )
        self.assertIn(
            "Only the ticket opener",
            outsider_confirm.response.edits[-1][0],
        )
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(channel.set_permissions_calls, [])
        self.assertEqual(control_message.edits, [])

    def test_close_confirm_handles_deleted_original_message(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        control_message = channel.sent[0]["message"]
        control_message.edit_error = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "Unknown Message",
        )

        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        confirmation = self.confirm_close(confirm_view, self.opener, channel)

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertIs(
            channel.set_permissions_calls[-1]["permissions"]["send_messages"],
            False,
        )
        message = confirmation.response.edits[-1][0]
        self.assertIn("closed", message.lower())
        self.assertIn("could not be updated", message.lower())
        self.assertIn("Ticket closed", self.latest_embed(self.log_channel).title)
        self.assertEqual(
            self.bot._ticket_control_views[ticket.ticket_id].status, "closed"
        )

        second, channel_b, view_b, _, _ = self.open_ticket(panel_view)
        message_b = channel_b.sent[0]["message"]
        message_b.edit_error = discord.HTTPException(
            SimpleNamespace(status=500, reason="Server Error"),
            "HTTP error",
        )
        _, confirm_b = self.request_close(view_b, self.opener, channel_b)
        second_confirmation = self.confirm_close(
            confirm_b, self.opener, channel_b
        )

        self.assertEqual(app.db.get_ticket(second.ticket_id).status, "closed")
        self.assertIn(
            "closed", second_confirmation.response.edits[-1][0].lower()
        )
        self.assertIn(
            "could not be updated",
            second_confirmation.response.edits[-1][0].lower(),
        )
        self.assertIn("Ticket closed", self.latest_embed(self.log_channel).title)

    def test_close_allows_support_role_and_manage_channels_staff(self):
        _, panel_view, _ = self.post_panel()
        first, channel_a, view_a, _, _ = self.open_ticket(panel_view)
        _, confirm_a = self.request_close(view_a, self.support, channel_a)
        self.confirm_close(confirm_a, self.support, channel_a)
        self.assertEqual(app.db.get_ticket(first.ticket_id).closed_by, SUPPORT_ID)

        second, channel_b, view_b, _, _ = self.open_ticket(panel_view)
        _, confirm_b = self.request_close(view_b, self.staff, channel_b)
        self.confirm_close(confirm_b, self.staff, channel_b)
        self.assertEqual(app.db.get_ticket(second.ticket_id).closed_by, STAFF_ID)

    def test_claim_unclaim_permissions_and_toggle(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        control_message = channel.sent[0]["message"]
        second_support = self.guild.add_member(
            FakeMember(18206, roles=[self.support_role])
        )

        self.assertEqual(control_view.claim_button.label, "Claim")
        self.assertEqual(
            control_view.claim_button.custom_id,
            f"ticket_claim:{ticket.ticket_id}",
        )
        blocked = self.interaction(
            self.outsider, channel, message=control_message
        )
        asyncio.run(control_view.claim_button.callback(blocked))

        self.assertIn("Only support staff", self.texts(blocked))
        self.assertIsNone(app.db.get_ticket(ticket.ticket_id).claimed_by)
        self.assertEqual(blocked.response.edits, [])

        claim = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(control_view.claim_button.callback(claim))

        claimed = app.db.get_ticket(ticket.ticket_id)
        self.assertEqual(claimed.claimed_by, SUPPORT_ID)
        self.assertIsNotNone(claimed.claimed_at)
        claim_edit = claim.response.edits[-1][1]
        self.assertIn("Claimed by", embed_text(claim_edit["embed"]))
        self.assertIn(
            f"<@{SUPPORT_ID}>", embed_text(claim_edit["embed"])
        )
        claimed_view = claim_edit["view"]
        self.assertEqual(claimed_view.claim_button.label, "Unclaim")
        self.assertEqual(claimed_view.close_button.label, "Close Ticket")
        self.assertIn("Ticket claimed", self.latest_embed(self.log_channel).title)
        log_count = len(self.log_channel.sent)

        contest = self.interaction(
            second_support, channel, message=control_message
        )
        asyncio.run(claimed_view.claim_button.callback(contest))

        self.assertIn(f"<@{SUPPORT_ID}>", self.texts(contest))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).claimed_by, SUPPORT_ID)
        self.assertEqual(contest.response.edits, [])
        self.assertEqual(len(self.log_channel.sent), log_count)

        unclaim = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(claimed_view.claim_button.callback(unclaim))

        unclaimed = app.db.get_ticket(ticket.ticket_id)
        self.assertIsNone(unclaimed.claimed_by)
        self.assertIsNone(unclaimed.claimed_at)
        unclaim_edit = unclaim.response.edits[-1][1]
        self.assertNotIn("Claimed by", embed_text(unclaim_edit["embed"]))
        unclaimed_view = unclaim_edit["view"]
        self.assertEqual(unclaimed_view.claim_button.label, "Claim")
        self.assertIn(
            "Ticket unclaimed", self.latest_embed(self.log_channel).title
        )

        staff_claim = self.interaction(
            self.staff, channel, message=control_message
        )
        asyncio.run(unclaimed_view.claim_button.callback(staff_claim))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).claimed_by, STAFF_ID)
        staff_view = staff_claim.response.edits[-1][1]["view"]
        self.assertEqual(staff_view.claim_button.label, "Unclaim")

        staff_blocked = self.interaction(
            second_support, channel, message=control_message
        )
        asyncio.run(staff_view.claim_button.callback(staff_blocked))
        self.assertIn(f"<@{STAFF_ID}>", self.texts(staff_blocked))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).claimed_by, STAFF_ID)

        staff_unclaim = self.interaction(
            self.staff, channel, message=control_message
        )
        asyncio.run(staff_view.claim_button.callback(staff_unclaim))
        self.assertIsNone(app.db.get_ticket(ticket.ticket_id).claimed_by)
        self.assertEqual(
            staff_unclaim.response.edits[-1][1]["view"].claim_button.label,
            "Claim",
        )

    def test_close_preserves_claim_and_reopen_restores_controls(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        control_message = channel.sent[0]["message"]
        claim = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(control_view.claim_button.callback(claim))
        claimed_view = claim.response.edits[-1][1]["view"]

        _, confirm_view = self.request_close(
            claimed_view, self.support, channel
        )
        confirmation = self.confirm_close(
            confirm_view, self.support, channel
        )
        closed_edit = control_message.edits[-1]
        closed_view = closed_edit["view"]
        closed_ticket = app.db.get_ticket(ticket.ticket_id)

        self.assertEqual(closed_ticket.status, "closed")
        self.assertEqual(closed_ticket.claimed_by, SUPPORT_ID)
        self.assertEqual(closed_view.status, "closed")
        self.assertEqual(closed_view.claimed_by, SUPPORT_ID)
        self.assertEqual(closed_view.close_button.label, "Reopen Ticket")
        self.assertEqual(
            closed_view.close_button.custom_id,
            f"ticket_reopen:{ticket.ticket_id}",
        )
        self.assertEqual(closed_view.claim_button.label, "Unclaim")
        self.assertIn("Claimed by", embed_text(closed_edit["embed"]))
        self.assertIn(f"<@{SUPPORT_ID}>", embed_text(closed_edit["embed"]))
        self.assertIn("Ticket closed", self.latest_embed(self.log_channel).title)
        self.assertIn("closed", confirmation.response.edits[-1][0].lower())

        unauthorized = self.interaction(
            self.outsider, channel, message=control_message
        )
        asyncio.run(closed_view.close_button.callback(unauthorized))
        self.assertIn("Only support staff", self.texts(unauthorized))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        permission_count = len(channel.set_permissions_calls)

        reopen = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(closed_view.close_button.callback(reopen))

        reopened_ticket = app.db.get_ticket(ticket.ticket_id)
        self.assertEqual(reopened_ticket.status, "open")
        self.assertIsNone(reopened_ticket.closed_at)
        self.assertIsNone(reopened_ticket.closed_by)
        self.assertEqual(reopened_ticket.claimed_by, SUPPORT_ID)
        self.assertGreater(len(channel.set_permissions_calls), permission_count)
        self.assertEqual(
            channel.set_permissions_calls[-1]["target"], self.opener
        )
        self.assertIs(
            channel.set_permissions_calls[-1]["permissions"]["send_messages"],
            True,
        )
        reopen_edit = reopen.response.edits[-1][1]
        reopened_view = reopen_edit["view"]
        self.assertEqual(reopened_view.status, "open")
        self.assertEqual(reopened_view.claimed_by, SUPPORT_ID)
        self.assertEqual(reopened_view.close_button.label, "Close Ticket")
        self.assertEqual(
            reopened_view.close_button.custom_id,
            f"ticket_close:{ticket.ticket_id}",
        )
        self.assertEqual(reopened_view.claim_button.label, "Unclaim")
        reopened_embed_text = embed_text(reopen_edit["embed"])
        self.assertIn("Status: Open", reopened_embed_text)
        self.assertIn("Claimed by", reopened_embed_text)
        self.assertIn(f"<@{SUPPORT_ID}>", reopened_embed_text)
        self.assertIn(
            "Ticket reopened", self.latest_embed(self.log_channel).title
        )

    def test_delete_permissions_and_confirmation_before_delete(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        blocked = self.interaction(self.opener, channel)
        asyncio.run(control_view.delete_button.callback(blocked))

        self.assertIn("Only support staff", self.texts(blocked))
        self.assertFalse(channel.deleted)
        self.assertEqual(channel.delete_calls, [])

        self.guild.events.clear()
        allowed = self.interaction(self.support, channel)
        asyncio.run(control_view.delete_button.callback(allowed))

        self.assertTrue(channel.deleted)
        self.assertEqual(len(channel.delete_calls), 1)
        self.assertIn("Ticket deletion confirmed", self.texts(allowed))
        self.assertTrue(allowed.response.messages[0][1]["ephemeral"])
        response_index = next(
            index
            for index, event in enumerate(self.guild.events)
            if event[0] == "response.send_message"
        )
        delete_index = next(
            index
            for index, event in enumerate(self.guild.events)
            if event[0] == "channel.delete"
        )
        self.assertLess(response_index, delete_index)
        self.assertIn("Ticket deleted", self.latest_embed(self.log_channel).title)
        self.assertNotIn(
            ticket.ticket_id,
            getattr(self.bot, "_ticket_control_views", {}),
        )

    def test_delete_allows_manage_channels_staff(self):
        _, panel_view, _ = self.post_panel()
        _, channel, control_view, _, _ = self.open_ticket(panel_view)
        interaction = self.interaction(self.staff, channel)
        asyncio.run(control_view.delete_button.callback(interaction))

        self.assertTrue(channel.deleted)
        self.assertIn("Ticket deletion confirmed", self.texts(interaction))

    def test_delete_handles_not_found_and_forbidden_cleanly(self):
        _, panel_view, _ = self.post_panel(max_open_per_user=2)
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        channel.delete_error = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "Unknown Channel",
        )
        not_found = self.interaction(self.support, channel)

        asyncio.run(control_view.delete_button.callback(not_found))

        self.assertIn("Ticket deletion confirmed", self.texts(not_found))
        self.assertEqual(not_found.followup.messages, [])
        self.assertNotIn(
            ticket.ticket_id,
            getattr(self.bot, "_ticket_control_views", {}),
        )

        _, panel_view, _ = self.post_panel(max_open_per_user=2)
        _, channel_b, view_b, _, _ = self.open_ticket(panel_view)
        channel_b.delete_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )
        forbidden = self.interaction(self.support, channel_b)

        asyncio.run(view_b.delete_button.callback(forbidden))

        self.assertEqual(len(forbidden.followup.messages), 1)
        self.assertIn("could not delete", forbidden.followup.messages[0][0])
        self.assertFalse(channel_b.deleted)


class TestTicketStaffCommands(TicketsTestCase):
    def test_ticket_channel_commands_require_tracked_channel_and_staff(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)
        commands = (
            ("add", (self.outsider,)),
            ("remove", (self.outsider,)),
            ("rename", ("new-name",)),
        )

        for name, args in commands:
            outside = self.interaction(self.staff, self.panel_channel)
            self.invoke(name, outside, *args)
            self.assertIn("tracked ticket channel", self.texts(outside))
            self.assertTrue(outside.response.messages[0][1]["ephemeral"])

        for name, args in commands:
            insider = self.interaction(self.outsider, channel)
            self.invoke(name, insider, *args)
            self.assertIn("support role", self.texts(insider).lower())
            self.assertTrue(insider.response.messages[0][1]["ephemeral"])

        self.assertEqual(channel.set_permissions_calls, [])
        self.assertEqual(channel.edit_calls, [])
        self.assertEqual(self.panel_channel.set_permissions_calls, [])
        self.assertEqual(self.panel_channel.edit_calls, [])

    def test_add_grants_overwrite_posts_notice_and_logs(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)
        interaction = self.interaction(self.support, channel)
        self.invoke("add", interaction, self.outsider)

        call = channel.set_permissions_calls[-1]
        self.assertEqual(call["target"], self.outsider)
        self.assertIs(call["permissions"]["view_channel"], True)
        self.assertIs(call["permissions"]["send_messages"], True)
        self.assertIs(call["permissions"]["read_message_history"], True)
        self.assertIs(call["permissions"]["attach_files"], True)
        self.assertIn("Added to ticket", call["reason"])
        self.assertIn(self.outsider.mention, channel.sent[-1]["content"])
        self.assertIn("added to this ticket", channel.sent[-1]["content"])
        self.assertIn(self.outsider.mention, self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        log_embed = self.latest_embed(self.log_channel)
        self.assertIn("Ticket user added", log_embed.title)
        fields = {field.name: field.value for field in log_embed.fields}
        self.assertIn("User", fields)
        self.assertIn(str(OUTSIDER_ID), fields["User"])
        self.assertIn(f"#{ticket.ticket_number:04d}", embed_text(log_embed))

    def test_remove_guards_and_keeps_support_role_access(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)

        opener_remove = self.interaction(self.support, channel)
        self.invoke("remove", opener_remove, self.opener)
        self.assertIn("cannot remove the ticket opener", self.texts(opener_remove))
        self.assertEqual(channel.set_permissions_calls, [])

        bot_member = self.guild.get_member(BOT_ID)
        bot_remove = self.interaction(self.support, channel)
        self.invoke("remove", bot_remove, bot_member)
        self.assertIn("cannot remove the bot", self.texts(bot_remove))
        self.assertEqual(channel.set_permissions_calls, [])

        support_remove = self.interaction(self.staff, channel)
        self.invoke("remove", support_remove, self.support)
        call = channel.set_permissions_calls[-1]
        self.assertEqual(call["target"], self.support)
        self.assertIn("overwrite", call["permissions"])
        self.assertIsNone(call["permissions"]["overwrite"])
        self.assertNotIn(
            self.support_role,
            [item["target"] for item in channel.set_permissions_calls],
        )
        self.assertIn("support role access remains", channel.sent[-1]["content"])
        self.assertIn("support role access remains", self.texts(support_remove))
        self.assertTrue(support_remove.response.messages[0][1]["ephemeral"])
        log_embed = self.latest_embed(self.log_channel)
        self.assertIn("Ticket user removed", log_embed.title)
        fields = {field.name: field.value for field in log_embed.fields}
        self.assertIn("User", fields)
        self.assertIn(str(SUPPORT_ID), fields["User"])

        outsider_remove = self.interaction(self.support, channel)
        self.invoke("remove", outsider_remove, self.outsider)
        call = channel.set_permissions_calls[-1]
        self.assertEqual(call["target"], self.outsider)
        self.assertIsNone(call["permissions"]["overwrite"])
        self.assertIn(self.outsider.mention, channel.sent[-1]["content"])
        self.assertEqual(
            app.db.get_ticket(ticket.ticket_id).status, "open"
        )

    def test_rename_sanitizes_confirms_logs_and_handles_http_error(self):
        _, panel_view, _ = self.post_panel()
        _, channel, _, _, _ = self.open_ticket(panel_view)
        interaction = self.interaction(self.support, channel)
        self.invoke("rename", interaction, "  My Ticket -- Help!!  ")

        self.assertEqual(channel.edit_calls[-1]["name"], "my-ticket-help")
        self.assertEqual(channel.name, "my-ticket-help")
        self.assertIn("my-ticket-help", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        log_embed = self.latest_embed(self.log_channel)
        self.assertIn("Ticket renamed", log_embed.title)
        self.assertIn(
            "my-ticket-help", embed_text(log_embed)
        )
        log_count = len(self.log_channel.sent)
        edit_count = len(channel.edit_calls)

        invalid = self.interaction(self.support, channel)
        self.invoke("rename", invalid, "!!! ###")
        self.assertIn("at least one letter or number", self.texts(invalid))
        self.assertEqual(len(channel.edit_calls), edit_count)

        long_name = self.interaction(self.support, channel)
        self.invoke("rename", long_name, "A" * 150)
        self.assertEqual(channel.name, "a" * 100)
        self.assertEqual(len(channel.edit_calls[-1]["name"]), 100)
        log_count = len(self.log_channel.sent)
        edit_count = len(channel.edit_calls)

        channel.edit_error = discord.HTTPException(
            SimpleNamespace(status=429, reason="Too Many Requests"),
            "Too many requests",
        )
        failed = self.interaction(self.support, channel)
        self.invoke("rename", failed, "another-name")
        self.assertIn("could not rename", self.texts(failed).lower())
        self.assertEqual(len(channel.edit_calls), edit_count)
        self.assertEqual(len(self.log_channel.sent), log_count)
        self.assertEqual(channel.name, "a" * 100)


class TestTicketBlacklistCommands(TicketsTestCase):
    def test_blacklist_commands_admin_only_and_crud(self):
        blocked = self.interaction(self.support, self.panel_channel)
        self.invoke_blacklist("add", blocked, self.outsider, "No access")
        self.assertIn("Manage Server", self.texts(blocked))
        self.assertIsNone(
            app.db.get_ticket_blacklist_entry(GUILD_A, OUTSIDER_ID)
        )
        self.assertTrue(blocked.response.messages[0][1]["ephemeral"])

        added = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("add", added, self.outsider, "Chargeback fraud")
        entry = app.db.get_ticket_blacklist_entry(GUILD_A, OUTSIDER_ID)
        self.assertEqual(entry.reason, "Chargeback fraud")
        self.assertEqual(entry.added_by, ACTOR_ID)
        self.assertIn(self.outsider.mention, self.texts(added))
        self.assertIn("Chargeback fraud", self.texts(added))
        self.assertTrue(added.response.messages[0][1]["ephemeral"])

        updated = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("add", updated, self.outsider, "Updated reason")
        self.assertEqual(
            app.db.get_ticket_blacklist_entry(GUILD_A, OUTSIDER_ID).reason,
            "Updated reason",
        )
        self.assertIn("Updated reason", self.texts(updated))

        no_reason = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("add", no_reason, self.opener)
        entry = app.db.get_ticket_blacklist_entry(GUILD_A, OPENER_ID)
        self.assertIsNotNone(entry)
        self.assertIsNone(entry.reason)

        listed = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("list", listed)
        message = listed.response.messages[0]
        self.assertTrue(message[1]["ephemeral"])
        embed = message[1]["embed"]
        description = embed_text(embed)
        self.assertIn(self.outsider.mention, description)
        self.assertIn("Updated reason", description)
        self.assertIn(self.opener.mention, description)

        non_admin_list = self.interaction(self.support, self.panel_channel)
        self.invoke_blacklist("list", non_admin_list)
        self.assertIn("Manage Server", self.texts(non_admin_list))
        self.assertIsNone(non_admin_list.response.messages[0][1].get("embed"))

        removed = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("remove", removed, self.outsider)
        self.assertIsNone(
            app.db.get_ticket_blacklist_entry(GUILD_A, OUTSIDER_ID)
        )
        self.assertIn("removed", self.texts(removed).lower())
        self.assertTrue(removed.response.messages[0][1]["ephemeral"])

        missing = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("remove", missing, self.outsider)
        self.assertIn("not on the ticket blacklist", self.texts(missing))

        app.db.remove_ticket_blacklist(GUILD_A, OPENER_ID)
        empty = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("list", empty)
        self.assertIn("No users are blacklisted", self.texts(empty))
        self.assertTrue(empty.response.messages[0][1]["ephemeral"])

    def test_blacklist_list_paginates_under_embed_budget(self):
        total = 60
        base_id = 300000000
        for index in range(total):
            app.db.add_ticket_blacklist(
                GUILD_A,
                base_id + index,
                f"Reason {index}: " + ("spam " * 25),
                ACTOR_ID,
            )
        interaction = self.interaction(self.actor, self.panel_channel)
        self.invoke_blacklist("list", interaction)

        first = interaction.response.messages[0]
        self.assertTrue(first[1]["ephemeral"])
        embeds = [first[1]["embed"]]
        self.assertTrue(interaction.followup.messages)

        for _, kwargs in interaction.followup.messages:
            self.assertTrue(kwargs.get("ephemeral"))
            embeds.append(kwargs["embed"])

        self.assertGreaterEqual(len(embeds), 2)
        combined = "\n".join(embed_text(embed) for embed in embeds)

        for embed in embeds:
            self.assertLessEqual(embed_total_chars(embed), 3600)
            self.assertLessEqual(len(embed), 3600)
            self.assertLessEqual(len(embed.description or ""), 4096)

        self.assertIn(f"<@{base_id}>", combined)
        self.assertIn(f"<@{base_id + total - 1}>", combined)


class TestTicketStartupPersistence(TicketsTestCase):
    def test_startup_restores_panels_with_label_and_skips_deleted_tickets(self):
        panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            9001,
            "Support",
            "Need help?",
            "Get Help",
            ACTOR_ID,
        )
        open_channel = self.guild.add_channel(
            FakeChannel(self.guild, 51001, "ticket-0001")
        )
        claimed_channel = self.guild.add_channel(
            FakeChannel(self.guild, 51003, "ticket-0003")
        )
        closed_channel = self.guild.add_channel(
            FakeChannel(self.guild, 51002, "ticket-0002")
        )
        open_ticket_id = app.db.create_ticket(
            GUILD_A, 1, open_channel.id, panel_id, OPENER_ID
        )
        closed_ticket_id = app.db.create_ticket(
            GUILD_A, 2, closed_channel.id, panel_id, OPENER_ID
        )
        claimed_ticket_id = app.db.create_ticket(
            GUILD_A, 3, claimed_channel.id, panel_id, OPENER_ID
        )
        deleted_ticket_id = app.db.create_ticket(
            GUILD_A, 4, 51999, panel_id, OPENER_ID
        )
        app.db.close_ticket(closed_ticket_id, STAFF_ID)
        app.db.claim_ticket(closed_ticket_id, SUPPORT_ID)
        app.db.claim_ticket(claimed_ticket_id, SUPPORT_ID)
        bot = FakeBot(self.guild)

        registered = asyncio.run(app.tickets.register_ticket_views(bot))
        panel_views = [
            view
            for view in bot.added_views
            if isinstance(view, app.tickets.TicketPanelView)
        ]
        control_views = [
            view
            for view in bot.added_views
            if isinstance(view, app.tickets.TicketControlView)
        ]

        self.assertEqual(registered, 4)
        self.assertEqual(len(panel_views), 1)
        panel_view = panel_views[0]
        self.assertEqual(panel_view.panel_id, panel_id)
        self.assertEqual(panel_view.open_button.label, "Get Help")
        self.assertEqual(
            panel_view.open_button.custom_id, f"ticket_open:{panel_id}"
        )
        self.assertEqual(
            {view.ticket_id for view in control_views},
            {open_ticket_id, closed_ticket_id, claimed_ticket_id},
        )
        self.assertNotIn(
            deleted_ticket_id, {view.ticket_id for view in control_views}
        )
        views_by_id = {view.ticket_id: view for view in control_views}

        open_view = views_by_id[open_ticket_id]
        self.assertEqual(open_view.status, "open")
        self.assertIsNone(open_view.claimed_by)
        self.assertEqual(open_view.close_button.label, "Close Ticket")
        self.assertEqual(
            open_view.close_button.custom_id,
            f"ticket_close:{open_ticket_id}",
        )
        self.assertEqual(open_view.claim_button.label, "Claim")

        claimed_view = views_by_id[claimed_ticket_id]
        self.assertEqual(claimed_view.status, "open")
        self.assertEqual(claimed_view.claimed_by, SUPPORT_ID)
        self.assertEqual(claimed_view.claim_button.label, "Unclaim")
        self.assertEqual(claimed_view.close_button.label, "Close Ticket")

        closed_view = views_by_id[closed_ticket_id]
        self.assertEqual(closed_view.status, "closed")
        self.assertEqual(closed_view.claimed_by, SUPPORT_ID)
        self.assertEqual(closed_view.close_button.label, "Reopen Ticket")
        self.assertEqual(
            closed_view.close_button.custom_id,
            f"ticket_reopen:{closed_ticket_id}",
        )
        self.assertEqual(closed_view.claim_button.label, "Unclaim")

        added_before = len(bot.added_views)
        registered_again = asyncio.run(
            app.tickets.register_ticket_views(bot)
        )
        self.assertEqual(registered_again, 4)
        self.assertEqual(len(bot.added_views), added_before)


if __name__ == "__main__":
    unittest.main()
