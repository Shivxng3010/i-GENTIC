"""Community moderation: warnings, timed mutes, purge, and lightweight automod."""

import asyncio
import datetime
import functools
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

import config
import db
import modules_runtime
import state
import usage_caps

logger = logging.getLogger("i_GENTIC.moderation")

_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg/|"
    r"(?:discord(?:app)?\.com)/invite/)",
    re.IGNORECASE,
)
_LINK_RE = re.compile(
    r"(?:https?://|www\.)\S+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?",
    re.IGNORECASE,
)
_PERMISSION_LABELS = {
    "moderate_members": "Moderate Members",
    "manage_messages": "Manage Messages",
    "manage_guild": "Manage Server",
    "kick_members": "Kick Members",
}
_STAFF_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "moderate_members",
    "manage_messages",
)


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


def _is_staff(user):
    return any(_has_permission(user, name) for name in _STAFF_PERMISSIONS)


async def _reply(interaction, text=None, *, embed=None):
    if interaction.response.is_done():
        return await interaction.followup.send(
            text, embed=embed, ephemeral=True
        )

    return await interaction.response.send_message(
        text, embed=embed, ephemeral=True
    )


async def _safe_dm(member, content, guild_id):
    """Best-effort user notification; closed DMs never block moderation."""
    try:
        await member.send(content)
    except (discord.Forbidden, discord.HTTPException) as error:
        logger.debug(
            "Moderation DM failed for guild %s: %s",
            guild_id,
            type(error).__name__,
        )


async def _notify_user(member, content, guild_id):
    """Named honeypot notification hook; DMs are always best-effort."""
    await _safe_dm(member, content, guild_id)


def permission_required(permission):
    """Enforce a leaf's permission without hiding the public /mod group."""

    def decorator(callback):
        @functools.wraps(callback)
        async def wrapper(self, interaction, *args, **kwargs):
            if not _has_permission(interaction.user, permission):
                label = _PERMISSION_LABELS[permission]
                await _reply(
                    interaction,
                    f"❌ You need **{label}** to use this command.",
                )
                return None

            return await callback(self, interaction, *args, **kwargs)

        return wrapper

    return decorator


def _role_position(member):
    return getattr(getattr(member, "top_role", None), "position", 0)


def _bot_action_problem(guild, target, permission):
    me = getattr(guild, "me", None)

    if me is None:
        return "my server member is not cached"

    if not _has_permission(me, permission):
        return f"I lack **{_PERMISSION_LABELS[permission]}**"

    if _role_position(target) >= _role_position(me):
        return "the target's highest role is at or above mine"

    return None


def _target_problem(interaction, target, api_permission=None):
    guild = interaction.guild
    actor = interaction.user

    if target.id == actor.id:
        return "You cannot moderate yourself."

    if target.id == getattr(guild, "owner_id", None):
        return "The server owner cannot be moderated."

    me = getattr(guild, "me", None)

    if getattr(target, "bot", False) or target.id == getattr(me, "id", None):
        return "Bots cannot be moderated."

    # Only the guild owner bypasses actor-versus-target role hierarchy.
    if actor.id != getattr(guild, "owner_id", None) and (
        _role_position(actor) <= _role_position(target)
    ):
        return "You cannot moderate a member with an equal or higher role."

    if api_permission is not None:
        problem = _bot_action_problem(guild, target, api_permission)

        if problem is not None:
            return f"❌ I cannot perform that action: {problem}."

    return None


def _reason_text(reason):
    text = str(reason or "No reason provided").strip() or "No reason provided"
    return text[: config.MOD_WARN_REASON_MAX_CHARS]


def _is_timed_out(member):
    checker = getattr(member, "is_timed_out", None)

    if callable(checker):
        return bool(checker())

    until = getattr(member, "communication_disabled_until", None)

    if until is None:
        return False

    now = datetime.datetime.now(datetime.timezone.utc)

    if until.tzinfo is None:
        now = now.replace(tzinfo=None)

    return until > now


def _channel_permission_problem(channel, me, *permissions):
    checker = getattr(channel, "permissions_for", None)

    if not callable(checker):
        return None

    granted = checker(me)

    for permission in permissions:
        if not getattr(granted, permission, False):
            return permission

    return None


class ModerationCog(commands.Cog):
    """Moderation commands and per-guild message guards."""

    # Class-level group so CogMeta binds every leaf to this cog instance.
    mod_group = app_commands.Group(
        name="mod",
        description="Warnings, timeouts, purge, automod, and mod logs.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    async def _send_mod_log(
        self,
        guild,
        action,
        *,
        target=None,
        moderator=None,
        reason=None,
        details=None,
    ):
        settings = await asyncio.to_thread(db.get_mod_settings, guild.id)
        channel_id = settings.mod_log_channel_id

        if channel_id is None:
            return False

        channel = guild.get_channel(channel_id)

        if channel is None:
            getter = getattr(self.bot, "get_channel", None)
            channel = getter(channel_id) if callable(getter) else None

        if channel is None or not hasattr(channel, "send"):
            return False

        problem = _channel_permission_problem(
            channel, guild.me, "send_messages", "embed_links"
        )

        if problem is not None:
            return False

        embed = discord.Embed(
            title=f"🛡️ {action}"[:256],
            color=discord.Color.orange(),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )

        if target is not None:
            embed.add_field(
                name="Target",
                value=f"{target.mention} (`{target.id}`)",
                inline=False,
            )

        if moderator is not None:
            embed.add_field(
                name="Moderator",
                value=f"{moderator.mention} (`{moderator.id}`)",
                inline=False,
            )

        if details:
            embed.add_field(name="Details", value=str(details)[:1024])

        if reason:
            embed.add_field(name="Reason", value=str(reason)[:1024])

        try:
            await channel.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not write moderation log for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            return False

        return True

    async def _maybe_auto_timeout(self, guild, member, settings, count):
        threshold = settings.auto_timeout_threshold
        entitlement = await asyncio.to_thread(db.get_entitlement, guild.id)

        if (
            not entitlement.is_pro
            or threshold is None
            or count < threshold
            or _is_timed_out(member)
        ):
            return None

        problem = _bot_action_problem(guild, member, "moderate_members")

        if problem is not None:
            return f"Automatic timeout skipped: {problem}."

        reason = f"Automod: reached {count} warnings (threshold {threshold})"

        try:
            await member.timeout(
                datetime.timedelta(minutes=config.MOD_AUTO_TIMEOUT_MINUTES),
                reason=reason,
            )
        except discord.Forbidden:
            return "Automatic timeout was rejected by Discord."
        except discord.HTTPException as error:
            logger.warning(
                "Automatic timeout failed for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            return "Automatic timeout failed because of a Discord error."

        await self._send_mod_log(
            guild,
            "Automatic timeout",
            target=member,
            moderator=guild.me,
            reason=reason,
            details=(
                f"Duration: {config.MOD_AUTO_TIMEOUT_MINUTES} minutes\n"
                f"Warnings: {count} / {threshold}"
            ),
        )
        return (
            f"Automatic timeout applied for "
            f"{config.MOD_AUTO_TIMEOUT_MINUTES} minutes."
        )

    async def _notify_automod_warning(
        self, message, reason, warning_count, threshold, outcome
    ):
        """Notify the offender without letting delivery failures stop logging."""
        author = message.author
        count_text = str(warning_count)

        if threshold is not None:
            count_text += f"/{threshold}"

        timeout_note = (
            outcome
            if outcome and outcome.startswith("Automatic timeout applied")
            else None
        )
        dm_lines = [
            f"🛡️ Automod removed your message in **{message.guild.name}**.",
            f"Rule violated: {reason}",
            f"Current warnings: {count_text}",
        ]

        if timeout_note:
            dm_lines.append(timeout_note)

        await _safe_dm(author, "\n".join(dm_lines), message.guild.id)

        notice = (
            f"{author.mention} Automod removed your message: {reason}. "
            f"Warnings: {count_text}."
        )

        if timeout_note:
            notice += f" {timeout_note}"

        try:
            await message.channel.send(
                notice,
                delete_after=6,
                allowed_mentions=discord.AllowedMentions(
                    users=[author], everyone=False, roles=False
                ),
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.debug(
                "Automod channel notice failed for guild %s: %s",
                message.guild.id,
                type(error).__name__,
            )

    @mod_group.command(name="warn", description="Warn a server member.")
    @modules_runtime.require_module("community.moderation")
    @permission_required("moderate_members")
    @app_commands.describe(member="Member to warn.", reason="Warning reason.")
    async def warn(self, interaction, member: discord.Member, reason: str):
        problem = _target_problem(interaction, member)

        if problem is not None:
            await _reply(interaction, problem)
            return

        reason = str(reason).strip()

        if not reason:
            await _reply(interaction, "❌ Provide a warning reason.")
            return

        if len(reason) > config.MOD_WARN_REASON_MAX_CHARS:
            await _reply(
                interaction,
                "❌ Reasons are limited to "
                f"{config.MOD_WARN_REASON_MAX_CHARS} characters.",
            )
            return

        count = await asyncio.to_thread(
            db.add_mod_warning,
            interaction.guild.id,
            member.id,
            interaction.user.id,
            reason,
        )
        await _reply(
            interaction,
            f"✅ Warned {member.mention}. They now have **{count}** "
            "warning(s).",
        )
        await self._send_mod_log(
            interaction.guild,
            "Member warned",
            target=member,
            moderator=interaction.user,
            reason=reason,
            details=f"Total warnings: {count}",
        )
        settings = await asyncio.to_thread(
            db.get_mod_settings, interaction.guild.id
        )
        outcome = await self._maybe_auto_timeout(
            interaction.guild, member, settings, count
        )

        if outcome:
            await interaction.followup.send(outcome, ephemeral=True)

    @mod_group.command(
        name="warnings", description="Show a member's recent warnings."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("moderate_members")
    @app_commands.describe(member="Member whose warnings to show.")
    async def warnings(self, interaction, member: discord.Member):
        guild_id = interaction.guild.id
        rows = await asyncio.to_thread(
            db.list_mod_warnings, guild_id, member.id
        )
        total = await asyncio.to_thread(
            db.count_mod_warnings, guild_id, member.id
        )

        if not rows:
            await _reply(interaction, f"ℹ️ {member.mention} has no warnings.")
            return

        lines = []

        for warning in rows:
            reason = warning.reason.replace("\n", " ")[:180]
            lines.append(
                f"**#{warning.id}** • <@{warning.moderator_id}> • "
                f"{warning.created_at[:10]}\n{reason}"
            )

        embed = discord.Embed(
            title=f"Warnings for {member.display_name}"[:256],
            description="\n\n".join(lines)[:4096],
            color=discord.Color.orange(),
        )
        embed.set_footer(text=f"{total} total warning(s)")
        await _reply(interaction, embed=embed)

    @mod_group.command(
        name="clearwarns", description="Clear every warning for a member."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("moderate_members")
    @app_commands.describe(member="Member whose warnings to clear.")
    async def clearwarns(self, interaction, member: discord.Member):
        problem = _target_problem(interaction, member)

        if problem is not None:
            await _reply(interaction, problem)
            return

        removed = await asyncio.to_thread(
            db.clear_mod_warnings, interaction.guild.id, member.id
        )
        await _reply(
            interaction,
            f"✅ Cleared **{removed}** warning(s) for {member.mention}. "
            "The auto-timeout count now starts from zero.",
        )
        await _safe_dm(
            member,
            f"🛡️ Your warnings were cleared in "
            f"**{interaction.guild.name}**.\nWarnings removed: {removed}.",
            interaction.guild.id,
        )
        await self._send_mod_log(
            interaction.guild,
            "Warnings cleared",
            target=member,
            moderator=interaction.user,
            details=f"Warnings removed: {removed}",
        )

    @mod_group.command(
        name="timeout", description="Temporarily time out a server member."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("moderate_members")
    @app_commands.describe(
        member="Member to time out.",
        minutes="Duration in minutes (maximum 28 days).",
        reason="Reason shown in the mod log.",
    )
    async def timeout(
        self,
        interaction,
        member: discord.Member,
        minutes: app_commands.Range[int, 1, 28 * 24 * 60],
        reason: str = None,
    ):
        problem = _target_problem(
            interaction, member, api_permission="moderate_members"
        )

        if problem is not None:
            await _reply(interaction, problem)
            return

        reason = _reason_text(reason)
        audit_reason = (
            f"{interaction.user.display_name} ({interaction.user.id}): {reason}"
        )[:512]

        try:
            await member.timeout(
                datetime.timedelta(minutes=minutes), reason=audit_reason
            )
        except discord.Forbidden:
            if getattr(
                getattr(member, "guild_permissions", None),
                "administrator",
                False,
            ):
                text = (
                    "❌ Discord rejected this timeout because the target is "
                    "an **Administrator**. Remove that permission first."
                )
            else:
                text = (
                    "❌ Discord rejected this timeout. Check my role "
                    "position and Moderate Members permission."
                )

            await _reply(interaction, text)
            return
        except discord.HTTPException as error:
            logger.warning(
                "Timeout failed for guild %s: %s",
                interaction.guild.id,
                type(error).__name__,
            )
            await _reply(
                interaction, "❌ Discord could not apply that timeout."
            )
            return

        await _reply(
            interaction,
            f"✅ Timed out {member.mention} for **{minutes}** minute(s).",
        )
        await _safe_dm(
            member,
            f"🛡️ You were timed out in **{interaction.guild.name}** for "
            f"**{minutes}** minute(s).\nReason: {reason}",
            interaction.guild.id,
        )
        await self._send_mod_log(
            interaction.guild,
            "Member timed out",
            target=member,
            moderator=interaction.user,
            reason=reason,
            details=f"Duration: {minutes} minutes",
        )

    @mod_group.command(
        name="untimeout", description="Remove a member's timeout."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("moderate_members")
    @app_commands.describe(
        member="Member whose timeout to remove.",
        reason="Reason shown in the mod log.",
    )
    async def untimeout(
        self,
        interaction,
        member: discord.Member,
        reason: str = None,
    ):
        problem = _target_problem(
            interaction, member, api_permission="moderate_members"
        )

        if problem is not None:
            await _reply(interaction, problem)
            return

        has_reason = bool(str(reason or "").strip())
        reason = _reason_text(reason)
        audit_reason = (
            f"{interaction.user.display_name} ({interaction.user.id}): {reason}"
        )[:512]

        try:
            await member.timeout(None, reason=audit_reason)
        except discord.Forbidden:
            await _reply(
                interaction,
                "❌ Discord rejected this action. Check my role position "
                "and Moderate Members permission.",
            )
            return
        except discord.HTTPException as error:
            logger.warning(
                "Untimeout failed for guild %s: %s",
                interaction.guild.id,
                type(error).__name__,
            )
            await _reply(
                interaction, "❌ Discord could not remove that timeout."
            )
            return

        await _reply(interaction, f"✅ Removed the timeout for {member.mention}.")
        dm_text = (
            f"🛡️ Your timeout was removed in **{interaction.guild.name}**."
        )

        if has_reason:
            dm_text += f"\nReason: {reason}"

        await _safe_dm(member, dm_text, interaction.guild.id)
        await self._send_mod_log(
            interaction.guild,
            "Member timeout removed",
            target=member,
            moderator=interaction.user,
            reason=reason,
        )

    @mod_group.command(
        name="purge", description="Delete recent messages in this channel."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("manage_messages")
    @app_commands.describe(
        amount="Number of recent messages to inspect (1-100).",
        member="Optional: delete only this member's messages.",
    )
    async def purge(
        self,
        interaction,
        amount: app_commands.Range[int, 1, 100],
        member: discord.Member = None,
    ):
        channel = interaction.channel
        problem = _channel_permission_problem(
            channel,
            interaction.guild.me,
            "manage_messages",
            "read_message_history",
        )

        if problem is not None:
            label = problem.replace("_", " ").title()
            await _reply(
                interaction,
                f"❌ I need **{label}** in this channel to purge messages.",
            )
            return

        # Bulk deletion can outlive Discord's three-second interaction window.
        await interaction.response.defer(ephemeral=True)

        def matches(message):
            return member is None or message.author.id == member.id

        try:
            deleted = await channel.purge(
                limit=amount, check=matches, bulk=True
            )
        except discord.Forbidden:
            await _reply(
                interaction,
                "❌ Discord rejected the purge. Check my channel permissions.",
            )
            return
        except discord.HTTPException as error:
            logger.warning(
                "Purge failed for guild %s: %s",
                interaction.guild.id,
                type(error).__name__,
            )
            await _reply(interaction, "❌ Discord could not purge messages.")
            return

        count = len(deleted)
        filter_text = (
            " matching the member filter" if member is not None else ""
        )
        await _reply(
            interaction,
            f"✅ Deleted **{count}** message(s){filter_text}.",
        )
        await self._send_mod_log(
            interaction.guild,
            "Messages purged",
            target=member,
            moderator=interaction.user,
            details=(
                f"Channel: {channel.mention}\nDeleted: {count}\n"
                f"Inspected up to: {amount}"
            ),
        )

    @mod_group.command(
        name="logchannel", description="Set the moderation log channel."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("manage_guild")
    @app_commands.describe(
        channel="Text channel (default: this channel).",
        clear="Clear the moderation log channel without selecting one.",
    )
    async def logchannel(
        self,
        interaction,
        channel: discord.TextChannel = None,
        clear: bool = False,
    ):
        if clear:
            settings = await asyncio.to_thread(
                db.get_mod_settings, interaction.guild.id
            )
            settings.mod_log_channel_id = None
            await asyncio.to_thread(db.save_mod_settings, settings)
            await _reply(
                interaction,
                "✅ Moderation logging is cleared. No mod-log messages "
                "will be sent.",
            )
            return

        channel = channel or interaction.channel
        channel_type = getattr(channel, "type", discord.ChannelType.text)

        if channel_type not in (
            discord.ChannelType.text,
            discord.ChannelType.news,
        ):
            await _reply(
                interaction, "❌ Choose a standard server text channel."
            )
            return

        problem = _channel_permission_problem(
            channel,
            interaction.guild.me,
            "send_messages",
            "embed_links",
        )

        if problem is not None:
            label = problem.replace("_", " ").title()
            await _reply(
                interaction,
                f"❌ I need **{label}** in {channel.mention} to post mod logs.",
            )
            return

        settings = await asyncio.to_thread(
            db.get_mod_settings, interaction.guild.id
        )
        settings.mod_log_channel_id = channel.id
        await asyncio.to_thread(db.save_mod_settings, settings)
        await _reply(
            interaction, f"✅ Moderation logs will post in {channel.mention}."
        )
        await self._send_mod_log(
            interaction.guild,
            "Mod log channel configured",
            moderator=interaction.user,
            details=f"Channel: {channel.mention}",
        )

    @mod_group.command(
        name="honeypot",
        description="Set or clear the anti-spam honeypot trap channel.",
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("manage_guild")
    @app_commands.describe(
        channel="Trap channel: non-staff messages there trigger a kick.",
        remove="Clear the configured honeypot channel.",
    )
    async def honeypot(
        self,
        interaction,
        channel: discord.TextChannel = None,
        remove: bool = False,
    ):
        if channel is not None and remove:
            await _reply(
                interaction,
                "❌ Provide only one of `channel` or `remove`, not both.",
            )
            return

        if remove:
            settings = await asyncio.to_thread(
                db.get_mod_settings, interaction.guild.id
            )
            settings.honeypot_channel_id = None
            await asyncio.to_thread(db.save_mod_settings, settings)
            await _reply(
                interaction,
                "✅ Honeypot channel removed. The trap is now disabled.",
            )
            await self._send_mod_log(
                interaction.guild,
                "Honeypot channel removed",
                moderator=interaction.user,
            )
            return

        settings = await asyncio.to_thread(
            db.get_mod_settings, interaction.guild.id
        )

        if channel is None:
            current = settings.honeypot_channel_id

            if current is None:
                await _reply(
                    interaction,
                    "ℹ️ No honeypot channel is configured. Set one with "
                    "`/mod honeypot channel:<channel>`.",
                )
            else:
                await _reply(
                    interaction,
                    f"🍯 Honeypot channel: <#{current}> (`{current}`).\n"
                    "Non-staff messages there are deleted and the author "
                    "is kicked.",
                )
            return

        problem = _channel_permission_problem(
            channel,
            interaction.guild.me,
            "view_channel",
            "manage_messages",
            "kick_members",
        )

        if problem is not None:
            label = problem.replace("_", " ").title()
            await _reply(
                interaction,
                f"❌ I need **{label}** in {channel.mention} to use it "
                "as the honeypot.",
            )
            return

        settings.honeypot_channel_id = channel.id
        await asyncio.to_thread(db.save_mod_settings, settings)
        await _reply(
            interaction,
            f"🍯 Honeypot set to {channel.mention}. Keep the channel "
            "read-only or clearly labeled as a trap; non-staff messages "
            "there are deleted and the author is kicked.",
        )
        await self._send_mod_log(
            interaction.guild,
            "Honeypot channel configured",
            moderator=interaction.user,
            details=f"Channel: {channel.mention}",
        )

    @mod_group.command(
        name="automod", description="View or update message guard settings."
    )
    @modules_runtime.require_module("community.moderation")
    @permission_required("manage_guild")
    @app_commands.describe(
        invites="Delete Discord invite links (Free).",
        links="Delete external links (Pro).",
        spam="Enable the 6-messages-in-10-seconds guard (Pro).",
        threshold="Auto-timeout warning count: 1-20, or 0 to disable (Pro).",
    )
    async def automod(
        self,
        interaction,
        invites: bool = None,
        links: bool = None,
        spam: bool = None,
        threshold: app_commands.Range[int, 0, 20] = None,
    ):
        guild_id = interaction.guild.id
        settings = await asyncio.to_thread(db.get_mod_settings, guild_id)
        entitlement = await asyncio.to_thread(db.get_entitlement, guild_id)
        no_changes = all(
            value is None for value in (invites, links, spam, threshold)
        )

        def status_text():
            threshold_text = (
                str(settings.auto_timeout_threshold)
                if settings.auto_timeout_threshold is not None
                else "off"
            )
            return (
                f"Discord invites: **{'on' if settings.invite_guard_enabled else 'off'}**\n"
                f"External links (Pro): **{'on' if settings.link_guard_enabled else 'off'}**\n"
                f"Spam guard (Pro): **{'on' if settings.spam_guard_enabled else 'off'}**\n"
                f"Auto-timeout threshold (Pro): **{threshold_text}**\n"
                f"Automatic timeout: **{config.MOD_AUTO_TIMEOUT_MINUTES} minutes**"
            )

        if no_changes:
            await _reply(
                interaction,
                embed=discord.Embed(
                    title="Automod settings",
                    description=status_text(),
                    color=discord.Color.blurple(),
                ).set_footer(text=f"Server plan: {entitlement.tier}"),
            )
            return

        if threshold is not None and not 0 <= threshold <= 20:
            await _reply(
                interaction,
                "❌ Threshold must be **0** (disabled) or **1-20**.",
            )
            return

        enabling_pro = (
            links is True
            or spam is True
            or (threshold is not None and threshold > 0)
        )

        if enabling_pro and not entitlement.is_pro:
            await _reply(
                interaction,
                usage_caps.append_cta(
                    "❌ External link/spam guards and automatic warning "
                    "timeouts require the **Pro** plan. Discord invite "
                    "blocking is available on Free."
                ),
            )
            return

        if invites is not None:
            settings.invite_guard_enabled = invites

        if links is not None:
            settings.link_guard_enabled = links

        if spam is not None:
            settings.spam_guard_enabled = spam

        if threshold is not None:
            settings.auto_timeout_threshold = threshold or None

        await asyncio.to_thread(db.save_mod_settings, settings)
        await _reply(
            interaction,
            embed=discord.Embed(
                title="✅ Automod settings saved",
                description=status_text(),
                color=discord.Color.green(),
            ),
        )
        await self._send_mod_log(
            interaction.guild,
            "Automod settings updated",
            moderator=interaction.user,
            details=status_text(),
        )

    async def _handle_honeypot(self, message):
        """Delete, notify, kick, and audit one honeypot trigger."""
        guild = message.guild
        member = message.author
        channel = message.channel

        # Owner and moderation staff can inspect the trap without tripping it.
        if (
            member.id == getattr(guild, "owner_id", None)
            or _has_permission(member, "manage_messages")
            or _has_permission(member, "kick_members")
            or _has_permission(member, "administrator")
        ):
            return

        try:
            await message.delete()
        except discord.HTTPException as error:
            logger.warning(
                "Honeypot could not delete a message in guild %s: %s",
                guild.id,
                type(error).__name__,
            )

        reason = f"Triggered honeypot channel #{channel.name}"
        await _notify_user(
            member,
            f"🍯 You were kicked from **{guild.name}** for messaging in "
            f"the anti-spam honeypot channel {channel.mention}.",
            guild.id,
        )

        problem = _bot_action_problem(guild, member, "kick_members")
        kicked = False

        if problem is None:
            try:
                await member.kick(reason=reason)
                kicked = True
            except (discord.Forbidden, discord.HTTPException) as error:
                problem = f"Discord error: {type(error).__name__}"
                logger.warning(
                    "Honeypot kick failed in guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
        else:
            logger.warning(
                "Honeypot kick skipped in guild %s: %s", guild.id, problem
            )

        snippet = str(getattr(message, "content", "") or "")[:200]
        kick_text = "applied" if kicked else f"not applied ({problem})"
        await self._send_mod_log(
            guild,
            "Honeypot triggered",
            target=member,
            moderator=guild.me,
            reason=reason,
            details=(
                f"Channel: {channel.mention}\n"
                f"Message: {snippet or '(no text)'}\n"
                f"Kick: {kick_text}"
            ),
        )

    @commands.Cog.listener()
    async def on_message(self, message):
        guild = getattr(message, "guild", None)
        author = getattr(message, "author", None)

        if (
            guild is None
            or author is None
            or getattr(author, "bot", False)
            or getattr(message, "webhook_id", None)
            or not modules_runtime.is_module_enabled(
                guild.id, "community.moderation"
            )
        ):
            return

        channel = getattr(message, "channel", None)

        if channel is None:
            return

        settings = await asyncio.to_thread(db.get_mod_settings, guild.id)

        if (
            settings.honeypot_channel_id is not None
            and channel.id == settings.honeypot_channel_id
        ):
            await self._handle_honeypot(message)
            return

        if _is_staff(author):
            return

        if _channel_permission_problem(channel, guild.me, "manage_messages"):
            return

        entitlement = await asyncio.to_thread(db.get_entitlement, guild.id)
        content = str(getattr(message, "content", "") or "")
        rules = []

        if settings.invite_guard_enabled and _INVITE_RE.search(content):
            rules.append("Discord invite")

        if (
            entitlement.is_pro
            and settings.link_guard_enabled
            and _LINK_RE.search(content)
        ):
            rules.append("external link")

        if (
            entitlement.is_pro
            and settings.spam_guard_enabled
            and _record_spam_message(guild.id, author.id)
        ):
            rules.append("message spam")

        if not rules:
            return

        try:
            await message.delete()
        except discord.NotFound:
            return
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Automod could not delete a message in guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            return

        reason = "Automod: " + ", ".join(rules)
        warning_count = None

        if (
            entitlement.is_pro
            and settings.auto_timeout_threshold is not None
        ):
            warning_count = await asyncio.to_thread(
                db.add_mod_warning,
                guild.id,
                author.id,
                guild.me.id,
                reason,
            )

        outcome = None

        if warning_count is not None:
            outcome = await self._maybe_auto_timeout(
                guild, author, settings, warning_count
            )
            await self._notify_automod_warning(
                message,
                reason,
                warning_count,
                settings.auto_timeout_threshold,
                outcome,
            )

        details = (
            f"Channel: {channel.mention}\nRules: {', '.join(rules)}"
        )

        if warning_count is not None:
            details += f"\nWarnings: {warning_count}"

        if outcome:
            details += f"\n{outcome}"

        await self._send_mod_log(
            guild,
            "Automod message blocked",
            target=author,
            moderator=guild.me,
            reason=reason,
            details=details,
        )


def _record_spam_message(guild_id, user_id):
    """Track one message in a bounded, guild-scoped sliding window."""
    now = time.monotonic()
    window = config.MOD_SPAM_WINDOW_SECONDS
    key = (guild_id, user_id)
    timestamps = [
        stamp
        for stamp in state.mod_spam_messages.get(key, ())
        if now - stamp < window
    ]
    timestamps.append(now)
    state.mod_spam_messages[key] = timestamps

    # Prune only occasionally, avoiding an O(all-users) scan per message.
    if len(state.mod_spam_messages) > 5000:
        for stale_key, stamps in list(state.mod_spam_messages.items()):
            if not stamps or now - stamps[-1] >= window:
                state.mod_spam_messages.pop(stale_key, None)

    return len(timestamps) >= config.MOD_SPAM_MESSAGES


async def _disable_moderation(guild_id):
    for key in [key for key in state.mod_spam_messages if key[0] == guild_id]:
        state.mod_spam_messages.pop(key, None)


async def setup(bot):
    modules_runtime.register_disable_hook(
        "community.moderation", _disable_moderation
    )
    await bot.add_cog(ModerationCog(bot))
