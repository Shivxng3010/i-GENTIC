"""Phase 26 offline tests for manual approval / form verification."""

import asyncio
import datetime
import inspect
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace

import discord

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase26_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase26.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

applications = app.applications
db = app.db
registry = app.module_registry
runtime = app.modules_runtime

MODULE_ID = "community.applications"
AUTOROLES_MODULE_ID = "community.auto_roles"
MODERATION_MODULE_ID = "community.moderation"

GUILD_A = 260000000000000001
GUILD_B = 260000000000000002
PANEL_CHANNEL_ID = 260000000000001001
REVIEW_CHANNEL_ID = 260000000000001002
MOD_LOG_CHANNEL_ID = 260000000000001003
REVIEWER_ROLE_ID = 26201
VERIFIED_ROLE_ID = 26202
UNVERIFIED_ROLE_ID = 26203
HIGH_ROLE_ID = 26204
MANAGED_ROLE_ID = 26205
BOT_TOP_ROLE_ID = 26206
ADMIN_TOP_ROLE_ID = 26207
OWNER_TOP_ROLE_ID = 26208
ACTOR_TOP_ROLE_ID = 26209
REVIEWER_TOP_ROLE_ID = 26210
MEMBER_TOP_ROLE_ID = 26211
ADMIN_ID = 26301
OWNER_ID = 26302
ACTOR_ID = 26303
REVIEWER_USER_ID = 26304
MEMBER_ID = 26305
OTHER_MEMBER_ID = 26306
BOT_ID = 26399


def http_error(status=500, reason="Server Error", message="Boom"):
    return discord.HTTPException(
        SimpleNamespace(status=status, reason=reason), message
    )


def not_found_error():
    return discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found"), "Unknown"
    )


def forbidden_error():
    return discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"), "Missing"
    )


class FakePermissions:
    def __init__(self, **values):
        defaults = {
            "administrator": False,
            "manage_guild": False,
            "manage_roles": False,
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
        self, role_id, name="Role", *, managed=False, position=1, guild=None
    ):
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
        roles=None,
        permissions=None,
        top_role=None,
        created_at=None,
        bot=False,
    ):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.roles = list(roles or ())
        self.mention = f"<@{member_id}>"
        self.guild_permissions = permissions or FakePermissions()
        self.top_role = top_role
        self.created_at = created_at
        self.add_calls = []
        self.remove_calls = []
        self.role_events = []
        self.add_error = None
        self.remove_error = None
        self.dms = []
        self.dm_error = None

    async def add_roles(self, *roles, reason=None):
        if self.add_error is not None:
            raise self.add_error
        self.add_calls.append((tuple(roles), reason))
        for role in roles:
            self.role_events.append(("add", getattr(role, "id", None), reason))
            if not any(
                getattr(existing, "id", None) == getattr(role, "id", None)
                for existing in self.roles
            ):
                self.roles.append(role)

    async def remove_roles(self, *roles, reason=None):
        if self.remove_error is not None:
            raise self.remove_error
        self.remove_calls.append((tuple(roles), reason))
        for role in roles:
            self.role_events.append(
                ("remove", getattr(role, "id", None), reason)
            )
            self.roles = [
                existing
                for existing in self.roles
                if getattr(existing, "id", None)
                != getattr(role, "id", None)
            ]

    async def send(self, *args, **kwargs):
        if self.dm_error is not None:
            raise self.dm_error
        self.dms.append(kwargs)


class FakeMessage:
    def __init__(self, message_id, jump_url, *, embed=None):
        self.id = message_id
        self.jump_url = jump_url
        self.embeds = [embed] if embed is not None else []
        self.view = None
        self.content = None
        self.edits = []
        self.edit_error = None
        self.deleted = False

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)
        if "content" in kwargs:
            self.content = kwargs.get("content")
        if "embed" in kwargs:
            embed = kwargs.get("embed")
            self.embeds = [embed] if embed is not None else []
        if "view" in kwargs:
            self.view = kwargs.get("view")
        return self

    async def delete(self):
        self.deleted = True


class FakeChannel:
    def __init__(self, guild, channel_id, name="channel"):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.mention = f"<#{channel_id}>"
        self.messages = {}
        self.sent = []
        self.send_error = None
        self.fetch_error = None
        self.edit_error = None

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
        message.content = content
        self.messages[message_id] = message
        self.sent.append(
            {"content": content, "kwargs": kwargs, "message": message}
        )
        return message

    async def fetch_message(self, message_id):
        if self.fetch_error is not None:
            raise self.fetch_error
        message = self.messages.get(message_id)
        if message is None:
            raise not_found_error()
        if self.edit_error is not None:
            message.edit_error = self.edit_error
        return message


class FakeGuild:
    def __init__(self, guild_id=GUILD_A, name="Phase 26 Guild"):
        self.id = guild_id
        self.name = name
        self.channels = {}
        self.roles = {}
        self.members = {}
        self._next_message_id = 260000000000020000
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.me.top_role = FakeRole(
            BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self
        )
        self.me.guild_permissions = FakePermissions(manage_roles=True)
        self.owner_id = OWNER_ID
        self.member_fetch_error = None
        self.role_fetch_error = None
        self.extra_members = {}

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
        role.guild = self
        self.roles[role.id] = role
        return role

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def add_member(self, member):
        member.guild = self
        self.members[member.id] = member
        return member

    def remove_member(self, member_id):
        self.members.pop(member_id, None)

    def get_member(self, member_id):
        return self.members.get(member_id)

    async def fetch_member(self, member_id):
        if self.member_fetch_error is not None:
            raise self.member_fetch_error
        member = self.members.get(member_id) or self.extra_members.get(
            member_id
        )
        if member is None:
            raise not_found_error()
        return member

    async def fetch_role(self, role_id):
        if self.role_fetch_error is not None:
            raise self.role_fetch_error
        role = self.roles.get(role_id)
        if role is None:
            raise not_found_error()
        return role


class FakeBot:
    def __init__(self, guilds=()):
        self.guilds = list(guilds)
        self.channels = {}
        self.users = {}
        self.views = []
        self.user = SimpleNamespace(id=BOT_ID)
        self._guild_map = {guild.id: guild for guild in self.guilds}
        self.fetch_user_error = None

    def get_guild(self, guild_id):
        return self._guild_map.get(guild_id)

    def get_channel(self, channel_id):
        channel = self.channels.get(channel_id)
        if channel is not None:
            return channel
        for guild in self.guilds:
            channel = guild.get_channel(channel_id)
            if channel is not None:
                return channel
        return None

    def get_user(self, user_id):
        return self.users.get(user_id)

    async def fetch_user(self, user_id):
        if self.fetch_user_error is not None:
            raise self.fetch_user_error
        user = self.users.get(user_id)
        if user is None:
            raise not_found_error()
        return user

    def add_view(self, view):
        self.views.append(view)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.deferred = False
        self.messages = []
        self.modals = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        if self.done:
            raise AssertionError("response already done")
        self.done = True
        self.messages.append((content, kwargs))

    async def defer(self, ephemeral=False, **kwargs):
        if self.done:
            raise AssertionError("response already done")
        self.done = True
        self.deferred = True

    async def send_modal(self, modal):
        if self.done:
            raise AssertionError("response already done")
        self.done = True
        self.modals.append(modal)


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class FakeInteraction:
    def __init__(self, guild, user, channel=None, client=None):
        self.guild = guild
        self.user = user
        self.channel = channel
        self.client = client
        self.type = discord.InteractionType.application_command
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.data = {}

    def messages(self):
        return list(self.response.messages) + list(self.followup.messages)


def clear_guild_rows(guild_id):
    conn = db.db_connect()
    try:
        conn.execute(
            "DELETE FROM application_answers WHERE submission_id IN "
            "(SELECT submission_id FROM application_submissions "
            "WHERE guild_id = ?)",
            (guild_id,),
        )
        for table in (
            "application_submissions",
            "application_questions",
            "application_forms",
            "guild_auto_roles",
            "guild_auto_roles_settings",
            "guild_mod_settings",
            "guild_module_state",
            "guild_modules",
            "guild_configs",
        ):
            conn.execute(
                f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,)
            )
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
    applications._APPLICATION_DRAFTS_FALLBACK.clear()


def enable_applications(
    guild_id=GUILD_A, *, auto_roles=True, moderation=True
):
    modules = {"core", MODULE_ID}
    if auto_roles:
        modules.add(AUTOROLES_MODULE_ID)
    if moderation:
        modules.add(MODERATION_MODULE_ID)
    app.set_guild_mode(guild_id, "custom", modules)
    app.state.module_enabled_cache.pop(guild_id, None)
    app.state.module_mode_cache.pop(guild_id, None)
    app.state.guild_config_cache.pop(guild_id, None)


def set_mod_log_channel(guild_id, channel_id):
    settings = db.get_mod_settings(guild_id)
    settings.mod_log_channel_id = channel_id
    db.save_mod_settings(settings)


class Phase26TestCase(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        enable_applications(GUILD_A)
        enable_applications(GUILD_B)
        self.guild = FakeGuild(GUILD_A)
        self.default_role = self.guild.add_role(
            FakeRole(0, "@everyone", position=0)
        )
        self.reviewer_role = self.guild.add_role(
            FakeRole(REVIEWER_ROLE_ID, "Reviewer", position=40)
        )
        self.verified_role = self.guild.add_role(
            FakeRole(VERIFIED_ROLE_ID, "Verified", position=10)
        )
        self.unverified_role = self.guild.add_role(
            FakeRole(UNVERIFIED_ROLE_ID, "Unverified", position=5)
        )
        self.high_role = self.guild.add_role(
            FakeRole(HIGH_ROLE_ID, "HighRole", position=200)
        )
        self.managed_role = self.guild.add_role(
            FakeRole(
                MANAGED_ROLE_ID, "Managed", managed=True, position=10
            )
        )
        self.guild.me.top_role = FakeRole(
            BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self.guild
        )
        self.guild.me.guild_permissions = FakePermissions(manage_roles=True)
        self.admin = self.guild.add_member(
            FakeMember(
                ADMIN_ID,
                permissions=FakePermissions(
                    administrator=True, manage_guild=True
                ),
                top_role=FakeRole(
                    ADMIN_TOP_ROLE_ID, "AdminTop", position=500
                ),
            )
        )
        self.owner = self.guild.add_member(
            FakeMember(
                OWNER_ID,
                permissions=FakePermissions(manage_guild=True),
                top_role=FakeRole(
                    OWNER_TOP_ROLE_ID, "OwnerTop", position=1
                ),
            )
        )
        self.actor = self.guild.add_member(
            FakeMember(
                ACTOR_ID,
                permissions=FakePermissions(manage_guild=True),
                top_role=FakeRole(
                    ACTOR_TOP_ROLE_ID, "ActorTop", position=50
                ),
            )
        )
        self.reviewer = self.guild.add_member(
            FakeMember(
                REVIEWER_USER_ID,
                roles=[self.reviewer_role],
                top_role=FakeRole(
                    REVIEWER_TOP_ROLE_ID, "ReviewerTop", position=45
                ),
            )
        )
        self.applicant = self.guild.add_member(
            FakeMember(
                MEMBER_ID,
                top_role=FakeRole(
                    MEMBER_TOP_ROLE_ID, "MemberTop", position=1
                ),
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        self.panel_channel = self.guild.add_channel(
            FakeChannel(self.guild, PANEL_CHANNEL_ID, "verify-here")
        )
        self.review_channel = self.guild.add_channel(
            FakeChannel(
                self.guild, REVIEW_CHANNEL_ID, "verification-review"
            )
        )
        self.modlog_channel = self.guild.add_channel(
            FakeChannel(self.guild, MOD_LOG_CHANNEL_ID, "mod-log")
        )
        self.bot = FakeBot([self.guild])
        self.cog = applications.ApplicationsCog(self.bot)
        self.group = app.bot.tree.get_command("application")
        self.form_group = self.group.get_command("form")

    def tearDown(self):
        reset_runtime()

    def interaction(self, user=None, channel=None, guild=None, client=None):
        target_guild = guild or self.guild
        return FakeInteraction(
            target_guild,
            user or self.admin,
            channel or self.review_channel,
            client=client if client is not None else self.bot,
        )

    def invoke_app(self, name, interaction, *args, **kwargs):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args, **kwargs))
        return interaction

    def invoke_form(self, name, interaction, *args, **kwargs):
        command = self.form_group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args, **kwargs))
        return interaction

    @staticmethod
    def texts(interaction):
        return "\n".join(
            str(item[0] or "") for item in interaction.messages()
        )

    @staticmethod
    def embeds(interaction):
        embeds = []
        for _, kwargs in interaction.messages():
            if kwargs.get("embed") is not None:
                embeds.append(kwargs["embed"])
            embeds.extend(kwargs.get("embeds") or ())
        return embeds

    def create_form(
        self,
        slug="verify-app",
        *,
        verification_mode=True,
        guild_id=None,
        **kw,
    ):
        guild_id = guild_id or GUILD_A
        values = {
            "description": None,
            "review_channel_id": REVIEW_CHANNEL_ID,
            "reviewer_role_id": None,
            "accept_role_id": VERIFIED_ROLE_ID if verification_mode else None,
            "remove_role_id": (
                UNVERIFIED_ROLE_ID if verification_mode else None
            ),
            "required_role_id": None,
            "min_account_days": 0,
            "cooldown_hours": 0,
            "button_label": "Verify" if verification_mode else "Apply",
            "button_emoji": None,
            "created_by": ADMIN_ID,
            "verification_mode": verification_mode,
            "account_age_warning_days": 0,
        }
        values.update(kw)
        title = values.pop("title", "Verification Form")
        form_id = db.create_application_form(
            guild_id, slug, title, **values
        )
        return db.get_application_form(form_id)

    def add_question(self, form, prompt="Why do you want access?"):
        question_id = db.add_application_question(
            form.form_id, form.guild_id, prompt, "short"
        )
        return db.get_application_question(question_id)

    def submit(
        self,
        form,
        applicant_id=MEMBER_ID,
        *,
        answer="I agree",
        created_at=None,
    ):
        questions = db.list_application_questions(form.form_id)
        if not questions:
            questions = [self.add_question(form)]
        submission = db.create_submission_with_answers(
            form.form_id,
            form.guild_id,
            applicant_id,
            [
                {
                    "question_id": question.question_id,
                    "question_snapshot": question.prompt,
                    "answer_text": answer,
                    "position": index,
                }
                for index, question in enumerate(questions, start=1)
            ],
        )
        if created_at is not None:
            conn = db.db_connect()
            try:
                conn.execute(
                    "UPDATE application_submissions SET created_at = ? "
                    "WHERE submission_id = ?",
                    (created_at, submission.submission_id),
                )
                conn.commit()
            finally:
                conn.close()
            submission = db.get_submission(submission.submission_id)
        return submission

    def post_review_card(self, form, submission):
        answers = db.list_submission_answers(submission.submission_id)
        member = self.guild.get_member(submission.applicant_id)
        posted, warning = asyncio.run(
            applications._post_application_review_card(
                self.guild,
                self.bot,
                submission,
                form,
                answers,
                applicant=member,
            )
        )
        self.assertTrue(posted, warning)
        latest = db.get_submission(submission.submission_id)
        return self.review_channel.messages[latest.review_message_id]

    def review(self, submission_id, action="accept", user=None, reason=None):
        interaction = self.interaction(user or self.admin)
        self.invoke_app(
            "review",
            interaction,
            submission_id,
            action=action,
            reason=reason,
        )
        return interaction

    def add_role(self, role_id, name, position=10, *, managed=False):
        return self.guild.add_role(
            FakeRole(role_id, name, managed=managed, position=position)
        )

    def post_panel(self, form, channel=None):
        target = channel or self.panel_channel
        interaction = self.interaction(self.admin, target)
        self.invoke_app("panel", interaction, form.slug, target)
        updated = db.get_application_form(form.form_id)
        message = target.messages[updated.panel_message_id]
        return updated, message, message.view, interaction

    def submit_and_card(self, form, applicant_id=MEMBER_ID, **kwargs):
        submission = self.submit(form, applicant_id, **kwargs)
        card = self.post_review_card(form, submission)
        return db.get_submission(submission.submission_id), card


class TestPhase26SchemaAndDatabase(Phase26TestCase):
    def test_schema_columns_defaults_and_dataclass_fields(self):
        conn = db.db_connect()
        try:
            info = conn.execute(
                "PRAGMA table_info(application_forms)"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(
            [row[1] for row in info[-2:]],
            ["verification_mode", "account_age_warning_days"],
        )
        for row in info[-2:]:
            self.assertEqual(row[3], 1)
            self.assertEqual(str(row[4]), "0")

        field_names = {
            field.name
            for field in db.ApplicationForm.__dataclass_fields__.values()
        }
        self.assertIn("verification_mode", field_names)
        self.assertIn("account_age_warning_days", field_names)

        standard = self.create_form(
            "standard", verification_mode=False
        )
        self.assertFalse(standard.verification_mode)
        self.assertEqual(standard.account_age_warning_days, 0)

        verify = self.create_form(
            "verify", verification_mode=True, account_age_warning_days=14
        )
        self.assertTrue(verify.verification_mode)
        self.assertEqual(verify.account_age_warning_days, 14)
        self.assertEqual(verify.accept_role_id, VERIFIED_ROLE_ID)
        self.assertEqual(verify.remove_role_id, UNVERIFIED_ROLE_ID)

    def test_legacy_db_double_init_migration_adds_columns(self):
        scratch_dir = tempfile.mkdtemp(prefix="igentic_phase26_migrate_")
        scratch_db = os.path.join(scratch_dir, "legacy.db")
        conn = sqlite3.connect(scratch_db)
        try:
            conn.execute(
                "CREATE TABLE application_forms ("
                "form_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "guild_id INTEGER NOT NULL, slug TEXT NOT NULL, "
                "title TEXT NOT NULL, description TEXT, "
                "panel_channel_id INTEGER, panel_message_id INTEGER, "
                "review_channel_id INTEGER, reviewer_role_id INTEGER, "
                "accept_role_id INTEGER, remove_role_id INTEGER, "
                "required_role_id INTEGER, min_account_days INTEGER DEFAULT 0, "
                "cooldown_hours INTEGER DEFAULT 0, "
                "button_label TEXT DEFAULT 'Apply', button_emoji TEXT, "
                "is_open INTEGER DEFAULT 1, created_by INTEGER, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "UNIQUE (guild_id, slug))"
            )
            conn.execute(
                "INSERT INTO application_forms "
                "(guild_id, slug, title, created_at, updated_at) "
                "VALUES (?, 'legacy', 'Legacy Form', "
                "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (GUILD_A,),
            )
            conn.commit()
        finally:
            conn.close()

        original_path = db._config.DB_PATH
        try:
            db._config.DB_PATH = scratch_db
            db._init_db_sync()
            db._init_db_sync()

            conn = db.db_connect()
            try:
                columns = [
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(application_forms)"
                    ).fetchall()
                ]
            finally:
                conn.close()
            self.assertIn("verification_mode", columns)
            self.assertIn("account_age_warning_days", columns)

            legacy = db.get_application_form(1)
            self.assertIsNotNone(legacy)
            self.assertFalse(legacy.verification_mode)
            self.assertEqual(legacy.account_age_warning_days, 0)

            with self.assertRaises(ValueError):
                db.update_application_form(1, verification_mode=True)

            self.assertTrue(
                db.update_application_form(
                    1,
                    accept_role_id=VERIFIED_ROLE_ID,
                    verification_mode=True,
                    account_age_warning_days=7,
                )
            )
            migrated = db.get_application_form(1)
            self.assertTrue(migrated.verification_mode)
            self.assertEqual(migrated.account_age_warning_days, 7)
        finally:
            db._config.DB_PATH = original_path

    def test_db_validation_and_merged_state_updates(self):
        with self.assertRaisesRegex(
            ValueError, "verification mode requires accept_role_id"
        ):
            db.create_application_form(
                GUILD_A, "no-accept", "No Accept", verification_mode=True
            )
        with self.assertRaisesRegex(ValueError, "zero or greater"):
            db.create_application_form(
                GUILD_A,
                "neg-warning",
                "Neg Warning",
                accept_role_id=VERIFIED_ROLE_ID,
                verification_mode=True,
                account_age_warning_days=-1,
            )
        with self.assertRaisesRegex(ValueError, "must be different"):
            db.create_application_form(
                GUILD_A,
                "same-roles",
                "Same Roles",
                accept_role_id=VERIFIED_ROLE_ID,
                remove_role_id=VERIFIED_ROLE_ID,
            )

        form = self.create_form("verify", verification_mode=True)
        with self.assertRaisesRegex(
            ValueError, "verification mode requires accept_role_id"
        ):
            db.update_application_form(form.form_id, accept_role_id=None)
        with self.assertRaisesRegex(ValueError, "must be different"):
            db.update_application_form(
                form.form_id, remove_role_id=VERIFIED_ROLE_ID
            )
        with self.assertRaisesRegex(ValueError, "zero or greater"):
            db.update_application_form(
                form.form_id, account_age_warning_days=-2
            )
        self.assertTrue(
            db.update_application_form(
                form.form_id, verification_mode=False
            )
        )

        # Disabling verification then clearing roles should be allowed.
        with_cleared_remove = db.update_application_form(
            form.form_id, remove_role_id=None
        )
        self.assertTrue(with_cleared_remove)
        self.assertTrue(
            db.update_application_form(form.form_id, accept_role_id=None)
        )
        # Re-enabling without an accept role must fail.
        with self.assertRaisesRegex(
            ValueError, "verification mode requires accept_role_id"
        ):
            db.update_application_form(form.form_id, verification_mode=True)

    def test_guild_isolation_and_active_verification_lookup(self):
        form_a = self.create_form("verify-a", guild_id=GUILD_A)
        form_a2 = self.create_form("verify-a2", guild_id=GUILD_A)
        form_b = self.create_form("verify-b", guild_id=GUILD_B)
        sub_a = self.submit(form_a, MEMBER_ID)
        sub_b = self.submit(form_b, MEMBER_ID)

        active_a = db.get_active_verification_submission(GUILD_A, MEMBER_ID)
        self.assertIsNotNone(active_a)
        self.assertEqual(active_a.submission_id, sub_a.submission_id)
        active_b = db.get_active_verification_submission(GUILD_B, MEMBER_ID)
        self.assertIsNotNone(active_b)
        self.assertEqual(active_b.submission_id, sub_b.submission_id)
        self.assertIsNone(
            db.get_active_verification_submission(GUILD_A, OTHER_MEMBER_ID)
        )

        with self.assertRaisesRegex(
            ValueError, "active verification submission"
        ):
            self.submit(form_a2, MEMBER_ID)

        conn = db.db_connect()
        try:
            conn.execute(
                "UPDATE application_submissions SET status = 'hold' "
                "WHERE submission_id = ?",
                (sub_a.submission_id,),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(
            db.get_active_verification_submission(
                GUILD_A, MEMBER_ID
            ).status,
            "hold",
        )

        conn = db.db_connect()
        try:
            conn.execute(
                "UPDATE application_submissions SET status = 'withdrawn' "
                "WHERE submission_id = ?",
                (sub_a.submission_id,),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(
            db.get_active_verification_submission(GUILD_A, MEMBER_ID)
        )
        sub_a2 = self.submit(form_a2, MEMBER_ID)
        self.assertEqual(sub_a2.status, "pending")

        standard_a = self.create_form(
            "standard-a", verification_mode=False
        )
        standard_a2 = self.create_form(
            "standard-a2", verification_mode=False
        )
        self.submit(standard_a, OTHER_MEMBER_ID)
        self.submit(standard_a2, OTHER_MEMBER_ID)
        self.assertIsNone(
            db.get_active_verification_submission(GUILD_A, OTHER_MEMBER_ID)
        )

    def test_transactional_duplicate_guard_double_click_race(self):
        form = self.create_form("verify-race")
        self.add_question(form)
        question = db.list_application_questions(form.form_id)[0]
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                submission = db.create_submission_with_answers(
                    form.form_id,
                    GUILD_A,
                    MEMBER_ID,
                    [
                        {
                            "question_id": question.question_id,
                            "question_snapshot": question.prompt,
                            "answer_text": "Race",
                            "position": 1,
                        }
                    ],
                )
                outcome = ("ok", submission.submission_id)
            except Exception as error:
                outcome = ("error", str(error))
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        self.assertEqual(len(results), 2)
        ok_results = [item for item in results if item[0] == "ok"]
        error_results = [item for item in results if item[0] == "error"]
        self.assertEqual(len(ok_results), 1, results)
        self.assertEqual(len(error_results), 1, results)
        self.assertIn("active verification submission", error_results[0][1])

        conn = db.db_connect()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM application_submissions "
                "WHERE form_id = ? AND guild_id = ? AND applicant_id = ? "
                "AND status IN ('pending', 'hold')",
                (form.form_id, GUILD_A, MEMBER_ID),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 1)


class TestPhase26RegistryAndCommandSurface(Phase26TestCase):
    def test_registry_surface_presets_and_no_verify_namespace(self):
        spec = registry.MODULE_SPECS[MODULE_ID]
        self.assertTrue(spec.implemented)
        self.assertIn("manual verification", spec.description.lower())
        self.assertIn("manual verification", spec.tagline.lower())
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        self.assertEqual(
            spec.commands,
            (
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
                "/application status",
                "/application withdraw",
                "/application queue",
                "/application review",
                "/application export",
                "/application stats",
            ),
        )
        self.assertEqual(len(spec.commands), 16)
        self.assertEqual(registry.PRESET_VERSION, 1)
        self.assertIsNotNone(app.bot.tree.get_command("verify"))
        self.assertNotIn("/verify", spec.commands)
        for name in (
            "/application form create",
            "/application form config",
        ):
            description = spec.description_for(name)
            self.assertTrue(description)
            self.assertTrue(description.isascii())
        for mode in ("study", "community", "hybrid", "unconfigured", "custom"):
            self.assertNotIn(
                MODULE_ID, registry.enabled_modules_for_preset(mode), mode
            )
        with open(
            os.path.join(ROOT, "cogs", "applications.py"), encoding="utf-8"
        ) as handle:
            source = handle.read()
        self.assertNotIn("on_member_join", source)

    def test_help_all_enabled_stays_in_budget_and_mentions_verification(self):
        enabled = frozenset(
            spec.id for spec in registry.implemented_modules()
        )
        admin_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, True
        )
        member_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, False
        )
        self.assertLessEqual(len(admin_embeds), 3)
        self.assertLessEqual(len(member_embeds), 3)
        for embed in admin_embeds + member_embeds:
            self.assertLessEqual(len(embed), 3600)
        admin_text = "\n".join(
            embed.description or "" for embed in admin_embeds
        )
        member_text = "\n".join(
            embed.description or "" for embed in member_embeds
        )
        self.assertIn("/application form create", admin_text)
        self.assertIn("manual verification", admin_text.lower())
        self.assertNotIn("/application form create", member_text)
        self.assertNotIn("/application review", member_text)

    def test_form_command_parameters_and_defaults(self):
        create = self.form_group.get_command("create")
        config = self.form_group.get_command("config")
        self.assertIsNotNone(create)
        self.assertIsNotNone(config)
        create_params = {item.name: item for item in create.parameters}
        config_params = {item.name: item for item in config.parameters}
        for name in (
            "verification",
            "account_age_warning_days",
            "cooldown_hours",
            "button_label",
        ):
            self.assertIn(name, create_params)
            self.assertTrue(create_params[name].description.isascii())
            self.assertIn(name, config_params)
            self.assertTrue(config_params[name].description.isascii())
        self.assertEqual(create_params["verification"].default, False)
        self.assertEqual(
            create_params["account_age_warning_days"].default, 0
        )
        self.assertEqual(
            (
                create_params["account_age_warning_days"].min_value,
                create_params["account_age_warning_days"].max_value,
            ),
            (0, 3650),
        )
        self.assertIsNone(create_params["cooldown_hours"].default)
        self.assertIsNone(create_params["button_label"].default)
        self.assertIsNone(config_params["verification"].default)
        self.assertIsNone(
            config_params["account_age_warning_days"].default
        )
        self.assertEqual(
            (
                config_params["account_age_warning_days"].min_value,
                config_params["account_age_warning_days"].max_value,
            ),
            (0, 3650),
        )
        create_sig = inspect.signature(create.callback)
        self.assertIs(create_sig.parameters["verification"].default, False)
        self.assertIsNone(create_sig.parameters["cooldown_hours"].default)
        self.assertIsNone(create_sig.parameters["button_label"].default)
        config_sig = inspect.signature(config.callback)
        self.assertIsNone(config_sig.parameters["verification"].default)
        self.assertIsNone(
            config_sig.parameters["account_age_warning_days"].default
        )

    def test_form_create_verification_defaults_and_explicit_overrides(self):
        interaction = self.interaction()
        self.invoke_form(
            "create",
            interaction,
            "verify-defaults",
            "Verification",
            self.review_channel,
            verification=True,
            accept_role=self.verified_role,
            remove_role=self.unverified_role,
        )
        form = db.get_application_form_by_slug(GUILD_A, "verify-defaults")
        self.assertIsNotNone(form)
        self.assertTrue(form.verification_mode)
        self.assertEqual(
            form.description, applications.VERIFICATION_PANEL_DESCRIPTION
        )
        self.assertEqual(form.button_label, "Verify")
        self.assertEqual(form.cooldown_hours, 24)
        self.assertEqual(form.account_age_warning_days, 0)
        self.assertEqual(form.accept_role_id, VERIFIED_ROLE_ID)
        self.assertEqual(form.remove_role_id, UNVERIFIED_ROLE_ID)
        text = self.texts(interaction)
        self.assertIn("created", text)
        self.assertIn("Channel setup", text)
        self.assertIn("View Channel", text)
        self.assertIn(f"<@&{VERIFIED_ROLE_ID}>", text)
        self.assertIn(f"<@&{UNVERIFIED_ROLE_ID}>", text)

        override = self.interaction()
        self.invoke_form(
            "create",
            override,
            "verify-custom",
            "Custom Verification",
            self.review_channel,
            description="Custom panel copy.",
            cooldown_hours=0,
            button_label="Start Check",
            verification=True,
            account_age_warning_days=14,
            accept_role=self.verified_role,
            remove_role=self.unverified_role,
        )
        custom = db.get_application_form_by_slug(GUILD_A, "verify-custom")
        self.assertIsNotNone(custom)
        self.assertTrue(custom.verification_mode)
        self.assertEqual(custom.description, "Custom panel copy.")
        self.assertEqual(custom.button_label, "Start Check")
        self.assertEqual(custom.cooldown_hours, 0)
        self.assertEqual(custom.account_age_warning_days, 14)

        standard_ix = self.interaction()
        self.invoke_form(
            "create",
            standard_ix,
            "standard-defaults",
            "Staff Application",
            self.review_channel,
        )
        standard = db.get_application_form_by_slug(
            GUILD_A, "standard-defaults"
        )
        self.assertIsNotNone(standard)
        self.assertFalse(standard.verification_mode)
        self.assertIsNone(standard.description)
        self.assertEqual(standard.button_label, "Apply")
        self.assertEqual(standard.cooldown_hours, 0)
        self.assertEqual(standard.account_age_warning_days, 0)
        self.assertNotIn("Channel setup", self.texts(standard_ix))

    def test_form_create_verification_role_guards_and_standard_scope(self):
        mid_role = self.add_role(26220, "MidRole", 50)

        standard_ix = self.interaction()
        self.invoke_form(
            "create",
            standard_ix,
            "standard-scope",
            "Standard Scope",
            self.review_channel,
            accept_role=self.high_role,
            remove_role=self.unverified_role,
        )
        standard = db.get_application_form_by_slug(GUILD_A, "standard-scope")
        self.assertIsNotNone(standard)
        self.assertFalse(standard.verification_mode)
        self.assertEqual(standard.accept_role_id, HIGH_ROLE_ID)

        def reject(slug, expected, *, user=None, **overrides):
            values = {
                "verification": True,
                "accept_role": self.verified_role,
                "remove_role": self.unverified_role,
            }
            values.update(overrides)
            interaction = self.interaction(user or self.admin)
            self.invoke_form(
                "create",
                interaction,
                slug,
                "Verification",
                self.review_channel,
                **values,
            )
            self.assertIn(expected, self.texts(interaction), slug)
            self.assertIsNone(
                db.get_application_form_by_slug(GUILD_A, slug), slug
            )

        reject(
            "no-accept",
            "requires a verified (accept) role",
            accept_role=None,
        )
        reject("everyone", "cannot be @everyone", accept_role=self.default_role)
        reject(
            "managed-accept",
            "managed by an integration",
            accept_role=self.managed_role,
        )
        reject(
            "managed-remove",
            "unverified role is managed by an integration",
            remove_role=self.managed_role,
        )
        reject(
            "above-bot",
            "verified role must be below my top role",
            accept_role=self.high_role,
        )
        reject(
            "same-role",
            "must be different",
            remove_role=self.verified_role,
        )
        reject(
            "actor-accept-hierarchy",
            "verified role must be below your top role",
            user=self.actor,
            accept_role=mid_role,
        )
        reject(
            "actor-remove-hierarchy",
            "unverified role must be below your top role",
            user=self.actor,
            remove_role=mid_role,
        )

        self.guild.me = None
        try:
            reject(
                "missing-me",
                "could not resolve my server member",
                user=self.admin,
            )
        finally:
            self.guild.me = FakeMember(BOT_ID, self.guild, bot=True)
            self.guild.me.top_role = FakeRole(
                BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self.guild
            )
            self.guild.me.guild_permissions = FakePermissions(
                manage_roles=True
            )
        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=False
        )
        reject(
            "missing-manage-roles",
            "I need **Manage Roles**",
            user=self.admin,
        )
        self.guild.me.guild_permissions = FakePermissions(manage_roles=True)

        actor_ok = self.interaction(self.actor)
        self.invoke_form(
            "create",
            actor_ok,
            "actor-ok",
            "Actor Verification",
            self.review_channel,
            verification=True,
            accept_role=self.verified_role,
            remove_role=self.unverified_role,
        )
        self.assertIn("created", self.texts(actor_ok))
        self.assertIsNotNone(
            db.get_application_form_by_slug(GUILD_A, "actor-ok")
        )

        for user, slug in (
            (self.admin, "admin-mid"),
            (self.owner, "owner-mid"),
        ):
            allowed = self.interaction(user)
            self.invoke_form(
                "create",
                allowed,
                slug,
                "Hierarchy Bypass",
                self.review_channel,
                verification=True,
                accept_role=mid_role,
                remove_role=self.unverified_role,
            )
            self.assertIn("created", self.texts(allowed), slug)
            saved = db.get_application_form_by_slug(GUILD_A, slug)
            self.assertIsNotNone(saved, slug)
            self.assertTrue(saved.verification_mode, slug)


class TestPhase26FormConfigAndAutoroles(Phase26TestCase):
    def test_config_merged_state_hierarchy_and_panel_refresh(self):
        no_accept = self.create_form("std-no-accept", verification_mode=False)
        denied = self.interaction(self.actor)
        self.invoke_form("config", denied, "std-no-accept", verification=True)
        self.assertIn(
            "requires a verified (accept) role", self.texts(denied)
        )
        self.assertFalse(
            db.get_application_form(no_accept.form_id).verification_mode
        )

        ready = self.create_form(
            "std-ready",
            verification_mode=False,
            accept_role_id=VERIFIED_ROLE_ID,
            remove_role_id=UNVERIFIED_ROLE_ID,
        )
        ready, panel_message, panel_view, _ = self.post_panel(ready)
        self.assertEqual(
            panel_message.embeds[0].description,
            "Click the button below to start your application.",
        )
        self.assertEqual(panel_view.apply_button.label, "Apply")
        enabled = self.interaction(self.actor)
        self.invoke_form("config", enabled, "std-ready", verification=True)
        text = self.texts(enabled)
        self.assertIn("updated", text)
        self.assertIn("verification_mode", text)
        self.assertIn("Channel setup", text)
        self.assertIn("View Channel", text)
        self.assertIn("not assigned by Autoroles", text)
        updated = db.get_application_form(ready.form_id)
        self.assertTrue(updated.verification_mode)
        self.assertEqual(len(panel_message.edits), 1)
        edit = panel_message.edits[-1]
        self.assertEqual(
            edit["embed"].description,
            applications.VERIFICATION_PANEL_DESCRIPTION,
        )
        self.assertEqual(edit["view"].apply_button.label, "Apply")

        same_roles = self.interaction(self.actor)
        self.invoke_form(
            "config",
            same_roles,
            "std-ready",
            remove_role=self.verified_role,
        )
        self.assertIn("must be different", self.texts(same_roles))
        unchanged = db.get_application_form(ready.form_id)
        self.assertEqual(unchanged.accept_role_id, VERIFIED_ROLE_ID)
        self.assertEqual(unchanged.remove_role_id, UNVERIFIED_ROLE_ID)

        mid_role = self.add_role(26220, "MidRole", 50)
        hierarchy = self.interaction(self.actor)
        self.invoke_form(
            "config",
            hierarchy,
            "std-ready",
            accept_role=mid_role,
            account_age_warning_days=14,
        )
        self.assertIn(
            "verified role must be below your top role",
            self.texts(hierarchy),
        )
        unchanged = db.get_application_form(ready.form_id)
        self.assertEqual(unchanged.accept_role_id, VERIFIED_ROLE_ID)
        self.assertEqual(unchanged.account_age_warning_days, 0)

        allowed = self.interaction(self.admin)
        self.invoke_form(
            "config",
            allowed,
            "std-ready",
            accept_role=mid_role,
            account_age_warning_days=14,
        )
        self.assertIn("updated", self.texts(allowed))
        updated = db.get_application_form(ready.form_id)
        self.assertTrue(updated.verification_mode)
        self.assertEqual(updated.accept_role_id, mid_role.id)
        self.assertEqual(updated.account_age_warning_days, 14)
        self.assertEqual(len(panel_message.edits), 1)

        disabled = self.interaction(self.admin)
        self.invoke_form("config", disabled, "std-ready", verification=False)
        self.assertIn("updated", self.texts(disabled))
        self.assertNotIn("Channel setup", self.texts(disabled))
        self.assertFalse(
            db.get_application_form(ready.form_id).verification_mode
        )

    def test_verification_autorole_warning_states_and_clean_state(self):
        def create_verify(slug, *, remove_role="default"):
            interaction = self.interaction(self.admin)
            kwargs = {
                "verification": True,
                "accept_role": self.verified_role,
            }
            if remove_role == "default":
                kwargs["remove_role"] = self.unverified_role
            elif remove_role is not None:
                kwargs["remove_role"] = remove_role
            self.invoke_form(
                "create",
                interaction,
                slug,
                "Verification",
                self.review_channel,
                **kwargs,
            )
            return interaction, db.get_application_form_by_slug(
                GUILD_A, slug
            )

        interaction, form = create_verify(
            "no-unverified", remove_role=None
        )
        self.assertIsNotNone(form)
        self.assertIn(
            "No unverified role is configured", self.texts(interaction)
        )
        self.assertIn("Channel setup", self.texts(interaction))

        app.set_guild_mode(
            GUILD_A,
            "custom",
            {"core", MODULE_ID, MODERATION_MODULE_ID},
        )
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)
        interaction, _ = create_verify("autoroles-module-off")
        self.assertIn(
            "not assigned by Autoroles", self.texts(interaction)
        )

        enable_applications(GUILD_A)
        interaction, _ = create_verify("autoroles-toggle-off")
        self.assertIn(
            "not assigned by Autoroles", self.texts(interaction)
        )

        db.set_auto_roles_enabled(GUILD_A, True)
        interaction, _ = create_verify("autoroles-not-assigned")
        self.assertIn(
            "not assigned by Autoroles", self.texts(interaction)
        )

        db.add_auto_role(GUILD_A, UNVERIFIED_ROLE_ID, "human")
        interaction, _ = create_verify("autoroles-ready")
        text = self.texts(interaction)
        self.assertIn("created", text)
        self.assertNotIn("not assigned by Autoroles", text)
        self.assertNotIn("No unverified role is configured", text)
        self.assertIn("Channel setup", text)

        standard = self.create_form(
            "std-config-auto",
            verification_mode=False,
            accept_role_id=VERIFIED_ROLE_ID,
            remove_role_id=UNVERIFIED_ROLE_ID,
        )
        configured = self.interaction(self.admin)
        self.invoke_form(
            "config", configured, "std-config-auto", verification=True
        )
        config_text = self.texts(configured)
        self.assertIn("Channel setup", config_text)
        self.assertNotIn("not assigned by Autoroles", config_text)
        self.assertTrue(
            db.get_application_form(standard.form_id).verification_mode
        )

    def test_account_age_warning_days_validation_on_create_and_config(self):
        for bad in (-1, 3651):
            slug = f"bad-warning-{abs(bad)}"
            interaction = self.interaction(self.admin)
            self.invoke_form(
                "create",
                interaction,
                slug,
                "Bad Warning",
                self.review_channel,
                verification=True,
                accept_role=self.verified_role,
                remove_role=self.unverified_role,
                account_age_warning_days=bad,
            )
            self.assertIn(
                "Account age warning days must be between 0 and 3650.",
                self.texts(interaction),
            )
            self.assertIsNone(
                db.get_application_form_by_slug(GUILD_A, slug)
            )

        standard = self.interaction(self.admin)
        self.invoke_form(
            "create",
            standard,
            "standard-warning",
            "Standard Warning",
            self.review_channel,
            account_age_warning_days=14,
        )
        saved = db.get_application_form_by_slug(
            GUILD_A, "standard-warning"
        )
        self.assertIsNotNone(saved)
        self.assertFalse(saved.verification_mode)
        self.assertEqual(saved.account_age_warning_days, 14)

        form = self.create_form("warning-config", verification_mode=True)
        for bad in (-1, 3651):
            interaction = self.interaction(self.admin)
            self.invoke_form(
                "config",
                interaction,
                "warning-config",
                account_age_warning_days=bad,
            )
            self.assertIn(
                "Account age warning days must be between 0 and 3650.",
                self.texts(interaction),
            )
        unchanged = db.get_application_form(form.form_id)
        self.assertEqual(unchanged.account_age_warning_days, 0)


class TestPhase26EligibilityAndReviewCard(Phase26TestCase):
    def test_verification_eligibility_blocks_verified_and_active_across_forms(
        self,
    ):
        form = self.create_form("verify-a")
        self.add_question(form)
        form2 = self.create_form("verify-b")
        self.add_question(form2)
        now = datetime.datetime(2027, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
        verified_member = self.guild.add_member(
            FakeMember(
                26310,
                roles=[self.verified_role],
                created_at=now - datetime.timedelta(days=100),
            )
        )
        _, _, error = asyncio.run(
            applications._check_application_eligibility(
                self.guild, verified_member, form.form_id, now=now
            )
        )
        self.assertIn("already have the **Verified** role", error)
        self.assertIn("Verification is not needed", error)

        form, _message, view, _ = self.post_panel(form)
        click = FakeInteraction(
            self.guild,
            verified_member,
            self.panel_channel,
            client=self.bot,
        )
        asyncio.run(view.apply_button.callback(click))
        content, kwargs = click.response.messages[0]
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("already have the **Verified** role", content)

        submission = self.submit(form, MEMBER_ID)
        member = FakeMember(
            MEMBER_ID,
            created_at=now - datetime.timedelta(days=100),
        )
        _, questions, error = asyncio.run(
            applications._check_application_eligibility(
                self.guild, member, form2.form_id, now=now
            )
        )
        self.assertIn("active verification submission", error)
        self.assertIn(f"#{submission.submission_id}", error)
        self.assertEqual(questions, ())

        self.submit(form, OTHER_MEMBER_ID)
        other = FakeMember(
            OTHER_MEMBER_ID,
            created_at=now - datetime.timedelta(days=100),
        )
        _, _, error = asyncio.run(
            applications._check_application_eligibility(
                self.guild, other, form2.form_id, now=now
            )
        )
        self.assertIn("active verification submission", error)

    def test_warning_days_is_non_blocking_while_min_account_days_hard_blocks(
        self,
    ):
        now = datetime.datetime(2027, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
        young = self.guild.add_member(
            FakeMember(26311, created_at=now - datetime.timedelta(days=5))
        )
        warning_form = self.create_form(
            "warn-only",
            verification_mode=True,
            account_age_warning_days=14,
            min_account_days=0,
        )
        self.add_question(warning_form)
        _, questions, error = asyncio.run(
            applications._check_application_eligibility(
                self.guild, young, warning_form.form_id, now=now
            )
        )
        self.assertIsNone(error)
        self.assertEqual(len(questions), 1)

        hard_form = self.create_form(
            "hard-min",
            verification_mode=True,
            account_age_warning_days=14,
            min_account_days=7,
        )
        self.add_question(hard_form)
        _, questions, error = asyncio.run(
            applications._check_application_eligibility(
                self.guild, young, hard_form.form_id, now=now
            )
        )
        self.assertIn("at least **7 day(s)**", error)
        self.assertEqual(questions, ())

    def test_review_embed_account_age_uses_submission_time(self):
        submission_time = datetime.datetime(
            2026, 11, 1, 12, 0, tzinfo=datetime.timezone.utc
        )
        account_created = submission_time - datetime.timedelta(days=5)
        form = self.create_form(
            "young-badge",
            verification_mode=True,
            account_age_warning_days=14,
        )
        submission = self.submit(
            form, created_at=submission_time.isoformat()
        )
        answers = db.list_submission_answers(submission.submission_id)
        young_applicant = FakeMember(
            MEMBER_ID, created_at=account_created
        )
        embed = applications._build_review_embed(
            submission, form, answers, applicant=young_applicant
        )
        text = embed.description or ""
        self.assertIn(
            f"**Account Created:** <t:{int(account_created.timestamp())}:R>",
            text,
        )
        self.assertIn(
            "**Submitted:** "
            f"<t:{int(submission_time.timestamp())}:R>",
            text,
        )
        self.assertIn(
            "**Young account (< 14 days at submission)**", text
        )

        older_applicant = FakeMember(
            MEMBER_ID,
            created_at=submission_time - datetime.timedelta(days=14),
        )
        older_embed = applications._build_review_embed(
            submission, form, answers, applicant=older_applicant
        )
        older_text = older_embed.description or ""
        self.assertIn("**Account Created:**", older_text)
        self.assertNotIn("Young account", older_text)

        zero_form = self.create_form(
            "zero-badge",
            verification_mode=True,
            account_age_warning_days=0,
        )
        zero_embed = applications._build_review_embed(
            submission, zero_form, answers, applicant=young_applicant
        )
        zero_text = zero_embed.description or ""
        self.assertIn("**Account Created:**", zero_text)
        self.assertNotIn("Young account", zero_text)

        anonymous = applications._build_review_embed(
            submission, form, answers, applicant=None
        )
        anonymous_text = anonymous.description or ""
        self.assertNotIn("Account Created", anonymous_text)
        self.assertNotIn("Young account", anonymous_text)

    def test_review_card_initial_and_refresh_resolve_applicant(self):
        account_created = datetime.datetime(
            2026, 8, 1, 12, 0, tzinfo=datetime.timezone.utc
        )
        submission_time = account_created + datetime.timedelta(days=5)
        form = self.create_form(
            "card-age",
            verification_mode=True,
            account_age_warning_days=14,
        )
        self.applicant.created_at = account_created
        submission = self.submit(
            form, created_at=submission_time.isoformat()
        )
        card = self.post_review_card(form, submission)
        submission = db.get_submission(submission.submission_id)
        initial_text = card.embeds[0].description or ""
        self.assertIn(
            f"**Account Created:** <t:{int(account_created.timestamp())}:R>",
            initial_text,
        )
        self.assertIn(
            "**Young account (< 14 days at submission)**", initial_text
        )

        viewed = self.review(submission.submission_id, action="view")
        viewed_text = self.embeds(viewed)[0].description or ""
        self.assertIn("**Account Created:**", viewed_text)
        self.assertIn("Young account (< 14 days at submission)", viewed_text)

        self.guild.remove_member(MEMBER_ID)
        self.bot.users[MEMBER_ID] = SimpleNamespace(
            id=MEMBER_ID, created_at=account_created
        )
        refreshed = asyncio.run(
            applications._refresh_application_review_message(
                self.guild, self.bot, submission.submission_id
            )
        )
        self.assertTrue(refreshed)
        refreshed_text = card.edits[-1]["embed"].description or ""
        self.assertIn("**Account Created:**", refreshed_text)
        self.assertIn(
            "**Young account (< 14 days at submission)**", refreshed_text
        )

        self.bot.users.pop(MEMBER_ID, None)
        refreshed = asyncio.run(
            applications._refresh_application_review_message(
                self.guild, self.bot, submission.submission_id
            )
        )
        self.assertTrue(refreshed)
        missing_text = card.edits[-1]["embed"].description or ""
        self.assertNotIn("Account Created", missing_text)
        self.assertNotIn("Young account", missing_text)


class TestPhase26ApprovalFlow(Phase26TestCase):
    def test_verification_approval_grants_then_removes_and_logs(self):
        form = self.create_form("verify-ok")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)

        interaction = self.review(submission.submission_id, reason="Looks good")
        text = self.texts(interaction)
        self.assertIn(
            f"Submission **#{submission.submission_id}** marked **Accepted**.",
            text,
        )
        self.assertIn("Granted **Verified**.", text)
        self.assertIn("Removed **Unverified**.", text)
        self.assertIn("Applicant DM sent.", text)

        reason = f"Verification approved (#{submission.submission_id})"
        self.assertEqual(
            self.applicant.role_events,
            [
                ("add", VERIFIED_ROLE_ID, reason),
                ("remove", UNVERIFIED_ROLE_ID, reason),
            ],
        )
        self.assertEqual(
            self.applicant.add_calls,
            [((self.verified_role,), reason)],
        )
        self.assertEqual(
            self.applicant.remove_calls,
            [((self.unverified_role,), reason)],
        )
        self.assertNotIn(self.unverified_role, self.applicant.roles)
        self.assertIn(self.verified_role, self.applicant.roles)

        updated = db.get_submission(submission.submission_id)
        self.assertEqual(updated.status, "accepted")
        self.assertEqual(updated.reviewer_id, ADMIN_ID)
        self.assertEqual(updated.review_reason, "Looks good")
        self.assertEqual(len(self.applicant.dms), 1)

        self.assertEqual(len(self.modlog_channel.sent), 1)
        sent = self.modlog_channel.sent[0]
        embed = sent["kwargs"]["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn(str(MEMBER_ID), fields["Applicant"])
        self.assertEqual(
            fields["Form"], f"Verification Form (#{submission.submission_id})"
        )
        self.assertEqual(fields["Reviewer"], f"<@{ADMIN_ID}>")
        self.assertIn("Granted **Verified**.", fields["Role changes"])
        self.assertIn("Removed **Unverified**.", fields["Role changes"])
        self.assertEqual(fields["Reason"], "Looks good")
        allowed_mentions = sent["kwargs"]["allowed_mentions"]
        self.assertIsInstance(allowed_mentions, discord.AllowedMentions)
        self.assertFalse(allowed_mentions.everyone)

        self.assertTrue(card.edits)
        refreshed_text = card.edits[-1]["embed"].description or ""
        self.assertIn("**Status:** Accepted", refreshed_text)
        self.assertIn("**Account Created:**", refreshed_text)
        self.assertTrue(
            all(button.disabled for button in card.edits[-1]["view"].children)
        )

    def test_approval_already_verified_skips_add_and_still_removes(self):
        form = self.create_form("verify-already")
        self.applicant.roles = [self.verified_role, self.unverified_role]
        submission, _card = self.submit_and_card(form)
        interaction = self.review(submission.submission_id)
        text = self.texts(interaction)
        self.assertIn("Applicant already had **Verified**.", text)
        self.assertIn("Removed **Unverified**.", text)
        self.assertEqual(self.applicant.add_calls, [])
        self.assertEqual(
            self.applicant.role_events,
            [
                (
                    "remove",
                    UNVERIFIED_ROLE_ID,
                    f"Verification approved (#{submission.submission_id})",
                )
            ],
        )
        self.assertEqual(
            db.get_submission(submission.submission_id).status, "accepted"
        )

        only_form = self.create_form("verify-already-only")
        other = self.guild.add_member(
            FakeMember(
                OTHER_MEMBER_ID,
                roles=[self.verified_role],
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        second = self.submit(only_form, OTHER_MEMBER_ID)
        self.post_review_card(only_form, second)
        second_ix = self.review(second.submission_id)
        second_text = self.texts(second_ix)
        self.assertIn("Applicant already had **Verified**.", second_text)
        self.assertEqual(other.add_calls, [])
        self.assertEqual(other.remove_calls, [])
        self.assertEqual(other.role_events, [])
        self.assertEqual(
            db.get_submission(second.submission_id).status, "accepted"
        )

    def test_preflight_bot_and_role_safety_leaves_submission_pending(self):
        form = self.create_form("verify-preflight")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)

        def attempt(expected):
            interaction = self.review(submission.submission_id)
            text = self.texts(interaction)
            self.assertIn("Cannot approve verification submission", text)
            self.assertIn(expected, text)
            latest = db.get_submission(submission.submission_id)
            self.assertEqual(latest.status, "pending")
            self.assertIsNone(latest.reviewer_id)
            self.assertEqual(self.applicant.add_calls, [])
            self.assertEqual(self.applicant.remove_calls, [])
            self.assertEqual(self.applicant.role_events, [])
            self.assertEqual(self.applicant.dms, [])
            self.assertEqual(card.edits, [])
            self.assertEqual(self.modlog_channel.sent, [])

        self.guild.me.guild_permissions = FakePermissions(manage_roles=False)
        attempt("I need **Manage Roles**")
        self.guild.me.guild_permissions = FakePermissions(manage_roles=True)

        self.guild.roles.pop(VERIFIED_ROLE_ID)
        attempt("The verified role no longer exists")
        self.guild.roles[VERIFIED_ROLE_ID] = self.verified_role

        self.verified_role.position = 100
        attempt("The verified role must be below my top role")
        self.verified_role.position = 10

        success = self.review(submission.submission_id)
        success_text = self.texts(success)
        self.assertIn("marked **Accepted**", success_text)
        self.assertIn("Granted **Verified**.", success_text)
        self.assertIn("Removed **Unverified**.", success_text)
        self.assertEqual(
            db.get_submission(submission.submission_id).status, "accepted"
        )
        self.assertEqual(len(self.applicant.add_calls), 1)
        self.assertEqual(len(self.applicant.remove_calls), 1)
        self.assertEqual(len(self.applicant.dms), 1)
        self.assertEqual(len(self.modlog_channel.sent), 1)
        self.assertEqual(len(card.edits), 1)

    def test_preflight_hierarchy_rejects_manage_server_only_and_owner_admin_bypass(
        self,
    ):
        mid_role = self.add_role(26220, "MidRole", 50)
        form = self.create_form(
            "verify-hierarchy",
            reviewer_role_id=REVIEWER_ROLE_ID,
            accept_role_id=mid_role.id,
        )
        self.applicant.roles = [self.unverified_role]
        submission, _card = self.submit_and_card(form)
        for user in (self.actor, self.reviewer):
            interaction = self.review(submission.submission_id, user=user)
            text = self.texts(interaction)
            self.assertIn("Cannot approve verification submission", text)
            self.assertIn(
                "verified role must be below your top role", text
            )
            self.assertEqual(
                db.get_submission(submission.submission_id).status, "pending"
            )
            self.assertEqual(self.applicant.role_events, [])

        owner_interaction = self.review(
            submission.submission_id, user=self.owner
        )
        self.assertIn("marked **Accepted**", self.texts(owner_interaction))
        self.assertEqual(
            self.applicant.role_events,
            [
                (
                    "add",
                    mid_role.id,
                    f"Verification approved (#{submission.submission_id})",
                ),
                (
                    "remove",
                    UNVERIFIED_ROLE_ID,
                    f"Verification approved (#{submission.submission_id})",
                ),
            ],
        )
        owner_updated = db.get_submission(submission.submission_id)
        self.assertEqual(owner_updated.status, "accepted")
        self.assertEqual(owner_updated.reviewer_id, OWNER_ID)

        other = self.guild.add_member(
            FakeMember(
                OTHER_MEMBER_ID,
                roles=[self.unverified_role],
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        second = self.submit(form, OTHER_MEMBER_ID)
        self.post_review_card(form, second)
        admin_interaction = self.review(second.submission_id, user=self.admin)
        self.assertIn(
            "marked **Accepted**", self.texts(admin_interaction)
        )
        self.assertEqual(
            other.role_events,
            [
                (
                    "add",
                    mid_role.id,
                    f"Verification approved (#{second.submission_id})",
                ),
                (
                    "remove",
                    UNVERIFIED_ROLE_ID,
                    f"Verification approved (#{second.submission_id})",
                ),
            ],
        )
        admin_updated = db.get_submission(second.submission_id)
        self.assertEqual(admin_updated.status, "accepted")
        self.assertEqual(admin_updated.reviewer_id, ADMIN_ID)


    def test_grant_failure_keeps_unverified_role_and_reports(self):
        form = self.create_form("verify-grant-fail")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        self.applicant.add_error = forbidden_error()
        interaction = self.review(submission.submission_id)
        text = self.texts(interaction)
        self.assertIn("marked **Accepted**", text)
        self.assertIn("Could not grant **Verified**", text)
        self.assertIn(
            "The unverified role was not removed.", text
        )
        self.assertEqual(self.applicant.add_calls, [])
        self.assertEqual(self.applicant.remove_calls, [])
        self.assertEqual(self.applicant.role_events, [])
        self.assertIn(self.unverified_role, self.applicant.roles)
        self.assertNotIn(self.verified_role, self.applicant.roles)
        self.assertEqual(
            db.get_submission(submission.submission_id).status, "accepted"
        )
        self.assertTrue(card.edits)

    def test_remove_failure_reports_partial_after_verified_grant(self):
        form = self.create_form("verify-remove-fail")
        other = self.guild.add_member(
            FakeMember(
                OTHER_MEMBER_ID,
                roles=[self.unverified_role],
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        submission = self.submit(form, OTHER_MEMBER_ID)
        card = self.post_review_card(form, submission)
        other.remove_error = forbidden_error()
        interaction = self.review(submission.submission_id)
        text = self.texts(interaction)
        self.assertIn("marked **Accepted**", text)
        self.assertIn("Granted **Verified**.", text)
        self.assertIn(
            "but could not remove **Unverified** "
            "(check bot permissions/role hierarchy).",
            text,
        )
        reason = f"Verification approved (#{submission.submission_id})"
        self.assertEqual(
            other.role_events, [("add", VERIFIED_ROLE_ID, reason)]
        )
        self.assertEqual(len(other.add_calls), 1)
        self.assertEqual(other.remove_calls, [])
        self.assertIn(self.verified_role, other.roles)
        self.assertIn(self.unverified_role, other.roles)
        self.assertEqual(
            db.get_submission(submission.submission_id).status, "accepted"
        )
        self.assertTrue(card.edits)

    def test_missing_or_unsafe_unverified_role_reports_partial_after_grant(
        self,
    ):
        missing_form = self.create_form(
            "verify-missing-remove", remove_role_id=999999
        )
        missing_member = self.guild.add_member(
            FakeMember(
                26314,
                roles=[self.unverified_role],
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        missing_sub = self.submit(missing_form, 26314)
        self.post_review_card(missing_form, missing_sub)
        missing_ix = self.review(missing_sub.submission_id)
        missing_text = self.texts(missing_ix)
        self.assertIn("Granted **Verified**.", missing_text)
        self.assertIn(
            "but the unverified role no longer exists, so it was not removed.",
            missing_text,
        )
        self.assertIn(self.verified_role, missing_member.roles)
        self.assertIn(self.unverified_role, missing_member.roles)
        self.assertEqual(
            db.get_submission(missing_sub.submission_id).status, "accepted"
        )

        managed_form = self.create_form(
            "verify-managed-remove", remove_role_id=MANAGED_ROLE_ID
        )
        managed_member = self.guild.add_member(
            FakeMember(
                26315,
                roles=[self.managed_role],
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=30),
            )
        )
        managed_sub = self.submit(managed_form, 26315)
        self.post_review_card(managed_form, managed_sub)
        managed_ix = self.review(managed_sub.submission_id)
        managed_text = self.texts(managed_ix)
        self.assertIn("Granted **Verified**.", managed_text)
        self.assertIn(
            "but could not remove **Managed**: The unverified role is "
            "managed by an integration and cannot be assigned or removed.",
            managed_text,
        )
        self.assertEqual(managed_member.remove_calls, [])
        self.assertIn(self.verified_role, managed_member.roles)
        self.assertIn(self.managed_role, managed_member.roles)
        self.assertEqual(
            db.get_submission(managed_sub.submission_id).status, "accepted"
        )

    def test_member_left_records_decision_without_role_changes(self):
        form = self.create_form("verify-left")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        self.guild.remove_member(MEMBER_ID)
        interaction = self.review(submission.submission_id)
        text = self.texts(interaction)
        self.assertIn("marked **Accepted**", text)
        self.assertIn(
            "Applicant is no longer in the server; no roles were changed.",
            text,
        )
        self.assertIn("Could not DM the applicant", text)
        self.assertEqual(self.applicant.add_calls, [])
        self.assertEqual(self.applicant.remove_calls, [])
        self.assertEqual(self.applicant.role_events, [])
        self.assertEqual(self.applicant.dms, [])
        updated = db.get_submission(submission.submission_id)
        self.assertEqual(updated.status, "accepted")
        self.assertEqual(updated.reviewer_id, ADMIN_ID)
        self.assertTrue(card.edits)
        refreshed_text = card.edits[-1]["embed"].description or ""
        self.assertNotIn("Account Created", refreshed_text)

    def test_standard_form_keeps_accept_reason_and_skips_verification_log(
        self,
    ):
        form = self.create_form(
            "standard-accept",
            verification_mode=False,
            accept_role_id=VERIFIED_ROLE_ID,
        )
        self.applicant.roles = []
        submission, _card = self.submit_and_card(form)
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)
        interaction = self.review(
            submission.submission_id, reason="Welcome aboard"
        )
        self.assertIn("marked **Accepted**", self.texts(interaction))
        reason = (
            f"Application #{submission.submission_id} accepted by {ADMIN_ID}"
        )
        self.assertEqual(
            self.applicant.role_events,
            [("add", VERIFIED_ROLE_ID, reason)],
        )
        self.assertEqual(len(self.applicant.add_calls), 1)
        self.assertEqual(self.applicant.remove_calls, [])
        self.assertEqual(self.modlog_channel.sent, [])
        updated = db.get_submission(submission.submission_id)
        self.assertEqual(updated.status, "accepted")
        self.assertEqual(updated.review_reason, "Welcome aboard")

    def test_mod_log_best_effort_and_failure_does_not_block_decision(self):
        form = self.create_form("verify-modlog-error")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        notes = ["Granted **Verified**."]

        self.assertFalse(
            asyncio.run(
                applications._send_verification_mod_log(
                    self.guild,
                    self.bot,
                    submission,
                    form,
                    self.admin,
                    notes,
                )
            )
        )
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)
        app.set_guild_mode(GUILD_A, "custom", {"core", MODULE_ID})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)
        self.assertFalse(
            asyncio.run(
                applications._send_verification_mod_log(
                    self.guild,
                    self.bot,
                    submission,
                    form,
                    self.admin,
                    notes,
                )
            )
        )
        self.assertEqual(self.modlog_channel.sent, [])

        enable_applications(GUILD_A)
        self.modlog_channel.send_error = http_error()
        self.assertFalse(
            asyncio.run(
                applications._send_verification_mod_log(
                    self.guild,
                    self.bot,
                    submission,
                    form,
                    self.admin,
                    notes,
                )
            )
        )
        self.assertEqual(self.modlog_channel.sent, [])

        interaction = self.review(
            submission.submission_id, reason="Best effort"
        )
        text = self.texts(interaction)
        self.assertIn("marked **Accepted**", text)
        self.assertIn("Granted **Verified**.", text)
        self.assertIn("Removed **Unverified**.", text)
        self.assertIn("Applicant DM sent.", text)
        self.assertEqual(self.modlog_channel.sent, [])
        updated = db.get_submission(submission.submission_id)
        self.assertEqual(updated.status, "accepted")
        self.assertEqual(updated.review_reason, "Best effort")
        self.assertEqual(len(self.applicant.add_calls), 1)
        self.assertEqual(len(self.applicant.remove_calls), 1)
        self.assertEqual(len(self.applicant.dms), 1)
        self.assertTrue(card.edits)

        self.modlog_channel.send_error = None
        self.assertTrue(
            asyncio.run(
                applications._send_verification_mod_log(
                    self.guild,
                    self.bot,
                    updated,
                    form,
                    self.admin,
                    ["Granted **Verified**.", "Removed **Unverified**."],
                    reason="Best effort",
                )
            )
        )
        self.assertEqual(len(self.modlog_channel.sent), 1)

    def test_review_card_button_enters_shared_verification_flow(self):
        form = self.create_form("verify-button")
        self.applicant.roles = [self.unverified_role]
        submission, card = self.submit_and_card(form)
        accept_button = next(
            child
            for child in card.view.children
            if child.custom_id
            == f"app_rev:accept:{submission.submission_id}"
        )
        click = self.interaction(self.admin)
        asyncio.run(accept_button.callback(click))
        self.assertEqual(len(click.response.modals), 1)
        modal = click.response.modals[0]
        self.assertIsInstance(
            modal, applications.ApplicationReviewReasonModal
        )
        submit = self.interaction(self.admin)
        asyncio.run(modal.on_submit(submit))
        text = self.texts(submit)
        self.assertIn("marked **Accepted**", text)
        self.assertIn("Granted **Verified**.", text)
        self.assertIn("Removed **Unverified**.", text)
        self.assertEqual(
            db.get_submission(submission.submission_id).status, "accepted"
        )
        self.assertEqual(
            self.applicant.role_events,
            [
                (
                    "add",
                    VERIFIED_ROLE_ID,
                    f"Verification approved (#{submission.submission_id})",
                ),
                (
                    "remove",
                    UNVERIFIED_ROLE_ID,
                    f"Verification approved (#{submission.submission_id})",
                ),
            ],
        )

    def test_persistent_panel_and_review_views_survive_restart(self):
        form = self.create_form("verify-restart")
        self.applicant.roles = [self.unverified_role]
        submission = self.submit(form)
        self.post_review_card(form, submission)
        form, panel_message, panel_view, _ = self.post_panel(form)
        self.assertEqual(
            panel_message.embeds[0].description,
            applications.VERIFICATION_PANEL_DESCRIPTION,
        )
        self.assertEqual(panel_view.apply_button.label, "Verify")
        self.assertIsNone(panel_view.timeout)

        new_bot = FakeBot([self.guild])
        registered = asyncio.run(
            applications.register_application_views(new_bot)
        )
        self.assertEqual(registered, 2)
        panel_views = [
            view
            for view in new_bot.views
            if isinstance(view, applications.ApplicationPanelView)
        ]
        review_views = [
            view
            for view in new_bot.views
            if isinstance(view, applications.ApplicationReviewView)
        ]
        self.assertEqual(len(panel_views), 1)
        self.assertEqual(len(review_views), 1)
        restored_panel = panel_views[0]
        restored_review = review_views[0]
        self.assertIsNone(restored_panel.timeout)
        self.assertIs(restored_panel.bot, new_bot)
        self.assertEqual(restored_panel.form_id, form.form_id)
        self.assertEqual(restored_panel.apply_button.label, "Verify")
        self.assertEqual(
            restored_panel.apply_button.custom_id,
            f"app_open:{form.form_id}",
        )
        self.assertIsNone(restored_review.timeout)
        self.assertIs(restored_review.bot, new_bot)
        self.assertEqual(
            restored_review.submission_id, submission.submission_id
        )
        self.assertEqual(len(restored_review.children), 5)
        restored_ids = {
            child.custom_id for child in restored_review.children
        }
        for action in ("accept", "deny", "hold", "interview", "summary"):
            self.assertIn(
                f"app_rev:{action}:{submission.submission_id}",
                restored_ids,
            )

        again = asyncio.run(
            applications.register_application_views(new_bot)
        )
        self.assertEqual(again, 2)
        self.assertEqual(len(new_bot.views), 2)
        self.assertIs(
            new_bot._application_panel_views[form.form_id], restored_panel
        )
        self.assertIs(
            new_bot._application_review_views[submission.submission_id],
            restored_review,
        )

        fresh_member = FakeMember(
            OTHER_MEMBER_ID,
            created_at=datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=30),
        )
        click = FakeInteraction(
            self.guild, fresh_member, self.panel_channel, client=new_bot
        )
        asyncio.run(restored_panel.apply_button.callback(click))
        self.assertEqual(len(click.response.modals), 1)
        self.assertIsInstance(
            click.response.modals[0], applications.ApplicationDirectModal
        )

