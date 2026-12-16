"""Community levels cog: XP accrual, level-up rewards, and /levels commands."""

import asyncio
import functools
import logging
import random
import time

import discord
from discord import app_commands
from discord.ext import commands

import config
import db
import leveling
import modules_runtime
import state
import usage_caps
from db import get_entitlement

logger = logging.getLogger("i_GENTIC.levels")

def _is_admin(interaction):
    permissions = getattr(
        getattr(interaction, "user", None), "guild_permissions", None
    )
    return bool(
        getattr(permissions, "manage_guild", False)
        or getattr(permissions, "administrator", False)
    )


async def _reply(interaction, text=None, *, embed=None):
    if interaction.response.is_done():
        return await interaction.followup.send(
            text, embed=embed, ephemeral=True
        )

    return await interaction.response.send_message(
        text, embed=embed, ephemeral=True
    )


async def _require_admin(interaction):
    if _is_admin(interaction):
        return True

    await _reply(
        interaction,
        "❌ You need **Manage Server** to use this command.",
    )
    return False


def admin_only(callback):
    """Reject non-admins on subcommands of a public group."""

    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        if not await _require_admin(interaction):
            return None

        return await callback(self, interaction, *args, **kwargs)

    return wrapper


def _role_name(role):
    return getattr(role, "name", str(role))


def _can_assign_role(guild, role):
    me = getattr(guild, "me", None)

    if me is None:
        return False, "the bot member is not cached"

    permissions = getattr(me, "guild_permissions", None)

    if not getattr(permissions, "manage_roles", False):
        return False, "the bot lacks **Manage Roles**"

    top_role = getattr(me, "top_role", None)

    if top_role is None or top_role.position <= role.position:
        return False, "the role is above the bot's highest role"

    return True, ""


class LevelsCog(commands.Cog):
    """Message XP, rank cards, and level role rewards."""

    # Class-level groups so CogMeta binds every command to the cog instance.
    # A module-level group added with tree.add_command leaves binding=None,
    # so discord.py would call rank(interaction) without self and report a
    # CommandSignatureMismatch on every invocation.
    levels_group = app_commands.Group(
        name="levels",
        description="Activity XP, ranks, and level role rewards.",
        guild_only=True,
    )

    announce_group = app_commands.Group(
        name="announce",
        description="Level-up announcement settings.",
        parent=levels_group,
    )

    rewards_group = app_commands.Group(
        name="rewards",
        description="Roles granted at milestone levels.",
        parent=levels_group,
    )

    ignored_group = app_commands.Group(
        name="ignored",
        description="Channels where messages earn no XP.",
        parent=levels_group,
    )

    xp_group = app_commands.Group(
        name="xp",
        description="Adjust a member's XP.",
        parent=levels_group,
    )

    def __init__(self, bot):
        self.bot = bot

    # --- XP ENGINE ---
    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or getattr(message, "webhook_id", None):
            return

        guild = getattr(message, "guild", None)

        if guild is None:
            return

        message_type = getattr(message, "type", discord.MessageType.default)

        if message_type not in (
            discord.MessageType.default,
            discord.MessageType.reply,
        ):
            return

        if not modules_runtime.is_module_enabled(
            guild.id, "community.levels"
        ):
            return

        try:
            ctx = await self.bot.get_context(message)
        except Exception:
            ctx = None

        if ctx is not None and ctx.prefix is not None:
            return

        if not (message.content or "").strip() and not getattr(
            message, "attachments", None
        ):
            return

        try:
            settings = await asyncio.to_thread(db.get_level_settings, guild.id)
        except Exception:
            logger.warning(
                "Could not load level settings for guild %s", guild.id
            )
            return

        channel = getattr(message, "channel", None)
        channel_id = getattr(channel, "id", None)
        parent_id = getattr(channel, "parent_id", None)

        if channel_id in settings.ignored_channel_ids or (
            parent_id is not None
            and parent_id in settings.ignored_channel_ids
        ):
            return

        key = (guild.id, message.author.id)
        now = time.monotonic()
        cooldown = config.LEVEL_XP_COOLDOWN_SECONDS
        last_award = state.level_cooldowns.get(key)
        award = 0

        if last_award is None or now - last_award >= cooldown:
            award = random.randint(config.LEVEL_XP_MIN, config.LEVEL_XP_MAX)
            state.level_cooldowns[key] = now

            if len(state.level_cooldowns) > 5000:
                cutoff = now - max(cooldown * 2, 300)

                for stale_key, stamp in list(state.level_cooldowns.items()):
                    if stamp < cutoff:
                        state.level_cooldowns.pop(stale_key, None)

        try:
            change = await asyncio.to_thread(
                db.record_level_activity,
                guild.id,
                message.author.id,
                award,
            )
        except Exception:
            logger.warning(
                "Could not record level activity for guild %s", guild.id
            )
            return

        if change.leveled_up:
            try:
                await self._handle_level_up(
                    guild,
                    message.author.id,
                    change,
                    settings,
                    channel,
                )
            except Exception:
                logger.exception(
                    "Level-up handling failed for guild %s", guild.id
                )

    async def _handle_level_up(
        self,
        guild,
        user_id,
        change,
        settings,
        fallback_channel,
    ):
        previous_level = change.previous_level
        new_level = change.after.level
        rewards = await asyncio.to_thread(db.list_level_rewards, guild.id)
        crossed = [
            (level, role_id)
            for level, role_id in rewards
            if previous_level < level <= new_level
        ]

        granted = []
        member = None
        get_member = getattr(guild, "get_member", None)

        if get_member is not None:
            member = get_member(user_id)

        if member is None:
            fetch_member = getattr(guild, "fetch_member", None)

            if fetch_member is not None:
                try:
                    member = await fetch_member(user_id)
                except (discord.NotFound, discord.HTTPException):
                    member = None

        if member is not None and crossed:
            for level, role_id in crossed:
                get_role = getattr(guild, "get_role", None)
                role = get_role(role_id) if get_role is not None else None

                if role is None:
                    logger.info(
                        "Level reward role %s is missing in guild %s",
                        role_id,
                        guild.id,
                    )
                    continue

                if role.is_default() or role.managed:
                    continue

                assignable, reason = _can_assign_role(guild, role)

                if not assignable:
                    logger.info(
                        "Skipping level reward %s in guild %s: %s",
                        role_id,
                        guild.id,
                        reason,
                    )
                    continue

                try:
                    await member.add_roles(
                        role, reason=f"Level {level} reward"
                    )
                    granted.append(role)
                except (discord.Forbidden, discord.HTTPException):
                    logger.warning(
                        "Could not grant level reward %s in guild %s",
                        role_id,
                        guild.id,
                    )

        if not settings.announce_enabled:
            return

        channel = None

        if settings.announce_channel_id is not None:
            get_channel = getattr(guild, "get_channel", None)

            if get_channel is not None:
                channel = get_channel(settings.announce_channel_id)

            if channel is None:
                channel = self.bot.get_channel(
                    settings.announce_channel_id
                )

        if channel is None:
            channel = fallback_channel

        if channel is None:
            return

        description = (
            f"🎉 <@{user_id}> reached **level {new_level}**!"
        )

        if granted:
            description += "\nRole reward: " + ", ".join(
                f"**{_role_name(role)}**" for role in granted
            )

        embed = discord.Embed(
            title="Level up!",
            description=description,
            color=discord.Color.gold(),
        )

        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            logger.warning(
                "Could not announce level-up in guild %s", guild.id
            )

    # --- MEMBER COMMANDS ---
    @levels_group.command(
        name="rank",
        description="Show XP, level, and leaderboard rank.",
    )
    @modules_runtime.require_module("community.levels")
    @app_commands.describe(member="Member to look up (default: you).")
    async def rank(self, interaction, member: discord.Member = None):
        target = member or interaction.user
        guild_id = interaction.guild.id
        profile = await asyncio.to_thread(
            db.get_level_profile, guild_id, target.id
        )
        position = await asyncio.to_thread(
            db.get_level_rank, guild_id, target.id
        )

        if profile is None or profile.xp <= 0:
            await _reply(
                interaction,
                f"📊 {target.mention} has not earned XP yet. "
                "Send a message to get started!",
            )
            return

        level, into, needed, percent = leveling.level_progress(profile.xp)
        embed = discord.Embed(
            title=f"📊 {target.display_name}'s rank",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Level", value=str(level), inline=True)
        embed.add_field(
            name="Rank",
            value=f"#{position}" if position is not None else "Unranked",
            inline=True,
        )
        embed.add_field(
            name="Total XP", value=f"{profile.xp:,}", inline=True
        )
        embed.add_field(
            name="Progress",
            value=(
                f"`{leveling.progress_bar(percent)}` {percent:.0f}%\n"
                f"{into:,} / {needed:,} XP to level {level + 1}"
            ),
            inline=False,
        )
        embed.add_field(
            name="Messages", value=f"{profile.messages:,}", inline=True
        )
        await _reply(interaction, embed=embed)

    @levels_group.command(
        name="leaderboard",
        description="Show the server's top XP members.",
    )
    @modules_runtime.require_module("community.levels")
    async def leaderboard(self, interaction):
        guild = interaction.guild
        rows = await asyncio.to_thread(
            db.get_level_leaderboard,
            guild.id,
            config.LEVEL_LEADERBOARD_SIZE,
        )
        lines = []
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}

        for index, (user_id, xp, level, _messages) in enumerate(
            rows, start=1
        ):
            get_member = getattr(guild, "get_member", None)
            member = get_member(user_id) if get_member is not None else None
            name = getattr(member, "display_name", None) or "Unknown user"
            prefix = medals.get(index, f"`{index}.`")
            lines.append(
                f"{prefix} **{name}** — level {level} · {xp:,} XP"
            )

        embed = discord.Embed(
            title=f"🏆 XP leaderboard — {guild.name}"[:256],
            description="\n".join(lines) or "No XP earned yet.",
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed)

    # --- ADMIN COMMANDS: ANNOUNCEMENTS ---
    @announce_group.command(
        name="channel",
        description="Set the channel for level-up announcements.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    @app_commands.describe(
        channel="Text channel (default: this channel)."
    )
    async def announce_channel(
        self, interaction, channel: discord.TextChannel = None
    ):
        channel = channel or interaction.channel

        if channel is None or not hasattr(channel, "send"):
            await _reply(
                interaction, "❌ Pick a text channel for announcements."
            )
            return

        await asyncio.to_thread(
            db.set_level_announce_channel,
            interaction.guild.id,
            channel.id,
        )
        await _reply(
            interaction,
            f"✅ Level-up announcements will post in {channel.mention}.",
        )

    @announce_group.command(
        name="toggle",
        description="Enable or disable level-up announcements.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    @app_commands.describe(enabled="True to announce level-ups.")
    async def announce_toggle(self, interaction, enabled: bool):
        await asyncio.to_thread(
            db.set_level_announce_enabled,
            interaction.guild.id,
            enabled,
        )
        await _reply(
            interaction,
            "✅ Level-up announcements are "
            f"{'on' if enabled else 'off'}.",
        )

    # --- ADMIN COMMANDS: ROLE REWARDS ---
    @rewards_group.command(
        name="add",
        description="Grant a role when members reach a level.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    @app_commands.describe(
        level="Level that grants the role.",
        role="Role to grant.",
    )
    async def rewards_add(
        self,
        interaction,
        level: app_commands.Range[int, 1, 1000],
        role: discord.Role,
    ):
        guild = interaction.guild
        guild_id = guild.id

        if role.is_default():
            await _reply(
                interaction,
                "❌ `@everyone` cannot be used as a level reward.",
            )
            return

        if role.managed:
            await _reply(
                interaction,
                "❌ Integration or bot-managed roles cannot be used as "
                "level rewards.",
            )
            return

        assignable, reason = _can_assign_role(guild, role)

        if not assignable:
            await _reply(
                interaction,
                f"❌ I cannot assign {role.mention}: {reason}.",
            )
            return

        existing = await asyncio.to_thread(
            db.list_level_rewards, guild_id
        )

        if (level, role.id) in existing:
            await _reply(
                interaction,
                f"ℹ️ Level {level} already grants {role.mention}.",
            )
            return

        entitlement = get_entitlement(guild_id)
        cap = config.level_reward_cap(entitlement.tier)
        count = await asyncio.to_thread(db.count_level_rewards, guild_id)

        if cap is not None and count >= cap:
            await _reply(
                interaction,
                usage_caps.append_cta(
                    f"❌ Free servers can configure up to **{cap}** level "
                    "role rewards. Remove one or upgrade for unlimited "
                    "rewards."
                ),
            )
            return

        added = await asyncio.to_thread(
            db.add_level_reward, guild_id, level, role.id
        )

        if not added:
            await _reply(
                interaction,
                f"ℹ️ Level {level} already grants {role.mention}.",
            )
            return

        await _reply(
            interaction,
            f"✅ Level {level} now grants {role.mention}.",
        )

    @rewards_group.command(
        name="remove",
        description="Remove a level role reward.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    @app_commands.describe(
        level="Level to clear.",
        role="Specific role (default: every role at that level).",
    )
    async def rewards_remove(
        self,
        interaction,
        level: app_commands.Range[int, 1, 1000],
        role: discord.Role = None,
    ):
        removed = await asyncio.to_thread(
            db.remove_level_reward,
            interaction.guild.id,
            level,
            role.id if role is not None else None,
        )

        if not removed:
            await _reply(
                interaction, f"ℹ️ No rewards are configured for level {level}."
            )
            return

        await _reply(
            interaction,
            f"✅ Removed {removed} reward(s) for level {level}.",
        )

    @rewards_group.command(
        name="list",
        description="List configured level role rewards.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    async def rewards_list(self, interaction):
        rewards = await asyncio.to_thread(
            db.list_level_rewards, interaction.guild.id
        )

        if not rewards:
            await _reply(
                interaction,
                "No role rewards yet. Add one with "
                "`/levels rewards add`.",
            )
            return

        embed = discord.Embed(
            title="Level role rewards",
            color=discord.Color.blurple(),
        )

        for level, role_id in rewards:
            get_role = getattr(interaction.guild, "get_role", None)
            role = get_role(role_id) if get_role is not None else None
            value = role.mention if role is not None else "⚠️ role deleted"
            embed.add_field(
                name=f"Level {level}", value=value, inline=True
            )

        await _reply(interaction, embed=embed)

    # --- ADMIN COMMANDS: IGNORED CHANNELS ---
    @ignored_group.command(
        name="add",
        description="Stop awarding XP in a channel.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    async def ignored_add(
        self, interaction, channel: discord.TextChannel
    ):
        added = await asyncio.to_thread(
            db.add_level_ignored_channel,
            interaction.guild.id,
            channel.id,
        )

        if not added:
            await _reply(
                interaction,
                f"ℹ️ {channel.mention} is already ignored.",
            )
            return

        await _reply(
            interaction,
            f"✅ Messages in {channel.mention} no longer earn XP.",
        )

    @ignored_group.command(
        name="remove",
        description="Resume awarding XP in a channel.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    async def ignored_remove(
        self, interaction, channel: discord.TextChannel
    ):
        removed = await asyncio.to_thread(
            db.remove_level_ignored_channel,
            interaction.guild.id,
            channel.id,
        )

        if not removed:
            await _reply(
                interaction,
                f"ℹ️ {channel.mention} is not ignored.",
            )
            return

        await _reply(
            interaction,
            f"✅ Messages in {channel.mention} earn XP again.",
        )

    @ignored_group.command(
        name="list",
        description="List channels that earn no XP.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    async def ignored_list(self, interaction):
        settings = await asyncio.to_thread(
            db.get_level_settings, interaction.guild.id
        )

        if not settings.ignored_channel_ids:
            await _reply(
                interaction, "No ignored channels — all channels earn XP."
            )
            return

        mentions = "\n".join(
            f"<#{channel_id}>"
            for channel_id in settings.ignored_channel_ids
        )
        await _reply(
            interaction,
            f"**Ignored XP channels**\n{mentions}",
        )

    # --- ADMIN COMMANDS: XP ---
    @xp_group.command(
        name="set",
        description="Set a member's total XP.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    @app_commands.describe(
        member="Member whose XP to set.",
        xp="New total XP.",
    )
    async def xp_set(self, interaction, member: discord.Member, xp: int):
        guild_id = interaction.guild.id
        settings = await asyncio.to_thread(db.get_level_settings, guild_id)
        change = await asyncio.to_thread(
            db.set_level_xp, guild_id, member.id, xp
        )

        if change.leveled_up:
            try:
                await self._handle_level_up(
                    interaction.guild,
                    member.id,
                    change,
                    settings,
                    interaction.channel,
                )
            except Exception:
                logger.exception(
                    "Level-up handling failed for guild %s", guild_id
                )

        before_xp = change.before.xp if change.before is not None else 0
        await _reply(
            interaction,
            f"✅ {member.mention}: {before_xp:,} → "
            f"{change.after.xp:,} XP "
            f"(level {change.previous_level} → {change.after.level}).",
        )

    @xp_group.command(
        name="reset",
        description="Reset a member's XP and level to zero.",
    )
    @modules_runtime.require_module("community.levels")
    @admin_only
    async def xp_reset(self, interaction, member: discord.Member):
        change = await asyncio.to_thread(
            db.reset_level_profile,
            interaction.guild.id,
            member.id,
        )
        await _reply(
            interaction,
            f"✅ {member.mention} was reset to 0 XP "
            f"(was level {change.previous_level}).",
        )


async def setup(bot):
    await bot.add_cog(LevelsCog(bot))
