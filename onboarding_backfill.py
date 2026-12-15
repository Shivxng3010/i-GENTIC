"""Cap-aware onboarding backfill for members who joined before enable."""

import asyncio
import logging
from types import SimpleNamespace

import discord

from config import (
    ONBOARDING_ACTIVE_THREAD_CAP,
    ONBOARDING_BACKFILL_DELAY_SECONDS,
    ONBOARDING_BACKFILL_PROGRESS_EVERY,
    ONBOARDING_THREAD_HEADROOM_BUFFER,
)
from db import list_onboarding_threads, list_vc_watchers
from onboarding_threads import ensure_onboarding_threads

logger = logging.getLogger("i_GENTIC")

_tasks = {}


def active_thread_count(guild):
    return len(getattr(guild, "threads", []) or [])


def thread_headroom(guild):
    """New threads we may create while leaving room for future joins."""
    return max(
        0,
        ONBOARDING_ACTIVE_THREAD_CAP
        - ONBOARDING_THREAD_HEADROOM_BUFFER
        - active_thread_count(guild),
    )


def needed_threads(row):
    if row is None:
        return 2

    chat_id, announce_id = row
    return (0 if chat_id else 1) + (0 if announce_id else 1)


def plan_batch(targets, existing, headroom):
    """Pick members whose missing threads fit the headroom.

    Returns ``(selected, remaining, used)`` where ``remaining`` are members
    that still need threads but did not fit this run.
    """
    selected = []
    remaining = []
    used = 0

    for member in targets:
        need = needed_threads(existing.get(member.id))

        if need == 0:
            continue

        if used + need > headroom:
            remaining.append(member)
            continue

        selected.append(member)
        used += need

    return selected, remaining, used


def _join_order(member):
    """Newest known joins first; members without join dates go last."""
    joined_at = getattr(member, "joined_at", None)

    if joined_at is not None:
        return (0, -joined_at.timestamp())

    return (1, -member.id)


async def collect_targets(guild, scope, member=None):
    """Members to consider, watchers first and newest joins before older."""
    if scope == "member":
        if member is None or member.bot:
            return []

        return [member]

    watcher_ids = set(await list_vc_watchers(guild.id))

    if scope == "watchers":
        members = []

        for user_id in watcher_ids:
            target = guild.get_member(user_id)

            if target is None:
                fetch_member = getattr(guild, "fetch_member", None)

                if fetch_member is None:
                    continue

                try:
                    target = await fetch_member(user_id)
                except (
                    discord.NotFound,
                    discord.Forbidden,
                    discord.HTTPException,
                ):
                    continue

            if target is not None and not target.bot:
                members.append(target)

        members.sort(key=_join_order)
        return members

    members = getattr(guild, "members", [])

    if isinstance(members, dict):
        members = list(members.values())

    members = [
        candidate for candidate in members if not candidate.bot
    ]
    # Watchers first (their pings need a chat thread), then newest joins.
    members.sort(
        key=lambda candidate: (
            candidate.id not in watcher_ids,
            *_join_order(candidate),
        )
    )
    return members


async def prepare_backfill(guild, scope, member=None, config=None):
    """Resolve targets and fit them into the guild's active-thread headroom."""
    targets = await collect_targets(guild, scope, member)
    rows = await list_onboarding_threads(guild.id)
    existing = {row[0]: (row[1], row[2]) for row in rows}
    headroom = thread_headroom(guild)
    selected, remaining, used = plan_batch(targets, existing, headroom)

    return SimpleNamespace(
        config=config,
        targets=len(targets),
        already=sum(
            1
            for target in targets
            if needed_threads(existing.get(target.id)) == 0
        ),
        selected=selected,
        remaining=len(remaining),
        headroom=headroom,
        needed=used,
    )


async def _notify(user, text):
    if user is None:
        return

    try:
        await user.send(text)
    except Exception as e:
        logger.debug(f"Could not send backfill progress DM: {e}")


async def _run_backfill(bot, guild, config, selected, remaining, user):
    total = len(selected)
    ready = 0
    partial = 0
    failed = 0

    logger.info(
        f"Onboarding backfill started: guild={guild.id} "
        f"members={total} remaining={remaining}"
    )

    for index, member in enumerate(selected, 1):
        try:
            chat_thread, announce_thread = await ensure_onboarding_threads(
                bot,
                member,
                config,
                send_welcome=False,
            )
        except Exception as e:
            failed += 1
            logger.warning(
                f"Backfill failed for {member.id} in guild {guild.id}: {e}"
            )
        else:
            if chat_thread is not None and announce_thread is not None:
                ready += 1
            else:
                partial += 1
                logger.warning(
                    f"Backfill partially created threads for {member.id} "
                    f"in guild {guild.id}."
                )

        if (
            index % ONBOARDING_BACKFILL_PROGRESS_EVERY == 0
            or index == total
        ):
            await _notify(
                user,
                f"🧵 Onboarding backfill: {index}/{total} processed "
                f"(ready {ready}, partial {partial}, failed {failed}).",
            )

        await asyncio.sleep(ONBOARDING_BACKFILL_DELAY_SECONDS)

    summary = (
        f"✅ Onboarding backfill finished.\n"
        f"Processed: {total}\n"
        f"Ready: {ready}\n"
        f"Partial: {partial}\n"
        f"Failed: {failed}"
    )

    if remaining:
        summary += (
            f"\nSkipped by active-thread cap: {remaining}. "
            "Threads archive after 3–7 days; run the command again later "
            "to cover the rest."
        )

    logger.info(
        f"Onboarding backfill finished: guild={guild.id} total={total} "
        f"ready={ready} partial={partial} failed={failed} "
        f"remaining={remaining}"
    )
    await _notify(user, summary)


def is_backfill_running(guild_id):
    task = _tasks.get(guild_id)
    return task is not None and not task.done()


def start_backfill(bot, guild, config, selected, remaining, user):
    """Start one background backfill per guild; False if one is running."""
    if is_backfill_running(guild.id):
        return False

    task = asyncio.create_task(
        _run_backfill(bot, guild, config, selected, remaining, user)
    )
    _tasks[guild.id] = task

    def _cleanup(done):
        if _tasks.get(guild.id) is done:
            _tasks.pop(guild.id, None)

    task.add_done_callback(_cleanup)
    return True
