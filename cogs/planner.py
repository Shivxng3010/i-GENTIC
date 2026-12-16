"""Planner cog: plans, persistent checklist views, and reminder loop."""

import asyncio
import datetime
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord.ui import Button, View

import state
from command_groups import bind_group_commands, study_group
from config import IST
from db import (
    complete_task,
    db_connect,
    mark_task_reminded,
    resolve_reminder_mode,
    save_plan_tasks,
)
from onboarding_threads import send_member_thread_message
import modules_runtime

logger = logging.getLogger("i_GENTIC")


PLAN_PAGE_SIZE = 25


def chunk_tasks(tasks_list, size=PLAN_PAGE_SIZE):
    """Discord allows at most 25 buttons per message, so split into pages."""
    return [
        tasks_list[index:index + size]
        for index in range(0, len(tasks_list), size)
    ]


def make_embed(tasks_list, page_index=1, page_count=1) -> discord.Embed:
    embed = discord.Embed(
        title="📝 Today's Master Plan",
        color=discord.Color.blue(),
    )

    desc = ""

    for t in tasks_list:
        task_id, task_name, time_str, is_done = t
        status_emoji = "✅ **[DONE]**" if is_done else "⬜ **[PENDING]**"
        task_display = f"~~{task_name}~~" if is_done else task_name
        desc += f"{status_emoji} | ⏰ **{time_str}** {task_display}\n\n"

    embed.description = desc if desc else "No tasks set yet!"

    if page_count > 1:
        embed.set_footer(text=f"Page {page_index}/{page_count}")

    return embed


# --- UI CLASSES WITH ACCESS CONTROL (IDOR MITIGATION) ---
class DMTaskView(View):
    def __init__(
        self,
        task_id: int,
        task_name: str,
        owner_id: int,
        guild_id: int = None,
    ):
        super().__init__(timeout=None)

        self.task_id = task_id
        self.task_name = task_name
        self.owner_id = owner_id
        self.guild_id = guild_id

        btn = Button(
            label="Mark as Done ✅",
            style=discord.ButtonStyle.success,
            custom_id=f"dm_task_{task_id}",
        )
        btn.callback = self.make_callback()
        self.add_item(btn)

    def make_callback(self):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.owner_id:
                return await interaction.response.send_message(
                    "❌ You are not authorized to complete this task.",
                    ephemeral=True,
                )

            status = await asyncio.to_thread(
                complete_task, self.task_id, self.owner_id
            )

            if status == "missing":
                return await interaction.response.send_message(
                    "❌ Task not found.",
                    ephemeral=True,
                )

            if status == "already":
                return await interaction.response.send_message(
                    "✅ This task is already complete.",
                    ephemeral=True,
                )

            for child in self.children:
                child.disabled = True
                child.label = "Done! 🎉"

            await interaction.response.edit_message(
                content=(
                    f"🔔 **Study Time!**\nIt's time for: **{self.task_name}**\n"
                    "*(Completed! Great job!)*"
                ),
                view=self,
            )

            await self.sync_plan_message()

        return callback

    async def sync_plan_message(self):
        # DM se tick hone pe channel ke saare plan pages update karo,
        # taaki dono jagah same status dikhe.
        refs = list(state.plan_messages.get((self.owner_id, self.guild_id), []))

        if not refs:
            return

        def _fetch_tasks():
            conn = db_connect()
            c = conn.cursor()

            c.execute(
                "SELECT id, task_name, time, is_done FROM daily_tasks "
                "WHERE user_id = ? AND guild_id IS ? ORDER BY time",
                (self.owner_id, self.guild_id),
            )
            tasks = c.fetchall()

            conn.close()
            return tasks

        try:
            tasks = await asyncio.to_thread(_fetch_tasks)
        except Exception as e:
            logger.debug(f"Could not load plan tasks for sync: {e}")
            return

        pages = chunk_tasks(tasks) or [[]]

        for index, (channel_id, message_id) in enumerate(refs):
            try:
                channel = state.active_bot.get_channel(channel_id)

                if channel is None:
                    continue

                message = await channel.fetch_message(message_id)

                if index < len(pages):
                    await message.edit(
                        embed=make_embed(
                            pages[index], index + 1, len(pages)
                        ),
                        view=ChecklistView(
                            self.owner_id,
                            pages[index],
                            index + 1,
                            len(pages),
                            self.guild_id,
                        ),
                    )
                else:
                    await message.delete()
            except Exception as e:
                logger.debug(
                    f"Could not sync plan message {message_id}: {e}"
                )


class ChecklistView(View):
    def __init__(
        self,
        user_id: int,
        tasks_list,
        page_index: int = 1,
        page_count: int = 1,
        guild_id: int = None,
    ):
        super().__init__(timeout=None)
        self.user_id = user_id
        self.page_index = page_index
        self.page_count = page_count
        self.guild_id = guild_id

        for task in tasks_list:
            task_id, name, time_str, is_done = task

            btn_style = (
                discord.ButtonStyle.success
                if is_done
                else discord.ButtonStyle.secondary
            )
            btn_emoji = "✅" if is_done else "⬜"
            btn_label = f"{time_str} - {name}"[:80]

            btn = Button(
                label=btn_label,
                style=btn_style,
                emoji=btn_emoji,
                custom_id=f"task_{task_id}",
            )
            btn.callback = self.make_callback(task_id)
            self.add_item(btn)

    def make_callback(self, task_id: int):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.user_id:
                return await interaction.response.send_message(
                    "This task belongs to someone else.",
                    ephemeral=True,
                )

            def _toggle_task_status():
                conn = db_connect()
                c = conn.cursor()

                c.execute(
                    "SELECT is_done FROM daily_tasks WHERE id = ? AND user_id = ?",
                    (task_id, self.user_id),
                )
                row = c.fetchone()

                if not row:
                    conn.close()
                    return None

                new_status = 1 if row[0] == 0 else 0

                c.execute(
                    "UPDATE daily_tasks SET is_done = ? WHERE id = ? AND user_id = ?",
                    (new_status, task_id, self.user_id),
                )
                conn.commit()

                c.execute(
                    "SELECT id, task_name, time, is_done FROM daily_tasks "
                    "WHERE user_id = ? AND guild_id IS ? ORDER BY time",
                    (self.user_id, self.guild_id),
                )
                tasks = c.fetchall()

                conn.close()
                return tasks

            updated_tasks = await asyncio.to_thread(_toggle_task_status)

            if updated_tasks is None:
                return await interaction.response.send_message(
                    "Task not found.",
                    ephemeral=True,
                )

            # Sirf apna page re-render karo; 25 se zyada tasks ho sakte hain.
            pages = chunk_tasks(updated_tasks) or [[]]
            page_index = min(self.page_index, len(pages))
            page = pages[page_index - 1]

            await interaction.response.edit_message(
                embed=make_embed(page, page_index, len(pages)),
                view=ChecklistView(
                    self.user_id,
                    page,
                    page_index,
                    len(pages),
                    self.guild_id,
                ),
            )

        return callback


# task_id -> registered DMTaskView. Restart ke baad bhi DM tick buttons
# kaam karein, isliye custom_id ke saath persistent view register hota hai.
# Done tasks bhi register rehte hain taaki duplicate click par "already done"
# ka ephemeral jawab mile, timeout na ho.


def register_task_view(
    task_id: int,
    task_name: str,
    owner_id: int,
    guild_id: int = None,
):
    view = state.task_views.get(task_id)

    if view is None:
        view = DMTaskView(task_id, task_name, owner_id, guild_id)
        state.task_views[task_id] = view
        state.active_bot.add_view(view)

    return view


def remove_task_view(task_id: int):
    view = state.task_views.pop(task_id, None)

    if view is not None:
        # View.stop() persistent store se bhi unregister karta hai.
        view.stop()


async def register_task_views():
    def _fetch_tasks():
        conn = db_connect()
        c = conn.cursor()

        c.execute(
            "SELECT id, task_name, user_id, guild_id FROM daily_tasks"
        )
        rows = c.fetchall()

        conn.close()
        return rows

    rows = await asyncio.to_thread(_fetch_tasks)

    for task_id, task_name, owner_id, guild_id in rows:
        register_task_view(task_id, task_name, owner_id, guild_id)

    return len(rows)


class PlannerCog(commands.Cog):
    """Plan creation and checklist commands for every guild."""

    def __init__(self, bot):
        self.bot = bot
        bind_group_commands(study_group, self)

    @study_group.command(
        name="plan",
        description="Set today's study schedule. One task per line, e.g. 6:00 Math",
    )
    @modules_runtime.require_module("study.planner")
    @app_commands.describe(
        schedule="One task per line, e.g. '6:00 Math\n7:00 Physics'."
    )
    @app_commands.guild_only()
    async def plan(self, interaction: discord.Interaction, schedule: str):
        guild_id = (
            interaction.guild.id if interaction.guild else None
        )

        tasks_list, old_task_ids = await asyncio.to_thread(
            save_plan_tasks, interaction.user.id, guild_id, schedule
        )

        for task_id in old_task_ids:
            remove_task_view(task_id)

        # Purane plan messages delete karo. Missing message ya permission
        # na ho to plan fail na ho.
        for channel_id, message_id in state.plan_messages.pop(
            (interaction.user.id, guild_id), []
        ):
            try:
                channel = self.bot.get_channel(channel_id)

                if channel is None:
                    continue

                message = await channel.fetch_message(message_id)
                await message.delete()
            except Exception as e:
                logger.debug(
                    f"Could not delete old plan message {message_id}: {e}"
                )

        pages = chunk_tasks(tasks_list) or [[]]
        refs = []

        for index, page in enumerate(pages, start=1):
            embed = make_embed(page, index, len(pages))
            view = ChecklistView(
                interaction.user.id, page, index, len(pages), guild_id
            )

            if index == 1:
                message = await interaction.response.send_message(
                    content=(
                        f"Hey {interaction.user.mention}, your schedule for "
                        "today is set!"
                    ),
                    embed=embed,
                    view=view,
                )
            else:
                message = await interaction.followup.send(
                    embed=embed, view=view
                )

            refs.append((interaction.channel_id, message.id))

        state.plan_messages[(interaction.user.id, guild_id)] = refs


# --- BACKGROUND LOOP ---
TASK_REMINDER_WINDOW = datetime.timedelta(minutes=6)

# Task alert DMs ke liye cache, taaki har 10 second me extra API
# calls na hon.


def parse_task_time(time_str: str):
    """24-hour format parse karo: '6', '6:00', '18:30',
    aur range ka start time: '15:38 to 15:59'."""
    match = re.match(
        r"^\s*(\d{1,2})(?::(\d{2}))?(?![\d:])",
        time_str or "",
    )

    if match is None:
        return None

    hour = int(match.group(1))
    minute = int(match.group(2) or 0)

    if hour > 23 or minute > 59:
        return None

    return datetime.time(hour, minute)


def is_task_due(now, scheduled_time) -> bool:
    # 6-minute window raat 12 baje ke aas-paas bhi kaam kare, isliye
    # aaj aur pichhle din, dono dates check karte hain.
    for day_offset in (0, -1):
        scheduled_at = (
            now.replace(
                hour=scheduled_time.hour,
                minute=scheduled_time.minute,
                second=0,
                microsecond=0,
            )
            + datetime.timedelta(days=day_offset)
        )

        if scheduled_at <= now < scheduled_at + TASK_REMINDER_WINDOW:
            return True

    return False


def should_remind(last_reminded_date, today, mode) -> bool:
    """once: ek DM per task per IST day. repeat: har 10s window me."""
    if mode == "repeat":
        return True

    return last_reminded_date != today


@tasks.loop(seconds=10)
async def check_time():
    now = datetime.datetime.now(IST)
    today = now.date().isoformat()

    def _fetch_pending_tasks():
        conn = db_connect()
        c = conn.cursor()

        c.execute(
            "SELECT id, user_id, guild_id, task_name, time, "
            "last_reminded_date FROM daily_tasks WHERE is_done = 0"
        )
        tasks = c.fetchall()

        conn.close()
        return tasks

    try:
        pending_tasks = await asyncio.to_thread(_fetch_pending_tasks)
    except Exception as e:
        # DB temporarily locked ho to loop na mare; agla 10s phir try hoga.
        logger.debug(f"Could not fetch pending tasks: {e}")
        return

    for (
        task_id,
        user_id,
        guild_id,
        task_name,
        time_str,
        last_reminded_date,
    ) in pending_tasks:
        if guild_id is not None and not modules_runtime.is_module_enabled(
            guild_id, "study.planner"
        ):
            continue

        scheduled_time = parse_task_time(time_str)

        if scheduled_time is None or not is_task_due(now, scheduled_time):
            continue

        mode = resolve_reminder_mode(guild_id)

        if not should_remind(last_reminded_date, today, mode):
            continue

        try:
            view = register_task_view(
                task_id, task_name, user_id, guild_id
            )

            # Thread 2 first; DM is the fallback.
            if await send_member_thread_message(
                state.active_bot,
                guild_id,
                user_id,
                f"⏰ TIME FOR {task_name}",
                view=view,
            ):
                if mode == "once":
                    await asyncio.to_thread(
                        mark_task_reminded, task_id, today
                    )
                continue

            user = state.task_alert_users.get(user_id)

            if user is None:
                user = state.active_bot.get_user(user_id)

                if user is None:
                    user = await state.active_bot.fetch_user(user_id)

                state.task_alert_users[user_id] = user

            dm_channel = state.task_alert_channels.get(user_id)

            if dm_channel is None:
                dm_channel = user.dm_channel or await user.create_dm()
                state.task_alert_channels[user_id] = dm_channel

            # Har reminder DM ke neeche tick button. View persistent hai,
            # isliye restart ke baad bhi button kaam karta hai.
            await dm_channel.send(
                f"⏰ TIME FOR {task_name}",
                view=view,
            )

            # once mode me dobara wahi DM na jaye (restart-safe).
            if mode == "once":
                await asyncio.to_thread(
                    mark_task_reminded, task_id, today
                )
        except Exception as e:
            logger.debug(
                f"Failed to deliver task alert to user {user_id}: {e}"
            )


async def _disable_study_planner(guild_id):
    """Drop this guild's plan views and message refs; delete no records."""
    for task_id, view in list(state.task_views.items()):
        if getattr(view, "guild_id", None) == guild_id:
            state.task_views.pop(task_id, None)

    for key in [key for key in state.plan_messages if key[1] == guild_id]:
        state.plan_messages.pop(key, None)


async def setup(bot):
    modules_runtime.register_disable_hook(
        "study.planner", _disable_study_planner
    )
    await bot.add_cog(PlannerCog(bot))
