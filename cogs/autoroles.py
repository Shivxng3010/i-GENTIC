"""Community auto-roles cog: automatic role assignment on join."""

import asyncio
import functools
import logging
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.autoroles")

AUTOROLES_MODULE_ID = "community.auto_roles"
AUTOROLE_TARGETS = ("human", "bot")
MAX_AUTO_ROLES_PER_TARGET = db.MAX_AUTO_ROLES_PER_TARGET

AUTOROLE_TARGET_CHOICES = [
    app_commands.Choice(name="Human", value="human"),
    app_commands.Choice(name="Bot", value="bot"),
]
AUTOROLE_CLEAR_TARGET_CHOICES = [
    app_commands.Choice(name="All", value="all"),
    app_commands.Choice(name="Human", value="human"),
    app_commands.Choice(name="Bot", value="bot"),
]


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


async def _reply(interaction, text=None, *, embed=None):
    if interaction.response.is_done():
        return await interaction.followup.send(
            text, embed=embed, ephemeral=True
        )

    return await interaction.response.send_message(
        text, embed=embed, ephemeral=True
    )


def _admin_required(callback):
    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        if not _has_permission(interaction.user, "manage_guild"):
            await _reply(
                interaction,
                "You need **Manage Server** to use this command.",
            )
            return None

        return await callback(self, interaction, *args, **kwargs)

    return wrapper


def _can_assign_role(guild, role, me=None):
    if me is None:
        me = getattr(guild, "me", None)

    if me is None:
        return False, "the bot member is not cached"

    if role.is_default():
        return False, "`@everyone` cannot be used as an auto-role"

    if role.managed:
        return False, "integration or bot-managed roles cannot be used as auto-roles"

    permissions = getattr(me, "guild_permissions", None)
    if not getattr(permissions, "manage_roles", False):
        return False, "the bot lacks **Manage Roles**"

    top_role = getattr(me, "top_role", None)
    if top_role is None or top_role.position <= role.position:
        return False, "the role is above the bot's highest role"

    return True, ""


class AutorolesCog(commands.Cog):
    """Configure automatic role assignment on member join."""

    autorole_group = app_commands.Group(
        name="autorole",
        description="Automatic role assignment on join.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    @autorole_group.command(
        name="add",
        description="Add a role to assign on join (human or bot).",
    )
    @modules_runtime.require_module(AUTOROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        role="Role to assign on join.",
        target="Whether this role applies to humans or bots (default: human).",
    )
    @app_commands.choices(target=AUTOROLE_TARGET_CHOICES)
    async def add(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        target: Literal["human", "bot"] = "human",
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        # Verify role belongs to this guild
        if role.guild.id != guild.id:
            await _reply(
                interaction,
                "That role does not belong to this server.",
            )
            return

        # Basic role validation
        if role.is_default():
            await _reply(
                interaction,
                "`@everyone` cannot be used as an auto-role.",
            )
            return

        if role.managed:
            await _reply(
                interaction,
                "Integration or bot-managed roles cannot be used as auto-roles.",
            )
            return

        me = guild.me
        if me is None:
            await _reply(
                interaction,
                "Bot member is not cached; cannot verify permissions.",
            )
            return

        permissions = getattr(me, "guild_permissions", None)
        if not getattr(permissions, "manage_roles", False):
            await _reply(
                interaction,
                "I need **Manage Roles** to assign roles on join.",
            )
            return

        top_role = getattr(me, "top_role", None)
        if top_role is None or top_role.position <= role.position:
            await _reply(
                interaction,
                "I cannot assign that role: it is above my highest role.",
            )
            return

        try:
            result = await asyncio.to_thread(
                db.add_auto_role, guild.id, role.id, target
            )
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except Exception:
            logger.exception("Failed to add auto-role for guild %s", guild.id)
            await _reply(
                interaction,
                "An error occurred while saving the auto-role. Please try again.",
            )
            return

        if result == "exists":
            await _reply(
                interaction,
                f"{role.mention} is already in the {target} auto-roles list.",
            )
        else:
            await _reply(
                interaction,
                f"Added {role.mention} to {target} auto-roles. "
                f"Assigned on next {target} join.",
            )

    @autorole_group.command(
        name="remove",
        description="Remove a role from the auto-assign list.",
    )
    @modules_runtime.require_module(AUTOROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        role="Role to remove from auto-assign list.",
        target="Whether this role applies to humans or bots (default: human).",
    )
    @app_commands.choices(target=AUTOROLE_TARGET_CHOICES)
    async def remove(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        target: Literal["human", "bot"] = "human",
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        if role.guild.id != guild.id:
            await _reply(
                interaction,
                "That role does not belong to this server.",
            )
            return

        try:
            deleted = await asyncio.to_thread(
                db.remove_auto_role, guild.id, role.id, target
            )
        except Exception:
            logger.exception("Failed to remove auto-role for guild %s", guild.id)
            await _reply(
                interaction,
                "An error occurred while removing the auto-role. Please try again.",
            )
            return

        if deleted:
            await _reply(
                interaction,
                f"Removed {role.mention} from {target} auto-roles.",
            )
        else:
            await _reply(
                interaction,
                f"{role.mention} was not in the {target} auto-roles list.",
            )

    @autorole_group.command(
        name="list",
        description="Show configured auto-roles.",
    )
    @modules_runtime.require_module(AUTOROLES_MODULE_ID)
    @_admin_required
    async def list(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            all_roles = await asyncio.to_thread(db.get_auto_roles, guild.id)
            enabled = await asyncio.to_thread(
                db.is_auto_roles_enabled, guild.id
            )
        except Exception:
            logger.exception("Failed to list auto-roles for guild %s", guild.id)
            await _reply(
                interaction,
                "An error occurred while loading auto-roles. Please try again.",
            )
            return

        human_roles = [r for r in all_roles if r.target == "human"]
        bot_roles = [r for r in all_roles if r.target == "bot"]

        me = guild.me
        manage_roles = (
            getattr(getattr(me, "guild_permissions", None), "manage_roles", False)
        )
        top_role_pos = getattr(getattr(me, "top_role", None), "position", None)

        embed = discord.Embed(
            title=f"Auto-roles — {guild.name}"[:256],
            color=discord.Color.blurple(),
        )

        if not enabled:
            embed.description = "⚠️ Auto-roles are currently **disabled** for this server."

        if not manage_roles:
            embed.description = (
                (embed.description or "") + "\n⚠️ I lack **Manage Roles**; "
                "auto-roles will not be assigned until this is fixed."
            )

        def format_roles(roles, label):
            if not roles:
                return f"**{label}**: (none)"

            lines = [f"**{label}** ({len(roles)}/{MAX_AUTO_ROLES_PER_TARGET}):"]
            for entry in roles:
                role = guild.get_role(entry.role_id)
                if role is None:
                    lines.append(f"  • `<@&{entry.role_id}>` (deleted)")
                else:
                    flags = []
                    if role.managed:
                        flags.append("managed")
                    if top_role_pos is not None and role.position >= top_role_pos:
                        flags.append("above bot top role")
                    if role in getattr(me, "roles", ()):
                        flags.append("already on bot")
                    flag_str = f" [{', '.join(flags)}]" if flags else ""
                    lines.append(f"  • {role.mention}{flag_str}")

            return "\n".join(lines)

        embed.add_field(
            name="Humans",
            value=format_roles(human_roles, "Humans"),
            inline=False,
        )
        embed.add_field(
            name="Bots",
            value=format_roles(bot_roles, "Bots"),
            inline=False,
        )

        await _reply(interaction, embed=embed)

    @autorole_group.command(
        name="toggle",
        description="Enable or disable auto-roles for this server.",
    )
    @modules_runtime.require_module(AUTOROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(enabled="True to enable, False to disable.")
    async def toggle(self, interaction: discord.Interaction, enabled: bool):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            await asyncio.to_thread(
                db.set_auto_roles_enabled, guild.id, bool(enabled)
            )
        except Exception:
            logger.exception("Failed to toggle auto-roles for guild %s", guild.id)
            await _reply(
                interaction,
                "An error occurred while updating the setting. Please try again.",
            )
            return

        state = "enabled" if enabled else "disabled"
        await _reply(interaction, f"Auto-roles are now **{state}**.")

    @autorole_group.command(
        name="clear",
        description="Remove all auto-roles (requires confirmation).",
    )
    @modules_runtime.require_module(AUTOROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        confirm="Must be True to delete all auto-roles.",
        target="Which target to clear (default: all).",
    )
    @app_commands.choices(target=AUTOROLE_CLEAR_TARGET_CHOICES)
    async def clear(
        self,
        interaction: discord.Interaction,
        confirm: bool = False,
        target: Literal["all", "human", "bot"] = "all",
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        if not confirm:
            await _reply(
                interaction,
                "Clear cancelled. Re-run with `confirm: true` to delete "
                f"all {target} auto-roles.",
            )
            return

        tgt = None if target == "all" else target
        try:
            deleted = await asyncio.to_thread(
                db.clear_auto_roles, guild.id, tgt
            )
        except Exception:
            logger.exception("Failed to clear auto-roles for guild %s", guild.id)
            await _reply(
                interaction,
                "An error occurred while clearing auto-roles. Please try again.",
            )
            return

        label = "all" if target == "all" else target
        await _reply(
            interaction,
            f"Cleared **{deleted}** {label} auto-role(s).",
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member is None:
            return

        guild = member.guild
        if guild is None:
            return

        try:
            module_enabled = await asyncio.to_thread(
                modules_runtime.is_module_enabled,
                guild.id,
                AUTOROLES_MODULE_ID,
            )
            if not module_enabled:
                return

            enabled = await asyncio.to_thread(
                db.is_auto_roles_enabled, guild.id
            )
            if not enabled:
                return

            target = "bot" if member.bot else "human"
            entries = await asyncio.to_thread(
                db.get_auto_roles, guild.id, target
            )
        except Exception:
            logger.exception(
                "Auto-roles check failed for guild %s", guild.id
            )
            return

        if not entries:
            return

        me = guild.me
        if me is None:
            return

        permissions = getattr(me, "guild_permissions", None)
        if not getattr(permissions, "manage_roles", False):
            logger.warning(
                "Auto-roles skipped in guild %s: bot lacks Manage Roles",
                guild.id,
            )
            return

        top_role = me.top_role
        if top_role is None:
            return

        roles_to_add = []
        for entry in entries:
            role = guild.get_role(entry.role_id)
            if role is None:
                continue
            if role.is_default():
                continue
            if role.managed:
                continue
            if role.position >= top_role.position:
                continue
            if role in member.roles:
                continue
            roles_to_add.append(role)

        if not roles_to_add:
            return

        try:
            await member.add_roles(
                *roles_to_add, reason="Auto-role on join"
            )
        except discord.Forbidden:
            logger.warning(
                "Auto-roles batch Forbidden in guild %s; trying per-role",
                guild.id,
            )
            for role in roles_to_add:
                try:
                    await member.add_roles(role, reason="Auto-role on join")
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    logger.warning(
                        "Failed to assign auto-role %s to %s in guild %s",
                        role.id,
                        member.id,
                        guild.id,
                    )
        except (discord.NotFound, discord.HTTPException) as e:
            logger.warning(
                "Auto-roles batch failed in guild %s: %s",
                guild.id,
                type(e).__name__,
            )
            for role in roles_to_add:
                try:
                    await member.add_roles(role, reason="Auto-role on join")
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    logger.warning(
                        "Failed to assign auto-role %s to %s in guild %s",
                        role.id,
                        member.id,
                        guild.id,
                    )


async def setup(bot):
    await bot.add_cog(AutorolesCog(bot))
