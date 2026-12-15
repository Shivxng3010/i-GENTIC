"""Persistent user reminders: /remind commands and the due-time loop."""

import asyncio
import datetime
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands, tasks

import modules_runtime
from config import IST
from db import (
    cancel_task_reminder,
    create_task_reminder,
    fetch_due_task_reminders,
    list_pending_task_reminders,
    mark_task_reminder_failed,
    mark_task_reminder_sent,
)
from onboarding_threads import send_member_thread_message

logger = logging.getLogger("i_GENTIC")

REMINDER_INTERVAL_SECONDS = 15
MAX_DURATION_MINUTES = 60 * 24 * 365
MAX_TASK_CHARS = 500
LIST_PAGE_SIZE = 20

_MINUTES_RE = re.compile(r"^(\d+)$")
_MINUTES_SUFFIX_RE = re.compile(r"^(\d+)\s*m$")
_HOURS_RE = re.compile(r"^(\d+)\s*h(?:\s*(\d+)\s*m)?$")
_DAYS_RE = re.compile(
    r"^(\d+)\s*d(?:\s*(\d+)\s*h)?(?:\s*(\d+)\s*m)?$"
)
_HHMM_RE = re.compile(r"^(\d{1,3}):([0-5]\d)$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DMY_DATE_RE = re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_duration(value):
    """Parse '45', '25m', '2h', '1h 30m', '1d 4h', or '1:30' into minutes."""
    text = (value or "").strip().lower()

    if not text:
        return None

    minutes = None
    match = _HHMM_RE.match(text)

    if match is not None:
        minutes = int(match.group(1)) * 60 + int(match.group(2))
    else:
        match = _DAYS_RE.match(text)

        if match is not None:
            minutes = (
                int(match.group(1)) * 24 * 60
                + int(match.group(2) or 0) * 60
                + int(match.group(3) or 0)
            )
        else:
            match = _HOURS_RE.match(text)

            if match is not None:
                minutes = int(match.group(1)) * 60 + int(
                    match.group(2) or 0
                )
            else:
                match = _MINUTES_SUFFIX_RE.match(text) or _MINUTES_RE.match(
                    text
                )

                if match is not None:
                    minutes = int(match.group(1))

    if minutes is None or minutes <= 0 or minutes > MAX_DURATION_MINUTES:
        return None

    return minutes


def parse_reminder_date(value, now=None):
    """Parse 'YYYY-MM-DD', 'DD-MM-YYYY', 'today' or 'tomorrow' into a date."""
    text = (value or "").strip().lower()
    now = now or datetime.datetime.now(IST)

    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)

    if text == "today":
        return now.date()

    if text == "tomorrow":
        return now.date() + datetime.timedelta(days=1)

    if _ISO_DATE_RE.match(text) is not None:
        try:
            return datetime.date.fromisoformat(text)
        except ValueError:
            return None

    match = _DMY_DATE_RE.match(text)

    if match is None:
        return None

    try:
        return datetime.date(
            int(match.group(3)), int(match.group(2)), int(match.group(1))
        )
    except ValueError:
        return None


def parse_reminder_time(value):
    """Parse a 24-hour 'H:MM' / 'HH:MM' time."""
    match = _TIME_RE.match((value or "").strip())

    if match is None:
        return None

    return datetime.time(int(match.group(1)), int(match.group(2)))


def parse_due_datetime(date_value, time_value, now=None):
    """Combine a date and time in IST; reject past or >1 year ahead."""
    now = now or datetime.datetime.now(IST)

    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)

    date_part = parse_reminder_date(date_value, now)
    time_part = parse_reminder_time(time_value)

    if date_part is None or time_part is None:
        return None

    due_at = datetime.datetime.combine(date_part, time_part, tzinfo=IST)

    if due_at <= now:
        return None

    if due_at > now + datetime.timedelta(minutes=MAX_DURATION_MINUTES):
        return None

    return due_at


def format_timestamp(iso_value):
    try:
        parsed = datetime.datetime.fromisoformat(iso_value)
        return f"<t:{int(parsed.timestamp())}:R>"
    except (TypeError, ValueError):
        return iso_value


class ReminderCog(commands.Cog):
    """Personal study timers persisted across restarts."""

    remind = app_commands.Group(
        name="remind",
        description="Set and manage personal study reminders.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    async def cog_unload(self):
        self.process_reminders.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        # on_ready (not cog_load) so offline imports never start the loop on a
        # throwaway event loop.
        if not self.process_reminders.is_running():
            self.process_reminders.start()

    async def _require_guild(self, interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return False

        return True

    async def _validated_task(self, interaction, task):
        task = (task or "").strip()

        if not task:
            await interaction.response.send_message(
                "❌ Reminder text cannot be empty.", ephemeral=True
            )
            return None

        if len(task) > MAX_TASK_CHARS:
            await interaction.response.send_message(
                f"❌ Keep the reminder text to {MAX_TASK_CHARS} characters "
                "or fewer.",
                ephemeral=True,
            )
            return None

        return task

    async def _store_and_confirm(self, interaction, due_at, task):
        reminder_id = await asyncio.to_thread(
            create_task_reminder,
            interaction.guild.id,
            interaction.channel_id,
            interaction.user.id,
            task,
            due_at.isoformat(),
        )
        timestamp = int(due_at.timestamp())

        await interaction.response.send_message(
            f"⏰ Reminder #{reminder_id} set for "
            f"<t:{timestamp}:F> (<t:{timestamp}:R>): "
            f"**{discord.utils.escape_mentions(task)}**",
            ephemeral=True,
        )

    @remind.command(
        name="add",
        description="Set a reminder after a duration.",
    )
    @app_commands.describe(
        duration="e.g. 45, 25m, 2h, 1d 4h, 1h 30m, or 1:30.",
        task="What should the reminder say?",
    )
    @modules_runtime.require_module("shared.reminders")
    async def remind_add(
        self,
        interaction: discord.Interaction,
        duration: str,
        task: str,
    ):
        if not await self._require_guild(interaction):
            return

        minutes = parse_duration(duration)

        if minutes is None:
            await interaction.response.send_message(
                "❌ Invalid duration. Use `45`, `25m`, `2h`, `1d`, "
                "`1d 4h 30m`, or `1:30` "
                f"(max {MAX_DURATION_MINUTES // (60 * 24)} days).",
                ephemeral=True,
            )
            return

        task = await self._validated_task(interaction, task)

        if task is None:
            return

        due_at = datetime.datetime.now(IST) + datetime.timedelta(
            minutes=minutes
        )
        await self._store_and_confirm(interaction, due_at, task)

    @remind.command(
        name="at",
        description="Set a reminder for a specific date and 24-hour time (IST).",
    )
    @app_commands.describe(
        date="YYYY-MM-DD or DD-MM-YYYY (e.g. 30-10-2027), today, tomorrow.",
        time="24-hour format HH:MM in IST (00:00-23:59). Example: 00:00.",
        task="What should the reminder say?",
    )
    @modules_runtime.require_module("shared.reminders")
    async def remind_at(
        self,
        interaction: discord.Interaction,
        date: str,
        time: str,
        task: str,
    ):
        if not await self._require_guild(interaction):
            return

        due_at = parse_due_datetime(date, time)

        if due_at is None:
            await interaction.response.send_message(
                "❌ Invalid date/time. Use date `YYYY-MM-DD` or `DD-MM-YYYY` "
                "(e.g. `30-10-2027`), `today`, or `tomorrow`, and time `HH:MM` "
                "24-hour IST (e.g. `00:00`). Past times and "
                f"more than {MAX_DURATION_MINUTES // (60 * 24)} days ahead "
                "are rejected.",
                ephemeral=True,
            )
            return

        task = await self._validated_task(interaction, task)

        if task is None:
            return

        await self._store_and_confirm(interaction, due_at, task)

    @remind.command(
        name="list",
        description="List your pending reminders.",
    )
    @modules_runtime.require_module("shared.reminders")
    async def remind_list(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        rows = await asyncio.to_thread(
            list_pending_task_reminders,
            interaction.guild.id,
            interaction.user.id,
        )

        if not rows:
            await interaction.response.send_message(
                "📭 You have no pending reminders.", ephemeral=True
            )
            return

        lines = []

        for reminder_id, task_text, _created_at, due_at in rows[
            :LIST_PAGE_SIZE
        ]:
            snippet = " ".join(task_text.split())

            if len(snippet) > 60:
                snippet = snippet[:57] + "…"

            lines.append(
                f"`#{reminder_id}` {format_timestamp(due_at)} — {snippet}"
            )

        if len(rows) > LIST_PAGE_SIZE:
            lines.append(f"…and {len(rows) - LIST_PAGE_SIZE} more.")

        await interaction.response.send_message(
            "\n".join(lines), ephemeral=True
        )

    @remind.command(
        name="cancel",
        description="Cancel one of your pending reminders.",
    )
    @app_commands.describe(reminder_id="Id shown by /remind list.")
    @modules_runtime.require_module("shared.reminders")
    async def remind_cancel(
        self,
        interaction: discord.Interaction,
        reminder_id: int,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return

        cancelled = await asyncio.to_thread(
            cancel_task_reminder,
            reminder_id,
            interaction.guild.id,
            interaction.user.id,
        )

        if cancelled:
            message = f"✅ Reminder #{reminder_id} cancelled."
        else:
            message = (
                f"❌ Pending reminder #{reminder_id} not found "
                "(already sent, cancelled, or not yours)."
            )

        await interaction.response.send_message(message, ephemeral=True)

    @tasks.loop(seconds=REMINDER_INTERVAL_SECONDS)
    async def process_reminders(self):
        await self.process_due_reminders_once()

    async def process_due_reminders_once(self):
        """Deliver every due pending reminder, including post-restart backlog."""
        now_iso = datetime.datetime.now(IST).isoformat()

        try:
            due = await asyncio.to_thread(
                fetch_due_task_reminders, now_iso
            )
        except Exception as e:
            # A locked/unavailable DB must not kill the loop; retry next tick.
            logger.warning(f"Could not fetch due reminders: {e}")
            return

        for (
            reminder_id,
            guild_id,
            channel_id,
            user_id,
            task_text,
            _due_at,
        ) in due:
            if guild_id is not None and not modules_runtime.is_module_enabled(
                guild_id, "shared.reminders"
            ):
                continue

            try:
                claimed = await asyncio.to_thread(
                    mark_task_reminder_sent, reminder_id
                )
            except Exception as e:
                logger.warning(
                    f"Could not claim reminder #{reminder_id}: {e}"
                )
                continue

            # Another tick/process already claimed it; never double-fire.
            if not claimed:
                continue

            delivered = False

            try:
                delivered = await self.deliver_reminder(
                    reminder_id,
                    guild_id,
                    channel_id,
                    user_id,
                    task_text,
                )
            except Exception:
                logger.exception(
                    f"Reminder #{reminder_id}: unexpected delivery error."
                )

            if not delivered:
                try:
                    await asyncio.to_thread(
                        mark_task_reminder_failed, reminder_id
                    )
                except Exception as e:
                    logger.warning(
                        f"Could not mark reminder #{reminder_id} failed: {e}"
                    )

    async def deliver_reminder(
        self,
        reminder_id,
        guild_id,
        channel_id,
        user_id,
        task_text,
    ) -> bool:
        safe_task = discord.utils.escape_mentions(task_text)
        channel_content = f"⏰ <@{user_id}> reminder: **{safe_task}**"
        dm_content = f"⏰ Reminder: **{safe_task}**"
        allowed = discord.AllowedMentions(
            users=True, roles=False, everyone=False
        )

        # Thread 2 is the primary destination; channel/DM stay as fallbacks.
        if await send_member_thread_message(
            self.bot, guild_id, user_id, dm_content
        ):
            logger.info(
                f"Reminder #{reminder_id} delivered to onboarding thread "
                f"for {user_id} in guild {guild_id}."
            )
            return True

        channel = self.bot.get_channel(channel_id)

        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (
                discord.NotFound,
                discord.Forbidden,
                discord.HTTPException,
            ) as e:
                logger.warning(
                    f"Reminder #{reminder_id}: channel {channel_id} "
                    f"unavailable ({e}); falling back to DM."
                )
                channel = None
            except Exception as e:
                logger.warning(
                    f"Reminder #{reminder_id}: could not fetch channel "
                    f"{channel_id} ({e}); falling back to DM."
                )
                channel = None

        if channel is not None:
            try:
                await channel.send(
                    channel_content, allowed_mentions=allowed
                )
                logger.info(
                    f"Reminder #{reminder_id} delivered to channel "
                    f"{channel_id} in guild {guild_id}."
                )
                return True
            except (
                discord.Forbidden,
                discord.NotFound,
                discord.HTTPException,
            ) as e:
                logger.warning(
                    f"Reminder #{reminder_id}: send to channel "
                    f"{channel_id} failed ({e}); falling back to DM."
                )
            except Exception:
                logger.exception(
                    f"Reminder #{reminder_id}: unexpected channel error; "
                    "falling back to DM."
                )

        return await self.send_reminder_dm(
            reminder_id, user_id, dm_content, allowed
        )

    async def send_reminder_dm(
        self,
        reminder_id,
        user_id,
        content,
        allowed_mentions,
    ) -> bool:
        try:
            user = self.bot.get_user(user_id)

            if user is None:
                user = await self.bot.fetch_user(user_id)

            await user.send(content, allowed_mentions=allowed_mentions)
            logger.info(
                f"Reminder #{reminder_id} delivered by DM to {user_id}."
            )
            return True
        except (
            discord.Forbidden,
            discord.NotFound,
            discord.HTTPException,
        ) as e:
            logger.warning(
                f"Reminder #{reminder_id}: DM to {user_id} failed: {e}"
            )
        except Exception:
            logger.exception(
                f"Reminder #{reminder_id}: unexpected DM error for {user_id}."
            )

        return False


async def setup(bot):
    await bot.add_cog(ReminderCog(bot))
