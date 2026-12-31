"""Phase 15 offline tests: role-aware help, join quick-start, CTAs, fleet views."""

import asyncio
import dataclasses
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import discord

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase15_")

os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase15.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["IGENTIC_UPGRADE_URL"] = ""
os.environ["IGENTIC_SUPPORT_URL"] = ""

import i_GENTIC as app  # noqa: E402

registry = app.module_registry
runtime = app.modules_runtime
usage_caps = app.usage_caps
config = app.config

GUILD_A = 150000000000000001
GUILD_B = 150000000000000002
GUILD_C = 150000000000000003
USER_ID = 15001
CHANNEL_ID = 150000000000009001


class FakePermissions:
    def __init__(
        self,
        manage_guild=False,
        administrator=False,
        view_channel=True,
        send_messages=True,
        embed_links=True,
    ):
        self.manage_guild = manage_guild
        self.administrator = administrator
        self.view_channel = view_channel
        self.send_messages = send_messages
        self.embed_links = embed_links


class FakeUser:
    def __init__(
        self,
        user_id=USER_ID,
        manage_guild=True,
        administrator=False,
    ):
        self.id = user_id
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.bot = False
        self.guild_permissions = FakePermissions(
            manage_guild=manage_guild,
            administrator=administrator,
        )


class FakeGuild:
    def __init__(
        self,
        guild_id,
        name="Phase 15 Guild",
        system_channel=None,
        text_channels=None,
    ):
        self.id = guild_id
        self.name = name
        self.system_channel = system_channel
        self.text_channels = list(text_channels or [])
        self.me = object()
        self.channels = []


class FakeChannel:
    def __init__(self, channel_id=CHANNEL_ID, permissions=None, error=None):
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.permissions = permissions or FakePermissions()
        self.error = error
        self.sent = []

    def permissions_for(self, member):
        return self.permissions

    async def send(self, content=None, **kwargs):
        if self.error is not None:
            raise self.error
        self.sent.append((content, kwargs))
        return SimpleNamespace(id=len(self.sent))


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
        self.channel_id = CHANNEL_ID


class FakeContext:
    def __init__(self, author_id=USER_ID, is_owner=False):
        self.author = SimpleNamespace(id=author_id)
        self.bot = SimpleNamespace(
            is_owner=mock.AsyncMock(return_value=is_owner)
        )
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


class FakeForbidden(discord.Forbidden):
    def __init__(self):
        pass


class FakeHTTPException(discord.HTTPException):
    def __init__(self):
        pass


def reset_all():
    conn = app.db_connect()

    for table in (
        "guild_module_state",
        "guild_modules",
        "guild_usage_monthly",
        "guild_entitlements",
        "guild_configs",
        "feature_usage",
        "ai_usage",
        "study_sessions",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.state.guild_entitlement_cache.clear()
    app.state.guild_config_cache.clear()
    app.state.chat_histories.clear()
    app.state.chat_busy.clear()
    app.state.kb_aliases.clear()


class ModuleTestCase(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()


class TestRegistryMetadata(ModuleTestCase):
    def test_every_command_has_description_and_category_metadata(self):
        for spec in registry.implemented_modules():
            self.assertTrue(spec.emoji.strip(), spec.id)
            self.assertTrue(spec.tagline.strip(), spec.id)

            for command in spec.commands:
                description = spec.description_for(command)
                self.assertTrue(description, f"{spec.id}: {command}")
                self.assertTrue(
                    description.isascii(), f"{spec.id}: {command}"
                )

    def test_admin_commands_are_subsets(self):
        for spec in registry.MODULE_SPECS.values():
            self.assertLessEqual(
                set(spec.admin_commands), set(spec.commands), spec.id
            )

    def test_member_and_admin_helpers(self):
        core = registry.MODULE_SPECS["core"]

        self.assertIn("/help", core.member_commands)
        self.assertNotIn("/setup mode", core.member_commands)
        self.assertIn("/setup mode", core.admin_only_commands)

    def test_kb_and_memes_match_actual_permissions(self):
        kb = registry.MODULE_SPECS["ai.knowledge"]
        memes = registry.MODULE_SPECS["ai.memes"]

        self.assertEqual(kb.member_commands, ("/kb ask",))
        self.assertIn("/kb list", kb.admin_only_commands)
        self.assertEqual(memes.member_commands, ())
        self.assertEqual(
            set(memes.admin_only_commands), set(memes.commands)
        )


class TestRoleAwareHelp(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("ModulesCog")
        self.assertIsNotNone(self.cog)
        self.modules = app.modules_cog.ModulesCog

    def help_interaction(self, user):
        interaction = FakeInteraction(FakeGuild(GUILD_A), user)
        asyncio.run(
            self.modules.help_command.callback(self.cog, interaction)
        )
        return interaction

    def help_embeds(self, user):
        interaction = self.help_interaction(user)
        embeds = []

        for _, kwargs in interaction.response.messages:
            if "embed" in kwargs:
                embeds.append(kwargs["embed"])
            embeds.extend(kwargs.get("embeds", ()))

        for _, kwargs in interaction.followup.messages:
            if "embed" in kwargs:
                embeds.append(kwargs["embed"])
            embeds.extend(kwargs.get("embeds", ()))

        return embeds

    def help_embed(self, user):
        embeds = self.help_embeds(user)
        # Return the first embed for description checks, but keep all for footer checks
        return embeds[0] if embeds else None

    def help_embeds_all(self, user):
        return self.help_embeds(user)

    def test_member_hides_admin_commands_and_all_admin_sections(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        asyncio.run(runtime.set_module_enabled(GUILD_A, "ai.memes", True))
        values = self.help_embed(FakeUser(manage_guild=False)).description

        self.assertIn("`/help`", values)
        self.assertNotIn("/setup mode", values)
        self.assertNotIn("/modules enable", values)
        self.assertIn("`/study stats`", values)
        self.assertIn("`/kb ask`", values)
        self.assertNotIn("/kb list", values)
        self.assertNotIn(registry.MODULE_SPECS["ai.memes"].name, values)
        self.assertNotIn("🔒", values)
        self.assertIn("Showing member commands.", values)

    def test_admin_sees_everything_with_padlock_outside_code_span(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        asyncio.run(runtime.set_module_enabled(GUILD_A, "ai.memes", True))
        embeds = self.help_embeds_all(FakeUser(manage_guild=True))
        values = embeds[0].description
        memes = registry.MODULE_SPECS["ai.memes"]

        self.assertIn("🔒 `/setup mode`", values)
        self.assertIn("`/help`", values)
        self.assertNotIn("🔒 `/help`", values)
        self.assertIn("`/kb list`", values)
        self.assertIn(memes.name, values)
        self.assertIn("🔒 `/memes add`", values)
        self.assertIn("Showing all commands", values)
        # Padlock legend footer is on the last embed page
        self.assertIn("🔒", embeds[-1].footer.text)

    def test_administrator_permission_gets_admin_view(self):
        runtime.seed_guild(GUILD_A, legacy=True)
        embed = self.help_embed(
            FakeUser(manage_guild=False, administrator=True)
        )

        self.assertIn("🔒 `/setup mode`", embed.description)

    def test_title_and_copy_use_configured_brand(self):
        runtime.seed_guild(GUILD_A, legacy=True)

        with mock.patch.object(config, "BOT_NAME", "Acme Study Bot"):
            embed = self.help_embed(FakeUser(manage_guild=False))

        self.assertIn("Acme Study Bot", embed.title)

    def test_category_blocks_include_emoji_taglines_and_descriptions(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        values = self.help_embed(FakeUser(manage_guild=True)).description

        self.assertIn("🧭 **Core**", values)
        self.assertIn(
            "*Help, modules, and the essential server controls.*", values
        )
        self.assertIn(
            "`/help`: Show the commands available to you on this server.",
            values,
        )

    def test_clickable_mentions_use_available_command_ids(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        ids = {"help": 101, "setup": 202}

        with mock.patch.object(
            self.cog,
            "_help_command_ids",
            new=mock.AsyncMock(return_value=ids),
        ):
            values = self.help_embed(
                FakeUser(manage_guild=True)
            ).description

        self.assertIn("</help:101>", values)
        self.assertIn("</setup mode:202>", values)
        self.assertNotIn("🔒 `/setup mode`", values)

    def test_long_help_splits_whole_category_blocks(self):
        specs = []

        for index in range(6):
            commands = tuple(
                f"/long{index} action{number}" for number in range(8)
            )
            specs.append(
                registry.ModuleSpec(
                    id=f"test.long{index}",
                    name=f"Long Category {index}",
                    description="Long test category.",
                    category="test",
                    emoji="🧪",
                    tagline=f"Tagline for long category {index}.",
                    commands=commands,
                    command_descriptions={
                        command: (
                            "A detailed description padded to make the "
                            "help output long enough for pagination"
                        )
                        for command in commands
                    },
                )
            )

        enabled = frozenset(spec.id for spec in specs)

        with (
            mock.patch.object(
                registry, "implemented_modules", return_value=specs
            ),
            mock.patch.object(runtime, "enabled_modules", return_value=enabled),
        ):
            interaction = self.help_interaction(FakeUser(manage_guild=True))

        response_kwargs = interaction.response.messages[0][1]
        self.assertIn("embed", response_kwargs)
        self.assertNotIn("embeds", response_kwargs)
        self.assertTrue(response_kwargs["ephemeral"])

        followup_embeds = [
            kwargs["embed"]
            for _, kwargs in interaction.followup.messages
        ]
        embeds = [response_kwargs["embed"], *followup_embeds]

        self.assertGreater(len(embeds), 1)
        self.assertEqual(len(followup_embeds), len(embeds) - 1)

        for embed in embeds:
            self.assertLessEqual(len(embed.description), 4096)
            self.assertLessEqual(len(embed), 3800)
            self.assertLess(len(embed), 6000)

        for spec in specs:
            matching = [
                embed
                for embed in embeds
                if f"**{spec.name}**" in embed.description
            ]
            self.assertEqual(len(matching), 1, spec.name)
            text = matching[0].description

            for command in spec.commands:
                self.assertIn(command, text)

    def test_help_stays_inside_discord_limits(self):
        module_ids = [
            spec.id
            for spec in registry.implemented_modules()
            if spec.id != registry.CORE_MODULE_ID
        ]

        for module_id in module_ids:
            asyncio.run(
                runtime.set_module_enabled(GUILD_A, module_id, True)
            )

        embeds = self.help_embeds(FakeUser(manage_guild=True))

        self.assertGreaterEqual(len(embeds), 1)

        for embed in embeds:
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(len(embed.title), 256)
            self.assertLessEqual(len(embed), 3800)
            self.assertLess(len(embed), 6000)


class TestSetupBranding(ModuleTestCase):
    def test_setup_show_uses_configured_brand(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        interaction = FakeInteraction(FakeGuild(GUILD_A))

        with mock.patch.object(config, "BOT_NAME", "Acme Study Bot"):
            asyncio.run(app.setup.setup_show.callback(interaction))

        embed = interaction.response.messages[0][1]["embed"]

        self.assertIn("Acme Study Bot", embed.title)
        self.assertNotIn("i-GENTIC setup", embed.title)


class TestGuildJoinQuickStart(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("ModulesCog")
        self.assertIsNotNone(self.cog)

    def join(self, guild):
        asyncio.run(self.cog.on_guild_join(guild))
        return guild

    def test_join_seeds_modules_entitlement_and_sends_quick_start(self):
        channel = FakeChannel()
        guild = self.join(
            FakeGuild(GUILD_A, system_channel=channel, text_channels=[channel])
        )

        module_state = app.db.get_guild_module_state(GUILD_A)
        entitlement = app.db.get_guild_entitlement_row(GUILD_A)

        self.assertIsNotNone(module_state)
        self.assertEqual(module_state.mode, registry.MODE_UNCONFIGURED)
        self.assertIsNotNone(entitlement)
        self.assertEqual(len(channel.sent), 1)

        embed = channel.sent[0][1]["embed"]
        values = "\n".join(field.value for field in embed.fields)

        self.assertIn(config.BOT_NAME, embed.title)
        self.assertIn(guild.name, embed.description)
        self.assertIn("/setup mode", values)
        self.assertIn("/setup show", values)
        self.assertIn("/help", values)

    def test_rejoin_preserves_existing_mode_and_entitlement(self):
        asyncio.run(runtime.apply_mode(GUILD_A, "study"))
        app.set_guild_entitlement(GUILD_A, "pro", 500, 9000)
        channel = FakeChannel()

        self.join(FakeGuild(GUILD_A, text_channels=[channel]))

        self.assertEqual(runtime.get_guild_mode(GUILD_A), "study")
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "study.voice"))
        self.assertEqual(
            app.db.get_guild_entitlement_row(GUILD_A)["plan"], "pro"
        )

    def test_pro_guild_ids_seed_legacy_study_mode(self):
        with mock.patch.object(
            config, "PRO_GUILD_IDS", frozenset({GUILD_C})
        ):
            self.join(FakeGuild(GUILD_C, text_channels=[FakeChannel()]))

        self.assertEqual(runtime.get_guild_mode(GUILD_C), "study")

    def test_quick_start_uses_brand_and_optional_support_url(self):
        channel = FakeChannel()

        with mock.patch.object(config, "BOT_NAME", "Acme Bot"), \
                mock.patch.object(config, "SUPPORT_URL", "https://acme.test"):
            self.join(
                FakeGuild(GUILD_A, text_channels=[channel])
            )

        embed = channel.sent[0][1]["embed"]
        fields = {field.name: field.value for field in embed.fields}

        self.assertIn("Acme Bot", embed.title)
        self.assertIn("Need help?", fields)
        self.assertEqual(fields["Need help?"], "https://acme.test")
        self.assertIn("Acme Bot", embed.footer.text)

    def test_quick_start_omits_support_field_when_unset(self):
        channel = FakeChannel()

        with mock.patch.object(config, "SUPPORT_URL", ""):
            self.join(FakeGuild(GUILD_A, text_channels=[channel]))

        embed = channel.sent[0][1]["embed"]
        names = {field.name for field in embed.fields}

        self.assertNotIn("Need help?", names)

    def test_falls_back_to_first_writable_text_channel(self):
        blocked = FakeChannel(
            channel_id=CHANNEL_ID,
            permissions=FakePermissions(send_messages=False),
        )
        writable = FakeChannel(
            channel_id=CHANNEL_ID + 1,
            permissions=FakePermissions(),
        )

        self.join(
            FakeGuild(GUILD_A, text_channels=[blocked, writable])
        )

        self.assertEqual(blocked.sent, [])
        self.assertEqual(len(writable.sent), 1)

    def test_no_writable_channel_is_a_noop(self):
        blocked = FakeChannel(
            permissions=FakePermissions(view_channel=False)
        )
        other = FakeChannel(
            channel_id=CHANNEL_ID + 1,
            permissions=FakePermissions(embed_links=False),
        )

        self.join(FakeGuild(GUILD_A, text_channels=[blocked, other]))

        self.assertEqual(blocked.sent, [])
        self.assertEqual(other.sent, [])

    def test_forbidden_send_is_a_noop(self):
        channel = FakeChannel(error=FakeForbidden())

        self.join(FakeGuild(GUILD_A, text_channels=[channel]))

        self.assertEqual(channel.sent, [])
        self.assertIsNotNone(app.db.get_guild_module_state(GUILD_A))

    def test_http_exception_send_is_a_noop(self):
        channel = FakeChannel(error=FakeHTTPException())

        self.join(FakeGuild(GUILD_A, text_channels=[channel]))

        self.assertEqual(channel.sent, [])


class TestCtaHooks(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("ModulesCog")
        self.assertIsNotNone(self.cog)

    def blocked_status(self, blocked="requests"):
        return usage_caps.MonthlyCapStatus(
            allowed=False,
            blocked=blocked,
            period="2026-12",
            plan="free",
            requests=50,
            request_cap=50,
            tokens=1000,
            token_cap=1000,
            reset_text="2027-01-01 00:00 UTC",
        )

    def enable(self, module_id):
        interaction = FakeInteraction(FakeGuild(GUILD_A))
        command = self.cog.modules.get_command("enable")
        asyncio.run(
            command.callback(self.cog, interaction, module_id)
        )
        return interaction

    def test_defaults_are_empty(self):
        self.assertEqual(config.UPGRADE_URL, "")
        self.assertEqual(config.SUPPORT_URL, "")
        self.assertEqual(usage_caps.cta_line(), "")
        self.assertEqual(
            usage_caps.append_cta("unchanged copy"), "unchanged copy"
        )

    def test_upgrade_and_support_line(self):
        with mock.patch.object(
            config, "UPGRADE_URL", "https://upgrade.test"
        ), mock.patch.object(
            config, "SUPPORT_URL", "https://support.test"
        ):
            line = usage_caps.cta_line()

        self.assertTrue(line.startswith("Need a higher limit?"))
        self.assertIn("Upgrade: https://upgrade.test", line)
        self.assertIn("Support: https://support.test", line)

    def test_support_only_line(self):
        with mock.patch.object(
            config, "UPGRADE_URL", ""
        ), mock.patch.object(
            config, "SUPPORT_URL", "https://support.test"
        ):
            line = usage_caps.cta_line()

        self.assertTrue(line.startswith("Need help?"))
        self.assertNotIn("Upgrade:", line)

    def test_cap_message_includes_cta_when_configured(self):
        with mock.patch.object(
            config, "UPGRADE_URL", "https://upgrade.test"
        ):
            message = usage_caps.cap_block_message(
                self.blocked_status()
            )

        self.assertIn("monthly AI request limit", message)
        self.assertIn("Upgrade: https://upgrade.test", message)

    def test_cap_message_unchanged_without_urls(self):
        message = usage_caps.cap_block_message(self.blocked_status())

        self.assertTrue(message.startswith("❌ This server has reached"))
        self.assertNotIn("Upgrade:", message)
        self.assertNotIn("Support:", message)
        self.assertEqual(message, message.rstrip())

    def test_pro_required_message_is_unchanged_without_urls(self):
        self.assertEqual(
            usage_caps.pro_required_message("AI Memes"),
            "❌ **AI Memes** requires the Pro plan on this server.",
        )

    def test_pro_gate_denies_free_guild_with_cta(self):
        app.set_guild_entitlement(GUILD_A, "free")
        spec = registry.MODULE_SPECS["ai.memes"]
        pro_spec = dataclasses.replace(spec, pro_only=True)

        with mock.patch.dict(
            registry.MODULE_SPECS, {"ai.memes": pro_spec}
        ), mock.patch.object(
            config, "UPGRADE_URL", "https://upgrade.test"
        ), mock.patch.object(
            config, "SUPPORT_URL", ""
        ):
            interaction = self.enable("ai.memes")

        message = interaction.response.messages[0][0]

        self.assertIn("requires the Pro plan", message)
        self.assertIn("Upgrade: https://upgrade.test", message)
        self.assertFalse(runtime.is_module_enabled(GUILD_A, "ai.memes"))

    def test_pro_gate_denial_unchanged_without_urls(self):
        app.set_guild_entitlement(GUILD_A, "free")
        spec = registry.MODULE_SPECS["ai.memes"]
        pro_spec = dataclasses.replace(spec, pro_only=True)

        with mock.patch.dict(
            registry.MODULE_SPECS, {"ai.memes": pro_spec}
        ):
            interaction = self.enable("ai.memes")

        self.assertEqual(
            interaction.response.messages[0][0],
            "❌ **AI Memes** requires the Pro plan on this server.",
        )

    def test_pro_gate_allows_pro_guild(self):
        app.set_guild_entitlement(GUILD_A, "pro")
        spec = registry.MODULE_SPECS["ai.memes"]
        pro_spec = dataclasses.replace(spec, pro_only=True)

        with mock.patch.dict(
            registry.MODULE_SPECS, {"ai.memes": pro_spec}
        ):
            interaction = self.enable("ai.memes")

        self.assertIn("Enabled", interaction.response.messages[0][0])
        self.assertTrue(runtime.is_module_enabled(GUILD_A, "ai.memes"))


class TestOwnerFleetCommands(ModuleTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("OwnerCog")
        self.assertIsNotNone(self.cog)

    def run_command(self, name, ctx, *args):
        command = self.cog.entitlement_group.get_command(name)
        self.assertIsNotNone(command)
        asyncio.run(command.callback(self.cog, ctx, *args))
        return ctx

    def guild_names(self, names):
        def lookup(guild_id):
            name = names.get(guild_id)

            if name is None:
                return None

            return SimpleNamespace(name=name)

        return mock.patch.object(
            self.cog.bot, "get_guild", side_effect=lookup
        )

    def test_entitlement_remains_prefix_only(self):
        self.assertIsNone(app.bot.tree.get_command("entitlement"))

    def test_list_shows_effective_plans_caps_and_names(self):
        app.set_guild_entitlement(GUILD_A, "free")
        app.set_guild_entitlement(GUILD_B, "pro")
        app.set_guild_entitlement(GUILD_C, "free", 10, 100)
        free_caps = config.plan_caps("free")
        pro_caps = config.plan_caps("pro")

        with self.guild_names(
            {GUILD_A: "Alpha Guild", GUILD_B: "Beta Guild"}
        ):
            ctx = self.run_command("list", FakeContext())

        message = ctx.sent[0]

        self.assertIn("**Guild entitlements", message)
        self.assertIn("(3)", message)
        self.assertIn(
            f"Alpha Guild ({GUILD_A}) — free • "
            f"req cap {free_caps['requests']:,} • "
            f"tok cap {free_caps['tokens']:,}",
            message,
        )
        self.assertIn(
            f"Beta Guild ({GUILD_B}) — pro • "
            f"req cap {pro_caps['requests']:,} • "
            f"tok cap {pro_caps['tokens']:,}",
            message,
        )
        self.assertIn(f"{GUILD_C} — free • req cap 10 • tok cap 100", message)

    def test_list_effective_plan_respects_pro_guild_ids(self):
        app.set_guild_entitlement(GUILD_A, "free")

        with mock.patch.object(
            config, "PRO_GUILD_IDS", frozenset({GUILD_A})
        ):
            pro_ctx = self.run_command("list", FakeContext(), "pro")
            free_ctx = self.run_command("list", FakeContext(), "free")

        self.assertIn(f"{GUILD_A} — pro", pro_ctx.sent[0])
        self.assertIn("No guild entitlements found for `free`", free_ctx.sent[0])

    def test_list_marks_ai_unlimited_guilds_uncapped(self):
        app.set_guild_entitlement(GUILD_A, "free", 25, 500)

        with mock.patch.object(
            config, "AI_UNLIMITED_GUILD_IDS", frozenset({GUILD_A})
        ):
            ctx = self.run_command("list", FakeContext())

        self.assertIn(
            f"{GUILD_A} — free • req cap uncapped • tok cap uncapped",
            ctx.sent[0],
        )

    def test_list_rejects_unknown_plan(self):
        ctx = self.run_command("list", FakeContext(), "enterprise")

        self.assertIn("Plan must be one of", ctx.sent[0])
        self.assertEqual(len(ctx.sent), 1)

    def test_usage_shows_top_guilds_with_caps_and_names(self):
        period = app.db.usage_period()
        app.set_guild_entitlement(GUILD_A, "free")
        app.set_guild_entitlement(GUILD_B, "pro")
        app.increment_guild_usage(GUILD_A, "ai.chat", 3, 120, 80)
        app.increment_guild_usage(GUILD_B, "ai.chat", 5, 200, 100)
        pro_caps = config.plan_caps("pro")
        free_caps = config.plan_caps("free")

        with self.guild_names(
            {GUILD_A: "Alpha Guild", GUILD_B: "Beta Guild"}
        ):
            ctx = self.run_command("usage", FakeContext(), period)

        message = ctx.sent[0]
        beta_line = next(
            line for line in message.splitlines() if "Beta Guild" in line
        )
        alpha_line = next(
            line for line in message.splitlines() if "Alpha Guild" in line
        )

        self.assertIn(f"AI usage — {period} UTC", message)
        self.assertIn("top 2", message)
        self.assertIn(
            f"req 5/{pro_caps['requests']:,}", beta_line
        )
        self.assertIn(f"tok 300/{pro_caps['tokens']:,}", beta_line)
        self.assertIn(f"req 3/{free_caps['requests']:,}", alpha_line)
        self.assertIn(f"tok 200/{free_caps['tokens']:,}", alpha_line)
        self.assertLess(
            message.index("Beta Guild"), message.index("Alpha Guild")
        )

    def test_usage_defaults_to_current_period(self):
        app.increment_guild_usage(GUILD_A, "ai.chat", 1, 10, 10)
        period = app.db.usage_period()

        ctx = self.run_command("usage", FakeContext())

        self.assertIn(f"AI usage — {period} UTC", ctx.sent[0])

    def test_usage_rejects_invalid_period(self):
        for value in ("2026-13", "2026-1", "not-a-month"):
            ctx = self.run_command("usage", FakeContext(), value)
            self.assertIn("YYYY-MM", ctx.sent[0])

    def test_usage_reports_empty_period(self):
        ctx = self.run_command("usage", FakeContext(), "1999-01")

        self.assertIn("No AI usage recorded for `1999-01`", ctx.sent[0])

    def test_fleet_output_stays_within_discord_content_limit(self):
        for index in range(60):
            guild_id = 160000000000000000 + index
            app.set_guild_entitlement(guild_id, "free")

        with self.guild_names(
            {
                160000000000000000 + index: (
                    "Very Long Guild Name " + "x" * 60 + f" #{index}"
                )
                for index in range(60)
            }
        ):
            ctx = self.run_command("list", FakeContext())

        message = ctx.sent[0]

        self.assertLessEqual(len(message), 2000)
        self.assertIn("…and ", message)

    def test_show_uses_cached_guild_name(self):
        app.set_guild_entitlement(GUILD_A, "free")

        with self.guild_names({GUILD_A: "Alpha Guild"}):
            ctx = self.run_command("show", FakeContext(), GUILD_A)

        self.assertTrue(
            ctx.sent[0].startswith(f"**Alpha Guild ({GUILD_A})**")
        )
