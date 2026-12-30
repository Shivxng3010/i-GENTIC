"""Community applications: form builder, questions, and persistent panels."""

import asyncio
import functools
import logging
import re
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.applications")

APPLICATION_MODULE_ID = "community.applications"
DEFAULT_BUTTON_LABEL = "Apply"
APPLICATION_EMBED_TOTAL_BUDGET = 3600
FORM_SLUG_MAX_LENGTH = db.APPLICATION_SLUG_MAX_LENGTH
FORM_TITLE_MAX_LENGTH = db.APPLICATION_TITLE_MAX_LENGTH
FORM_DESCRIPTION_MAX_LENGTH = db.APPLICATION_DESCRIPTION_MAX_LENGTH
BUTTON_LABEL_MAX_LENGTH = db.APPLICATION_BUTTON_LABEL_MAX_LENGTH
QUESTION_PROMPT_MAX_LENGTH = db.APPLICATION_PROMPT_MAX_LENGTH
QUESTION_PLACEHOLDER_MAX_LENGTH = db.APPLICATION_PLACEHOLDER_MAX_LENGTH
QUESTION_OPTION_MAX_LENGTH = db.APPLICATION_OPTION_MAX_LENGTH
QUESTION_MAX_LENGTH_MAX = db.APPLICATION_QUESTION_MAX_LENGTH
QUESTIONS_MAX = db.APPLICATION_QUESTIONS_MAX
CHOICE_MIN_OPTIONS = db.APPLICATION_CHOICE_MIN_OPTIONS
CHOICE_MAX_OPTIONS = db.APPLICATION_CHOICE_MAX_OPTIONS
MIN_ACCOUNT_DAYS_MAX = 3650
COOLDOWN_HOURS_MAX = 8760


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


async def _reply(interaction, text=None, *, embed=None, view=None):
    kwargs = {"embed": embed, "ephemeral": True}

    if view is not None:
        kwargs["view"] = view

    if interaction.response.is_done():
        return await interaction.followup.send(text, **kwargs)

    return await interaction.response.send_message(text, **kwargs)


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


def _parse_emoji(value):
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    custom_like = text.startswith("<") or text.endswith(">") or ":" in text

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


def _channel_exists_for_bot(bot, channel_id):
    getter = getattr(bot, "get_channel", None)

    if not callable(getter) or channel_id is None:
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


def _resolve_target_id(target, guild, label):
    if target is None:
        return None

    target_id = getattr(target, "id", None)

    if target_id is None:
        raise ValueError(f"could not resolve that {label}")

    target_guild = getattr(target, "guild", None)

    if (
        target_guild is not None
        and getattr(target_guild, "id", None) != guild.id
    ):
        raise ValueError(f"that {label} belongs to another server")

    return int(target_id)


def _paginated_text_embed_pages(
    title,
    continuation_title,
    lines,
    *,
    budget=APPLICATION_EMBED_TOTAL_BUDGET,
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


def _application_panel_embed(form):
    description = (
        str(getattr(form, "description", None) or "").strip()
        or "Click the button below to start your application."
    )
    embed = discord.Embed(
        title=str(form.title)[:256],
        description=description[:4096],
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Status",
        value="Open" if bool(form.is_open) else "Closed",
        inline=True,
    )
    return embed


def _build_application_panel_view(form, *, bot=None):
    return ApplicationPanelView(
        form.form_id,
        button_label=getattr(form, "button_label", None)
        or DEFAULT_BUTTON_LABEL,
        button_emoji=getattr(form, "button_emoji", None),
        is_open=bool(getattr(form, "is_open", True)),
        bot=bot,
    )


class ApplicationPanelView(discord.ui.View):
    """Persistent Apply panel button for one application form."""

    def __init__(
        self,
        form_id,
        *,
        button_label=DEFAULT_BUTTON_LABEL,
        button_emoji=None,
        is_open=True,
        bot=None,
    ):
        super().__init__(timeout=None)
        self.form_id = int(form_id)
        self.bot = bot
        self.is_open = bool(is_open)
        label = str(button_label or DEFAULT_BUTTON_LABEL).strip()
        self.button_label = (label or DEFAULT_BUTTON_LABEL)[
            :BUTTON_LABEL_MAX_LENGTH
        ]
        self.button_emoji = (
            str(button_emoji).strip() if button_emoji is not None else None
        )
        button_kwargs = {
            "label": self.button_label,
            "style": (
                discord.ButtonStyle.primary
                if self.is_open
                else discord.ButtonStyle.secondary
            ),
            "custom_id": f"app_open:{self.form_id}",
            "disabled": not self.is_open,
        }
        emoji = _parse_emoji(self.button_emoji)

        if emoji is not None:
            button_kwargs["emoji"] = emoji

        try:
            button = discord.ui.Button(**button_kwargs)
        except (ValueError, TypeError):
            button_kwargs.pop("emoji", None)
            button = discord.ui.Button(**button_kwargs)

        self.apply_button = button
        button.callback = self._apply_callback
        self.add_item(button)

    def _resolve_bot(self, interaction):
        return self.bot or getattr(interaction, "client", None)

    async def _apply_callback(self, interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "❌ Applications can only be opened inside a server.",
            )
            return

        if not modules_runtime.is_module_enabled(
            guild.id, APPLICATION_MODULE_ID
        ):
            await modules_runtime.send_module_disabled(
                interaction, APPLICATION_MODULE_ID
            )
            return

        form = await asyncio.to_thread(db.get_application_form, self.form_id)

        if form is None or form.guild_id != guild.id:
            await _reply(
                interaction,
                "❌ This application form is no longer available. Ask an "
                "admin to refresh the panel.",
            )
            return

        if not form.is_open:
            await _reply(
                interaction,
                f"❌ Applications for **{form.title}** are currently closed.",
            )
            return

        question_count = await asyncio.to_thread(
            db.count_application_questions, form.form_id
        )
        await _reply(
            interaction,
            f"Applications for {form.title} ({question_count} questions) "
            "are configured. Submission wizard will be enabled in Step 2.",
        )


def _install_application_panel_view(bot, view, *, old_view=None):
    if bot is None:
        return view

    cache = _view_cache(bot, "_application_panel_views")
    cache[view.form_id] = view

    if old_view is not None and old_view is not view:
        try:
            old_view.stop()
        except Exception:
            logger.debug(
                "Could not stop previous application panel view %s",
                view.form_id,
            )

    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def register_application_panel_view(bot, form, *, view=None):
    if bot is None:
        return None

    cache = _view_cache(bot, "_application_panel_views")
    existing = cache.get(form.form_id)

    if existing is not None:
        return existing

    if view is None:
        view = _build_application_panel_view(form, bot=bot)

    cache[form.form_id] = view
    add_view = getattr(bot, "add_view", None)

    if callable(add_view):
        add_view(view)

    return view


def _stop_application_panel_view(bot, form_id):
    if bot is None:
        return

    cache = getattr(bot, "_application_panel_views", None)

    if not isinstance(cache, dict):
        return

    view = cache.pop(form_id, None)

    if view is not None:
        try:
            view.stop()
        except Exception:
            logger.debug(
                "Could not stop application panel view %s", form_id
            )


async def register_application_views(bot):
    """Re-register persistent panel views for stored application forms."""
    if bot is None:
        return 0

    forms = await asyncio.to_thread(db.list_application_panel_forms)
    registered = 0

    for form in forms:
        if form.panel_channel_id is not None and not _channel_exists_for_bot(
            bot, form.panel_channel_id
        ):
            continue

        try:
            view = register_application_panel_view(bot, form)

            if view is not None:
                registered += 1
        except Exception:
            logger.exception(
                "Could not restore application panel view %s", form.form_id
            )

    return registered


async def _refresh_application_panel_message(guild, bot, form_id):
    form = await asyncio.to_thread(db.get_application_form, form_id)

    if form is None:
        return False

    if not form.panel_channel_id or not form.panel_message_id:
        return False

    channel = _get_guild_channel(guild, form.panel_channel_id)

    if channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            channel = getter(form.panel_channel_id)

    if channel is None:
        logger.warning(
            "Could not refresh application panel %s: channel is missing",
            form_id,
        )
        return False

    fetcher = getattr(channel, "fetch_message", None)

    if not callable(fetcher):
        logger.warning(
            "Could not refresh application panel %s: channel cannot fetch "
            "messages",
            form_id,
        )
        return False

    try:
        message = await fetcher(form.panel_message_id)
    except (
        discord.NotFound,
        discord.Forbidden,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.warning(
            "Could not fetch application panel message %s: %s",
            form_id,
            type(error).__name__,
        )
        return False

    if message is None:
        return False

    embed = _application_panel_embed(form)
    view = _build_application_panel_view(form, bot=bot)

    try:
        await message.edit(embed=embed, view=view)
    except (
        discord.NotFound,
        discord.Forbidden,
        discord.HTTPException,
        AttributeError,
    ) as error:
        logger.warning(
            "Could not edit application panel message %s: %s",
            form_id,
            type(error).__name__,
        )
        return False

    old_view = None

    if bot is not None:
        cache = getattr(bot, "_application_panel_views", None)

        if isinstance(cache, dict):
            old_view = cache.get(form.form_id)

        _install_application_panel_view(bot, view, old_view=old_view)

    return True


async def _delete_application_panel_message(guild, bot, form):
    if not form.panel_channel_id or not form.panel_message_id:
        return False

    channel = _get_guild_channel(guild, form.panel_channel_id)

    if channel is None and bot is not None:
        getter = getattr(bot, "get_channel", None)

        if callable(getter):
            channel = getter(form.panel_channel_id)

    if channel is None:
        return False

    fetcher = getattr(channel, "fetch_message", None)

    if not callable(fetcher):
        return False

    try:
        message = await fetcher(form.panel_message_id)
        deleter = getattr(message, "delete", None)

        if not callable(deleter):
            return False

        await deleter()
    except Exception as error:
        logger.warning(
            "Could not delete application panel message %s: %s",
            form.form_id,
            type(error).__name__,
        )
        return False

    return True


def _form_list_embeds(forms, question_counts):
    lines = []

    for form in forms:
        status = "Open" if form.is_open else "Closed"
        count = int(question_counts.get(form.form_id, 0) or 0)
        review = (
            f"<#{int(form.review_channel_id)}>"
            if form.review_channel_id
            else "Not set"
        )

        if form.panel_message_id and form.panel_channel_id:
            panel = (
                f"<#{int(form.panel_channel_id)}> "
                f"(message `{int(form.panel_message_id)}`)"
            )
        else:
            panel = "Not posted"

        slug = discord.utils.escape_markdown(str(form.slug))[:80]
        title = discord.utils.escape_markdown(str(form.title))[:120]
        lines.append(
            f"• **{slug}** - {title} | **{status}** | Questions: {count} "
            f"| Review: {review} | Panel: {panel}"
        )

    return _paginated_text_embed_pages(
        "Application Forms",
        "Application Forms (cont.)",
        lines,
    )


def _question_list_embeds(form, questions):
    lines = []

    for question in questions:
        requirement = "required" if question.is_required else "optional"
        line = (
            f"#{question.position} - {question.field_type} ({requirement}) - "
            f"{question.prompt}"
        )

        if question.field_type == "choice" and question.options:
            line += " | Options: " + ", ".join(question.options)

        lines.append(line)

    return _paginated_text_embed_pages(
        f"Application Questions - {form.slug}",
        f"Application Questions - {form.slug} (cont.)",
        lines,
    )


async def _form_slug_autocomplete(interaction, current):
    guild = getattr(interaction, "guild", None)

    if guild is None:
        return []

    try:
        if not modules_runtime.is_module_enabled(
            guild.id, APPLICATION_MODULE_ID
        ):
            return []

        forms = await asyncio.to_thread(db.list_application_forms, guild.id)
    except Exception:
        return []

    needle = str(current or "").strip().lower()
    choices = []

    for form in forms:
        if (
            needle
            and needle not in form.slug.lower()
            and needle not in form.title.lower()
        ):
            continue

        choices.append(
            app_commands.Choice(
                name=f"{form.slug} - {form.title}"[:100],
                value=form.slug[:100],
            )
        )

        if len(choices) >= 25:
            break

    return choices


class ApplicationsCog(commands.Cog):
    """Application form builder, questions, and persistent panels."""

    application_group = app_commands.Group(
        name="application",
        description="Configure and publish application forms.",
        guild_only=True,
    )
    form_group = app_commands.Group(
        name="form",
        description="Create and configure application forms.",
        parent=application_group,
    )
    question_group = app_commands.Group(
        name="question",
        description="Manage application form questions.",
        parent=application_group,
    )

    def __init__(self, bot):
        self.bot = bot

    async def cog_app_command_error(self, interaction, error):
        if isinstance(error, app_commands.CheckFailure):
            if not interaction.response.is_done():
                await _reply(
                    interaction,
                    "❌ You do not have permission to use this command.",
                )
            return

        logger.error(
            "Application command failed: %s", type(error).__name__
        )

    async def _guild_and_form(self, interaction, slug):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "❌ This command can only be used in a server.",
            )
            return None, None

        form = await asyncio.to_thread(
            db.get_application_form_by_slug, guild.id, slug
        )

        if form is None:
            await _reply(
                interaction,
                f"❌ Application form `{db.application_slug(slug) or slug}` "
                "was not found in this server.",
            )
            return guild, None

        return guild, form

    @form_group.command(
        name="create", description="Create a new application form."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        slug="Short unique name for the form (letters, numbers, hyphens).",
        title="Title shown on embeds and panels.",
        review_channel="Channel where new submissions will be reviewed.",
        description="Optional description shown on the panel.",
        reviewer_role="Optional role allowed to review submissions.",
        accept_role="Optional role granted when a submission is accepted.",
        remove_role="Optional role removed when a submission is accepted.",
        required_role="Optional role required before a member can apply.",
        min_account_days="Minimum account age in days required to apply.",
        cooldown_hours="Hours a member must wait between submissions.",
        button_label="Label for the panel Apply button.",
        button_emoji="Optional Unicode or custom emoji for the Apply button.",
    )
    async def form_create(
        self,
        interaction: discord.Interaction,
        slug: str,
        title: str,
        review_channel: discord.TextChannel,
        description: Optional[str] = None,
        reviewer_role: Optional[discord.Role] = None,
        accept_role: Optional[discord.Role] = None,
        remove_role: Optional[discord.Role] = None,
        required_role: Optional[discord.Role] = None,
        min_account_days: app_commands.Range[int, 0, 3650] = 0,
        cooldown_hours: app_commands.Range[int, 0, 8760] = 0,
        button_label: str = DEFAULT_BUTTON_LABEL,
        button_emoji: Optional[str] = None,
    ):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "❌ This command can only be used in a server.",
            )
            return

        cleaned_slug = db.application_slug(slug)

        if not cleaned_slug:
            await _reply(
                interaction,
                "❌ Form slug must contain letters or numbers.",
            )
            return

        cleaned_title = str(title or "").strip()

        if not cleaned_title:
            await _reply(interaction, "❌ Form title is required.")
            return

        if len(cleaned_title) > FORM_TITLE_MAX_LENGTH:
            await _reply(
                interaction,
                f"❌ Form title must be {FORM_TITLE_MAX_LENGTH} characters "
                "or fewer.",
            )
            return

        cleaned_description = (
            str(description).strip() if description is not None else ""
        ) or None

        if (
            cleaned_description is not None
            and len(cleaned_description) > FORM_DESCRIPTION_MAX_LENGTH
        ):
            await _reply(
                interaction,
                f"❌ Form description must be {FORM_DESCRIPTION_MAX_LENGTH} "
                "characters or fewer.",
            )
            return

        cleaned_button_label = (
            str(button_label or "").strip() or DEFAULT_BUTTON_LABEL
        )

        if len(cleaned_button_label) > BUTTON_LABEL_MAX_LENGTH:
            await _reply(
                interaction,
                f"❌ Button label must be {BUTTON_LABEL_MAX_LENGTH} "
                "characters or fewer.",
            )
            return

        try:
            cleaned_emoji = _clean_emoji_text(button_emoji)
        except ValueError:
            await _reply(
                interaction,
                "❌ That emoji is not valid. Use a Unicode emoji or a custom "
                "emoji like `<:name:id>`.",
            )
            return

        try:
            review_channel_id = _resolve_target_id(
                review_channel, guild, "channel"
            )
            reviewer_role_id = _resolve_target_id(
                reviewer_role, guild, "role"
            )
            accept_role_id = _resolve_target_id(
                accept_role, guild, "role"
            )
            remove_role_id = _resolve_target_id(
                remove_role, guild, "role"
            )
            required_role_id = _resolve_target_id(
                required_role, guild, "role"
            )
        except ValueError as error:
            await _reply(interaction, f"❌ {str(error).capitalize()}.")
            return

        min_days = int(min_account_days)

        if min_days < 0 or min_days > MIN_ACCOUNT_DAYS_MAX:
            await _reply(
                interaction,
                "❌ Minimum account days must be between 0 and "
                f"{MIN_ACCOUNT_DAYS_MAX}.",
            )
            return

        cooldown = int(cooldown_hours)

        if cooldown < 0 or cooldown > COOLDOWN_HOURS_MAX:
            await _reply(
                interaction,
                "❌ Cooldown hours must be between 0 and "
                f"{COOLDOWN_HOURS_MAX}.",
            )
            return

        existing = await asyncio.to_thread(
            db.get_application_form_by_slug, guild.id, cleaned_slug
        )

        if existing is not None:
            await _reply(
                interaction,
                f"❌ An application form with slug `{cleaned_slug}` already "
                "exists.",
            )
            return

        try:
            form_id = await asyncio.to_thread(
                db.create_application_form,
                guild.id,
                cleaned_slug,
                cleaned_title,
                description=cleaned_description,
                review_channel_id=review_channel_id,
                reviewer_role_id=reviewer_role_id,
                accept_role_id=accept_role_id,
                remove_role_id=remove_role_id,
                required_role_id=required_role_id,
                min_account_days=min_days,
                cooldown_hours=cooldown,
                button_label=cleaned_button_label,
                button_emoji=cleaned_emoji,
                created_by=getattr(interaction.user, "id", None),
            )
        except ValueError as error:
            await _reply(interaction, f"❌ Could not create form: {error}.")
            return

        await _reply(
            interaction,
            f"✅ Application form **{cleaned_title}** (`{cleaned_slug}`) "
            f"created (ID `{form_id}`). Add questions with "
            "`/application question add`, then post it with "
            "`/application panel`.",
        )

    @form_group.command(
        name="config",
        description="Update an existing application form.",
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(
        slug="Slug of the application form to update.",
        title="New title for the form.",
        description="New description (empty clears it).",
        review_channel="New channel for reviewing submissions.",
        reviewer_role="New reviewer role.",
        accept_role="New role granted on acceptance.",
        remove_role="New role removed on acceptance.",
        required_role="New role required to apply.",
        min_account_days="Minimum account age in days.",
        cooldown_hours="Submission cooldown in hours.",
        button_label="New label for the panel Apply button.",
        button_emoji="New Apply button emoji (empty clears it).",
    )
    async def form_config(
        self,
        interaction: discord.Interaction,
        slug: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        review_channel: Optional[discord.TextChannel] = None,
        reviewer_role: Optional[discord.Role] = None,
        accept_role: Optional[discord.Role] = None,
        remove_role: Optional[discord.Role] = None,
        required_role: Optional[discord.Role] = None,
        min_account_days: Optional[app_commands.Range[int, 0, 3650]] = None,
        cooldown_hours: Optional[app_commands.Range[int, 0, 8760]] = None,
        button_label: Optional[str] = None,
        button_emoji: Optional[str] = None,
    ):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        updates = {}

        if title is not None:
            cleaned_title = str(title).strip()

            if not cleaned_title:
                await _reply(interaction, "❌ Form title cannot be empty.")
                return

            if len(cleaned_title) > FORM_TITLE_MAX_LENGTH:
                await _reply(
                    interaction,
                    f"❌ Form title must be {FORM_TITLE_MAX_LENGTH} "
                    "characters or fewer.",
                )
                return

            updates["title"] = cleaned_title

        if description is not None:
            cleaned_description = str(description).strip() or None

            if (
                cleaned_description is not None
                and len(cleaned_description) > FORM_DESCRIPTION_MAX_LENGTH
            ):
                await _reply(
                    interaction,
                    f"❌ Form description must be "
                    f"{FORM_DESCRIPTION_MAX_LENGTH} characters or fewer.",
                )
                return

            updates["description"] = cleaned_description

        try:
            if review_channel is not None:
                updates["review_channel_id"] = _resolve_target_id(
                    review_channel, guild, "channel"
                )

            for field_name, role in (
                ("reviewer_role_id", reviewer_role),
                ("accept_role_id", accept_role),
                ("remove_role_id", remove_role),
                ("required_role_id", required_role),
            ):
                if role is not None:
                    updates[field_name] = _resolve_target_id(
                        role, guild, "role"
                    )
        except ValueError as error:
            await _reply(interaction, f"❌ {str(error).capitalize()}.")
            return

        if min_account_days is not None:
            min_days = int(min_account_days)

            if min_days < 0 or min_days > MIN_ACCOUNT_DAYS_MAX:
                await _reply(
                    interaction,
                    "❌ Minimum account days must be between 0 and "
                    f"{MIN_ACCOUNT_DAYS_MAX}.",
                )
                return

            updates["min_account_days"] = min_days

        if cooldown_hours is not None:
            cooldown = int(cooldown_hours)

            if cooldown < 0 or cooldown > COOLDOWN_HOURS_MAX:
                await _reply(
                    interaction,
                    "❌ Cooldown hours must be between 0 and "
                    f"{COOLDOWN_HOURS_MAX}.",
                )
                return

            updates["cooldown_hours"] = cooldown

        if button_label is not None:
            cleaned_label = str(button_label).strip()

            if not cleaned_label:
                await _reply(
                    interaction, "❌ Button label cannot be empty."
                )
                return

            if len(cleaned_label) > BUTTON_LABEL_MAX_LENGTH:
                await _reply(
                    interaction,
                    f"❌ Button label must be {BUTTON_LABEL_MAX_LENGTH} "
                    "characters or fewer.",
                )
                return

            updates["button_label"] = cleaned_label

        if button_emoji is not None:
            try:
                updates["button_emoji"] = _clean_emoji_text(button_emoji)
            except ValueError:
                await _reply(
                    interaction,
                    "❌ That emoji is not valid. Use a Unicode emoji or a "
                    "custom emoji like `<:name:id>`.",
                )
                return

        changed = {
            name: value
            for name, value in updates.items()
            if getattr(form, name) != value
        }

        if not changed:
            await _reply(interaction, "ℹ️ No changes were applied.")
            return

        try:
            updated_ok = await asyncio.to_thread(
                db.update_application_form, form.form_id, **changed
            )
        except ValueError as error:
            await _reply(interaction, f"❌ Could not update form: {error}.")
            return

        if not updated_ok:
            await _reply(interaction, "❌ Application form was not found.")
            return

        updated_form = await asyncio.to_thread(
            db.get_application_form, form.form_id
        )
        panel_fields = {
            "title",
            "description",
            "button_label",
            "button_emoji",
        }
        refreshed = True

        if (
            updated_form is not None
            and updated_form.panel_message_id
            and panel_fields & set(changed)
        ):
            refreshed = await _refresh_application_panel_message(
                guild, self.bot, updated_form.form_id
            )

        changed_names = ", ".join(sorted(changed))
        text = (
            f"✅ Application form `{form.slug}` updated: {changed_names}."
        )

        if not refreshed:
            text += (
                " The live panel message could not be refreshed; check my "
                "permissions or repost it with `/application panel`."
            )

        await _reply(interaction, text)

    @form_group.command(
        name="list", description="List application forms in this server."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    async def form_list(self, interaction: discord.Interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            await _reply(
                interaction,
                "❌ This command can only be used in a server.",
            )
            return

        forms = await asyncio.to_thread(db.list_application_forms, guild.id)

        if not forms:
            await _reply(
                interaction,
                "ℹ️ No application forms are configured yet. Use "
                "`/application form create` to add one.",
            )
            return

        question_counts = {}

        for form in forms:
            question_counts[form.form_id] = await asyncio.to_thread(
                db.count_application_questions, form.form_id
            )

        embeds = _form_list_embeds(forms, question_counts)
        await _reply(interaction, embed=embeds[0])

        for embed in embeds[1:]:
            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not send application form list page for guild %s: "
                    "%s",
                    guild.id,
                    type(error).__name__,
                )
                break

    @form_group.command(
        name="toggle",
        description="Open or close submissions for an application form.",
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(slug="Slug of the application form to toggle.")
    async def form_toggle(self, interaction: discord.Interaction, slug: str):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        new_state = not bool(form.is_open)
        await asyncio.to_thread(
            db.set_application_form_open, form.form_id, new_state
        )
        updated = await asyncio.to_thread(
            db.get_application_form, form.form_id
        )
        refreshed = True

        if updated is not None and updated.panel_message_id:
            refreshed = await _refresh_application_panel_message(
                guild, self.bot, updated.form_id
            )

        state_text = "open" if new_state else "closed"
        text = (
            f"✅ Applications for **{form.title}** (`{form.slug}`) are now "
            f"**{state_text}**."
        )

        if updated is None or not updated.panel_message_id:
            text += " No panel is posted yet; use `/application panel`."
        elif not refreshed:
            text += (
                " The live panel message could not be refreshed; check my "
                "permissions or repost it with `/application panel`."
            )

        await _reply(interaction, text)

    @form_group.command(
        name="delete", description="Delete an application form."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(slug="Slug of the application form to delete.")
    async def form_delete(self, interaction: discord.Interaction, slug: str):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        had_panel = bool(form.panel_channel_id and form.panel_message_id)
        removed_panel = False

        if had_panel:
            removed_panel = await _delete_application_panel_message(
                guild, self.bot, form
            )

        await asyncio.to_thread(db.delete_application_form, form.form_id)
        _stop_application_panel_view(self.bot, form.form_id)
        text = f"✅ Application form `{form.slug}` was deleted."

        if had_panel:
            if removed_panel:
                text += " The live panel message was also removed."
            else:
                text += (
                    " The live panel message may still be visible and could "
                    "not be removed automatically."
                )

        await _reply(interaction, text)

    @question_group.command(
        name="add", description="Add a question to an application form."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(
        slug="Slug of the application form.",
        prompt="Question text shown to applicants.",
        field_type="Question input type.",
        options="Comma-separated choices (required for choice questions).",
        required="Whether applicants must answer this question.",
        placeholder="Optional placeholder text.",
        max_length="Optional maximum answer length (1-4000).",
    )
    async def question_add(
        self,
        interaction: discord.Interaction,
        slug: str,
        prompt: str,
        field_type: Literal["short", "paragraph", "yes_no", "choice"],
        options: Optional[str] = None,
        required: bool = True,
        placeholder: Optional[str] = None,
        max_length: Optional[app_commands.Range[int, 1, 4000]] = None,
    ):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        cleaned_prompt = str(prompt or "").strip()

        if not cleaned_prompt:
            await _reply(interaction, "❌ Question prompt is required.")
            return

        if len(cleaned_prompt) > QUESTION_PROMPT_MAX_LENGTH:
            await _reply(
                interaction,
                f"❌ Question prompt must be {QUESTION_PROMPT_MAX_LENGTH} "
                "characters or fewer.",
            )
            return

        cleaned_placeholder = (
            str(placeholder).strip() if placeholder is not None else ""
        ) or None

        if (
            cleaned_placeholder is not None
            and len(cleaned_placeholder) > QUESTION_PLACEHOLDER_MAX_LENGTH
        ):
            await _reply(
                interaction,
                f"❌ Placeholder must be {QUESTION_PLACEHOLDER_MAX_LENGTH} "
                "characters or fewer.",
            )
            return

        if max_length is not None:
            max_length_value = int(max_length)

            if (
                max_length_value < 1
                or max_length_value > QUESTION_MAX_LENGTH_MAX
            ):
                await _reply(
                    interaction,
                    "❌ Maximum length must be between 1 and "
                    f"{QUESTION_MAX_LENGTH_MAX}.",
                )
                return
        else:
            max_length_value = None

        option_values = None

        if field_type == "choice":
            if options is None or not str(options).strip():
                await _reply(
                    interaction,
                    "❌ Choice questions require "
                    f"{CHOICE_MIN_OPTIONS}-{CHOICE_MAX_OPTIONS} "
                    "comma-separated options.",
                )
                return

            option_values = [
                part.strip()
                for part in str(options).split(",")
                if part.strip()
            ]

            if len(option_values) < CHOICE_MIN_OPTIONS:
                await _reply(
                    interaction,
                    f"❌ Choice questions require at least "
                    f"{CHOICE_MIN_OPTIONS} options.",
                )
                return

            if len(option_values) > CHOICE_MAX_OPTIONS:
                await _reply(
                    interaction,
                    f"❌ Choice questions allow at most "
                    f"{CHOICE_MAX_OPTIONS} options.",
                )
                return

            if any(
                len(value) > QUESTION_OPTION_MAX_LENGTH
                for value in option_values
            ):
                await _reply(
                    interaction,
                    f"❌ Each choice option must be "
                    f"{QUESTION_OPTION_MAX_LENGTH} characters or fewer.",
                )
                return
        elif options is not None and str(options).strip():
            await _reply(
                interaction,
                "❌ Options are only supported for `choice` questions.",
            )
            return

        try:
            question_id = await asyncio.to_thread(
                db.add_application_question,
                form.form_id,
                guild.id,
                cleaned_prompt,
                field_type,
                options=option_values,
                required=bool(required),
                placeholder=cleaned_placeholder,
                max_length=max_length_value,
            )
        except ValueError as error:
            await _reply(
                interaction, f"❌ Could not add question: {error}."
            )
            return

        questions = await asyncio.to_thread(
            db.list_application_questions, form.form_id
        )
        position = next(
            (
                question.position
                for question in questions
                if question.question_id == question_id
            ),
            len(questions),
        )
        requirement = "required" if required else "optional"
        await _reply(
            interaction,
            f"✅ Added question #{position} to `{form.slug}` "
            f"({field_type}, {requirement}).",
        )

    @question_group.command(
        name="list", description="List questions on an application form."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(slug="Slug of the application form.")
    async def question_list(self, interaction: discord.Interaction, slug: str):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        questions = await asyncio.to_thread(
            db.list_application_questions, form.form_id
        )

        if not questions:
            await _reply(
                interaction,
                f"ℹ️ `{form.slug}` has no questions configured yet. Use "
                "`/application question add` to add one.",
            )
            return

        embeds = _question_list_embeds(form, questions)
        await _reply(interaction, embed=embeds[0])

        for embed in embeds[1:]:
            try:
                await interaction.followup.send(embed=embed, ephemeral=True)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not send question list page for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                break

    @question_group.command(
        name="remove", description="Remove a question from an application form."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(
        slug="Slug of the application form.",
        position="Position number of the question to remove.",
    )
    async def question_remove(
        self,
        interaction: discord.Interaction,
        slug: str,
        position: int,
    ):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        position = int(position)

        if position < 1 or position > QUESTIONS_MAX:
            await _reply(
                interaction,
                f"❌ Position must be between 1 and {QUESTIONS_MAX}.",
            )
            return

        removed = await asyncio.to_thread(
            db.remove_application_question, form.form_id, position
        )

        if not removed:
            await _reply(
                interaction,
                f"❌ `{form.slug}` has no question at position {position}.",
            )
            return

        remaining = await asyncio.to_thread(
            db.count_application_questions, form.form_id
        )
        await _reply(
            interaction,
            f"✅ Removed question #{position} from `{form.slug}`. "
            f"{remaining} question(s) remain.",
        )

    @question_group.command(
        name="move", description="Move a question to a new position."
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(
        slug="Slug of the application form.",
        position="Current position number of the question.",
        new_position="New position number for the question.",
    )
    async def question_move(
        self,
        interaction: discord.Interaction,
        slug: str,
        position: int,
        new_position: int,
    ):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        position = int(position)
        new_position = int(new_position)
        questions = await asyncio.to_thread(
            db.list_application_questions, form.form_id
        )
        total = len(questions)

        if total == 0:
            await _reply(
                interaction,
                f"❌ `{form.slug}` has no questions to move.",
            )
            return

        if position < 1 or position > total:
            await _reply(
                interaction,
                f"❌ Position must be between 1 and {total}.",
            )
            return

        if new_position < 1 or new_position > total:
            await _reply(
                interaction,
                f"❌ New position must be between 1 and {total}.",
            )
            return

        if position == new_position:
            await _reply(
                interaction,
                f"ℹ️ Question #{position} is already at position "
                f"{new_position}.",
            )
            return

        moved = await asyncio.to_thread(
            db.move_application_question,
            form.form_id,
            position,
            new_position,
        )

        if not moved:
            await _reply(
                interaction,
                "❌ Could not move that question. Please try again.",
            )
            return

        await _reply(
            interaction,
            f"✅ Moved question #{position} to position #{new_position} "
            f"on `{form.slug}`.",
        )

    @application_group.command(
        name="panel",
        description="Post or repost a persistent application panel.",
    )
    @modules_runtime.require_module(APPLICATION_MODULE_ID)
    @_admin_required
    @app_commands.autocomplete(slug=_form_slug_autocomplete)
    @app_commands.describe(
        slug="Slug of the application form to publish.",
        channel="Text channel for the panel (default: current channel).",
    )
    async def panel(
        self,
        interaction: discord.Interaction,
        slug: str,
        channel: Optional[discord.TextChannel] = None,
    ):
        guild, form = await self._guild_and_form(interaction, slug)

        if guild is None or form is None:
            return

        target_channel = channel or getattr(interaction, "channel", None)

        if target_channel is None or not callable(
            getattr(target_channel, "send", None)
        ):
            await _reply(
                interaction,
                "❌ I could not resolve a text channel for the panel.",
            )
            return

        target_guild = getattr(target_channel, "guild", None)

        if (
            target_guild is not None
            and getattr(target_guild, "id", None) != guild.id
        ):
            await _reply(
                interaction,
                "❌ That channel belongs to another server.",
            )
            return

        embed = _application_panel_embed(form)
        view = _build_application_panel_view(form, bot=self.bot)

        try:
            message = await target_channel.send(embed=embed, view=view)
        except (discord.Forbidden, discord.HTTPException) as error:
            logger.warning(
                "Could not post application panel for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            await _reply(
                interaction,
                "❌ I could not post the application panel. Check my Send "
                "Messages and Embed Links permissions.",
            )
            return

        message_id = getattr(message, "id", None)

        if message_id is None:
            await _reply(
                interaction,
                "❌ Discord did not return the posted panel message.",
            )
            return

        await asyncio.to_thread(
            db.set_application_form_panel,
            form.form_id,
            target_channel.id,
            message_id,
        )
        updated = await asyncio.to_thread(
            db.get_application_form, form.form_id
        )
        old_view = None

        if self.bot is not None:
            cache = getattr(self.bot, "_application_panel_views", None)

            if isinstance(cache, dict):
                old_view = cache.get(form.form_id)

            _install_application_panel_view(
                self.bot, view, old_view=old_view
            )

        jump_url = getattr(message, "jump_url", None) or (
            f"https://discord.com/channels/{guild.id}/{target_channel.id}/"
            f"{message_id}"
        )
        mention = getattr(
            target_channel, "mention", f"<#{target_channel.id}>"
        )
        title = updated.title if updated is not None else form.title
        await _reply(
            interaction,
            f"✅ Application panel for **{title}** (`{form.slug}`) posted "
            f"in {mention}. [Jump to panel]({jump_url})",
        )


async def setup(bot):
    await bot.add_cog(ApplicationsCog(bot))
