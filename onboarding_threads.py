"""Per-member private onboarding threads and announcement delivery."""

import asyncio
import logging
from dataclasses import dataclass, field

import discord

from config import (
    ONBOARDING_ANNOUNCE_ARCHIVE_MINUTES,
    ONBOARDING_ANNOUNCE_THREAD_SUFFIX,
    ONBOARDING_ANNOUNCE_WELCOME,
    ONBOARDING_BACKFILL_DELAY_SECONDS,
    ONBOARDING_BACKFILL_PROGRESS_EVERY,
    ONBOARDING_CHAT_ARCHIVE_MINUTES,
    ONBOARDING_CHAT_THREAD_SUFFIX,
    ONBOARDING_CHAT_WELCOME,
    ONBOARDING_THREAD_NAME_MAX_CHARS,
)
from db import (
    delete_onboarding_thread,
    get_guild_config,
    get_onboarding_thread,
    get_onboarding_thread_by_announce,
    list_onboarding_threads,
    save_guild_config,
    save_onboarding_thread,
)

logger = logging.getLogger("i_GENTIC")

# Members whose thread pair is currently being created. A plain set works
# across event loops and prevents duplicate pairs from rapid join events.
_CREATING = set()

# Guilds currently running a background /setup onboarding remove-all purge.
_PURGING = set()


@dataclass
class MemberDeleteResult:
    user_id: int
    had_row: bool
    deleted_threads: int = 0
    missing_threads: int = 0
    failed: bool = False


@dataclass
class BulkRemoveResult:
    checked: int = 0
    cleaned_members: int = 0
    not_found_members: int = 0
    deleted_threads: int = 0
    missing_threads: int = 0
    failed_members: list = field(default_factory=list)


def is_purge_running(guild_id: int) -> bool:
    return guild_id in _PURGING


def _thread_name(display_name, suffix):
    base = (display_name or "Member").strip() or "Member"
    limit = max(1, ONBOARDING_THREAD_NAME_MAX_CHARS - len(suffix))
    return f"{base[:limit]}{suffix}"


def _resolve_channel(bot, guild, channel_id):
    if not channel_id:
        return None

    channel = guild.get_channel(channel_id)

    if channel is None:
        channel = bot.get_channel(channel_id)

    return channel


async def _resolve_thread(bot, guild, thread_id):
    if not thread_id:
        return None

    get_thread = getattr(guild, "get_thread", None)
    thread = get_thread(thread_id) if get_thread is not None else None

    if thread is None:
        thread = bot.get_channel(thread_id)

    if thread is None:
        try:
            thread = await bot.fetch_channel(thread_id)
        except (
            discord.NotFound,
            discord.Forbidden,
            discord.HTTPException,
        ):
            return None

    return thread


async def _unarchive(thread):
    if getattr(thread, "archived", False):
        try:
            await thread.edit(archived=False)
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ) as e:
            logger.warning(
                f"Could not unarchive onboarding thread {thread.id}: {e}"
            )
            return False

    return True


async def _send_welcome(thread, member, template):
    text = template.format(user=member.mention)
    allowed = discord.AllowedMentions(
        users=[member],
        everyone=False,
        roles=False,
        replied_user=False,
    )

    try:
        await thread.send(text, allowed_mentions=allowed)
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
    ) as e:
        logger.warning(
            f"Could not send onboarding welcome to thread {thread.id} "
            f"for {member.id}: {e}"
        )


async def _create_private_thread(
    parent,
    name,
    archive_minutes,
    member,
):
    thread = await parent.create_thread(
        name=name,
        type=discord.ChannelType.private_thread,
        auto_archive_duration=archive_minutes,
        invitable=False,
    )
    await thread.add_user(member)
    return thread


async def _configure_announce_thread(thread):
    # Discord threads do not support channel overwrites/set_permissions().
    # Locking the private thread prevents normal members from posting while
    # the bot can post via its validated parent Manage Threads permission.
    try:
        await thread.edit(locked=True)
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
    ) as e:
        logger.debug(
            f"Could not lock announcement thread {thread.id}: {e}"
        )


async def ensure_onboarding_threads(
    bot, member, config=None, *, send_welcome=True
):
    """Create or reuse both private threads; returns (chat, announce)."""
    if member is None or getattr(member, "bot", False):
        return None, None

    guild = member.guild
    config = config or get_guild_config(guild.id)

    if not config.onboarding_enabled:
        return None, None

    key = (guild.id, member.id)

    if key in _CREATING:
        # Another join/backfill is creating this member's pair; wait for it
        # instead of creating duplicates.
        for _ in range(100):
            await asyncio.sleep(0.05)

            if key not in _CREATING:
                break

        row = await get_onboarding_thread(guild.id, member.id)

        if row is None:
            return None, None

        return (
            await _resolve_thread(bot, guild, row[0]),
            await _resolve_thread(bot, guild, row[1]),
        )

    _CREATING.add(key)

    try:
        return await _ensure_onboarding_threads_impl(
            bot, member, config, send_welcome
        )
    finally:
        _CREATING.discard(key)


async def _ensure_onboarding_threads_impl(
    bot, member, config, send_welcome
):
    guild = member.guild

    chat_parent = _resolve_channel(
        bot, guild, config.onboarding_chat_channel_id
    )
    announce_parent = _resolve_channel(
        bot, guild, config.onboarding_announce_channel_id
    )

    if chat_parent is None or announce_parent is None:
        logger.warning(
            f"Onboarding threads skipped for {member.id} in guild "
            f"{guild.id}: parent channel missing "
            f"(chat={config.onboarding_chat_channel_id}, "
            f"announce={config.onboarding_announce_channel_id})."
        )
        return None, None

    row = await get_onboarding_thread(guild.id, member.id)
    chat_id, announce_id = row if row is not None else (None, None)

    chat_thread = await _resolve_thread(bot, guild, chat_id)
    announce_thread = await _resolve_thread(bot, guild, announce_id)

    if chat_thread is None and chat_id:
        await delete_onboarding_thread(guild.id, member.id)
        chat_id = None

    if announce_thread is None and announce_id:
        await delete_onboarding_thread(guild.id, member.id)
        announce_id = None

    if chat_thread is not None:
        await _unarchive(chat_thread)
        try:
            await chat_thread.add_user(member)
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ):
            pass
    else:
        try:
            chat_thread = await _create_private_thread(
                chat_parent,
                _thread_name(
                    member.display_name, ONBOARDING_CHAT_THREAD_SUFFIX
                ),
                ONBOARDING_CHAT_ARCHIVE_MINUTES,
                member,
            )
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ) as e:
            logger.error(
                f"Could not create onboarding chat thread for "
                f"{member.id} in guild {guild.id}: {e}"
            )
            chat_thread = None
        else:
            if send_welcome:
                await _send_welcome(
                    chat_thread, member, ONBOARDING_CHAT_WELCOME
                )

            chat_id = chat_thread.id
            await save_onboarding_thread(
                guild.id, member.id, chat_thread_id=chat_id
            )

    if announce_thread is not None:
        await _unarchive(announce_thread)
        try:
            await announce_thread.add_user(member)
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ):
            pass
        await _configure_announce_thread(announce_thread)
    else:
        try:
            announce_thread = await _create_private_thread(
                announce_parent,
                _thread_name(
                    member.display_name,
                    ONBOARDING_ANNOUNCE_THREAD_SUFFIX,
                ),
                ONBOARDING_ANNOUNCE_ARCHIVE_MINUTES,
                member,
            )
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ) as e:
            logger.error(
                f"Could not create onboarding announcement thread for "
                f"{member.id} in guild {guild.id}: {e}"
            )
            announce_thread = None
        else:
            await _configure_announce_thread(announce_thread)

            if send_welcome:
                await _send_welcome(
                    announce_thread,
                    member,
                    ONBOARDING_ANNOUNCE_WELCOME,
                )

            announce_id = announce_thread.id
            await save_onboarding_thread(
                guild.id, member.id,
                announce_thread_id=announce_id,
            )

    if chat_thread is not None or announce_thread is not None:
        await save_onboarding_thread(
            guild.id,
            member.id,
            chat_thread_id=chat_id if chat_thread is not None else None,
            announce_thread_id=(
                announce_id if announce_thread is not None else None
            ),
        )

    return chat_thread, announce_thread


def _ensure_mention(member, text):
    text = (text or "").strip()

    if f"<@{member.id}>" not in text and f"<@!{member.id}>" not in text:
        text = f"<@{member.id}> {text}"

    return text


async def send_member_thread_message(
    bot,
    guild_id,
    user_id,
    content,
    *,
    thread="announce",
    view=None,
):
    """Send to a member's existing onboarding thread.

    Never creates threads: if the row or thread is missing, returns False so
    the caller can decide between its old fallback and skipping. Friend VC
    pings pass thread="chat" so they always land in the join-time chat thread.
    """
    guild = bot.get_guild(guild_id) if hasattr(bot, "get_guild") else None

    if guild is None:
        return False

    member = guild.get_member(user_id)

    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except (
            discord.NotFound,
            discord.Forbidden,
            discord.HTTPException,
        ):
            return False

    row = await get_onboarding_thread(guild_id, user_id)

    if row is None:
        return False

    thread_id = row[0] if thread == "chat" else row[1]
    target = await _resolve_thread(bot, guild, thread_id)

    if target is None:
        return False

    if not await _unarchive(target):
        return False

    text = _ensure_mention(member, content)
    allowed = discord.AllowedMentions(
        users=[member],
        everyone=False,
        roles=False,
        replied_user=False,
    )

    try:
        kwargs = {"allowed_mentions": allowed}

        if view is not None:
            kwargs["view"] = view

        await target.send(text, **kwargs)
    except (
        discord.Forbidden,
        discord.NotFound,
        discord.HTTPException,
    ) as e:
        logger.warning(
            f"Onboarding {thread} message failed for {user_id} in guild "
            f"{guild_id}: {e}"
        )
        return False

    logger.info(
        f"Onboarding {thread} message sent to {user_id} in guild "
        f"{guild_id} (thread {target.id})."
    )
    return True


async def archive_member_threads(bot, member):
    """Archive both threads when a member leaves; keep history and IDs."""
    guild = member.guild
    row = await get_onboarding_thread(guild.id, member.id)

    if row is None:
        return

    for thread_id in row:
        thread = await _resolve_thread(bot, guild, thread_id)

        if thread is None or getattr(thread, "archived", False):
            continue

        try:
            await thread.edit(archived=True)
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ) as e:
            logger.debug(
                f"Could not archive onboarding thread {thread_id}: {e}"
            )


async def is_announce_thread(guild_id, channel_id):
    row = await get_onboarding_thread_by_announce(channel_id)

    if row is None:
        return False

    return row[0] == guild_id


async def is_member_chat_thread(guild_id, channel_id, user_id) -> bool:
    row = await get_onboarding_thread(guild_id, user_id)

    if row is None:
        return False

    return row[0] == channel_id


async def _delete_single_thread(bot, guild, thread_id, *, reason):
    """Delete one registered thread; returns (ok_to_clean_db, deleted_now)."""
    if not thread_id:
        return True, False

    get_thread = getattr(guild, "get_thread", None)
    thread = get_thread(thread_id) if get_thread is not None else None

    if thread is None:
        thread = bot.get_channel(thread_id)

    if thread is None:
        try:
            thread = await bot.fetch_channel(thread_id)
        except discord.NotFound:
            return True, False
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(
                f"Could not fetch onboarding thread {thread_id} in guild "
                f"{guild.id} for deletion: {e}"
            )
            return False, False

    try:
        await thread.delete(reason=reason)
    except discord.NotFound:
        return True, False
    except (discord.Forbidden, discord.HTTPException) as e:
        logger.warning(
            f"Could not delete onboarding thread {thread_id} in guild "
            f"{guild.id}: {e}"
        )
        return False, False

    return True, True


async def delete_member_onboarding_threads(
    bot,
    guild,
    user_id: int,
    *,
    reason: str = "Onboarding threads removed by admin",
) -> MemberDeleteResult:
    """Delete both registered threads for one member and clean the DB row.

    If a thread is already missing on Discord, the DB row is still cleaned.
    If deleting a thread fails (e.g., Forbidden/HTTP error), the DB row is
    retained so the admin can retry later.
    """
    row = await get_onboarding_thread(guild.id, user_id)

    if row is None:
        return MemberDeleteResult(user_id=user_id, had_row=False)

    chat_id, announce_id = row
    chat_ok, chat_deleted = await _delete_single_thread(
        bot, guild, chat_id, reason=reason
    )
    announce_ok, announce_deleted = await _delete_single_thread(
        bot, guild, announce_id, reason=reason
    )

    deleted_threads = int(chat_deleted) + int(announce_deleted)
    missing_threads = (
        (1 if chat_id and chat_ok and not chat_deleted else 0)
        + (1 if announce_id and announce_ok and not announce_deleted else 0)
    )

    if chat_ok and announce_ok:
        await delete_onboarding_thread(guild.id, user_id)
        return MemberDeleteResult(
            user_id=user_id,
            had_row=True,
            deleted_threads=deleted_threads,
            missing_threads=missing_threads,
            failed=False,
        )

    return MemberDeleteResult(
        user_id=user_id,
        had_row=True,
        deleted_threads=deleted_threads,
        missing_threads=missing_threads,
        failed=True,
    )


async def remove_members_onboarding_threads(
    bot,
    guild,
    members,
) -> BulkRemoveResult:
    """Delete registered onboarding threads for up to 10 selected members."""
    result = BulkRemoveResult()
    seen_ids = set()

    for member in members:
        if member is None or member.id in seen_ids:
            continue

        seen_ids.add(member.id)
        result.checked += 1

        outcome = await delete_member_onboarding_threads(
            bot,
            guild,
            member.id,
            reason="Selected member onboarding threads removed",
        )

        if not outcome.had_row:
            result.not_found_members += 1
            continue

        result.deleted_threads += outcome.deleted_threads
        result.missing_threads += outcome.missing_threads

        if outcome.failed:
            result.failed_members.append(member.id)
        else:
            result.cleaned_members += 1

    return result


async def _send_requester_dm(requester, text: str):
    if requester is None:
        return

    try:
        await requester.send(text)
    except (discord.Forbidden, discord.HTTPException) as e:
        logger.debug(
            f"Could not DM purge update to {getattr(requester, 'id', None)}: {e}"
        )


async def _run_onboarding_purge(
    bot,
    guild,
    rows,
    requester,
    previous_enabled: int,
):
    cleaned = 0
    deleted_threads = 0
    missing_threads = 0
    failed = 0
    total = len(rows)

    try:
        for index, (user_id, _chat_id, _announce_id) in enumerate(
            rows, start=1
        ):
            outcome = await delete_member_onboarding_threads(
                bot,
                guild,
                user_id,
                reason="Server-wide onboarding thread purge",
            )

            if outcome.had_row:
                deleted_threads += outcome.deleted_threads
                missing_threads += outcome.missing_threads

                if outcome.failed:
                    failed += 1
                else:
                    cleaned += 1

            if (
                ONBOARDING_BACKFILL_PROGRESS_EVERY > 0
                and index < total
                and index % ONBOARDING_BACKFILL_PROGRESS_EVERY == 0
            ):
                await _send_requester_dm(
                    requester,
                    f"🧹 Onboarding purge progress in **{guild.name}**: "
                    f"**{index}/{total}** members processed "
                    f"(cleaned: **{cleaned}**, threads deleted: "
                    f"**{deleted_threads}**, failed: **{failed}**).",
                )

            if ONBOARDING_BACKFILL_DELAY_SECONDS > 0 and index < total:
                await asyncio.sleep(ONBOARDING_BACKFILL_DELAY_SECONDS)

    finally:
        cfg = get_guild_config(guild.id).clone()
        cfg.onboarding_enabled = previous_enabled
        save_guild_config(cfg)
        _PURGING.discard(guild.id)

    restored_label = "enabled" if previous_enabled else "disabled"
    summary = (
        f"✅ Onboarding purge finished in **{guild.name}**.\n"
        f"Members cleaned: **{cleaned}/{total}**\n"
        f"Threads deleted: **{deleted_threads}** "
        f"(already missing: **{missing_threads}**)\n"
        f"Failed (kept in DB for retry): **{failed}**\n"
        f"Onboarding state restored to **{restored_label}**."
    )
    await _send_requester_dm(requester, summary)


def start_onboarding_purge(
    bot,
    guild,
    rows,
    requester,
) -> bool:
    """Start background deletion of all registered onboarding threads."""
    if guild.id in _PURGING:
        return False

    _PURGING.add(guild.id)
    config = get_guild_config(guild.id).clone()
    previous_enabled = int(bool(config.onboarding_enabled))

    if previous_enabled:
        config.onboarding_enabled = 0
        save_guild_config(config)

    asyncio.create_task(
        _run_onboarding_purge(
            bot, guild, list(rows), requester, previous_enabled
        )
    )
    return True