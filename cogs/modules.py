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

HELP_FIELD_VALUE_LIMIT = 1024
HELP_EMBED_TOTAL_BUDGET = 3600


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


def _command_mention(command, command_ids=None):
    """Clickable slash mention when the top-level ID is known."""
    command_ids = command_ids or {}
    parts = command.lstrip("/").split()
    command_id = command_ids.get(parts[0]) if parts else None

    if command_id:
        return f"</{' '.join(parts)}:{command_id}>"

    return f"`{command}`"


def _tree_command_ids(tree):
    """Top-level command IDs already known to the local command tree."""
    ids = {}
    getter = getattr(tree, "get_commands", None)

    if not callable(getter):
        return ids

    for command in getter():
        command_id = getattr(command, "id", None)
        name = getattr(command, "name", None)

        if name and command_id:
            ids[name] = command_id

    return ids


def _help_lines(spec, is_admin, command_ids=None):
    admin_commands = frozenset(spec.admin_commands)
    lines = []

    for command in spec.commands:
        admin_only = command in admin_commands

        if admin_only and not is_admin:
            continue

        description = spec.description_for(command)
        mention = _command_mention(command, command_ids)
        prefix = "🔒 " if admin_only else ""
        suffix = f": {description}." if description else ""
        lines.append(f"{prefix}{mention}{suffix}")

    return lines


def _help_block(spec, is_admin, command_ids=None):
    """One atomic category block, or None when nothing is visible."""
    lines = _help_lines(spec, is_admin, command_ids)

    if not lines:
        return None

    tagline = spec.tagline or spec.description
    return (
        f"{spec.emoji} **{spec.name}**\n*{tagline}*\n"
        + "\n".join(lines)
    )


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


def _help_page_text(page_index, blocks, header):
    parts = [header] if page_index == 0 else []
    parts.extend(blocks)
    return "\n\n".join(parts)


def _build_help_embeds(guild, enabled, is_admin, command_ids=None):
    """Render help as whole category blocks packed into safe embeds."""
    brand = config.BOT_NAME
    header = (
        f"**Mode:** {_mode_label(guild.id)}\n"
        + (
            "Showing all commands. 🔒 marks admin-only commands."
            if is_admin
            else "Showing member commands."
        )
    )
    blocks = []

    for spec in registry.implemented_modules():
        if spec.id not in enabled:
            continue

        block = _help_block(spec, is_admin, command_ids)

        if block:
            blocks.append(block)

    if not blocks:
        blocks = ["No commands are available right now."]

    title = f"❓ {brand} — {guild.name}"[:256]
    continuation_title = f"{title} (cont.)"[:256]
    footer = (
        "🔒 = admin-only. Change modules with /modules enable|disable."
        if is_admin
        else "Ask a server admin to enable more modules."
    )

    # Budget the *whole* embed, not just its description: Discord also counts
    # the title and footer toward the 6,000-character per-message embed cap.
    overhead = max(len(title), len(continuation_title)) + len(footer) + 16
    description_budget = HELP_EMBED_TOTAL_BUDGET - overhead

    # A single pathological block may still be line-chunked; normal category
    # blocks are never split across pages.
    block_limit = description_budget - len(header) - 2
    expanded = []

    for block in blocks:
        if len(block) <= block_limit:
            expanded.append(block)
        else:
            expanded.extend(_chunk_lines(block.splitlines(), block_limit))

    pages = []
    current = []

    for block in expanded:
        candidate = current + [block]

        if current and len(
            _help_page_text(len(pages), candidate, header)
        ) > description_budget:
            pages.append(current)
            current = []

        current.append(block)

    if current:
        pages.append(current)

    embeds = []

    for index, page in enumerate(pages):
        embeds.append(
            discord.Embed(
                title=title if index == 0 else continuation_title,
                description=_help_page_text(index, page, header),
                color=discord.Color.blurple(),
            )
        )

    embeds[-1].set_footer(text=footer[:2048])
    return embeds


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
        self._fetched_command_ids = None

    async def _help_command_ids(self):
        """Local tree IDs, with one optional remote-cache fallback."""
        ids = _tree_command_ids(getattr(self.bot, "tree", None))

        if ids:
            return ids

        if self._fetched_command_ids is None:
            self._fetched_command_ids = {}

            # Offline tests have no connected user and must never fetch.
            if getattr(self.bot, "user", None) is not None:
                fetch = getattr(self.bot.tree, "fetch_commands", None)

                if callable(fetch):
                    try:
                        commands = await fetch()
                    except (discord.Forbidden, discord.HTTPException) as error:
                        logger.debug(
                            "Could not fetch app command IDs: %s",
                            type(error).__name__,
                        )
                    else:
                        for command in commands:
                            command_id = getattr(command, "id", None)
                            name = getattr(command, "name", None)

                            if name and command_id:
                                self._fetched_command_ids[name] = command_id

        return self._fetched_command_ids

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
        command_ids = await self._help_command_ids()
        embeds = _build_help_embeds(
            interaction.guild, enabled, is_admin, command_ids
        )

        # One embed per Discord message: a single embeds=[...] payload would
        # be rejected once its combined size exceeds 6,000 characters.
        await interaction.response.send_message(
            embed=embeds[0], ephemeral=True
        )

        for embed in embeds[1:]:
            await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ModulesCog(bot))
