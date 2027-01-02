"""Phase 27 offline tests for auto-verify modes and manual overrides."""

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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase27_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase27.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

verification = app.verification
db = app.db
registry = app.module_registry
runtime = app.modules_runtime

MODULE_ID = "community.verification"
AUTOROLES_MODULE_ID = "community.auto_roles"
MODERATION_MODULE_ID = "community.moderation"

GUILD_A = 270000000000000001
GUILD_B = 270000000000000002
PANEL_CHANNEL_ID = 270000000000001001
MOD_LOG_CHANNEL_ID = 270000000000001002
DEDICATED_LOG_CHANNEL_ID = 270000000000001003
CHANNEL_B_ID = 270000000000001004
VERIFIED_ROLE_ID = 27201
UNVERIFIED_ROLE_ID = 27202
HIGH_ROLE_ID = 27203
MANAGED_ROLE_ID = 27204
BOT_TOP_ROLE_ID = 27205
ADMIN_TOP_ROLE_ID = 27206
OWNER_TOP_ROLE_ID = 27207
ACTOR_TOP_ROLE_ID = 27208
MANAGER_TOP_ROLE_ID = 27209
MODERATOR_TOP_ROLE_ID = 27210
MEMBER_TOP_ROLE_ID = 27211
ADMIN_ID = 27301
OWNER_ID = 27302
ACTOR_ID = 27303
MANAGER_ID = 27304
MODERATOR_ID = 27305
MEMBER_ID = 27306
OTHER_MEMBER_ID = 27307
YOUNG_MEMBER_ID = 27308
BOT_ID = 27399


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
            "moderate_members": False,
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

    async def add_roles(self, *roles, reason=None):
        if self.add_error is not None:
            raise self.add_error
        self.add_calls.append((tuple(roles), reason))
        for role in roles:
            self.role_events.append(("add", role.id, reason))
            if not any(existing.id == role.id for existing in self.roles):
                self.roles.append(role)

    async def remove_roles(self, *roles, reason=None):
        if self.remove_error is not None:
            raise self.remove_error
        self.remove_calls.append((tuple(roles), reason))
        for role in roles:
            self.role_events.append(("remove", role.id, reason))
            self.roles = [
                existing
                for existing in self.roles
                if existing.id != role.id
            ]


class FakeMessage:
    def __init__(self, message_id, jump_url, *, embed=None):
        self.id = message_id
        self.jump_url = jump_url
        self.embeds = [embed] if embed is not None else []
        self.view = None
        self.content = None
        self.edits = []
        self.edit_error = None

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)
        if "embed" in kwargs:
            embed = kwargs.get("embed")
            self.embeds = [embed] if embed is not None else []
        if "view" in kwargs:
            self.view = kwargs.get("view")
        return self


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
    def __init__(self, guild_id=GUILD_A, name="Phase 27 Guild"):
        self.id = guild_id
        self.name = name
        self.channels = {}
        self.roles = {}
        self.members = {}
        self._next_message_id = 270000000000020000
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.me.top_role = FakeRole(
            BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self
        )
        self.me.guild_permissions = FakePermissions(manage_roles=True)
        self.owner_id = OWNER_ID
        self.member_fetch_error = None
        self.role_fetch_error = None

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

    def remove_role(self, role_id):
        self.roles.pop(role_id, None)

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
        member = self.members.get(member_id)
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

    async def fetch_channel(self, channel_id):
        channel = self.channels.get(channel_id)
        if channel is None:
            raise not_found_error()
        return channel


class FakeBot:
    def __init__(self, guilds=()):
        self.guilds = list(guilds)
        self.views = []
        self.cogs = {}
        self.user = SimpleNamespace(id=BOT_ID)
        self._guild_map = {guild.id: guild for guild in self.guilds}

    def get_guild(self, guild_id):
        return self._guild_map.get(guild_id)

    def get_channel(self, channel_id):
        for guild in self.guilds:
            channel = guild.get_channel(channel_id)
            if channel is not None:
                return channel
        return None

    def get_cog(self, name):
        return self.cogs.get(name)

    def add_view(self, view):
        self.views.append(view)

    def remove_view(self, view):
        if view in self.views:
            self.views.remove(view)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.deferred = False
        self.defer_kwargs = None
        self.messages = []
        self.modals = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        if self.done:
            raise AssertionError("response already done")
        self.done = True
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        if self.done:
            raise AssertionError("response already done")
        self.done = True
        self.deferred = True
        self.defer_kwargs = kwargs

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
        for table in (
            "guild_verification_config",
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


def enable_verification(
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


class Phase27TestCase(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        enable_verification(GUILD_A)
        enable_verification(GUILD_B)
        self.guild = FakeGuild(GUILD_A)
        self.default_role = self.guild.add_role(
            FakeRole(0, "@everyone", position=0)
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
        self.manager = self.guild.add_member(
            FakeMember(
                MANAGER_ID,
                permissions=FakePermissions(manage_roles=True),
                top_role=FakeRole(
                    MANAGER_TOP_ROLE_ID, "ManagerTop", position=60
                ),
            )
        )
        self.moderator = self.guild.add_member(
            FakeMember(
                MODERATOR_ID,
                permissions=FakePermissions(moderate_members=True),
                top_role=FakeRole(
                    MODERATOR_TOP_ROLE_ID, "ModeratorTop", position=40
                ),
            )
        )
        self.low_actor = self.guild.add_member(
            FakeMember(
                OTHER_MEMBER_ID,
                permissions=FakePermissions(manage_guild=True),
                top_role=FakeRole(
                    MEMBER_TOP_ROLE_ID, "LowTop", position=8
                ),
            )
        )
        self.member = self.guild.add_member(
            FakeMember(
                MEMBER_ID,
                top_role=FakeRole(
                    MEMBER_TOP_ROLE_ID, "MemberTop", position=1
                ),
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=400),
            )
        )
        self.young_member = self.guild.add_member(
            FakeMember(
                YOUNG_MEMBER_ID,
                top_role=FakeRole(
                    MEMBER_TOP_ROLE_ID, "MemberTop", position=1
                ),
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=1),
            )
        )
        self.other_member = self.guild.add_member(
            FakeMember(
                OTHER_MEMBER_ID + 100,
                top_role=FakeRole(
                    MEMBER_TOP_ROLE_ID, "MemberTop", position=1
                ),
                created_at=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(days=100),
            )
        )
        self.panel_channel = self.guild.add_channel(
            FakeChannel(self.guild, PANEL_CHANNEL_ID, "verify")
        )
        self.modlog_channel = self.guild.add_channel(
            FakeChannel(self.guild, MOD_LOG_CHANNEL_ID, "mod-log")
        )
        self.dedicated_channel = self.guild.add_channel(
            FakeChannel(
                self.guild, DEDICATED_LOG_CHANNEL_ID, "verify-log"
            )
        )
        self.channel_b = self.guild.add_channel(
            FakeChannel(self.guild, CHANNEL_B_ID, "other")
        )
        self.bot = FakeBot([self.guild])
        self.cog = verification.VerificationCog(self.bot)
        self.bot.cogs["VerificationCog"] = self.cog
        self.group = app.bot.tree.get_command("verify")

    def tearDown(self):
        reset_runtime()

    def interaction(self, user=None, channel=None, guild=None, client=None):
        target_guild = guild or self.guild
        return FakeInteraction(
            target_guild,
            user or self.admin,
            channel or self.panel_channel,
            client=client if client is not None else self.bot,
        )

    def invoke(self, name, interaction, *args, **kwargs):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, name)
        asyncio.run(command.callback(self.cog, interaction, *args, **kwargs))
        return interaction

    def configure(self, **kwargs):
        interaction = self.interaction()
        values = {
            "verified_role": self.verified_role,
            "unverified_role": self.unverified_role,
        }
        values.update(kwargs)
        self.invoke("config", interaction, **values)
        return db.get_verification_config(GUILD_A)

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

    def click(self, user=None, guild=None):
        interaction = self.interaction(
            user=user or self.member, channel=self.panel_channel, guild=guild
        )
        asyncio.run(self.cog.handle_verify_click(interaction))
        return interaction

    def submit_modal(self, modal, answer, *, user=None, interaction=None):
        interaction = interaction or self.interaction(
            user=user or self.member, channel=self.panel_channel
        )
        asyncio.run(
            self.cog.handle_modal_submit(
                interaction,
                guild_id=self.guild.id,
                user_id=getattr(user or self.member, "id", MEMBER_ID),
                nonce=modal.nonce,
                mode=modal.mode,
                answer=answer,
            )
        )
        return interaction

    def open_modal(self, user=None):
        interaction = self.click(user=user)
        self.assertEqual(len(interaction.response.modals), 1)
        self.assertEqual(interaction.response.messages, [])
        self.assertEqual(interaction.followup.messages, [])
        return interaction, interaction.response.modals[0]


class TestPhase27Database(Phase27TestCase):
    def test_upsert_get_defaults_and_guild_isolation(self):
        self.assertIsNone(db.get_verification_config(GUILD_A))
        cfg_a = db.upsert_verification_config(
            GUILD_A, enabled=True, verified_role_id=VERIFIED_ROLE_ID
        )
        self.assertTrue(cfg_a.enabled)
        self.assertEqual(cfg_a.mode, "button")
        self.assertEqual(cfg_a.verified_role_id, VERIFIED_ROLE_ID)
        self.assertIsNone(cfg_a.unverified_role_id)
        self.assertEqual(cfg_a.min_account_age_days, 0)
        self.assertEqual(cfg_a.max_attempts, 3)
        self.assertEqual(cfg_a.cooldown_seconds, 60)
        self.assertIsNone(cfg_a.keyword_digest)
        self.assertEqual(
            cfg_a.panel_title, db.VERIFICATION_DEFAULT_PANEL_TITLE
        )
        self.assertEqual(
            cfg_a.panel_description,
            db.VERIFICATION_DEFAULT_PANEL_DESCRIPTION,
        )
        self.assertEqual(
            cfg_a.button_label, db.VERIFICATION_DEFAULT_BUTTON_LABEL
        )
        self.assertIsNotNone(cfg_a.created_at)
        self.assertIsNotNone(cfg_a.updated_at)

        self.assertIsNone(db.get_verification_config(GUILD_B))
        cfg_b = db.upsert_verification_config(
            GUILD_B,
            enabled=False,
            mode="math",
            verified_role_id=VERIFIED_ROLE_ID,
            unverified_role_id=UNVERIFIED_ROLE_ID,
            max_attempts=5,
            cooldown_seconds=120,
        )
        self.assertEqual(cfg_b.mode, "math")
        self.assertEqual(cfg_b.max_attempts, 5)
        self.assertEqual(db.get_verification_config(GUILD_A).mode, "button")

    def test_validation_errors(self):
        bad_calls = [
            {"mode": "captcha", "verified_role_id": VERIFIED_ROLE_ID},
            {"mode": "button", "verified_role_id": None},
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "unverified_role_id": VERIFIED_ROLE_ID,
            },
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "min_account_age_days": -1,
            },
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "min_account_age_days": db.VERIFICATION_MIN_ACCOUNT_AGE_MAX_DAYS
                + 1,
            },
            {"verified_role_id": VERIFIED_ROLE_ID, "max_attempts": 0},
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "max_attempts": db.VERIFICATION_MAX_ATTEMPTS_MAX + 1,
            },
            {"verified_role_id": VERIFIED_ROLE_ID, "cooldown_seconds": -1},
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "cooldown_seconds": db.VERIFICATION_COOLDOWN_MAX_SECONDS + 1,
            },
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "panel_title": "T"
                * (db.VERIFICATION_PANEL_TITLE_MAX_LENGTH + 1),
            },
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "panel_description": "D"
                * (db.VERIFICATION_PANEL_DESCRIPTION_MAX_LENGTH + 1),
            },
            {
                "verified_role_id": VERIFIED_ROLE_ID,
                "button_label": "B"
                * (db.VERIFICATION_BUTTON_LABEL_MAX_LENGTH + 1),
            },
            {"mode": "keyword", "verified_role_id": VERIFIED_ROLE_ID},
        ]
        for kwargs in bad_calls:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    db.upsert_verification_config(GUILD_A, **kwargs)

    def test_panel_crud_preserved_on_upsert_and_delete(self):
        db.upsert_verification_config(
            GUILD_A, enabled=True, verified_role_id=VERIFIED_ROLE_ID
        )
        db.upsert_verification_config(
            GUILD_B, enabled=True, verified_role_id=VERIFIED_ROLE_ID
        )
        self.assertTrue(
            db.set_verification_panel(GUILD_A, PANEL_CHANNEL_ID, 999111)
        )
        updated = db.upsert_verification_config(
            GUILD_A,
            enabled=True,
            mode="code",
            verified_role_id=VERIFIED_ROLE_ID,
        )
        self.assertEqual(updated.channel_id, PANEL_CHANNEL_ID)
        self.assertEqual(updated.panel_message_id, 999111)

        panels = db.list_verification_panel_configs()
        self.assertEqual([cfg.guild_id for cfg in panels], [GUILD_A])

        with self.assertRaises(ValueError):
            db.set_verification_panel(GUILD_A, PANEL_CHANNEL_ID, None)

        self.assertTrue(db.set_verification_panel(GUILD_A, None, None))
        self.assertEqual(db.list_verification_panel_configs(), [])
        self.assertTrue(db.delete_verification_config(GUILD_A))
        self.assertFalse(db.delete_verification_config(GUILD_A))
        self.assertIsNone(db.get_verification_config(GUILD_A))

    def test_salted_keyword_digest_persistence_and_normalization(self):
        d1 = verification._make_keyword_digest("  Read   The RULES! ")
        d2 = verification._make_keyword_digest("read the rules!")
        self.assertNotEqual(d1, d2)
        self.assertNotIn("rules", d1.lower())
        self.assertTrue(
            verification._verify_keyword_digest(d1, "READ the rules!")
        )
        self.assertTrue(
            verification._verify_keyword_digest(
                d1, "\uff32\uff25\uff21\uff24\u00a0the   rules!"
            )
        )
        self.assertFalse(verification._verify_keyword_digest(d1, "wrong"))

        db.upsert_verification_config(
            GUILD_A,
            enabled=True,
            mode="keyword",
            verified_role_id=VERIFIED_ROLE_ID,
            keyword_digest=d1,
        )
        reloaded = db.get_verification_config(GUILD_A)
        self.assertEqual(reloaded.keyword_digest, d1)
        self.assertTrue(
            verification._verify_keyword_digest(
                reloaded.keyword_digest, "read the rules!"
            )
        )

        switched = db.upsert_verification_config(
            GUILD_A,
            enabled=True,
            mode="button",
            verified_role_id=VERIFIED_ROLE_ID,
        )
        self.assertIsNone(switched.keyword_digest)


class TestPhase27RegistryAndCommands(Phase27TestCase):
    def test_registry_spec_and_preset_version(self):
        spec = registry.MODULE_SPECS[MODULE_ID]
        self.assertTrue(spec.implemented)
        self.assertEqual(registry.PRESET_VERSION, 1)
        expected = (
            "/verify config",
            "/verify panel",
            "/verify approve",
            "/verify unverify",
            "/verify reset",
            "/verify autokick",
        )
        self.assertEqual(spec.commands, expected)
        self.assertEqual(spec.admin_commands, expected)
        for cmd in expected:
            desc = spec.command_descriptions.get(cmd, "")
            self.assertTrue(desc)
            self.assertTrue(desc.isascii(), cmd)

    def test_slash_commands_registered_with_ascii_descriptions(self):
        self.assertIs(app.verification, verification)
        self.assertIsNotNone(self.group)
        self.assertTrue(self.group.description.isascii())
        names = {cmd.name for cmd in self.group.commands}
        self.assertEqual(
            names,
            {"config", "panel", "approve", "unverify", "reset", "autokick"},
        )
        for cmd in self.group.commands:
            self.assertTrue(cmd.description.isascii(), cmd.name)
            self.assertLessEqual(len(cmd.description), 100, cmd.name)
            for param in cmd.parameters:
                self.assertTrue(param.description.isascii(), param.name)
                self.assertLessEqual(len(param.description), 100, param.name)


class TestPhase27ConfigAndPermissions(Phase27TestCase):
    def test_config_requires_manage_guild_and_module_enabled(self):
        for user in (self.member, self.manager, self.moderator):
            with self.subTest(user=user.id):
                ix = self.interaction(user=user)
                self.invoke("config", ix, verified_role=self.verified_role)
                self.assertIn("Manage Server", self.texts(ix))
                self.assertIsNone(db.get_verification_config(GUILD_A))

        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)
        for cmd_name in (
            "config",
            "panel",
            "approve",
            "unverify",
            "reset",
            "autokick",
        ):
            with self.subTest(command=cmd_name):
                cmd = self.group.get_command(cmd_name)
                self.assertTrue(cmd.checks)
                ix = self.interaction(user=self.admin)
                try:
                    res = cmd.checks[0](ix)
                    allowed = (
                        asyncio.run(res) if asyncio.iscoroutine(res) else res
                    )
                except app_commands.CheckFailure:
                    allowed = False
                self.assertFalse(allowed)

    def test_config_role_safety_and_hierarchy(self):
        # @everyone
        ix = self.interaction()
        self.invoke("config", ix, verified_role=self.default_role)
        self.assertIn("@everyone", self.texts(ix))

        # managed integration role
        ix = self.interaction()
        self.invoke("config", ix, verified_role=self.managed_role)
        self.assertIn("managed", self.texts(ix).lower())

        # identical verified and unverified
        ix = self.interaction()
        self.invoke(
            "config",
            ix,
            verified_role=self.verified_role,
            unverified_role=self.verified_role,
        )
        self.assertIn("must be different", self.texts(ix))

        # role above bot top role rejected even for admin & owner
        for actor in (self.admin, self.owner):
            ix = self.interaction(user=actor)
            self.invoke("config", ix, verified_role=self.high_role)
            self.assertIn("below my top role", self.texts(ix))

        # missing bot Manage Roles
        self.guild.me.guild_permissions = FakePermissions(manage_roles=False)
        ix = self.interaction()
        self.invoke("config", ix, verified_role=self.verified_role)
        self.assertIn("Manage Roles", self.texts(ix))
        self.guild.me.guild_permissions = FakePermissions(manage_roles=True)

        # missing guild.me
        saved_me = self.guild.me
        self.guild.me = None
        ix = self.interaction()
        self.invoke("config", ix, verified_role=self.verified_role)
        self.assertIn("could not resolve my server member", self.texts(ix))
        self.guild.me = saved_me

        # Manage Server alone does NOT bypass actor hierarchy
        ix = self.interaction(user=self.low_actor)
        self.invoke("config", ix, verified_role=self.verified_role)
        self.assertIn("below your top role", self.texts(ix))

        # Guild owner bypasses actor hierarchy
        ix = self.interaction(user=self.owner)
        self.invoke("config", ix, verified_role=self.verified_role)
        self.assertIn("Verification configuration saved.", self.texts(ix))

        # Administrator bypasses actor hierarchy even with low top role
        self.admin.top_role = FakeRole(ADMIN_TOP_ROLE_ID, "LowAdmin", position=1)
        ix = self.interaction(user=self.admin)
        self.invoke(
            "config",
            ix,
            verified_role=self.verified_role,
            unverified_role=self.unverified_role,
        )
        self.assertIn("Verification configuration saved.", self.texts(ix))

    def test_config_autoroles_warning_setup_hint_and_view_current(self):
        ix = self.interaction()
        self.invoke("config", ix, verified_role=self.verified_role)
        text = self.texts(ix)
        self.assertIn("Channel setup:", text)
        self.assertIn("No unverified role is configured", text)

        ix2 = self.interaction()
        self.invoke(
            "config",
            ix2,
            verified_role=self.verified_role,
            unverified_role=self.unverified_role,
        )
        self.assertIn("not assigned by Autoroles", self.texts(ix2))

        with (
            mock.patch.object(db, "is_auto_roles_enabled", return_value=True),
            mock.patch.object(
                db,
                "get_auto_roles",
                return_value=[SimpleNamespace(role_id=UNVERIFIED_ROLE_ID)],
            ),
        ):
            ix3 = self.interaction()
            self.invoke(
                "config",
                ix3,
                verified_role=self.verified_role,
                unverified_role=self.unverified_role,
            )
            self.assertNotIn("Warning:", self.texts(ix3))

        ix_show = self.interaction()
        self.invoke("config", ix_show)
        self.assertIn("Current verification configuration:", self.texts(ix_show))

    def test_config_keyword_validation_and_no_plaintext_echo(self):
        # Missing keyword when enabling keyword mode
        ix = self.interaction()
        self.invoke(
            "config",
            ix,
            mode="keyword",
            verified_role=self.verified_role,
        )
        self.assertIn("Keyword mode requires a keyword", self.texts(ix))

        # Whitespace-only keyword rejected
        ix_blank = self.interaction()
        self.invoke(
            "config",
            ix_blank,
            mode="keyword",
            verified_role=self.verified_role,
            keyword="   ",
        )
        self.assertIn("Keyword rejected:", self.texts(ix_blank))

        # Valid keyword stored hashed and never echoed
        secret = "SuperSecretPhrase42"
        ix_ok = self.interaction()
        self.invoke(
            "config",
            ix_ok,
            mode="keyword",
            verified_role=self.verified_role,
            keyword=secret,
        )
        reply = self.texts(ix_ok)
        self.assertIn("Configured (hashed, hidden)", reply)
        self.assertNotIn(secret.lower(), reply.lower())
        saved = db.get_verification_config(GUILD_A)
        self.assertIsNotNone(saved.keyword_digest)
        self.assertNotIn(secret.lower(), saved.keyword_digest.lower())

        # Updating another field preserves existing digest
        ix_update = self.interaction()
        self.invoke("config", ix_update, max_attempts=5)
        after = db.get_verification_config(GUILD_A)
        self.assertEqual(after.max_attempts, 5)
        self.assertEqual(after.keyword_digest, saved.keyword_digest)

        # Passing whitespace keyword when digest already exists is rejected
        ix_blank2 = self.interaction()
        self.invoke("config", ix_blank2, keyword="   ")
        self.assertIn("Keyword rejected:", self.texts(ix_blank2))
        self.assertEqual(
            db.get_verification_config(GUILD_A).keyword_digest,
            saved.keyword_digest,
        )


class TestPhase27PanelAndPersistence(Phase27TestCase):
    def test_panel_post_refresh_repost_and_cross_guild_reject(self):
        ix0 = self.interaction()
        self.invoke("panel", ix0)
        self.assertIn("not configured yet", self.texts(ix0))

        self.configure(
            panel_title="Welcome Gate",
            panel_description="Tap below.",
            button_label="Let Me In",
        )
        ix1 = self.interaction()
        self.invoke("panel", ix1)
        self.assertIn("posted", self.texts(ix1))
        self.assertEqual(len(self.panel_channel.sent), 1)
        msg = self.panel_channel.sent[0]["message"]
        self.assertEqual(msg.embeds[0].title, "Welcome Gate")
        self.assertEqual(msg.view.verify_button.label, "Let Me In")
        self.assertEqual(
            msg.view.verify_button.custom_id,
            f"verification:verify:{GUILD_A}",
        )
        cfg = db.get_verification_config(GUILD_A)
        self.assertEqual(cfg.panel_message_id, msg.id)

        # Refresh edits existing message
        ix2 = self.interaction()
        self.invoke("panel", ix2)
        self.assertIn("refreshed", self.texts(ix2))
        self.assertEqual(len(msg.edits), 1)

        # Deleted panel message triggers repost
        self.panel_channel.messages.pop(msg.id, None)
        ix3 = self.interaction()
        self.invoke("panel", ix3)
        self.assertIn("posted", self.texts(ix3))
        self.assertEqual(len(self.panel_channel.sent), 2)

        # Cross-guild channel rejected
        other_guild = FakeGuild(GUILD_B, "Other Guild")
        foreign_channel = FakeChannel(other_guild, 279999, "foreign")
        ix4 = self.interaction()
        self.invoke("panel", ix4, channel=foreign_channel)
        self.assertIn("another server", self.texts(ix4))

    def test_register_verification_views_restores_across_restart(self):
        self.configure(mode="button")
        self.invoke("panel", self.interaction())

        restarted_bot = FakeBot([self.guild])
        restarted_cog = verification.VerificationCog(restarted_bot)
        restarted_bot.cogs["VerificationCog"] = restarted_cog

        count1 = asyncio.run(
            verification.register_verification_views(restarted_bot)
        )
        count2 = asyncio.run(
            verification.register_verification_views(restarted_bot)
        )
        self.assertEqual(count1, 1)
        self.assertEqual(count2, 1)
        self.assertEqual(len(restarted_bot.views), 1)

        restored_view = restarted_bot.views[0]
        click_ix = self.interaction(user=self.member, client=restarted_bot)
        asyncio.run(restored_view.verify_button.callback(click_ix))
        self.assertIn("You are now verified.", self.texts(click_ix))
        self.assertTrue(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )


class TestPhase27ChallengeModesAndSecurity(Phase27TestCase):
    def test_button_mode_happy_path_verified_first_and_modlog(self):
        self.configure(mode="button")
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)
        self.member.roles = [self.unverified_role]

        ix = self.click(self.member)
        self.assertTrue(ix.response.deferred)
        self.assertIn("You are now verified.", self.texts(ix))
        self.assertEqual(
            self.member.role_events,
            [
                ("add", VERIFIED_ROLE_ID, verification.PASS_AUDIT_REASON),
                ("remove", UNVERIFIED_ROLE_ID, verification.PASS_AUDIT_REASON),
            ],
        )
        self.assertEqual(len(self.modlog_channel.sent), 1)
        self.assertEqual(
            self.modlog_channel.sent[0]["message"].embeds[0].title,
            "Verification passed",
        )

    def test_math_mode_happy_path_and_modal_limits(self):
        self.configure(mode="math")
        self.member.roles = [self.unverified_role]

        _, modal = self.open_modal(self.member)
        self.assertLessEqual(len(modal.title), 45)
        self.assertLessEqual(len(modal.answer.label), 45)
        self.assertTrue(modal.answer.label.startswith("Solve: "))

        expected = self.cog._challenges[(GUILD_A, MEMBER_ID)].expected
        ix = self.submit_modal(modal, f"  {expected}  ", user=self.member)
        self.assertIn("You are now verified.", self.texts(ix))
        self.assertTrue(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )
        self.assertFalse(
            verification._user_has_role(self.member, UNVERIFIED_ROLE_ID)
        )

    def test_code_mode_happy_path_case_insensitive_and_unambiguous(self):
        self.configure(mode="code")
        _, modal = self.open_modal(self.member)
        self.assertLessEqual(len(modal.answer.label), 45)

        expected = self.cog._challenges[(GUILD_A, MEMBER_ID)].expected
        self.assertEqual(len(expected), verification.CODE_LENGTH)
        self.assertTrue(
            all(ch in verification.CODE_ALPHABET for ch in expected)
        )

        ix = self.submit_modal(modal, expected.lower(), user=self.member)
        self.assertIn("You are now verified.", self.texts(ix))
        self.assertTrue(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )

    def test_keyword_mode_happy_path_unicode_and_whitespace(self):
        self.configure(mode="keyword", keyword="Read the Rules")
        _, modal = self.open_modal(self.member)
        self.assertLessEqual(len(modal.answer.label), 45)

        ix = self.submit_modal(
            modal,
            "  \uff32\uff25\uff21\uff24   the   rules  ",
            user=self.member,
        )
        self.assertIn("You are now verified.", self.texts(ix))
        self.assertTrue(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )

    def test_wrong_answer_max_attempts_cooldown_and_reset(self):
        self.configure(mode="code", max_attempts=2, cooldown_seconds=120)

        _, modal1 = self.open_modal(self.member)
        ix1 = self.submit_modal(modal1, "WRONG1", user=self.member)
        self.assertIn("Attempts remaining: 1", self.texts(ix1))

        _, modal2 = self.open_modal(self.member)
        ix2 = self.submit_modal(modal2, "WRONG2", user=self.member)
        self.assertIn("Too many failed attempts", self.texts(ix2))

        ix_cd = self.click(self.member)
        self.assertEqual(ix_cd.response.modals, [])
        self.assertIn("cooldown", self.texts(ix_cd).lower())

        # Staff reset clears cooldown without mutating roles
        ix_reset = self.interaction(user=self.moderator)
        self.invoke("reset", ix_reset, self.member)
        self.assertIn("Cleared", self.texts(ix_reset))
        self.assertEqual(self.member.role_events, [])

        _, modal3 = self.open_modal(self.member)
        self.assertIsNotNone(modal3)

    def test_expired_challenge_counts_as_failure(self):
        import time

        self.configure(mode="math", max_attempts=2, cooldown_seconds=60)
        _, modal = self.open_modal(self.member)
        challenge = self.cog._challenges[(GUILD_A, MEMBER_ID)]
        challenge.expires_at = time.monotonic() - 1

        ix = self.submit_modal(modal, challenge.expected, user=self.member)
        self.assertIn("expired", self.texts(ix).lower())
        self.assertIn("Attempts remaining: 1", self.texts(ix))
        self.assertFalse(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )

    def test_nonce_replay_and_double_click_safety(self):
        self.configure(mode="math", max_attempts=1, cooldown_seconds=60)
        _, modal1 = self.open_modal(self.member)
        _, modal2 = self.open_modal(self.member)
        self.assertNotEqual(modal1.nonce, modal2.nonce)

        # Stale/replaced nonce rejected without triggering cooldown
        ix_stale = self.submit_modal(modal1, "1", user=self.member)
        self.assertIn("no longer active", self.texts(ix_stale))
        self.assertEqual(
            self.cog._cooldown_remaining((GUILD_A, MEMBER_ID)), 0
        )

        # Latest nonce succeeds
        expected = self.cog._challenges[(GUILD_A, MEMBER_ID)].expected
        ix_ok = self.submit_modal(modal2, expected, user=self.member)
        self.assertIn("You are now verified.", self.texts(ix_ok))
        self.assertEqual(len(self.member.add_calls), 1)

        # Post-success replay rejected atomically with no extra grant/cooldown
        ix_replay = self.submit_modal(modal2, expected, user=self.member)
        self.assertIn("no longer active", self.texts(ix_replay))
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(
            self.cog._cooldown_remaining((GUILD_A, MEMBER_ID)), 0
        )

    def test_bounded_memory_eviction(self):
        cfg = self.configure(mode="math", max_attempts=5, cooldown_seconds=60)
        with (
            mock.patch.object(verification, "MAX_ACTIVE_CHALLENGES", 3),
            mock.patch.object(verification, "MAX_ATTEMPT_ENTRIES", 3),
            mock.patch.object(verification, "MAX_HOLD_ENTRIES", 3),
        ):
            for uid in range(1, 6):
                self.cog._create_challenge(GUILD_A, uid, "math")
                self.cog._record_failure((GUILD_A, uid), cfg)
                self.cog._claim_hold_log((GUILD_A, uid))

            self.assertEqual(len(self.cog._challenges), 3)
            self.assertNotIn((GUILD_A, 1), self.cog._challenges)
            self.assertEqual(len(self.cog._attempts), 3)
            self.assertNotIn((GUILD_A, 1), self.cog._attempts)
            self.assertEqual(len(self.cog._hold_logged), 3)
            self.assertNotIn((GUILD_A, 1), self.cog._hold_logged)


class TestPhase27GuardsHoldAndErrors(Phase27TestCase):
    def test_already_verified_early_return_no_challenge_no_log(self):
        self.configure(mode="math", log_channel=self.dedicated_channel)
        self.member.roles = [self.verified_role]

        ix = self.click(self.member)
        self.assertIn("already verified", self.texts(ix).lower())
        self.assertEqual(ix.response.modals, [])
        self.assertEqual(len(self.cog._challenges), 0)
        self.assertEqual(len(self.dedicated_channel.sent), 0)

    def test_account_age_hold_dedup_and_no_attempt_consumed(self):
        self.configure(
            mode="math",
            min_account_age_days=7,
            log_channel=self.dedicated_channel,
        )
        ix1 = self.click(self.young_member)
        self.assertIn("too new to verify", self.texts(ix1))
        self.assertEqual(ix1.response.modals, [])
        self.assertEqual(len(self.dedicated_channel.sent), 1)
        self.assertEqual(len(self.cog._attempts), 0)

        ix2 = self.click(self.young_member)
        self.assertIn("too new to verify", self.texts(ix2))
        self.assertEqual(len(self.dedicated_channel.sent), 1)

    def test_disabled_module_and_disabled_config_guards(self):
        self.configure(mode="math")
        _, modal = self.open_modal(self.member)
        expected = self.cog._challenges[(GUILD_A, MEMBER_ID)].expected

        # Disable module mid-flow
        app.set_guild_mode(GUILD_A, "custom", {"core"})
        app.state.module_enabled_cache.pop(GUILD_A, None)
        app.state.module_mode_cache.pop(GUILD_A, None)

        ix_modal = self.submit_modal(modal, expected, user=self.member)
        self.assertFalse(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )
        self.assertTrue(self.texts(ix_modal))

        ix_btn = self.click(self.member)
        self.assertEqual(ix_btn.response.modals, [])

        # Re-enable module, disable config
        enable_verification(GUILD_A)
        self.configure(mode="math", enabled=False)
        ix_disabled = self.click(self.member)
        self.assertIn("currently disabled", self.texts(ix_disabled))

        ix_modal2 = self.submit_modal(modal, expected, user=self.member)
        self.assertIn("currently disabled", self.texts(ix_modal2))

    def test_role_mutation_errors_partial_success_member_left_and_best_effort_log(
        self,
    ):
        # Grant failure must NOT remove unverified role
        self.configure(mode="button")
        self.member.roles = [self.unverified_role]
        self.member.add_error = forbidden_error()
        ix_fail = self.click(self.member)
        self.assertIn("Verification failed", self.texts(ix_fail))
        self.assertEqual(self.member.remove_calls, [])
        self.member.add_error = None

        # Unverified removal failure reports partial success
        self.member.remove_error = http_error()
        ix_partial = self.click(self.member)
        self.assertIn("You are verified, but", self.texts(ix_partial))
        self.assertTrue(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )
        self.member.remove_error = None

        # Member left mid-flow
        self.guild.remove_member(OTHER_MEMBER_ID + 100)
        ix_left = self.click(self.other_member)
        self.assertIn("could not resolve your server membership", self.texts(ix_left))

        # Best-effort log failure never blocks verification; dedicated > mod-log
        self.configure(mode="button", log_channel=self.dedicated_channel)
        set_mod_log_channel(GUILD_A, MOD_LOG_CHANNEL_ID)
        self.dedicated_channel.send_error = forbidden_error()
        self.member.roles = [self.unverified_role]
        ix_log_err = self.click(self.member)
        self.assertIn("You are now verified.", self.texts(ix_log_err))
        self.assertEqual(len(self.modlog_channel.sent), 0)


class TestPhase27ManualOverrides(Phase27TestCase):
    def test_staff_permissions_and_actor_hierarchy(self):
        self.configure(mode="button")
        for cmd in ("approve", "unverify", "reset"):
            ix = self.interaction(user=self.member)
            self.invoke(cmd, ix, self.other_member)
            self.assertIn("Moderate Members", self.texts(ix))

        # Manage Server with low top role rejected on approve & unverify
        for cmd in ("approve", "unverify"):
            ix = self.interaction(user=self.low_actor)
            self.invoke(cmd, ix, self.other_member)
            self.assertIn("below your top role", self.texts(ix))

        # /verify reset requires staff perm only (no role hierarchy mutation)
        ix_reset = self.interaction(user=self.low_actor)
        self.invoke("reset", ix_reset, self.other_member)
        self.assertIn("No active verification", self.texts(ix_reset))

        # Owner bypasses actor hierarchy on approve
        ix_owner = self.interaction(user=self.owner)
        self.invoke("approve", ix_owner, self.other_member)
        self.assertIn("manually verified", self.texts(ix_owner))

    def test_approve_bypasses_account_age_hold_and_logs(self):
        self.configure(
            mode="math",
            min_account_age_days=30,
            log_channel=self.dedicated_channel,
        )
        self.young_member.roles = [self.unverified_role]

        ix = self.interaction(user=self.moderator)
        self.invoke("approve", ix, self.young_member, reason="Vouched by staff")
        self.assertIn("manually verified", self.texts(ix))
        self.assertEqual(
            self.young_member.role_events,
            [
                ("add", VERIFIED_ROLE_ID, verification.APPROVE_AUDIT_REASON),
                (
                    "remove",
                    UNVERIFIED_ROLE_ID,
                    verification.APPROVE_AUDIT_REASON,
                ),
            ],
        )
        self.assertEqual(len(self.dedicated_channel.sent), 1)
        embed = self.dedicated_channel.sent[0]["message"].embeds[0]
        self.assertEqual(embed.title, "Verification approved")
        self.assertTrue(
            any("Vouched by staff" in f.value for f in embed.fields)
        )

    def test_unverify_remove_first_ordering_and_partial_failures(self):
        self.configure(mode="button", log_channel=self.dedicated_channel)
        self.member.roles = [self.verified_role]

        # Normal unverify removes verified FIRST, then restores unverified
        ix = self.interaction(user=self.manager)
        self.invoke("unverify", ix, self.member, reason="Re-verify needed")
        self.assertIn("is no longer verified", self.texts(ix))
        self.assertEqual(
            self.member.role_events,
            [
                (
                    "remove",
                    VERIFIED_ROLE_ID,
                    verification.UNVERIFY_AUDIT_REASON,
                ),
                ("add", UNVERIFIED_ROLE_ID, verification.UNVERIFY_AUDIT_REASON),
            ],
        )
        self.assertEqual(
            self.dedicated_channel.sent[0]["message"].embeds[0].title,
            "Verification removed",
        )

        # Remove failure must NOT restore unverified role
        self.member.roles = [self.verified_role]
        self.member.add_calls.clear()
        self.member.remove_error = forbidden_error()
        ix_fail = self.interaction(user=self.manager)
        self.invoke("unverify", ix_fail, self.member)
        self.assertIn("Could not unverify", self.texts(ix_fail))
        self.assertEqual(self.member.add_calls, [])
        self.member.remove_error = None

        # Restore failure reports partial success after verified removal
        self.member.add_error = http_error()
        ix_partial = self.interaction(user=self.manager)
        self.invoke("unverify", ix_partial, self.member)
        self.assertIn("could not restore the unverified role", self.texts(ix_partial))
        self.assertFalse(
            verification._user_has_role(self.member, VERIFIED_ROLE_ID)
        )
        self.member.add_error = None

        # Missing member
        self.guild.remove_member(MEMBER_ID)
        ix_missing = self.interaction(user=self.manager)
        self.invoke("unverify", ix_missing, self.member)
        self.assertIn("no longer in the server", self.texts(ix_missing))


if __name__ == "__main__":
    unittest.main()
