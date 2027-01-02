"""Phase 30 offline tests: basis-selectable, timeline study milestones."""

import asyncio
import datetime
import os
import sqlite3
import sys
import time as time_module
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)
ROOT = os.path.dirname(TESTS_DIR)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import test_phase29_study_milestones as p29  # noqa: E402

import config as bot_config  # noqa: E402
import db  # noqa: E402
import interaction_checks  # noqa: E402
import state  # noqa: E402
from cogs import onboarding as onboarding_module  # noqa: E402
from cogs import study as study_module  # noqa: E402
from command_groups import study_milestones_group  # noqa: E402

FakeRole = p29.FakeRole
FakeMember = p29.FakeMember
FakeInteraction = p29.FakeInteraction
FakeBot = p29.FakeBot
GUILD_ID = p29.GUILD_ID
OTHER_GUILD_ID = p29.OTHER_GUILD_ID
MEMBER_ID = p29.MEMBER_ID
MEMBER_B_ID = p29.MEMBER_B_ID
ROLE_5_ID = p29.ROLE_5_ID
ROLE_10_ID = p29.ROLE_10_ID

DAY = 86400.0


class FakeTree:
    def __init__(self, base_check=None):
        self.interaction_check = base_check


class _Phase30Base(p29._Phase29Base):
    def setUp(self):
        super().setUp()
        self.created_cogs = []

    async def asyncTearDown(self):
        for cog in reversed(self.created_cogs):
            try:
                await cog.cog_unload()
            except Exception:
                pass
        await super().asyncTearDown()

    def make_study_cog(self, *, with_tree=None):
        if with_tree is not None:
            self.bot.tree = with_tree
        with patch.object(study_module, "bind_group_commands"):
            cog = study_module.StudyCog(self.bot)
        self.created_cogs.append(cog)
        return cog

    def seed_at_offset(
        self,
        days=0,
        seconds=3600,
        user_id=MEMBER_ID,
        guild_id=GUILD_ID,
    ):
        session_date = (
            datetime.datetime.now(bot_config.IST).date()
            - datetime.timedelta(days=days)
        ).isoformat()
        conn = db.db_connect()
        try:
            conn.execute(
                "INSERT INTO study_sessions "
                "(user_id, duration, session_date, guild_id) "
                "VALUES (?, ?, ?, ?)",
                (user_id, seconds, session_date, guild_id),
            )
            conn.commit()
        finally:
            conn.close()

    def clear_sessions(self, user_id=MEMBER_ID):
        conn = db.db_connect()
        try:
            conn.execute(
                "DELETE FROM study_sessions WHERE user_id = ?", (user_id,)
            )
            conn.commit()
        finally:
            conn.close()

    def role_ids(self, member=None):
        member = member or self.member
        return {role.id for role in member.roles}

    def add(self, hours, role, basis):
        return db.add_study_milestone(
            self.guild.id, hours, role.id, basis
        )

    def states(self, user_id=MEMBER_ID, basis=None):
        return db.list_study_milestone_role_states(
            self.guild.id, user_id, basis
        )

    def cycles_by_basis(self, user_id=MEMBER_ID):
        return {
            cycle.basis: cycle
            for cycle in db.list_study_milestone_cycles(
                self.guild.id, user_id
            )
        }

    async def invoke(self, command_name, interaction, *args, **kwargs):
        command = getattr(self.study_cog, command_name)
        await command.callback(self.study_cog, interaction, *args, **kwargs)
        return interaction


class TestPhase30BasisDatabase(_Phase30Base):
    def test_basis_defaults_validation_and_duplicate_conflict(self):
        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            "added",
        )
        milestones = db.list_study_milestones(self.guild.id)
        self.assertEqual(len(milestones), 1)
        self.assertEqual(milestones[0].basis, "server")

        for bad_basis in (
            None,
            "",
            "Today",
            "past_7_days ",
            "weekly",
            1,
            True,
            ["today"],
        ):
            with self.assertRaises(ValueError, msg=repr(bad_basis)):
                db.add_study_milestone(
                    self.guild.id, 6, self.role_10.id, bad_basis
                )

        with self.assertRaises(ValueError) as ctx:
            db.add_study_milestone(
                self.guild.id, 5, self.role_5.id, "today"
            )
        self.assertIn("server", str(ctx.exception))
        self.assertIn("Remove it first", str(ctx.exception))

        self.assertEqual(
            db.add_study_milestone(
                self.guild.id, 5, self.role_5.id, "server"
            ),
            "exists",
        )
        # A different role may reuse the same hours and basis.
        self.assertEqual(
            self.add(5, self.role_10, "past_7_days"), "added"
        )

    def test_basis_seconds_match_stats_columns_and_server_scope(self):
        self.seed_at_offset(0, 3600, MEMBER_ID, self.guild.id)
        self.seed_at_offset(1, 7200, MEMBER_ID, OTHER_GUILD_ID)
        self.seed_at_offset(10, 10800, MEMBER_ID, OTHER_GUILD_ID)
        self.seed_at_offset(40, 14400, MEMBER_ID, OTHER_GUILD_ID)
        self.seed_at_offset(0, 1800, MEMBER_ID, None)

        today_s, week_s, month_s, total_s = db._get_user_stats_sync(
            MEMBER_ID
        )
        self.assertEqual(today_s, 5400.0)
        self.assertEqual(week_s, 12600.0)
        self.assertEqual(month_s, 23400.0)
        self.assertEqual(total_s, 37800.0)

        expected = {
            "today": today_s,
            "past_7_days": week_s,
            "past_30_days": month_s,
            "total_lifetime": total_s,
            "server": 5400.0,
        }
        for basis, seconds in expected.items():
            self.assertEqual(
                db.get_study_milestone_basis_seconds(
                    self.guild.id, MEMBER_ID, basis
                ),
                float(seconds),
                basis,
            )

        self.assertEqual(
            db.get_guild_user_study_seconds(
                OTHER_GUILD_ID, MEMBER_ID
            ),
            34200.0,
        )
        with self.assertRaises(ValueError):
            db.get_study_milestone_basis_seconds(
                self.guild.id, MEMBER_ID, "bogus"
            )

    def test_legacy_milestone_table_migration_defaults_to_server(self):
        legacy_path = os.path.join(self._tmpdir.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute(
                """
                CREATE TABLE guild_study_milestones (
                    guild_id INTEGER NOT NULL,
                    hours INTEGER NOT NULL CHECK (hours BETWEEN 1 AND 10000),
                    role_id INTEGER NOT NULL CHECK (role_id > 0),
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, hours, role_id)
                )
                """
            )
            conn.execute(
                "INSERT INTO guild_study_milestones "
                "(guild_id, hours, role_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (self.guild.id, 5, self.role_5.id, "legacy"),
            )
            conn.commit()
        finally:
            conn.close()

        current_path = bot_config.DB_PATH
        bot_config.DB_PATH = legacy_path
        try:
            db._init_db_sync()
            migrated = db.list_study_milestones(self.guild.id)
            self.assertEqual(len(migrated), 1)
            self.assertEqual(migrated[0].basis, "server")
            self.assertEqual(migrated[0].created_at, "legacy")

            conn = db.db_connect()
            try:
                columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(guild_study_milestones)"
                    ).fetchall()
                }
                self.assertIn("basis", columns)
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("guild_study_milestone_cycles", tables)
                self.assertIn(
                    "guild_study_milestone_role_state", tables
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO guild_study_milestones "
                        "(guild_id, hours, role_id, basis, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            self.guild.id,
                            6,
                            self.role_10.id,
                            "invalid",
                            "now",
                        ),
                    )
                conn.rollback()
            finally:
                conn.close()
            self.assertEqual(
                db.get_study_milestone_basis_seconds(
                    self.guild.id, MEMBER_ID, "server"
                ),
                0.0,
            )
        finally:
            bot_config.DB_PATH = current_path

    def test_cycle_and_role_state_crud(self):
        tz = bot_config.IST
        now = datetime.datetime(
            2027, 1, 2, 23, 30, tzinfo=tz
        ).timestamp()
        tomorrow = datetime.datetime(
            2027, 1, 3, 0, 0, tzinfo=tz
        ).timestamp()

        today_cycle = db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "today", now
        )
        self.assertEqual(today_cycle.assigned_at, now)
        self.assertEqual(today_cycle.next_change_at, tomorrow)
        week_cycle = db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "past_7_days", now
        )
        self.assertEqual(week_cycle.next_change_at, now + 7 * DAY)
        month_cycle = db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "past_30_days", now
        )
        self.assertEqual(month_cycle.next_change_at, now + 30 * DAY)

        loaded = db.get_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "past_7_days"
        )
        self.assertEqual(loaded, week_cycle)
        self.assertIsNone(
            db.get_study_milestone_cycle(
                self.guild.id, MEMBER_B_ID, "past_7_days"
            )
        )
        with self.assertRaises(ValueError):
            db.upsert_study_milestone_cycle(
                self.guild.id, MEMBER_ID, "total_lifetime", now
            )
        with self.assertRaises(ValueError):
            db.upsert_study_milestone_role_state(
                self.guild.id,
                MEMBER_ID,
                3,
                self.role_3.id,
                "server",
            )

        db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_B_ID, "today", now
        )
        self.assertEqual(
            len(db.list_study_milestone_cycles(self.guild.id, MEMBER_ID)),
            3,
        )
        due = db.list_due_study_milestone_cycles(tomorrow, limit=1)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0].user_id, MEMBER_ID)
        all_due = db.list_due_study_milestone_cycles(tomorrow, limit=None)
        self.assertEqual(len(all_due), 2)
        self.assertTrue(
            all(c.next_change_at <= tomorrow for c in all_due)
        )
        self.assertEqual(
            len(
                db.list_due_study_milestone_cycles(
                    tomorrow + 31 * DAY, limit=None
                )
            ),
            4,
        )

        state_a = db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_ID, 3, self.role_3.id, "past_7_days"
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_ID, 5, self.role_5.id, "past_30_days"
        )
        self.assertEqual(
            db.list_study_milestone_role_states(
                self.guild.id, MEMBER_ID
            ),
            [
                db.StudyMilestoneRoleState(
                    self.guild.id,
                    MEMBER_ID,
                    5,
                    self.role_5.id,
                    "past_30_days",
                ),
                state_a,
            ],
        )
        self.assertEqual(
            db.list_study_milestone_role_states(
                self.guild.id, MEMBER_ID, "past_7_days"
            ),
            [state_a],
        )
        self.assertFalse(
            db.delete_study_milestone_cycle_if_empty(
                self.guild.id, MEMBER_ID, "past_7_days"
            )
        )
        self.assertEqual(
            db.delete_study_milestone_role_state(
                self.guild.id, MEMBER_ID, 3, self.role_3.id
            ),
            1,
        )
        self.assertTrue(
            db.delete_study_milestone_cycle_if_empty(
                self.guild.id, MEMBER_ID, "past_7_days"
            )
        )
        self.assertIsNone(
            db.get_study_milestone_cycle(
                self.guild.id, MEMBER_ID, "past_7_days"
            )
        )
        self.assertEqual(
            db.delete_study_milestone_cycle(
                self.guild.id, MEMBER_ID, "today"
            ),
            1,
        )
        self.assertEqual(
            db.delete_study_milestone_cycle(
                self.guild.id, MEMBER_ID, "today"
            ),
            0,
        )

        db.delete_study_milestone_member_state(self.guild.id, MEMBER_ID)
        self.assertEqual(self.states(), [])
        self.assertEqual(self.cycles_by_basis(), {})
        self.assertEqual(
            len(db.list_study_milestone_cycles(self.guild.id, MEMBER_B_ID)),
            1,
        )

    def test_remove_milestone_cleans_states_and_only_orphan_cycles(self):
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_7_days")
        self.add(5, self.role_10, "past_30_days")
        now = 1000.0
        db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "past_7_days", now
        )
        db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "past_30_days", now
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_ID, 3, self.role_3.id, "past_7_days"
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_ID, 5, self.role_5.id, "past_7_days"
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_ID, 5, self.role_10.id, "past_30_days"
        )
        db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_B_ID, "past_7_days", now
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, MEMBER_B_ID, 5, self.role_5.id, "past_7_days"
        )

        self.assertEqual(
            db.remove_study_milestone(
                self.guild.id, 5, self.role_5.id
            ),
            1,
        )
        self.assertEqual(
            [(s.hours, s.role_id) for s in self.states(MEMBER_ID)],
            [(5, self.role_10.id), (3, self.role_3.id)],
        )
        self.assertIn("past_7_days", self.cycles_by_basis(MEMBER_ID))
        self.assertEqual(self.states(MEMBER_B_ID), [])
        self.assertNotIn("past_7_days", self.cycles_by_basis(MEMBER_B_ID))
        self.assertIn("past_30_days", self.cycles_by_basis(MEMBER_ID))

        self.assertEqual(
            db.remove_study_milestone(self.guild.id, 3), 1
        )
        self.assertNotIn("past_7_days", self.cycles_by_basis(MEMBER_ID))
        self.assertEqual(
            [(s.hours, s.role_id) for s in self.states(MEMBER_ID)],
            [(5, self.role_10.id)],
        )
        self.assertIn("past_30_days", self.cycles_by_basis(MEMBER_ID))


class TestPhase30ImmediateGrantsAndTimelines(_Phase30Base):
    async def test_all_five_bases_grant_immediately_and_announce_labels(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        self.seed_at_offset(0, 3600)
        self.seed_at_offset(1, 7200)
        self.seed_at_offset(10, 10800)
        self.seed_at_offset(40, 14400)
        self.add(1, self.role_1, "today")
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_30_days")
        self.add(10, self.role_10, "total_lifetime")
        self.add(10, self.role_15, "server")

        now = 2_000_000_000.0
        result = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )

        expected_ids = {
            self.role_1.id,
            self.role_3.id,
            self.role_5.id,
            self.role_10.id,
            self.role_15.id,
        }
        self.assertEqual(self.role_ids(), expected_ids)
        self.assertEqual(
            {m.role_id for m in result["awarded"]}, expected_ids
        )
        self.assertTrue(result["announced"])
        self.assertEqual(result["removed"], [])
        self.assertEqual(
            {(s.basis, s.hours, s.role_id) for s in self.states()},
            {
                ("today", 1, self.role_1.id),
                ("past_7_days", 3, self.role_3.id),
                ("past_30_days", 5, self.role_5.id),
            },
        )
        cycles = self.cycles_by_basis()
        self.assertEqual(
            set(cycles), {"today", "past_7_days", "past_30_days"}
        )
        self.assertEqual(cycles["past_7_days"].assigned_at, now)
        self.assertEqual(
            cycles["past_7_days"].next_change_at, now + 7 * DAY
        )
        self.assertEqual(cycles["past_30_days"].assigned_at, now)
        self.assertEqual(
            cycles["past_30_days"].next_change_at, now + 30 * DAY
        )
        self.assertEqual(
            cycles["today"].next_change_at,
            db._next_study_milestone_boundary("today", now),
        )
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            5,
        )

        self.assertEqual(len(self.announce_channel.sent), 1)
        embed = self.announce_channel.sent[0]["kwargs"]["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(
            fields,
            {
                "Study Time (Today)": "`1 hours 0 minutes`",
                "Study Time (Past 7 Days)": "`3 hours 0 minutes`",
                "Study Time (Past 30 Days)": "`6 hours 0 minutes`",
                "Study Time (Total Lifetime)": "`10 hours 0 minutes`",
                "Server Study Time": "`10 hours 0 minutes`",
            },
        )

        add_count = len(self.member.add_calls)
        repeat = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now + 60
        )
        self.assertEqual(
            repeat, {"awarded": [], "removed": [], "announced": False}
        )
        self.assertEqual(len(self.member.add_calls), add_count)
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            self.cycles_by_basis()["past_7_days"].next_change_at,
            now + 7 * DAY,
        )
        self.assertEqual(
            self.cycles_by_basis()["past_30_days"].next_change_at,
            now + 30 * DAY,
        )

    async def test_past7_and_past30_cycles_per_member_and_boundaries(self):
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_30_days")
        for user_id in (MEMBER_ID, MEMBER_B_ID):
            self.seed_at_offset(1, 3 * 3600, user_id)
            self.seed_at_offset(10, 2 * 3600, user_id)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        second = await study_module.check_study_milestones(
            self.bot, self.member_b, now_ts=now + 3600
        )
        self.assertEqual(
            {m.role_id for m in first["awarded"]},
            {self.role_3.id, self.role_5.id},
        )
        self.assertEqual(
            {m.role_id for m in second["awarded"]},
            {self.role_3.id, self.role_5.id},
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_7_days"].next_change_at,
            now + 7 * DAY,
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_B_ID)["past_7_days"].next_change_at,
            now + 3600 + 7 * DAY,
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_30_days"].next_change_at,
            now + 30 * DAY,
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_B_ID)["past_30_days"].next_change_at,
            now + 3600 + 30 * DAY,
        )

        self.clear_sessions(MEMBER_ID)
        self.clear_sessions(MEMBER_B_ID)
        before = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now + 7 * DAY - 1
        )
        self.assertEqual(before["removed"], [])
        self.assertEqual(
            self.role_ids(), {self.role_3.id, self.role_5.id}
        )
        early_due = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 7 * DAY - 1
        )
        self.assertEqual(early_due["cycles"], 0)
        self.assertEqual(
            self.role_ids(), {self.role_3.id, self.role_5.id}
        )

        due_a = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 7 * DAY
        )
        self.assertEqual(due_a["cycles"], 1)
        self.assertEqual(due_a["processed"], 1)
        self.assertEqual(due_a["removed"], 1)
        self.assertEqual(self.role_ids(), {self.role_5.id})
        self.assertEqual(
            [(s.basis, s.hours) for s in self.states(MEMBER_ID)],
            [("past_30_days", 5)],
        )
        self.assertEqual(
            set(self.cycles_by_basis(MEMBER_ID)), {"past_30_days"}
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_30_days"].next_change_at,
            now + 30 * DAY,
        )
        self.assertEqual(
            self.role_ids(self.member_b),
            {self.role_3.id, self.role_5.id},
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_B_ID)["past_7_days"].next_change_at,
            now + 3600 + 7 * DAY,
        )

        due_b = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 3600 + 7 * DAY
        )
        self.assertEqual(due_b["cycles"], 1)
        self.assertEqual(due_b["removed"], 1)
        self.assertEqual(self.role_ids(self.member_b), {self.role_5.id})
        self.assertEqual(
            self.cycles_by_basis(MEMBER_B_ID)["past_30_days"].next_change_at,
            now + 3600 + 30 * DAY,
        )

        due_a_month = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 30 * DAY
        )
        self.assertEqual(due_a_month["cycles"], 1)
        self.assertEqual(due_a_month["removed"], 1)
        self.assertEqual(self.role_ids(), set())
        self.assertEqual(self.states(MEMBER_ID), [])
        self.assertEqual(self.cycles_by_basis(MEMBER_ID), {})
        self.assertEqual(self.role_ids(self.member_b), {self.role_5.id})
        self.assertEqual(
            self.cycles_by_basis(MEMBER_B_ID)["past_30_days"].next_change_at,
            now + 3600 + 30 * DAY,
        )

        due_b_month = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 3600 + 30 * DAY
        )
        self.assertEqual(due_b_month["cycles"], 1)
        self.assertEqual(self.role_ids(self.member_b), set())
        self.assertEqual(self.cycles_by_basis(MEMBER_B_ID), {})

    async def test_today_uses_ist_midnight_and_recalculates_at_boundary(self):
        self.add(1, self.role_1, "today")
        self.seed_at_offset(0, 3600)

        now = time_module.time()
        cycle = db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "today", now
        )
        boundary = cycle.next_change_at
        self.assertEqual(
            boundary, db._next_study_milestone_boundary("today", now)
        )
        boundary_dt = datetime.datetime.fromtimestamp(
            boundary, tz=bot_config.IST
        )
        self.assertEqual(boundary_dt.hour, 0)
        self.assertEqual(boundary_dt.minute, 0)
        self.assertEqual(boundary_dt.second, 0)
        self.assertEqual(boundary_dt.microsecond, 0)

        # Use a clean cycle so this test isolates the Today basis.
        db.delete_study_milestone_cycle(
            self.guild.id, MEMBER_ID, "today"
        )
        result = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            [m.role_id for m in result["awarded"]], [self.role_1.id]
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["today"].next_change_at,
            boundary,
        )

        self.clear_sessions(MEMBER_ID)
        before = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=boundary - 1
        )
        self.assertEqual(before["removed"], [])
        self.assertEqual(self.role_ids(), {self.role_1.id})
        early = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary - 1
        )
        self.assertEqual(early["cycles"], 0)
        self.assertEqual(self.role_ids(), {self.role_1.id})

        with patch.object(
            db,
            "_get_user_stats_sync",
            return_value=(0.0, 0.0, 0.0, 0.0),
        ):
            summary = await study_module.reconcile_due_study_milestones(
                self.bot, now_ts=boundary
            )
        self.assertEqual(summary["cycles"], 1)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(self.role_ids(), set())
        self.assertEqual(self.states(), [])
        self.assertEqual(self.cycles_by_basis(), {})

    async def test_shared_basis_cycle_reanchors_on_midcycle_grant(self):
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_7_days")
        self.add(3, self.role_1, "past_30_days")
        self.seed_at_offset(1, 3 * 3600)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            {m.role_id for m in first["awarded"]},
            {self.role_3.id, self.role_1.id},
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_7_days"].next_change_at,
            now + 7 * DAY,
        )
        month_due = self.cycles_by_basis(MEMBER_ID)[
            "past_30_days"
        ].next_change_at
        self.assertEqual(month_due, now + 30 * DAY)

        self.seed_at_offset(1, 2 * 3600)
        upgrade_time = now + 2 * DAY
        upgraded = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=upgrade_time
        )
        self.assertEqual(
            [m.role_id for m in upgraded["awarded"]], [self.role_5.id]
        )
        self.assertEqual(
            self.role_ids(),
            {self.role_1.id, self.role_3.id, self.role_5.id},
        )
        self.assertEqual(
            {(s.basis, s.hours) for s in self.states(MEMBER_ID)},
            {
                ("past_7_days", 3),
                ("past_7_days", 5),
                ("past_30_days", 3),
            },
        )
        cycles = self.cycles_by_basis(MEMBER_ID)
        self.assertEqual(
            cycles["past_7_days"].assigned_at, upgrade_time
        )
        self.assertEqual(
            cycles["past_7_days"].next_change_at,
            upgrade_time + 7 * DAY,
        )
        self.assertEqual(
            cycles["past_30_days"].assigned_at, now
        )
        self.assertEqual(
            cycles["past_30_days"].next_change_at, month_due
        )

    async def test_rolled_periodic_role_can_be_regranted_later(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        self.add(3, self.role_3, "past_7_days")
        self.seed_at_offset(1, 3 * 3600)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertTrue(first["announced"])
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )

        self.clear_sessions(MEMBER_ID)
        rolled = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 7 * DAY
        )
        self.assertEqual(rolled["removed"], 1)
        self.assertEqual(self.role_ids(), set())
        self.assertEqual(self.states(), [])
        self.assertEqual(self.cycles_by_basis(), {})
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )

        self.seed_at_offset(1, 3 * 3600)
        later = now + 8 * DAY
        regranted = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=later
        )
        self.assertEqual(
            [m.role_id for m in regranted["awarded"]], [self.role_3.id]
        )
        self.assertFalse(regranted["announced"])
        self.assertEqual(self.role_ids(), {self.role_3.id})
        self.assertEqual(
            [(s.basis, s.hours) for s in self.states()],
            [("past_7_days", 3)],
        )
        cycle = self.cycles_by_basis(MEMBER_ID)["past_7_days"]
        self.assertEqual(cycle.assigned_at, later)
        self.assertEqual(cycle.next_change_at, later + 7 * DAY)
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            1,
        )
        self.assertEqual(len(self.announce_channel.sent), 1)

    async def test_cumulative_bases_never_auto_remove(self):
        self.add(3, self.role_10, "total_lifetime")
        self.add(3, self.role_15, "server")
        self.add(3, self.role_3, "past_7_days")
        self.seed_at_offset(1, 3 * 3600)

        now = 2_000_000_000.0
        result = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            {m.role_id for m in result["awarded"]},
            {self.role_10.id, self.role_15.id, self.role_3.id},
        )
        self.assertEqual(set(self.cycles_by_basis()), {"past_7_days"})

        self.clear_sessions(MEMBER_ID)
        for offset in (1, 2, 3):
            unchanged = await study_module.check_study_milestones(
                self.bot, self.member, now_ts=now + offset * DAY
            )
            self.assertEqual(unchanged["removed"], [])
        self.assertEqual(
            self.role_ids(),
            {self.role_10.id, self.role_15.id, self.role_3.id},
        )

        boundary = now + 7 * DAY
        summary = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary
        )
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(
            self.role_ids(), {self.role_10.id, self.role_15.id}
        )
        self.assertEqual(self.states(), [])
        self.assertEqual(self.cycles_by_basis(), {})
        self.assertEqual(
            len(
                db.list_study_milestone_awards(
                    self.guild.id, self.member.id
                )
            ),
            3,
        )
        again = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=boundary + 1
        )
        self.assertEqual(again["removed"], [])
        self.assertEqual(
            self.role_ids(), {self.role_10.id, self.role_15.id}
        )

    async def test_non_stacking_upgrade_immediate_and_boundary_downgrade(self):
        db.update_study_milestone_settings(
            self.guild.id, stack_roles=False
        )
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_7_days")
        self.seed_at_offset(1, 3 * 3600)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            [m.role_id for m in first["awarded"]], [self.role_3.id]
        )
        self.assertEqual(self.role_ids(), {self.role_3.id})

        self.seed_at_offset(1, 2 * 3600)
        upgrade_time = now + DAY
        upgraded = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=upgrade_time
        )
        self.assertEqual(
            [m.role_id for m in upgraded["awarded"]], [self.role_5.id]
        )
        self.assertEqual(
            [r.id for r in upgraded["removed"]], [self.role_3.id]
        )
        self.assertEqual(self.role_ids(), {self.role_5.id})
        self.assertEqual(
            [(s.basis, s.hours) for s in self.states()],
            [("past_7_days", 5)],
        )
        self.assertEqual(
            self.member.remove_calls[-1][1],
            study_module.MILESTONE_UNSTACK_REASON,
        )
        boundary = upgrade_time + 7 * DAY
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_7_days"].next_change_at,
            boundary,
        )

        before = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary - 1
        )
        self.assertEqual(before["cycles"], 0)
        self.assertEqual(self.role_ids(), {self.role_5.id})

        # Fresh stats at the boundary still qualify for 3h, but not 5h.
        with patch.object(
            db,
            "_get_user_stats_sync",
            return_value=(
                0.0,
                4 * 3600,
                4 * 3600,
                4 * 3600,
            ),
        ):
            summary = await study_module.reconcile_due_study_milestones(
                self.bot, now_ts=boundary
            )
        self.assertEqual(summary["cycles"], 1)
        self.assertEqual(summary["awarded"], 1)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(self.role_ids(), {self.role_3.id})
        self.assertEqual(
            [(s.basis, s.hours) for s in self.states()],
            [("past_7_days", 3)],
        )
        cycle = self.cycles_by_basis(MEMBER_ID)["past_7_days"]
        self.assertEqual(cycle.assigned_at, boundary)
        self.assertEqual(cycle.next_change_at, boundary + 7 * DAY)
        self.assertTrue(
            any(
                role.id == self.role_5.id
                and reason == study_module.MILESTONE_CYCLE_REASON
                for roles, reason in self.member.remove_calls
                for role in roles
            )
        )

    async def test_scheduled_boundary_is_silent(self):
        db.update_study_milestone_settings(
            self.guild.id,
            announce_channel_id=self.announce_channel.id,
        )
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_7_days")
        self.seed_at_offset(1, 3 * 3600)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertTrue(first["announced"])
        self.assertEqual(len(self.announce_channel.sent), 1)

        self.seed_at_offset(1, 2 * 3600)
        boundary = now + 7 * DAY
        summary = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary
        )
        self.assertEqual(summary["cycles"], 1)
        self.assertEqual(summary["awarded"], 1)
        self.assertEqual(len(self.announce_channel.sent), 1)
        self.assertEqual(
            self.role_ids(), {self.role_3.id, self.role_5.id}
        )
        self.assertEqual(
            {(s.basis, s.hours) for s in self.states()},
            {("past_7_days", 3), ("past_7_days", 5)},
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["past_7_days"].next_change_at,
            boundary + 7 * DAY,
        )


class TestPhase30InteractionChecks(_Phase30Base):
    async def test_global_hook_chains_base_and_priority_order(self):
        calls = []

        async def base(interaction):
            calls.append("base")
            return True

        tree = FakeTree(base)
        cog = self.make_study_cog(with_tree=tree)

        async def onboarding_check(interaction):
            calls.append("onboarding")
            return True

        async def later_check(interaction):
            calls.append("later")
            return True

        async def fake_evaluate(member, **kwargs):
            calls.append("study")
            return {}

        self.assertTrue(
            interaction_checks.register_interaction_check(
                self.bot, "onboarding", onboarding_check, priority=10
            )
        )
        self.assertTrue(
            interaction_checks.register_interaction_check(
                self.bot, "later", later_check, priority=30
            )
        )

        with patch.object(
            cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            allowed = await tree.interaction_check(
                self.interaction(self.member)
            )
        self.assertTrue(allowed)
        self.assertEqual(
            calls, ["base", "onboarding", "study", "later"]
        )

        self.assertTrue(
            interaction_checks.unregister_interaction_check(
                self.bot, "onboarding", onboarding_check
            )
        )
        calls.clear()
        with patch.object(
            cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            await tree.interaction_check(self.interaction(self.member))
        self.assertEqual(calls, ["base", "study", "later"])

        # Wrong check cannot remove a registered hook.
        self.assertFalse(
            interaction_checks.unregister_interaction_check(
                self.bot, "later", onboarding_check
            )
        )
        self.assertFalse(
            interaction_checks.unregister_interaction_check(
                self.bot, "missing"
            )
        )

        await cog.cog_unload()
        calls.clear()
        with patch.object(
            cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            allowed = await tree.interaction_check(
                self.interaction(self.member)
            )
        self.assertTrue(allowed)
        self.assertEqual(calls, ["base", "later"])

    async def test_base_false_blocks_every_hook_but_base_errors_isolate(self):
        async def deny(interaction):
            return False

        tree = FakeTree(deny)
        cog = self.make_study_cog(with_tree=tree)
        evaluate = AsyncMock(return_value={})
        with patch.object(cog, "evaluate_study_milestones", evaluate):
            self.assertFalse(
                await tree.interaction_check(
                    self.interaction(self.member)
                )
            )
        evaluate.assert_not_awaited()

        async def broken_base(interaction):
            raise RuntimeError("base broke")

        tree2 = FakeTree(broken_base)
        bot2 = FakeBot([self.guild])
        bot2.tree = tree2
        with patch.object(study_module, "bind_group_commands"):
            cog2 = study_module.StudyCog(bot2)
        self.created_cogs.append(cog2)
        evaluate2 = AsyncMock(return_value={})
        with patch.object(
            cog2, "evaluate_study_milestones", evaluate2
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            allowed = await tree2.interaction_check(
                self.interaction(self.member)
            )
        self.assertTrue(allowed)
        evaluate2.assert_awaited_once()

    async def test_onboarding_priority_denies_before_study_hook(self):
        calls = []
        self.bot.tree = FakeTree()
        study_cog = self.make_study_cog(
            with_tree=self.bot.tree
        )
        onboarding_cog = onboarding_module.OnboardingCog(self.bot)
        interaction = self.interaction(self.member)
        interaction.channel_id = self.announce_channel.id

        async def is_announce(guild_id, channel_id):
            calls.append("onboarding")
            return False

        async def fake_evaluate(member, **kwargs):
            calls.append("study")
            return {}

        with patch.object(
            onboarding_module.onboarding_threads,
            "is_announce_thread",
            side_effect=is_announce,
        ), patch.object(
            study_cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            self.assertTrue(
                await self.bot.tree.interaction_check(interaction)
            )
        self.assertEqual(calls, ["onboarding", "study"])

        calls.clear()
        interaction_denied = self.interaction(self.member)
        interaction_denied.channel_id = self.announce_channel.id
        with patch.object(
            onboarding_module.onboarding_threads,
            "is_announce_thread",
            AsyncMock(return_value=True),
        ), patch.object(
            study_cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            self.assertFalse(
                await self.bot.tree.interaction_check(
                    interaction_denied
                )
            )
        self.assertEqual(calls, [])
        self.assertIn(
            "read-only", interaction_denied.last_text
        )

        onboarding_cog.cog_unload()
        calls.clear()
        with patch.object(
            onboarding_module.onboarding_threads,
            "is_announce_thread",
            AsyncMock(return_value=True),
        ) as is_announce_mock, patch.object(
            study_cog,
            "evaluate_study_milestones",
            side_effect=fake_evaluate,
        ):
            self.assertTrue(
                await self.bot.tree.interaction_check(interaction)
            )
        is_announce_mock.assert_not_awaited()
        self.assertEqual(calls, ["study"])

    async def test_study_hook_errors_never_block_commands(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        evaluate = AsyncMock(side_effect=RuntimeError("milestone db down"))
        interaction = self.interaction(self.member)
        with patch.object(
            cog, "evaluate_study_milestones", evaluate
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            allowed = await tree.interaction_check(interaction)
        self.assertTrue(allowed)
        evaluate.assert_awaited_once()

        # A later hook still runs even when the study hook raises.
        later = AsyncMock(return_value=True)
        interaction_checks.register_interaction_check(
            self.bot, "later", later, priority=30
        )
        with patch.object(
            cog, "evaluate_study_milestones", evaluate
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            allowed = await tree.interaction_check(interaction)
        self.assertTrue(allowed)
        later.assert_awaited_once()

    async def test_study_hook_skips_dm_bots_disabled_and_unknown_member(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        evaluate = AsyncMock(return_value={})
        with patch.object(cog, "evaluate_study_milestones", evaluate):
            dm = FakeInteraction(None, self.member)
            self.assertTrue(await tree.interaction_check(dm))
            bot_interaction = self.interaction(
                FakeMember(777, self.guild, bot=True)
            )
            self.assertTrue(
                await tree.interaction_check(bot_interaction)
            )
            missing_user = SimpleNamespace(id=99999, bot=False, guild=None)
            self.assertTrue(
                await tree.interaction_check(
                    FakeInteraction(self.guild, missing_user)
                )
            )
            evaluate.assert_not_awaited()

            self.enable_study_modules(False)
            self.assertTrue(
                await tree.interaction_check(
                    self.interaction(self.member)
                )
            )
            evaluate.assert_not_awaited()
            self.enable_study_modules(True)

            member_view = SimpleNamespace(
                id=self.member.id,
                bot=False,
                guild=None,
                display_name="interaction-user",
            )
            self.assertTrue(
                await tree.interaction_check(
                    FakeInteraction(self.guild, member_view)
                )
            )
        evaluate.assert_awaited_once_with(self.member)

    async def test_study_hook_coalesces_concurrent_same_member_checks(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow_evaluate(member, **kwargs):
            calls.append(member.id)
            started.set()
            await release.wait()
            return {}

        interaction = self.interaction(self.member)
        with patch.object(
            cog, "evaluate_study_milestones",
            side_effect=slow_evaluate,
        ):
            first = asyncio.create_task(
                cog._study_interaction_check(interaction)
            )
            await asyncio.wait_for(started.wait(), timeout=1)
            second = await asyncio.wait_for(
                cog._study_interaction_check(interaction), timeout=1
            )
            self.assertTrue(second)
            self.assertEqual(calls, [self.member.id])
            release.set()
            self.assertTrue(await asyncio.wait_for(first, timeout=1))
        self.assertEqual(calls, [self.member.id])


class TestPhase30SchedulerAndBackfill(_Phase30Base):
    async def test_cog_lifecycle_shares_scheduler_and_unload_cleans_up(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        reconcile = AsyncMock(return_value={"cycles": 0})
        with patch.object(
            cog, "reconcile_due_milestones", reconcile
        ), patch.object(
            study_module, "MILESTONE_SCHEDULER_INTERVAL_SECONDS", 3600
        ):
            await cog.cog_load()
            scheduler = cog._milestone_scheduler_task
            self.assertIsNotNone(scheduler)
            self.assertFalse(scheduler.done())
            for _ in range(10):
                if reconcile.await_count:
                    break
                await asyncio.sleep(0)
            self.assertGreaterEqual(reconcile.await_count, 1)

            await cog.cog_load()
            self.assertIs(cog._milestone_scheduler_task, scheduler)
            await cog.on_ready()
            self.assertIs(cog._milestone_scheduler_task, scheduler)

            pending_task = asyncio.create_task(asyncio.sleep(10))
            cog._milestone_backfill_tasks[self.guild.id] = pending_task
            cog._milestone_backfill_pending[self.guild.id] = self.member
            hook_evaluate = AsyncMock(return_value={})
            with patch.object(
                cog, "evaluate_study_milestones", hook_evaluate
            ):
                await cog.cog_unload()
                self.assertTrue(scheduler.done())
                self.assertTrue(pending_task.done())
                self.assertEqual(cog._milestone_backfill_pending, {})
                self.assertTrue(
                    await tree.interaction_check(
                        self.interaction(self.member)
                    )
                )
            hook_evaluate.assert_not_awaited()

    async def test_on_ready_restarts_scheduler_after_finished_task(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        finished = asyncio.create_task(asyncio.sleep(0))
        await finished
        cog._milestone_scheduler_task = finished
        reconcile = AsyncMock(return_value={"cycles": 0})
        with patch.object(
            cog, "reconcile_due_milestones", reconcile
        ), patch.object(
            study_module, "MILESTONE_SCHEDULER_INTERVAL_SECONDS", 3600
        ):
            await cog.on_ready()
            restarted = cog._milestone_scheduler_task
            self.assertIsNot(restarted, finished)
            self.assertFalse(restarted.done())
            for _ in range(10):
                if reconcile.await_count:
                    break
                await asyncio.sleep(0)
            self.assertGreaterEqual(reconcile.await_count, 1)
            await cog.on_ready()
            self.assertIs(cog._milestone_scheduler_task, restarted)
            await cog.cog_unload()
            self.assertTrue(restarted.done())

    async def test_scheduler_loop_survives_tick_errors(self):
        tree = FakeTree()
        cog = self.make_study_cog(with_tree=tree)
        reconcile = AsyncMock(side_effect=RuntimeError("tick boom"))
        with patch.object(
            cog, "reconcile_due_milestones", reconcile
        ), patch.object(
            study_module, "MILESTONE_SCHEDULER_INTERVAL_SECONDS", 0.01
        ), self.assertLogs("i_GENTIC", level="ERROR") as logs:
            await cog.cog_load()
            await asyncio.sleep(0.05)
            self.assertGreaterEqual(reconcile.await_count, 2)
            self.assertFalse(cog._milestone_scheduler_task.done())
            await cog.cog_unload()
        self.assertTrue(
            any(
                "Study milestone scheduler tick failed" in line
                for line in logs.output
            )
        )

    async def test_full_server_backfill_grants_and_sends_summary(self):
        cog = self.make_study_cog()
        self.add(3, self.role_3, "total_lifetime")
        self.seed_at_offset(1, 3 * 3600, MEMBER_ID)
        with patch.object(
            study_module, "MILESTONE_BACKFILL_DELAY_SECONDS", 0
        ):
            self.assertTrue(
                cog.schedule_server_milestone_sync(
                    self.guild, self.admin
                )
            )
            task = cog._milestone_backfill_tasks[self.guild.id]
            await asyncio.wait_for(task, timeout=2)
            for _ in range(10):
                if not cog._milestone_backfill_tasks:
                    break
                await asyncio.sleep(0)

        self.assertEqual(self.role_ids(), {self.role_3.id})
        for other in (
            self.owner,
            self.admin,
            self.manager,
            self.member_b,
        ):
            self.assertNotIn(self.role_3, other.roles)
        self.assertEqual(len(self.admin.dms), 1)
        summary = self.admin.dms[0]
        self.assertIn("5 member(s) checked", summary)
        self.assertIn("1 role award(s)", summary)
        self.assertIn("0 failed", summary)
        self.assertEqual(cog._milestone_backfill_tasks, {})

    async def test_backfill_isolates_member_failures(self):
        cog = self.make_study_cog()
        self.add(3, self.role_3, "total_lifetime")
        self.seed_at_offset(1, 3 * 3600, MEMBER_B_ID)
        original = study_module.check_study_milestones

        async def flaky_evaluate(member, **kwargs):
            if member.id == MEMBER_ID:
                raise RuntimeError("milestone sync exploded")
            return await original(self.bot, member, **kwargs)

        with patch.object(
            study_module, "MILESTONE_BACKFILL_DELAY_SECONDS", 0
        ), patch.object(
            cog, "evaluate_study_milestones", side_effect=flaky_evaluate
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            self.assertTrue(
                cog.schedule_server_milestone_sync(
                    self.guild, self.admin
                )
            )
            task = cog._milestone_backfill_tasks[self.guild.id]
            await asyncio.wait_for(task, timeout=2)
            for _ in range(10):
                if not cog._milestone_backfill_tasks:
                    break
                await asyncio.sleep(0)

        self.assertNotIn(self.role_3, self.member.roles)
        self.assertIn(self.role_3, self.member_b.roles)
        self.assertEqual(len(self.admin.dms), 1)
        summary = self.admin.dms[0]
        self.assertIn("4 member(s) checked", summary)
        self.assertIn("1 role award(s)", summary)
        self.assertIn("1 failed", summary)

    async def test_backfill_queues_latest_requester_while_running(self):
        cog = self.make_study_cog()
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def fake_backfill(guild, requester):
            calls.append(requester)
            if len(calls) == 1:
                started.set()
                await release.wait()

        with patch.object(
            cog, "_run_milestone_backfill", side_effect=fake_backfill
        ):
            self.assertTrue(
                cog.schedule_server_milestone_sync(
                    self.guild, self.admin
                )
            )
            await asyncio.wait_for(started.wait(), timeout=1)
            self.assertFalse(
                cog.schedule_server_milestone_sync(
                    self.guild, self.manager
                )
            )
            self.assertIs(
                cog._milestone_backfill_pending[self.guild.id],
                self.manager,
            )
            release.set()
            for _ in range(50):
                if (
                    len(calls) == 2
                    and not cog._milestone_backfill_tasks
                ):
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(calls, [self.admin, self.manager])
        self.assertEqual(cog._milestone_backfill_tasks, {})
        self.assertEqual(cog._milestone_backfill_pending, {})


class TestPhase30CommandsAndPresentation(_Phase30Base):
    async def test_add_requires_basis_and_schedules_full_sync(self):
        inter = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync:
            await self.invoke(
                "milestones_add",
                inter,
                5,
                self.role_5,
                "past_7_days",
            )
        self.assertIn("Added study milestone", inter.last_text)
        self.assertIn("Basis: **Past 7 Days**", inter.last_text)
        self.assertIn("synced in the background", inter.last_text)
        sync.assert_called_once_with(self.guild, self.admin)
        milestones = db.list_study_milestones(self.guild.id)
        self.assertEqual(len(milestones), 1)
        self.assertEqual(milestones[0].basis, "past_7_days")

        duplicate = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync_duplicate:
            await self.invoke(
                "milestones_add",
                duplicate,
                5,
                self.role_5,
                "past_7_days",
            )
        self.assertIn(
            "already configured for **5h** using **Past 7 Days**",
            duplicate.last_text,
        )
        sync_duplicate.assert_not_called()

        conflict = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync_conflict:
            await self.invoke(
                "milestones_add",
                conflict,
                5,
                self.role_5,
                "server",
            )
        self.assertIn("already configured for 5h", conflict.last_text)
        self.assertIn("past_7_days", conflict.last_text)
        self.assertIn("Remove it first", conflict.last_text)
        sync_conflict.assert_not_called()

        invalid = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync_invalid:
            await self.invoke(
                "milestones_add",
                invalid,
                5,
                self.role_10,
                "monthly",
            )
        self.assertIn("basis must be one of", invalid.last_text)
        sync_invalid.assert_not_called()
        self.assertEqual(
            db.count_study_milestones(self.guild.id), 1
        )

    async def test_config_noop_and_changed_config_schedules_sync(self):
        current = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync_current:
            await self.invoke("milestones_config", current)
        self.assertIn(
            "Current study milestone configuration",
            current.last_text,
        )
        sync_current.assert_not_called()

        saved = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            return_value=True,
        ) as sync_saved:
            await self.invoke(
                "milestones_config", saved, stack_roles=False
            )
        self.assertIn("saved", saved.last_text)
        self.assertIn("synced in the background", saved.last_text)
        sync_saved.assert_called_once_with(self.guild, self.admin)
        self.assertFalse(
            db.get_study_milestone_settings(
                self.guild.id
            ).stack_roles
        )

    async def test_command_sync_failures_never_fail_add_or_config(self):
        add_inter = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            side_effect=RuntimeError("cannot start backfill"),
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            await self.invoke(
                "milestones_add",
                add_inter,
                5,
                self.role_5,
                "today",
            )
        self.assertIn("Added study milestone", add_inter.last_text)
        self.assertIn("Basis: **Today**", add_inter.last_text)

        config_inter = self.interaction(self.admin)
        with patch.object(
            self.study_cog,
            "schedule_server_milestone_sync",
            side_effect=RuntimeError("cannot start backfill"),
        ), self.assertLogs("i_GENTIC", level="ERROR"):
            await self.invoke(
                "milestones_config", config_inter, stack_roles=False
            )
        self.assertIn("saved", config_inter.last_text)

    async def test_milestones_list_shows_basis_tags_progress_and_review(self):
        self.seed_at_offset(0, 3600)
        self.seed_at_offset(1, 7200)
        self.seed_at_offset(10, 7200)
        self.seed_at_offset(40, 5 * 3600)
        self.add(1, self.role_1, "today")
        self.add(3, self.role_3, "past_7_days")
        self.add(5, self.role_5, "past_30_days")
        self.add(10, self.role_10, "total_lifetime")
        self.add(15, self.role_15, "server")
        now = 2_000_000_000.0
        granted = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(len(granted["awarded"]), 4)

        inter = self.interaction(self.member)
        await self.invoke("milestones_list", inter)
        embed = inter.last_embed
        description = embed.description
        cycles = self.cycles_by_basis(MEMBER_ID)
        self.assertIn(
            f"✅ **1h** — <@&{self.role_1.id}> • Today • "
            f"review <t:{int(cycles['today'].next_change_at)}:R>",
            description,
        )
        self.assertIn(
            f"✅ **3h** — <@&{self.role_3.id}> • Past 7 Days • "
            f"review <t:{int(cycles['past_7_days'].next_change_at)}:R>",
            description,
        )
        self.assertIn(
            f"✅ **5h** — <@&{self.role_5.id}> • Past 30 Days • "
            f"review <t:{int(cycles['past_30_days'].next_change_at)}:R>",
            description,
        )
        self.assertIn(
            f"✅ **10h** — <@&{self.role_10.id}> • Total Lifetime",
            description,
        )
        self.assertNotIn("Total Lifetime • review", description)
        self.assertIn(
            f"🔒 **15h** — <@&{self.role_15.id}> • Server",
            description,
        )

        progress = embed.fields[0].value
        self.assertIn(
            "**Today:** `1 hours 0 minutes`", progress
        )
        self.assertIn(
            "**Past 7 Days:** `3 hours 0 minutes`", progress
        )
        self.assertIn(
            "**Past 30 Days:** `5 hours 0 minutes`", progress
        )
        self.assertIn(
            "**Total Lifetime:** `10 hours 0 minutes`", progress
        )
        self.assertIn(
            "**Server study time:** `10 hours 0 minutes`", progress
        )
        self.assertIn(
            f"**Next milestone:** 15h (<@&{self.role_15.id}>) — "
            "`5 hours 0 minutes` remaining (Server)",
            progress,
        )
        self.assertIn("Stack roles: On", embed.footer.text)
        self.assertIn(
            "Each milestone uses its selected study basis",
            embed.footer.text,
        )

    def test_add_command_basis_option_and_preset_version(self):
        add_command = next(
            command
            for command in study_milestones_group.walk_commands()
            if isinstance(command, app_commands.Command)
            and command.name == "add"
        )
        params = {param.name: param for param in add_command.parameters}
        self.assertEqual(set(params), {"hours", "role", "basis"})
        self.assertTrue(params["hours"].required)
        self.assertTrue(params["role"].required)
        self.assertTrue(params["basis"].required)
        self.assertEqual(
            params["basis"].type,
            discord.AppCommandOptionType.string,
        )
        self.assertEqual(
            [
                (choice.name, choice.value)
                for choice in params["basis"].choices
            ],
            [
                ("Today", "today"),
                ("Past 7 Days", "past_7_days"),
                ("Past 30 Days", "past_30_days"),
                ("Total Lifetime", "total_lifetime"),
                ("Server study time", "server"),
            ],
        )
        self.assertEqual(
            db.get_guild_module_state(
                self.guild.id
            ).preset_version,
            1,
        )


class TestPhase30FailureIsolationAndCleanup(_Phase30Base):
    async def test_periodic_invalid_role_and_http_failure_retry(self):
        above_bot = self.guild.add_role(
            FakeRole(250, "AboveBot", 30)
        )
        self.add(1, above_bot, "today")
        self.add(1, self.role_1, "today")
        self.add(2, self.role_3, "today")
        self.seed_at_offset(0, 3600)

        now = 2_000_000_000.0
        first = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            [m.role_id for m in first["awarded"]],
            [self.role_1.id],
        )
        self.assertEqual(self.role_ids(), {self.role_1.id})
        self.assertEqual(
            [(s.basis, s.hours, s.role_id) for s in self.states()],
            [("today", 1, self.role_1.id)],
        )
        original_cycle = self.cycles_by_basis(MEMBER_ID)["today"]

        self.seed_at_offset(0, 3600)
        self.member.add_error = p29.http_error()
        failed = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now + 60
        )
        self.assertEqual(failed["awarded"], [])
        self.assertEqual(self.role_ids(), {self.role_1.id})
        self.assertEqual(
            [(s.basis, s.hours, s.role_id) for s in self.states()],
            [("today", 1, self.role_1.id)],
        )
        self.assertEqual(
            self.cycles_by_basis(MEMBER_ID)["today"],
            original_cycle,
        )

        self.member.add_error = None
        retried = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now + 120
        )
        self.assertEqual(
            [m.role_id for m in retried["awarded"]],
            [self.role_3.id],
        )
        self.assertEqual(
            self.role_ids(), {self.role_1.id, self.role_3.id}
        )
        self.assertEqual(
            {(s.basis, s.hours) for s in self.states()},
            {("today", 1), ("today", 2)},
        )
        cycle = self.cycles_by_basis(MEMBER_ID)["today"]
        self.assertEqual(cycle.assigned_at, now + 120)

    async def test_scheduler_cleans_stale_state_missing_member_and_guild(self):
        self.add(3, self.role_3, "past_7_days")
        self.member_b.roles.append(self.role_aside)
        now = 2_000_000_000.0

        db.upsert_study_milestone_cycle(
            self.guild.id, MEMBER_B_ID, "past_7_days", now
        )
        db.upsert_study_milestone_role_state(
            self.guild.id,
            MEMBER_B_ID,
            9,
            self.role_aside.id,
            "past_7_days",
        )
        db.upsert_study_milestone_cycle(
            self.guild.id, 777, "past_7_days", now
        )
        db.upsert_study_milestone_role_state(
            self.guild.id, 777, 3, self.role_3.id, "past_7_days"
        )
        db.upsert_study_milestone_cycle(
            999, 888, "past_7_days", now
        )
        db.upsert_study_milestone_role_state(
            999, 888, 3, self.role_3.id, "past_7_days"
        )

        summary = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=now + 7 * DAY
        )
        self.assertEqual(summary["cycles"], 3)
        self.assertEqual(summary["processed"], 1)
        self.assertEqual(summary["cleaned"], 2)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(self.states(MEMBER_B_ID), [])
        self.assertEqual(self.cycles_by_basis(MEMBER_B_ID), {})
        self.assertIn(self.role_aside, self.member_b.roles)
        self.assertEqual(self.states(777), [])
        self.assertEqual(
            db.list_study_milestone_cycles(self.guild.id, 777), []
        )
        self.assertEqual(db.list_study_milestone_role_states(999, 888), [])
        self.assertEqual(db.list_study_milestone_cycles(999, 888), [])

    async def test_disabled_module_pauses_boundary_until_reenabled(self):
        self.add(3, self.role_3, "past_7_days")
        self.seed_at_offset(1, 3 * 3600)
        now = 2_000_000_000.0
        granted = await study_module.check_study_milestones(
            self.bot, self.member, now_ts=now
        )
        self.assertEqual(
            [m.role_id for m in granted["awarded"]], [self.role_3.id]
        )
        self.clear_sessions(MEMBER_ID)
        boundary = now + 7 * DAY
        self.enable_study_modules(False)

        paused = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary
        )
        self.assertEqual(paused["cycles"], 1)
        self.assertEqual(paused["processed"], 0)
        self.assertEqual(paused["cleaned"], 0)
        self.assertEqual(self.role_ids(), {self.role_3.id})
        self.assertEqual(len(self.states()), 1)
        self.assertIn("past_7_days", self.cycles_by_basis(MEMBER_ID))

        self.enable_study_modules(True)
        resumed = await study_module.reconcile_due_study_milestones(
            self.bot, now_ts=boundary
        )
        self.assertEqual(resumed["cycles"], 1)
        self.assertEqual(resumed["processed"], 1)
        self.assertEqual(resumed["removed"], 1)
        self.assertEqual(self.role_ids(), set())
        self.assertEqual(self.states(), [])
        self.assertEqual(self.cycles_by_basis(MEMBER_ID), {})

