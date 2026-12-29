"""Community tickets: panel setup, private channels, close, and delete."""

import asyncio
import datetime
import functools
import logging
import re
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.tickets")

TICKET_MODULE_ID = "community.tickets"
DEFAULT_BUTTON_LABEL = "Open Ticket"
TICKET_NAME_MAX_LENGTH = 100
BLACKLIST_EMBED_TOTAL_BUDGET = 3600
CATEGORY_EMBED_TOTAL_BUDGET = 3600
CATEGORY_LABEL_MAX_LENGTH = 80
CATEGORY_DESCRIPTION_MAX_LENGTH = 100
CATEGORY_BUTTON_LIMIT = 5
CATEGORY_DROPDOWN_LIMIT = 25
MODAL_LABEL_MAX_LENGTH = 45
SUBJECT_MAX_LENGTH = 100
DETAILS_MAX_LENGTH = 1000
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


async def _reply(interaction, text=None, *, embed=None, view=None):
    kwargs = {"embed": embed, "ephemeral": True}

    if view is not None:
        kwargs["view"] = view

    if interaction.response.is_done():
        return await interaction.followup.send(text, **kwargs)

    return await interaction.response.send_message(text, **kwargs)


async def _safe_followup(interaction, text):
    try:
        await interaction.followup.send(text, ephemeral=True)
    except (discord.Forbidden, discord.HTTPException, AttributeError):
        logger.debug("Could not send ticket followup for a failed action")


async def _edit_ephemeral(interaction, content, *, embed=None):
    try:
        if interaction.response.is_done():
            await interaction.followup.send(content, embed=embed, ephemeral=True)
        else:
            await interaction.response.edit_message(
                content=content, embed=embed, view=None
            )
    except (discord.Forbidden, discord.HTTPException, AttributeError):
        logger.debug("Could not update ephemeral ticket confirmation")


def _ticket_support_role_id(settings, ticket=None):
    if ticket is not None and getattr(ticket, "support_role_id", None) is not None:
        return int(ticket.support_role_id)

    if settings is not None:
        role_id = getattr(settings, "support_role_id", None)

        if role_id is not None:
            return int(role_id)

    return None


def _is_ticket_staff(member, settings, ticket=None):
    return bool(
        _has_permission(member, "manage_channels")
        or _has_role(member, _ticket_support_role_id(settings, ticket))
    )


def _ticket_name_slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug[:TICKET_NAME_MAX_LENGTH].strip("-")


def _ticket_channel_name(prefix, ticket_number):
    suffix = f"-{int(ticket_number):04d}"
    slug = _ticket_name_slug(prefix) or "ticket"
    max_slug_length = max(1, TICKET_NAME_MAX_LENGTH - len(suffix))
    slug = slug[:max_slug_length].rstrip("-") or "ticket"
    return f"{slug}{suffix}"


def _parse_emoji(value):
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    custom_like = (
        text.startswith("<") or text.endswith(">") or ":" in text
    )

    try:
        if custom_like:
            if not re.fullmatch(
                r"<a?:[A-Za-z0-9_]{2,32}:\d{13,20}>", text
            ):
                return None

            emoji = discord.PartialEmoji.from_str(text)

            if emoji is None or emoji.id is None:
                return None

            return emoji

        if text.isascii() or any(character.isspace() for character in text):
            return None

        emoji = discord.PartialEmoji.from_str(text)

        if emoji is None or not getattr(emoji, "name", None):
            return None

        return emoji
    except (ValueError, TypeError, AttributeError):
        return None


def _clean_emoji_text(value):
    text = str(value).strip() if value is not None else ""

    if not text:
        return None

    if _parse_emoji(text) is None:
        raise ValueError("invalid emoji")

    return text


def _embed_from_message(message):
    embeds = getattr(message, "embeds", None)

    if not embeds:
        return None

    try:
        return embeds[0]
    except (IndexError, TypeError):
        return None


def _ticket_control_embed(ticket, base_embed=None, *, actor=None):
    description = getattr(base_embed, "description", None) or ""
    number = int(ticket.ticket_number)

    if ticket.status == "closed":
        title = f"Ticket #{number:04d} Closed"
        color = discord.Color.dark_grey()
        status_value = (
            f"Closed by {getattr(actor, 'mention', actor)}"
            if actor is not None
            else "Closed"
        )
    else:
        title = f"Ticket #{number:04d}"
        color = discord.Color.blurple()
        status_value = "Open"

    embed = discord.Embed(
        title=title[:256],
        description=description[:4096],
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="Status", value=status_value[:1024], inline=True)

    if ticket.claimed_by is not None:
        embed.add_field(
            name="Claimed by",
            value=f"<@{int(ticket.claimed_by)}>",
            inline=True,
        )

    category_label = getattr(ticket, "category_label", None)

    if category_label:
        embed.add_field(
            name="Category", value=str(category_label)[:1024], inline=True
        )

    subject = getattr(ticket, "subject", None)

    if subject:
        embed.add_field(
            name="Subject", value=str(subject)[:1024], inline=False
        )

    details = getattr(ticket, "details", None)

    if details:
        embed.add_field(
            name="Details", value=str(details)[:1024], inline=False
        )

    return embed


def _blacklist_embed_pages(entries):
    title = "Ticket Blacklist"
    continuation_title = "Ticket Blacklist (continued)"
    footer_reserve = len("Page 9999/9999")
    overhead = max(len(title), len(continuation_title)) + footer_reserve + 16
    description_budget = max(256, BLACKLIST_EMBED_TOTAL_BUDGET - overhead)
    lines = []

    for entry in entries:
        mention = f"<@{int(entry.user_id)}>"
        line = f"• {mention} (`{int(entry.user_id)}`)"
        reason = str(getattr(entry, "reason", None) or "").replace("\n", " ").strip()

        if reason:
            line += f" - {reason}"

        if len(line) > description_budget:
            line = line[: description_budget - 3] + "..."

        lines.append(line)

    pages = []
    current = []
    current_length = 0

    for line in lines:
        extra = len(line) + (1 if current else 0)

        if current and current_length + extra > description_budget:
            pages.append("\n".join(current))
            current = []
            current_length = 0
            extra = len(line)

        current.append(line)
        current_length += extra

    if current:
        pages.append("\n".join(current))

    embeds = []
    total = len(pages)

    for index, description in enumerate(pages, start=1):
        embed = discord.Embed(
            title=title if index == 1 else continuation_title,
            description=description,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Page {index}/{total}")
        embeds.append(embed)

    return embeds


def _paginated_text_embed_pages(
    title, continuation_title, lines, *, budget=CATEGORY_EMBED_TOTAL_BUDGET
):
    title = str(title)[:256]
    continuation_title = str(continuation_title)[:256]
    footer_reserve = len("Page 9999/9999")
    overhead = max(len(title), len(continuation_title)) + footer_reserve + 16
    description_budget = min(4096, max(256, budget - overhead))
    cleaned_lines = []

    for line in lines:
        text = str(line)

        if len(text) > description_budget:
            text = text[: description_budget - 3] + "..."

        cleaned_lines.append(text)

    pages = []
    current = []
    current_length = 0

    for line in cleaned_lines:
        extra = len(line) + (1 if current else 0)

        if current and current_length + extra > description_budget:
            pages.append("\n".join(current))
            current = []
            current_length = 0
            extra = len(line)

        current.append(line)
        current_length += extra

    if current:
        pages.append("\n".join(current))

    embeds = []
    total = len(pages)

    for index, description in enumerate(pages, start=1):
        embed = discord.Embed(
            title=title if index == 1 else continuation_title,
            description=description,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Page {index}/{total}")
        embeds.append(embed)

    return embeds


def _category_list_embed_pages(categories, settings):
    default_category_id = getattr(settings, "category_id", None)
    default_support_role_id = getattr(settings, "support_role_id", None)
    lines = []

    for category in categories:
        category_id = (
            category.target_category_id
            if category.target_category_id is not None
            else default_category_id
        )
        role_id = (
            category.support_role_id
            if category.support_role_id is not None
            else default_support_role_id
        )
        category_text = f"<#{int(category_id)}>" if category_id else "Not set"
        role_text = f"<@&{int(role_id)}>" if role_id else "Not set"
        label = discord.utils.escape_markdown(str(category.label))[:80]
        modal_text = "On" if category.enable_modal else "Off"
        lines.append(
            f"• Entry **{category.category_entry_id}** | Panel "
            f"**{category.panel_id}** | **{label}** | Category: "
            f"{category_text} | Role: {role_text} | Prefix: "
            f"`{category.channel_prefix}` | Modal: {modal_text}"
        )

    return _paginated_text_embed_pages(
        "Ticket Categories", "Ticket Categories (continued)", lines
    )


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
    target_label="Opener",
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
            name=str(target_label)[:256],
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
    """Persistent panel with a legacy button or category controls."""

    def __init__(
        self,
        panel_id,
        button_label=DEFAULT_BUTTON_LABEL,
        bot=None,
        *,
        panel_style="button",
        categories=None,
    ):
        super().__init__(timeout=None)
        self.panel_id = int(panel_id)
        self.bot = bot
        self.panel_style = (
            "dropdown" if panel_style == "dropdown" else "button"
        )
        self.categories = list(categories or [])
        label = str(button_label or DEFAULT_BUTTON_LABEL).strip()
        self.button_label = (label or DEFAULT_BUTTON_LABEL)[:80]
        self.open_button = None
        self.category_buttons = []
        self.category_select = None

        if not self.categories:
            self.open_button = discord.ui.Button(
                label=self.button_label,
                style=discord.ButtonStyle.primary,
                custom_id=f"ticket_open:{self.panel_id}",
            )
            self.open_button.callback = self._open_callback
            self.add_item(self.open_button)
            return

        if self.panel_style == "dropdown":
            options = []

            for category in self.categories[:CATEGORY_DROPDOWN_LIMIT]:
                option_kwargs = {
                    "label": str(category.label or "Ticket")[:100],
                    "value": str(int(category.category_entry_id)),
                }
                description = str(
                    getattr(category, "description", None) or ""
                ).strip()

                if description:
                    option_kwargs["description"] = description[
                        :CATEGORY_DESCRIPTION_MAX_LENGTH
                    ]

                emoji = _parse_emoji(getattr(category, "emoji", None))

                if emoji is not None:
                    option_kwargs["emoji"] = emoji

                try:
                    options.append(discord.SelectOption(**option_kwargs))
                except (ValueError, TypeError):
                    option_kwargs.pop("emoji", None)
                    options.append(discord.SelectOption(**option_kwargs))

            if options:
                select = discord.ui.Select(
                    custom_id=f"ticket_cat_select:{self.panel_id}",
                    placeholder="Select a ticket category",
                    min_values=1,
                    max_values=1,
                    options=options,
                )

                async def select_callback(interaction, _select=select):
                    values = _selected_interaction_values(interaction, _select)

                    if not values:
                        await _reply(
                            interaction, "❌ Please select a ticket category."
                        )
                        return

                    try:
                        entry_id = int(values[0])
                    except (TypeError, ValueError):
                        await _reply(
                            interaction,
                            "❌ Invalid ticket category selection.",
                        )
                        return

                    await self._handle_category_selection(
                        interaction, entry_id
                    )

                select.callback = select_callback
                self.category_select = select
                self.add_item(select)
            return

        for category in self.categories[:CATEGORY_BUTTON_LIMIT]:
            button_kwargs = {
                "label": str(category.label or "Ticket")[
                    :CATEGORY_LABEL_MAX_LENGTH
                ],
                "style": discord.ButtonStyle.primary,
                "custom_id": (
                    f"ticket_cat_btn:{int(category.category_entry_id)}"
                ),
            }
            emoji = _parse_emoji(getattr(category, "emoji", None))

            if emoji is not None:
                button_kwargs["emoji"] = emoji

            try:
                button = discord.ui.Button(**button_kwargs)
            except (ValueError, TypeError):
                button_kwargs.pop("emoji", None)
                button = discord.ui.Button(**button_kwargs)

            async def button_callback(
                interaction, _entry_id=int(category.category_entry_id)
            ):
                await self._handle_category_selection(interaction, _entry_id)

            button.callback = button_callback
            self.category_buttons.append(button)
            self.add_item(button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    async def _handle_category_selection(
        self, interaction, category_entry_id
    ):
        opener = interaction.user

        if getattr(opener, "bot", False):
            return

        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ Tickets can only be opened inside a server."
            )
            return

        try:
            entry_id = int(category_entry_id)
        except (TypeError, ValueError):
            await _reply(interaction, "❌ Invalid ticket category selection.")
            return

        category_entry = await asyncio.to_thread(
            db.get_ticket_panel_category, entry_id
        )

        if (
            category_entry is None
            or category_entry.panel_id != self.panel_id
            or category_entry.guild_id != guild.id
        ):
            await _reply(
                interaction,
                "❌ This ticket category is no longer available. Ask an "
                "admin to refresh the panel.",
            )
            return

        context = await _resolve_ticket_open_context(
            interaction,
            guild=guild,
            panel_id=self.panel_id,
            opener=opener,
            category_entry=category_entry,
        )

        if context is None:
            return

        if getattr(category_entry, "enable_modal", True):
            modal = TicketPreCreateModal(
                panel_id=self.panel_id,
                category_entry_id=category_entry.category_entry_id,
                bot=self._resolve_bot(interaction),
                category_label=category_entry.label,
                subject_label=(
                    getattr(category_entry, "subject_label", None)
                    or "Subject"
                ),
                details_label=(
                    getattr(category_entry, "details_label", None)
                    or "Details"
                ),
            )

            try:
                await interaction.response.send_modal(modal)
            except (discord.HTTPException, AttributeError) as error:
                logger.warning(
                    "Could not open ticket modal for panel %s: %s",
                    self.panel_id,
                    type(error).__name__,
                )
                await _reply(
                    interaction,
                    "❌ I could not open the ticket form. Please try again.",
                )
            return

        await _create_ticket_from_context(
            interaction,
            self._resolve_bot(interaction),
            context,
            opener=opener,
        )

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

        context = await _resolve_ticket_open_context(
            interaction,
            guild=guild,
            panel_id=self.panel_id,
            opener=opener,
        )

        if context is None:
            return

        await _create_ticket_from_context(
            interaction,
            self._resolve_bot(interaction),
            context,
            opener=opener,
        )


def _selected_interaction_values(interaction, select=None):
    data = getattr(interaction, "data", None)

    if isinstance(data, dict):
        values = data.get("values")

        if values:
            return [str(value) for value in values]

    values = getattr(select, "values", None) if select is not None else None
    return [str(value) for value in (values or [])]


class TicketPreCreateModal(discord.ui.Modal):
    """Modal collecting a ticket subject and details before creation."""

    def __init__(
        self,
        *,
        panel_id,
        category_entry_id,
        bot=None,
        category_label=None,
        subject_label="Subject",
        details_label="Details",
    ):
        label = str(category_label or "").strip()
        title = f"Open Ticket - {label}" if label else "Open Ticket"
        super().__init__(title=title[:MODAL_LABEL_MAX_LENGTH])
        self.panel_id = int(panel_id)
        self.category_entry_id = int(category_entry_id)
        self.bot = bot
        self.subject = discord.ui.TextInput(
            label=(str(subject_label or "Subject").strip() or "Subject")[
                :MODAL_LABEL_MAX_LENGTH
            ],
            style=discord.TextStyle.short,
            required=True,
            max_length=SUBJECT_MAX_LENGTH,
        )
        self.details = discord.ui.TextInput(
            label=(str(details_label or "Details").strip() or "Details")[
                :MODAL_LABEL_MAX_LENGTH
            ],
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=DETAILS_MAX_LENGTH,
        )
        self.add_item(self.subject)
        self.add_item(self.details)

    async def on_submit(self, interaction):
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.NotFound, discord.HTTPException, AttributeError) as error:
            logger.warning(
                "Could not defer ticket modal for category %s: %s",
                self.category_entry_id,
                type(error).__name__,
            )
            return

        subject = str(getattr(self.subject, "value", "") or "").strip()
        details = str(getattr(self.details, "value", "") or "").strip()

        if not subject:
            await _reply(interaction, "❌ Subject is required.")
            return

        if not details:
            await _reply(interaction, "❌ Details are required.")
            return

        subject = subject[:SUBJECT_MAX_LENGTH]
        details = details[:DETAILS_MAX_LENGTH]
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ Tickets can only be opened inside a server."
            )
            return

        category_entry = await asyncio.to_thread(
            db.get_ticket_panel_category, self.category_entry_id
        )

        if (
            category_entry is None
            or category_entry.panel_id != self.panel_id
            or category_entry.guild_id != guild.id
        ):
            await _reply(
                interaction,
                "❌ This ticket category is no longer available. Ask an "
                "admin to refresh the panel.",
            )
            return

        context = await _resolve_ticket_open_context(
            interaction,
            guild=guild,
            panel_id=self.panel_id,
            opener=interaction.user,
            category_entry=category_entry,
        )

        if context is None:
            return

        bot = self.bot or getattr(interaction, "client", None)
        await _create_ticket_from_context(
            interaction,
            bot,
            context,
            opener=interaction.user,
            subject=subject,
            details=details,
        )


async def _resolve_ticket_open_context(
    interaction,
    *,
    guild,
    panel_id,
    opener,
    category_entry=None,
):
    if not modules_runtime.is_module_enabled(guild.id, TICKET_MODULE_ID):
        await modules_runtime.send_module_disabled(
            interaction, TICKET_MODULE_ID
        )
        return None

    panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

    if category_entry is not None:
        if (
            panel is None
            or panel.guild_id != guild.id
            or category_entry.panel_id != panel.panel_id
            or category_entry.guild_id != guild.id
        ):
            await _reply(
                interaction,
                "❌ This ticket category is no longer available. Ask an "
                "admin to refresh the panel.",
            )
            return None
    elif panel is not None and panel.guild_id != guild.id:
        await _reply(
            interaction,
            "❌ This ticket panel is no longer valid. Ask an admin to post "
            "a new panel.",
        )
        return None

    settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

    if settings is None:
        await _reply(
            interaction,
            "❌ Tickets are not configured yet. Ask an admin to run "
            "`/ticket setup`.",
        )
        return None

    if category_entry is not None:
        target_category_id = (
            category_entry.target_category_id
            if category_entry.target_category_id is not None
            else settings.category_id
        )
        support_role_id = (
            category_entry.support_role_id
            if category_entry.support_role_id is not None
            else settings.support_role_id
        )
        category_label = category_entry.label
        channel_prefix = category_entry.channel_prefix
    else:
        target_category_id = settings.category_id
        support_role_id = settings.support_role_id
        category_label = None
        channel_prefix = "ticket"

    category = _get_guild_channel(guild, target_category_id)

    if category is None:
        await _reply(
            interaction,
            "❌ The configured ticket category no longer exists. Ask an "
            "admin to run `/ticket setup` or update the ticket category.",
        )
        return None

    support_role = _get_guild_role(guild, support_role_id)

    if support_role is None:
        await _reply(
            interaction,
            "❌ The configured support role no longer exists. Ask an admin "
            "to run `/ticket setup` or update the ticket category.",
        )
        return None

    blacklist_entry = await asyncio.to_thread(
        db.get_ticket_blacklist_entry, guild.id, opener.id
    )

    if blacklist_entry is not None:
        text = "❌ You are blacklisted from opening tickets in this server."
        reason = str(getattr(blacklist_entry, "reason", None) or "").strip()

        if reason:
            text += f"\nReason: {reason[:500]}"

        await _reply(interaction, text)
        return None

    max_open = int(getattr(settings, "max_open_per_user", None) or 1)
    open_tickets = await asyncio.to_thread(
        db.list_open_tickets_for_user, guild.id, opener.id
    )
    existing_open = []

    for open_ticket in open_tickets:
        existing_channel = _get_guild_channel(guild, open_ticket.channel_id)

        if existing_channel is not None:
            existing_open.append((open_ticket, existing_channel))

    if len(existing_open) >= max_open:
        lines = []

        for open_ticket, existing_channel in existing_open:
            mention = getattr(
                existing_channel,
                "mention",
                f"<#{open_ticket.channel_id}>",
            )
            jump_url = getattr(existing_channel, "jump_url", None) or (
                f"https://discord.com/channels/{guild.id}/"
                f"{open_ticket.channel_id}"
            )
            lines.append(f"• {mention} - {jump_url}")

        limit_word = "ticket" if max_open == 1 else "tickets"
        await _reply(
            interaction,
            f"❌ You can have at most {max_open} open {limit_word} at a "
            "time. You already have open ticket(s):\n" + "\n".join(lines),
        )
        return None

    me = getattr(guild, "me", None)

    if me is None:
        await _reply(
            interaction,
            "❌ I could not resolve my server member. Please try again.",
        )
        return None

    return {
        "guild": guild,
        "panel_id": int(panel_id),
        "panel": panel,
        "settings": settings,
        "category": category,
        "support_role": support_role,
        "category_entry": category_entry,
        "category_label": category_label,
        "channel_prefix": channel_prefix or "ticket",
        "category_id": getattr(category, "id", target_category_id),
        "support_role_id": getattr(support_role, "id", support_role_id),
    }


async def _create_ticket_from_context(
    interaction,
    bot,
    context,
    *,
    opener,
    subject=None,
    details=None,
):
    guild = context["guild"]
    panel_id = context["panel_id"]
    settings = context["settings"]
    category = context["category"]
    support_role = context["support_role"]
    category_label = context.get("category_label")
    prefix = context.get("channel_prefix") or "ticket"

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

    for target in (opener, support_role, guild.me):
        if target is not None:
            overwrites[target] = discord.PermissionOverwrite(
                **allowed_permissions
            )

    channel_name = _ticket_channel_name(prefix, ticket_number)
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
            panel_id,
            opener.id,
            category_label=category_label,
            subject=subject,
            details=details,
            support_role_id=context.get("support_role_id"),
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
    control_view = TicketControlView(
        ticket_id,
        bot=bot,
        status=getattr(ticket, "status", "open"),
        claimed_by=getattr(ticket, "claimed_by", None),
    )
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

    if category_label:
        welcome_embed.add_field(
            name="Category",
            value=str(category_label)[:1024],
            inline=True,
        )

    if subject:
        welcome_embed.add_field(
            name="Subject", value=str(subject)[:1024], inline=False
        )

    if details:
        welcome_embed.add_field(
            name="Details", value=str(details)[:1024], inline=False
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

    log_details = f"Panel: {panel_id}"

    if category_label:
        log_details += f" | Category: {category_label}"

    if subject:
        log_details += f" | Subject: {subject}"

    await _send_ticket_log(
        guild,
        bot,
        settings.log_channel_id,
        "Ticket created",
        actor=opener,
        target=opener,
        ticket_number=ticket_number,
        channel=ticket_channel,
        details=log_details,
    )

    mention = getattr(ticket_channel, "mention", f"<#{ticket_channel.id}>")
    jump_url = getattr(ticket_channel, "jump_url", None) or (
        f"https://discord.com/channels/{guild.id}/{ticket_channel.id}"
    )
    await _reply(
        interaction,
        f"✅ Your ticket has been created: {mention}\n{jump_url}",
    )


def _build_ticket_panel_view(panel, *, categories=None, bot=None):
    if categories is None:
        categories = db.list_ticket_panel_categories(panel.panel_id)

    return TicketPanelView(
        panel.panel_id,
        button_label=getattr(panel, "button_label", None)
        or DEFAULT_BUTTON_LABEL,
        bot=bot,
        panel_style=getattr(panel, "panel_style", None) or "button",
        categories=categories,
    )


class TicketCloseConfirmView(discord.ui.View):
    """Ephemeral confirmation for closing a ticket from its control message."""

    def __init__(
        self,
        ticket_id,
        *,
        control_message=None,
        control_embed=None,
        control_view=None,
        bot=None,
    ):
        super().__init__(timeout=120)
        self.ticket_id = int(ticket_id)
        self.control_message = control_message
        self.control_embed = control_embed
        self.control_view = control_view
        self.bot = bot
        self.confirm_button = discord.ui.Button(
            label="Confirm Close", style=discord.ButtonStyle.danger
        )
        self.confirm_button.callback = self._confirm_callback
        self.add_item(self.confirm_button)
        self.cancel_button = discord.ui.Button(
            label="Cancel", style=discord.ButtonStyle.secondary
        )
        self.cancel_button.callback = self._cancel_callback
        self.add_item(self.cancel_button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    async def _confirm_callback(self, interaction):
        guild = getattr(interaction, "guild", None)
        ticket = await asyncio.to_thread(db.get_ticket, self.ticket_id)

        if ticket is None:
            await _edit_ephemeral(interaction, "❌ Ticket not found.")
            return

        if guild is None or ticket.guild_id != guild.id:
            await _edit_ephemeral(
                interaction,
                "❌ This ticket control does not belong to this server.",
            )
            return

        actor = interaction.user
        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        is_opener = actor.id == ticket.opener_id
        is_support = _has_role(
            actor, _ticket_support_role_id(settings, ticket)
        )
        is_staff = _has_permission(actor, "manage_channels")

        if not (is_opener or is_support or is_staff):
            await _edit_ephemeral(
                interaction,
                "❌ Only the ticket opener or support staff can close this "
                "ticket.",
            )
            return

        if ticket.status == "closed":
            await _edit_ephemeral(
                interaction, "ℹ️ This ticket is already closed."
            )
            return

        closed = await asyncio.to_thread(
            db.close_ticket, ticket.ticket_id, actor.id
        )

        if not closed:
            await _edit_ephemeral(
                interaction, "ℹ️ This ticket is already closed."
            )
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
                except (
                    discord.Forbidden,
                    discord.NotFound,
                    discord.HTTPException,
                ) as error:
                    logger.warning(
                        "Could not update ticket channel overwrites for "
                        "ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )

        updated_ticket = await asyncio.to_thread(
            db.get_ticket, ticket.ticket_id
        )

        if updated_ticket is not None:
            ticket = updated_ticket

        new_view = TicketControlView(
            ticket.ticket_id,
            bot=bot,
            status="closed",
            claimed_by=ticket.claimed_by,
        )
        closed_embed = _ticket_control_embed(
            ticket, self.control_embed, actor=actor
        )
        original_updated = False

        if self.control_message is not None:
            editor = getattr(self.control_message, "edit", None)

            if callable(editor):
                try:
                    await editor(embed=closed_embed, view=new_view)
                    original_updated = True
                except (
                    discord.NotFound,
                    discord.Forbidden,
                    discord.HTTPException,
                ) as error:
                    logger.warning(
                        "Could not update original ticket control message "
                        "for ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )
            else:
                logger.warning(
                    "Original ticket control message for ticket %s cannot "
                    "be edited",
                    ticket.ticket_id,
                )

        _install_control_view(bot, new_view, old_view=self.control_view)

        if original_updated:
            message = f"✅ Ticket #{ticket.ticket_number:04d} is now closed."
        else:
            message = (
                f"✅ Ticket #{ticket.ticket_number:04d} is now closed. The "
                "original control message could not be updated."
            )

        await _edit_ephemeral(interaction, message)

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

    async def _cancel_callback(self, interaction):
        await _edit_ephemeral(
            interaction, "Close cancelled. This ticket is still open."
        )


class TicketControlView(discord.ui.View):
    """Persistent close/reopen, claim, and delete controls inside a ticket."""

    def __init__(
        self, ticket_id, bot=None, *, status="open", claimed_by=None
    ):
        super().__init__(timeout=None)
        self.ticket_id = int(ticket_id)
        self.bot = bot
        self.status = "closed" if status == "closed" else "open"
        self.claimed_by = (
            int(claimed_by) if claimed_by is not None else None
        )

        if self.status == "closed":
            self.close_button = discord.ui.Button(
                label="Reopen Ticket",
                style=discord.ButtonStyle.success,
                custom_id=f"ticket_reopen:{self.ticket_id}",
            )
            self.close_button.callback = self._reopen_callback
        else:
            self.close_button = discord.ui.Button(
                label="Close Ticket",
                style=discord.ButtonStyle.danger,
                custom_id=f"ticket_close:{self.ticket_id}",
            )
            self.close_button.callback = self._close_callback

        self.add_item(self.close_button)
        self.claim_button = discord.ui.Button(
            label="Unclaim" if self.claimed_by is not None else "Claim",
            style=discord.ButtonStyle.secondary,
            custom_id=f"ticket_claim:{self.ticket_id}",
        )
        self.claim_button.callback = self._claim_callback
        self.add_item(self.claim_button)
        self.delete_button = discord.ui.Button(
            label="Delete Ticket",
            style=discord.ButtonStyle.secondary,
            custom_id=f"ticket_delete:{self.ticket_id}",
        )
        self.delete_button.callback = self._delete_callback
        self.add_item(self.delete_button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    def _state_view(self, *, status, claimed_by):
        return TicketControlView(
            self.ticket_id,
            bot=self.bot,
            status=status,
            claimed_by=claimed_by,
        )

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

    async def _load_context(self, interaction):
        guild, ticket = await self._load_ticket(interaction)

        if ticket is None:
            return None, None, None

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        return guild, ticket, settings

    async def _close_callback(self, interaction):
        guild, ticket, settings = await self._load_context(interaction)

        if ticket is None:
            return

        actor = interaction.user
        is_opener = actor.id == ticket.opener_id
        is_support = _has_role(
            actor, _ticket_support_role_id(settings, ticket)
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

        control_message = getattr(interaction, "message", None)
        confirm_view = TicketCloseConfirmView(
            ticket.ticket_id,
            control_message=control_message,
            control_embed=_embed_from_message(control_message),
            control_view=self,
            bot=self._resolve_bot(interaction),
        )
        await _reply(
            interaction,
            f"Close ticket #{ticket.ticket_number:04d}? The opener will no "
            "longer be able to send messages.",
            view=confirm_view,
        )

    async def _claim_callback(self, interaction):
        guild, ticket, settings = await self._load_context(interaction)

        if ticket is None:
            return

        actor = interaction.user

        if not _is_ticket_staff(actor, settings, ticket):
            await _reply(
                interaction,
                "❌ Only support staff can claim or unclaim tickets.",
            )
            return

        bot = self._resolve_bot(interaction)
        action = None

        if ticket.claimed_by is None:
            claimed = await asyncio.to_thread(
                db.claim_ticket, ticket.ticket_id, actor.id
            )

            if claimed:
                action = "claimed"
            else:
                current = await asyncio.to_thread(
                    db.get_ticket, ticket.ticket_id
                )

                if current is None:
                    await _reply(interaction, "❌ Ticket not found.")
                    return

                if current.claimed_by is not None:
                    await _reply(
                        interaction,
                        "❌ This ticket is already claimed by "
                        f"<@{int(current.claimed_by)}>.",
                    )
                    return

                await _reply(
                    interaction,
                    "❌ Could not update the ticket claim. Please try again.",
                )
                return
        else:
            can_unclaim = actor.id == ticket.claimed_by or _has_permission(
                actor, "manage_channels"
            )

            if not can_unclaim:
                await _reply(
                    interaction,
                    "❌ This ticket is already claimed by "
                    f"<@{int(ticket.claimed_by)}>.",
                )
                return

            unclaimed = await asyncio.to_thread(
                db.unclaim_ticket, ticket.ticket_id
            )

            if unclaimed:
                action = "unclaimed"
            else:
                current = await asyncio.to_thread(
                    db.get_ticket, ticket.ticket_id
                )

                if current is not None and current.claimed_by is not None:
                    await _reply(
                        interaction,
                        "❌ This ticket is already claimed by "
                        f"<@{int(current.claimed_by)}>.",
                    )
                else:
                    await _reply(
                        interaction, "ℹ️ This ticket is already unclaimed."
                    )
                return

        current = await asyncio.to_thread(db.get_ticket, ticket.ticket_id)

        if current is None:
            await _reply(interaction, "❌ Ticket not found.")
            return

        new_view = self._state_view(
            status=current.status, claimed_by=current.claimed_by
        )
        embed = _ticket_control_embed(
            current, _embed_from_message(getattr(interaction, "message", None))
        )

        try:
            await interaction.response.edit_message(embed=embed, view=new_view)
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not update ticket control message for claim on "
                "ticket %s: %s",
                current.ticket_id,
                type(error).__name__,
            )
            await _safe_followup(interaction, "✅ Ticket claim updated.")

        _install_control_view(bot, new_view, old_view=self)

        action_title = (
            "Ticket claimed" if action == "claimed" else "Ticket unclaimed"
        )
        details = (
            f"Claimed by {getattr(actor, 'display_name', actor)}"
            if action == "claimed"
            else f"Unclaimed by {getattr(actor, 'display_name', actor)}"
        )
        await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id if settings is not None else None,
            action_title,
            actor=actor,
            target=_get_guild_member(guild, current.opener_id),
            ticket_number=current.ticket_number,
            channel=_ticket_channel(interaction, guild, bot, current),
            details=details,
        )

    async def _reopen_callback(self, interaction):
        guild, ticket, settings = await self._load_context(interaction)

        if ticket is None:
            return

        actor = interaction.user

        if not _is_ticket_staff(actor, settings, ticket):
            await _reply(
                interaction, "❌ Only support staff can reopen tickets."
            )
            return

        if ticket.status != "closed":
            await _reply(interaction, "ℹ️ This ticket is already open.")
            return

        reopened = await asyncio.to_thread(db.reopen_ticket, ticket.ticket_id)

        if not reopened:
            current = await asyncio.to_thread(db.get_ticket, ticket.ticket_id)

            if current is not None and current.status == "open":
                await _reply(interaction, "ℹ️ This ticket is already open.")
            else:
                await _reply(
                    interaction,
                    "❌ Could not reopen this ticket. Please try again.",
                )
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
                        send_messages=True,
                        read_message_history=True,
                        attach_files=True,
                        reason=(
                            f"Ticket reopened by "
                            f"{getattr(actor, 'display_name', actor)} "
                            f"({actor.id})"
                        )[:512],
                    )
                except (
                    discord.Forbidden,
                    discord.NotFound,
                    discord.HTTPException,
                ) as error:
                    logger.warning(
                        "Could not restore ticket channel overwrites for "
                        "ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )

        current = await asyncio.to_thread(db.get_ticket, ticket.ticket_id)

        if current is None:
            await _reply(interaction, "❌ Ticket not found.")
            return

        new_view = self._state_view(
            status=current.status, claimed_by=current.claimed_by
        )
        embed = _ticket_control_embed(
            current, _embed_from_message(getattr(interaction, "message", None))
        )

        try:
            await interaction.response.edit_message(embed=embed, view=new_view)
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not update ticket control message for reopen on "
                "ticket %s: %s",
                current.ticket_id,
                type(error).__name__,
            )
            await _safe_followup(interaction, "✅ Ticket reopened.")

        _install_control_view(bot, new_view, old_view=self)

        await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket reopened",
            actor=actor,
            target=_get_guild_member(guild, current.opener_id),
            ticket_number=current.ticket_number,
            channel=channel,
            details=f"Reopened by {getattr(actor, 'display_name', actor)}",
        )

    async def _delete_callback(self, interaction):
        guild, ticket = await self._load_ticket(interaction)

        if ticket is None:
            return

        actor = interaction.user
        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        is_support = _has_role(
            actor, _ticket_support_role_id(settings, ticket)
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


def _install_control_view(bot, view, *, old_view=None):
    if bot is None:
        return view

    cache = _view_cache(bot, "_ticket_control_views")
    cache[view.ticket_id] = view

    if old_view is not None and old_view is not view:
        try:
            old_view.stop()
        except Exception:
            logger.debug(
                "Could not stop previous ticket control view %s",
                view.ticket_id,
            )

    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def _install_panel_view(bot, view, *, old_view=None):
    if bot is None:
        return view

    cache = _view_cache(bot, "_ticket_panel_views")
    cache[view.panel_id] = view

    if old_view is not None and old_view is not view:
        try:
            old_view.stop()
        except Exception:
            logger.debug(
                "Could not stop previous ticket panel view %s",
                view.panel_id,
            )

    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def register_ticket_panel_view(bot, panel, *, view=None):
    if bot is None:
        return None

    cache = _view_cache(bot, "_ticket_panel_views")
    existing = cache.get(panel.panel_id)

    if existing is not None:
        return existing

    if view is None:
        view = _build_ticket_panel_view(panel, bot=bot)

    cache[panel.panel_id] = view
    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


async def _refresh_live_panel_message(guild, bot, panel_id):
    panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

    if panel is None:
        return False

    categories = await asyncio.to_thread(
        db.list_ticket_panel_categories, panel_id
    )
    channel = _get_guild_channel(guild, panel.channel_id)

    if channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            channel = getter(panel.channel_id)

    if channel is None or not panel.message_id:
        logger.warning(
            "Could not refresh panel %s: channel or message is missing",
            panel_id,
        )
        return False

    fetcher = getattr(channel, "fetch_message", None)

    if not callable(fetcher):
        logger.warning(
            "Could not refresh panel %s: channel cannot fetch messages",
            panel_id,
        )
        return False

    try:
        message = await fetcher(panel.message_id)
    except (
        discord.NotFound,
        discord.Forbidden,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.warning(
            "Could not fetch panel message %s: %s",
            panel_id,
            type(error).__name__,
        )
        return False

    if message is None:
        return False

    view = _build_ticket_panel_view(
        panel, categories=categories, bot=bot
    )

    try:
        await message.edit(view=view)
    except (
        discord.NotFound,
        discord.Forbidden,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.warning(
            "Could not edit panel message %s: %s",
            panel_id,
            type(error).__name__,
        )
        return False

    old_view = None

    if bot is not None:
        cache = getattr(bot, "_ticket_panel_views", None)

        if isinstance(cache, dict):
            old_view = cache.get(panel_id)

        _install_panel_view(bot, view, old_view=old_view)

    return True


def register_ticket_control_view(bot, ticket, *, view=None):
    if bot is None:
        return None

    cache = _view_cache(bot, "_ticket_control_views")
    existing = cache.get(ticket.ticket_id)

    if existing is not None:
        return existing

    if view is None:
        view = TicketControlView(
            ticket.ticket_id,
            bot=bot,
            status=getattr(ticket, "status", "open"),
            claimed_by=getattr(ticket, "claimed_by", None),
        )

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
    """Ticket setup, panel posting, staff controls, and blacklist commands."""

    ticket_group = app_commands.Group(
        name="ticket",
        description="Configure and manage support tickets.",
        guild_only=True,
    )
    blacklist_group = app_commands.Group(
        name="blacklist",
        description="Manage users blocked from opening tickets.",
        parent=ticket_group,
    )
    category_group = app_commands.Group(
        name="category",
        description="Manage multi-category ticket panels.",
        parent=ticket_group,
    )

    def __init__(self, bot):
        self.bot = bot

    async def _ticket_command_context(self, interaction):
        guild = getattr(interaction, "guild", None)
        channel = getattr(interaction, "channel", None)

        if guild is None or channel is None:
            await _reply(
                interaction,
                "❌ This command can only be used inside a ticket channel.",
            )
            return None

        ticket = await asyncio.to_thread(
            db.get_ticket_by_channel, getattr(channel, "id", None)
        )

        if ticket is None or ticket.guild_id != guild.id:
            await _reply(
                interaction,
                "❌ This command can only be used inside a tracked ticket "
                "channel.",
            )
            return None

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if not _is_ticket_staff(interaction.user, settings, ticket):
            await _reply(
                interaction,
                "❌ You need the support role or **Manage Channels** to "
                "manage this ticket.",
            )
            return None

        return channel, ticket, settings

    @ticket_group.command(
        name="setup", description="Configure the ticket category and support role."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        category="Category where private ticket channels are created.",
        support_role="Role that can see and manage every ticket.",
        log_channel="Optional channel for ticket creation and deletion logs.",
        max_open_per_user="Maximum open tickets per user (1-10, default 1).",
    )
    async def setup(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel,
        support_role: discord.Role,
        log_channel: Optional[discord.TextChannel] = None,
        max_open_per_user: Optional[app_commands.Range[int, 1, 10]] = None,
    ):
        guild = interaction.guild
        me = getattr(guild, "me", None)

        if max_open_per_user is not None and not (
            1 <= int(max_open_per_user) <= 10
        ):
            await _reply(
                interaction,
                "❌ Max open tickets per user must be between 1 and 10.",
            )
            return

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

        existing = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if max_open_per_user is None:
            resolved_max_open = (
                int(existing.max_open_per_user or 1)
                if existing is not None
                else 1
            )
        else:
            resolved_max_open = int(max_open_per_user)

        settings = db.TicketSettings(
            guild_id=guild.id,
            category_id=category.id,
            support_role_id=support_role.id,
            log_channel_id=getattr(log_channel, "id", None),
            max_open_per_user=resolved_max_open,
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
            f"{getattr(support_role, 'mention', support_role)}; max open "
            f"tickets per user: **{resolved_max_open}**.{log_text}",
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
        button_label="Label for the legacy Open Ticket button.",
        style="Panel control style when categories are added (default: button).",
    )
    async def panel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str,
        button_label: str = DEFAULT_BUTTON_LABEL,
        style: Optional[Literal["button", "dropdown"]] = None,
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

        panel_style = style or "button"

        if panel_style not in ("button", "dropdown"):
            await _reply(
                interaction,
                "❌ Panel style must be `button` or `dropdown`.",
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
            panel_style,
        )
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.blurple(),
        )
        view = TicketPanelView(
            panel_id,
            button_label=button_label,
            bot=self.bot,
            panel_style=panel_style,
        )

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

    @ticket_group.command(
        name="add", description="Add a member to the current ticket channel."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @app_commands.describe(user="Member to add to this ticket channel.")
    async def add(self, interaction: discord.Interaction, user: discord.Member):
        context = await self._ticket_command_context(interaction)

        if context is None:
            return

        channel, ticket, settings = context
        guild = interaction.guild
        actor = interaction.user
        mention = getattr(user, "mention", f"<@{getattr(user, 'id', 'unknown')}>")

        try:
            await channel.set_permissions(
                user,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                reason=(
                    f"Added to ticket by "
                    f"{getattr(actor, 'display_name', actor)} "
                    f"({getattr(actor, 'id', 'unknown')})"
                )[:512],
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not add user %s to ticket %s: %s",
                getattr(user, "id", None),
                ticket.ticket_id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ I could not add that member to this ticket. Check my "
                "Manage Channels permission.",
            )
            return

        actor_mention = getattr(actor, "mention", actor)
        notice = f"✅ {mention} was added to this ticket by {actor_mention}."

        try:
            await channel.send(
                notice,
                allowed_mentions=discord.AllowedMentions(
                    users=[user], roles=[], everyone=False
                ),
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not post add notice in ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )

        await _reply(interaction, notice)
        await _send_ticket_log(
            guild,
            self.bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket user added",
            actor=actor,
            target=user,
            target_label="User",
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=f"Added {mention} to the ticket.",
        )

    @ticket_group.command(
        name="remove", description="Remove a member from the current ticket channel."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @app_commands.describe(user="Member whose explicit ticket access is removed.")
    async def remove(
        self, interaction: discord.Interaction, user: discord.Member
    ):
        context = await self._ticket_command_context(interaction)

        if context is None:
            return

        channel, ticket, settings = context
        guild = interaction.guild
        actor = interaction.user

        if getattr(user, "id", None) == ticket.opener_id:
            await _reply(
                interaction,
                "❌ You cannot remove the ticket opener from their own ticket.",
            )
            return

        client = getattr(interaction, "client", None)
        bot_user = getattr(client, "user", None) or getattr(
            self.bot, "user", None
        )
        guild_me = getattr(guild, "me", None)
        bot_ids = {
            getattr(bot_user, "id", None),
            getattr(guild_me, "id", None),
        }

        if getattr(user, "id", None) in bot_ids:
            await _reply(
                interaction,
                "❌ You cannot remove the bot from a ticket channel.",
            )
            return

        try:
            await channel.set_permissions(
                user,
                overwrite=None,
                reason=(
                    f"Removed from ticket by "
                    f"{getattr(actor, 'display_name', actor)} "
                    f"({getattr(actor, 'id', 'unknown')})"
                )[:512],
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not remove user %s from ticket %s: %s",
                getattr(user, "id", None),
                ticket.ticket_id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ I could not remove that member from this ticket. Check my "
                "Manage Channels permission.",
            )
            return

        mention = getattr(user, "mention", f"<@{getattr(user, 'id', 'unknown')}>")
        actor_mention = getattr(actor, "mention", actor)
        ticket_support_role_id = _ticket_support_role_id(settings, ticket)
        keeps_support_access = _has_role(user, ticket_support_role_id)
        suffix = (
            " Their support role access remains unchanged."
            if keeps_support_access
            else ""
        )
        notice = (
            f"✅ {mention} was removed from this ticket by "
            f"{actor_mention}.{suffix}"
        )

        try:
            await channel.send(
                notice,
                allowed_mentions=discord.AllowedMentions(
                    users=[user], roles=[], everyone=False
                ),
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not post remove notice in ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )

        await _reply(interaction, notice)
        await _send_ticket_log(
            guild,
            self.bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket user removed",
            actor=actor,
            target=user,
            target_label="User",
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=(
                f"Removed {mention} from the ticket."
                + (" Support role access kept." if keeps_support_access else "")
            ),
        )

    @ticket_group.command(
        name="rename", description="Rename the current ticket channel."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @app_commands.describe(name="New ticket channel name (sanitized to a slug).")
    async def rename(self, interaction: discord.Interaction, name: str):
        context = await self._ticket_command_context(interaction)

        if context is None:
            return

        channel, ticket, settings = context
        guild = interaction.guild
        actor = interaction.user
        slug = _ticket_name_slug(name)

        if not slug:
            await _reply(
                interaction,
                "❌ Ticket name must contain at least one letter or number "
                "after sanitizing.",
            )
            return

        old_name = getattr(channel, "name", None)

        if slug == old_name:
            await _reply(
                interaction,
                f"ℹ️ This ticket channel is already named `{slug}`.",
            )
            return

        try:
            await channel.edit(
                name=slug,
                reason=(
                    f"Ticket renamed by "
                    f"{getattr(actor, 'display_name', actor)} "
                    f"({getattr(actor, 'id', 'unknown')})"
                )[:512],
            )
        except (discord.HTTPException, discord.RateLimited) as error:
            logger.warning(
                "Could not rename ticket channel for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ Discord could not rename this ticket channel. It may be "
                "rate limited, or I may lack Manage Channels permission.",
            )
            return

        await _reply(
            interaction, f"✅ Ticket channel renamed to `{slug}`."
        )
        await _send_ticket_log(
            guild,
            self.bot,
            settings.log_channel_id if settings is not None else None,
            "Ticket renamed",
            actor=actor,
            target=_get_guild_member(guild, ticket.opener_id),
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=f"Renamed {old_name or 'channel'} to {slug}",
        )

    @category_group.command(
        name="add", description="Add a ticket category to a panel."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the ticket panel to add this category to.",
        label="Category label shown on the button or dropdown.",
        description="Optional dropdown description (max 100 chars).",
        emoji="Optional emoji for the button or dropdown option.",
        discord_category="Optional Discord category for tickets in this category.",
        support_role="Optional support role for tickets in this category.",
        prefix="Optional channel name prefix (default: ticket).",
        ask_form="Ask for Subject and Details before creating the ticket.",
        subject_label="Optional label for the subject field in the form.",
        details_label="Optional label for the details field in the form.",
    )
    async def category_add(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        label: str,
        description: Optional[str] = None,
        emoji: Optional[str] = None,
        discord_category: Optional[discord.CategoryChannel] = None,
        support_role: Optional[discord.Role] = None,
        prefix: Optional[str] = None,
        ask_form: bool = True,
        subject_label: Optional[str] = None,
        details_label: Optional[str] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

        if panel is None or panel.guild_id != guild.id:
            await _reply(
                interaction,
                f"❌ Ticket panel `{panel_id}` was not found in this server.",
            )
            return

        existing = await asyncio.to_thread(
            db.list_ticket_panel_categories, panel.panel_id
        )
        style = getattr(panel, "panel_style", None) or "button"
        limit = (
            CATEGORY_DROPDOWN_LIMIT
            if style == "dropdown"
            else CATEGORY_BUTTON_LIMIT
        )

        if len(existing) >= limit:
            if style == "dropdown":
                text = (
                    f"❌ A dropdown panel can have at most "
                    f"{CATEGORY_DROPDOWN_LIMIT} categories."
                )
            else:
                text = (
                    f"❌ A button panel can have at most "
                    f"{CATEGORY_BUTTON_LIMIT} categories. Switch the panel "
                    "to `dropdown` with `/ticket category style` to add more."
                )

            await _reply(interaction, text)
            return

        cleaned_label = str(label or "").strip()

        if not cleaned_label:
            await _reply(interaction, "❌ Category label is required.")
            return

        if len(cleaned_label) > CATEGORY_LABEL_MAX_LENGTH:
            await _reply(
                interaction,
                f"❌ Category label must be "
                f"{CATEGORY_LABEL_MAX_LENGTH} characters or fewer.",
            )
            return

        cleaned_description = (
            str(description).strip() if description is not None else ""
        ) or None

        if (
            cleaned_description is not None
            and len(cleaned_description) > CATEGORY_DESCRIPTION_MAX_LENGTH
        ):
            await _reply(
                interaction,
                f"❌ Category description must be "
                f"{CATEGORY_DESCRIPTION_MAX_LENGTH} characters or fewer.",
            )
            return

        try:
            cleaned_emoji = _clean_emoji_text(emoji)
        except ValueError:
            await _reply(
                interaction,
                "❌ That emoji is not valid. Use a Unicode emoji or a "
                "custom emoji like `<:name:id>`.",
            )
            return

        target_category_id = (
            getattr(discord_category, "id", None)
            if discord_category is not None
            else None
        )

        if discord_category is not None and target_category_id is None:
            await _reply(
                interaction, "❌ Could not resolve that Discord category."
            )
            return

        if (
            discord_category is not None
            and getattr(discord_category, "guild", None) is not None
            and discord_category.guild.id != guild.id
        ):
            await _reply(
                interaction,
                "❌ That Discord category belongs to another server.",
            )
            return

        support_role_id = (
            getattr(support_role, "id", None)
            if support_role is not None
            else None
        )

        if support_role is not None and support_role_id is None:
            await _reply(
                interaction, "❌ Could not resolve that support role."
            )
            return

        if (
            support_role is not None
            and getattr(support_role, "guild", None) is not None
            and support_role.guild.id != guild.id
        ):
            await _reply(
                interaction,
                "❌ That support role belongs to another server.",
            )
            return

        cleaned_prefix = _ticket_name_slug(prefix) if prefix is not None else ""
        cleaned_prefix = cleaned_prefix or "ticket"
        cleaned_subject_label = (
            str(subject_label).strip() if subject_label is not None else ""
        ) or "Subject"
        cleaned_details_label = (
            str(details_label).strip() if details_label is not None else ""
        ) or "Details"

        try:
            entry_id = await asyncio.to_thread(
                db.create_ticket_panel_category,
                panel.panel_id,
                guild.id,
                cleaned_label,
                description=cleaned_description,
                emoji=cleaned_emoji,
                target_category_id=target_category_id,
                support_role_id=support_role_id,
                channel_prefix=cleaned_prefix,
                enable_modal=bool(ask_form),
                subject_label=cleaned_subject_label,
                details_label=cleaned_details_label,
            )
        except ValueError as error:
            await _reply(
                interaction, f"❌ Could not add category: {error}."
            )
            return

        refreshed = await _refresh_live_panel_message(
            guild, self.bot, panel.panel_id
        )
        text = (
            f"✅ Added ticket category **{cleaned_label}** "
            f"(entry `{entry_id}`) to panel `{panel.panel_id}`."
        )

        if not refreshed:
            text += (
                " The live panel message could not be refreshed; check my "
                "permissions or repost the panel."
            )

        await _reply(interaction, text)

    @category_group.command(
        name="list", description="List ticket panel categories."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="Optional panel ID to list categories for only that panel."
    )
    async def category_list(
        self,
        interaction: discord.Interaction,
        panel_id: Optional[int] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        if panel_id is not None:
            panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

            if panel is None or panel.guild_id != guild.id:
                await _reply(
                    interaction,
                    f"❌ Ticket panel `{panel_id}` was not found in this "
                    "server.",
                )
                return

            categories = await asyncio.to_thread(
                db.list_ticket_panel_categories, panel.panel_id
            )
        else:
            panels = await asyncio.to_thread(db.list_ticket_panels, guild.id)
            categories = []

            for panel in panels:
                categories.extend(
                    await asyncio.to_thread(
                        db.list_ticket_panel_categories, panel.panel_id
                    )
                )

        if not categories:
            await _reply(
                interaction, "ℹ️ No ticket categories are configured."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        embeds = _category_list_embed_pages(categories, settings)

        if not embeds:
            await _reply(
                interaction, "ℹ️ No ticket categories are configured."
            )
            return

        await _reply(interaction, embed=embeds[0])

        for embed in embeds[1:]:
            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not send category list page for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                break

    @category_group.command(
        name="remove", description="Remove a ticket panel category."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        category_entry_id="Entry ID of the category to remove."
    )
    async def category_remove(
        self, interaction: discord.Interaction, category_entry_id: int
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        entry = await asyncio.to_thread(
            db.get_ticket_panel_category, category_entry_id
        )

        if entry is None or entry.guild_id != guild.id:
            await _reply(
                interaction,
                f"❌ Ticket category entry `{category_entry_id}` was not "
                "found in this server.",
            )
            return

        removed = await asyncio.to_thread(
            db.delete_ticket_panel_category, entry.category_entry_id
        )

        if not removed:
            await _reply(
                interaction,
                f"❌ Ticket category entry `{category_entry_id}` was not "
                "found.",
            )
            return

        remaining = await asyncio.to_thread(
            db.list_ticket_panel_categories, entry.panel_id
        )
        refreshed = await _refresh_live_panel_message(
            guild, self.bot, entry.panel_id
        )
        text = (
            f"✅ Removed ticket category **{entry.label}** "
            f"(entry `{entry.category_entry_id}`) from panel "
            f"`{entry.panel_id}`."
        )

        if not remaining:
            text += " The panel now uses the legacy single-button view."

        if not refreshed:
            text += (
                " The live panel message could not be refreshed; check my "
                "permissions or repost the panel."
            )

        await _reply(interaction, text)

    @category_group.command(
        name="style", description="Change a ticket panel control style."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the ticket panel to update.",
        style="Control style for the panel's categories.",
    )
    async def category_style(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        style: Literal["button", "dropdown"],
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        panel = await asyncio.to_thread(db.get_ticket_panel, panel_id)

        if panel is None or panel.guild_id != guild.id:
            await _reply(
                interaction,
                f"❌ Ticket panel `{panel_id}` was not found in this server.",
            )
            return

        categories = await asyncio.to_thread(
            db.list_ticket_panel_categories, panel.panel_id
        )

        if style == "button" and len(categories) > CATEGORY_BUTTON_LIMIT:
            await _reply(
                interaction,
                f"❌ This panel has {len(categories)} categories. Button "
                f"style supports at most {CATEGORY_BUTTON_LIMIT}; remove "
                "categories or keep `dropdown`.",
            )
            return

        await asyncio.to_thread(
            db.update_ticket_panel_style, panel.panel_id, style
        )
        refreshed = await _refresh_live_panel_message(
            guild, self.bot, panel.panel_id
        )
        text = (
            f"✅ Ticket panel `{panel.panel_id}` style set to **{style}**."
        )

        if not refreshed:
            text += (
                " The live panel message could not be refreshed; check my "
                "permissions or repost the panel."
            )

        await _reply(interaction, text)

    @blacklist_group.command(
        name="add", description="Blacklist a user from opening tickets."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        user="User who may no longer open tickets.",
        reason="Optional reason shown when the user tries to open a ticket.",
    )
    async def blacklist_add(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: Optional[str] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        cleaned_reason = str(reason).strip() if reason is not None else None

        if not cleaned_reason:
            cleaned_reason = None

        await asyncio.to_thread(
            db.add_ticket_blacklist,
            guild.id,
            user.id,
            cleaned_reason,
            getattr(interaction.user, "id", None),
        )
        mention = getattr(user, "mention", f"<@{user.id}>")
        text = f"✅ {mention} is now blacklisted from opening tickets."

        if cleaned_reason:
            text += f" Reason: {cleaned_reason[:500]}"

        await _reply(interaction, text)

    @blacklist_group.command(
        name="remove", description="Remove a user from the ticket blacklist."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @app_commands.describe(user="User to remove from the ticket blacklist.")
    async def blacklist_remove(
        self, interaction: discord.Interaction, user: discord.User
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        removed = await asyncio.to_thread(
            db.remove_ticket_blacklist, guild.id, user.id
        )
        mention = getattr(user, "mention", f"<@{user.id}>")

        if removed:
            await _reply(
                interaction,
                f"✅ {mention} was removed from the ticket blacklist.",
            )
        else:
            await _reply(
                interaction, f"ℹ️ {mention} is not on the ticket blacklist."
            )

    @blacklist_group.command(
        name="list", description="List users blacklisted from opening tickets."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    async def blacklist_list(self, interaction: discord.Interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        entries = await asyncio.to_thread(db.list_ticket_blacklist, guild.id)

        if not entries:
            await _reply(
                interaction, "✅ No users are blacklisted in this server."
            )
            return

        embeds = _blacklist_embed_pages(entries)
        await _reply(interaction, embed=embeds[0])

        for embed in embeds[1:]:
            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not send blacklist page for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                break


async def setup(bot):
    await bot.add_cog(TicketsCog(bot))
