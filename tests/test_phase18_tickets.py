"""Phase 18 offline tests for the community.tickets module (Step 1)."""

import asyncio
import datetime
import io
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
CUSTOM_CATEGORY_ID = 180000000000005004
SUPPORT_ROLE_ID = 18101
CUSTOM_SUPPORT_ROLE_ID = 18102
CUSTOM_SUPPORT_ID = 18206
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
        self.dm_messages = []
        self.dm_error = None

    def get_role(self, role_id):
        for role in self.roles:
            if getattr(role, "id", None) == role_id:
                return role

        return None

    async def send(self, content=None, **kwargs):
        if self.dm_error is not None:
            raise self.dm_error

        self.dm_messages.append((content, kwargs))
        return None


class FakeMessage:
    def __init__(self, message_id, jump_url, *, embed=None):
        self.id = message_id
        self.jump_url = jump_url
        self.embeds = [embed] if embed is not None else []
        self.edits = []
        self.edit_error = None
        self.view = None

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error

        self.edits.append(kwargs)

        if "embed" in kwargs:
            embed = kwargs["embed"]
            self.embeds = [embed] if embed is not None else []

        if "view" in kwargs:
            self.view = kwargs.get("view")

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
        self.messages = {}
        self.fetch_error = None
        self.fetch_message_calls = []
        self.history_messages = []
        self.history_calls = []
        self.history_error = None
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
        message.view = kwargs.get("view")
        self.messages[message_id] = message
        self.sent.append(
            {"content": content, "kwargs": kwargs, "message": message}
        )
        return message

    def history(self, *, limit=None, oldest_first=None, **kwargs):
        self.history_calls.append(
            {
                "limit": limit,
                "oldest_first": oldest_first,
                "kwargs": kwargs,
            }
        )

        if self.history_error is not None:
            raise self.history_error

        messages = list(self.history_messages)

        if oldest_first is False:
            messages = list(reversed(messages))

        if limit is not None:
            messages = messages[: max(0, int(limit))]

        async def iterator():
            for message in messages:
                yield message

        return iterator()

    async def fetch_message(self, message_id):
        self.fetch_message_calls.append(message_id)

        if self.fetch_error is not None:
            raise self.fetch_error

        message = self.messages.get(message_id)

        if message is None:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"),
                "Unknown Message",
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
        self.modals = []
        self.deferred = False
        self.events = events if events is not None else []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.messages.append((content, kwargs))
        self.events.append(("response.send_message", content))

    async def edit_message(self, content=None, **kwargs):
        self.done = True
        self.edits.append((content, kwargs))
        self.events.append(("response.edit_message", content))

    async def send_modal(self, modal):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.modals.append(modal)
        self.events.append(("response.send_modal", getattr(modal, "title", None)))

    async def defer(self, *, ephemeral=False, thinking=False):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.deferred = bool(ephemeral)
        self.events.append(("response.defer", bool(ephemeral)))


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(
        self, guild, user, channel, client=None, message=None, data=None
    ):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.client = client
        self.message = message
        self.data = data
        self.response = FakeResponse(guild.events)
        self.followup = FakeFollowup()


class FakeBot:
    def __init__(self, guild):
        self.guild = guild
        self.user = guild.me
        self.added_views = []
        self.fetched_users = {}
        self.fetch_user_calls = []
        self.fetch_user_error = None

    def get_channel(self, channel_id):
        return self.guild.get_channel(channel_id)

    def add_view(self, view):
        self.added_views.append(view)

    async def fetch_user(self, user_id):
        self.fetch_user_calls.append(user_id)

        if self.fetch_user_error is not None:
            raise self.fetch_user_error

        if user_id in self.fetched_users:
            return self.fetched_users[user_id]

        member = self.guild.get_member(user_id)

        if member is not None:
            return member

        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "Unknown User",
        )


def reset_all():
    conn = app.db_connect()

    for table in (
        "ticket_transcripts",
        "ticket_blacklist",
        "tickets",
        "ticket_panel_categories",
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


def make_discord_user(
    user_id,
    name,
    *,
    display_name=None,
    bot=False,
    avatar_url=None,
):
    avatar = SimpleNamespace(url=avatar_url) if avatar_url else None
    return SimpleNamespace(
        id=user_id,
        name=name,
        display_name=display_name or name,
        bot=bot,
        display_avatar=avatar,
        avatar=avatar,
    )


def make_transcript_message(
    message_id,
    *,
    content="",
    author=None,
    created_at=None,
    embeds=None,
    attachments=None,
    stickers=None,
    reference=None,
):
    return SimpleNamespace(
        id=message_id,
        content=content,
        author=author or make_discord_user(OPENER_ID, "opener"),
        created_at=created_at
        or datetime.datetime(
            2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc
        ),
        embeds=list(embeds or []),
        attachments=list(attachments or []),
        stickers=list(stickers or []),
        reference=reference,
    )


def make_transcript_ticket(**overrides):
    values = {
        "ticket_id": 77,
        "guild_id": GUILD_A,
        "ticket_number": 12,
        "channel_id": 88001,
        "panel_id": 1,
        "opener_id": OPENER_ID,
        "status": "closed",
        "created_at": "2026-01-02T03:04:05+00:00",
        "closed_at": "2026-01-02T04:05:06+00:00",
        "closed_by": SUPPORT_ID,
        "claimed_by": SUPPORT_ID,
        "claimed_at": None,
        "category_label": "Billing",
        "subject": "Refund request",
        "details": "Please check invoice 42",
        "support_role_id": SUPPORT_ROLE_ID,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def read_upload(file):
    fp = file.fp
    fp.seek(0)
    data = fp.read()
    fp.seek(0)
    return data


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

    def interaction(self, user=None, channel=None, message=None, data=None):
        return FakeInteraction(
            self.guild,
            user or self.actor,
            channel or self.panel_channel,
            client=self.bot,
            message=message,
            data=data,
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

    def invoke_category(self, name, interaction, *args, **kwargs):
        subgroup = self.group.get_command("category")
        self.assertIsNotNone(subgroup, "category")
        command = subgroup.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(
            command.callback(self.cog, interaction, *args, **kwargs)
        )
        return interaction

    def configure(
        self,
        *,
        log_channel=True,
        max_open_per_user=None,
        dm_transcripts=None,
    ):
        interaction = self.interaction(self.actor, self.panel_channel)
        self.invoke(
            "setup",
            interaction,
            self.category,
            self.support_role,
            self.log_channel if log_channel else None,
            max_open_per_user,
            dm_transcripts,
        )
        return interaction

    def post_panel(
        self,
        *,
        button_label="Open Ticket",
        max_open_per_user=None,
        style=None,
    ):
        self.configure(max_open_per_user=max_open_per_user)
        interaction = self.interaction(self.actor, self.panel_channel)
        args = [
            self.panel_channel,
            "Support Tickets",
            "Click below and our team will help you.",
            button_label,
        ]

        if style is not None:
            args.append(style)

        self.invoke("panel", interaction, *args)
        panel = app.db.list_ticket_panels(GUILD_A)[-1]
        view = self.panel_channel.sent[-1]["kwargs"]["view"]
        return panel, view, interaction

    def add_category(self, panel_id, label, **overrides):
        params = {
            "description": None,
            "emoji": None,
            "discord_category": None,
            "support_role": None,
            "prefix": None,
            "ask_form": True,
            "subject_label": None,
            "details_label": None,
        }
        params.update(overrides)
        before = len(app.db.list_ticket_panel_categories(panel_id))
        interaction = self.interaction(self.actor, self.panel_channel)
        self.invoke_category(
            "add", interaction, panel_id, label, **params
        )
        entries = app.db.list_ticket_panel_categories(panel_id)
        added = entries[-1] if len(entries) > before else None
        return added, interaction

    def live_panel_view(self, panel):
        message = self.panel_channel.messages[panel.message_id]
        return message.view, message

    def open_from_category(self, panel, entry, user=None):
        view, _ = self.live_panel_view(panel)
        interaction = self.interaction(user or self.opener, self.panel_channel)

        if view.category_select is not None:
            interaction.data = {"values": [str(entry.category_entry_id)]}
            asyncio.run(view.category_select.callback(interaction))
        else:
            button = button_for(
                view, f"ticket_cat_btn:{entry.category_entry_id}"
            )
            asyncio.run(button.callback(interaction))

        return interaction

    def open_modal(self, panel, entry, user=None):
        interaction = self.open_from_category(panel, entry, user=user)

        if not interaction.response.modals:
            raise AssertionError(
                "modal was not opened: " + self.texts(interaction)
            )

        return interaction.response.modals[0]

    def submit_modal(self, modal, user=None, values=None):
        interaction = self.interaction(user or self.opener, self.panel_channel)
        subject, details = values or ("Test subject", "Test details")

        if subject is not None:
            modal.subject._value = subject

        if details is not None:
            modal.details._value = details

        start = len(self.guild.events)
        asyncio.run(modal.on_submit(interaction))
        return interaction, self.guild.events[start:]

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
            "/ticket transcript",
            "/ticket category add",
            "/ticket category list",
            "/ticket category remove",
            "/ticket category style",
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
            {
                "setup",
                "panel",
                "add",
                "remove",
                "rename",
                "transcript",
                "category",
                "blacklist",
            },
        )
        blacklist = self.group.get_command("blacklist")
        self.assertIsNotNone(blacklist)
        self.assertEqual(
            {command.name for command in blacklist.commands},
            {"add", "remove", "list"},
        )
        category = self.group.get_command("category")
        self.assertIsNotNone(category)
        self.assertEqual(
            {command.name for command in category.commands},
            {"add", "list", "remove", "style"},
        )

        expected = {
            "ticket setup",
            "ticket panel",
            "ticket add",
            "ticket remove",
            "ticket rename",
            "ticket transcript",
            "ticket category add",
            "ticket category list",
            "ticket category remove",
            "ticket category style",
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
            "/ticket transcript",
            "/ticket category add",
            "/ticket category list",
            "/ticket category remove",
            "/ticket category style",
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
                "dm_transcripts",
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
                "panel_style",
            },
            "ticket_panel_categories": {
                "category_entry_id",
                "panel_id",
                "guild_id",
                "label",
                "description",
                "emoji",
                "target_category_id",
                "support_role_id",
                "channel_prefix",
                "enable_modal",
                "subject_label",
                "details_label",
                "sort_order",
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
                "category_label",
                "subject",
                "details",
                "support_role_id",
            },
            "ticket_blacklist": {
                "guild_id",
                "user_id",
                "reason",
                "added_by",
                "added_at",
            },
            "ticket_transcripts": {
                "transcript_id",
                "ticket_id",
                "guild_id",
                "channel_id",
                "message_count",
                "truncated",
                "generated_by",
                "trigger_type",
                "log_channel_id",
                "log_message_id",
                "dm_sent",
                "created_at",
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

    def test_step2_to_step3_migration_is_idempotent(self):
        legacy_path = os.path.join(TMP_DIR, "legacy_step2.db")

        if os.path.exists(legacy_path):
            os.remove(legacy_path)

        conn = sqlite3.connect(legacy_path)

        try:
            conn.execute(
                "CREATE TABLE ticket_settings ("
                "guild_id INTEGER PRIMARY KEY, category_id INTEGER, "
                "support_role_id INTEGER, log_channel_id INTEGER, "
                "ticket_counter INTEGER NOT NULL DEFAULT 0, "
                "max_open_per_user INTEGER DEFAULT 1, "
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
                "created_at TEXT NOT NULL, closed_at TEXT, closed_by INTEGER, "
                "claimed_by INTEGER, claimed_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE ticket_blacklist ("
                "guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
                "reason TEXT, added_by INTEGER, added_at TEXT NOT NULL, "
                "PRIMARY KEY (guild_id, user_id))"
            )
            conn.execute(
                "INSERT INTO ticket_settings VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    GUILD_A,
                    CATEGORY_ID,
                    SUPPORT_ROLE_ID,
                    LOG_CHANNEL_ID,
                    4,
                    3,
                    "old",
                ),
            )
            conn.execute(
                "INSERT INTO ticket_panels (guild_id, channel_id, message_id, "
                "title, description, button_label, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (GUILD_A, PANEL_CHANNEL_ID, 11, "Old", "Old panel", "Open", 1, "old"),
            )
            conn.execute(
                "INSERT INTO tickets (guild_id, ticket_number, channel_id, "
                "panel_id, opener_id, status, created_at, claimed_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (GUILD_A, 4, 50004, 1, OPENER_ID, "open", "old", SUPPORT_ID),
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
                panel_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(ticket_panels)"
                    ).fetchall()
                }
                ticket_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(tickets)"
                    ).fetchall()
                }
                category_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(ticket_panel_categories)"
                    ).fetchall()
                }
                panel_row = conn.execute(
                    "SELECT button_label, panel_style "
                    "FROM ticket_panels WHERE panel_id = 1"
                ).fetchone()
                ticket_row = conn.execute(
                    "SELECT ticket_number, claimed_by, category_label, "
                    "subject, details, support_role_id "
                    "FROM tickets WHERE ticket_number = 4"
                ).fetchone()
                category_count = conn.execute(
                    "SELECT COUNT(*) FROM ticket_panel_categories"
                ).fetchone()[0]
            finally:
                conn.close()

            panel = app.db.get_ticket_panel(1)
            ticket = app.db.get_ticket_by_channel(50004)
        finally:
            app.db._config.DB_PATH = old_path

        self.assertIn("panel_style", panel_columns)
        self.assertTrue(
            {
                "category_label",
                "subject",
                "details",
                "support_role_id",
            }.issubset(ticket_columns)
        )
        self.assertEqual(
            category_columns,
            {
                "category_entry_id",
                "panel_id",
                "guild_id",
                "label",
                "description",
                "emoji",
                "target_category_id",
                "support_role_id",
                "channel_prefix",
                "enable_modal",
                "subject_label",
                "details_label",
                "sort_order",
                "created_at",
            },
        )
        self.assertEqual(panel_row, ("Open", "button"))
        self.assertEqual(ticket_row, (4, SUPPORT_ID, None, None, None, None))
        self.assertEqual(category_count, 0)
        self.assertEqual(panel.panel_style, "button")
        self.assertEqual(ticket.claimed_by, SUPPORT_ID)
        self.assertIsNone(ticket.category_label)
        self.assertIsNone(ticket.support_role_id)

    def test_step3_to_step4_migration_is_idempotent(self):
        legacy_path = os.path.join(TMP_DIR, "legacy_step3.db")

        if os.path.exists(legacy_path):
            os.remove(legacy_path)

        conn = sqlite3.connect(legacy_path)

        try:
            conn.execute(
                "CREATE TABLE ticket_settings ("
                "guild_id INTEGER PRIMARY KEY, category_id INTEGER, "
                "support_role_id INTEGER, log_channel_id INTEGER, "
                "ticket_counter INTEGER NOT NULL DEFAULT 0, "
                "max_open_per_user INTEGER DEFAULT 1, "
                "updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE tickets ("
                "ticket_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "guild_id INTEGER NOT NULL, ticket_number INTEGER NOT NULL, "
                "channel_id INTEGER NOT NULL UNIQUE, panel_id INTEGER, "
                "opener_id INTEGER NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'open' "
                "CHECK (status IN ('open', 'closed')), "
                "created_at TEXT NOT NULL, closed_at TEXT, closed_by INTEGER, "
                "claimed_by INTEGER, claimed_at TEXT, category_label TEXT, "
                "subject TEXT, details TEXT, support_role_id INTEGER)"
            )
            conn.execute(
                "INSERT INTO ticket_settings VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    GUILD_A,
                    CATEGORY_ID,
                    SUPPORT_ROLE_ID,
                    LOG_CHANNEL_ID,
                    4,
                    3,
                    "old",
                ),
            )
            conn.execute(
                "INSERT INTO tickets (guild_id, ticket_number, channel_id, "
                "panel_id, opener_id, status, created_at, subject) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (GUILD_A, 4, 50004, 1, OPENER_ID, "closed", "old", "Old case"),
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
                transcript_columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(ticket_transcripts)"
                    ).fetchall()
                }
                indexes = conn.execute(
                    "PRAGMA index_list(ticket_transcripts)"
                ).fetchall()
                transcript_index = next(
                    row[1]
                    for row in indexes
                    if row[1] == "idx_ticket_transcripts_ticket_created"
                )
                index_columns = [
                    row[2]
                    for row in sorted(
                        conn.execute(
                            f"PRAGMA index_info({transcript_index})"
                        ).fetchall(),
                        key=lambda row: row[0],
                    )
                ]
                settings_row = conn.execute(
                    "SELECT ticket_counter, max_open_per_user, dm_transcripts "
                    "FROM ticket_settings WHERE guild_id = ?",
                    (GUILD_A,),
                ).fetchone()
                ticket_row = conn.execute(
                    "SELECT ticket_number, status, subject FROM tickets"
                ).fetchone()
            finally:
                conn.close()
        finally:
            app.db._config.DB_PATH = old_path

        self.assertIn("dm_transcripts", settings_columns)
        self.assertEqual(
            transcript_columns,
            {
                "transcript_id",
                "ticket_id",
                "guild_id",
                "channel_id",
                "message_count",
                "truncated",
                "generated_by",
                "trigger_type",
                "log_channel_id",
                "log_message_id",
                "dm_sent",
                "created_at",
            },
        )
        self.assertEqual(index_columns, ["ticket_id", "created_at"])
        self.assertEqual(settings_row, (4, 3, 1))
        self.assertEqual(ticket_row, (4, "closed", "Old case"))

    def test_transcript_db_helpers_and_dm_transcripts_preservation(self):
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
                log_channel_id=LOG_CHANNEL_ID,
                dm_transcripts=False,
            )
        )
        self.assertFalse(app.db.get_ticket_settings(GUILD_A).dm_transcripts)

        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
                log_channel_id=LOG_CHANNEL_ID,
            )
        )
        self.assertFalse(app.db.get_ticket_settings(GUILD_A).dm_transcripts)

        fresh_guild = GUILD_B
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=fresh_guild,
                category_id=CATEGORY_ID,
                support_role_id=SUPPORT_ROLE_ID,
            )
        )
        self.assertTrue(app.db.get_ticket_settings(fresh_guild).dm_transcripts)

        ticket_id = app.db.create_ticket(
            GUILD_A,
            9,
            70009,
            1,
            OPENER_ID,
            status="closed",
            category_label="General",
            subject="Subject",
            details="Details",
        )
        with self.assertRaises(ValueError):
            app.db.create_ticket_transcript(
                ticket_id, GUILD_A, 70009, 1, trigger_type="bogus"
            )
        with self.assertRaises(ValueError):
            app.db.create_ticket_transcript(
                ticket_id, GUILD_A, 70009, -1, trigger_type="close"
            )

        first_id = app.db.create_ticket_transcript(
            ticket_id,
            GUILD_A,
            70009,
            5,
            truncated=True,
            generated_by=SUPPORT_ID,
            trigger_type="manual",
            log_channel_id=LOG_CHANNEL_ID,
            log_message_id=99001,
            dm_sent=False,
        )
        second_id = app.db.create_ticket_transcript(
            ticket_id,
            GUILD_A,
            70009,
            2,
            generated_by=OPENER_ID,
            trigger_type="close",
            dm_sent=True,
        )
        first = app.db.get_ticket_transcript(first_id)
        second = app.db.get_ticket_transcript(second_id)

        self.assertEqual(first.ticket_id, ticket_id)
        self.assertEqual(first.guild_id, GUILD_A)
        self.assertEqual(first.channel_id, 70009)
        self.assertEqual(first.message_count, 5)
        self.assertTrue(first.truncated)
        self.assertEqual(first.generated_by, SUPPORT_ID)
        self.assertEqual(first.trigger_type, "manual")
        self.assertEqual(first.log_channel_id, LOG_CHANNEL_ID)
        self.assertEqual(first.log_message_id, 99001)
        self.assertFalse(first.dm_sent)
        self.assertTrue(first.created_at)
        self.assertEqual(second.message_count, 2)
        self.assertFalse(second.truncated)
        self.assertEqual(second.trigger_type, "close")
        self.assertIsNone(second.log_channel_id)
        self.assertIsNone(second.log_message_id)
        self.assertTrue(second.dm_sent)

        transcripts = app.db.list_ticket_transcripts(ticket_id)
        self.assertEqual(
            [item.transcript_id for item in transcripts],
            [first_id, second_id],
        )
        self.assertEqual(
            app.db.get_latest_ticket_transcript(ticket_id).transcript_id,
            second_id,
        )
        self.assertIsNone(app.db.get_ticket_transcript(999999))
        self.assertEqual(app.db.list_ticket_transcripts(999999), [])
        self.assertIsNone(app.db.get_latest_ticket_transcript(999999))

    def test_panel_category_crud_ordering_and_cleanup(self):
        panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            9001,
            "Support",
            "Need help?",
            "Open Ticket",
            ACTOR_ID,
            "dropdown",
        )
        panel = app.db.get_ticket_panel(panel_id)
        self.assertEqual(panel.panel_style, "dropdown")

        first_id = app.db.create_ticket_panel_category(
            panel_id,
            GUILD_A,
            "General",
            description="General help",
            emoji="🎫",
            target_category_id=CATEGORY_ID,
            support_role_id=SUPPORT_ROLE_ID,
            channel_prefix="General Help!!",
            enable_modal=False,
            subject_label="Topic",
            details_label="Explain",
        )
        second_id = app.db.create_ticket_panel_category(
            panel_id,
            GUILD_A,
            "Billing",
        )
        entries = app.db.list_ticket_panel_categories(panel_id)

        self.assertEqual(
            [entry.category_entry_id for entry in entries],
            [first_id, second_id],
        )
        first = app.db.get_ticket_panel_category(first_id)
        self.assertEqual(first.label, "General")
        self.assertEqual(first.description, "General help")
        self.assertEqual(first.emoji, "🎫")
        self.assertEqual(first.target_category_id, CATEGORY_ID)
        self.assertEqual(first.support_role_id, SUPPORT_ROLE_ID)
        self.assertEqual(first.channel_prefix, "general-help")
        self.assertFalse(first.enable_modal)
        self.assertEqual(first.subject_label, "Topic")
        self.assertEqual(first.details_label, "Explain")
        self.assertEqual(first.sort_order, 0)
        self.assertEqual(
            app.db.get_ticket_panel_category(second_id).sort_order, 1
        )
        self.assertTrue(app.db.update_ticket_panel_style(panel_id, "button"))
        self.assertEqual(app.db.get_ticket_panel(panel_id).panel_style, "button")
        self.assertFalse(app.db.update_ticket_panel_style(9999, "button"))

        with self.assertRaises(ValueError):
            app.db.update_ticket_panel_style(panel_id, "invalid")

        with self.assertRaises(ValueError):
            app.db.create_ticket_panel_category(panel_id, GUILD_A, "")
        with self.assertRaises(ValueError):
            app.db.create_ticket_panel_category(
                panel_id, GUILD_A, "x" * 81
            )
        with self.assertRaises(ValueError):
            app.db.create_ticket_panel_category(
                panel_id, GUILD_A, "Too long", description="d" * 101
            )

        self.assertTrue(app.db.delete_ticket_panel_category(first_id))
        self.assertFalse(app.db.delete_ticket_panel_category(first_id))
        self.assertEqual(
            [
                entry.category_entry_id
                for entry in app.db.list_ticket_panel_categories(panel_id)
            ],
            [second_id],
        )
        self.assertTrue(app.db.delete_ticket_panel(panel_id))
        self.assertEqual(app.db.list_ticket_panel_categories(panel_id), [])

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


class TestTicketCategoryAdminCommands(TicketsTestCase):
    def test_category_commands_are_admin_only_and_ephemeral(self):
        panel, _, _ = self.post_panel()
        add = self.interaction(self.support, self.panel_channel)
        self.invoke_category("add", add, panel.panel_id, "General")
        self.assertIn("Manage Server", self.texts(add))
        self.assertEqual(app.db.list_ticket_panel_categories(panel.panel_id), [])
        self.assertTrue(add.response.messages[0][1]["ephemeral"])

        for name, args in (
            ("list", ()),
            ("remove", (123,)),
            ("style", (panel.panel_id, "dropdown")),
        ):
            blocked = self.interaction(self.support, self.panel_channel)
            self.invoke_category(name, blocked, *args)
            self.assertIn("Manage Server", self.texts(blocked))
            self.assertTrue(blocked.response.messages[0][1]["ephemeral"])

        self.assertEqual(
            app.db.get_ticket_panel(panel.panel_id).panel_style, "button"
        )

    def test_add_validates_inputs_and_sanitizes_prefix(self):
        panel, _, _ = self.post_panel(style="button")

        for bad_emoji in ("not-an-emoji", "<:bad:123>", "abc"):
            entry, interaction = self.add_category(
                panel.panel_id, "Bad", emoji=bad_emoji
            )
            self.assertIsNone(entry)
            self.assertIn("emoji", self.texts(interaction).lower())
            self.assertTrue(
                interaction.response.messages[0][1]["ephemeral"]
            )

        too_long_label, interaction = self.add_category(
            panel.panel_id, "x" * 81
        )
        self.assertIsNone(too_long_label)
        self.assertIn("80", self.texts(interaction))

        too_long_description, interaction = self.add_category(
            panel.panel_id, "Long desc", description="d" * 101
        )
        self.assertIsNone(too_long_description)
        self.assertIn("100", self.texts(interaction))

        missing_panel, interaction = self.add_category(999999, "Ghost")
        self.assertIsNone(missing_panel)
        self.assertIn("not found", self.texts(interaction).lower())

        other_guild_category = FakeCategory(
            FakeGuild(GUILD_B), CUSTOM_CATEGORY_ID
        )
        cross_guild, interaction = self.add_category(
            panel.panel_id,
            "Cross",
            discord_category=other_guild_category,
        )
        self.assertIsNone(cross_guild)
        self.assertIn("another server", self.texts(interaction))

        entry, interaction = self.add_category(
            panel.panel_id,
            "  Billing  ",
            description="  Pay bills  ",
            emoji="💳",
            prefix="  Billing Team!!  ",
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry.label, "Billing")
        self.assertEqual(entry.description, "Pay bills")
        self.assertEqual(entry.emoji, "💳")
        self.assertEqual(entry.channel_prefix, "billing-team")
        self.assertTrue(entry.enable_modal)
        self.assertIsNone(entry.target_category_id)
        self.assertIsNone(entry.support_role_id)
        self.assertEqual(entry.subject_label, "Subject")
        self.assertEqual(entry.details_label, "Details")
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertIn(f"`{entry.category_entry_id}`", self.texts(interaction))

        fallback_prefix, _ = self.add_category(
            panel.panel_id, "Fallback", prefix="!!!"
        )
        self.assertEqual(fallback_prefix.channel_prefix, "ticket")

    def test_limits_and_style_switch_refresh_live_panel(self):
        panel, _, _ = self.post_panel(style="button")

        for index in range(5):
            entry, interaction = self.add_category(
                panel.panel_id, f"Cat {index}"
            )
            self.assertIsNotNone(entry)
            self.assertTrue(
                interaction.response.messages[0][1]["ephemeral"]
            )
            view, _ = self.live_panel_view(panel)
            self.assertEqual(len(view.category_buttons), index + 1)

        blocked, interaction = self.add_category(panel.panel_id, "Cat 5")
        self.assertIsNone(blocked)
        self.assertIn("at most 5", self.texts(interaction))
        self.assertIn("dropdown", self.texts(interaction).lower())
        self.assertEqual(
            len(app.db.list_ticket_panel_categories(panel.panel_id)), 5
        )

        switch = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("style", switch, panel.panel_id, "dropdown")
        self.assertIn("dropdown", self.texts(switch))
        self.assertEqual(
            app.db.get_ticket_panel(panel.panel_id).panel_style, "dropdown"
        )
        view, message = self.live_panel_view(panel)
        self.assertIsNotNone(view.category_select)
        self.assertEqual(
            view.category_select.custom_id,
            f"ticket_cat_select:{panel.panel_id}",
        )
        self.assertEqual(len(view.category_select.options), 5)
        self.assertGreaterEqual(len(message.edits), 6)

        added, interaction = self.add_category(panel.panel_id, "Cat 5")
        self.assertIsNotNone(added)

        for index in range(6, 25):
            app.db.create_ticket_panel_category(
                panel.panel_id, GUILD_A, f"Cat {index}"
            )

        refreshed = app.tickets._build_ticket_panel_view(
            app.db.get_ticket_panel(panel.panel_id)
        )
        self.assertEqual(len(refreshed.category_select.options), 25)

        overflow, interaction = self.add_category(
            panel.panel_id, "Cat 25"
        )
        self.assertIsNone(overflow)
        self.assertIn("at most 25", self.texts(interaction))
        self.assertEqual(
            len(app.db.list_ticket_panel_categories(panel.panel_id)), 25
        )

        reject_button = self.interaction(self.actor, self.panel_channel)
        self.invoke_category(
            "style", reject_button, panel.panel_id, "button"
        )
        self.assertIn("at most 5", self.texts(reject_button))
        self.assertEqual(
            app.db.get_ticket_panel(panel.panel_id).panel_style, "dropdown"
        )

        missing = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("style", missing, 999999, "button")
        self.assertIn("not found", self.texts(missing).lower())

    def test_remove_refreshes_live_panel_and_restores_legacy_button(self):
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(panel.panel_id, "General")
        view, _ = self.live_panel_view(panel)
        self.assertEqual(len(view.category_buttons), 1)

        removed = self.interaction(self.actor, self.panel_channel)
        self.invoke_category(
            "remove", removed, entry.category_entry_id
        )
        text = self.texts(removed)
        self.assertIn("Removed ticket category", text)
        self.assertIn("legacy single-button", text)
        self.assertTrue(removed.response.messages[0][1]["ephemeral"])
        self.assertEqual(
            app.db.list_ticket_panel_categories(panel.panel_id), []
        )
        view, _ = self.live_panel_view(panel)
        self.assertEqual(view.category_buttons, [])
        self.assertIsNotNone(view.open_button)
        self.assertEqual(
            view.open_button.custom_id, f"ticket_open:{panel.panel_id}"
        )

        missing = self.interaction(self.actor, self.panel_channel)
        self.invoke_category(
            "remove", missing, entry.category_entry_id
        )
        self.assertIn("not found", self.texts(missing).lower())

        dropdown_panel, _, _ = self.post_panel(style="dropdown")
        self.assertEqual(
            self.live_panel_view(dropdown_panel)[0].open_button.custom_id,
            f"ticket_open:{dropdown_panel.panel_id}",
        )

    def test_live_panel_refresh_handles_fetch_and_edit_errors(self):
        panel, _, _ = self.post_panel(style="button")
        self.panel_channel.fetch_error = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "Unknown Message",
        )

        entry, interaction = self.add_category(panel.panel_id, "First")
        self.assertIsNotNone(entry)
        self.assertIn("could not be refreshed", self.texts(interaction))

        self.panel_channel.fetch_error = None
        message = self.panel_channel.messages[panel.message_id]
        message.edit_error = discord.HTTPException(
            SimpleNamespace(status=500, reason="Server Error"),
            "HTTP error",
        )
        second, interaction = self.add_category(panel.panel_id, "Second")
        self.assertIsNotNone(second)
        self.assertIn("could not be refreshed", self.texts(interaction))

    def test_category_list_defaults_filter_and_pagination(self):
        panel, _, _ = self.post_panel(style="dropdown")
        custom_category = self.guild.add_channel(
            FakeCategory(self.guild, CUSTOM_CATEGORY_ID)
        )
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        first, _ = self.add_category(panel.panel_id, "General")
        second, _ = self.add_category(
            panel.panel_id,
            "Billing",
            discord_category=custom_category,
            support_role=custom_role,
            prefix="billing",
            ask_form=False,
        )

        listed = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("list", listed)
        message = listed.response.messages[0]
        self.assertTrue(message[1]["ephemeral"])
        text = embed_text(message[1]["embed"])
        self.assertIn(str(first.category_entry_id), text)
        self.assertIn(str(second.category_entry_id), text)
        self.assertIn(f"<#{CATEGORY_ID}>", text)
        self.assertIn(self.support_role.mention, text)
        self.assertIn(f"<#{CUSTOM_CATEGORY_ID}>", text)
        self.assertIn(custom_role.mention, text)
        self.assertIn("`billing`", text)
        self.assertIn("Modal: On", text)
        self.assertIn("Modal: Off", text)
        self.assertIn(f"Panel **{panel.panel_id}**", text)

        other_panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            0,
            "Other",
            "Other panel",
            "Open",
            ACTOR_ID,
            "dropdown",
        )
        other_entry_id = app.db.create_ticket_panel_category(
            other_panel_id, GUILD_A, "Other Panel Category"
        )
        filtered = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("list", filtered, panel.panel_id)
        filtered_text = embed_text(
            filtered.response.messages[0][1]["embed"]
        )
        self.assertIn(str(first.category_entry_id), filtered_text)
        self.assertNotIn(str(other_entry_id), filtered_text)

        missing = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("list", missing, 999999)
        self.assertIn("not found", self.texts(missing).lower())

        last_entry_id = None

        for index in range(30):
            label = (
                f"Long Category {index} " + ("x" * 55)
            )[:80]
            last_entry_id = app.db.create_ticket_panel_category(
                other_panel_id,
                GUILD_A,
                label,
                description="Description " + ("y" * 80),
                channel_prefix=f"long-{index}",
            )

        paginated = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("list", paginated)
        first_page = paginated.response.messages[0]
        self.assertTrue(first_page[1]["ephemeral"])
        embeds = [first_page[1]["embed"]]
        self.assertTrue(paginated.followup.messages)

        for _, kwargs in paginated.followup.messages:
            self.assertTrue(kwargs.get("ephemeral"))
            embeds.append(kwargs["embed"])

        self.assertGreaterEqual(len(embeds), 2)
        combined = "\n".join(embed_text(embed) for embed in embeds)

        for embed in embeds:
            self.assertLessEqual(embed_total_chars(embed), 3600)
            self.assertLessEqual(len(embed), 3600)
            self.assertLessEqual(len(embed.description or ""), 4096)

        self.assertIn(str(first.category_entry_id), combined)
        self.assertIn(str(last_entry_id), combined)

        empty_panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            0,
            "Empty",
            "Empty panel",
            "Open",
            ACTOR_ID,
            "button",
        )
        empty = self.interaction(self.actor, self.panel_channel)
        self.invoke_category("list", empty, empty_panel_id)
        self.assertIn("No ticket categories", self.texts(empty))
        self.assertTrue(empty.response.messages[0][1]["ephemeral"])


class TestTicketCategoriesAndModal(TicketsTestCase):
    def test_zero_category_panels_keep_legacy_single_button(self):
        for style in (None, "dropdown"):
            panel, view, _ = self.post_panel(style=style)
            self.assertIsInstance(view, app.tickets.TicketPanelView)
            self.assertEqual(view.panel_style, style or "button")
            self.assertEqual(view.category_buttons, [])
            self.assertIsNone(view.category_select)
            self.assertEqual(view.open_button.label, "Open Ticket")
            self.assertEqual(
                view.open_button.custom_id, f"ticket_open:{panel.panel_id}"
            )

    def test_multi_button_modal_and_submit_creates_configured_ticket(self):
        custom_category = self.guild.add_channel(
            FakeCategory(self.guild, CUSTOM_CATEGORY_ID)
        )
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id,
            "Billing",
            description="Payment help",
            emoji="💳",
            discord_category=custom_category,
            support_role=custom_role,
            prefix="Billing Team!!",
        )
        self.assertIsNotNone(entry)
        view, _ = self.live_panel_view(panel)
        self.assertIsNone(view.open_button)
        self.assertIsNone(view.category_select)
        self.assertEqual(len(view.category_buttons), 1)
        button = view.category_buttons[0]
        self.assertEqual(button.label, "Billing")
        self.assertEqual(
            button.custom_id,
            f"ticket_cat_btn:{entry.category_entry_id}",
        )
        self.assertEqual(button.emoji.name, "💳")

        click = self.interaction(self.opener, self.panel_channel)
        start = len(self.guild.events)
        asyncio.run(button.callback(click))
        click_events = self.guild.events[start:]
        self.assertEqual(len(click.response.modals), 1)
        modal = click.response.modals[0]
        self.assertIsInstance(modal, app.tickets.TicketPreCreateModal)
        self.assertEqual(
            click_events[-1][0], "response.send_modal"
        )
        self.assertNotIn("response.defer", [e[0] for e in click_events])
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(custom_category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])
        self.assertEqual(modal.title, "Open Ticket - Billing")
        self.assertEqual(modal.subject.label, "Subject")
        self.assertEqual(modal.subject.style, discord.TextStyle.short)
        self.assertTrue(modal.subject.required)
        self.assertEqual(modal.subject.max_length, 100)
        self.assertEqual(modal.details.label, "Details")
        self.assertEqual(modal.details.style, discord.TextStyle.paragraph)
        self.assertTrue(modal.details.required)
        self.assertEqual(modal.details.max_length, 1000)

        submit, submit_events = self.submit_modal(
            modal,
            values=("Invoice question", "Please check invoice #42."),
        )
        self.assertEqual(submit_events[0], ("response.defer", True))
        self.assertTrue(submit.response.deferred)
        self.assertEqual(submit.response.messages, [])
        self.assertEqual(len(submit.followup.messages), 1)
        self.assertTrue(submit.followup.messages[0][1]["ephemeral"])

        ticket = app.db.list_tickets(GUILD_A)[-1]
        channel = self.guild.get_channel(ticket.channel_id)
        self.assertEqual(len(custom_category.created_channels), 1)
        self.assertEqual(
            custom_category.created_channels[0]["name"],
            "billing-team-0001",
        )
        self.assertEqual(channel.name, "billing-team-0001")
        self.assertEqual(channel.category, custom_category)
        overwrites = custom_category.created_channels[0]["overwrites"]
        self.assertIs(overwrites[custom_role].view_channel, True)
        self.assertIs(overwrites[custom_role].send_messages, True)
        self.assertNotIn(self.support_role, overwrites)
        self.assertEqual(ticket.category_label, "Billing")
        self.assertEqual(ticket.subject, "Invoice question")
        self.assertEqual(ticket.details, "Please check invoice #42.")
        self.assertEqual(ticket.support_role_id, CUSTOM_SUPPORT_ROLE_ID)
        self.assertEqual(ticket.panel_id, panel.panel_id)
        self.assertIn(channel.mention, self.texts(submit))

        welcome_embed = channel.sent[0]["kwargs"]["embed"]
        welcome_fields = {
            field.name: field.value for field in welcome_embed.fields
        }
        self.assertEqual(welcome_fields["Category"], "Billing")
        self.assertEqual(welcome_fields["Subject"], "Invoice question")
        self.assertEqual(
            welcome_fields["Details"], "Please check invoice #42."
        )
        self.assertIsInstance(
            channel.sent[0]["kwargs"]["view"], app.tickets.TicketControlView
        )
        log_text = embed_text(self.latest_embed(self.log_channel))
        self.assertIn("Billing", log_text)
        self.assertIn("Invoice question", log_text)

    def test_modal_title_and_labels_truncate_and_bad_emoji_is_ignored(self):
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id,
            "Very Long Category Label " + ("z" * 55),
            subject_label="S" * 70,
            details_label="D" * 70,
        )
        modal = self.open_modal(panel, entry)
        self.assertEqual(len(modal.title), 45)
        self.assertEqual(modal.title, ("Open Ticket - " + entry.label)[:45])
        self.assertEqual(modal.subject.label, "S" * 45)
        self.assertEqual(modal.details.label, "D" * 45)

        bad_entry_id = app.db.create_ticket_panel_category(
            panel.panel_id,
            GUILD_A,
            "Bad Emoji",
            emoji="not an emoji",
        )
        button_view = app.tickets._build_ticket_panel_view(
            app.db.get_ticket_panel(panel.panel_id)
        )
        bad_button = button_for(
            button_view, f"ticket_cat_btn:{bad_entry_id}"
        )
        self.assertIsNone(getattr(bad_button, "emoji", None))

        dropdown_panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            0,
            "Dropdown",
            "Dropdown panel",
            "Open",
            ACTOR_ID,
            "dropdown",
        )
        app.db.create_ticket_panel_category(
            dropdown_panel_id,
            GUILD_A,
            "Safe Option",
            description="Still renders",
            emoji="also not an emoji",
        )
        dropdown_view = app.tickets._build_ticket_panel_view(
            app.db.get_ticket_panel(dropdown_panel_id)
        )
        option = dropdown_view.category_select.options[0]
        self.assertEqual(option.label, "Safe Option")
        self.assertEqual(option.description, "Still renders")
        self.assertIsNone(option.emoji)

    def test_dropdown_routes_selection_and_submit_creates_ticket(self):
        panel, _, _ = self.post_panel(style="dropdown")
        first, _ = self.add_category(
            panel.panel_id,
            "General",
            description="General help",
            emoji="🎫",
            prefix="general",
        )
        second, _ = self.add_category(
            panel.panel_id,
            "Billing",
            description="Payments",
            emoji="💳",
            prefix="billing",
        )
        view, _ = self.live_panel_view(panel)
        select = view.category_select
        self.assertIsNotNone(select)
        self.assertEqual(
            select.custom_id, f"ticket_cat_select:{panel.panel_id}"
        )
        self.assertEqual(select.min_values, 1)
        self.assertEqual(select.max_values, 1)
        self.assertEqual(
            [option.label for option in select.options],
            ["General", "Billing"],
        )
        self.assertEqual(
            [option.description for option in select.options],
            ["General help", "Payments"],
        )
        self.assertEqual(
            [option.value for option in select.options],
            [
                str(first.category_entry_id),
                str(second.category_entry_id),
            ],
        )
        self.assertEqual(select.options[0].emoji.name, "🎫")
        self.assertEqual(select.options[1].emoji.name, "💳")

        click = self.interaction(
            self.opener,
            self.panel_channel,
            data={"values": [str(second.category_entry_id)]},
        )
        start = len(self.guild.events)
        asyncio.run(select.callback(click))
        click_events = self.guild.events[start:]
        self.assertEqual(len(click.response.modals), 1)
        self.assertNotIn("response.defer", [e[0] for e in click_events])
        modal = click.response.modals[0]
        self.assertIn("Billing", modal.title)
        self.assertEqual(self.category.created_channels, [])

        submit, submit_events = self.submit_modal(
            modal, values=("Refund", "Need a refund")
        )
        self.assertEqual(submit_events[0], ("response.defer", True))
        ticket = app.db.list_tickets(GUILD_A)[-1]
        channel = self.guild.get_channel(ticket.channel_id)
        self.assertEqual(channel.name, "billing-0001")
        self.assertEqual(ticket.category_label, "Billing")
        self.assertEqual(ticket.subject, "Refund")
        self.assertEqual(ticket.details, "Need a refund")

        stale = self.interaction(
            self.opener,
            self.panel_channel,
            data={"values": ["999999"]},
        )
        asyncio.run(select.callback(stale))
        self.assertIn("no longer available", self.texts(stale))
        self.assertEqual(stale.response.modals, [])

        invalid = self.interaction(
            self.opener,
            self.panel_channel,
            data={"values": ["not-an-id"]},
        )
        asyncio.run(select.callback(invalid))
        self.assertIn("Invalid ticket category selection", self.texts(invalid))

    def test_enable_modal_false_opens_ticket_directly(self):
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id, "Direct", prefix="help", ask_form=False
        )
        start = len(self.guild.events)
        click = self.open_from_category(panel, entry)
        self.assertEqual(click.response.modals, [])
        self.assertEqual(click.response.messages[0][1]["ephemeral"], True)
        self.assertEqual(self.texts(click).count("Your ticket has been created"), 1)
        self.assertNotIn(
            "response.defer",
            [event[0] for event in self.guild.events[start:]],
        )
        self.assertEqual(self.category.created_channels[0]["name"], "help-0001")
        ticket = app.db.list_tickets(GUILD_A)[-1]
        self.assertEqual(ticket.category_label, "Direct")
        self.assertIsNone(ticket.subject)
        self.assertIsNone(ticket.details)
        self.assertEqual(ticket.support_role_id, SUPPORT_ROLE_ID)

    def test_prechecks_block_modal_for_blacklist_and_max_open(self):
        panel, _, _ = self.post_panel(
            style="button", max_open_per_user=1
        )
        modal_entry, _ = self.add_category(
            panel.panel_id, "Ask", prefix="ask"
        )
        direct_entry, _ = self.add_category(
            panel.panel_id, "Direct", prefix="direct", ask_form=False
        )
        app.db.add_ticket_blacklist(
            GUILD_A, OPENER_ID, "Repeated abuse", ACTOR_ID
        )
        blocked = self.open_from_category(panel, modal_entry)
        self.assertEqual(blocked.response.modals, [])
        self.assertIn("blacklisted", self.texts(blocked).lower())
        self.assertIn("Repeated abuse", self.texts(blocked))
        self.assertTrue(blocked.response.messages[0][1]["ephemeral"])
        self.assertEqual(self.category.created_channels, [])

        app.db.remove_ticket_blacklist(GUILD_A, OPENER_ID)
        opened = self.open_from_category(panel, direct_entry)
        self.assertIn("Your ticket has been created", self.texts(opened))
        self.assertEqual(len(app.db.list_tickets(GUILD_A)), 1)
        self.assertEqual(len(self.category.created_channels), 1)

        limited = self.open_from_category(panel, modal_entry)
        self.assertEqual(limited.response.modals, [])
        self.assertIn("at most 1", self.texts(limited))
        self.assertTrue(limited.response.messages[0][1]["ephemeral"])
        self.assertEqual(len(self.category.created_channels), 1)
        self.assertEqual(len(app.db.list_tickets(GUILD_A)), 1)

    def test_prechecks_block_modal_when_disabled_or_missing_targets(self):
        panel, _, _ = self.post_panel(style="button")
        custom_category = self.guild.add_channel(
            FakeCategory(self.guild, CUSTOM_CATEGORY_ID)
        )
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        entry, _ = self.add_category(
            panel.panel_id,
            "Billing",
            discord_category=custom_category,
            support_role=custom_role,
        )

        del self.guild.roles[CUSTOM_SUPPORT_ROLE_ID]
        missing_role = self.open_from_category(panel, entry)
        self.assertEqual(missing_role.response.modals, [])
        self.assertIn("support role", self.texts(missing_role).lower())
        self.guild.add_role(custom_role)

        del self.guild.channels[CUSTOM_CATEGORY_ID]
        missing_category = self.open_from_category(panel, entry)
        self.assertEqual(missing_category.response.modals, [])
        self.assertIn("category", self.texts(missing_category).lower())
        self.guild.add_channel(custom_category)

        app.db.delete_ticket_panel_category(entry.category_entry_id)
        stale = self.open_from_category(panel, entry)
        self.assertEqual(stale.response.modals, [])
        self.assertIn("no longer available", self.texts(stale))

        current, _ = self.add_category(panel.panel_id, "Current")
        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        disabled = self.open_from_category(panel, current)
        self.assertEqual(disabled.response.modals, [])
        self.assertIn("disabled", self.texts(disabled).lower())
        self.assertTrue(disabled.response.messages[0][1]["ephemeral"])
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(custom_category.created_channels, [])

    def test_modal_submit_rechecks_blacklist_category_module_and_settings(
        self,
    ):
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id, "Ask", prefix="ask"
        )

        blacklist_modal = self.open_modal(panel, entry)
        app.db.add_ticket_blacklist(
            GUILD_A, OPENER_ID, "Race blacklist", ACTOR_ID
        )
        blocked, events = self.submit_modal(blacklist_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("blacklisted", self.texts(blocked).lower())
        self.assertIn("Race blacklist", self.texts(blocked))
        self.assertTrue(blocked.followup.messages[0][1]["ephemeral"])
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 0
        )
        app.db.remove_ticket_blacklist(GUILD_A, OPENER_ID)

        removed_modal = self.open_modal(panel, entry)
        app.db.delete_ticket_panel_category(entry.category_entry_id)
        removed, events = self.submit_modal(removed_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("no longer available", self.texts(removed))
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])

        replacement, _ = self.add_category(
            panel.panel_id, "Ask", prefix="ask"
        )
        disabled_modal = self.open_modal(panel, replacement)
        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        disabled, events = self.submit_modal(disabled_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("disabled", self.texts(disabled).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])

        enable_tickets()
        settings_modal = self.open_modal(panel, replacement)
        conn = app.db_connect()
        conn.execute(
            "DELETE FROM ticket_settings WHERE guild_id = ?", (GUILD_A,)
        )
        conn.commit()
        conn.close()
        no_settings, events = self.submit_modal(settings_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("not configured", self.texts(no_settings).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])

    def test_modal_submit_rechecks_max_open_race(self):
        panel, _, _ = self.post_panel(
            style="button", max_open_per_user=1
        )
        entry, _ = self.add_category(
            panel.panel_id, "Ask", prefix="ask"
        )
        modal = self.open_modal(panel, entry)
        other_channel = self.guild.add_channel(
            FakeChannel(self.guild, 52001, "ticket-0001")
        )
        app.db.create_ticket(
            GUILD_A, 1, other_channel.id, panel.panel_id, OPENER_ID
        )

        limited, events = self.submit_modal(modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("at most 1", self.texts(limited))
        self.assertIn(other_channel.mention, self.texts(limited))
        self.assertTrue(limited.followup.messages[0][1]["ephemeral"])
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(len(app.db.list_tickets(GUILD_A)), 1)
        self.assertEqual(
            app.db.get_ticket_settings(GUILD_A).ticket_counter, 0
        )

    def test_modal_submit_rechecks_target_role_and_category(self):
        custom_category = self.guild.add_channel(
            FakeCategory(self.guild, CUSTOM_CATEGORY_ID)
        )
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id,
            "Billing",
            discord_category=custom_category,
            support_role=custom_role,
            prefix="billing",
        )

        role_modal = self.open_modal(panel, entry)
        del self.guild.roles[CUSTOM_SUPPORT_ROLE_ID]
        blocked_role, events = self.submit_modal(role_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("support role", self.texts(blocked_role).lower())
        self.assertTrue(blocked_role.followup.messages[0][1]["ephemeral"])
        self.guild.add_role(custom_role)

        category_modal = self.open_modal(panel, entry)
        del self.guild.channels[CUSTOM_CATEGORY_ID]
        blocked_category, events = self.submit_modal(category_modal)
        self.assertEqual(events[0], ("response.defer", True))
        self.assertIn("category", self.texts(blocked_category).lower())
        self.assertEqual(self.category.created_channels, [])
        self.assertEqual(custom_category.created_channels, [])
        self.assertEqual(app.db.list_tickets(GUILD_A), [])


class TestTicketPerTicketAuthorizationAndStartup(TicketsTestCase):
    def test_per_ticket_support_role_authorization_and_legacy_fallback(self):
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        custom_support = self.guild.add_member(
            FakeMember(CUSTOM_SUPPORT_ID, roles=[custom_role])
        )
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id,
            "Billing",
            support_role=custom_role,
            ask_form=False,
            prefix="billing",
        )
        self.open_from_category(panel, entry)
        ticket = app.db.list_tickets(GUILD_A)[-1]
        channel = self.guild.get_channel(ticket.channel_id)
        control_view = channel.sent[0]["kwargs"]["view"]
        control_message = channel.sent[0]["message"]
        self.assertEqual(ticket.support_role_id, CUSTOM_SUPPORT_ROLE_ID)

        denied_claim = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(control_view.claim_button.callback(denied_claim))
        self.assertIn("Only support staff", self.texts(denied_claim))
        self.assertIsNone(app.db.get_ticket(ticket.ticket_id).claimed_by)

        claim = self.interaction(
            custom_support, channel, message=control_message
        )
        asyncio.run(control_view.claim_button.callback(claim))
        self.assertEqual(
            app.db.get_ticket(ticket.ticket_id).claimed_by,
            CUSTOM_SUPPORT_ID,
        )
        claimed_view = claim.response.edits[-1][1]["view"]

        denied_close = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(claimed_view.close_button.callback(denied_close))
        self.assertIn(
            "Only the ticket opener or support staff", self.texts(denied_close)
        )
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")

        unclaim = self.interaction(
            custom_support, channel, message=control_message
        )
        asyncio.run(claimed_view.claim_button.callback(unclaim))
        self.assertIsNone(app.db.get_ticket(ticket.ticket_id).claimed_by)
        unclaimed_view = unclaim.response.edits[-1][1]["view"]
        reclaim = self.interaction(
            custom_support, channel, message=control_message
        )
        asyncio.run(unclaimed_view.claim_button.callback(reclaim))
        claimed_view = reclaim.response.edits[-1][1]["view"]
        self.assertEqual(
            app.db.get_ticket(ticket.ticket_id).claimed_by,
            CUSTOM_SUPPORT_ID,
        )

        rename = self.interaction(custom_support, channel)
        self.invoke("rename", rename, "Billing Case")
        self.assertEqual(channel.name, "billing-case")
        denied_rename = self.interaction(self.support, channel)
        self.invoke("rename", denied_rename, "Nope")
        self.assertIn("support role", self.texts(denied_rename).lower())
        self.assertEqual(channel.name, "billing-case")

        add = self.interaction(custom_support, channel)
        self.invoke("add", add, self.outsider)
        self.assertEqual(
            channel.set_permissions_calls[-1]["target"], self.outsider
        )
        denied_add = self.interaction(self.support, channel)
        self.invoke("add", denied_add, self.outsider)
        self.assertIn("support role", self.texts(denied_add).lower())

        remove = self.interaction(custom_support, channel)
        self.invoke("remove", remove, custom_support)
        self.assertIn("support role access remains", self.texts(remove))

        _, confirm_view = self.request_close(
            claimed_view, custom_support, channel
        )
        self.confirm_close(confirm_view, custom_support, channel)
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        closed_view = control_message.edits[-1]["view"]

        denied_reopen = self.interaction(
            self.support, channel, message=control_message
        )
        asyncio.run(closed_view.close_button.callback(denied_reopen))
        self.assertIn("Only support staff", self.texts(denied_reopen))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")

        reopen = self.interaction(
            custom_support, channel, message=control_message
        )
        asyncio.run(closed_view.close_button.callback(reopen))
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        reopened_view = reopen.response.edits[-1][1]["view"]

        denied_delete = self.interaction(self.support, channel)
        asyncio.run(reopened_view.delete_button.callback(denied_delete))
        self.assertIn("Only support staff", self.texts(denied_delete))
        self.assertFalse(channel.deleted)

        allowed_delete = self.interaction(custom_support, channel)
        asyncio.run(reopened_view.delete_button.callback(allowed_delete))
        self.assertTrue(channel.deleted)
        self.assertIn("Ticket deletion confirmed", self.texts(allowed_delete))

        legacy_channel = self.guild.add_channel(
            FakeChannel(self.guild, 52222, "ticket-0002")
        )
        legacy_ticket_id = app.db.create_ticket(
            GUILD_A, 2, legacy_channel.id, panel.panel_id, OPENER_ID
        )
        legacy_ticket = app.db.get_ticket(legacy_ticket_id)
        self.assertIsNone(legacy_ticket.support_role_id)
        legacy_view = app.tickets.TicketControlView(
            legacy_ticket_id, bot=self.bot
        )
        legacy_claim = self.interaction(self.support, legacy_channel)
        asyncio.run(legacy_view.claim_button.callback(legacy_claim))
        self.assertEqual(
            app.db.get_ticket(legacy_ticket_id).claimed_by, SUPPORT_ID
        )

    def test_startup_restores_button_and_dropdown_category_panels(self):
        button_panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            7001,
            "Buttons",
            "Button panel",
            "Custom",
            ACTOR_ID,
            "button",
        )
        app.db.create_ticket_panel_category(
            button_panel_id, GUILD_A, "General", emoji="🎫"
        )
        app.db.create_ticket_panel_category(
            button_panel_id, GUILD_A, "Billing", emoji="💳"
        )
        dropdown_panel_id = app.db.create_ticket_panel(
            GUILD_A,
            PANEL_CHANNEL_ID,
            7002,
            "Dropdown",
            "Dropdown panel",
            "Open",
            ACTOR_ID,
            "dropdown",
        )
        app.db.create_ticket_panel_category(
            dropdown_panel_id,
            GUILD_A,
            "Support",
            description="Get help",
            emoji="🎫",
        )
        app.db.create_ticket_panel_category(
            dropdown_panel_id,
            GUILD_A,
            "Report",
            description="Report an issue",
            emoji="<:report:123456789012345678>",
        )
        self.configure()
        bot = FakeBot(self.guild)
        registered = asyncio.run(app.tickets.register_ticket_views(bot))
        panel_views = [
            view
            for view in bot.added_views
            if isinstance(view, app.tickets.TicketPanelView)
        ]
        self.assertEqual(registered, 2)
        self.assertEqual(len(panel_views), 2)
        by_id = {view.panel_id: view for view in panel_views}

        button_view = by_id[button_panel_id]
        self.assertEqual(button_view.panel_style, "button")
        self.assertIsNone(button_view.open_button)
        self.assertEqual(
            [button.label for button in button_view.category_buttons],
            ["General", "Billing"],
        )
        self.assertEqual(
            [button.emoji.name for button in button_view.category_buttons],
            ["🎫", "💳"],
        )
        entries = app.db.list_ticket_panel_categories(button_panel_id)
        self.assertEqual(
            [
                button.custom_id
                for button in button_view.category_buttons
            ],
            [
                f"ticket_cat_btn:{entries[0].category_entry_id}",
                f"ticket_cat_btn:{entries[1].category_entry_id}",
            ],
        )

        dropdown_view = by_id[dropdown_panel_id]
        self.assertEqual(dropdown_view.panel_style, "dropdown")
        self.assertIsNone(dropdown_view.open_button)
        select = dropdown_view.category_select
        self.assertEqual(
            select.custom_id, f"ticket_cat_select:{dropdown_panel_id}"
        )
        self.assertEqual(
            [option.label for option in select.options],
            ["Support", "Report"],
        )
        self.assertEqual(
            [option.description for option in select.options],
            ["Get help", "Report an issue"],
        )
        self.assertEqual(
            [option.emoji.name for option in select.options],
            ["🎫", "report"],
        )
        dropdown_entries = app.db.list_ticket_panel_categories(
            dropdown_panel_id
        )
        self.assertEqual(
            [option.value for option in select.options],
            [
                str(dropdown_entries[0].category_entry_id),
                str(dropdown_entries[1].category_entry_id),
            ],
        )

        click = self.interaction(self.opener, self.panel_channel)
        asyncio.run(button_view.category_buttons[0].callback(click))
        self.assertEqual(len(click.response.modals), 1)
        self.assertIn("General", click.response.modals[0].title)


class TestTicketTranscriptLifecycle(TicketsTestCase):
    def add_history(self, channel, count=2, prefix="history"):
        channel.history_messages = [
            make_transcript_message(
                90000 + index, content=f"{prefix}-{index}"
            )
            for index in range(1, count + 1)
        ]

    def test_setup_dm_transcripts_toggle_and_preservation(self):
        first = self.configure()
        self.assertTrue(app.db.get_ticket_settings(GUILD_A).dm_transcripts)
        self.assertIn("transcript DMs: **On**", self.texts(first))

        disabled = self.configure(dm_transcripts=False)
        self.assertFalse(app.db.get_ticket_settings(GUILD_A).dm_transcripts)
        self.assertIn("transcript DMs: **Off**", self.texts(disabled))

        rerun = self.configure()
        self.assertFalse(app.db.get_ticket_settings(GUILD_A).dm_transcripts)
        self.assertIn("transcript DMs: **Off**", self.texts(rerun))

        enabled = self.configure(dm_transcripts=True)
        self.assertTrue(app.db.get_ticket_settings(GUILD_A).dm_transcripts)
        self.assertIn("transcript DMs: **On**", self.texts(enabled))

    def test_close_logs_transcript_dms_opener_with_fresh_bytesio(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        self.add_history(channel, 2, "close-msg")
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        confirmation = self.confirm_close(
            confirm_view, self.opener, channel
        )

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertEqual(channel.fetch_message_calls, [])
        self.assertEqual(channel.history_calls[-1]["limit"], 1001)
        self.assertIs(channel.history_calls[-1]["oldest_first"], True)
        self.assertEqual(self.bot.fetch_user_calls, [])

        self.assertEqual(len(self.log_channel.sent), 1)
        log_entry = self.log_channel.sent[0]
        log_kwargs = log_entry["kwargs"]
        log_embed = log_kwargs["embed"]
        log_file = log_kwargs["file"]
        self.assertIn("Ticket closed", log_embed.title)
        summary_text = embed_text(log_embed)
        for expected in (
            "#0001",
            "Opener",
            "Claimer",
            "Closer",
            "Message count",
            "Truncated",
            "No",
        ):
            self.assertIn(expected, summary_text)
        self.assertEqual(log_file.filename, "ticket-0001-transcript.html")
        self.assertIsInstance(log_file.fp, io.BytesIO)
        log_bytes = read_upload(log_file)
        log_html = log_bytes.decode("utf-8")
        self.assertIn("<!DOCTYPE html>", log_html)
        self.assertIn("close-msg-1", log_html)
        self.assertIn("close-msg-2", log_html)
        self.assertIn("i-GENTIC", log_html)

        self.assertEqual(len(self.opener.dm_messages), 1)
        dm_content, dm_kwargs = self.opener.dm_messages[0]
        self.assertIsNone(dm_content)
        dm_file = dm_kwargs["file"]
        dm_embed = dm_kwargs["embed"]
        self.assertEqual(dm_file.filename, "ticket-0001-transcript.html")
        self.assertIsInstance(dm_file.fp, io.BytesIO)
        self.assertIsNot(dm_file.fp, log_file.fp)
        self.assertEqual(read_upload(dm_file), log_bytes)
        self.assertTrue(dm_embed.title.startswith("Ticket #0001 Closed"))
        self.assertIn("closed", dm_embed.description.lower())

        log_file.fp.seek(0)
        self.assertEqual(len(log_file.fp.read()), len(log_bytes))
        self.assertEqual(read_upload(dm_file), log_bytes)

        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.trigger_type, "close")
        self.assertEqual(row.message_count, 2)
        self.assertFalse(row.truncated)
        self.assertEqual(row.generated_by, OPENER_ID)
        self.assertEqual(row.log_channel_id, LOG_CHANNEL_ID)
        self.assertEqual(row.log_message_id, log_entry["message"].id)
        self.assertTrue(row.dm_sent)
        self.assertEqual(row.channel_id, channel.id)

        confirmation_text = str(confirmation.response.edits[-1][0])
        self.assertIn("now closed", confirmation_text.lower())
        self.assertNotIn("⚠️", confirmation_text)

    def test_close_handles_forbidden_dm_and_disabled_dm(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        self.add_history(channel, 1, "forbidden-dm")
        self.opener.dm_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Cannot send messages to this user",
        )
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        confirmation = self.confirm_close(
            confirm_view, self.opener, channel
        )

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertEqual(self.opener.dm_messages, [])
        self.assertEqual(len(self.log_channel.sent), 1)
        entry = self.log_channel.sent[0]
        self.assertIn("Ticket closed", entry["kwargs"]["embed"].title)
        self.assertIn("file", entry["kwargs"])
        row = app.db.get_latest_ticket_transcript(ticket.ticket_id)
        self.assertEqual(row.trigger_type, "close")
        self.assertFalse(row.dm_sent)
        self.assertEqual(row.log_channel_id, LOG_CHANNEL_ID)
        self.assertIsNotNone(row.log_message_id)
        confirmation_text = str(confirmation.response.edits[-1][0])
        self.assertIn("now closed", confirmation_text.lower())
        self.assertNotIn("⚠️", confirmation_text)

        self.configure(dm_transcripts=False)
        _, panel_view_b, _ = self.post_panel(max_open_per_user=2)
        ticket_b, channel_b, view_b, _, _ = self.open_ticket(
            panel_view_b
        )
        self.log_channel.sent.clear()
        self.add_history(channel_b, 1, "disabled-dm")
        self.opener.dm_error = None
        _, confirm_b = self.request_close(view_b, self.opener, channel_b)
        self.confirm_close(confirm_b, self.opener, channel_b)

        self.assertEqual(
            app.db.get_ticket(ticket_b.ticket_id).status, "closed"
        )
        self.assertEqual(self.opener.dm_messages, [])
        row_b = app.db.get_latest_ticket_transcript(ticket_b.ticket_id)
        self.assertEqual(row_b.trigger_type, "close")
        self.assertFalse(row_b.dm_sent)
        self.assertEqual(row_b.log_channel_id, LOG_CHANNEL_ID)

    def test_close_fetches_uncached_opener_for_dm(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 1, "fetched-opener")
        self.guild.members.pop(OPENER_ID, None)
        fetched = FakeMember(OPENER_ID)
        self.bot.fetched_users[OPENER_ID] = fetched
        _, confirm_view = self.request_close(
            control_view, self.support, channel
        )
        self.confirm_close(confirm_view, self.support, channel)

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertEqual(self.bot.fetch_user_calls, [OPENER_ID])
        self.assertEqual(len(fetched.dm_messages), 1)
        dm_content, dm_kwargs = fetched.dm_messages[0]
        self.assertIsNone(dm_content)
        self.assertIsInstance(dm_kwargs["file"].fp, io.BytesIO)
        self.assertEqual(
            dm_kwargs["file"].filename, "ticket-0001-transcript.html"
        )
        row = app.db.get_latest_ticket_transcript(ticket.ticket_id)
        self.assertEqual(row.trigger_type, "close")
        self.assertEqual(row.generated_by, SUPPORT_ID)
        self.assertTrue(row.dm_sent)

    def test_close_transcript_failure_keeps_ticket_closed_with_warning(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        channel.history_error = RuntimeError("history unavailable")
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        confirmation = self.confirm_close(
            confirm_view, self.opener, channel
        )

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertIs(
            channel.set_permissions_calls[-1]["permissions"]["send_messages"],
            False,
        )
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])
        self.assertEqual(self.opener.dm_messages, [])
        self.assertEqual(len(self.log_channel.sent), 1)
        fallback = self.log_channel.sent[-1]
        self.assertIn("Ticket closed", fallback["kwargs"]["embed"].title)
        self.assertIsNone(fallback["kwargs"].get("file"))
        confirmation_text = str(confirmation.response.edits[-1][0])
        self.assertIn("⚠️", confirmation_text)
        self.assertIn("still closed", confirmation_text)

    def test_close_log_send_failure_still_dms_and_warns(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        self.add_history(channel, 1, "log-outage")
        self.log_channel.send_error = RuntimeError("log outage")
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        confirmation = self.confirm_close(
            confirm_view, self.opener, channel
        )

        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "closed")
        self.assertEqual(self.log_channel.sent, [])
        self.assertEqual(len(self.opener.dm_messages), 1)
        row = app.db.get_latest_ticket_transcript(ticket.ticket_id)
        self.assertEqual(row.trigger_type, "close")
        self.assertTrue(row.dm_sent)
        self.assertIsNone(row.log_channel_id)
        self.assertIsNone(row.log_message_id)
        confirmation_text = str(confirmation.response.edits[-1][0])
        self.assertIn("⚠️", confirmation_text)
        self.assertIn("could not be posted", confirmation_text)

    def test_delete_open_ticket_generates_transcript(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        self.add_history(channel, 2, "delete-open")
        self.guild.events.clear()
        interaction = self.interaction(self.support, channel)
        asyncio.run(control_view.delete_button.callback(interaction))

        self.assertTrue(channel.deleted)
        self.assertEqual(len(channel.delete_calls), 1)
        self.assertEqual(channel.fetch_message_calls, [])
        self.assertEqual(self.opener.dm_messages, [])
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.trigger_type, "delete")
        self.assertEqual(row.message_count, 2)
        self.assertFalse(row.truncated)
        self.assertEqual(row.generated_by, SUPPORT_ID)
        self.assertEqual(row.log_channel_id, LOG_CHANNEL_ID)
        self.assertIsNotNone(row.log_message_id)
        self.assertFalse(row.dm_sent)

        self.assertEqual(len(self.log_channel.sent), 1)
        entry = self.log_channel.sent[0]
        self.assertIn("Ticket deleted", entry["kwargs"]["embed"].title)
        file = entry["kwargs"]["file"]
        self.assertEqual(file.filename, "ticket-0001-transcript.html")
        self.assertIsInstance(file.fp, io.BytesIO)
        html_bytes = read_upload(file)
        self.assertIn(b"<!DOCTYPE html>", html_bytes)
        self.assertIn(b"delete-open-1", html_bytes)
        self.assertIn(b"delete-open-2", html_bytes)
        self.assertEqual(entry["message"].id, row.log_message_id)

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
        self.assertIn("Ticket deletion confirmed", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])


class TestTicketTranscriptHtml(TicketsTestCase):
    def add_history(self, channel, count=2, prefix="history"):
        channel.history_messages = [
            make_transcript_message(
                90000 + index, content=f"{prefix}-{index}"
            )
            for index in range(1, count + 1)
        ]

    def test_html_escapes_untrusted_content_and_blocks_unsafe_urls(self):
        ticket = make_transcript_ticket(
            category_label="<img src=x onerror=alert(1)>",
            subject="<script>subject()</script>",
            details='"><svg onload=alert(1)>',
        )
        embed = SimpleNamespace(
            title="<script>embed()</script>",
            url="javascript:alert(1)",
            description="<img src=x onerror=alert(2)>",
            fields=[
                SimpleNamespace(
                    name="<script>field()</script>",
                    value="<svg onload=alert(3)>",
                )
            ],
            footer=SimpleNamespace(text="<b>footer</b>"),
            image=SimpleNamespace(url="javascript:alert(4)"),
            thumbnail=SimpleNamespace(url="data:image/png;base64,AAAA"),
            author=SimpleNamespace(name="<i>author</i>"),
            color=SimpleNamespace(value=123456),
        )
        attachments = [
            SimpleNamespace(
                filename="<script>evil()</script>.png",
                url="javascript:alert(5)",
                proxy_url=None,
                content_type="image/png",
            ),
            SimpleNamespace(
                filename='evil" onclick="x.png',
                url="data:text/html;base64,PHNjcmlwdD4=",
                proxy_url=None,
                content_type="image/png",
            ),
        ]
        reference = SimpleNamespace(
            resolved=make_transcript_message(
                101,
                content="<script>reply()</script>",
                author=make_discord_user(
                    1, "alice", display_name="<b>Alice</b>"
                ),
            )
        )
        message = make_transcript_message(
            201,
            content=(
                '<script>alert("xss")</script>\n'
                "second line & <b>bold</b>"
            ),
            author=make_discord_user(
                2,
                "eve&name",
                display_name="<script>evil()</script>",
                bot=True,
                avatar_url="javascript:alert(6)",
            ),
            embeds=[embed],
            attachments=attachments,
            stickers=[SimpleNamespace(name="<svg onload=alert(7)>", id=1)],
            reference=reference,
        )
        document = app.tickets.build_ticket_transcript_html(
            ticket,
            guild_name="<script>guild()</script>",
            channel_name="<b>ticket</b>",
            messages=[message],
            generated_at=datetime.datetime(
                2026, 1, 2, 5, 6, 7, tzinfo=datetime.timezone.utc
            ),
            opener_label="<script>opener()</script>",
            claimer_label="<b>claimer</b>",
            closer_label="<i>closer</i>",
            generated_by_label="<u>generator</u>",
        )
        html_text = document.html

        for forbidden in (
            "<script>",
            "<svg",
            "<img src=x",
            '<img class="avatar"',
            'src="javascript:',
            'href="javascript:',
            'src="data:',
            'href="data:',
            'href="ftp:',
        ):
            self.assertNotIn(forbidden, html_text)

        self.assertIn(
            "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;",
            html_text,
        )
        self.assertIn(
            "second line &amp; &lt;b&gt;bold&lt;/b&gt;", html_text
        )
        self.assertIn("&lt;script&gt;guild()&lt;/script&gt;", html_text)
        self.assertIn("&lt;b&gt;ticket&lt;/b&gt;", html_text)
        self.assertIn("&lt;script&gt;embed()&lt;/script&gt;", html_text)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", html_text)
        self.assertIn("&lt;script&gt;field()&lt;/script&gt;", html_text)
        self.assertIn("&lt;b&gt;footer&lt;/b&gt;", html_text)
        self.assertIn("&lt;i&gt;author&lt;/i&gt;", html_text)
        self.assertIn("&lt;script&gt;evil()&lt;/script&gt;.png", html_text)
        self.assertIn("&lt;script&gt;reply()&lt;/script&gt;", html_text)
        self.assertIn("&lt;svg onload=alert(7)&gt;", html_text)
        self.assertIn("&lt;script&gt;subject()&lt;/script&gt;", html_text)
        self.assertIn(
            "&quot;&gt;&lt;svg onload=alert(1)&gt;", html_text
        )
        self.assertIn("&lt;script&gt;opener()&lt;/script&gt;", html_text)
        self.assertIn("&lt;b&gt;claimer&lt;/b&gt;", html_text)
        self.assertIn("&lt;u&gt;generator&lt;/u&gt;", html_text)
        self.assertIn('<div class="avatar avatar-fallback"', html_text)
        self.assertIn("<style>", html_text)
        self.assertNotIn("<link", html_text)
        self.assertIn("i-GENTIC", html_text)
        self.assertIn(
            "2026-01-02 05:06:07 UTC", html_text
        )
        self.assertEqual(document.filename, "ticket-0012-transcript.html")
        self.assertEqual(document.message_count, 1)
        self.assertFalse(document.truncated)
        self.assertEqual(document.html_bytes, html_text.encode("utf-8"))

    def test_safe_links_embeds_attachments_stickers_and_replies(self):
        channel = FakeChannel(self.guild, 88010, "ticket-0012")
        bot_author = make_discord_user(
            301,
            "helper",
            display_name="Helper Bot",
            bot=True,
            avatar_url="https://cdn.example/avatar.png?size=64&v=1",
        )
        embed = SimpleNamespace(
            title="Docs",
            url="https://example.com/docs?a=1&b=2",
            description="Read this",
            fields=[SimpleNamespace(name="Field", value="Value")],
            footer=SimpleNamespace(text="Footer"),
            image=SimpleNamespace(url="https://cdn.example/embed.png"),
            thumbnail=None,
            author=None,
            color=SimpleNamespace(value=0x123456),
        )
        first = make_transcript_message(
            301,
            content="hello <world>",
            author=bot_author,
            embeds=[embed],
            attachments=[
                SimpleNamespace(
                    filename="screenshot.png",
                    url="https://cdn.example/shot.png",
                    proxy_url=None,
                    content_type="image/png",
                ),
                SimpleNamespace(
                    filename="photo.JPG",
                    url="https://cdn.example/photo.jpg",
                    proxy_url=None,
                    content_type=None,
                ),
                SimpleNamespace(
                    filename="notes.txt",
                    url="http://cdn.example/notes.txt",
                    proxy_url=None,
                    content_type="text/plain",
                ),
                SimpleNamespace(
                    filename="bad.png",
                    url="ftp://cdn.example/file.png",
                    proxy_url=None,
                    content_type="image/png",
                ),
            ],
            stickers=[SimpleNamespace(name="Wave", id=1)],
        )
        cached_reply = make_transcript_message(
            302,
            content="cached reply text",
            author=make_discord_user(302, "alice", display_name="Alice"),
            reference=SimpleNamespace(
                resolved=None, cached_message=first, id=301
            ),
        )
        unresolved_reply = make_transcript_message(
            303,
            content="unresolved reply text",
            author=make_discord_user(303, "bob", display_name="Bob"),
            reference=SimpleNamespace(
                resolved=None, cached_message=None, id=999
            ),
        )
        resolved_reply = make_transcript_message(
            304,
            content="resolved reply text",
            author=make_discord_user(304, "carol", display_name="Carol"),
            reference=SimpleNamespace(
                resolved=first, cached_message=None, id=301
            ),
        )
        channel.history_messages = [
            first,
            cached_reply,
            unresolved_reply,
            resolved_reply,
        ]
        messages, truncated = asyncio.run(
            app.tickets.collect_ticket_messages(channel)
        )

        self.assertFalse(truncated)
        self.assertEqual(len(messages), 4)
        self.assertEqual(
            channel.history_calls,
            [{"limit": 1001, "oldest_first": True, "kwargs": {}}],
        )
        self.assertEqual(channel.fetch_message_calls, [])

        document = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(),
            guild_name=self.guild.name,
            channel_name=channel.name,
            messages=messages,
        )
        html_text = document.html

        self.assertEqual(channel.fetch_message_calls, [])
        self.assertEqual(document.message_count, 4)
        self.assertFalse(document.truncated)
        self.assertIn(
            '<img class="avatar" '
            'src="https://cdn.example/avatar.png?size=64&amp;v=1"',
            html_text,
        )
        self.assertEqual(
            html_text.count('<span class="badge">BOT</span>'), 1
        )
        self.assertIn(">Helper Bot</span>", html_text)
        self.assertIn("hello &lt;world&gt;", html_text)
        self.assertIn(
            'href="https://example.com/docs?a=1&amp;b=2"', html_text
        )
        self.assertIn(
            'rel="noopener noreferrer">Docs</a>', html_text
        )
        self.assertIn("border-left-color:#123456", html_text)
        self.assertIn('<div class="embed-field-name">Field</div>', html_text)
        self.assertIn("Footer</div>", html_text)
        self.assertIn(
            '<img class="embed-image" '
            'src="https://cdn.example/embed.png"',
            html_text,
        )
        self.assertIn(
            'href="https://cdn.example/shot.png"', html_text
        )
        self.assertIn(
            '<img class="attachment-image" '
            'src="https://cdn.example/shot.png" '
            'alt="screenshot.png"',
            html_text,
        )
        self.assertIn(
            '<img class="attachment-image" '
            'src="https://cdn.example/photo.jpg" alt="photo.JPG"',
            html_text,
        )
        self.assertIn(
            'href="http://cdn.example/notes.txt"', html_text
        )
        self.assertNotIn(
            '<img class="attachment-image" '
            'src="http://cdn.example/notes.txt"',
            html_text,
        )
        self.assertNotIn("ftp://cdn.example/file.png", html_text)
        self.assertIn(
            '<span class="attachment-name">bad.png</span>', html_text
        )
        self.assertIn("Sticker: Wave", html_text)
        self.assertEqual(html_text.count('class="reply-preview"'), 2)
        self.assertEqual(html_text.count("Replying to"), 2)
        self.assertIn("Replying to Helper Bot", html_text)
        self.assertIn("cached reply text", html_text)
        self.assertIn("resolved reply text", html_text)
        self.assertIn("unresolved reply text", html_text)
        self.assertIn("@alice", html_text)
        self.assertIn("i-GENTIC", html_text)

    def test_history_cap_and_truncated_flag(self):
        channel = FakeChannel(self.guild, 88020, "ticket-0013")
        channel.history_messages = [
            make_transcript_message(index, content=f"message-{index}")
            for index in range(1, 6)
        ]
        messages, truncated = asyncio.run(
            app.tickets.collect_ticket_messages(channel, max_messages=3)
        )

        self.assertTrue(truncated)
        self.assertEqual([msg.id for msg in messages], [1, 2, 3])
        self.assertEqual(
            channel.history_calls[-1],
            {"limit": 4, "oldest_first": True, "kwargs": {}},
        )
        document = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(ticket_number=13),
            guild_name="Guild",
            channel_name="ticket-0013",
            messages=messages,
            truncated=truncated,
            max_messages=3,
        )
        self.assertTrue(document.truncated)
        self.assertEqual(document.message_count, 3)
        self.assertIn("History truncated", document.html)
        self.assertIn(
            "capped at the first 3 messages", document.html
        )
        self.assertIn("<dd>3</dd>", document.html)
        self.assertIn("message-1", document.html)
        self.assertIn("message-3", document.html)
        self.assertNotIn("message-4", document.html)
        self.assertNotIn("message-5", document.html)

        exact_channel = FakeChannel(self.guild, 88021, "ticket-0014")
        exact_channel.history_messages = [
            make_transcript_message(index, content=f"exact-{index}")
            for index in range(1, 4)
        ]
        exact_messages, exact_truncated = asyncio.run(
            app.tickets.collect_ticket_messages(
                exact_channel, max_messages=3
            )
        )
        self.assertFalse(exact_truncated)
        self.assertEqual(len(exact_messages), 3)
        self.assertEqual(exact_channel.history_calls[-1]["limit"], 4)
        full_document = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(ticket_number=14),
            guild_name="Guild",
            channel_name="ticket-0014",
            messages=exact_messages,
            truncated=exact_truncated,
            max_messages=3,
        )
        self.assertFalse(full_document.truncated)
        self.assertNotIn("History truncated", full_document.html)

    def test_payload_size_guard_trims_oldest_and_falls_back(self):
        limit = int(7.5 * 1024 * 1024)
        self.assertEqual(app.tickets.TRANSCRIPT_MAX_BYTES, limit)

        messages = [
            make_transcript_message(1, content="A" * 4_000_000),
            make_transcript_message(2, content="B" * 4_000_000),
            make_transcript_message(3, content="C" * 4_000_000),
            make_transcript_message(4, content="newest-message"),
        ]
        document = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(ticket_number=15),
            guild_name="Guild",
            channel_name="ticket-0015",
            messages=messages,
        )

        self.assertTrue(document.truncated)
        self.assertLessEqual(len(document.html_bytes), limit)
        self.assertEqual(document.message_count, 2)
        self.assertIn("newest-message", document.html)
        self.assertIn("C" * 1000, document.html)
        self.assertNotIn("A" * 1000, document.html)
        self.assertNotIn("B" * 1000, document.html)
        self.assertIn("History truncated", document.html)
        self.assertIn(
            "oldest 2 message(s) were omitted", document.html
        )
        self.assertEqual(document.html_bytes, document.html.encode("utf-8"))

        fallback = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(
                ticket_number=16,
                details="D" * 5000,
            ),
            guild_name="Guild",
            channel_name="ticket-0016",
            messages=[make_transcript_message(1, content="ignored")],
            max_bytes=2000,
        )

        self.assertTrue(fallback.truncated)
        self.assertEqual(fallback.message_count, 0)
        self.assertLessEqual(len(fallback.html_bytes), 2000)
        self.assertIn(
            "could not include the message history", fallback.html
        )
        self.assertIn("metadata is preserved", fallback.html)
        self.assertIn("D" * 400, fallback.html)
        self.assertNotIn("D" * 401, fallback.html)
        self.assertIn("i-GENTIC", fallback.html)
        self.assertNotIn("ignored", fallback.html)

        unknown = app.tickets.build_ticket_transcript_html(
            make_transcript_ticket(ticket_number=None),
            guild_name="Guild",
            channel_name="ticket-unknown",
            messages=[],
        )
        self.assertEqual(unknown.filename, "ticket-unknown-transcript.html")
        self.assertIn("No messages were included", unknown.html)


    def test_delete_closed_ticket_skips_duplicate_when_transcript_exists(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 1, "closed-delete")
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        self.confirm_close(confirm_view, self.opener, channel)
        closed_view = channel.sent[0]["message"].edits[-1]["view"]
        rows_before = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual([row.trigger_type for row in rows_before], ["close"])
        dm_count = len(self.opener.dm_messages)
        self.log_channel.sent.clear()
        self.guild.events.clear()
        interaction = self.interaction(self.support, channel)
        asyncio.run(closed_view.delete_button.callback(interaction))

        self.assertTrue(channel.deleted)
        rows_after = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows_after), 1)
        self.assertEqual(len(self.log_channel.sent), 1)
        entry = self.log_channel.sent[-1]
        self.assertIn("Ticket deleted", entry["kwargs"]["embed"].title)
        self.assertIsNone(entry["kwargs"].get("file"))
        self.assertEqual(len(self.opener.dm_messages), dm_count)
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
        self.assertIn("Ticket deletion confirmed", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])

    def test_delete_closed_ticket_without_transcript_generates_one(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 2, "closed-no-row")
        self.assertTrue(app.db.close_ticket(ticket.ticket_id, SUPPORT_ID))
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])
        self.log_channel.sent.clear()
        interaction = self.interaction(self.support, channel)
        asyncio.run(control_view.delete_button.callback(interaction))

        self.assertTrue(channel.deleted)
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.trigger_type, "delete")
        self.assertEqual(row.message_count, 2)
        self.assertEqual(row.generated_by, SUPPORT_ID)
        self.assertIsNotNone(row.log_message_id)
        entry = self.log_channel.sent[-1]
        self.assertIn("Ticket deleted", entry["kwargs"]["embed"].title)
        file = entry["kwargs"]["file"]
        self.assertEqual(file.filename, "ticket-0001-transcript.html")
        html_bytes = read_upload(file)
        self.assertIn(b"closed-no-row-1", html_bytes)
        self.assertIn(b"closed-no-row-2", html_bytes)

    def test_reopen_then_delete_generates_delete_transcript(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 1, "reopen-delete")
        _, confirm_view = self.request_close(
            control_view, self.opener, channel
        )
        self.confirm_close(confirm_view, self.opener, channel)
        closed_view = channel.sent[0]["message"].edits[-1]["view"]
        reopen = self.interaction(
            self.support, channel, message=channel.sent[0]["message"]
        )
        asyncio.run(closed_view.close_button.callback(reopen))
        reopened_view = reopen.response.edits[-1][1]["view"]
        self.assertEqual(app.db.get_ticket(ticket.ticket_id).status, "open")
        self.assertEqual(
            [row.trigger_type for row in app.db.list_ticket_transcripts(ticket.ticket_id)],
            ["close"],
        )
        log_count = len(self.log_channel.sent)
        delete = self.interaction(self.support, channel)
        asyncio.run(reopened_view.delete_button.callback(delete))

        self.assertTrue(channel.deleted)
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual([row.trigger_type for row in rows], ["close", "delete"])
        self.assertEqual(len(self.log_channel.sent), log_count + 1)
        entry = self.log_channel.sent[-1]
        self.assertIn("Ticket deleted", entry["kwargs"]["embed"].title)
        file = entry["kwargs"]["file"]
        self.assertEqual(file.filename, "ticket-0001-transcript.html")
        self.assertIn(b"reopen-delete-1", read_upload(file))
        self.assertIn("Ticket deletion confirmed", self.texts(delete))

    def test_delete_transcript_failure_still_confirms_and_deletes(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, control_view, _, _ = self.open_ticket(panel_view)
        channel.history_error = RuntimeError("history down")
        self.log_channel.sent.clear()
        self.guild.events.clear()
        interaction = self.interaction(self.support, channel)
        asyncio.run(control_view.delete_button.callback(interaction))

        self.assertTrue(channel.deleted)
        self.assertEqual(len(channel.delete_calls), 1)
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])
        self.assertEqual(len(self.log_channel.sent), 1)
        entry = self.log_channel.sent[-1]
        self.assertIn("Ticket deleted", entry["kwargs"]["embed"].title)
        self.assertIsNone(entry["kwargs"].get("file"))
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
        self.assertIn("Ticket deletion confirmed", self.texts(interaction))
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])


class TestTicketTranscriptCommand(TicketsTestCase):
    def add_history(self, channel, count=2, prefix="manual"):
        channel.history_messages = [
            make_transcript_message(
                95000 + index, content=f"{prefix}-{index}"
            )
            for index in range(1, count + 1)
        ]

    def test_transcript_requires_tracked_channel_and_staff(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)

        outside = self.interaction(self.staff, self.panel_channel)
        self.invoke("transcript", outside)
        self.assertIn("tracked ticket channel", self.texts(outside))
        self.assertFalse(outside.response.deferred)
        self.assertEqual(outside.followup.messages, [])

        denied = self.interaction(self.outsider, channel)
        self.invoke("transcript", denied)
        self.assertIn("support role", self.texts(denied))
        self.assertFalse(denied.response.deferred)
        self.assertEqual(denied.followup.messages, [])
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])
        self.assertEqual(self.log_channel.sent[-1]["kwargs"]["embed"].title, "🎫 Ticket created")

    def test_transcript_manual_ephemeral_and_optional_log_copy(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 2, "manual-msg")
        self.log_channel.sent.clear()

        interaction = self.interaction(self.support, channel)
        self.invoke("transcript", interaction, True)

        self.assertTrue(interaction.response.deferred)
        self.assertEqual(interaction.response.messages, [])
        self.assertEqual(len(interaction.followup.messages), 1)
        content, kwargs = interaction.followup.messages[0]
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("Transcript for ticket #0001 generated", content)
        self.assertIn("2 message(s)", content)
        self.assertIn("copy was also posted", content)
        file = kwargs["file"]
        self.assertEqual(file.filename, "ticket-0001-transcript.html")
        self.assertIsInstance(file.fp, io.BytesIO)
        self.assertEqual(kwargs["embed"].title, "📄 Ticket Transcript")
        manual_bytes = read_upload(file)
        self.assertIn(b"<!DOCTYPE html>", manual_bytes)
        self.assertIn(b"manual-msg-1", manual_bytes)
        self.assertIn(b"manual-msg-2", manual_bytes)
        self.assertEqual(channel.fetch_message_calls, [])
        self.assertEqual(channel.history_calls[-1]["limit"], 1001)
        self.assertEqual(channel.history_calls[-1]["oldest_first"], True)

        self.assertEqual(len(self.log_channel.sent), 1)
        log_entry = self.log_channel.sent[0]
        log_kwargs = log_entry["kwargs"]
        log_file = log_kwargs["file"]
        self.assertIn("Ticket Transcript", log_kwargs["embed"].title)
        self.assertIsInstance(log_file.fp, io.BytesIO)
        self.assertIsNot(log_file.fp, file.fp)
        self.assertEqual(read_upload(log_file), manual_bytes)
        file.fp.seek(0)
        file.fp.read()
        self.assertEqual(read_upload(log_file), manual_bytes)

        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.trigger_type, "manual")
        self.assertEqual(row.message_count, 2)
        self.assertFalse(row.truncated)
        self.assertEqual(row.generated_by, SUPPORT_ID)
        self.assertEqual(row.log_channel_id, LOG_CHANNEL_ID)
        self.assertEqual(row.log_message_id, log_entry["message"].id)
        self.assertFalse(row.dm_sent)

        log_count = len(self.log_channel.sent)
        second = self.interaction(self.staff, channel)
        self.invoke("transcript", second)
        self.assertEqual(len(self.log_channel.sent), log_count)
        self.assertTrue(second.response.deferred)
        content_2, kwargs_2 = second.followup.messages[0]
        self.assertTrue(kwargs_2["ephemeral"])
        self.assertNotIn("copy was also posted", content_2)
        self.assertIsInstance(kwargs_2["file"].fp, io.BytesIO)
        self.assertIsNot(kwargs_2["file"].fp, kwargs["file"].fp)
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1].trigger_type, "manual")
        self.assertEqual(rows[-1].generated_by, STAFF_ID)
        self.assertIsNone(rows[-1].log_channel_id)
        self.assertIsNone(rows[-1].log_message_id)
        self.assertFalse(rows[-1].dm_sent)

    def test_transcript_log_channel_missing_or_inaccessible(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)
        self.add_history(channel, 1, "no-log")
        self.log_channel.sent.clear()

        self.configure(log_channel=False)
        missing = self.interaction(self.support, channel)
        self.invoke("transcript", missing, True)
        content, kwargs = missing.followup.messages[0]
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("No ticket log channel is configured", content)
        self.assertIn("file", kwargs)
        self.assertEqual(self.log_channel.sent, [])
        row = app.db.get_latest_ticket_transcript(ticket.ticket_id)
        self.assertEqual(row.trigger_type, "manual")
        self.assertIsNone(row.log_channel_id)
        self.assertIsNone(row.log_message_id)

        self.configure(log_channel=True)
        self.assertIsNotNone(
            app.db.get_ticket_settings(GUILD_A).log_channel_id
        )
        self.guild.channels.pop(LOG_CHANNEL_ID, None)
        inaccessible = self.interaction(self.support, channel)
        self.invoke("transcript", inaccessible, True)
        content_b, kwargs_b = inaccessible.followup.messages[0]
        self.assertTrue(kwargs_b["ephemeral"])
        self.assertIn("is not accessible", content_b)
        self.assertIn("file", kwargs_b)
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[-1].log_channel_id)
        self.assertIsNone(rows[-1].log_message_id)

    def test_transcript_per_ticket_support_role_and_permission_auth(self):
        custom_role = self.guild.add_role(
            FakeRole(CUSTOM_SUPPORT_ROLE_ID, "Billing")
        )
        custom_support = self.guild.add_member(
            FakeMember(CUSTOM_SUPPORT_ID, roles=[custom_role])
        )
        admin = self.guild.add_member(
            FakeMember(
                18999,
                permissions=FakePermissions(administrator=True),
            )
        )
        panel, _, _ = self.post_panel(style="button")
        entry, _ = self.add_category(
            panel.panel_id,
            "Billing",
            support_role=custom_role,
            ask_form=False,
            prefix="billing",
        )
        self.open_from_category(panel, entry)
        ticket = app.db.list_tickets(GUILD_A)[-1]
        channel = self.guild.get_channel(ticket.channel_id)
        self.add_history(channel, 1, "auth-msg")

        denied = self.interaction(self.support, channel)
        self.invoke("transcript", denied)
        self.assertIn("support role", self.texts(denied).lower())
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])

        custom = self.interaction(custom_support, channel)
        self.invoke("transcript", custom)
        self.assertEqual(len(custom.followup.messages), 1)
        self.assertIn("file", custom.followup.messages[0][1])

        staff = self.interaction(self.staff, channel)
        self.invoke("transcript", staff)
        self.assertEqual(len(staff.followup.messages), 1)
        self.assertIn("file", staff.followup.messages[0][1])

        administrator = self.interaction(admin, channel)
        self.invoke("transcript", administrator)
        self.assertEqual(len(administrator.followup.messages), 1)
        self.assertIn("file", administrator.followup.messages[0][1])

        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [row.trigger_type for row in rows],
            ["manual", "manual", "manual"],
        )
        self.assertEqual(
            [row.generated_by for row in rows],
            [CUSTOM_SUPPORT_ID, STAFF_ID, 18999],
        )

    def test_transcript_generation_and_log_failure_report_cleanly(self):
        _, panel_view, _ = self.post_panel()
        ticket, channel, _, _, _ = self.open_ticket(panel_view)
        self.log_channel.sent.clear()
        channel.history_error = RuntimeError("history boom")
        failed = self.interaction(self.support, channel)
        self.invoke("transcript", failed)

        self.assertTrue(failed.response.deferred)
        self.assertEqual(len(failed.followup.messages), 1)
        content, kwargs = failed.followup.messages[0]
        self.assertIn("Could not generate the transcript", content)
        self.assertTrue(kwargs["ephemeral"])
        self.assertIsNone(kwargs.get("file"))
        self.assertEqual(app.db.list_ticket_transcripts(ticket.ticket_id), [])
        self.assertEqual(self.log_channel.sent, [])

        channel.history_error = None
        self.add_history(channel, 1, "log-fail")
        self.log_channel.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"),
            "Missing Permissions",
        )
        log_failed = self.interaction(self.support, channel)
        self.invoke("transcript", log_failed, True)
        content_b, kwargs_b = log_failed.followup.messages[0]
        self.assertIn("could not be posted", content_b)
        self.assertTrue(kwargs_b["ephemeral"])
        self.assertIn("file", kwargs_b)
        self.assertEqual(self.log_channel.sent, [])
        rows = app.db.list_ticket_transcripts(ticket.ticket_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].trigger_type, "manual")
        self.assertIsNone(rows[0].log_channel_id)
        self.assertIsNone(rows[0].log_message_id)


if __name__ == "__main__":
    unittest.main()
