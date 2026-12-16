"""Owner-only prefix commands for guild plan provisioning.

Prefix-only on purpose: slash commands are global, so an operator command in
the tree would show up in every server's menu even when permission-gated.
"""

import datetime

import discord
from discord.ext import commands

import config
import db
import usage_caps

_MISSING = object()


def is_bot_owner():
    """Allow the Discord application owner or IDs from BOT_OWNER_IDS."""

    async def predicate(ctx):
        if ctx.author.id in config.BOT_OWNER_IDS:
            return True

        return await ctx.bot.is_owner(ctx.author)

    return commands.check(predicate)


def parse_cap(value):
    """None for uncapped, positive int otherwise; ValueError when invalid."""
    if value is None:
        return _MISSING

    raw = str(value).strip().lower()

    if raw in ("none", "uncapped"):
        return None

    try:
        number = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"invalid cap {value!r}")

    if number < 0:
        raise ValueError("caps cannot be negative")

    return number or None


def _cap_text(value):
    return f"{value:,}" if value is not None else "uncapped"


def _effective_plan_caps(guild_id):
    """Effective tier and monthly caps, matching !entitlement show."""
    entitlement = db.get_entitlement(guild_id)
    return (
        entitlement.tier,
        entitlement.limits.get("ai_monthly_requests"),
        entitlement.limits.get("ai_monthly_tokens"),
    )


def _normalize_period(raw):
    """Return (YYYY-MM, None) or (None, error text)."""
    raw = (raw or "").strip()

    if not raw:
        return db.usage_period(), None

    try:
        parsed = datetime.datetime.strptime(raw, "%Y-%m")
    except ValueError:
        return None, "Period must be in YYYY-MM format."

    if parsed.strftime("%Y-%m") != raw:
        return None, "Period must be in YYYY-MM format."

    return raw, None


def _fit_content(header, lines, limit=2000):
    """Keep a plain-text fleet report inside Discord's content limit."""
    text = str(header)

    for index, line in enumerate(lines):
        remaining = len(lines) - index
        suffix = f"\n…and {remaining} more." if remaining > 1 else ""
        candidate = f"{text}\n{line}"

        if len(candidate) + len(suffix) > limit:
            if remaining > 1:
                suffix = f"\n…and {remaining} more."
                available = limit - len(text) - len(suffix) - 1

                if available > 0:
                    text += "\n" + str(line)[:available]

                if len(text) + len(suffix) <= limit:
                    text += suffix

            break

        text = candidate

    return text[:limit]


class OwnerCog(commands.Cog):
    """Plan and monthly-cap provisioning for the bot owner."""

    def __init__(self, bot):
        self.bot = bot

    def _guild_label(self, guild_id):
        getter = getattr(self.bot, "get_guild", None)
        guild = getter(guild_id) if callable(getter) else None

        if guild is None:
            return str(guild_id)

        name = str(getattr(guild, "name", "") or "").strip()

        if not name:
            return str(guild_id)

        return f"{discord.utils.escape_markdown(name)} ({guild_id})"

    @commands.group(name="entitlement", invoke_without_command=True)
    @is_bot_owner()
    async def entitlement_group(self, ctx):
        await ctx.send(
            "**Entitlement provisioning**\n"
            "`!entitlement show <guild_id>`\n"
            "`!entitlement list [free|pro|white_label]`\n"
            "`!entitlement usage [YYYY-MM]`\n"
            "`!entitlement set <guild_id> <free|pro|white_label> "
            "[requests] [tokens]`\n"
            "Caps accept positive integers, or `none`/`uncapped`/`0` "
            "for no cap. Omitted caps use the plan defaults."
        )

    @entitlement_group.command(name="show")
    @is_bot_owner()
    async def show(self, ctx, guild_id: int):
        summary = usage_caps.usage_summary(guild_id)

        await ctx.send(
            f"**{self._guild_label(guild_id)}**\n"
            f"Plan: `{summary['plan']}`\n"
            f"Requests cap: {_cap_text(summary['request_cap'])}\n"
            f"Tokens cap: {_cap_text(summary['token_cap'])}\n"
            f"Usage {summary['period']} UTC: "
            f"{summary['requests']:,} requests, {summary['tokens']:,} tokens"
        )

    @entitlement_group.command(name="list")
    @is_bot_owner()
    async def list_guilds(self, ctx, plan: str = None):
        plan = (plan or "").strip().lower() or None

        if plan and plan not in config.PLAN_TIERS:
            await ctx.send(
                "❌ Plan must be one of: "
                f"{', '.join(config.PLAN_TIERS)}."
            )
            return

        rows = db.list_guild_entitlements()

        if plan:
            rows = [
                row
                for row in rows
                if _effective_plan_caps(row["guild_id"])[0] == plan
            ]

        if not rows:
            message = (
                f"No guild entitlements found for `{plan}`."
                if plan
                else "No guild entitlements found."
            )
            await ctx.send(message)
            return

        lines = []

        for row in rows:
            tier, requests_cap, tokens_cap = _effective_plan_caps(
                row["guild_id"]
            )
            lines.append(
                f"{self._guild_label(row['guild_id'])} — {tier} • "
                f"req cap {_cap_text(requests_cap)} • "
                f"tok cap {_cap_text(tokens_cap)}"
            )

        header = (
            f"**Guild entitlements — {plan or 'all plans'}** "
            f"({len(rows)})"
        )
        await ctx.send(_fit_content(header, lines))

    @entitlement_group.command(name="usage")
    @is_bot_owner()
    async def usage(self, ctx, period: str = None):
        period, error = _normalize_period(period)

        if error:
            await ctx.send(f"❌ {error}")
            return

        rows = db.top_guild_usage(period, limit=20)

        if not rows:
            await ctx.send(f"No AI usage recorded for `{period}` (UTC).")
            return

        lines = []

        for row in rows:
            tier, requests_cap, tokens_cap = _effective_plan_caps(
                row["guild_id"]
            )
            lines.append(
                f"{self._guild_label(row['guild_id'])} — {tier} • "
                f"req {row['requests']:,}/{_cap_text(requests_cap)} • "
                f"tok {row['tokens']:,}/{_cap_text(tokens_cap)}"
            )

        header = f"**AI usage — {period} UTC (top {len(rows)})**"
        await ctx.send(_fit_content(header, lines))

    @entitlement_group.command(name="set")
    @is_bot_owner()
    async def set_plan(
        self,
        ctx,
        guild_id: int,
        plan: str,
        requests: str = None,
        tokens: str = None,
    ):
        plan = (plan or "").strip().lower()

        if plan not in config.PLAN_TIERS:
            await ctx.send(
                "❌ Plan must be one of: "
                f"{', '.join(config.PLAN_TIERS)}."
            )
            return

        try:
            requests_cap = parse_cap(requests)
            tokens_cap = parse_cap(tokens)
        except ValueError as error:
            await ctx.send(
                f"❌ {error}. Use a positive integer or `none`/`uncapped`."
            )
            return

        overrides = {}

        if requests_cap is not _MISSING:
            overrides["requests_cap"] = requests_cap

        if tokens_cap is not _MISSING:
            overrides["tokens_cap"] = tokens_cap

        row = db.set_guild_entitlement(guild_id, plan, **overrides)

        await ctx.send(
            f"✅ {self._guild_label(guild_id)} set to `{plan}`.\n"
            f"Requests cap: {_cap_text(row['ai_monthly_requests_cap'])}\n"
            f"Tokens cap: {_cap_text(row['ai_monthly_tokens_cap'])}"
        )


async def setup(bot):
    await bot.add_cog(OwnerCog(bot))
