"""Phase 19 offline tests for the community.applications module (Step 1)."""

import asyncio
import dataclasses
import json
import os
import sqlite3
import sys
import tempfile
import datetime
import time
import unittest
from types import SimpleNamespace

import discord
from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase19_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase19.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry

GUILD_A = 190000000000000001
GUILD_B = 190000000000000002
PANEL_CHANNEL_ID = 190000000000005001
REVIEW_CHANNEL_ID = 190000000000005002
OTHER_CHANNEL_ID = 190000000000005003
REVIEWER_ROLE_ID = 19101
ACCEPT_ROLE_ID = 19102
REMOVE_ROLE_ID = 19103
REQUIRED_ROLE_ID = 19104
ACTOR_ID = 19201
ADMIN_ID = 19202
MEMBER_ID = 19203
BOT_ID = 19299

CUSTOM_EMOJI = "<:badge:123456789012345678>"
CUSTOM_EMOJI_ID = 123456789012345678

APPLICATION_ADMIN_COMMANDS = (
    "/application form create",
    "/application form config",
    "/application form list",
    "/application form toggle",
    "/application form delete",
    "/application question add",
    "/application question list",
    "/application question remove",
    "/application question move",
    "/application panel",
    "/application queue",
    "/application review",
)
APPLICATION_MEMBER_COMMANDS = (
    "/application status",
    "/application withdraw",
)
APPLICATION_COMMANDS = (
    APPLICATION_ADMIN_COMMANDS + APPLICATION_MEMBER_COMMANDS
)


class FakePermissions:
    def __init__(self, **values):
        for name in ("administrator", "manage_guild"):
            setattr(self, name, bool(values.get(name, False)))


class FakeRole:
    def __init__(self, role_id, name="Role"):
        self.id = role_id
        self.name = name
        self.mention = f"<@&{role_id}>"


class FakeMember:
    def __init__(
        self,
        user_id,
        *,
        permissions=None,
        roles=None,
        created_at=None,
    ):
        self.id = user_id
        self.guild = None
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.guild_permissions = permissions or FakePermissions()
        self.roles = list(roles or ())
        self.created_at = created_at

    async def add_roles(self, role, reason=None):
        if role not in self.roles:
            self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        if role in self.roles:
            self.roles.remove(role)


class FakeMessage:
    def __init__(self, message_id, jump_url, *, embed=None):
        self.id = message_id
        self.jump_url = jump_url
        self.embeds = [embed] if embed is not None else []
        self.edits = []
        self.edit_error = None
        self.delete_error = None
        self.delete_calls = 0
        self.deleted = False
        self.view = None

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error

        self.edits.append(kwargs)
        if "content" in kwargs:
            self.content = kwargs.get("content")

        if "embed" in kwargs:
            embed = kwargs["embed"]
            self.embeds = [embed] if embed is not None else []

        if "view" in kwargs:
            self.view = kwargs.get("view")

        return self

    async def delete(self):
        if self.delete_error is not None:
            raise self.delete_error

        self.delete_calls += 1
        self.deleted = True


class FakeChannel:
    def __init__(self, guild, channel_id, name="channel"):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.mention = f"<#{channel_id}>"
        self.sent = []
        self.messages = {}
        self.send_error = None
        self.fetch_error = None
        self.fetch_message_calls = []

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        message_id = self.guild.next_message_id()
        message = FakeMessage(
            message_id,
            f"https://discord.com/channels/{self.guild.id}/{self.id}/"
            f"{message_id}",
            embed=kwargs.get("embed"),
        )
        message.view = kwargs.get("view")
        self.messages[message_id] = message
        self.sent.append(
            {"content": content, "kwargs": kwargs, "message": message}
        )
        return message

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

    async def create_text_channel(self, name, overwrites=None, reason=None):
        channel_id = self.guild.next_message_id()
        new_channel = FakeChannel(self.guild, channel_id, name)
        new_channel.overwrites = overwrites
        new_channel.create_reason = reason
        self.guild.add_channel(new_channel)
        return new_channel

    async def delete(self, reason=None):
        self.deleted = True
        self.delete_reason = reason


class FakeGuild:
    def __init__(self, guild_id=GUILD_A):
        self.id = guild_id
        self.name = f"Phase 19 Guild {guild_id}"
        self.channels = {}
        self.roles = {}
        self.members = {}
        self._next_message_id = 190000000000020000

    def next_message_id(self):
        self._next_message_id += 1
        return self._next_message_id

    def add_channel(self, channel):
        channel.guild = self
        self.channels[channel.id] = channel
        return channel

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def add_role(self, role):
        self.roles[role.id] = role
        return role

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def add_member(self, member):
        member.guild = self
        self.members[member.id] = member
        return member

    def get_member(self, user_id):
        return self.members.get(user_id)

    
class FakeResponse:
    def __init__(self):
        self.done = False
        self.deferred = False
        self.messages = []
        self.modals = []
        self.edits = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.messages.append((content, kwargs))

    async def send_modal(self, modal):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.modals.append(modal)

    async def edit_message(self, **kwargs):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.edits.append((kwargs.get("content"), kwargs))

    async def defer(self, **kwargs):
        if self.done:
            raise AssertionError("response already done")

        self.done = True
        self.deferred = True

    

class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(
        self, guild, user, channel=None, client=None, message=None, data=None
    ):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.client = client
        self.message = message
        self.data = data
        self.response = FakeResponse()
        self.followup = FakeFollowup()


class FakeBot:
    def __init__(self, guild):
        self.guild = guild
        self.added_views = []

    def get_channel(self, channel_id):
        return self.guild.get_channel(channel_id)

    def add_view(self, view):
        self.added_views.append(view)


def reset_all():
    """Clear all test data with retry logic for SQLite busy errors."""
    max_retries = 5
    for attempt in range(max_retries):
        conn = app.db_connect()
        try:
            for table in (
                "application_answers",
                "application_submissions",
                "application_questions",
                "application_forms",
                "guild_module_state",
                "guild_modules",
                "guild_configs",
                "guild_entitlements",
                "tickets",
                "ticket_panels",
                "ticket_panel_categories",
                "ticket_transcripts",
                "ticket_snippets",
                "ticket_blacklist",
            ):
                conn.execute(f"DELETE FROM {table}")
            conn.commit()
            conn.close()
            break
        except sqlite3.OperationalError as e:
            conn.close()
            if "locked" in str(e).lower() and attempt < max_retries - 1:
                import time
                time.sleep(0.05 * (attempt + 1))
                continue
            raise
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.state.guild_entitlement_cache.clear()
    app.state.guild_config_cache.clear()
    app.applications._APPLICATION_DRAFTS_FALLBACK.clear()


def enable_applications(guild_id=GUILD_A):
    app.set_guild_mode(guild_id, "custom", {"core", "community.applications"})
    app.state.module_enabled_cache.pop(guild_id, None)
    app.state.module_mode_cache.pop(guild_id, None)


def all_embeds(interaction):
    embeds = []

    for _, kwargs in (
        interaction.response.messages + interaction.followup.messages
    ):
        if kwargs.get("embed") is not None:
            embeds.append(kwargs["embed"])

        embeds.extend(kwargs.get("embeds") or ())

    return embeds


def embed_text(embed):
    parts = [embed.title or "", embed.description or ""]

    for field in embed.fields:
        parts.append(f"{field.name}: {field.value}")

    return "\n".join(parts)


def embed_total_chars(embed):
    total = len(embed.title or "") + len(embed.description or "")
    total += len(getattr(embed.footer, "text", None) or "")
    total += len(getattr(embed.author, "name", None) or "")

    for field in embed.fields:
        total += len(field.name or "") + len(field.value or "")

    return total


class ApplicationsTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        enable_applications()
        self.guild = FakeGuild()
        self.panel_channel = self.guild.add_channel(
            FakeChannel(self.guild, PANEL_CHANNEL_ID, "apply-here")
        )
        self.review_channel = self.guild.add_channel(
            FakeChannel(self.guild, REVIEW_CHANNEL_ID, "applications-review")
        )
        self.other_channel = self.guild.add_channel(
            FakeChannel(self.guild, OTHER_CHANNEL_ID, "apply-other")
        )
        self.reviewer_role = FakeRole(REVIEWER_ROLE_ID, "Reviewer")
        self.accept_role = FakeRole(ACCEPT_ROLE_ID, "Member")
        self.remove_role = FakeRole(REMOVE_ROLE_ID, "Applicant")
        self.required_role = FakeRole(REQUIRED_ROLE_ID, "Verified")
        self.actor = FakeMember(
            ACTOR_ID, permissions=FakePermissions(manage_guild=True)
        )
        self.admin = FakeMember(
            ADMIN_ID, permissions=FakePermissions(administrator=True)
        )
        self.member = FakeMember(MEMBER_ID)
        # Add members to guild so get_member works
        self.guild.add_member(self.actor)
        self.guild.add_member(self.admin)
        self.guild.add_member(self.member)
        self.bot = FakeBot(self.guild)
        self.cog = app.applications.ApplicationsCog(self.bot)
        self.group = app.bot.tree.get_command("application")
        self.form_group = self.group.get_command("form")
        self.question_group = self.group.get_command("question")

    def tearDown(self):
        reset_all()
        self.guild._next_message_id = 190000000000020000

    def interaction(self, user=None, channel=None, message=None, data=None):
        return FakeInteraction(
            self.guild,
            user or self.actor,
            channel or self.panel_channel,
            client=self.bot,
            message=message,
            data=data,
        )

    def invoke_app(self, name, interaction, *args, **kwargs):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(
            command.callback(self.cog, interaction, *args, **kwargs)
        )
        return interaction

    def invoke_form(self, name, interaction, *args, **kwargs):
        command = self.form_group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(
            command.callback(self.cog, interaction, *args, **kwargs)
        )
        return interaction

    def invoke_question(self, name, interaction, *args, **kwargs):
        command = self.question_group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(
            command.callback(self.cog, interaction, *args, **kwargs)
        )
        return interaction

    def invoke_panel(self, interaction, slug, channel=None):
        return self.invoke_app("panel", interaction, slug, channel)

    def create_form(self, slug="staff-app", title="Staff Application", **kw):
        values = {
            "description": None,
            "review_channel_id": REVIEW_CHANNEL_ID,
            "reviewer_role_id": None,
            "accept_role_id": None,
            "remove_role_id": None,
            "required_role_id": None,
            "min_account_days": 0,
            "cooldown_hours": 0,
            "button_label": "Apply",
            "button_emoji": None,
            "created_by": ACTOR_ID,
        }
        values.update(kw)
        guild_id = values.pop("guild_id", GUILD_A)
        form_id = app.db.create_application_form(
            guild_id, slug, title, **values
        )
        return app.db.get_application_form(form_id)

    def post_panel(self, slug_or_form, *, channel=None, user=None):
        slug = getattr(slug_or_form, "slug", slug_or_form)
        target = channel or self.panel_channel
        interaction = self.interaction(user or self.actor, target)
        self.invoke_panel(interaction, slug)
        form = app.db.get_application_form_by_slug(GUILD_A, slug)
        message = (
            target.messages.get(form.panel_message_id)
            if form is not None
            else None
        )
        view = message.view if message is not None else None
        return form, message, view, interaction

    @staticmethod
    def texts(interaction):
        messages = interaction.response.messages + interaction.followup.messages
        return "\n".join(str(item[0] or "") for item in messages)

    def leaf_commands(self):
        return [
            command
            for command in self.group.walk_commands()
            if isinstance(command, app_commands.Command)
        ]


class TestApplicationDatabase(ApplicationsTestCase):
    def test_schema_tables_columns_indexes_and_idempotent_init(self):
        tables = {
            "application_forms": [
                "form_id",
                "guild_id",
                "slug",
                "title",
                "description",
                "panel_channel_id",
                "panel_message_id",
                "review_channel_id",
                "reviewer_role_id",
                "accept_role_id",
                "remove_role_id",
                "required_role_id",
                "min_account_days",
                "cooldown_hours",
                "button_label",
                "button_emoji",
                "is_open",
                "created_by",
                "created_at",
                "updated_at",
            ],
            "application_questions": [
                "question_id",
                "form_id",
                "guild_id",
                "position",
                "prompt",
                "field_type",
                "options_json",
                "is_required",
                "placeholder",
                "max_length",
                "created_at",
            ],
            "application_submissions": [
                "submission_id",
                "form_id",
                "guild_id",
                "applicant_id",
                "status",
                "review_channel_id",
                "review_message_id",
                "reviewer_id",
                "review_reason",
                "interview_ticket_id",
                "created_at",
                "reviewed_at",
            ],
            "application_answers": [
                "answer_id",
                "submission_id",
                "question_id",
                "question_snapshot",
                "answer_text",
                "position",
            ],
        }
        expected_indexes = {
            "idx_application_forms_guild_slug": (
                "application_forms",
                ["guild_id", "slug"],
            ),
            "idx_application_questions_form_position": (
                "application_questions",
                ["form_id", "position"],
            ),
            "idx_application_submissions_lookup": (
                "application_submissions",
                ["guild_id", "form_id", "applicant_id", "status"],
            ),
            "idx_application_answers_submission": (
                "application_answers",
                ["submission_id", "position"],
            ),
        }
        conn = app.db_connect()

        try:
            for table, expected_columns in tables.items():
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = ?",
                    (table,),
                ).fetchone()
                self.assertIsNotNone(row, table)
                columns = [
                    info[1]
                    for info in conn.execute(
                        f"PRAGMA table_info({table})"
                    ).fetchall()
                ]
                self.assertEqual(columns, expected_columns, table)

            for index_name, (table, expected_columns) in (
                expected_indexes.items()
            ):
                row = conn.execute(
                    "SELECT tbl_name FROM sqlite_master WHERE type = 'index' "
                    "AND name = ?",
                    (index_name,),
                ).fetchone()
                self.assertIsNotNone(row, index_name)
                self.assertEqual(row[0], table, index_name)
                columns = [
                    info[2]
                    for info in conn.execute(
                        f"PRAGMA index_info('{index_name}')"
                    ).fetchall()
                ]
                self.assertEqual(columns, expected_columns, index_name)

            unique_slug_indexes = []

            for row in conn.execute(
                "PRAGMA index_list(application_forms)"
            ).fetchall():
                index_name = row[1]
                is_unique = bool(row[2])

                if not is_unique:
                    continue

                columns = [
                    info[2]
                    for info in conn.execute(
                        f"PRAGMA index_info('{index_name}')"
                    ).fetchall()
                ]

                if columns == ["guild_id", "slug"]:
                    unique_slug_indexes.append(index_name)

            self.assertTrue(unique_slug_indexes)
            created_at = "2026-01-01T00:00:00+00:00"
            conn.execute(
                "INSERT INTO application_forms "
                "(guild_id, slug, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (GUILD_A, "dup-form", "Dup", created_at, created_at),
            )
            conn.commit()

            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO application_forms "
                    "(guild_id, slug, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (GUILD_A, "dup-form", "Dup 2", created_at, created_at),
                )
            conn.rollback()
        finally:
            conn.close()

        app.db._init_db_sync()
        app.db._init_db_sync()
        form = app.db.get_application_form_by_slug(GUILD_A, "dup-form")
        self.assertIsNotNone(form)
        self.assertEqual(form.title, "Dup")
        self.assertEqual(form.button_label, "Apply")
        self.assertTrue(form.is_open)
        conn = app.db_connect()

        try:
            names = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            for index_name in expected_indexes:
                self.assertIn(index_name, names)
        finally:
            conn.close()

    def test_dataclasses_and_constants_match_schema(self):
        self.assertEqual(
            app.db.APPLICATION_FIELD_TYPES,
            ("short", "paragraph", "yes_no", "choice"),
        )
        self.assertEqual(
            app.db.APPLICATION_SUBMISSION_STATUSES,
            ("pending", "accepted", "denied", "hold", "withdrawn"),
        )
        self.assertEqual(app.db.APPLICATION_SLUG_MAX_LENGTH, 50)
        self.assertEqual(app.db.APPLICATION_QUESTIONS_MAX, 25)
        self.assertEqual(app.db.APPLICATION_CHOICE_MIN_OPTIONS, 2)
        self.assertEqual(app.db.APPLICATION_CHOICE_MAX_OPTIONS, 20)

        expected_fields = {
            app.db.ApplicationForm: {
                "form_id",
                "guild_id",
                "slug",
                "title",
                "description",
                "panel_channel_id",
                "panel_message_id",
                "review_channel_id",
                "reviewer_role_id",
                "accept_role_id",
                "remove_role_id",
                "required_role_id",
                "min_account_days",
                "cooldown_hours",
                "button_label",
                "button_emoji",
                "is_open",
                "created_by",
                "created_at",
                "updated_at",
            },
            app.db.ApplicationQuestion: {
                "question_id",
                "form_id",
                "guild_id",
                "position",
                "prompt",
                "field_type",
                "options_json",
                "is_required",
                "placeholder",
                "max_length",
                "created_at",
            },
            app.db.ApplicationSubmission: {
                "submission_id",
                "form_id",
                "guild_id",
                "applicant_id",
                "status",
                "review_channel_id",
                "review_message_id",
                "reviewer_id",
                "review_reason",
                "interview_ticket_id",
                "created_at",
                "reviewed_at",
            },
            app.db.ApplicationAnswer: {
                "answer_id",
                "submission_id",
                "question_id",
                "question_snapshot",
                "answer_text",
                "position",
            },
        }

        for dataclass_type, names in expected_fields.items():
            actual = {
                field.name for field in dataclasses.fields(dataclass_type)
            }
            self.assertEqual(actual, names, dataclass_type.__name__)

    def test_slug_sanitization_and_form_crud_preservation(self):
        self.assertEqual(
            app.db.application_slug("  Staff App!! 2026  "), "staff-app-2026"
        )
        self.assertEqual(app.db.application_slug("---"), "")
        self.assertEqual(len(app.db.application_slug("a" * 80)), 50)

        with self.assertRaises(ValueError):
            app.db.create_application_form(GUILD_A, "!!!", "Title")

        with self.assertRaises(ValueError):
            app.db.create_application_form(GUILD_A, "staff-app", "   ")

        with self.assertRaises(ValueError):
            app.db.create_application_form(
                GUILD_A, "staff-app", "x" * 101
            )

        with self.assertRaises(ValueError):
            app.db.create_application_form(
                GUILD_A, "staff-app", "Title", description="x" * 1001
            )

        with self.assertRaises(ValueError):
            app.db.create_application_form(
                GUILD_A, "staff-app", "Title", min_account_days=-1
            )

        with self.assertRaises(ValueError):
            app.db.create_application_form(
                GUILD_A, "staff-app", "Title", cooldown_hours=-1
            )

        form_id = app.db.create_application_form(
            GUILD_A,
            "Staff App!!",
            "Staff Application",
            description="Join our team.",
            review_channel_id=REVIEW_CHANNEL_ID,
            reviewer_role_id=REVIEWER_ROLE_ID,
            accept_role_id=ACCEPT_ROLE_ID,
            remove_role_id=REMOVE_ROLE_ID,
            required_role_id=REQUIRED_ROLE_ID,
            min_account_days=7,
            cooldown_hours=24,
            button_label="Apply Now",
            button_emoji="✅",
            created_by=ACTOR_ID,
        )
        form = app.db.get_application_form(form_id)
        self.assertIsInstance(form, app.db.ApplicationForm)
        self.assertEqual(form.guild_id, GUILD_A)
        self.assertEqual(form.slug, "staff-app")
        self.assertEqual(form.title, "Staff Application")
        self.assertEqual(form.description, "Join our team.")
        self.assertEqual(form.review_channel_id, REVIEW_CHANNEL_ID)
        self.assertEqual(form.reviewer_role_id, REVIEWER_ROLE_ID)
        self.assertEqual(form.accept_role_id, ACCEPT_ROLE_ID)
        self.assertEqual(form.remove_role_id, REMOVE_ROLE_ID)
        self.assertEqual(form.required_role_id, REQUIRED_ROLE_ID)
        self.assertEqual(form.min_account_days, 7)
        self.assertEqual(form.cooldown_hours, 24)
        self.assertEqual(form.button_label, "Apply Now")
        self.assertEqual(form.button_emoji, "✅")
        self.assertTrue(form.is_open)
        self.assertEqual(form.created_by, ACTOR_ID)
        self.assertIsNotNone(form.created_at)
        self.assertIsNotNone(form.updated_at)
        self.assertIsNone(form.panel_channel_id)
        self.assertIsNone(form.panel_message_id)

        self.assertEqual(
            app.db.get_application_form_by_slug(GUILD_A, "STAFF-app").form_id,
            form_id,
        )
        self.assertIsNone(
            app.db.get_application_form_by_slug(GUILD_B, "staff-app")
        )

        with self.assertRaises(ValueError):
            app.db.create_application_form(
                GUILD_A, "staff-app", "Duplicate"
            )

        other_id = app.db.create_application_form(
            GUILD_B, "staff-app", "Other Guild Form"
        )
        self.assertNotEqual(other_id, form_id)
        self.assertEqual(
            [item.form_id for item in app.db.list_application_forms(GUILD_A)],
            [form_id],
        )
        self.assertEqual(
            [item.form_id for item in app.db.list_application_forms(GUILD_B)],
            [other_id],
        )
        self.assertEqual(
            {item.form_id for item in app.db.list_application_forms()},
            {form_id, other_id},
        )

        self.assertTrue(
            app.db.update_application_form(form_id, title="Senior Staff")
        )
        updated = app.db.get_application_form(form_id)
        self.assertEqual(updated.title, "Senior Staff")
        self.assertEqual(updated.description, "Join our team.")
        self.assertEqual(updated.review_channel_id, REVIEW_CHANNEL_ID)
        self.assertEqual(updated.reviewer_role_id, REVIEWER_ROLE_ID)
        self.assertEqual(updated.accept_role_id, ACCEPT_ROLE_ID)
        self.assertEqual(updated.remove_role_id, REMOVE_ROLE_ID)
        self.assertEqual(updated.required_role_id, REQUIRED_ROLE_ID)
        self.assertEqual(updated.min_account_days, 7)
        self.assertEqual(updated.cooldown_hours, 24)
        self.assertEqual(updated.button_label, "Apply Now")
        self.assertEqual(updated.button_emoji, "✅")

        self.assertTrue(
            app.db.update_application_form(
                form_id,
                description=None,
                reviewer_role_id=None,
                button_emoji=None,
            )
        )
        cleared = app.db.get_application_form(form_id)
        self.assertIsNone(cleared.description)
        self.assertIsNone(cleared.reviewer_role_id)
        self.assertIsNone(cleared.button_emoji)
        self.assertEqual(cleared.title, "Senior Staff")
        self.assertEqual(cleared.review_channel_id, REVIEW_CHANNEL_ID)

        with self.assertRaises(ValueError):
            app.db.update_application_form(form_id, button_label="")
        with self.assertRaises(ValueError):
            app.db.update_application_form(form_id, title="")
        self.assertFalse(
            app.db.update_application_form(999999, title="Missing")
        )

        self.assertEqual(app.db.list_application_panel_forms(), [])
        self.assertTrue(
            app.db.set_application_form_panel(
                form_id, PANEL_CHANNEL_ID, 190000000000099001
            )
        )
        panel_forms = app.db.list_application_panel_forms()
        self.assertEqual([item.form_id for item in panel_forms], [form_id])
        self.assertEqual(panel_forms[0].panel_channel_id, PANEL_CHANNEL_ID)
        self.assertEqual(
            panel_forms[0].panel_message_id, 190000000000099001
        )
        self.assertTrue(app.db.set_application_form_open(form_id, False))
        self.assertFalse(app.db.get_application_form(form_id).is_open)
        self.assertTrue(app.db.set_application_form_open(form_id, True))
        self.assertTrue(app.db.get_application_form(form_id).is_open)

    def test_delete_form_cascades_questions_and_preserves_history(self):
        form_id = app.db.create_application_form(
            GUILD_A, "staff-app", "Staff Application"
        )
        other_form_id = app.db.create_application_form(
            GUILD_A, "builder-app", "Builder Application"
        )
        question_id = app.db.add_application_question(
            form_id, GUILD_A, "Why join?", "paragraph"
        )
        other_question_id = app.db.add_application_question(
            other_form_id, GUILD_A, "Favorite block?", "short"
        )
        conn = app.db_connect()

        try:
            cursor = conn.execute(
                "INSERT INTO application_submissions "
                "(form_id, guild_id, applicant_id, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (form_id, GUILD_A, MEMBER_ID, "2026-01-01T00:00:00+00:00"),
            )
            submission_id = int(cursor.lastrowid)
            other_cursor = conn.execute(
                "INSERT INTO application_submissions "
                "(form_id, guild_id, applicant_id, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (
                    other_form_id,
                    GUILD_A,
                    MEMBER_ID,
                    "2026-01-01T00:00:00+00:00",
                ),
            )
            other_submission_id = int(other_cursor.lastrowid)
            conn.execute(
                "INSERT INTO application_answers "
                "(submission_id, question_id, question_snapshot, "
                "answer_text, position) VALUES (?, ?, ?, ?, ?)",
                (
                    submission_id,
                    question_id,
                    "Why join?",
                    "I love the community.",
                    1,
                ),
            )
            conn.execute(
                "INSERT INTO application_answers "
                "(submission_id, question_id, question_snapshot, "
                "answer_text, position) VALUES (?, ?, ?, ?, ?)",
                (
                    other_submission_id,
                    other_question_id,
                    "Favorite block?",
                    "Stone",
                    1,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        self.assertEqual(app.db.count_application_questions(form_id), 1)
        self.assertTrue(app.db.delete_application_form(form_id))
        self.assertIsNone(app.db.get_application_form(form_id))
        self.assertEqual(app.db.list_application_questions(form_id), [])
        self.assertEqual(app.db.count_application_questions(form_id), 0)
        self.assertEqual(
            app.db.count_application_questions(other_form_id), 1
        )
        conn = app.db_connect()

        try:
            submission = conn.execute(
                "SELECT submission_id, status FROM application_submissions "
                "WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            self.assertIsNotNone(submission)
            self.assertEqual(submission[1], "pending")
            answer = conn.execute(
                "SELECT question_id, question_snapshot, answer_text, position "
                "FROM application_answers WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            self.assertIsNotNone(answer)
            self.assertIsNone(answer[0])
            self.assertEqual(answer[1], "Why join?")
            self.assertEqual(answer[2], "I love the community.")
            self.assertEqual(answer[3], 1)
            other_answer = conn.execute(
                "SELECT question_id FROM application_answers "
                "WHERE submission_id = ?",
                (other_submission_id,),
            ).fetchone()
            self.assertEqual(other_answer[0], other_question_id)
        finally:
            conn.close()

        self.assertFalse(app.db.delete_application_form(form_id))

    def test_question_helpers_validation_crud_and_renumbering(self):
        form_id = app.db.create_application_form(
            GUILD_A, "staff-app", "Staff Application"
        )
        other_form_id = app.db.create_application_form(
            GUILD_A, "builder-app", "Builder Application"
        )
        q1 = app.db.add_application_question(
            form_id,
            GUILD_A,
            "Your name",
            "short",
            required=True,
            placeholder="Alex",
            max_length=100,
        )
        q2 = app.db.add_application_question(
            form_id, GUILD_A, "Tell us more", "paragraph", required=False
        )
        q3 = app.db.add_application_question(
            form_id, GUILD_A, "Can you use voice chat?", "yes_no"
        )
        q4 = app.db.add_application_question(
            form_id,
            GUILD_A,
            "Pick a role",
            "choice",
            options="Builder, Moderator, Helper",
        )
        q5 = app.db.add_application_question(
            other_form_id,
            GUILD_A,
            "Pick a color",
            "choice",
            options=["Red", "Blue"],
        )
        questions = app.db.list_application_questions(form_id)
        self.assertEqual(
            [item.question_id for item in questions], [q1, q2, q3, q4]
        )
        self.assertEqual([item.position for item in questions], [1, 2, 3, 4])
        self.assertEqual(questions[0].placeholder, "Alex")
        self.assertEqual(questions[0].max_length, 100)
        self.assertTrue(questions[0].is_required)
        self.assertFalse(questions[1].is_required)
        self.assertIsNone(questions[0].options_json)
        self.assertEqual(questions[0].options, ())
        self.assertEqual(
            questions[3].options, ("Builder", "Moderator", "Helper")
        )
        self.assertEqual(
            json.loads(questions[3].options_json),
            ["Builder", "Moderator", "Helper"],
        )
        self.assertEqual(
            app.db.get_application_question(q4).options,
            ("Builder", "Moderator", "Helper"),
        )
        self.assertEqual(
            app.db.get_application_question(q5).options, ("Red", "Blue")
        )
        self.assertIsNone(app.db.get_application_question(999999))
        self.assertEqual(app.db.count_application_questions(form_id), 4)
        self.assertEqual(app.db.count_application_questions(other_form_id), 1)

        invalid_cases = [
            {"prompt": "Bad type", "field_type": "date"},
            {"prompt": "Missing options", "field_type": "choice"},
            {
                "prompt": "Too few",
                "field_type": "choice",
                "options": "OnlyOne",
            },
            {
                "prompt": "Too many",
                "field_type": "choice",
                "options": ",".join(f"Opt{i}" for i in range(21)),
            },
            {
                "prompt": "Duplicate",
                "field_type": "choice",
                "options": "Same, Same",
            },
            {
                "prompt": "Long option",
                "field_type": "choice",
                "options": "A" * 101 + ", B",
            },
            {
                "prompt": "Options on short",
                "field_type": "short",
                "options": "A, B",
            },
            {"prompt": "   ", "field_type": "short"},
            {"prompt": "P" * 501, "field_type": "short"},
            {
                "prompt": "Long placeholder",
                "field_type": "short",
                "placeholder": "P" * 101,
            },
            {
                "prompt": "Bad max",
                "field_type": "short",
                "max_length": 0,
            },
            {
                "prompt": "Bad max",
                "field_type": "short",
                "max_length": 4001,
            },
        ]

        for case in invalid_cases:
            with self.assertRaises(ValueError, msg=str(case)):
                app.db.add_application_question(
                    form_id, GUILD_A, **case
                )

        with self.assertRaises(ValueError):
            app.db.add_application_question(
                form_id, GUILD_B, "Wrong guild", "short"
            )
        with self.assertRaises(ValueError):
            app.db.add_application_question(
                999999, GUILD_A, "Missing form", "short"
            )
        self.assertEqual(app.db.count_application_questions(form_id), 4)
        self.assertEqual(
            app.db.move_application_question(form_id, 0, 2), False
        )
        self.assertEqual(
            app.db.move_application_question(form_id, 1, 5), False
        )
        self.assertEqual(
            app.db.move_application_question(form_id, 5, 1), False
        )
        self.assertEqual(
            app.db.move_application_question(999999, 1, 2), False
        )
        self.assertTrue(app.db.move_application_question(form_id, 1, 3))
        questions = app.db.list_application_questions(form_id)
        self.assertEqual(
            [item.question_id for item in questions], [q2, q3, q1, q4]
        )
        self.assertEqual([item.position for item in questions], [1, 2, 3, 4])
        self.assertTrue(app.db.move_application_question(form_id, 4, 1))
        questions = app.db.list_application_questions(form_id)
        self.assertEqual(
            [item.question_id for item in questions], [q4, q2, q3, q1]
        )
        self.assertEqual([item.position for item in questions], [1, 2, 3, 4])
        self.assertFalse(app.db.remove_application_question(form_id, 0))
        self.assertFalse(app.db.remove_application_question(form_id, 9))
        self.assertTrue(app.db.remove_application_question(form_id, 2))
        questions = app.db.list_application_questions(form_id)
        self.assertEqual(
            [item.question_id for item in questions], [q4, q3, q1]
        )
        self.assertEqual([item.position for item in questions], [1, 2, 3])

        conn = app.db_connect()

        try:
            cursor = conn.execute(
                "INSERT INTO application_submissions "
                "(form_id, guild_id, applicant_id, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (form_id, GUILD_A, MEMBER_ID, "2026-01-01T00:00:00+00:00"),
            )
            submission_id = int(cursor.lastrowid)
            conn.execute(
                "INSERT INTO application_answers "
                "(submission_id, question_id, question_snapshot, "
                "answer_text, position) VALUES (?, ?, ?, ?, ?)",
                (submission_id, q3, "Can you use voice chat?", "Yes", 2),
            )
            conn.commit()
        finally:
            conn.close()

        self.assertTrue(app.db.remove_application_question(form_id, 2))
        questions = app.db.list_application_questions(form_id)
        self.assertEqual([item.question_id for item in questions], [q4, q1])
        self.assertEqual([item.position for item in questions], [1, 2])
        conn = app.db_connect()

        try:
            answer = conn.execute(
                "SELECT question_id, question_snapshot, answer_text "
                "FROM application_answers WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            self.assertIsNone(answer[0])
            self.assertEqual(answer[1], "Can you use voice chat?")
            self.assertEqual(answer[2], "Yes")
        finally:
            conn.close()

        capped_form_id = app.db.create_application_form(
            GUILD_A, "capped-app", "Capped Application"
        )
        self.assertTrue(
            app.db.move_application_question(capped_form_id, 1, 1) is False
        )

        for index in range(1, 26):
            question_id = app.db.add_application_question(
                capped_form_id, GUILD_A, f"Question {index}", "short"
            )
            self.assertIsInstance(question_id, int)

        capped = app.db.list_application_questions(capped_form_id)
        self.assertEqual([item.position for item in capped], list(range(1, 26)))
        with self.assertRaises(ValueError):
            app.db.add_application_question(
                capped_form_id, GUILD_A, "Question 26", "short"
            )
        self.assertEqual(app.db.count_application_questions(capped_form_id), 25)
        self.assertTrue(
            app.db.remove_application_question(capped_form_id, 10)
        )
        capped = app.db.list_application_questions(capped_form_id)
        self.assertEqual(len(capped), 24)
        self.assertEqual([item.position for item in capped], list(range(1, 25)))
        self.assertEqual(capped[9].prompt, "Question 11")
        app.db.add_application_question(
            capped_form_id, GUILD_A, "Replacement", "short"
        )
        capped = app.db.list_application_questions(capped_form_id)
        self.assertEqual(capped[-1].position, 25)
        self.assertEqual(capped[-1].prompt, "Replacement")


class TestApplicationFormCommands(ApplicationsTestCase):
    def test_form_create_command_saves_config_and_validates(self):
        interaction = self.interaction()
        self.invoke_form(
            "create",
            interaction,
            "Staff App!!",
            "Staff Application",
            self.review_channel,
            "Join our team.",
            self.reviewer_role,
            self.accept_role,
            self.remove_role,
            self.required_role,
            7,
            24,
            "Apply Now",
            "✅",
        )
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        text = self.texts(interaction)
        self.assertIn("created", text)
        self.assertIn("staff-app", text)
        form = app.db.get_application_form_by_slug(GUILD_A, "staff-app")
        self.assertIsNotNone(form)
        self.assertEqual(form.title, "Staff Application")
        self.assertEqual(form.description, "Join our team.")
        self.assertEqual(form.review_channel_id, REVIEW_CHANNEL_ID)
        self.assertEqual(form.reviewer_role_id, REVIEWER_ROLE_ID)
        self.assertEqual(form.accept_role_id, ACCEPT_ROLE_ID)
        self.assertEqual(form.remove_role_id, REMOVE_ROLE_ID)
        self.assertEqual(form.required_role_id, REQUIRED_ROLE_ID)
        self.assertEqual(form.min_account_days, 7)
        self.assertEqual(form.cooldown_hours, 24)
        self.assertEqual(form.button_label, "Apply Now")
        self.assertEqual(form.button_emoji, "✅")
        self.assertEqual(form.created_by, ACTOR_ID)
        self.assertTrue(form.is_open)

        custom_interaction = self.interaction()
        self.invoke_form(
            "create",
            custom_interaction,
            "custom-emoji",
            "Custom Emoji",
            self.review_channel,
            button_emoji=CUSTOM_EMOJI,
        )
        custom_form = app.db.get_application_form_by_slug(
            GUILD_A, "custom-emoji"
        )
        self.assertIsNotNone(custom_form)
        self.assertEqual(custom_form.button_emoji, CUSTOM_EMOJI)
        self.assertEqual(custom_form.button_label, "Apply")

        cases = [
            (
                ("staff-app", "Duplicate", self.review_channel),
                {},
                "already exists",
            ),
            (
                ("!!!", "Bad Slug", self.review_channel),
                {},
                "slug must contain",
            ),
            (
                ("blank-title", "   ", self.review_channel),
                {},
                "title is required",
            ),
            (
                ("long-title", "T" * 101, self.review_channel),
                {},
                "100 characters or fewer",
            ),
            (
                ("long-desc", "Long Desc", self.review_channel),
                {"description": "D" * 1001},
                "1000 characters or fewer",
            ),
            (
                ("long-button", "Long Button", self.review_channel),
                {"button_label": "B" * 81},
                "80 characters or fewer",
            ),
            (
                ("bad-emoji", "Bad Emoji", self.review_channel),
                {"button_emoji": "not-an-emoji"},
                "emoji is not valid",
            ),
            (
                ("neg-days", "Neg Days", self.review_channel),
                {"min_account_days": -1},
                "Minimum account days",
            ),
            (
                ("neg-hours", "Neg Hours", self.review_channel),
                {"cooldown_hours": -1},
                "Cooldown hours",
            ),
        ]

        for args, kwargs, expected in cases:
            denied = self.interaction()
            self.invoke_form("create", denied, *args, **kwargs)
            self.assertEqual(len(denied.response.messages), 1, args[0])
            self.assertTrue(
                denied.response.messages[0][1]["ephemeral"], args[0]
            )
            self.assertIn(expected, self.texts(denied), args[0])

        foreign_guild = FakeGuild(GUILD_B)
        foreign_channel = foreign_guild.add_channel(
            FakeChannel(foreign_guild, 190000000000009000, "foreign")
        )
        foreign = self.interaction()
        self.invoke_form(
            "create",
            foreign,
            "foreign-form",
            "Foreign Form",
            foreign_channel,
        )
        self.assertIn("belongs to another server", self.texts(foreign))

        self.assertEqual(
            {item.slug for item in app.db.list_application_forms(GUILD_A)},
            {"staff-app", "custom-emoji"},
        )
        self.assertEqual(app.db.list_application_forms(GUILD_B), [])

    def test_form_config_preserves_omitted_fields_and_reports_changes(self):
        form = self.create_form(
            slug="staff-app",
            title="Staff Application",
            description="Join our team.",
            reviewer_role_id=REVIEWER_ROLE_ID,
            accept_role_id=ACCEPT_ROLE_ID,
            remove_role_id=REMOVE_ROLE_ID,
            required_role_id=REQUIRED_ROLE_ID,
            min_account_days=5,
            cooldown_hours=12,
            button_label="Apply Now",
            button_emoji="✅",
        )
        interaction = self.interaction()
        self.invoke_form(
            "config", interaction, "staff-app", button_label="Join Us"
        )
        updated = app.db.get_application_form(form.form_id)
        self.assertEqual(updated.button_label, "Join Us")
        self.assertEqual(updated.title, "Staff Application")
        self.assertEqual(updated.description, "Join our team.")
        self.assertEqual(updated.review_channel_id, REVIEW_CHANNEL_ID)
        self.assertEqual(updated.reviewer_role_id, REVIEWER_ROLE_ID)
        self.assertEqual(updated.accept_role_id, ACCEPT_ROLE_ID)
        self.assertEqual(updated.remove_role_id, REMOVE_ROLE_ID)
        self.assertEqual(updated.required_role_id, REQUIRED_ROLE_ID)
        self.assertEqual(updated.min_account_days, 5)
        self.assertEqual(updated.cooldown_hours, 12)
        self.assertEqual(updated.button_emoji, "✅")
        self.assertIn("updated", self.texts(interaction))

        newer_role = FakeRole(19199, "Senior Reviewer")
        second = self.interaction()
        self.invoke_form(
            "config",
            second,
            "staff-app",
            description="",
            reviewer_role=newer_role,
            min_account_days=10,
            cooldown_hours=24,
            button_emoji="",
        )
        cleared = app.db.get_application_form(form.form_id)
        self.assertIsNone(cleared.description)
        self.assertEqual(cleared.reviewer_role_id, 19199)
        self.assertEqual(cleared.min_account_days, 10)
        self.assertEqual(cleared.cooldown_hours, 24)
        self.assertIsNone(cleared.button_emoji)
        self.assertEqual(cleared.accept_role_id, ACCEPT_ROLE_ID)
        self.assertEqual(cleared.button_label, "Join Us")

        third = self.interaction()
        self.invoke_form(
            "config",
            third,
            "staff-app",
            title="  Staff Team  ",
            button_emoji=CUSTOM_EMOJI,
        )
        changed = app.db.get_application_form(form.form_id)
        self.assertEqual(changed.title, "Staff Team")
        self.assertEqual(changed.button_emoji, CUSTOM_EMOJI)

        noop = self.interaction()
        self.invoke_form("config", noop, "staff-app")
        self.assertIn("No changes", self.texts(noop))

        empty_title = self.interaction()
        self.invoke_form("config", empty_title, "staff-app", title="")
        self.assertIn("title cannot be empty", self.texts(empty_title))

        invalid_emoji = self.interaction()
        self.invoke_form(
            "config",
            invalid_emoji,
            "staff-app",
            button_emoji="not-an-emoji",
        )
        self.assertIn("emoji is not valid", self.texts(invalid_emoji))
        self.assertEqual(
            app.db.get_application_form(form.form_id).button_emoji,
            CUSTOM_EMOJI,
        )

        missing = self.interaction()
        self.invoke_form("config", missing, "missing-app", title="Nope")
        self.assertIn("was not found", self.texts(missing))

    def test_form_list_paginates_under_budget_with_status_and_panel(self):
        empty = self.interaction()
        self.invoke_form("list", empty)
        self.assertIn("No application forms", self.texts(empty))

        forms = []

        for index in range(40):
            slug = f"form-{index:02d}-" + "x" * 40
            title = f"Application {index:02d} " + "T" * 80
            forms.append(
                self.create_form(
                    slug=slug,
                    title=title,
                    description="Line description",
                )
            )

        app.db.set_application_form_open(forms[0].form_id, False)
        app.db.set_application_form_panel(
            forms[1].form_id, PANEL_CHANNEL_ID, 190000000000099001
        )
        app.db.add_application_question(
            forms[2].form_id, GUILD_A, "First question", "short"
        )
        app.db.add_application_question(
            forms[2].form_id, GUILD_A, "Second question", "yes_no"
        )
        interaction = self.interaction()
        self.invoke_form("list", interaction)
        embeds = all_embeds(interaction)
        self.assertGreaterEqual(len(embeds), 2)
        total_pages = len(embeds)
        combined = []

        for index, embed in enumerate(embeds, start=1):
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(embed_total_chars(embed), 3600, index)
            self.assertEqual(
                getattr(embed.footer, "text", None), f"Page {index}/{total_pages}"
            )
            combined.append(embed_text(embed))

        text = "\n".join(combined)
        self.assertIn("Closed", text)
        self.assertIn("Open", text)
        self.assertIn("Questions: 2", text)
        self.assertIn(f"<#{REVIEW_CHANNEL_ID}>", text)
        self.assertIn("Not posted", text)
        self.assertIn(f"<#{PANEL_CHANNEL_ID}>", text)
        self.assertIn("190000000000099001", text)
        self.assertIn(forms[0].slug, text)
        self.assertIn(forms[-1].slug, text)
        for _, kwargs in (
            interaction.response.messages + interaction.followup.messages
        ):
            self.assertTrue(kwargs.get("ephemeral"))

    def test_form_toggle_and_delete_commands(self):
        form = self.create_form(slug="staff-app", title="Staff Application")
        toggled = self.interaction()
        self.invoke_form("toggle", toggled, "staff-app")
        text = self.texts(toggled)
        self.assertIn("**closed**", text)
        self.assertIn("No panel is posted yet", text)
        self.assertFalse(app.db.get_application_form(form.form_id).is_open)
        self.invoke_form(
            "toggle", self.interaction(), "staff-app"
        )
        self.assertTrue(app.db.get_application_form(form.form_id).is_open)

        missing = self.interaction()
        self.invoke_form("toggle", missing, "missing-app")
        self.assertIn("was not found", self.texts(missing))

        app.db.add_application_question(
            form.form_id, GUILD_A, "Why join?", "paragraph"
        )
        posted_form, message, view, _ = self.post_panel(form)
        self.assertIsNotNone(message)
        cached_before = self.bot._application_panel_views[form.form_id]
        self.assertIs(cached_before, view)

        delete_interaction = self.interaction()
        self.invoke_form("delete", delete_interaction, "staff-app")
        text = self.texts(delete_interaction)
        self.assertIn("was deleted", text)
        self.assertIn("also removed", text)
        self.assertIsNone(app.db.get_application_form(form.form_id))
        self.assertEqual(
            app.db.list_application_questions(form.form_id), []
        )
        self.assertTrue(message.deleted)
        self.assertNotIn(form.form_id, self.bot._application_panel_views)

        missing_delete = self.interaction()
        self.invoke_form("delete", missing_delete, "staff-app")
        self.assertIn("was not found", self.texts(missing_delete))

        failing = self.create_form(
            slug="fail-delete", title="Fail Delete"
        )
        _, fail_message, _, _ = self.post_panel(failing)
        fail_message.delete_error = RuntimeError("cannot delete")
        fail_interaction = self.interaction()
        self.invoke_form("delete", fail_interaction, "fail-delete")
        fail_text = self.texts(fail_interaction)
        self.assertIn("was deleted", fail_text)
        self.assertIn("may still be visible", fail_text)
        self.assertIsNone(app.db.get_application_form(failing.form_id))

        unposted = self.create_form(
            slug="plain-delete", title="Plain Delete"
        )
        plain_interaction = self.interaction()
        self.invoke_form("delete", plain_interaction, "plain-delete")
        plain_text = self.texts(plain_interaction)
        self.assertIn("was deleted", plain_text)
        self.assertNotIn("panel message", plain_text)
        self.assertIsNone(app.db.get_application_form(unposted.form_id))


class TestApplicationQuestionCommands(ApplicationsTestCase):
    def test_question_add_validates_types_options_and_cap(self):
        form = self.create_form(slug="staff-app", title="Staff Application")

        first = self.interaction()
        self.invoke_question(
            "add",
            first,
            "staff-app",
            "Tell us about yourself",
            "short",
            None,
            True,
            "Your answer",
            200,
        )
        self.assertTrue(first.response.messages[0][1]["ephemeral"])
        self.assertIn("Added question #1", self.texts(first))
        second = self.interaction()
        self.invoke_question(
            "add",
            second,
            "staff-app",
            "Anything else?",
            "paragraph",
            None,
            False,
            None,
            None,
        )
        self.assertIn("Added question #2", self.texts(second))
        third = self.interaction()
        self.invoke_question(
            "add",
            third,
            "staff-app",
            "Can you use voice?",
            "yes_no",
            None,
            True,
            None,
            None,
        )
        fourth = self.interaction()
        self.invoke_question(
            "add",
            fourth,
            "staff-app",
            "Pick a team",
            "choice",
            "Alpha, Beta, Gamma",
            True,
            None,
            None,
        )
        self.assertIn("Added question #4", self.texts(fourth))
        questions = app.db.list_application_questions(form.form_id)
        self.assertEqual([q.position for q in questions], [1, 2, 3, 4])
        self.assertEqual(
            [q.field_type for q in questions],
            ["short", "paragraph", "yes_no", "choice"],
        )
        self.assertEqual(questions[0].placeholder, "Your answer")
        self.assertEqual(questions[0].max_length, 200)
        self.assertTrue(questions[0].is_required)
        self.assertFalse(questions[1].is_required)
        self.assertEqual(questions[3].options, ("Alpha", "Beta", "Gamma"))
        self.assertEqual(
            questions[3].options_json,
            json.dumps(["Alpha", "Beta", "Gamma"]),
        )

        invalid_cases = [
            (
                ("staff-app", "Pick one", "choice"),
                {"options": None},
                "require 2-20",
            ),
            (
                ("staff-app", "Pick one", "choice"),
                {"options": "OnlyOne"},
                "at least 2 options",
            ),
            (
                ("staff-app", "Pick one", "choice"),
                {"options": ",".join(f"Opt{i}" for i in range(21))},
                "at most 20 options",
            ),
            (
                ("staff-app", "Pick one", "choice"),
                {"options": "Same, Same"},
                "unique",
            ),
            (
                ("staff-app", "Pick one", "choice"),
                {"options": "A" * 101 + ", B"},
                "Each choice option",
            ),
            (
                ("staff-app", "Short with options", "short"),
                {"options": "A, B"},
                "only supported for `choice`",
            ),
            (
                ("staff-app", "   ", "short"),
                {},
                "prompt is required",
            ),
            (
                ("staff-app", "P" * 501, "short"),
                {},
                "500 characters or fewer",
            ),
            (
                ("staff-app", "Placeholder", "short"),
                {"placeholder": "P" * 101},
                "100 characters or fewer",
            ),
            (
                ("staff-app", "Bad max", "short"),
                {"max_length": 0},
                "between 1 and 4000",
            ),
            (
                ("staff-app", "Bad max", "short"),
                {"max_length": 4001},
                "between 1 and 4000",
            ),
            (
                ("staff-app", "Bad type", "date"),
                {},
                "invalid question field type",
            ),
            (
                ("missing-app", "Question", "short"),
                {},
                "was not found",
            ),
        ]

        for args, kwargs, expected in invalid_cases:
            interaction = self.interaction()
            self.invoke_question("add", interaction, *args, **kwargs)
            self.assertEqual(len(interaction.response.messages), 1, args)
            self.assertTrue(
                interaction.response.messages[0][1]["ephemeral"], args
            )
            self.assertIn(expected, self.texts(interaction), args)

        self.assertEqual(
            app.db.count_application_questions(form.form_id), 4
        )
        extra = 0

        while app.db.count_application_questions(form.form_id) < 25:
            extra += 1
            app.db.add_application_question(
                form.form_id, GUILD_A, f"Extra {extra}", "short"
            )

        capped = self.interaction()
        self.invoke_question(
            "add", capped, "staff-app", "One too many", "short"
        )
        self.assertIn("at most 25 questions", self.texts(capped))
        self.assertEqual(
            app.db.count_application_questions(form.form_id), 25
        )

    def test_question_list_remove_move_and_empty_form(self):
        form = self.create_form(slug="staff-app", title="Staff Application")
        prompts = ["Q1", "Q2", "Q3", "Q4"]
        app.db.add_application_question(
            form.form_id, GUILD_A, prompts[0], "short"
        )
        app.db.add_application_question(
            form.form_id, GUILD_A, prompts[1], "paragraph", required=False
        )
        app.db.add_application_question(
            form.form_id, GUILD_A, prompts[2], "yes_no"
        )
        app.db.add_application_question(
            form.form_id, GUILD_A, prompts[3], "choice", options="Yes, No"
        )

        listing = self.interaction()
        self.invoke_question("list", listing, "staff-app")
        embeds = all_embeds(listing)
        self.assertEqual(len(embeds), 1)
        self.assertLessEqual(embed_total_chars(embeds[0]), 3600)
        self.assertIn("Application Questions - staff-app", embeds[0].title)
        text = embed_text(embeds[0])
        self.assertIn("#1", text)
        self.assertIn("#4", text)
        self.assertIn("paragraph (optional)", text)
        self.assertIn("yes_no (required)", text)
        self.assertIn("choice (required)", text)
        self.assertIn("Options: Yes, No", text)
        for prompt in prompts:
            self.assertIn(prompt, text)

        removed = self.interaction()
        self.invoke_question("remove", removed, "staff-app", 2)
        remove_text = self.texts(removed)
        self.assertIn("Removed question #2", remove_text)
        self.assertIn("3 question(s) remain", remove_text)
        self.assertEqual(
            [q.prompt for q in app.db.list_application_questions(form.form_id)],
            ["Q1", "Q3", "Q4"],
        )
        self.assertEqual(
            [q.position for q in app.db.list_application_questions(form.form_id)],
            [1, 2, 3],
        )

        for args, expected in (
            (("staff-app", 0), "Position must be between 1 and 25"),
            (("staff-app", 99), "Position must be between 1 and 25"),
            (("staff-app", 4), "no question at position 4"),
            (("missing-app", 1), "was not found"),
        ):
            interaction = self.interaction()
            self.invoke_question("remove", interaction, *args)
            self.assertIn(expected, self.texts(interaction), args)

        moved = self.interaction()
        self.invoke_question("move", moved, "staff-app", 1, 3)
        self.assertIn("Moved question #1 to position #3", self.texts(moved))
        self.assertEqual(
            [q.prompt for q in app.db.list_application_questions(form.form_id)],
            ["Q3", "Q4", "Q1"],
        )
        self.assertEqual(
            [q.position for q in app.db.list_application_questions(form.form_id)],
            [1, 2, 3],
        )

        same = self.interaction()
        self.invoke_question("move", same, "staff-app", 2, 2)
        self.assertIn("already at position", self.texts(same))

        for args, expected in (
            (("staff-app", 0, 1), "Position must be between 1 and 3"),
            (("staff-app", 4, 1), "Position must be between 1 and 3"),
            (("staff-app", 1, 0), "New position must be between 1 and 3"),
            (("staff-app", 1, 4), "New position must be between 1 and 3"),
            (("missing-app", 1, 2), "was not found"),
        ):
            interaction = self.interaction()
            self.invoke_question("move", interaction, *args)
            self.assertIn(expected, self.texts(interaction), args)

        empty = self.create_form(slug="empty-app", title="Empty Application")
        empty_list = self.interaction()
        self.invoke_question("list", empty_list, "empty-app")
        self.assertIn("no questions configured", self.texts(empty_list))
        empty_remove = self.interaction()
        self.invoke_question("remove", empty_remove, "empty-app", 1)
        self.assertIn("no question at position 1", self.texts(empty_remove))
        empty_move = self.interaction()
        self.invoke_question("move", empty_move, "empty-app", 1, 1)
        self.assertIn("no questions to move", self.texts(empty_move))
        self.assertEqual(
            app.db.list_application_questions(empty.form_id), []
        )

    def test_question_list_paginates_under_budget(self):
        form = self.create_form(slug="long-app", title="Long Application")
        prompt_body = "P" * 470

        for index in range(1, 11):
            field_type = "choice" if index == 1 else "paragraph"
            kwargs = {"required": index != 2}

            if field_type == "choice":
                kwargs["options"] = "Yes, No"

            app.db.add_application_question(
                form.form_id,
                GUILD_A,
                f"Q{index} " + prompt_body,
                field_type,
                **kwargs,
            )

        interaction = self.interaction()
        self.invoke_question("list", interaction, "long-app")
        embeds = all_embeds(interaction)
        self.assertGreaterEqual(len(embeds), 2)
        combined = []

        for index, embed in enumerate(embeds, start=1):
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(embed_total_chars(embed), 3600, index)
            self.assertEqual(
                getattr(embed.footer, "text", None),
                f"Page {index}/{len(embeds)}",
            )
            combined.append(embed_text(embed))

        text = "\n".join(combined)
        self.assertIn("#1", text)
        self.assertIn("#10", text)
        self.assertIn("choice (required)", text)
        self.assertIn("paragraph (optional)", text)
        self.assertIn("Options: Yes, No", text)
        self.assertIn("Q1 " + prompt_body, text)
        self.assertIn("Q10 " + prompt_body, text)

    def test_slug_autocomplete_filters_and_respects_module_state(self):
        self.create_form(slug="staff-app", title="Staff Application")
        self.create_form(slug="builder-app", title="Builder Application")
        interaction = self.interaction(self.actor)

        choices = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "")
        )
        self.assertEqual(
            {choice.value for choice in choices},
            {"staff-app", "builder-app"},
        )

        for choice in choices:
            self.assertIsInstance(choice, app_commands.Choice)
            self.assertIn(choice.value, choice.name)

        filtered = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "staff")
        )
        self.assertEqual([choice.value for choice in filtered], ["staff-app"])
        by_title = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "builder")
        )
        self.assertEqual(
            [choice.value for choice in by_title], ["builder-app"]
        )
        none = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "zzz")
        )
        self.assertEqual(none, [])

        for index in range(30):
            self.create_form(
                slug=f"extra-{index:02d}", title=f"Extra {index:02d}"
            )

        limited = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "")
        )
        self.assertEqual(len(limited), 25)

        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        disabled = asyncio.run(
            app.applications._form_slug_autocomplete(interaction, "")
        )
        self.assertEqual(disabled, [])
        guildless = asyncio.run(
            app.applications._form_slug_autocomplete(
                SimpleNamespace(guild=None), ""
            )
        )
        self.assertEqual(guildless, [])


class TestApplicationPanelCommands(ApplicationsTestCase):
    def test_panel_post_stores_pointers_and_validates_target(self):
        form = self.create_form(
            slug="staff-app",
            title="Staff Application",
            description="Join our team.",
            button_label="Apply Now",
            button_emoji="✅",
        )
        interaction = self.interaction()
        self.invoke_panel(interaction, "staff-app")
        text = self.texts(interaction)
        self.assertIn("posted", text)
        self.assertIn(f"<#{PANEL_CHANNEL_ID}>", text)
        self.assertIn("[Jump to panel](", text)
        self.assertTrue(interaction.response.messages[0][1]["ephemeral"])
        self.assertEqual(len(self.panel_channel.sent), 1)
        sent = self.panel_channel.sent[0]
        message = sent["message"]
        view = sent["kwargs"]["view"]
        embed = sent["kwargs"]["embed"]
        self.assertEqual(embed.title, "Staff Application")
        self.assertEqual(embed.description, "Join our team.")
        self.assertEqual(embed.fields[0].name, "Status")
        self.assertEqual(embed.fields[0].value, "Open")
        self.assertIsInstance(view, app.applications.ApplicationPanelView)
        self.assertIsNone(view.timeout)
        self.assertEqual(view.form_id, form.form_id)
        self.assertEqual(
            view.apply_button.custom_id, f"app_open:{form.form_id}"
        )
        self.assertEqual(view.apply_button.label, "Apply Now")
        self.assertEqual(view.apply_button.emoji.name, "✅")
        self.assertEqual(
            view.apply_button.style, discord.ButtonStyle.primary
        )
        self.assertFalse(view.apply_button.disabled)
        self.assertEqual(sent["kwargs"]["view"], view)
        updated = app.db.get_application_form(form.form_id)
        self.assertEqual(updated.panel_channel_id, PANEL_CHANNEL_ID)
        self.assertEqual(updated.panel_message_id, message.id)
        self.assertIs(self.bot._application_panel_views[form.form_id], view)
        self.assertIn(view, self.bot.added_views)

        repost = self.interaction()
        self.invoke_panel(repost, "staff-app", self.other_channel)
        self.assertIn(
            f"<#{OTHER_CHANNEL_ID}>", self.texts(repost)
        )
        self.assertEqual(len(self.other_channel.sent), 1)
        repost_message = self.other_channel.sent[0]["message"]
        repost_view = self.other_channel.sent[0]["kwargs"]["view"]
        updated = app.db.get_application_form(form.form_id)
        self.assertEqual(updated.panel_channel_id, OTHER_CHANNEL_ID)
        self.assertEqual(updated.panel_message_id, repost_message.id)
        self.assertIsNot(
            self.bot._application_panel_views[form.form_id], view
        )
        self.assertIs(
            self.bot._application_panel_views[form.form_id], repost_view
        )

        custom = self.create_form(
            slug="custom-emoji",
            title="Custom Emoji Form",
            button_emoji=CUSTOM_EMOJI,
        )
        custom_interaction = self.interaction()
        self.invoke_panel(custom_interaction, "custom-emoji")
        custom_view = self.panel_channel.sent[-1]["kwargs"]["view"]
        self.assertEqual(custom_view.apply_button.emoji.name, "badge")
        self.assertEqual(
            custom_view.apply_button.emoji.id, CUSTOM_EMOJI_ID
        )
        self.assertEqual(custom_view.apply_button.label, "Apply")

        failing = self.create_form(slug="fail-send", title="Fail Send")
        self.other_channel.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing Access"
        )
        failed = self.interaction()
        self.invoke_panel(failed, "fail-send", self.other_channel)
        self.assertIn("could not post", self.texts(failed))
        failed_form = app.db.get_application_form(failing.form_id)
        self.assertIsNone(failed_form.panel_channel_id)
        self.assertIsNone(failed_form.panel_message_id)
        self.assertNotIn(failing.form_id, self.bot._application_panel_views)
        self.other_channel.send_error = None

        foreign_guild = FakeGuild(GUILD_B)
        foreign_channel = foreign_guild.add_channel(
            FakeChannel(foreign_guild, 190000000000009000, "foreign")
        )
        foreign = self.interaction()
        self.invoke_panel(foreign, "fail-send", foreign_channel)
        self.assertIn("belongs to another server", self.texts(foreign))
        self.assertEqual(len(foreign_channel.sent), 0)

        no_channel = FakeInteraction(
            self.guild, self.actor, None, client=self.bot
        )
        self.invoke_panel(no_channel, "fail-send")
        self.assertIn(
            "could not resolve a text channel", self.texts(no_channel)
        )

        missing = self.interaction()
        self.invoke_panel(missing, "missing-app")
        self.assertIn("was not found", self.texts(missing))
        self.assertEqual(len(self.panel_channel.sent), 2)

    def test_panel_safe_emoji_fallback_and_live_refresh_errors(self):
        form = self.create_form(
            slug="staff-app",
            title="Staff Application",
            description="Join our team.",
            button_label="Apply Now",
            button_emoji="✅",
        )
        app.db.update_application_form(
            form.form_id, button_emoji="not-an-emoji"
        )
        form, message, view, _ = self.post_panel(form)
        self.assertIsNotNone(message)
        self.assertIsNone(view.apply_button.emoji)
        self.assertEqual(view.apply_button.label, "Apply Now")
        old_view = view

        config = self.interaction()
        self.invoke_form(
            "config",
            config,
            "staff-app",
            title="Updated Title",
            description="Fresh description.",
            button_label="Apply Today",
            button_emoji="🔥",
        )
        config_text = self.texts(config)
        self.assertIn("updated", config_text)
        self.assertNotIn("could not be refreshed", config_text)
        updated = app.db.get_application_form(form.form_id)
        self.assertEqual(updated.title, "Updated Title")
        self.assertEqual(updated.description, "Fresh description.")
        self.assertEqual(updated.button_label, "Apply Today")
        self.assertEqual(updated.button_emoji, "🔥")
        self.assertEqual(updated.review_channel_id, REVIEW_CHANNEL_ID)
        self.assertEqual(len(message.edits), 1)
        self.assertEqual(message.embeds[0].title, "Updated Title")
        self.assertEqual(message.embeds[0].description, "Fresh description.")
        self.assertEqual(message.embeds[0].fields[0].value, "Open")
        refreshed_view = message.view
        self.assertIsNot(refreshed_view, old_view)
        self.assertEqual(refreshed_view.apply_button.label, "Apply Today")
        self.assertEqual(refreshed_view.apply_button.emoji.name, "🔥")
        self.assertIs(
            self.bot._application_panel_views[form.form_id], refreshed_view
        )

        config_only_channel = self.interaction()
        self.invoke_form(
            "config", config_only_channel, "staff-app",
            cooldown_hours=48,
        )
        self.assertNotIn("could not be refreshed", self.texts(config_only_channel))
        self.assertEqual(len(message.edits), 1)
        self.assertEqual(
            app.db.get_application_form(form.form_id).cooldown_hours, 48
        )

        self.panel_channel.fetch_error = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"
        )
        fetch_fail = self.interaction()
        self.invoke_form("toggle", fetch_fail, "staff-app")
        self.assertIn("could not be refreshed", self.texts(fetch_fail))
        self.assertFalse(app.db.get_application_form(form.form_id).is_open)
        self.assertEqual(len(message.edits), 1)
        self.panel_channel.fetch_error = None

        message.edit_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing Access"
        )
        edit_fail = self.interaction()
        self.invoke_form("toggle", edit_fail, "staff-app")
        self.assertIn("could not be refreshed", self.texts(edit_fail))
        self.assertTrue(app.db.get_application_form(form.form_id).is_open)
        self.assertEqual(len(message.edits), 1)
        message.edit_error = None

        closed = self.interaction()
        self.invoke_form("toggle", closed, "staff-app")
        closed_text = self.texts(closed)
        self.assertIn("**closed**", closed_text)
        self.assertNotIn("could not be refreshed", closed_text)
        self.assertFalse(app.db.get_application_form(form.form_id).is_open)
        self.assertEqual(len(message.edits), 2)
        closed_view = message.view
        self.assertTrue(closed_view.apply_button.disabled)
        self.assertEqual(
            closed_view.apply_button.style, discord.ButtonStyle.secondary
        )
        self.assertEqual(
            closed_view.apply_button.custom_id, f"app_open:{form.form_id}"
        )
        self.assertEqual(closed_view.apply_button.label, "Apply Today")
        self.assertEqual(closed_view.apply_button.emoji.name, "🔥")
        self.assertEqual(message.embeds[0].fields[0].value, "Closed")
        self.assertIs(
            self.bot._application_panel_views[form.form_id], closed_view
        )

        reopened = self.interaction()
        self.invoke_form("toggle", reopened, "staff-app")
        self.assertIn("**open**", self.texts(reopened))
        self.assertTrue(app.db.get_application_form(form.form_id).is_open)
        self.assertEqual(len(message.edits), 3)
        open_view = message.view
        self.assertFalse(open_view.apply_button.disabled)
        self.assertEqual(
            open_view.apply_button.style, discord.ButtonStyle.primary
        )
        self.assertEqual(message.embeds[0].fields[0].value, "Open")

        del self.guild.channels[PANEL_CHANNEL_ID]
        missing_channel = self.interaction()
        self.invoke_form("toggle", missing_channel, "staff-app")
        self.assertIn(
            "could not be refreshed", self.texts(missing_channel)
        )
        self.assertFalse(app.db.get_application_form(form.form_id).is_open)

        no_panel = self.create_form(
            slug="no-panel", title="No Panel"
        )
        self.assertFalse(
            asyncio.run(
                app.applications._refresh_application_panel_message(
                    self.guild, self.bot, no_panel.form_id
                )
            )
        )
        self.assertFalse(
            asyncio.run(
                app.applications._refresh_application_panel_message(
                    self.guild, self.bot, 999999
                )
            )
        )


class TestApplicationPanelPersistence(ApplicationsTestCase):
    def test_apply_button_open_closed_and_step1_placeholder(self):
        form = self.create_form(slug="staff-app", title="Staff Application")
        app.db.add_application_question(
            form.form_id, GUILD_A, "Why join?", "paragraph"
        )
        app.db.add_application_question(
            form.form_id, GUILD_A, "Can you use voice?", "yes_no"
        )
        form, message, view, _ = self.post_panel(form)
        self.assertIsNotNone(message)
        button = view.apply_button
        self.assertEqual(button.custom_id, f"app_open:{form.form_id}")
        self.assertIsNone(view.timeout)
        self.assertFalse(button.disabled)

        clicked = self.interaction(self.member, message=message)
        asyncio.run(button.callback(clicked))
        self.assertEqual(len(clicked.response.messages), 1)
        content, kwargs = clicked.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(content)
        self.assertIn("Step 1/2", kwargs["embed"].title)
        self.assertIsInstance(
            kwargs["view"], app.applications.ApplicationWizardView
        )
        self.assertEqual(clicked.followup.messages, [])
        conn = app.db_connect()

        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM application_submissions"
            ).fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            conn.close()

        closed_form = self.create_form(
            slug="closed-app", title="Closed Application"
        )
        self.post_panel(closed_form)
        toggle = self.interaction()
        self.invoke_form("toggle", toggle, "closed-app")
        closed_message = self.panel_channel.messages[
            app.db.get_application_form_by_slug(
                GUILD_A, "closed-app"
            ).panel_message_id
        ]
        closed_view = closed_message.view
        self.assertTrue(closed_view.apply_button.disabled)
        closed_click = self.interaction(self.member, message=closed_message)
        asyncio.run(closed_view.apply_button.callback(closed_click))
        content, kwargs = closed_click.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("currently closed", content)
        self.assertIn("Closed Application", content)
        self.assertEqual(closed_click.followup.messages, [])

    def test_apply_button_module_disabled_deleted_form_and_guildless(self):
        form = self.create_form(slug="staff-app", title="Staff Application")
        form, message, view, _ = self.post_panel(form)
        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        disabled_click = self.interaction(self.member, message=message)
        asyncio.run(view.apply_button.callback(disabled_click))
        content, kwargs = disabled_click.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("disabled", content)
        self.assertIn("Applications", content)
        self.assertIn("/modules enable", content)

        enable_applications()
        second = self.create_form(slug="second-app", title="Second App")
        second, second_message, second_view, _ = self.post_panel(second)
        app.db.delete_application_form(second.form_id)
        deleted_click = self.interaction(
            self.member, message=second_message
        )
        asyncio.run(second_view.apply_button.callback(deleted_click))
        content, kwargs = deleted_click.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("no longer available", content)

        other_guild = FakeGuild(GUILD_B)
        app.set_guild_mode(
            GUILD_B, "custom", {"core", "community.applications"}
        )
        app.state.module_enabled_cache.pop(GUILD_B, None)
        misuse = FakeInteraction(
            other_guild, self.member, None, client=self.bot
        )
        asyncio.run(view.apply_button.callback(misuse))
        content, kwargs = misuse.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("no longer available", content)

        guildless_view = app.applications.ApplicationPanelView(
            form.form_id,
            button_label="Apply",
            is_open=True,
            bot=self.bot,
        )
        guildless = FakeInteraction(
            None, self.member, None, client=self.bot
        )
        asyncio.run(guildless_view.apply_button.callback(guildless))
        content, kwargs = guildless.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("only be opened inside a server", content)

    def test_startup_restores_views_with_labels_states_and_skips_missing(self):
        form_a = self.create_form(
            slug="open-app",
            title="Open Application",
            button_label="Join Now",
            button_emoji="✅",
        )
        form_a, message_a, view_a, _ = self.post_panel(form_a)
        form_b = self.create_form(
            slug="closed-app",
            title="Closed Application",
            button_label="Closed Apply",
            button_emoji="🔥",
        )
        form_b, message_b, view_b, _ = self.post_panel(form_b)
        self.invoke_form("toggle", self.interaction(), "closed-app")

        deleted_form = self.create_form(
            slug="deleted-app", title="Deleted Application"
        )
        app.db.set_application_form_panel(
            deleted_form.form_id, PANEL_CHANNEL_ID, 190000000000099101
        )
        app.db.delete_application_form(deleted_form.form_id)

        missing_channel_form = self.create_form(
            slug="missing-channel-app", title="Missing Channel"
        )
        app.db.set_application_form_panel(
            missing_channel_form.form_id,
            190000000000099102,
            190000000000099103,
        )

        unposted_form = self.create_form(
            slug="unposted-app", title="Unposted Application"
        )

        new_bot = FakeBot(self.guild)
        registered = asyncio.run(
            app.applications.register_application_views(new_bot)
        )
        self.assertEqual(registered, 2)
        views = new_bot._application_panel_views
        self.assertEqual(
            set(views), {form_a.form_id, form_b.form_id}
        )
        restored_a = views[form_a.form_id]
        restored_b = views[form_b.form_id]
        self.assertIsInstance(
            restored_a, app.applications.ApplicationPanelView
        )
        self.assertIsNone(restored_a.timeout)
        self.assertEqual(restored_a.apply_button.label, "Join Now")
        self.assertEqual(restored_a.apply_button.emoji.name, "✅")
        self.assertFalse(restored_a.apply_button.disabled)
        self.assertEqual(
            restored_a.apply_button.style, discord.ButtonStyle.primary
        )
        self.assertEqual(
            restored_a.apply_button.custom_id, f"app_open:{form_a.form_id}"
        )
        self.assertIs(restored_a.bot, new_bot)
        self.assertIsNone(restored_b.timeout)
        self.assertEqual(restored_b.apply_button.label, "Closed Apply")
        self.assertEqual(restored_b.apply_button.emoji.name, "🔥")
        self.assertTrue(restored_b.apply_button.disabled)
        self.assertEqual(
            restored_b.apply_button.style, discord.ButtonStyle.secondary
        )
        self.assertEqual(
            restored_b.apply_button.custom_id, f"app_open:{form_b.form_id}"
        )
        self.assertEqual(len(new_bot.added_views), 2)
        self.assertNotIn(deleted_form.form_id, views)
        self.assertNotIn(missing_channel_form.form_id, views)
        self.assertNotIn(unposted_form.form_id, views)

        again = asyncio.run(
            app.applications.register_application_views(new_bot)
        )
        self.assertEqual(again, 2)
        self.assertEqual(len(new_bot.added_views), 2)
        self.assertIs(views[form_a.form_id], restored_a)
        self.assertIs(views[form_b.form_id], restored_b)

        self.assertEqual(
            asyncio.run(app.applications.register_application_views(None)), 0
        )


class TestApplicationGuards(ApplicationsTestCase):
    def test_all_commands_require_manage_server_or_administrator(self):
        sample_args = {
            "application form create": (
                "staff-app",
                "Staff Application",
                self.review_channel,
            ),
            "application form config": ("staff-app",),
            "application form list": (),
            "application form toggle": ("staff-app",),
            "application form delete": ("staff-app",),
            "application question add": ("staff-app", "Why join?", "short"),
            "application question list": ("staff-app",),
            "application question remove": ("staff-app", 1),
            "application question move": ("staff-app", 1, 2),
            "application panel": ("staff-app",),
        }
        leaves = self.leaf_commands()
        admin_names = set(sample_args)
        member_names = {"application status", "application withdraw"}
        reviewer_names = {"application queue", "application review"}
        self.assertEqual(
            {command.qualified_name for command in leaves},
            admin_names | member_names | reviewer_names,
        )

        for command in leaves:
            if command.qualified_name not in admin_names:
                continue

            interaction = self.interaction(self.member)
            asyncio.run(
                command.callback(
                    self.cog,
                    interaction,
                    *sample_args[command.qualified_name],
                )
            )
            self.assertEqual(
                len(interaction.response.messages),
                1,
                command.qualified_name,
            )
            content, kwargs = interaction.response.messages[0]
            self.assertTrue(
                kwargs.get("ephemeral"), command.qualified_name
            )
            self.assertIn("Manage Server", content, command.qualified_name)
            self.assertEqual(
                interaction.followup.messages,
                [],
                command.qualified_name,
            )

        status_ix = self.interaction(self.member)
        self.invoke_app("status", status_ix)
        self.assertIn("have not submitted", self.texts(status_ix))

        withdraw_ix = self.interaction(self.member)
        self.invoke_app("withdraw", withdraw_ix, 999)
        self.assertIn("was not found", self.texts(withdraw_ix))

        self.assertEqual(app.db.list_application_forms(GUILD_A), [])

        administrator = self.interaction(self.admin)
        self.invoke_form(
            "create",
            administrator,
            "admin-app",
            "Admin Application",
            self.review_channel,
        )
        self.assertIn("created", self.texts(administrator))
        self.assertIsNotNone(
            app.db.get_application_form_by_slug(GUILD_A, "admin-app")
        )

        manager = self.interaction(self.actor)
        self.invoke_form(
            "create",
            manager,
            "manager-app",
            "Manager Application",
            self.review_channel,
        )
        self.assertIn("created", self.texts(manager))
        self.assertIsNotNone(
            app.db.get_application_form_by_slug(GUILD_A, "manager-app")
        )

    def test_check_failure_handler_is_ephemeral_and_safe(self):
        interaction = self.interaction(self.member)
        asyncio.run(
            self.cog.cog_app_command_error(
                interaction, app_commands.CheckFailure("nope")
            )
        )
        self.assertEqual(len(interaction.response.messages), 1)
        content, kwargs = interaction.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("permission", content.lower())
        self.assertEqual(interaction.followup.messages, [])

        done = self.interaction(self.member)
        asyncio.run(done.response.send_message("already", ephemeral=True))
        asyncio.run(
            self.cog.cog_app_command_error(
                done, app_commands.CheckFailure("nope")
            )
        )
        self.assertEqual(len(done.response.messages), 1)
        self.assertEqual(done.followup.messages, [])

        other = self.interaction(self.member)
        asyncio.run(
            self.cog.cog_app_command_error(other, RuntimeError("boom"))
        )
        self.assertEqual(other.response.messages, [])
        self.assertEqual(other.followup.messages, [])

    def test_module_checks_disabled_by_default_and_enable_path(self):
        self.assertNotIn(
            "community.applications",
            registry.enabled_modules_for_preset("community"),
        )
        other_guild = FakeGuild(GUILD_B)
        asyncio.run(app.modules_runtime.apply_mode(GUILD_B, "community"))
        app.state.module_enabled_cache.pop(GUILD_B, None)
        self.assertFalse(
            app.modules_runtime.is_module_enabled(
                GUILD_B, "community.applications"
            )
        )
        self.assertTrue(
            app.modules_runtime.is_module_enabled(GUILD_B, "community.tickets")
        )

        leaves = self.leaf_commands()
        self.assertEqual(len(leaves), 14)

        for command in leaves:
            self.assertEqual(
                len(command.checks), 1, command.qualified_name
            )
            interaction = FakeInteraction(
                other_guild, self.member, None, client=self.bot
            )
            allowed = asyncio.run(command._check_can_run(interaction))
            self.assertFalse(allowed, command.qualified_name)
            self.assertEqual(
                len(interaction.response.messages),
                1,
                command.qualified_name,
            )
            content, kwargs = interaction.response.messages[0]
            self.assertTrue(
                kwargs.get("ephemeral"), command.qualified_name
            )
            self.assertIn("Applications", content, command.qualified_name)
            self.assertIn("disabled", content, command.qualified_name)
            self.assertIn("/modules enable", content, command.qualified_name)

        asyncio.run(
            app.modules_runtime.set_module_enabled(
                GUILD_B, "community.applications", True
            )
        )
        app.state.module_enabled_cache.pop(GUILD_B, None)
        self.assertTrue(
            app.modules_runtime.is_module_enabled(
                GUILD_B, "community.applications"
            )
        )

        for command in leaves:
            interaction = FakeInteraction(
                other_guild, self.member, None, client=self.bot
            )
            allowed = asyncio.run(command._check_can_run(interaction))
            self.assertTrue(allowed, command.qualified_name)
            self.assertEqual(
                interaction.response.messages,
                [],
                command.qualified_name,
            )


class TestApplicationRegistryAndHelp(ApplicationsTestCase):
    def test_spec_metadata_command_descriptions_and_presets(self):
        spec = registry.MODULE_SPECS["community.applications"]
        self.assertTrue(spec.implemented)
        self.assertEqual(spec.name, "Applications")
        self.assertEqual(spec.category, "community")
        self.assertTrue(spec.description.strip())
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.emoji.strip())
        self.assertTrue(spec.tagline.strip())
        self.assertTrue(spec.tagline.isascii())
        self.assertEqual(set(spec.commands), set(APPLICATION_COMMANDS))
        self.assertEqual(
            set(spec.admin_commands), set(APPLICATION_ADMIN_COMMANDS)
        )
        self.assertEqual(
            set(spec.admin_only_commands), set(APPLICATION_ADMIN_COMMANDS)
        )
        self.assertEqual(
            set(spec.member_commands), set(APPLICATION_MEMBER_COMMANDS)
        )

        for command in spec.commands:
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)

        self.assertNotIn(
            "community.applications", registry.COMMUNITY_PRESET
        )
        self.assertNotIn("community.applications", registry.HYBRID_PRESET)
        self.assertNotIn(
            "community.applications", registry.LEGACY_SEED_MODULES
        )
        for mode in ("community", "hybrid", "study", "unconfigured", "custom"):
            self.assertNotIn(
                "community.applications",
                registry.enabled_modules_for_preset(mode),
                mode,
            )

    def test_application_group_bindings_depth_and_checks(self):
        group = self.group
        self.assertIsNotNone(group)
        self.assertEqual(group.name, "application")
        self.assertEqual(len(group.commands), 7)
        self.assertEqual(
            {child.name for child in group.commands},
            {"form", "question", "panel", "status", "withdraw", "queue", "review"},
        )
        leaves = self.leaf_commands()
        self.assertEqual(
            {command.qualified_name for command in leaves},
            {
                "application form create",
                "application form config",
                "application form list",
                "application form toggle",
                "application form delete",
                "application question add",
                "application question list",
                "application question remove",
                "application question move",
                "application panel",
                "application status",
                "application withdraw",
                "application queue",
                "application review",
            },
        )
        self.assertEqual(
            {
                "/" + command.qualified_name
                for command in leaves
            },
            set(APPLICATION_COMMANDS),
        )
        cog = app.bot.get_cog("ApplicationsCog")
        self.assertIsNotNone(cog)

        for command in leaves:
            self.assertLessEqual(
                len(command.qualified_name.split()), 3, command.name
            )
            self.assertIsNotNone(command.binding, command.qualified_name)
            self.assertIs(command.binding, cog, command.qualified_name)
            self.assertGreaterEqual(
                len(command.checks), 1, command.qualified_name
            )

        self.assertIsNotNone(app.bot.tree.get_command("help"))

    def test_help_embeds_stay_within_budget_and_show_applications(self):
        all_enabled = set(registry.implemented_module_ids())
        app.set_guild_mode(GUILD_A, "custom", all_enabled)
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)
        help_command = app.bot.tree.get_command("help")
        modules_cog = app.bot.get_cog("ModulesCog")
        self.assertIsNotNone(help_command)
        self.assertIsNotNone(modules_cog)

        interaction = self.interaction(self.actor)
        asyncio.run(help_command.callback(modules_cog, interaction))
        embeds = all_embeds(interaction)
        self.assertGreaterEqual(len(embeds), 2)

        for embed in embeds:
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(embed_total_chars(embed), 3600)

        combined = "\n".join(embed_text(embed) for embed in embeds)
        self.assertIn("**Applications**", combined)

        for command in APPLICATION_COMMANDS:
            self.assertIn(command, combined)

        member_interaction = self.interaction(self.member)
        asyncio.run(
            help_command.callback(modules_cog, member_interaction)
        )
        member_embeds = all_embeds(member_interaction)
        self.assertGreaterEqual(len(member_embeds), 1)
        member_text = "\n".join(
            embed_text(embed) for embed in member_embeds
        )
        for embed in member_embeds:
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(embed_total_chars(embed), 3600)

        self.assertIn("**Applications**", member_text)

        for command in APPLICATION_MEMBER_COMMANDS:
            self.assertIn(command, member_text)

        for command in APPLICATION_ADMIN_COMMANDS:
            self.assertNotIn(command, member_text)

def _set_modal_value(modal, question_id, value):
    field = modal._inputs[question_id]

    if isinstance(getattr(type(field), "value", None), property):
        field._value = value
    else:
        field.value = value


def _control(view, custom_id):
    for child in view.children:
        if getattr(child, "custom_id", None) == custom_id:
            return child

    raise AssertionError(f"control {custom_id!r} not found")


class TestApplicationSubmissionDB(ApplicationsTestCase):
    def test_submission_create_atomic_lookup_list_and_withdraw(self):
        form = self.create_form(slug="staff-app", title="Staff Application")
        q1 = app.db.add_application_question(
            form.form_id, GUILD_A, "Why join?", "short"
        )
        q2 = app.db.add_application_question(
            form.form_id, GUILD_A, "Notes?", "paragraph", required=False
        )

        with self.assertRaises(ValueError):
            app.db.create_submission_with_answers(
                form.form_id,
                GUILD_A,
                MEMBER_ID,
                [
                    {
                        "question_id": q1,
                        "question_snapshot": "Why join?",
                        "answer_text": "To help",
                        "position": 1,
                    },
                    {
                        "question_id": q2,
                        "question_snapshot": "Notes?",
                        "answer_text": "Dup pos",
                        "position": 1,
                    },
                ],
            )

        self.assertEqual(
            app.db.list_user_submissions(GUILD_A, MEMBER_ID), []
        )

        sub = app.db.create_submission_with_answers(
            form.form_id,
            GUILD_A,
            MEMBER_ID,
            [
                {
                    "question_id": q1,
                    "question_snapshot": "Why join?",
                    "answer_text": "To help",
                    "position": 1,
                },
                {
                    "question_id": q2,
                    "question_snapshot": "Notes?",
                    "answer_text": None,
                    "position": 2,
                },
            ],
        )
        self.assertEqual(sub.status, "pending")
        answers = app.db.list_submission_answers(sub.submission_id)
        self.assertEqual([a.position for a in answers], [1, 2])
        self.assertEqual(answers[0].answer_text, "To help")
        self.assertIsNone(answers[1].answer_text)
        self.assertEqual(
            app.db.get_active_submission(
                GUILD_A, form.form_id, MEMBER_ID
            ).submission_id,
            sub.submission_id,
        )
        self.assertEqual(
            app.db.get_latest_submission(
                GUILD_A, form.form_id, MEMBER_ID
            ).submission_id,
            sub.submission_id,
        )
        self.assertEqual(
            app.db.list_user_submissions(GUILD_A, MEMBER_ID, limit=0), []
        )
        self.assertEqual(app.db.list_user_submissions(GUILD_B, MEMBER_ID), [])

        self.assertFalse(
            app.db.withdraw_submission(sub.submission_id, GUILD_B, MEMBER_ID)
        )
        self.assertFalse(
            app.db.withdraw_submission(sub.submission_id, GUILD_A, ACTOR_ID)
        )
        self.assertTrue(
            app.db.withdraw_submission(sub.submission_id, GUILD_A, MEMBER_ID)
        )
        self.assertFalse(
            app.db.withdraw_submission(sub.submission_id, GUILD_A, MEMBER_ID)
        )
        self.assertIsNone(
            app.db.get_active_submission(GUILD_A, form.form_id, MEMBER_ID)
        )
        self.assertEqual(
            app.db.get_submission(sub.submission_id).status, "withdrawn"
        )
        self.assertEqual(
            app.db.get_latest_submission(
                GUILD_A, form.form_id, MEMBER_ID
            ).status,
            "withdrawn",
        )


class TestApplicationSubmissionEngine(ApplicationsTestCase):
    def test_direct_modal_routing_and_submit(self):
        form = self.create_form(slug="direct-app", title="Direct App")
        q1 = app.db.add_application_question(
            form.form_id, GUILD_A, "Your timezone?", "short"
        )
        q2 = app.db.add_application_question(
            form.form_id, GUILD_A, "Why join?", "paragraph", required=False
        )
        form, message, view, _ = self.post_panel(form)

        clicked = self.interaction(self.member, message=message)
        asyncio.run(view.apply_button.callback(clicked))
        self.assertEqual(clicked.response.messages, [])
        self.assertEqual(len(clicked.response.modals), 1)
        modal = clicked.response.modals[0]
        self.assertIsInstance(modal, app.applications.ApplicationDirectModal)

        _set_modal_value(modal, q1, "IST")
        _set_modal_value(modal, q2, "")
        submitted = self.interaction(self.member, message=message)
        asyncio.run(modal.on_submit(submitted))
        text = self.texts(submitted)
        self.assertIn("Application submitted!", text)
        subs = app.db.list_user_submissions(GUILD_A, MEMBER_ID)
        self.assertEqual(len(subs), 1)
        self.assertIn(f"**#{subs[0].submission_id}**", text)
        answers = app.db.list_submission_answers(subs[0].submission_id)
        self.assertEqual([a.answer_text for a in answers], ["IST", None])

        # Long prompt (>45 chars) routes to wizard instead of direct modal.
        long_form = self.create_form(slug="long-prompt", title="Long Prompt")
        app.db.add_application_question(
            long_form.form_id, GUILD_A, "P" * 46, "short"
        )
        qs = app.db.list_application_questions(long_form.form_id)
        self.assertFalse(app.applications._can_use_direct_modal(qs))

        # 6 short questions route to wizard (2 modal steps: 5 + 1).
        six_form = self.create_form(slug="six-app", title="Six App")
        for idx in range(1, 7):
            app.db.add_application_question(
                six_form.form_id, GUILD_A, f"Q{idx}", "short"
            )
        six_qs = app.db.list_application_questions(six_form.form_id)
        self.assertFalse(app.applications._can_use_direct_modal(six_qs))
        self.assertEqual(
            [len(s) for s in app.applications._build_wizard_steps(six_qs)],
            [5, 1],
        )

    def test_wizard_full_flow_back_cancel_wrong_user_and_expiry(self):
        form = self.create_form(slug="wiz-app", title="Wizard App")
        q1 = app.db.add_application_question(
            form.form_id, GUILD_A, "Timezone?", "short"
        )
        q2 = app.db.add_application_question(
            form.form_id, GUILD_A, "Notes?", "paragraph", required=False
        )
        q3 = app.db.add_application_question(
            form.form_id, GUILD_A, "Can you use voice?", "yes_no"
        )
        q4 = app.db.add_application_question(
            form.form_id,
            GUILD_A,
            "Pick team",
            "choice",
            options="Alpha, Beta, Gamma",
        )
        form, message, panel_view, _ = self.post_panel(form)

        start = self.interaction(self.member, message=message)
        asyncio.run(panel_view.apply_button.callback(start))
        view0 = start.response.messages[0][1]["view"]
        embed0 = start.response.messages[0][1]["embed"]
        self.assertIn("Step 1/3", embed0.title)

        # Another member cannot operate someone else's wizard.
        intruder = self.interaction(self.actor, message=message)
        self.assertFalse(asyncio.run(view0.interaction_check(intruder)))
        self.assertIn("Only the member", self.texts(intruder))

        # Step 1: text batch modal.
        open_modal = self.interaction(self.member, message=message)
        asyncio.run(_control(view0, "app_wiz:answer").callback(open_modal))
        modal = open_modal.response.modals[0]
        _set_modal_value(modal, q1, "IST")
        _set_modal_value(modal, q2, "")
        step1_done = self.interaction(self.member, message=message)
        asyncio.run(modal.on_submit(step1_done))
        embed1 = step1_done.response.edits[0][1]["embed"]
        view1 = step1_done.response.edits[0][1]["view"]
        self.assertIn("Step 2/3", embed1.title)

        # Step 2: yes_no -> Yes.
        step2_done = self.interaction(self.member, message=message)
        asyncio.run(_control(view1, "app_wiz:yes").callback(step2_done))
        view2 = step2_done.response.edits[0][1]["view"]
        self.assertIn("Step 3/3", step2_done.response.edits[0][1]["embed"].title)

        # Back keeps previous answer and exposes Continue.
        backed = self.interaction(self.member, message=message)
        asyncio.run(_control(view2, "app_wiz:back").callback(backed))
        backed_view = backed.response.edits[0][1]["view"]
        continued = self.interaction(self.member, message=message)
        asyncio.run(
            _control(backed_view, "app_wiz:continue").callback(continued)
        )
        view2_again = continued.response.edits[0][1]["view"]

        # Step 3: choice select -> review.
        selected = self.interaction(
            self.member, message=message, data={"values": ["Beta"]}
        )
        asyncio.run(
            _control(view2_again, "app_wiz:select").callback(selected)
        )
        review_embed = selected.response.edits[0][1]["embed"]
        review_view = selected.response.edits[0][1]["view"]
        self.assertTrue(review_embed.title.startswith("Review Application"))

        # Submit.
        finished = self.interaction(self.member, message=message)
        asyncio.run(_control(review_view, "app_wiz:submit").callback(finished))
        done_embed = finished.response.edits[0][1]["embed"]
        self.assertEqual(done_embed.title, "Application Submitted")
        subs = app.db.list_user_submissions(GUILD_A, MEMBER_ID)
        self.assertEqual(len(subs), 1)
        self.assertEqual(
            [
                a.answer_text
                for a in app.db.list_submission_answers(subs[0].submission_id)
            ],
            ["IST", None, "Yes", "Beta"],
        )
        self.assertEqual(self.bot._application_drafts, {})

        # Cancel flow clears draft without saving.
        other_user = FakeMember(19255)
        start_cancel = self.interaction(other_user, message=message)
        asyncio.run(panel_view.apply_button.callback(start_cancel))
        cancel_view = start_cancel.response.messages[0][1]["view"]
        cancelled = self.interaction(other_user, message=message)
        asyncio.run(_control(cancel_view, "app_wiz:cancel").callback(cancelled))
        self.assertEqual(
            cancelled.response.edits[0][0],
            "Application cancelled. No submission was saved.",
        )
        self.assertEqual(app.db.list_user_submissions(GUILD_A, 19255), [])
        self.assertEqual(self.bot._application_drafts, {})

        # Expired draft rejects interaction and cleans itself up.
        exp_user = FakeMember(19256)
        start_exp = self.interaction(exp_user, message=message)
        asyncio.run(panel_view.apply_button.callback(start_exp))
        exp_view = start_exp.response.messages[0][1]["view"]
        key = app.applications._draft_key(GUILD_A, form.form_id, exp_user.id)
        self.bot._application_drafts[key].expires_at = time.monotonic() - 1
        expired_ix = self.interaction(exp_user, message=message)
        asyncio.run(_control(exp_view, "app_wiz:answer").callback(expired_ix))
        self.assertIn("expired", self.texts(expired_ix))
        self.assertNotIn(key, self.bot._application_drafts)

    def test_eligibility_guards(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        empty_form = self.create_form(slug="empty-app", title="Empty App")
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, self.member, empty_form.form_id, now=now
            )
        )
        self.assertIn("no questions configured", err)

        gated = self.create_form(
            slug="gated-app",
            title="Gated App",
            required_role_id=REQUIRED_ROLE_ID,
            min_account_days=7,
            cooldown_hours=24,
        )
        q1 = app.db.add_application_question(
            gated.form_id, GUILD_A, "Why?", "short"
        )

        # Required role deleted from guild.
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, self.member, gated.form_id, now=now
            )
        )
        self.assertIn("role that no longer exists", err)

        # Add role to guild; member lacks it.
        self.guild.add_role(self.required_role)
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, self.member, gated.form_id, now=now
            )
        )
        self.assertIn("Verified", err)

        # Unknown account age.
        no_age = FakeMember(MEMBER_ID, roles=[self.required_role])
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, no_age, gated.form_id, now=now
            )
        )
        self.assertIn("account age", err)

        # Account too young.
        young = FakeMember(
            MEMBER_ID,
            roles=[self.required_role],
            created_at=now - datetime.timedelta(days=2),
        )
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, young, gated.form_id, now=now
            )
        )
        self.assertIn("at least **7 day(s)**", err)

        # Eligible member passes.
        eligible = FakeMember(
            MEMBER_ID,
            roles=[self.required_role],
            created_at=now - datetime.timedelta(days=10),
        )
        _, qs, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, eligible, gated.form_id, now=now
            )
        )
        self.assertIsNone(err)
        self.assertEqual(len(qs), 1)

        # Pending submission locks re-apply.
        sub = app.db.create_submission_with_answers(
            gated.form_id,
            GUILD_A,
            MEMBER_ID,
            [{"question_id": q1, "question_snapshot": "Why?", "answer_text": "A", "position": 1}],
        )
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, eligible, gated.form_id, now=now
            )
        )
        self.assertIn("active submission", err)

        # Hold submission also locks re-apply.
        conn = app.db_connect()
        try:
            conn.execute(
                "UPDATE application_submissions SET status = 'hold' "
                "WHERE submission_id = ?",
                (sub.submission_id,),
            )
            conn.commit()
        finally:
            conn.close()
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, eligible, gated.form_id, now=now
            )
        )
        self.assertIn("hold", err)

        # Denied 1 hour ago triggers cooldown; 25 hours ago clears it.
        conn = app.db_connect()
        try:
            conn.execute(
                "UPDATE application_submissions SET status = 'denied', "
                "reviewed_at = ? WHERE submission_id = ?",
                ((now - datetime.timedelta(hours=1)).isoformat(), sub.submission_id),
            )
            conn.commit()
        finally:
            conn.close()
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, eligible, gated.form_id, now=now
            )
        )
        self.assertIn("cooldown", err)

        conn = app.db_connect()
        try:
            conn.execute(
                "UPDATE application_submissions SET reviewed_at = ? "
                "WHERE submission_id = ?",
                ((now - datetime.timedelta(hours=25)).isoformat(), sub.submission_id),
            )
            conn.commit()
        finally:
            conn.close()
        _, _, err = asyncio.run(
            app.applications._check_application_eligibility(
                self.guild, eligible, gated.form_id, now=now
            )
        )
        self.assertIsNone(err)

    def test_status_and_withdraw_commands_and_pagination(self):
        empty = self.interaction(self.member)
        self.invoke_app("status", empty)
        self.assertIn("have not submitted", self.texts(empty))

        form = self.create_form(slug="staff-app", title="Staff Application")
        q1 = app.db.add_application_question(
            form.form_id, GUILD_A, "Why?", "short"
        )
        sub = app.db.create_submission_with_answers(
            form.form_id,
            GUILD_A,
            MEMBER_ID,
            [{"question_id": q1, "question_snapshot": "Why?", "answer_text": "Hi", "position": 1}],
        )

        # Withdraw validation guards.
        for bad_id, expected in (
            (0, "positive number"),
            (999999, "was not found"),
        ):
            ix = self.interaction(self.member)
            self.invoke_app("withdraw", ix, bad_id)
            self.assertIn(expected, self.texts(ix))

        wrong_owner = self.interaction(self.actor)
        self.invoke_app("withdraw", wrong_owner, sub.submission_id)
        self.assertIn("only withdraw your own", self.texts(wrong_owner))

        # Status shows pending submission.
        status_ix = self.interaction(self.member)
        self.invoke_app("status", status_ix)
        status_text = embed_text(all_embeds(status_ix)[0])
        self.assertIn(f"#{sub.submission_id}", status_text)
        self.assertIn("pending", status_text)
        self.assertIn("staff-app", status_text)

        # Withdraw succeeds, repeating fails as withdrawn.
        ok = self.interaction(self.member)
        self.invoke_app("withdraw", ok, sub.submission_id)
        self.assertIn("has been withdrawn", self.texts(ok))
        again = self.interaction(self.member)
        self.invoke_app("withdraw", again, sub.submission_id)
        self.assertIn("withdrawn", self.texts(again))
        self.assertIn("cannot be withdrawn", self.texts(again))

        # Pagination stays under 3600 budget across 25 submissions.
        pager_user = FakeMember(19288)
        for idx in range(25):
            f = self.create_form(
                slug=f"page-{idx:02d}-" + "x" * 35,
                title=f"Form {idx:02d} " + "T" * 70,
            )
            fq = app.db.add_application_question(
                f.form_id, GUILD_A, "Why?", "short"
            )
            s = app.db.create_submission_with_answers(
                f.form_id,
                GUILD_A,
                pager_user.id,
                [{"question_id": fq, "question_snapshot": "Why?", "answer_text": "Ok", "position": 1}],
            )
            conn = app.db_connect()
            try:
                conn.execute(
                    "UPDATE application_submissions SET review_reason = ? "
                    "WHERE submission_id = ?",
                    ("R" * 180, s.submission_id),
                )
                conn.commit()
            finally:
                conn.close()

        paged_ix = self.interaction(pager_user)
        self.invoke_app("status", paged_ix)
        embeds = all_embeds(paged_ix)
        self.assertGreaterEqual(len(embeds), 2)
        for index, embed in enumerate(embeds, start=1):
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(embed_total_chars(embed), 3600, index)
            self.assertEqual(
                getattr(embed.footer, "text", None),
                f"Page {index}/{len(embeds)}",
            )


class TestApplicationReviewStep3(ApplicationsTestCase):
    """Step 3: Review flow, role updates, DMs, interview tickets, and startup restore."""

    def setUp(self):
        super().setUp()
        # Enable tickets module for interview ticket tests
        app.set_guild_mode(
            GUILD_A, "custom", {"core", "community.applications", "community.tickets"}
        )
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)
        # Set up ticket category and support role
        self.ticket_category = self.guild.add_channel(
            FakeChannel(self.guild, 190000000000006001, "tickets-category")
        )
        self.support_role = FakeRole(19105, "Support")
        self.guild.add_role(self.support_role)
        # Add bot as guild member (me) for interview ticket creation
        self.bot_member = FakeMember(BOT_ID)
        self.guild.add_member(self.bot_member)
        self.guild.me = self.bot_member
        app.db.save_ticket_settings(
            app.db.TicketSettings(
                guild_id=GUILD_A,
                category_id=self.ticket_category.id,
                support_role_id=self.support_role.id,
                log_channel_id=None,
                ticket_counter=0,
            )
        )

    def _make_form_with_review(
        self,
        slug="staff-app",
        title="Staff Application",
        reviewer_role_id=REVIEWER_ROLE_ID,
        accept_role_id=ACCEPT_ROLE_ID,
        remove_role_id=REMOVE_ROLE_ID,
    ):
        return self.create_form(
            slug=slug,
            title=title,
            review_channel_id=REVIEW_CHANNEL_ID,
            reviewer_role_id=reviewer_role_id,
            accept_role_id=accept_role_id,
            remove_role_id=remove_role_id,
        )

    def _submit_application(self, form, applicant=None, answers=None):
        applicant = applicant or self.member
        if answers is None:
            q1 = app.db.add_application_question(
                form.form_id, GUILD_A, "Why?", "short"
            )
            answers = [
                {
                    "question_id": q1,
                    "question_snapshot": "Why?",
                    "answer_text": "I want to help.",
                    "position": 1,
                }
            ]
        return app.db.create_submission_with_answers(
            form.form_id, GUILD_A, applicant.id, answers
        )

    # --- db.review_submission atomic transitions ---
    def test_review_submission_atomic_transitions(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        # pending -> hold
        ok = app.db.review_submission(
            sub.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID, reason="Need more info"
        )
        self.assertTrue(ok)
        held = app.db.get_submission(sub.submission_id)
        self.assertEqual(held.status, "hold")
        self.assertEqual(held.reviewer_id, ACTOR_ID)
        self.assertEqual(held.review_reason, "Need more info")

        # hold -> accepted
        ok = app.db.review_submission(
            held.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID, reason="Good"
        )
        self.assertTrue(ok)
        accepted = app.db.get_submission(held.submission_id)
        self.assertEqual(accepted.status, "accepted")

        # New pending submission -> denied
        sub2 = self._submit_application(form)
        ok = app.db.review_submission(
            sub2.submission_id, GUILD_A, "denied", reviewer_id=ACTOR_ID, reason="Not qualified"
        )
        self.assertTrue(ok)
        denied = app.db.get_submission(sub2.submission_id)
        self.assertEqual(denied.status, "denied")

        # Invalid transition: accepted -> hold (should fail, not from pending/hold)
        ok = app.db.review_submission(
            accepted.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID, reason="Oops"
        )
        self.assertFalse(ok)
        still_accepted = app.db.get_submission(accepted.submission_id)
        self.assertEqual(still_accepted.status, "accepted")

        # Invalid transition: denied -> accepted (should fail)
        ok = app.db.review_submission(
            denied.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID, reason="Changed mind"
        )
        self.assertFalse(ok)
        still_denied = app.db.get_submission(denied.submission_id)
        self.assertEqual(still_denied.status, "denied")

        # Invalid transition: withdrawn -> anything
        sub3 = self._submit_application(form)
        app.db.withdraw_submission(sub3.submission_id, GUILD_A, sub3.applicant_id)
        ok = app.db.review_submission(
            sub3.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID
        )
        self.assertFalse(ok)

        # Invalid status value
        with self.assertRaises(ValueError):
            app.db.review_submission(
                sub.submission_id, GUILD_A, "invalid", reviewer_id=ACTOR_ID
            )

    # --- db.list_open_review_submissions ---
    def test_list_open_review_submissions_filters_correctly(self):
        form = self._make_form_with_review()

        # pending with review message
        sub1 = self._submit_application(form)
        app.db.set_submission_review_message(sub1.submission_id, REVIEW_CHANNEL_ID, 1001)

        # hold with review message
        sub2 = self._submit_application(form)
        app.db.set_submission_review_message(sub2.submission_id, REVIEW_CHANNEL_ID, 1002)
        app.db.review_submission(sub2.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID)

        # pending WITHOUT review message (should not appear)
        sub3 = self._submit_application(form)

        # accepted with review message (should not appear)
        sub4 = self._submit_application(form)
        app.db.set_submission_review_message(sub4.submission_id, REVIEW_CHANNEL_ID, 1004)
        app.db.review_submission(sub4.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID)

        # denied with review message (should not appear)
        sub5 = self._submit_application(form)
        app.db.set_submission_review_message(sub5.submission_id, REVIEW_CHANNEL_ID, 1005)
        app.db.review_submission(sub5.submission_id, GUILD_A, "denied", reviewer_id=ACTOR_ID)

        # withdrawn with review message (should not appear)
        sub6 = self._submit_application(form)
        app.db.set_submission_review_message(sub6.submission_id, REVIEW_CHANNEL_ID, 1006)
        app.db.withdraw_submission(sub6.submission_id, GUILD_A, sub6.applicant_id)

        open_subs = app.db.list_open_review_submissions()
        ids = {s.submission_id for s in open_subs}
        self.assertEqual(ids, {sub1.submission_id, sub2.submission_id})
        for s in open_subs:
            self.assertIn(s.status, ("pending", "hold"))
            self.assertIsNotNone(s.review_channel_id)
            self.assertIsNotNone(s.review_message_id)

    # --- db.set_submission_interview_ticket linking once ---
    def test_set_submission_interview_ticket_atomic(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        # First link succeeds
        ok = app.db.set_submission_interview_ticket(sub.submission_id, GUILD_A, 42)
        self.assertTrue(ok)
        linked = app.db.get_submission(sub.submission_id)
        self.assertEqual(linked.interview_ticket_id, 42)

        # Second link on same submission fails (already linked)
        ok = app.db.set_submission_interview_ticket(sub.submission_id, GUILD_A, 99)
        self.assertFalse(ok)
        still_42 = app.db.get_submission(sub.submission_id)
        self.assertEqual(still_42.interview_ticket_id, 42)

        # Link on different submission succeeds
        sub2 = self._submit_application(form)
        ok = app.db.set_submission_interview_ticket(sub2.submission_id, GUILD_A, 99)
        self.assertTrue(ok)

        # Link on wrong guild fails
        ok = app.db.set_submission_interview_ticket(sub2.submission_id, GUILD_B, 100)
        self.assertFalse(ok)

    # --- ApplicationReviewView permission guards + ApplicationReviewReasonModal ---
    def _make_review_view(self, submission, status="pending", has_interview=False):
        return app.applications.ApplicationReviewView(
            submission.submission_id,
            status=status,
            has_interview_ticket=has_interview,
            bot=self.bot,
        )

    def _make_modal(self, submission_id, target_status, bot=None):
        return app.applications.ApplicationReviewReasonModal(
            submission_id, target_status, bot=bot or self.bot
        )

    async def _guard_reviewer_action(
        self, interaction, allowed_statuses, submission_id=None
    ):
        # Mirrors ApplicationReviewView._guard_reviewer_action
        guild = getattr(interaction, "guild", None)
        if guild is None:
            return None, None, None
        if not app.modules_runtime.is_module_enabled(guild.id, app.applications.APPLICATION_MODULE_ID):
            return None, None, None
        submission = await asyncio.to_thread(app.db.get_submission, submission_id or self.submission_id)
        if submission is None or submission.guild_id != guild.id:
            return None, None, None
        form = await asyncio.to_thread(app.db.get_application_form, submission.form_id)
        if not app.applications._is_reviewer(interaction.user, form, guild):
            return None, None, None
        if submission.status not in allowed_statuses:
            return None, None, None
        return guild, submission, form

    def test_review_view_permission_guards(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        # Member without reviewer role or manage_guild -> blocked
        member_ix = self.interaction(self.member)
        asyncio.run(member_ix.response.defer())  # defer for modal
        view = self._make_review_view(sub)
        # Simulate Accept button press -> should be blocked
        # The callback checks permissions, so we test via _is_reviewer directly
        self.assertFalse(app.applications._is_reviewer(self.member, form, self.guild))

        # Reviewer role -> allowed
        reviewer = FakeMember(19210, roles=[FakeRole(REVIEWER_ROLE_ID, "Reviewer")])
        self.assertTrue(app.applications._is_reviewer(reviewer, form, self.guild))

        # Manage Server -> allowed
        manager = FakeMember(19211, permissions=FakePermissions(manage_guild=True))
        self.assertTrue(app.applications._is_reviewer(manager, form, self.guild))

        # Administrator -> allowed
        admin = FakeMember(19212, permissions=FakePermissions(administrator=True))
        self.assertTrue(app.applications._is_reviewer(admin, form, self.guild))

        # No reviewer role configured -> only manage_guild works
        form2 = self._make_form_with_review(slug="other-form", reviewer_role_id=None)
        plain = FakeMember(19213)
        self.assertFalse(app.applications._is_reviewer(plain, form2, self.guild))
        self.assertTrue(app.applications._is_reviewer(manager, form2, self.guild))

    def test_review_reason_modal_submit(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        # Accept modal
        modal = self._make_modal(sub.submission_id, "accepted")
        interaction = self.interaction(self.actor)
        asyncio.run(interaction.response.defer())
        asyncio.run(modal.on_submit(interaction))
        updated = app.db.get_submission(sub.submission_id)
        self.assertEqual(updated.status, "accepted")
        self.assertEqual(updated.reviewer_id, ACTOR_ID)

        # Deny modal
        sub2 = self._submit_application(form)
        modal2 = self._make_modal(sub2.submission_id, "denied")
        interaction2 = self.interaction(self.actor)
        asyncio.run(interaction2.response.defer())
        asyncio.run(modal2.on_submit(interaction2))
        denied = app.db.get_submission(sub2.submission_id)
        self.assertEqual(denied.status, "denied")

        # Hold modal
        sub3 = self._submit_application(form)
        modal3 = self._make_modal(sub3.submission_id, "hold")
        interaction3 = self.interaction(self.actor)
        asyncio.run(interaction3.response.defer())
        asyncio.run(modal3.on_submit(interaction3))
        held = app.db.get_submission(sub3.submission_id)
        self.assertEqual(held.status, "hold")

    # --- _apply_accept_roles ---
    def test_apply_accept_roles_grants_and_removes(self):
        form = self._make_form_with_review(
            accept_role_id=ACCEPT_ROLE_ID, remove_role_id=REMOVE_ROLE_ID
        )
        self.guild.add_role(self.accept_role)
        self.guild.add_role(self.remove_role)
        sub = self._submit_application(form)

        # Member has remove_role initially
        applicant_member = FakeMember(
            sub.applicant_id,
            roles=[FakeRole(REMOVE_ROLE_ID, "Applicant")],
            created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30),
        )
        self.guild.add_member(applicant_member)

        notes = asyncio.run(
            app.applications._apply_accept_roles(self.guild, sub, form, reviewer_id=ACTOR_ID)
        )
        self.assertIn(f"Granted **{self.accept_role.name}**.", "\n".join(notes))
        self.assertIn(f"Removed **{self.remove_role.name}**.", "\n".join(notes))

        # Already has accept role -> notes it
        sub2 = self._submit_application(form)
        applicant2 = FakeMember(
            sub2.applicant_id,
            roles=[FakeRole(ACCEPT_ROLE_ID, "Member")],
        )
        self.guild.add_member(applicant2)
        notes2 = asyncio.run(
            app.applications._apply_accept_roles(self.guild, sub2, form, reviewer_id=ACTOR_ID)
        )
        self.assertIn("already had **Member**.", "\n".join(notes2))

        # Missing roles -> skipped gracefully
        form3 = self._make_form_with_review(slug="missing-roles", accept_role_id=99999, remove_role_id=88888)
        sub3 = self._submit_application(form3)
        notes3 = asyncio.run(
            app.applications._apply_accept_roles(self.guild, sub3, form3, reviewer_id=ACTOR_ID)
        )
        self.assertIn("Accept role no longer exists.", "\n".join(notes3))
        self.assertIn("Remove role no longer exists.", "\n".join(notes3))

        # Applicant not in server -> skipped
        form4 = self._make_form_with_review(slug="not-in-server")
        # Create submission with a user ID that doesn't exist in the guild
        q4 = app.db.add_application_question(form4.form_id, GUILD_A, "Why?", "short")
        sub4 = app.db.create_submission_with_answers(
            form4.form_id, GUILD_A, 999999,  # Non-existent user ID
            [{"question_id": q4, "question_snapshot": "Why?", "answer_text": "Test", "position": 1}]
        )
        notes4 = asyncio.run(
            app.applications._apply_accept_roles(self.guild, sub4, form4, reviewer_id=ACTOR_ID)
        )
        self.assertIn("no longer in the server", "\n".join(notes4))

        # Form deleted -> no roles changed
        notes5 = asyncio.run(
            app.applications._apply_accept_roles(self.guild, sub, None, reviewer_id=ACTOR_ID)
        )
        self.assertIn("Form was deleted", "\n".join(notes5))

    # --- _dm_applicant_decision ---
    def test_dm_applicant_decision_sent_and_forbidden(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        # DM succeeds
        applicant = FakeMember(
            sub.applicant_id,
            created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30),
        )
        dm_sent = []
        async def fake_send(**kwargs):
            dm_sent.append(kwargs)
        applicant.send = fake_send
        self.guild.add_member(applicant)

        sent = asyncio.run(
            app.applications._dm_applicant_decision(self.bot, self.guild, sub, form, "accepted", reason="Welcome!")
        )
        self.assertTrue(sent)
        self.assertEqual(len(dm_sent), 1)
        self.assertIn("Accepted", dm_sent[0]["embed"].description)

        # DM forbidden -> returns False
        applicant2 = FakeMember(sub.applicant_id)
        async def forbidden_send(**kwargs):
            raise discord.Forbidden(SimpleNamespace(status=403), "Cannot send")
        applicant2.send = forbidden_send
        self.guild.add_member(applicant2)

        sent2 = asyncio.run(
            app.applications._dm_applicant_decision(self.bot, self.guild, sub, form, "denied")
        )
        self.assertFalse(sent2)

        # No send method (user not found) -> returns False
        sent3 = asyncio.run(
            app.applications._dm_applicant_decision(self.bot, self.guild, sub, form, "hold")
        )
        self.assertFalse(sent3)

    # --- /application withdraw refreshes review card to withdrawn ---
    def test_withdraw_refreshes_review_card(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        # Post review card
        self.review_channel.send_error = None
        answers = app.db.list_submission_answers(sub.submission_id)
        posted, _ = asyncio.run(
            app.applications._post_application_review_card(
                self.guild, self.bot, sub, form, answers, applicant=self.member
            )
        )
        self.assertTrue(posted)
        # Re-fetch submission to get updated review_message_id
        sub = app.db.get_submission(sub.submission_id)
        self.assertIsNotNone(sub.review_message_id)

        # Withdraw via command
        withdraw_ix = self.interaction(self.member)
        self.invoke_app("withdraw", withdraw_ix, sub.submission_id)
        self.assertIn("has been withdrawn", self.texts(withdraw_ix))

        # Review card should be refreshed to withdrawn with disabled buttons
        review_msg = self.review_channel.messages.get(sub.review_message_id)
        self.assertIsNotNone(review_msg)
        self.assertTrue(len(review_msg.edits) >= 1)
        last_edit = review_msg.edits[-1]
        self.assertIn("view", last_edit)
        view = last_edit["view"]
        self.assertIsInstance(view, app.applications.ApplicationReviewView)
        for child in view.children:
            self.assertTrue(child.disabled, f"Button {child.label} should be disabled after withdraw")

    # --- register_application_views restores open pending/hold review views ---
    def test_register_application_views_restores_review_views(self):
        form = self._make_form_with_review()

        # pending with review message
        sub1 = self._submit_application(form)
        app.db.set_submission_review_message(sub1.submission_id, REVIEW_CHANNEL_ID, 2001)

        # hold with review message
        sub2 = self._submit_application(form)
        app.db.set_submission_review_message(sub2.submission_id, REVIEW_CHANNEL_ID, 2002)
        app.db.review_submission(sub2.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID)

        # accepted with review message (should NOT restore view)
        sub3 = self._submit_application(form)
        app.db.set_submission_review_message(sub3.submission_id, REVIEW_CHANNEL_ID, 2003)
        app.db.review_submission(sub3.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID)

        # pending WITHOUT review message (should NOT restore)
        sub4 = self._submit_application(form)

        registered = asyncio.run(app.applications.register_application_views(self.bot))
        # Should restore 2 views (sub1 pending, sub2 hold)
        self.assertGreaterEqual(registered, 2)

        # Views should be in bot's added_views
        review_views = [
            v for v in self.bot.added_views
            if isinstance(v, app.applications.ApplicationReviewView)
        ]
        self.assertGreaterEqual(len(review_views), 2)
        restored_ids = {v.submission_id for v in review_views}
        self.assertIn(sub1.submission_id, restored_ids)
        self.assertIn(sub2.submission_id, restored_ids)
        self.assertNotIn(sub3.submission_id, restored_ids)  # accepted -> no view
        self.assertNotIn(sub4.submission_id, restored_ids)  # no message -> no view

        # Missing channel -> skipped
        form2 = self._make_form_with_review(slug="other")
        sub5 = self._submit_application(form2)
        app.db.set_submission_review_message(sub5.submission_id, 999999999999999999, 3001)
        # Clear added_views and re-register
        self.bot.added_views.clear()
        registered2 = asyncio.run(app.applications.register_application_views(self.bot))
        # sub5 should be skipped because channel doesn't exist
        review_views2 = [
            v for v in self.bot.added_views
            if isinstance(v, app.applications.ApplicationReviewView)
        ]
        restored_ids2 = {v.submission_id for v in review_views2}
        self.assertNotIn(sub5.submission_id, restored_ids2)

    # --- create_interview_ticket + _create_interview_ticket_for_submission ---
    def test_create_interview_ticket_and_integration(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        # Post review card first
        self.review_channel.send_error = None
        answers = app.db.list_submission_answers(sub.submission_id)
        posted, _ = asyncio.run(
            app.applications._post_application_review_card(
                self.guild, self.bot, sub, form, answers, applicant=self.member
            )
        )
        self.assertTrue(posted)
        sub = app.db.get_submission(sub.submission_id)
        self.assertIsNotNone(sub.review_message_id)

        # Debug
        print(f"DEBUG: guild.me = {getattr(self.guild, 'me', 'NOT SET')}")
        if hasattr(self.guild, 'me') and self.guild.me:
            print(f"DEBUG: guild.me.id = {self.guild.me.id}")

        # Create interview ticket via integration function
        ticket_id, msg = asyncio.run(
            app.applications._create_interview_ticket_for_submission(
                self.interaction(self.actor),
                self.bot,
                self.guild,
                sub,
                form,
            )
        )
        print(f"DEBUG: ticket_id = {ticket_id}, msg = {msg}")
        self.assertIsNotNone(ticket_id)
        self.assertIn("Interview ticket", msg)
        self.assertIn(str(ticket_id), msg)

        # Ticket linked in DB
        linked = app.db.get_submission(sub.submission_id)
        self.assertEqual(linked.interview_ticket_id, ticket_id)

        # Review card refreshed (Open Interview button disabled)
        review_msg = self.review_channel.messages.get(linked.review_message_id)
        self.assertIsNotNone(review_msg)
        last_edit = review_msg.edits[-1]
        view = last_edit["view"]
        interview_btn = next(c for c in view.children if c.custom_id.startswith("app_rev:interview:"))
        self.assertTrue(interview_btn.disabled)

        # Already linked race -> returns existing ticket
        ticket_id2, msg2 = asyncio.run(
            app.applications._create_interview_ticket_for_submission(
                self.interaction(self.actor),
                self.bot,
                self.guild,
                sub,
                form,
            )
        )
        self.assertEqual(ticket_id2, ticket_id)
        self.assertIn("already linked", msg2)

        # Tickets module disabled -> fails
        app.set_guild_mode(GUILD_A, "custom", {"core", "community.applications"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)

        ticket_id3, msg3 = asyncio.run(
            app.applications._create_interview_ticket_for_submission(
                self.interaction(self.actor),
                self.bot,
                self.guild,
                sub,
                form,
            )
        )
        self.assertIsNone(ticket_id3)
        self.assertIn("disabled", msg3)

        # Re-enable tickets
        app.set_guild_mode(
            GUILD_A, "custom", {"core", "community.applications", "community.tickets"}
        )
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)

        # Applicant not in server -> fails
        form2 = self._make_form_with_review(slug="other")
        # Create submission with applicant not in guild
        q2 = app.db.add_application_question(form2.form_id, GUILD_A, "Why?", "short")
        sub2 = app.db.create_submission_with_answers(
            form2.form_id, GUILD_A, 999999,  # Non-existent user ID
            [{"question_id": q2, "question_snapshot": "Why?", "answer_text": "Test", "position": 1}]
        )
        ticket_id4, msg4 = asyncio.run(
            app.applications._create_interview_ticket_for_submission(
                self.interaction(self.actor),
                self.bot,
                self.guild,
                sub2,
                form2,
            )
        )
        self.assertIsNone(ticket_id4)
        self.assertIn("no longer in this server", msg4)

    def test_interview_callback_deferred_and_creates_ticket(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        # Post review card so view exists
        answers = app.db.list_submission_answers(sub.submission_id)
        asyncio.run(
            app.applications._post_application_review_card(
                self.guild, self.bot, sub, form, answers, applicant=self.member
            )
        )
        # Re-fetch submission to get review_message_id
        sub = app.db.get_submission(sub.submission_id)

        # Get the view from the review message
        review_msg = self.review_channel.messages.get(sub.review_message_id)
        self.assertIsNotNone(review_msg)
        view = review_msg.view
        self.assertIsInstance(view, app.applications.ApplicationReviewView)

        # Simulate clicking Open Interview button
        interaction = self.interaction(self.actor, self.review_channel, review_msg)
        interaction.message = review_msg

        asyncio.run(view._interview_callback(interaction))

        # Should have deferred and created ticket
        self.assertTrue(interaction.response.deferred)
        self.assertIn("Interview ticket", self.texts(interaction))
        updated = app.db.get_submission(sub.submission_id)
        self.assertIsNotNone(updated.interview_ticket_id)

    # --- db.list_guild_submissions ---
    def test_list_guild_submissions_filters(self):
        form = self._make_form_with_review()
        sub1 = self._submit_application(form)  # pending
        sub2 = self._submit_application(form)  # pending
        app.db.review_submission(sub2.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID)

        form2 = self._make_form_with_review(slug="other")
        sub3 = self._submit_application(form2)
        app.db.review_submission(sub3.submission_id, GUILD_A, "accepted", reviewer_id=ACTOR_ID)

        # All pending
        pending = app.db.list_guild_submissions(GUILD_A, statuses=("pending",), limit=25)
        self.assertEqual({s.submission_id for s in pending}, {sub1.submission_id})

        # All hold
        hold = app.db.list_guild_submissions(GUILD_A, statuses=("hold",), limit=25)
        self.assertEqual({s.submission_id for s in hold}, {sub2.submission_id})

        # All pending+hold
        open_subs = app.db.list_guild_submissions(GUILD_A, statuses=("pending", "hold"), limit=25)
        self.assertEqual({s.submission_id for s in open_subs}, {sub1.submission_id, sub2.submission_id})

        # Filter by form_id
        form_only = app.db.list_guild_submissions(GUILD_A, form_id=form.form_id, limit=25)
        self.assertEqual({s.submission_id for s in form_only}, {sub1.submission_id, sub2.submission_id})

        # Limit <= 0 returns []
        self.assertEqual(app.db.list_guild_submissions(GUILD_A, limit=0), [])
        self.assertEqual(app.db.list_guild_submissions(GUILD_A, limit=-5), [])

        # Other guild returns []
        self.assertEqual(app.db.list_guild_submissions(GUILD_B, limit=25), [])

        # Oldest-first ordering (submission_id ASC)
        ids = [s.submission_id for s in open_subs]
        self.assertEqual(ids, sorted(ids))

    # --- /application queue ---
    def test_queue_member_blocked(self):
        form = self._make_form_with_review()
        self._submit_application(form)

        ix = self.interaction(self.member)
        self.invoke_app("queue", ix)
        embeds = all_embeds(ix)
        if len(embeds) == 0:
            # Blocked member gets content response, not embed
            self.assertIn("**Manage Server**", self.texts(ix))
        else:
            self.assertEqual(len(embeds), 1)
            self.assertIn("**Manage Server**", embeds[0].description)

    def test_queue_reviewer_role_scoped(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        form2 = self._make_form_with_review(slug="other-form", reviewer_role_id=19106)
        self.guild.add_role(FakeRole(19106, "OtherReviewer"))
        self._submit_application(form2)

        # Reviewer for form only sees form's submissions
        reviewer = FakeMember(19220, roles=[FakeRole(REVIEWER_ROLE_ID, "Reviewer")])
        ix = self.interaction(reviewer)
        self.invoke_app("queue", ix)
        embeds = all_embeds(ix)
        self.assertEqual(len(embeds), 1)
        self.assertIn(f"#{sub.submission_id}", embeds[0].description)
        self.assertNotIn("other-form", embeds[0].description)

    def test_queue_manage_server_sees_all(self):
        form = self._make_form_with_review()
        self._submit_application(form)
        form2 = self._make_form_with_review(slug="other-form")
        self._submit_application(form2)

        ix = self.interaction(self.actor)  # has manage_guild
        self.invoke_app("queue", ix)
        embeds = all_embeds(ix)
        self.assertEqual(len(embeds), 1)
        self.assertIn("staff-app", embeds[0].description)
        self.assertIn("other-form", embeds[0].description)

    def test_queue_pagination_budget(self):
        # Test that embeds stay within budget even with many submissions
        form = self._make_form_with_review(slug="p" * 50, title="T" * 100)
        q = app.db.add_application_question(form.form_id, GUILD_A, "Why?", "short")
        for i in range(25):
            app.db.create_submission_with_answers(
                form.form_id, GUILD_A, MEMBER_ID + i,
                [{"question_id": q, "question_snapshot": "Why?", "answer_text": "Test", "position": 1}]
            )

        ix = self.interaction(self.actor)
        self.invoke_app("queue", ix)
        embeds = all_embeds(ix)
        # Budget should be respected (no embed exceeds 3600 total chars)
        for embed in embeds:
            self.assertLessEqual(embed_total_chars(embed), 3600)
        # Test direct pagination function with long lines forces split
        long_lines = ["x" * 2000 for _ in range(10)]
        embeds2 = app.applications._paginated_text_embed_pages(
            "Test", "Test (cont.)", long_lines, budget=3600
        )
        self.assertGreaterEqual(len(embeds2), 2)
        for embed in embeds2:
            self.assertLessEqual(embed_total_chars(embed), 3600)

    def test_queue_status_and_form_filters(self):
        form = self._make_form_with_review()
        sub1 = self._submit_application(form)
        sub2 = self._submit_application(form)
        app.db.review_submission(sub2.submission_id, GUILD_A, "hold", reviewer_id=ACTOR_ID)

        ix = self.interaction(self.actor)
        self.invoke_app("queue", ix, status="pending")
        embeds = all_embeds(ix)
        self.assertEqual(len(embeds), 1)
        self.assertIn(f"#{sub1.submission_id}", embeds[0].description)
        self.assertNotIn(f"#{sub2.submission_id}", embeds[0].description)

        ix2 = self.interaction(self.actor)
        self.invoke_app("queue", ix2, status="hold")
        embeds2 = all_embeds(ix2)
        self.assertEqual(len(embeds2), 1)
        self.assertIn(f"#{sub2.submission_id}", embeds2[0].description)
        self.assertNotIn(f"#{sub1.submission_id}", embeds2[0].description)

        ix3 = self.interaction(self.actor)
        self.invoke_app("queue", ix3, status="all")
        embeds3 = all_embeds(ix3)
        self.assertEqual(len(embeds3), 1)
        self.assertIn(f"#{sub1.submission_id}", embeds3[0].description)
        self.assertIn(f"#{sub2.submission_id}", embeds3[0].description)

    # --- /application review ---
    def test_review_view_recovers_deleted_review_card(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        answers = app.db.list_submission_answers(sub.submission_id)
        asyncio.run(
            app.applications._post_application_review_card(
                self.guild, self.bot, sub, form, answers, applicant=self.member
            )
        )
        sub = app.db.get_submission(sub.submission_id)
        self.assertIsNotNone(sub.review_message_id)

        # Delete the review message
        review_msg = self.review_channel.messages.pop(sub.review_message_id, None)
        self.assertIsNotNone(review_msg)

        # /application review view should show embed with current state
        ix = self.interaction(self.actor)
        self.invoke_app("review", ix, sub.submission_id, action="view")
        embeds = all_embeds(ix)
        self.assertEqual(len(embeds), 1)
        self.assertIn(f"Application #{sub.submission_id}", embeds[0].title)
        self.assertIn("Pending", embeds[0].description)

    def test_review_accept_deny_hold_actions(self):
        form = self._make_form_with_review()
        sub1 = self._submit_application(form)
        sub2 = self._submit_application(form)
        sub3 = self._submit_application(form)

        # Accept
        ix = self.interaction(self.actor)
        self.invoke_app("review", ix, sub1.submission_id, action="accept", reason="Good")
        self.assertIn("Accepted", self.texts(ix))
        self.assertEqual(app.db.get_submission(sub1.submission_id).status, "accepted")

        # Deny
        ix2 = self.interaction(self.actor)
        self.invoke_app("review", ix2, sub2.submission_id, action="deny", reason="No")
        self.assertIn("Denied", self.texts(ix2))
        self.assertEqual(app.db.get_submission(sub2.submission_id).status, "denied")

        # Hold
        ix3 = self.interaction(self.actor)
        self.invoke_app("review", ix3, sub3.submission_id, action="hold", reason="Wait")
        self.assertIn("On Hold", self.texts(ix3))
        self.assertEqual(app.db.get_submission(sub3.submission_id).status, "hold")

    def test_review_interview_action(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        # Post review card so interview can work
        answers = app.db.list_submission_answers(sub.submission_id)
        asyncio.run(
            app.applications._post_application_review_card(
                self.guild, self.bot, sub, form, answers, applicant=self.member
            )
        )

        ix = self.interaction(self.actor)
        self.invoke_app("review", ix, sub.submission_id, action="interview")
        self.assertTrue(ix.response.deferred)
        self.assertIn("Interview ticket", self.texts(ix))
        updated = app.db.get_submission(sub.submission_id)
        self.assertIsNotNone(updated.interview_ticket_id)

        # Second interview attempt -> already linked
        ix2 = self.interaction(self.actor)
        self.invoke_app("review", ix2, sub.submission_id, action="interview")
        self.assertIn("already linked", self.texts(ix2))

    def test_review_invalid_action(self):
        form = self._make_form_with_review()
        sub = self._submit_application(form)

        ix = self.interaction(self.actor)
        self.invoke_app("review", ix, sub.submission_id, action="invalid")
        self.assertIn("Invalid action", self.texts(ix))

    def test_review_permission_checks(self):
        form = self._make_form_with_review(reviewer_role_id=REVIEWER_ROLE_ID)
        self.guild.add_role(FakeRole(REVIEWER_ROLE_ID, "Reviewer"))
        sub = self._submit_application(form)

        # Member without role -> blocked
        ix = self.interaction(self.member)
        self.invoke_app("review", ix, sub.submission_id, action="view")
        self.assertIn("reviewer role", self.texts(ix))

        # Reviewer role -> allowed
        reviewer = FakeMember(19230, roles=[FakeRole(REVIEWER_ROLE_ID, "Reviewer")])
        ix2 = self.interaction(reviewer)
        self.invoke_app("review", ix2, sub.submission_id, action="view")
        self.assertIn("Application #", all_embeds(ix2)[0].title)


if __name__ == "__main__":
    unittest.main()

