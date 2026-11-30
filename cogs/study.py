"""Study cog: personal stats and the per-server leaderboard."""

import asyncio

import discord
from discord.ext import commands

from db import db_connect, get_user_stats


def format_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"`{h} hours {m} minutes`"


class StudyCog(commands.Cog):
    """Study statistics and leaderboard commands."""

    @commands.hybrid_command(
        name="mystats",
        aliases=["stats", "hours"],
        description="Show your verified study statistics.",
    )
    async def mystats(self, ctx):
        today_s, week_s, month_s, total_s = await get_user_stats(ctx.author.id)

        embed = discord.Embed(
            title="📊 Your Study Statistics",
            description=(
                f"Verified study report for **{ctx.author.display_name}**:"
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

        await ctx.send(embed=embed)


    @commands.hybrid_command(
        name="leaderboard",
        aliases=["lb"],
        description="Show this server's study leaderboard.",
    )
    async def leaderboard(self, ctx):
        if ctx.guild is None:
            await ctx.send(
                "❌ Ye command sirf server ke andar chal sakta hai."
            )
            return

        guild = ctx.guild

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
                    "Is server me abhi tak koi valid 30+ minute "
                    "study session record nahi hui."
                ),
                color=discord.Color.gold(),
            )
            await ctx.send(embed=embed)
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

            await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(StudyCog(bot))
