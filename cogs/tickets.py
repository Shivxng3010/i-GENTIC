"""Community tickets: panel setup, private channels, close, and delete."""

import asyncio
import datetime
import functools
import html
import io
import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
import db
import modules_runtime
import usage_caps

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
TRANSCRIPT_MAX_MESSAGES = 1000
TRANSCRIPT_MAX_BYTES = int(7.5 * 1024 * 1024)
TRANSCRIPT_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
TRANSCRIPT_TRIGGER_CLOSE = "close"
TRANSCRIPT_TRIGGER_DELETE = "delete"
TRANSCRIPT_TRIGGER_MANUAL = "manual"
TRANSCRIPT_TRIGGER_AUTO_CLOSE = "auto_close"
WELCOME_MESSAGE_MAX_LENGTH = 1000
FOOTER_TEXT_MAX_LENGTH = 200
AUTO_CLOSE_CHECK_MINUTES = 15
AUTO_CLOSE_HOURS_MAX = 720
AUTO_CLOSE_WARN_HOURS_MAX = 168
RATING_FEEDBACK_MAX_LENGTH = 500
SNIPPET_NAME_MAX_LENGTH = 50
SNIPPET_CONTENT_MAX_LENGTH = 1500
SNIPPET_MAX_PER_GUILD = 25
SNIPPET_EMBED_TOTAL_BUDGET = 3600
STATS_EMBED_TOTAL_BUDGET = 3600
STATS_LEADERBOARD_LIMIT = 10
TRIAGE_MIN_SCORE = max(float(getattr(config, "RAG_MIN_SCORE", 0.0)), 0.5)
TRIAGE_TIMEOUT_SECONDS = 5.0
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


_TRANSCRIPT_CSS = """
:root {
  color-scheme: dark;
  --bg: #1e1f22;
  --bg-elevated: #2b2d31;
  --bg-message: #313338;
  --border: #3f4147;
  --text: #dbdee1;
  --muted: #949ba4;
  --accent: #5865f2;
  --link: #00a8fc;
  --warning-bg: #3b2f1a;
  --warning-border: #f0b232;
  --code-bg: #232428;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: "Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
  line-height: 1.45;
}
.transcript { max-width: 1040px; margin: 0 auto; padding: 28px 18px 48px; }
.ticket-header {
  background: var(--bg-elevated);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 20px;
  margin-bottom: 20px;
}
.header-top h1 { margin: 0 0 4px; font-size: 1.55rem; color: #fff; }
.guild-name { margin: 0; color: var(--muted); font-size: 0.95rem; }
.truncation-banner {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 14px 0;
  padding: 11px 13px;
  border: 1px solid var(--warning-border);
  border-radius: 7px;
  background: var(--warning-bg);
  color: #f8e3b0;
}
.metadata {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 10px 18px;
  margin: 16px 0 0;
}
.meta-item { min-width: 0; }
.metadata dt {
  color: var(--muted);
  font-size: 0.72rem;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}
.metadata dd { margin: 2px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.messages { display: flex; flex-direction: column; gap: 12px; }
.message {
  display: flex;
  gap: 12px;
  padding: 14px;
  background: var(--bg-message);
  border: 1px solid var(--border);
  border-radius: 9px;
}
.avatar {
  width: 40px;
  height: 40px;
  border-radius: 50%;
  flex: 0 0 40px;
  object-fit: cover;
  background: var(--accent);
}
.avatar-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-weight: 700;
}
.message-body { min-width: 0; flex: 1 1 auto; }
.message-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.author { font-weight: 700; color: #fff; }
.username { color: var(--muted); font-size: 0.86rem; }
.badge {
  border-radius: 4px;
  padding: 1px 5px;
  background: var(--accent);
  color: #fff;
  font-size: 0.68rem;
  font-weight: 700;
  letter-spacing: 0.04em;
}
.timestamp { color: var(--muted); font-size: 0.78rem; }
.content { margin-top: 6px; white-space: pre-wrap; overflow-wrap: anywhere; }
.muted { color: var(--muted); font-style: italic; }
.reply-preview {
  margin: 8px 0 0;
  padding: 6px 10px;
  border-left: 3px solid var(--accent);
  background: var(--code-bg);
  border-radius: 4px;
  color: var(--muted);
  font-size: 0.88rem;
}
.reply-label { font-weight: 600; margin-right: 6px; }
.reply-content { white-space: pre-wrap; overflow-wrap: anywhere; }
.embed {
  margin-top: 10px;
  padding: 10px 12px;
  border-left: 4px solid var(--accent);
  border-radius: 5px;
  background: var(--code-bg);
}
.embed-author { color: var(--muted); font-size: 0.85rem; margin-bottom: 3px; }
.embed-title { font-weight: 700; color: #fff; margin-bottom: 4px; }
.embed-title a { color: #fff; }
.embed-description { white-space: pre-wrap; overflow-wrap: anywhere; }
.embed-fields { display: flex; flex-direction: column; gap: 7px; margin-top: 8px; }
.embed-field-name { font-weight: 700; font-size: 0.9rem; }
.embed-field-value { white-space: pre-wrap; overflow-wrap: anywhere; }
.embed-footer { margin-top: 8px; color: var(--muted); font-size: 0.8rem; }
.embed-image { max-width: 100%; max-height: 420px; border-radius: 5px; margin-top: 8px; display: block; }
.attachments { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
.attachment a { color: var(--link); overflow-wrap: anywhere; }
.attachment-image { display: block; max-width: 100%; max-height: 420px; border-radius: 6px; margin-top: 6px; }
.stickers { margin-top: 8px; color: var(--muted); font-size: 0.88rem; }
.sticker { display: inline-block; margin-right: 8px; }
.empty-state { color: var(--muted); font-style: italic; padding: 18px 0; }
.transcript-footer {
  margin-top: 24px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
  color: var(--muted);
  font-size: 0.82rem;
  text-align: center;
}
"""


@dataclass(frozen=True)
class TicketTranscriptDocument:
    html: str
    html_bytes: bytes
    filename: str
    message_count: int
    truncated: bool


def _obj_value(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)

    return getattr(obj, name, default)


def _escape_html(value):
    if value is None:
        return ""

    return html.escape(str(value), quote=True)


def _safe_http_url(value):
    if value is None:
        return None

    text = str(value).strip()

    if not text or any(ord(char) < 0x20 or ord(char) == 0x7F for char in text):
        return None

    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None

    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None

    return text


def _format_utc_datetime(value):
    if value is None:
        return "Unknown"

    if isinstance(value, str):
        text = value.strip()

        if not text:
            return "Unknown"

        try:
            value = datetime.datetime.fromisoformat(
                text[:-1] + "+00:00" if text.endswith("Z") else text
            )
        except ValueError:
            return text

    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)

        value = value.astimezone(datetime.timezone.utc)
        return value.strftime("%Y-%m-%d %H:%M:%S UTC")

    return str(value)


def _ticket_number_value(ticket):
    try:
        number = int(getattr(ticket, "ticket_number", None))
    except (TypeError, ValueError):
        return None

    return number if number >= 0 else None


def _transcript_filename(ticket):
    number = _ticket_number_value(ticket)

    if number is None:
        return "ticket-unknown-transcript.html"

    return f"ticket-{number:04d}-transcript.html"


def _avatar_url(author):
    for attribute in ("display_avatar", "avatar"):
        avatar = getattr(author, attribute, None)
        url = _safe_http_url(_obj_value(avatar, "url"))

        if url:
            return url

    return None


def _render_reply_preview(message):
    reference = getattr(message, "reference", None)

    if reference is None:
        return ""

    resolved = getattr(reference, "resolved", None)

    if resolved is None:
        resolved = getattr(reference, "cached_message", None)

    if resolved is None:
        return ""

    author = getattr(resolved, "author", None)
    author_name = (
        getattr(author, "display_name", None)
        or getattr(author, "name", None)
        or "Unknown"
    )
    content = str(getattr(resolved, "content", None) or "").strip()

    if not content:
        attachments = getattr(resolved, "attachments", None) or []
        content = (
            f"[{len(attachments)} attachment(s)]" if attachments else "[no content]"
        )

    if len(content) > 200:
        content = content[:197] + "..."

    return (
        '<blockquote class="reply-preview">'
        f'<span class="reply-label">Replying to '
        f"{_escape_html(author_name)}</span>"
        f'<span class="reply-content">{_escape_html(content)}</span>'
        "</blockquote>"
    )


def _safe_embed_color(embed):
    color = _obj_value(embed, "color")
    raw = _obj_value(color, "value")

    if isinstance(raw, int) and 0 <= raw <= 0xFFFFFF:
        return f"#{raw:06x}"

    return "#5865f2"


def _render_embed_html(embed):
    color = _safe_embed_color(embed)
    parts = []
    author = _obj_value(embed, "author")
    author_name = _obj_value(author, "name")

    if author_name:
        parts.append(
            f'<div class="embed-author">{_escape_html(author_name)}</div>'
        )

    title = _obj_value(embed, "title")
    url = _safe_http_url(_obj_value(embed, "url"))

    if title:
        escaped_title = _escape_html(title)

        if url:
            parts.append(
                '<div class="embed-title">'
                f'<a href="{_escape_html(url)}" target="_blank" '
                f'rel="noopener noreferrer">{escaped_title}</a></div>'
            )
        else:
            parts.append(f'<div class="embed-title">{escaped_title}</div>')
    elif url:
        parts.append(
            '<div class="embed-title">'
            f'<a href="{_escape_html(url)}" target="_blank" '
            f'rel="noopener noreferrer">{_escape_html(url)}</a></div>'
        )

    description = _obj_value(embed, "description")

    if description:
        parts.append(
            '<div class="embed-description">'
            f"{_escape_html(description)}</div>"
        )

    fields = _obj_value(embed, "fields") or []

    if fields:
        field_parts = []

        for field in fields:
            name = _obj_value(field, "name") or ""
            value = _obj_value(field, "value") or ""
            field_parts.append(
                '<div class="embed-field">'
                f'<div class="embed-field-name">{_escape_html(name)}</div>'
                f'<div class="embed-field-value">{_escape_html(value)}</div>'
                "</div>"
            )

        parts.append(
            '<div class="embed-fields">' + "".join(field_parts) + "</div>"
        )

    for attribute in ("image", "thumbnail"):
        media = _obj_value(embed, attribute)
        media_url = _safe_http_url(_obj_value(media, "url"))

        if media_url:
            parts.append(
                f'<img class="embed-image" src="{_escape_html(media_url)}" '
                'alt="Embed image" loading="lazy">'
            )

    footer = _obj_value(embed, "footer")
    footer_text = _obj_value(footer, "text")

    if footer_text:
        parts.append(
            f'<div class="embed-footer">{_escape_html(footer_text)}</div>'
        )

    if not parts:
        return ""

    return (
        f'<div class="embed" style="border-left-color:{color}">'
        + "".join(parts)
        + "</div>"
    )


def _render_attachments_html(message):
    attachments = getattr(message, "attachments", None) or []

    if not attachments:
        return ""

    items = []

    for attachment in attachments:
        filename = (
            getattr(attachment, "filename", None)
            or getattr(attachment, "name", None)
            or "attachment"
        )
        filename = str(filename)
        url = _safe_http_url(getattr(attachment, "url", None)) or _safe_http_url(
            getattr(attachment, "proxy_url", None)
        )

        if url is None:
            items.append(
                '<div class="attachment">'
                f'<span class="attachment-name">{_escape_html(filename)}</span>'
                "</div>"
            )
            continue

        content_type = str(getattr(attachment, "content_type", None) or "").lower()
        is_image = content_type.startswith("image/") or filename.lower().endswith(
            TRANSCRIPT_IMAGE_EXTENSIONS
        )
        preview = ""

        if is_image:
            preview = (
                f'<img class="attachment-image" src="{_escape_html(url)}" '
                f'alt="{_escape_html(filename)}" loading="lazy">'
            )

        items.append(
            '<div class="attachment">'
            f'<a href="{_escape_html(url)}" target="_blank" '
            f'rel="noopener noreferrer">{_escape_html(filename)}</a>'
            f"{preview}</div>"
        )

    return '<div class="attachments">' + "".join(items) + "</div>"


def _render_stickers_html(message):
    stickers = getattr(message, "stickers", None) or []

    if not stickers:
        return ""

    items = []

    for sticker in stickers:
        name = getattr(sticker, "name", None) or (
            f"sticker-{getattr(sticker, 'id', 'unknown')}"
        )
        items.append(
            f'<span class="sticker">Sticker: {_escape_html(name)}</span>'
        )

    return '<div class="stickers">' + "".join(items) + "</div>"


def _render_message_html(message):
    author = getattr(message, "author", None)
    display_name = (
        getattr(author, "display_name", None)
        or getattr(author, "name", None)
        or "Unknown"
    )
    username = getattr(author, "name", None)
    is_bot = bool(getattr(author, "bot", False))
    avatar_url = _avatar_url(author)
    message_id = getattr(message, "id", None)

    try:
        element_id = f' id="message-{int(message_id)}"'
    except (TypeError, ValueError):
        element_id = ""

    if avatar_url:
        avatar = (
            f'<img class="avatar" src="{_escape_html(avatar_url)}" '
            f'alt="{_escape_html(display_name)} avatar" loading="lazy">'
        )
    else:
        avatar = (
            '<div class="avatar avatar-fallback" aria-hidden="true">'
            f"{_escape_html(str(display_name)[:1].upper() or '?')}</div>"
        )

    meta_parts = [f'<span class="author">{_escape_html(display_name)}</span>']

    if username and username != display_name:
        meta_parts.append(
            f'<span class="username">@{_escape_html(username)}</span>'
        )

    if is_bot:
        meta_parts.append('<span class="badge">BOT</span>')

    meta_parts.append(
        f'<time class="timestamp">{_escape_html(_format_utc_datetime(getattr(message, "created_at", None)))}</time>'
    )

    parts = [
        f"<article class=\"message\"{element_id}>",
        avatar,
        '<div class="message-body">',
        '<div class="message-meta">' + "".join(meta_parts) + "</div>",
    ]
    reply_html = _render_reply_preview(message)

    if reply_html:
        parts.append(reply_html)

    content = getattr(message, "content", None)

    if content:
        parts.append(f'<div class="content">{_escape_html(content)}</div>')

    embeds = getattr(message, "embeds", None) or []

    for embed in embeds:
        if embed is not None:
            parts.append(_render_embed_html(embed))

    attachments_html = _render_attachments_html(message)

    if attachments_html:
        parts.append(attachments_html)

    stickers_html = _render_stickers_html(message)

    if stickers_html:
        parts.append(stickers_html)

    if not content and not embeds and not attachments_html and not stickers_html:
        parts.append('<div class="content muted">(no content)</div>')

    parts.append("</div></article>")
    return "".join(parts)


def _transcript_metadata_items(
    ticket,
    *,
    guild_name,
    channel_name,
    opener_label,
    claimer_label,
    closer_label,
    generated_at_text,
    generated_by_label,
    message_count,
):
    number = _ticket_number_value(ticket)
    ticket_text = f"#{number:04d}" if number is not None else "Unknown"
    items = [
        ("Guild", guild_name or "Unknown Guild"),
        ("Channel", channel_name or "Unknown Channel"),
        ("Ticket", ticket_text),
        ("Status", getattr(ticket, "status", None) or "unknown"),
    ]
    category_label = getattr(ticket, "category_label", None)

    if category_label:
        items.append(("Category", category_label))

    opener_id = getattr(ticket, "opener_id", None)
    items.append(
        (
            "Opener",
            opener_label
            or (f"User ID {opener_id}" if opener_id is not None else "Unknown"),
        )
    )

    if getattr(ticket, "claimed_by", None) is not None:
        items.append(
            (
                "Claimer",
                claimer_label or f"User ID {ticket.claimed_by}",
            )
        )

    if getattr(ticket, "closed_by", None) is not None:
        items.append(
            (
                "Closer",
                closer_label or f"User ID {ticket.closed_by}",
            )
        )

    subject = getattr(ticket, "subject", None)

    if subject:
        items.append(("Subject", subject))

    details = getattr(ticket, "details", None)

    if details:
        items.append(("Details", details))

    items.append(
        ("Created", _format_utc_datetime(getattr(ticket, "created_at", None)))
    )
    items.append(("Generated", generated_at_text))
    items.append(("Messages", str(message_count)))

    if generated_by_label:
        items.append(("Generated by", generated_by_label))

    return items


def _render_transcript_document_html(
    ticket,
    *,
    blocks,
    guild_name,
    channel_name,
    opener_label,
    claimer_label,
    closer_label,
    generated_at_text,
    generated_by_label,
    message_count,
    truncated,
    omitted_count,
    history_capped,
    max_messages,
):
    number = _ticket_number_value(ticket)
    ticket_text = f"#{number:04d}" if number is not None else "Unknown"
    heading = f"Ticket {ticket_text} Transcript"
    page_title = f"Ticket {ticket_text} Transcript - {guild_name or 'Unknown Guild'}"
    banner = ""

    if truncated:
        notes = []

        if history_capped:
            notes.append(
                f"Message history was capped at the first {int(max_messages)} messages."
            )

        if omitted_count > 0:
            notes.append(
                f"The oldest {int(omitted_count)} message(s) were omitted to "
                "keep this file within the upload size limit."
            )

        if not notes:
            notes.append("Message history was truncated.")

        banner = (
            '<div class="truncation-banner" role="alert">'
            "<strong>History truncated</strong>"
            f"<span>{_escape_html(' '.join(notes))}</span>"
            "</div>"
        )

    metadata_items = _transcript_metadata_items(
        ticket,
        guild_name=guild_name,
        channel_name=channel_name,
        opener_label=opener_label,
        claimer_label=claimer_label,
        closer_label=closer_label,
        generated_at_text=generated_at_text,
        generated_by_label=generated_by_label,
        message_count=message_count,
    )
    metadata_html = (
        '<dl class="metadata">'
        + "".join(
            '<div class="meta-item">'
            f"<dt>{_escape_html(label)}</dt>"
            f"<dd>{_escape_html(value)}</dd>"
            "</div>"
            for label, value in metadata_items
        )
        + "</dl>"
    )
    messages_html = "".join(blocks) or (
        '<p class="empty-state">No messages were included in this transcript.</p>'
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_escape_html(page_title)}</title>\n"
        f"<style>{_TRANSCRIPT_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<main class="transcript">\n'
        '<header class="ticket-header">\n'
        '<div class="header-top">'
        f"<h1>{_escape_html(heading)}</h1>"
        f'<p class="guild-name">{_escape_html(guild_name or "Unknown Guild")}</p>'
        "</div>\n"
        f"{banner}\n"
        f"{metadata_html}\n"
        "</header>\n"
        f'<section class="messages" aria-label="Messages">\n{messages_html}\n</section>\n'
        '<footer class="transcript-footer">'
        f"Exported by <strong>i-GENTIC</strong> &middot; "
        f"{_escape_html(generated_at_text)}"
        "</footer>\n"
        "</main>\n"
        "</body>\n"
        "</html>\n"
    )


def _render_fallback_transcript_html(
    ticket,
    *,
    guild_name,
    channel_name,
    generated_at_text,
    max_bytes,
):
    number = _ticket_number_value(ticket)
    ticket_text = f"#{number:04d}" if number is not None else "Unknown"
    clip_length = 400

    while True:
        def clip(value):
            return str(value or "")[:clip_length]

        notice = (
            "This transcript could not include the message history because the "
            "generated document exceeded the safe upload size limit. The ticket "
            "metadata is preserved below."
        )
        html_text = (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>{_escape_html(ticket_text)} Transcript</title>"
            "<style>body{background:#1e1f22;color:#dbdee1;font-family:sans-serif;"
            "padding:24px;line-height:1.45}.notice{border:1px solid #f0b232;"
            "background:#3b2f1a;padding:12px;border-radius:6px}"
            "dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 16px}"
            "dt{color:#949ba4}dd{margin:0;white-space:pre-wrap}</style></head><body>"
            f"<h1>Ticket {_escape_html(ticket_text)} Transcript</h1>"
            f'<p class="notice">{_escape_html(notice)}</p><dl>'
            f"<dt>Guild</dt><dd>{_escape_html(clip(guild_name))}</dd>"
            f"<dt>Channel</dt><dd>{_escape_html(clip(channel_name))}</dd>"
            f"<dt>Status</dt><dd>{_escape_html(clip(getattr(ticket, 'status', 'unknown')))}</dd>"
            f"<dt>Subject</dt><dd>{_escape_html(clip(getattr(ticket, 'subject', '')))}</dd>"
            f"<dt>Details</dt><dd>{_escape_html(clip(getattr(ticket, 'details', '')))}</dd>"
            f"<dt>Generated</dt><dd>{_escape_html(generated_at_text)}</dd>"
            "</dl><footer>Exported by i-GENTIC</footer></body></html>"
        )

        if len(html_text.encode("utf-8")) <= max_bytes or clip_length <= 40:
            return html_text

        clip_length //= 2


def build_ticket_transcript_html(
    ticket,
    *,
    guild_name,
    channel_name,
    messages,
    truncated=False,
    generated_at=None,
    opener_label=None,
    claimer_label=None,
    closer_label=None,
    generated_by_label=None,
    max_bytes=TRANSCRIPT_MAX_BYTES,
    max_messages=TRANSCRIPT_MAX_MESSAGES,
):
    message_list = list(messages or [])
    generated_at_text = _format_utc_datetime(
        generated_at
        if generated_at is not None
        else datetime.datetime.now(datetime.timezone.utc)
    )
    filename = _transcript_filename(ticket)
    history_capped = bool(truncated)
    max_bytes = int(max_bytes)
    blocks = [_render_message_html(message) for message in message_list]

    def render(kept_blocks, *, kept_count, truncated_flag, omitted_count):
        return _render_transcript_document_html(
            ticket,
            blocks=kept_blocks,
            guild_name=guild_name,
            channel_name=channel_name,
            opener_label=opener_label,
            claimer_label=claimer_label,
            closer_label=closer_label,
            generated_at_text=generated_at_text,
            generated_by_label=generated_by_label,
            message_count=kept_count,
            truncated=truncated_flag,
            omitted_count=omitted_count,
            history_capped=history_capped,
            max_messages=max_messages,
        )

    total_blocks = len(blocks)
    initial_html = render(
        blocks,
        kept_count=total_blocks,
        truncated_flag=history_capped,
        omitted_count=0,
    )
    initial_bytes = initial_html.encode("utf-8")

    if len(initial_bytes) <= max_bytes:
        return TicketTranscriptDocument(
            html=initial_html,
            html_bytes=initial_bytes,
            filename=filename,
            message_count=total_blocks,
            truncated=history_capped,
        )

    low, high = 0, total_blocks
    best = None

    while low <= high:
        drop_count = (low + high) // 2
        candidate_html = render(
            blocks[drop_count:],
            kept_count=total_blocks - drop_count,
            truncated_flag=True,
            omitted_count=drop_count,
        )
        candidate_bytes = candidate_html.encode("utf-8")

        if len(candidate_bytes) <= max_bytes:
            best = (
                candidate_html,
                candidate_bytes,
                total_blocks - drop_count,
                drop_count,
            )
            high = drop_count - 1
        else:
            low = drop_count + 1

    if best is None:
        fallback_html = _render_fallback_transcript_html(
            ticket,
            guild_name=guild_name,
            channel_name=channel_name,
            generated_at_text=generated_at_text,
            max_bytes=max_bytes,
        )
        return TicketTranscriptDocument(
            html=fallback_html,
            html_bytes=fallback_html.encode("utf-8"),
            filename=filename,
            message_count=0,
            truncated=True,
        )

    html_text, html_bytes, kept_count, _ = best
    return TicketTranscriptDocument(
        html=html_text,
        html_bytes=html_bytes,
        filename=filename,
        message_count=kept_count,
        truncated=True,
    )


async def collect_ticket_messages(
    channel, *, max_messages=TRANSCRIPT_MAX_MESSAGES
):
    if max_messages < 0:
        raise ValueError("max_messages must not be negative")

    history_method = getattr(channel, "history", None)

    if not callable(history_method):
        raise AttributeError("ticket channel does not support history")

    history = history_method(
        limit=max_messages + 1, oldest_first=True
    )

    if hasattr(history, "__await__"):
        history = await history

    messages = []

    async for message in history:
        messages.append(message)

    truncated = len(messages) > max_messages

    if truncated:
        messages = messages[:max_messages]

    return messages, truncated


def _embed_from_message(message):
    embeds = getattr(message, "embeds", None)

    if not embeds:
        return None

    try:
        return embeds[0]
    except (IndexError, TypeError):
        return None


async def _interview_submission_for_ticket(ticket):
    if ticket is None:
        return None

    ticket_id = getattr(ticket, "ticket_id", None)

    if ticket_id is None:
        return None

    try:
        return await asyncio.to_thread(
            db.get_submission_by_interview_ticket,
            ticket_id,
            getattr(ticket, "guild_id", None),
        )
    except Exception:
        logger.warning(
            "Could not resolve linked application for interview ticket %s",
            ticket_id,
            exc_info=True,
        )
        return None


def _ticket_control_embed(
    ticket, base_embed=None, *, actor=None, interview_submission=None
):
    description = getattr(base_embed, "description", None) or ""
    number = int(ticket.ticket_number)
    is_interview = interview_submission is not None

    if is_interview:
        base_title = str(getattr(base_embed, "title", None) or "").strip()

        if base_title.endswith(" Closed"):
            base_title = base_title[: -len(" Closed")].rstrip()

        if not base_title:
            base_title = f"Interview Ticket #{number:04d}"
    else:
        base_title = f"Ticket #{number:04d}"

    base_color = (
        getattr(base_embed, "color", None) if is_interview else None
    )

    if ticket.status == "closed":
        title = f"{base_title} Closed"
        color = (
            base_color
            if base_color is not None
            else discord.Color.dark_grey()
        )
        status_value = (
            f"Closed by {getattr(actor, 'mention', actor)}"
            if actor is not None
            else "Closed"
        )
    else:
        title = base_title
        color = (
            base_color if base_color is not None else discord.Color.blurple()
        )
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

    if is_interview:
        footer = getattr(base_embed, "footer", None)
        footer_text = getattr(footer, "text", None)

        if footer_text:
            footer_icon = getattr(footer, "icon_url", None)

            if footer_icon:
                embed.set_footer(text=str(footer_text), icon_url=footer_icon)
            else:
                embed.set_footer(text=str(footer_text))

        for field in getattr(base_embed, "fields", None) or []:
            if getattr(field, "name", None) == "Application Summary":
                value = getattr(field, "value", None)

                if value:
                    embed.add_field(
                        name="Application Summary",
                        value=str(value)[:1024],
                        inline=bool(getattr(field, "inline", False)),
                    )
                break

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


def _guild_pro_entitled(guild_id):
    if guild_id is None:
        return False

    try:
        return bool(db.get_entitlement(guild_id).is_pro)
    except Exception:
        return False


def _pro_required(feature):
    def decorator(callback):
        @functools.wraps(callback)
        async def wrapper(self, interaction, *args, **kwargs):
            guild = getattr(interaction, "guild", None)

            if guild is None:
                await _reply(
                    interaction,
                    "❌ This command can only be used in a server.",
                )
                return None

            if not _guild_pro_entitled(getattr(guild, "id", None)):
                await _reply(
                    interaction, usage_caps.pro_required_message(feature)
                )
                return None

            return await callback(self, interaction, *args, **kwargs)

        return wrapper

    return decorator


async def _reply_rating(interaction, text):
    """Reply ephemerally in guilds and plainly inside DMs."""
    guild = getattr(interaction, "guild", None)

    if guild is not None:
        return await _reply(interaction, text)

    if interaction.response.is_done():
        return await interaction.followup.send(text)

    return await interaction.response.send_message(text)


def _resolve_bot_guild(bot, guild_id):
    if bot is None or guild_id is None:
        return None

    getter = getattr(bot, "get_guild", None)

    if callable(getter):
        try:
            guild = getter(guild_id)
        except Exception:
            guild = None

        if guild is not None:
            return guild

    guild = getattr(bot, "guild", None)

    if guild is not None and getattr(guild, "id", None) == guild_id:
        return guild

    guilds = getattr(bot, "guilds", None)

    if guilds:
        for guild in guilds:
            if getattr(guild, "id", None) == guild_id:
                return guild

    return None


def _parse_embed_color(value):
    text = str(value or "").strip()

    if text.startswith("#"):
        text = text[1:]

    if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
        raise ValueError("invalid hex color")

    return int(text, 16)


def _format_embed_color(value):
    if value is None:
        return None

    return f"#{int(value):06X}"


def _ticket_customization_values(settings, guild_id):
    """Pro customization values, or (None, None, None) on Free/downgrade."""
    if settings is None or not _guild_pro_entitled(guild_id):
        return None, None, None

    embed_color = getattr(settings, "embed_color", None)
    welcome_message = str(
        getattr(settings, "welcome_message", None) or ""
    ).strip() or None
    footer_text = str(getattr(settings, "footer_text", None) or "").strip() or None
    return (
        int(embed_color) if embed_color is not None else None,
        welcome_message,
        footer_text,
    )


def _ticket_embed_color(embed_color):
    if embed_color is None:
        return discord.Color.blurple()

    return discord.Color(int(embed_color))


def _apply_ticket_footer(embed, footer_text):
    if footer_text:
        embed.set_footer(text=str(footer_text)[:FOOTER_TEXT_MAX_LENGTH])

    return embed


def _panel_embed(title, description, settings, guild_id):
    embed_color, _, footer_text = _ticket_customization_values(
        settings, guild_id
    )
    embed = discord.Embed(
        title=str(title)[:256],
        description=str(description)[:4096],
        color=_ticket_embed_color(embed_color),
    )
    return _apply_ticket_footer(embed, footer_text)


def _snippet_name_slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug[:SNIPPET_NAME_MAX_LENGTH].strip("-")


def _format_avg_rating(avg_rating, rating_count):
    if not rating_count or avg_rating is None:
        return "No ratings"

    return f"{float(avg_rating):.2f}/5 ({int(rating_count)} rating(s))"


def _parse_ticket_timestamp(value):
    if not value:
        return None

    try:
        parsed = datetime.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=config.IST)

    return parsed


def _ticket_stats_embed(guild, guild_stats, staff_stats, *, staff=None):
    embed = discord.Embed(
        title="Ticket Statistics", color=discord.Color.blurple()
    )
    embed.add_field(
        name="Open", value=str(int(guild_stats.get("open", 0))), inline=True
    )
    embed.add_field(
        name="Closed", value=str(int(guild_stats.get("closed", 0))), inline=True
    )
    embed.add_field(
        name="Total", value=str(int(guild_stats.get("total", 0))), inline=True
    )
    embed.add_field(
        name="Average Rating",
        value=_format_avg_rating(
            guild_stats.get("avg_rating"), guild_stats.get("rating_count", 0)
        )[:1024],
        inline=True,
    )

    if staff is not None:
        staff_id = getattr(staff, "id", None)
        match = next(
            (item for item in staff_stats if item.user_id == staff_id), None
        )
        label = (
            getattr(staff, "display_name", None) or f"<@{staff_id}>"
        )
        embed.title = f"Ticket Statistics - {label}"[:256]
        embed.add_field(
            name="Staff",
            value=str(getattr(staff, "mention", label))[:1024],
            inline=True,
        )
        embed.add_field(
            name="Claimed",
            value=str(int(match.claimed if match else 0)),
            inline=True,
        )
        embed.add_field(
            name="Closed",
            value=str(int(match.closed if match else 0)),
            inline=True,
        )
        embed.add_field(
            name="Open Claimed",
            value=str(int(match.open if match else 0)),
            inline=True,
        )
        embed.add_field(
            name="Staff Rating",
            value=_format_avg_rating(
                match.avg_rating if match else None,
                match.rating_count if match else 0,
            )[:1024],
            inline=True,
        )
    else:
        lines = []

        for item in staff_stats[:STATS_LEADERBOARD_LIMIT]:
            member = _get_guild_member(guild, item.user_id)
            name = (
                getattr(member, "display_name", None)
                or f"User {item.user_id}"
            )
            line = (
                f"• {str(name)[:40]} - claimed {item.claimed}, closed "
                f"{item.closed}, open {item.open}, rating "
                f"{_format_avg_rating(item.avg_rating, item.rating_count)}"
            )
            lines.append(line[:200])

        if lines:
            leaderboard = "\n".join(lines)

            if len(leaderboard) > 1024:
                leaderboard = leaderboard[:1021] + "..."
        else:
            leaderboard = "No staff activity recorded yet."

        embed.add_field(name="Top Staff", value=leaderboard, inline=False)

    total_chars = len(embed.title or "") + len(embed.description or "")

    for field in embed.fields:
        total_chars += len(field.name or "") + len(field.value or "")

    if total_chars > STATS_EMBED_TOTAL_BUDGET:
        # Keep at least one field within the shared budget if data grows.
        excess = total_chars - STATS_EMBED_TOTAL_BUDGET
        last = embed.fields[-1]
        keep = max(0, len(last.value) - excess)
        last.value = last.value[:keep]

    return embed


async def _ticket_snippet_autocomplete(interaction, current):
    guild = getattr(interaction, "guild", None)

    if guild is None:
        return []

    try:
        if not modules_runtime.is_module_enabled(guild.id, TICKET_MODULE_ID):
            return []

        if not _guild_pro_entitled(guild.id):
            return []

        snippets = await asyncio.to_thread(db.list_ticket_snippets, guild.id)
    except Exception:
        return []

    needle = str(current or "").strip().lower()
    choices = []

    for snippet in snippets:
        if needle and needle not in snippet.name:
            continue

        choices.append(
            app_commands.Choice(
                name=snippet.name[:100], value=snippet.name[:100]
            )
        )

        if len(choices) >= 25:
            break

    return choices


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


def _make_transcript_file(document):
    return discord.File(
        io.BytesIO(document.html_bytes), filename=document.filename
    )


def _transcript_user_label(guild, user_id):
    if user_id is None:
        return None

    member = _get_guild_member(guild, user_id)

    if member is not None:
        name = (
            getattr(member, "display_name", None)
            or getattr(member, "name", None)
            or f"User {user_id}"
        )
        return f"{name} (ID: {user_id})"

    return f"User ID {user_id}"


def _ticket_log_channel(guild, bot, settings):
    channel_id = (
        getattr(settings, "log_channel_id", None)
        if settings is not None
        else None
    )

    if channel_id is None:
        return None, None

    channel = _get_guild_channel(guild, channel_id)

    if channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            channel = getter(channel_id)

    return channel_id, channel


def _transcript_summary_embed(ticket, document, *, title):
    number = _ticket_number_value(ticket)
    ticket_text = f"#{number:04d}" if number is not None else "Unknown"
    embed = discord.Embed(
        title=str(title)[:256],
        color=discord.Color.blurple(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="Ticket", value=ticket_text[:1024], inline=True)
    embed.add_field(
        name="Category",
        value=str(getattr(ticket, "category_label", None) or "None")[:1024],
        inline=True,
    )
    embed.add_field(
        name="Status",
        value=str(getattr(ticket, "status", None) or "unknown")[:1024],
        inline=True,
    )
    embed.add_field(
        name="Subject",
        value=str(getattr(ticket, "subject", None) or "Not provided")[:1024],
        inline=False,
    )
    opener_id = getattr(ticket, "opener_id", None)
    embed.add_field(
        name="Opener",
        value=f"<@{int(opener_id)}>" if opener_id is not None else "Unknown",
        inline=True,
    )
    claimed_by = getattr(ticket, "claimed_by", None)
    embed.add_field(
        name="Claimer",
        value=f"<@{int(claimed_by)}>" if claimed_by is not None else "Unclaimed",
        inline=True,
    )
    closed_by = getattr(ticket, "closed_by", None)
    embed.add_field(
        name="Closer",
        value=f"<@{int(closed_by)}>" if closed_by is not None else "Not closed",
        inline=True,
    )
    message_text = str(int(document.message_count))

    if document.truncated:
        message_text += " (truncated)"

    embed.add_field(
        name="Message count", value=message_text[:1024], inline=True
    )
    embed.add_field(
        name="Truncated",
        value="Yes" if document.truncated else "No",
        inline=True,
    )
    return embed


def _transcript_dm_embed(ticket, document):
    number = _ticket_number_value(ticket)
    title = (
        f"Ticket #{number:04d} Closed"
        if number is not None
        else "Ticket Closed"
    )
    embed = discord.Embed(
        title=title[:256],
        description=(
            "Your ticket has been closed. An HTML copy of the conversation "
            "is attached."
        ),
        color=discord.Color.blurple(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    category_label = getattr(ticket, "category_label", None)

    if category_label:
        embed.add_field(
            name="Category",
            value=str(category_label)[:1024],
            inline=True,
        )

    subject = getattr(ticket, "subject", None)

    if subject:
        embed.add_field(
            name="Subject", value=str(subject)[:1024], inline=False
        )

    message_text = str(int(document.message_count))

    if document.truncated:
        message_text += " (truncated)"

    embed.add_field(
        name="Message count", value=message_text[:1024], inline=True
    )
    embed.add_field(name="Status", value="Closed", inline=True)
    return embed


async def _send_transcript_file(channel, document, embed):
    if channel is None:
        return False, None

    sender = getattr(channel, "send", None)

    if not callable(sender):
        return False, None

    file = _make_transcript_file(document)

    try:
        message = await sender(
            embed=embed,
            file=file,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.warning(
            "Could not send ticket transcript to channel %s: %s",
            getattr(channel, "id", None),
            type(error).__name__,
        )
        return False, None

    return True, getattr(message, "id", None)


async def _fetch_opener_user(guild, bot, user_id):
    member = _get_guild_member(guild, user_id)

    if member is not None:
        return member

    fetcher = getattr(bot, "fetch_user", None)

    if not callable(fetcher):
        return None

    try:
        return await fetcher(user_id)
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.info(
            "Could not fetch ticket opener %s for transcript DM: %s",
            user_id,
            type(error).__name__,
        )
        return None
    except Exception as error:
        logger.warning(
            "Unexpected error fetching ticket opener %s: %s",
            user_id,
            type(error).__name__,
        )
        return None


async def _generate_ticket_transcript_document(
    ticket, guild, channel, *, generated_by=None
):
    if channel is None:
        messages, truncated = [], False
        channel_name = f"channel-{ticket.channel_id}"
    else:
        messages, truncated = await collect_ticket_messages(channel)
        channel_name = (
            getattr(channel, "name", None) or f"channel-{ticket.channel_id}"
        )

    guild_name = (
        getattr(guild, "name", None)
        or f"Guild {getattr(guild, 'id', 'unknown')}"
    )
    return build_ticket_transcript_html(
        ticket,
        guild_name=guild_name,
        channel_name=channel_name,
        messages=messages,
        truncated=truncated,
        generated_at=datetime.datetime.now(datetime.timezone.utc),
        opener_label=_transcript_user_label(guild, ticket.opener_id),
        claimer_label=_transcript_user_label(guild, ticket.claimed_by),
        closer_label=_transcript_user_label(guild, ticket.closed_by),
        generated_by_label=_transcript_user_label(guild, generated_by),
    )


async def _record_ticket_transcript(
    ticket,
    document,
    *,
    trigger_type,
    generated_by=None,
    log_channel_id=None,
    log_message_id=None,
    dm_sent=False,
):
    return await asyncio.to_thread(
        db.create_ticket_transcript,
        ticket.ticket_id,
        ticket.guild_id,
        ticket.channel_id,
        document.message_count,
        truncated=document.truncated,
        generated_by=generated_by,
        trigger_type=trigger_type,
        log_channel_id=log_channel_id,
        log_message_id=log_message_id,
        dm_sent=dm_sent,
    )


def _rating_enabled_for(guild_id, settings):
    if settings is None:
        return False

    if not bool(getattr(settings, "enable_ratings", True)):
        return False

    return _guild_pro_entitled(guild_id)


def _rating_dm_request_embed(ticket):
    number = _ticket_number_value(ticket)
    title = (
        f"Rate Ticket #{number:04d}"
        if number is not None
        else "Rate Your Ticket"
    )
    embed = discord.Embed(
        title=title[:256],
        description=(
            "Your ticket has been closed. How would you rate the support "
            "you received?"
        ),
        color=discord.Color.blurple(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(
        name="How to rate",
        value="Use the 1-5 star buttons below. You can add an optional comment after rating.",
        inline=False,
    )
    return embed


async def _deliver_close_transcript(
    guild,
    bot,
    ticket,
    channel,
    settings,
    *,
    actor,
    trigger_type=TRANSCRIPT_TRIGGER_CLOSE,
):
    log_channel_id, log_channel = _ticket_log_channel(guild, bot, settings)

    try:
        document = await _generate_ticket_transcript_document(
            ticket,
            guild,
            channel,
            generated_by=getattr(actor, "id", None),
        )
    except Exception as error:
        logger.warning(
            "Could not generate close transcript for ticket %s: %s",
            ticket.ticket_id,
            type(error).__name__,
        )
        return (
            False,
            "The HTML transcript could not be generated; the ticket was still closed.",
        )

    log_sent = False
    log_message_id = None
    warning = None

    if log_channel is not None and callable(getattr(log_channel, "send", None)):
        summary = _transcript_summary_embed(
            ticket, document, title="📄 Ticket closed"
        )

        try:
            log_sent, log_message_id = await _send_transcript_file(
                log_channel, document, summary
            )
        except Exception as error:
            logger.warning(
                "Could not post close transcript for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            log_sent, log_message_id = False, None

        if not log_sent:
            warning = (
                "The transcript could not be posted to the ticket log "
                "channel; the ticket was still closed."
            )

    dm_sent = False
    dm_enabled = (
        True
        if settings is None
        else bool(getattr(settings, "dm_transcripts", True))
    )
    rating_view = None

    if _rating_enabled_for(ticket.guild_id, settings) and ticket.rating is None:
        rating_view = _build_rating_view(bot, ticket.ticket_id)

    if dm_enabled or rating_view is not None:
        opener = await _fetch_opener_user(guild, bot, ticket.opener_id)

        if opener is not None:
            sender = getattr(opener, "send", None)

            if callable(sender):
                try:
                    if dm_enabled:
                        dm_embed = _transcript_dm_embed(ticket, document)
                        file = _make_transcript_file(document)
                        send_kwargs = {"embed": dm_embed, "file": file}

                        if rating_view is not None:
                            send_kwargs["view"] = rating_view

                        await sender(**send_kwargs)
                        dm_sent = True
                    elif rating_view is not None:
                        await sender(
                            embed=_rating_dm_request_embed(ticket),
                            view=rating_view,
                        )

                    if rating_view is not None:
                        _install_rating_view(bot, rating_view)
                except (
                    discord.Forbidden,
                    discord.NotFound,
                    discord.HTTPException,
                    AttributeError,
                ) as error:
                    logger.info(
                        "Could not DM close transcript for ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )
                    dm_sent = False
                except Exception as error:
                    logger.warning(
                        "Unexpected error DMing close transcript for ticket "
                        "%s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )
                    dm_sent = False

    try:
        await _record_ticket_transcript(
            ticket,
            document,
            trigger_type=trigger_type,
            generated_by=getattr(actor, "id", None),
            log_channel_id=log_channel_id if log_sent else None,
            log_message_id=log_message_id if log_sent else None,
            dm_sent=dm_sent,
        )
    except Exception as error:
        logger.warning(
            "Could not save close transcript record for ticket %s: %s",
            ticket.ticket_id,
            type(error).__name__,
        )
        record_warning = "The transcript record could not be saved."
        warning = f"{warning} {record_warning}" if warning else record_warning

    return log_sent, warning


async def _deliver_delete_transcript(
    guild, bot, ticket, channel, settings, *, actor
):
    log_channel_id, log_channel = _ticket_log_channel(guild, bot, settings)

    try:
        document = await _generate_ticket_transcript_document(
            ticket,
            guild,
            channel,
            generated_by=getattr(actor, "id", None),
        )
    except Exception as error:
        logger.warning(
            "Could not generate delete transcript for ticket %s: %s",
            ticket.ticket_id,
            type(error).__name__,
        )
        return False

    log_sent = False
    log_message_id = None

    if log_channel is not None and callable(getattr(log_channel, "send", None)):
        summary = _transcript_summary_embed(
            ticket, document, title="🗑️ Ticket deleted"
        )

        try:
            log_sent, log_message_id = await _send_transcript_file(
                log_channel, document, summary
            )
        except Exception as error:
            logger.warning(
                "Could not post delete transcript for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            log_sent, log_message_id = False, None

    try:
        await _record_ticket_transcript(
            ticket,
            document,
            trigger_type=TRANSCRIPT_TRIGGER_DELETE,
            generated_by=getattr(actor, "id", None),
            log_channel_id=log_channel_id if log_sent else None,
            log_message_id=log_message_id if log_sent else None,
            dm_sent=False,
        )
    except Exception as error:
        logger.warning(
            "Could not save delete transcript record for ticket %s: %s",
            ticket.ticket_id,
            type(error).__name__,
        )

    return log_sent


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


async def _maybe_post_triage_suggestion(guild, bot, ticket, settings, channel):
    """Post a KB suggestion for a new ticket, failing silently on any issue."""
    if guild is None or ticket is None or channel is None:
        return False

    if settings is None or not bool(
        getattr(settings, "auto_triage_enabled", False)
    ):
        return False

    if not _guild_pro_entitled(getattr(guild, "id", ticket.guild_id)):
        return False

    subject = str(getattr(ticket, "subject", None) or "").strip()
    details = str(getattr(ticket, "details", None) or "").strip()
    query = "\n".join(part for part in (subject, details) if part).strip()

    if not query:
        return False

    try:
        _, chunk_count = await asyncio.to_thread(
            db.kb_document_counts, guild.id
        )

        if not chunk_count:
            return False

        cap = await asyncio.to_thread(usage_caps.check_guild_cap, guild.id)

        if not cap.allowed:
            return False

        from cogs import knowledge as knowledge_module

        hits = await asyncio.wait_for(
            knowledge_module.retrieve(guild.id, query),
            timeout=TRIAGE_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.debug(
            "Ticket auto-triage timed out for ticket %s",
            getattr(ticket, "ticket_id", None),
        )
        return False
    except Exception as error:
        logger.debug(
            "Ticket auto-triage lookup failed for ticket %s: %s",
            getattr(ticket, "ticket_id", None),
            type(error).__name__,
        )
        return False

    if not hits:
        return False

    try:
        top_score, _chunk_id, doc_id, text = hits[0]
        score = float(top_score)
    except (TypeError, ValueError, IndexError):
        return False

    if score < TRIAGE_MIN_SCORE:
        return False

    try:
        await asyncio.to_thread(
            usage_caps.record_ai_usage, guild.id, "ai.knowledge", 0, 0
        )
    except Exception:
        logger.debug("Could not record ticket auto-triage usage")

    source_title = "Knowledge Base"

    try:
        documents = await asyncio.to_thread(db.kb_get_documents, guild.id)

        for row in documents:
            if row and row[0] == doc_id:
                source_title = str(row[1] if len(row) > 1 else row[0])[:100]
                break
    except Exception:
        pass

    embed = discord.Embed(
        title="Suggested Answer (Auto-Triage)",
        description=str(text or "See the knowledge base for details.")[:1500],
        color=discord.Color.blurple(),
    )
    embed.add_field(name="Source", value=source_title[:1024], inline=True)
    embed.add_field(name="Match", value=f"{score:.0%}", inline=True)
    embed.set_footer(text="Staff will follow up to confirm this answer.")

    try:
        await channel.send(
            embed=embed, allowed_mentions=discord.AllowedMentions.none()
        )
    except Exception as error:
        logger.debug(
            "Could not post auto-triage suggestion for ticket %s: %s",
            getattr(ticket, "ticket_id", None),
            type(error).__name__,
        )
        return False

    return True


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
    custom_color, welcome_message, footer_text = (
        _ticket_customization_values(settings, guild.id)
    )
    default_welcome = (
        f"Welcome {getattr(opener, 'mention', opener)}! A member of "
        f"{getattr(support_role, 'mention', support_role)} will be "
        "with you shortly.\n\nPlease describe your issue in this channel."
    )
    welcome_embed = discord.Embed(
        title=f"Ticket #{ticket_number:04d}",
        description=(welcome_message or default_welcome)[:4096],
        color=_ticket_embed_color(custom_color),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    _apply_ticket_footer(welcome_embed, footer_text)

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

    if ticket is not None:
        await _maybe_post_triage_suggestion(
            guild, bot, ticket, settings, ticket_channel
        )


async def create_interview_ticket(
    guild,
    bot,
    *,
    actor,
    applicant,
    submission_id,
    form_title=None,
    reviewer_role_id=None,
    answers=None,
    before_announce=None,
):
    """Create a private staff-opened interview ticket linked to an application."""
    if guild is None or applicant is None:
        return {
            "ok": False,
            "error": "❌ Could not resolve the server or applicant for this interview.",
        }

    if not modules_runtime.is_module_enabled(guild.id, TICKET_MODULE_ID):
        return {
            "ok": False,
            "error": "❌ The Tickets module is disabled on this server.",
        }

    settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

    if settings is None:
        return {
            "ok": False,
            "error": (
                "❌ Tickets are not configured yet. Ask an admin to run "
                "`/ticket setup` first."
            ),
        }

    category = _get_guild_channel(guild, settings.category_id)

    if category is None:
        return {
            "ok": False,
            "error": (
                "❌ The configured ticket category no longer exists. Ask an "
                "admin to run `/ticket setup`."
            ),
        }

    support_role = (
        _get_guild_role(guild, reviewer_role_id)
        if reviewer_role_id is not None
        else None
    )

    if support_role is None:
        support_role = _get_guild_role(guild, settings.support_role_id)

    if support_role is None:
        return {
            "ok": False,
            "error": (
                "❌ Neither the form reviewer role nor the ticket support role "
                "could be found. Check `/ticket setup` or `/application form config`."
            ),
        }

    me = getattr(guild, "me", None)

    if me is None:
        return {
            "ok": False,
            "error": "❌ I could not resolve my server member. Please try again.",
        }

    panels = await asyncio.to_thread(db.list_ticket_panels, guild.id)
    panel_id = panels[0].panel_id if panels else None

    try:
        ticket_number = await asyncio.to_thread(
            db.increment_ticket_counter, guild.id
        )
    except ValueError:
        return {
            "ok": False,
            "error": (
                "❌ Tickets are not configured yet. Ask an admin to run "
                "`/ticket setup`."
            ),
        }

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
    seen_targets = set()

    for target in (applicant, support_role, actor, me):
        if target is None:
            continue

        target_key = (
            "role" if isinstance(target, discord.Role) else "member",
            getattr(target, "id", id(target)),
        )

        if target_key in seen_targets:
            continue

        seen_targets.add(target_key)
        overwrites[target] = discord.PermissionOverwrite(
            **allowed_permissions
        )

    channel_name = _ticket_channel_name("interview", ticket_number)
    reason = (
        f"Interview ticket for application #{int(submission_id)} "
        f"opened by {getattr(actor, 'display_name', actor)} "
        f"({getattr(actor, 'id', 'unknown')})"
    )[:512]

    try:
        ticket_channel = await category.create_text_channel(
            name=channel_name,
            overwrites=overwrites,
            reason=reason,
        )
    except discord.Forbidden:
        return {
            "ok": False,
            "error": (
                "❌ I could not create the interview channel. Check my Manage "
                "Channels permission and ticket category access."
            ),
        }
    except discord.HTTPException as error:
        logger.warning(
            "Interview channel creation failed for guild %s: %s",
            guild.id,
            type(error).__name__,
        )
        return {
            "ok": False,
            "error": (
                "❌ Discord could not create the interview channel. Please try "
                "again later."
            ),
        }

    subject_raw = f"Application #{int(submission_id)}"

    if form_title:
        subject_raw += f" - {str(form_title).strip()}"

    subject = subject_raw[:SUBJECT_MAX_LENGTH]
    details = (
        f"Interview opened by {getattr(actor, 'display_name', actor)} "
        f"for application #{int(submission_id)}."
    )[:DETAILS_MAX_LENGTH]

    try:
        ticket_id = await asyncio.to_thread(
            db.create_ticket,
            guild.id,
            ticket_number,
            ticket_channel.id,
            panel_id,
            applicant.id,
            category_label="Interview",
            subject=subject,
            details=details,
            support_role_id=getattr(support_role, "id", None),
        )
    except Exception:
        logger.exception(
            "Could not save interview ticket row for guild %s", guild.id
        )

        try:
            await ticket_channel.delete(
                reason="Interview ticket setup save failed"
            )
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass

        return {
            "ok": False,
            "error": (
                "❌ I could not save the interview ticket. Please try again."
            ),
        }

    if callable(before_announce):
        linked = await before_announce(ticket_id)

        if not linked:
            try:
                await asyncio.to_thread(
                    db.close_ticket, ticket_id, getattr(actor, "id", None)
                )
            except Exception:
                logger.debug(
                    "Could not close duplicate interview ticket %s", ticket_id
                )

            try:
                await ticket_channel.delete(
                    reason="Application already linked to another interview ticket"
                )
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass

            return {
                "ok": False,
                "already_linked": True,
                "error": (
                    "ℹ️ An interview ticket is already linked to this "
                    "application."
                ),
            }

    ticket = await asyncio.to_thread(db.get_ticket, ticket_id)
    control_view = TicketControlView(
        ticket_id,
        bot=bot,
        status=getattr(ticket, "status", "open"),
        claimed_by=getattr(ticket, "claimed_by", None),
    )
    custom_color, _, footer_text = _ticket_customization_values(
        settings, guild.id
    )
    applicant_mention = getattr(applicant, "mention", f"<@{applicant.id}>")
    role_mention = getattr(
        support_role, "mention", f"<@&{support_role.id}>"
    )
    welcome_embed = discord.Embed(
        title=f"Interview Ticket #{ticket_number:04d}",
        description=(
            f"Welcome {applicant_mention}! {role_mention} opened this private "
            f"interview channel for **Application #{int(submission_id)}**"
            + (f" (**{form_title}**)." if form_title else ".")
        )[:4096],
        color=_ticket_embed_color(custom_color),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    _apply_ticket_footer(welcome_embed, footer_text)

    if answers:
        preview_lines = []
        used = 0

        for idx, answer in enumerate(answers, start=1):
            prompt_raw = str(
                getattr(answer, "question_snapshot", "") or "Question"
            )
            prompt = discord.utils.escape_markdown(
                " ".join(prompt_raw.split())
            )[:80]
            raw_text = getattr(answer, "answer_text", None)

            if raw_text and str(raw_text).strip():
                val = discord.utils.escape_markdown(
                    " ".join(str(raw_text).split())
                )[:120]
            else:
                val = "*Skipped*"

            pos = int(getattr(answer, "position", idx) or idx)
            line = f"**#{pos}.** {prompt}: {val}"
            extra = len(line) + (1 if preview_lines else 0)

            if used + extra > 980:
                remaining = len(answers) - (idx - 1)
                preview_lines.append(
                    f"*...and {remaining} more answer(s).*"
                )
                break

            preview_lines.append(line)
            used += extra

        if preview_lines:
            welcome_embed.add_field(
                name="Application Summary",
                value="\n".join(preview_lines)[:1024],
                inline=False,
            )

    mention_users = []
    seen_user_ids = set()

    for member in (applicant, actor):
        if member is None:
            continue

        uid = getattr(member, "id", None)

        if uid in seen_user_ids:
            continue

        seen_user_ids.add(uid)
        mention_users.append(member)

    ping_text = f"{applicant_mention} {role_mention}"
    welcome_sent = False

    try:
        await ticket_channel.send(
            content=ping_text,
            embed=welcome_embed,
            view=control_view,
            allowed_mentions=discord.AllowedMentions(
                users=mention_users, roles=[support_role], everyone=False
            ),
        )
        welcome_sent = True
    except (discord.Forbidden, discord.HTTPException) as error:
        logger.warning(
            "Could not post interview welcome for ticket %s: %s",
            ticket_id,
            type(error).__name__,
        )

    if welcome_sent and ticket is not None:
        register_ticket_control_view(bot, ticket, view=control_view)

    await _send_ticket_log(
        guild,
        bot,
        settings.log_channel_id,
        "Interview ticket created",
        actor=actor,
        target=applicant,
        target_label="Applicant",
        ticket_number=ticket_number,
        channel=ticket_channel,
        details=details,
    )

    mention = getattr(ticket_channel, "mention", f"<#{ticket_channel.id}>")
    jump_url = getattr(ticket_channel, "jump_url", None) or (
        f"https://discord.com/channels/{guild.id}/{ticket_channel.id}"
    )
    return {
        "ok": True,
        "ticket": ticket,
        "ticket_id": ticket_id,
        "ticket_number": ticket_number,
        "channel": ticket_channel,
        "channel_mention": mention,
        "jump_url": jump_url,
    }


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


def _message_has_ticket_control(message, ticket_id):
    target_ids = {
        f"ticket_close:{int(ticket_id)}",
        f"ticket_reopen:{int(ticket_id)}",
    }
    view = getattr(message, "view", None)

    for child in getattr(view, "children", None) or []:
        if getattr(child, "custom_id", None) in target_ids:
            return True

    for row in getattr(message, "components", None) or []:
        for child in getattr(row, "children", None) or []:
            if getattr(child, "custom_id", None) in target_ids:
                return True

    return False


async def _find_ticket_control_message(channel, ticket_id):
    if channel is None:
        return None

    history = getattr(channel, "history", None)

    if not callable(history):
        return None

    try:
        iterator = history(limit=100, oldest_first=False)

        async for message in iterator:
            if _message_has_ticket_control(message, ticket_id):
                return message
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.debug(
            "Could not scan ticket history for control message: %s",
            type(error).__name__,
        )
    except Exception as error:
        logger.debug(
            "Unexpected error scanning ticket history: %s",
            type(error).__name__,
        )

    return None


async def _perform_ticket_close(
    guild,
    bot,
    ticket,
    channel,
    settings,
    *,
    actor=None,
    control_message=None,
    control_embed=None,
    control_view=None,
    trigger_type=TRANSCRIPT_TRIGGER_CLOSE,
):
    """Close a ticket, update controls, deliver transcript, and log."""
    actor_id = getattr(actor, "id", None)
    closed = await asyncio.to_thread(
        db.close_ticket, ticket.ticket_id, actor_id
    )
    result = {
        "closed": False,
        "ticket": ticket,
        "original_updated": False,
        "log_handled": False,
        "transcript_warning": None,
    }

    if not closed:
        return result

    if channel is not None:
        opener = _get_guild_member(guild, ticket.opener_id)

        if opener is not None:
            close_reason = (
                f"Ticket closed by "
                f"{getattr(actor, 'display_name', actor)} ({actor_id})"
                if actor is not None
                else "Ticket closed automatically due to inactivity"
            )

            try:
                await channel.set_permissions(
                    opener,
                    view_channel=True,
                    send_messages=False,
                    read_message_history=True,
                    attach_files=True,
                    reason=close_reason[:512],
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

    updated_ticket = await asyncio.to_thread(db.get_ticket, ticket.ticket_id)

    if updated_ticket is not None:
        ticket = updated_ticket

    new_view = TicketControlView(
        ticket.ticket_id,
        bot=bot,
        status="closed",
        claimed_by=ticket.claimed_by,
    )
    interview_submission = await _interview_submission_for_ticket(ticket)
    closed_embed = _ticket_control_embed(
        ticket,
        control_embed,
        actor=actor,
        interview_submission=interview_submission,
    )
    original_updated = False

    if control_message is not None:
        editor = getattr(control_message, "edit", None)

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

    _install_control_view(bot, new_view, old_view=control_view)

    log_handled = False
    transcript_warning = None

    try:
        log_handled, transcript_warning = await _deliver_close_transcript(
            guild,
            bot,
            ticket,
            channel,
            settings,
            actor=actor,
            trigger_type=trigger_type,
        )
    except Exception as error:
        logger.warning(
            "Could not deliver close transcript for ticket %s: %s",
            ticket.ticket_id,
            type(error).__name__,
        )
        transcript_warning = (
            "The HTML transcript could not be delivered; the ticket was "
            "still closed."
        )

    if not log_handled:
        opener = _get_guild_member(guild, ticket.opener_id)
        fallback_details = (
            f"Closed by {getattr(actor, 'display_name', actor)}"
            if actor is not None
            else "Closed automatically due to inactivity"
        )

        try:
            await _send_ticket_log(
                guild,
                bot,
                settings.log_channel_id if settings is not None else None,
                "Ticket closed",
                actor=actor,
                target=opener,
                ticket_number=ticket.ticket_number,
                channel=channel,
                details=fallback_details,
            )
        except Exception as error:
            logger.warning(
                "Could not write fallback close log for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )

    result.update(
        {
            "closed": True,
            "ticket": ticket,
            "original_updated": original_updated,
            "log_handled": log_handled,
            "transcript_warning": transcript_warning,
        }
    )
    return result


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

        bot = self._resolve_bot(interaction)
        channel = _ticket_channel(interaction, guild, bot, ticket)
        result = await _perform_ticket_close(
            guild,
            bot,
            ticket,
            channel,
            settings,
            actor=actor,
            control_message=self.control_message,
            control_embed=self.control_embed,
            control_view=self.control_view,
            trigger_type=TRANSCRIPT_TRIGGER_CLOSE,
        )

        if not result["closed"]:
            await _edit_ephemeral(
                interaction, "ℹ️ This ticket is already closed."
            )
            return

        closed_ticket = result["ticket"]

        if result["original_updated"]:
            message = f"✅ Ticket #{closed_ticket.ticket_number:04d} is now closed."
        else:
            message = (
                f"✅ Ticket #{closed_ticket.ticket_number:04d} is now closed. "
                "The original control message could not be updated."
            )

        if result["transcript_warning"]:
            message += f"\n\n⚠️ {result['transcript_warning']}"

        await _edit_ephemeral(interaction, message)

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
        interview_submission = await _interview_submission_for_ticket(current)
        embed = _ticket_control_embed(
            current,
            _embed_from_message(getattr(interaction, "message", None)),
            interview_submission=interview_submission,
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
        interview_submission = await _interview_submission_for_ticket(current)
        embed = _ticket_control_embed(
            current,
            _embed_from_message(getattr(interaction, "message", None)),
            interview_submission=interview_submission,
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

        deletion_log_sent = False

        try:
            latest_transcript = await asyncio.to_thread(
                db.get_latest_ticket_transcript, ticket.ticket_id
            )
            needs_transcript = (
                ticket.status == "open" or latest_transcript is None
            )

            if needs_transcript:
                deletion_log_sent = await _deliver_delete_transcript(
                    guild, bot, ticket, channel, settings, actor=actor
                )
        except Exception as error:
            logger.warning(
                "Could not prepare delete transcript for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            deletion_log_sent = False

        if not deletion_log_sent:
            try:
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
            except Exception as error:
                logger.warning(
                    "Could not write fallback delete log for ticket %s: %s",
                    ticket.ticket_id,
                    type(error).__name__,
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


async def _log_ticket_rating_event(
    bot, interaction, ticket, action, details
):
    try:
        bot = bot or getattr(interaction, "client", None)
        guild = getattr(interaction, "guild", None) or _resolve_bot_guild(
            bot, ticket.guild_id
        )
        settings = await asyncio.to_thread(
            db.get_ticket_settings, ticket.guild_id
        )

        if settings is None or getattr(settings, "log_channel_id", None) is None:
            return False

        channel = (
            _get_guild_channel(guild, ticket.channel_id)
            if guild is not None
            else None
        )
        opener = (
            _get_guild_member(guild, ticket.opener_id)
            if guild is not None
            else None
        )
        return await _send_ticket_log(
            guild,
            bot,
            settings.log_channel_id,
            action,
            actor=getattr(interaction, "user", None),
            target=opener,
            target_label="Opener",
            ticket_number=ticket.ticket_number,
            channel=channel,
            details=details,
        )
    except Exception as error:
        logger.debug(
            "Could not log ticket rating event for ticket %s: %s",
            getattr(ticket, "ticket_id", None),
            type(error).__name__,
        )
        return False


class TicketRatingCommentModal(discord.ui.Modal):
    """Optional opener comment attached after a star rating."""

    def __init__(self, ticket_id, *, bot=None):
        super().__init__(
            title="Ticket Rating Comment"[:MODAL_LABEL_MAX_LENGTH]
        )
        self.ticket_id = int(ticket_id)
        self.bot = bot
        self.comment = discord.ui.TextInput(
            label="Comment (optional)"[:MODAL_LABEL_MAX_LENGTH],
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=RATING_FEEDBACK_MAX_LENGTH,
        )
        self.add_item(self.comment)

    async def on_submit(self, interaction):
        feedback = str(self.comment.value or "").strip()[
            :RATING_FEEDBACK_MAX_LENGTH
        ]
        ticket = await asyncio.to_thread(db.get_ticket, self.ticket_id)

        if ticket is None:
            await _reply_rating(interaction, "❌ Ticket not found.")
            return

        if getattr(interaction.user, "id", None) != ticket.opener_id:
            await _reply_rating(
                interaction,
                "❌ Only the ticket opener can comment on this ticket.",
            )
            return

        saved = await asyncio.to_thread(
            db.save_ticket_rating_feedback, ticket.ticket_id, feedback
        )

        if not saved:
            await _reply_rating(
                interaction, "❌ Could not save your rating comment."
            )
            return

        await _log_ticket_rating_event(
            self.bot or getattr(interaction, "client", None),
            interaction,
            ticket,
            "Ticket rating comment",
            feedback or "(empty comment)",
        )
        await _reply_rating(
            interaction, "✅ Thanks! Your rating comment was saved."
        )


class TicketRatingView(discord.ui.View):
    """Persistent 1-5 star rating prompt sent to the ticket opener."""

    def __init__(self, ticket_id, *, bot=None):
        super().__init__(timeout=None)
        self.ticket_id = int(ticket_id)
        self.bot = bot
        self.rating_buttons = []
        self.comment_button = None

        for score in range(1, 6):
            button = discord.ui.Button(
                label=str(score),
                emoji="⭐",
                style=discord.ButtonStyle.secondary,
                custom_id=f"ticket_rate:{self.ticket_id}:{score}",
            )
            button.callback = functools.partial(
                self._rate_callback, score=score
            )
            self.add_item(button)
            self.rating_buttons.append(button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    def disable_rating_buttons(self):
        for button in self.rating_buttons:
            button.disabled = True

    def add_comment_button(self):
        if self.comment_button is not None:
            return self.comment_button

        button = discord.ui.Button(
            label="Add Comment",
            style=discord.ButtonStyle.secondary,
            custom_id=f"ticket_rate_note:{self.ticket_id}",
        )
        button.callback = self._comment_callback
        self.comment_button = button
        self.add_item(button)
        return button

    async def _rate_callback(self, interaction, *, score):
        ticket = await asyncio.to_thread(db.get_ticket, self.ticket_id)

        if ticket is None:
            await _reply_rating(interaction, "❌ Ticket not found.")
            return

        if getattr(interaction.user, "id", None) != ticket.opener_id:
            await _reply_rating(
                interaction,
                "❌ Only the ticket opener can rate this ticket.",
            )
            return

        if ticket.rating is not None:
            await _reply_rating(
                interaction, "ℹ️ This ticket has already been rated."
            )
            return

        saved = await asyncio.to_thread(
            db.save_ticket_rating, ticket.ticket_id, score
        )

        if not saved:
            await _reply_rating(
                interaction, "ℹ️ This ticket has already been rated."
            )
            return

        self.disable_rating_buttons()
        self.add_comment_button()
        responded = False

        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=self)
                responded = True
        except Exception:
            responded = False

        if not responded:
            message = getattr(interaction, "message", None)
            editor = getattr(message, "edit", None)

            if callable(editor):
                try:
                    await editor(view=self)
                    responded = True
                except Exception:
                    responded = False

        if not responded:
            await _reply_rating(
                interaction,
                f"✅ Thanks! You rated this ticket {score}/5.",
            )

        refreshed = (
            await asyncio.to_thread(db.get_ticket, ticket.ticket_id) or ticket
        )
        await _log_ticket_rating_event(
            self._resolve_bot(interaction),
            interaction,
            refreshed,
            "Ticket rated",
            f"Rating: {score}/5",
        )

    async def _comment_callback(self, interaction):
        ticket = await asyncio.to_thread(db.get_ticket, self.ticket_id)

        if ticket is None:
            await _reply_rating(interaction, "❌ Ticket not found.")
            return

        if getattr(interaction.user, "id", None) != ticket.opener_id:
            await _reply_rating(
                interaction,
                "❌ Only the ticket opener can comment on this ticket.",
            )
            return

        if ticket.rating is None:
            await _reply_rating(
                interaction, "❌ Please rate this ticket first."
            )
            return

        if interaction.response.is_done():
            return

        await interaction.response.send_modal(
            TicketRatingCommentModal(
                self.ticket_id, bot=self._resolve_bot(interaction)
            )
        )


def _install_rating_view(bot, view, *, old_view=None):
    if bot is None:
        return view

    cache = _view_cache(bot, "_ticket_rating_views")
    old_view = old_view or cache.get(view.ticket_id)
    cache[view.ticket_id] = view

    if old_view is not None and old_view is not view:
        try:
            old_view.stop()
        except Exception:
            logger.debug(
                "Could not stop previous ticket rating view %s",
                view.ticket_id,
            )

    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def _build_rating_view(bot, ticket_id):
    return TicketRatingView(ticket_id, bot=bot)


def register_ticket_rating_view(bot, ticket_id):
    if bot is None:
        return None

    cache = _view_cache(bot, "_ticket_rating_views")
    existing = cache.get(int(ticket_id))

    if existing is not None:
        return existing

    view = TicketRatingView(int(ticket_id), bot=bot)
    return _install_rating_view(bot, view)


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

    settings = await asyncio.to_thread(
        db.get_ticket_settings, panel.guild_id
    )
    embed = _panel_embed(
        panel.title, panel.description, settings, panel.guild_id
    )
    view = _build_ticket_panel_view(
        panel, categories=categories, bot=bot
    )

    try:
        await message.edit(embed=embed, view=view)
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

    closed_unrated = await asyncio.to_thread(db.list_closed_unrated_tickets)
    settings_cache = {}

    for ticket in closed_unrated:
        if ticket.guild_id not in settings_cache:
            settings_cache[ticket.guild_id] = await asyncio.to_thread(
                db.get_ticket_settings, ticket.guild_id
            )

        settings = settings_cache[ticket.guild_id]

        if not _rating_enabled_for(ticket.guild_id, settings):
            continue

        try:
            view = register_ticket_rating_view(bot, ticket.ticket_id)

            if view is not None:
                registered += 1
        except Exception:
            logger.exception(
                "Could not restore ticket rating view %s", ticket.ticket_id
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
    snippet_group = app_commands.Group(
        name="snippet",
        description="Manage and send saved staff ticket snippets.",
        parent=ticket_group,
    )

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self._start_auto_close_loop()

    async def cog_unload(self):
        try:
            self.auto_close_loop.cancel()
        except Exception:
            logger.debug("Could not cancel ticket auto-close loop")

    def _start_auto_close_loop(self):
        if self.auto_close_loop.is_running():
            return False

        try:
            self.auto_close_loop.start()
        except RuntimeError:
            return False

        return True

    @commands.Cog.listener()
    async def on_ready(self):
        self._start_auto_close_loop()

    @tasks.loop(minutes=AUTO_CLOSE_CHECK_MINUTES)
    async def auto_close_loop(self):
        try:
            await self.process_inactivity()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Ticket inactivity auto-close loop failed")

    @auto_close_loop.before_loop
    async def before_auto_close_loop(self):
        waiter = getattr(self.bot, "wait_until_ready", None)

        if not callable(waiter):
            return

        try:
            await waiter()
        except RuntimeError:
            # Offline extension preload has no gateway session yet; on_ready
            # starts the loop again once the bot logs in.
            self.auto_close_loop.stop()

    @commands.Cog.listener()
    async def on_message(self, message):
        author = getattr(message, "author", None)

        if (
            author is None
            or getattr(author, "bot", False)
            or getattr(message, "webhook_id", None)
        ):
            return

        guild = getattr(message, "guild", None)

        if guild is None:
            return

        channel = getattr(message, "channel", None)
        channel_id = getattr(channel, "id", None)

        if channel_id is None:
            return

        if not modules_runtime.is_module_enabled(guild.id, TICKET_MODULE_ID):
            return

        try:
            ticket = await asyncio.to_thread(
                db.get_ticket_by_channel, channel_id
            )
        except Exception:
            return

        if (
            ticket is None
            or ticket.guild_id != guild.id
            or ticket.status != "open"
        ):
            return

        try:
            await asyncio.to_thread(
                db.touch_ticket_activity, ticket.ticket_id
            )
        except Exception as error:
            logger.debug(
                "Could not record ticket activity for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )

    async def process_inactivity(self, now=None):
        """Warn or auto-close idle open tickets; isolate each ticket."""
        summary = {"warned": 0, "closed": 0, "failed": 0}

        if now is None:
            now = datetime.datetime.now(datetime.timezone.utc)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=config.IST)

        try:
            tickets = await asyncio.to_thread(
                db.list_open_tickets_for_autoclose
            )
        except Exception as error:
            logger.warning(
                "Could not list tickets for auto-close: %s",
                type(error).__name__,
            )
            return summary

        settings_cache = {}
        pro_cache = {}
        module_cache = {}

        for ticket in tickets:
            try:
                guild_id = ticket.guild_id

                if guild_id not in module_cache:
                    module_cache[guild_id] = modules_runtime.is_module_enabled(
                        guild_id, TICKET_MODULE_ID
                    )

                if not module_cache[guild_id]:
                    continue

                if guild_id not in pro_cache:
                    pro_cache[guild_id] = _guild_pro_entitled(guild_id)

                if not pro_cache[guild_id]:
                    continue

                if guild_id not in settings_cache:
                    settings_cache[guild_id] = await asyncio.to_thread(
                        db.get_ticket_settings, guild_id
                    )

                settings = settings_cache[guild_id]

                if settings is None:
                    continue

                hours = int(getattr(settings, "auto_close_hours", 0) or 0)

                if hours <= 0:
                    continue

                warn_hours = int(
                    getattr(settings, "auto_close_warn_hours", 0) or 0
                )
                baseline = _parse_ticket_timestamp(
                    ticket.last_activity_at
                ) or _parse_ticket_timestamp(ticket.created_at)

                if baseline is None:
                    continue

                idle_seconds = (now - baseline).total_seconds()

                if idle_seconds < 0:
                    idle_seconds = 0

                idle_hours = idle_seconds / 3600.0
                warn_threshold = (
                    hours - warn_hours if warn_hours > 0 else None
                )

                if idle_hours < hours and not (
                    warn_threshold is not None
                    and idle_hours >= warn_threshold
                    and not ticket.inactivity_warned_at
                ):
                    continue

                guild = _resolve_bot_guild(self.bot, guild_id)

                if guild is None:
                    continue

                channel = _get_guild_channel(guild, ticket.channel_id)

                if channel is None or getattr(channel, "deleted", False):
                    continue

                if idle_hours >= hours:
                    control_message = await _find_ticket_control_message(
                        channel, ticket.ticket_id
                    )
                    control_embed = (
                        _embed_from_message(control_message)
                        if control_message is not None
                        else None
                    )
                    close_result = await _perform_ticket_close(
                        guild,
                        self.bot,
                        ticket,
                        channel,
                        settings,
                        actor=None,
                        control_message=control_message,
                        control_embed=control_embed,
                        trigger_type=TRANSCRIPT_TRIGGER_AUTO_CLOSE,
                    )

                    if close_result["closed"]:
                        summary["closed"] += 1
                else:
                    opener = _get_guild_member(guild, ticket.opener_id)
                    mention = getattr(
                        opener, "mention", f"<@{int(ticket.opener_id)}>"
                    )
                    remaining = max(0.0, hours - idle_hours)
                    content = (
                        f"⏰ {mention}, this ticket has been inactive for "
                        f"{idle_hours:.1f} hour(s). It will be closed "
                        f"automatically in about {remaining:.1f} hour(s) "
                        "unless there is new activity."
                    )
                    mention_users = [opener] if opener is not None else []

                    try:
                        await channel.send(
                            content=content,
                            allowed_mentions=discord.AllowedMentions(
                                users=mention_users,
                                roles=[],
                                everyone=False,
                            ),
                        )
                    except (
                        discord.Forbidden,
                        discord.NotFound,
                        discord.HTTPException,
                        AttributeError,
                    ) as error:
                        logger.warning(
                            "Could not send inactivity warning for ticket "
                            "%s: %s",
                            ticket.ticket_id,
                            type(error).__name__,
                        )
                        continue

                    await asyncio.to_thread(
                        db.mark_ticket_inactivity_warned, ticket.ticket_id
                    )
                    summary["warned"] += 1
            except Exception as error:
                summary["failed"] += 1
                logger.warning(
                    "Ticket inactivity processing failed for ticket %s: %s",
                    getattr(ticket, "ticket_id", None),
                    type(error).__name__,
                )

        return summary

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
        dm_transcripts="DM a transcript copy to the opener when a ticket closes.",
    )
    async def setup(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel,
        support_role: discord.Role,
        log_channel: Optional[discord.TextChannel] = None,
        max_open_per_user: Optional[app_commands.Range[int, 1, 10]] = None,
        dm_transcripts: Optional[bool] = None,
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

        if dm_transcripts is None:
            resolved_dm_transcripts = (
                bool(existing.dm_transcripts)
                if existing is not None
                else True
            )
        else:
            resolved_dm_transcripts = bool(dm_transcripts)

        settings = db.TicketSettings(
            guild_id=guild.id,
            category_id=category.id,
            support_role_id=support_role.id,
            log_channel_id=getattr(log_channel, "id", None),
            max_open_per_user=resolved_max_open,
            dm_transcripts=resolved_dm_transcripts,
        )
        await asyncio.to_thread(db.save_ticket_settings, settings)
        log_text = (
            f" Logs will be sent to {getattr(log_channel, 'mention', log_channel)}."
            if log_channel is not None
            else ""
        )
        dm_text = "On" if resolved_dm_transcripts else "Off"
        await _reply(
            interaction,
            f"✅ Ticket settings saved. Category: "
            f"**{getattr(category, 'name', category.id)}**; support role: "
            f"{getattr(support_role, 'mention', support_role)}; max open "
            f"tickets per user: **{resolved_max_open}**; transcript DMs: "
            f"**{dm_text}**.{log_text}",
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
        embed = _panel_embed(title, description, settings, guild.id)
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

    @ticket_group.command(
        name="transcript",
        description="Export this ticket channel as an HTML transcript.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @app_commands.describe(
        post_to_log="Also post a copy to the configured ticket log channel."
    )
    async def transcript(
        self,
        interaction: discord.Interaction,
        post_to_log: bool = False,
    ):
        context = await self._ticket_command_context(interaction)

        if context is None:
            return

        channel, ticket, settings = context
        guild = interaction.guild
        actor = interaction.user
        await interaction.response.defer(ephemeral=True)

        try:
            document = await _generate_ticket_transcript_document(
                ticket, guild, channel, generated_by=getattr(actor, "id", None)
            )
        except Exception as error:
            logger.warning(
                "Could not generate manual transcript for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ Could not generate the transcript for this ticket. Please "
                "try again later.",
            )
            return

        number = _ticket_number_value(ticket)
        ticket_text = f"#{number:04d}" if number is not None else "Unknown"
        summary = _transcript_summary_embed(
            ticket, document, title="📄 Ticket Transcript"
        )
        text = (
            f"📄 Transcript for ticket {ticket_text} generated "
            f"({document.message_count} message(s)"
            f"{', truncated' if document.truncated else ''})."
        )
        log_channel_id = None
        log_message_id = None

        if post_to_log:
            configured_log_id, log_channel = _ticket_log_channel(
                guild, self.bot, settings
            )

            if configured_log_id is None:
                text += (
                    " No ticket log channel is configured, so no copy was "
                    "posted there."
                )
            elif log_channel is None or not callable(
                getattr(log_channel, "send", None)
            ):
                text += (
                    " The configured ticket log channel is not accessible, "
                    "so no copy was posted there."
                )
            else:
                log_sent = False

                try:
                    log_sent, log_message_id = await _send_transcript_file(
                        log_channel, document, summary
                    )
                except Exception as error:
                    logger.warning(
                        "Could not post manual transcript for ticket %s: %s",
                        ticket.ticket_id,
                        type(error).__name__,
                    )
                    log_sent, log_message_id = False, None

                if log_sent:
                    log_channel_id = configured_log_id
                    log_mention = getattr(
                        log_channel,
                        "mention",
                        f"<#{configured_log_id}>",
                    )
                    text += f" A copy was also posted to {log_mention}."
                else:
                    text += (
                        " The transcript could not be posted to the ticket "
                        "log channel."
                    )

        try:
            await _record_ticket_transcript(
                ticket,
                document,
                trigger_type=TRANSCRIPT_TRIGGER_MANUAL,
                generated_by=getattr(actor, "id", None),
                log_channel_id=log_channel_id,
                log_message_id=log_message_id,
                dm_sent=False,
            )
        except Exception as error:
            logger.warning(
                "Could not save manual transcript record for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )
            text += " The transcript record could not be saved."

        try:
            await interaction.followup.send(
                text,
                embed=summary,
                file=_make_transcript_file(document),
                ephemeral=True,
            )
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
            AttributeError,
        ) as error:
            logger.warning(
                "Could not send manual transcript for ticket %s: %s",
                ticket.ticket_id,
                type(error).__name__,
            )

    @ticket_group.command(
        name="customize",
        description="Customize Pro ticket embeds, welcome text, and ratings.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @_pro_required("Ticket customization")
    @app_commands.describe(
        embed_color="Custom embed color as #RRGGBB or RRGGBB.",
        welcome_message="Custom welcome message for new tickets (max 1000 chars).",
        footer_text="Custom embed footer text (max 200 chars).",
        enable_ratings="Enable or disable close rating requests.",
        reset_color="Reset the embed color to the default.",
        reset_welcome="Reset the welcome message to the default.",
        reset_footer="Reset the footer text to the default.",
    )
    async def customize(
        self,
        interaction: discord.Interaction,
        embed_color: Optional[str] = None,
        welcome_message: Optional[str] = None,
        footer_text: Optional[str] = None,
        enable_ratings: Optional[bool] = None,
        reset_color: bool = False,
        reset_welcome: bool = False,
        reset_footer: bool = False,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if settings is None:
            await _reply(
                interaction,
                "❌ Configure tickets first with `/ticket setup`.",
            )
            return

        updates = {}
        changes = []

        if reset_color:
            updates["embed_color"] = None
            changes.append("embed color reset")
        elif embed_color is not None:
            try:
                parsed_color = _parse_embed_color(embed_color)
            except ValueError:
                await _reply(
                    interaction,
                    "❌ Embed color must be a hex color like `#5865F2`.",
                )
                return

            updates["embed_color"] = parsed_color
            changes.append(
                f"embed color set to `{_format_embed_color(parsed_color)}`"
            )

        if reset_welcome:
            updates["welcome_message"] = None
            changes.append("welcome message reset")
        elif welcome_message is not None:
            cleaned_welcome = str(welcome_message).strip()

            if not cleaned_welcome:
                await _reply(
                    interaction,
                    "❌ Welcome message cannot be empty. Use `reset_welcome`.",
                )
                return

            if len(cleaned_welcome) > WELCOME_MESSAGE_MAX_LENGTH:
                await _reply(
                    interaction,
                    "❌ Welcome message must be "
                    f"{WELCOME_MESSAGE_MAX_LENGTH} characters or fewer.",
                )
                return

            updates["welcome_message"] = cleaned_welcome
            changes.append("welcome message updated")

        if reset_footer:
            updates["footer_text"] = None
            changes.append("footer text reset")
        elif footer_text is not None:
            cleaned_footer = str(footer_text).strip()

            if not cleaned_footer:
                await _reply(
                    interaction,
                    "❌ Footer text cannot be empty. Use `reset_footer`.",
                )
                return

            if len(cleaned_footer) > FOOTER_TEXT_MAX_LENGTH:
                await _reply(
                    interaction,
                    "❌ Footer text must be "
                    f"{FOOTER_TEXT_MAX_LENGTH} characters or fewer.",
                )
                return

            updates["footer_text"] = cleaned_footer
            changes.append("footer text updated")

        if enable_ratings is not None:
            updates["enable_ratings"] = bool(enable_ratings)
            changes.append(
                "close ratings "
                + ("enabled" if enable_ratings else "disabled")
            )

        if not updates:
            color_text = _format_embed_color(settings.embed_color) or "Default"
            welcome_state = "Custom" if settings.welcome_message else "Default"
            footer_state = "Custom" if settings.footer_text else "Default"
            ratings_state = "On" if settings.enable_ratings else "Off"
            await _reply(
                interaction,
                "ℹ️ Ticket customization: embed color "
                f"**{color_text}**, welcome **{welcome_state}**, footer "
                f"**{footer_state}**, close ratings **{ratings_state}**.",
            )
            return

        await asyncio.to_thread(
            db.update_ticket_customization, guild.id, **updates
        )
        refreshed = 0
        panel_ids = await asyncio.to_thread(
            lambda: [
                panel.panel_id
                for panel in db.list_ticket_panels(guild.id)
            ]
        )

        for panel_id in panel_ids:
            if await _refresh_live_panel_message(guild, self.bot, panel_id):
                refreshed += 1

        text = "✅ Ticket customization updated: " + ", ".join(changes) + "."

        if refreshed:
            text += f" Refreshed live panel embeds: **{refreshed}**."
        elif panel_ids:
            text += (
                " Some live panel embeds could not be refreshed; check my "
                "permissions."
            )

        await _reply(interaction, text)

    @ticket_group.command(
        name="autoclose",
        description="Set Pro inactivity auto-close hours and warning window.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @_pro_required("Inactivity auto-close")
    @app_commands.describe(
        hours="Inactivity hours before auto-close (0 disables, max 720).",
        warn_hours="Hours before close to warn the opener (0 disables, max 168).",
    )
    async def autoclose(
        self,
        interaction: discord.Interaction,
        hours: app_commands.Range[int, 0, 720],
        warn_hours: Optional[app_commands.Range[int, 0, 168]] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if settings is None:
            await _reply(
                interaction,
                "❌ Configure tickets first with `/ticket setup`.",
            )
            return

        hours = int(hours)

        if hours < 0 or hours > AUTO_CLOSE_HOURS_MAX:
            await _reply(
                interaction,
                f"❌ Auto-close hours must be between 0 and {AUTO_CLOSE_HOURS_MAX}.",
            )
            return

        if warn_hours is not None:
            warn_value = int(warn_hours)

            if warn_value < 0 or warn_value > AUTO_CLOSE_WARN_HOURS_MAX:
                await _reply(
                    interaction,
                    "❌ Warning hours must be between 0 and "
                    f"{AUTO_CLOSE_WARN_HOURS_MAX}.",
                )
                return
        else:
            warn_value = None

        if hours == 0:
            if warn_value is not None and warn_value > 0:
                await _reply(
                    interaction,
                    "❌ Warning hours cannot be used when auto-close is "
                    "disabled (hours=0).",
                )
                return

            resolved_warn = 0
        elif warn_value is not None:
            if warn_value > 0 and warn_value >= hours:
                await _reply(
                    interaction,
                    "❌ Warning hours must be less than auto-close hours.",
                )
                return

            resolved_warn = warn_value
        else:
            existing_warn = int(
                getattr(settings, "auto_close_warn_hours", 0) or 0
            )
            resolved_warn = existing_warn if 0 < existing_warn < hours else 0

        await asyncio.to_thread(
            db.update_ticket_autoclose, guild.id, hours, resolved_warn
        )

        if hours == 0:
            text = "✅ Inactivity auto-close is now **disabled**."
        else:
            text = f"✅ Inactivity auto-close set to **{hours} hour(s)**."

            if resolved_warn > 0:
                text += (
                    f" The opener will be warned **{resolved_warn} hour(s)** "
                    "before closing."
                )
            else:
                text += " No warning will be sent."

        await _reply(interaction, text)

    @ticket_group.command(
        name="stats",
        description="Show ticket totals and staff performance statistics.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_pro_required("Ticket statistics")
    @app_commands.describe(
        staff="Optional staff member to show a single summary for."
    )
    async def stats(
        self,
        interaction: discord.Interaction,
        staff: Optional[discord.Member] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        actor = interaction.user

        if not (
            _has_permission(actor, "manage_guild")
            or _is_ticket_staff(actor, settings)
        ):
            await _reply(
                interaction,
                "❌ Only ticket staff can view ticket statistics.",
            )
            return

        guild_stats = await asyncio.to_thread(
            db.get_ticket_guild_stats, guild.id
        )
        staff_stats = await asyncio.to_thread(
            db.get_ticket_staff_stats, guild.id
        )
        embed = _ticket_stats_embed(
            guild, guild_stats, staff_stats, staff=staff
        )
        await _reply(interaction, embed=embed)

    @ticket_group.command(
        name="triage",
        description="Toggle Pro AI knowledge base auto-triage on new tickets.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @_pro_required("AI ticket auto-triage")
    @app_commands.describe(
        enabled="Enable or disable KB suggested answers on new tickets."
    )
    async def triage(self, interaction: discord.Interaction, enabled: bool):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)

        if settings is None:
            await _reply(
                interaction,
                "❌ Configure tickets first with `/ticket setup`.",
            )
            return

        await asyncio.to_thread(
            db.set_ticket_triage_enabled, guild.id, bool(enabled)
        )
        state_text = "enabled" if enabled else "disabled"
        text = f"✅ AI auto-triage is now **{state_text}**."

        if enabled:
            text += (
                " New tickets with a subject or details will receive a "
                "compact suggested answer from the server knowledge base "
                "when a confident match is found."
            )

        await _reply(interaction, text)

    @snippet_group.command(
        name="add", description="Save or update a Pro staff ticket snippet."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @_pro_required("Saved ticket snippets")
    @app_commands.describe(
        name="Short snippet name (sanitized to a lowercase slug).",
        content="Snippet text to send (max 1500 chars).",
    )
    async def snippet_add(
        self, interaction: discord.Interaction, name: str, content: str
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        slug = _snippet_name_slug(name)

        if not slug:
            await _reply(
                interaction,
                "❌ Snippet name must contain letters or numbers.",
            )
            return

        body = str(content or "").strip()

        if not body:
            await _reply(interaction, "❌ Snippet content is required.")
            return

        if len(body) > SNIPPET_CONTENT_MAX_LENGTH:
            await _reply(
                interaction,
                "❌ Snippet content must be "
                f"{SNIPPET_CONTENT_MAX_LENGTH} characters or fewer.",
            )
            return

        existing = await asyncio.to_thread(
            db.get_ticket_snippet, guild.id, slug
        )

        if existing is None:
            count = await asyncio.to_thread(
                db.count_ticket_snippets, guild.id
            )

            if count >= SNIPPET_MAX_PER_GUILD:
                await _reply(
                    interaction,
                    "❌ This server already has the maximum of "
                    f"{SNIPPET_MAX_PER_GUILD} saved snippets.",
                )
                return

        await asyncio.to_thread(
            db.save_ticket_snippet,
            guild.id,
            slug,
            body,
            getattr(interaction.user, "id", None),
        )
        action = "updated" if existing is not None else "saved"
        await _reply(interaction, f"✅ Snippet `{slug}` {action}.")

    @snippet_group.command(
        name="remove", description="Delete a saved Pro staff ticket snippet."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_admin_required
    @_pro_required("Saved ticket snippets")
    @app_commands.describe(name="Name of the snippet to delete.")
    @app_commands.autocomplete(name=_ticket_snippet_autocomplete)
    async def snippet_remove(self, interaction: discord.Interaction, name: str):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        slug = _snippet_name_slug(name)

        if not slug:
            await _reply(
                interaction,
                "❌ Snippet name must contain letters or numbers.",
            )
            return

        deleted = await asyncio.to_thread(
            db.delete_ticket_snippet, guild.id, slug
        )

        if deleted:
            await _reply(interaction, f"✅ Snippet `{slug}` removed.")
        else:
            await _reply(
                interaction,
                f"ℹ️ Snippet `{slug}` was not found in this server.",
            )

    @snippet_group.command(
        name="list", description="List saved Pro staff ticket snippets."
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_pro_required("Saved ticket snippets")
    async def snippet_list(self, interaction: discord.Interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        actor = interaction.user

        if not (
            _has_permission(actor, "manage_guild")
            or _is_ticket_staff(actor, settings)
        ):
            await _reply(
                interaction,
                "❌ Only ticket staff can list saved snippets.",
            )
            return

        snippets = await asyncio.to_thread(db.list_ticket_snippets, guild.id)

        if not snippets:
            await _reply(
                interaction,
                "ℹ️ No saved snippets yet. Admins can add one with "
                "`/ticket snippet add`.",
            )
            return

        lines = []

        for snippet in snippets:
            preview = " ".join(str(snippet.content).split())

            if len(preview) > 120:
                preview = preview[:117] + "..."

            lines.append(
                f"• `{snippet.name}` ({len(snippet.content)} chars) - "
                f"{preview}"
            )

        embeds = _paginated_text_embed_pages(
            "Ticket Snippets",
            "Ticket Snippets (continued)",
            lines,
            budget=SNIPPET_EMBED_TOTAL_BUDGET,
        )
        await _reply(interaction, embed=embeds[0])

        for embed in embeds[1:]:
            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not send snippet list page for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                break

    @snippet_group.command(
        name="send",
        description="Send a saved Pro snippet inside this ticket channel.",
    )
    @modules_runtime.require_module(TICKET_MODULE_ID)
    @_pro_required("Saved ticket snippets")
    @app_commands.describe(name="Saved snippet to send.")
    @app_commands.autocomplete(name=_ticket_snippet_autocomplete)
    async def snippet_send(self, interaction: discord.Interaction, name: str):
        guild = getattr(interaction, "guild", None)
        channel = getattr(interaction, "channel", None)
        channel_id = getattr(channel, "id", None)

        if guild is None or channel_id is None:
            await _reply(
                interaction, "❌ This command can only be used in a server."
            )
            return

        ticket = await asyncio.to_thread(db.get_ticket_by_channel, channel_id)

        if ticket is None or ticket.guild_id != guild.id:
            await _reply(
                interaction,
                "❌ Snippets can only be sent inside a tracked ticket channel.",
            )
            return

        if ticket.status != "open":
            await _reply(
                interaction,
                "❌ This ticket is closed. Snippets can only be sent in open "
                "ticket channels.",
            )
            return

        settings = await asyncio.to_thread(db.get_ticket_settings, guild.id)
        actor = interaction.user

        if not (
            _has_permission(actor, "manage_guild")
            or _is_ticket_staff(actor, settings, ticket)
        ):
            await _reply(
                interaction,
                "❌ Only ticket staff can send snippets in ticket channels.",
            )
            return

        slug = _snippet_name_slug(name)
        snippet = (
            await asyncio.to_thread(db.get_ticket_snippet, guild.id, slug)
            if slug
            else None
        )

        if snippet is None:
            await _reply(
                interaction,
                f"❌ Snippet `{slug or name}` was not found in this server.",
            )
            return

        embed = discord.Embed(
            title=f"Snippet: {snippet.name}"[:256],
            description=str(snippet.content)[:4096],
            color=discord.Color.blurple(),
        )
        custom_color, _, footer_text = _ticket_customization_values(
            settings, guild.id
        )

        if custom_color is not None:
            embed.color = _ticket_embed_color(custom_color)

        if footer_text:
            embed.set_footer(text=footer_text[:FOOTER_TEXT_MAX_LENGTH])
        else:
            embed.set_footer(
                text=(
                    "Sent by "
                    f"{getattr(actor, 'display_name', 'ticket staff')}"
                )[:2048]
            )

        try:
            await channel.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
            logger.warning(
                "Could not send ticket snippet %s in channel %s: %s",
                snippet.name,
                channel_id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ I could not send that snippet in this channel. Check my "
                "permissions.",
            )
            return

        await _reply(
            interaction, f"✅ Snippet `{snippet.name}` sent to this ticket."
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
