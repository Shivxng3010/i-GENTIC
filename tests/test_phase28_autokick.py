"""Phase 28 offline tests: verification auto-kick timers."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import discord

import config as bot_config
import db
import state
from cogs import verification


class FakePermissions:
    def __init__(
        self,
        *,
        administrator=False,
        manage_guild=False,
        manage_roles=False,
        moderate_members=False,
        kick_members=False,
    ):
        self.administrator = administrator
        self.manage_guild = manage_guild
        self.manage_roles = manage_roles
        self.moderate_members = moderate_members
        self.kick_members = kick_members


class FakeRole:
    def __init__(self, role_id, name="Role", position=1, *, guild_id=100, managed=False):
        self.id = role_id
        self.name = name
        self.position = position
        self.managed = managed
        self.guild = SimpleNamespace(id=guild_id)
        self.mention = f"<@&{role_id}>"

    def is_default(self):
        return self.id == self.guild.id


class FakeChannel:
    def __init__(self, channel_id, guild_id=100):
        self.id = channel_id
        self.guild = SimpleNamespace(id=guild_id)
        self.mention = f"<#{channel_id}>"
        self.sent = []

    async def send(self, content=None, *, embed=None, view=None, allowed_mentions=None):
        self.sent.append(
            {
                "content": content,
                "embed": embed,
                "view": view,
                "allowed_mentions": allowed_mentions,
            }
        )
        return SimpleNamespace(id=999000 + len(self.sent))


class FakeMember:
    def __init__(
        self,
        user_id,
        guild,
        *,
        roles=None,
        bot=False,
        permissions=None,
        dm_error=None,
        kick_error=None,
    ):
        self.id = user_id
        self.guild = guild
        self.roles = list(roles or [])
        self.bot = bot
        self.guild_permissions = permissions or FakePermissions()
        self.mention = f"<@{user_id}>"
        self.dms = []
        self.kicked = []
        self._dm_error = dm_error
        self._kick_error = kick_error

    @property
    def top_role(self):
        if not self.roles:
            return FakeRole(self.guild.id, "@everyone", 0, guild_id=self.guild.id)
        return max(self.roles, key=lambda r: r.position)

    async def send(self, content=None, **kwargs):
        if self._dm_error is not None:
            raise self._dm_error
        self.dms.append(content)

    async def kick(self, *, reason=None):
        if self._kick_error is not None:
            raise self._kick_error
        self.kicked.append(reason)

    async def add_roles(self, *roles, reason=None):
        for role in roles:
            if all(r.id != role.id for r in self.roles):
                self.roles.append(role)

    async def remove_roles(self, *roles, reason=None):
        remove_ids = {r.id for r in roles}
        self.roles = [r for r in self.roles if r.id not in remove_ids]


class FakeGuild:
    def __init__(self, guild_id=100, name="Test Server", owner_id=1):
        self.id = guild_id
        self.name = name
        self.owner_id = owner_id
        self._roles = {}
        self._members = {}
        self._channels = {}
        self.me = None

    def add_role(self, role):
        self._roles[role.id] = role
        return role

    def get_role(self, role_id):
        return self._roles.get(role_id)

    async def fetch_role(self, role_id):
        return self._roles.get(role_id)

    def add_member(self, member):
        self._members[member.id] = member
        return member

    def get_member(self, user_id):
        return self._members.get(user_id)

    async def fetch_member(self, user_id):
        return self._members.get(user_id)

    def add_channel(self, channel):
        self._channels[channel.id] = channel
        return channel

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)


class FakeResponse:
    def __init__(self):
        self._done = False
        self.messages = []

    def is_done(self):
        return self._done

    async def send_message(self, content=None, **kwargs):
        self._done = True
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        self._done = True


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
    def last_text(self):
        if self.followup.messages:
            return self.followup.messages[-1][0]
        if self.response.messages:
            return self.response.messages[-1][0]
        return None


class FakeBot:
    def __init__(self, guilds=None):
        self._guilds = {g.id: g for g in (guilds or [])}

    def get_guild(self, guild_id):
        return self._guilds.get(guild_id)

    def is_ready(self):
        return True


class _Phase28Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = bot_config.DB_PATH
        bot_config.DB_PATH = os.path.join(self._tmpdir.name, "phase28.db")
        state.guild_config_cache.clear()
        state.module_enabled_cache.clear()
        state.module_mode_cache.clear()
        db._init_db_sync()

        self.guild = FakeGuild(guild_id=100, name="Study Hub", owner_id=1)
        self.everyone_role = self.guild.add_role(
            FakeRole(100, "@everyone", 0, guild_id=100)
        )
        self.verified_role = self.guild.add_role(
            FakeRole(200, "Verified", 5, guild_id=100)
        )
        self.unverified_role = self.guild.add_role(
            FakeRole(201, "Unverified", 4, guild_id=100)
        )
        self.exempt_role = self.guild.add_role(
            FakeRole(202, "VIP", 6, guild_id=100)
        )
        self.bot_top_role = self.guild.add_role(
            FakeRole(299, "Bot", 20, guild_id=100)
        )
        self.high_role = self.guild.add_role(
            FakeRole(300, "Higher", 25, guild_id=100)
        )
        self.log_channel = self.guild.add_channel(FakeChannel(400, guild_id=100))
        self.panel_channel = self.guild.add_channel(FakeChannel(401, guild_id=100))

        self.guild.me = FakeMember(
            999,
            self.guild,
            roles=[self.bot_top_role],
            bot=True,
            permissions=FakePermissions(manage_roles=True, kick_members=True),
        )
        self.admin = self.guild.add_member(
            FakeMember(
                10,
                self.guild,
                roles=[self.high_role],
                permissions=FakePermissions(administrator=True, manage_guild=True),
            )
        )
        self.bot = FakeBot([self.guild])
        self.cog = verification.VerificationCog(self.bot)

    def tearDown(self):
        bot_config.DB_PATH = self._orig_db_path
        state.guild_config_cache.clear()
        state.module_enabled_cache.clear()
        state.module_mode_cache.clear()
        self._tmpdir.cleanup()

    def _enable_verification(self, *, enabled=True, autokick_enabled=True, timeout=60, warn=15, dm_on_kick=True, exempt_role_id=None):
        db.set_guild_mode(
            self.guild.id,
            "custom",
            ["core", verification.MODULE_ID],
        )
        db.upsert_verification_config(
            self.guild.id,
            enabled=enabled,
            mode="button",
            verified_role_id=self.verified_role.id,
            unverified_role_id=self.unverified_role.id,
            log_channel_id=self.log_channel.id,
        )
        db.set_verification_panel(self.guild.id, self.panel_channel.id, 777)
        if autokick_enabled is not None:
            db.upsert_verification_autokick_config(
                self.guild.id,
                enabled=autokick_enabled,
                timeout_minutes=timeout,
                warn_before_minutes=warn,
                dm_on_kick=dm_on_kick,
                exempt_role_id=exempt_role_id,
            )


class TestPhase28AutoKickDB(_Phase28Base):
    def test_config_crud_and_validation(self):
        self.assertIsNone(db.get_verification_autokick_config(100))

        cfg = db.upsert_verification_autokick_config(
            100,
            enabled=True,
            timeout_minutes=120,
            warn_before_minutes=30,
            dm_on_kick=False,
            exempt_role_id=202,
        )
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.timeout_minutes, 120)
        self.assertEqual(cfg.warn_before_minutes, 30)
        self.assertFalse(cfg.dm_on_kick)
        self.assertEqual(cfg.exempt_role_id, 202)

        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_config(100, timeout_minutes=4)
        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_config(100, timeout_minutes=10081)
        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_config(
                100, timeout_minutes=60, warn_before_minutes=60
            )
        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_config(
                100, timeout_minutes=60, warn_before_minutes=70
            )

        self.assertTrue(db.delete_verification_autokick_config(100))
        self.assertFalse(db.delete_verification_autokick_config(100))

    def test_timer_queries_dedup_and_rejoin(self):
        timer = db.upsert_verification_autokick_timer(
            100, 50, joined_at=1000.0, warn_at=1300.0, kick_at=1600.0
        )
        self.assertEqual(timer.warned_at, None)
        self.assertEqual(db.count_verification_autokick_timers(100), 1)

        # Before warn_at: nothing due
        self.assertEqual(db.list_due_verification_autokick_warnings(1299.0), [])
        # Between warn_at and kick_at: warning due
        due_warn = db.list_due_verification_autokick_warnings(1300.0)
        self.assertEqual([t.user_id for t in due_warn], [50])
        # Overdue kick_at: warning skipped, kick due
        self.assertEqual(db.list_due_verification_autokick_warnings(1600.0), [])
        due_kick = db.list_due_verification_autokick_kicks(1600.0)
        self.assertEqual([t.user_id for t in due_kick], [50])

        # Atomic mark warned
        self.assertTrue(db.mark_verification_autokick_warned(100, 50, 1305.0))
        self.assertFalse(db.mark_verification_autokick_warned(100, 50, 1310.0))
        self.assertEqual(db.list_due_verification_autokick_warnings(1350.0), [])

        # Rejoin resets warned_at
        rejoined = db.upsert_verification_autokick_timer(
            100, 50, joined_at=2000.0, warn_at=2300.0, kick_at=2600.0
        )
        self.assertIsNone(rejoined.warned_at)

        # Invalid timestamps rejected
        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_timer(
                100, 51, joined_at=1000.0, kick_at=1000.0
            )
        with self.assertRaises(ValueError):
            db.upsert_verification_autokick_timer(
                100, 51, joined_at=1000.0, warn_at=1600.0, kick_at=1600.0
            )

        self.assertEqual(db.clear_guild_verification_autokick_timers(100), 1)
        self.assertEqual(db.count_verification_autokick_timers(100), 0)


class TestPhase28AutoKickCommand(_Phase28Base):
    async def test_autokick_command_guards_and_config_flow(self):
        db.set_guild_mode(self.guild.id, "custom", ["core", verification.MODULE_ID])

        # Non-admin rejected
        regular = FakeMember(20, self.guild, permissions=FakePermissions())
        inter = FakeInteraction(self.guild, regular)
        await self.cog.autokick.callback(self.cog, inter, enabled=True)
        self.assertIn("Manage Server", inter.last_text)

        # No overrides shows default summary
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(self.cog, inter)
        self.assertIn("Disabled (not configured yet)", inter.last_text)

        # Enabling without /verify config rejected
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(self.cog, inter, enabled=True)
        self.assertIn("/verify config", inter.last_text)

        # Configure verification, then test missing Kick Members
        db.upsert_verification_config(
            self.guild.id,
            enabled=True,
            mode="button",
            verified_role_id=self.verified_role.id,
        )
        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=True, kick_members=False
        )
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(self.cog, inter, enabled=True)
        self.assertIn("Kick Members", inter.last_text)

        # Restore Kick Members; @everyone exempt_role rejected
        self.guild.me.guild_permissions = FakePermissions(
            manage_roles=True, kick_members=True
        )
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(
            self.cog, inter, enabled=True, exempt_role=self.everyone_role
        )
        self.assertIn("@everyone", inter.last_text)

        # Enable cleanly with exempt role
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(
            self.cog,
            inter,
            enabled=True,
            timeout_minutes=60,
            warn_before_minutes=15,
            dm_on_kick=True,
            exempt_role=self.exempt_role,
        )
        self.assertIn("Verification auto-kick configuration saved.", inter.last_text)
        self.assertIn("newly joining unverified members", inter.last_text)

        # Clear exempt role
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(self.cog, inter, clear_exempt_role=True)
        cfg = db.get_verification_autokick_config(self.guild.id)
        self.assertIsNone(cfg.exempt_role_id)

        # Disabling clears pending timers
        db.upsert_verification_autokick_timer(
            self.guild.id, 55, joined_at=100.0, kick_at=400.0
        )
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.autokick.callback(self.cog, inter, enabled=False)
        self.assertIn("Cleared 1 pending auto-kick timer(s).", inter.last_text)
        self.assertEqual(db.count_verification_autokick_timers(self.guild.id), 0)


class TestPhase28AutoKickLifecycle(_Phase28Base):
    async def test_join_schedules_and_exemptions_skip(self):
        self._enable_verification(timeout=60, warn=15, exempt_role_id=self.exempt_role.id)

        newcomer = self.guild.add_member(FakeMember(50, self.guild))
        bot_member = self.guild.add_member(FakeMember(51, self.guild, bot=True))
        vip = self.guild.add_member(
            FakeMember(52, self.guild, roles=[self.exempt_role])
        )
        already_verified = self.guild.add_member(
            FakeMember(53, self.guild, roles=[self.verified_role])
        )

        with patch.object(self.cog, "_autokick_now", return_value=1000.0):
            await self.cog.on_member_join(newcomer)
            await self.cog.on_member_join(bot_member)
            await self.cog.on_member_join(vip)
            await self.cog.on_member_join(already_verified)

        timer = db.get_verification_autokick_timer(self.guild.id, newcomer.id)
        self.assertIsNotNone(timer)
        self.assertEqual(timer.joined_at, 1000.0)
        self.assertEqual(timer.warn_at, 1000.0 + 45 * 60)
        self.assertEqual(timer.kick_at, 1000.0 + 60 * 60)

        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, bot_member.id))
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, vip.id))
        self.assertIsNone(
            db.get_verification_autokick_timer(self.guild.id, already_verified.id)
        )

    async def test_cancel_on_update_leave_verify_approve_and_not_rescheduled_on_unverify(self):
        self._enable_verification(timeout=60, warn=15, exempt_role_id=self.exempt_role.id)

        # 1. Cancel on member_update gaining exempt role
        m1 = self.guild.add_member(FakeMember(60, self.guild))
        db.upsert_verification_autokick_timer(
            self.guild.id, m1.id, joined_at=1000.0, kick_at=4600.0
        )
        m1_after = FakeMember(60, self.guild, roles=[self.exempt_role])
        await self.cog.on_member_update(m1, m1_after)
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, m1.id))

        # 2. Cancel on member leave
        m2 = self.guild.add_member(FakeMember(61, self.guild))
        db.upsert_verification_autokick_timer(
            self.guild.id, m2.id, joined_at=1000.0, kick_at=4600.0
        )
        await self.cog.on_member_remove(m2)
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, m2.id))

        # 3. Cancel on button verify pass
        m3 = self.guild.add_member(
            FakeMember(62, self.guild, roles=[self.unverified_role])
        )
        db.upsert_verification_autokick_timer(
            self.guild.id, m3.id, joined_at=1000.0, kick_at=4600.0
        )
        inter = FakeInteraction(self.guild, m3, self.panel_channel)
        await self.cog.handle_verify_click(inter)
        self.assertEqual(inter.last_text, "You are now verified.")
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, m3.id))

        # 4. Cancel on /verify approve
        m4 = self.guild.add_member(
            FakeMember(63, self.guild, roles=[self.unverified_role])
        )
        db.upsert_verification_autokick_timer(
            self.guild.id, m4.id, joined_at=1000.0, kick_at=4600.0
        )
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.approve.callback(self.cog, inter, m4)
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, m4.id))

        # 5. /verify unverify does NOT schedule an auto-kick timer
        inter = FakeInteraction(self.guild, self.admin)
        await self.cog.unverify.callback(self.cog, inter, m4)
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, m4.id))


class TestPhase28AutoKickSweep(_Phase28Base):
    async def test_warning_dedup_then_kick_with_dm_and_modlog(self):
        self._enable_verification(timeout=60, warn=15, dm_on_kick=True)
        member = self.guild.add_member(FakeMember(70, self.guild))

        db.upsert_verification_autokick_timer(
            self.guild.id,
            member.id,
            joined_at=1000.0,
            warn_at=3700.0,
            kick_at=4600.0,
        )

        # Sweep at warn_at -> 1 warning DM, no kick
        stats = await self.cog.run_autokick_sweep_once(now=3700.0)
        self.assertEqual(stats["warned"], 1)
        self.assertEqual(stats["kicked"], 0)
        self.assertEqual(len(member.dms), 1)
        self.assertIn("Reminder from", member.dms[0])

        # Second sweep before kick_at -> no duplicate warning DM
        stats = await self.cog.run_autokick_sweep_once(now=3800.0)
        self.assertEqual(stats["warned"], 0)
        self.assertEqual(len(member.dms), 1)

        # Sweep at kick_at -> kick DM + kick + mod log + timer deleted
        stats = await self.cog.run_autokick_sweep_once(now=4600.0)
        self.assertEqual(stats["kicked"], 1)
        self.assertEqual(len(member.dms), 2)
        self.assertIn("You have been removed from", member.dms[1])
        self.assertEqual(member.kicked, [verification.AUTOKICK_AUDIT_REASON])
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, member.id))
        self.assertEqual(len(self.log_channel.sent), 1)
        self.assertEqual(
            self.log_channel.sent[0]["embed"].title, "Verification auto-kick"
        )

    async def test_overdue_kick_skips_warning_and_dm_failure_still_kicks(self):
        self._enable_verification(timeout=60, warn=15, dm_on_kick=True)
        member = self.guild.add_member(
            FakeMember(71, self.guild, dm_error=RuntimeError("DMs closed"))
        )
        db.upsert_verification_autokick_timer(
            self.guild.id,
            member.id,
            joined_at=1000.0,
            warn_at=3700.0,
            kick_at=4600.0,
        )

        # Jump straight past kick_at (e.g. bot restart downtime)
        stats = await self.cog.run_autokick_sweep_once(now=5000.0)
        self.assertEqual(stats["warned"], 0)
        self.assertEqual(stats["kicked"], 1)
        self.assertEqual(member.kicked, [verification.AUTOKICK_AUDIT_REASON])

    async def test_hierarchy_block_clears_timer_and_logs_skip(self):
        self._enable_verification(timeout=60, warn=0, dm_on_kick=False)
        higher = self.guild.add_member(
            FakeMember(72, self.guild, roles=[self.high_role])
        )
        db.upsert_verification_autokick_timer(
            self.guild.id, higher.id, joined_at=1000.0, kick_at=4600.0
        )

        stats = await self.cog.run_autokick_sweep_once(now=4600.0)
        self.assertEqual(stats["kicked"], 0)
        self.assertEqual(stats["failed"], 1)
        self.assertEqual(higher.kicked, [])
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, higher.id))
        self.assertEqual(
            self.log_channel.sent[0]["embed"].title,
            "Verification auto-kick skipped",
        )

    async def test_exempt_or_verified_at_kick_time_is_skipped(self):
        self._enable_verification(timeout=60, warn=0, dm_on_kick=False)
        member = self.guild.add_member(
            FakeMember(73, self.guild, roles=[self.verified_role])
        )
        db.upsert_verification_autokick_timer(
            self.guild.id, member.id, joined_at=1000.0, kick_at=4600.0
        )

        stats = await self.cog.run_autokick_sweep_once(now=4600.0)
        self.assertEqual(stats["kicked"], 0)
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(member.kicked, [])
        self.assertIsNone(db.get_verification_autokick_timer(self.guild.id, member.id))

    async def test_batch_cap_respected_per_tick(self):
        self._enable_verification(timeout=60, warn=0, dm_on_kick=False)
        for uid in range(100, 105):
            self.guild.add_member(FakeMember(uid, self.guild))
            db.upsert_verification_autokick_timer(
                self.guild.id, uid, joined_at=1000.0, kick_at=4600.0
            )

        with patch.object(verification, "AUTOKICK_BATCH_LIMIT", 2):
            stats1 = await self.cog.run_autokick_sweep_once(now=4600.0)
            self.assertEqual(stats1["kicked"], 2)
            self.assertEqual(db.count_verification_autokick_timers(self.guild.id), 3)

            stats2 = await self.cog.run_autokick_sweep_once(now=4600.0)
            self.assertEqual(stats2["kicked"], 2)
            self.assertEqual(db.count_verification_autokick_timers(self.guild.id), 1)


if __name__ == "__main__":
    unittest.main()