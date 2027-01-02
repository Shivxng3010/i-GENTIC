"""Study cog: personal stats, leaderboard, milestones, and the /study group."""

import asyncio
import logging
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

import db
import interaction_checks
import modules_runtime
from command_groups import (
    bind_group_commands,
    study_group,
    study_milestones_group,
)
from db import db_connect, get_user_stats

logger = logging.getLogger("i_GENTIC")

STUDY_STATS_MODULE_ID = "study.stats"
STUDY_MILESTONE_INTERACTION_CHECK_KEY = "study.milestones"
MILESTONE_AUDIT_REASON = "Study hour milestone reached"
MILESTONE_UNSTACK_REASON = "Study hour milestone upgraded (non-stacking)"
MILESTONE_CYCLE_REASON = "Study milestone cycle boundary review"
MILESTONE_SCHEDULER_INTERVAL_SECONDS = 30
MILESTONE_BACKFILL_DELAY_SECONDS = 0.05
MILESTONE_BACKFILL_PROGRESS_EVERY = 25

MILESTONE_BASIS_LABELS = {
    "today": "Today",
    "past_7_days": "Past 7 Days",
    "past_30_days": "Past 30 Days",
    "total_lifetime": "Total Lifetime",
    "server": "Server study time",
}
MILESTONE_STAT_FIELD_LABELS = {
    "today": "Study Time (Today)",
    "past_7_days": "Study Time (Past 7 Days)",
    "past_30_days": "Study Time (Past 30 Days)",
    "total_lifetime": "Study Time (Total Lifetime)",
    "server": "Server Study Time",
}
MILESTONE_SHORT_BASIS_LABELS = {
    "today": "Today",
    "past_7_days": "Past 7 Days",
    "past_30_days": "Past 30 Days",
    "total_lifetime": "Total Lifetime",
    "server": "Server",
}
MILESTONE_BASIS_CHOICES = [
    app_commands.Choice(name=MILESTONE_BASIS_LABELS[basis], value=basis)
    for basis in db.STUDY_MILESTONE_BASES
]
_STATS_BASIS_INDEX = {
    "today": 0,
    "past_7_days": 1,
    "past_30_days": 2,
    "total_lifetime": 3,
}


def format_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"`{h} hours {m} minutes`"


def _format_remaining_time(seconds: float) -> str:
    if 0 < seconds < 60:
        return "`< 1 minute`"
    return format_time(seconds)


def _is_study_admin(interaction: discord.Interaction) -> bool:
    guild = interaction.guild
    user = interaction.user
    if guild is None or user is None:
        return False
    if getattr(guild, "owner_id", None) == getattr(user, "id", None):
        return True
    perms = getattr(user, "guild_permissions", None)
    if perms is None:
        return False
    return bool(
        getattr(perms, "administrator", False)
        or getattr(perms, "manage_guild", False)
    )


def _role_assign_error(guild, role) -> Optional[str]:
    """Return an error string if the bot cannot safely assign/remove role."""
    if role is None:
        return "Role not found."

    role_guild = getattr(role, "guild", None)
    if role_guild is not None and role_guild.id != guild.id:
        return "That role does not belong to this server."

    is_default = getattr(role, "is_default", None)
    if (callable(is_default) and is_default()) or role.id == guild.id:
        return "The @everyone role cannot be used as a milestone reward."

    if getattr(role, "managed", False):
        return "Managed or integration roles cannot be used as milestone rewards."

    me = getattr(guild, "me", None)
    if me is None:
        return "Bot member state is unavailable to check role permissions."

    me_perms = getattr(me, "guild_permissions", None)
    if me_perms is None or not (
        getattr(me_perms, "manage_roles", False)
        or getattr(me_perms, "administrator", False)
    ):
        return "I need the Manage Roles permission to assign milestone roles."

    bot_top = getattr(me, "top_role", None)
    if bot_top is None or bot_top.position <= role.position:
        return (
            "That role is at or above my highest role. Move my role above it "
            "first."
        )

    return None


def _actor_role_error(interaction: discord.Interaction, role) -> Optional[str]:
    """Prevent Manage Server users from managing roles at/above their own."""
    guild = interaction.guild
    user = interaction.user
    if guild is None or user is None:
        return "This command can only be used inside a server."

    if getattr(guild, "owner_id", None) == getattr(user, "id", None):
        return None

    perms = getattr(user, "guild_permissions", None)
    if perms is not None and getattr(perms, "administrator", False):
        return None

    actor_top = getattr(user, "top_role", None)
    if actor_top is None or actor_top.position <= role.position:
        return (
            "You can only manage milestone roles below your highest role."
        )

    return None


def _announce_channel_permission_error(guild, channel) -> Optional[str]:
    me = getattr(guild, "me", None)
    perms_for = getattr(channel, "permissions_for", None)
    if me is None or not callable(perms_for):
        return None

    perms = perms_for(me)
    missing = []
    if not getattr(perms, "view_channel", True):
        missing.append("View Channel")
    if not getattr(perms, "send_messages", True):
        missing.append("Send Messages")
    if not getattr(perms, "embed_links", True):
        missing.append("Embed Links")

    if missing:
        return (
            f"I need {', '.join(missing)} permission in {channel.mention} "
            "to post milestone announcements."
        )
    return None


def _format_milestone_config_summary(guild, settings, milestone_count: int) -> str:
    fallback_id = db.get_guild_config(guild.id).notification_channel_id
    if settings.announce_channel_id is not None:
        channel_text = f"<#{settings.announce_channel_id}> (custom)"
    elif fallback_id is not None:
        channel_text = f"<#{fallback_id}> (study notifications fallback)"
    else:
        channel_text = "Not set (no fallback channel configured)"

    announce_status = "Enabled" if settings.announce_enabled else "Disabled"
    stack_status = (
        "Enabled (keep lower milestone roles)"
        if settings.stack_roles
        else "Disabled (keep only highest earned tier)"
    )

    return (
        f"**Announcements:** {announce_status}\n"
        f"**Announcement channel:** {channel_text}\n"
        f"**Stack roles:** {stack_status}\n"
        f"**Configured milestones:** {milestone_count}/"
        f"{db.STUDY_MILESTONE_MAX_PER_GUILD}"
    )


async def _send_milestone_announcement(
    bot,
    guild,
    member,
    settings,
    basis_totals: dict,
    newly_awarded: list,
) -> bool:
    if not settings.announce_enabled or not newly_awarded:
        return False

    channel_id = settings.announce_channel_id
    if channel_id is None:
        channel_id = db.get_guild_config(guild.id).notification_channel_id

    if channel_id is None:
        return False

    channel = guild.get_channel(channel_id)
    if channel is None and bot is not None:
        candidate = bot.get_channel(channel_id)
        if candidate is not None and getattr(
            getattr(candidate, "guild", None), "id", None
        ) == guild.id:
            channel = candidate

    if channel is None:
        return False

    lines = [
        f"• **{milestone.hours}h** — {role.mention}"
        for milestone, role in newly_awarded
    ]
    embed = discord.Embed(
        title="🎉 Study Milestone Reached!",
        description=(
            f"Congrats {member.mention}! You unlocked new study milestone "
            f"reward(s) on **{discord.utils.escape_markdown(guild.name)}**:\n\n"
            + "\n".join(lines)
        ),
        color=discord.Color.gold(),
    )
    seen_bases = set()
    for milestone, _ in newly_awarded:
        if milestone.basis in seen_bases:
            continue
        seen_bases.add(milestone.basis)
        embed.add_field(
            name=MILESTONE_STAT_FIELD_LABELS.get(
                milestone.basis, "Study Time"
            ),
            value=format_time(basis_totals.get(milestone.basis, 0.0)),
            inline=False,
        )

    try:
        await channel.send(
            content=member.mention,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(
                users=True, roles=False, everyone=False
            ),
        )
        return True
    except (discord.Forbidden, discord.HTTPException) as exc:
        logger.warning(
            f"Could not send study milestone announcement in guild "
            f"{guild.id} channel {channel_id}: {exc}"
        )
        return False
    except Exception:
        logger.exception(
            f"Unexpected error sending study milestone announcement in "
            f"guild {guild.id} channel {channel_id}"
        )
        return False


async def _load_basis_totals(guild_id, user_id, milestones) -> dict:
    """Load only the basis totals required by the supplied milestones."""
    bases = {milestone.basis for milestone in milestones}
    totals = {}
    stat_bases = bases & set(_STATS_BASIS_INDEX)
    if stat_bases:
        stats = await get_user_stats(int(user_id))
        for basis in stat_bases:
            totals[basis] = float(
                stats[_STATS_BASIS_INDEX[basis]] or 0.0
            )
    if "server" in bases:
        totals["server"] = float(
            await asyncio.to_thread(
                db.get_guild_user_study_seconds,
                int(guild_id),
                int(user_id),
            )
        )
    return totals


async def check_study_milestones(
    bot,
    member: discord.Member,
    *,
    now_ts: Optional[float] = None,
    allow_announcements: bool = True,
) -> dict:
    """Grant eligible milestone roles immediately for one member.

    Cumulative bases use permanent award dedup. Rolling bases keep an active
    role-state row and shared per-member cycle; reaching the boundary never
    relies on a permanent award row, so a later cycle can grant the role again.
    """
    result = {"awarded": [], "removed": [], "announced": False}

    if member is None or getattr(member, "bot", False):
        return result

    guild = getattr(member, "guild", None)
    if guild is None:
        return result

    if not modules_runtime.is_module_enabled(guild.id, STUDY_STATS_MODULE_ID):
        return result

    milestones = await asyncio.to_thread(db.list_study_milestones, guild.id)
    if not milestones:
        return result

    settings = await asyncio.to_thread(
        db.get_study_milestone_settings, guild.id
    )
    basis_totals = await _load_basis_totals(
        guild.id, member.id, milestones
    )

    existing_awards = await asyncio.to_thread(
        db.list_study_milestone_awards, guild.id, member.id
    )
    awarded_keys = {(a.hours, a.role_id) for a in existing_awards}
    existing_states = await asyncio.to_thread(
        db.list_study_milestone_role_states, guild.id, member.id
    )
    state_bases = {
        (state.hours, state.role_id): state.basis
        for state in existing_states
    }
    state_keys = set(state_bases)
    existing_cycles = await asyncio.to_thread(
        db.list_study_milestone_cycles, guild.id, member.id
    )
    cycle_bases = {cycle.basis for cycle in existing_cycles}
    cycle_now = float(time.time() if now_ts is None else now_ts)

    current_role_ids = {r.id for r in getattr(member, "roles", ())}
    touched_bases = set()
    managed_awarded = []
    announce_newly = []

    async def _grant_failure_log(milestone, exc=None, unexpected=False):
        if unexpected:
            logger.exception(
                f"Unexpected error granting milestone role "
                f"{milestone.role_id} to user {member.id} in guild {guild.id}"
            )
        else:
            logger.warning(
                f"Failed to grant milestone role {milestone.role_id} to user "
                f"{member.id} in guild {guild.id}: {exc}"
            )

    async def _ensure_one(milestone):
        key = (milestone.hours, milestone.role_id)
        role = guild.get_role(milestone.role_id)
        err = _role_assign_error(guild, role)
        if err is not None:
            logger.warning(
                f"Skipping study milestone role {milestone.role_id} in "
                f"guild {guild.id}: {err}"
            )
            return None

        periodic = milestone.basis in db.STUDY_MILESTONE_PERIODIC_BASES
        role_present = role.id in current_role_ids

        if not periodic:
            if key in awarded_keys:
                if role_present:
                    return {"status": "present", "added": False}
                return {"status": "unavailable", "added": False}

            added = False
            if not role_present:
                try:
                    await member.add_roles(role, reason=MILESTONE_AUDIT_REASON)
                except (discord.Forbidden, discord.HTTPException) as exc:
                    await _grant_failure_log(milestone, exc)
                    return None
                except Exception:
                    await _grant_failure_log(milestone, unexpected=True)
                    return None
                current_role_ids.add(role.id)
                added = True

            try:
                inserted = await asyncio.to_thread(
                    db.record_study_milestone_award,
                    guild.id,
                    member.id,
                    milestone.hours,
                    milestone.role_id,
                )
            except Exception:
                await _grant_failure_log(milestone, unexpected=True)
                return None
            awarded_keys.add(key)
            if inserted:
                announce_newly.append((milestone, role))
                managed_awarded.append(milestone)
                return {"status": "managed", "added": added}
            if added:
                managed_awarded.append(milestone)
                return {"status": "managed", "added": True}
            return {"status": "present", "added": False}

        if key in state_keys and role_present:
            return {"status": "present", "added": False}

        added = False
        if not role_present:
            try:
                await member.add_roles(role, reason=MILESTONE_AUDIT_REASON)
            except (discord.Forbidden, discord.HTTPException) as exc:
                await _grant_failure_log(milestone, exc)
                return None
            except Exception:
                await _grant_failure_log(milestone, unexpected=True)
                return None
            current_role_ids.add(role.id)
            added = True

        try:
            inserted = await asyncio.to_thread(
                db.record_study_milestone_award,
                guild.id,
                member.id,
                milestone.hours,
                milestone.role_id,
            )
        except Exception:
            await _grant_failure_log(milestone, unexpected=True)
            return None

        if key not in state_keys:
            try:
                await asyncio.to_thread(
                    db.upsert_study_milestone_role_state,
                    guild.id,
                    member.id,
                    milestone.hours,
                    milestone.role_id,
                    milestone.basis,
                )
            except Exception:
                await _grant_failure_log(milestone, unexpected=True)
                return None
            state_keys.add(key)
            state_bases[key] = milestone.basis

        touched_bases.add(milestone.basis)
        awarded_keys.add(key)
        if inserted:
            announce_newly.append((milestone, role))
        managed_awarded.append(milestone)
        return {"status": "managed", "added": added}

    eligible = [
        milestone
        for milestone in milestones
        if basis_totals.get(milestone.basis, 0.0)
        >= milestone.hours * 3600
    ]

    if settings.stack_roles:
        for milestone in eligible:
            await _ensure_one(milestone)
    elif eligible:
        tiers = {}
        for milestone in eligible:
            tiers.setdefault(milestone.hours, []).append(milestone)

        active_tier_hours = None
        active_had_new_role = False
        for tier_hours in sorted(tiers.keys(), reverse=True):
            tier_succeeded = False
            tier_new_role = False
            for milestone in tiers[tier_hours]:
                outcome = await _ensure_one(milestone)
                if outcome is None:
                    continue
                if outcome["status"] in ("present", "managed"):
                    tier_succeeded = True
                    if outcome["added"]:
                        tier_new_role = True
            if tier_succeeded:
                active_tier_hours = tier_hours
                active_had_new_role = tier_new_role
                break

        if active_tier_hours is not None:
            protected_role_ids = {
                m.role_id for m in milestones if m.hours >= active_tier_hours
            }
            lower_role_ids = {
                m.role_id for m in milestones if m.hours < active_tier_hours
            } - protected_role_ids

            for rid in sorted(lower_role_ids):
                if rid not in current_role_ids:
                    continue
                matching_lower = [
                    m
                    for m in milestones
                    if m.role_id == rid and m.hours < active_tier_hours
                ]
                managed_matching = [
                    m
                    for m in matching_lower
                    if (m.hours, m.role_id) in state_keys
                    and m.basis in db.STUDY_MILESTONE_PERIODIC_BASES
                ]
                all_periodic = bool(matching_lower) and all(
                    m.basis in db.STUDY_MILESTONE_PERIODIC_BASES
                    for m in matching_lower
                )
                if (
                    all_periodic
                    and managed_matching
                    and not active_had_new_role
                ):
                    continue

                old_role = guild.get_role(rid)
                err = _role_assign_error(guild, old_role)
                if err is not None:
                    logger.warning(
                        f"Skipping non-stacking removal of role {rid} in "
                        f"guild {guild.id}: {err}"
                    )
                    continue
                try:
                    await member.remove_roles(
                        old_role, reason=MILESTONE_UNSTACK_REASON
                    )
                    current_role_ids.discard(rid)
                    result["removed"].append(old_role)
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning(
                        f"Failed to remove lower milestone role {rid} from "
                        f"user {member.id} in guild {guild.id}: {exc}"
                    )
                    continue
                except Exception:
                    logger.exception(
                        f"Unexpected error removing lower milestone role "
                        f"{rid} from user {member.id} in guild {guild.id}"
                    )
                    continue

                for milestone in managed_matching:
                    state_key = (milestone.hours, milestone.role_id)
                    try:
                        await asyncio.to_thread(
                            db.delete_study_milestone_role_state,
                            guild.id,
                            member.id,
                            milestone.hours,
                            milestone.role_id,
                        )
                    except Exception:
                        logger.exception(
                            f"Unexpected error clearing study milestone state "
                            f"for role {rid} in guild {guild.id}"
                        )
                        continue
                    state_keys.discard(state_key)
                    state_bases.pop(state_key, None)
                    try:
                        await asyncio.to_thread(
                            db.delete_study_milestone_cycle_if_empty,
                            guild.id,
                            member.id,
                            milestone.basis,
                        )
                    except Exception:
                        logger.exception(
                            f"Unexpected error cleaning study milestone cycle "
                            f"for user {member.id} in guild {guild.id}"
                        )

    if state_bases:
        for basis in set(state_bases.values()):
            if basis in touched_bases or basis not in cycle_bases:
                try:
                    await asyncio.to_thread(
                        db.upsert_study_milestone_cycle,
                        guild.id,
                        member.id,
                        basis,
                        cycle_now,
                    )
                except Exception:
                    logger.exception(
                        f"Unexpected error saving study milestone cycle for "
                        f"user {member.id}, basis={basis} in guild {guild.id}"
                    )

    result["awarded"] = managed_awarded
    if allow_announcements and announce_newly:
        result["announced"] = await _send_milestone_announcement(
            bot, guild, member, settings, basis_totals, announce_newly
        )

    return result


async def reconcile_study_milestone_cycle(
    bot,
    guild,
    member,
    basis: str,
    *,
    now_ts: Optional[float] = None,
) -> dict:
    """Review one member's periodic basis at a cycle boundary."""
    result = {
        "basis": basis,
        "awarded": [],
        "removed": [],
        "evaluated": False,
        "cycle_active": False,
    }
    if guild is None or member is None or getattr(member, "bot", False):
        return result
    if basis not in db.STUDY_MILESTONE_PERIODIC_BASES:
        return result
    if not modules_runtime.is_module_enabled(guild.id, STUDY_STATS_MODULE_ID):
        return result

    cycle_now = float(time.time() if now_ts is None else now_ts)
    milestones = await asyncio.to_thread(db.list_study_milestones, guild.id)
    basis_milestones = [m for m in milestones if m.basis == basis]
    if not basis_milestones:
        await asyncio.to_thread(
            db.delete_study_milestone_member_state,
            guild.id,
            member.id,
            basis,
        )
        return result

    try:
        eval_result = await check_study_milestones(
            bot,
            member,
            now_ts=cycle_now,
            allow_announcements=False,
        )
    except Exception:
        logger.exception(
            f"Study milestone boundary evaluation failed for "
            f"guild={guild.id} user={member.id} basis={basis}"
        )
    else:
        result["evaluated"] = True
        result["awarded"] = eval_result.get("awarded", [])
        result["removed"].extend(eval_result.get("removed", []))

    settings = await asyncio.to_thread(
        db.get_study_milestone_settings, guild.id
    )
    basis_totals = await _load_basis_totals(
        guild.id, member.id, milestones
    )
    states = await asyncio.to_thread(
        db.list_study_milestone_role_states,
        guild.id,
        member.id,
        basis,
    )
    milestones_by_key = {
        (m.hours, m.role_id): m for m in milestones
    }
    current_role_ids = {r.id for r in getattr(member, "roles", ())}

    highest_eligible_held_hours = None
    if not settings.stack_roles:
        for milestone in milestones:
            if (
                basis_totals.get(milestone.basis, 0.0)
                < milestone.hours * 3600
            ):
                continue
            role = guild.get_role(milestone.role_id)
            if role is not None and role.id in current_role_ids:
                if (
                    highest_eligible_held_hours is None
                    or milestone.hours > highest_eligible_held_hours
                ):
                    highest_eligible_held_hours = milestone.hours

    for state in states:
        try:
            milestone = milestones_by_key.get((state.hours, state.role_id))
            if milestone is None or milestone.basis != basis:
                await asyncio.to_thread(
                    db.delete_study_milestone_role_state,
                    guild.id,
                    member.id,
                    state.hours,
                    state.role_id,
                )
                continue

            eligible = (
                basis_totals.get(basis, 0.0) >= state.hours * 3600
            )
            remove_for_stack = (
                not settings.stack_roles
                and eligible
                and highest_eligible_held_hours is not None
                and state.hours < highest_eligible_held_hours
            )
            if eligible and not remove_for_stack:
                continue

            role = guild.get_role(state.role_id)
            if role is None or role.id not in current_role_ids:
                await asyncio.to_thread(
                    db.delete_study_milestone_role_state,
                    guild.id,
                    member.id,
                    state.hours,
                    state.role_id,
                )
                continue

            err = _role_assign_error(guild, role)
            if err is not None:
                logger.warning(
                    f"Skipping study milestone cycle removal of role "
                    f"{state.role_id} in guild {guild.id}: {err}"
                )
                continue

            reason = (
                MILESTONE_UNSTACK_REASON
                if remove_for_stack
                else MILESTONE_CYCLE_REASON
            )
            try:
                await member.remove_roles(role, reason=reason)
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning(
                    f"Failed to remove study milestone role {state.role_id} "
                    f"at cycle boundary for user {member.id} in guild "
                    f"{guild.id}: {exc}"
                )
                continue
            except Exception:
                logger.exception(
                    f"Unexpected error removing study milestone role "
                    f"{state.role_id} at cycle boundary for user {member.id} "
                    f"in guild {guild.id}"
                )
                continue

            current_role_ids.discard(role.id)
            result["removed"].append(role)
            await asyncio.to_thread(
                db.delete_study_milestone_role_state,
                guild.id,
                member.id,
                state.hours,
                state.role_id,
            )
        except Exception:
            logger.exception(
                f"Study milestone boundary failed for role state "
                f"hours={state.hours} role={state.role_id} in guild "
                f"{guild.id}, user={member.id}, basis={basis}"
            )

    remaining_states = await asyncio.to_thread(
        db.list_study_milestone_role_states,
        guild.id,
        member.id,
        basis,
    )
    if remaining_states:
        result["cycle_active"] = True
        try:
            await asyncio.to_thread(
                db.upsert_study_milestone_cycle,
                guild.id,
                member.id,
                basis,
                cycle_now,
            )
        except Exception:
            logger.exception(
                f"Unexpected error rescheduling study milestone cycle for "
                f"user {member.id}, basis={basis} in guild {guild.id}"
            )
    else:
        try:
            await asyncio.to_thread(
                db.delete_study_milestone_cycle,
                guild.id,
                member.id,
                basis,
            )
        except Exception:
            logger.exception(
                f"Unexpected error clearing study milestone cycle for "
                f"user {member.id}, basis={basis} in guild {guild.id}"
            )

    return result


async def reconcile_due_study_milestones(
    bot,
    *,
    now_ts: Optional[float] = None,
    limit: Optional[int] = None,
    lock_getter=None,
) -> dict:
    """Process every due milestone cycle once, isolating per-member failures."""
    due_now = float(time.time() if now_ts is None else now_ts)
    cycles = await asyncio.to_thread(
        db.list_due_study_milestone_cycles, due_now, limit
    )
    summary = {
        "cycles": len(cycles),
        "processed": 0,
        "failed": 0,
        "awarded": 0,
        "removed": 0,
        "cleaned": 0,
    }

    for cycle in cycles:
        try:
            guild = bot.get_guild(cycle.guild_id) if bot is not None else None
            if guild is None:
                await asyncio.to_thread(
                    db.delete_study_milestone_member_state,
                    cycle.guild_id,
                    cycle.user_id,
                    cycle.basis,
                )
                summary["cleaned"] += 1
                continue

            member = guild.get_member(cycle.user_id)
            if member is None or getattr(member, "bot", False):
                await asyncio.to_thread(
                    db.delete_study_milestone_member_state,
                    cycle.guild_id,
                    cycle.user_id,
                    cycle.basis,
                )
                summary["cleaned"] += 1
                continue

            if not modules_runtime.is_module_enabled(
                guild.id, STUDY_STATS_MODULE_ID
            ):
                continue

            async def _run_cycle():
                return await reconcile_study_milestone_cycle(
                    bot, guild, member, cycle.basis, now_ts=due_now
                )

            if lock_getter is not None:
                lock = lock_getter(guild.id, member.id)
                async with lock:
                    cycle_result = await _run_cycle()
            else:
                cycle_result = await _run_cycle()

            summary["processed"] += 1
            summary["awarded"] += len(cycle_result.get("awarded", []))
            summary["removed"] += len(cycle_result.get("removed", []))
        except asyncio.CancelledError:
            raise
        except Exception:
            summary["failed"] += 1
            logger.exception(
                f"Study milestone cycle failed for guild={cycle.guild_id} "
                f"user={cycle.user_id} basis={cycle.basis}"
            )

    return summary


class StudyCog(commands.Cog):
    """Study statistics, leaderboard, and milestone commands."""

    def __init__(self, bot):
        self.bot = bot
        bind_group_commands(study_group, self)
        self._milestone_member_locks = {}
        self._milestone_hook_inflight = set()
        self._milestone_backfill_tasks = {}
        self._milestone_backfill_pending = {}
        self._milestone_scheduler_task = None
        interaction_checks.register_interaction_check(
            bot,
            STUDY_MILESTONE_INTERACTION_CHECK_KEY,
            self._study_interaction_check,
            priority=20,
        )

    def _get_member_lock(self, guild_id, user_id):
        locks = getattr(self, "_milestone_member_locks", None)
        if locks is None:
            locks = {}
            self._milestone_member_locks = locks
        key = (int(guild_id), int(user_id))
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        return lock

    def _backfill_maps(self):
        tasks = getattr(self, "_milestone_backfill_tasks", None)
        pending = getattr(self, "_milestone_backfill_pending", None)
        if tasks is None:
            tasks = {}
            self._milestone_backfill_tasks = tasks
        if pending is None:
            pending = {}
            self._milestone_backfill_pending = pending
        return tasks, pending

    async def evaluate_study_milestones(
        self,
        member: discord.Member,
        *,
        now_ts: Optional[float] = None,
        allow_announcements: bool = True,
    ) -> dict:
        guild = getattr(member, "guild", None)
        if guild is None:
            return await check_study_milestones(
                self.bot,
                member,
                now_ts=now_ts,
                allow_announcements=allow_announcements,
            )
        lock = self._get_member_lock(guild.id, member.id)
        async with lock:
            return await check_study_milestones(
                self.bot,
                member,
                now_ts=now_ts,
                allow_announcements=allow_announcements,
            )

    async def _study_interaction_check(
        self, interaction: discord.Interaction
    ) -> bool:
        try:
            guild = getattr(interaction, "guild", None)
            user = getattr(interaction, "user", None)
            if guild is None or user is None:
                return True
            if getattr(user, "bot", False):
                return True
            if not modules_runtime.is_module_enabled(
                guild.id, STUDY_STATS_MODULE_ID
            ):
                return True

            member = None
            get_member = getattr(guild, "get_member", None)
            if callable(get_member):
                member = get_member(user.id)
            if member is None and getattr(user, "guild", None) is guild:
                member = user
            if member is None or getattr(member, "bot", False):
                return True

            inflight = getattr(self, "_milestone_hook_inflight", None)
            if inflight is None:
                inflight = set()
                self._milestone_hook_inflight = inflight
            key = (int(guild.id), int(member.id))
            if key in inflight:
                return True
            inflight.add(key)
            try:
                await self.evaluate_study_milestones(member)
            finally:
                inflight.discard(key)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Study milestone slash-command check failed for "
                f"guild={getattr(getattr(interaction, 'guild', None), 'id', None)} "
                f"user={getattr(getattr(interaction, 'user', None), 'id', None)}"
            )
        return True

    async def _ensure_milestone_scheduler(self):
        task = getattr(self, "_milestone_scheduler_task", None)
        if task is not None and not task.done():
            return
        self._milestone_scheduler_task = asyncio.create_task(
            self._milestone_scheduler_loop()
        )

    async def cog_load(self):
        await self._ensure_milestone_scheduler()

    @commands.Cog.listener()
    async def on_ready(self):
        await self._ensure_milestone_scheduler()

    async def cog_unload(self):
        interaction_checks.unregister_interaction_check(
            self.bot,
            STUDY_MILESTONE_INTERACTION_CHECK_KEY,
            self._study_interaction_check,
        )
        tasks, pending = self._backfill_maps()
        pending.clear()
        running = [task for task in tasks.values() if not task.done()]
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)

        scheduler = getattr(self, "_milestone_scheduler_task", None)
        self._milestone_scheduler_task = None
        if scheduler is not None and not scheduler.done():
            scheduler.cancel()
            try:
                await scheduler
            except asyncio.CancelledError:
                pass

    async def _milestone_scheduler_loop(self):
        while True:
            try:
                await self.reconcile_due_milestones()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Study milestone scheduler tick failed")
            await asyncio.sleep(MILESTONE_SCHEDULER_INTERVAL_SECONDS)

    async def reconcile_due_milestones(self, *, now_ts=None, limit=None):
        return await reconcile_due_study_milestones(
            self.bot,
            now_ts=now_ts,
            limit=limit,
            lock_getter=self._get_member_lock,
        )

    def schedule_server_milestone_sync(self, guild, requester=None) -> bool:
        """Start (or queue) a full-server milestone sync for one guild."""
        if guild is None:
            return False
        tasks, pending = self._backfill_maps()
        guild_id = int(guild.id)
        running = tasks.get(guild_id)
        if running is not None and not running.done():
            pending[guild_id] = requester
            return False

        pending.pop(guild_id, None)
        task = asyncio.create_task(
            self._run_milestone_backfill(guild, requester)
        )
        tasks[guild_id] = task

        def _cleanup(done):
            if tasks.get(guild_id) is not done:
                return
            tasks.pop(guild_id, None)
            if guild_id in pending:
                next_requester = pending.pop(guild_id)
                try:
                    self.schedule_server_milestone_sync(
                        guild, next_requester
                    )
                except RuntimeError:
                    logger.debug(
                        "Study milestone queued sync skipped after loop close"
                    )

        task.add_done_callback(_cleanup)
        return True

    async def _run_milestone_backfill(self, guild, requester):
        members = getattr(guild, "members", []) or []
        if isinstance(members, dict):
            members = list(members.values())
        targets = [
            member for member in members if not getattr(member, "bot", False)
        ]
        processed = 0
        awarded = 0
        failed = 0
        total = len(targets)

        for index, member in enumerate(targets, 1):
            try:
                sync_result = await self.evaluate_study_milestones(member)
            except asyncio.CancelledError:
                raise
            except Exception:
                failed += 1
                logger.exception(
                    f"Study milestone sync failed for user {member.id} "
                    f"in guild {guild.id}"
                )
            else:
                processed += 1
                awarded += len(sync_result.get("awarded", []))
            if index < total and MILESTONE_BACKFILL_DELAY_SECONDS > 0:
                await asyncio.sleep(MILESTONE_BACKFILL_DELAY_SECONDS)

        summary = (
            f"Study milestone sync finished for {guild.name}: "
            f"{processed} member(s) checked, {awarded} role award(s), "
            f"{failed} failed."
        )
        logger.info(
            f"Study milestone sync finished: guild={guild.id} "
            f"processed={processed} awarded={awarded} failed={failed}"
        )
        send = getattr(requester, "send", None)
        if callable(send):
            try:
                await send(summary)
            except Exception as exc:
                logger.debug(
                    f"Could not send study milestone sync summary: {exc}"
                )

    @study_group.command(
        name="stats",
        description="Show your verified study statistics.",
    )
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def stats(self, interaction: discord.Interaction):
        today_s, week_s, month_s, total_s = await get_user_stats(
            interaction.user.id
        )

        embed = discord.Embed(
            title="📊 Your Study Statistics",
            description=(
                f"Verified study report for "
                f"**{interaction.user.display_name}**:"
            ),
            color=discord.Color.blue(),
        )

        embed.add_field(
            name="📅 Today",
            value=format_time(today_s),
            inline=False,
        )
        embed.add_field(
            name="📅 Past 7 Days",
            value=format_time(week_s),
            inline=False,
        )
        embed.add_field(
            name="🗓️ Past 30 Days",
            value=format_time(month_s),
            inline=False,
        )
        embed.add_field(
            name="⭐ Total Lifetime",
            value=format_time(total_s),
            inline=False,
        )

        await interaction.response.send_message(embed=embed)

    @study_group.command(
        name="leaderboard",
        description="Show this server's study leaderboard.",
    )
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        guild = interaction.guild

        def _fetch_leaderboard(guild_id: int):
            conn = db_connect()
            cursor = conn.cursor()

            # Is server ke liye save hui sessions.
            cursor.execute(
                "SELECT user_id, SUM(duration) AS total FROM study_sessions "
                "WHERE guild_id = ? GROUP BY user_id",
                (guild_id,),
            )
            guild_totals = {
                user_id: total or 0 for user_id, total in cursor.fetchall()
            }

            # Migration se pehle wali sessions (guild_id NULL). Inka server
            # pata nahi hai, isliye ye current server me sirf current
            # members ke liye count hongi.
            cursor.execute(
                "SELECT user_id, SUM(duration) AS total FROM study_sessions "
                "WHERE guild_id IS NULL GROUP BY user_id"
            )
            legacy_totals = {
                user_id: total or 0 for user_id, total in cursor.fetchall()
            }

            conn.close()
            return guild_totals, legacy_totals

        guild_totals, legacy_totals = await asyncio.to_thread(
            _fetch_leaderboard, guild.id
        )

        member_cache = {}

        async def get_current_member(user_id: int):
            if user_id in member_cache:
                return member_cache[user_id]

            member = guild.get_member(user_id)

            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except (discord.NotFound, discord.HTTPException):
                    member = None

            member_cache[user_id] = member
            return member

        totals = {}

        for user_id, total in guild_totals.items():
            if total > 0:
                totals[user_id] = total

        for user_id, total in legacy_totals.items():
            if total <= 0:
                continue

            if await get_current_member(user_id) is None:
                continue

            totals[user_id] = totals.get(user_id, 0) + total

        # Sirf current members, aur sirf jinka total time zero se upar hai.
        rows = []

        for user_id, total in totals.items():
            member = await get_current_member(user_id)

            if member is not None:
                rows.append((member, total))

        rows.sort(key=lambda item: item[1], reverse=True)

        title = f"🏆 {guild.name} Study Leaderboard"

        if not rows:
            embed = discord.Embed(
                title=title,
                description=(
                    "This server has no valid 30+ minute "
                    "study sessions recorded yet."
                ),
                color=discord.Color.gold(),
            )
            await interaction.response.send_message(embed=embed)
            return

        # Embed description 4096 characters tak allowed hai. Saare
        # qualifying users dikhane hain, isliye list ko pages me todte hain.
        pages = []
        page_text = ""

        for idx, (member, total_seconds) in enumerate(rows, start=1):
            name = discord.utils.escape_markdown(member.display_name)
            line = f"**#{idx}** {name} — {format_time(total_seconds)}\n"

            if len(page_text) + len(line) > 3800:
                pages.append(page_text)
                page_text = ""

            page_text += line

        if page_text:
            pages.append(page_text)

        for page_index, text in enumerate(pages):
            embed = discord.Embed(
                title=title,
                description=text,
                color=discord.Color.gold(),
            )

            footer = (
                f"Total {len(rows)} studying members • "
                "Minimum 30 min per session"
            )

            if len(pages) > 1:
                footer = f"Page {page_index + 1}/{len(pages)} • {footer}"

            embed.set_footer(text=footer)

            if page_index == 0:
                await interaction.response.send_message(embed=embed)
            else:
                await interaction.followup.send(embed=embed)

    @study_milestones_group.command(
        name="list",
        description="View server study milestones and your progress.",
    )
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def milestones_list(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        guild = interaction.guild
        milestones = await asyncio.to_thread(
            db.list_study_milestones, guild.id
        )
        awards = await asyncio.to_thread(
            db.list_study_milestone_awards, guild.id, interaction.user.id
        )
        settings = await asyncio.to_thread(
            db.get_study_milestone_settings, guild.id
        )
        states = await asyncio.to_thread(
            db.list_study_milestone_role_states,
            guild.id,
            interaction.user.id,
        )
        cycles = await asyncio.to_thread(
            db.list_study_milestone_cycles, guild.id, interaction.user.id
        )
        basis_totals = await _load_basis_totals(
            guild.id, interaction.user.id, milestones
        )

        awarded_keys = {(a.hours, a.role_id) for a in awards}
        state_keys = {(s.hours, s.role_id) for s in states}
        cycle_by_basis = {cycle.basis: cycle for cycle in cycles}
        member_role_ids = {
            r.id for r in getattr(interaction.user, "roles", ())
        }

        def _role_text(role_id):
            role = guild.get_role(role_id)
            if role is not None:
                return role.mention
            return f"`Deleted role ({role_id})`"

        reached_keys = set()
        next_candidates = []
        if not milestones:
            description = (
                "No study milestones are configured for this server yet.\n"
                "Admins can add one with `/study milestones add`."
            )
        else:
            lines = []
            for index, milestone in enumerate(milestones):
                key = (milestone.hours, milestone.role_id)
                basis_total = basis_totals.get(milestone.basis, 0.0)
                eligible = basis_total >= milestone.hours * 3600
                role_present = milestone.role_id in member_role_ids
                periodic = (
                    milestone.basis in db.STUDY_MILESTONE_PERIODIC_BASES
                )
                if periodic:
                    reached = role_present
                else:
                    reached = key in awarded_keys or (
                        role_present and eligible
                    )
                if reached:
                    reached_keys.add(key)
                    icon = "✅"
                elif eligible:
                    icon = "⏳"
                else:
                    icon = "🔒"
                    remaining = milestone.hours * 3600 - basis_total
                    next_candidates.append((remaining, index, milestone))

                role_text = _role_text(milestone.role_id)
                line = (
                    f"{icon} **{milestone.hours}h** — {role_text} • "
                    f"{MILESTONE_SHORT_BASIS_LABELS[milestone.basis]}"
                )
                cycle = cycle_by_basis.get(milestone.basis)
                if periodic and cycle is not None and (
                    role_present or key in state_keys
                ):
                    line += f" • review <t:{int(cycle.next_change_at)}:R>"
                lines.append(line)
            description = "\n".join(lines)

        embed = discord.Embed(
            title=f"🏅 {guild.name} Study Milestones",
            description=description,
            color=discord.Color.gold(),
        )

        if milestones:
            ordered_bases = [
                basis
                for basis in db.STUDY_MILESTONE_BASES
                if any(m.basis == basis for m in milestones)
            ]
            progress_lines = [
                f"**{MILESTONE_BASIS_LABELS[basis]}:** "
                f"{format_time(basis_totals.get(basis, 0.0))}"
                for basis in ordered_bases
            ]
            if next_candidates:
                remaining, _, next_milestone = min(
                    next_candidates, key=lambda item: (item[0], item[1])
                )
                progress_lines.append(
                    f"**Next milestone:** {next_milestone.hours}h "
                    f"({_role_text(next_milestone.role_id)}) — "
                    f"{_format_remaining_time(remaining)} remaining "
                    f"({MILESTONE_SHORT_BASIS_LABELS[next_milestone.basis]})"
                )
            else:
                progress_lines.append(
                    "**Next milestone:** All milestones reached!"
                )
        else:
            progress_lines = ["No milestone bases configured yet."]

        embed.add_field(
            name="Your Progress",
            value="\n".join(progress_lines),
            inline=False,
        )
        stack_label = "On" if settings.stack_roles else "Off"
        if milestones and all(m.basis == "server" for m in milestones):
            basis_note = "Server study time matches /study leaderboard"
        else:
            basis_note = "Each milestone uses its selected study basis"
        embed.set_footer(
            text=f"Stack roles: {stack_label} • {basis_note}"
        )
        await interaction.response.send_message(embed=embed)

    @study_milestones_group.command(
        name="add",
        description="Add a role reward for a study hour milestone.",
    )
    @app_commands.describe(
        hours="Required study hours (1 to 10000) on the selected basis.",
        role="Role to award when a member reaches this milestone.",
        basis="Study stat basis used to evaluate this milestone.",
    )
    @app_commands.choices(basis=MILESTONE_BASIS_CHOICES)
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def milestones_add(
        self,
        interaction: discord.Interaction,
        hours: app_commands.Range[int, 1, 10000],
        role: discord.Role,
        basis: str,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if not _is_study_admin(interaction):
            await interaction.response.send_message(
                "❌ You need Manage Server or Administrator permission to "
                "manage study milestones.",
                ephemeral=True,
            )
            return

        role_error = _role_assign_error(interaction.guild, role)
        if role_error is not None:
            await interaction.response.send_message(
                f"❌ {role_error}", ephemeral=True
            )
            return

        actor_error = _actor_role_error(interaction, role)
        if actor_error is not None:
            await interaction.response.send_message(
                f"❌ {actor_error}", ephemeral=True
            )
            return

        try:
            outcome = await asyncio.to_thread(
                db.add_study_milestone,
                interaction.guild.id,
                int(hours),
                role.id,
                basis,
            )
        except ValueError as exc:
            await interaction.response.send_message(
                f"❌ {exc}", ephemeral=True
            )
            return

        if outcome == "exists":
            await interaction.response.send_message(
                f"ℹ️ {role.mention} is already configured for **{hours}h** "
                f"using **{MILESTONE_SHORT_BASIS_LABELS[basis]}**.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"✅ Added study milestone: **{hours}h** → {role.mention}.\n"
            f"Basis: **{MILESTONE_SHORT_BASIS_LABELS[basis]}**.\n"
            "All server members are being synced in the background; eligible "
            "members receive the role immediately.",
            ephemeral=True,
        )
        try:
            self.schedule_server_milestone_sync(
                interaction.guild, interaction.user
            )
        except Exception:
            logger.exception(
                f"Could not start study milestone sync for guild "
                f"{interaction.guild.id}"
            )

    @study_milestones_group.command(
        name="remove",
        description="Remove a study hour milestone reward.",
    )
    @app_commands.describe(
        hours="Milestone hour threshold to remove.",
        role="Optional specific role to remove at this threshold.",
    )
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def milestones_remove(
        self,
        interaction: discord.Interaction,
        hours: app_commands.Range[int, 1, 10000],
        role: Optional[discord.Role] = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if not _is_study_admin(interaction):
            await interaction.response.send_message(
                "❌ You need Manage Server or Administrator permission to "
                "manage study milestones.",
                ephemeral=True,
            )
            return

        if role is not None:
            actor_error = _actor_role_error(interaction, role)
            if actor_error is not None:
                await interaction.response.send_message(
                    f"❌ {actor_error}", ephemeral=True
                )
                return
        else:
            existing = await asyncio.to_thread(
                db.list_study_milestones, interaction.guild.id
            )
            for item in existing:
                if item.hours != int(hours):
                    continue
                target_role = interaction.guild.get_role(item.role_id)
                if target_role is None:
                    continue
                actor_error = _actor_role_error(interaction, target_role)
                if actor_error is not None:
                    await interaction.response.send_message(
                        f"❌ {actor_error}", ephemeral=True
                    )
                    return

        try:
            removed = await asyncio.to_thread(
                db.remove_study_milestone,
                interaction.guild.id,
                int(hours),
                role.id if role is not None else None,
            )
        except ValueError as exc:
            await interaction.response.send_message(
                f"❌ {exc}", ephemeral=True
            )
            return

        if removed == 0:
            target = (
                f"{role.mention} at **{hours}h**"
                if role is not None
                else f"**{hours}h**"
            )
            await interaction.response.send_message(
                f"ℹ️ No study milestone found for {target}.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"✅ Removed **{removed}** study milestone reward(s) at "
            f"**{hours}h**.\n"
            "Existing member roles and past award records were not modified. "
            "Periodic scheduling state for the removed milestone(s) was "
            "cleared.",
            ephemeral=True,
        )

    @study_milestones_group.command(
        name="config",
        description="Configure study milestone announcements and role stacking.",
    )
    @app_commands.describe(
        announce_channel="Channel for milestone announcements.",
        clear_announce_channel="Clear custom channel and use study notifications fallback.",
        announce_enabled="Enable or disable milestone announcement embeds.",
        stack_roles="Keep lower milestone roles (True) or only highest tier (False).",
    )
    @modules_runtime.require_module("study.stats")
    @app_commands.guild_only()
    async def milestones_config(
        self,
        interaction: discord.Interaction,
        announce_channel: Optional[discord.TextChannel] = None,
        clear_announce_channel: Optional[bool] = None,
        announce_enabled: Optional[bool] = None,
        stack_roles: Optional[bool] = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if not _is_study_admin(interaction):
            await interaction.response.send_message(
                "❌ You need Manage Server or Administrator permission to "
                "configure study milestones.",
                ephemeral=True,
            )
            return

        if announce_channel is not None and clear_announce_channel:
            await interaction.response.send_message(
                "❌ Choose either `announce_channel` or "
                "`clear_announce_channel`, not both.",
                ephemeral=True,
            )
            return

        if announce_channel is not None:
            if (
                getattr(getattr(announce_channel, "guild", None), "id", None)
                != interaction.guild.id
            ):
                await interaction.response.send_message(
                    "❌ The announcement channel must belong to this server.",
                    ephemeral=True,
                )
                return

            perm_error = _announce_channel_permission_error(
                interaction.guild, announce_channel
            )
            if perm_error is not None:
                await interaction.response.send_message(
                    f"❌ {perm_error}", ephemeral=True
                )
                return

        no_changes = (
            announce_channel is None
            and not clear_announce_channel
            and announce_enabled is None
            and stack_roles is None
        )

        if no_changes:
            settings = await asyncio.to_thread(
                db.get_study_milestone_settings, interaction.guild.id
            )
            count = await asyncio.to_thread(
                db.count_study_milestones, interaction.guild.id
            )
            await interaction.response.send_message(
                "Current study milestone configuration:\n"
                + _format_milestone_config_summary(
                    interaction.guild, settings, count
                ),
                ephemeral=True,
            )
            return

        kwargs = {}
        if clear_announce_channel:
            kwargs["announce_channel_id"] = None
        elif announce_channel is not None:
            kwargs["announce_channel_id"] = announce_channel.id

        if announce_enabled is not None:
            kwargs["announce_enabled"] = announce_enabled

        if stack_roles is not None:
            kwargs["stack_roles"] = stack_roles

        settings = await asyncio.to_thread(
            db.update_study_milestone_settings,
            interaction.guild.id,
            **kwargs,
        )
        count = await asyncio.to_thread(
            db.count_study_milestones, interaction.guild.id
        )
        await interaction.response.send_message(
            "✅ Study milestone configuration saved.\n"
            + _format_milestone_config_summary(
                interaction.guild, settings, count
            )
            + "\nAll server members are being synced in the background.",
            ephemeral=True,
        )
        try:
            self.schedule_server_milestone_sync(
                interaction.guild, interaction.user
            )
        except Exception:
            logger.exception(
                f"Could not start study milestone sync for guild "
                f"{interaction.guild.id}"
            )


async def setup(bot):
    await bot.add_cog(StudyCog(bot))

    if bot.tree.get_command("study") is None:
        bot.tree.add_command(study_group)
