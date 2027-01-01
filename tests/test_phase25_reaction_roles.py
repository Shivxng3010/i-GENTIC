"""Phase 25 offline tests for classic emoji reaction roles."""

import asyncio
import os
import sqlite3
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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase25_")
os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase25.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402

rr = app.reaction_roles
registry = app.module_registry
runtime = app.modules_runtime
db = app.db

MODULE_ID = "community.reaction_roles"
GUILD_A = 250000000000000001
GUILD_B = 250000000000000002
CHANNEL_ID = 250000000000001001
CHANNEL_B_ID = 250000000000001002
ADMIN_ID = 25101
MEMBER_ID = 25102
BOT_ID = 25199
BOT_TOP_ROLE_ID = 250000000000009999
ADMIN_TOP_ROLE_ID = 250000000000009998
ROLE_A = 250000000000002001
ROLE_B = 250000000000002002
ROLE_C = 250000000000002003
ROLE_MANAGED = 250000000000002005
ROLE_HIGH = 250000000000002006
ROLE_MISSING = 250000000000002099
MESSAGE_ID = 250000000000010001
MESSAGE_B_ID = 250000000000010002
CUSTOM_EMOJI_ID = 250000000000020001
_DEFAULT_CHANNEL = object()


class FakePermissions:
    def __init__(self, **values):
        defaults = {
            "administrator": False,
            "manage_guild": False,
            "manage_roles": False,
            "view_channel": False,
            "send_messages": False,
            "embed_links": False,
            "read_message_history": False,
            "add_reactions": False,
            "manage_messages": False,
        }
        defaults.update(values)
        for name, value in defaults.items():
            setattr(self, name, value)

    def __getattr__(self, name):
        return False


class FakeRole:
    def __init__(self, role_id, name="Role", *, managed=False, position=1, guild=None):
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
        bot=False,
        roles=None,
        manage_guild=False,
        administrator=False,
        top_role=None,
    ):
        self.id = member_id
        self.guild = guild
        self.bot = bot
        self.roles = list(roles) if roles else []
        self.mention = f"<@{member_id}>"
        self.top_role = top_role
        self.guild_permissions = FakePermissions(
            manage_guild=manage_guild,
            administrator=administrator,
        )
        self.add_calls = []
        self.remove_calls = []
        self.add_error = None
        self.remove_error = None

    async def add_roles(self, *roles, reason=None):
        if self.add_error is not None:
            raise self.add_error
        self.add_calls.append((tuple(roles), reason))
        for role in roles:
            if role not in self.roles:
                self.roles.append(role)

    async def remove_roles(self, *roles, reason=None):
        if self.remove_error is not None:
            raise self.remove_error
        self.remove_calls.append((tuple(roles), reason))
        for role in roles:
            if role in self.roles:
                self.roles.remove(role)


class FakeGuild:
    def __init__(self, guild_id=GUILD_A, name="Phase 25 Guild"):
        self.id = guild_id
        self.name = name
        self.roles = {}
        self.members = []
        self.channels = {}
        self.me = FakeMember(BOT_ID, self, bot=True)
        self.owner_id = 25100
        self.member_fetch_error = None
        self.channel_fetch_error = None
        self.hidden_channels = {}
        self.extra_fetched_members = {}
        self.member_lookup_error = None

    def add_role(self, role):
        role.guild = self
        self.roles[role.id] = role
        return role

    def add_member(self, member):
        member.guild = self
        self.members.append(member)
        return member

    def add_channel(self, channel):
        channel.guild = self
        self.channels[channel.id] = channel
        return channel

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        if self.member_lookup_error is not None:
            raise self.member_lookup_error
        for member in self.members:
            if member.id == user_id:
                return member
        return None

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_member(self, user_id):
        if self.member_fetch_error is not None:
            raise self.member_fetch_error
        member = self.extra_fetched_members.get(user_id) or self.get_member(
            user_id
        )
        if member is None:
            raise not_found_error()
        return member

    async def fetch_channel(self, channel_id):
        if self.channel_fetch_error is not None:
            raise self.channel_fetch_error
        channel = self.hidden_channels.get(channel_id) or self.get_channel(
            channel_id
        )
        if channel is None:
            raise not_found_error()
        return channel


class FakeMessage:
    def __init__(self, message_id):
        self.id = message_id
        self.added = []
        self.removed = []
        self.add_error = None
        self.remove_error = None

    async def add_reaction(self, emoji):
        if self.add_error is not None:
            raise self.add_error
        self.added.append(emoji)

    async def remove_reaction(self, emoji, member):
        if self.remove_error is not None:
            raise self.remove_error
        self.removed.append((emoji, member))


class FakeChannel:
    def __init__(self, guild, channel_id=CHANNEL_ID, name="reaction-roles"):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.mention = f"<#{channel_id}>"
        self.messages = {}
        self.fetch_error = None
        self.fetch_calls = []

    async def fetch_message(self, message_id):
        self.fetch_calls.append(message_id)
        if self.fetch_error is not None:
            raise self.fetch_error
        message = self.messages.get(message_id)
        if message is None:
            raise not_found_error()
        return message


class FakeBot:
    def __init__(self, guilds=()):
        self.guilds = list(guilds)
        self.channels = {}
        self.user = SimpleNamespace(id=BOT_ID)
        self._guild_map = {guild.id: guild for guild in self.guilds}

    def get_guild(self, guild_id):
        return self._guild_map.get(guild_id)

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeResponse:
    def __init__(self):
        self.done = False
        self.messages = []

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))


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
        self.type = discord.InteractionType.application_command
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.data = {}

    def messages(self):
        return list(self.response.messages) + list(self.followup.messages)


def http_error(status=500, reason="Server Error", message="Boom"):
    return discord.HTTPException(SimpleNamespace(status=status, reason=reason), message)


def not_found_error():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown")


def forbidden_error():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing")


def clear_guild_rows(guild_id):
    conn = db.db_connect()
    try:
        for table in (
            "guild_reaction_roles",
            "guild_selfrole_options",
            "guild_selfrole_menus",
            "guild_selfrole_panels",
            "guild_modules",
            "guild_module_state",
            "guild_configs",
        ):
            conn.execute(f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,))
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


def set_module(guild_id, enabled=True):
    asyncio.run(runtime.set_module_enabled(guild_id, MODULE_ID, enabled))
    for cache_name in (
        "module_enabled_cache",
        "module_mode_cache",
        "guild_config_cache",
    ):
        cache = getattr(app.state, cache_name, None)
        if cache is not None:
            cache.pop(guild_id, None)


class Phase25TestCase(unittest.TestCase):
    def setUp(self):
        reset_runtime()
        set_module(GUILD_A, True)
        self.guild = FakeGuild(GUILD_A)
        self.default_role = self.guild.add_role(
            FakeRole(0, "@everyone", position=0)
        )
        self.role_a = self.guild.add_role(FakeRole(ROLE_A, "Gaming", position=10))
        self.role_b = self.guild.add_role(FakeRole(ROLE_B, "Study", position=20))
        self.role_c = self.guild.add_role(FakeRole(ROLE_C, "Music", position=30))
        self.managed_role = self.guild.add_role(
            FakeRole(ROLE_MANAGED, "Managed", managed=True, position=10)
        )
        self.high_role = self.guild.add_role(
            FakeRole(ROLE_HIGH, "HighRole", position=200)
        )
        self.guild.me.top_role = FakeRole(
            BOT_TOP_ROLE_ID, "BotTop", position=100, guild=self.guild
        )
        self.guild.me.guild_permissions = FakePermissions(manage_roles=True)
        self.admin = self.guild.add_member(
            FakeMember(
                ADMIN_ID,
                manage_guild=True,
                top_role=FakeRole(ADMIN_TOP_ROLE_ID, "AdminTop", position=500),
            )
        )
        self.member = self.guild.add_member(FakeMember(MEMBER_ID))
        self.channel = self.guild.add_channel(FakeChannel(self.guild, CHANNEL_ID))
        self.channel_b = self.guild.add_channel(
            FakeChannel(self.guild, CHANNEL_B_ID, name="other")
        )
        self.bot = FakeBot([self.guild])
        self.cog = rr.ReactionRolesCog(self.bot)
        self.group = rr.ReactionRolesCog.reactionrole_group

    def tearDown(self):
        reset_runtime()

    def interaction(self, user=None, guild=None, channel=_DEFAULT_CHANNEL):
        return FakeInteraction(
            guild or self.guild,
            user or self.admin,
            self.channel if channel is _DEFAULT_CHANNEL else channel,
        )

    def invoke(self, name, interaction, *args, **kwargs):
        command = self.group.get_command(name)
        self.assertIsNotNone(command, f"Command not found: {name}")
        asyncio.run(command.callback(self.cog, interaction, *args, **kwargs))
        return interaction

    def last_message(self, interaction):
        messages = interaction.messages()
        self.assertTrue(messages)
        return messages[-1]

    def reply_text(self, interaction):
        content, _ = self.last_message(interaction)
        return content

    def post_message(self, message_id=MESSAGE_ID, channel=None):
        target = channel or self.channel
        message = FakeMessage(message_id)
        target.messages[message_id] = message
        return message

    def add_binding(
        self,
        *,
        guild_id=GUILD_A,
        channel_id=CHANNEL_ID,
        message_id=MESSAGE_ID,
        emoji="\U0001F389",
        role_id=ROLE_A,
    ):
        normalized = rr.normalize_emoji(emoji)
        return db.create_reaction_role(
            guild_id,
            channel_id,
            message_id,
            normalized.key,
            normalized.emoji,
            role_id,
        )

    def payload(
        self,
        *,
        guild_id=GUILD_A,
        channel_id=CHANNEL_ID,
        message_id=MESSAGE_ID,
        user_id=MEMBER_ID,
        emoji="\U0001F389",
        member=None,
    ):
        return SimpleNamespace(
            guild_id=guild_id,
            channel_id=channel_id,
            message_id=message_id,
            user_id=user_id,
            emoji=discord.PartialEmoji(name=emoji) if isinstance(emoji, str) else emoji,
            member=member,
        )

    def link(self, message_id=MESSAGE_ID, guild_id=GUILD_A, channel_id=CHANNEL_ID):
        return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


class TestPhase25EmojiAndReferences(Phase25TestCase):
    def test_unicode_emoji_normalization_accepts_common_emojis(self):
        cases = ["\u2764\ufe0f", "\u2764", "\U0001F389", "\U0001F44D\U0001F3FD",
                 "1\ufe0f\u20e3", "\U0001F1EE\U0001F1F3",
                 "\U0001F468\u200d\U0001F469\u200d\U0001F467\u200d\U0001F466",
                 "\U0001F9D1\U0001F3FD\u200d\U0001F4BB",
                 "\U0001F3F3\ufe0f\u200d\U0001F308"]
        for value in cases:
            normalized = rr.normalize_emoji(value)
            self.assertTrue(normalized.key)
            self.assertNotIn("\ufe0f", normalized.key)
            self.assertEqual(normalized.key, normalized.emoji)
        heart_with = rr.normalize_emoji("\u2764\ufe0f")
        heart_without = rr.normalize_emoji("\u2764")
        self.assertEqual(heart_with.key, heart_without.key)
        self.assertEqual(heart_with.key, "\u2764")
        self.assertEqual(rr.normalize_emoji("1\ufe0f\u20e3").key, "1\u20e3")
        self.assertEqual(
            rr.normalize_emoji("\U0001F1EE\U0001F1F3").key,
            "\U0001F1EE\U0001F1F3",
        )
        self.assertEqual(
            rr.normalize_emoji("\U0001F44D\U0001F3FD").key,
            "\U0001F44D\U0001F3FD",
        )

    def test_unicode_emoji_normalization_rejects_words_and_numbers(self):
        for value in ("party", "hello", "123", "1", "", "   ", ":party:",
                      "<:x:123>", "<:name:abc>", None):
            with self.assertRaises(ValueError, msg=repr(value)):
                rr.normalize_emoji(value)

    def test_custom_emoji_static_animated_and_renamed_share_id_key(self):
        static = rr.normalize_emoji(f"<:party:{CUSTOM_EMOJI_ID}>")
        animated = rr.normalize_emoji(f"<a:party:{CUSTOM_EMOJI_ID}>")
        renamed = rr.normalize_emoji(f"<a:other:{CUSTOM_EMOJI_ID}>")
        expected_key = f"custom:{CUSTOM_EMOJI_ID}"
        self.assertEqual(static.key, expected_key)
        self.assertEqual(animated.key, expected_key)
        self.assertEqual(renamed.key, expected_key)
        self.assertEqual(static.emoji, f"<:party:{CUSTOM_EMOJI_ID}>")
        self.assertEqual(animated.emoji, f"<a:party:{CUSTOM_EMOJI_ID}>")
        partial = discord.PartialEmoji(
            name="party", id=CUSTOM_EMOJI_ID, animated=True
        )
        self.assertEqual(rr.normalize_emoji(partial).key, expected_key)
        self.assertEqual(
            rr.normalize_emoji(partial).emoji,
            f"<a:party:{CUSTOM_EMOJI_ID}>",
        )

    def test_message_reference_parsing(self):
        raw = rr.parse_message_reference(str(MESSAGE_ID))
        self.assertEqual(raw, rr.MessageReference(None, None, MESSAGE_ID))
        for host in ("discord.com", "www.discord.com", "ptb.discord.com",
                     "canary.discord.com", "discordapp.com"):
            parsed = rr.parse_message_reference(
                f"https://{host}/channels/{GUILD_A}/{CHANNEL_ID}/{MESSAGE_ID}/"
            )
            self.assertEqual(
                parsed, rr.MessageReference(GUILD_A, CHANNEL_ID, MESSAGE_ID)
            )
        parsed = rr.parse_message_reference(
            f"<https://discord.com/channels/{GUILD_A}/{CHANNEL_ID}/{MESSAGE_ID}>"
        )
        self.assertEqual(parsed.message_id, MESSAGE_ID)
        for bad in ("", "abc", "123", "https://example.com/channels/1/2/3",
                    f"https://discord.com/channels/{GUILD_A}/{CHANNEL_ID}",
                    f"https://discord.com/channels/{GUILD_A}/{CHANNEL_ID}/{MESSAGE_ID}/extra"):
            with self.assertRaises(ValueError, msg=bad):
                rr.parse_message_reference(bad)

    def test_normalize_emoji_type_variants_and_trimming(self):
        self.assertEqual(rr.normalize_emoji("  \U0001F389  ").key, "\U0001F389")
        self.assertEqual(rr.normalize_emoji(" \u2764\ufe0f ").key, "\u2764")
        self.assertEqual(rr.normalize_emoji("\u2764\ufe0f"), rr.normalize_emoji("\u2764"))
        custom_obj = SimpleNamespace(id=str(CUSTOM_EMOJI_ID), name="x", animated=False)
        self.assertEqual(
            rr.normalize_emoji(custom_obj),
            rr.NormalizedEmoji(f"custom:{CUSTOM_EMOJI_ID}", f"<:x:{CUSTOM_EMOJI_ID}>"),
        )
        unicode_obj = SimpleNamespace(name="\U0001F389", id=None)
        self.assertEqual(rr.normalize_emoji(unicode_obj).key, "\U0001F389")
        with self.assertRaises(ValueError):
            rr.normalize_emoji(SimpleNamespace(name=None, id=None))


class TestPhase25RegistryAndTree(Phase25TestCase):
    def test_registry_metadata_commands_and_presets(self):
        spec = registry.MODULE_SPECS[MODULE_ID]
        self.assertTrue(spec.implemented)
        self.assertIn("classic", spec.description.lower())
        self.assertIn("reaction role", spec.description.lower())
        self.assertIn("classic", spec.tagline.lower())
        self.assertIn("reaction role", spec.tagline.lower())
        self.assertTrue(spec.description.isascii())
        self.assertTrue(spec.tagline.isascii())
        expected = {
            "/selfrole panel create", "/selfrole panel config",
            "/selfrole panel post", "/selfrole panel list",
            "/selfrole panel delete", "/selfrole menu add",
            "/selfrole menu edit", "/selfrole menu remove",
            "/selfrole menu reorder", "/selfrole option add",
            "/selfrole option edit", "/selfrole option remove",
            "/selfrole option reorder", "/reactionrole add",
            "/reactionrole remove", "/reactionrole list", "/iam",
        }
        self.assertEqual(set(spec.commands), expected)
        self.assertEqual(set(spec.admin_commands), expected - {"/iam"})
        self.assertEqual(spec.member_commands, ("/iam",))
        for name in ("/reactionrole add", "/reactionrole remove",
                     "/reactionrole list"):
            description = spec.description_for(name)
            self.assertTrue(description)
            self.assertTrue(description.isascii())
        self.assertEqual(registry.PRESET_VERSION, 1)
        for preset in ("study", "community", "hybrid"):
            self.assertNotIn(
                MODULE_ID, registry.enabled_modules_for_preset(preset)
            )
        self.assertNotIn(MODULE_ID, registry.enabled_modules_for_legacy_seed())

    def test_extension_loaded_offline_binding_and_intent(self):
        self.assertIn("cogs.reaction_roles", app.bot.extensions)
        self.assertIs(app.reaction_roles, sys.modules["cogs.reaction_roles"])
        self.assertIsNotNone(app.bot.get_cog("ReactionRolesCog"))
        self.assertTrue(app.bot.intents.reactions)
        with open(
            os.path.join(ROOT, "cogs", "reaction_roles.py"), encoding="utf-8"
        ) as handle:
            source = handle.read()
        self.assertNotIn("self_roles", source)

    def test_command_tree_bindings_and_checks(self):
        group = app.bot.tree.get_command("reactionrole")
        self.assertIsNotNone(group)
        self.assertTrue(group.guild_only)
        self.assertEqual(
            sorted(command.name for command in group.commands),
            ["add", "list", "remove"],
        )
        cog = app.bot.get_cog("ReactionRolesCog")
        for command in group.commands:
            self.assertIsInstance(command, app_commands.Command)
            self.assertEqual(command.qualified_name.split()[0], "reactionrole")
            self.assertIs(command.binding, cog)
            self.assertEqual(len(command.checks), 1)
            self.assertTrue(command.description.isascii())

    def test_module_disabled_checks_reject_cleanly(self):
        group = app.bot.tree.get_command("reactionrole")
        other_guild = FakeGuild(GUILD_B)
        other_admin = other_guild.add_member(
            FakeMember(ADMIN_ID, manage_guild=True, administrator=True)
        )
        for command in group.commands:
            interaction = FakeInteraction(other_guild, other_admin)
            allowed = asyncio.run(command.checks[0](interaction))
            self.assertFalse(allowed, command.qualified_name)
            content, kwargs = interaction.response.messages[0]
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertIn("Self Roles", content)
            self.assertIn("disabled", content)
            self.assertIn("/modules enable", content)

    def test_every_leaf_rejects_non_admin(self):
        group = app.bot.tree.get_command("reactionrole")
        non_admin = self.guild.add_member(FakeMember(25001, manage_guild=False))
        for command in group.commands:
            interaction = FakeInteraction(self.guild, non_admin)
            asyncio.run(command.callback(self.cog, interaction))
            content, kwargs = interaction.messages()[0]
            self.assertEqual(len(interaction.messages()), 1, command.name)
            self.assertIn("Manage Server", content)
            self.assertTrue(kwargs.get("ephemeral"))

    def test_help_includes_reactionrole_for_admin_only(self):
        enabled = frozenset(
            spec.id
            for spec in registry.implemented_modules()
            if spec.id in runtime.enabled_modules(GUILD_A)
        )
        admin_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, True
        )
        member_embeds = app.modules_cog._build_help_embeds(
            self.guild, enabled, False
        )
        admin_text = "\n".join(
            (embed.description or "") for embed in admin_embeds
        )
        member_text = "\n".join(
            (embed.description or "") for embed in member_embeds
        )
        self.assertIn("/reactionrole add", admin_text)
        self.assertIn("/reactionrole remove", admin_text)
        self.assertIn("/reactionrole list", admin_text)
        self.assertNotIn("/reactionrole", member_text)
        self.assertLessEqual(len(admin_embeds), 3)
        self.assertLessEqual(len(member_embeds), 3)
        for embed in admin_embeds + member_embeds:
            self.assertLessEqual(len(embed), 3600)


class TestPhase25Database(Phase25TestCase):
    def test_schema_columns_primary_key_unique_and_index(self):
        conn = db.db_connect()
        try:
            info = conn.execute(
                "PRAGMA table_info(guild_reaction_roles)"
            ).fetchall()
            indexes = conn.execute(
                "PRAGMA index_list(guild_reaction_roles)"
            ).fetchall()
            indexed_columns = []
            for index in indexes:
                indexed_columns.append([
                    row[2] for row in conn.execute(
                        f"PRAGMA index_info({index[1]})"
                    ).fetchall()
                ])
        finally:
            conn.close()

        self.assertEqual(
            [row[1] for row in info],
            [
                "reaction_role_id",
                "guild_id",
                "channel_id",
                "message_id",
                "emoji_key",
                "emoji",
                "role_id",
                "created_at",
                "updated_at",
            ],
        )
        pk_columns = [
            row[1] for row in sorted(info, key=lambda item: item[5]) if row[5]
        ]
        self.assertEqual(pk_columns, ["reaction_role_id"])
        self.assertIn(["guild_id", "message_id", "emoji_key"], indexed_columns)
        self.assertIn(["guild_id", "message_id"], indexed_columns)

    def test_crud_roundtrip_duplicate_and_isolation(self):
        binding = self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.assertIsInstance(binding, db.ReactionRoleBinding)
        self.assertEqual(binding.guild_id, GUILD_A)
        self.assertEqual(binding.channel_id, CHANNEL_ID)
        self.assertEqual(binding.message_id, MESSAGE_ID)
        self.assertEqual(binding.emoji_key, "\U0001F389")
        self.assertEqual(binding.emoji, "\U0001F389")
        self.assertEqual(binding.role_id, ROLE_A)
        self.assertTrue(binding.created_at)
        self.assertTrue(binding.updated_at)
        self.assertIsNotNone(binding.reaction_role_id)

        fetched = db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        self.assertEqual(fetched.reaction_role_id, binding.reaction_role_id)
        self.assertIsNone(db.get_reaction_role(GUILD_A, MESSAGE_ID, "\u2764"))
        self.assertIsNone(
            db.get_reaction_role(GUILD_B, MESSAGE_ID, "\U0001F389")
        )

        with self.assertRaises(ValueError):
            self.add_binding(emoji="\U0001F389", role_id=ROLE_B)
        self.assertEqual(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389").role_id,
            ROLE_A,
        )

        same_emoji_other_message = self.add_binding(
            message_id=MESSAGE_B_ID, emoji="\U0001F389", role_id=ROLE_B
        )
        self.assertNotEqual(
            same_emoji_other_message.reaction_role_id, binding.reaction_role_id
        )
        same_emoji_other_guild = self.add_binding(
            guild_id=GUILD_B, emoji="\U0001F389", role_id=ROLE_C
        )
        self.assertEqual(same_emoji_other_guild.guild_id, GUILD_B)

        # Heart with FE0F normalizes to the same stored key as bare heart.
        heart = self.add_binding(emoji="\u2764\ufe0f", role_id=ROLE_C)
        self.assertEqual(heart.emoji_key, "\u2764")
        self.assertEqual(heart.emoji, "\u2764")
        with self.assertRaises(ValueError):
            self.add_binding(emoji="\u2764", role_id=ROLE_B)

        deleted = db.delete_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        self.assertEqual(deleted.reaction_role_id, binding.reaction_role_id)
        self.assertIsNone(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        )
        self.assertIsNone(
            db.delete_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        )
        # Other guilds/messages untouched.
        self.assertIsNotNone(
            db.get_reaction_role(GUILD_A, MESSAGE_B_ID, "\U0001F389")
        )
        self.assertIsNotNone(
            db.get_reaction_role(GUILD_B, MESSAGE_ID, "\U0001F389")
        )

    def test_list_for_guild_orders_and_isolates(self):
        first = self.add_binding(
            message_id=MESSAGE_ID, emoji="\U0001F389", role_id=ROLE_A
        )
        second = self.add_binding(
            message_id=MESSAGE_ID, emoji="\u2764\ufe0f", role_id=ROLE_B
        )
        third = self.add_binding(
            message_id=MESSAGE_B_ID, emoji="\U0001F389", role_id=ROLE_C
        )
        other_guild = self.add_binding(
            guild_id=GUILD_B, message_id=MESSAGE_ID, emoji="\U0001F389",
            role_id=ROLE_A,
        )

        listed = db.list_reaction_roles_for_guild(GUILD_A)
        self.assertEqual(
            [item.reaction_role_id for item in listed],
            [first.reaction_role_id, second.reaction_role_id,
             third.reaction_role_id],
        )
        self.assertEqual(
            [item.reaction_role_id for item in listed],
            sorted(item.reaction_role_id for item in (first, second, third)),
        )
        self.assertNotIn(
            other_guild.reaction_role_id,
            [item.reaction_role_id for item in listed],
        )
        self.assertEqual(
            [item.reaction_role_id
             for item in db.list_reaction_roles_for_guild(GUILD_B)],
            [other_guild.reaction_role_id],
        )
        self.assertEqual(db.list_reaction_roles_for_guild(259999999999999999), [])

    def test_init_db_creates_reaction_role_table_and_index_idempotently(self):
        scratch_dir = tempfile.mkdtemp(prefix="igentic_phase25_migrate_")
        scratch_db = os.path.join(scratch_dir, "legacy.db")
        conn = sqlite3.connect(scratch_db)
        try:
            conn.execute(
                "CREATE TABLE guild_reaction_roles ("
                "reaction_role_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, "
                "message_id INTEGER NOT NULL, emoji_key TEXT NOT NULL, "
                "emoji TEXT NOT NULL, role_id INTEGER NOT NULL, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "UNIQUE (guild_id, message_id, emoji_key))"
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
                indexes = conn.execute(
                    "PRAGMA index_list(guild_reaction_roles)"
                ).fetchall()
                index_names = [index[1] for index in indexes]
            finally:
                conn.close()
            self.assertIn("idx_reaction_roles_message", index_names)

            normalized = rr.normalize_emoji("\U0001F389")
            created = db.create_reaction_role(
                GUILD_A, CHANNEL_ID, MESSAGE_ID, normalized.key,
                normalized.emoji, ROLE_A,
            )
            self.assertEqual(
                db.list_reaction_roles_for_guild(GUILD_A)[0].reaction_role_id,
                created.reaction_role_id,
            )
        finally:
            db._config.DB_PATH = original_path


class TestPhase25AddCommand(Phase25TestCase):
    def test_add_with_raw_id_saves_binding_seeds_and_replies(self):
        message = self.post_message()
        interaction = self.interaction()
        self.cog._guild_indexes[GUILD_A] = {}

        self.invoke(
            "add", interaction, message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_a,
        )

        binding = db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        self.assertIsNotNone(binding)
        self.assertEqual(binding.channel_id, CHANNEL_ID)
        self.assertEqual(binding.emoji, "\U0001F389")
        self.assertEqual(binding.role_id, ROLE_A)
        self.assertEqual(message.added, ["\U0001F389"])
        content, kwargs = self.last_message(interaction)
        self.assertIn("Added reaction role", content)
        self.assertIn(self.role_a.mention, content)
        self.assertIn(self.link(), content)
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertNotIn(GUILD_A, self.cog._guild_indexes)

        # Duplicate binding is rejected and does not seed again.
        duplicate = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_b,
        )
        self.assertIn("already bound", self.reply_text(duplicate))
        self.assertEqual(message.added, ["\U0001F389"])
        self.assertEqual(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389").role_id,
            ROLE_A,
        )

    def test_add_with_link_and_custom_emoji_key(self):
        message = self.post_message()
        interaction = self.invoke(
            "add", self.interaction(),
            message=self.link(), emoji=f"<a:party:{CUSTOM_EMOJI_ID}>",
            role=self.role_b,
        )
        binding = db.get_reaction_role(
            GUILD_A, MESSAGE_ID, f"custom:{CUSTOM_EMOJI_ID}"
        )
        self.assertIsNotNone(binding)
        self.assertEqual(binding.emoji, f"<a:party:{CUSTOM_EMOJI_ID}>")
        self.assertEqual(binding.role_id, ROLE_B)
        self.assertEqual(message.added, [f"<a:party:{CUSTOM_EMOJI_ID}>"])
        self.assertIn(f"<a:party:{CUSTOM_EMOJI_ID}>", self.reply_text(interaction))
        with self.assertRaises(ValueError):
            self.add_binding(
                emoji=f"<:renamed:{CUSTOM_EMOJI_ID}>", role_id=ROLE_C
            )

    def test_add_with_channel_option_and_channel_validation(self):
        message_b = self.post_message(MESSAGE_B_ID, self.channel_b)
        self.invoke(
            "add", self.interaction(), message=str(MESSAGE_B_ID),
            emoji="\U0001F389", role=self.role_a, channel=self.channel_b,
        )
        binding = db.get_reaction_role(GUILD_A, MESSAGE_B_ID, "\U0001F389")
        self.assertEqual(binding.channel_id, CHANNEL_B_ID)
        self.assertEqual(message_b.added, ["\U0001F389"])

        no_channel = self.invoke(
            "add", self.interaction(channel=None), message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("Provide a text channel", self.reply_text(no_channel))

        other_guild = FakeGuild(GUILD_B)
        foreign_channel = FakeChannel(other_guild, CHANNEL_ID)
        foreign = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_a, channel=foreign_channel,
        )
        self.assertIn("does not belong to this server", self.reply_text(foreign))

        wrong_guild_link = self.invoke(
            "add", self.interaction(),
            message=self.link(guild_id=GUILD_B),
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("another server", self.reply_text(wrong_guild_link))

        mismatch = self.invoke(
            "add", self.interaction(), message=self.link(),
            emoji="\U0001F389", role=self.role_a, channel=self.channel_b,
        )
        self.assertIn("does not match", self.reply_text(mismatch))

        non_text = SimpleNamespace(id=CHANNEL_ID, guild=self.guild)
        non_text_reply = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_a, channel=non_text,
        )
        self.assertIn("text channel", self.reply_text(non_text_reply))

    def test_add_link_resolves_channel_via_fetch_channel(self):
        message = self.post_message()
        saved = self.guild.channels.pop(CHANNEL_ID)
        self.guild.hidden_channels[CHANNEL_ID] = saved
        interaction = self.invoke(
            "add", self.interaction(channel=None), message=self.link(),
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("Added reaction role", self.reply_text(interaction))
        self.assertEqual(message.added, ["\U0001F389"])

        self.guild.hidden_channels.clear()
        self.guild.channel_fetch_error = forbidden_error()
        failed = self.invoke(
            "add", self.interaction(channel=None), message=self.link(),
            emoji="\u2764\ufe0f", role=self.role_a,
        )
        self.assertIn("could not access the channel", self.reply_text(failed))
        self.assertIsNone(db.get_reaction_role(GUILD_A, MESSAGE_ID, "\u2764"))

    def test_add_seed_failure_keeps_binding_and_returns_clear_warning(self):
        for error in (forbidden_error(), not_found_error(), http_error()):
            reset_runtime()
            set_module(GUILD_A, True)
            message = self.post_message()
            message.add_error = error
            interaction = self.invoke(
                "add", self.interaction(), message=str(MESSAGE_ID),
                emoji="\U0001F389", role=self.role_a,
            )
            binding = db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
            self.assertIsNotNone(binding)
            self.assertEqual(binding.role_id, ROLE_A)
            content, kwargs = self.last_message(interaction)
            self.assertIn("Saved reaction role", content)
            self.assertIn("could not add the seed reaction", content)
            self.assertIn(type(error).__name__, content)
            self.assertIn("Add Reactions", content)
            self.assertTrue(kwargs.get("ephemeral"))

    def test_add_invalid_emoji_and_message_fetch_failures(self):
        message = self.post_message()
        interaction = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_ID),
            emoji="party", role=self.role_a,
        )
        self.assertIn("must be a Unicode emoji", self.reply_text(interaction))
        self.assertEqual(message.added, [])
        self.assertEqual(self.channel.fetch_calls, [])

        bad_message = self.invoke(
            "add", self.interaction(), message="not-a-message",
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("message ID or a Discord message link",
                      self.reply_text(bad_message))

        self.channel.fetch_error = forbidden_error()
        fetch_failed = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("Could not fetch that message",
                      self.reply_text(fetch_failed))
        self.channel.fetch_error = None

        missing = self.invoke(
            "add", self.interaction(), message=str(MESSAGE_B_ID),
            emoji="\U0001F389", role=self.role_a,
        )
        self.assertIn("Could not fetch that message", self.reply_text(missing))
        self.assertIsNone(db.get_reaction_role(GUILD_A, MESSAGE_B_ID, "\U0001F389"))

    def test_add_role_and_bot_guards(self):
        self.post_message()

        def attempt(role, *, user=None, guild="default", channel="default",
                    emoji="\U0001F389"):
            interaction = FakeInteraction(
                (self.guild if guild == "default" else guild),
                user or self.admin,
                self.channel if channel == "default" else channel,
            )
            self.invoke(
                "add", interaction, message=str(MESSAGE_ID),
                emoji=emoji, role=role,
            )
            return self.reply_text(interaction)

        reply = attempt(self.role_a, user=self.member)
        self.assertIn("Manage Server", reply)

        manager = self.guild.add_member(
            FakeMember(
                25110, manage_guild=True,
                top_role=FakeRole(250000000000009990, "Mod", position=20),
            )
        )
        reply = attempt(self.role_b, user=manager)
        self.assertIn("at or above your highest role", reply)
        reply = attempt(self.role_c, user=manager)
        self.assertIn("at or above your highest role", reply)

        super_admin = self.guild.add_member(
            FakeMember(
                25111, manage_guild=True, administrator=True,
                top_role=FakeRole(250000000000009991, "LowTop", position=0),
            )
        )
        self.assertIn(
            "Added reaction role", attempt(self.role_c, user=super_admin)
        )
        self.assertIsNotNone(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        )

        reply = attempt(None)
        self.assertIn("Role is required", reply)

        reply = attempt(self.role_a, guild=None)
        self.assertIn("only be used in a server", reply)

        other_guild = FakeGuild(GUILD_B)
        foreign_role = FakeRole(ROLE_MISSING, "Foreign", guild=other_guild)
        reply = attempt(foreign_role)
        self.assertIn("does not belong to this server", reply)

        reply = attempt(self.default_role)
        self.assertIn("@everyone", reply)
        self.assertIn("cannot be used", reply)

        reply = attempt(self.managed_role)
        self.assertIn("managed", reply)

        reply = attempt(self.high_role)
        self.assertIn("above the bot's highest role", reply)

        original_permissions = self.guild.me.guild_permissions
        self.guild.me.guild_permissions = FakePermissions(manage_roles=False)
        try:
            reply = attempt(self.role_a)
            self.assertIn("Manage Roles", reply)
        finally:
            self.guild.me.guild_permissions = original_permissions

        original_me = self.guild.me
        self.guild.me = None
        try:
            reply = attempt(self.role_a)
            self.assertIn("bot member is not cached", reply)
        finally:
            self.guild.me = original_me

        # Super admin added one binding above their top role; the non-admin
        # manager can still add a role below their own top role.
        self.assertIn(
            "Added reaction role",
            attempt(self.role_a, user=manager, emoji="\u2764\ufe0f"),
        )
        self.assertEqual(
            len(db.list_reaction_roles_for_guild(GUILD_A)), 2
        )


class TestPhase25RemoveAndListCommands(Phase25TestCase):
    def test_remove_raw_id_deletes_binding_and_removes_seed(self):
        message = self.post_message()
        self.add_binding(emoji="\u2764\ufe0f", role_id=ROLE_A)
        interaction = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_ID),
            emoji="\u2764",
        )
        self.assertIsNone(db.get_reaction_role(GUILD_A, MESSAGE_ID, "\u2764"))
        self.assertEqual(message.removed, [("\u2764", self.guild.me)])
        content, kwargs = self.last_message(interaction)
        self.assertIn("Removed reaction role", content)
        self.assertIn(self.role_a.mention, content)
        self.assertIn(str(MESSAGE_ID), content)
        self.assertTrue(kwargs.get("ephemeral"))

        repeat = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_ID),
            emoji="\u2764",
        )
        self.assertIn("No reaction role is configured",
                      self.reply_text(repeat))

    def test_remove_by_link_uses_custom_emoji_key_and_channel_checks(self):
        message_b = self.post_message(MESSAGE_B_ID, self.channel_b)
        self.add_binding(
            channel_id=CHANNEL_B_ID, message_id=MESSAGE_B_ID,
            emoji=f"<a:party:{CUSTOM_EMOJI_ID}>", role_id=ROLE_B,
        )
        interaction = self.invoke(
            "remove", self.interaction(channel=None),
            message=self.link(
                message_id=MESSAGE_B_ID, channel_id=CHANNEL_B_ID
            ),
            emoji=f"<:renamed:{CUSTOM_EMOJI_ID}>",
        )
        self.assertIn("Removed reaction role", self.reply_text(interaction))
        self.assertIsNone(db.get_reaction_role(
            GUILD_A, MESSAGE_B_ID, f"custom:{CUSTOM_EMOJI_ID}"
        ))
        self.assertEqual(
            message_b.removed, [(f"<a:party:{CUSTOM_EMOJI_ID}>", self.guild.me)]
        )

        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        wrong_channel = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", channel=self.channel_b,
        )
        self.assertIn("No reaction role is configured",
                      self.reply_text(wrong_channel))
        self.assertIsNotNone(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        )

        mismatch = self.invoke(
            "remove", self.interaction(), message=self.link(),
            emoji="\U0001F389", channel=self.channel_b,
        )
        self.assertIn("does not match", self.reply_text(mismatch))

        foreign_link = self.invoke(
            "remove", self.interaction(),
            message=self.link(guild_id=GUILD_B), emoji="\U0001F389",
        )
        self.assertIn("another server", self.reply_text(foreign_link))

        no_channel = self.invoke(
            "remove", self.interaction(channel=None),
            message=str(MESSAGE_ID), emoji="\U0001F389",
        )
        self.assertIn("Provide a text channel", self.reply_text(no_channel))

        other_guild = FakeGuild(GUILD_B)
        foreign_channel = FakeChannel(other_guild, CHANNEL_ID)
        foreign_channel_reply = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_ID),
            emoji="\U0001F389", channel=foreign_channel,
        )
        self.assertIn("does not belong to this server",
                      self.reply_text(foreign_channel_reply))

        bad_message = self.invoke(
            "remove", self.interaction(), message="bad", emoji="\U0001F389",
        )
        self.assertIn("message ID or a Discord message link",
                      self.reply_text(bad_message))

        bad_emoji = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_ID),
            emoji="hello",
        )
        self.assertIn("must be a Unicode emoji", self.reply_text(bad_emoji))

    def test_remove_seed_cleanup_failures_are_best_effort(self):
        for error in (forbidden_error(), not_found_error(), http_error()):
            reset_runtime()
            set_module(GUILD_A, True)
            message = self.post_message()
            message.remove_error = error
            self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
            interaction = self.invoke(
                "remove", self.interaction(), message=str(MESSAGE_ID),
                emoji="\U0001F389",
            )
            self.assertIn("Removed reaction role", self.reply_text(interaction))
            self.assertIsNone(
                db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
            )

        # Missing message / missing channel during cleanup still succeeds.
        reset_runtime()
        set_module(GUILD_A, True)
        self.add_binding(
            channel_id=CHANNEL_B_ID, message_id=MESSAGE_B_ID,
            emoji="\U0001F389", role_id=ROLE_A,
        )
        missing_message = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_B_ID),
            emoji="\U0001F389", channel=self.channel_b,
        )
        self.assertIn("Removed reaction role",
                      self.reply_text(missing_message))

        self.add_binding(
            channel_id=CHANNEL_B_ID, message_id=MESSAGE_B_ID,
            emoji="\u2764", role_id=ROLE_A,
        )
        saved_channel = self.guild.channels.pop(CHANNEL_B_ID)
        hidden_channel = self.guild.hidden_channels.pop(CHANNEL_B_ID, None)
        missing_channel = self.invoke(
            "remove", self.interaction(), message=str(MESSAGE_B_ID),
            emoji="\u2764", channel=self.channel_b,
        )
        self.assertIn("Removed reaction role",
                      self.reply_text(missing_channel))
        self.guild.channels[CHANNEL_B_ID] = saved_channel
        if hidden_channel is not None:
            self.guild.hidden_channels[CHANNEL_B_ID] = hidden_channel

    def test_remove_skips_seed_cleanup_when_guild_me_is_none(self):
        self.post_message()
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        original_me = self.guild.me
        self.guild.me = None
        try:
            with mock.patch.object(
                self.cog, "_remove_seed_reaction", new_callable=mock.AsyncMock
            ) as remove_seed:
                interaction = self.invoke(
                    "remove", self.interaction(), message=str(MESSAGE_ID),
                    emoji="\U0001F389",
                )
            remove_seed.assert_not_awaited()
        finally:
            self.guild.me = original_me
        self.assertIn("Removed reaction role", self.reply_text(interaction))
        self.assertIsNone(
            db.get_reaction_role(GUILD_A, MESSAGE_ID, "\U0001F389")
        )

    def test_list_empty_and_grouped_embed_with_filters(self):
        empty = self.invoke("list", self.interaction())
        self.assertIn("No reaction roles are configured",
                      self.reply_text(empty))

        self.add_binding(message_id=MESSAGE_ID, emoji="\U0001F389",
                         role_id=ROLE_A)
        self.add_binding(message_id=MESSAGE_ID, emoji="\u2764\ufe0f",
                         role_id=ROLE_B)
        self.add_binding(
            channel_id=CHANNEL_B_ID, message_id=MESSAGE_B_ID,
            emoji=f"<:party:{CUSTOM_EMOJI_ID}>", role_id=ROLE_MISSING,
        )
        self.add_binding(
            guild_id=GUILD_B, message_id=MESSAGE_ID, emoji="\U0001F389",
            role_id=ROLE_A,
        )

        interaction = self.invoke("list", self.interaction())
        content, kwargs = self.last_message(interaction)
        self.assertIsNone(content)
        embed = kwargs["embed"]
        self.assertEqual(embed.title, "Reaction Roles")
        self.assertEqual(embed.footer.text, "3 binding(s)")
        description = embed.description
        self.assertIn(self.link(), description)
        self.assertIn(
            self.link(message_id=MESSAGE_B_ID, channel_id=CHANNEL_B_ID),
            description,
        )
        self.assertIn("\U0001F389 -> " + self.role_a.mention, description)
        self.assertIn("\u2764 -> " + self.role_b.mention, description)
        self.assertIn(f"<:party:{CUSTOM_EMOJI_ID}> -> ", description)
        self.assertIn(f"`{ROLE_MISSING}` (deleted role)", description)
        self.assertIn(f"<#{CHANNEL_ID}>", description)
        self.assertIn(f"<#{CHANNEL_B_ID}>", description)

        # Raw message ID filters to the interaction channel by default.
        by_id = self.invoke(
            "list", self.interaction(channel=self.channel),
            message=str(MESSAGE_ID),
        )
        _, by_id_kwargs = self.last_message(by_id)
        by_id_embed = by_id_kwargs["embed"]
        self.assertEqual(by_id_embed.footer.text, "2 binding(s)")
        self.assertIn("\U0001F389", by_id_embed.description)
        self.assertIn("\u2764", by_id_embed.description)
        self.assertNotIn("party", by_id_embed.description)

        # Raw message ID plus explicit channel resolves another channel.
        by_channel = self.invoke(
            "list", self.interaction(channel=self.channel),
            message=str(MESSAGE_B_ID), channel=self.channel_b,
        )
        _, by_channel_kwargs = self.last_message(by_channel)
        by_channel_embed = by_channel_kwargs["embed"]
        self.assertEqual(by_channel_embed.footer.text, "1 binding(s)")
        self.assertIn(f"<:party:{CUSTOM_EMOJI_ID}>", by_channel_embed.description)

        # Message link filters to that message regardless of interaction channel.
        by_link = self.invoke(
            "list", self.interaction(channel=self.channel),
            message=self.link(
                message_id=MESSAGE_B_ID, channel_id=CHANNEL_B_ID
            ),
        )
        _, by_link_kwargs = self.last_message(by_link)
        self.assertEqual(by_link_kwargs["embed"].footer.text, "1 binding(s)")

        # Channel-only filter.
        by_channel_only = self.invoke(
            "list", self.interaction(), channel=self.channel_b,
        )
        _, channel_only_kwargs = self.last_message(by_channel_only)
        self.assertEqual(channel_only_kwargs["embed"].footer.text, "1 binding(s)")

        # Raw ID in a channel that does not hold the message -> no match.
        wrong_channel = self.invoke(
            "list", self.interaction(), message=str(MESSAGE_ID),
            channel=self.channel_b,
        )
        self.assertIn("No reaction roles are configured",
                      self.reply_text(wrong_channel))

    def test_list_input_validation_and_long_output_truncation(self):
        self.add_binding(message_id=MESSAGE_ID, emoji="\U0001F389",
                         role_id=ROLE_A)

        bad_message = self.invoke(
            "list", self.interaction(), message="bad",
        )
        self.assertIn("message ID or a Discord message link",
                      self.reply_text(bad_message))

        foreign = self.invoke(
            "list", self.interaction(), message=self.link(guild_id=GUILD_B),
        )
        self.assertIn("another server", self.reply_text(foreign))

        mismatch = self.invoke(
            "list", self.interaction(), message=self.link(),
            channel=self.channel_b,
        )
        self.assertIn("does not match", self.reply_text(mismatch))

        other_guild = FakeGuild(GUILD_B)
        foreign_channel = FakeChannel(other_guild, CHANNEL_ID)
        bad_channel = self.invoke(
            "list", self.interaction(), channel=foreign_channel,
        )
        self.assertIn("does not belong to this server",
                      self.reply_text(bad_channel))

        # Many bindings force description truncation under Discord limits.
        for index in range(150):
            emoji_id = 250000000000100000 + index
            normalized = rr.normalize_emoji(f"<:e{index}:{emoji_id}>")
            db.create_reaction_role(
                GUILD_A, CHANNEL_ID, MESSAGE_ID + 1 + index,
                normalized.key, normalized.emoji, ROLE_A,
            )
        interaction = self.invoke("list", self.interaction())
        _, kwargs = self.last_message(interaction)
        embed = kwargs["embed"]
        self.assertLessEqual(len(embed.description), 4000)
        self.assertTrue(embed.description.endswith("... (truncated)"))
        self.assertEqual(embed.footer.text, "151 binding(s)")

        lines = rr._truncate_lines(["a" * 20, "b" * 30], limit=40)
        self.assertEqual(lines, "a" * 20 + "\n... (truncated)")
        self.assertLessEqual(len(lines), 40)
        lines = rr._truncate_lines(["a" * 10, "b" * 20], limit=20)
        self.assertEqual(lines, "a" * 4 + "\n... (truncated)")
        self.assertEqual(len(lines), 20)
        self.assertEqual(rr._truncate_lines(["c" * 30], limit=10), "c" * 10)
        self.assertEqual(rr._truncate_lines([], limit=10), "")


class TestPhase25RawListeners(Phase25TestCase):
    def raw_add(self, payload):
        asyncio.run(self.cog.on_raw_reaction_add(payload))

    def raw_remove(self, payload):
        asyncio.run(self.cog.on_raw_reaction_remove(payload))

    def test_raw_add_and_remove_toggle_role_with_reason(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.raw_add(self.payload(member=self.member))
        self.assertEqual(self.member.roles, [self.role_a])
        self.assertEqual(
            self.member.add_calls, [((self.role_a,), "Reaction role")]
        )

        # Raw remove has no member payload; resolve from guild cache.
        self.raw_remove(self.payload(member=None))
        self.assertEqual(self.member.roles, [])
        self.assertEqual(
            self.member.remove_calls, [((self.role_a,), "Reaction role")]
        )

    def test_raw_add_resolves_member_via_fetch_when_uncached(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        fetched = FakeMember(MEMBER_ID, self.guild)
        self.guild.members.remove(self.member)
        self.guild.extra_fetched_members[MEMBER_ID] = fetched

        self.raw_add(self.payload(member=None))
        self.assertEqual(fetched.roles, [self.role_a])
        self.assertEqual(
            fetched.add_calls, [((self.role_a,), "Reaction role")]
        )

        self.raw_remove(self.payload(member=None))
        self.assertEqual(fetched.roles, [])
        self.assertEqual(
            fetched.remove_calls, [((self.role_a,), "Reaction role")]
        )

    def test_raw_add_falls_back_to_fetch_when_get_member_raises(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        fetched = FakeMember(MEMBER_ID, self.guild)
        self.guild.extra_fetched_members[MEMBER_ID] = fetched
        self.guild.member_lookup_error = RuntimeError("cache exploded")

        self.raw_add(self.payload(member=None))
        self.assertEqual(fetched.roles, [self.role_a])

    def test_member_fetch_errors_are_swallowed(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.guild.members.remove(self.member)
        for error in (not_found_error(), forbidden_error(), http_error()):
            self.guild.member_fetch_error = error
            self.raw_add(self.payload(user_id=25999, member=None))
            self.raw_remove(self.payload(user_id=25999, member=None))
        self.guild.member_fetch_error = None
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.member.remove_calls, [])

    def test_custom_and_unicode_normalized_emoji_match_bindings(self):
        self.add_binding(
            emoji=f"<a:party:{CUSTOM_EMOJI_ID}>", role_id=ROLE_A
        )
        self.add_binding(emoji="\u2764\ufe0f", role_id=ROLE_B)
        custom_payload_emoji = discord.PartialEmoji(
            name="renamed", id=CUSTOM_EMOJI_ID, animated=False
        )
        self.raw_add(self.payload(emoji=custom_payload_emoji,
                                  member=self.member))
        self.assertEqual(self.member.roles, [self.role_a])

        self.raw_add(self.payload(emoji="\u2764", member=self.member))
        self.assertEqual(self.member.roles, [self.role_a, self.role_b])

        # Removing with FE0F variant still maps to the bare-heart key.
        self.raw_remove(self.payload(emoji="\u2764\ufe0f", member=None))
        self.assertEqual(self.member.roles, [self.role_a])

    def test_role_add_and_remove_failures_are_logged_not_raised(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        for error in (forbidden_error(), not_found_error(), http_error()):
            self.member.add_error = error
            self.member.remove_error = error
            self.raw_add(self.payload(member=self.member))
            self.raw_remove(self.payload(member=self.member))
        self.member.add_error = None
        self.member.remove_error = None
        self.assertEqual(self.member.roles, [])

    def test_listener_wrappers_swallow_unexpected_errors(self):
        with mock.patch.object(
            self.cog,
            "_handle_raw_reaction",
            new_callable=mock.AsyncMock,
            side_effect=RuntimeError("boom"),
        ):
            self.raw_add(self.payload(member=self.member))
            self.raw_remove(self.payload(member=self.member))
        with mock.patch.object(
            self.cog,
            "_handle_raw_reaction",
            new_callable=mock.AsyncMock,
            side_effect=asyncio.CancelledError,
        ):
            with self.assertRaises(asyncio.CancelledError):
                self.raw_add(self.payload(member=self.member))

    def test_ignored_payloads_never_apply_roles(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.add_binding(emoji="\u2764", role_id=ROLE_B)
        bot_payload_member = FakeMember(25198, self.guild, bot=True)
        self.guild.add_member(bot_payload_member)

        # DM (no guild), self reaction, bot member payload, unknown guild.
        self.raw_add(self.payload(guild_id=None, member=self.member))
        self.raw_remove(self.payload(guild_id=None, member=self.member))
        self.raw_add(self.payload(user_id=BOT_ID, member=self.member))
        self.raw_remove(self.payload(user_id=BOT_ID, member=self.member))
        self.raw_add(self.payload(member=bot_payload_member))
        self.raw_remove(self.payload(member=bot_payload_member))
        self.raw_add(self.payload(
            guild_id=259999999999999999, member=self.member
        ))

        # Bot resolved through cache/fetch is also ignored.
        self.raw_add(self.payload(user_id=25198, member=None))
        self.raw_remove(self.payload(user_id=25198, member=None))

        # Invalid emoji token and unknown message/channel.
        self.raw_add(self.payload(emoji="party", member=self.member))
        self.raw_remove(self.payload(emoji="123", member=self.member))
        self.raw_add(self.payload(message_id=MESSAGE_B_ID,
                                  member=self.member))
        self.raw_remove(self.payload(channel_id=CHANNEL_B_ID,
                                     member=self.member))

        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.member.remove_calls, [])
        self.assertEqual(bot_payload_member.add_calls, [])
        self.assertEqual(bot_payload_member.remove_calls, [])

        # Valid event after all ignored payloads still applies the role.
        self.raw_add(self.payload(member=self.member))
        self.assertEqual(self.member.roles, [self.role_a])

    def test_role_safety_guards_skip_listener_role_changes(self):
        self.add_binding(emoji="\U0001F600", role_id=ROLE_MANAGED)
        self.add_binding(emoji="\U0001F601", role_id=0)
        self.add_binding(emoji="\U0001F602", role_id=ROLE_HIGH)
        self.add_binding(emoji="\U0001F603", role_id=ROLE_MISSING)
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.add_binding(emoji="\U0001F604", role_id=ROLE_A)

        for emoji in ("\U0001F600", "\U0001F601", "\U0001F602", "\U0001F603"):
            self.raw_add(self.payload(emoji=emoji, member=self.member))
            self.raw_remove(self.payload(emoji=emoji, member=self.member))
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.member.remove_calls, [])

        # Existing managed role is not removed either.
        self.member.roles.append(self.managed_role)
        self.raw_remove(self.payload(emoji="\U0001F600", member=self.member))
        self.assertIn(self.managed_role, self.member.roles)
        self.member.roles.remove(self.managed_role)

        # Bot missing Manage Roles.
        original_permissions = self.guild.me.guild_permissions
        self.guild.me.guild_permissions = FakePermissions(manage_roles=False)
        try:
            self.raw_add(self.payload(emoji="\U0001F389", member=self.member))
        finally:
            self.guild.me.guild_permissions = original_permissions
        self.assertEqual(self.member.add_calls, [])

        # Bot member unavailable in guild cache.
        original_me = self.guild.me
        self.guild.me = None
        try:
            self.raw_add(self.payload(emoji="\U0001F604", member=self.member))
        finally:
            self.guild.me = original_me
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.member.remove_calls, [])

        # Valid binding still applies once the bot guards are restored.
        self.raw_add(self.payload(emoji="\U0001F389", member=self.member))
        self.assertEqual(self.member.roles, [self.role_a])

    def test_disabled_guild_skips_cache_hydration_and_binding_db_loads(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        set_module(GUILD_A, False)

        with mock.patch.object(
            db,
            "list_reaction_roles_for_guild",
            wraps=db.list_reaction_roles_for_guild,
        ) as list_mock, mock.patch.object(
            self.cog,
            "_lookup_binding",
            new_callable=mock.AsyncMock,
        ) as lookup_mock:
            self.raw_add(self.payload(member=self.member))
            self.raw_remove(self.payload(member=self.member))

        self.assertEqual(list_mock.call_count, 0)
        lookup_mock.assert_not_awaited()
        self.assertNotIn(GUILD_A, self.cog._guild_indexes)
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.member.remove_calls, [])

        # Re-enabling hydrates and applies on the next event.
        set_module(GUILD_A, True)
        self.raw_add(self.payload(member=self.member))
        self.assertEqual(self.member.roles, [self.role_a])
        self.assertIn(GUILD_A, self.cog._guild_indexes)

    def test_module_check_failure_fails_closed_without_hydration(self):
        with mock.patch.object(
            runtime, "is_module_enabled", side_effect=RuntimeError("db down")
        ), mock.patch.object(
            db, "list_reaction_roles_for_guild"
        ) as list_mock:
            self.raw_add(self.payload(member=self.member))
        list_mock.assert_not_called()
        self.assertNotIn(GUILD_A, self.cog._guild_indexes)
        self.assertEqual(self.member.add_calls, [])

    def test_cache_hydrates_once_and_invalidates_on_add_and_remove(self):
        self.add_binding(emoji="\U0001F389", role_id=ROLE_A)
        self.post_message(MESSAGE_B_ID)
        with mock.patch.object(
            db,
            "list_reaction_roles_for_guild",
            wraps=db.list_reaction_roles_for_guild,
        ) as list_mock:
            self.raw_add(self.payload(member=self.member))
            self.raw_remove(self.payload(member=self.member))
            self.assertEqual(list_mock.call_count, 1)
            self.assertIn(GUILD_A, self.cog._guild_indexes)

            added = self.invoke(
                "add", self.interaction(), message=str(MESSAGE_B_ID),
                emoji="\u2764\ufe0f", role=self.role_b,
            )
            self.assertIn("Added reaction role", self.reply_text(added))
            self.assertNotIn(GUILD_A, self.cog._guild_indexes)

            self.raw_add(self.payload(
                message_id=MESSAGE_B_ID, emoji="\u2764",
                member=self.member,
            ))
            self.assertEqual(list_mock.call_count, 2)
            self.assertEqual(self.member.roles, [self.role_b])

            self.member.roles.remove(self.role_b)
            added_calls = len(self.member.add_calls)
            removed = self.invoke(
                "remove", self.interaction(), message=str(MESSAGE_B_ID),
                emoji="\u2764", channel=self.channel,
            )
            self.assertIn("Removed reaction role", self.reply_text(removed))
            self.assertNotIn(GUILD_A, self.cog._guild_indexes)

            self.raw_add(self.payload(
                message_id=MESSAGE_B_ID, emoji="\u2764",
                member=self.member,
            ))
            self.assertEqual(list_mock.call_count, 3)
            self.assertEqual(len(self.member.add_calls), added_calls)
            self.assertEqual(self.member.roles, [])

    def test_guild_caches_are_isolated(self):
        guild_b = FakeGuild(GUILD_B, "Second Guild")
        role_b_b = guild_b.add_role(FakeRole(ROLE_B, "Guild B Role", position=10))
        member_b = guild_b.add_member(FakeMember(MEMBER_ID))
        guild_b.me.top_role = FakeRole(
            250000000000009997, "BotTopB", position=100, guild=guild_b
        )
        guild_b.me.guild_permissions = FakePermissions(manage_roles=True)
        guild_b.add_channel(FakeChannel(guild_b, CHANNEL_B_ID))
        self.bot._guild_map[GUILD_B] = guild_b
        set_module(GUILD_B, True)
        self.add_binding(
            guild_id=GUILD_B, channel_id=CHANNEL_B_ID,
            message_id=MESSAGE_B_ID, emoji="\U0001F389", role_id=ROLE_B,
        )

        # Guild A does not see guild B's binding.
        self.raw_add(self.payload(member=self.member))
        self.assertEqual(self.member.add_calls, [])
        self.assertEqual(self.cog._guild_indexes[GUILD_A], {})

        # Guild B resolves its own binding and member.
        self.raw_add(self.payload(
            guild_id=GUILD_B, channel_id=CHANNEL_B_ID,
            message_id=MESSAGE_B_ID, user_id=MEMBER_ID, member=None,
        ))
        self.assertEqual(member_b.roles, [role_b_b])
        self.assertEqual(
            member_b.add_calls, [((role_b_b,), "Reaction role")]
        )
        self.assertIn(MESSAGE_B_ID, self.cog._guild_indexes[GUILD_B])
        self.assertEqual(self.member.add_calls, [])

        asyncio.run(self.cog.cog_unload())
        self.assertEqual(self.cog._guild_indexes, {})
        self.assertEqual(self.cog._cache_generation, {})

