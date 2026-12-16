"""Guild-wide monthly AI usage caps for the current UTC period.

One monthly budget covers every AI feature (``ai.chat`` + ``ai.knowledge``);
per-feature rows are kept for reporting only.
"""

import datetime
from dataclasses import dataclass

import config
import db


@dataclass(frozen=True)
class MonthlyCapStatus:
    allowed: bool
    blocked: str
    period: str
    plan: str
    requests: int
    request_cap: int
    tokens: int
    token_cap: int
    reset_text: str


def usage_totals(guild_id, now=None):
    """(requests, input + output tokens) for the guild's UTC month."""
    if guild_id is None:
        return 0, 0

    usage = db.get_guild_usage_monthly(guild_id, db.usage_period(now))
    requests = sum(row.get("requests", 0) for row in usage.values())
    tokens = sum(
        row.get("input_tokens", 0) + row.get("output_tokens", 0)
        for row in usage.values()
    )
    return requests, tokens


def check_guild_cap(guild_id, now=None):
    """Current month's status; DMs and unknown guilds are always allowed."""
    period = db.usage_period(now)
    reset_text = month_reset_text(now)

    if guild_id is None:
        return MonthlyCapStatus(
            allowed=True,
            blocked=None,
            period=period,
            plan="free",
            requests=0,
            request_cap=None,
            tokens=0,
            token_cap=None,
            reset_text=reset_text,
        )

    entitlement = db.get_entitlement(guild_id, now=now)
    request_cap = entitlement.limits.get("ai_monthly_requests")
    token_cap = entitlement.limits.get("ai_monthly_tokens")
    requests, tokens = usage_totals(guild_id, now)

    blocked = None

    if request_cap is not None and requests >= request_cap:
        blocked = "requests"
    elif token_cap is not None and tokens >= token_cap:
        blocked = "tokens"

    return MonthlyCapStatus(
        allowed=blocked is None,
        blocked=blocked,
        period=period,
        plan=entitlement.tier,
        requests=requests,
        request_cap=request_cap,
        tokens=tokens,
        token_cap=token_cap,
        reset_text=reset_text,
    )


def record_ai_usage(
    guild_id,
    feature,
    input_tokens=0,
    output_tokens=0,
    now=None,
):
    """Charge one successful Gemini call to the guild's monthly budget."""
    if guild_id is None:
        return None

    return db.increment_guild_usage(
        guild_id,
        feature,
        requests=1,
        input_tokens=max(0, int(input_tokens or 0)),
        output_tokens=max(0, int(output_tokens or 0)),
        period=db.usage_period(now),
    )


def month_reset_text(now=None):
    """Human-readable first day of the next UTC month."""
    now = now or datetime.datetime.now(datetime.timezone.utc)

    if now.tzinfo is not None:
        now = now.astimezone(datetime.timezone.utc)

    year = now.year + (1 if now.month == 12 else 0)
    month = 1 if now.month == 12 else now.month + 1
    start = datetime.date(year, month, 1)
    return f"1 {start.strftime('%B %Y')} (UTC)"


def _cap_text(value):
    return f"{value:,}" if value is not None else "uncapped"


def cta_line():
    """Optional upgrade/support line; empty when both URLs are unset."""
    parts = []

    if config.UPGRADE_URL:
        parts.append(f"Upgrade: {config.UPGRADE_URL}")

    if config.SUPPORT_URL:
        parts.append(f"Support: {config.SUPPORT_URL}")

    if not parts:
        return ""

    lead = (
        "Need a higher limit?"
        if config.UPGRADE_URL
        else "Need help?"
    )
    return f"{lead} " + " • ".join(parts)


def append_cta(text):
    """Append the configured CTA while leaving text byte-for-byte unchanged."""
    line = cta_line()

    if not line:
        return text

    return f"{text}\n\n{line}"


def pro_required_message(feature):
    label = str(feature or "This feature").strip() or "This feature"
    return append_cta(
        f"❌ **{label}** requires the Pro plan on this server."
    )


def cap_block_message(status):
    if status.blocked == "tokens":
        return append_cta(
            "❌ This server has reached its monthly AI token limit "
            f"({status.tokens:,} / {_cap_text(status.token_cap)} tokens) "
            f"for {status.period} (UTC). It resets on {status.reset_text}."
        )

    return append_cta(
        "❌ This server has reached its monthly AI request limit "
        f"({status.requests:,} / {_cap_text(status.request_cap)}) "
        f"for {status.period} (UTC). It resets on {status.reset_text}."
    )


def usage_summary(guild_id, now=None):
    """Plan plus current-month usage and caps for /setup show."""
    status = check_guild_cap(guild_id, now)
    return {
        "plan": status.plan,
        "period": status.period,
        "requests": status.requests,
        "request_cap": status.request_cap,
        "tokens": status.tokens,
        "token_cap": status.token_cap,
        "reset_text": status.reset_text,
    }
