"""Phase 13 offline tests for the module platform (Step 1)."""

import asyncio
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from discord import app_commands

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase13_")

os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase13.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

registry = app.module_registry
runtime = app.modules_runtime

GUILD_A = 130000000000000001
GUILD_B = 130000000000000002
GUILD_C = 130000000000000003

LEGACY_NAMES = (
    "mystats",
    "leaderboard",
    "plan",
    "ask",
    "reset",
    "son_pool",
    "friend_add",
    "remove_friend",
    "friend_list",
    "friend_ping_message",
    "notification",
    "temp-hub",
    "ignored-vc",
    "presence-vc",
    "chat-channel",
    "reminder-mode",
)


class FakePermissions:
    def __init__(self, manage_guild=True):
        self.manage_guild = manage_guild


class FakeUser:
    def __init__(self, user_id=13001, manage_guild=True):
        self.id = user_id
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.bot = False
        self.guild_permissions = FakePermissions(manage_guild)


class FakeGuild:
    def __init__(self, guild_id, name="Phase 13 Guild"):
        self.id = guild_id
        self.name = name
        self.channels = []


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
    def __init__(self, guild, user=None):
        self.guild = guild
        self.user = user or FakeUser()
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.channel_id = 130000000000009001


def reset_all():
    conn = app.db_connect()

    for table in (
        "guild_module_state",
        "guild_modules",
        "guild_usage_monthly",
        "guild_entitlements",
        "study_sessions",
        "guild_configs",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()

    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.state.guild_entitlement_cache.clear()
    app.state.kick_timers.clear()
    app.state.ignored_channel_timers.clear()
    app.state.voice_warning_sent.clear()
    app.state.task_views.clear()
    app.state.plan_messages.clear()
    app.state.chat_histories.clear()
    app.state.chat_busy.clear()


def enabled_names(guild_id):
    return {
        registry.MODULE_SPECS[module_id].name
        for module_id in runtime.enabled_modules(guild_id) or ()
    }


class ModuleTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()


class TestRegistry(ModuleTestCase):
    def test_registry_validates(self):
        self.assertTrue(registry.validate_registry())

    def test_spec_keys_match_ids(self):
        for module_id, spec in registry.MODULE_SPECS.items():
            self.assertEqual(module_id, spec.id)
            self.assertTrue(module_id)
            self.assertEqual(module_id, module_id.strip().lower())

    def test_core_is_implemented_and_in_every_preset(self):
        self.assertTrue(registry.MODULE_SPECS["core"].implemented)

        for mode in registry.MODES:
            self.assertIn(
                "core", registry.enabled_modules_for_preset(mode), mode
            )

    def test_presets_only_reference_known_modules(self):
        for mode, preset in registry.PRESETS.items():
            for module_id in preset:
                self.assertIn(module_id, registry.MODULE_SPECS, mode)

    def test_study_preset_contents(self):
        self.assertEqual(
            registry.enabled_modules_for_preset("study"),
            frozenset(
                {
                    "core",
                    "shared.reminders",
                    "study.voice",
                    "study.stats",
                    "study.planner",
                    "ai.chat",
                    "ai.knowledge",
                    "community.welcome",
                    "community.auto_roles",
                }
            ),
        )

    def test_community_preset_contents(self):
        self.assertEqual(
            registry.enabled_modules_for_preset("community"),
            frozenset(
                {
                    "core",
                    "shared.reminders",
                    "community.levels",
                    "community.moderation",
                    "community.tickets",
                    "community.welcome",
                    "community.auto_roles",
                }
            ),
        )

    def test_unconfigured_is_core_only(self):
        self.assertEqual(
            registry.enabled_modules_for_preset("unconfigured"),
            frozenset({"core"}),
        )

    def test_custom_preset_is_core_only(self):
        self.assertEqual(
            registry.enabled_modules_for_preset("custom"),
            frozenset({"core"}),
        )

    def test_study_and_hybrid_disable_memes_and_onboarding(self):
        for mode in ("study", "hybrid"):
            enabled = registry.enabled_modules_for_preset(mode)
            self.assertNotIn("ai.memes", enabled, mode)
            self.assertNotIn("shared.onboarding", enabled, mode)

    def test_mode_labels_study_excludes_onboarding(self):
        study_label = registry.MODE_LABELS[registry.MODE_STUDY].lower()
        self.assertNotIn("onboarding", study_label)
        self.assertIn("timers", study_label)
        self.assertIn("stats", study_label)
        self.assertIn("planner", study_label)
        self.assertIn("ai", study_label)

    def test_legacy_seed_adds_onboarding_and_memes(self):
        seeded = registry.enabled_modules_for_legacy_seed()

        self.assertIn("shared.onboarding", seeded)
        self.assertIn("ai.memes", seeded)
        self.assertIn("study.voice", seeded)
        self.assertIn("ai.chat", seeded)
        self.assertTrue(
            registry.enabled_modules_for_preset("study") <= seeded
        )

    def test_unimplemented_modules_are_flagged(self):
        for module_id in (
            "community.mod_logs",
            "community.embeds",
            "community.verification",
        ):
            self.assertFalse(
                registry.MODULE_SPECS[module_id].implemented, module_id
            )

    def test_ai_memes_dependency_closure(self):
        self.assertEqual(
            registry.dependency_closure("ai.memes"),
            frozenset({"ai.memes", "ai.chat"}),
        )

    def test_dependent_closure_covers_ai_chat(self):
        dependents = registry.dependent_closure("ai.chat")
        self.assertIn("ai.chat", dependents)
        self.assertIn("ai.memes", dependents)


class TestDatabase(ModuleTestCase):
    def test_module_tables_exist(self):
        conn = app.db_connect()
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        conn.close()

        self.assertLessEqual(
            {
                "guild_module_state",
                "guild_modules",
                "guild_usage_monthly",
                "guild_entitlements",
            },
            tables,
        )

    def test_ensure_state_is_idempotent(self):
        app.ensure_guild_module_state(GUILD_A, "study", {"core"})
        app.ensure_guild_module_state(GUILD_A, "community", {"core"})

        state_row = app.get_guild_module_state(GUILD_A)
        self.assertEqual(state_row.mode, "study")
        self.assertEqual(state_row.preset_version, 1)

    def test_mode_switch_is_non_destructive(self):
        conn = app.db_connect()
        conn.execute(
            "INSERT INTO study_sessions "
            "(user_id, duration, session_date, guild_id) VALUES (?, ?, ?, ?)",
            (13001, 3600.0, "2026-12-16", GUILD_A),
        )
        conn.commit()
        conn.close()

        app.set_guild_mode(
            GUILD_A, "study", registry.enabled_modules_for_preset("study")
        )
        self.assertTrue(app.get_guild_modules(GUILD_A)["ai.chat"])

        app.set_guild_mode(GUILD_A, "unconfigured", {"core"})

        rows = app.get_guild_modules(GUILD_A)
        self.assertIn("ai.chat", rows)
        self.assertFalse(rows["ai.chat"])

        conn = app.db_connect()
        sessions = conn.execute(
            "SELECT COUNT(*) FROM study_sessions WHERE guild_id = ?",
            (GUILD_A,),
        ).fetchone()[0]
        conn.close()
        self.assertEqual(sessions, 1)

    def test_usage_increments_are_additive(self):
        app.increment_guild_usage(
            GUILD_A, "ai.chat", requests=1, input_tokens=10, output_tokens=20
        )
        row = app.increment_guild_usage(
            GUILD_A, "ai.chat", requests=1, input_tokens=5, output_tokens=7
        )

        self.assertEqual(row["requests"], 2)
        self.assertEqual(row["input_tokens"], 15)
        self.assertEqual(row["output_tokens"], 27)

        other = app.get_guild_usage_monthly(GUILD_B)
        self.assertEqual(other, {})

    def test_entitlement_defaults_to_instance_tier(self):
        row = app.ensure_guild_entitlement(GUILD_A)
        caps = app.config.plan_caps(row["plan"])

        self.assertEqual(row["plan"], app.config.DEFAULT_TIER)
        self.assertEqual(row["ai_monthly_requests_cap"], caps["requests"])
        self.assertEqual(row["ai_monthly_tokens_cap"], caps["tokens"])
        self.assertEqual(row["caps_version"], 1)

    def test_entitlement_upsert(self):
        app.ensure_guild_entitlement(GUILD_A)
        app.set_guild_entitlement(GUILD_A, "pro", 5000, 100000)

        row = app.get_guild_entitlement_row(GUILD_A)
        self.assertEqual(row["plan"], "pro")
        self.assertEqual(row["ai_monthly_requests_cap"], 5000)
        self.assertEqual(row["ai_monthly_tokens_cap"], 100000)


class TestRuntimeState(ModuleTestCase):
    def test_no_guild_has_no_modules(self):
        self.assertIsNone(runtime.enabled_modules(None))
        self.assertFalse(runtime.is_module_enabled(None, "ai.chat"))
        self.assertTrue(runtime.is_module_enabled(None, "core"))

    def test_unconfigured_guild_is_core_only(self):
        self.assertEqual(runtime.enabled_modules(GUILD_A), frozenset({"core"}))
        self.assertFalse(runtime.is_module_enabled(GUILD_A, "ai.chat"))

    def test_unimplemented_module_is_never_enabled(self):
        app.set_guild_mode(GUILD_A, "study", {"core", "community.giveaways"})

        self.assertFalse(
            runtime.is_module_enabled(GUILD_A, "community.giveaways")
        )

    def test_unknown_module_is_never_enabled(self):
        self.assertFalse(runtime.is_module_enabled(GUILD_A, "does.not.exist"))

    def test_cache_hit_and_toggle_invalidation(self):
        runtime.seed_guild(GUILD_A, legacy=False)

        self.assertFalse(runtime.is_module_enabled(GUILD_A, "ai.chat"))

        asyncio.run(
            runtime.set_module_enabled(GUILD_A, "ai.chat", True, 13001)
        )

        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.chat"))
        self.assertEqual(runtime.get_guild_mode(GUILD_A), "custom")

    def test_db_write_invalidates_cache(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.chat"))

        app.set_guild_mode(GUILD_A, "unconfigured", {"core"})

        self.assertFalse(runtime.is_module_enabled(GUILD_A, "ai.chat"))

    def test_apply_mode_reports_changes(self):
        enabled, disabled = asyncio.run(
            runtime.apply_mode(GUILD_A, "study")
        )

        self.assertIn("study.voice", enabled)
        self.assertEqual(disabled, frozenset())

        enabled, disabled = asyncio.run(
            runtime.apply_mode(GUILD_A, "community")
        )

        self.assertEqual(
            enabled,
            frozenset(
                {
                    "community.levels",
                    "community.moderation",
                    "community.tickets",
                }
            ),
        )
        self.assertIn("study.voice", disabled)

    def test_custom_mode_keeps_modules(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        before = runtime.enabled_modules(GUILD_A)

        asyncio.run(runtime.apply_mode(GUILD_A, "custom"))

        self.assertEqual(runtime.enabled_modules(GUILD_A), before)
        self.assertEqual(runtime.get_guild_mode(GUILD_A), "custom")

    def test_manual_toggle_moves_preset_to_custom(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        asyncio.run(
            runtime.set_module_enabled(GUILD_A, "ai.knowledge", False)
        )

        self.assertEqual(runtime.get_guild_mode(GUILD_A), "custom")
        self.assertFalse(
            runtime.is_module_enabled(GUILD_A, "ai.knowledge")
        )
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.chat"))

    def test_enabling_dependency_turns_on_ai_chat(self):
        enabled, _ = asyncio.run(
            runtime.set_module_enabled(GUILD_A, "ai.memes", True)
        )

        self.assertEqual(enabled, {"ai.chat", "ai.memes"})
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.chat"))
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.memes"))

    def test_disabling_ai_chat_also_disables_memes(self):
        asyncio.run(runtime.set_module_enabled(GUILD_A, "ai.memes", True))
        _, disabled = asyncio.run(
            runtime.set_module_enabled(GUILD_A, "ai.chat", False)
        )

        self.assertEqual(disabled, {"ai.chat", "ai.memes"})

    def test_core_cannot_be_disabled(self):
        with self.assertRaises(ValueError):
            asyncio.run(
                runtime.set_module_enabled(GUILD_A, "core", False)
            )

    def test_unimplemented_cannot_be_enabled(self):
        with self.assertRaises(ValueError):
            asyncio.run(
                runtime.set_module_enabled(GUILD_A, "community.giveaways", True)
            )

    def test_unknown_cannot_be_enabled(self):
        with self.assertRaises(KeyError):
            asyncio.run(
                runtime.set_module_enabled(GUILD_A, "nope.nope", True)
            )


class TestSeeding(ModuleTestCase):
    def test_new_guild_is_unconfigured(self):
        self.assertTrue(runtime.seed_guild(GUILD_A, legacy=False))

        self.assertEqual(runtime.get_guild_mode(GUILD_A), "unconfigured")
        self.assertEqual(runtime.enabled_modules(GUILD_A), frozenset({"core"}))

    def test_legacy_seed_enables_study_plus_extras(self):
        runtime.seed_guild(GUILD_A, legacy=True)

        self.assertEqual(runtime.get_guild_mode(GUILD_A), "study")
        enabled = runtime.enabled_modules(GUILD_A)

        self.assertIn("study.voice", enabled)
        self.assertIn("ai.memes", enabled)
        self.assertIn("shared.onboarding", enabled)

    def test_seed_never_overwrites_existing_state(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "community"))

        self.assertFalse(runtime.seed_guild(GUILD_A, legacy=True))
        self.assertEqual(runtime.get_guild_mode(GUILD_A), "community")


class TestGuards(ModuleTestCase):
    def _check(self, module_id, interaction):
        @runtime.require_module(module_id)
        async def handler(inner_interaction):
            return "ran"

        checks = handler.__discord_app_commands_checks__
        self.assertEqual(len(checks), 1)
        return asyncio.run(checks[0](interaction))

    def test_disabled_module_replies_ephemeral(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))

        self.assertFalse(self._check("study.stats", interaction))
        text, kwargs = interaction.response.messages[0]
        self.assertIn("disabled on this server", text)
        self.assertTrue(kwargs.get("ephemeral"))

    def test_enabled_module_passes(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        interaction = FakeInteraction(FakeGuild(GUILD_A))

        self.assertTrue(self._check("study.stats", interaction))
        self.assertEqual(interaction.response.messages, [])

    def test_dm_usage_is_not_gated(self):
        interaction = FakeInteraction(None)

        self.assertTrue(self._check("study.stats", interaction))

    def test_kb_ask_guard_blocks_when_disabled(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        command = app.knowledge.KnowledgeCog.kb_ask
        checks = command.callback.__discord_app_commands_checks__

        allowed = asyncio.run(checks[0](interaction))

        self.assertFalse(allowed)
        text, kwargs = interaction.response.messages[0]
        self.assertIn("Knowledge Base", text)
        self.assertTrue(kwargs.get("ephemeral"))


class TestCommandTree(ModuleTestCase):
    def walk(self, command, depth=1):
        yield command, depth

        for child in getattr(command, "commands", ()):
            yield from self.walk(child, depth + 1)

    def test_max_depth_is_three(self):
        for command in app.bot.tree.get_commands():
            for child, depth in self.walk(command):
                self.assertLessEqual(depth, 3, child.name)

    def test_canonical_top_level_commands(self):
        names = {command.name for command in app.bot.tree.get_commands()}

        self.assertLessEqual(
            {
                "help",
                "modules",
                "setup",
                "study",
                "ai",
                "kb",
                "memes",
                "remind",
            },
            names,
        )

    def test_no_legacy_top_level_names(self):
        names = {command.name for command in app.bot.tree.get_commands()}

        for legacy in LEGACY_NAMES:
            self.assertNotIn(legacy, names)

        self.assertIsNone(app.bot.get_command("help"))
        self.assertIsNone(app.bot.help_command)

    def test_setup_depth_three(self):
        setup = app.bot.tree.get_command("setup")
        self.assertIsNotNone(setup)

        for group in ("study", "ai", "onboarding"):
            child = setup.get_command(group)
            self.assertIsNotNone(child, group)

            for command in child.commands:
                self.assertEqual(len(command.qualified_name.split(" ")), 3)

    def test_study_friend_subgroup_is_depth_three(self):
        study = app.bot.tree.get_command("study")
        friend = study.get_command("friend")

        self.assertIsNotNone(friend)
        self.assertEqual(friend.name, "friend")
        self.assertEqual(
            {child.name for child in friend.commands},
            {"add", "remove", "list", "message"},
        )

        for child in friend.commands:
            self.assertEqual(
                child.qualified_name, f"study friend {child.name}"
            )

    def test_unimplemented_modules_are_not_registered(self):
        names = {command.name for command in app.bot.tree.get_commands()}

        for reserved in ("giveaway", "poll"):
            self.assertNotIn(reserved, names)


class TestModulesCog(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("ModulesCog")
        self.assertIsNotNone(self.cog)
        self.modules = app.modules_cog.ModulesCog

    def invoke(self, command_name, interaction, *args):
        command = self.cog.modules.get_command(command_name)
        self.assertIsNotNone(command)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction

    def help_embed(self, interaction):
        return interaction.response.messages[0][1]["embed"]

    def test_modules_list_shows_implemented_only(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        self.invoke("list", interaction)

        embed = self.help_embed(interaction)
        values = "\n".join(field.value for field in embed.fields)

        self.assertIn("study.voice", values)
        self.assertIn("community.levels", values)
        self.assertIn("community.tickets", values)
        self.assertNotIn("community.giveaways", values)
        self.assertIn("Unconfigured", embed.description)

    def test_modules_enable_rejects_unimplemented(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        self.invoke("enable", interaction, "community.giveaways")

        self.assertIn("not available yet", interaction.response.messages[0][0])
        self.assertFalse(
            runtime.is_module_enabled(GUILD_A, "community.giveaways")
        )

    def test_modules_enable_rejects_unknown(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        self.invoke("enable", interaction, "nope.nope")

        self.assertIn("Unknown module", interaction.response.messages[0][0])

    def test_modules_enable_requires_manage_server(self):
        user = FakeUser(manage_guild=False)
        interaction = FakeInteraction(FakeGuild(GUILD_A), user)
        self.invoke("enable", interaction, "ai.chat")

        self.assertIn("Manage Server", interaction.response.messages[0][0])
        self.assertFalse(runtime.is_module_enabled(GUILD_A, "ai.chat"))

    def test_modules_disable_rejects_core(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        self.invoke("disable", interaction, "core")

        self.assertIn("core module cannot be disabled", interaction.response.messages[0][0])

    def test_modules_enable_applies_and_writes_custom_mode(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        self.invoke("enable", interaction, "ai.memes")

        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.chat"))
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.memes"))
        self.assertEqual(runtime.get_guild_mode(GUILD_A), "custom")
        self.assertIn("Enabled", interaction.response.messages[0][0])

    def test_help_hides_disabled_modules(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )

        text = self.help_embed(interaction).description

        self.assertIn("**Core**", text)
        self.assertNotIn("**Study Voice**", text)
        self.assertNotIn("**AI Chat**", text)

    def test_help_lists_core_leaf_commands(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )

        text = self.help_embed(interaction).description

        for command in (
            "/help",
            "/modules list",
            "/modules enable",
            "/modules disable",
            "/setup mode",
            "/setup show",
        ):
            self.assertIn(f"`{command}`", text)

    def test_single_page_help_uses_response_only(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )

        self.assertEqual(len(interaction.response.messages), 1)
        _, kwargs = interaction.response.messages[0]
        self.assertIn("embed", kwargs)
        self.assertNotIn("embeds", kwargs)
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(interaction.followup.messages, [])
        self.assertLessEqual(len(kwargs["embed"]), 3800)
        self.assertLess(len(kwargs["embed"]), 6000)

    def test_help_shows_enabled_modules(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )

        text = self.help_embed(interaction).description

        self.assertIn("**Study Voice**", text)
        self.assertIn("**AI Chat**", text)
        self.assertIn("**Welcome**", text)

    def test_help_command_values_use_canonical_paths(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )

        values = self.help_embed(interaction).description

        self.assertIn("/study stats", values)
        self.assertIn("/study friend add", values)
        self.assertIn("/ai reset", values)
        self.assertNotIn("/mystats", values)


class TestSetupCommands(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("SetupCog")

    def test_setup_mode_applies_preset(self):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        choice = app_commands.Choice(name="Study", value="study")

        asyncio.run(
            app.setup.setup_mode.callback(interaction, choice)
        )

        self.assertEqual(runtime.get_guild_mode(GUILD_A), "study")
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "study.stats"))
        self.assertIn("Mode set to **study**", interaction.response.messages[0][0])

    def test_setup_show_reports_mode_and_modules(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        interaction = FakeInteraction(FakeGuild(GUILD_A))

        asyncio.run(app.setup.setup_show.callback(interaction))

        embed = interaction.response.messages[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}

        self.assertIn("Mode", fields)
        self.assertEqual(fields["Mode"], "`study`")
        self.assertIn("Preset version", fields)
        self.assertIn("Study Voice", fields["Enabled modules"])

    def test_setup_mode_requires_manage_server(self):
        user = FakeUser(manage_guild=False)
        interaction = FakeInteraction(FakeGuild(GUILD_A), user)
        choice = app_commands.Choice(name="Study", value="study")

        asyncio.run(
            app.setup.setup_mode.callback(interaction, choice)
        )

        self.assertIn("Manage Server", interaction.response.messages[0][0])
        self.assertEqual(runtime.get_guild_mode(GUILD_A), "unconfigured")

    def test_ignored_vc_action_add_and_remove(self):
        guild = FakeGuild(GUILD_A)
        channel = SimpleNamespace(id=130000000000005001, mention="#ignored")
        add = FakeInteraction(guild)
        remove = FakeInteraction(guild)

        asyncio.run(
            app.setup.ignored_vc_command.callback(add, "add", channel)
        )
        self.assertIn(
            channel.id, app.get_guild_config(GUILD_A).ignored_voice_ids
        )

        asyncio.run(
            app.setup.ignored_vc_command.callback(remove, "remove", channel)
        )
        self.assertNotIn(
            channel.id, app.get_guild_config(GUILD_A).ignored_voice_ids
        )

    def test_presence_vc_action_add_and_remove(self):
        guild = FakeGuild(GUILD_A)
        channel = SimpleNamespace(id=130000000000005002, mention="#presence")
        add = FakeInteraction(guild)
        remove = FakeInteraction(guild)

        asyncio.run(
            app.setup.presence_vc_command.callback(
                add, "add", channel, "StudyWithUs"
            )
        )
        self.assertEqual(
            app.get_guild_config(GUILD_A).presence_voice_ids[channel.id],
            "StudyWithUs",
        )

        asyncio.run(
            app.setup.presence_vc_command.callback(remove, "remove", channel)
        )
        self.assertNotIn(
            channel.id, app.get_guild_config(GUILD_A).presence_voice_ids
        )

    def test_chat_channel_action_add_and_remove(self):
        guild = FakeGuild(GUILD_A)
        channel = SimpleNamespace(id=130000000000005003, mention="#ai")
        add = FakeInteraction(guild)
        remove = FakeInteraction(guild)

        asyncio.run(
            app.setup.chat_channel_command.callback(add, "add", channel)
        )
        self.assertIn(
            channel.id, app.get_guild_config(GUILD_A).chat_channel_ids
        )

        asyncio.run(
            app.setup.chat_channel_command.callback(remove, "remove", channel)
        )
        self.assertNotIn(
            channel.id, app.get_guild_config(GUILD_A).chat_channel_ids
        )


class TestDisableHooks(ModuleTestCase):
    def test_reminders_loop_is_never_stopped_by_a_hook(self):
        self.assertNotIn("shared.reminders", runtime._disable_hooks)

    def test_voice_and_planner_and_chat_hooks_registered(self):
        for module_id in ("study.voice", "study.planner", "ai.chat"):
            self.assertIn(module_id, runtime._disable_hooks)

    def test_study_voice_hook_is_guild_scoped(self):
        task_a = mock.Mock()
        task_b = mock.Mock()
        app.state.kick_timers[(GUILD_A, 1)] = {"task": task_a}
        app.state.kick_timers[(GUILD_B, 1)] = {"task": task_b}
        app.state.ignored_channel_timers[(GUILD_A, 2)] = {
            "task": mock.Mock()
        }
        app.state.voice_warning_sent.add((GUILD_A, 1))

        asyncio.run(app.voice._disable_study_voice(GUILD_A))

        self.assertNotIn((GUILD_A, 1), app.state.kick_timers)
        self.assertIn((GUILD_B, 1), app.state.kick_timers)
        self.assertNotIn((GUILD_A, 2), app.state.ignored_channel_timers)
        self.assertNotIn((GUILD_A, 1), app.state.voice_warning_sent)
        task_a.cancel.assert_called_once()
        task_b.cancel.assert_not_called()

    def test_planner_hook_is_guild_scoped(self):
        app.state.task_views[1] = SimpleNamespace(guild_id=GUILD_A)
        app.state.task_views[2] = SimpleNamespace(guild_id=GUILD_B)
        app.state.plan_messages[(7, GUILD_A)] = [(1, 2)]
        app.state.plan_messages[(7, GUILD_B)] = [(3, 4)]

        asyncio.run(app.planner._disable_study_planner(GUILD_A))

        self.assertNotIn(1, app.state.task_views)
        self.assertIn(2, app.state.task_views)
        self.assertNotIn((7, GUILD_A), app.state.plan_messages)
        self.assertIn((7, GUILD_B), app.state.plan_messages)

    def test_ai_chat_hook_is_guild_and_dm_scoped(self):
        channel_a = 130000000000007001
        channel_b = 130000000000007002
        dm_channel = 130000000000007003

        app.state.chat_histories[(channel_a, 1)] = []
        app.state.chat_histories[(channel_b, 1)] = []
        app.state.chat_histories[(dm_channel, 1)] = []
        app.state.chat_busy[(channel_a, 1)] = "req"

        bot = SimpleNamespace(
            get_guild=lambda guild_id: (
                SimpleNamespace(channels=[SimpleNamespace(id=channel_a)])
                if guild_id == GUILD_A
                else SimpleNamespace(
                    channels=[SimpleNamespace(id=channel_b)]
                )
            )
        )
        previous = app.state.active_bot
        app.state.active_bot = bot

        try:
            asyncio.run(app.ai_chat._disable_ai_chat(GUILD_A))
        finally:
            app.state.active_bot = previous

        self.assertNotIn((channel_a, 1), app.state.chat_histories)
        self.assertNotIn((channel_a, 1), app.state.chat_busy)
        self.assertIn((channel_b, 1), app.state.chat_histories)
        self.assertIn((dm_channel, 1), app.state.chat_histories)

    def test_mode_switch_runs_hooks_only_for_disabled_modules(self):
        hook = mock.AsyncMock()
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))

        with mock.patch.dict(
            runtime._disable_hooks, {"study.voice": hook}
        ):
            asyncio.run(runtime.apply_mode(GUILD_A, "community"))

        hook.assert_awaited_once_with(GUILD_A)

    def test_enabling_study_mode_never_kicks_or_reconciles(self):
        reconcile = mock.AsyncMock()

        with mock.patch.object(
            app.voice.VoiceCog,
            "reconcile_presence_channels",
            new=reconcile,
        ):
            asyncio.run(runtime.apply_mode(GUILD_A, "study"))

        reconcile.assert_not_called()
        self.assertEqual(app.state.kick_timers, {})
        self.assertEqual(app.state.ignored_channel_timers, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
