"""Phase 16 offline tests for the community.levels module."""

import asyncio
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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase16_")

os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase16.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry
runtime = app.modules_runtime
leveling = app.leveling

GUILD_A = 160000000000000001
GUILD_B = 160000000000000002
USER_A = 16001
USER_B = 16002
USER_C = 16003
CHANNEL_A = 160000000000009001
CHANNEL_B = 160000000000009002


class FakePermissions:
    def __init__(
        self,
        manage_guild=False,
        manage_roles=True,
        administrator=False,
    ):
        self.manage_guild = manage_guild
        self.manage_roles = manage_roles
        self.administrator = administrator


class FakeUser:
    def __init__(self, user_id=USER_A, manage_guild=False):
        self.id = user_id
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.bot = False
        self.guild_permissions = FakePermissions(manage_guild=manage_guild)


class FakeRole:
    def __init__(
        self,
        role_id,
        name="Reward",
        position=1,
        managed=False,
        default=False,
    ):
        self.id = role_id
        self.name = name
        self.position = position
        self.managed = managed
        self.default = default
        self.mention = f"<@&{role_id}>"

    def is_default(self):
        return self.default


class FakeMember:
    def __init__(self, user_id, guild=None, roles=None):
        self.id = user_id
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.guild = guild
        self.roles = list(roles or [])
        self.bot = False
        self.guild_permissions = FakePermissions(manage_guild=True)
        self.add_roles_error = None

    async def add_roles(self, role, reason=None):
        if self.add_roles_error is not None:
            raise self.add_roles_error

        self.roles.append(role)


class FakeMe(FakeMember):
    def __init__(self, guild=None, manage_roles=True, top_position=10):
        super().__init__(guild.me_id if guild else 1, guild)
        self.guild_permissions = FakePermissions(manage_roles=manage_roles)
        self.top_role = FakeRole(999, "Bot", position=top_position)


class FakeChannel:
    def __init__(self, channel_id=CHANNEL_A, parent_id=None):
        self.id = channel_id
        self.parent_id = parent_id
        self.mention = f"<#{channel_id}>"
        self.sent = []
        self.send_error = None

    async def send(self, content=None, **kwargs):
        if self.send_error is not None:
            raise self.send_error

        self.sent.append((content, kwargs))
        return SimpleNamespace(id=len(self.sent))


class FakeGuild:
    me_id = 16099

    def __init__(self, guild_id=GUILD_A, name="Phase 16 Guild"):
        self.id = guild_id
        self.name = name
        self.channels = {}
        self.roles = {}
        self.members = {}
        self.me = FakeMe(self)

    def add_member(self, member):
        self.members[member.id] = member
        member.guild = self
        return member

    def add_role(self, role):
        self.roles[role.id] = role
        return role

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    def get_member(self, user_id):
        return self.members.get(user_id)

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_member(self, user_id):
        raise discord.NotFound(SimpleNamespace(status=404), "unknown member")


class FakeMessage:
    def __init__(
        self,
        content="hello",
        *,
        guild=None,
        channel=None,
        author=None,
        webhook_id=None,
        message_type=discord.MessageType.default,
        attachments=None,
    ):
        self.content = content
        self.guild = guild
        self.channel = channel or FakeChannel()
        self.author = author or FakeMember(USER_A)
        self.webhook_id = webhook_id
        self.type = message_type
        self.attachments = list(attachments or [])


class FakeBot:
    def __init__(self, prefix=None):
        self.prefix = prefix

    async def get_context(self, message):
        return SimpleNamespace(prefix=self.prefix)

    def get_channel(self, channel_id):
        return None


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.done = False

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))
        return SimpleNamespace(id=len(self.messages))


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))
        return SimpleNamespace(id=1000 + len(self.messages))


class FakeInteraction:
    def __init__(self, guild, user=None, channel=None):
        self.guild = guild
        self.user = user or FakeUser()
        self.channel = channel or FakeChannel()
        self.channel_id = self.channel.id
        self.response = FakeResponse()
        self.followup = FakeFollowup()


def reset_all():
    conn = app.db_connect()

    for table in (
        "guild_level_users",
        "guild_level_settings",
        "guild_level_rewards",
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
    app.state.level_cooldowns.clear()
    app.state.kb_aliases.clear()


def enable_levels(guild_id=GUILD_A):
    app.set_guild_mode(
        guild_id, "custom", {"core", "community.levels"}
    )


def run_message(cog, message):
    asyncio.run(cog.on_message(message))


class LevelTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()
        self.guild = FakeGuild()
        self.member = self.guild.add_member(FakeMember(USER_A))
        self.member2 = self.guild.add_member(FakeMember(USER_B))
        self.channel = self.guild.add_channel(FakeChannel())
        self.role = self.guild.add_role(FakeRole(1605001, "Active"))
        self.cog = app.levels.LevelsCog(FakeBot())
        enable_levels()

    def awards(self, xp=20, **kwargs):
        kwargs.setdefault("channel", self.channel)

        with mock.patch.object(
            app.levels.random, "randint", return_value=xp
        ):
            run_message(self.cog, FakeMessage(guild=self.guild, **kwargs))

    def profile(self, user_id=USER_A):
        return app.get_level_profile(self.guild.id, user_id)


class TestLevelMath(unittest.TestCase):
    def test_curve_boundaries(self):
        self.assertEqual(leveling.xp_for_level(0), 0)
        self.assertEqual(leveling.xp_for_level(1), 100)
        self.assertEqual(leveling.xp_for_level(2), 250)
        self.assertEqual(leveling.xp_for_level(3), 450)

    def test_level_from_xp(self):
        self.assertEqual(leveling.level_from_xp(0), 0)
        self.assertEqual(leveling.level_from_xp(99), 0)
        self.assertEqual(leveling.level_from_xp(100), 1)
        self.assertEqual(leveling.level_from_xp(249), 1)
        self.assertEqual(leveling.level_from_xp(250), 2)
        self.assertEqual(leveling.level_from_xp(-50), 0)

    def test_progress_and_bar(self):
        level, into, needed, percent = leveling.level_progress(150)
        self.assertEqual((level, into, needed), (1, 50, 150))
        self.assertAlmostEqual(percent, 33.333, places=3)
        self.assertEqual(leveling.progress_bar(0), "░" * 10)
        self.assertEqual(leveling.progress_bar(100), "█" * 10)
        self.assertEqual(leveling.progress_bar(50), "█████░░░░░")


class TestLevelDb(LevelTestCase):
    def test_activity_counts_every_message(self):
        self.awards(xp=20)
        self.awards(xp=0)

        profile = self.profile()
        self.assertEqual(profile.xp, 20)
        self.assertEqual(profile.level, 0)
        self.assertEqual(profile.messages, 2)

    def test_set_xp_recomputes_level_and_keeps_messages(self):
        self.awards(xp=20)
        change = app.set_level_xp(self.guild.id, USER_A, 250)

        self.assertEqual(change.previous_level, 0)
        self.assertEqual(change.after.level, 2)
        self.assertEqual(change.after.messages, 1)

    def test_reset_keeps_message_count(self):
        self.awards(xp=20)
        change = app.reset_level_profile(self.guild.id, USER_A)

        self.assertEqual(change.after.xp, 0)
        self.assertEqual(change.after.level, 0)
        self.assertEqual(change.after.messages, 1)

    def test_leaderboard_and_rank_order(self):
        app.set_level_xp(self.guild.id, USER_A, 100)
        app.set_level_xp(self.guild.id, USER_B, 250)
        app.set_level_xp(self.guild.id, USER_C, 100)

        board = app.get_level_leaderboard(self.guild.id, 10)

        self.assertEqual(
            [row[0] for row in board], [USER_B, USER_A, USER_C]
        )
        self.assertEqual(app.get_level_rank(self.guild.id, USER_B), 1)
        self.assertEqual(app.get_level_rank(self.guild.id, USER_A), 2)
        self.assertIsNone(app.get_level_rank(self.guild.id, 16999))

    def test_settings_and_ignored_channels(self):
        settings = app.get_level_settings(self.guild.id)
        self.assertTrue(settings.announce_enabled)
        self.assertEqual(settings.ignored_channel_ids, [])

        app.set_level_announce_enabled(self.guild.id, False)
        app.set_level_announce_channel(self.guild.id, CHANNEL_B)
        self.assertTrue(
            app.add_level_ignored_channel(self.guild.id, CHANNEL_A)
        )
        self.assertFalse(
            app.add_level_ignored_channel(self.guild.id, CHANNEL_A)
        )

        settings = app.get_level_settings(self.guild.id)
        self.assertFalse(settings.announce_enabled)
        self.assertEqual(settings.announce_channel_id, CHANNEL_B)
        self.assertEqual(settings.ignored_channel_ids, [CHANNEL_A])
        self.assertTrue(
            app.remove_level_ignored_channel(self.guild.id, CHANNEL_A)
        )

    def test_reward_crud_and_duplicates(self):
        self.assertTrue(
            app.add_level_reward(self.guild.id, 2, self.role.id)
        )
        self.assertFalse(
            app.add_level_reward(self.guild.id, 2, self.role.id)
        )
        self.assertEqual(app.count_level_rewards(self.guild.id), 1)
        self.assertEqual(
            app.list_level_rewards(self.guild.id), [(2, self.role.id)]
        )
        self.assertEqual(
            app.remove_level_reward(self.guild.id, 2, self.role.id), 1
        )
        self.assertEqual(app.count_level_rewards(self.guild.id), 0)


class TestOnMessageGates(LevelTestCase):
    def test_bot_and_webhook_messages_are_skipped(self):
        bot_author = FakeMember(USER_A)
        bot_author.bot = True
        run_message(
            self.cog,
            FakeMessage(guild=self.guild, author=bot_author),
        )
        run_message(
            self.cog,
            FakeMessage(guild=self.guild, webhook_id=42),
        )

        self.assertIsNone(self.profile())

    def test_dm_and_system_messages_are_skipped(self):
        run_message(
            self.cog,
            FakeMessage(content="hi", guild=None),
        )
        run_message(
            self.cog,
            FakeMessage(
                guild=self.guild,
                message_type=discord.MessageType.new_member,
            ),
        )

        self.assertIsNone(self.profile())

    def test_reply_messages_are_counted(self):
        self.awards(message_type=discord.MessageType.reply)
        self.assertEqual(self.profile().messages, 1)

    def test_blank_messages_are_skipped(self):
        run_message(self.cog, FakeMessage("", guild=self.guild))
        run_message(self.cog, FakeMessage("   ", guild=self.guild))

        self.assertIsNone(self.profile())

    def test_attachment_only_messages_are_counted(self):
        self.awards(
            content="", attachments=[SimpleNamespace(url="https://x")]
        )
        self.assertEqual(self.profile().messages, 1)

    def test_prefix_commands_are_skipped(self):
        cog = app.levels.LevelsCog(FakeBot(prefix="!"))
        run_message(cog, FakeMessage("!entitlement list", guild=self.guild))

        self.assertIsNone(self.profile())

    def test_ignored_channels_and_parents_are_skipped(self):
        app.add_level_ignored_channel(self.guild.id, CHANNEL_A)
        self.awards(channel=FakeChannel(CHANNEL_A))
        self.assertIsNone(self.profile())

        thread = FakeChannel(CHANNEL_B, parent_id=CHANNEL_A)
        self.awards(channel=thread)
        self.assertIsNone(self.profile())

    def test_module_disabled_skips_everything(self):
        disabled_guild = FakeGuild(GUILD_B)
        run_message(
            self.cog,
            FakeMessage(guild=disabled_guild, author=FakeMember(USER_B)),
        )

        self.assertIsNone(app.get_level_profile(GUILD_B, USER_B))

    def test_cooldown_awards_once_but_counts_messages(self):
        self.awards(xp=20)
        self.awards(xp=20)

        profile = self.profile()
        self.assertEqual(profile.xp, 20)
        self.assertEqual(profile.messages, 2)

    def test_expired_cooldown_awards_again(self):
        self.awards(xp=20)
        key = (self.guild.id, USER_A)
        app.state.level_cooldowns[key] = 0.0
        self.awards(xp=20)

        self.assertEqual(self.profile().xp, 40)


class TestLevelUps(LevelTestCase):
    def test_level_up_announces_in_fallback_channel(self):
        app.set_level_xp(self.guild.id, USER_A, 95)
        self.awards(xp=20)

        self.assertEqual(self.profile().level, 1)
        self.assertEqual(len(self.channel.sent), 1)
        embed = self.channel.sent[0][1]["embed"]
        self.assertIn("level 1", embed.description)

    def test_reward_role_is_granted_and_announced(self):
        app.set_level_xp(self.guild.id, USER_A, 95)
        app.add_level_reward(self.guild.id, 1, self.role.id)
        self.awards(xp=20)

        self.assertIn(self.role, self.member.roles)
        embed = self.channel.sent[0][1]["embed"]
        self.assertIn(self.role.name, embed.description)

    def test_hierarchy_blocks_reward_but_not_announcement(self):
        high_role = self.guild.add_role(
            FakeRole(1605002, "Too High", position=20)
        )
        app.set_level_xp(self.guild.id, USER_A, 95)
        app.add_level_reward(self.guild.id, 1, high_role.id)
        self.awards(xp=20)

        self.assertNotIn(high_role, self.member.roles)
        self.assertEqual(len(self.channel.sent), 1)

    def test_forbidden_role_grant_is_safe(self):
        self.member.add_roles_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "no"
        )
        app.set_level_xp(self.guild.id, USER_A, 95)
        app.add_level_reward(self.guild.id, 1, self.role.id)

        self.awards(xp=20)
        self.assertEqual(self.profile().level, 1)

    def test_forbidden_announcement_is_safe(self):
        self.channel.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "no"
        )
        app.set_level_xp(self.guild.id, USER_A, 95)

        self.awards(xp=20)
        self.assertEqual(self.profile().level, 1)

    def test_announcements_can_be_disabled(self):
        app.set_level_announce_enabled(self.guild.id, False)
        app.set_level_xp(self.guild.id, USER_A, 95)
        self.awards(xp=20)

        self.assertEqual(self.channel.sent, [])

    def test_configured_channel_wins_over_fallback(self):
        configured = self.guild.add_channel(FakeChannel(CHANNEL_B))
        app.set_level_announce_channel(self.guild.id, configured.id)
        app.set_level_xp(self.guild.id, USER_A, 95)
        self.awards(xp=20)

        self.assertEqual(len(configured.sent), 1)
        self.assertEqual(self.channel.sent, [])


class TestMemberCommands(LevelTestCase):
    def invoke(self, command, interaction, *args):
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def test_rank_embed(self):
        app.set_level_xp(self.guild.id, USER_A, 150)
        interaction = FakeInteraction(self.guild)

        self.invoke(
            app.levels.LevelsCog.rank, interaction, None
        )

        embed = interaction.response.messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(fields["Level"], "1")
        self.assertEqual(fields["Rank"], "#1")
        self.assertIn("50 / 150 XP", fields["Progress"])

    def test_rank_zero_state(self):
        interaction = FakeInteraction(self.guild)
        self.invoke(app.levels.LevelsCog.rank, interaction, None)

        self.assertIn(
            "has not earned XP", interaction.response.messages[0][0]
        )

    def test_leaderboard_embed(self):
        app.set_level_xp(self.guild.id, USER_A, 100)
        app.set_level_xp(self.guild.id, USER_B, 250)
        interaction = FakeInteraction(self.guild)

        self.invoke(
            app.levels.LevelsCog.leaderboard, interaction
        )

        embed = interaction.response.messages[0][1]["embed"]
        self.assertIn("🥇", embed.description)
        self.assertLess(
            embed.description.index("user-16002"),
            embed.description.index("user-16001"),
        )

    def test_group_has_no_default_permissions(self):
        group = app.bot.tree.get_command("levels")
        self.assertIsNone(group.default_permissions)

    def test_commands_are_bound_to_the_cog(self):
        cog = app.bot.get_cog("LevelsCog")
        group = app.bot.tree.get_command("levels")

        checked = 0

        for command in group.walk_commands():
            if not hasattr(command, "binding"):
                continue

            checked += 1
            self.assertIs(command.binding, cog, command.qualified_name)

        self.assertGreaterEqual(checked, 12)


class TestSharedCommandGroupBindings(unittest.TestCase):
    def test_ai_commands_are_bound_to_the_cog(self):
        cog = app.bot.get_cog("AIChatCog")
        group = app.bot.tree.get_command("ai")
        commands = [
            command
            for command in group.walk_commands()
            if isinstance(command, app_commands.Command)
        ]

        self.assertTrue(commands)

        for command in commands:
            self.assertIsNotNone(command.binding, command.qualified_name)
            self.assertIs(command.binding, cog, command.qualified_name)

    def test_study_commands_are_bound_to_their_owning_cogs(self):
        owners = {
            "study stats": "StudyCog",
            "study leaderboard": "StudyCog",
            "study milestones list": "StudyCog",
            "study milestones add": "StudyCog",
            "study milestones remove": "StudyCog",
            "study milestones config": "StudyCog",
            "study plan": "PlannerCog",
            "study friend add": "VoiceCog",
            "study friend remove": "VoiceCog",
            "study friend list": "VoiceCog",
            "study friend message": "VoiceCog",
        }
        group = app.bot.tree.get_command("study")
        commands = {
            command.qualified_name: command
            for command in group.walk_commands()
            if isinstance(command, app_commands.Command)
        }

        self.assertEqual(set(commands), set(owners))

        for qualified_name, cog_name in owners.items():
            command = commands[qualified_name]
            self.assertIsNotNone(command.binding, qualified_name)
            self.assertIs(
                command.binding,
                app.bot.get_cog(cog_name),
                qualified_name,
            )


class TestAdminCommands(LevelTestCase):
    def invoke(self, command, interaction, *args):
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def admin_interaction(self):
        return FakeInteraction(
            self.guild, FakeUser(manage_guild=True), channel=self.channel
        )

    def test_non_admin_is_denied(self):
        interaction = FakeInteraction(self.guild, FakeUser())
        self.invoke(
            app.levels.LevelsCog.rewards_add,
            interaction,
            1,
            self.role,
        )

        self.assertIn("Manage Server", interaction.response.messages[0][0])
        self.assertEqual(app.count_level_rewards(self.guild.id), 0)

    def test_default_and_managed_roles_are_rejected(self):
        everyone = FakeRole(1605003, "@everyone", default=True)
        managed = FakeRole(1605004, "Integration", managed=True)

        for role, needle in (
            (everyone, "@everyone"),
            (managed, "Integration"),
        ):
            interaction = self.admin_interaction()
            self.invoke(
                app.levels.LevelsCog.rewards_add,
                interaction,
                1,
                role,
            )
            self.assertIn(
                needle, interaction.response.messages[0][0]
            )

        self.assertEqual(app.count_level_rewards(self.guild.id), 0)

    def test_unassignable_role_is_rejected(self):
        high_role = self.guild.add_role(
            FakeRole(1605005, "Too High", position=20)
        )
        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.rewards_add,
            interaction,
            1,
            high_role,
        )

        self.assertIn(
            "cannot assign", interaction.response.messages[0][0]
        )

    def test_free_cap_and_cta(self):
        with mock.patch.object(
            app.levels, "get_entitlement",
            return_value=SimpleNamespace(tier="free"),
        ):
            for index in range(3):
                role = self.guild.add_role(
                    FakeRole(1605010 + index, f"Reward {index}")
                )
                interaction = self.admin_interaction()
                self.invoke(
                    app.levels.LevelsCog.rewards_add,
                    interaction,
                    1 + index,
                    role,
                )

        extra = self.guild.add_role(FakeRole(1605020, "Extra"))

        with mock.patch.object(
            app.levels, "get_entitlement",
            return_value=SimpleNamespace(tier="free"),
        ), mock.patch.object(
            app.levels.usage_caps,
            "append_cta",
            side_effect=lambda text: text + "\n\nCTA",
        ):
            interaction = self.admin_interaction()
            self.invoke(
                app.levels.LevelsCog.rewards_add,
                interaction,
                9,
                extra,
            )

        self.assertIn("up to **3**", interaction.response.messages[0][0])
        self.assertIn("CTA", interaction.response.messages[0][0])
        self.assertEqual(app.count_level_rewards(self.guild.id), 3)

    def test_pro_tier_has_no_cap(self):
        for index in range(4):
            role = self.guild.add_role(
                FakeRole(1605030 + index, f"Pro {index}")
            )

            with mock.patch.object(
                app.levels, "get_entitlement",
                return_value=SimpleNamespace(tier="pro"),
            ):
                interaction = self.admin_interaction()
                self.invoke(
                    app.levels.LevelsCog.rewards_add,
                    interaction,
                    1 + index,
                    role,
                )

        self.assertEqual(app.count_level_rewards(self.guild.id), 4)

    def test_announce_toggle_and_channel(self):
        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.announce_toggle, interaction, False
        )
        self.assertFalse(
            app.get_level_settings(self.guild.id).announce_enabled
        )

        channel = self.guild.add_channel(FakeChannel(CHANNEL_B))
        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.announce_channel, interaction, channel
        )
        self.assertEqual(
            app.get_level_settings(self.guild.id).announce_channel_id,
            channel.id,
        )

    def test_ignored_channel_commands(self):
        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.ignored_add,
            interaction,
            self.channel,
        )
        self.assertIn(self.channel.id, app.get_level_settings(
            self.guild.id
        ).ignored_channel_ids)

        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.ignored_remove,
            interaction,
            self.channel,
        )
        self.assertNotIn(self.channel.id, app.get_level_settings(
            self.guild.id
        ).ignored_channel_ids)

    def test_xp_set_triggers_multi_level_rewards(self):
        role_one = self.guild.add_role(FakeRole(1605040, "One"))
        role_three = self.guild.add_role(FakeRole(1605041, "Three"))
        app.add_level_reward(self.guild.id, 1, role_one.id)
        app.add_level_reward(self.guild.id, 3, role_three.id)

        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.xp_set,
            interaction,
            self.member,
            700,
        )

        self.assertEqual(self.profile().level, 4)
        self.assertIn(role_one, self.member.roles)
        self.assertIn(role_three, self.member.roles)
        self.assertEqual(len(self.channel.sent), 1)

    def test_xp_set_without_level_gain_does_not_announce(self):
        app.set_level_xp(self.guild.id, USER_A, 150)
        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.xp_set,
            interaction,
            self.member,
            160,
        )

        self.assertEqual(self.channel.sent, [])

    def test_xp_reset_keeps_roles(self):
        app.set_level_xp(self.guild.id, USER_A, 250)
        self.member.roles.append(self.role)

        interaction = self.admin_interaction()
        self.invoke(
            app.levels.LevelsCog.xp_reset,
            interaction,
            self.member,
        )

        self.assertEqual(self.profile().xp, 0)
        self.assertIn(self.role, self.member.roles)


class TestRegistryIntegration(unittest.TestCase):
    def test_spec_is_implemented_and_admin_commands_match(self):
        spec = registry.MODULE_SPECS["community.levels"]
        self.assertTrue(spec.implemented)
        self.assertIn("/levels rank", spec.commands)
        self.assertIn("/levels leaderboard", spec.commands)
        self.assertNotIn("/levels rank", spec.admin_commands)
        self.assertNotIn("/levels leaderboard", spec.admin_commands)
        self.assertIn("/levels rewards add", spec.admin_commands)
        self.assertIn("/levels xp reset", spec.admin_commands)

    def test_community_and_hybrid_presets_include_levels(self):
        self.assertIn(
            "community.levels",
            registry.enabled_modules_for_preset("community"),
        )
        self.assertIn(
            "community.levels",
            registry.enabled_modules_for_preset("hybrid"),
        )
        self.assertNotIn(
            "community.levels",
            registry.enabled_modules_for_preset("study"),
        )

    def test_command_tree_depth_and_names(self):
        group = app.bot.tree.get_command("levels")
        self.assertIsNotNone(group)
        self.assertEqual(group.name, "levels")

        def walk(command, depth=1):
            self.assertLessEqual(depth, 3, command.name)

            for child in getattr(command, "commands", ()):
                walk(child, depth + 1)

        walk(group)

        rewards = group.get_command("rewards")
        self.assertIsNotNone(rewards)
        self.assertEqual(
            {child.name for child in rewards.commands},
            {"add", "remove", "list"},
        )

    def test_help_hides_admin_commands_from_members(self):
        spec = registry.MODULE_SPECS["community.levels"]
        member_lines = "\n".join(
            app.modules_cog._help_lines(spec, False)
        )
        admin_lines = "\n".join(
            app.modules_cog._help_lines(spec, True)
        )

        self.assertIn("/levels rank", member_lines)
        self.assertIn("/levels leaderboard", member_lines)
        self.assertNotIn("/levels rewards add", member_lines)
        self.assertIn("/levels rewards add", admin_lines)

    def test_setup_show_lists_levels_when_enabled(self):
        reset_all()
        enable_levels()
        guild = FakeGuild()
        guild.me = FakeMe(guild)
        interaction = FakeInteraction(guild, FakeUser(manage_guild=True))
        asyncio.run(app.setup.setup_show.callback(interaction))

        embed = interaction.response.messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn("Levels", fields)
        self.assertIn("Role rewards: 0", fields["Levels"])


class TestPhase15Regressions(unittest.TestCase):
    def test_memes_admin_commands_are_still_marked(self):
        spec = registry.MODULE_SPECS["ai.memes"]
        self.assertTrue(spec.admin_commands)
        self.assertEqual(
            frozenset(spec.commands), frozenset(spec.admin_commands)
        )

    def test_implemented_registry_has_no_missing_presets(self):
        implemented = registry.implemented_module_ids()

        for module_id in implemented:
            registry.MODULE_SPECS[module_id]

        self.assertIn("community.levels", implemented)


if __name__ == "__main__":
    unittest.main()
