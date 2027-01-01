"""Community self-roles cog: self-assignable role panels with dropdowns, buttons, or /iam."""

import asyncio
import functools
import json
import logging
import re
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.self_roles")

SELFROLES_MODULE_ID = "community.reaction_roles"
_MAX_OPTIONS_PER_SELECT = 25
_MAX_ACTION_ROWS = 5
_MAX_BUTTONS_PER_ROW = 5
_MAX_BUTTON_LABEL_LENGTH = 80
_MAX_LABEL_LENGTH = 100
_MAX_OPTION_DESCRIPTION_LENGTH = 100
_MAX_PANEL_DESCRIPTION_LENGTH = 2000
_MAX_PLACEHOLDER_LENGTH = 150
_MAX_NAME_LENGTH = 80
_MAX_TITLE_LENGTH = 256
_MAX_FOOTER_LENGTH = 500
_MAX_FIELD_LENGTH = 1024
_MAX_TEXT_DISPLAY_LENGTH = 4000
_MAX_V2_COMPONENTS = 40
PANEL_REFRESH_DEBOUNCE_SECONDS = 2.0
PANEL_COUNT_REFRESH_SECONDS = 60.0

_CUSTOM_EMOJI_RE = re.compile(r"^<a?:[A-Za-z0-9_]{2,32}:\d{17,20}>$")
_UNICODE_EMOJI_RE = re.compile(
    r"^(?:[0-9#*]\uFE0F?\u20E3|"
    r"[\U0001F000-\U0001FAFF\u2300-\U000023FF\u2600-\U000027BF\u2B00-\U00002BFF\u00A9\u00AE]"
    r"[\U0001F3FB-\U0001F3FF\uFE0F\u200D\U0001F000-\U0001FAFF\u2300-\U000023FF\u2600-\U000027BF\u2B00-\U00002BFF]*)$"
)
_CUSTOM_ID_RE = re.compile(r"^sr_sel:(\d+):(\d+):(\d+)$")
_BUTTON_CUSTOM_ID_RE = re.compile(r"^sr_btn:(\d+):(\d+):(\d+)$")

PANEL_RENDER_V2 = "v2"
PANEL_RENDER_CLASSIC = "classic"

SELFROLE_PANEL_CHOICES = [
    app_commands.Choice(name="Components V2", value=PANEL_RENDER_V2),
    app_commands.Choice(name="Classic Embed", value=PANEL_RENDER_CLASSIC),
]

MENU_MODE_CHOICES = [
    app_commands.Choice(name="Toggle (multi-select)", value="toggle"),
    app_commands.Choice(name="Single (exclusive)", value="single"),
]

MENU_DISPLAY_CHOICES = [
    app_commands.Choice(name="Dropdown", value="dropdown"),
    app_commands.Choice(name="Buttons", value="buttons"),
]


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


async def _reply(interaction, text=None, *, embed=None, view=None):
    kwargs = {
        "ephemeral": True,
        "allowed_mentions": discord.AllowedMentions.none(),
    }
    if embed is not None:
        kwargs["embed"] = embed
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
                "You need **Manage Server** to use this command.",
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

    if _CUSTOM_EMOJI_RE.match(text) or _UNICODE_EMOJI_RE.match(text):
        return text

    return None


def _parse_selfrole_color(value):
    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError("color must be a 24-bit integer")

    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.startswith("#"):
            text = text[1:]
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
            raise ValueError("color must be #RRGGBB or RRGGBB")
        parsed = int(text, 16)
    else:
        raise ValueError("color must be a 24-bit integer")

    if parsed < 0 or parsed > 0xFFFFFF:
        raise ValueError("color must be between 0x000000 and 0xFFFFFF")

    return parsed


def _can_assign_role(guild, role, me=None):
    if me is None:
        me = getattr(guild, "me", None)

    if me is None:
        return False, "the bot member is not cached"

    if role.is_default():
        return False, "`@everyone` cannot be used as a self-role"

    if role.managed:
        return False, "integration or bot-managed roles cannot be used as self-roles"

    permissions = getattr(me, "guild_permissions", None)
    if not getattr(permissions, "manage_roles", False):
        return False, "the bot lacks **Manage Roles**"

    top_role = getattr(me, "top_role", None)
    if top_role is None or top_role.position <= role.position:
        return False, "the role is above the bot's highest role"

    return True, ""


def _load_message_ids(raw_json):
    try:
        parsed = json.loads(raw_json or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    ids = []
    for item in parsed:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def _truncate_lines(lines, limit=_MAX_PANEL_DESCRIPTION_LENGTH):
    output = []
    total = 0
    for line in lines:
        extra = len(line) + (1 if output else 0)
        if total + extra > limit:
            break
        output.append(line)
        total += extra
    return "\n".join(output)


def _split_text_safely(text, limit=_MAX_FIELD_LENGTH):
    """Split text along newlines/spaces so role mentions are not cut in half."""
    chunks = []
    current = ""

    for line in text.splitlines():
        if len(line) > limit:
            parts = line.split(" ")
        else:
            parts = [line]

        for idx, part in enumerate(parts):
            sep = ("\n" if idx == 0 else " ") if current else ""
            if len(current) + len(sep) + len(part) <= limit:
                current += sep + part
            else:
                if current:
                    chunks.append(current)
                current = part[:limit]

    if current:
        chunks.append(current)

    return chunks


def _menu_display(menu):
    return getattr(menu, "display", "dropdown") or "dropdown"


def _menu_show_counts(menu):
    return bool(getattr(menu, "show_counts", 0))


def _role_member_count(guild, role_id):
    """Best-effort member count; incomplete role caches must not break rendering."""
    if guild is None:
        return 0

    try:
        role = guild.get_role(role_id)
    except Exception:
        role = None
    if role is None:
        return 0

    try:
        members = getattr(role, "members", None)
        if members is not None:
            return len(members)
    except Exception:
        pass

    count = 0
    try:
        guild_members = getattr(guild, "members", None) or ()
        for member in guild_members:
            roles = getattr(member, "roles", None) or ()
            try:
                if role in roles or any(
                    getattr(candidate, "id", None) == role_id for candidate in roles
                ):
                    count += 1
            except Exception:
                continue
    except Exception:
        return 0
    return count


def _active_menu_entries(menus, options_by_menu):
    entries = []
    for menu in menus:
        options = [
            opt for opt in options_by_menu.get(menu.menu_id, []) if opt is not None
        ]
        if options:
            entries.append((menu, options))
    return entries


def _format_menu_section(menu, options, guild):
    lines = [f"### {menu.name}"]
    show_counts = _menu_show_counts(menu)
    for opt in options:
        role = guild.get_role(opt.role_id) if guild is not None else None
        if role is not None:
            role_ref = role.mention
        else:
            role_ref = f"`<@&{opt.role_id}>` (deleted)"
        emoji = _parse_emoji(opt.emoji) if opt.emoji else None
        line = f"{emoji} {role_ref}" if emoji else role_ref
        if show_counts:
            line += f" ({_role_member_count(guild, opt.role_id)})"
        lines.append(line)
    return "\n".join(lines)


def _menu_overview_sections(panel, menus, guild, options_by_menu):
    if not panel.show_overview:
        return []
    sections = []
    for menu, options in _active_menu_entries(menus, options_by_menu):
        section = _format_menu_section(menu, options, guild)
        sections.append(section[:_MAX_TEXT_DISPLAY_LENGTH])
    return sections


def _format_panel_overview(panel, menus, guild, options_by_menu):
    """Format the per-menu overview sections for a panel."""
    sections = _menu_overview_sections(panel, menus, guild, options_by_menu)
    if not sections:
        return None
    return "\n\n".join(sections)


def _copy_menus(menus, options_by_menu):
    if options_by_menu is None:
        return list(menus)
    return [menu for menu, _ in _active_menu_entries(menus, options_by_menu)]


def _default_panel_description(menus, options_by_menu=None):
    active = _copy_menus(menus, options_by_menu)
    if not active:
        return "No role options are configured yet."

    has_buttons = any(_menu_display(menu) == "buttons" for menu in active)
    has_dropdown = any(_menu_display(menu) != "buttons" for menu in active)
    if has_buttons and has_dropdown:
        return "Pick your roles from the dropdowns and buttons below."
    if has_buttons:
        return "Pick your roles from the buttons below."
    return "Pick your roles from the dropdowns below."


def _default_panel_footer(menus, options_by_menu=None):
    active = _copy_menus(menus, options_by_menu)
    if not active:
        return None

    toggle_dropdown = any(
        _menu_display(menu) != "buttons"
        and getattr(menu, "mode", "toggle") == "toggle"
        for menu in active
    )
    toggle_buttons = any(
        _menu_display(menu) == "buttons"
        and getattr(menu, "mode", "toggle") == "toggle"
        for menu in active
    )
    has_single = any(getattr(menu, "mode", "toggle") == "single" for menu in active)
    parts = []
    if toggle_dropdown:
        parts.append("Select a dropdown option again to remove it.")
    if toggle_buttons:
        parts.append("Click a role button again to remove it.")
    if has_single:
        parts.append("Single-select menus replace your previous choice.")
    return " ".join(parts) or None


def _stored_text(value):
    if value is None:
        return None
    text = str(value)
    return text if text.strip() else None


def _effective_panel_description(panel, menus, options_by_menu=None):
    stored = _stored_text(getattr(panel, "description", None))
    if stored is not None:
        return stored
    return _default_panel_description(menus, options_by_menu)


def _effective_panel_footer(panel, menus, options_by_menu=None):
    stored = _stored_text(getattr(panel, "footer_text", None))
    if stored is not None:
        return stored
    return _default_panel_footer(menus, options_by_menu)


def _chunk_options(options, chunk_size=_MAX_OPTIONS_PER_SELECT):
    """Split options into chunks of max size."""
    return [options[i:i + chunk_size] for i in range(0, len(options), chunk_size)]


def _collect_action_batches(menus, options_by_menu, batch_size=_MAX_ACTION_ROWS):
    """Collect select and button row entries grouped into message-sized batches."""
    entries = []
    for menu in menus:
        options = [opt for opt in options_by_menu.get(menu.menu_id, []) if opt is not None]
        if not options:
            continue
        if _menu_display(menu) == "buttons":
            chunks = _chunk_options(options, _MAX_BUTTONS_PER_ROW)
            kind = "buttons"
        else:
            chunks = _chunk_options(options, _MAX_OPTIONS_PER_SELECT)
            kind = "select"
        total_chunks = len(chunks)
        for chunk_index, chunk in enumerate(chunks):
            entries.append((kind, menu, chunk_index, total_chunks, chunk))

    if not entries:
        return [[]]

    return [entries[i:i + batch_size] for i in range(0, len(entries), batch_size)]


def _label_with_count(label, count, limit):
    suffix = f" ({count})"
    base = str(label)
    allowed = max(0, limit - len(suffix))
    return f"{base[:allowed]}{suffix}"[:limit]


def _button_label(menu, opt, guild, paired_with_list):
    if not _menu_show_counts(menu):
        return opt.label[:_MAX_BUTTON_LABEL_LENGTH]
    count = _role_member_count(guild, opt.role_id)
    if paired_with_list:
        return str(count)[:_MAX_BUTTON_LABEL_LENGTH]
    return _label_with_count(opt.label, count, _MAX_BUTTON_LABEL_LENGTH)


def _build_button_components(menu, chunk, guild=None, *, paired_with_list=False):
    buttons = []
    for opt in chunk:
        emoji = _parse_emoji(opt.emoji) if opt.emoji else None
        buttons.append(
            discord.ui.Button(
                label=_button_label(menu, opt, guild, paired_with_list),
                emoji=emoji,
                custom_id=f"sr_btn:{menu.panel_id}:{menu.menu_id}:{opt.option_id}",
                style=discord.ButtonStyle.secondary,
            )
        )
    return buttons


def _build_action_row(entry, guild=None, *, paired_with_list=False):
    kind, menu, chunk_index, total_chunks, chunk = entry
    if kind == "buttons":
        return discord.ui.ActionRow(
            *_build_button_components(
                menu, chunk, guild, paired_with_list=paired_with_list
            )
        )
    return discord.ui.ActionRow(
        _build_select_component(menu, chunk, chunk_index, total_chunks, guild)
    )


def _build_select_component(
    menu, chunk, chunk_index, total_chunks, guild=None
):
    select_options = []
    for opt in chunk:
        emoji = _parse_emoji(opt.emoji) if opt.emoji else None
        label = opt.label
        if _menu_show_counts(menu):
            label = _label_with_count(
                label, _role_member_count(guild, opt.role_id), _MAX_LABEL_LENGTH
            )
        else:
            label = label[:_MAX_LABEL_LENGTH]
        select_options.append(
            discord.SelectOption(
                label=label,
                value=str(opt.option_id),
                description=(opt.description[:_MAX_OPTION_DESCRIPTION_LENGTH] if opt.description else None),
                emoji=emoji,
            )
        )

    base_placeholder = menu.placeholder or f"Select from {menu.name}..."
    if total_chunks > 1:
        suffix = f" ({chunk_index + 1}/{total_chunks})"
        placeholder = f"{base_placeholder[:_MAX_PLACEHOLDER_LENGTH - len(suffix)]}{suffix}"
    else:
        placeholder = base_placeholder[:_MAX_PLACEHOLDER_LENGTH]

    if menu.mode == "single":
        max_values = 1
    else:
        requested_max = menu.max_values if menu.max_values is not None else len(chunk)
        max_values = max(1, min(requested_max, len(chunk), _MAX_OPTIONS_PER_SELECT))

    min_values = max(0, min(menu.min_values, max_values))
    custom_id = f"sr_sel:{menu.panel_id}:{menu.menu_id}:{chunk_index}"

    return discord.ui.Select(
        placeholder=placeholder,
        options=select_options,
        min_values=min_values,
        max_values=max_values,
        custom_id=custom_id,
    )


def _build_v2_components(panel, menus, guild, options_by_menu):
    """Build Components V2 items for a panel (single-list helper)."""
    components = []
    description = _effective_panel_description(panel, menus, options_by_menu)
    footer = _effective_panel_footer(panel, menus, options_by_menu)
    sections = _menu_overview_sections(panel, menus, guild, options_by_menu)

    if panel.title:
        components.append(discord.ui.TextDisplay(f"## {panel.title}"))
    if description:
        components.append(
            discord.ui.TextDisplay(description[:_MAX_TEXT_DISPLAY_LENGTH])
        )

    if sections:
        for section in sections:
            components.append(discord.ui.TextDisplay(section))
        components.append(discord.ui.Separator())

    paired_with_list = bool(getattr(panel, "show_overview", True))
    batches = _collect_action_batches(menus, options_by_menu, batch_size=_MAX_ACTION_ROWS)
    entries = [entry for batch in batches for entry in batch]
    for entry in entries:
        components.append(
            _build_action_row(entry, guild, paired_with_list=paired_with_list)
        )

    if footer:
        components.append(
            discord.ui.TextDisplay(f"-# {footer[:_MAX_FOOTER_LENGTH]}")
        )

    return components


def _v2_component_count(component):
    children = getattr(component, "children", None) or ()
    return 1 + sum(_v2_component_count(child) for child in children)


def _v2_view_component_count(view):
    return sum(_v2_component_count(child) for child in view.children)


def _build_v2_views(panel, menus, guild, options_by_menu):
    """Pack Components V2 messages within 5 action rows and 40 components each."""
    description = _effective_panel_description(panel, menus, options_by_menu)
    footer = _effective_panel_footer(panel, menus, options_by_menu)
    sections = _menu_overview_sections(panel, menus, guild, options_by_menu)
    paired_with_list = bool(getattr(panel, "show_overview", True))

    batches = _collect_action_batches(menus, options_by_menu, batch_size=_MAX_ACTION_ROWS)
    entries = [entry for batch in batches for entry in batch]
    rows = [
        _build_action_row(entry, guild, paired_with_list=paired_with_list)
        for entry in entries
    ]

    states = []

    def new_state(is_continuation):
        children = []
        if is_continuation:
            cont_title = panel.title or "Self Roles"
            children.append(discord.ui.TextDisplay(f"{cont_title} (cont.)"))
        state = {
            "children": children,
            "count": 1 + len(children),
            "rows": 0,
        }
        states.append(state)
        return state

    current = None

    def add_item(item, weight, is_row=False):
        nonlocal current
        if current is None:
            current = new_state(False)
        row_delta = 1 if is_row else 0
        if (
            current["count"] + weight > _MAX_V2_COMPONENTS
            or current["rows"] + row_delta > _MAX_ACTION_ROWS
        ):
            current = new_state(True)
        current["children"].append(item)
        current["count"] += weight
        current["rows"] += row_delta

    if panel.title:
        add_item(discord.ui.TextDisplay(f"## {panel.title}"), 1)
    if description:
        add_item(
            discord.ui.TextDisplay(description[:_MAX_TEXT_DISPLAY_LENGTH]), 1
        )
    for section in sections:
        add_item(discord.ui.TextDisplay(section), 1)
    if rows and sections:
        add_item(discord.ui.Separator(), 1)
    for row in rows:
        add_item(row, _v2_component_count(row), is_row=True)

    if footer:
        footer_item = discord.ui.TextDisplay(
            f"-# {footer[:_MAX_FOOTER_LENGTH]}"
        )
        if current is None:
            current = new_state(False)
        if current["count"] + 1 > _MAX_V2_COMPONENTS:
            current = new_state(True)
        current["children"].append(footer_item)
        current["count"] += 1

    if not states:
        new_state(False)

    container_kwargs = {}
    if panel.color is not None:
        container_kwargs["accent_colour"] = discord.Colour(panel.color)

    views = []
    for state in states:
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(
            discord.ui.Container(*state["children"], **container_kwargs)
        )
        views.append(view)

    return views


def _build_classic_embed(panel, menus, guild, options_by_menu):
    """Build classic embed for fallback or single-batch preview."""
    description = _effective_panel_description(panel, menus, options_by_menu)
    footer = _effective_panel_footer(panel, menus, options_by_menu)
    embed = discord.Embed(
        title=panel.title[:_MAX_TITLE_LENGTH] if panel.title else "Self Roles",
        description=(
            description[:_MAX_PANEL_DESCRIPTION_LENGTH] if description else None
        ),
        color=discord.Color(panel.color) if panel.color is not None else discord.Color.blurple(),
    )

    overview = _format_panel_overview(panel, menus, guild, options_by_menu)
    if overview:
        chunks = _split_text_safely(overview, _MAX_FIELD_LENGTH)
        for i, chunk in enumerate(chunks[:25]):
            embed.add_field(
                name="Available Roles" if i == 0 else "Available Roles (cont.)",
                value=chunk,
                inline=False,
            )

    if footer:
        embed.set_footer(text=footer[:_MAX_FOOTER_LENGTH])

    return embed


class SelfrolePanelView(discord.ui.View):
    """Classic Embed fallback View (routing handled by SelfRolesCog.on_interaction)."""

    def __init__(self, bot, panel, menus, guild, options_by_menu, *, batch=None):
        super().__init__(timeout=None)
        self.bot = bot
        self.panel = panel
        self.menus = menus
        self.guild = guild
        self.options_by_menu = options_by_menu
        paired_with_list = bool(getattr(panel, "show_overview", True))

        if batch is None:
            batch = _collect_action_batches(menus, options_by_menu, batch_size=_MAX_ACTION_ROWS)[0]

        for entry in batch:
            kind, menu, chunk_index, total_chunks, chunk = entry
            if kind == "buttons":
                for button in _build_button_components(
                    menu, chunk, guild, paired_with_list=paired_with_list
                ):
                    self.add_item(button)
            else:
                select = _build_select_component(
                    menu, chunk, chunk_index, total_chunks, guild
                )
                self.add_item(select)


def _build_classic_messages(bot, panel, menus, guild, options_by_menu):
    """Build (embed, view) message pairs for classic fallback (max 5 action rows each)."""
    batches = _collect_action_batches(menus, options_by_menu, batch_size=_MAX_ACTION_ROWS)
    footer = _effective_panel_footer(panel, menus, options_by_menu)
    messages = []

    for batch_index, batch in enumerate(batches):
        if batch_index == 0:
            embed = _build_classic_embed(panel, menus, guild, options_by_menu)
            if len(batches) > 1:
                embed.set_footer(text=None)
        else:
            title = panel.title or "Self Roles"
            embed = discord.Embed(
                title=f"{title[:_MAX_TITLE_LENGTH - 8]} (cont.)",
                color=discord.Color(panel.color) if panel.color is not None else discord.Color.blurple(),
            )

        if batch_index == len(batches) - 1 and footer:
            embed.set_footer(text=footer[:_MAX_FOOTER_LENGTH])

        view = (
            SelfrolePanelView(bot, panel, menus, guild, options_by_menu, batch=batch)
            if batch
            else None
        )
        messages.append((embed, view))

    return messages


async def _delete_messages_best_effort(channel, message_ids):
    for msg_id in message_ids:
        try:
            old_msg = await channel.fetch_message(msg_id)
            await old_msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


async def _apply_role_changes(member, roles, *, add, guild_id):
    """Apply add_roles/remove_roles in batch with per-role fallback on any API error."""
    if not roles:
        return [], []

    action = member.add_roles if add else member.remove_roles
    label = "add" if add else "remove"

    try:
        await action(*roles, reason="Self-role panel")
        return list(roles), []
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
        logger.warning(
            "Self-role batch %s failed in guild %s (%s); falling back per role",
            label,
            guild_id,
            type(exc).__name__,
        )

    succeeded = []
    failed = []
    for role in roles:
        try:
            await action(role, reason="Self-role panel")
            succeeded.append(role)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            logger.warning(
                "Self-role %s failed for role %s / member %s in guild %s (%s)",
                label,
                role.id,
                member.id,
                guild_id,
                type(exc).__name__,
            )
            failed.append(role)

    return succeeded, failed


def _compute_role_diff(member, guild, me, menu, options, selected_option_ids):
    """Return (to_add, to_remove, skipped_labels) for one menu interaction."""
    to_add = []
    to_remove = []
    skipped_labels = []

    if menu.mode == "toggle":
        # Only toggle the submitted options; never strip unselected roles.
        selected_options = [
            opt for opt in options if opt.option_id in selected_option_ids
        ]
        for opt in selected_options:
            role = guild.get_role(opt.role_id)
            if role is None:
                skipped_labels.append(opt.label)
                continue
            can_assign, _ = _can_assign_role(guild, role, me=me)
            if not can_assign:
                skipped_labels.append(role.mention)
                continue
            if role in member.roles:
                to_remove.append(role)
            else:
                to_add.append(role)
    else:
        # Single/exclusive mode: add the selected option and remove sibling roles.
        for opt in options:
            role = guild.get_role(opt.role_id)
            if role is None:
                if opt.option_id in selected_option_ids:
                    skipped_labels.append(opt.label)
                continue
            can_assign, _ = _can_assign_role(guild, role, me=me)
            if not can_assign:
                if opt.option_id in selected_option_ids or role in member.roles:
                    skipped_labels.append(role.mention)
                continue
            has_role = role in member.roles
            if opt.option_id in selected_option_ids and not has_role:
                to_add.append(role)
            elif opt.option_id not in selected_option_ids and has_role:
                to_remove.append(role)

    return to_add, to_remove, skipped_labels


def _format_role_change_reply(added_roles, removed_roles, skipped_labels, failed_roles):
    parts = []
    if added_roles:
        parts.append(f"Added: {', '.join(r.mention for r in added_roles)}")
    if removed_roles:
        parts.append(f"Removed: {', '.join(r.mention for r in removed_roles)}")
    if skipped_labels:
        parts.append(f"Skipped: {', '.join(skipped_labels)}")
    if failed_roles:
        parts.append(f"Failed: {', '.join(r.mention for r in failed_roles)}")
    if not parts:
        parts.append("No changes.")
    return "\n".join(parts)


async def _iam_role_autocomplete(interaction, current):
    guild = getattr(interaction, "guild", None)
    if guild is None:
        return []

    try:
        if not modules_runtime.is_module_enabled(guild.id, SELFROLES_MODULE_ID):
            return []

        options = await asyncio.to_thread(db.list_guild_selfrole_options, guild.id)
    except Exception:
        return []

    needle = str(current or "").strip().lower()
    choices = []
    seen_role_ids = set()
    for option in options:
        role = guild.get_role(option.role_id)
        if role is None or option.role_id in seen_role_ids:
            continue
        role_name = getattr(role, "name", "")
        if needle and needle not in option.label.lower() and needle not in role_name.lower():
            continue
        seen_role_ids.add(option.role_id)
        choices.append(
            app_commands.Choice(
                name=f"{option.label} (@{role_name})"[:100],
                value=str(option.option_id),
            )
        )
        if len(choices) >= 25:
            break

    return choices


class SelfRolesCog(commands.Cog):
    """Self-assignable role panels with dropdown menus, buttons, and /iam."""

    selfrole_group = app_commands.Group(
        name="selfrole",
        description="Self-assignable role panels with dropdowns or buttons.",
        guild_only=True,
    )

    panel_group = app_commands.Group(
        name="panel",
        description="Manage self-role panels.",
        parent=selfrole_group,
    )

    menu_group = app_commands.Group(
        name="menu",
        description="Manage role menus in a panel.",
        parent=selfrole_group,
    )

    option_group = app_commands.Group(
        name="option",
        description="Manage role options in a menu.",
        parent=selfrole_group,
    )

    def __init__(self, bot):
        self.bot = bot
        self._panel_refresh_tasks = {}
        self._panel_refresh_generation = {}
        self._panel_refresh_locks = {}
        self._closed = False

    async def cog_unload(self):
        self._closed = True
        try:
            self.count_refresh_loop.cancel()
        except Exception:
            logger.debug("Could not cancel self-role count refresh loop")

        tasks_to_cancel = [
            task
            for task in self._panel_refresh_tasks.values()
            if task is not None and not task.done()
        ]
        self._panel_refresh_tasks.clear()
        self._panel_refresh_generation.clear()
        self._panel_refresh_locks.clear()
        for task in tasks_to_cancel:
            task.cancel()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

    @commands.Cog.listener()
    async def on_ready(self):
        self._closed = False
        if not self.count_refresh_loop.is_running():
            try:
                self.count_refresh_loop.start()
            except RuntimeError:
                pass

    @tasks.loop(seconds=PANEL_COUNT_REFRESH_SECONDS)
    async def count_refresh_loop(self):
        try:
            await self.refresh_count_enabled_panels()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Self-role count refresh loop failed")

    @count_refresh_loop.before_loop
    async def before_count_refresh_loop(self):
        waiter = getattr(self.bot, "wait_until_ready", None)
        if not callable(waiter):
            return
        try:
            await waiter()
        except RuntimeError:
            self.count_refresh_loop.stop()

    def _schedule_refresh_after_role_change(self, guild_id, panel):
        if panel is None:
            return None
        try:
            if not panel.channel_id or not _load_message_ids(panel.message_ids_json):
                return None
            return self.schedule_panel_refresh(guild_id, panel.panel_id)
        except Exception:
            logger.exception(
                "Failed to schedule self-role panel refresh for panel %s",
                getattr(panel, "panel_id", None),
            )
            return None

    def schedule_panel_refresh(self, guild_id, panel_id, *, delay=None):
        if self._closed:
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        key = (guild_id, panel_id)
        self._panel_refresh_generation[key] = (
            self._panel_refresh_generation.get(key, 0) + 1
        )
        task = self._panel_refresh_tasks.get(key)
        if task is None or task.done():
            wait = PANEL_REFRESH_DEBOUNCE_SECONDS if delay is None else delay
            task = loop.create_task(self._debounced_panel_refresh(key, wait))
            self._panel_refresh_tasks[key] = task
        return task

    async def _debounced_panel_refresh(self, key, delay):
        try:
            while True:
                await asyncio.sleep(delay)
                if self._closed:
                    break
                generation = self._panel_refresh_generation.get(key, 0)
                await self._refresh_persisted_panel(*key)
                if self._panel_refresh_generation.get(key, 0) == generation:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Debounced self-role panel refresh failed for %s", key
            )
        finally:
            current = asyncio.current_task()
            if self._panel_refresh_tasks.get(key) is current:
                self._panel_refresh_tasks.pop(key, None)
                self._panel_refresh_generation.pop(key, None)

    def _get_refresh_guild(self, guild_id):
        getter = getattr(self.bot, "get_guild", None)
        if not callable(getter):
            return None
        try:
            return getter(guild_id)
        except Exception:
            return None

    async def _resolve_refresh_channel(self, guild, channel_id, guild_id):
        channel = None
        try:
            channel = guild.get_channel(channel_id)
        except Exception:
            channel = None
        if channel is None:
            bot_getter = getattr(self.bot, "get_channel", None)
            if callable(bot_getter):
                candidate = bot_getter(channel_id)
                if getattr(getattr(candidate, "guild", None), "id", None) == guild_id:
                    channel = candidate
        if channel is None:
            fetcher = getattr(guild, "fetch_channel", None)
            if not callable(fetcher):
                fetcher = getattr(self.bot, "fetch_channel", None)
            if callable(fetcher):
                try:
                    candidate = await fetcher(channel_id)
                except Exception:
                    candidate = None
                if getattr(getattr(candidate, "guild", None), "id", None) == guild_id:
                    channel = candidate
        return channel

    async def _refresh_persisted_panel(self, guild_id, panel_id):
        key = (guild_id, panel_id)
        lock = self._panel_refresh_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._panel_refresh_locks[key] = lock

        async with lock:
            try:
                panel = await asyncio.to_thread(
                    db.get_selfrole_panel, panel_id, guild_id
                )
            except Exception:
                logger.exception(
                    "Failed to load self-role panel %s for refresh", panel_id
                )
                return 0
            if panel is None:
                return 0

            message_ids = _load_message_ids(panel.message_ids_json)
            if not message_ids or not panel.channel_id:
                return 0

            guild = self._get_refresh_guild(guild_id)
            if guild is None:
                return 0
            channel = await self._resolve_refresh_channel(
                guild, panel.channel_id, guild_id
            )
            if channel is None:
                return 0

            try:
                menus = await asyncio.to_thread(
                    db.list_selfrole_menus, panel_id, guild_id
                )
                options_by_menu = {}
                for menu in menus:
                    options = await asyncio.to_thread(
                        db.list_selfrole_options, menu.menu_id, guild_id
                    )
                    options_by_menu[menu.menu_id] = [
                        opt for opt in options if opt is not None
                    ]
            except Exception:
                logger.exception(
                    "Failed to load self-role panel %s data for refresh", panel_id
                )
                return 0

            is_classic = panel.render_mode == PANEL_RENDER_CLASSIC
            try:
                if is_classic:
                    payloads = _build_classic_messages(
                        self.bot, panel, menus, guild, options_by_menu
                    )
                else:
                    payloads = _build_v2_views(
                        panel, menus, guild, options_by_menu
                    )
            except Exception:
                logger.exception(
                    "Failed to render self-role panel %s for refresh", panel_id
                )
                return 0

            edited = 0
            allowed_mentions = discord.AllowedMentions.none()
            for msg_id, payload in zip(message_ids, payloads):
                try:
                    message = await channel.fetch_message(msg_id)
                    if is_classic:
                        embed, view = payload
                        await message.edit(
                            embed=embed,
                            view=view,
                            allowed_mentions=allowed_mentions,
                        )
                    else:
                        await message.edit(
                            view=payload,
                            allowed_mentions=allowed_mentions,
                        )
                    edited += 1
                except discord.NotFound:
                    logger.debug(
                        "Self-role panel %s message %s was not found during refresh",
                        panel_id,
                        msg_id,
                    )
                    continue
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning(
                        "Failed to refresh self-role panel %s message %s (%s)",
                        panel_id,
                        msg_id,
                        type(exc).__name__,
                    )
                    continue
                except (TypeError, AttributeError) as exc:
                    logger.warning(
                        "Failed to refresh self-role panel %s message %s (%s)",
                        panel_id,
                        msg_id,
                        type(exc).__name__,
                    )
                    continue
            return edited

    async def refresh_count_enabled_panels(self):
        if self._closed:
            return 0
        guilds = list(getattr(self.bot, "guilds", ()) or ())
        refreshed = 0
        for guild in guilds:
            guild_id = getattr(guild, "id", None)
            if guild_id is None:
                continue
            try:
                panels = await asyncio.to_thread(db.list_selfrole_panels, guild_id)
            except Exception:
                logger.exception(
                    "Failed to list self-role panels for guild %s", guild_id
                )
                continue
            for panel in panels:
                if not panel.channel_id or not _load_message_ids(panel.message_ids_json):
                    continue
                try:
                    menus = await asyncio.to_thread(
                        db.list_selfrole_menus, panel.panel_id, guild_id
                    )
                except Exception:
                    logger.exception(
                        "Failed to list self-role menus for panel %s",
                        panel.panel_id,
                    )
                    continue
                if not any(_menu_show_counts(menu) for menu in menus):
                    continue
                key = (guild_id, panel.panel_id)
                task = self._panel_refresh_tasks.get(key)
                if task is not None and not task.done():
                    continue
                edited = await self._refresh_persisted_panel(
                    guild_id, panel.panel_id
                )
                if edited:
                    refreshed += 1
        return refreshed

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """Route component interactions for self-role panels across restarts."""
        if interaction.type != discord.InteractionType.component:
            return

        if not isinstance(interaction.data, dict):
            return

        custom_id = interaction.data.get("custom_id", "")
        if not isinstance(custom_id, str):
            return

        select_match = _CUSTOM_ID_RE.match(custom_id)
        if select_match:
            panel_id = int(select_match.group(1))
            menu_id = int(select_match.group(2))
            chunk_index = int(select_match.group(3))
            await self.handle_selfrole_select(interaction, panel_id, menu_id, chunk_index)
            return

        button_match = _BUTTON_CUSTOM_ID_RE.match(custom_id)
        if button_match:
            panel_id = int(button_match.group(1))
            menu_id = int(button_match.group(2))
            option_id = int(button_match.group(3))
            await self.handle_selfrole_button(interaction, panel_id, menu_id, option_id)

    async def _resolve_selfrole_runtime(self, interaction):
        """Validate guild, module, member, and bot permissions for component clicks."""
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This panel can only be used in a server.")
            return None

        try:
            module_enabled = await asyncio.to_thread(
                modules_runtime.is_module_enabled,
                guild.id,
                SELFROLES_MODULE_ID,
            )
        except Exception:
            logger.exception("Module check failed for guild %s", guild.id)
            await _reply(interaction, "Module check failed.")
            return None

        if not module_enabled:
            await _reply(interaction, "Self roles module is disabled.")
            return None

        member = interaction.user
        if not isinstance(member, discord.Member):
            await _reply(interaction, "Could not resolve member.")
            return None

        me = guild.me
        if me is None:
            await _reply(interaction, "Bot member not cached.")
            return None

        permissions = getattr(me, "guild_permissions", None)
        if not getattr(permissions, "manage_roles", False):
            await _reply(interaction, "I lack **Manage Roles** permission.")
            return None

        if getattr(me, "top_role", None) is None:
            await _reply(interaction, "Could not determine the bot's top role.")
            return None

        return guild, member, me

    async def _apply_and_reply_role_diff(
        self, interaction, guild, member, to_add, to_remove, skipped_labels
    ):
        added_roles, failed_add = await _apply_role_changes(
            member, to_add, add=True, guild_id=guild.id
        )
        removed_roles, failed_remove = await _apply_role_changes(
            member, to_remove, add=False, guild_id=guild.id
        )
        failed_roles = failed_add + failed_remove
        await _reply(
            interaction,
            _format_role_change_reply(
                added_roles, removed_roles, skipped_labels, failed_roles
            ),
        )
        return added_roles, removed_roles

    async def handle_selfrole_select(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        menu_id: int,
        chunk_index: int,
    ):
        runtime = await self._resolve_selfrole_runtime(interaction)
        if runtime is None:
            return
        guild, member, me = runtime

        try:
            raw_values = (interaction.data or {}).get("values", [])
            try:
                selected_option_ids = {int(v) for v in raw_values}
            except (TypeError, ValueError):
                await _reply(interaction, "Invalid selection payload.")
                return

            panel = await asyncio.to_thread(db.get_selfrole_panel, panel_id, guild.id)
            if panel is None or panel.guild_id != guild.id:
                await _reply(interaction, "Panel not found.")
                return

            menu = await asyncio.to_thread(db.get_selfrole_menu, menu_id, guild.id)
            if menu is None or menu.guild_id != guild.id or menu.panel_id != panel.panel_id:
                await _reply(interaction, "Menu not found.")
                return

            all_options = await asyncio.to_thread(db.list_selfrole_options, menu_id, guild.id)
            options = [opt for opt in all_options if opt is not None]

            chunks = _chunk_options(options, _MAX_OPTIONS_PER_SELECT)
            if chunk_index < 0 or chunk_index >= len(chunks):
                await _reply(interaction, "This menu is out of date. Ask an admin to refresh the panel.")
                return

            chunk = chunks[chunk_index]
            selected_in_chunk_ids = {
                opt.option_id for opt in chunk if opt.option_id in selected_option_ids
            }
            to_add, to_remove, skipped_labels = _compute_role_diff(
                member, guild, me, menu, options, selected_in_chunk_ids
            )
            added_roles, removed_roles = await self._apply_and_reply_role_diff(
                interaction, guild, member, to_add, to_remove, skipped_labels
            )
            if added_roles or removed_roles:
                self._schedule_refresh_after_role_change(guild.id, panel)

        except Exception:
            logger.exception("Self-role interaction failed for guild %s", guild.id)
            try:
                await _reply(interaction, "An error occurred while updating roles.")
            except Exception:
                logger.exception("Failed to send self-role error reply for guild %s", guild.id)

    async def handle_selfrole_button(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        menu_id: int,
        option_id: int,
    ):
        runtime = await self._resolve_selfrole_runtime(interaction)
        if runtime is None:
            return
        guild, member, me = runtime

        try:
            panel = await asyncio.to_thread(db.get_selfrole_panel, panel_id, guild.id)
            if panel is None or panel.guild_id != guild.id:
                await _reply(interaction, "Panel not found.")
                return

            menu = await asyncio.to_thread(db.get_selfrole_menu, menu_id, guild.id)
            if menu is None or menu.guild_id != guild.id or menu.panel_id != panel.panel_id:
                await _reply(interaction, "Menu not found.")
                return

            all_options = await asyncio.to_thread(db.list_selfrole_options, menu_id, guild.id)
            options = [opt for opt in all_options if opt is not None]
            if not any(opt.option_id == option_id for opt in options):
                await _reply(interaction, "That role option is no longer available.")
                return

            to_add, to_remove, skipped_labels = _compute_role_diff(
                member, guild, me, menu, options, {option_id}
            )
            added_roles, removed_roles = await self._apply_and_reply_role_diff(
                interaction, guild, member, to_add, to_remove, skipped_labels
            )
            if added_roles or removed_roles:
                self._schedule_refresh_after_role_change(guild.id, panel)

        except Exception:
            logger.exception("Self-role button failed for guild %s", guild.id)
            try:
                await _reply(interaction, "An error occurred while updating roles.")
            except Exception:
                logger.exception("Failed to send self-role button error reply for guild %s", guild.id)

    @app_commands.command(
        name="iam",
        description="Give yourself or remove a self-assignable role.",
    )
    @app_commands.guild_only()
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @app_commands.describe(role="Pick a self-assignable role.")
    @app_commands.autocomplete(role=_iam_role_autocomplete)
    async def iam(self, interaction: discord.Interaction, role: str):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        member = interaction.user
        if not isinstance(member, discord.Member):
            await _reply(interaction, "Could not resolve member.")
            return

        try:
            option_id = int(str(role).strip())
        except (TypeError, ValueError):
            await _reply(
                interaction,
                "Pick a self-assignable role from the autocomplete list.",
            )
            return

        try:
            option = await asyncio.to_thread(db.get_selfrole_option, option_id, guild.id)
        except Exception:
            logger.exception("Failed to load self-role option %s for guild %s", option_id, guild.id)
            await _reply(interaction, "Failed to load that role option.")
            return

        if option is None or option.guild_id != guild.id:
            await _reply(interaction, "That role is not available for self-assignment.")
            return

        try:
            menu = await asyncio.to_thread(db.get_selfrole_menu, option.menu_id, guild.id)
        except Exception:
            logger.exception("Failed to load self-role menu %s for guild %s", option.menu_id, guild.id)
            await _reply(interaction, "Failed to load that role option.")
            return

        if menu is None or menu.guild_id != guild.id:
            await _reply(interaction, "That role is not available for self-assignment.")
            return

        me = guild.me
        if me is None:
            await _reply(interaction, "Bot member not cached.")
            return

        permissions = getattr(me, "guild_permissions", None)
        if not getattr(permissions, "manage_roles", False):
            await _reply(interaction, "I lack **Manage Roles** permission.")
            return

        if getattr(me, "top_role", None) is None:
            await _reply(interaction, "Could not determine the bot's top role.")
            return

        try:
            all_options = await asyncio.to_thread(db.list_selfrole_options, menu.menu_id, guild.id)
            options = [opt for opt in all_options if opt is not None]
            to_add, to_remove, skipped_labels = _compute_role_diff(
                member, guild, me, menu, options, {option.option_id}
            )
            added_roles, removed_roles = await self._apply_and_reply_role_diff(
                interaction, guild, member, to_add, to_remove, skipped_labels
            )
            if added_roles or removed_roles:
                try:
                    panel = await asyncio.to_thread(
                        db.get_selfrole_panel, menu.panel_id, guild.id
                    )
                except Exception:
                    logger.exception(
                        "Failed to load panel %s for refresh after /iam",
                        menu.panel_id,
                    )
                    panel = None
                self._schedule_refresh_after_role_change(guild.id, panel)
        except Exception:
            logger.exception("Self-role /iam failed for guild %s", guild.id)
            try:
                await _reply(interaction, "An error occurred while updating roles.")
            except Exception:
                logger.exception("Failed to send /iam error reply for guild %s", guild.id)

    # --- PANEL COMMANDS ---

    @panel_group.command(
        name="create",
        description="Create a new self-role panel.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        title="Panel title (max 256 chars).",
        description="Panel description (max 2000 chars).",
        color="Hex color #RRGGBB or RRGGBB.",
        footer_text="Footer text (max 500 chars).",
        show_overview="Show overview of roles grouped by menu (default: True).",
    )
    async def panel_create(
        self,
        interaction: discord.Interaction,
        title: str,
        description: str = None,
        color: str = None,
        footer_text: str = None,
        show_overview: bool = True,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        title = title.strip()
        if not title:
            await _reply(interaction, "Title is required.")
            return
        if len(title) > _MAX_TITLE_LENGTH:
            await _reply(interaction, f"Title must be {_MAX_TITLE_LENGTH} characters or fewer.")
            return

        if description is not None:
            description = description.strip() or None
            if description and len(description) > _MAX_PANEL_DESCRIPTION_LENGTH:
                await _reply(
                    interaction,
                    f"Description must be {_MAX_PANEL_DESCRIPTION_LENGTH} characters or fewer.",
                )
                return

        parsed_color = None
        if color is not None:
            stripped_color = color.strip()
            if stripped_color:
                try:
                    parsed_color = _parse_selfrole_color(stripped_color)
                except ValueError as e:
                    await _reply(interaction, str(e))
                    return

        if footer_text is not None:
            footer_text = footer_text.strip() or None
            if footer_text and len(footer_text) > _MAX_FOOTER_LENGTH:
                await _reply(interaction, f"Footer text must be {_MAX_FOOTER_LENGTH} characters or fewer.")
                return

        try:
            panel = await asyncio.to_thread(
                db.create_selfrole_panel,
                guild.id,
                title,
                description,
                parsed_color,
                footer_text,
                show_overview,
            )
        except Exception:
            logger.exception("Failed to create panel for guild %s", guild.id)
            await _reply(interaction, "Failed to create panel.")
            return

        await _reply(
            interaction,
            f"Created panel **{panel.title}** (ID: `{panel.panel_id}`). "
            f"Use `/selfrole panel post` to post it.",
        )

    @panel_group.command(
        name="config",
        description="Edit a panel's title, description, color, or footer.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the panel to edit.",
        title="New title (max 256 chars).",
        description="New description (max 2000 chars). Empty to clear.",
        color="New hex color #RRGGBB or RRGGBB. Empty to clear.",
        footer_text="New footer text (max 500 chars). Empty to clear.",
        show_overview="Show/hide overview (default: keep current).",
    )
    async def panel_config(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        title: str = None,
        description: str = None,
        color: str = None,
        footer_text: str = None,
        show_overview: bool = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            panel = await asyncio.to_thread(db.get_selfrole_panel, panel_id, guild.id)
        except Exception:
            logger.exception("Failed to load panel for guild %s", guild.id)
            await _reply(interaction, "Failed to load panel.")
            return

        if panel is None:
            await _reply(interaction, "Panel not found.")
            return

        title_arg = db._UNSET
        if title is not None:
            title = title.strip()
            if not title:
                await _reply(interaction, "Title cannot be empty.")
                return
            if len(title) > _MAX_TITLE_LENGTH:
                await _reply(interaction, f"Title must be {_MAX_TITLE_LENGTH} characters or fewer.")
                return
            title_arg = title

        desc_arg = db._UNSET
        if description is not None:
            description = description.strip() or None
            if description and len(description) > _MAX_PANEL_DESCRIPTION_LENGTH:
                await _reply(
                    interaction,
                    f"Description must be {_MAX_PANEL_DESCRIPTION_LENGTH} characters or fewer.",
                )
                return
            desc_arg = description

        color_arg = db._UNSET
        if color is not None:
            stripped_color = color.strip()
            if not stripped_color:
                color_arg = None
            else:
                try:
                    color_arg = _parse_selfrole_color(stripped_color)
                except ValueError as e:
                    await _reply(interaction, str(e))
                    return

        footer_arg = db._UNSET
        if footer_text is not None:
            footer_text = footer_text.strip() or None
            if footer_text and len(footer_text) > _MAX_FOOTER_LENGTH:
                await _reply(interaction, f"Footer text must be {_MAX_FOOTER_LENGTH} characters or fewer.")
                return
            footer_arg = footer_text

        try:
            panel = await asyncio.to_thread(
                db.update_selfrole_panel_config,
                guild.id,
                panel_id,
                title=title_arg,
                description=desc_arg,
                color=color_arg,
                footer_text=footer_arg,
                show_overview=show_overview if show_overview is not None else db._UNSET,
            )
        except Exception:
            logger.exception("Failed to update panel for guild %s", guild.id)
            await _reply(interaction, "Failed to update panel.")
            return

        if panel is None:
            await _reply(interaction, "Panel not found.")
            return

        await _reply(interaction, f"Updated panel **{panel.title}** (ID: `{panel.panel_id}`).")

    @panel_group.command(
        name="post",
        description="Post or refresh a self-role panel in a channel.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the panel to post.",
        channel="Channel to post in (default: current channel).",
        render_mode="Render mode: Components V2 (default) or Classic Embed.",
    )
    @app_commands.choices(render_mode=SELFROLE_PANEL_CHOICES)
    async def panel_post(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        channel: discord.TextChannel = None,
        render_mode: str = PANEL_RENDER_V2,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        channel = channel or interaction.channel
        if channel is None or not isinstance(channel, discord.TextChannel):
            await _reply(interaction, "Choose a text channel.")
            return

        if channel.guild.id != guild.id:
            await _reply(interaction, "Channel must be in this server.")
            return

        me = guild.me
        if me is None:
            await _reply(interaction, "Bot member not cached.")
            return

        permissions = channel.permissions_for(me)
        if not permissions.view_channel:
            await _reply(interaction, "I cannot view that channel.")
            return
        if not permissions.send_messages:
            await _reply(interaction, "I cannot send messages in that channel.")
            return
        if not permissions.embed_links:
            await _reply(interaction, "I need **Embed Links** permission in that channel.")
            return

        try:
            panel = await asyncio.to_thread(db.get_selfrole_panel, panel_id, guild.id)
        except Exception:
            logger.exception("Failed to load panel for guild %s", guild.id)
            await _reply(interaction, "Failed to load panel.")
            return

        if panel is None:
            await _reply(interaction, "Panel not found.")
            return

        menus = await asyncio.to_thread(db.list_selfrole_menus, panel_id, guild.id)
        options_by_menu = {}
        for menu in menus:
            options = await asyncio.to_thread(db.list_selfrole_options, menu.menu_id, guild.id)
            options_by_menu[menu.menu_id] = [opt for opt in options if opt is not None]

        old_message_ids = _load_message_ids(panel.message_ids_json)
        old_channel = (guild.get_channel(panel.channel_id) if panel.channel_id else None) or channel
        sent_messages = []
        actual_mode = render_mode

        try:
            if render_mode == PANEL_RENDER_V2:
                views = _build_v2_views(panel, menus, guild, options_by_menu)
                for view in views:
                    msg = await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
                    sent_messages.append(msg.id)
            else:
                classic_messages = _build_classic_messages(self.bot, panel, menus, guild, options_by_menu)
                for embed, view in classic_messages:
                    send_kwargs = {
                        "embed": embed,
                        "allowed_mentions": discord.AllowedMentions.none(),
                    }
                    if view is not None:
                        send_kwargs["view"] = view
                    msg = await channel.send(**send_kwargs)
                    sent_messages.append(msg.id)
        except (discord.HTTPException, TypeError, AttributeError) as exc:
            await _delete_messages_best_effort(channel, sent_messages)
            sent_messages = []

            if render_mode != PANEL_RENDER_V2:
                logger.exception("Classic render failed for guild %s", guild.id)
                await _reply(interaction, "Failed to post panel.")
                return

            logger.warning("V2 render failed (%s), falling back to classic", type(exc).__name__)
            try:
                actual_mode = PANEL_RENDER_CLASSIC
                classic_messages = _build_classic_messages(self.bot, panel, menus, guild, options_by_menu)
                for embed, view in classic_messages:
                    send_kwargs = {
                        "embed": embed,
                        "allowed_mentions": discord.AllowedMentions.none(),
                    }
                    if view is not None:
                        send_kwargs["view"] = view
                    msg = await channel.send(**send_kwargs)
                    sent_messages.append(msg.id)
            except discord.HTTPException:
                await _delete_messages_best_effort(channel, sent_messages)
                logger.exception("Both V2 and classic render failed for guild %s", guild.id)
                await _reply(interaction, "Failed to post panel.")
                return

            actual_mode = PANEL_RENDER_CLASSIC

        if old_message_ids:
            await _delete_messages_best_effort(old_channel, old_message_ids)

        await asyncio.to_thread(
            db.set_selfrole_panel_message_ids,
            guild.id,
            panel_id,
            sent_messages,
            actual_mode,
            channel.id,
        )

        await _reply(
            interaction,
            f"Posted panel **{panel.title}** in {channel.mention} "
            f"({len(sent_messages)} message(s), mode: {actual_mode}).",
        )

    @panel_group.command(
        name="list",
        description="List all self-role panels for this server.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    async def panel_list(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            panels = await asyncio.to_thread(db.list_selfrole_panels, guild.id)
        except Exception:
            logger.exception("Failed to list panels for guild %s", guild.id)
            await _reply(interaction, "Failed to load panels.")
            return

        if not panels:
            await _reply(interaction, "No panels configured.")
            return

        embed = discord.Embed(
            title=f"Self-role panels — {guild.name}",
            color=discord.Color.blurple(),
        )

        lines = []
        for panel in panels:
            menu_count = len(await asyncio.to_thread(db.list_selfrole_menus, panel.panel_id, guild.id))
            ch = guild.get_channel(panel.channel_id) if panel.channel_id else None
            ch_mention = ch.mention if ch else "Not set"
            lines.append(
                f"**{panel.title}** (ID: `{panel.panel_id}`) — "
                f"{menu_count} menu(s), channel: {ch_mention}"
            )

        embed.description = _truncate_lines(lines, _MAX_PANEL_DESCRIPTION_LENGTH)
        await _reply(interaction, embed=embed)

    @panel_group.command(
        name="delete",
        description="Delete a self-role panel (requires confirmation).",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the panel to delete.",
        confirm="Must be True to delete the panel.",
    )
    async def panel_delete(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        confirm: bool = False,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        if not confirm:
            await _reply(
                interaction,
                "Deletion cancelled. Re-run with `confirm: true` to delete.",
            )
            return

        try:
            deleted = await asyncio.to_thread(db.delete_selfrole_panel, guild.id, panel_id)
        except Exception:
            logger.exception("Failed to delete panel for guild %s", guild.id)
            await _reply(interaction, "Failed to delete panel.")
            return

        if not deleted:
            await _reply(interaction, "Panel not found.")
            return

        await _reply(interaction, f"Deleted panel (ID: `{panel_id}`).")

    # --- MENU COMMANDS ---

    @menu_group.command(
        name="add",
        description="Add a dropdown or button menu to a panel.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the panel to add the menu to.",
        name="Menu name (max 80 chars).",
        placeholder="Placeholder text (max 150 chars).",
        mode="Selection mode: toggle (multi) or single (exclusive).",
        min_values="Minimum selections (default 0).",
        max_values="Maximum selections (default: all for toggle, 1 for single).",
        display="How roles are shown: dropdown or buttons (default: dropdown).",
        show_counts="Show member counts for roles in this menu (default: false).",
    )
    @app_commands.choices(mode=MENU_MODE_CHOICES, display=MENU_DISPLAY_CHOICES)
    async def menu_add(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        name: str,
        placeholder: str = None,
        mode: str = "toggle",
        min_values: int = 0,
        max_values: int = None,
        display: str = "dropdown",
        show_counts: bool = False,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        name = name.strip()
        if not name:
            await _reply(interaction, "Name is required.")
            return

        if len(name) > _MAX_NAME_LENGTH:
            await _reply(interaction, f"Name must be {_MAX_NAME_LENGTH} characters or fewer.")
            return

        if display not in ("dropdown", "buttons"):
            await _reply(interaction, "display must be 'dropdown' or 'buttons'.")
            return

        if placeholder is not None:
            placeholder = placeholder.strip() or None
            if placeholder and len(placeholder) > _MAX_PLACEHOLDER_LENGTH:
                await _reply(
                    interaction,
                    f"Placeholder must be {_MAX_PLACEHOLDER_LENGTH} characters or fewer.",
                )
                return

        if min_values < 0:
            await _reply(interaction, "Minimum values cannot be negative.")
            return

        if max_values is not None and max_values < 1:
            await _reply(interaction, "Maximum values must be at least 1.")
            return

        if mode == "single":
            if max_values is not None and max_values > 1:
                await _reply(interaction, "Single mode requires max_values to be 1.")
                return
            max_values = 1

        if max_values is not None and min_values > max_values:
            await _reply(interaction, "Minimum values cannot exceed maximum values.")
            return

        try:
            menu = await asyncio.to_thread(
                db.create_selfrole_menu,
                guild.id,
                panel_id,
                name,
                placeholder,
                mode,
                min_values,
                max_values,
                display,
                show_counts,
            )
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except Exception:
            logger.exception("Failed to create menu for guild %s", guild.id)
            await _reply(interaction, "Failed to create menu.")
            return

        if menu is None:
            await _reply(interaction, "Panel not found.")
            return

        await _reply(
            interaction,
            f"Added menu **{menu.name}** (ID: `{menu.menu_id}`) to panel `{panel_id}`.",
        )

    @menu_group.command(
        name="edit",
        description="Edit a menu's placeholder, mode, display, or counts.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        menu_id="ID of the menu to edit.",
        placeholder="New placeholder text (max 150 chars). Empty to clear.",
        mode="New selection mode.",
        min_values="New minimum selections.",
        max_values="New maximum selections.",
        display="How roles are shown: dropdown or buttons (default: keep current).",
        show_counts="Show member counts (default: keep current).",
    )
    @app_commands.choices(mode=MENU_MODE_CHOICES, display=MENU_DISPLAY_CHOICES)
    async def menu_edit(
        self,
        interaction: discord.Interaction,
        menu_id: int,
        placeholder: str = None,
        mode: str = None,
        min_values: int = None,
        max_values: int = None,
        display: str = None,
        show_counts: bool = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        placeholder_arg = db._UNSET
        if placeholder is not None:
            placeholder = placeholder.strip() or None
            if placeholder and len(placeholder) > _MAX_PLACEHOLDER_LENGTH:
                await _reply(
                    interaction,
                    f"Placeholder must be {_MAX_PLACEHOLDER_LENGTH} characters or fewer.",
                )
                return
            placeholder_arg = placeholder

        if min_values is not None and min_values < 0:
            await _reply(interaction, "Minimum values cannot be negative.")
            return

        if max_values is not None and max_values < 1:
            await _reply(interaction, "Maximum values must be at least 1.")
            return

        if mode == "single":
            if max_values is not None and max_values > 1:
                await _reply(interaction, "Single mode requires max_values to be 1.")
                return
            max_values = 1

        if min_values is not None and max_values is not None and min_values > max_values:
            await _reply(interaction, "Minimum values cannot exceed maximum values.")
            return

        if display is not None and display not in ("dropdown", "buttons"):
            await _reply(interaction, "display must be 'dropdown' or 'buttons'.")
            return

        try:
            menu = await asyncio.to_thread(
                db.update_selfrole_menu_config,
                guild.id,
                menu_id,
                placeholder=placeholder_arg,
                mode=mode if mode is not None else db._UNSET,
                min_values=min_values if min_values is not None else db._UNSET,
                max_values=max_values if max_values is not None else db._UNSET,
                display=display if display is not None else db._UNSET,
                show_counts=show_counts if show_counts is not None else db._UNSET,
            )
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except Exception:
            logger.exception("Failed to update menu for guild %s", guild.id)
            await _reply(interaction, "Failed to update menu.")
            return

        if menu is None:
            await _reply(interaction, "Menu not found.")
            return

        await _reply(interaction, f"Updated menu **{menu.name}** (ID: `{menu.menu_id}`).")

    @menu_group.command(
        name="remove",
        description="Remove a menu from a panel.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(menu_id="ID of the menu to remove.")
    async def menu_remove(self, interaction: discord.Interaction, menu_id: int):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            deleted = await asyncio.to_thread(db.delete_selfrole_menu, guild.id, menu_id)
        except Exception:
            logger.exception("Failed to delete menu for guild %s", guild.id)
            await _reply(interaction, "Failed to delete menu.")
            return

        if not deleted:
            await _reply(interaction, "Menu not found.")
            return

        await _reply(interaction, f"Removed menu (ID: `{menu_id}`).")

    @menu_group.command(
        name="reorder",
        description="Reorder menus within a panel.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        panel_id="ID of the panel.",
        menu_ids="Space-separated list of menu IDs in new order.",
    )
    async def menu_reorder(
        self,
        interaction: discord.Interaction,
        panel_id: int,
        menu_ids: str,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            ids = [int(x) for x in menu_ids.split()]
        except ValueError:
            await _reply(interaction, "Invalid menu IDs.")
            return

        try:
            await asyncio.to_thread(db.reorder_selfrole_menus, guild.id, panel_id, ids)
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except Exception:
            logger.exception("Failed to reorder menus for guild %s", guild.id)
            await _reply(interaction, "Failed to reorder menus.")
            return

        await _reply(interaction, "Reordered menus.")

    # --- OPTION COMMANDS ---

    @option_group.command(
        name="add",
        description="Add a role option to a menu.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        menu_id="ID of the menu to add the option to.",
        role="Role to assign.",
        label="Dropdown option label (max 100 chars).",
        emoji="Optional emoji (Unicode or custom).",
        description="Option description (max 100 chars).",
    )
    async def option_add(
        self,
        interaction: discord.Interaction,
        menu_id: int,
        role: discord.Role,
        label: str,
        emoji: str = None,
        description: str = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        if role.guild.id != guild.id:
            await _reply(interaction, "Role must be from this server.")
            return

        can_assign, reason = _can_assign_role(guild, role)
        if not can_assign:
            await _reply(interaction, f"Cannot use that role: {reason}")
            return

        label = label.strip()
        if not label:
            await _reply(interaction, "Label is required.")
            return

        if len(label) > _MAX_LABEL_LENGTH:
            await _reply(interaction, f"Label must be {_MAX_LABEL_LENGTH} characters or fewer.")
            return

        parsed_emoji = None
        if emoji is not None:
            emoji = emoji.strip()
            if emoji:
                parsed_emoji = _parse_emoji(emoji)
                if parsed_emoji is None:
                    await _reply(
                        interaction,
                        "Invalid emoji. Use a Unicode emoji or a valid custom emoji like `<:name:id>`.",
                    )
                    return

        if description is not None:
            description = description.strip() or None
            if description and len(description) > _MAX_OPTION_DESCRIPTION_LENGTH:
                await _reply(
                    interaction,
                    f"Description must be {_MAX_OPTION_DESCRIPTION_LENGTH} characters or fewer.",
                )
                return

        try:
            option = await asyncio.to_thread(
                db.create_selfrole_option,
                guild.id,
                menu_id,
                role.id,
                label,
                parsed_emoji,
                description,
            )
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except sqlite3.IntegrityError:
            await _reply(interaction, "That role is already in this menu.")
            return
        except Exception as e:
            if "UNIQUE constraint failed" in str(e):
                await _reply(interaction, "That role is already in this menu.")
                return
            logger.exception("Failed to create option for guild %s", guild.id)
            await _reply(interaction, "Failed to create option.")
            return

        if option is None:
            await _reply(interaction, "Menu not found.")
            return

        await _reply(
            interaction,
            f"Added option **{option.label}** (role: {role.mention}) to menu `{menu_id}`.",
        )

    @option_group.command(
        name="edit",
        description="Edit a role option's label, emoji, or description.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        option_id="ID of the option to edit.",
        label="New label (max 100 chars).",
        emoji="New emoji (Unicode or custom). Empty to clear.",
        description="New description (max 100 chars). Empty to clear.",
    )
    async def option_edit(
        self,
        interaction: discord.Interaction,
        option_id: int,
        label: str = None,
        emoji: str = None,
        description: str = None,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        label_arg = db._UNSET
        if label is not None:
            label = label.strip()
            if not label:
                await _reply(interaction, "Label cannot be empty.")
                return
            if len(label) > _MAX_LABEL_LENGTH:
                await _reply(interaction, f"Label must be {_MAX_LABEL_LENGTH} characters or fewer.")
                return
            label_arg = label

        emoji_arg = db._UNSET
        if emoji is not None:
            emoji = emoji.strip()
            if not emoji:
                emoji_arg = None
            else:
                parsed = _parse_emoji(emoji)
                if parsed is None:
                    await _reply(
                        interaction,
                        "Invalid emoji. Use a Unicode emoji or a valid custom emoji like `<:name:id>`.",
                    )
                    return
                emoji_arg = parsed

        desc_arg = db._UNSET
        if description is not None:
            description = description.strip()
            if len(description) > _MAX_OPTION_DESCRIPTION_LENGTH:
                await _reply(
                    interaction,
                    f"Description must be {_MAX_OPTION_DESCRIPTION_LENGTH} characters or fewer.",
                )
                return
            desc_arg = description or None

        try:
            option = await asyncio.to_thread(
                db.update_selfrole_option,
                guild.id,
                option_id,
                label=label_arg,
                emoji=emoji_arg,
                description=desc_arg,
            )
        except Exception:
            logger.exception("Failed to update option for guild %s", guild.id)
            await _reply(interaction, "Failed to update option.")
            return

        if option is None:
            await _reply(interaction, "Option not found.")
            return

        await _reply(interaction, f"Updated option (ID: `{option.option_id}`).")

    @option_group.command(
        name="remove",
        description="Remove a role option from a menu.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(option_id="ID of the option to remove.")
    async def option_remove(self, interaction: discord.Interaction, option_id: int):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            deleted = await asyncio.to_thread(db.delete_selfrole_option, guild.id, option_id)
        except Exception:
            logger.exception("Failed to delete option for guild %s", guild.id)
            await _reply(interaction, "Failed to delete option.")
            return

        if not deleted:
            await _reply(interaction, "Option not found.")
            return

        await _reply(interaction, f"Removed option (ID: `{option_id}`).")

    @option_group.command(
        name="reorder",
        description="Reorder options within a menu.",
    )
    @modules_runtime.require_module(SELFROLES_MODULE_ID)
    @_admin_required
    @app_commands.describe(
        menu_id="ID of the menu.",
        option_ids="Space-separated list of option IDs in new order.",
    )
    async def option_reorder(
        self,
        interaction: discord.Interaction,
        menu_id: int,
        option_ids: str,
    ):
        guild = interaction.guild
        if guild is None:
            await _reply(interaction, "This command can only be used in a server.")
            return

        try:
            ids = [int(x) for x in option_ids.split()]
        except ValueError:
            await _reply(interaction, "Invalid option IDs.")
            return

        try:
            await asyncio.to_thread(db.reorder_selfrole_options, guild.id, menu_id, ids)
        except ValueError as e:
            await _reply(interaction, str(e))
            return
        except Exception:
            logger.exception("Failed to reorder options for guild %s", guild.id)
            await _reply(interaction, "Failed to reorder options.")
            return

        await _reply(interaction, "Reordered options.")


async def setup(bot):
    await bot.add_cog(SelfRolesCog(bot))
