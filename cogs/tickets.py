"""Community tickets: panel setup, private channels, close, and delete."""

import asyncio
import datetime
import functools
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.tickets")

TICKET_MODULE_ID = "community.tickets"
DEFAULT_BUTTON_LABEL = "Open Ticket"
CATEGORY_PERMISSIONS = (
    "view_channel",
    "manage_channels",
    "send_messages",
    "embed_links",
    "read_message_history",
)
LOG_CHANNEL_PERMISSIONS = (
    "view_channel",
    "send_messages",
    "embed_links",
    "read_message_history",
)
_PERMISSION_LABELS = {
    "view_channel": "View Channel",
    "manage_channels": "Manage Channels",
    "send_messages": "Send Messages",
    "embed_links": "Embed Links",
    "read_message_history": "Read Message History",
    "attach_files": "Attach Files",
}


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


def _has_role(member, role_id):
    if role_id is None:
        return False

    get_role = getattr(member, "get_role", None)

    if callable(get_role) and get_role(role_id) is not None:
        return True

    for attribute in ("roles", "role_ids"):
        values = getattr(member, attribute, None)

        if not values:
            continue

        for role in values:
            if getattr(role, "id", role) == role_id:
                return True

    top_role = getattr(member, "top_role", None)
    return getattr(top_role, "id", None) == role_id


async def _reply(interaction, text=None, *, embed=None):
    if interaction.response.is_done():
        return await interaction.followup.send(
            text, embed=embed, ephemeral=True
        )

    return await interaction.response.send_message(
        text, embed=embed, ephemeral=True
    )


async def _safe_followup(interaction, text):
    try:
        await interaction.followup.send(text, ephemeral=True)
    except (discord.Forbidden, discord.HTTPException, AttributeError):
        logger.debug("Could not send ticket followup for a failed action")


async def _edit_message(interaction, *, embed=None, view=None):
    edit = getattr(interaction.response, "edit_message", None)

    if callable(edit) and not interaction.response.is_done():
        await edit(embed=embed, view=view)
        return

    await _reply(interaction, "✅ Ticket status updated.")


def _admin_required(callback):
    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        if not _has_permission(interaction.user, "manage_guild"):
            await _reply(
                interaction,
                "❌ You need **Manage Server** to use this command.",
            )
            return None

        return await callback(self, interaction, *args, **kwargs)

    return wrapper


def _permissions_for(channel, member):
    checker = getattr(channel, "permissions_for", None)

    if callable(checker):
        return checker(member)

    permissions = getattr(member, "guild_permissions", None)
    return permissions if permissions is not None else discord.Permissions.none()


def _missing_permissions(granted, required):
    if getattr(granted, "administrator", False):
        return []

    return [
        permission
        for permission in required
        if not getattr(granted, permission, False)
    ]


def _missing_permission_text(missing):
    return ", ".join(_PERMISSION_LABELS.get(name, name) for name in missing)


def _get_guild_channel(guild, channel_id):
    if guild is None or channel_id is None:
        return None

    getter = getattr(guild, "get_channel", None)

    if callable(getter):
        channel = getter(channel_id)

        if channel is not None:
            return channel

    channels = getattr(guild, "channels", None)

    if isinstance(channels, dict):
        return channels.get(channel_id)

    if channels:
        for channel in channels:
            if getattr(channel, "id", None) == channel_id:
                return channel

    return None


def _get_guild_role(guild, role_id):
    if guild is None or role_id is None:
        return None

    getter = getattr(guild, "get_role", None)

    if callable(getter):
        role = getter(role_id)

        if role is not None:
            return role

    roles = getattr(guild, "roles", None)

    if isinstance(roles, dict):
        return roles.get(role_id)

    if roles:
        for role in roles:
            if getattr(role, "id", None) == role_id:
                return role

    return None


def _get_guild_member(guild, user_id):
    if guild is None or user_id is None:
        return None

    getter = getattr(guild, "get_member", None)

    if callable(getter):
        member = getter(user_id)

        if member is not None:
            return member

    members = getattr(guild, "members", None)

    if isinstance(members, dict):
        return members.get(user_id)

    if members:
        for member in members:
            if getattr(member, "id", None) == user_id:
                return member

    return None


def _ticket_channel(interaction, guild, bot, ticket):
    channel = _get_guild_channel(guild, ticket.channel_id)

    if channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            channel = getter(ticket.channel_id)

    if channel is None:
        interaction_channel = getattr(interaction, "channel", None)

        if getattr(interaction_channel, "id", None) == ticket.channel_id:
            channel = interaction_channel

    return channel


def _channel_exists_for_bot(bot, channel_id):
    getter = getattr(bot, "get_channel", None)

    if not callable(getter):
        return True

    try:
        return getter(channel_id) is not None
    except Exception:
        return True


def _view_cache(bot, attribute):
    cache = getattr(bot, attribute, None)

    if isinstance(cache, dict):
        return cache

    cache = {}

    try:
        setattr(bot, attribute, cache)
    except Exception:
        pass

    return cache


async def _send_ticket_log(
    guild,
    bot,
    channel_id,
    action,
    *,
    actor=None,
    target=None,
    ticket_number=None,
    channel=None,
    details=None,
):
    if channel_id is None:
        return False

    log_channel = _get_guild_channel(guild, channel_id)

    if log_channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            log_channel = getter(channel_id)

    if log_channel is None or not hasattr(log_channel, "send"):
        return False

    embed = discord.Embed(
        title=f"🎫 {action}"[:256],
        color=discord.Color.blurple(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )

    if ticket_number is not None:
        embed.add_field(
            name="Ticket", value=f"#{int(ticket_number):04d}", inline=True
        )

    if channel is not None:
        channel_text = getattr(
            channel, "mention", f"<#{getattr(channel, 'id', 'unknown')}>"
        )
        embed.add_field(name="Channel", value=channel_text[:1024], inline=True)

    if actor is not None:
        embed.add_field(
            name="Actor",
            value=(
                f"{getattr(actor, 'mention', actor)} "
                f"(`{getattr(actor, 'id', 'unknown')}`)"
            )[:1024],
            inline=False,
        )

    if target is not None:
        embed.add_field(
            name="Opener",
            value=(
                f"{getattr(target, 'mention', target)} "
                f"(`{getattr(target, 'id', 'unknown')}`)"
            )[:1024],
            inline=False,
        )

    if details:
        embed.add_field(name="Details", value=str(details)[:1024], inline=False)

    try:
        await log_channel.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none()
        )
    except (discord.Forbidden, discord.HTTPException) as error:
        logger.warning(
            "Could not write ticket log for guild %s: %s",
            getattr(guild, "id", None),
            type(error).__name__,
        )
        return False

    return True


class TicketPanelView(discord.ui.View):
    """Persistent button that opens a private ticket channel."""

    def __init__(self, panel_id, button_label=DEFAULT_BUTTON_LABEL, bot=None):
        super().__init__(timeout=None)
        self.panel_id = int(panel_id)
        self.bot = bot
        label = str(button_label or DEFAULT_BUTTON_LABEL).strip()
        self.button_label = (label or DEFAULT_BUTTON_LABEL)[:80]
        self.open_button = discord.ui.Button(
            label=self.button_label,
            style=discord.ButtonStyle.primary,
            custom_id=f"ticket_open:{self.panel_id}",
        )
        self.open_button.callback = self._open_callback
        self.add_item(self.open_button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    async def _open_callback(self, interaction):
        opener = interaction.user

        if getattr(opener, "bot", False):
            return

        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ Tickets can only be opened inside a server."
            )
            return

        if not modules_runtime.is_module_enabled(guild.id, TICKET_MODULE_ID):
            await modules_runtime.send_module_disabled(
                interaction, TICKET_MODULE_ID
            )
            return

        panel = await asyncio.to_thread(db.get_ticket_panel, self.panel_id)

        if panel is not None and panel.guild_id != guild.id:
            await _reply(
                interaction,
                "❌ This ticket panel is no longer valid. Ask an admin to "
                "post a new panel.",
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if settings is None:
            await _reply(
                interaction,
                "❌ Tickets are not configured yet. Ask an admin to run "
                "`/ticket setup`.",
            )
            return

        category = _get_guild_channel(guild, settings.category_id)

        if category is None:
            await _reply(
                interaction,
                "❌ The configured ticket category no longer exists. Ask an "
                "admin to run `/ticket setup` again.",
            )
            return

        support_role = _get_guild_role(guild, settings.support_role_id)

        if support_role is None:
            await _reply(
                interaction,
                "❌ The configured support role no longer exists. Ask an "
                "admin to run `/ticket setup` again.",
            )
            return

        me = getattr(guild, "me", None)

        if me is None:
            await _reply(
                interaction,
                "❌ I could not resolve my server member. Please try again.",
            )
            return

        bot = self._resolve_bot(interaction)

        try:
            ticket_number = await asyncio.to_thread(
                db.increment_ticket_counter, guild.id
            )
        except ValueError:
            await _reply(
                interaction,
                "❌ Tickets are not configured yet. Ask an admin to run "
                "`/ticket setup`.",
            )
            return

        overwrites = {}
        default_role = getattr(guild, "default_role", None)

        if default_role is not None:
            overwrites[default_role] = discord.PermissionOverwrite(
                view_channel=False
            )

        allowed_permissions = {
            "view_channel": True,
            "send_messages": True,
            "read_message_history": True,
            "attach_files": True,
        }

        for target in (opener, support_role, me):
            if target is not None:
                overwrites[target] = discord.PermissionOverwrite(
                    **allowed_permissions
                )

        channel_name = f"ticket-{ticket_number:04d}"
        reason = (
            f"Ticket opened by {getattr(opener, 'display_name', opener)} "
            f"({getattr(opener, 'id', 'unknown')})"
        )[:512]

        try:
            ticket_channel = await category.create_text_channel(
                name=channel_name,
                overwrites=overwrites,
                reason=reason,
            )
        except discord.Forbidden:
            await _reply(
                interaction,
                "❌ I could not create the ticket channel. Check my Manage "
                "Channels permission and category access.",
            )
            return
        except discord.HTTPException as error:
            logger.warning(
                "Ticket channel creation failed for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ Discord could not create the ticket channel. Please try "
                "again later.",
            )
            return

        try:
            ticket_id = await asyncio.to_thread(
                db.create_ticket,
                guild.id,
                ticket_number,
                ticket_channel.id,
                self.panel_id,
                opener.id,
            )
        except Exception:
            logger.exception(
                "Could not save ticket row for guild %s", guild.id
            )

            try:
                await ticket_channel.delete(reason="Ticket setup save failed")
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass

            await _reply(
                interaction,
                "❌ I could not save the ticket. Please try again.",
            )
            return

        ticket = await asyncio.to_thread(db.get_ticket, ticket_id)
        control_view = TicketControlView(ticket_id, bot=bot)
        welcome_embed = discord.Embed(
            title=f"Ticket #{ticket_number:04d}",
            description=(
                f"Welcome {getattr(opener, 'mention', opener)}! A member of "
                f"{getattr(support_role, 'mention', support_role)} will be "
                "with you shortly.\n\nPlease describe your issue in this "
                "channel."
            ),
            color=discord.Color.blurple(),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        welcome_sent = False

        try:
            await ticket_channel.send(
                embed=welcome_embed,
                view=control_view,
                allowed_mentions=discord.AllowedMentions(
                    users=[opener], roles=[support_role], everyone=False
                ),
            )
            welcome_sent = True
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not post ticket welcome for ticket %s: %s",
                ticket_id,
                type(error).__name__,
            )

        if welcome_sent and ticket is not None:
            register_ticket_control_view(bot, ticket, view=control_view)

        await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id,
            "Ticket created",
            actor=opener,
            target=opener,
            ticket_number=ticket_number,
            channel=ticket_channel,
            details=f"Panel: {self.panel_id}",
        )

        mention = getattr(ticket_channel, "mention", f"<#{ticket_channel.id}>")
        jump_url = getattr(ticket_channel, "jump_url", None) or (
            f"https://discord.com/channels/{guild.id}/{ticket_channel.id}"
        )
        await _reply(
            interaction,
            f"✅ Your ticket has been created: {mention}\n{jump_url}",
        )


class TicketControlView(discord.ui.View):
    """Persistent close/delete controls posted inside a ticket channel."""

    def __init__(self, ticket_id, bot=None):
        super().__init__(timeout=None)
        self.ticket_id = int(ticket_id)
        self.bot = bot
        self.close_button = discord.ui.Button(
            label="Close Ticket",
            style=discord.ButtonStyle.danger,
            custom_id=f"ticket_close:{self.ticket_id}",
        )
        self.close_button.callback = self._close_callback
        self.add_item(self.close_button)
        self.delete_button = discord.ui.Button(
            label="Delete Ticket",
            style=discord.ButtonStyle.secondary,
            custom_id=f"ticket_delete:{self.ticket_id}",
        )
        self.delete_button.callback = self._delete_callback
        self.add_item(self.delete_button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    async def _load_ticket(self, interaction):
        guild = getattr(interaction, "guild", None)
        ticket = await asyncio.to_thread(db.get_ticket, self.ticket_id)

        if ticket is None:
            await _reply(interaction, "❌ Ticket not found.")
            return None, None

        if guild is None or ticket.guild_id != guild.id:
            await _reply(
                interaction,
                "❌ This ticket control does not belong to this server.",
            )
            return None, None

        return guild, ticket

    async def _close_callback(self, interaction):
        guild, ticket = await self._load_ticket(interaction)

        if ticket is None:
            return

        actor = interaction.user
        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        is_opener = actor.id == ticket.opener_id
        is_support = settings is not None and _has_role(
            actor, settings.support_role_id
        )
        is_staff = _has_permission(actor, "manage_channels")

        if not (is_opener or is_support or is_staff):
            await _reply(
                interaction,
                "❌ Only the ticket opener or support staff can close this "
                "ticket.",
            )
            return

        if ticket.status == "closed":
            await _reply(interaction, "ℹ️ This ticket is already closed.")
            return

        closed = await asyncio.to_thread(
            db.close_ticket, ticket.ticket_id, actor.id
        )

        if not closed:
            await _reply(interaction, "ℹ️ This ticket is already closed.")
            return

        bot = self._resolve_bot(interaction)
        channel = _ticket_channel(interaction, guild, bot, ticket)

        if channel is not None:
            opener = _get_guild_member(guild, ticket.opener_id)

            if opener is not None:
                try:
                    await channel.set_permissions(
                        opener,
                        view_channel=True,
                        send_messages=False,
                        read_message_history=True,
                        attach_files=True,
                        reason=(
                            f"Ticket closed by "
                            f"{getattr(actor, 'display_name', actor)} "
                            f"({actor.id})"
                        )[:512],
                    )
                except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
                    logger.warning(
                        "Could not update ticket channel overwrites for "
                        "ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )

        self.close_button.disabled = True
        closed_embed = discord.Embed(
            title=f"Ticket #{ticket.ticket_number:04d} Closed",
            description=(
                f"This ticket was closed by "
                f"{getattr(actor, 'mention', actor)}. The opener can no "
                "longer send messages in this channel."
            ),
            color=discord.Color.dark_grey(),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )

        try:
            await _edit_message(interaction, embed=closed_embed, view=self)
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not update closed ticket message for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            await _safe_followup(interaction, "✅ Ticket closed.")

        opener = _get_guild_member(guild, ticket.opener_id)
        await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket closed",
            actor=actor,
            target=opener,
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=f"Closed by {getattr(actor, 'display_name', actor)}",
        )

    async def _delete_callback(self, interaction):
        guild, ticket = await self._load_ticket(interaction)

        if ticket is None:
            return

        actor = interaction.user
        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        is_support = settings is not None and _has_role(
            actor, settings.support_role_id
        )
        is_staff = _has_permission(actor, "manage_channels")

        if not (is_support or is_staff):
            await _reply(
                interaction, "❌ Only support staff can delete a ticket."
            )
            return

        bot = self._resolve_bot(interaction)
        channel = _ticket_channel(interaction, guild, bot, ticket)

        if channel is None:
            unregister_ticket_control_view(bot, ticket.ticket_id)
            await _reply(
                interaction, "ℹ️ This ticket channel is already deleted."
            )
            return

        await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket deleted",
            actor=actor,
            target=_get_guild_member(guild, ticket.opener_id),
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=f"Deleted by {getattr(actor, 'display_name', actor)}",
        )

        # Respond before deleting the channel; a removed channel turns a late
        # interaction response into NotFound.
        await _reply(
            interaction,
            "🗑️ Ticket deletion confirmed. Removing this channel...",
        )

        try:
            await channel.delete(
                reason=(
                    f"Ticket deleted by {getattr(actor, 'display_name', actor)} "
                    f"({actor.id})"
                )[:512]
            )
        except discord.NotFound:
            unregister_ticket_control_view(bot, ticket.ticket_id)
            return
        except discord.Forbidden as error:
            logger.warning(
                "Could not delete ticket channel for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            await _safe_followup(
                interaction,
                "❌ I could not delete this channel. Check my Manage "
                "Channels permission.",
            )
            return
        except discord.HTTPException as error:
            logger.warning(
                "Discord could not delete ticket channel for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            await _safe_followup(
                interaction, "❌ Discord could not delete this channel."
            )
            return

        unregister_ticket_control_view(bot, ticket.ticket_id)


def register_ticket_panel_view(bot, panel, *, view=None):
    if bot is None:
        return None

    cache = _view_cache(bot, "_ticket_panel_views")
    existing = cache.get(panel.panel_id)

    if existing is not None:
        return existing

    if view is None:
        view = TicketPanelView(
            panel.panel_id,
            button_label=getattr(panel, "button_label", None)
            or DEFAULT_BUTTON_LABEL,
            bot=bot,
        )

    cache[panel.panel_id] = view
    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def register_ticket_control_view(bot, ticket, *, view=None):
    if bot is None:
        return None

    cache = _view_cache(bot, "_ticket_control_views")
    existing = cache.get(ticket.ticket_id)

    if existing is not None:
        return existing

    if view is None:
        view = TicketControlView(ticket.ticket_id, bot=bot)

    cache[ticket.ticket_id] = view
    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def unregister_ticket_control_view(bot, ticket_id):
    if bot is None:
        return

    cache = getattr(bot, "_ticket_control_views", None)

    if not isinstance(cache, dict):
        return

    view = cache.pop(ticket_id, None)

    if view is not None:
        try:
            view.stop()
        except Exception:
            logger.debug("Could not stop ticket control view %s", ticket_id)


async def register_ticket_views(bot):
    """Restore panel and ticket control buttons after restart."""
    panels = await asyncio.to_thread(db.list_ticket_panels)
    tickets = await asyncio.to_thread(db.list_tickets)
    registered = 0

    for panel in panels:
        try:
            view = register_ticket_panel_view(bot, panel)

            if view is not None:
                registered += 1
        except Exception:
            logger.exception(
                "Could not restore ticket panel view %s", panel.panel_id
            )

    for ticket in tickets:
        if not _channel_exists_for_bot(bot, ticket.channel_id):
            unregister_ticket_control_view(bot, ticket.ticket_id)
            continue

        try:
            view = register_ticket_control_view(bot, ticket)

            if view is not None:
                registered += 1
        except Exception:
            logger.exception(
                "Could not restore ticket control view %s", ticket.ticket_id
            )

    return registered


class TicketsCog(commands.Cog):
    """Ticket setup, panel posting, and persistent ticket controls."""

    ticket_group = app_commands.Group(
        name="ticket",
        description="Configure and manage support tickets.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    @ticket_group.command(
        name="setup", description="Configure the ticket category and support role."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        category="Category where private ticket channels are created.",
        support_role="Role that can see and manage every ticket.",
        log_channel="Optional channel for ticket creation and deletion logs.",
    )
    async def setup(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel,
        support_role: discord.Role,
        log_channel: Optional[discord.TextChannel] = None,
    ):
        guild = interaction.guild
        me = getattr(guild, "me", None)

        if me is None:
            await _reply(
                interaction,
                "❌ I could not resolve my server member. Please try again.",
            )
            return

        category_missing = _missing_permissions(
            _permissions_for(category, me), CATEGORY_PERMISSIONS
        )

        if category_missing:
            await _reply(
                interaction,
                "❌ I need these permissions in the ticket category: "
                f"**{_missing_permission_text(category_missing)}**.",
            )
            return

        if log_channel is not None:
            log_missing = _missing_permissions(
                _permissions_for(log_channel, me), LOG_CHANNEL_PERMISSIONS
            )

            if log_missing:
                await _reply(
                    interaction,
                    "❌ I need these permissions in the ticket log channel: "
                    f"**{_missing_permission_text(log_missing)}**.",
                )
                return

        settings = db.TicketSettings(
            guild_id=guild.id,
            category_id=category.id,
            support_role_id=support_role.id,
            log_channel_id=getattr(log_channel, "id", None),
        )
        await asyncio.to_thread(db.save_ticket_settings, settings)
        log_text = (
            f" Logs will be sent to {getattr(log_channel, 'mention', log_channel)}."
            if log_channel is not None
            else ""
        )
        await _reply(
            interaction,
            f"✅ Ticket settings saved. Category: "
            f"**{getattr(category, 'name', category.id)}**; support role: "
            f"{getattr(support_role, 'mention', support_role)}.{log_text}",
        )

    @ticket_group.command(
        name="panel", description="Post a persistent ticket opening panel."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        channel="Text channel where the ticket panel will be posted.",
        title="Panel embed title.",
        description="Panel embed description and instructions.",
        button_label="Label for the Open Ticket button.",
    )
    async def panel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str,
        button_label: str = DEFAULT_BUTTON_LABEL,
    ):
        guild = interaction.guild
        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if settings is None:
            await _reply(
                interaction,
                "❌ Configure tickets first with `/ticket setup`.",
            )
            return

        title = str(title or "").strip()
        description = str(description or "").strip()
        button_label = str(button_label or "").strip() or DEFAULT_BUTTON_LABEL

        if not title:
            await _reply(interaction, "❌ Panel title is required.")
            return

        if len(title) > 256:
            await _reply(
                interaction, "❌ Panel title must be 256 characters or fewer."
            )
            return

        if not description:
            await _reply(interaction, "❌ Panel description is required.")
            return

        if len(description) > 4096:
            await _reply(
                interaction,
                "❌ Panel description must be 4096 characters or fewer.",
            )
            return

        if len(button_label) > 80:
            await _reply(
                interaction,
                "❌ Button label must be 80 characters or fewer.",
            )
            return

        panel_id = await asyncio.to_thread(
            db.create_ticket_panel,
            guild.id,
            channel.id,
            0,
            title,
            description,
            button_label,
            getattr(interaction.user, "id", None),
        )
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.blurple(),
        )
        view = TicketPanelView(panel_id, button_label=button_label, bot=self.bot)

        try:
            message = await channel.send(embed=embed, view=view)
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not post ticket panel for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            await asyncio.to_thread(db.delete_ticket_panel, panel_id)
            await _reply(
                interaction,
                "❌ I could not post the ticket panel. Check my Send "
                "Messages and Embed Links permissions.",
            )
            return

        message_id = getattr(message, "id", None)

        if message_id is None:
            await asyncio.to_thread(db.delete_ticket_panel, panel_id)
            await _reply(
                interaction,
                "❌ Discord did not return the posted panel message.",
            )
            return

        await asyncio.to_thread(
            db.set_ticket_panel_message, panel_id, message_id
        )
        panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

        if panel is not None:
            register_ticket_panel_view(self.bot, panel, view=view)

        jump_url = getattr(message, "jump_url", None) or (
            f"https://discord.com/channels/{guild.id}/{channel.id}/{message_id}"
        )
        mention = getattr(channel, "mention", f"<#{channel.id}>")
        await _reply(
            interaction,
            f"✅ Ticket panel posted in {mention}. [Jump to panel]({jump_url})",
        )


async def setup(bot):
    await bot.add_cog(TicketsCog(bot))
