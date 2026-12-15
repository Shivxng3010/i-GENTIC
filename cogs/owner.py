"""Owner-only prefix commands for guild plan provisioning.

Prefix-only on purpose: slash commands are global, so an operator command in
the tree would show up in every server's menu even when permission-gated.
"""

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


class OwnerCog(commands.Cog):
    """Plan and monthly-cap provisioning for the bot owner."""

    def __init__(self, bot):
        self.bot = bot

    @commands.group(name="entitlement", invoke_without_command=True)
    @is_bot_owner()
    async def entitlement_group(self, ctx):
        await ctx.send(
            "**Entitlement provisioning**\n"
            "`!entitlement show <guild_id>`\n"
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
            f"**Guild `{guild_id}`**\n"
            f"Plan: `{summary['plan']}`\n"
            f"Requests cap: {_cap_text(summary['request_cap'])}\n"
            f"Tokens cap: {_cap_text(summary['token_cap'])}\n"
            f"Usage {summary['period']} UTC: "
            f"{summary['requests']:,} requests, {summary['tokens']:,} tokens"
        )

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
            f"✅ Guild `{guild_id}` set to `{plan}`.\n"
            f"Requests cap: {_cap_text(row['ai_monthly_requests_cap'])}\n"
            f"Tokens cap: {_cap_text(row['ai_monthly_tokens_cap'])}"
        )


async def setup(bot):
    await bot.add_cog(OwnerCog(bot))
