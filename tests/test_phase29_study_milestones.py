"""Phase 29 offline tests: study hour role milestones."""

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase29_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase29.db")
)
os.environ.setdefault("DISCORD_BOT_TOKEN", "test-token-not-real")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")

import i_GENTIC as _i_gentic_app  # noqa: E402, F401
import config as bot_config  # noqa: E402
import db  # noqa: E402
import module_registry as registry  # noqa: E402
import state  # noqa: E402
from cogs import modules as modules_cog  # noqa: E402
from cogs import study as study_module  # noqa: E402
from cogs import voice as voice_module  # noqa: E402
from command_groups import study_milestones_group  # noqa: E402

STUDY_MODULE_ID = "study.stats"
VOICE_MODULE_ID = "study.voice"

GUILD_ID = 100
OTHER_GUILD_ID = 101
OWNER_ID = 1
ADMIN_ID = 10
MANAGER_ID = 11
MEMBER_ID = 50
MEMBER_B_ID = 51
BOT_ID = 999
DELETED_ROLE_ID = 9999

EVERYONE_ROLE_ID = GUILD_ID
ROLE_1_ID = 210
ROLE_3_ID = 211
ROLE_5_ID = 200
ROLE_10_ID = 201
ROLE_15_ID = 202
ROLE_ASIDE_ID = 203
ROLE_MANAGED_ID = 204
ROLE_ACTOR_HIGH_ID = 205
HIGH_ROLE_ID = 206
ACTOR_TOP_ROLE_ID = 298
BOT_TOP_ROLE_ID = 299

ANNOUNCE_CHANNEL_ID = 400
FALLBACK_CHANNEL_ID = 401
RESTRICTED_CHANNEL_ID = 402
OTHER_CHANNEL_ID = 403


def http_error():
    return discord.HTTPException(
        SimpleNamespace(status=500, reason="Server Error"), "Boom"
    )


class FakePermissions:
    def __init__(self, **values):
        defaults = {
            "administrator": False,
            "manage_guild": False,
            "manage_roles": False,
            "view_channel": True,
            "send_messages": True,
            "embed_links": True,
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
        position=1,
        *,
        guild=None,
        managed=False,
        default=False,
    ):
        self.id = role_id
        self.name = name
        self.position = position
        self.guild = guild
        self.managed = managed
        self.default = default
        self.mention = f"<@&{role_id}>"

    def is_default(self):
        return self.default

    def __eq__(self, other):
        if isinstance(other, FakeRole):
            return self.id == other.id
        return self.id == other

    def __hash__(self):
        return hash(self.id)


class FakeChannel:
    def __init__(
        self,
        channel_id,
        guild=None,
        *,
        permissions=None,
        send_error=None,
    ):
        self.id = channel_id
        self.guild = guild
        self.mention = f"<#{channel_id}>"
        self.permissions = permissions or FakePermissions()
        self.send_error = send_error
        self.sent = []
        self.name = f"channel-{channel_id}"

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append({"content": content, "kwargs": kwargs})
        return SimpleNamespace(id=8000 + len(self.sent))


class FakeMember:
    def __init__(
        self,
        member_id,
        guild=None,
        *,
        roles=None,
        bot=False,
        permissions=None,
        top_role=None,
    ):
        self.id = member_id
        self.guild = guild
        self.roles = list(roles or [])
        self.bot = bot
        self.mention = f"<@{member_id}>"
        self.display_name = f"member-{member_id}"
        self.guild_permissions = permissions or FakePermissions()
        self._top_role = top_role
        self.add_error = None
        self.remove_error = None
        self.add_calls = []
        self.remove_calls = []
        self.dms = []

    @property
    def top_role(self):
        if self._top_role is not None:
            return self._top_role
        if not self.roles:
            return SimpleNamespace(id=self.guild.id, position=0)
        return max(self.roles, key=lambda role: role.position)

    async def add_roles(self, *roles, reason=None):
        if self.add_error is not None:
            raise self.add_error
        self.add_calls.append((tuple(roles), reason))
        for role in roles:
            if all(existing.id != role.id for existing in self.roles):
                self.roles.append(role)

    async def remove_roles(self, *roles, reason=None):
        if self.remove_error is not None:
            raise self.remove_error
        self.remove_calls.append((tuple(roles), reason))
        remove_ids = {role.id for role in roles}
        self.roles = [
            existing for existing in self.roles if existing.id not in remove_ids
        ]

    async def send(self, content=None, **kwargs):
        self.dms.append(content)


class FakeGuild:
    def __init__(self, guild_id=GUILD_ID, name="Study Hub", owner_id=OWNER_ID):
        self.id = guild_id
        self.name = name
        self.owner_id = owner_id
        self.roles = {}
        self.channels = {}
        self.members = {}
        self.me = None

    def add_role(self, role):
        role.guild = self
        self.roles[role.id] = role
        return role

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def remove_role(self, role_id):
        return self.roles.pop(role_id, None)

    def add_channel(self, channel):
        channel.guild = self
        self.channels[channel.id] = channel
        return channel

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def add_member(self, member):
        member.guild = self
        self.members[member.id] = member
        return member

    def get_member(self, member_id):
        return self.members.get(member_id)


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

    @property
    def last_message(self):
        if self.followup.messages:
            return self.followup.messages[-1]
        if self.response.messages:
            return self.response.messages[-1]
        return (None, {})

    @property
    def last_text(self):
        return self.last_message[0]

    @property
    def last_embed(self):
        return self.last_message[1].get("embed")

    @property
    def last_ephemeral(self):
        return self.last_message[1].get("ephemeral", False)


class FakeBot:
    def __init__(self, guilds=()):
        self.guilds = list(guilds)
        self.cogs = {}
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


class _Phase29Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = bot_config.DB_PATH
        bot_config.DB_PATH = os.path.join(self._tmpdir.name, "phase29.db")
        state.guild_config_cache.clear()
        state.module_enabled_cache.clear()
        state.module_mode_cache.clear()
        db._init_db_sync()

        self.guild = FakeGuild()
        self.everyone_role = self.guild.add_role(
            FakeRole(
                EVERYONE_ROLE_ID,
                "@everyone",
                0,
                default=True,
            )
        )
        self.role_1 = self.guild.add_role(
            FakeRole(ROLE_1_ID, "1h", 6)
        )
        self.role_3 = self.guild.add_role(
            FakeRole(ROLE_3_ID, "3h", 7)
        )
        self.role_5 = self.guild.add_role(
            FakeRole(ROLE_5_ID, "5h", 10)
        )
        self.role_10 = self.guild.add_role(
            FakeRole(ROLE_10_ID, "10h", 11)
        )
        self.role_15 = self.guild.add_role(
            FakeRole(ROLE_15_ID, "15h", 12)
        )
        self.role_aside = self.guild.add_role(
            FakeRole(ROLE_ASIDE_ID, "Aside", 5)
        )
        self.role_managed = self.guild.add_role(
            FakeRole(ROLE_MANAGED_ID, "Managed", 13, managed=True)
        )
        self.role_actor_high = self.guild.add_role(
            FakeRole(ROLE_ACTOR_HIGH_ID, "Delegated", 16)
        )
        self.high_role = self.guild.add_role(
            FakeRole(HIGH_ROLE_ID, "High", 25)
        )
        self.actor_top_role = self.guild.add_role(
            FakeRole(ACTOR_TOP_ROLE_ID, "ManagerTop", 15)
        )
        self.bot_top_role = self.guild.add_role(
            FakeRole(BOT_TOP_ROLE_ID, "BotTop", 20)
        )

        self.announce_channel = self.guild.add_channel(
            FakeChannel(ANNOUNCE_CHANNEL_ID, self.guild)
        )
        self.fallback_channel = self.guild.add_channel(
            FakeChannel(FALLBACK_CHANNEL_ID, self.guild)
        )
        self.restricted_channel = self.guild.add_channel(
            FakeChannel(
                RESTRICTED_CHANNEL_ID,
                self.guild,
                permissions=FakePermissions(
                    view_channel=False,
                    send_messages=False,
                    embed_links=False,
                ),
            )
        )

        self.guild.me = FakeMember(
            BOT_ID,
            self.guild,
            roles=[self.bot_top_role],
            bot=True,
            permissions=FakePermissions(manage_roles=True),
        )
        self.owner = self.guild.add_member(
            FakeMember(OWNER_ID, self.guild, permissions=FakePermissions())
        )
        self.admin = self.guild.add_member(
            FakeMember(
                ADMIN_ID,
                self.guild,
                permissions=FakePermissions(
                    administrator=True, manage_guild=True
                ),
            )
        )
        self.manager = self.guild.add_member(
            FakeMember(
                MANAGER_ID,
                self.guild,
                roles=[self.actor_top_role],
                permissions=FakePermissions(manage_guild=True),
            )
        )
        self.member = self.guild.add_member(
            FakeMember(MEMBER_ID, self.guild, permissions=FakePermissions())
        )
        self.member_b = self.guild.add_member(
            FakeMember(MEMBER_B_ID, self.guild, permissions=FakePermissions())
        )

        self.bot = FakeBot([self.guild])
        self.study_cog = study_module.StudyCog.__new__(
            study_module.StudyCog
        )
        self.study_cog.bot = self.bot
        self.voice_cog = voice_module.VoiceCog.__new__(
            voice_module.VoiceCog
        )
        self.voice_cog.bot = self.bot
        self.bot.cogs["StudyCog"] = self.study_cog
        self.enable_study_modules()

    async def asyncTearDown(self):
        tasks = getattr(
            self.study_cog, "_milestone_backfill_tasks", {}
        )
        running = [task for task in tasks.values() if not task.done()]
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        pending = getattr(
            self.study_cog, "_milestone_backfill_pending", {}
        )
        pending.clear()

    def tearDown(self):
        bot_config.DB_PATH = self._orig_db_path
        state.guild_config_cache.clear()
        state.module_enabled_cache.clear()
        state.module_mode_cache.clear()
        self._tmpdir.cleanup()

    def enable_study_modules(self, enabled=True):
        modules = (
            ["core", STUDY_MODULE_ID, VOICE_MODULE_ID]
            if enabled
            else ["core"]
        )
        db.set_guild_mode(self.guild.id, "custom", modules)
        state.module_enabled_cache.pop(self.guild.id, None)
        state.module_mode_cache.pop(self.guild.id, None)

    def seed_seconds(self, seconds, user_id=MEMBER_ID, guild_id=GUILD_ID):
        db._save_study_session_sync(user_id, seconds, guild_id)

    def set_announcement_fallback(self, channel_id):
        config = db.get_guild_config(self.guild.id)
        config.notification_channel_id = channel_id
        db.save_guild_config(config)

    def interaction(self, user=None, guild_marker="default"):
        guild = self.guild if guild_marker == "default" else guild_marker
        return FakeInteraction(guild, user or self.member)

    async def invoke(self, command_name, interaction, *args, **kwargs):
        command = getattr(self.study_cog, command_name)
        await command.callback(self.study_cog, interaction, *args, **kwargs)
        return interaction


class TestPhase29StudyMilestoneDB(_Phase29Base):
    def test_settings_defaults_and_updates(self):
        settings = db.get_study_milestone_settings(self.guild.id)
        self.assertEqual(settings.guild_id, self.guild.id)
        self.assertIsNone(settings.announce_channel_id)
        self.assertTrue(settings.announce_enabled)
        self.assertTrue(settings.stack_roles)
        self.assertIsNone(settings.updated_at)

        saved = db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
            stack_roles=False,
        )
        self.assertEqual(saved.announce_channel_id, self.announce_channel.id)
        self.assertTrue(saved.announce_enabled)
        self.assertFalse(saved.stack_roles)
        self.assertTrue(saved.updated_at)

        saved = db.update_study_milestone_settings(
            self.guild.id, announce_enabled=False
        )
        self.assertEqual(saved.announce_channel_id, self.announce_channel.id)
        self.assertFalse(saved.announce_enabled)
        self.assertFalse(saved.stack_roles)

        direct = db.save_study_milestone_settings(
            db.StudyMilestoneSettings(
                guild_id=OTHER_GUILD_ID,
                announce_channel_id=self.fallback_channel.id,
                announce_enabled=False,
                stack_roles=False,
            )
        )
        self.assertEqual(direct.guild_id, OTHER_GUILD_ID)
        self.assertEqual(
            direct.announce_channel_id, self.fallback_channel.id
        )
        self.assertFalse(direct.announce_enabled)
        self.assertFalse(direct.stack_roles)

        saved = db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=None,
            announce_enabled=True,
            stack_roles=True,
        )
        self.assertIsNone(saved.announce_channel_id)
        self.assertTrue(saved.announce_enabled)
        self.assertTrue(saved.stack_roles)

    def test_strict_validation_and_crud_limits(self):
        for bad_hours in (
            True,
            False,
            5.9,
            5.0,
            "5",
            None,
            0,
            -1,
            10001,
        ):
            with self.assertRaises(ValueError, msg=repr(bad_hours)):
                db.add_study_milestone(
                    self.guild.id, bad_hours, self.role_5.id
                )

        for bad_role in (True, False, 0, -1, 1.5, "200", None):
            with self.assertRaises(ValueError, msg=repr(bad_role)):
                db.add_study_milestone(self.guild.id, 5, bad_role)

        with self.assertRaises(ValueError):
            db.remove_study_milestone(self.guild.id, 0)
        with self.assertRaises(ValueError):
            db.remove_study_milestone(self.guild.id, 5.9)
        with self.assertRaises(ValueError):
            db.remove_study_milestone(self.guild.id, True)
        with self.assertRaises(ValueError):
            db.remove_study_milestone(self.guild.id, 5, True)
        with self.assertRaises(ValueError):
            db.remove_study_milestone(self.guild.id, 5, 0)

        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            "added",
        )
        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            "exists",
        )
        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 5, self.role_10.id
            ),
            "added",
        )
        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 1, self.role_10.id
            ),
            "added",
        )

        milestones = db.list_study_milestones(self.guild.id)
        self.assertEqual(
            [(m.hours, m.role_id) for m in milestones],
            [(1, self.role_10.id), (5, self.role_5.id), (5, self.role_10.id)],
        )
        self.assertTrue(all(m.guild_id == self.guild.id for m in milestones))
        self.assertTrue(all(m.created_at for m in milestones))
        self.assertEqual(db.count_study_milestones(self.guild.id), 3)

        self.assertEqual(
            db.remove_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            1,
        )
        self.assertEqual(
            db.remove_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            0,
        )
        self.assertEqual(db.remove_study_milestone(self.guild.id, 5), 1)
        self.assertEqual(db.count_study_milestones(self.guild.id), 1)
        self.assertEqual(db.remove_study_milestone(self.guild.id, 99), 0)

        limit_guild = 300
        for hours in range(1, 26):
            self.assertEqual(
                db.add_study_milestone(limit_guild, hours, self.role_1.id),
                "added",
            )
        self.assertEqual(db.count_study_milestones(limit_guild), 25)
        self.assertEqual(
            db.add_study_milestone(limit_guild, 1, self.role_1.id),
            "exists",
        )
        with self.assertRaises(ValueError):
            db.add_study_milestone(limit_guild, 26, self.role_1.id)
        self.assertEqual(
            db.remove_study_milestone(limit_guild, 1), 1
        )
        self.assertEqual(
            db.add_study_milestone(limit_guild, 26, self.role_1.id),
            "added",
        )
        self.assertEqual(db.count_study_milestones(limit_guild), 25)

    def test_award_idempotency_and_listing(self):
        self.assertTrue(
            db.record_study_milestone_award(
                self.guild.id, MEMBER_ID, 5, self.role_5.id
            )
        )
        self.assertFalse(
            db.record_study_milestone_award(
                self.guild.id, MEMBER_ID, 5, self.role_5.id
            )
        )
        self.assertTrue(
            db.record_study_milestone_award(
                self.guild.id, MEMBER_ID, 5, self.role_10.id
            )
        )
        self.assertTrue(
            db.record_study_milestone_award(
                self.guild.id, MEMBER_ID, 3, self.role_10.id
            )
        )
        self.assertTrue(
            db.record_study_milestone_award(
                self.guild.id, MEMBER_B_ID, 5, self.role_5.id
            )
        )
        self.assertTrue(
            db.record_study_milestone_award(
                OTHER_GUILD_ID, MEMBER_ID, 5, self.role_5.id
            )
        )

        awards = db.list_study_milestone_awards(self.guild.id, MEMBER_ID)
        self.assertEqual(
            [(a.hours, a.role_id) for a in awards],
            [
                (3, self.role_10.id),
                (5, self.role_5.id),
                (5, self.role_10.id),
            ],
        )
        self.assertTrue(all(a.user_id == MEMBER_ID for a in awards))
        self.assertTrue(all(a.awarded_at for a in awards))
        self.assertEqual(
            len(db.list_study_milestone_awards(self.guild.id, MEMBER_B_ID)),
            1,
        )

        for bad_hours in (True, 5.5, 0, 10001):
            with self.assertRaises(ValueError):
                db.record_study_milestone_award(
                    self.guild.id, MEMBER_ID, bad_hours, self.role_5.id
                )
        for bad_role in (True, 0, -5, 1.5):
            with self.assertRaises(ValueError):
                db.record_study_milestone_award(
                    self.guild.id, MEMBER_ID, 5, bad_role
                )

    def test_schema_checks_and_study_index(self):
        conn = db.db_connect()
        try:
            index_names = {
                row[1]
                for row in conn.execute("PRAGMA index_list(study_sessions)")
            }
            self.assertIn("idx_study_sessions_user_guild", index_names)
            index_columns = [
                row[2]
                for row in conn.execute(
                    "PRAGMA index_info(idx_study_sessions_user_guild)"
                )
            ]
            self.assertEqual(index_columns, ["user_id", "guild_id"])

            invalid_milestones = (
                (0, self.role_5.id),
                (10001, self.role_5.id),
                (5, 0),
                (5, -1),
            )
            for hours, role_id in invalid_milestones:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO guild_study_milestones "
                        "(guild_id, hours, role_id, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (self.guild.id, hours, role_id, "now"),
                    )
                conn.rollback()

            invalid_awards = (
                (0, self.role_5.id),
                (10001, self.role_5.id),
                (5, 0),
                (5, -1),
            )
            for invalid_hours, role_id in invalid_awards:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO guild_study_milestone_awards "
                        "(guild_id, user_id, hours, role_id, awarded_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            self.guild.id,
                            MEMBER_ID,
                            invalid_hours,
                            role_id,
                            "now",
                        ),
                    )
                conn.rollback()

            conn.execute(
                "INSERT INTO guild_study_milestones "
                "(guild_id, hours, role_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (self.guild.id, 10000, 1, "now"),
            )
            conn.commit()
        finally:
            conn.close()

    def test_guild_user_study_seconds_matches_leaderboard_semantics(self):
        self.seed_seconds(3600, MEMBER_ID, self.guild.id)
        self.seed_seconds(1800, MEMBER_ID, None)
        self.seed_seconds(7200, MEMBER_ID, OTHER_GUILD_ID)
        self.seed_seconds(999, MEMBER_B_ID, self.guild.id)

        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, MEMBER_ID),
            5400.0,
        )
        self.assertEqual(
            db.get_guild_user_study_seconds(OTHER_GUILD_ID, MEMBER_ID),
            9000.0,
        )
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, MEMBER_B_ID),
            999.0,
        )
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, 12345),
            0.0,
        )


class TestPhase29StudyMilestoneEvaluation(_Phase29Base):
    async def test_early_returns_for_invalid_input_disabled_and_empty(self):
        empty = {"awarded": [], "removed": [], "announced": False}

        self.assertEqual(
            await study_module.check_study_milestones(self.bot, None),
            empty,
        )
        bot_member = FakeMember(
            BOT_ID, self.guild, bot=True, roles=[self.bot_top_role]
        )
        self.assertEqual(
            await study_module.check_study_milestones(
                self.bot, bot_member
            ),
            empty,
        )
        no_guild = SimpleNamespace(id=77, bot=False, guild=None)
        self.assertEqual(
            await study_module.check_study_milestones(self.bot, no_guild),
            empty,
        )

        self.seed_seconds(5 * 3600)
        self.assertEqual(
            await study_module.check_study_milestones(
                self.bot, self.member
            ),
            empty,
        )

        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        self.enable_study_modules(enabled=False)
        self.assertEqual(
            await study_module.check_study_milestones(
                self.bot, self.member
            ),
            empty,
        )
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member.id),
            [],
        )
        self.assertEqual(self.member.add_calls, [])

        self.enable_study_modules()
        self.seed_seconds(3600, user_id=MEMBER_B_ID)
        self.assertEqual(
            await study_module.check_study_milestones(
                self.bot, self.member_b
            ),
            empty,
        )
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member_b.id),
            [],
        )

    async def test_stack_grants_announces_once_and_dedups(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)
        db.add_study_milestone(self.guild.id, 15, self.role_15.id)
        self.seed_seconds(10 * 3600)

        result = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual(
            [m.hours for m in result["awarded"]], [5, 10]
        )
        self.assertEqual(result["removed"], [])
        self.assertTrue(result["announced"])
        self.assertEqual(
            [role.id for role in self.member.roles],
            [self.role_5.id, self.role_10.id],
        )
        self.assertEqual(len(self.member.add_calls), 2)
        for _, reason in self.member.add_calls:
            self.assertEqual(reason, study_module.MILESTONE_AUDIT_REASON)

        awards = db.list_study_milestone_awards(
            self.guild.id, self.member.id
        )
        self.assertEqual(
            [(a.hours, a.role_id) for a in awards],
            [(5, self.role_5.id), (10, self.role_10.id)],
        )

        self.assertEqual(len(self.announce_channel.sent), 1)
        sent = self.announce_channel.sent[0]
        self.assertEqual(sent["content"], self.member.mention)
        self.assertFalse(sent["kwargs"]["allowed_mentions"].roles)
        self.assertFalse(sent["kwargs"]["allowed_mentions"].everyone)
        embed = sent["kwargs"]["embed"]
        self.assertEqual(embed.title, "🎉 Study Milestone Reached!")
        self.assertIn(self.member.mention, embed.description)
        self.assertIn(self.role_5.mention, embed.description)
        self.assertIn(self.role_10.mention, embed.description)
        self.assertNotIn(self.role_15.mention, embed.description)
        self.assertEqual(
            embed.fields[0].value,
            study_module.format_time(10 * 3600),
        )

        second = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual(second["awarded"], [])
        self.assertEqual(second["removed"], [])
        self.assertFalse(second["announced"])
        self.assertEqual(len(self.member.add_calls), 2)
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            2,
        )

    async def test_announcement_fallback_priority_disable_and_errors(self):
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)

        # Fallback channel from study notification settings.
        self.set_announcement_fallback(self.fallback_channel.id)
        self.seed_seconds(5 * 3600)
        result = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertTrue(result["announced"])
        self.assertEqual(len(self.fallback_channel.sent), 1)
        self.assertEqual(len(self.announce_channel.sent), 0)

        # Custom milestone channel takes priority over the fallback.
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        self.seed_seconds(5 * 3600, user_id=MEMBER_B_ID)
        result = await study_module.check_study_milestones(
            self.bot, self.member_b
        )
        self.assertTrue(result["announced"])
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(len(self.fallback_channel.sent), 1)

        # Disabled announcements still grant and record the award.
        disabled_user_id = 52
        self.seed_seconds(5 * 3600, user_id=disabled_user_id)
        db.update_study_milestone_settings(
            self.guild.id, announce_enabled=False
        )
        disabled_member = FakeMember(disabled_user_id, self.guild)
        result = await study_module.check_study_milestones(
            self.bot, disabled_member
        )
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertFalse(result["announced"])
        self.assertEqual(len(self.announce_channel.sent), 1)

        # HTTP failure is logged and swallowed; the award remains saved.
        failed_user_id = 53
        self.seed_seconds(5 * 3600, user_id=failed_user_id)
        db.update_study_milestone_settings(
            self.guild.id, announce_enabled=True
        )
        self.announce_channel.send_error = http_error()
        failed_member = FakeMember(failed_user_id, self.guild)
        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            result = await study_module.check_study_milestones(
                self.bot, failed_member
            )
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertFalse(result["announced"])
        self.assertIn(
            "Could not send study milestone announcement",
            "\n".join(logs.output),
        )
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, failed_member.id
                )
            ),
            1,
        )
        self.assertEqual(len(self.announce_channel.sent), 1)

        # Unexpected announcement errors are also isolated.
        error_user_id = 54
        self.seed_seconds(5 * 3600, user_id=error_user_id)
        self.announce_channel.send_error = RuntimeError("boom")
        error_member = FakeMember(error_user_id, self.guild)
        with self.assertLogs("i_GENTIC", level="ERROR") as logs:
            result = await study_module.check_study_milestones(
                self.bot, error_member
            )
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertFalse(result["announced"])
        self.assertIn(
            "Unexpected error sending study milestone announcement",
            "\n".join(logs.output),
        )
        self.assertEqual(len(self.announce_channel.sent), 1)

        # A missing announcement channel silently skips the message.
        missing_user_id = 55
        self.seed_seconds(5 * 3600, user_id=missing_user_id)
        db.update_study_milestone_settings(
            self.guild.id, announce_channel_id=99999
        )
        missing_member = FakeMember(missing_user_id, self.guild)
        result = await study_module.check_study_milestones(
            self.bot, missing_member
        )
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertFalse(result["announced"])
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, missing_member.id
                )
            ),
            1,
        )

    async def test_grant_failure_does_not_record_and_retry_succeeds(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        self.seed_seconds(5 * 3600)
        self.member.add_error = http_error()

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            first = await study_module.check_study_milestones(
                self.bot, self.member
            )
        self.assertEqual(first["awarded"], [])
        self.assertFalse(first["announced"])
        self.assertIn(
            "Failed to grant milestone role", "\n".join(logs.output)
        )
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member.id),
            [],
        )
        self.assertNotIn(self.role_5, self.member.roles)
        self.assertEqual(len(self.announce_channel.sent), 0)

        self.member.add_error = None
        retry = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual([m.hours for m in retry["awarded"]], [5])
        self.assertTrue(retry["announced"])
        self.assertIn(self.role_5, self.member.roles)
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )

        third = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual(third["awarded"], [])
        self.assertFalse(third["announced"])
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(len(self.announce_channel.sent), 1)

    async def test_award_db_failure_after_grant_retries_without_readd(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        self.seed_seconds(5 * 3600)

        real_record = db.record_study_milestone_award
        attempts = {"count": 0}

        def flaky_record(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("database unavailable")
            return real_record(*args, **kwargs)

        with patch.object(
            db, "record_study_milestone_award", side_effect=flaky_record
        ):
            with self.assertLogs("i_GENTIC", level="ERROR") as logs:
                first = await study_module.check_study_milestones(
                    self.bot, self.member
                )

        self.assertEqual(first["awarded"], [])
        self.assertFalse(first["announced"])
        self.assertIn(
            "Unexpected error granting milestone role",
            "\n".join(logs.output),
        )
        self.assertIn(self.role_5, self.member.roles)
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member.id),
            [],
        )
        self.assertEqual(len(self.announce_channel.sent), 0)

        retry = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual([m.hours for m in retry["awarded"]], [5])
        self.assertTrue(retry["announced"])
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )

    async def test_already_held_role_is_recorded_and_announced_once(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        self.seed_seconds(5 * 3600)
        self.member.roles = [self.role_5, self.role_aside]

        result = await self.study_cog.evaluate_study_milestones(self.member)
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertTrue(result["announced"])
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )
        self.assertEqual(len(self.announce_channel.sent), 1)

        second = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual(second["awarded"], [])
        self.assertFalse(second["announced"])
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(len(self.announce_channel.sent), 1)

    async def test_role_validation_and_bot_manage_roles_requirement(self):
        db.add_study_milestone(
            self.guild.id, 1, DELETED_ROLE_ID
        )
        db.add_study_milestone(
            self.guild.id, 2, EVERYONE_ROLE_ID
        )
        db.add_study_milestone(
            self.guild.id, 3, self.role_managed.id
        )
        db.add_study_milestone(
            self.guild.id, 4, self.high_role.id
        )
        self.seed_seconds(10 * 3600)

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            result = await study_module.check_study_milestones(
                self.bot, self.member
            )
        output = "\n".join(logs.output)
        self.assertEqual(result["awarded"], [])
        self.assertFalse(result["announced"])
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member.id),
            [],
        )
        self.assertIn("Role not found.", output)
        self.assertIn("@everyone role cannot be used", output)
        self.assertIn("Managed or integration roles", output)
        self.assertIn("at or above my highest role", output)

        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        self.seed_seconds(5 * 3600, user_id=MEMBER_B_ID)
        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=False
        )
        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            result = await study_module.check_study_milestones(
                self.bot, self.member_b
            )
        self.assertEqual(result["awarded"], [])
        self.assertEqual(self.member_b.add_calls, [])
        self.assertEqual(
            db.list_study_milestone_awards(self.guild.id, self.member_b.id),
            [],
        )
        self.assertIn(
            "I need the Manage Roles permission", "\n".join(logs.output)
        )

    async def test_non_stacking_grants_highest_and_removes_lower_roles(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
            stack_roles=False,
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)
        db.add_study_milestone(self.guild.id, 15, self.role_15.id)
        self.seed_seconds(10 * 3600)
        self.member.roles = [self.role_5, self.role_aside]
        db.record_study_milestone_award(
            self.guild.id, self.member.id, 5, self.role_5.id
        )

        result = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual([m.hours for m in result["awarded"]], [10])
        self.assertEqual(
            [role.id for role in result["removed"]], [self.role_5.id]
        )
        self.assertTrue(result["announced"])
        self.assertEqual(
            {role.id for role in self.member.roles},
            {self.role_10.id, self.role_aside.id},
        )
        self.assertEqual(len(self.member.add_calls), 1)
        self.assertEqual(self.member.add_calls[0][0][0].id, self.role_10.id)
        self.assertEqual(len(self.member.remove_calls), 1)
        self.assertEqual(self.member.remove_calls[0][0][0].id, self.role_5.id)
        self.assertEqual(
            self.member.remove_calls[0][1],
            study_module.MILESTONE_UNSTACK_REASON,
        )
        awards = db.list_study_milestone_awards(
            self.guild.id, self.member.id
        )
        self.assertEqual(
            [(a.hours, a.role_id) for a in awards],
            [(5, self.role_5.id), (10, self.role_10.id)],
        )
        embed = self.announce_channel.sent[0]["kwargs"]["embed"]
        self.assertIn(self.role_10.mention, embed.description)
        self.assertNotIn(self.role_5.mention, embed.description)

    async def test_non_stacking_cleanup_and_high_role_guard(self):
        db.update_study_milestone_settings(
            self.guild.id, stack_roles=False
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)
        self.seed_seconds(10 * 3600)
        self.member.roles = [
            self.role_5,
            self.role_10,
            self.role_aside,
        ]
        db.record_study_milestone_award(
            self.guild.id, self.member.id, 5, self.role_5.id
        )
        db.record_study_milestone_award(
            self.guild.id, self.member.id, 10, self.role_10.id
        )

        # No new award, but stale lower milestone roles are still cleaned up.
        result = await study_module.check_study_milestones(
            self.bot, self.member
        )
        self.assertEqual(result["awarded"], [])
        self.assertFalse(result["announced"])
        self.assertEqual(
            [role.id for role in result["removed"]], [self.role_5.id]
        )
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(
            {role.id for role in self.member.roles},
            {self.role_10.id, self.role_aside.id},
        )

        # A lower role moved above the bot is not stripped.
        self.seed_seconds(10 * 3600, user_id=MEMBER_B_ID)
        self.member_b.roles = [self.role_5, self.role_10]
        db.record_study_milestone_award(
            self.guild.id, self.member_b.id, 10, self.role_10.id
        )
        self.role_5.position = 25

        with self.assertLogs("i_GENTIC", level="WARNING") as logs:
            result = await study_module.check_study_milestones(
                self.bot, self.member_b
            )
        self.assertEqual(result["awarded"], [])
        self.assertEqual(result["removed"], [])
        self.assertEqual(self.member_b.remove_calls, [])
        self.assertEqual(
            {role.id for role in self.member_b.roles},
            {self.role_5.id, self.role_10.id},
        )
        self.assertIn(
            "Skipping non-stacking removal of role",
            "\n".join(logs.output),
        )

    async def test_non_stacking_falls_back_when_highest_role_fails(self):
        db.update_study_milestone_settings(
            self.guild.id, stack_roles=False
        )
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(
            self.guild.id, 10, self.role_managed.id
        )
        self.seed_seconds(10 * 3600)

        with self.assertLogs("i_GENTIC", level="WARNING"):
            result = await study_module.check_study_milestones(
                self.bot, self.member
            )
        self.assertEqual([m.hours for m in result["awarded"]], [5])
        self.assertEqual(result["removed"], [])
        self.assertEqual(
            [role.id for role in self.member.roles], [self.role_5.id]
        )
        awards = db.list_study_milestone_awards(
            self.guild.id, self.member.id
        )
        self.assertEqual(
            [(a.hours, a.role_id) for a in awards],
            [(5, self.role_5.id)],
        )


class TestPhase29StudyMilestoneCommands(_Phase29Base):
    async def test_list_command_progress_icons_and_empty_state(self):
        inter = self.interaction(self.member)
        await self.invoke("milestones_list", inter)
        embed = inter.last_embed
        self.assertIn(self.guild.name, embed.title)
        self.assertIn("No study milestones are configured", embed.description)
        self.assertIn("`/study milestones add`", embed.description)
        progress = embed.fields[0].value
        self.assertEqual(progress, "No milestone bases configured yet.")
        self.assertNotIn("Next milestone", progress)
        self.assertIn("Stack roles: On", embed.footer.text)
        self.assertIn(
            "Each milestone uses its selected study basis",
            embed.footer.text,
        )

        db.add_study_milestone(self.guild.id, 3, self.role_3.id)
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)
        db.add_study_milestone(self.guild.id, 20, DELETED_ROLE_ID)
        self.seed_seconds(5 * 3600)
        db.record_study_milestone_award(
            self.guild.id, self.member.id, 5, self.role_5.id
        )
        db.update_study_milestone_settings(
            self.guild.id, stack_roles=False
        )

        inter = self.interaction(self.member)
        await self.invoke("milestones_list", inter)
        embed = inter.last_embed
        self.assertIn(f"⏳ **3h** — {self.role_3.mention}", embed.description)
        self.assertIn(f"✅ **5h** — {self.role_5.mention}", embed.description)
        self.assertIn(f"🔒 **10h** — {self.role_10.mention}", embed.description)
        self.assertIn(
            f"🔒 **20h** — `Deleted role ({DELETED_ROLE_ID})`",
            embed.description,
        )
        progress = embed.fields[0].value
        self.assertIn(
            "**Server study time:** `5 hours 0 minutes`", progress
        )
        self.assertIn(
            f"**Next milestone:** 10h ({self.role_10.mention}) — "
            "`5 hours 0 minutes` remaining",
            progress,
        )
        self.assertIn("Stack roles: Off", embed.footer.text)

        self.seed_seconds(30 * 3600)
        inter = self.interaction(self.member)
        await self.invoke("milestones_list", inter)
        self.assertIn(
            "**Next milestone:** All milestones reached!",
            inter.last_embed.fields[0].value,
        )

        inter = FakeInteraction(None, self.member)
        await self.invoke("milestones_list", inter)
        self.assertIn("only be used inside a server", inter.last_text)
        self.assertTrue(inter.last_ephemeral)

    async def test_add_command_permissions_role_checks_and_duplicate(self):
        inter = self.interaction(self.member)
        await self.invoke(
            "milestones_add", inter, 5, self.role_5, "server"
        )
        self.assertIn("Manage Server", inter.last_text)
        self.assertTrue(inter.last_ephemeral)
        self.assertEqual(db.count_study_milestones(self.guild.id), 0)

        inter = self.interaction(self.manager)
        await self.invoke(
            "milestones_add", inter, 5, self.role_5, "server"
        )
        self.assertIn(
            f"Added study milestone: **5h** → {self.role_5.mention}.",
            inter.last_text,
        )
        self.assertIn("Basis: **Server**", inter.last_text)
        self.assertIn("synced in the background", inter.last_text)
        self.assertTrue(inter.last_ephemeral)
        self.assertEqual(
            [
                (m.hours, m.role_id)
                for m in db.list_study_milestones(self.guild.id)
            ],
            [(5, self.role_5.id)],
        )

        inter = self.interaction(self.manager)
        await self.invoke(
            "milestones_add", inter, 5, self.role_5, "server"
        )
        self.assertIn("already configured for **5h**", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 1)

        inter = self.interaction(self.manager)
        await self.invoke(
            "milestones_add", inter, 6, self.role_actor_high, "server"
        )
        self.assertIn("below your highest role", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 1)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 6, self.role_actor_high, "server"
        )
        self.assertIn("Added study milestone", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 2)

        inter = self.interaction(self.owner)
        await self.invoke(
            "milestones_add", inter, 7, self.role_1, "server"
        )
        self.assertIn("Added study milestone", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 3)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 8, self.everyone_role, "server"
        )
        self.assertIn("@everyone role cannot be used", inter.last_text)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 8, self.role_managed, "server"
        )
        self.assertIn("Managed or integration roles", inter.last_text)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 8, self.high_role, "server"
        )
        self.assertIn("at or above my highest role", inter.last_text)

        other_guild = FakeGuild(OTHER_GUILD_ID, "Other")
        foreign_role = FakeRole(350, "Foreign", 2, guild=other_guild)
        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 8, foreign_role, "server"
        )
        self.assertIn("does not belong to this server", inter.last_text)

        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=False
        )
        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 8, self.role_1, "server"
        )
        self.assertIn("I need the Manage Roles permission", inter.last_text)
        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=True
        )

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_add", inter, 0, self.role_1, "server"
        )
        self.assertIn("hours must be between 1 and 10000", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 3)

    async def test_remove_command_permissions_hierarchy_and_notes(self):
        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 5, self.role_1.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)
        db.add_study_milestone(
            self.guild.id, 10, self.role_actor_high.id
        )

        inter = self.interaction(self.member)
        await self.invoke(
            "milestones_remove", inter, 5, self.role_5
        )
        self.assertIn("Manage Server", inter.last_text)
        self.assertTrue(inter.last_ephemeral)
        self.assertEqual(db.count_study_milestones(self.guild.id), 4)

        inter = self.interaction(self.manager)
        await self.invoke(
            "milestones_remove", inter, 10, self.role_actor_high
        )
        self.assertIn("below your highest role", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 4)

        inter = self.interaction(self.manager)
        await self.invoke("milestones_remove", inter, 10)
        self.assertIn("below your highest role", inter.last_text)
        self.assertEqual(db.count_study_milestones(self.guild.id), 4)

        inter = self.interaction(self.manager)
        await self.invoke(
            "milestones_remove", inter, 5, self.role_5
        )
        self.assertIn(
            "Removed **1** study milestone reward(s) at **5h**.",
            inter.last_text,
        )
        self.assertIn(
            "Existing member roles and past award records were not modified.",
            inter.last_text,
        )
        self.assertIn(
            "Periodic scheduling state for the removed milestone(s) was "
            "cleared.",
            inter.last_text,
        )
        self.assertTrue(inter.last_ephemeral)
        self.assertEqual(
            [
                (m.hours, m.role_id)
                for m in db.list_study_milestones(self.guild.id)
            ],
            [
                (5, self.role_1.id),
                (10, self.role_10.id),
                (10, self.role_actor_high.id),
            ],
        )

        inter = self.interaction(self.admin)
        await self.invoke("milestones_remove", inter, 5)
        self.assertIn(
            "Removed **1** study milestone reward(s) at **5h**.",
            inter.last_text,
        )

        inter = self.interaction(self.admin)
        await self.invoke("milestones_remove", inter, 10)
        self.assertIn(
            "Removed **2** study milestone reward(s) at **10h**.",
            inter.last_text,
        )
        self.assertEqual(db.count_study_milestones(self.guild.id), 0)

        inter = self.interaction(self.admin)
        await self.invoke("milestones_remove", inter, 99)
        self.assertIn(
            "No study milestone found for **99h**.", inter.last_text
        )

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_remove", inter, 5, self.role_5
        )
        self.assertIn(
            f"No study milestone found for {self.role_5.mention} at **5h**.",
            inter.last_text,
        )

        inter = FakeInteraction(None, self.admin)
        await self.invoke("milestones_remove", inter, 5)
        self.assertIn("only be used inside a server", inter.last_text)

    async def test_config_command_gates_validation_and_updates(self):
        inter = self.interaction(self.member)
        await self.invoke("milestones_config", inter)
        self.assertIn("configure study milestones", inter.last_text)
        self.assertTrue(inter.last_ephemeral)

        inter = self.interaction(self.admin)
        await self.invoke("milestones_config", inter)
        self.assertIn(
            "Current study milestone configuration:", inter.last_text
        )
        self.assertIn("**Announcements:** Enabled", inter.last_text)
        self.assertIn(
            "**Announcement channel:** Not set "
            "(no fallback channel configured)",
            inter.last_text,
        )
        self.assertIn(
            "**Stack roles:** Enabled (keep lower milestone roles)",
            inter.last_text,
        )
        self.assertIn(
            "**Configured milestones:** 0/25", inter.last_text
        )

        self.set_announcement_fallback(self.fallback_channel.id)
        inter = self.interaction(self.admin)
        await self.invoke("milestones_config", inter)
        self.assertIn(
            f"<#{self.fallback_channel.id}> "
            "(study notifications fallback)",
            inter.last_text,
        )

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_config",
            inter,
            announce_channel=self.announce_channel,
            clear_announce_channel=True,
        )
        self.assertIn("Choose either", inter.last_text)

        other_guild = FakeGuild(OTHER_GUILD_ID, "Other")
        other_channel = FakeChannel(OTHER_CHANNEL_ID, other_guild)
        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_config",
            inter,
            announce_channel=other_channel,
        )
        self.assertIn("must belong to this server", inter.last_text)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_config",
            inter,
            announce_channel=self.restricted_channel,
        )
        self.assertIn(
            "View Channel, Send Messages, Embed Links permission",
            inter.last_text,
        )
        self.assertIn(self.restricted_channel.mention, inter.last_text)
        settings = db.get_study_milestone_settings(self.guild.id)
        self.assertIsNone(settings.announce_channel_id)

        db.add_study_milestone(self.guild.id, 5, self.role_5.id)
        db.add_study_milestone(self.guild.id, 10, self.role_10.id)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_config",
            inter,
            announce_channel=self.announce_channel,
            announce_enabled=False,
            stack_roles=False,
        )
        self.assertIn(
            "Study milestone configuration saved.", inter.last_text
        )
        self.assertIn("**Announcements:** Disabled", inter.last_text)
        self.assertIn(
            f"<#{self.announce_channel.id}> (custom)", inter.last_text
        )
        self.assertIn(
            "**Stack roles:** Disabled (keep only highest earned tier)",
            inter.last_text,
        )
        self.assertIn(
            "**Configured milestones:** 2/25", inter.last_text
        )
        settings = db.get_study_milestone_settings(self.guild.id)
        self.assertEqual(
            settings.announce_channel_id, self.announce_channel.id
        )
        self.assertFalse(settings.announce_enabled)
        self.assertFalse(settings.stack_roles)

        inter = self.interaction(self.admin)
        await self.invoke(
            "milestones_config",
            inter,
            clear_announce_channel=True,
            announce_enabled=True,
            stack_roles=True,
        )
        self.assertIn(
            "Study milestone configuration saved.", inter.last_text
        )
        self.assertIn("**Announcements:** Enabled", inter.last_text)
        self.assertIn(
            f"<#{self.fallback_channel.id}> "
            "(study notifications fallback)",
            inter.last_text,
        )
        self.assertIn(
            "**Stack roles:** Enabled (keep lower milestone roles)",
            inter.last_text,
        )
        settings = db.get_study_milestone_settings(self.guild.id)
        self.assertIsNone(settings.announce_channel_id)
        self.assertTrue(settings.announce_enabled)
        self.assertTrue(settings.stack_roles)

        inter = FakeInteraction(None, self.admin)
        await self.invoke(
            "milestones_config", inter, announce_enabled=True
        )
        self.assertIn("only be used inside a server", inter.last_text)
        self.assertTrue(inter.last_ephemeral)


class TestPhase29VoiceHook(_Phase29Base):
    async def test_record_study_session_saves_and_evaluates(self):
        fake_study_cog = SimpleNamespace(
            evaluate_study_milestones=AsyncMock()
        )
        self.bot.cogs["StudyCog"] = fake_study_cog

        await self.voice_cog._record_study_session(self.member, 3600.0)
        fake_study_cog.evaluate_study_milestones.assert_awaited_once_with(
            self.member
        )
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, self.member.id),
            3600.0,
        )

        # Missing StudyCog still saves the session without raising.
        self.bot.cogs.pop("StudyCog")
        await self.voice_cog._record_study_session(self.member, 600.0)
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, self.member.id),
            4200.0,
        )

        # Legacy / DM-style sessions with no guild skip milestone checks.
        self.bot.cogs["StudyCog"] = fake_study_cog
        fake_study_cog.evaluate_study_milestones.reset_mock()
        detached_member = FakeMember(self.member.id, None)
        await self.voice_cog._record_study_session(
            detached_member, 3600.0
        )
        fake_study_cog.evaluate_study_milestones.assert_not_awaited()
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, self.member.id),
            7800.0,
        )

    async def test_record_study_session_logs_evaluation_failure(self):
        failing_cog = SimpleNamespace(
            evaluate_study_milestones=AsyncMock(
                side_effect=RuntimeError("milestone evaluation failed")
            )
        )
        self.bot.cogs["StudyCog"] = failing_cog

        with self.assertLogs("i_GENTIC", level="ERROR") as logs:
            await self.voice_cog._record_study_session(self.member, 1800.0)

        self.assertIn(
            f"Milestone check failed after session save for "
            f"guild={self.guild.id} user={self.member.id}",
            "\n".join(logs.output),
        )
        failing_cog.evaluate_study_milestones.assert_awaited_once_with(
            self.member
        )
        self.assertEqual(
            db.get_guild_user_study_seconds(self.guild.id, self.member.id),
            1800.0,
        )

    async def test_all_three_session_paths_call_record_helper(self):
        after_none = SimpleNamespace(
            channel=None, self_video=False, self_stream=False
        )

        # Presence VC exit path.
        with patch.object(
            voice_module,
            "end_live_session",
            AsyncMock(return_value=(3600.0, "presence")),
        ), patch.object(
            self.voice_cog,
            "_record_study_session",
            AsyncMock(),
        ) as record, patch.object(
            self.voice_cog, "send_member_notice", AsyncMock()
        ):
            await self.voice_cog.handle_presence_exit(
                self.member, after_none, None
            )
            record.assert_awaited_once_with(self.member, 3600.0)

        # Camera session finalization path.
        with patch.object(
            voice_module,
            "end_live_session",
            AsyncMock(return_value=(3600.0, "cam")),
        ), patch.object(
            self.voice_cog,
            "_record_study_session",
            AsyncMock(),
        ) as record, patch.object(
            self.voice_cog, "send_member_notice", AsyncMock()
        ):
            await self.voice_cog.finalize_camera_session(self.member)
            record.assert_awaited_once_with(self.member, 3600.0)

        # Voice-state leave path.
        normal_vc = self.guild.add_channel(
            FakeChannel(450, self.guild)
        )
        before = SimpleNamespace(
            channel=normal_vc, self_video=True, self_stream=False
        )
        after = SimpleNamespace(
            channel=None, self_video=False, self_stream=False
        )
        with patch.object(
            self.voice_cog,
            "sync_vc_notification_state",
            return_value=False,
        ), patch.object(
            voice_module, "is_ignored_only_vc", return_value=False
        ), patch.object(
            voice_module, "is_temp_hub", return_value=False
        ), patch.object(
            voice_module, "is_presence_vc", return_value=False
        ), patch.object(
            self.voice_cog, "manage_voice_warning", AsyncMock()
        ), patch.object(
            voice_module,
            "end_live_session",
            AsyncMock(return_value=(3600.0, "cam")),
        ), patch.object(
            self.voice_cog,
            "_record_study_session",
            AsyncMock(),
        ) as record, patch.object(
            self.voice_cog, "send_member_notice", AsyncMock()
        ):
            await self.voice_cog.on_voice_state_update(
                self.member, before, after
            )
            record.assert_awaited_once_with(self.member, 3600.0)


class TestPhase29RegistryAndHelp(_Phase29Base):
    def test_registry_spec_metadata_and_preset_version(self):
        spec = registry.MODULE_SPECS["study.stats"]
        expected_commands = (
            "/study stats",
            "/study leaderboard",
            "/study milestones list",
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        )
        expected_admin = (
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        )
        self.assertEqual(spec.commands, expected_commands)
        self.assertEqual(spec.admin_commands, expected_admin)
        self.assertEqual(len(spec.commands), 6)
        self.assertEqual(len(spec.admin_commands), 3)
        self.assertEqual(registry.PRESET_VERSION, 1)
        self.assertIn(
            STUDY_MODULE_ID, registry.enabled_modules_for_preset("study")
        )
        self.assertNotIn("/study milestones add", spec.member_commands)
        self.assertNotIn("/study milestones remove", spec.member_commands)
        self.assertNotIn("/study milestones config", spec.member_commands)
        self.assertIn("/study milestones list", spec.member_commands)
        self.assertIn("/study stats", spec.member_commands)
        self.assertIn("/study leaderboard", spec.member_commands)

        self.assertEqual(
            spec.tagline,
            "Verified study statistics and server leaderboards.",
        )
        self.assertEqual(
            spec.description,
            "Verified study statistics and the server leaderboard.",
        )
        expected_descriptions = {
            "/study stats": "View your verified study time and session stats",
            "/study leaderboard": "See this server's study time leaderboard",
            "/study milestones list": "View study milestones",
            "/study milestones add": "Add milestone role",
            "/study milestones remove": "Remove milestone",
            "/study milestones config": "Configure milestones",
        }
        for command in spec.commands:
            description = spec.description_for(command)
            self.assertTrue(description, command)
            self.assertTrue(description.isascii(), command)
            self.assertEqual(
                description, expected_descriptions[command], command
            )

    def test_milestone_group_leaves_have_depth_three_and_descriptions(self):
        leaves = [
            command
            for command in study_milestones_group.walk_commands()
            if isinstance(command, app_commands.Command)
        ]
        self.assertEqual(
            {command.qualified_name for command in leaves},
            {
                "study milestones list",
                "study milestones add",
                "study milestones remove",
                "study milestones config",
            },
        )
        for command in leaves:
            self.assertLessEqual(
                len(command.qualified_name.split()), 3, command.name
            )
            self.assertTrue(command.description, command.name)
            self.assertTrue(command.description.isascii(), command.name)

    def test_help_all_enabled_stays_in_budget_and_hides_admin_leaves(self):
        enabled = frozenset(
            spec.id for spec in registry.implemented_modules()
        )
        admin_embeds = modules_cog._build_help_embeds(
            self.guild, enabled, True
        )
        member_embeds = modules_cog._build_help_embeds(
            self.guild, enabled, False
        )

        self.assertGreaterEqual(len(admin_embeds), 1)
        self.assertGreaterEqual(len(member_embeds), 1)
        self.assertLessEqual(len(admin_embeds), 3)
        self.assertLessEqual(len(member_embeds), 3)
        for embed in admin_embeds + member_embeds:
            self.assertLessEqual(len(embed), 3600)
            self.assertLessEqual(len(embed.description or ""), 4096)

        admin_text = "\n".join(
            embed.description or "" for embed in admin_embeds
        )
        member_text = "\n".join(
            embed.description or "" for embed in member_embeds
        )

        for command in (
            "/study stats",
            "/study leaderboard",
            "/study milestones list",
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        ):
            self.assertIn(f"`{command}`", admin_text)

        self.assertIn("🔒 `/study milestones add`", admin_text)
        self.assertIn("🔒 `/study milestones remove`", admin_text)
        self.assertIn("🔒 `/study milestones config`", admin_text)
        self.assertNotIn("🔒 `/study milestones list`", admin_text)
        self.assertIn("View study milestones", admin_text)

        for command in (
            "/study stats",
            "/study leaderboard",
            "/study milestones list",
        ):
            self.assertIn(f"`{command}`", member_text)
        for command in (
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        ):
            self.assertNotIn(f"`{command}`", member_text)
        self.assertIn("View study milestones", member_text)




