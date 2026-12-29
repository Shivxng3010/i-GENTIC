"""Phase 18 offline tests for the community.tickets module (Step 1)."""

import asyncio
import os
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
    def __init__(self, message_id, jump_url):
        self.id = message_id
        self.jump_url = jump_url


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

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        message_id = self.guild.next_message_id()
        message = FakeMessage(
            message_id,
            f"https://discord.com/channels/{self.guild.id}/{self.id}/{message_id}",
        )
        self.sent.append(
            {"content": content, "kwargs": kwargs, "message": message}
        )
        return message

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
    def __init__(self, guild, user, channel, client=None):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.client = client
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

    def interaction(self, user=None, channel=None):
        return FakeInteraction(
            self.guild,
            user or self.actor,
            channel or self.panel_channel,
            client=self.bot,
        )

    def invoke(self, name, interaction, *args):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def configure(self, *, log_channel=True):
        interaction = self.interaction(self.actor, self.panel_channel)
        args = (
            self.category,
            self.support_role,
            self.log_channel if log_channel else None,
        )
        self.invoke("setup", interaction, *args)
        return interaction

    def post_panel(self, *, button_label="Open Ticket"):
        self.configure()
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
        expected = {"/ticket setup", "/ticket panel"}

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

    def test_ticket_group_leaves_bound_and_depth_two(self):
        cog = app.bot.get_cog("TicketsCog")
        self.assertIsNotNone(cog)
        self.assertIsNotNone(self.group)
        self.assertIsNone(self.group.default_permissions)
        self.assertEqual(
            {command.name for command in self.group.commands},
            {"setup", "panel"},
        )

        for command in self.group.walk_commands():
            if isinstance(command, app_commands.Command):
                self.assertEqual(len(command.qualified_name.split()), 2)
                self.assertIsNotNone(command.binding)
                self.assertIs(command.binding, cog, command.qualified_name)


class TestTicketDatabase(TicketsTestCase):
    def test_migrations_create_expected_columns(self):
        expected = {
            "ticket_settings": {
                "guild_id",
                "category_id",
                "support_role_id",
                "log_channel_id",
                "ticket_counter",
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
            },
        }
        conn = app.db_connect()

        for table, columns in expected.items():
            actual = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            self.assertEqual(actual, columns, table)

        conn.close()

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

        self.assertEqual(app.db.increment_ticket_counter(GUILD_A), 1)
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
                log_channel_id=None,
            )
        )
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
        _, panel_view, _ = self.post_panel()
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


class TestTicketControls(TicketsTestCase):
    def test_close_permissions_double_close_guard_and_log(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)

        unauthorized = self.interaction(self.outsider, channel)
        asyncio.run(control_view.close_button.callback(unauthorized))

        self.assertIn("Only the ticket opener", self.texts(unauthorized))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(channel.set_permissions_calls, [])

        close_interaction = self.interaction(self.opener, channel)
        asyncio.run(control_view.close_button.callback(close_interaction))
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
        edit_kwargs = close_interaction.response.edits[-1][1]
        self.assertIn("Closed", edit_kwargs["embed"].title)
        self.assertIn(self.opener.mention, edit_kwargs["embed"].description)
        self.assertTrue(control_view.close_button.disabled)
        self.assertIn("Ticket closed", self.latest_embed(self.log_channel).title)

        log_count = len(self.log_channel.sent)
        permission_count = len(channel.set_permissions_calls)
        edit_count = len(close_interaction.response.edits)
        second = self.interaction(self.opener, channel)
        asyncio.run(control_view.close_button.callback(second))

        self.assertIn("already closed", self.texts(second).lower())
        self.assertEqual(len(self.log_channel.sent), log_count)
        self.assertEqual(len(channel.set_permissions_calls), permission_count)
        self.assertEqual(len(second.response.edits), 0)
        self.assertEqual(len(close_interaction.response.edits), edit_count)

    def test_close_allows_support_role_and_manage_channels_staff(self):
        _, panel_view, _ = self.post_panel()
        first, channel_a, view_a, _, _ = self.open_ticket(panel_view)
        asyncio.run(
            view_a.close_button.callback(self.interaction(self.support, channel_a))
        )
        self.assertEqual(app.db.get_ticket(first.ticket_id).closed_by, SUPPORT_ID)

        second, channel_b, view_b, _, _ = self.open_ticket(panel_view)
        asyncio.run(
            view_b.close_button.callback(self.interaction(self.staff, channel_b))
        )
        self.assertEqual(app.db.get_ticket(second.ticket_id).closed_by, STAFF_ID)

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
        _, panel_view, _ = self.post_panel()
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

        _, panel_view, _ = self.post_panel()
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
        closed_channel = self.guild.add_channel(
            FakeChannel(self.guild, 51002, "ticket-0002")
        )
        open_ticket_id = app.db.create_ticket(
            GUILD_A, 1, open_channel.id, panel_id, OPENER_ID
        )
        closed_ticket_id = app.db.create_ticket(
            GUILD_A, 2, closed_channel.id, panel_id, OPENER_ID
        )
        deleted_ticket_id = app.db.create_ticket(
            GUILD_A, 3, 51999, panel_id, OPENER_ID
        )
        app.db.close_ticket(closed_ticket_id, STAFF_ID)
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

        self.assertEqual(registered, 3)
        self.assertEqual(len(panel_views), 1)
        panel_view = panel_views[0]
        self.assertEqual(panel_view.panel_id, panel_id)
        self.assertEqual(panel_view.open_button.label, "Get Help")
        self.assertEqual(
            panel_view.open_button.custom_id, f"ticket_open:{panel_id}"
        )
        self.assertEqual(
            {view.ticket_id for view in control_views},
            {open_ticket_id, closed_ticket_id},
        )
        self.assertNotIn(
            deleted_ticket_id, {view.ticket_id for view in control_views}
        )

        added_before = len(bot.added_views)
        registered_again = asyncio.run(
            app.tickets.register_ticket_views(bot)
        )
        self.assertEqual(registered_again, 3)
        self.assertEqual(len(bot.added_views), added_before)


if __name__ == "__main__":
    unittest.main()
