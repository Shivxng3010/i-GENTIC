"""Community reaction roles cog: classic emoji reaction roles on messages."""

import asyncio
import functools
import logging
import re
import unicodedata
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.reaction_roles")

MODULE_ID = "community.reaction_roles"
ROLE_CHANGE_REASON = "Reaction role"
_MAX_EMBED_DESCRIPTION_LENGTH = 4000

_CUSTOM_EMOJI_RE = re.compile(r"^<(a)?:([A-Za-z0-9_]{2,32}):(\d{15,20})>$")
_UNICODE_EMOJI_RE = re.compile(
    r"^(?:[0-9#*]\u20E3|"
    r"[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
    r"\u00A9\u00AE\u3030\u303D\u3297\u3299]"
    r"[\U0001F3FB-\U0001F3FF\u200D\u20E3\U0001F000-\U0001FAFF"
    r"\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
    r"\u00A9\u00AE\u3030\u303D\u3297\u3299]*)$"
)
_MESSAGE_LINK_RE = re.compile(
    r"^https?://(?:www\.|ptb\.|canary\.)?discord(?:app)?\.com/"
    r"channels/(\d{15,20})/(\d{15,20})/(\d{15,20})/?$"
)
_MESSAGE_ID_RE = re.compile(r"^\d{15,20}$")


@dataclass(frozen=True)
class NormalizedEmoji:
    key: str
    emoji: str


@dataclass(frozen=True)
class MessageReference:
    guild_id: int = None
    channel_id: int = None
    message_id: int = None


def normalize_emoji(value):
    """Return a canonical key and seed representation for a Unicode or custom emoji."""
    if value is None:
        raise ValueError("emoji is required")

    if not isinstance(value, str):
        emoji_id = getattr(value, "id", None)
        if emoji_id is not None:
            try:
                parsed_id = int(emoji_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid custom emoji ID") from exc
            name = getattr(value, "name", None) or "emoji"
            prefix = "a" if getattr(value, "animated", False) else ""
            return NormalizedEmoji(
                key=f"custom:{parsed_id}",
                emoji=f"<{prefix}:{name}:{parsed_id}>",
            )
        name = getattr(value, "name", None)
        if name is None:
            raise ValueError("emoji must be a Unicode emoji or custom emoji")
        value = name

    text = str(value).strip()
    if not text:
        raise ValueError("emoji is required")

    custom_match = _CUSTOM_EMOJI_RE.match(text)
    if custom_match:
        animated, name, emoji_id = custom_match.groups()
        parsed_id = int(emoji_id)
        prefix = "a" if animated else ""
        return NormalizedEmoji(
            key=f"custom:{parsed_id}",
            emoji=f"<{prefix}:{name}:{parsed_id}>",
        )

    normalized = unicodedata.normalize("NFC", text.replace("\ufe0f", "")).strip()
    if not normalized or not _UNICODE_EMOJI_RE.match(normalized):
        raise ValueError("emoji must be a Unicode emoji or custom emoji like <:name:id>")
    return NormalizedEmoji(key=normalized, emoji=normalized)


def parse_message_reference(value):
    text = str(value or "").strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    if not text:
        raise ValueError("message ID or link is required")

    link_match = _MESSAGE_LINK_RE.match(text)
    if link_match:
        return MessageReference(
            guild_id=int(link_match.group(1)),
            channel_id=int(link_match.group(2)),
            message_id=int(link_match.group(3)),
        )

    if _MESSAGE_ID_RE.match(text):
        return MessageReference(message_id=int(text))

    raise ValueError("message must be a message ID or a Discord message link")


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


async def _reply(interaction, text=None, *, embed=None):
    kwargs = {
        "ephemeral": True,
        "allowed_mentions": discord.AllowedMentions.none(),
    }
    if embed is not None:
        kwargs["embed"] = embed

    if interaction.response.is_done():
        return await interaction.followup.send(text, **kwargs)
    return await interaction.response.send_message(text, **kwargs)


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


def _actor_can_manage_role(invoker, role):
    permissions = getattr(invoker, "guild_permissions", None)
    if getattr(permissions, "administrator", False):
        return True, ""

    top_role = getattr(invoker, "top_role", None)
    if top_role is None:
        return False, "I could not determine your highest role"
    if top_role.position <= role.position:
        return False, "You cannot configure a role at or above your highest role"
    return True, ""


def _can_assign_role(guild, role, me=None):
    if me is None:
        me = getattr(guild, "me", None)

    if me is None:
        return False, "the bot member is not cached"

    if role.is_default():
        return False, "`@everyone` cannot be used as a reaction role"

    if role.managed:
        return False, "integration or bot-managed roles cannot be used as reaction roles"

    permissions = getattr(me, "guild_permissions", None)
    if not getattr(permissions, "manage_roles", False):
        return False, "the bot lacks **Manage Roles**"

    top_role = getattr(me, "top_role", None)
    if top_role is None or top_role.position <= role.position:
        return False, "the role is above the bot's highest role"

    return True, ""


def _message_link(guild_id, channel_id, message_id):
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def _truncate_lines(lines, limit=_MAX_EMBED_DESCRIPTION_LENGTH):
    output = []
    used = 0
    marker = "... (truncated)"
    for line in lines:
        addition = len(line) + (1 if output else 0)
        if used + addition > limit:
            if not output:
                return line[:limit]
            suffix = "\n" + marker
            if used + len(suffix) > limit:
                keep = limit - len(suffix)
                if keep < 0:
                    return marker[:limit]
                return "\n".join(output)[:keep] + suffix
            output.append(marker)
            break
        output.append(line)
        used += addition
    return "\n".join(output)


class ReactionRolesCog(commands.Cog):
    """Classic emoji reaction roles with raw add/remove listeners."""

    reactionrole_group = app_commands.Group(
        name="reactionrole",
        description="Configure classic emoji reaction roles.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot
        self._guild_indexes = {}
        self._cache_generation = {}
        self._cache_lock = asyncio.Lock()

    async def cog_unload(self):
        self._guild_indexes.clear()
        self._cache_generation.clear()

    def invalidate_guild_cache(self, guild_id):
        self._cache_generation[guild_id] = (
            self._cache_generation.get(guild_id, 0) + 1
        )
        self._guild_indexes.pop(guild_id, None)

    async def _hydrate_guild_index(self, guild_id):
        while True:
            async with self._cache_lock:
                cached = self._guild_indexes.get(guild_id)
                if cached is not None:
                    return cached

                generation = self._cache_generation.get(guild_id, 0)
                try:
                    bindings = await asyncio.to_thread(
                        db.list_reaction_roles_for_guild, guild_id
                    )
                except Exception:
                    logger.exception(
                        "Failed to load reaction roles for guild %s", guild_id
                    )
                    return None

                if self._cache_generation.get(guild_id, 0) != generation:
                    continue

                index = {}
                for binding in bindings:
                    index.setdefault(binding.message_id, {})[
                        binding.emoji_key
                    ] = binding
                self._guild_indexes[guild_id] = index
                return index

    async def _lookup_binding(self, guild_id, message_id, emoji_key):
        index = self._guild_indexes.get(guild_id)
        if index is None:
            index = await self._hydrate_guild_index(guild_id)
        if index is None:
            return None
        return (index.get(int(message_id)) or {}).get(emoji_key)

    async def _module_enabled(self, guild_id):
        try:
            return await asyncio.to_thread(
                modules_runtime.is_module_enabled, guild_id, MODULE_ID
            )
        except Exception:
            logger.exception(
                "Reaction roles module check failed for guild %s", guild_id
            )
            return False

    def _get_guild(self, guild_id):
        getter = getattr(self.bot, "get_guild", None)
        if not callable(getter):
            return None
        try:
            return getter(guild_id)
        except Exception:
            return None

    async def _resolve_member(self, guild, payload):
        member = getattr(payload, "member", None)
        if member is not None:
            return member

        getter = getattr(guild, "get_member", None)
        if callable(getter):
            try:
                member = getter(payload.user_id)
            except Exception:
                member = None
            if member is not None:
                return member

        fetcher = getattr(guild, "fetch_member", None)
        if callable(fetcher):
            try:
                return await fetcher(payload.user_id)
            except (
                discord.NotFound,
                discord.Forbidden,
                discord.HTTPException,
            ) as exc:
                logger.debug(
                    "Could not resolve member %s in guild %s (%s)",
                    getattr(payload, "user_id", None),
                    getattr(guild, "id", None),
                    type(exc).__name__,
                )
                return None
            except Exception:
                logger.exception(
                    "Unexpected error resolving member %s",
                    getattr(payload, "user_id", None),
                )
                return None
        return None

    async def _handle_raw_reaction(self, payload, *, add):
        guild_id = getattr(payload, "guild_id", None)
        if guild_id is None:
            return

        bot_user = getattr(self.bot, "user", None)
        bot_user_id = getattr(bot_user, "id", None)
        if bot_user_id is not None and getattr(payload, "user_id", None) == bot_user_id:
            return

        payload_member = getattr(payload, "member", None)
        if payload_member is not None and getattr(payload_member, "bot", False):
            return

        guild = self._get_guild(guild_id)
        if guild is None:
            return

        try:
            normalized = normalize_emoji(getattr(payload, "emoji", None))
        except (TypeError, ValueError):
            return

        # Check module enablement before hydrating this guild's binding cache,
        # so disabled guilds never perform reaction-role DB loads.
        if not await self._module_enabled(guild_id):
            return

        binding = await self._lookup_binding(
            guild_id, payload.message_id, normalized.key
        )
        if binding is None or binding.guild_id != guild_id:
            return
        if getattr(payload, "channel_id", None) != binding.channel_id:
            return

        member = await self._resolve_member(guild, payload)
        if member is None or getattr(member, "bot", False):
            return
        if bot_user_id is not None and getattr(member, "id", None) == bot_user_id:
            return

        role = guild.get_role(binding.role_id)
        if role is None:
            return

        allowed, reason = _can_assign_role(guild, role)
        if not allowed:
            logger.debug(
                "Skipping reaction role %s in guild %s: %s",
                binding.reaction_role_id,
                guild_id,
                reason,
            )
            return

        try:
            if add:
                await member.add_roles(role, reason=ROLE_CHANGE_REASON)
            else:
                await member.remove_roles(role, reason=ROLE_CHANGE_REASON)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Reaction role %s failed in guild %s (%s)",
                binding.reaction_role_id,
                guild_id,
                type(exc).__name__,
            )
        except Exception:
            logger.exception(
                "Unexpected reaction role failure for binding %s",
                binding.reaction_role_id,
            )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        try:
            await self._handle_raw_reaction(payload, add=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Raw reaction add listener failed")

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        try:
            await self._handle_raw_reaction(payload, add=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Raw reaction remove listener failed")

    def _validate_channel_guild(self, guild, channel):
        if getattr(getattr(channel, "guild", None), "id", None) != guild.id:
            raise ValueError("That channel does not belong to this server")
        if not callable(getattr(channel, "fetch_message", None)):
            raise ValueError("Messages can only be targeted in a text channel")

    async def _resolve_channel(self, guild, channel_id):
        getter = getattr(guild, "get_channel", None)
        if callable(getter):
            channel = getter(channel_id)
            if channel is not None:
                if getattr(getattr(channel, "guild", None), "id", None) == guild.id:
                    return channel
                return None

        bot_getter = getattr(self.bot, "get_channel", None)
        if callable(bot_getter):
            candidate = bot_getter(channel_id)
            if getattr(getattr(candidate, "guild", None), "id", None) == guild.id:
                return candidate

        fetcher = getattr(guild, "fetch_channel", None)
        if callable(fetcher):
            try:
                candidate = await fetcher(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.debug(
                    "Could not resolve channel %s in guild %s (%s)",
                    channel_id,
                    guild.id,
                    type(exc).__name__,
                )
                return None
            except Exception:
                logger.exception(
                    "Unexpected error resolving channel %s", channel_id
                )
                return None
            if getattr(getattr(candidate, "guild", None), "id", None) == guild.id:
                return candidate
        return None

    async def _resolve_message_target(
        self,
        guild,
        raw_value,
        *,
        channel_option=None,
        fallback_channel=None,
    ):
        reference = parse_message_reference(raw_value)
        if reference.channel_id is not None:
            if reference.guild_id != guild.id:
                raise ValueError("That message link belongs to another server")
            if (
                channel_option is not None
                and getattr(channel_option, "id", None) != reference.channel_id
            ):
                raise ValueError("The channel option does not match the message link")
            channel = await self._resolve_channel(guild, reference.channel_id)
            if channel is None:
                raise ValueError("I could not access the channel in that message link")
            self._validate_channel_guild(guild, channel)
            return channel, reference.message_id

        channel = channel_option or fallback_channel
        if channel is None:
            raise ValueError("Provide a text channel when using a raw message ID")
        self._validate_channel_guild(guild, channel)
        return channel, reference.message_id

    async def _remove_seed_reaction(self, guild, binding, me):
        channel = await self._resolve_channel(guild, binding.channel_id)
        if channel is None:
            return
        try:
            message = await channel.fetch_message(binding.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug(
                "Could not fetch message %s for seed cleanup (%s)",
                binding.message_id,
                type(exc).__name__,
            )
            return
        except Exception:
            logger.exception(
                "Unexpected error fetching message %s for seed cleanup",
                binding.message_id,
            )
            return

        try:
            await message.remove_reaction(binding.emoji, me)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            logger.debug(
                "Could not remove seed reaction on message %s (%s)",
                binding.message_id,
                type(exc).__name__,
            )
        except Exception:
            logger.exception(
                "Unexpected error removing seed reaction on message %s",
                binding.message_id,
            )

    @reactionrole_group.command(
        name="add",
        description="Bind an emoji on a message to a role.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_admin_required
    @app_commands.describe(
        message="Message ID or Discord message link.",
        emoji="Unicode emoji or custom emoji like <:name:id>.",
        role="Role to assign when the emoji is added.",
        channel="Channel for a raw message ID (default: current channel).",
    )
    async def add(
        self,
        interaction: discord.Interaction,
        message: str,
        emoji: str,
        role: discord.Role,
        channel: discord.TextChannel = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        if role is None:
            await _reply(interaction, "Role is required.")
            return
        role_guild = getattr(role, "guild", None)
        if role_guild is not None and role_guild.id != guild.id:
            await _reply(interaction, "That role does not belong to this server.")
            return

        allowed, reason = _actor_can_manage_role(interaction.user, role)
        if not allowed:
            await _reply(interaction, f"{reason}.")
            return

        allowed, reason = _can_assign_role(guild, role)
        if not allowed:
            await _reply(interaction, f"I cannot assign that role: {reason}.")
            return

        try:
            normalized = normalize_emoji(emoji)
        except ValueError as exc:
            await _reply(interaction, str(exc))
            return

        try:
            target_channel, message_id = await self._resolve_message_target(
                guild,
                message,
                channel_option=channel,
                fallback_channel=getattr(interaction, "channel", None),
            )
        except ValueError as exc:
            await _reply(interaction, str(exc))
            return

        try:
            target_message = await target_channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug(
                "Could not fetch reaction-role target message %s (%s)",
                message_id,
                type(exc).__name__,
            )
            await _reply(
                interaction,
                "Could not fetch that message. Check the message ID or link and my channel permissions.",
            )
            return
        except Exception:
            logger.exception("Failed to fetch target message %s", message_id)
            await _reply(interaction, "Failed to fetch that message.")
            return

        try:
            binding = await asyncio.to_thread(
                db.create_reaction_role,
                guild.id,
                target_channel.id,
                message_id,
                normalized.key,
                normalized.emoji,
                role.id,
            )
        except ValueError as exc:
            await _reply(interaction, f"Could not add reaction role: {exc}.")
            return
        except Exception:
            logger.exception("Failed to save reaction role for guild %s", guild.id)
            await _reply(interaction, "Failed to save the reaction role.")
            return

        self.invalidate_guild_cache(guild.id)

        seed_warning = None
        try:
            await target_message.add_reaction(normalized.emoji)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            seed_warning = type(exc).__name__
            logger.warning(
                "Saved reaction role %s but could not add seed reaction in guild %s (%s)",
                binding.reaction_role_id,
                guild.id,
                seed_warning,
            )
        except Exception:
            seed_warning = "unexpected error"
            logger.exception(
                "Unexpected error adding seed reaction for binding %s",
                binding.reaction_role_id,
            )

        link = _message_link(guild.id, target_channel.id, message_id)
        role_mention = getattr(role, "mention", f"<@&{role.id}>")
        if seed_warning is None:
            await _reply(
                interaction,
                f"Added reaction role {normalized.emoji} -> {role_mention} on "
                f"[message]({link}).",
            )
        else:
            await _reply(
                interaction,
                f"Saved reaction role {normalized.emoji} -> {role_mention} on "
                f"[message]({link}), but I could not add the seed reaction "
                f"({seed_warning}). Check my View Channel, Read Message History, "
                "and Add Reactions permissions.",
            )

    @reactionrole_group.command(
        name="remove",
        description="Remove a classic reaction role binding.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_admin_required
    @app_commands.describe(
        message="Message ID or Discord message link.",
        emoji="Unicode emoji or custom emoji like <:name:id>.",
        channel="Channel for a raw message ID (default: current channel).",
    )
    async def remove(
        self,
        interaction: discord.Interaction,
        message: str,
        emoji: str,
        channel: discord.TextChannel = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            normalized = normalize_emoji(emoji)
        except ValueError as exc:
            await _reply(interaction, str(exc))
            return

        try:
            reference = parse_message_reference(message)
        except ValueError as exc:
            await _reply(interaction, str(exc))
            return

        if reference.channel_id is not None:
            if reference.guild_id != guild.id:
                await _reply(interaction, "That message link belongs to another server.")
                return
            if (
                channel is not None
                and getattr(channel, "id", None) != reference.channel_id
            ):
                await _reply(
                    interaction, "The channel option does not match the message link."
                )
                return
            channel_id = reference.channel_id
        else:
            target_channel = channel or getattr(interaction, "channel", None)
            if target_channel is None:
                await _reply(
                    interaction, "Provide a text channel when using a raw message ID."
                )
                return
            try:
                self._validate_channel_guild(guild, target_channel)
            except ValueError as exc:
                await _reply(interaction, str(exc))
                return
            channel_id = target_channel.id

        try:
            binding = await asyncio.to_thread(
                db.get_reaction_role, guild.id, reference.message_id, normalized.key
            )
        except Exception:
            logger.exception("Failed to load reaction role for guild %s", guild.id)
            await _reply(interaction, "Failed to load the reaction role.")
            return

        if binding is None or binding.channel_id != channel_id:
            await _reply(
                interaction,
                "No reaction role is configured for that emoji on that message.",
            )
            return

        try:
            deleted = await asyncio.to_thread(
                db.delete_reaction_role,
                guild.id,
                reference.message_id,
                normalized.key,
            )
        except Exception:
            logger.exception("Failed to remove reaction role for guild %s", guild.id)
            await _reply(interaction, "Failed to remove the reaction role.")
            return

        if deleted is None:
            await _reply(
                interaction,
                "No reaction role is configured for that emoji on that message.",
            )
            return

        self.invalidate_guild_cache(guild.id)

        me = getattr(guild, "me", None)
        if me is not None:
            await self._remove_seed_reaction(guild, deleted, me)

        role = guild.get_role(deleted.role_id)
        role_text = (
            getattr(role, "mention", f"<@&{deleted.role_id}>")
            if role is not None
            else f"`{deleted.role_id}` (deleted role)"
        )
        await _reply(
            interaction,
            f"Removed reaction role {deleted.emoji} -> {role_text} on message "
            f"{deleted.message_id}.",
        )

    @reactionrole_group.command(
        name="list",
        description="List classic reaction roles configured on this server.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_admin_required
    @app_commands.describe(
        message="Optional message ID or Discord message link to filter by.",
        channel="Optional channel to filter by.",
    )
    async def list_bindings(
        self,
        interaction: discord.Interaction,
        message: str = None,
        channel: discord.TextChannel = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        filter_message_id = None
        filter_channel_id = None

        if message is not None:
            try:
                reference = parse_message_reference(message)
            except ValueError as exc:
                await _reply(interaction, str(exc))
                return
            if reference.channel_id is not None:
                if reference.guild_id != guild.id:
                    await _reply(
                        interaction, "That message link belongs to another server."
                    )
                    return
                if (
                    channel is not None
                    and getattr(channel, "id", None) != reference.channel_id
                ):
                    await _reply(
                        interaction,
                        "The channel option does not match the message link.",
                    )
                    return
                filter_channel_id = reference.channel_id
            filter_message_id = reference.message_id

        if channel is not None:
            try:
                self._validate_channel_guild(guild, channel)
            except ValueError as exc:
                await _reply(interaction, str(exc))
                return
            filter_channel_id = channel.id
        elif message is not None and filter_channel_id is None:
            current_channel = getattr(interaction, "channel", None)
            if (
                current_channel is not None
                and getattr(getattr(current_channel, "guild", None), "id", None)
                == guild.id
            ):
                filter_channel_id = current_channel.id

        try:
            bindings = await asyncio.to_thread(
                db.list_reaction_roles_for_guild, guild.id
            )
        except Exception:
            logger.exception("Failed to list reaction roles for guild %s", guild.id)
            await _reply(interaction, "Failed to list reaction roles.")
            return

        filtered = [
            binding
            for binding in bindings
            if (
                (filter_message_id is None or binding.message_id == filter_message_id)
                and (
                    filter_channel_id is None
                    or binding.channel_id == filter_channel_id
                )
            )
        ]

        if not filtered:
            await _reply(interaction, "No reaction roles are configured.")
            return

        lines = []
        current_message_id = None
        for binding in filtered:
            if binding.message_id != current_message_id:
                if lines:
                    lines.append("")
                link = _message_link(
                    guild.id, binding.channel_id, binding.message_id
                )
                lines.append(
                    f"**Message** [Jump]({link}) (<#{binding.channel_id}>)"
                )
                current_message_id = binding.message_id
            role = guild.get_role(binding.role_id)
            role_text = (
                getattr(role, "mention", f"<@&{binding.role_id}>")
                if role is not None
                else f"`{binding.role_id}` (deleted role)"
            )
            lines.append(f"{binding.emoji} -> {role_text}")

        embed = discord.Embed(
            title="Reaction Roles",
            description=_truncate_lines(lines),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"{len(filtered)} binding(s)")
        await _reply(interaction, embed=embed)


async def setup(bot):
    await bot.add_cog(ReactionRolesCog(bot))
