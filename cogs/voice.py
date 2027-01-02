"""Voice cog: temp VCs, presence VCs, ignored VCs, camera accountability."""

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import (
    CAMERA_GRACE_SECONDS,
    CAMERA_MIN_SECONDS,
    PRESENCE_MIN_SECONDS,
    PRESENCE_START_MESSAGE,
    TEMP_VC_DELETE_GRACE,
    VC_FRIEND_DEFAULT_TEMPLATE,
    VC_FRIEND_MESSAGE_MAX_CHARS,
)
from db import (
    add_temp_channel,
    add_vc_friend,
    end_live_session,
    get_guild_config,
    get_live_session,
    get_vc_friend_message,
    get_watchers_for_friend,
    list_vc_friends,
    pause_live_session,
    remove_temp_channel,
    remove_vc_friend,
    resume_live_session,
    save_study_session,
    set_live_session_mode,
    set_vc_friend_message,
    start_live_session,
    vc_claim_notification,
    vc_clear_notification,
    vc_reconcile_guild_notifications,
)
from onboarding_threads import send_member_thread_message
import modules_runtime
from command_groups import (
    bind_group_commands,
    interaction_context,
    study_friend_group,
    study_group,
)
import state as app_state

logger = logging.getLogger("i_GENTIC")

TIME_LIMIT = CAMERA_GRACE_SECONDS  # 2 minutes


def render_vc_friend_message(template, watcher_id, friend_id, channel_id):
    """Fill a watcher template safely; always include the watcher mention."""
    text = (template or "").strip() or VC_FRIEND_DEFAULT_TEMPLATE

    replacements = (
        ("{user}", f"<@{watcher_id}>"),
        ("{user_that_added_friend}", f"<@{watcher_id}>"),
        ("{friend}", f"<@{friend_id}>"),
        ("{your_friend}", f"<@{friend_id}>"),
        ("{channel}", f"<#{channel_id}>"),
        ("{link_of_voice_channel}", f"<#{channel_id}>"),
    )

    # Plain replace() so stray braces in user text never raise KeyError.
    for placeholder, value in replacements:
        text = text.replace(placeholder, value)

    if f"<@{watcher_id}>" not in text:
        text = f"<@{watcher_id}> {text}"

    return text


def is_temp_hub(channel) -> bool:
    if channel is None:
        return False

    config = get_guild_config(channel.guild.id)
    return channel.id == config.temp_hub_id


def is_ignored_only_vc(channel) -> bool:
    """Sirf ignored list wale VC. Presence VCs isme nahi aate."""
    if channel is None:
        return False

    return channel.id in get_guild_config(channel.guild.id).ignored_voice_ids


def is_temp_channel(channel) -> bool:
    if channel is None:
        return False

    config = get_guild_config(channel.guild.id)

    if channel.id == config.temp_hub_id:
        return False

    if channel.id in config.ignored_voice_ids:
        return False

    # StudyWithUs permanent presence VC hai, temp nahi — chahe hub category
    # me hi ho.
    if channel.id in config.presence_voice_ids:
        return False

    category_id = app_state.temp_category_ids.get(channel.guild.id)
    return category_id is not None and channel.category_id == category_id


def is_presence_vc(channel) -> bool:
    if channel is None:
        return False

    config = get_guild_config(channel.guild.id)
    return is_temp_channel(channel) or channel.id in config.presence_voice_ids


def is_ignored_vc(channel) -> bool:
    if channel is None:
        return False

    config = get_guild_config(channel.guild.id)

    return (
        channel.id in config.ignored_voice_ids
        or channel.id == config.temp_hub_id
        or is_presence_vc(channel)
    )


class VoiceCog(commands.Cog):
    """Voice-state features for every configured guild."""

    def __init__(self, bot):
        self.bot = bot
        bind_group_commands(study_group, self)

    async def _record_study_session(
        self,
        member: discord.Member,
        elapsed: float,
    ):
        guild = getattr(member, "guild", None)
        guild_id = guild.id if guild is not None else None
        await save_study_session(member.id, elapsed, guild_id)

        if guild is not None:
            study_cog = self.bot.get_cog("StudyCog")
            if study_cog is not None:
                try:
                    await study_cog.evaluate_study_milestones(member)
                except Exception:
                    logger.exception(
                        f"Milestone check failed after session save for "
                        f"guild={guild.id} user={member.id}"
                    )

    # --- PER-GUILD FRIEND PINGS ---
    async def friend_add(self, ctx, user: discord.Member):
        if ctx.guild is None:
            await ctx.send(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        if user.bot:
            await ctx.send(
                "❌ Bots cannot be added as friends.", ephemeral=True
            )
            return

        if user.id == ctx.author.id:
            await ctx.send(
                "❌ You cannot add yourself as a friend.", ephemeral=True
            )
            return

        added = await add_vc_friend(ctx.guild.id, ctx.author.id, user.id)

        if added:
            await ctx.send(
                f"✅ Added {user.mention}. You will be pinged when they "
                "join a study VC.",
                ephemeral=True,
            )
        else:
            await ctx.send(
                f"ℹ️ {user.mention} is already in your friend list.",
                ephemeral=True,
            )

    async def remove_friend(self, ctx, user: discord.Member):
        if ctx.guild is None:
            await ctx.send(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        removed = await remove_vc_friend(
            ctx.guild.id, ctx.author.id, user.id
        )

        if removed:
            await ctx.send(
                f"✅ Removed {user.mention} from your friend list.",
                ephemeral=True,
            )
        else:
            await ctx.send(
                f"ℹ️ {user.mention} is not in your friend list.",
                ephemeral=True,
            )

    async def friend_list(self, ctx):
        if ctx.guild is None:
            await ctx.send(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        friends = await list_vc_friends(ctx.guild.id, ctx.author.id)

        if not friends:
            await ctx.send(
                "You have no friends in your ping list. "
                "Use `/friend_add` to add one.",
                ephemeral=True,
            )
            return

        template = await get_vc_friend_message(
            ctx.guild.id, ctx.author.id
        )
        lines = "\n".join(f"• <@{friend_id}>" for friend_id in friends)

        await ctx.send(
            "**Your VC friend pings**\n"
            f"{lines}\n\n"
            f"**Ping message:**\n{template}",
            ephemeral=True,
        )

    async def friend_ping_message(self, ctx, *, message: str):
        if ctx.guild is None:
            await ctx.send(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        text = (message or "").strip()

        if text.lower() in ("default", "reset"):
            await set_vc_friend_message(
                ctx.guild.id, ctx.author.id, None
            )
            await ctx.send(
                "✅ Ping message reset to default:\n"
                f"{VC_FRIEND_DEFAULT_TEMPLATE}",
                ephemeral=True,
            )
            return

        if not text:
            await ctx.send(
                "❌ Please provide a message, or use `default` to reset.",
                ephemeral=True,
            )
            return

        if len(text) > VC_FRIEND_MESSAGE_MAX_CHARS:
            await ctx.send(
                f"❌ The message must be "
                f"{VC_FRIEND_MESSAGE_MAX_CHARS} characters or fewer.",
                ephemeral=True,
            )
            return

        if "{user}" not in text and "{user_that_added_friend}" not in text:
            text = f"{{user}} {text}"

        await set_vc_friend_message(ctx.guild.id, ctx.author.id, text)

        await ctx.send(
            "✅ Ping message saved. Placeholders: `{user}`, `{friend}`, "
            "`{channel}` (or `{user_that_added_friend}`, "
            "`{your_friend}`, `{link_of_voice_channel}`).\n"
            f"Your template:\n{text}",
            ephemeral=True,
        )

    @study_friend_group.command(
        name="add",
        description="Get pinged when this friend joins a study VC.",
    )
    @app_commands.describe(user="The friend you want to be pinged about.")
    @modules_runtime.require_module("study.voice")
    @app_commands.guild_only()
    async def friend_add_command(self, interaction, user: discord.Member):
        await self.friend_add(interaction_context(interaction), user)

    @study_friend_group.command(
        name="remove",
        description="Stop getting pinged about this friend.",
    )
    @app_commands.describe(user="The friend to remove from your list.")
    @modules_runtime.require_module("study.voice")
    @app_commands.guild_only()
    async def friend_remove_command(self, interaction, user: discord.Member):
        await self.remove_friend(interaction_context(interaction), user)

    @study_friend_group.command(
        name="list",
        description="Show your VC friend list and ping message.",
    )
    @modules_runtime.require_module("study.voice")
    @app_commands.guild_only()
    async def friend_list_command(self, interaction):
        await self.friend_list(interaction_context(interaction))

    @study_friend_group.command(
        name="message",
        description="Customize the message used for your friend pings.",
    )
    @app_commands.describe(
        message=(
            "Your ping message. Use default or reset to restore the "
            "default. Placeholders: {user} {friend} {channel}."
        )
    )
    @modules_runtime.require_module("study.voice")
    @app_commands.guild_only()
    async def friend_message_command(self, interaction, message: str):
        await self.friend_ping_message(
            interaction_context(interaction), message=message
        )

    async def send_member_notice(self, member, content):
        """Thread 2 first, then the existing DM fallback."""
        try:
            if await send_member_thread_message(
                self.bot, member.guild.id, member.id, content
            ):
                return True
        except Exception:
            logger.exception(
                f"Onboarding notice failed for {member.id}; falling back "
                "to DM."
            )

        try:
            await member.send(content)
            return True
        except Exception as e:
            logger.debug(
                f"Could not send notice to {member.id}: {e}"
            )
            return False

    async def manage_voice_warning(
        self,
        member: discord.Member,
        voice_state: discord.VoiceState,
    ):
        key = (member.guild.id, member.id)

        # Disconnect ends this voice session.
        if voice_state.channel is None:
            app_state.voice_warning_sent.discard(key)
            timer_state = app_state.kick_timers.pop(key, None)

            # The bot's own successful disconnect generates this event too.
            # Let its task finish sending the success confirmation.
            if (
                timer_state is not None
                and not timer_state["disconnect_started"]
            ):
                timer_state["task"].cancel()

            return

        # Non-Kickable-chat: cancel any pending kick and ignore the member.
        if is_ignored_vc(voice_state.channel):
            app_state.voice_warning_sent.discard(key)
            timer_state = app_state.kick_timers.pop(key, None)

            if timer_state is not None:
                timer_state["task"].cancel()

            return

        # Camera/share enabled: cancel the timer.
        # Keep the warning flag to avoid repeated warnings in this session.
        if voice_state.self_video or voice_state.self_stream:
            timer_state = app_state.kick_timers.pop(key, None)

            if timer_state is not None:
                timer_state["task"].cancel()

            return

        # Already being handled by an existing timer.
        if key in app_state.kick_timers:
            return

        # Reserve the warning before any await.
        send_warning = key not in app_state.voice_warning_sent
        app_state.voice_warning_sent.add(key)

        timer_state = {
            "task": None,
            "disconnect_started": False,
        }

        async def kick_task():
            try:
                await asyncio.sleep(TIME_LIMIT)

                # Ignore an old timer if another session has replaced it.
                if app_state.kick_timers.get(key) is not timer_state:
                    return

                current_voice = member.voice

                # Check the member's current state immediately before kicking.
                if (
                    current_voice is None
                    or current_voice.channel is None
                    or is_ignored_vc(current_voice.channel)
                    or current_voice.self_video
                    or current_voice.self_stream
                ):
                    return

                # The resulting disconnect event must not cancel this task's
                # success confirmation.
                timer_state["disconnect_started"] = True

                # FIRST: perform the actual disconnect.
                # An exception here skips the confirmation below.
                await member.move_to(
                    None,
                    reason=(
                        "Did not enable camera or screenshare "
                        "within 2 minutes."
                    ),
                )

                # SECOND: confirm only after the disconnect request succeeds.
                try:
                    await self.send_member_notice(
                        member,
                        "❌ **Kicked:** You have been kicked from "
                        "the Voice Channel because neither your "
                        "Screen Share nor your Camera was turned on.",
                    )
                except Exception as e:
                    logger.debug(
                        f"Could not send kick notification "
                        f"to {member.id}: {e}"
                    )

            except asyncio.CancelledError:
                pass

            except discord.Forbidden:
                logger.warning(
                    f"Could not disconnect {member.id}: missing permissions."
                )

            except discord.HTTPException as e:
                logger.warning(
                    f"Discord disconnect request failed for {member.id}: {e}"
                )

            except Exception as e:
                logger.error(
                    f"Error executing kick task for {member.id}: {e}"
                )

            finally:
                # An old task must never remove a newer session's timer.
                if app_state.kick_timers.get(key) is timer_state:
                    app_state.kick_timers.pop(key, None)

        # Register the timer before awaiting the warning DM.
        timer_state["task"] = asyncio.create_task(kick_task())
        app_state.kick_timers[key] = timer_state

        if send_warning:
            try:
                await self.send_member_notice(
                    member,
                    "⚠️ **Warning:** You must turn on either your Screen Share "
                    "or Camera to stay in the Voice Channel. If not, you will "
                    "be kicked in 2 minutes.",
                )
            except Exception as e:
                logger.debug(
                    f"Could not send warning to {member.id}: {e}"
                )

    # --- FIRST-MEMBER VC NOTIFICATION ---
    async def notify_study_start(
        self,
        member: discord.Member,
        voice_channel: discord.VoiceChannel,
    ):
        guild = member.guild

        # Claim before sending so a reconnect or a duplicate event cannot
        # produce a second ping for the same occupancy.
        if not vc_claim_notification(guild.id, voice_channel.id, member.id):
            logger.debug(
                f"Study notification for VC {voice_channel.id} in guild "
                f"{guild.id} is already recorded; skipping duplicate ping."
            )
            return

        watchers = await get_watchers_for_friend(guild.id, member.id)
        same_vc_ids = {occupant.id for occupant in voice_channel.members}
        targets = [
            (watcher_id, template)
            for watcher_id, template in watchers
            if watcher_id != member.id and watcher_id not in same_vc_ids
        ]

        if not targets:
            logger.debug(
                f"No friend watchers for member {member.id} in guild "
                f"{guild.id}; no ping sent (VC {voice_channel.id})."
            )
            return

        sent_count = 0

        for watcher_id, template in targets:
            text = render_vc_friend_message(
                template, watcher_id, member.id, voice_channel.id
            )

            delivered = False

            try:
                # Friend pings always go to the watcher's existing join-time
                # chat thread. Missing threads are skipped, never recreated.
                delivered = await send_member_thread_message(
                    self.bot,
                    guild.id,
                    watcher_id,
                    text,
                    thread="chat",
                )
            except Exception:
                logger.exception(
                    f"Onboarding friend ping failed for watcher "
                    f"{watcher_id}."
                )

            if delivered:
                sent_count += 1
            else:
                logger.debug(
                    f"No existing chat thread for watcher {watcher_id} in "
                    f"guild {guild.id}; friend ping skipped "
                    f"(VC {voice_channel.id})."
                )

        if sent_count:
            logger.info(
                f"Friend pings sent: guild={guild.id} "
                f"vc={voice_channel.id} member={member.id} "
                f"count={sent_count}"
            )


    def sync_vc_notification_state(self, member, before, after) -> bool:
        """Mirror occupancy and persisted state; True on an eligible 0->1 join.

        Counts come from cached channel members (excluding the event member),
        so a stale set entry cannot suppress a fresh first join.
        """
        if before.channel == after.channel:
            return False

        left = (
            before.channel
            if isinstance(before.channel, discord.VoiceChannel)
            else None
        )
        joined = (
            after.channel
            if isinstance(after.channel, discord.VoiceChannel)
            else None
        )

        if left is not None:
            remaining = {
                occupant.id
                for occupant in left.members
                if not occupant.bot and occupant.id != member.id
            }
            tracked = app_state.study_vc_members.get(left.id)

            if tracked is not None:
                tracked.discard(member.id)

            if not remaining:
                app_state.study_vc_members.pop(left.id, None)
                vc_clear_notification(member.guild.id, left.id)

        if joined is None:
            return False

        others = {
            occupant.id
            for occupant in joined.members
            if not occupant.bot and occupant.id != member.id
        }
        first = not others

        occupants = app_state.study_vc_members.get(joined.id)

        if occupants is None:
            occupants = set(others)

        occupants.add(member.id)
        app_state.study_vc_members[joined.id] = occupants

        if not first:
            return False

        return not (
            is_temp_channel(joined)
            or is_ignored_only_vc(joined)
            or is_temp_hub(joined)
        )


    async def reconcile_notifications(self):
        """Seed/clear persisted state from live occupancy after a restart."""
        for guild in self.bot.guilds:
            occupied = set()

            for channel in guild.voice_channels:
                if (
                    is_temp_channel(channel)
                    or is_ignored_only_vc(channel)
                    or is_temp_hub(channel)
                ):
                    continue

                if any(not occupant.bot for occupant in channel.members):
                    occupied.add(channel.id)

            vc_reconcile_guild_notifications(guild.id, occupied)


    # --- TEMPORARY STUDY VC HELPERS ---
    async def delete_temp_channel_if_empty(self, channel: discord.VoiceChannel):
        if channel is None or channel.id not in app_state.temp_channel_ids:
            return

        # Permanent presence VCs (StudyWithUs), ignored VCs aur hub kabhi
        # delete nahi hote.
        config = get_guild_config(channel.guild.id)

        if (
            channel.id in config.presence_voice_ids
            or channel.id in config.ignored_voice_ids
            or channel.id == config.temp_hub_id
        ):
            return

        # Grace period: the member may be reconnecting or moving to another VC.
        await asyncio.sleep(TEMP_VC_DELETE_GRACE)

        current = channel.guild.get_channel(channel.id)

        if current is None:
            app_state.temp_channel_ids.discard(channel.id)
            app_state.study_vc_members.pop(channel.id, None)
            await remove_temp_channel(channel.id)
            return

        if any(not occupant.bot for occupant in current.members):
            return

        app_state.temp_channel_ids.discard(channel.id)
        app_state.study_vc_members.pop(channel.id, None)
        await remove_temp_channel(channel.id)

        try:
            await current.delete(reason="Temporary study VC is empty")

        except discord.NotFound:
            pass

        except discord.HTTPException as e:
            logger.warning(
                f"Could not delete empty temp VC {channel.id}: {e}"
            )


    async def reconcile_temp_channels(self):
        for channel_id in list(app_state.temp_channel_ids):
            channel = self.bot.get_channel(channel_id)

            if channel is None:
                app_state.temp_channel_ids.discard(channel_id)
                app_state.study_vc_members.pop(channel_id, None)
                await remove_temp_channel(channel_id)
                continue

            humans = [m for m in channel.members if not m.bot]

            if not humans:
                app_state.temp_channel_ids.discard(channel_id)
                app_state.study_vc_members.pop(channel_id, None)
                await remove_temp_channel(channel_id)

                try:
                    await channel.delete(reason="Temporary study VC is empty")
                except discord.HTTPException as e:
                    logger.warning(
                        f"Could not delete empty temp VC {channel_id}: {e}"
                    )

                continue

            for occupant in humans:
                session = await get_live_session(occupant.id)

                if session is None:
                    await start_live_session(
                        occupant.id,
                        mode="presence",
                        channel_id=channel.id,
                    )
                else:
                    await set_live_session_mode(
                        occupant.id, "presence", channel.id
                    )
                    await resume_live_session(occupant.id)


    async def reconcile_presence_channels(self):
        # StudyWithUs jaise permanent presence VCs ke occupants ke session
        # bot restart ke baad bhi continue rahen.
        for guild in self.bot.guilds:
            config = get_guild_config(guild.id)

            for channel_id in config.presence_voice_ids:
                channel = self.bot.get_channel(channel_id)

                if not isinstance(channel, discord.VoiceChannel):
                    continue

                for occupant in channel.members:
                    if occupant.bot:
                        continue

                    session = await get_live_session(occupant.id)

                    if session is None:
                        await start_live_session(
                            occupant.id,
                            mode="presence",
                            channel_id=channel.id,
                        )
                    else:
                        await set_live_session_mode(
                            occupant.id, "presence", channel.id
                        )
                        await resume_live_session(occupant.id)


    async def handle_presence_enter(
        self,
        member: discord.Member,
        channel: discord.VoiceChannel,
    ):
        user_id = member.id

        try:
            session = await get_live_session(user_id)

            if session is None:
                await start_live_session(
                    user_id,
                    mode="presence",
                    channel_id=channel.id,
                )

                try:
                    await self.send_member_notice(
                        member, PRESENCE_START_MESSAGE
                    )
                except Exception as e:
                    logger.debug(
                        f"Could not send presence start notice to "
                        f"{member.id}: {e}"
                    )

            else:
                # Pehle se chal raha timer reset nahi hoga; bas mode badlega.
                # Agar session paused tha (camera off), to presence me resume.
                await set_live_session_mode(user_id, "presence", channel.id)
                await resume_live_session(user_id)

        except Exception as e:
            logger.debug(
                f"Error starting presence session for {member.id}: {e}"
            )


    async def handle_presence_exit(
        self,
        member: discord.Member,
        after: discord.VoiceState,
        left_channel=None,
    ):
        user_id = member.id

        label = "Temporary VC"

        if left_channel is not None:
            label = get_guild_config(member.guild.id).presence_voice_ids.get(
                left_channel.id, "Temporary VC"
            )

        try:
            elapsed, mode = await end_live_session(user_id)
        except Exception as e:
            logger.debug(
                f"Error ending presence session for {member.id}: {e}"
            )
            return

        if elapsed > 0:
            if elapsed >= PRESENCE_MIN_SECONDS:
                await self._record_study_session(member, elapsed)

                try:
                    await self.send_member_notice(
                        member,
                        f"✅ **Session Saved!** Your study time in {label} "
                        f"({elapsed / 60:.1f} minutes) has been counted.",
                    )
                except Exception as e:
                    logger.warning(
                        f"Could not send session saved notice to "
                        f"{member.id}: {e}"
                    )

            else:
                try:
                    await self.send_member_notice(
                        member,
                        f"❌ **Session Discarded!** Your session in {label} "
                        f"was only {int(elapsed // 60)} minutes. "
                        "(Minimum 30 required).",
                    )
                except Exception as e:
                    logger.warning(
                        f"Could not send session discarded notice to "
                        f"{member.id}: {e}"
                    )

        # Normal VC me camera on ke saath move hua ho to cam session start karo.
        destination = after.channel

        if (
            destination is not None
            and not is_presence_vc(destination)
            and not is_temp_hub(destination)
            and (after.self_video or after.self_stream)
        ):
            try:
                await start_live_session(
                    user_id,
                    mode="cam",
                    channel_id=destination.id,
                )
            except Exception as e:
                logger.debug(
                    f"Error starting cam session for {member.id}: {e}"
                )


    async def finalize_camera_session(
        self,
        member: discord.Member,
        context: str = "VC Left",
    ):
        try:
            elapsed, mode = await end_live_session(member.id)
        except Exception as e:
            logger.debug(
                f"Error ending study session for {member.id}: {e}"
            )
            return

        if elapsed <= 0:
            return

        if elapsed >= CAMERA_MIN_SECONDS:
            await self._record_study_session(member, elapsed)

            try:
                await self.send_member_notice(
                    member,
                    f"✅ **Session Saved ({context})!** You studied "
                    f"for {elapsed / 60:.1f} minutes.",
                )
            except Exception as e:
                logger.debug(
                    f"Could not send session saved notice to "
                    f"{member.id}: {e}"
                )

        else:
            try:
                await self.send_member_notice(
                    member,
                    f"❌ **Session Discarded ({context})!** Your session "
                    f"was only {int(elapsed // 60)} minutes long.",
                )
            except Exception as e:
                logger.debug(
                    f"Could not send session discarded notice to "
                    f"{member.id}: {e}"
                )


    def cancel_ignored_channel_grace(self, member: discord.Member):
        state = app_state.ignored_channel_timers.pop(
            (member.guild.id, member.id), None
        )

        if state is not None:
            state["task"].cancel()


    def start_ignored_channel_grace(self, member: discord.Member):
        key = (member.guild.id, member.id)

        old_state = app_state.ignored_channel_timers.pop(key, None)

        if old_state is not None:
            old_state["task"].cancel()

        state = {"task": None}

        async def grace_task():
            try:
                await asyncio.sleep(CAMERA_GRACE_SECONDS)

                if app_state.ignored_channel_timers.get(key) is not state:
                    return

                app_state.ignored_channel_timers.pop(key, None)

                current_voice = member.voice

                # Sirf tab finalize karo jab user ab bhi ignored channel me ho.
                if (
                    current_voice is None
                    or current_voice.channel is None
                    or not is_ignored_only_vc(current_voice.channel)
                ):
                    return

                await self.finalize_camera_session(member, "Ignored VC")

            except asyncio.CancelledError:
                pass

            except Exception as e:
                logger.debug(
                    f"Error finalizing ignored-channel session "
                    f"for {member.id}: {e}"
                )

            finally:
                if app_state.ignored_channel_timers.get(key) is state:
                    app_state.ignored_channel_timers.pop(key, None)

        state["task"] = asyncio.create_task(grace_task())
        app_state.ignored_channel_timers[key] = state


    async def reconcile_ignored_channels(self):
        # Restart ke baad ignored channel ke occupants ke bache hue sessions
        # turant finalize karo (2-min window nikal chuki hoti hai).
        for guild in self.bot.guilds:
            config = get_guild_config(guild.id)

            for channel_id in config.ignored_voice_ids:
                channel = self.bot.get_channel(channel_id)

                if not isinstance(channel, discord.VoiceChannel):
                    continue

                for occupant in channel.members:
                    if occupant.bot:
                        continue

                    session = await get_live_session(occupant.id)

                    if session is None:
                        continue

                    await self.finalize_camera_session(occupant, "Ignored VC")

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return

        member_guild = getattr(member, "guild", None)

        if member_guild is not None and not modules_runtime.is_module_enabled(
            member_guild.id, "study.voice"
        ):
            return

        # Track occupancy and persisted ping state before any early return or
        # await, otherwise moves to the hub/ignored VCs leave stale entries.
        first_study_member = self.sync_vc_notification_state(
            member, before, after
        )

        # Poori tarah ignored VC: na kick, na session, na ping, na delete.
        # Normal VC se aaya ho to timer pause + 2-min jump grace.
        if is_ignored_only_vc(after.channel):
            await self.manage_voice_warning(member, after)

            if before.channel != after.channel:
                if before.channel is not None and is_presence_vc(before.channel):
                    await self.handle_presence_exit(member, after, before.channel)
                    await self.delete_temp_channel_if_empty(before.channel)

                else:
                    # Normal VC / hub / outside se ignored channel: timer pause,
                    # phir 2-min jump grace. Session na ho to grace ki zaroorat nahi.
                    await pause_live_session(member.id)

                    if await get_live_session(member.id) is not None:
                        self.start_ignored_channel_grace(member)

            return

        # Ignored channel se bahar nikle to pending grace cancel karo.
        if is_ignored_only_vc(before.channel):
            self.cancel_ignored_channel_grace(member)

        # Hub sirf entry point hai: na kick, na timer.
        # Temp VC dusra bot banata hai, hum sirf usme time track karte hain.
        if is_temp_hub(after.channel):
            # Hub pe aa kar pending kick timer cancel karo.
            await self.manage_voice_warning(member, after)

            if before.channel is not None and is_presence_vc(before.channel):
                await self.handle_presence_exit(member, after, before.channel)
                await self.delete_temp_channel_if_empty(before.channel)

            elif before.channel is not None:
                # Normal VC se hub: cam-based timer pause, taaki hub ka time
                # study time me na jude.
                await pause_live_session(member.id)

            return

        user_id = member.id
        was_active = before.self_video or before.self_stream
        is_active = after.self_video or after.self_stream

        if was_active != is_active:
            logger.debug(
                f"Voice Update -> {member.display_name}: "
                f"Stream/Cam was {was_active}, now {is_active}"
            )

        # One warning per continuous VC session, with one active kick timer.
        await self.manage_voice_warning(member, after)

        in_presence_before = is_presence_vc(before.channel)
        in_presence_after = is_presence_vc(after.channel)

        # Presence VCs me kick nahi hota; sirf join se leave tak time count hota hai.
        if in_presence_after and not in_presence_before:
            await self.handle_presence_enter(member, after.channel)

        elif in_presence_before and not in_presence_after:
            await self.handle_presence_exit(member, after, before.channel)
            await self.delete_temp_channel_if_empty(before.channel)

        elif in_presence_before and in_presence_after:
            # Ek presence VC se dusre me move: timer continuous rahega.
            await set_live_session_mode(user_id, "presence", after.channel.id)

        else:
            # Camera-based session tracking (normal VCs).

            # VC leave: session finalize karo, tabhi 30-min check lagega.
            if before.channel is not None and after.channel is None:
                try:
                    elapsed, mode = await end_live_session(user_id)

                    if elapsed > 0:
                        if elapsed >= CAMERA_MIN_SECONDS:
                            await self._record_study_session(member, elapsed)
                            await self.send_member_notice(
                                member,
                                f"✅ **Session Saved (VC Left)!** You studied "
                                f"for {elapsed / 60:.1f} minutes.",
                            )
                        else:
                            await self.send_member_notice(
                                member,
                                f"❌ **Session Discarded (VC Left)!** Your session "
                                f"was only {int(elapsed // 60)} minutes long.",
                            )

                    elif (
                        not is_temp_hub(before.channel)
                        and not is_ignored_only_vc(before.channel)
                    ):
                        # Koi session hi nahi thi (camera/SS kabhi on nahi hua).
                        # User ko phir bhi batao ki kuch save nahi hua.
                        await self.send_member_notice(
                            member,
                            "❌ **Session Discarded!** There was no active "
                            "study session in this VC (camera/screen share was "
                            "never on), so no time was saved.",
                        )

                except Exception as e:
                    logger.warning(
                        f"Could not finalize/send leave DM for {member.id}: {e}"
                    )

            elif is_active and (
                not was_active or before.channel != after.channel
            ):
                try:
                    # Buffer ke andar cam/ss on hua, ya naye normal VC me cam/ss
                    # on ke saath aaye: paused session wahin se resume hoga,
                    # warna nayi session shuru hogi.
                    if await resume_live_session(user_id):
                        await set_live_session_mode(
                            user_id,
                            "cam",
                            after.channel.id if after.channel else None,
                        )
                    else:
                        await start_live_session(
                            user_id,
                            mode="cam",
                            channel_id=after.channel.id if after.channel else None,
                        )
                        await self.send_member_notice(
                            member,
                            "⏱️ **Study Timer Started!** Keep your stream/camera on "
                            "for at least 30 mins to save data.",
                        )
                except Exception as e:
                    logger.debug(
                        f"Error starting study timer for {member.id}: {e}"
                    )

            elif was_active and not is_active:
                try:
                    # Dono off: timer pause. Buffer ka time count nahi hoga.
                    # 2 min ke andar on nahi kiya to kick + session final.
                    await pause_live_session(user_id)
                except Exception as e:
                    logger.debug(
                        f"Error pausing study session for {member.id}: {e}"
                    )

        # Notify when a VC goes from zero non-bot members to its first member.
        # Presence and normal VCs ping; temp/hub/ignored VCs are filtered out
        # by sync_vc_notification_state.
        if first_study_member and isinstance(
            after.channel, discord.VoiceChannel
        ):
            await self.notify_study_start(member, after.channel)


    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        # Temp category me naya VC bane (dusre bot ke through) to usko track karo,
        # taaki khali hone pe hum usko delete kar sakein.
        if not isinstance(channel, discord.VoiceChannel):
            return

        if not modules_runtime.is_module_enabled(
            channel.guild.id, "study.voice"
        ):
            return

        # StudyWithUs permanent hai; usko kabhi track/delete nahi karte.
        if channel.id in get_guild_config(channel.guild.id).presence_voice_ids:
            return

        if not is_temp_channel(channel):
            return

        app_state.temp_channel_ids.add(channel.id)
        await add_temp_channel(channel.id, 0)


    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        guild = getattr(channel, "guild", None)

        app_state.study_vc_members.pop(channel.id, None)

        if guild is not None:
            vc_clear_notification(guild.id, channel.id)

        if channel.id in app_state.temp_channel_ids:
            app_state.temp_channel_ids.discard(channel.id)
            await remove_temp_channel(channel.id)


async def _disable_study_voice(guild_id):
    """Cancel this guild's pending voice timers only; never kick anyone."""
    for key in [key for key in app_state.kick_timers if key[0] == guild_id]:
        timer_state = app_state.kick_timers.pop(key, None)
        app_state.voice_warning_sent.discard(key)

        if timer_state is not None and timer_state.get("task") is not None:
            timer_state["task"].cancel()

    for key in [
        key for key in app_state.ignored_channel_timers if key[0] == guild_id
    ]:
        entry = app_state.ignored_channel_timers.pop(key, None)

        if entry is not None and entry.get("task") is not None:
            entry["task"].cancel()


async def setup(bot):
    modules_runtime.register_disable_hook("study.voice", _disable_study_voice)
    await bot.add_cog(VoiceCog(bot))
