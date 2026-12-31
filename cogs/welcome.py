"""Community welcome cog: join and leave messages with text and embeds."""

import asyncio
import functools
import io
import logging
import random
import re
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:
    Image = ImageDraw = ImageFont = ImageOps = None

logger = logging.getLogger("i_GENTIC.welcome")

WELCOME_MODULE_ID = "community.welcome"
WELCOME_EVENTS = ("welcome", "leave")
DEFAULT_MESSAGE_TEMPLATES = {
    "welcome": "Welcome {user} to {server}!",
    "leave": "Goodbye {name}.",
}
DEFAULT_EMBED_TITLES = {
    "welcome": "Welcome!",
    "leave": "Goodbye",
}
CONTENT_LIMIT = 2000
TITLE_LIMIT = 256
DESCRIPTION_LIMIT = 4096
MESSAGE_TEMPLATE_LIMIT = 1000
EMBED_DESCRIPTION_LIMIT = 2000
SHOW_FIELD_LIMIT = 1024
SHOW_EMBED_LIMIT = 3600
PLACEHOLDER_PATTERN = re.compile(r"\{([a-z_]+)\}")

EVENT_CHOICES = [
    app_commands.Choice(name="Welcome", value="welcome"),
    app_commands.Choice(name="Leave", value="leave"),
]
RESET_CHOICES = EVENT_CHOICES + [
    app_commands.Choice(name="All", value="all"),
]

WELCOME_CARD_FILENAME = "welcome-card.png"
WELCOME_CARD_SIZE = (1024, 400)
WELCOME_CARD_SCALE = 2
WELCOME_CARD_FETCH_TIMEOUT = 5.0
WELCOME_CARD_DEFAULT_ACCENT = 0x5865F2
_CARD_BOLD_FONT_CANDIDATES = (
    Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Inter-Bold.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("C:/Windows/Fonts/segoeuib.ttf"),
    Path("C:/Windows/Fonts/arialbd.ttf"),
)
_CARD_REGULAR_FONT_CANDIDATES = (
    Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Inter-Regular.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
)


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


def _clip_text(value, limit):
    text = "" if value is None else str(value)

    if len(text) <= limit:
        return text

    if limit <= 3:
        return text[:limit]

    return text[: limit - 3] + "..."


def _member_display_name(member):
    return str(getattr(member, "display_name", "") or "")


def _member_mention(member):
    mention = getattr(member, "mention", None)

    if mention:
        return mention

    member_id = getattr(member, "id", None)
    if member_id is not None:
        return f"<@{member_id}>"

    return _member_display_name(member)


def _safe_member_count(guild):
    member_count = getattr(guild, "member_count", None)

    if member_count is not None:
        return str(member_count)

    return str(len(getattr(guild, "members", ()) or ()))


def render_template(template, member, guild, *, title=False):
    """Render one template in a single regex pass with a token lookup map."""
    member_count = _safe_member_count(guild)
    display_name = _member_display_name(member)

    if title:
        values = {
            "user": display_name,
            "name": display_name,
            "server": str(getattr(guild, "name", "") or ""),
            "member_count": member_count,
        }
    else:
        values = {
            "user": _member_mention(member),
            "name": discord.utils.escape_markdown(display_name),
            "server": discord.utils.escape_markdown(
                str(getattr(guild, "name", "") or "")
            ),
            "member_count": member_count,
        }

    source = "" if template is None else str(template)
    return PLACEHOLDER_PATTERN.sub(
        lambda match: values.get(match.group(1), match.group(0)),
        source,
    )


def _default_message(event):
    return DEFAULT_MESSAGE_TEMPLATES.get(
        event, DEFAULT_MESSAGE_TEMPLATES["welcome"]
    )


def _default_title(event):
    return DEFAULT_EMBED_TITLES.get(event, DEFAULT_EMBED_TITLES["welcome"])


def build_welcome_payload(settings, member, guild):
    """Return (content, embed) ready for channel.send."""
    event = getattr(settings, "event", "welcome")
    default_message = _default_message(event)

    if getattr(settings, "embed_enabled", False):
        description_template = settings.embed_description or default_message
        title_template = settings.embed_title or _default_title(event)

        description = _clip_text(
            render_template(description_template, member, guild),
            DESCRIPTION_LIMIT,
        )
        title = _clip_text(
            render_template(title_template, member, guild, title=True),
            TITLE_LIMIT,
        )
        embed_color = getattr(settings, "embed_color", None)
        color = (
            discord.Color(int(embed_color))
            if embed_color is not None
            else discord.Color.blurple()
        )
        embed = discord.Embed(
            title=title, description=description, color=color
        )

        content = None
        if settings.message_template:
            content = _clip_text(
                render_template(settings.message_template, member, guild),
                CONTENT_LIMIT,
            )

        return content, embed

    content_template = settings.message_template or default_message
    content = _clip_text(
        render_template(content_template, member, guild),
        CONTENT_LIMIT,
    )
    return content, None


def is_public_welcome_suppressed(guild_id):
    """True when onboarding owns live public join greetings for this guild."""
    if guild_id is None:
        return False

    if not modules_runtime.is_module_enabled(
        guild_id, "shared.onboarding"
    ):
        return False

    config = db.get_guild_config(guild_id)

    if config is None:
        return False

    return bool(getattr(config, "onboarding_enabled", False))


def _suppression_note():
    return (
        "**Onboarding active:** live public welcome messages are suppressed "
        "while onboarding is enabled. Leave messages still post normally."
    )


def _test_suppression_note():
    return (
        "**Onboarding active:** live public welcome messages are suppressed "
        "while onboarding is enabled; this test send bypasses suppression."
    )


def _with_test_suppression_note(text, suppressed):
    if not suppressed:
        return text

    return f"{text}\n\n{_test_suppression_note()}"


def _resolve_welcome_channel(bot, guild, channel_id):
    if channel_id is None:
        return None

    getter = getattr(guild, "get_channel", None)
    channel = getter(channel_id) if callable(getter) else None

    if channel is None and bot is not None:
        bot_getter = getattr(bot, "get_channel", None)
        fallback = (
            bot_getter(channel_id) if callable(bot_getter) else None
        )

        if fallback is not None:
            fallback_guild = getattr(fallback, "guild", None)

            if getattr(fallback_guild, "id", None) == guild.id:
                channel = fallback

    if channel is None:
        return None

    if not callable(getattr(channel, "send", None)):
        return None

    return channel


def _channel_permission_problem(channel, me, *permissions):
    if me is None:
        return "bot_member"

    checker = getattr(channel, "permissions_for", None)

    if not callable(checker):
        return None

    granted = checker(me)

    for permission in permissions:
        if not getattr(granted, permission, False):
            return permission

    return None


def _required_permissions(embed_enabled):
    permissions = ["view_channel", "send_messages"]

    if embed_enabled:
        permissions.append("embed_links")

    return permissions


def _permission_label(problem):
    if problem == "bot_member":
        return "Bot Member"

    return str(problem).replace("_", " ").title()


def _channel_mention(channel):
    mention = getattr(channel, "mention", None)
    channel_id = getattr(channel, "id", None)

    if mention:
        return mention

    if channel_id is not None:
        return f"<#{channel_id}>"

    return "the selected channel"


def _format_embed_color(value):
    if value is None:
        return "Default"

    return f"#{int(value):06X}"


def _parse_embed_color(value):
    text = str(value).strip()

    if text.startswith("#"):
        text = text[1:]

    if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
        raise ValueError("Use a hex color like #5865F2 or 5865F2.")

    parsed = int(text, 16)

    if parsed < 0 or parsed > 0xFFFFFF:
        raise ValueError("Color must be between #000000 and #FFFFFF.")

    return parsed


def _describe_event(settings, event):
    channel_id = getattr(settings, "channel_id", None)
    channel_text = f"<#{channel_id}>" if channel_id is not None else "Not set"
    message_template = getattr(settings, "message_template", None)
    message_text = (
        _clip_text(message_template, 260)
        if message_template
        else f"Default: {_default_message(event)}"
    )
    embed_enabled = bool(getattr(settings, "embed_enabled", False))
    embed_title = getattr(settings, "embed_title", None)
    embed_description = getattr(settings, "embed_description", None)
    embed_color = getattr(settings, "embed_color", None)

    lines = [
        f"Status: {'Enabled' if getattr(settings, 'enabled', True) else 'Disabled'}",
        f"Channel: {channel_text}",
        f"Message: {message_text}",
        f"Embed: {'Enabled' if embed_enabled else 'Disabled'}",
        f"Embed title: {_clip_text(embed_title, 120) if embed_title else 'Default'}",
        (
            "Embed description: "
            + (
                _clip_text(embed_description, 260)
                if embed_description
                else "Default"
            )
        ),
        f"Embed color: {_format_embed_color(embed_color)}",
    ]
    return _clip_text("\n".join(lines), SHOW_FIELD_LIMIT)


def _show_embed(guild, welcome, leave, suppressed):
    embed = discord.Embed(
        title=f"Welcome settings - {guild.name}"[:TITLE_LIMIT],
        description=(
            "Placeholders: `{user}`, `{name}`, `{server}`, "
            "`{member_count}`."
        ),
        color=discord.Color.blurple(),
    )

    if suppressed:
        embed.description = (
            f"{embed.description}\n\n{_suppression_note()}"
        )

    embed.add_field(
        name="Welcome",
        value=_describe_event(welcome, "welcome"),
        inline=False,
    )
    embed.add_field(
        name="Leave",
        value=_describe_event(leave, "leave"),
        inline=False,
    )

    if len(embed) > SHOW_EMBED_LIMIT:
        embed.description = _clip_text(
            embed.description,
            max(0, len(embed.description) - (len(embed) - SHOW_EMBED_LIMIT)),
        )

    return embed


def _sample_member(interaction):
    return getattr(interaction, "user", None)


def _load_card_font(size, *, bold=False):
    candidates = (
        _CARD_BOLD_FONT_CANDIDATES if bold else _CARD_REGULAR_FONT_CANDIDATES
    )
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _measure_text_width(draw, text, font):
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def _clip_text_to_width(draw, text, font, max_width):
    text = str(text or "")
    if _measure_text_width(draw, text, font) <= max_width:
        return text
    ellipsis = "..."
    trimmed = text
    while (
        trimmed
        and _measure_text_width(draw, trimmed + ellipsis, font) > max_width
    ):
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + ellipsis) if trimmed else ellipsis


def _fit_card_font(draw, text, max_width, start_size, min_size, *, bold=True):
    for size in range(start_size, min_size - 1, -4):
        font = _load_card_font(size, bold=bold)
        if _measure_text_width(draw, text, font) <= max_width:
            return font
    return _load_card_font(min_size, bold=bold)


def _make_lowpoly_background(width, height):
    bg = Image.new("RGBA", (width, height), (18, 20, 24, 255))
    draw = ImageDraw.Draw(bg)
    rng = random.Random(2026)
    cols, rows = 8, 4
    cell_w = width / cols
    cell_h = height / rows
    jitter_x = cell_w * 0.32
    jitter_y = cell_h * 0.32

    grid = []
    for r in range(rows + 1):
        row_pts = []
        for c in range(cols + 1):
            if c == 0:
                x = 0.0
            elif c == cols:
                x = float(width)
            else:
                x = c * cell_w + rng.uniform(-jitter_x, jitter_x)

            if r == 0:
                y = 0.0
            elif r == rows:
                y = float(height)
            else:
                y = r * cell_h + rng.uniform(-jitter_y, jitter_y)
            row_pts.append((x, y))
        grid.append(row_pts)

    def _shade(tri):
        cx = sum(p[0] for p in tri) / 3.0
        cy = sum(p[1] for p in tri) / 3.0
        base = 16 + int(
            16 * (0.65 * (cx / width) + 0.35 * (1.0 - cy / height))
        )
        val = max(11, min(44, base + rng.randint(-9, 10)))
        return (val, val + 1, val + 4, 255)

    for r in range(rows):
        for c in range(cols):
            tl = grid[r][c]
            tr = grid[r][c + 1]
            bl = grid[r + 1][c]
            br = grid[r + 1][c + 1]
            if (r + c) % 2 == 0:
                tris = ((tl, tr, br), (tl, br, bl))
            else:
                tris = ((tl, tr, bl), (tr, br, bl))
            for tri in tris:
                draw.polygon(tri, fill=_shade(tri), outline=(8, 9, 12, 255))

    return bg


def _make_circular_image(raw_bytes, size, fallback_text, fallback_bg):
    source = None
    if raw_bytes:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                source = ImageOps.fit(
                    opened.convert("RGBA"),
                    (size, size),
                    method=Image.Resampling.LANCZOS,
                )
        except Exception:
            source = None

    if source is None:
        source = Image.new("RGBA", (size, size), fallback_bg)
        fdraw = ImageDraw.Draw(source)
        label = (str(fallback_text or "?").strip()[:1] or "?").upper()
        font = _load_card_font(max(12, int(size * 0.46)), bold=True)
        bbox = fdraw.textbbox((0, 0), label, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        fdraw.text(
            ((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]),
            label,
            font=font,
            fill=(235, 237, 240, 255),
        )

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    circle = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    circle.paste(source, (0, 0), mask)
    return circle


def render_welcome_card_png(
    display_name,
    server_name,
    member_count,
    *,
    avatar_bytes=None,
    icon_bytes=None,
    accent_color=None,
    heading="WELCOME",
):
    if Image is None:
        return None

    s = WELCOME_CARD_SCALE
    w = WELCOME_CARD_SIZE[0] * s
    h = WELCOME_CARD_SIZE[1] * s
    radius = 36 * s

    accent_int = (
        int(accent_color)
        if accent_color is not None
        else WELCOME_CARD_DEFAULT_ACCENT
    )
    accent_rgb = (
        (accent_int >> 16) & 0xFF,
        (accent_int >> 8) & 0xFF,
        accent_int & 0xFF,
        255,
    )

    bg = _make_lowpoly_background(w, h)

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    card_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle(
        (0, 0, w - 1, h - 1), radius=radius, fill=255
    )
    canvas.paste(bg, (0, 0), card_mask)

    draw = ImageDraw.Draw(canvas)
    # Reference-style white border chahiye ho to outline=(255, 255, 255, 255), width=8 * s kar dena
    draw.rounded_rectangle(
        (s, s, w - 1 - s, h - 1 - s),
        radius=radius - s,
        outline=(52, 56, 66, 255),
        width=2 * s,
    )

    avatar_size = 220 * s
    avatar_x = 76 * s
    avatar_y = (h - avatar_size) // 2
    avatar = _make_circular_image(
        avatar_bytes,
        avatar_size,
        display_name,
        (116, 127, 141, 255),
    )
    canvas.paste(avatar, (avatar_x, avatar_y), avatar)

    text_x = avatar_x + avatar_size + 58 * s
    max_text_w = w - text_x - 56 * s

    heading_font = _load_card_font(28 * s, bold=False)
    heading_text = str(heading or "WELCOME").upper()
    heading_y = 98 * s
    draw.text(
        (text_x, heading_y),
        heading_text,
        font=heading_font,
        fill=(242, 243, 245, 255),
    )
    hb = draw.textbbox((text_x, heading_y), heading_text, font=heading_font)
    bar_y = hb[3] + 10 * s
    bar_w = max(80 * s, min(max_text_w, hb[2] - hb[0]))
    draw.rounded_rectangle(
        (text_x, bar_y, text_x + bar_w, bar_y + 7 * s),
        radius=3 * s,
        fill=accent_rgb,
    )

    raw_name = str(display_name or "Member").strip() or "Member"
    name_font = _fit_card_font(
        draw, raw_name, max_text_w, 66 * s, 30 * s, bold=True
    )
    name_text = _clip_text_to_width(draw, raw_name, name_font, max_text_w)
    name_y = bar_y + 30 * s
    draw.text(
        (text_x, name_y),
        name_text,
        font=name_font,
        fill=(255, 255, 255, 255),
    )
    nb = draw.textbbox((text_x, name_y), name_text, font=name_font)

    icon_size = 34 * s
    meta_font = _load_card_font(24 * s, bold=False)
    meta_y = min(h - 72 * s, nb[3] + 28 * s)
    server_text = str(server_name or "Server").strip() or "Server"
    meta_suffix = f" \u2022 Member #{member_count}"
    icon_img = _make_circular_image(
        icon_bytes,
        icon_size,
        server_text,
        accent_rgb,
    )
    canvas.paste(icon_img, (text_x, meta_y), icon_img)

    meta_text_x = text_x + icon_size + 12 * s
    meta_max_w = w - meta_text_x - 56 * s
    meta_full = server_text + meta_suffix
    if _measure_text_width(draw, meta_full, meta_font) > meta_max_w:
        suffix_w = _measure_text_width(draw, meta_suffix, meta_font)
        allowed_server_w = max(40 * s, meta_max_w - suffix_w)
        server_text = _clip_text_to_width(
            draw, server_text, meta_font, allowed_server_w
        )
        meta_full = server_text + meta_suffix
    mb = draw.textbbox((0, 0), meta_full, font=meta_font)
    meta_h = mb[3] - mb[1]
    draw.text(
        (meta_text_x, meta_y + (icon_size - meta_h) / 2 - mb[1]),
        meta_full,
        font=meta_font,
        fill=(219, 222, 225, 255),
    )

    final = canvas.resize(WELCOME_CARD_SIZE, resample=Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final.save(buf, format="PNG")
    return buf.getvalue()


async def _fetch_asset_bytes(asset, *, size=256):
    if asset is None:
        return None
    try:
        replacer = getattr(asset, "replace", None)
        target = (
            replacer(format="png", size=size) if callable(replacer) else asset
        )
        reader = getattr(target, "read", None)
        if not callable(reader):
            return None
        return await asyncio.wait_for(
            reader(), timeout=WELCOME_CARD_FETCH_TIMEOUT
        )
    except Exception as error:
        logger.warning(
            "Welcome card asset fetch failed: %s", type(error).__name__
        )
        return None


async def build_welcome_card_file(settings, member, guild):
    if Image is None:
        return None

    avatar_bytes, icon_bytes = await asyncio.gather(
        _fetch_asset_bytes(getattr(member, "display_avatar", None), size=256),
        _fetch_asset_bytes(getattr(guild, "icon", None), size=64),
    )
    try:
        png_bytes = await asyncio.to_thread(
            render_welcome_card_png,
            _member_display_name(member) or "Member",
            str(getattr(guild, "name", "") or "Server"),
            _safe_member_count(guild),
            avatar_bytes=avatar_bytes,
            icon_bytes=icon_bytes,
            accent_color=getattr(settings, "embed_color", None),
            heading="WELCOME",
        )
    except Exception:
        logger.exception(
            "Welcome card render failed for guild %s",
            getattr(guild, "id", None),
        )
        return None

    if not png_bytes:
        return None

    return discord.File(io.BytesIO(png_bytes), filename=WELCOME_CARD_FILENAME)


class WelcomeCog(commands.Cog):
    """Configure welcome and leave messages for this server."""

    welcome_group = app_commands.Group(
        name="welcome",
        description="Configure welcome and leave messages.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    async def _handle_member_event(self, member, event):
        if member is None or getattr(member, "bot", False):
            return

        guild = getattr(member, "guild", None)

        if guild is None:
            return

        try:
            enabled = await asyncio.to_thread(
                modules_runtime.is_module_enabled,
                guild.id,
                WELCOME_MODULE_ID,
            )
        except Exception:
            logger.exception(
                "Welcome module check failed for guild %s", guild.id
            )
            return

        if not enabled:
            return

        if event == "welcome":
            try:
                suppressed = await asyncio.to_thread(
                    is_public_welcome_suppressed, guild.id
                )
            except Exception:
                logger.exception(
                    "Welcome suppression check failed for guild %s", guild.id
                )
                return

            if suppressed:
                return

        try:
            settings = await asyncio.to_thread(
                db.get_welcome_settings, guild.id, event
            )
        except Exception:
            logger.exception(
                "Welcome settings load failed for guild %s", guild.id
            )
            return

        if (
            settings is None
            or not settings.enabled
            or settings.channel_id is None
        ):
            return

        channel = _resolve_welcome_channel(
            self.bot, guild, settings.channel_id
        )

        if channel is None:
            logger.warning(
                "Welcome channel %s is unavailable in guild %s",
                settings.channel_id,
                guild.id,
            )
            return

        problem = _channel_permission_problem(
            channel,
            getattr(guild, "me", None),
            *_required_permissions(settings.embed_enabled),
        )

        if problem is not None:
            logger.warning(
                "Welcome %s skipped in guild %s: missing %s in channel %s",
                event,
                guild.id,
                problem,
                settings.channel_id,
            )
            return

        content, embed = build_welcome_payload(settings, member, guild)

        if event == "welcome":
            allowed_mentions = discord.AllowedMentions(
                users=[member],
                roles=False,
                everyone=False,
                replied_user=False,
            )
        else:
            allowed_mentions = discord.AllowedMentions.none()

        send_kwargs = {
            "content": content,
            "embed": embed,
            "allowed_mentions": allowed_mentions,
        }

        if (
            event == "welcome"
            and _channel_permission_problem(
                channel, getattr(guild, "me", None), "attach_files"
            )
            is None
        ):
            card_file = await build_welcome_card_file(settings, member, guild)
            if card_file is not None:
                send_kwargs["file"] = card_file
                if embed is not None:
                    embed.set_image(url=f"attachment://{WELCOME_CARD_FILENAME}")

        try:
            await channel.send(**send_kwargs)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
            logger.warning(
                "Welcome %s send failed in guild %s: %s",
                event,
                guild.id,
                type(error).__name__,
            )

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._handle_member_event(member, "welcome")

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self._handle_member_event(member, "leave")

    @welcome_group.command(
        name="channel",
        description="Set the welcome or leave message channel.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        event="Message type to configure.",
        channel="Text channel for this message type (default: current channel).",
    )
    @app_commands.choices(event=EVENT_CHOICES)
    async def channel(
        self,
        interaction,
        event: str,
        channel: Optional[discord.TextChannel] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in WELCOME_EVENTS:
            await _reply(interaction, "Choose `welcome` or `leave`.")
            return

        channel = channel or getattr(interaction, "channel", None)

        if channel is None or not callable(getattr(channel, "send", None)):
            await _reply(interaction, "Choose a text channel for messages.")
            return

        channel_type = getattr(channel, "type", discord.ChannelType.text)

        if channel_type not in (
            discord.ChannelType.text,
            discord.ChannelType.news,
        ) and getattr(channel_type, "name", None) not in ("text", "news"):
            await _reply(
                interaction, "Choose a standard server text channel."
            )
            return

        channel_guild = getattr(channel, "guild", None)

        if (
            channel_guild is not None
            and getattr(channel_guild, "id", None) != guild.id
        ):
            await _reply(
                interaction,
                "Choose a channel from this server.",
            )
            return

        try:
            settings = await asyncio.to_thread(
                db.get_welcome_settings, guild.id, event
            )
        except Exception:
            logger.exception(
                "Welcome settings load failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not load the welcome settings. Please try again.",
            )
            return

        problem = _channel_permission_problem(
            channel,
            getattr(guild, "me", None),
            *_required_permissions(settings.embed_enabled),
        )

        if problem is not None:
            if problem == "bot_member":
                message = (
                    "I could not verify channel permissions because my "
                    "server member is unavailable."
                )
            else:
                message = (
                    f"I need **{_permission_label(problem)}** in "
                    f"{_channel_mention(channel)} to send "
                    f"{event} messages there."
                )

            await _reply(interaction, message)
            return

        try:
            await asyncio.to_thread(
                db.set_welcome_channel, guild.id, event, channel.id
            )
        except Exception:
            logger.exception(
                "Welcome channel update failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not save the welcome channel. Please try again.",
            )
            return

        await _reply(
            interaction,
            f"The {event} channel is now {_channel_mention(channel)}.",
        )

    @welcome_group.command(
        name="message",
        description="Set the welcome or leave text template.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        event="Message type to configure.",
        text="Message template (max 1000 characters). Use /welcome reset to restore the default.",
    )
    @app_commands.choices(event=EVENT_CHOICES)
    async def message(self, interaction, event: str, text: str):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in WELCOME_EVENTS:
            await _reply(interaction, "Choose `welcome` or `leave`.")
            return

        cleaned = "" if text is None else str(text).strip()

        if not cleaned:
            await _reply(
                interaction,
                "Message text cannot be empty. Use `/welcome reset` to "
                "restore the default message.",
            )
            return

        if len(cleaned) > MESSAGE_TEMPLATE_LIMIT:
            await _reply(
                interaction,
                f"Message text must be {MESSAGE_TEMPLATE_LIMIT} characters "
                "or fewer.",
            )
            return

        try:
            await asyncio.to_thread(
                db.set_welcome_message_template, guild.id, event, cleaned
            )
        except Exception:
            logger.exception(
                "Welcome message update failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not save the welcome message. Please try again.",
            )
            return

        await _reply(
            interaction,
            f"The {event} message template was updated.",
        )

    @welcome_group.command(
        name="embed",
        description="Configure the welcome or leave embed template.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        event="Message type to configure.",
        enabled="Enable or disable embeds; omit to keep the current setting.",
        title="Embed title (max 256 characters). Empty text restores default.",
        description="Embed description (max 2000 characters). Empty text restores default.",
        color="Hex color #RRGGBB or RRGGBB. Empty text restores default.",
    )
    @app_commands.choices(event=EVENT_CHOICES)
    async def embed(
        self,
        interaction,
        event: str,
        enabled: bool = None,
        title: str = None,
        description: str = None,
        color: str = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in WELCOME_EVENTS:
            await _reply(interaction, "Choose `welcome` or `leave`.")
            return

        values = {
            "embed_enabled": enabled,
            "title": title,
            "description": description,
            "color": color,
        }

        if values["title"] is not None:
            values["title"] = str(values["title"]).strip()

            if len(values["title"]) > TITLE_LIMIT:
                await _reply(
                    interaction,
                    f"Embed title must be {TITLE_LIMIT} characters or fewer.",
                )
                return

        if values["description"] is not None:
            values["description"] = str(values["description"]).strip()

            if len(values["description"]) > EMBED_DESCRIPTION_LIMIT:
                await _reply(
                    interaction,
                    "Embed description must be "
                    f"{EMBED_DESCRIPTION_LIMIT} characters or fewer.",
                )
                return

        if values["color"] is not None:
            color_text = str(values["color"]).strip()

            if color_text:
                try:
                    color_value = _parse_embed_color(color_text)
                except ValueError as error:
                    await _reply(interaction, str(error))
                    return

                values["color"] = color_value
            else:
                values["color"] = ""

        try:
            settings = await asyncio.to_thread(
                db.set_welcome_embed_config,
                guild.id,
                event,
                **values,
            )
        except ValueError as error:
            await _reply(interaction, f"That embed setting is invalid: {error}")
            return
        except Exception:
            logger.exception(
                "Welcome embed update failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not save the embed settings. Please try again.",
            )
            return

        status = "enabled" if settings.embed_enabled else "disabled"
        await _reply(
            interaction,
            f"The {event} embed is now {status} and its template was updated.",
        )

    @welcome_group.command(
        name="toggle",
        description="Enable or disable welcome or leave messages.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        event="Message type to toggle.",
        enabled="True to send these messages, False to pause them.",
    )
    @app_commands.choices(event=EVENT_CHOICES)
    async def toggle(self, interaction, event: str, enabled: bool):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in WELCOME_EVENTS:
            await _reply(interaction, "Choose `welcome` or `leave`.")
            return

        try:
            await asyncio.to_thread(
                db.set_welcome_toggle, guild.id, event, bool(enabled)
            )
        except Exception:
            logger.exception(
                "Welcome toggle failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not update the welcome setting. Please try again.",
            )
            return

        state = "enabled" if enabled else "disabled"
        await _reply(interaction, f"{event.title()} messages are now {state}.")

    @welcome_group.command(
        name="test",
        description="Send a test welcome or leave message.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(event="Message type to test.")
    @app_commands.choices(event=EVENT_CHOICES)
    async def test(self, interaction, event: str = "welcome"):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in WELCOME_EVENTS:
            await _reply(interaction, "Choose `welcome` or `leave`.")
            return

        try:
            suppressed = await asyncio.to_thread(
                is_public_welcome_suppressed, guild.id
            )
        except Exception:
            logger.exception(
                "Welcome suppression check failed for guild %s", guild.id
            )
            suppressed = False

        try:
            settings = await asyncio.to_thread(
                db.get_welcome_settings, guild.id, event
            )
        except Exception:
            logger.exception(
                "Welcome settings load failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                _with_test_suppression_note(
                    "I could not load the welcome settings. Please try again.",
                    suppressed,
                ),
            )
            return

        if settings is None or settings.channel_id is None:
            await _reply(
                interaction,
                _with_test_suppression_note(
                    f"No {event} channel is configured. Use "
                    f"`/welcome channel` first.",
                    suppressed,
                ),
            )
            return

        channel = _resolve_welcome_channel(
            self.bot, guild, settings.channel_id
        )

        if channel is None:
            await _reply(
                interaction,
                _with_test_suppression_note(
                    f"The configured {event} channel is unavailable in "
                    "this server. Choose it again with `/welcome channel`.",
                    suppressed,
                ),
            )
            return

        problem = _channel_permission_problem(
            channel,
            getattr(guild, "me", None),
            *_required_permissions(settings.embed_enabled),
        )

        if problem is not None:
            await _reply(
                interaction,
                _with_test_suppression_note(
                    f"I need **{_permission_label(problem)}** in "
                    f"{_channel_mention(channel)} to send {event} messages.",
                    suppressed,
                ),
            )
            return

        member = _sample_member(interaction)

        if member is None:
            await _reply(
                interaction,
                _with_test_suppression_note(
                    "I could not resolve your member profile for the test.",
                    suppressed,
                ),
            )
            return

        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)

        content, embed = build_welcome_payload(settings, member, guild)
        send_kwargs = {
            "content": content,
            "embed": embed,
            "allowed_mentions": discord.AllowedMentions.none(),
        }

        if (
            event == "welcome"
            and _channel_permission_problem(
                channel, getattr(guild, "me", None), "attach_files"
            )
            is None
        ):
            card_file = await build_welcome_card_file(settings, member, guild)
            if card_file is not None:
                send_kwargs["file"] = card_file
                if embed is not None:
                    embed.set_image(url=f"attachment://{WELCOME_CARD_FILENAME}")

        try:
            await channel.send(**send_kwargs)
        except discord.Forbidden:
            logger.warning(
                "Welcome test send forbidden in guild %s channel %s",
                guild.id,
                channel.id,
            )
            await _reply(
                interaction,
                _with_test_suppression_note(
                    "Discord rejected the test message because I do not "
                    f"have permission in {_channel_mention(channel)}.",
                    suppressed,
                ),
            )
            return
        except discord.NotFound:
            logger.warning(
                "Welcome test channel missing in guild %s channel %s",
                guild.id,
                channel.id,
            )
            await _reply(
                interaction,
                _with_test_suppression_note(
                    f"The configured channel {_channel_mention(channel)} "
                    "no longer exists. Choose a new channel with "
                    "`/welcome channel`.",
                    suppressed,
                ),
            )
            return
        except discord.HTTPException as error:
            logger.warning(
                "Welcome test send failed in guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                _with_test_suppression_note(
                    "Discord could not deliver the test message. Please try "
                    "again.",
                    suppressed,
                ),
            )
            return

        await _reply(
            interaction,
            _with_test_suppression_note(
                f"Test {event} message sent to "
                f"{_channel_mention(channel)}.",
                suppressed,
            ),
        )

    @welcome_group.command(
        name="show",
        description="Show welcome and leave settings for this server.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    async def show(self, interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        try:
            welcome_settings, leave_settings, suppressed = (
                await asyncio.gather(
                    asyncio.to_thread(
                        db.get_welcome_settings, guild.id, "welcome"
                    ),
                    asyncio.to_thread(
                        db.get_welcome_settings, guild.id, "leave"
                    ),
                    asyncio.to_thread(
                        is_public_welcome_suppressed, guild.id
                    ),
                )
            )
        except Exception:
            logger.exception(
                "Welcome show failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not load the welcome settings. Please try again.",
            )
            return

        embed = _show_embed(
            guild, welcome_settings, leave_settings, suppressed
        )
        await _reply(interaction, embed=embed)

    @welcome_group.command(
        name="reset",
        description="Reset welcome or leave settings to defaults.",
    )
    @modules_runtime.require_module(WELCOME_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        event="Which settings to reset (default: all).",
        confirm="Must be True to delete the saved settings.",
    )
    @app_commands.choices(event=RESET_CHOICES)
    async def reset(self, interaction, event: str = "all", confirm: bool = False):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "This command can only be used in a server.",
            )
            return

        if event not in ("welcome", "leave", "all"):
            await _reply(
                interaction, "Choose `welcome`, `leave`, or `all`."
            )
            return

        if not confirm:
            await _reply(
                interaction,
                "Reset cancelled. Re-run with `confirm: true` to reset "
                f"the {event} settings to defaults.",
            )
            return

        try:
            await asyncio.to_thread(
                db.reset_welcome_settings,
                guild.id,
                None if event == "all" else event,
            )
        except Exception:
            logger.exception(
                "Welcome reset failed for guild %s", guild.id
            )
            await _reply(
                interaction,
                "I could not reset the welcome settings. Please try again.",
            )
            return

        label = "all welcome and leave" if event == "all" else event
        await _reply(
            interaction,
            f"Reset {label} settings to defaults.",
        )


async def setup(bot):
    await bot.add_cog(WelcomeCog(bot))
