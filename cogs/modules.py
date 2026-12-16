"""Module management, dynamic help, and new-guild quick start."""

import logging

import discord
from discord import app_commands
from discord.ext import commands

import config
import db
import module_registry as registry
import modules_runtime
import usage_caps

logger = logging.getLogger("i_GENTIC.modules")

HELP_MAX_FIELDS = 25
HELP_FIELD_VALUE_LIMIT = 1024
HELP_EMBED_CHAR_BUDGET = 5900


def _mode_label(guild_id):
    mode = modules_runtime.get_guild_mode(guild_id)
    return registry.MODE_LABELS.get(mode, mode)


def _is_help_admin(interaction):
    permissions = getattr(
        getattr(interaction, "user", None), "guild_permissions", None
    )
    return bool(
        getattr(permissions, "manage_guild", False)
        or getattr(permissions, "administrator", False)
    )


def _help_lines(spec, is_admin):
    admin_commands = frozenset(spec.admin_commands)
    lines = []

    for command in spec.commands:
        admin_only = command in admin_commands

        if admin_only and not is_admin:
            continue

        lines.append(
            f"🔒 `{command}`" if admin_only else f"`{command}`"
        )

    return lines


def _chunk_lines(lines, limit=HELP_FIELD_VALUE_LIMIT):
    chunks = []
    current = []
    current_length = 0

    for line in lines:
        line = str(line)
        extra = len(line) + (1 if current else 0)

        if current and current_length + extra > limit:
            chunks.append("\n".join(current))
            current = []
            current_length = 0

        while len(line) > limit:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_length = 0

            chunks.append(line[:limit])
            line = line[limit:]

        if not line:
            continue

        current.append(line)
        current_length += len(line) + (1 if current_length else 0)

    if current:
        chunks.append("\n".join(current))

    return chunks


def _add_help_module(embed, spec, is_admin):
    """Add one module's visible commands; True when budget cut it short."""
    lines = _help_lines(spec, is_admin)

    if not lines:
        return False

    for index, value in enumerate(_chunk_lines(lines)):
        if len(embed.fields) >= HELP_MAX_FIELDS:
            return True

        name = spec.name if index == 0 else f"{spec.name} (cont.)"
        name = name[:256]

        if len(embed) + len(name) + len(value) > HELP_EMBED_CHAR_BUDGET:
            return True

        embed.add_field(name=name, value=value, inline=False)

    return False


def _can_send_embed(channel, me):
    try:
        permissions = channel.permissions_for(me)
    except Exception:
        return False

    return bool(
        getattr(permissions, "view_channel", False)
        and getattr(permissions, "send_messages", False)
        and getattr(permissions, "embed_links", False)
    )


def _select_quick_start_channel(guild):
    me = getattr(guild, "me", None)

    if me is None:
        return None

    candidates = []
    system_channel = getattr(guild, "system_channel", None)

    if system_channel is not None:
        candidates.append(system_channel)

    candidates.extend(getattr(guild, "text_channels", ()) or ())
    seen = set()

    for channel in candidates:
        channel_id = getattr(channel, "id", None)

        if channel is None or channel_id in seen:
            continue

        seen.add(channel_id)

        if _can_send_embed(channel, me):
            return channel

    return None


def _quick_start_embed(guild):
    brand = config.BOT_NAME
    guild_name = discord.utils.escape_markdown(guild.name)
    embed = discord.Embed(
        title=f"👋 {brand} is ready",
        description=(
            f"Thanks for adding **{brand}** to **{guild_name}**.\n"
            f"Current mode: **{_mode_label(guild.id)}**."
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="1. Choose a mode",
        value=(
            "Run `/setup mode` and choose Study, Community, or Hybrid. "
            "Each preset enables only the modules that mode needs."
        ),
        inline=False,
    )
    embed.add_field(
        name="2. Review the setup",
        value=(
            "Run `/setup show` to see the active mode, enabled modules, "
            "plan, and AI usage."
        ),
        inline=False,
    )
    embed.add_field(
        name="3. Explore commands",
        value=(
            "Run `/help` for the commands available to you. Admins also "
            "see setup and module controls."
        ),
        inline=False,
    )

    if config.SUPPORT_URL:
        embed.add_field(
            name="Need help?",
            value=config.SUPPORT_URL[:HELP_FIELD_VALUE_LIMIT],
            inline=False,
        )

    embed.set_footer(
        text=f"{brand} • Switching modes keeps your data and history."
    )
    return embed


async def _send_quick_start(guild):
    channel = _select_quick_start_channel(guild)

    if channel is None:
        return False

    try:
        await channel.send(embed=_quick_start_embed(guild))
    except (discord.Forbidden, discord.HTTPException):
        logger.debug(
            "Quick-start message could not be sent in guild %s", guild.id
        )
        return False
    except Exception:
        logger.exception(
            "Unexpected quick-start failure in guild %s", guild.id
        )
        return False

    return True


async def _module_autocomplete(interaction, current):
    guild = getattr(interaction, "guild", None)
    guild_id = guild.id if guild is not None else None
    enabled = modules_runtime.enabled_modules(guild_id) or frozenset()
    needle = (current or "").lower()
    choices = []

    for spec in registry.implemented_modules():
        if spec.id == registry.CORE_MODULE_ID:
            continue

        state_text = "on" if spec.id in enabled else "off"
        label = f"{spec.name} — {state_text} ({spec.id})"

        if needle and needle not in label.lower():
            continue

        choices.append(app_commands.Choice(name=label[:100], value=spec.id))

    return choices[:25]


class ModulesCog(commands.Cog):
    """Toggle feature modules and render the per-guild command list."""

    modules = app_commands.Group(
        name="modules",
        description="Enable or disable i-GENTIC feature modules.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        try:
            modules_runtime.seed_guild(
                guild.id, legacy=guild.id in config.PRO_GUILD_IDS
            )
        except Exception:
            logger.exception(
                "Could not seed module state for guild %s", guild.id
            )

        try:
            db.ensure_guild_entitlement(guild.id)
        except Exception:
            logger.exception(
                "Could not ensure entitlement for guild %s", guild.id
            )

        await _send_quick_start(guild)

    async def _require_manager(self, interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return False

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "❌ You need the Manage Server permission to use this command.",
                ephemeral=True,
            )
            return False

        return True

    @modules.command(
        name="list",
        description="List this server's feature modules and their state.",
    )
    async def modules_list(self, interaction: discord.Interaction):
        if not await self._require_manager(interaction):
            return

        guild_id = interaction.guild.id
        enabled = modules_runtime.enabled_modules(guild_id) or frozenset()

        embed = discord.Embed(
            title=f"🧩 Modules — {interaction.guild.name}",
            description=(
                f"**Mode:** {_mode_label(guild_id)}\n"
                "Toggle any module with `/modules enable` or "
                "`/modules disable`."
            ),
            color=discord.Color.blurple(),
        )

        for category, label in (
            ("shared", "Shared"),
            ("study", "Study"),
            ("ai", "AI"),
            ("community", "Community"),
        ):
            specs = [
                spec
                for spec in registry.implemented_modules()
                if spec.category == category
            ]

            if not specs:
                continue

            lines = [
                f"{'✅' if spec.id in enabled else '⬜'} **{spec.name}** — "
                f"`{spec.id}`"
                for spec in specs
            ]
            embed.add_field(name=label, value="\n".join(lines), inline=False)

        embed.set_footer(text="Planned modules appear once they ship.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @modules.command(
        name="enable",
        description="Enable a feature module on this server.",
    )
    @app_commands.describe(module="Module ID from /modules list.")
    @app_commands.autocomplete(module=_module_autocomplete)
    async def modules_enable(
        self, interaction: discord.Interaction, module: str
    ):
        if not await self._require_manager(interaction):
            return

        module_id = (module or "").strip().lower()
        spec = registry.MODULE_SPECS.get(module_id)

        if spec is None:
            await interaction.response.send_message(
                f"❌ Unknown module `{module_id}`. Run `/modules list`.",
                ephemeral=True,
            )
            return

        if not spec.implemented:
            await interaction.response.send_message(
                f"❌ **{spec.name}** is not available yet. It ships in a "
                "later update.",
                ephemeral=True,
            )
            return

        if spec.pro_only and not db.get_entitlement(
            interaction.guild.id
        ).is_pro:
            await interaction.response.send_message(
                usage_caps.pro_required_message(spec.name),
                ephemeral=True,
            )
            return

        if modules_runtime.is_module_enabled(interaction.guild.id, module_id):
            await interaction.response.send_message(
                f"ℹ️ **{spec.name}** is already enabled.",
                ephemeral=True,
            )
            return

        enabled, _ = await modules_runtime.set_module_enabled(
            interaction.guild.id, module_id, True, interaction.user.id
        )
        names = [
            registry.MODULE_SPECS[value].name
            for value in sorted(enabled)
        ]
        text = f"✅ Enabled: {', '.join(names)}."

        if spec.dependencies:
            text += " Required dependencies were enabled too."

        text += "\nMode is now **custom**."
        await interaction.response.send_message(text, ephemeral=True)

    @modules.command(
        name="disable",
        description="Disable a feature module on this server.",
    )
    @app_commands.describe(module="Module ID from /modules list.")
    @app_commands.autocomplete(module=_module_autocomplete)
    async def modules_disable(
        self, interaction: discord.Interaction, module: str
    ):
        if not await self._require_manager(interaction):
            return

        module_id = (module or "").strip().lower()
        spec = registry.MODULE_SPECS.get(module_id)

        if spec is None:
            await interaction.response.send_message(
                f"❌ Unknown module `{module_id}`. Run `/modules list`.",
                ephemeral=True,
            )
            return

        if module_id == registry.CORE_MODULE_ID:
            await interaction.response.send_message(
                "❌ The core module cannot be disabled.",
                ephemeral=True,
            )
            return

        if not modules_runtime.is_module_enabled(interaction.guild.id, module_id):
            await interaction.response.send_message(
                f"ℹ️ **{spec.name}** is already disabled.",
                ephemeral=True,
            )
            return

        _, disabled = await modules_runtime.set_module_enabled(
            interaction.guild.id, module_id, False, interaction.user.id
        )
        names = [
            registry.MODULE_SPECS[value].name
            for value in sorted(disabled)
        ]
        await interaction.response.send_message(
            f"✅ Disabled: {', '.join(names)}.\n"
            "Stored data and history are kept. Mode is now **custom**.",
            ephemeral=True,
        )

    @app_commands.command(
        name="help",
        description="Show the commands available on this server.",
    )
    @app_commands.guild_only()
    async def help_command(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        enabled = modules_runtime.enabled_modules(guild_id) or frozenset()
        is_admin = _is_help_admin(interaction)
        brand = config.BOT_NAME

        embed = discord.Embed(
            title=f"❓ {brand} — {interaction.guild.name}"[:256],
            description=(
                f"**Mode:** {_mode_label(guild_id)}\n"
                + (
                    "Showing all commands. 🔒 marks admin-only commands."
                    if is_admin
                    else "Showing commands available to you."
                )
            )[:4096],
            color=discord.Color.blurple(),
        )

        truncated = False

        for spec in registry.implemented_modules():
            if spec.id not in enabled:
                continue

            if _add_help_module(embed, spec, is_admin):
                truncated = True

        if not embed.fields:
            embed.add_field(
                name="Commands",
                value="No commands are available right now.",
                inline=False,
            )

        footer = (
            "🔒 = admin-only. Change modules with /modules enable|disable."
            if is_admin
            else "Ask a server admin to enable more modules."
        )

        if truncated:
            footer += " Some commands were omitted to fit Discord's limits."

        embed.set_footer(text=footer[:2048])
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ModulesCog(bot))
