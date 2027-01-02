"""Database layer: connection, migrations, helpers, guild config cache."""

import asyncio
import datetime
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field

import config as _config
import state
from leveling import level_from_xp

# --- DATABASE SETUP & THREADED HELPERS ---
def db_connect():
    # Read at call time so a per-instance DB_PATH override takes effect.
    conn = sqlite3.connect(_config.DB_PATH, timeout=10)
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


# --- AI DAILY LIMIT ---
def ai_usage_date(now=None):
    return (now or datetime.datetime.now(_config.IST)).date().isoformat()


def get_ai_usage(user_id, usage_date=None):
    conn = db_connect()
    row = conn.execute(
        "SELECT count FROM ai_usage WHERE user_id = ? AND usage_date = ?",
        (user_id, usage_date or ai_usage_date()),
    ).fetchone()
    conn.close()
    return row[0] if row else 0


def increment_ai_usage(user_id, usage_date=None):
    conn = db_connect()
    conn.execute(
        "INSERT INTO ai_usage (user_id, usage_date, count) VALUES (?, ?, 1) "
        "ON CONFLICT(user_id, usage_date) DO UPDATE SET count = count + 1",
        (user_id, usage_date or ai_usage_date()),
    )
    conn.commit()
    conn.close()


def cleanup_ai_usage(retention_days=30):
    cutoff = (
        datetime.datetime.now(_config.IST) - datetime.timedelta(days=retention_days)
    ).date().isoformat()
    conn = db_connect()
    conn.execute("DELETE FROM ai_usage WHERE usage_date < ?", (cutoff,))
    conn.execute("DELETE FROM feature_usage WHERE usage_date < ?", (cutoff,))
    conn.commit()
    conn.close()


def ai_limit_reset_text(now=None):
    now = now or datetime.datetime.now(_config.IST)
    midnight = (now + datetime.timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    minutes = max(1, int((midnight - now).total_seconds() // 60))
    hours, mins = divmod(minutes, 60)
    return f"{hours}g {mins}m" if hours else f"{mins}m"


# --- ENTITLEMENTS & QUOTAS ---
@dataclass
class Entitlement:
    guild_id: int
    tier: str
    premium_until: str = None
    mode: str = "saas"
    limits: dict = field(default_factory=dict)

    @property
    def is_pro(self) -> bool:
        return self.tier in ("pro", "white_label")


@dataclass
class QuotaStatus:
    allowed: bool
    used: int
    limit: int
    reset_text: str
    tier: str


def _tier_is_active(premium_until, now) -> bool:
    raw = str(premium_until or "").strip()

    try:
        if len(raw) <= 10:
            end = datetime.datetime.combine(
                datetime.date.fromisoformat(raw),
                datetime.time(),
                tzinfo=_config.IST,
            )
        else:
            end = datetime.datetime.fromisoformat(raw)

            if end.tzinfo is None:
                end = end.replace(tzinfo=_config.IST)
    except (TypeError, ValueError):
        return False

    return end > now


def get_entitlement(guild_id=None, user_id=None, now=None) -> Entitlement:
    """Resolve plan, legacy Pro flags, and monthly AI caps for a guild/DM."""
    now = now or datetime.datetime.now(_config.IST)
    mode = _config.INSTANCE_MODE
    fallback = "free" if mode == "saas" else _config.DEFAULT_TIER

    pro_by_config = (
        guild_id is not None and guild_id in _config.PRO_GUILD_IDS
    )

    row = None if guild_id is None else _entitlement_row_cached(guild_id)
    premium_until = None
    tier = fallback

    if guild_id is not None:
        guild_config = get_guild_config(guild_id)
        premium_until = guild_config.premium_until
        row_plan = (row or {}).get("plan")
        row_plan = (
            row_plan.strip().lower() if isinstance(row_plan, str) else None
        )

        if pro_by_config:
            tier = "pro"
        elif row_plan in _config.PLAN_TIERS:
            tier = row_plan

            # An active legacy premium_until still upgrades a free row.
            if tier == "free" and premium_until:
                tier = (
                    "pro"
                    if _tier_is_active(premium_until, now)
                    else fallback
                )
        else:
            tier = (guild_config.plan_tier or "free").lower()

            if tier not in ("free", "pro"):
                tier = fallback

            # Configured Pro guilds keep their entitlement regardless of expiry.
            if premium_until and not pro_by_config:
                tier = (
                    "pro"
                    if _tier_is_active(premium_until, now)
                    else fallback
                )

            # Untouched client rows inherit the configured white-label default.
            if (
                mode == "white_label"
                and tier == "free"
                and not premium_until
                and not pro_by_config
            ):
                tier = fallback

    caps = _monthly_caps_for(guild_id, tier, row)
    is_free = tier == "free"

    limits = {
        "ai_messages": (
            _config.AI_DAILY_LIMIT_FREE
            if is_free
            else _config.AI_DAILY_LIMIT_PRO
        ),
        "rag_queries": (
            _config.RAG_QUERY_LIMIT_FREE
            if is_free
            else _config.RAG_QUERY_LIMIT_PRO
        ),
        "rag_max_chunks": (
            _config.RAG_MAX_CHUNKS_FREE
            if is_free
            else _config.RAG_MAX_CHUNKS_PRO
        ),
        "rag_max_docs": (
            _config.RAG_MAX_DOCS_FREE
            if is_free
            else _config.RAG_MAX_DOCS_PRO
        ),
        "ai_monthly_requests": caps["requests"],
        "ai_monthly_tokens": caps["tokens"],
    }

    # Operator servers can run AI chat with no daily or monthly cap.
    if guild_id is not None and guild_id in _config.AI_UNLIMITED_GUILD_IDS:
        limits["ai_messages"] = None
        limits["ai_monthly_requests"] = None
        limits["ai_monthly_tokens"] = None

    return Entitlement(
        guild_id=guild_id,
        tier=tier,
        premium_until=premium_until,
        mode=mode,
        limits=limits,
    )


def feature_limit(entitlement: Entitlement, feature: str, default=None):
    return entitlement.limits.get(feature, default)


def get_feature_usage(scope_type, scope_id, feature, usage_date=None) -> int:
    conn = db_connect()
    row = conn.execute(
        "SELECT count FROM feature_usage WHERE scope_type = ? "
        "AND scope_id = ? AND feature = ? AND usage_date = ?",
        (scope_type, scope_id, feature, usage_date or ai_usage_date()),
    ).fetchone()
    conn.close()
    return row[0] if row else 0


def increment_feature_usage(scope_type, scope_id, feature, usage_date=None):
    conn = db_connect()
    conn.execute(
        "INSERT INTO feature_usage "
        "(scope_type, scope_id, feature, usage_date, count) "
        "VALUES (?, ?, ?, ?, 1) "
        "ON CONFLICT(scope_type, scope_id, feature, usage_date) "
        "DO UPDATE SET count = count + 1",
        (scope_type, scope_id, feature, usage_date or ai_usage_date()),
    )
    conn.commit()
    conn.close()


def check_quota(user_id, feature, guild_id=None, usage_date=None, now=None) -> QuotaStatus:
    entitlement = get_entitlement(guild_id, user_id, now)
    limit = feature_limit(entitlement, feature)

    if limit is None:
        return QuotaStatus(True, 0, 0, "", entitlement.tier)

    date_str = usage_date or ai_usage_date(now)
    used = get_feature_usage("user", user_id, feature, date_str)

    # Legacy ai_usage counters also apply, so existing users keep their limit.
    if feature == "ai_messages":
        used = max(used, get_ai_usage(user_id, date_str))

    return QuotaStatus(
        allowed=used < limit,
        used=used,
        limit=limit,
        reset_text=ai_limit_reset_text(now),
        tier=entitlement.tier,
    )


def record_usage(user_id, feature, guild_id=None, usage_date=None):
    """Record one successful use; ai_messages also mirrors into ai_usage."""
    date_str = usage_date or ai_usage_date()

    increment_feature_usage("user", user_id, feature, date_str)

    if feature == "ai_messages":
        increment_ai_usage(user_id, date_str)


# --- PER-GUILD CONFIG ---
@dataclass
class GuildConfig:
    guild_id: int
    notification_channel_id: int = None
    temp_hub_id: int = None
    ignored_voice_ids: set = field(default_factory=set)
    presence_voice_ids: dict = field(default_factory=dict)
    chat_channel_ids: set = field(default_factory=set)
    reminder_mode: str = "once"
    premium: int = 0
    plan_tier: str = "free"
    premium_until: str = None
    onboarding_chat_channel_id: int = None
    onboarding_announce_channel_id: int = None
    onboarding_enabled: int = 0

    def clone(self):
        return GuildConfig(
            guild_id=self.guild_id,
            notification_channel_id=self.notification_channel_id,
            temp_hub_id=self.temp_hub_id,
            ignored_voice_ids=set(self.ignored_voice_ids),
            presence_voice_ids=dict(self.presence_voice_ids),
            chat_channel_ids=set(self.chat_channel_ids),
            reminder_mode=self.reminder_mode,
            premium=self.premium,
            plan_tier=self.plan_tier,
            premium_until=self.premium_until,
            onboarding_chat_channel_id=self.onboarding_chat_channel_id,
            onboarding_announce_channel_id=(
                self.onboarding_announce_channel_id
            ),
            onboarding_enabled=self.onboarding_enabled,
        )


state.guild_config_cache = {}


def _json_id_list(raw) -> list:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []

    if not isinstance(data, list):
        return []

    return [int(item) for item in data]


def _json_presence_map(raw) -> dict:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}

    if not isinstance(data, dict):
        return {}

    return {int(key): str(label) for key, label in data.items()}


def get_guild_config(guild_id) -> GuildConfig:
    if guild_id is None:
        return GuildConfig(guild_id=0)

    cached = state.guild_config_cache.get(guild_id)

    if cached is not None:
        return cached

    conn = db_connect()
    row = conn.execute(
        "SELECT notification_channel_id, temp_hub_id, ignored_voice_ids, "
        "presence_voice_ids, chat_channel_ids, reminder_mode, premium, "
        "plan_tier, premium_until, onboarding_chat_channel_id, "
        "onboarding_announce_channel_id, onboarding_enabled "
        "FROM guild_configs WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        config = GuildConfig(guild_id=guild_id)
    else:
        tier = (row[7] or "free").lower()
        if tier not in ("free", "pro"):
            tier = "free"

        config = GuildConfig(
            guild_id=guild_id,
            notification_channel_id=row[0],
            temp_hub_id=row[1],
            ignored_voice_ids=set(_json_id_list(row[2])),
            presence_voice_ids=_json_presence_map(row[3]),
            chat_channel_ids=set(_json_id_list(row[4])),
            reminder_mode=(
                row[5] if row[5] in ("once", "repeat") else "once"
            ),
            premium=row[6] or 0,
            plan_tier=tier,
            premium_until=row[8],
            onboarding_chat_channel_id=row[9],
            onboarding_announce_channel_id=row[10],
            onboarding_enabled=row[11] or 0,
        )

    state.guild_config_cache[guild_id] = config
    return config


def invalidate_guild_config(guild_id):
    state.guild_config_cache.pop(guild_id, None)


def save_guild_config(config: GuildConfig):
    now = datetime.datetime.now(_config.IST).isoformat()
    tier = (config.plan_tier or "free").lower()

    if tier not in ("free", "pro"):
        tier = "free"

    conn = db_connect()
    conn.execute(
        """
        INSERT INTO guild_configs (
            guild_id, notification_channel_id, temp_hub_id,
            ignored_voice_ids, presence_voice_ids, chat_channel_ids,
            reminder_mode, premium, plan_tier, premium_until,
            onboarding_chat_channel_id, onboarding_announce_channel_id,
            onboarding_enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(guild_id) DO UPDATE SET
            notification_channel_id = excluded.notification_channel_id,
            temp_hub_id = excluded.temp_hub_id,
            ignored_voice_ids = excluded.ignored_voice_ids,
            presence_voice_ids = excluded.presence_voice_ids,
            chat_channel_ids = excluded.chat_channel_ids,
            reminder_mode = excluded.reminder_mode,
            premium = excluded.premium,
            plan_tier = excluded.plan_tier,
            premium_until = excluded.premium_until,
            onboarding_chat_channel_id = excluded.onboarding_chat_channel_id,
            onboarding_announce_channel_id = (
                excluded.onboarding_announce_channel_id
            ),
            onboarding_enabled = excluded.onboarding_enabled,
            updated_at = excluded.updated_at
        """,
        (
            config.guild_id,
            config.notification_channel_id,
            config.temp_hub_id,
            json.dumps(sorted(config.ignored_voice_ids)),
            json.dumps(
                {
                    str(key): value
                    for key, value in config.presence_voice_ids.items()
                }
            ),
            json.dumps(sorted(config.chat_channel_ids)),
            config.reminder_mode,
            config.premium,
            tier,
            config.premium_until,
            config.onboarding_chat_channel_id,
            config.onboarding_announce_channel_id,
            config.onboarding_enabled,
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()

    invalidate_guild_config(config.guild_id)


def set_guild_plan_tier(guild_id, plan_tier, premium_until=None):
    """Set or update a guild's tier; None keeps the current expiry.

    Pass an empty string for premium_until to clear it. The legacy
    ``premium`` flag is kept in sync for older readers and reports.
    """
    tier = (plan_tier or "free").lower()

    if tier not in ("free", "pro"):
        raise ValueError("plan_tier must be 'free' or 'pro'")

    guild_config = get_guild_config(guild_id).clone()
    guild_config.plan_tier = tier
    guild_config.premium = 1 if tier == "pro" else 0

    if premium_until is not None:
        guild_config.premium_until = premium_until or None

    save_guild_config(guild_config)
    return get_guild_config(guild_id)


def resolve_reminder_mode(guild_id) -> str:
    if guild_id is None:
        return "once"

    return get_guild_config(guild_id).reminder_mode


def guild_config_exists(guild_id) -> bool:
    conn = db_connect()
    row = conn.execute(
        "SELECT 1 FROM guild_configs WHERE guild_id = ?", (guild_id,)
    ).fetchone()
    conn.close()
    return row is not None


def seed_legacy_config_for_guild(guild) -> bool:
    """Pehli baar purane hardcoded IDs se is guild ki config banao."""
    if guild is None or guild_config_exists(guild.id):
        return False

    if (
        guild.get_channel(_config.LEGACY_TEMP_VC_HUB_ID) is None
        and guild.get_channel(_config.LEGACY_NOTIFICATION_CHANNEL_ID) is None
    ):
        return False

    save_guild_config(
        GuildConfig(
            guild_id=guild.id,
            notification_channel_id=_config.LEGACY_NOTIFICATION_CHANNEL_ID,
            temp_hub_id=_config.LEGACY_TEMP_VC_HUB_ID,
            ignored_voice_ids=set(_config.LEGACY_IGNORED_VOICE_IDS),
            presence_voice_ids=dict(_config.LEGACY_PRESENCE_VOICE_IDS),
            chat_channel_ids=set(_config.LEGACY_CHAT_CHANNEL_IDS),
            reminder_mode="repeat",
        )
    )
    return True


def auto_seed_legacy_configs(guilds) -> list:
    # White-label/client instances must never inherit the operator's IDs.
    if _config.SKIP_LEGACY_SEED or _config.INSTANCE_MODE == "white_label":
        return []

    return [
        guild.id
        for guild in guilds
        if seed_legacy_config_for_guild(guild)
    ]


# --- MODULE PLATFORM: STATE, USAGE, ENTITLEMENTS ---
@dataclass
class GuildModuleState:
    guild_id: int
    mode: str
    preset_version: int = 1
    updated_at: str = None
    updated_by: int = None


def usage_period(now=None):
    """Monthly usage bucket in UTC, e.g. 2026-12."""
    now = now or datetime.datetime.now(datetime.timezone.utc)

    if now.tzinfo is not None:
        now = now.astimezone(datetime.timezone.utc)

    return now.strftime("%Y-%m")


def _invalidate_module_cache(guild_id):
    state.module_enabled_cache.pop(guild_id, None)
    state.module_mode_cache.pop(guild_id, None)


def get_guild_module_state(guild_id):
    if guild_id is None:
        return None

    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, mode, preset_version, updated_at, updated_by "
        "FROM guild_module_state WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return None

    return GuildModuleState(
        guild_id=row[0],
        mode=row[1],
        preset_version=row[2],
        updated_at=row[3],
        updated_by=row[4],
    )


def get_guild_modules(guild_id):
    """module_id -> enabled for every row stored for this guild."""
    if guild_id is None:
        return {}

    conn = db_connect()
    rows = conn.execute(
        "SELECT module_id, enabled FROM guild_modules WHERE guild_id = ?",
        (guild_id,),
    ).fetchall()
    conn.close()
    return {module_id: bool(enabled) for module_id, enabled in rows}


def ensure_guild_module_state(
    guild_id,
    mode="unconfigured",
    modules=None,
    preset_version=1,
    updated_by=None,
):
    """Create the guild's module row once; never overwrite an existing mode."""
    if guild_id is None:
        return None

    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_module_state "
        "(guild_id, mode, preset_version, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id) DO NOTHING",
        (guild_id, mode, preset_version, now, updated_by),
    )

    for module_id in modules or ():
        conn.execute(
            "INSERT INTO guild_modules "
            "(guild_id, module_id, enabled, updated_at, updated_by) "
            "VALUES (?, ?, 1, ?, ?) "
            "ON CONFLICT(guild_id, module_id) DO UPDATE SET "
            "enabled = 1, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (guild_id, module_id, now, updated_by),
        )

    conn.commit()
    conn.close()
    _invalidate_module_cache(guild_id)
    return get_guild_module_state(guild_id)


def set_guild_mode(
    guild_id,
    mode,
    modules,
    preset_version=1,
    updated_by=None,
):
    """Store a mode and its enabled modules without deleting any rows."""
    now = datetime.datetime.now(_config.IST).isoformat()
    enabled = set(modules or ())
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_module_state "
        "(guild_id, mode, preset_version, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET "
        "mode = excluded.mode, "
        "preset_version = excluded.preset_version, "
        "updated_at = excluded.updated_at, "
        "updated_by = excluded.updated_by",
        (guild_id, mode, preset_version, now, updated_by),
    )
    conn.execute(
        "UPDATE guild_modules SET enabled = 0, updated_at = ?, updated_by = ? "
        "WHERE guild_id = ?",
        (now, updated_by, guild_id),
    )

    for module_id in sorted(enabled):
        conn.execute(
            "INSERT INTO guild_modules "
            "(guild_id, module_id, enabled, updated_at, updated_by) "
            "VALUES (?, ?, 1, ?, ?) "
            "ON CONFLICT(guild_id, module_id) DO UPDATE SET "
            "enabled = 1, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (guild_id, module_id, now, updated_by),
        )

    conn.commit()
    conn.close()
    _invalidate_module_cache(guild_id)


_UNSET_CAP = object()


def _invalidate_entitlement_cache(guild_id):
    state.guild_entitlement_cache.pop(guild_id, None)


def _entitlement_row_cached(guild_id):
    """Raw entitlement row; a sentinel keeps a cached None a cache hit."""
    cached = state.guild_entitlement_cache.get(guild_id, _UNSET_CAP)

    if cached is not _UNSET_CAP:
        return cached

    row = get_guild_entitlement_row(guild_id)
    state.guild_entitlement_cache[guild_id] = row
    return row


def _monthly_caps_for(guild_id, tier, row):
    """Stored caps win once configured; otherwise use the plan defaults."""
    if guild_id is None:
        return {"requests": None, "tokens": None}

    if row is not None and row.get("caps_version", 0) >= 1:
        return {
            "requests": row.get("ai_monthly_requests_cap"),
            "tokens": row.get("ai_monthly_tokens_cap"),
        }

    return _config.plan_caps(tier)


def get_guild_entitlement_row(guild_id):
    if guild_id is None:
        return None

    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, plan, ai_monthly_requests_cap, "
        "ai_monthly_tokens_cap, updated_at, caps_version "
        "FROM guild_entitlements WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return None

    return {
        "guild_id": row[0],
        "plan": row[1],
        "ai_monthly_requests_cap": row[2],
        "ai_monthly_tokens_cap": row[3],
        "updated_at": row[4],
        "caps_version": row[5],
    }


def ensure_guild_entitlement(guild_id, plan=None):
    """Create the guild's entitlement row with plan-default caps."""
    if guild_id is None:
        return None

    if plan is None:
        plan = (
            "pro"
            if guild_id in _config.PRO_GUILD_IDS
            else _config.DEFAULT_TIER
        )

    caps = _config.plan_caps(plan)
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_entitlements "
        "(guild_id, plan, ai_monthly_requests_cap, "
        "ai_monthly_tokens_cap, updated_at, caps_version) "
        "VALUES (?, ?, ?, ?, ?, 1) "
        "ON CONFLICT(guild_id) DO NOTHING",
        (guild_id, plan, caps["requests"], caps["tokens"], now),
    )
    conn.commit()
    conn.close()
    _invalidate_entitlement_cache(guild_id)
    return get_guild_entitlement_row(guild_id)


def set_guild_entitlement(
    guild_id,
    plan,
    requests_cap=_UNSET_CAP,
    tokens_cap=_UNSET_CAP,
):
    """Store a plan and caps; omitted caps use defaults, None means uncapped."""
    plan = (plan or "").strip().lower()

    if plan not in _config.PLAN_TIERS:
        raise ValueError(f"unknown plan: {plan}")

    defaults = _config.plan_caps(plan)

    if requests_cap is _UNSET_CAP:
        requests_cap = defaults["requests"]

    if tokens_cap is _UNSET_CAP:
        tokens_cap = defaults["tokens"]

    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_entitlements "
        "(guild_id, plan, ai_monthly_requests_cap, "
        "ai_monthly_tokens_cap, updated_at, caps_version) "
        "VALUES (?, ?, ?, ?, ?, 1) "
        "ON CONFLICT(guild_id) DO UPDATE SET "
        "plan = excluded.plan, "
        "ai_monthly_requests_cap = excluded.ai_monthly_requests_cap, "
        "ai_monthly_tokens_cap = excluded.ai_monthly_tokens_cap, "
        "updated_at = excluded.updated_at, "
        "caps_version = 1",
        (guild_id, plan, requests_cap, tokens_cap, now),
    )
    conn.commit()
    conn.close()
    _invalidate_entitlement_cache(guild_id)
    return get_guild_entitlement_row(guild_id)


def backfill_entitlement_caps(conn=None):
    """Materialize plan caps for rows created before caps_version existed."""
    owns_connection = conn is None
    conn = conn or db_connect()
    rows = conn.execute(
        "SELECT guild_id, plan FROM guild_entitlements WHERE caps_version = 0"
    ).fetchall()

    for guild_id, plan in rows:
        plan = (plan or "").strip().lower()
        caps = _config.plan_caps(
            plan if plan in _config.PLAN_TIERS else _config.DEFAULT_TIER
        )
        conn.execute(
            "UPDATE guild_entitlements SET ai_monthly_requests_cap = ?, "
            "ai_monthly_tokens_cap = ?, caps_version = 1 "
            "WHERE guild_id = ?",
            (caps["requests"], caps["tokens"], guild_id),
        )
        _invalidate_entitlement_cache(guild_id)

    if rows and owns_connection:
        conn.commit()

    if owns_connection:
        conn.close()

    return len(rows)


def get_guild_usage_monthly(guild_id, period=None):
    period = period or usage_period()
    conn = db_connect()
    rows = conn.execute(
        "SELECT feature, requests, input_tokens, output_tokens "
        "FROM guild_usage_monthly WHERE guild_id = ? AND period = ?",
        (guild_id, period),
    ).fetchall()
    conn.close()
    return {
        feature: {
            "requests": requests,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        for feature, requests, input_tokens, output_tokens in rows
    }


def list_guild_entitlements(plan=None):
    """Stored entitlement rows, optionally filtered by stored plan."""
    sql = (
        "SELECT guild_id, plan, ai_monthly_requests_cap, "
        "ai_monthly_tokens_cap, updated_at "
        "FROM guild_entitlements"
    )
    params = []

    if plan:
        sql += " WHERE plan = ?"
        params.append(plan)

    sql += (
        " ORDER BY CASE plan "
        "WHEN 'white_label' THEN 0 WHEN 'pro' THEN 1 ELSE 2 END, guild_id"
    )
    conn = db_connect()
    rows = conn.execute(sql, tuple(params)).fetchall()
    conn.close()
    return [
        {
            "guild_id": row[0],
            "plan": row[1],
            "ai_monthly_requests_cap": row[2],
            "ai_monthly_tokens_cap": row[3],
            "updated_at": row[4],
        }
        for row in rows
    ]


def top_guild_usage(period=None, limit=20):
    """Top guilds by requests and total tokens for one UTC month."""
    period = period or usage_period()
    limit = max(1, int(limit or 20))
    conn = db_connect()
    rows = conn.execute(
        "SELECT guild_id, SUM(requests) AS requests, "
        "SUM(input_tokens + output_tokens) AS tokens "
        "FROM guild_usage_monthly WHERE period = ? "
        "GROUP BY guild_id "
        "ORDER BY requests DESC, tokens DESC, guild_id ASC LIMIT ?",
        (period, limit),
    ).fetchall()
    conn.close()
    return [
        {
            "guild_id": guild_id,
            "requests": requests or 0,
            "tokens": tokens or 0,
        }
        for guild_id, requests, tokens in rows
    ]


def increment_guild_usage(
    guild_id,
    feature,
    requests=0,
    input_tokens=0,
    output_tokens=0,
    period=None,
):
    """Add usage for one feature and month; returns the updated row."""
    period = period or usage_period()
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_usage_monthly "
        "(guild_id, period, feature, requests, input_tokens, "
        "output_tokens, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id, period, feature) DO UPDATE SET "
        "requests = requests + excluded.requests, "
        "input_tokens = input_tokens + excluded.input_tokens, "
        "output_tokens = output_tokens + excluded.output_tokens, "
        "updated_at = excluded.updated_at",
        (
            guild_id,
            period,
            feature,
            requests,
            input_tokens,
            output_tokens,
            now,
        ),
    )
    conn.commit()
    conn.close()
    return get_guild_usage_monthly(guild_id, period).get(
        feature,
        {"requests": 0, "input_tokens": 0, "output_tokens": 0},
    )


def _init_db_sync():
    conn = db_connect()
    cursor = conn.cursor()

    # WAL: readers aur writer ek dusre ko block na karein.
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS study_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            duration REAL,
            session_date TEXT,
            guild_id INTEGER
        )
    """)

    # Purani study_sessions table me guild_id add karo (migration).
    # Purani rows ka guild_id NULL rahega; leaderboard unhe sirf tab
    # count karta hai jab user us server ka current member ho.
    cursor.execute("PRAGMA table_info(study_sessions)")
    study_columns = {row[1] for row in cursor.fetchall()}

    if "guild_id" not in study_columns:
        cursor.execute(
            "ALTER TABLE study_sessions ADD COLUMN guild_id INTEGER"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            task_name TEXT,
            time TEXT,
            is_done INTEGER
        )
    """)

    # Purani daily_tasks table me per-guild ownership aur reminder tracking.
    cursor.execute("PRAGMA table_info(daily_tasks)")
    task_columns = {row[1] for row in cursor.fetchall()}

    if "guild_id" not in task_columns:
        cursor.execute("ALTER TABLE daily_tasks ADD COLUMN guild_id INTEGER")

    if "last_reminded_date" not in task_columns:
        cursor.execute(
            "ALTER TABLE daily_tasks ADD COLUMN last_reminded_date TEXT"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_configs (
            guild_id INTEGER PRIMARY KEY,
            notification_channel_id INTEGER,
            temp_hub_id INTEGER,
            ignored_voice_ids TEXT NOT NULL DEFAULT '[]',
            presence_voice_ids TEXT NOT NULL DEFAULT '{}',
            chat_channel_ids TEXT NOT NULL DEFAULT '[]',
            reminder_mode TEXT NOT NULL DEFAULT 'once',
            premium INTEGER NOT NULL DEFAULT 0,
            onboarding_chat_channel_id INTEGER,
            onboarding_announce_channel_id INTEGER,
            onboarding_enabled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        )
    """)

    # Tier/expiry columns: existing DBs keep their rows and legacy premium flag.
    cursor.execute("PRAGMA table_info(guild_configs)")
    guild_columns = {row[1] for row in cursor.fetchall()}

    if "plan_tier" not in guild_columns:
        cursor.execute(
            "ALTER TABLE guild_configs ADD COLUMN "
            "plan_tier TEXT NOT NULL DEFAULT 'free'"
        )
        cursor.execute(
            "UPDATE guild_configs SET plan_tier = 'pro' WHERE premium = 1"
        )

    if "premium_until" not in guild_columns:
        cursor.execute(
            "ALTER TABLE guild_configs ADD COLUMN premium_until TEXT"
        )

    if "onboarding_chat_channel_id" not in guild_columns:
        cursor.execute(
            "ALTER TABLE guild_configs ADD COLUMN "
            "onboarding_chat_channel_id INTEGER"
        )

    if "onboarding_announce_channel_id" not in guild_columns:
        cursor.execute(
            "ALTER TABLE guild_configs ADD COLUMN "
            "onboarding_announce_channel_id INTEGER"
        )

    if "onboarding_enabled" not in guild_columns:
        cursor.execute(
            "ALTER TABLE guild_configs ADD COLUMN "
            "onboarding_enabled INTEGER NOT NULL DEFAULT 0"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS live_sessions (
            user_id INTEGER PRIMARY KEY,
            start_time TEXT,
            mode TEXT NOT NULL DEFAULT 'cam',
            channel_id INTEGER,
            accumulated_seconds REAL NOT NULL DEFAULT 0,
            resumed_at TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS temp_channels (
            channel_id INTEGER PRIMARY KEY,
            owner_id INTEGER,
            created_at TEXT
        )
    """)

    # Persisted first-join ping state: one row means this VC already announced
    # its current occupancy, so a restart/reconnect must not ping again.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS vc_notifications (
            channel_id INTEGER PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            notifier_id INTEGER,
            notified_at TEXT,
            updated_at TEXT
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_vc_notifications_guild "
        "ON vc_notifications(guild_id)"
    )

    # Per-guild, per-user friend pings: watchers opt in to being pinged when
    # their friend joins an eligible study VC.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS vc_friends (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            friend_id INTEGER NOT NULL,
            created_at TEXT,
            PRIMARY KEY (guild_id, user_id, friend_id)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_vc_friends_guild_friend "
        "ON vc_friends(guild_id, friend_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS vc_friend_messages (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            template TEXT NOT NULL,
            updated_at TEXT,
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    # Per-member onboarding threads: one private chat thread with the team and
    # one read-only bot-announcement thread.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS onboarding_threads (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            chat_thread_id INTEGER,
            announce_thread_id INTEGER,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (guild_id, user_id)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_onboarding_announce_thread "
        "ON onboarding_threads(announce_thread_id)"
    )

    # Persistent user timers ("remind me in 45m"). Statuses: pending,
    # sent (claimed for delivery), failed, cancelled.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS task_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            task_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            due_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_reminders_due "
        "ON task_reminders(status, due_at)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_usage (
            user_id INTEGER NOT NULL,
            usage_date TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, usage_date)
        )
    """)

    # Generic per-feature quota counters; ai_usage stays for compatibility.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS feature_usage (
            scope_type TEXT NOT NULL,
            scope_id INTEGER NOT NULL,
            feature TEXT NOT NULL,
            usage_date TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (scope_type, scope_id, feature, usage_date)
        )
    """)

    # --- MODULE PLATFORM ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_module_state (
            guild_id INTEGER PRIMARY KEY,
            mode TEXT NOT NULL DEFAULT 'unconfigured',
            preset_version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL,
            updated_by INTEGER
        )
    """)

    # Enablement only: rows are never deleted, so mode switches and toggles
    # preserve the guild's data and history.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_modules (
            guild_id INTEGER NOT NULL,
            module_id TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            updated_by INTEGER,
            PRIMARY KEY (guild_id, module_id)
        )
    """)

    # --- COMMUNITY LEVELS ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_level_users (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            xp INTEGER NOT NULL DEFAULT 0,
            level INTEGER NOT NULL DEFAULT 0,
            messages INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_level_users_board "
        "ON guild_level_users (guild_id, xp DESC, user_id ASC)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_level_settings (
            guild_id INTEGER PRIMARY KEY,
            announce_channel_id INTEGER,
            announce_enabled INTEGER NOT NULL DEFAULT 1,
            ignored_channel_ids TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_level_rewards (
            guild_id INTEGER NOT NULL,
            level INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, level, role_id)
        )
    """)

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_level_rewards_level "
        "ON guild_level_rewards (guild_id, level)"
    )

    # --- COMMUNITY MODERATION ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_mod_settings (
            guild_id INTEGER PRIMARY KEY,
            mod_log_channel_id INTEGER,
            honeypot_channel_id INTEGER,
            invite_guard_enabled INTEGER NOT NULL DEFAULT 0,
            link_guard_enabled INTEGER NOT NULL DEFAULT 0,
            spam_guard_enabled INTEGER NOT NULL DEFAULT 0,
            auto_timeout_threshold INTEGER,
            updated_at TEXT NOT NULL
        )
    """)

    # Honeypot migration: existing guilds start with no trap channel.
    cursor.execute("PRAGMA table_info(guild_mod_settings)")
    mod_columns = {row[1] for row in cursor.fetchall()}

    if "honeypot_channel_id" not in mod_columns:
        cursor.execute(
            "ALTER TABLE guild_mod_settings ADD COLUMN "
            "honeypot_channel_id INTEGER"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_mod_warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_mod_warnings_user "
        "ON guild_mod_warnings (guild_id, user_id, id DESC)"
    )

    # --- COMMUNITY TICKETS ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_settings (
            guild_id INTEGER PRIMARY KEY,
            category_id INTEGER,
            support_role_id INTEGER,
            log_channel_id INTEGER,
            ticket_counter INTEGER NOT NULL DEFAULT 0,
            max_open_per_user INTEGER DEFAULT 1,
            dm_transcripts INTEGER DEFAULT 1,
            updated_at TEXT NOT NULL
        )
    """)

    cursor.execute("PRAGMA table_info(ticket_settings)")
    ticket_settings_columns = {row[1] for row in cursor.fetchall()}

    if "max_open_per_user" not in ticket_settings_columns:
        cursor.execute(
            "ALTER TABLE ticket_settings ADD COLUMN "
            "max_open_per_user INTEGER DEFAULT 1"
        )

    if "dm_transcripts" not in ticket_settings_columns:
        cursor.execute(
            "ALTER TABLE ticket_settings ADD COLUMN "
            "dm_transcripts INTEGER DEFAULT 1"
        )

    # Step 5: Pro customization, ratings, auto-close, and AI triage settings.
    ticket_settings_migrations = (
        ("embed_color", "INTEGER"),
        ("welcome_message", "TEXT"),
        ("footer_text", "TEXT"),
        ("auto_close_hours", "INTEGER DEFAULT 0"),
        ("auto_close_warn_hours", "INTEGER DEFAULT 0"),
        ("enable_ratings", "INTEGER DEFAULT 1"),
        ("auto_triage_enabled", "INTEGER DEFAULT 0"),
    )

    for column_name, column_definition in ticket_settings_migrations:
        if column_name not in ticket_settings_columns:
            cursor.execute(
                f"ALTER TABLE ticket_settings ADD COLUMN "
                f"{column_name} {column_definition}"
            )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_panels (
            panel_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            button_label TEXT NOT NULL,
            created_by INTEGER,
            created_at TEXT NOT NULL,
            panel_style TEXT DEFAULT 'button'
        )
    """)
    cursor.execute("PRAGMA table_info(ticket_panels)")
    ticket_panel_columns = {row[1] for row in cursor.fetchall()}

    if "panel_style" not in ticket_panel_columns:
        cursor.execute(
            "ALTER TABLE ticket_panels ADD COLUMN "
            "panel_style TEXT DEFAULT 'button'"
        )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ticket_panels_guild "
        "ON ticket_panels(guild_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_panel_categories (
            category_entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
            panel_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            label TEXT NOT NULL,
            description TEXT,
            emoji TEXT,
            target_category_id INTEGER,
            support_role_id INTEGER,
            channel_prefix TEXT DEFAULT 'ticket',
            enable_modal INTEGER DEFAULT 1,
            subject_label TEXT DEFAULT 'Subject',
            details_label TEXT DEFAULT 'Details',
            sort_order INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ticket_panel_categories_panel "
        "ON ticket_panel_categories(panel_id, sort_order, category_entry_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            ticket_number INTEGER NOT NULL,
            channel_id INTEGER NOT NULL UNIQUE,
            panel_id INTEGER,
            opener_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed')),
            created_at TEXT NOT NULL,
            closed_at TEXT,
            closed_by INTEGER,
            claimed_by INTEGER,
            claimed_at TEXT,
            category_label TEXT,
            subject TEXT,
            details TEXT,
            support_role_id INTEGER
        )
    """)

    cursor.execute("PRAGMA table_info(tickets)")
    ticket_columns = {row[1] for row in cursor.fetchall()}

    if "claimed_by" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN claimed_by INTEGER"
        )

    if "claimed_at" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN claimed_at TEXT"
        )

    if "category_label" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN category_label TEXT"
        )

    if "subject" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN subject TEXT"
        )

    if "details" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN details TEXT"
        )

    if "support_role_id" not in ticket_columns:
        cursor.execute(
            "ALTER TABLE tickets ADD COLUMN support_role_id INTEGER"
        )

    # Step 5: activity tracking, auto-close warnings, and close ratings.
    ticket_column_migrations = (
        ("last_activity_at", "TEXT"),
        ("inactivity_warned_at", "TEXT"),
        ("rating", "INTEGER"),
        ("rating_feedback", "TEXT"),
        ("rated_at", "TEXT"),
    )

    for column_name, column_definition in ticket_column_migrations:
        if column_name not in ticket_columns:
            cursor.execute(
                f"ALTER TABLE tickets ADD COLUMN "
                f"{column_name} {column_definition}"
            )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_tickets_guild_status "
        "ON tickets(guild_id, status)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_snippets (
            snippet_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            content TEXT NOT NULL,
            created_by INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (guild_id, name)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ticket_snippets_guild "
        "ON ticket_snippets(guild_id, name)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_blacklist (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            reason TEXT,
            added_by INTEGER,
            added_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_transcripts (
            transcript_id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_count INTEGER NOT NULL,
            truncated INTEGER DEFAULT 0,
            generated_by INTEGER,
            trigger_type TEXT NOT NULL,
            log_channel_id INTEGER,
            log_message_id INTEGER,
            dm_sent INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ticket_transcripts_ticket_created "
        "ON ticket_transcripts(ticket_id, created_at)"
    )

    # --- COMMUNITY APPLICATIONS ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS application_forms (
            form_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            slug TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            panel_channel_id INTEGER,
            panel_message_id INTEGER,
            review_channel_id INTEGER,
            reviewer_role_id INTEGER,
            accept_role_id INTEGER,
            remove_role_id INTEGER,
            required_role_id INTEGER,
            min_account_days INTEGER DEFAULT 0,
            cooldown_hours INTEGER DEFAULT 0,
            button_label TEXT DEFAULT 'Apply',
            button_emoji TEXT,
            is_open INTEGER DEFAULT 1,
            created_by INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            verification_mode INTEGER NOT NULL DEFAULT 0,
            account_age_warning_days INTEGER NOT NULL DEFAULT 0,
            UNIQUE (guild_id, slug)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_application_forms_guild_slug "
        "ON application_forms(guild_id, slug)"
    )

    cursor.execute("PRAGMA table_info(application_forms)")
    application_form_columns = {row[1] for row in cursor.fetchall()}
    if "verification_mode" not in application_form_columns:
        cursor.execute(
            "ALTER TABLE application_forms ADD COLUMN "
            "verification_mode INTEGER NOT NULL DEFAULT 0"
        )
    if "account_age_warning_days" not in application_form_columns:
        cursor.execute(
            "ALTER TABLE application_forms ADD COLUMN "
            "account_age_warning_days INTEGER NOT NULL DEFAULT 0"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS application_questions (
            question_id INTEGER PRIMARY KEY AUTOINCREMENT,
            form_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            prompt TEXT NOT NULL,
            field_type TEXT NOT NULL,
            options_json TEXT,
            is_required INTEGER DEFAULT 1,
            placeholder TEXT,
            max_length INTEGER,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_application_questions_form_position "
        "ON application_questions(form_id, position)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS application_submissions (
            submission_id INTEGER PRIMARY KEY AUTOINCREMENT,
            form_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            applicant_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            review_channel_id INTEGER,
            review_message_id INTEGER,
            reviewer_id INTEGER,
            review_reason TEXT,
            interview_ticket_id INTEGER,
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_application_submissions_lookup "
        "ON application_submissions"
        "(guild_id, form_id, applicant_id, status)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS application_answers (
            answer_id INTEGER PRIMARY KEY AUTOINCREMENT,
            submission_id INTEGER NOT NULL,
            question_id INTEGER,
            question_snapshot TEXT NOT NULL,
            answer_text TEXT,
            position INTEGER NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_application_answers_submission "
        "ON application_answers(submission_id, position)"
    )

    # --- COMMUNITY VERIFICATION ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_verification_config (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            mode TEXT NOT NULL DEFAULT 'button',
            verified_role_id INTEGER,
            unverified_role_id INTEGER,
            channel_id INTEGER,
            panel_message_id INTEGER,
            log_channel_id INTEGER,
            min_account_age_days INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            cooldown_seconds INTEGER NOT NULL DEFAULT 60,
            keyword_digest TEXT,
            panel_title TEXT,
            panel_description TEXT,
            button_label TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_verification_autokick_config (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            timeout_minutes INTEGER NOT NULL DEFAULT 1440,
            warn_before_minutes INTEGER NOT NULL DEFAULT 0,
            dm_on_kick INTEGER NOT NULL DEFAULT 1,
            exempt_role_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS verification_autokick_timers (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            joined_at REAL NOT NULL,
            warn_at REAL,
            kick_at REAL NOT NULL,
            warned_at REAL,
            PRIMARY KEY (guild_id, user_id)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_verification_autokick_kick "
        "ON verification_autokick_timers(kick_at)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_verification_autokick_warn "
        "ON verification_autokick_timers(warned_at, warn_at)"
    )

    # --- STUDY MILESTONES ---
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_study_sessions_user_guild "
        "ON study_sessions(user_id, guild_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_study_milestones (
            guild_id INTEGER NOT NULL,
            hours INTEGER NOT NULL CHECK (hours BETWEEN 1 AND 10000),
            role_id INTEGER NOT NULL CHECK (role_id > 0),
            basis TEXT NOT NULL DEFAULT 'server'
                CHECK (basis IN (
                    'today', 'past_7_days', 'past_30_days',
                    'total_lifetime', 'server'
                )),
            created_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, hours, role_id)
        )
    """)

    # Existing milestone rows keep their historical server-study behaviour.
    cursor.execute("PRAGMA table_info(guild_study_milestones)")
    milestone_columns = {row[1] for row in cursor.fetchall()}
    if "basis" not in milestone_columns:
        cursor.execute(
            "ALTER TABLE guild_study_milestones ADD COLUMN basis TEXT NOT NULL "
            "DEFAULT 'server' CHECK (basis IN ("
            "'today', 'past_7_days', 'past_30_days', "
            "'total_lifetime', 'server'))"
        )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_study_milestone_cycles (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            basis TEXT NOT NULL CHECK (basis IN (
                'today', 'past_7_days', 'past_30_days'
            )),
            assigned_at REAL NOT NULL,
            next_change_at REAL NOT NULL,
            PRIMARY KEY (guild_id, user_id, basis)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_study_milestone_cycles_due "
        "ON guild_study_milestone_cycles(next_change_at)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_study_milestone_role_state (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            hours INTEGER NOT NULL CHECK (hours BETWEEN 1 AND 10000),
            role_id INTEGER NOT NULL CHECK (role_id > 0),
            basis TEXT NOT NULL CHECK (basis IN (
                'today', 'past_7_days', 'past_30_days'
            )),
            PRIMARY KEY (guild_id, user_id, hours, role_id)
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_study_milestone_role_state_basis "
        "ON guild_study_milestone_role_state(guild_id, user_id, basis)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_study_milestone_settings (
            guild_id INTEGER PRIMARY KEY,
            announce_channel_id INTEGER,
            announce_enabled INTEGER NOT NULL DEFAULT 1,
            stack_roles INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_study_milestone_awards (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            hours INTEGER NOT NULL CHECK (hours BETWEEN 1 AND 10000),
            role_id INTEGER NOT NULL CHECK (role_id > 0),
            awarded_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id, hours, role_id)
        )
    """)

    # --- COMMUNITY WELCOME ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_welcome_settings (
            guild_id INTEGER NOT NULL,
            event TEXT NOT NULL CHECK (event IN ('welcome', 'leave')),
            channel_id INTEGER,
            enabled INTEGER NOT NULL DEFAULT 1,
            message_template TEXT,
            embed_enabled INTEGER NOT NULL DEFAULT 0,
            embed_title TEXT,
            embed_description TEXT,
            embed_color INTEGER,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, event)
        )
    """)

    # --- COMMUNITY AUTO ROLES ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_auto_roles_settings (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_auto_roles (
            guild_id INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            target TEXT NOT NULL CHECK (target IN ('human', 'bot')),
            created_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, role_id, target)
        )
    """)

    # --- COMMUNITY SELF ROLES ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_selfrole_panels (
            panel_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER,
            message_ids_json TEXT NOT NULL DEFAULT '[]',
            render_mode TEXT,
            title TEXT NOT NULL,
            description TEXT,
            color INTEGER,
            footer_text TEXT,
            show_overview INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_selfrole_menus (
            menu_id INTEGER PRIMARY KEY AUTOINCREMENT,
            panel_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            placeholder TEXT,
            mode TEXT NOT NULL DEFAULT 'toggle' CHECK (mode IN ('toggle', 'single')),
            min_values INTEGER NOT NULL DEFAULT 0,
            max_values INTEGER,
            position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            display TEXT NOT NULL DEFAULT 'dropdown',
            show_counts INTEGER NOT NULL DEFAULT 0
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_selfrole_options (
            option_id INTEGER PRIMARY KEY AUTOINCREMENT,
            menu_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            label TEXT NOT NULL,
            emoji TEXT,
            description TEXT,
            position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE (menu_id, role_id)
            UNIQUE (menu_id, role_id)
        )
    """)

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_selfrole_panels_guild "
        "ON guild_selfrole_panels(guild_id)"
    )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_selfrole_menus_panel "
        "ON guild_selfrole_menus(panel_id, position)"
    )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_selfrole_options_menu "
        "ON guild_selfrole_options(menu_id, position)"
    )

    cursor.execute("PRAGMA table_info(guild_selfrole_menus)")
    selfrole_menu_columns = {row[1] for row in cursor.fetchall()}
    if "display" not in selfrole_menu_columns:
        cursor.execute(
            "ALTER TABLE guild_selfrole_menus ADD COLUMN "
            "display TEXT NOT NULL DEFAULT 'dropdown'"
        )
    if "show_counts" not in selfrole_menu_columns:
        cursor.execute(
            "ALTER TABLE guild_selfrole_menus ADD COLUMN "
            "show_counts INTEGER NOT NULL DEFAULT 0"
        )

    # --- REACTION ROLES ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_reaction_roles (
            reaction_role_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            emoji_key TEXT NOT NULL,
            emoji TEXT NOT NULL,
            role_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (guild_id, message_id, emoji_key)
        )
    """)

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_reaction_roles_message "
        "ON guild_reaction_roles(guild_id, message_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_usage_monthly (
            guild_id INTEGER NOT NULL,
            period TEXT NOT NULL,
            feature TEXT NOT NULL,
            requests INTEGER NOT NULL DEFAULT 0,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, period, feature)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS guild_entitlements (
            guild_id INTEGER PRIMARY KEY,
            plan TEXT NOT NULL DEFAULT 'free',
            ai_monthly_requests_cap INTEGER,
            ai_monthly_tokens_cap INTEGER,
            updated_at TEXT NOT NULL,
            caps_version INTEGER NOT NULL DEFAULT 0
        )
    """)

    # Phase 14 migration: rows seeded before caps_version existed inherit their
    # plan's caps once. Explicitly configured caps (version 1) are untouched.
    cursor.execute("PRAGMA table_info(guild_entitlements)")
    entitlement_columns = {row[1] for row in cursor.fetchall()}

    if "caps_version" not in entitlement_columns:
        cursor.execute(
            "ALTER TABLE guild_entitlements ADD COLUMN "
            "caps_version INTEGER NOT NULL DEFAULT 0"
        )

    backfill_entitlement_caps(cursor)

    # --- PER-GUILD KNOWLEDGE BASE (strictly tenant-scoped) ---
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS kb_documents (
            doc_id TEXT PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            source_ref TEXT,
            content_hash TEXT NOT NULL,
            doc_version INTEGER NOT NULL DEFAULT 1,
            parser_version TEXT NOT NULL,
            uploader_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_documents_guild "
        "ON kb_documents(guild_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS kb_chunks (
            chunk_id TEXT PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            doc_id TEXT NOT NULL,
            seq_idx INTEGER NOT NULL,
            occurrence_idx INTEGER NOT NULL,
            text_hash TEXT NOT NULL,
            text TEXT NOT NULL,
            normalized_text TEXT NOT NULL,
            char_start INTEGER NOT NULL,
            char_end INTEGER NOT NULL,
            embed_input_hash TEXT NOT NULL,
            embed_model_revision TEXT NOT NULL,
            embedding BLOB NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_chunks_guild_doc "
        "ON kb_chunks(guild_id, doc_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_chunks_guild "
        "ON kb_chunks(guild_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS kb_embedding_cache (
            cache_key TEXT PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            embedding BLOB NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_embed_cache_guild "
        "ON kb_embedding_cache(guild_id)"
    )

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS kb_query_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            outcome TEXT NOT NULL,
            latency_ms INTEGER NOT NULL,
            chunk_ids TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    # Purani live_sessions table me naye columns add karo (migration).
    cursor.execute("PRAGMA table_info(live_sessions)")
    live_columns = {row[1] for row in cursor.fetchall()}

    if "mode" not in live_columns:
        cursor.execute(
            "ALTER TABLE live_sessions ADD COLUMN mode TEXT NOT NULL DEFAULT 'cam'"
        )

    if "channel_id" not in live_columns:
        cursor.execute(
            "ALTER TABLE live_sessions ADD COLUMN channel_id INTEGER"
        )

    if "accumulated_seconds" not in live_columns:
        cursor.execute(
            "ALTER TABLE live_sessions ADD COLUMN "
            "accumulated_seconds REAL NOT NULL DEFAULT 0"
        )

    if "resumed_at" not in live_columns:
        cursor.execute(
            "ALTER TABLE live_sessions ADD COLUMN resumed_at TEXT"
        )
        # Purani running sessions ka time na khoye: unhe resumed state do.
        cursor.execute(
            "UPDATE live_sessions SET resumed_at = start_time "
            "WHERE resumed_at IS NULL"
        )

    conn.commit()

    cursor.execute("SELECT channel_id FROM temp_channels")
    state.temp_channel_ids.update(row[0] for row in cursor.fetchall())

    # StudyWithUs jaise permanent presence VCs aur ignored VCs kabhi
    # auto-delete na hon. Config DB se padho, kyunki ab ye per-guild hai.
    reserved_voice_ids = set()

    for ignored_raw, presence_raw in cursor.execute(
        "SELECT ignored_voice_ids, presence_voice_ids FROM guild_configs"
    ):
        reserved_voice_ids.update(_json_id_list(ignored_raw))
        reserved_voice_ids.update(_json_presence_map(presence_raw))

    state.temp_channel_ids.difference_update(reserved_voice_ids)

    conn.close()


_init_db_sync()


def _start_live_session_sync(
    user_id: int,
    mode: str = "cam",
    channel_id: int = None,
):
    conn = db_connect()
    c = conn.cursor()
    now_str = datetime.datetime.now(_config.IST).isoformat()

    c.execute(
        "INSERT OR REPLACE INTO live_sessions "
        "(user_id, start_time, mode, channel_id, accumulated_seconds, resumed_at) "
        "VALUES (?, ?, ?, ?, 0, ?)",
        (user_id, now_str, mode, channel_id, now_str),
    )

    conn.commit()
    conn.close()


async def start_live_session(
    user_id: int,
    mode: str = "cam",
    channel_id: int = None,
):
    await asyncio.to_thread(
        _start_live_session_sync, user_id, mode, channel_id
    )


def _get_live_session_sync(user_id: int):
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "SELECT start_time, mode, channel_id, accumulated_seconds, resumed_at "
        "FROM live_sessions WHERE user_id = ?",
        (user_id,),
    )
    row = c.fetchone()

    conn.close()
    return row


async def get_live_session(user_id: int):
    return await asyncio.to_thread(_get_live_session_sync, user_id)


def _set_live_session_mode_sync(
    user_id: int,
    mode: str,
    channel_id: int = None,
) -> int:
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "UPDATE live_sessions SET mode = ?, channel_id = ? WHERE user_id = ?",
        (mode, channel_id, user_id),
    )
    updated = c.rowcount

    conn.commit()
    conn.close()
    return updated


async def set_live_session_mode(
    user_id: int,
    mode: str,
    channel_id: int = None,
):
    return await asyncio.to_thread(
        _set_live_session_mode_sync, user_id, mode, channel_id
    )


def _pause_live_session_sync(user_id: int) -> bool:
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "SELECT accumulated_seconds, resumed_at FROM live_sessions "
        "WHERE user_id = ?",
        (user_id,),
    )
    row = c.fetchone()

    if row is None or row[1] is None:
        conn.close()
        return False

    accumulated = row[0] or 0.0
    resumed = datetime.datetime.fromisoformat(row[1])
    accumulated += (
        datetime.datetime.now(_config.IST) - resumed
    ).total_seconds()

    c.execute(
        "UPDATE live_sessions SET accumulated_seconds = ?, resumed_at = NULL "
        "WHERE user_id = ?",
        (accumulated, user_id),
    )

    conn.commit()
    conn.close()
    return True


async def pause_live_session(user_id: int):
    return await asyncio.to_thread(_pause_live_session_sync, user_id)


def _resume_live_session_sync(user_id: int) -> bool:
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "SELECT resumed_at FROM live_sessions WHERE user_id = ?",
        (user_id,),
    )
    row = c.fetchone()

    if row is None:
        conn.close()
        return False

    if row[0] is None:
        c.execute(
            "UPDATE live_sessions SET resumed_at = ? WHERE user_id = ?",
            (datetime.datetime.now(_config.IST).isoformat(), user_id),
        )
        conn.commit()

    conn.close()
    return True


async def resume_live_session(user_id: int):
    return await asyncio.to_thread(_resume_live_session_sync, user_id)


def _end_live_session_sync(user_id: int):
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "SELECT mode, accumulated_seconds, resumed_at "
        "FROM live_sessions WHERE user_id = ?",
        (user_id,),
    )
    row = c.fetchone()

    if row:
        mode = row[0] or "cam"
        elapsed = row[1] or 0.0

        if row[2] is not None:
            resumed = datetime.datetime.fromisoformat(row[2])
            elapsed += (
                datetime.datetime.now(_config.IST) - resumed
            ).total_seconds()

        c.execute(
            "DELETE FROM live_sessions WHERE user_id = ?",
            (user_id,),
        )

        conn.commit()
        conn.close()
        return elapsed, mode

    conn.close()
    return 0.0, "cam"


async def end_live_session(user_id: int):
    return await asyncio.to_thread(_end_live_session_sync, user_id)


def _add_temp_channel_sync(channel_id: int, owner_id: int):
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "INSERT OR REPLACE INTO temp_channels "
        "(channel_id, owner_id, created_at) VALUES (?, ?, ?)",
        (channel_id, owner_id, datetime.datetime.now(_config.IST).isoformat()),
    )

    conn.commit()
    conn.close()


async def add_temp_channel(channel_id: int, owner_id: int):
    await asyncio.to_thread(_add_temp_channel_sync, channel_id, owner_id)


def _remove_temp_channel_sync(channel_id: int):
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "DELETE FROM temp_channels WHERE channel_id = ?",
        (channel_id,),
    )

    conn.commit()
    conn.close()


async def remove_temp_channel(channel_id: int):
    await asyncio.to_thread(_remove_temp_channel_sync, channel_id)


# --- FIRST-JOIN VC NOTIFICATION STATE ---
# Sync helpers on purpose: the leave/rejoin path must clear and claim in event
# order, otherwise a fast rejoin can see a stale row and skip its ping.
def vc_get_notification(guild_id, channel_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, channel_id, notifier_id, notified_at, updated_at "
        "FROM vc_notifications WHERE guild_id = ? AND channel_id = ?",
        (guild_id, channel_id),
    ).fetchone()
    conn.close()
    return row


def vc_claim_notification(guild_id, channel_id, notifier_id=None):
    """Record a first-join ping; False when this VC was already recorded."""
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    cursor = conn.execute(
        "INSERT OR IGNORE INTO vc_notifications "
        "(channel_id, guild_id, notifier_id, notified_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (channel_id, guild_id, notifier_id, now, now),
    )
    claimed = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return claimed


def vc_clear_notification(guild_id, channel_id):
    conn = db_connect()
    conn.execute(
        "DELETE FROM vc_notifications WHERE guild_id = ? AND channel_id = ?",
        (guild_id, channel_id),
    )
    conn.commit()
    conn.close()


def vc_reconcile_guild_notifications(guild_id, occupied_channel_ids):
    """Make a guild's rows exactly match its occupied eligible VCs."""
    occupied = sorted(set(occupied_channel_ids))
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute("DELETE FROM vc_notifications WHERE guild_id = ?", (guild_id,))

    if occupied:
        conn.executemany(
            "INSERT OR REPLACE INTO vc_notifications "
            "(channel_id, guild_id, notifier_id, notified_at, updated_at) "
            "VALUES (?, ?, NULL, NULL, ?)",
            [(channel_id, guild_id, now) for channel_id in occupied],
        )

    conn.commit()
    conn.close()


# --- VC FRIEND PINGS ---
def _add_vc_friend_sync(guild_id, user_id, friend_id):
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    cursor = conn.execute(
        "INSERT OR IGNORE INTO vc_friends "
        "(guild_id, user_id, friend_id, created_at) VALUES (?, ?, ?, ?)",
        (guild_id, user_id, friend_id, now),
    )
    added = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return added


async def add_vc_friend(guild_id: int, user_id: int, friend_id: int) -> bool:
    """Add one friend for a watcher; False when it already exists."""
    return await asyncio.to_thread(
        _add_vc_friend_sync, guild_id, user_id, friend_id
    )


def _remove_vc_friend_sync(guild_id, user_id, friend_id):
    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM vc_friends "
        "WHERE guild_id = ? AND user_id = ? AND friend_id = ?",
        (guild_id, user_id, friend_id),
    )
    removed = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return removed


async def remove_vc_friend(
    guild_id: int, user_id: int, friend_id: int
) -> bool:
    """Remove one friend; False when it was not in the watcher's list."""
    return await asyncio.to_thread(
        _remove_vc_friend_sync, guild_id, user_id, friend_id
    )


def _list_vc_friends_sync(guild_id, user_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT friend_id FROM vc_friends "
        "WHERE guild_id = ? AND user_id = ? ORDER BY created_at",
        (guild_id, user_id),
    ).fetchall()
    conn.close()
    return [row[0] for row in rows]


async def list_vc_friends(guild_id: int, user_id: int) -> list:
    return await asyncio.to_thread(
        _list_vc_friends_sync, guild_id, user_id
    )


def _get_watchers_for_friend_sync(guild_id, friend_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT f.user_id, m.template "
        "FROM vc_friends AS f "
        "LEFT JOIN vc_friend_messages AS m "
        "ON m.guild_id = f.guild_id AND m.user_id = f.user_id "
        "WHERE f.guild_id = ? AND f.friend_id = ? "
        "ORDER BY f.created_at",
        (guild_id, friend_id),
    ).fetchall()
    conn.close()
    return [(row[0], row[1]) for row in rows]


async def get_watchers_for_friend(guild_id: int, friend_id: int) -> list:
    """(watcher_user_id, custom_template) pairs for this guild only."""
    return await asyncio.to_thread(
        _get_watchers_for_friend_sync, guild_id, friend_id
    )


def _list_vc_watchers_sync(guild_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT DISTINCT user_id FROM vc_friends "
        "WHERE guild_id = ? ORDER BY user_id",
        (guild_id,),
    ).fetchall()
    conn.close()
    return [row[0] for row in rows]


async def list_vc_watchers(guild_id: int) -> list:
    """Distinct watcher user IDs that opted into friend pings in this guild."""
    return await asyncio.to_thread(_list_vc_watchers_sync, guild_id)


def _set_vc_friend_message_sync(guild_id, user_id, template):
    conn = db_connect()
    normalized = (template or "").strip()

    if not normalized or normalized.lower() in ("default", "reset"):
        conn.execute(
            "DELETE FROM vc_friend_messages "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
    else:
        now = datetime.datetime.now(_config.IST).isoformat()
        conn.execute(
            "INSERT OR REPLACE INTO vc_friend_messages "
            "(guild_id, user_id, template, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, user_id, normalized, now),
        )

    conn.commit()
    conn.close()


async def set_vc_friend_message(
    guild_id: int, user_id: int, template: str = None
) -> None:
    """Store a watcher template; None/"default"/"reset" restores default."""
    await asyncio.to_thread(
        _set_vc_friend_message_sync, guild_id, user_id, template
    )


def _get_vc_friend_message_sync(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT template FROM vc_friend_messages "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    conn.close()

    if row is None or not (row[0] or "").strip():
        return _config.VC_FRIEND_DEFAULT_TEMPLATE

    return row[0]


async def get_vc_friend_message(guild_id: int, user_id: int) -> str:
    return await asyncio.to_thread(
        _get_vc_friend_message_sync, guild_id, user_id
    )


# --- ONBOARDING THREADS ---
def _get_onboarding_thread_sync(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT chat_thread_id, announce_thread_id "
        "FROM onboarding_threads "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    conn.close()
    return row


async def get_onboarding_thread(guild_id: int, user_id: int):
    """(chat_thread_id, announce_thread_id) or None."""
    return await asyncio.to_thread(
        _get_onboarding_thread_sync, guild_id, user_id
    )


def _save_onboarding_thread_sync(
    guild_id, user_id, chat_thread_id, announce_thread_id
):
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    conn.execute(
        """
        INSERT INTO onboarding_threads (
            guild_id, user_id, chat_thread_id, announce_thread_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(guild_id, user_id) DO UPDATE SET
            chat_thread_id = COALESCE(
                excluded.chat_thread_id,
                onboarding_threads.chat_thread_id
            ),
            announce_thread_id = COALESCE(
                excluded.announce_thread_id,
                onboarding_threads.announce_thread_id
            ),
            updated_at = excluded.updated_at
        """,
        (
            guild_id,
            user_id,
            chat_thread_id,
            announce_thread_id,
            now,
            now,
        ),
    )
    conn.commit()
    conn.close()


async def save_onboarding_thread(
    guild_id: int,
    user_id: int,
    chat_thread_id: int = None,
    announce_thread_id: int = None,
) -> None:
    await asyncio.to_thread(
        _save_onboarding_thread_sync,
        guild_id,
        user_id,
        chat_thread_id,
        announce_thread_id,
    )


def _delete_onboarding_thread_sync(guild_id, user_id):
    conn = db_connect()
    conn.execute(
        "DELETE FROM onboarding_threads "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    )
    conn.commit()
    conn.close()


async def delete_onboarding_thread(guild_id: int, user_id: int) -> None:
    await asyncio.to_thread(
        _delete_onboarding_thread_sync, guild_id, user_id
    )


def _get_onboarding_thread_by_announce_sync(thread_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, user_id FROM onboarding_threads "
        "WHERE announce_thread_id = ?",
        (thread_id,),
    ).fetchone()
    conn.close()
    return row


async def get_onboarding_thread_by_announce(thread_id: int):
    """(guild_id, user_id) for a bot-announcement thread, or None."""
    return await asyncio.to_thread(
        _get_onboarding_thread_by_announce_sync, thread_id
    )


def _get_onboarding_thread_by_chat_sync(thread_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, user_id FROM onboarding_threads "
        "WHERE chat_thread_id = ?",
        (thread_id,),
    ).fetchone()
    conn.close()
    return row


async def get_onboarding_thread_by_chat(thread_id: int):
    """(guild_id, user_id) for a member's onboarding chat thread, or None."""
    return await asyncio.to_thread(
        _get_onboarding_thread_by_chat_sync, thread_id
    )


def _list_onboarding_threads_sync(guild_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT user_id, chat_thread_id, announce_thread_id "
        "FROM onboarding_threads WHERE guild_id = ? ORDER BY created_at",
        (guild_id,),
    ).fetchall()
    conn.close()
    return [tuple(row) for row in rows]


async def list_onboarding_threads(guild_id: int) -> list:
    return await asyncio.to_thread(
        _list_onboarding_threads_sync, guild_id
    )


def _save_study_session_sync(
    user_id: int,
    seconds: float,
    guild_id: int = None,
):
    conn = db_connect()
    cursor = conn.cursor()
    today_str = datetime.datetime.now(_config.IST).date().isoformat()

    cursor.execute("""
        INSERT INTO study_sessions (user_id, duration, session_date, guild_id)
        VALUES (?, ?, ?, ?)
    """, (user_id, seconds, today_str, guild_id))

    conn.commit()
    conn.close()


async def save_study_session(
    user_id: int,
    seconds: float,
    guild_id: int = None,
):
    await asyncio.to_thread(
        _save_study_session_sync, user_id, seconds, guild_id
    )


def _get_user_stats_sync(user_id: int):
    conn = db_connect()
    cursor = conn.cursor()

    now_ist = datetime.datetime.now(_config.IST)
    today_str = now_ist.date().isoformat()

    cursor.execute(
        "SELECT SUM(duration) FROM study_sessions WHERE user_id = ? AND session_date = ?",
        (user_id, today_str),
    )
    today_seconds = cursor.fetchone()[0] or 0

    seven_days_ago = (now_ist.date() - datetime.timedelta(days=7)).isoformat()
    cursor.execute(
        "SELECT SUM(duration) FROM study_sessions WHERE user_id = ? AND session_date >= ?",
        (user_id, seven_days_ago),
    )
    week_seconds = cursor.fetchone()[0] or 0

    thirty_days_ago = (now_ist.date() - datetime.timedelta(days=30)).isoformat()
    cursor.execute(
        "SELECT SUM(duration) FROM study_sessions WHERE user_id = ? AND session_date >= ?",
        (user_id, thirty_days_ago),
    )
    month_seconds = cursor.fetchone()[0] or 0

    cursor.execute(
        "SELECT SUM(duration) FROM study_sessions WHERE user_id = ?",
        (user_id,),
    )
    total_seconds = cursor.fetchone()[0] or 0

    conn.close()
    return today_seconds, week_seconds, month_seconds, total_seconds


async def get_user_stats(user_id: int):
    return await asyncio.to_thread(_get_user_stats_sync, user_id)


def complete_task(task_id: int, owner_id: int) -> str:
    """Return 'done', 'already', or 'missing'. Never double-counts."""
    conn = db_connect()
    c = conn.cursor()

    c.execute(
        "SELECT is_done FROM daily_tasks WHERE id = ? AND user_id = ?",
        (task_id, owner_id),
    )
    row = c.fetchone()

    if row is None:
        conn.close()
        return "missing"

    if row[0]:
        conn.close()
        return "already"

    c.execute(
        "UPDATE daily_tasks SET is_done = 1 WHERE id = ? AND user_id = ?",
        (task_id, owner_id),
    )
    conn.commit()
    conn.close()
    return "done"


def save_plan_tasks(user_id, guild_id, schedule_text):
    """Replace this user's plan for one guild. Returns (tasks, old_ids)."""
    conn = db_connect()
    c = conn.cursor()
    lines = schedule_text.strip().split('\n')

    # Purane tasks ke persistent DM views baad me hataane ke liye ids.
    c.execute(
        "SELECT id FROM daily_tasks WHERE user_id = ? AND guild_id IS ?",
        (user_id, guild_id),
    )
    old_task_ids = [row[0] for row in c.fetchall()]

    c.execute(
        "DELETE FROM daily_tasks WHERE user_id = ? AND guild_id IS ?",
        (user_id, guild_id),
    )

    for line in lines:
        line = line.strip()

        if not line:
            continue

        if " to " in line.lower():
            parts = line.split(' ', 3)

            if len(parts) >= 4:
                time_str = f"{parts[0]} {parts[1]} {parts[2]}"
                task_name = parts[3]

            else:
                sub_parts = line.split(' ', 2)
                time_str = (
                    f"{sub_parts[0]} {sub_parts[1]} "
                    f"{sub_parts[2].split(' ', 1)[0]}"
                    if len(sub_parts) > 2
                    else line[:15]
                )
                task_name = line[len(time_str):].strip()

        else:
            parts = line.split(' ', 1)
            time_str = parts[0]
            task_name = parts[1] if len(parts) > 1 else "Task"

        c.execute(
            "INSERT INTO daily_tasks "
            "(user_id, guild_id, task_name, time, is_done, "
            "last_reminded_date) VALUES (?, ?, ?, ?, 0, NULL)",
            (user_id, guild_id, task_name, time_str),
        )

    conn.commit()

    c.execute(
        "SELECT id, task_name, time, is_done FROM daily_tasks "
        "WHERE user_id = ? AND guild_id IS ? ORDER BY time",
        (user_id, guild_id),
    )
    tasks_list = c.fetchall()

    conn.close()
    return tasks_list, old_task_ids


def mark_task_reminded(task_id: int, date_str: str):
    conn = db_connect()
    conn.execute(
        "UPDATE daily_tasks SET last_reminded_date = ? WHERE id = ?",
        (date_str, task_id),
    )
    conn.commit()
    conn.close()


# --- PERSISTENT USER REMINDERS ---
def create_task_reminder(
    guild_id,
    channel_id,
    user_id,
    task_text,
    due_at,
):
    created_at = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()
    cursor = conn.execute(
        "INSERT INTO task_reminders "
        "(guild_id, channel_id, user_id, task_text, created_at, due_at, "
        "status) VALUES (?, ?, ?, ?, ?, ?, 'pending')",
        (guild_id, channel_id, user_id, task_text, created_at, due_at),
    )
    reminder_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return reminder_id


def list_pending_task_reminders(guild_id, user_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, task_text, created_at, due_at FROM task_reminders "
        "WHERE guild_id = ? AND user_id = ? AND status = 'pending' "
        "ORDER BY due_at",
        (guild_id, user_id),
    ).fetchall()
    conn.close()
    return rows


def cancel_task_reminder(reminder_id, guild_id, user_id) -> bool:
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE task_reminders SET status = 'cancelled' "
        "WHERE id = ? AND guild_id = ? AND user_id = ? "
        "AND status = 'pending'",
        (reminder_id, guild_id, user_id),
    )
    cancelled = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return cancelled


def fetch_due_task_reminders(now_iso, limit=100):
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, guild_id, channel_id, user_id, task_text, due_at "
        "FROM task_reminders WHERE status = 'pending' AND due_at <= ? "
        "ORDER BY due_at LIMIT ?",
        (now_iso, max(1, int(limit))),
    ).fetchall()
    conn.close()
    return rows


def mark_task_reminder_sent(reminder_id) -> bool:
    """Atomically claim a pending reminder before delivery.

    A False result means another tick/process already handled it. Claiming
    before sending is what makes a duplicate ping impossible across
    overlapping ticks or a restart.
    """
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE task_reminders SET status = 'sent' "
        "WHERE id = ? AND status = 'pending'",
        (reminder_id,),
    )
    claimed = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return claimed


def mark_task_reminder_failed(reminder_id) -> bool:
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE task_reminders SET status = 'failed' "
        "WHERE id = ? AND status = 'sent'",
        (reminder_id,),
    )
    failed = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return failed


def get_task_reminder(reminder_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT id, guild_id, channel_id, user_id, task_text, created_at, "
        "due_at, status FROM task_reminders WHERE id = ?",
        (reminder_id,),
    ).fetchone()
    conn.close()
    return row


# --- KNOWLEDGE BASE DATA ACCESS (guild_id is always required) ---
def _kb_prune_cache(cursor, guild_id):
    cursor.execute(
        "DELETE FROM kb_embedding_cache WHERE guild_id = ? "
        "AND cache_key NOT IN ("
        "SELECT embed_input_hash || ':' || embed_model_revision "
        "FROM kb_chunks WHERE guild_id = ?"
        ")",
        (guild_id, guild_id),
    )


def kb_document_counts(guild_id):
    conn = db_connect()
    docs = conn.execute(
        "SELECT COUNT(*) FROM kb_documents WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()[0]
    chunks = conn.execute(
        "SELECT COUNT(*) FROM kb_chunks WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()[0]
    conn.close()
    return docs, chunks


def kb_get_documents(guild_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT doc_id, title, source_ref, content_hash, doc_version, "
        "parser_version, uploader_id, created_at, updated_at "
        "FROM kb_documents WHERE guild_id = ? ORDER BY updated_at DESC",
        (guild_id,),
    ).fetchall()
    conn.close()
    return rows


def kb_get_document(guild_id, doc_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT doc_id, title, source_ref, content_hash, doc_version, "
        "parser_version, uploader_id, created_at, updated_at "
        "FROM kb_documents WHERE guild_id = ? AND doc_id = ?",
        (guild_id, doc_id),
    ).fetchone()
    conn.close()
    return row


def kb_fetch_vectors(guild_id):
    """All chunk vectors for a guild. Never call without a guild filter."""
    conn = db_connect()
    rows = conn.execute(
        "SELECT chunk_id, doc_id, text, embedding FROM kb_chunks "
        "WHERE guild_id = ? ORDER BY seq_idx",
        (guild_id,),
    ).fetchall()
    conn.close()
    return rows


def kb_save_document(guild_id, document, chunks):
    """Replace one guild document and all of its chunks atomically."""
    now = datetime.datetime.now(_config.IST).isoformat()
    conn = db_connect()

    try:
        conn.execute(
            "INSERT INTO kb_documents ("
            "doc_id, guild_id, title, source_ref, content_hash, doc_version, "
            "parser_version, uploader_id, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(doc_id) DO UPDATE SET "
            "title = excluded.title, source_ref = excluded.source_ref, "
            "content_hash = excluded.content_hash, "
            "doc_version = excluded.doc_version, "
            "parser_version = excluded.parser_version, "
            "uploader_id = excluded.uploader_id, "
            "updated_at = excluded.updated_at "
            "WHERE kb_documents.guild_id = excluded.guild_id",
            (
                document["doc_id"],
                guild_id,
                document["title"],
                document.get("source_ref"),
                document["content_hash"],
                document.get("doc_version", 1),
                document["parser_version"],
                document.get("uploader_id"),
                now,
                now,
            ),
        )

        conn.execute(
            "DELETE FROM kb_chunks WHERE guild_id = ? AND doc_id = ?",
            (guild_id, document["doc_id"]),
        )

        for chunk in chunks:
            conn.execute(
                "INSERT INTO kb_chunks ("
                "chunk_id, guild_id, doc_id, seq_idx, occurrence_idx, "
                "text_hash, text, normalized_text, char_start, char_end, "
                "embed_input_hash, embed_model_revision, embedding, "
                "created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chunk["chunk_id"],
                    guild_id,
                    document["doc_id"],
                    chunk["seq_idx"],
                    chunk["occurrence_idx"],
                    chunk["text_hash"],
                    chunk["text"],
                    chunk["normalized_text"],
                    chunk["char_start"],
                    chunk["char_end"],
                    chunk["embed_input_hash"],
                    chunk["embed_model_revision"],
                    chunk["embedding"],
                    now,
                    now,
                ),
            )

        _kb_prune_cache(conn.cursor(), guild_id)
        conn.commit()
    finally:
        conn.close()


def kb_delete_document(guild_id, doc_id):
    conn = db_connect()

    try:
        conn.execute(
            "DELETE FROM kb_chunks WHERE guild_id = ? AND doc_id = ?",
            (guild_id, doc_id),
        )
        deleted = conn.execute(
            "DELETE FROM kb_documents WHERE guild_id = ? AND doc_id = ?",
            (guild_id, doc_id),
        ).rowcount
        _kb_prune_cache(conn.cursor(), guild_id)
        conn.commit()
        return deleted
    finally:
        conn.close()


def kb_clear_guild(guild_id):
    conn = db_connect()

    try:
        for table in (
            "kb_chunks",
            "kb_documents",
            "kb_embedding_cache",
            "kb_query_log",
        ):
            conn.execute(f"DELETE FROM {table} WHERE guild_id = ?", (guild_id,))
        conn.commit()
    finally:
        conn.close()


def kb_get_cached_embedding(guild_id, cache_key):
    conn = db_connect()
    row = conn.execute(
        "SELECT embedding FROM kb_embedding_cache "
        "WHERE guild_id = ? AND cache_key = ?",
        (guild_id, cache_key),
    ).fetchone()
    conn.close()
    return row[0] if row else None


def kb_put_cached_embedding(guild_id, cache_key, embedding):
    conn = db_connect()
    conn.execute(
        "INSERT OR REPLACE INTO kb_embedding_cache "
        "(cache_key, guild_id, embedding, created_at) VALUES (?, ?, ?, ?)",
        (
            cache_key,
            guild_id,
            embedding,
            datetime.datetime.now(_config.IST).isoformat(),
        ),
    )
    conn.commit()
    conn.close()


def kb_log_query(guild_id, user_id, outcome, latency_ms, chunk_ids):
    conn = db_connect()
    conn.execute(
        "INSERT INTO kb_query_log "
        "(guild_id, user_id, outcome, latency_ms, chunk_ids, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            guild_id,
            user_id,
            outcome,
            latency_ms,
            json.dumps(list(chunk_ids)),
            datetime.datetime.now(_config.IST).isoformat(),
        ),
    )
    conn.commit()
    conn.close()


# --- COMMUNITY LEVELS ---
@dataclass
class LevelSettings:
    guild_id: int
    announce_channel_id: int = None
    announce_enabled: bool = True
    ignored_channel_ids: list = field(default_factory=list)


@dataclass
class LevelProfile:
    guild_id: int
    user_id: int
    xp: int
    level: int
    messages: int


@dataclass
class LevelChange:
    before: "LevelProfile"
    after: LevelProfile

    @property
    def previous_level(self):
        return self.before.level if self.before is not None else 0

    @property
    def leveled_up(self):
        return self.after.level > self.previous_level


def _level_now():
    return datetime.datetime.now(_config.IST).isoformat()


def get_level_profile(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT xp, level, messages FROM guild_level_users "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    conn.close()

    if row is None:
        return None

    return LevelProfile(
        guild_id=guild_id,
        user_id=user_id,
        xp=int(row[0]),
        level=int(row[1]),
        messages=int(row[2]),
    )


def record_level_activity(guild_id, user_id, xp=0):
    """Count one eligible message and optionally add XP, atomically."""
    xp = max(0, int(xp))
    now = _level_now()
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT xp, level, messages FROM guild_level_users "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()

        if row is None:
            before = None
            new_xp = xp
            new_messages = 1
        else:
            before = LevelProfile(
                guild_id=guild_id,
                user_id=user_id,
                xp=int(row[0]),
                level=int(row[1]),
                messages=int(row[2]),
            )
            new_xp = before.xp + xp
            new_messages = before.messages + 1

        new_level = level_from_xp(new_xp)
        conn.execute(
            "INSERT INTO guild_level_users "
            "(guild_id, user_id, xp, level, messages, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
            "xp = excluded.xp, level = excluded.level, "
            "messages = excluded.messages, updated_at = excluded.updated_at",
            (guild_id, user_id, new_xp, new_level, new_messages, now, now),
        )
        conn.commit()
    finally:
        conn.close()

    after = LevelProfile(
        guild_id=guild_id,
        user_id=user_id,
        xp=new_xp,
        level=new_level,
        messages=new_messages,
    )
    return LevelChange(before=before, after=after)


def set_level_xp(guild_id, user_id, xp):
    """Overwrite a member's XP; message count is preserved."""
    xp = max(0, min(int(xp), _config.LEVEL_MAX_XP))
    level = level_from_xp(xp)
    now = _level_now()
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT xp, level, messages FROM guild_level_users "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()

        if row is None:
            before = None
            messages = 0
        else:
            before = LevelProfile(
                guild_id=guild_id,
                user_id=user_id,
                xp=int(row[0]),
                level=int(row[1]),
                messages=int(row[2]),
            )
            messages = before.messages

        conn.execute(
            "INSERT INTO guild_level_users "
            "(guild_id, user_id, xp, level, messages, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
            "xp = excluded.xp, level = excluded.level, "
            "updated_at = excluded.updated_at",
            (guild_id, user_id, xp, level, messages, now, now),
        )
        conn.commit()
    finally:
        conn.close()

    after = LevelProfile(
        guild_id=guild_id,
        user_id=user_id,
        xp=xp,
        level=level,
        messages=messages,
    )
    return LevelChange(before=before, after=after)


def reset_level_profile(guild_id, user_id):
    return set_level_xp(guild_id, user_id, 0)


def get_level_leaderboard(guild_id, limit=10):
    limit = max(1, min(int(limit), 100))
    conn = db_connect()
    rows = conn.execute(
        "SELECT user_id, xp, level, messages FROM guild_level_users "
        "WHERE guild_id = ? AND xp > 0 "
        "ORDER BY xp DESC, user_id ASC LIMIT ?",
        (guild_id, limit),
    ).fetchall()
    conn.close()
    return [
        (int(row[0]), int(row[1]), int(row[2]), int(row[3]))
        for row in rows
    ]


def get_level_rank(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT xp FROM guild_level_users "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()

    if row is None or int(row[0]) <= 0:
        conn.close()
        return None

    xp = int(row[0])
    ahead = conn.execute(
        "SELECT COUNT(*) FROM guild_level_users "
        "WHERE guild_id = ? AND xp > 0 "
        "AND (xp > ? OR (xp = ? AND user_id < ?))",
        (guild_id, xp, xp, user_id),
    ).fetchone()[0]
    conn.close()
    return int(ahead) + 1


def get_level_settings(guild_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT announce_channel_id, announce_enabled, ignored_channel_ids "
        "FROM guild_level_settings WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return LevelSettings(guild_id=guild_id)

    return LevelSettings(
        guild_id=guild_id,
        announce_channel_id=row[0],
        announce_enabled=bool(row[1]),
        ignored_channel_ids=_json_id_list(row[2]),
    )


def save_level_settings(settings):
    conn = db_connect()
    conn.execute(
        "INSERT INTO guild_level_settings "
        "(guild_id, announce_channel_id, announce_enabled, "
        "ignored_channel_ids, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET "
        "announce_channel_id = excluded.announce_channel_id, "
        "announce_enabled = excluded.announce_enabled, "
        "ignored_channel_ids = excluded.ignored_channel_ids, "
        "updated_at = excluded.updated_at",
        (
            settings.guild_id,
            settings.announce_channel_id,
            1 if settings.announce_enabled else 0,
            json.dumps(list(settings.ignored_channel_ids)),
            _level_now(),
        ),
    )
    conn.commit()
    conn.close()


def set_level_announce_channel(guild_id, channel_id):
    settings = get_level_settings(guild_id)
    settings.announce_channel_id = channel_id
    save_level_settings(settings)


def set_level_announce_enabled(guild_id, enabled):
    settings = get_level_settings(guild_id)
    settings.announce_enabled = bool(enabled)
    save_level_settings(settings)


def add_level_ignored_channel(guild_id, channel_id):
    settings = get_level_settings(guild_id)

    if channel_id in settings.ignored_channel_ids:
        return False

    settings.ignored_channel_ids.append(channel_id)
    save_level_settings(settings)
    return True


def remove_level_ignored_channel(guild_id, channel_id):
    settings = get_level_settings(guild_id)

    if channel_id not in settings.ignored_channel_ids:
        return False

    settings.ignored_channel_ids.remove(channel_id)
    save_level_settings(settings)
    return True


def list_level_rewards(guild_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT level, role_id FROM guild_level_rewards "
        "WHERE guild_id = ? ORDER BY level ASC, role_id ASC",
        (guild_id,),
    ).fetchall()
    conn.close()
    return [(int(row[0]), int(row[1])) for row in rows]


def count_level_rewards(guild_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT COUNT(*) FROM guild_level_rewards WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()
    return int(row[0])


def add_level_reward(guild_id, level, role_id):
    conn = db_connect()
    cursor = conn.execute(
        "INSERT OR IGNORE INTO guild_level_rewards "
        "(guild_id, level, role_id, created_at) VALUES (?, ?, ?, ?)",
        (guild_id, int(level), int(role_id), _level_now()),
    )
    conn.commit()
    added = cursor.rowcount == 1
    conn.close()
    return added


def remove_level_reward(guild_id, level, role_id=None):
    conn = db_connect()

    if role_id is None:
        cursor = conn.execute(
            "DELETE FROM guild_level_rewards "
            "WHERE guild_id = ? AND level = ?",
            (guild_id, int(level)),
        )
    else:
        cursor = conn.execute(
            "DELETE FROM guild_level_rewards "
            "WHERE guild_id = ? AND level = ? AND role_id = ?",
            (guild_id, int(level), int(role_id)),
        )

    conn.commit()
    removed = cursor.rowcount
    conn.close()
    return int(removed)


# --- COMMUNITY MODERATION ---
@dataclass
class ModSettings:
    guild_id: int
    mod_log_channel_id: int = None
    honeypot_channel_id: int = None
    invite_guard_enabled: bool = False
    link_guard_enabled: bool = False
    spam_guard_enabled: bool = False
    auto_timeout_threshold: int = None


@dataclass(frozen=True)
class ModWarning:
    id: int
    guild_id: int
    user_id: int
    moderator_id: int
    reason: str
    created_at: str


def _mod_now():
    return datetime.datetime.now(_config.IST).isoformat()


def get_mod_settings(guild_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT mod_log_channel_id, honeypot_channel_id, "
        "invite_guard_enabled, link_guard_enabled, spam_guard_enabled, "
        "auto_timeout_threshold FROM guild_mod_settings WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return ModSettings(guild_id=guild_id)

    return ModSettings(
        guild_id=guild_id,
        mod_log_channel_id=row[0],
        honeypot_channel_id=row[1],
        invite_guard_enabled=bool(row[2]),
        link_guard_enabled=bool(row[3]),
        spam_guard_enabled=bool(row[4]),
        auto_timeout_threshold=row[5],
    )


def save_mod_settings(settings):
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_mod_settings "
            "(guild_id, mod_log_channel_id, honeypot_channel_id, "
            "invite_guard_enabled, link_guard_enabled, spam_guard_enabled, "
            "auto_timeout_threshold, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "mod_log_channel_id = excluded.mod_log_channel_id, "
            "honeypot_channel_id = excluded.honeypot_channel_id, "
            "invite_guard_enabled = excluded.invite_guard_enabled, "
            "link_guard_enabled = excluded.link_guard_enabled, "
            "spam_guard_enabled = excluded.spam_guard_enabled, "
            "auto_timeout_threshold = excluded.auto_timeout_threshold, "
            "updated_at = excluded.updated_at",
            (
                settings.guild_id,
                settings.mod_log_channel_id,
                settings.honeypot_channel_id,
                1 if settings.invite_guard_enabled else 0,
                1 if settings.link_guard_enabled else 0,
                1 if settings.spam_guard_enabled else 0,
                settings.auto_timeout_threshold,
                _mod_now(),
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def add_mod_warning(guild_id, user_id, moderator_id, reason):
    """Insert one warning and return its guild/user count atomically."""
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_mod_warnings "
            "(guild_id, user_id, moderator_id, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                guild_id,
                user_id,
                moderator_id,
                str(reason).strip(),
                _mod_now(),
            ),
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM guild_mod_warnings "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()[0]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return int(count)


def list_mod_warnings(guild_id, user_id, limit=None):
    limit = _config.MOD_WARNINGS_LIMIT if limit is None else limit
    limit = max(1, min(int(limit), 100))
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, moderator_id, reason, created_at "
        "FROM guild_mod_warnings WHERE guild_id = ? AND user_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (guild_id, user_id, limit),
    ).fetchall()
    conn.close()
    return [
        ModWarning(
            id=int(row[0]),
            guild_id=guild_id,
            user_id=user_id,
            moderator_id=int(row[1]),
            reason=row[2],
            created_at=row[3],
        )
        for row in rows
    ]


def count_mod_warnings(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT COUNT(*) FROM guild_mod_warnings "
        "WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    conn.close()
    return int(row[0])


def clear_mod_warnings(guild_id, user_id):
    """Delete a member's warnings and return the previous count."""
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        count = conn.execute(
            "SELECT COUNT(*) FROM guild_mod_warnings "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()[0]
        conn.execute(
            "DELETE FROM guild_mod_warnings "
            "WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return int(count)


# --- COMMUNITY TICKETS ---
@dataclass
class TicketSettings:
    guild_id: int
    category_id: int = None
    support_role_id: int = None
    log_channel_id: int = None
    ticket_counter: int = 0
    max_open_per_user: int = 1
    updated_at: str = None
    dm_transcripts: bool = None
    embed_color: int = None
    welcome_message: str = None
    footer_text: str = None
    auto_close_hours: int = 0
    auto_close_warn_hours: int = 0
    enable_ratings: bool = True
    auto_triage_enabled: bool = False


@dataclass(frozen=True)
class TicketPanel:
    panel_id: int
    guild_id: int
    channel_id: int
    message_id: int
    title: str
    description: str
    button_label: str
    created_by: int = None
    created_at: str = None
    panel_style: str = "button"


@dataclass(frozen=True)
class TicketPanelCategory:
    category_entry_id: int
    panel_id: int
    guild_id: int
    label: str
    description: str = None
    emoji: str = None
    target_category_id: int = None
    support_role_id: int = None
    channel_prefix: str = "ticket"
    enable_modal: bool = True
    subject_label: str = "Subject"
    details_label: str = "Details"
    sort_order: int = 0
    created_at: str = None


@dataclass(frozen=True)
class Ticket:
    ticket_id: int
    guild_id: int
    ticket_number: int
    channel_id: int
    panel_id: int
    opener_id: int
    status: str
    created_at: str
    closed_at: str = None
    closed_by: int = None
    claimed_by: int = None
    claimed_at: str = None
    category_label: str = None
    subject: str = None
    details: str = None
    support_role_id: int = None
    last_activity_at: str = None
    inactivity_warned_at: str = None
    rating: int = None
    rating_feedback: str = None
    rated_at: str = None


@dataclass(frozen=True)
class TicketStaffStats:
    user_id: int
    claimed: int = 0
    closed: int = 0
    open: int = 0
    avg_rating: float = None
    rating_count: int = 0


@dataclass(frozen=True)
class TicketSnippet:
    snippet_id: int
    guild_id: int
    name: str
    content: str
    created_by: int = None
    created_at: str = None


@dataclass(frozen=True)
class TicketBlacklistEntry:
    guild_id: int
    user_id: int
    reason: str
    added_by: int
    added_at: str


@dataclass(frozen=True)
class TicketTranscript:
    transcript_id: int
    ticket_id: int
    guild_id: int
    channel_id: int
    message_count: int
    truncated: bool
    generated_by: int
    trigger_type: str
    log_channel_id: int
    log_message_id: int
    dm_sent: bool
    created_at: str


def _ticket_now():
    return datetime.datetime.now(_config.IST).isoformat()


def get_ticket_settings(guild_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT category_id, support_role_id, log_channel_id, ticket_counter, "
        "max_open_per_user, updated_at, dm_transcripts, embed_color, "
        "welcome_message, footer_text, auto_close_hours, "
        "auto_close_warn_hours, enable_ratings, auto_triage_enabled "
        "FROM ticket_settings WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()

    if row is None:
        return None

    def _column(index, default=None):
        return row[index] if len(row) > index else default

    embed_color = _column(7)
    enable_ratings = _column(12)
    return TicketSettings(
        guild_id=guild_id,
        category_id=row[0],
        support_role_id=row[1],
        log_channel_id=row[2],
        ticket_counter=int(row[3] or 0),
        max_open_per_user=int(row[4] or 1),
        updated_at=row[5],
        dm_transcripts=bool(row[6]) if row[6] is not None else True,
        embed_color=int(embed_color) if embed_color is not None else None,
        welcome_message=_column(8),
        footer_text=_column(9),
        auto_close_hours=int(_column(10, 0) or 0),
        auto_close_warn_hours=int(_column(11, 0) or 0),
        enable_ratings=bool(enable_ratings) if enable_ratings is not None else True,
        auto_triage_enabled=bool(_column(13, 0)),
    )


def save_ticket_settings(settings):
    """Store ticket setup without changing the existing ticket counter."""
    conn = db_connect()
    max_open = int(getattr(settings, "max_open_per_user", None) or 1)
    requested_dm = getattr(settings, "dm_transcripts", None)

    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT dm_transcripts FROM ticket_settings WHERE guild_id = ?",
            (settings.guild_id,),
        ).fetchone()

        if requested_dm is None:
            if existing is None or existing[0] is None:
                dm_transcripts = 1
            else:
                dm_transcripts = 1 if existing[0] else 0
        else:
            dm_transcripts = 1 if requested_dm else 0

        conn.execute(
            "INSERT INTO ticket_settings "
            "(guild_id, category_id, support_role_id, log_channel_id, "
            "ticket_counter, max_open_per_user, dm_transcripts, updated_at) "
            "VALUES (?, ?, ?, ?, 0, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "category_id = excluded.category_id, "
            "support_role_id = excluded.support_role_id, "
            "log_channel_id = excluded.log_channel_id, "
            "max_open_per_user = excluded.max_open_per_user, "
            "dm_transcripts = excluded.dm_transcripts, "
            "updated_at = excluded.updated_at",
            (
                settings.guild_id,
                settings.category_id,
                settings.support_role_id,
                settings.log_channel_id,
                max_open,
                dm_transcripts,
                _ticket_now(),
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def increment_ticket_counter(guild_id):
    """Atomically reserve and return the next per-guild ticket number."""
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT ticket_counter FROM ticket_settings WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()

        if row is None:
            raise ValueError("ticket settings are not configured")

        number = int(row[0] or 0) + 1
        conn.execute(
            "UPDATE ticket_settings SET ticket_counter = ? WHERE guild_id = ?",
            (number, guild_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return number


def create_ticket_panel(
    guild_id,
    channel_id,
    message_id,
    title,
    description,
    button_label,
    created_by=None,
    panel_style="button",
):
    if panel_style not in ("button", "dropdown"):
        raise ValueError(f"invalid panel style: {panel_style}")

    conn = db_connect()
    cursor = conn.execute(
        "INSERT INTO ticket_panels "
        "(guild_id, channel_id, message_id, title, description, "
        "button_label, created_by, created_at, panel_style) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            guild_id,
            channel_id,
            message_id,
            title,
            description,
            button_label,
            created_by,
            _ticket_now(),
            panel_style,
        ),
    )
    panel_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return int(panel_id)


def set_ticket_panel_message(panel_id, message_id):
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE ticket_panels SET message_id = ? WHERE panel_id = ?",
        (message_id, panel_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


_TICKET_PANEL_SELECT = (
    "SELECT panel_id, guild_id, channel_id, message_id, title, "
    "description, button_label, created_by, created_at, panel_style "
    "FROM ticket_panels"
)


def _ticket_panel_from_row(row):
    style = row[9] if len(row) > 9 and row[9] else "button"
    return TicketPanel(
        panel_id=int(row[0]),
        guild_id=row[1],
        channel_id=row[2],
        message_id=row[3],
        title=row[4],
        description=row[5],
        button_label=row[6],
        created_by=row[7],
        created_at=row[8],
        panel_style=style if style in ("button", "dropdown") else "button",
    )


def get_ticket_panel(panel_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_PANEL_SELECT} WHERE panel_id = ?", (panel_id,)
    ).fetchone()
    conn.close()
    return _ticket_panel_from_row(row) if row is not None else None


def list_ticket_panels(guild_id=None):
    conn = db_connect()

    if guild_id is None:
        rows = conn.execute(
            f"{_TICKET_PANEL_SELECT} ORDER BY panel_id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            f"{_TICKET_PANEL_SELECT} WHERE guild_id = ? ORDER BY panel_id ASC",
            (guild_id,),
        ).fetchall()

    conn.close()
    return [_ticket_panel_from_row(row) for row in rows]


def update_ticket_panel_style(panel_id, panel_style):
    if panel_style not in ("button", "dropdown"):
        raise ValueError(f"invalid panel style: {panel_style}")

    conn = db_connect()
    cursor = conn.execute(
        "UPDATE ticket_panels SET panel_style = ? WHERE panel_id = ?",
        (panel_style, panel_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def delete_ticket_panel(panel_id):
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM ticket_panel_categories WHERE panel_id = ?",
            (panel_id,),
        )
        cursor = conn.execute(
            "DELETE FROM ticket_panels WHERE panel_id = ?", (panel_id,)
        )
        conn.commit()
        deleted = cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


def _ticket_prefix_slug(value):
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return slug[:100].strip("-") or "ticket"


def create_ticket_panel_category(
    panel_id,
    guild_id,
    label,
    *,
    description=None,
    emoji=None,
    target_category_id=None,
    support_role_id=None,
    channel_prefix="ticket",
    enable_modal=True,
    subject_label="Subject",
    details_label="Details",
    sort_order=None,
):
    label = str(label or "").strip()

    if not label:
        raise ValueError("category label is required")

    if len(label) > 80:
        raise ValueError("category label must be 80 characters or fewer")

    description = str(description).strip() if description is not None else None
    description = description or None

    if description is not None and len(description) > 100:
        raise ValueError("category description must be 100 characters or fewer")

    emoji = str(emoji).strip() if emoji is not None else None
    emoji = emoji or None
    prefix = _ticket_prefix_slug(channel_prefix)
    subject_label = str(subject_label or "").strip() or "Subject"
    details_label = str(details_label or "").strip() or "Details"
    conn = db_connect()

    try:
        if sort_order is None:
            row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 "
                "FROM ticket_panel_categories WHERE panel_id = ?",
                (panel_id,),
            ).fetchone()
            sort_order = int(row[0] or 0) if row is not None else 0

        cursor = conn.execute(
            "INSERT INTO ticket_panel_categories "
            "(panel_id, guild_id, label, description, emoji, "
            "target_category_id, support_role_id, channel_prefix, "
            "enable_modal, subject_label, details_label, sort_order, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                panel_id,
                guild_id,
                label,
                description,
                emoji,
                target_category_id,
                support_role_id,
                prefix,
                1 if enable_modal else 0,
                subject_label,
                details_label,
                int(sort_order or 0),
                _ticket_now(),
            ),
        )
        entry_id = cursor.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return int(entry_id)


def _ticket_panel_category_from_row(row):
    return TicketPanelCategory(
        category_entry_id=int(row[0]),
        panel_id=row[1],
        guild_id=row[2],
        label=row[3],
        description=row[4],
        emoji=row[5],
        target_category_id=row[6],
        support_role_id=row[7],
        channel_prefix=row[8] or "ticket",
        enable_modal=bool(row[9]) if row[9] is not None else True,
        subject_label=row[10] or "Subject",
        details_label=row[11] or "Details",
        sort_order=int(row[12] or 0),
        created_at=row[13],
    )


_TICKET_PANEL_CATEGORY_SELECT = (
    "SELECT category_entry_id, panel_id, guild_id, label, description, "
    "emoji, target_category_id, support_role_id, channel_prefix, "
    "enable_modal, subject_label, details_label, sort_order, created_at "
    "FROM ticket_panel_categories"
)


def get_ticket_panel_category(category_entry_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_PANEL_CATEGORY_SELECT} WHERE category_entry_id = ?",
        (category_entry_id,),
    ).fetchone()
    conn.close()
    return _ticket_panel_category_from_row(row) if row is not None else None


def list_ticket_panel_categories(panel_id):
    conn = db_connect()
    rows = conn.execute(
        f"{_TICKET_PANEL_CATEGORY_SELECT} WHERE panel_id = ? "
        "ORDER BY sort_order ASC, category_entry_id ASC",
        (panel_id,),
    ).fetchall()
    conn.close()
    return [_ticket_panel_category_from_row(row) for row in rows]


def delete_ticket_panel_category(category_entry_id):
    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM ticket_panel_categories WHERE category_entry_id = ?",
        (category_entry_id,),
    )
    conn.commit()
    deleted = cursor.rowcount == 1
    conn.close()
    return deleted


def create_ticket(
    guild_id,
    ticket_number,
    channel_id,
    panel_id,
    opener_id,
    status="open",
    category_label=None,
    subject=None,
    details=None,
    support_role_id=None,
):
    if status not in ("open", "closed"):
        raise ValueError(f"invalid ticket status: {status}")

    conn = db_connect()
    cursor = conn.execute(
        "INSERT INTO tickets "
        "(guild_id, ticket_number, channel_id, panel_id, opener_id, "
        "status, created_at, category_label, subject, details, "
        "support_role_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            guild_id,
            int(ticket_number),
            channel_id,
            panel_id,
            opener_id,
            status,
            _ticket_now(),
            category_label,
            subject,
            details,
            support_role_id,
        ),
    )
    ticket_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return int(ticket_id)


def _ticket_from_row(row):
    return Ticket(
        ticket_id=int(row[0]),
        guild_id=row[1],
        ticket_number=int(row[2]),
        channel_id=row[3],
        panel_id=row[4],
        opener_id=row[5],
        status=row[6],
        created_at=row[7],
        closed_at=row[8],
        closed_by=row[9],
        claimed_by=row[10],
        claimed_at=row[11],
        category_label=row[12] if len(row) > 12 else None,
        subject=row[13] if len(row) > 13 else None,
        details=row[14] if len(row) > 14 else None,
        support_role_id=row[15] if len(row) > 15 else None,
        last_activity_at=row[16] if len(row) > 16 else None,
        inactivity_warned_at=row[17] if len(row) > 17 else None,
        rating=int(row[18]) if len(row) > 18 and row[18] is not None else None,
        rating_feedback=row[19] if len(row) > 19 else None,
        rated_at=row[20] if len(row) > 20 else None,
    )


_TICKET_SELECT = (
    "SELECT ticket_id, guild_id, ticket_number, channel_id, panel_id, "
    "opener_id, status, created_at, closed_at, closed_by, claimed_by, "
    "claimed_at, category_label, subject, details, support_role_id, "
    "last_activity_at, inactivity_warned_at, rating, rating_feedback, "
    "rated_at FROM tickets"
)


def get_ticket(ticket_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_SELECT} WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()
    conn.close()
    return _ticket_from_row(row) if row is not None else None


def get_ticket_by_channel(channel_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_SELECT} WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    conn.close()
    return _ticket_from_row(row) if row is not None else None


def list_tickets(guild_id=None, status=None):
    query = _TICKET_SELECT
    clauses = []
    params = []

    if guild_id is not None:
        clauses.append("guild_id = ?")
        params.append(guild_id)

    if status is not None:
        if status not in ("open", "closed"):
            raise ValueError(f"invalid ticket status: {status}")

        clauses.append("status = ?")
        params.append(status)

    if clauses:
        query += " WHERE " + " AND ".join(clauses)

    query += " ORDER BY ticket_id ASC"
    conn = db_connect()
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    return [_ticket_from_row(row) for row in rows]


def close_ticket(ticket_id, closed_by=None):
    """Mark an open ticket closed once; return False if missing/already closed."""
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()

        if row is None or row[0] == "closed":
            conn.rollback()
            return False

        cursor = conn.execute(
            "UPDATE tickets SET status = 'closed', closed_at = ?, "
            "closed_by = ? WHERE ticket_id = ? AND status = 'open'",
            (_ticket_now(), closed_by, ticket_id),
        )
        conn.commit()
        closed = cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return closed


def mark_ticket_closed(ticket_id, closed_by=None):
    return close_ticket(ticket_id, closed_by)


def reopen_ticket(ticket_id):
    """Reopen a closed ticket and clear its close metadata."""
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET status = 'open', closed_at = NULL, "
        "closed_by = NULL WHERE ticket_id = ? AND status = 'closed'",
        (ticket_id,),
    )
    conn.commit()
    reopened = cursor.rowcount == 1
    conn.close()
    return reopened


def claim_ticket(ticket_id, user_id):
    """Claim an unclaimed ticket; False when missing or already claimed."""
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET claimed_by = ?, claimed_at = ? "
        "WHERE ticket_id = ? AND claimed_by IS NULL",
        (user_id, _ticket_now(), ticket_id),
    )
    conn.commit()
    claimed = cursor.rowcount == 1
    conn.close()
    return claimed


def unclaim_ticket(ticket_id):
    """Clear the current claim; False when missing or unclaimed."""
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET claimed_by = NULL, claimed_at = NULL "
        "WHERE ticket_id = ? AND claimed_by IS NOT NULL",
        (ticket_id,),
    )
    conn.commit()
    unclaimed = cursor.rowcount == 1
    conn.close()
    return unclaimed


def list_open_tickets_for_user(guild_id, opener_id):
    """List a user's open tickets in one guild, oldest first."""
    conn = db_connect()
    rows = conn.execute(
        f"{_TICKET_SELECT} WHERE guild_id = ? AND opener_id = ? "
        "AND status = 'open' ORDER BY ticket_id ASC",
        (guild_id, opener_id),
    ).fetchall()
    conn.close()
    return [_ticket_from_row(row) for row in rows]


def _ticket_blacklist_from_row(row):
    return TicketBlacklistEntry(
        guild_id=row[0],
        user_id=row[1],
        reason=row[2],
        added_by=row[3],
        added_at=row[4],
    )


def add_ticket_blacklist(guild_id, user_id, reason=None, added_by=None):
    """Add or update a blacklist entry for a guild user."""
    conn = db_connect()
    conn.execute(
        "INSERT INTO ticket_blacklist "
        "(guild_id, user_id, reason, added_by, added_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
        "reason = excluded.reason, added_by = excluded.added_by, "
        "added_at = excluded.added_at",
        (guild_id, user_id, reason, added_by, _ticket_now()),
    )
    conn.commit()
    conn.close()
    return True


def remove_ticket_blacklist(guild_id, user_id):
    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    )
    conn.commit()
    removed = cursor.rowcount == 1
    conn.close()
    return removed


def get_ticket_blacklist_entry(guild_id, user_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT guild_id, user_id, reason, added_by, added_at "
        "FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    conn.close()
    return _ticket_blacklist_from_row(row) if row is not None else None


def is_ticket_blacklisted(guild_id, user_id):
    return get_ticket_blacklist_entry(guild_id, user_id) is not None


def list_ticket_blacklist(guild_id):
    conn = db_connect()
    rows = conn.execute(
        "SELECT guild_id, user_id, reason, added_by, added_at "
        "FROM ticket_blacklist WHERE guild_id = ? "
        "ORDER BY added_at ASC, user_id ASC",
        (guild_id,),
    ).fetchall()
    conn.close()
    return [_ticket_blacklist_from_row(row) for row in rows]


def create_ticket_transcript(
    ticket_id,
    guild_id,
    channel_id,
    message_count,
    *,
    truncated=False,
    generated_by=None,
    trigger_type="manual",
    log_channel_id=None,
    log_message_id=None,
    dm_sent=False,
):
    if trigger_type not in ("close", "delete", "manual", "auto_close"):
        raise ValueError(f"invalid transcript trigger type: {trigger_type}")

    count = int(message_count)

    if count < 0:
        raise ValueError("message_count must not be negative")

    conn = db_connect()
    cursor = conn.execute(
        "INSERT INTO ticket_transcripts "
        "(ticket_id, guild_id, channel_id, message_count, truncated, "
        "generated_by, trigger_type, log_channel_id, log_message_id, "
        "dm_sent, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ticket_id,
            guild_id,
            channel_id,
            count,
            1 if truncated else 0,
            generated_by,
            trigger_type,
            log_channel_id,
            log_message_id,
            1 if dm_sent else 0,
            _ticket_now(),
        ),
    )
    transcript_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return int(transcript_id)


def _ticket_transcript_from_row(row):
    return TicketTranscript(
        transcript_id=int(row[0]),
        ticket_id=int(row[1]),
        guild_id=row[2],
        channel_id=row[3],
        message_count=int(row[4]),
        truncated=bool(row[5]),
        generated_by=row[6],
        trigger_type=row[7],
        log_channel_id=row[8],
        log_message_id=row[9],
        dm_sent=bool(row[10]),
        created_at=row[11],
    )


_TICKET_TRANSCRIPT_SELECT = (
    "SELECT transcript_id, ticket_id, guild_id, channel_id, message_count, "
    "truncated, generated_by, trigger_type, log_channel_id, log_message_id, "
    "dm_sent, created_at FROM ticket_transcripts"
)


def get_ticket_transcript(transcript_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_TRANSCRIPT_SELECT} WHERE transcript_id = ?",
        (transcript_id,),
    ).fetchone()
    conn.close()
    return _ticket_transcript_from_row(row) if row is not None else None


def list_ticket_transcripts(ticket_id):
    conn = db_connect()
    rows = conn.execute(
        f"{_TICKET_TRANSCRIPT_SELECT} WHERE ticket_id = ? "
        "ORDER BY created_at ASC, transcript_id ASC",
        (ticket_id,),
    ).fetchall()
    conn.close()
    return [_ticket_transcript_from_row(row) for row in rows]


def get_latest_ticket_transcript(ticket_id):
    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_TRANSCRIPT_SELECT} WHERE ticket_id = ? "
        "ORDER BY created_at DESC, transcript_id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    conn.close()
    return _ticket_transcript_from_row(row) if row is not None else None


# --- COMMUNITY TICKETS STEP 5: CUSTOMIZATION, RATINGS, AUTO-CLOSE, SNIPPETS ---
def _ticket_settings_update(guild_id, fields):
    """Update only the supplied ticket_settings columns for a guild."""
    if not fields:
        return False

    assignments = ", ".join(f"{column} = ?" for column in fields)
    params = list(fields.values()) + [_ticket_now(), guild_id]
    conn = db_connect()
    try:
        cursor = conn.execute(
            f"UPDATE ticket_settings SET {assignments}, updated_at = ? "
            "WHERE guild_id = ?",
            tuple(params),
        )
        conn.commit()
        updated = cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return updated


def update_ticket_customization(
    guild_id,
    *,
    embed_color=_UNSET_CAP,
    welcome_message=_UNSET_CAP,
    footer_text=_UNSET_CAP,
    enable_ratings=_UNSET_CAP,
):
    """Persist customization fields; omitted kwargs stay untouched."""
    fields = {}

    if embed_color is not _UNSET_CAP:
        if embed_color is not None:
            embed_color = int(embed_color)

            if embed_color < 0 or embed_color > 0xFFFFFF:
                raise ValueError("embed_color must be a 24-bit integer")

        fields["embed_color"] = embed_color

    if welcome_message is not _UNSET_CAP:
        if welcome_message is not None:
            welcome_message = str(welcome_message).strip() or None

            if len(welcome_message) > 1000:
                raise ValueError("welcome_message must be 1000 characters or fewer")

        fields["welcome_message"] = welcome_message

    if footer_text is not _UNSET_CAP:
        if footer_text is not None:
            footer_text = str(footer_text).strip() or None

            if len(footer_text) > 200:
                raise ValueError("footer_text must be 200 characters or fewer")

        fields["footer_text"] = footer_text

    if enable_ratings is not _UNSET_CAP:
        fields["enable_ratings"] = 1 if enable_ratings else 0

    return _ticket_settings_update(guild_id, fields)


def update_ticket_autoclose(guild_id, hours, warn_hours=_UNSET_CAP):
    """Set inactivity auto-close hours (0 disables) and optional warn window."""
    hours = int(hours)

    if hours < 0 or hours > 720:
        raise ValueError("auto_close_hours must be between 0 and 720")

    fields = {"auto_close_hours": hours}

    if warn_hours is not _UNSET_CAP:
        warn_hours = int(warn_hours or 0)

        if warn_hours < 0 or warn_hours > 168:
            raise ValueError("auto_close_warn_hours must be between 0 and 168")

        fields["auto_close_warn_hours"] = warn_hours

    return _ticket_settings_update(guild_id, fields)


def set_ticket_ratings_enabled(guild_id, enabled):
    return _ticket_settings_update(
        guild_id, {"enable_ratings": 1 if enabled else 0}
    )


def set_ticket_triage_enabled(guild_id, enabled):
    return _ticket_settings_update(
        guild_id, {"auto_triage_enabled": 1 if enabled else 0}
    )


def touch_ticket_activity(ticket_id, activity_at=None):
    """Record activity on an open ticket and clear any warning marker."""
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET last_activity_at = ?, inactivity_warned_at = NULL "
        "WHERE ticket_id = ? AND status = 'open'",
        (activity_at or _ticket_now(), ticket_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def mark_ticket_inactivity_warned(ticket_id, warned_at=None):
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET inactivity_warned_at = ? "
        "WHERE ticket_id = ? AND status = 'open'",
        (warned_at or _ticket_now(), ticket_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def list_open_tickets_for_autoclose():
    """Open tickets whose guild has an auto-close window configured."""
    conn = db_connect()
    rows = conn.execute(
        f"{_TICKET_SELECT} WHERE status = 'open' AND guild_id IN ("
        "SELECT guild_id FROM ticket_settings WHERE auto_close_hours > 0) "
        "ORDER BY ticket_id ASC"
    ).fetchall()
    conn.close()
    return [_ticket_from_row(row) for row in rows]


def save_ticket_rating(ticket_id, rating, rated_at=None):
    """Store a 1..5 star rating once; False if invalid or already rated."""
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        return False

    if rating < 1 or rating > 5:
        return False

    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET rating = ?, rated_at = ? "
        "WHERE ticket_id = ? AND rating IS NULL",
        (rating, rated_at or _ticket_now(), ticket_id),
    )
    conn.commit()
    saved = cursor.rowcount == 1
    conn.close()
    return saved


def save_ticket_rating_feedback(ticket_id, feedback):
    feedback = str(feedback or "").strip()[:500] or None
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE tickets SET rating_feedback = ? WHERE ticket_id = ?",
        (feedback, ticket_id),
    )
    conn.commit()
    saved = cursor.rowcount == 1
    conn.close()
    return saved


def list_closed_unrated_tickets(guild_id=None):
    """Closed tickets still awaiting an opener rating (startup restore)."""
    query = (
        f"{_TICKET_SELECT} WHERE status = 'closed' AND rating IS NULL"
    )
    params = []

    if guild_id is not None:
        query += " AND guild_id = ?"
        params.append(guild_id)

    query += " ORDER BY ticket_id ASC"
    conn = db_connect()
    rows = conn.execute(query, tuple(params)).fetchall()
    conn.close()
    return [_ticket_from_row(row) for row in rows]


def get_ticket_guild_stats(guild_id):
    """Aggregate ticket counts and rating averages for one guild."""
    conn = db_connect()
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN status = 'closed' THEN 1 ELSE 0 END), 0), "
        "COUNT(*), AVG(CASE WHEN rating IS NOT NULL THEN rating END), "
        "COALESCE(SUM(CASE WHEN rating IS NOT NULL THEN 1 ELSE 0 END), 0) "
        "FROM tickets WHERE guild_id = ?",
        (guild_id,),
    ).fetchone()
    conn.close()
    open_count = int(row[0] or 0)
    closed_count = int(row[1] or 0)
    return {
        "open": open_count,
        "closed": closed_count,
        "total": int(row[2] or 0),
        "avg_rating": float(row[3]) if row[3] is not None else None,
        "rating_count": int(row[4] or 0),
    }


def get_ticket_staff_stats(guild_id):
    """Per-staff claimed/closed/open counts and rating averages."""
    conn = db_connect()
    rows = conn.execute(
        "SELECT user_id, "
        "SUM(claimed) AS claimed, SUM(closed) AS closed, "
        "SUM(open_claimed) AS open_count, "
        "AVG(CASE WHEN rating IS NOT NULL THEN rating END), "
        "SUM(CASE WHEN rating IS NOT NULL THEN 1 ELSE 0 END) "
        "FROM ("
        "SELECT claimed_by AS user_id, 1 AS claimed, 0 AS closed, "
        "0 AS open_claimed, NULL AS rating "
        "FROM tickets WHERE guild_id = ? AND claimed_by IS NOT NULL "
        "UNION ALL "
        "SELECT closed_by AS user_id, 0, 1, 0, rating "
        "FROM tickets WHERE guild_id = ? AND closed_by IS NOT NULL "
        "UNION ALL "
        "SELECT claimed_by AS user_id, 0, 0, 1, NULL "
        "FROM tickets WHERE guild_id = ? AND claimed_by IS NOT NULL "
        "AND status = 'open'"
        ") GROUP BY user_id ORDER BY claimed DESC, closed DESC, user_id ASC",
        (guild_id, guild_id, guild_id),
    ).fetchall()
    conn.close()
    stats = []

    for row in rows:
        stats.append(
            TicketStaffStats(
                user_id=row[0],
                claimed=int(row[1] or 0),
                closed=int(row[2] or 0),
                open=int(row[3] or 0),
                avg_rating=float(row[4]) if row[4] is not None else None,
                rating_count=int(row[5] or 0),
            )
        )

    return stats


def _ticket_snippet_slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return slug[:50].strip("-")


def _ticket_snippet_from_row(row):
    return TicketSnippet(
        snippet_id=int(row[0]),
        guild_id=row[1],
        name=row[2],
        content=row[3],
        created_by=row[4],
        created_at=row[5],
    )


_TICKET_SNIPPET_SELECT = (
    "SELECT snippet_id, guild_id, name, content, created_by, created_at "
    "FROM ticket_snippets"
)


def save_ticket_snippet(guild_id, name, content, created_by=None):
    """Upsert a saved snippet by lowercase slug name; returns snippet_id."""
    slug = _ticket_snippet_slug(name)

    if not slug:
        raise ValueError("snippet name is required")

    content = str(content or "").strip()

    if not content:
        raise ValueError("snippet content is required")

    if len(content) > 1500:
        raise ValueError("snippet content must be 1500 characters or fewer")

    conn = db_connect()
    conn.execute(
        "INSERT INTO ticket_snippets "
        "(guild_id, name, content, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id, name) DO UPDATE SET "
        "content = excluded.content, created_by = excluded.created_by",
        (guild_id, slug, content, created_by, _ticket_now()),
    )
    row = conn.execute(
        f"{_TICKET_SNIPPET_SELECT} WHERE guild_id = ? AND name = ?",
        (guild_id, slug),
    ).fetchone()
    conn.commit()
    conn.close()
    return int(row[0])


def get_ticket_snippet(guild_id, name):
    slug = _ticket_snippet_slug(name)

    if not slug:
        return None

    conn = db_connect()
    row = conn.execute(
        f"{_TICKET_SNIPPET_SELECT} WHERE guild_id = ? AND name = ?",
        (guild_id, slug),
    ).fetchone()
    conn.close()
    return _ticket_snippet_from_row(row) if row is not None else None


def list_ticket_snippets(guild_id):
    conn = db_connect()
    rows = conn.execute(
        f"{_TICKET_SNIPPET_SELECT} WHERE guild_id = ? ORDER BY name ASC",
        (guild_id,),
    ).fetchall()
    conn.close()
    return [_ticket_snippet_from_row(row) for row in rows]


def delete_ticket_snippet(guild_id, name):
    slug = _ticket_snippet_slug(name)

    if not slug:
        return False

    conn = db_connect()
    cursor = conn.execute(
        "DELETE FROM ticket_snippets WHERE guild_id = ? AND name = ?",
        (guild_id, slug),
    )
    conn.commit()
    deleted = cursor.rowcount == 1
    conn.close()
    return deleted


def count_ticket_snippets(guild_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT COUNT(*) FROM ticket_snippets WHERE guild_id = ?", (guild_id,)
    ).fetchone()
    conn.close()
    return int(row[0] or 0) if row is not None else 0


# --- COMMUNITY APPLICATIONS ---
APPLICATION_FIELD_TYPES = ("short", "paragraph", "yes_no", "choice")
APPLICATION_SUBMISSION_STATUSES = (
    "pending",
    "accepted",
    "denied",
    "hold",
    "withdrawn",
)
APPLICATION_SLUG_MAX_LENGTH = 50
APPLICATION_TITLE_MAX_LENGTH = 100
APPLICATION_DESCRIPTION_MAX_LENGTH = 1000
APPLICATION_BUTTON_LABEL_MAX_LENGTH = 80
APPLICATION_PROMPT_MAX_LENGTH = 500
APPLICATION_PLACEHOLDER_MAX_LENGTH = 100
APPLICATION_OPTION_MAX_LENGTH = 100
APPLICATION_QUESTION_MAX_LENGTH = 4000
APPLICATION_QUESTIONS_MAX = 25
APPLICATION_CHOICE_MIN_OPTIONS = 2
APPLICATION_CHOICE_MAX_OPTIONS = 20
_UNSET_APPLICATION = object()


@dataclass(frozen=True)
class ApplicationForm:
    form_id: int
    guild_id: int
    slug: str
    title: str
    description: str = None
    panel_channel_id: int = None
    panel_message_id: int = None
    review_channel_id: int = None
    reviewer_role_id: int = None
    accept_role_id: int = None
    remove_role_id: int = None
    required_role_id: int = None
    min_account_days: int = 0
    cooldown_hours: int = 0
    button_label: str = "Apply"
    button_emoji: str = None
    is_open: bool = True
    created_by: int = None
    created_at: str = None
    updated_at: str = None
    verification_mode: bool = False
    account_age_warning_days: int = 0


@dataclass(frozen=True)
class ApplicationQuestion:
    question_id: int
    form_id: int
    guild_id: int
    position: int
    prompt: str
    field_type: str
    options_json: str = None
    is_required: bool = True
    placeholder: str = None
    max_length: int = None
    created_at: str = None

    @property
    def options(self):
        if not self.options_json:
            return ()

        try:
            values = json.loads(self.options_json)
        except (TypeError, ValueError):
            return ()

        if not isinstance(values, list):
            return ()

        return tuple(str(value) for value in values)


@dataclass(frozen=True)
class ApplicationSubmission:
    submission_id: int
    form_id: int
    guild_id: int
    applicant_id: int
    status: str = "pending"
    review_channel_id: int = None
    review_message_id: int = None
    reviewer_id: int = None
    review_reason: str = None
    interview_ticket_id: int = None
    created_at: str = None
    reviewed_at: str = None


@dataclass(frozen=True)
class ApplicationAnswer:
    answer_id: int
    submission_id: int
    question_id: int
    question_snapshot: str
    answer_text: str
    position: int


@dataclass(frozen=True)
class ApplicationReviewerStat:
    user_id: int
    accepted: int = 0
    denied: int = 0
    hold: int = 0

    @property
    def decided(self):
        return self.accepted + self.denied

    @property
    def total(self):
        return self.accepted + self.denied + self.hold


def _application_now():
    return datetime.datetime.now(_config.IST).isoformat()


def application_slug(value):
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return slug[:APPLICATION_SLUG_MAX_LENGTH].strip("-")


def _application_int_or_none(value, field_name):
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be an integer") from None


def _application_non_negative_int(value, field_name):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be an integer") from None

    if number < 0:
        raise ValueError(f"{field_name} must be zero or greater")

    return number


def _application_text(value, field_name, max_length, *, required=False):
    text = str(value).strip() if value is not None else ""

    if not text:
        if required:
            raise ValueError(f"{field_name} is required")

        return None

    if len(text) > max_length:
        raise ValueError(
            f"{field_name} must be {max_length} characters or fewer"
        )

    return text


_APPLICATION_FORM_SELECT = (
    "SELECT form_id, guild_id, slug, title, description, panel_channel_id, "
    "panel_message_id, review_channel_id, reviewer_role_id, accept_role_id, "
    "remove_role_id, required_role_id, min_account_days, cooldown_hours, "
    "button_label, button_emoji, is_open, created_by, created_at, updated_at, "
    "verification_mode, account_age_warning_days "
    "FROM application_forms"
)


def _application_form_from_row(row):
    return ApplicationForm(
        form_id=int(row[0]),
        guild_id=row[1],
        slug=row[2],
        title=row[3],
        description=row[4],
        panel_channel_id=row[5],
        panel_message_id=row[6],
        review_channel_id=row[7],
        reviewer_role_id=row[8],
        accept_role_id=row[9],
        remove_role_id=row[10],
        required_role_id=row[11],
        min_account_days=int(row[12] or 0),
        cooldown_hours=int(row[13] or 0),
        button_label=row[14] or "Apply",
        button_emoji=row[15],
        is_open=bool(row[16]) if row[16] is not None else True,
        created_by=row[17],
        created_at=row[18],
        updated_at=row[19],
        verification_mode=bool(row[20]),
        account_age_warning_days=int(row[21] or 0),
    )


def create_application_form(
    guild_id,
    slug,
    title,
    *,
    description=None,
    review_channel_id=None,
    reviewer_role_id=None,
    accept_role_id=None,
    remove_role_id=None,
    required_role_id=None,
    min_account_days=0,
    cooldown_hours=0,
    button_label="Apply",
    button_emoji=None,
    created_by=None,
    verification_mode=False,
    account_age_warning_days=0,
):
    cleaned_slug = application_slug(slug)

    if not cleaned_slug:
        raise ValueError("slug is required")

    cleaned_title = _application_text(
        title,
        "title",
        APPLICATION_TITLE_MAX_LENGTH,
        required=True,
    )
    cleaned_description = _application_text(
        description,
        "description",
        APPLICATION_DESCRIPTION_MAX_LENGTH,
    )
    cleaned_button_label = (
        _application_text(
            button_label,
            "button label",
            APPLICATION_BUTTON_LABEL_MAX_LENGTH,
        )
        or "Apply"
    )
    cleaned_button_emoji = (
        str(button_emoji).strip() or None
        if button_emoji is not None
        else None
    )
    min_days = _application_non_negative_int(
        min_account_days, "min_account_days"
    )
    cooldown = _application_non_negative_int(
        cooldown_hours, "cooldown_hours"
    )
    review_channel = _application_int_or_none(
        review_channel_id, "review_channel_id"
    )
    reviewer_role = _application_int_or_none(
        reviewer_role_id, "reviewer_role_id"
    )
    accept_role = _application_int_or_none(accept_role_id, "accept_role_id")
    remove_role = _application_int_or_none(remove_role_id, "remove_role_id")
    required_role = _application_int_or_none(
        required_role_id, "required_role_id"
    )
    verification = 1 if verification_mode else 0
    warning_days = _application_non_negative_int(
        account_age_warning_days, "account_age_warning_days"
    )

    if verification and accept_role is None:
        raise ValueError("verification mode requires accept_role_id")
    if (
        accept_role is not None
        and remove_role is not None
        and accept_role == remove_role
    ):
        raise ValueError("accept_role_id and remove_role_id must be different")

    conn = db_connect()

    try:
        existing = conn.execute(
            "SELECT form_id FROM application_forms "
            "WHERE guild_id = ? AND slug = ?",
            (guild_id, cleaned_slug),
        ).fetchone()

        if existing is not None:
            raise ValueError("a form with that slug already exists")

        now = _application_now()
        cursor = conn.execute(
            "INSERT INTO application_forms "
            "(guild_id, slug, title, description, review_channel_id, "
            "reviewer_role_id, accept_role_id, remove_role_id, "
            "required_role_id, min_account_days, cooldown_hours, "
            "button_label, button_emoji, is_open, created_by, created_at, "
            "updated_at, verification_mode, account_age_warning_days) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
            (
                guild_id,
                cleaned_slug,
                cleaned_title,
                cleaned_description,
                review_channel,
                reviewer_role,
                accept_role,
                remove_role,
                required_role,
                min_days,
                cooldown,
                cleaned_button_label,
                cleaned_button_emoji,
                created_by,
                now,
                now,
                verification,
                warning_days,
            ),
        )
        form_id = int(cursor.lastrowid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return form_id


def get_application_form(form_id):
    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_FORM_SELECT} WHERE form_id = ?", (form_id,)
    ).fetchone()
    conn.close()
    return _application_form_from_row(row) if row is not None else None


def get_application_form_by_slug(guild_id, slug):
    cleaned_slug = application_slug(slug)

    if not cleaned_slug:
        return None

    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_FORM_SELECT} WHERE guild_id = ? AND slug = ?",
        (guild_id, cleaned_slug),
    ).fetchone()
    conn.close()
    return _application_form_from_row(row) if row is not None else None


def list_application_forms(guild_id=None):
    conn = db_connect()

    if guild_id is None:
        rows = conn.execute(
            f"{_APPLICATION_FORM_SELECT} ORDER BY form_id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            f"{_APPLICATION_FORM_SELECT} WHERE guild_id = ? "
            "ORDER BY form_id ASC",
            (guild_id,),
        ).fetchall()

    conn.close()
    return [_application_form_from_row(row) for row in rows]


def list_application_panel_forms():
    """Persisted forms that have a live panel message to restore on startup."""
    conn = db_connect()
    rows = conn.execute(
        f"{_APPLICATION_FORM_SELECT} WHERE panel_message_id IS NOT NULL "
        "ORDER BY form_id ASC"
    ).fetchall()
    conn.close()
    return [_application_form_from_row(row) for row in rows]


def update_application_form(
    form_id,
    *,
    title=_UNSET_APPLICATION,
    description=_UNSET_APPLICATION,
    review_channel_id=_UNSET_APPLICATION,
    reviewer_role_id=_UNSET_APPLICATION,
    accept_role_id=_UNSET_APPLICATION,
    remove_role_id=_UNSET_APPLICATION,
    required_role_id=_UNSET_APPLICATION,
    min_account_days=_UNSET_APPLICATION,
    cooldown_hours=_UNSET_APPLICATION,
    button_label=_UNSET_APPLICATION,
    button_emoji=_UNSET_APPLICATION,
    verification_mode=_UNSET_APPLICATION,
    account_age_warning_days=_UNSET_APPLICATION,
):
    fields = {}

    if title is not _UNSET_APPLICATION:
        fields["title"] = _application_text(
            title,
            "title",
            APPLICATION_TITLE_MAX_LENGTH,
            required=True,
        )

    if description is not _UNSET_APPLICATION:
        fields["description"] = _application_text(
            description,
            "description",
            APPLICATION_DESCRIPTION_MAX_LENGTH,
        )

    for field_name, value in (
        ("review_channel_id", review_channel_id),
        ("reviewer_role_id", reviewer_role_id),
        ("accept_role_id", accept_role_id),
        ("remove_role_id", remove_role_id),
        ("required_role_id", required_role_id),
    ):
        if value is not _UNSET_APPLICATION:
            fields[field_name] = _application_int_or_none(value, field_name)

    if min_account_days is not _UNSET_APPLICATION:
        fields["min_account_days"] = _application_non_negative_int(
            min_account_days, "min_account_days"
        )

    if cooldown_hours is not _UNSET_APPLICATION:
        fields["cooldown_hours"] = _application_non_negative_int(
            cooldown_hours, "cooldown_hours"
        )

    if button_label is not _UNSET_APPLICATION:
        cleaned = _application_text(
            button_label,
            "button label",
            APPLICATION_BUTTON_LABEL_MAX_LENGTH,
        )

        if not cleaned:
            raise ValueError("button label is required")

        fields["button_label"] = cleaned

    if button_emoji is not _UNSET_APPLICATION:
        fields["button_emoji"] = (
            str(button_emoji).strip() or None
            if button_emoji is not None
            else None
        )

    if verification_mode is not _UNSET_APPLICATION:
        fields["verification_mode"] = 1 if verification_mode else 0

    if account_age_warning_days is not _UNSET_APPLICATION:
        fields["account_age_warning_days"] = _application_non_negative_int(
            account_age_warning_days, "account_age_warning_days"
        )

    conn = db_connect()

    try:
        existing = conn.execute(
            "SELECT form_id, accept_role_id, remove_role_id, verification_mode "
            "FROM application_forms WHERE form_id = ?",
            (form_id,),
        ).fetchone()

        if existing is None:
            return False

        effective_accept = fields.get("accept_role_id", existing[1])
        effective_remove = fields.get("remove_role_id", existing[2])
        effective_verification = fields.get(
            "verification_mode", int(existing[3] or 0)
        )

        if effective_verification and effective_accept is None:
            raise ValueError("verification mode requires accept_role_id")
        if (
            effective_accept is not None
            and effective_remove is not None
            and effective_accept == effective_remove
        ):
            raise ValueError(
                "accept_role_id and remove_role_id must be different"
            )

        if not fields:
            return True

        assignments = [f"{name} = ?" for name in fields]
        assignments.append("updated_at = ?")
        values = list(fields.values())
        values.extend((_application_now(), form_id))
        conn.execute(
            "UPDATE application_forms SET " + ", ".join(assignments)
            + " WHERE form_id = ?",
            values,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


def set_application_form_panel(form_id, channel_id, message_id):
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE application_forms SET panel_channel_id = ?, "
        "panel_message_id = ?, updated_at = ? WHERE form_id = ?",
        (channel_id, message_id, _application_now(), form_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def set_application_form_open(form_id, is_open):
    conn = db_connect()
    cursor = conn.execute(
        "UPDATE application_forms SET is_open = ?, updated_at = ? "
        "WHERE form_id = ?",
        (1 if is_open else 0, _application_now(), form_id),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def delete_application_form(form_id):
    """Delete a form and its questions; keep submission history intact."""
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE application_answers SET question_id = NULL "
            "WHERE question_id IN "
            "(SELECT question_id FROM application_questions WHERE form_id = ?)",
            (form_id,),
        )
        conn.execute(
            "DELETE FROM application_questions WHERE form_id = ?", (form_id,)
        )
        cursor = conn.execute(
            "DELETE FROM application_forms WHERE form_id = ?", (form_id,)
        )
        conn.commit()
        deleted = cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


_APPLICATION_QUESTION_SELECT = (
    "SELECT question_id, form_id, guild_id, position, prompt, field_type, "
    "options_json, is_required, placeholder, max_length, created_at "
    "FROM application_questions"
)


def _application_question_from_row(row):
    return ApplicationQuestion(
        question_id=int(row[0]),
        form_id=row[1],
        guild_id=row[2],
        position=int(row[3]),
        prompt=row[4],
        field_type=row[5],
        options_json=row[6],
        is_required=bool(row[7]) if row[7] is not None else True,
        placeholder=row[8],
        max_length=int(row[9]) if row[9] is not None else None,
        created_at=row[10],
    )


def _application_choice_options(options):
    if options is None:
        raise ValueError("choice questions require 2 to 20 options")

    if isinstance(options, str):
        raw_values = [part.strip() for part in options.split(",")]
    else:
        try:
            raw_values = [str(item).strip() for item in options]
        except TypeError:
            raise ValueError(
                "choice questions require 2 to 20 options"
            ) from None

    cleaned = [value for value in raw_values if value]

    if len(cleaned) < APPLICATION_CHOICE_MIN_OPTIONS:
        raise ValueError(
            f"choice questions require at least "
            f"{APPLICATION_CHOICE_MIN_OPTIONS} options"
        )

    if len(cleaned) > APPLICATION_CHOICE_MAX_OPTIONS:
        raise ValueError(
            f"choice questions allow at most "
            f"{APPLICATION_CHOICE_MAX_OPTIONS} options"
        )

    if len(set(cleaned)) != len(cleaned):
        raise ValueError("choice options must be unique")

    for value in cleaned:
        if len(value) > APPLICATION_OPTION_MAX_LENGTH:
            raise ValueError(
                f"each choice option must be "
                f"{APPLICATION_OPTION_MAX_LENGTH} characters or fewer"
            )

    return cleaned


def add_application_question(
    form_id,
    guild_id,
    prompt,
    field_type,
    *,
    options=None,
    required=True,
    placeholder=None,
    max_length=None,
):
    if field_type not in APPLICATION_FIELD_TYPES:
        raise ValueError("invalid question field type")

    cleaned_prompt = _application_text(
        prompt,
        "prompt",
        APPLICATION_PROMPT_MAX_LENGTH,
        required=True,
    )
    cleaned_placeholder = _application_text(
        placeholder,
        "placeholder",
        APPLICATION_PLACEHOLDER_MAX_LENGTH,
    )

    if max_length is not None:
        try:
            max_length = int(max_length)
        except (TypeError, ValueError):
            raise ValueError("max_length must be an integer") from None

        if (
            max_length < 1
            or max_length > APPLICATION_QUESTION_MAX_LENGTH
        ):
            raise ValueError(
                "max_length must be between 1 and "
                f"{APPLICATION_QUESTION_MAX_LENGTH}"
            )

    if field_type == "choice":
        options_json = json.dumps(_application_choice_options(options))
    else:
        if options is not None:
            raise ValueError(
                "options are only valid for choice questions"
            )

        options_json = None

    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        form = conn.execute(
            "SELECT guild_id FROM application_forms WHERE form_id = ?",
            (form_id,),
        ).fetchone()

        if form is None or form[0] != guild_id:
            raise ValueError("form not found")

        count = conn.execute(
            "SELECT COUNT(*) FROM application_questions WHERE form_id = ?",
            (form_id,),
        ).fetchone()[0]

        if int(count or 0) >= APPLICATION_QUESTIONS_MAX:
            raise ValueError(
                f"a form can have at most {APPLICATION_QUESTIONS_MAX} "
                "questions"
            )

        next_position = conn.execute(
            "SELECT COALESCE(MAX(position), 0) + 1 "
            "FROM application_questions WHERE form_id = ?",
            (form_id,),
        ).fetchone()[0]
        cursor = conn.execute(
            "INSERT INTO application_questions "
            "(form_id, guild_id, position, prompt, field_type, options_json, "
            "is_required, placeholder, max_length, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                form_id,
                guild_id,
                int(next_position),
                cleaned_prompt,
                field_type,
                options_json,
                1 if required else 0,
                cleaned_placeholder,
                max_length,
                _application_now(),
            ),
        )
        question_id = int(cursor.lastrowid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return question_id


def get_application_question(question_id):
    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_QUESTION_SELECT} WHERE question_id = ?",
        (question_id,),
    ).fetchone()
    conn.close()
    return _application_question_from_row(row) if row is not None else None


def list_application_questions(form_id):
    conn = db_connect()
    rows = conn.execute(
        f"{_APPLICATION_QUESTION_SELECT} WHERE form_id = ? "
        "ORDER BY position ASC, question_id ASC",
        (form_id,),
    ).fetchall()
    conn.close()
    return [_application_question_from_row(row) for row in rows]


def count_application_questions(form_id):
    conn = db_connect()
    row = conn.execute(
        "SELECT COUNT(*) FROM application_questions WHERE form_id = ?",
        (form_id,),
    ).fetchone()
    conn.close()
    return int(row[0] or 0) if row is not None else 0


def _renumber_application_questions(conn, form_id):
    rows = conn.execute(
        "SELECT question_id FROM application_questions WHERE form_id = ? "
        "ORDER BY position ASC, question_id ASC",
        (form_id,),
    ).fetchall()

    for index, row in enumerate(rows, start=1):
        conn.execute(
            "UPDATE application_questions SET position = ? "
            "WHERE question_id = ?",
            (index, row[0]),
        )


def remove_application_question(form_id, position):
    try:
        position = int(position)
    except (TypeError, ValueError):
        return False

    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT question_id FROM application_questions "
            "WHERE form_id = ? AND position = ?",
            (form_id, position),
        ).fetchone()

        if row is None:
            conn.rollback()
            return False

        conn.execute(
            "UPDATE application_answers SET question_id = NULL "
            "WHERE question_id = ?",
            (row[0],),
        )
        conn.execute(
            "DELETE FROM application_questions WHERE question_id = ?",
            (row[0],),
        )
        _renumber_application_questions(conn, form_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


def move_application_question(form_id, position, new_position):
    try:
        position = int(position)
        new_position = int(new_position)
    except (TypeError, ValueError):
        return False

    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT question_id FROM application_questions "
            "WHERE form_id = ? ORDER BY position ASC, question_id ASC",
            (form_id,),
        ).fetchall()
        question_ids = [row[0] for row in rows]

        if (
            position < 1
            or position > len(question_ids)
            or new_position < 1
            or new_position > len(question_ids)
        ):
            conn.rollback()
            return False

        moved = question_ids.pop(position - 1)
        question_ids.insert(new_position - 1, moved)

        for index, question_id in enumerate(question_ids, start=1):
            conn.execute(
                "UPDATE application_questions SET position = ? "
                "WHERE question_id = ?",
                (index, question_id),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


_APPLICATION_SUBMISSION_SELECT = (
    "SELECT submission_id, form_id, guild_id, applicant_id, status, "
    "review_channel_id, review_message_id, reviewer_id, review_reason, "
    "interview_ticket_id, created_at, reviewed_at "
    "FROM application_submissions"
)

_APPLICATION_ANSWER_SELECT = (
    "SELECT answer_id, submission_id, question_id, question_snapshot, "
    "answer_text, position FROM application_answers"
)


def _application_submission_from_row(row):
    return ApplicationSubmission(
        submission_id=int(row[0]),
        form_id=row[1],
        guild_id=row[2],
        applicant_id=row[3],
        status=row[4],
        review_channel_id=row[5],
        review_message_id=row[6],
        reviewer_id=row[7],
        review_reason=row[8],
        interview_ticket_id=row[9],
        created_at=row[10],
        reviewed_at=row[11],
    )


def _application_answer_from_row(row):
    return ApplicationAnswer(
        answer_id=int(row[0]),
        submission_id=row[1],
        question_id=row[2],
        question_snapshot=row[3],
        answer_text=row[4],
        position=int(row[5]),
    )


def _application_answer_parts(item, default_position):
    if isinstance(item, dict):
        question_id = item.get("question_id")
        question_snapshot = item.get("question_snapshot")
        answer_text = item.get("answer_text")
        position = item.get("position", default_position)
    elif hasattr(item, "question_snapshot"):
        question_id = getattr(item, "question_id", None)
        question_snapshot = getattr(item, "question_snapshot", None)
        answer_text = getattr(item, "answer_text", None)
        position = getattr(item, "position", default_position)
    else:
        try:
            question_id, question_snapshot, answer_text, position = item
        except (TypeError, ValueError):
            raise ValueError("invalid application answer row") from None

    question_id = _application_int_or_none(question_id, "question_id")
    snapshot = _application_text(
        question_snapshot,
        "question_snapshot",
        APPLICATION_PROMPT_MAX_LENGTH,
        required=True,
    )

    if answer_text is None:
        cleaned_answer = None
    else:
        cleaned_answer = str(answer_text).strip() or None

        if (
            cleaned_answer is not None
            and len(cleaned_answer) > APPLICATION_QUESTION_MAX_LENGTH
        ):
            raise ValueError(
                "answer_text must be "
                f"{APPLICATION_QUESTION_MAX_LENGTH} characters or fewer"
            )

    if position is None:
        position = default_position

    try:
        position = int(position)
    except (TypeError, ValueError):
        raise ValueError("position must be an integer") from None

    if position < 1:
        raise ValueError("position must be one or greater")

    return question_id, snapshot, cleaned_answer, position


def create_submission_with_answers(form_id, guild_id, applicant_id, answers):
    """Atomically insert a pending submission and its snapshot answers.

    ``answers`` is an iterable of mappings (or 4-tuples) containing
    ``question_id``, ``question_snapshot``, ``answer_text`` and ``position``.
    A missing position falls back to the 1-based order of the answers.
    """
    try:
        form_id = int(form_id)
        guild_id = int(guild_id)
        applicant_id = int(applicant_id)
    except (TypeError, ValueError):
        raise ValueError(
            "form_id, guild_id, and applicant_id must be integers"
        ) from None

    try:
        items = list(answers)
    except TypeError:
        raise ValueError("answers must be iterable") from None

    if not items:
        raise ValueError("at least one answer is required")

    now = _application_now()
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        form = conn.execute(
            "SELECT guild_id, verification_mode FROM application_forms "
            "WHERE form_id = ?",
            (form_id,),
        ).fetchone()

        if form is None or form[0] != guild_id:
            raise ValueError("form not found")

        if form[1]:
            active = conn.execute(
                "SELECT s.submission_id FROM application_submissions s "
                "JOIN application_forms f ON f.form_id = s.form_id "
                "AND f.guild_id = s.guild_id "
                "WHERE s.guild_id = ? AND s.applicant_id = ? "
                "AND s.status IN ('pending', 'hold') "
                "AND f.verification_mode = 1 LIMIT 1",
                (guild_id, applicant_id),
            ).fetchone()

            if active is not None:
                raise ValueError(
                    "you already have an active verification submission "
                    f"(#{int(active[0])})"
                )

        cursor = conn.execute(
            "INSERT INTO application_submissions "
            "(form_id, guild_id, applicant_id, status, created_at) "
            "VALUES (?, ?, ?, 'pending', ?)",
            (form_id, guild_id, applicant_id, now),
        )
        submission_id = int(cursor.lastrowid)
        seen_positions = set()

        for index, item in enumerate(items, start=1):
            question_id, snapshot, answer_text, position = (
                _application_answer_parts(item, index)
            )

            if position in seen_positions:
                raise ValueError("answer positions must be unique")

            seen_positions.add(position)
            conn.execute(
                "INSERT INTO application_answers "
                "(submission_id, question_id, question_snapshot, "
                "answer_text, position) VALUES (?, ?, ?, ?, ?)",
                (submission_id, question_id, snapshot, answer_text, position),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_submission(submission_id)


def get_submission(submission_id):
    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_SUBMISSION_SELECT} WHERE submission_id = ?",
        (submission_id,),
    ).fetchone()
    conn.close()
    return _application_submission_from_row(row) if row is not None else None


def list_submission_answers(submission_id):
    conn = db_connect()
    rows = conn.execute(
        f"{_APPLICATION_ANSWER_SELECT} WHERE submission_id = ? "
        "ORDER BY position ASC, answer_id ASC",
        (submission_id,),
    ).fetchall()
    conn.close()
    return [_application_answer_from_row(row) for row in rows]


def get_active_submission(guild_id, form_id, applicant_id):
    """Latest pending or hold submission for this applicant on this form."""
    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_SUBMISSION_SELECT} WHERE guild_id = ? AND "
        "form_id = ? AND applicant_id = ? AND status IN ('pending', 'hold') "
        "ORDER BY submission_id DESC LIMIT 1",
        (guild_id, form_id, applicant_id),
    ).fetchone()
    conn.close()
    return _application_submission_from_row(row) if row is not None else None


def get_active_verification_submission(guild_id, applicant_id):
    """Latest pending or hold submission on any verification-mode form."""
    conn = db_connect()
    row = conn.execute(
        "SELECT s.submission_id, s.form_id, s.guild_id, s.applicant_id, "
        "s.status, s.review_channel_id, s.review_message_id, s.reviewer_id, "
        "s.review_reason, s.interview_ticket_id, s.created_at, s.reviewed_at "
        "FROM application_submissions s JOIN application_forms f "
        "ON f.form_id = s.form_id AND f.guild_id = s.guild_id "
        "WHERE s.guild_id = ? AND s.applicant_id = ? "
        "AND s.status IN ('pending', 'hold') AND f.verification_mode = 1 "
        "ORDER BY s.submission_id DESC LIMIT 1",
        (guild_id, applicant_id),
    ).fetchone()
    conn.close()
    return _application_submission_from_row(row) if row is not None else None


def get_latest_submission(guild_id, form_id, applicant_id):
    """Most recent submission in any status.

    All submitted rows are considered, including denied, accepted, withdrawn,
    pending, and hold. Callers apply cooldowns to finished submissions while
    pending/hold rows are blocked by :func:`get_active_submission`.
    """
    conn = db_connect()
    row = conn.execute(
        f"{_APPLICATION_SUBMISSION_SELECT} WHERE guild_id = ? AND "
        "form_id = ? AND applicant_id = ? "
        "ORDER BY submission_id DESC LIMIT 1",
        (guild_id, form_id, applicant_id),
    ).fetchone()
    conn.close()
    return _application_submission_from_row(row) if row is not None else None


def list_user_submissions(guild_id, applicant_id, limit=25):
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 25

    if limit <= 0:
        return []

    limit = min(limit, 100)
    conn = db_connect()
    rows = conn.execute(
        f"{_APPLICATION_SUBMISSION_SELECT} WHERE guild_id = ? AND "
        "applicant_id = ? ORDER BY submission_id DESC LIMIT ?",
        (guild_id, applicant_id, limit),
    ).fetchall()
    conn.close()
    return [_application_submission_from_row(row) for row in rows]


def withdraw_submission(submission_id, guild_id, applicant_id):
    """Mark an applicant's own pending submission as withdrawn."""
    conn = db_connect()

    try:
        cursor = conn.execute(
            "UPDATE application_submissions SET status = 'withdrawn' "
            "WHERE submission_id = ? AND guild_id = ? AND applicant_id = ? "
            "AND status = 'pending'",
            (submission_id, guild_id, applicant_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_submission_review_message(submission_id, channel_id, message_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "UPDATE application_submissions "
            "SET review_channel_id = ?, review_message_id = ? "
            "WHERE submission_id = ?",
            (int(channel_id), int(message_id), int(submission_id)),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def review_submission(
    submission_id, guild_id, new_status, *, reviewer_id, reason=None
):
    if new_status not in ("accepted", "denied", "hold"):
        raise ValueError(f"invalid review status: {new_status}")

    allowed_from = ("pending",) if new_status == "hold" else ("pending", "hold")
    placeholders = ", ".join("?" for _ in allowed_from)
    now_iso = _application_now()
    cleaned_reason = str(reason).strip() if reason is not None else None
    cleaned_reason = cleaned_reason or None

    conn = db_connect()
    try:
        cur = conn.execute(
            f"UPDATE application_submissions "
            f"SET status = ?, reviewer_id = ?, review_reason = ?, "
            f"reviewed_at = ? "
            f"WHERE submission_id = ? AND guild_id = ? "
            f"AND status IN ({placeholders})",
            (
                new_status,
                int(reviewer_id),
                cleaned_reason,
                now_iso,
                int(submission_id),
                int(guild_id),
                *allowed_from,
            ),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def list_open_review_submissions():
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT submission_id, form_id, guild_id, applicant_id, status, "
            "review_channel_id, review_message_id, reviewer_id, review_reason, "
            "interview_ticket_id, created_at, reviewed_at "
            "FROM application_submissions "
            "WHERE status IN ('pending', 'hold') "
            "AND review_channel_id IS NOT NULL "
            "AND review_message_id IS NOT NULL "
            "ORDER BY submission_id ASC"
        ).fetchall()
        return [_application_submission_from_row(row) for row in rows]
    finally:
        conn.close()


def set_submission_interview_ticket(submission_id, guild_id, ticket_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "UPDATE application_submissions "
            "SET interview_ticket_id = ? "
            "WHERE submission_id = ? AND guild_id = ? "
            "AND interview_ticket_id IS NULL",
            (int(ticket_id), int(submission_id), int(guild_id)),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def list_guild_submissions(guild_id, *, statuses=None, form_id=None, limit=25):
    """Return ApplicationSubmission rows for a guild, optionally filtered.

    Results are ordered oldest-first (submission_id ASC). Returns empty list if
    limit <= 0.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 25

    if limit <= 0:
        return []

    limit = min(limit, 100)

    conn = db_connect()
    try:
        where_clauses = ["guild_id = ?"]
        params = [int(guild_id)]

        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            where_clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)

        if form_id is not None:
            where_clauses.append("form_id = ?")
            params.append(int(form_id))

        where_sql = " AND ".join(where_clauses)
        query = (
            f"{_APPLICATION_SUBMISSION_SELECT} WHERE {where_sql} "
            f"ORDER BY submission_id ASC LIMIT ?"
        )
        params.append(limit)

        rows = conn.execute(query, params).fetchall()
        return [_application_submission_from_row(row) for row in rows]
    finally:
        conn.close()


def list_application_export_submissions(
    guild_id,
    *,
    status=None,
    form_id=None,
    form_ids=None,
    submission_id=None,
    limit=100,
):
    """Return guild-scoped application submissions for export.

    ``submission_id`` is exclusive of ``form_id``/``form_ids`` and any
    non-``all`` status filter. Results are ordered oldest-first.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 100

    if limit <= 0:
        return []

    cleaned_status = None if status in (None, "", "all") else str(status).strip().lower()

    if cleaned_status is not None and cleaned_status not in APPLICATION_SUBMISSION_STATUSES:
        raise ValueError(f"invalid application status: {cleaned_status}")

    if form_id is not None and form_ids is not None:
        raise ValueError("form_id and form_ids are mutually exclusive")

    if submission_id is not None and (
        form_id is not None or form_ids is not None or cleaned_status is not None
    ):
        raise ValueError(
            "submission_id cannot be combined with form or status filters"
        )

    conn = db_connect()
    try:
        where_clauses = ["guild_id = ?"]
        params = [int(guild_id)]

        if submission_id is not None:
            where_clauses.append("submission_id = ?")
            params.append(int(submission_id))

        if cleaned_status is not None:
            where_clauses.append("status = ?")
            params.append(cleaned_status)

        if form_id is not None:
            where_clauses.append("form_id = ?")
            params.append(int(form_id))
        elif form_ids is not None:
            ids = [int(item) for item in form_ids]

            if not ids:
                return []

            placeholders = ", ".join("?" for _ in ids)
            where_clauses.append(f"form_id IN ({placeholders})")
            params.extend(ids)

        query = (
            f"{_APPLICATION_SUBMISSION_SELECT} WHERE "
            + " AND ".join(where_clauses)
            + " ORDER BY submission_id ASC LIMIT ?"
        )
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [_application_submission_from_row(row) for row in rows]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _application_parse_utc_datetime(value):
    if value is None:
        return None

    if isinstance(value, datetime.datetime):
        parsed = value
    else:
        text = str(value).strip()

        if not text:
            return None

        if text.endswith("Z"):
            text = text[:-1] + "+00:00"

        try:
            parsed = datetime.datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)

    return parsed.astimezone(datetime.timezone.utc)


def _empty_application_guild_stats():
    return {
        "total": 0,
        "pending": 0,
        "accepted": 0,
        "denied": 0,
        "hold": 0,
        "withdrawn": 0,
        "decided": 0,
        "acceptance_rate": None,
        "average_review_seconds": None,
        "reviewed_count": 0,
        "top_reviewers": [],
    }


def get_application_guild_stats(
    guild_id,
    *,
    form_id=None,
    form_ids=None,
    since=None,
):
    """Aggregate guild application stats with Python UTC timestamp parsing."""
    since_utc = None

    if since is not None:
        since_utc = _application_parse_utc_datetime(since)

        if since_utc is None:
            raise ValueError("since must be a valid datetime")

    if form_id is not None and form_ids is not None:
        raise ValueError("form_id and form_ids are mutually exclusive")

    normalized_form_ids = None

    if form_ids is not None:
        normalized_form_ids = [int(item) for item in form_ids]

        if not normalized_form_ids:
            return _empty_application_guild_stats()

    conn = db_connect()
    try:
        where_clauses = ["guild_id = ?"]
        params = [int(guild_id)]

        if form_id is not None:
            where_clauses.append("form_id = ?")
            params.append(int(form_id))
        elif normalized_form_ids is not None:
            placeholders = ", ".join("?" for _ in normalized_form_ids)
            where_clauses.append(f"form_id IN ({placeholders})")
            params.extend(normalized_form_ids)

        rows = conn.execute(
            "SELECT status, reviewer_id, created_at, reviewed_at "
            "FROM application_submissions WHERE "
            + " AND ".join(where_clauses),
            params,
        ).fetchall()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    counts = {status: 0 for status in APPLICATION_SUBMISSION_STATUSES}
    reviewer_counts = {}
    durations = []
    total = 0

    for status, reviewer_id, created_at, reviewed_at in rows:
        created_utc = _application_parse_utc_datetime(created_at)

        if since_utc is not None:
            if created_utc is None or created_utc < since_utc:
                continue

        total += 1
        status_key = str(status or "").lower()

        if status_key in counts:
            counts[status_key] += 1
        else:
            counts[status_key] = counts.get(status_key, 0) + 1

        if reviewer_id is not None and status_key in ("accepted", "denied", "hold"):
            bucket = reviewer_counts.get(reviewer_id)

            if bucket is None:
                bucket = {"accepted": 0, "denied": 0, "hold": 0}
                reviewer_counts[reviewer_id] = bucket

            bucket[status_key] += 1

        reviewed_utc = _application_parse_utc_datetime(reviewed_at)
        staff_reviewed = (
            reviewer_id is not None
            and created_utc is not None
            and reviewed_utc is not None
            and reviewed_utc >= created_utc
        )

        if staff_reviewed:
            durations.append((reviewed_utc - created_utc).total_seconds())

    accepted = counts.get("accepted", 0)
    denied = counts.get("denied", 0)
    decided = accepted + denied
    acceptance_rate = (accepted / decided) if decided else None
    top_reviewers = [
        ApplicationReviewerStat(
            user_id=int(user_id),
            accepted=values["accepted"],
            denied=values["denied"],
            hold=values["hold"],
        )
        for user_id, values in reviewer_counts.items()
    ]
    top_reviewers.sort(
        key=lambda item: (
            -item.decided,
            -item.accepted,
            -item.hold,
            item.user_id,
        )
    )

    return {
        "total": total,
        "pending": counts.get("pending", 0),
        "accepted": accepted,
        "denied": denied,
        "hold": counts.get("hold", 0),
        "withdrawn": counts.get("withdrawn", 0),
        "decided": decided,
        "acceptance_rate": acceptance_rate,
        "average_review_seconds": (
            (sum(durations) / len(durations)) if durations else None
        ),
        "reviewed_count": len(durations),
        "top_reviewers": top_reviewers,
    }


def get_submission_by_interview_ticket(ticket_id, guild_id=None):
    """Return the application submission linked to an interview ticket."""
    if ticket_id is None:
        return None

    conn = db_connect()
    try:
        clauses = ["interview_ticket_id = ?"]
        params = [int(ticket_id)]

        if guild_id is not None:
            clauses.append("guild_id = ?")
            params.append(int(guild_id))

        row = conn.execute(
            f"{_APPLICATION_SUBMISSION_SELECT} WHERE "
            + " AND ".join(clauses)
            + " ORDER BY submission_id DESC LIMIT 1",
            params,
        ).fetchone()
        return _application_submission_from_row(row) if row is not None else None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --- COMMUNITY VERIFICATION ---
VERIFICATION_MODES = ("button", "math", "code", "keyword")
VERIFICATION_DEFAULT_MODE = "button"
VERIFICATION_DEFAULT_PANEL_TITLE = "Server Verification"
VERIFICATION_DEFAULT_PANEL_DESCRIPTION = (
    "Click Verify below to unlock the server."
)
VERIFICATION_DEFAULT_BUTTON_LABEL = "Verify"
VERIFICATION_PANEL_TITLE_MAX_LENGTH = 256
VERIFICATION_PANEL_DESCRIPTION_MAX_LENGTH = 1024
VERIFICATION_BUTTON_LABEL_MAX_LENGTH = 80
VERIFICATION_MIN_ACCOUNT_AGE_MAX_DAYS = 3650
VERIFICATION_MAX_ATTEMPTS_MIN = 1
VERIFICATION_MAX_ATTEMPTS_MAX = 10
VERIFICATION_COOLDOWN_MAX_SECONDS = 3600


@dataclass(frozen=True)
class VerificationConfig:
    guild_id: int
    enabled: bool = False
    mode: str = VERIFICATION_DEFAULT_MODE
    verified_role_id: int = None
    unverified_role_id: int = None
    channel_id: int = None
    panel_message_id: int = None
    log_channel_id: int = None
    min_account_age_days: int = 0
    max_attempts: int = 3
    cooldown_seconds: int = 60
    keyword_digest: str = None
    panel_title: str = VERIFICATION_DEFAULT_PANEL_TITLE
    panel_description: str = VERIFICATION_DEFAULT_PANEL_DESCRIPTION
    button_label: str = VERIFICATION_DEFAULT_BUTTON_LABEL
    created_at: str = None
    updated_at: str = None


_VERIFICATION_CONFIG_SELECT = (
    "SELECT guild_id, enabled, mode, verified_role_id, unverified_role_id, "
    "channel_id, panel_message_id, log_channel_id, min_account_age_days, "
    "max_attempts, cooldown_seconds, keyword_digest, panel_title, "
    "panel_description, button_label, created_at, updated_at "
    "FROM guild_verification_config"
)


def _verification_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _verification_int_or_none(value, field_name):
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be an integer") from None


def _verification_int_in_range(value, field_name, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be an integer") from None

    if number < minimum or number > maximum:
        raise ValueError(
            f"{field_name} must be between {minimum} and {maximum}"
        )

    return number


def _verification_text(value, field_name, max_length, default):
    text = str(value).strip() if value is not None else ""

    if not text:
        text = default

    if len(text) > max_length:
        raise ValueError(
            f"{field_name} must be {max_length} characters or fewer"
        )

    return text


def _verification_config_from_row(row):
    return VerificationConfig(
        guild_id=int(row[0]),
        enabled=bool(row[1]),
        mode=row[2] or VERIFICATION_DEFAULT_MODE,
        verified_role_id=row[3],
        unverified_role_id=row[4],
        channel_id=row[5],
        panel_message_id=row[6],
        log_channel_id=row[7],
        min_account_age_days=int(row[8] or 0),
        max_attempts=int(row[9] or 3),
        cooldown_seconds=int(row[10] or 0),
        keyword_digest=row[11],
        panel_title=row[12] or VERIFICATION_DEFAULT_PANEL_TITLE,
        panel_description=row[13] or VERIFICATION_DEFAULT_PANEL_DESCRIPTION,
        button_label=row[14] or VERIFICATION_DEFAULT_BUTTON_LABEL,
        created_at=row[15],
        updated_at=row[16],
    )


def get_verification_config(guild_id):
    conn = db_connect()
    try:
        row = conn.execute(
            f"{_VERIFICATION_CONFIG_SELECT} WHERE guild_id = ?",
            (int(guild_id),),
        ).fetchone()
    finally:
        conn.close()

    return _verification_config_from_row(row) if row is not None else None


def upsert_verification_config(
    guild_id,
    *,
    enabled=False,
    mode=VERIFICATION_DEFAULT_MODE,
    verified_role_id=None,
    unverified_role_id=None,
    log_channel_id=None,
    min_account_age_days=0,
    max_attempts=3,
    cooldown_seconds=60,
    keyword_digest=None,
    panel_title=VERIFICATION_DEFAULT_PANEL_TITLE,
    panel_description=VERIFICATION_DEFAULT_PANEL_DESCRIPTION,
    button_label=VERIFICATION_DEFAULT_BUTTON_LABEL,
):
    cleaned_mode = str(mode or "").strip().lower()

    if cleaned_mode not in VERIFICATION_MODES:
        raise ValueError("mode must be button, math, code, or keyword")

    verified_role = _verification_int_or_none(
        verified_role_id, "verified_role_id"
    )

    if verified_role is None:
        raise ValueError("verified_role_id is required")

    unverified_role = _verification_int_or_none(
        unverified_role_id, "unverified_role_id"
    )

    if unverified_role is not None and unverified_role == verified_role:
        raise ValueError(
            "verified_role_id and unverified_role_id must be different"
        )

    log_channel = _verification_int_or_none(
        log_channel_id, "log_channel_id"
    )
    min_days = _verification_int_in_range(
        min_account_age_days,
        "min_account_age_days",
        0,
        VERIFICATION_MIN_ACCOUNT_AGE_MAX_DAYS,
    )
    attempts = _verification_int_in_range(
        max_attempts,
        "max_attempts",
        VERIFICATION_MAX_ATTEMPTS_MIN,
        VERIFICATION_MAX_ATTEMPTS_MAX,
    )
    cooldown = _verification_int_in_range(
        cooldown_seconds,
        "cooldown_seconds",
        0,
        VERIFICATION_COOLDOWN_MAX_SECONDS,
    )
    cleaned_title = _verification_text(
        panel_title,
        "panel_title",
        VERIFICATION_PANEL_TITLE_MAX_LENGTH,
        VERIFICATION_DEFAULT_PANEL_TITLE,
    )
    cleaned_description = _verification_text(
        panel_description,
        "panel_description",
        VERIFICATION_PANEL_DESCRIPTION_MAX_LENGTH,
        VERIFICATION_DEFAULT_PANEL_DESCRIPTION,
    )
    cleaned_button_label = _verification_text(
        button_label,
        "button_label",
        VERIFICATION_BUTTON_LABEL_MAX_LENGTH,
        VERIFICATION_DEFAULT_BUTTON_LABEL,
    )
    digest = str(keyword_digest).strip() if keyword_digest is not None else ""

    if cleaned_mode == "keyword":
        if not digest:
            raise ValueError("keyword mode requires a keyword")
    else:
        digest = ""

    now = _verification_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_verification_config "
            "(guild_id, enabled, mode, verified_role_id, "
            "unverified_role_id, log_channel_id, min_account_age_days, "
            "max_attempts, cooldown_seconds, keyword_digest, panel_title, "
            "panel_description, button_label, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "enabled = excluded.enabled, "
            "mode = excluded.mode, "
            "verified_role_id = excluded.verified_role_id, "
            "unverified_role_id = excluded.unverified_role_id, "
            "log_channel_id = excluded.log_channel_id, "
            "min_account_age_days = excluded.min_account_age_days, "
            "max_attempts = excluded.max_attempts, "
            "cooldown_seconds = excluded.cooldown_seconds, "
            "keyword_digest = excluded.keyword_digest, "
            "panel_title = excluded.panel_title, "
            "panel_description = excluded.panel_description, "
            "button_label = excluded.button_label, "
            "updated_at = excluded.updated_at",
            (
                int(guild_id),
                1 if enabled else 0,
                cleaned_mode,
                verified_role,
                unverified_role,
                log_channel,
                min_days,
                attempts,
                cooldown,
                digest or None,
                cleaned_title,
                cleaned_description,
                cleaned_button_label,
                now,
                now,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_verification_config(guild_id)


def set_verification_panel(guild_id, channel_id, message_id):
    channel = _verification_int_or_none(channel_id, "channel_id")
    message = _verification_int_or_none(message_id, "panel_message_id")

    if (channel is None) != (message is None):
        raise ValueError(
            "channel_id and panel_message_id must be set together"
        )

    conn = db_connect()
    try:
        cur = conn.execute(
            "UPDATE guild_verification_config SET channel_id = ?, "
            "panel_message_id = ?, updated_at = ? WHERE guild_id = ?",
            (channel, message, _verification_now(), int(guild_id)),
        )
        conn.commit()
        return cur.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_verification_panel_configs():
    conn = db_connect()
    try:
        rows = conn.execute(
            f"{_VERIFICATION_CONFIG_SELECT} "
            "WHERE panel_message_id IS NOT NULL ORDER BY guild_id ASC"
        ).fetchall()
    finally:
        conn.close()
    return [_verification_config_from_row(row) for row in rows]


def delete_verification_config(guild_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "DELETE FROM guild_verification_config WHERE guild_id = ?",
            (int(guild_id),),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


# --- COMMUNITY VERIFICATION AUTO-KICK ---
VERIFICATION_AUTOKICK_TIMEOUT_MIN_MINUTES = 5
VERIFICATION_AUTOKICK_TIMEOUT_MAX_MINUTES = 10080
VERIFICATION_AUTOKICK_DEFAULT_TIMEOUT_MINUTES = 1440
VERIFICATION_AUTOKICK_WARN_MAX_MINUTES = 1440
VERIFICATION_AUTOKICK_DEFAULT_WARN_MINUTES = 0
VERIFICATION_AUTOKICK_DEFAULT_BATCH_LIMIT = 25
VERIFICATION_AUTOKICK_MAX_BATCH_LIMIT = 500


@dataclass(frozen=True)
class VerificationAutoKickConfig:
    guild_id: int
    enabled: bool = False
    timeout_minutes: int = VERIFICATION_AUTOKICK_DEFAULT_TIMEOUT_MINUTES
    warn_before_minutes: int = VERIFICATION_AUTOKICK_DEFAULT_WARN_MINUTES
    dm_on_kick: bool = True
    exempt_role_id: int = None
    created_at: str = None
    updated_at: str = None


@dataclass(frozen=True)
class VerificationAutoKickTimer:
    guild_id: int
    user_id: int
    joined_at: float
    warn_at: float = None
    kick_at: float = 0.0
    warned_at: float = None


_VERIFICATION_AUTOKICK_CONFIG_SELECT = (
    "SELECT guild_id, enabled, timeout_minutes, warn_before_minutes, "
    "dm_on_kick, exempt_role_id, created_at, updated_at "
    "FROM guild_verification_autokick_config"
)

_VERIFICATION_AUTOKICK_TIMER_SELECT = (
    "SELECT guild_id, user_id, joined_at, warn_at, kick_at, warned_at "
    "FROM verification_autokick_timers"
)


def _autokick_epoch(value, field_name, *, allow_none=False):
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{field_name} is required")

    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a number")

    try:
        ts = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a number") from None

    if ts != ts or ts in (float("inf"), float("-inf")) or ts < 0:
        raise ValueError(f"{field_name} must be a non-negative timestamp")

    return ts


def _verification_autokick_config_from_row(row):
    return VerificationAutoKickConfig(
        guild_id=int(row[0]),
        enabled=bool(row[1]),
        timeout_minutes=int(
            row[2] or VERIFICATION_AUTOKICK_DEFAULT_TIMEOUT_MINUTES
        ),
        warn_before_minutes=int(row[3] or 0),
        dm_on_kick=bool(row[4]) if row[4] is not None else True,
        exempt_role_id=row[5],
        created_at=row[6],
        updated_at=row[7],
    )


def _verification_autokick_timer_from_row(row):
    return VerificationAutoKickTimer(
        guild_id=int(row[0]),
        user_id=int(row[1]),
        joined_at=float(row[2]),
        warn_at=float(row[3]) if row[3] is not None else None,
        kick_at=float(row[4]),
        warned_at=float(row[5]) if row[5] is not None else None,
    )


def get_verification_autokick_config(guild_id):
    conn = db_connect()
    try:
        row = conn.execute(
            f"{_VERIFICATION_AUTOKICK_CONFIG_SELECT} WHERE guild_id = ?",
            (int(guild_id),),
        ).fetchone()
    finally:
        conn.close()

    return (
        _verification_autokick_config_from_row(row)
        if row is not None
        else None
    )


def upsert_verification_autokick_config(
    guild_id,
    *,
    enabled=False,
    timeout_minutes=VERIFICATION_AUTOKICK_DEFAULT_TIMEOUT_MINUTES,
    warn_before_minutes=VERIFICATION_AUTOKICK_DEFAULT_WARN_MINUTES,
    dm_on_kick=True,
    exempt_role_id=None,
):
    timeout = _verification_int_in_range(
        timeout_minutes,
        "timeout_minutes",
        VERIFICATION_AUTOKICK_TIMEOUT_MIN_MINUTES,
        VERIFICATION_AUTOKICK_TIMEOUT_MAX_MINUTES,
    )
    warn_before = _verification_int_in_range(
        warn_before_minutes,
        "warn_before_minutes",
        0,
        VERIFICATION_AUTOKICK_WARN_MAX_MINUTES,
    )

    if warn_before > 0 and warn_before >= timeout:
        raise ValueError(
            "warn_before_minutes must be less than timeout_minutes"
        )

    exempt_role = _verification_int_or_none(exempt_role_id, "exempt_role_id")
    now = _verification_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_verification_autokick_config "
            "(guild_id, enabled, timeout_minutes, warn_before_minutes, "
            "dm_on_kick, exempt_role_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "enabled = excluded.enabled, "
            "timeout_minutes = excluded.timeout_minutes, "
            "warn_before_minutes = excluded.warn_before_minutes, "
            "dm_on_kick = excluded.dm_on_kick, "
            "exempt_role_id = excluded.exempt_role_id, "
            "updated_at = excluded.updated_at",
            (
                int(guild_id),
                1 if enabled else 0,
                timeout,
                warn_before,
                1 if dm_on_kick else 0,
                exempt_role,
                now,
                now,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_verification_autokick_config(guild_id)


def delete_verification_autokick_config(guild_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "DELETE FROM guild_verification_autokick_config "
            "WHERE guild_id = ?",
            (int(guild_id),),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def upsert_verification_autokick_timer(
    guild_id, user_id, *, joined_at, kick_at, warn_at=None
):
    joined = _autokick_epoch(joined_at, "joined_at")
    kick = _autokick_epoch(kick_at, "kick_at")
    warn = _autokick_epoch(warn_at, "warn_at", allow_none=True)

    if kick <= joined:
        raise ValueError("kick_at must be after joined_at")

    if warn is not None and (warn < joined or warn >= kick):
        raise ValueError("warn_at must be between joined_at and kick_at")

    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO verification_autokick_timers "
            "(guild_id, user_id, joined_at, warn_at, kick_at, warned_at) "
            "VALUES (?, ?, ?, ?, ?, NULL) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
            "joined_at = excluded.joined_at, "
            "warn_at = excluded.warn_at, "
            "kick_at = excluded.kick_at, "
            "warned_at = NULL",
            (int(guild_id), int(user_id), joined, warn, kick),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_verification_autokick_timer(guild_id, user_id)


def get_verification_autokick_timer(guild_id, user_id):
    conn = db_connect()
    try:
        row = conn.execute(
            f"{_VERIFICATION_AUTOKICK_TIMER_SELECT} "
            "WHERE guild_id = ? AND user_id = ?",
            (int(guild_id), int(user_id)),
        ).fetchone()
    finally:
        conn.close()

    return (
        _verification_autokick_timer_from_row(row)
        if row is not None
        else None
    )


def delete_verification_autokick_timer(guild_id, user_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "DELETE FROM verification_autokick_timers "
            "WHERE guild_id = ? AND user_id = ?",
            (int(guild_id), int(user_id)),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def clear_guild_verification_autokick_timers(guild_id):
    conn = db_connect()
    try:
        cur = conn.execute(
            "DELETE FROM verification_autokick_timers WHERE guild_id = ?",
            (int(guild_id),),
        )
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


def count_verification_autokick_timers(guild_id):
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM verification_autokick_timers "
            "WHERE guild_id = ?",
            (int(guild_id),),
        ).fetchone()
    finally:
        conn.close()

    return int(row[0] or 0) if row is not None else 0


def list_due_verification_autokick_warnings(
    now, limit=VERIFICATION_AUTOKICK_DEFAULT_BATCH_LIMIT
):
    cutoff = _autokick_epoch(now, "now")
    cap = _verification_int_in_range(
        limit, "limit", 1, VERIFICATION_AUTOKICK_MAX_BATCH_LIMIT
    )
    conn = db_connect()
    try:
        rows = conn.execute(
            f"{_VERIFICATION_AUTOKICK_TIMER_SELECT} "
            "WHERE warn_at IS NOT NULL AND warned_at IS NULL "
            "AND warn_at <= ? AND kick_at > ? "
            "ORDER BY warn_at ASC, guild_id ASC, user_id ASC LIMIT ?",
            (cutoff, cutoff, cap),
        ).fetchall()
    finally:
        conn.close()

    return [_verification_autokick_timer_from_row(row) for row in rows]


def mark_verification_autokick_warned(guild_id, user_id, warned_at):
    ts = _autokick_epoch(warned_at, "warned_at")
    conn = db_connect()
    try:
        cur = conn.execute(
            "UPDATE verification_autokick_timers SET warned_at = ? "
            "WHERE guild_id = ? AND user_id = ? AND warned_at IS NULL",
            (ts, int(guild_id), int(user_id)),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def list_due_verification_autokick_kicks(
    now, limit=VERIFICATION_AUTOKICK_DEFAULT_BATCH_LIMIT
):
    cutoff = _autokick_epoch(now, "now")
    cap = _verification_int_in_range(
        limit, "limit", 1, VERIFICATION_AUTOKICK_MAX_BATCH_LIMIT
    )
    conn = db_connect()
    try:
        rows = conn.execute(
            f"{_VERIFICATION_AUTOKICK_TIMER_SELECT} "
            "WHERE kick_at <= ? "
            "ORDER BY kick_at ASC, guild_id ASC, user_id ASC LIMIT ?",
            (cutoff, cap),
        ).fetchall()
    finally:
        conn.close()

    return [_verification_autokick_timer_from_row(row) for row in rows]


# --- COMMUNITY WELCOME ---
WELCOME_EVENTS = ("welcome", "leave")
_UNSET = object()


@dataclass
class WelcomeSettings:
    guild_id: int
    event: str = "welcome"
    channel_id: int = None
    enabled: bool = True
    message_template: str = None
    embed_enabled: bool = False
    embed_title: str = None
    embed_description: str = None
    embed_color: int = None
    updated_at: str = None


def _welcome_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _validate_welcome_event(event):
    if event not in WELCOME_EVENTS:
        raise ValueError("event must be 'welcome' or 'leave'")
    return event


def _welcome_parse_color(value):
    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError("embed_color must be a 24-bit integer")

    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()

        if not text:
            return None

        if text.startswith("#"):
            text = text[1:]

        if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
            raise ValueError("embed_color must be #RRGGBB or RRGGBB")

        parsed = int(text, 16)
    else:
        raise ValueError("embed_color must be a 24-bit integer")

    if parsed < 0 or parsed > 0xFFFFFF:
        raise ValueError("embed_color must be between 0x000000 and 0xFFFFFF")

    return parsed


def _welcome_clean_text(value, field_name, max_length):
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    if len(text) > max_length:
        raise ValueError(f"{field_name} must be {max_length} characters or fewer")

    return text


def _welcome_settings_from_row(guild_id, event, row):
    return WelcomeSettings(
        guild_id=guild_id,
        event=event,
        channel_id=row[0],
        enabled=bool(row[1]),
        message_template=row[2],
        embed_enabled=bool(row[3]),
        embed_title=row[4],
        embed_description=row[5],
        embed_color=row[6],
        updated_at=row[7],
    )


def _welcome_upsert_row(conn, settings):
    conn.execute(
        "INSERT INTO guild_welcome_settings "
        "(guild_id, event, channel_id, enabled, message_template, "
        "embed_enabled, embed_title, embed_description, embed_color, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(guild_id, event) DO UPDATE SET "
        "channel_id = excluded.channel_id, "
        "enabled = excluded.enabled, "
        "message_template = excluded.message_template, "
        "embed_enabled = excluded.embed_enabled, "
        "embed_title = excluded.embed_title, "
        "embed_description = excluded.embed_description, "
        "embed_color = excluded.embed_color, "
        "updated_at = excluded.updated_at",
        (
            settings.guild_id,
            settings.event,
            settings.channel_id,
            1 if settings.enabled else 0,
            settings.message_template,
            1 if settings.embed_enabled else 0,
            settings.embed_title,
            settings.embed_description,
            settings.embed_color,
            settings.updated_at,
        ),
    )


def get_welcome_settings(guild_id, event):
    event = _validate_welcome_event(event)
    conn = db_connect()

    try:
        row = conn.execute(
            "SELECT channel_id, enabled, message_template, embed_enabled, "
            "embed_title, embed_description, embed_color, updated_at "
            "FROM guild_welcome_settings "
            "WHERE guild_id = ? AND event = ?",
            (guild_id, event),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return WelcomeSettings(guild_id=guild_id, event=event)

    return _welcome_settings_from_row(guild_id, event, row)


def save_welcome_settings(settings):
    guild_id = settings.guild_id
    event = _validate_welcome_event(settings.event)
    channel_id = settings.channel_id

    if channel_id is not None:
        channel_id = int(channel_id)

    normalized = WelcomeSettings(
        guild_id=guild_id,
        event=event,
        channel_id=channel_id,
        enabled=bool(settings.enabled),
        message_template=_welcome_clean_text(
            settings.message_template, "message_template", 1000
        ),
        embed_enabled=bool(settings.embed_enabled),
        embed_title=_welcome_clean_text(
            settings.embed_title, "embed_title", 256
        ),
        embed_description=_welcome_clean_text(
            settings.embed_description, "embed_description", 2000
        ),
        embed_color=_welcome_parse_color(settings.embed_color),
        updated_at=_welcome_now(),
    )

    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        _welcome_upsert_row(conn, normalized)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return normalized


def _welcome_update(guild_id, event, mutator):
    event = _validate_welcome_event(event)
    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT channel_id, enabled, message_template, embed_enabled, "
            "embed_title, embed_description, embed_color, updated_at "
            "FROM guild_welcome_settings "
            "WHERE guild_id = ? AND event = ?",
            (guild_id, event),
        ).fetchone()
        settings = (
            _welcome_settings_from_row(guild_id, event, row)
            if row is not None
            else WelcomeSettings(guild_id=guild_id, event=event)
        )
        mutator(settings)
        settings.updated_at = _welcome_now()
        _welcome_upsert_row(conn, settings)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return settings


def set_welcome_channel(guild_id, event, channel_id):
    def mutate(settings):
        settings.channel_id = int(channel_id) if channel_id is not None else None

    return _welcome_update(guild_id, event, mutate)


def set_welcome_message_template(guild_id, event, template):
    def mutate(settings):
        settings.message_template = _welcome_clean_text(
            template, "message_template", 1000
        )

    return _welcome_update(guild_id, event, mutate)


def set_welcome_message(guild_id, event, template):
    return set_welcome_message_template(guild_id, event, template)


def set_welcome_toggle(guild_id, event, enabled):
    def mutate(settings):
        settings.enabled = bool(enabled)

    return _welcome_update(guild_id, event, mutate)


def set_welcome_enabled(guild_id, event, enabled):
    return set_welcome_toggle(guild_id, event, enabled)


def _welcome_resolve_config_alias(primary, alias, name):
    if primary is not _UNSET and alias is not _UNSET:
        raise ValueError(f"{name} was provided twice")

    return alias if primary is _UNSET else primary


def set_welcome_embed_config(
    guild_id,
    event,
    *,
    embed_enabled=_UNSET,
    title=_UNSET,
    description=_UNSET,
    color=_UNSET,
    enabled=_UNSET,
    embed_title=_UNSET,
    embed_description=_UNSET,
    embed_color=_UNSET,
):
    embed_enabled = _welcome_resolve_config_alias(
        embed_enabled, enabled, "embed_enabled"
    )
    title = _welcome_resolve_config_alias(title, embed_title, "title")
    description = _welcome_resolve_config_alias(
        description, embed_description, "description"
    )
    color = _welcome_resolve_config_alias(color, embed_color, "color")

    def preserve_or_clean(value, field_name, max_length):
        if value is _UNSET or value is None:
            return _UNSET

        return _welcome_clean_text(value, field_name, max_length)

    new_title = preserve_or_clean(title, "embed_title", 256)
    new_description = preserve_or_clean(
        description, "embed_description", 2000
    )

    if color is _UNSET or color is None:
        new_color = _UNSET
    else:
        new_color = _welcome_parse_color(color)

    enabled_value = bool(embed_enabled) if embed_enabled is not _UNSET else _UNSET

    def mutate(settings):
        if embed_enabled is not _UNSET and embed_enabled is not None:
            settings.embed_enabled = bool(enabled_value)

        if new_title is not _UNSET:
            settings.embed_title = new_title

        if new_description is not _UNSET:
            settings.embed_description = new_description

        if new_color is not _UNSET:
            settings.embed_color = new_color

    return _welcome_update(guild_id, event, mutate)


def reset_welcome_settings(guild_id, event=None):
    if event == "all":
        event = None
    elif event is not None:
        event = _validate_welcome_event(event)

    conn = db_connect()

    try:
        conn.execute("BEGIN IMMEDIATE")

        if event is None:
            cursor = conn.execute(
                "DELETE FROM guild_welcome_settings WHERE guild_id = ?",
                (guild_id,),
            )
        else:
            cursor = conn.execute(
                "DELETE FROM guild_welcome_settings "
                "WHERE guild_id = ? AND event = ?",
                (guild_id, event),
            )

        conn.commit()
        deleted = cursor.rowcount
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


# --- COMMUNITY AUTO ROLES ---
MAX_AUTO_ROLES_PER_TARGET = 25

_AUTO_ROLES_TARGETS = ("human", "bot")


@dataclass
class AutoRoleEntry:
    guild_id: int
    role_id: int
    target: str
    created_at: str


def _auto_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _validate_auto_role_target(target):
    if target not in _AUTO_ROLES_TARGETS:
        raise ValueError("target must be 'human' or 'bot'")
    return target


def is_auto_roles_enabled(guild_id):
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT enabled FROM guild_auto_roles_settings WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return True

    return bool(row[0])


def set_auto_roles_enabled(guild_id, enabled):
    now = _auto_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_auto_roles_settings (guild_id, enabled, updated_at) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "enabled = excluded.enabled, "
            "updated_at = excluded.updated_at",
            (guild_id, 1 if enabled else 0, now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


def get_auto_roles(guild_id, target=None):
    if target is not None:
        target = _validate_auto_role_target(target)

    conn = db_connect()
    try:
        if target is None:
            rows = conn.execute(
                "SELECT role_id, target, created_at "
                "FROM guild_auto_roles WHERE guild_id = ? "
                "ORDER BY target, created_at",
                (guild_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT role_id, target, created_at "
                "FROM guild_auto_roles WHERE guild_id = ? AND target = ? "
                "ORDER BY created_at",
                (guild_id, target),
            ).fetchall()
    finally:
        conn.close()

    return [
        AutoRoleEntry(
            guild_id=guild_id,
            role_id=row[0],
            target=row[1],
            created_at=row[2],
        )
        for row in rows
    ]


def add_auto_role(guild_id, role_id, target):
    target = _validate_auto_role_target(target)
    now = _auto_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Check if role already exists for this target
        existing = conn.execute(
            "SELECT 1 FROM guild_auto_roles WHERE guild_id = ? AND role_id = ? AND target = ?",
            (guild_id, role_id, target),
        ).fetchone()

        if existing:
            return "exists"

        # Check current count for this target
        count = conn.execute(
            "SELECT COUNT(*) FROM guild_auto_roles WHERE guild_id = ? AND target = ?",
            (guild_id, target),
        ).fetchone()[0]

        if count >= MAX_AUTO_ROLES_PER_TARGET:
            raise ValueError(
                f"Maximum {MAX_AUTO_ROLES_PER_TARGET} auto-roles per target reached"
            )

        # Insert
        cursor = conn.execute(
            "INSERT INTO guild_auto_roles (guild_id, role_id, target, created_at) "
            "VALUES (?, ?, ?, ?)",
            (guild_id, role_id, target, now),
        )

        conn.commit()
        return "added"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def remove_auto_role(guild_id, role_id, target):
    target = _validate_auto_role_target(target)
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "DELETE FROM guild_auto_roles "
            "WHERE guild_id = ? AND role_id = ? AND target = ?",
            (guild_id, role_id, target),
        )
        conn.commit()
        deleted = cursor.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


def clear_auto_roles(guild_id, target=None):
    if target is not None:
        target = _validate_auto_role_target(target)

    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if target is None:
            cursor = conn.execute(
                "DELETE FROM guild_auto_roles WHERE guild_id = ?",
                (guild_id,),
            )
        else:
            cursor = conn.execute(
                "DELETE FROM guild_auto_roles WHERE guild_id = ? AND target = ?",
                (guild_id, target),
            )
        conn.commit()
        deleted = cursor.rowcount
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted

# --- COMMUNITY SELF ROLES ---
_MAX_SELFROLE_OPTIONS_PER_MENU = 25


@dataclass
class SelfrolePanel:
    panel_id: int
    guild_id: int
    channel_id: int = None
    message_ids_json: str = "[]"
    render_mode: str = "v2"
    title: str = ""
    description: str = None
    color: int = None
    footer_text: str = None
    show_overview: int = 1
    created_at: str = None
    updated_at: str = None


@dataclass
class SelfroleMenu:
    menu_id: int
    panel_id: int
    guild_id: int
    name: str
    placeholder: str = None
    mode: str = "toggle"
    min_values: int = 0
    max_values: int = None
    position: int = 0
    created_at: str = None
    updated_at: str = None
    display: str = "dropdown"
    show_counts: int = 0


@dataclass
class SelfroleOption:
    option_id: int
    menu_id: int
    guild_id: int
    role_id: int
    label: str
    emoji: str = None
    description: str = None
    position: int = 0
    created_at: str = None


def _selfrole_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _validate_selfrole_mode(mode):
    if mode not in ("toggle", "single"):
        raise ValueError("mode must be 'toggle' or 'single'")
    return mode


def _validate_selfrole_display(display):
    if display not in ("dropdown", "buttons"):
        raise ValueError("display must be 'dropdown' or 'buttons'")
    return display


def _validate_selfrole_show_counts(show_counts):
    if isinstance(show_counts, bool):
        return int(show_counts)
    if isinstance(show_counts, int) and show_counts in (0, 1):
        return show_counts
    raise ValueError("show_counts must be a boolean")


def _parse_selfrole_color(value):
    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError("color must be a 24-bit integer")

    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()

        if not text:
            return None

        if text.startswith("#"):
            text = text[1:]

        if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
            raise ValueError("color must be #RRGGBB or RRGGBB")

        parsed = int(text, 16)
    else:
        raise ValueError("color must be a 24-bit integer")

    if parsed < 0 or parsed > 0xFFFFFF:
        raise ValueError("color must be between 0x000000 and 0xFFFFFF")

    return parsed


def _selfrole_clean_text(value, field_name, max_length):
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    if len(text) > max_length:
        raise ValueError(f"{field_name} must be {max_length} characters or fewer")

    return text


def _selfrole_panel_from_row(row):
    return SelfrolePanel(
        panel_id=row[0],
        guild_id=row[1],
        channel_id=row[2],
        message_ids_json=row[3],
        render_mode=row[4],
        title=row[5],
        description=row[6],
        color=row[7],
        footer_text=row[8],
        show_overview=row[9],
        created_at=row[10],
        updated_at=row[11],
    )


def _selfrole_menu_from_row(row):
    return SelfroleMenu(
        menu_id=row[0],
        panel_id=row[1],
        guild_id=row[2],
        name=row[3],
        placeholder=row[4],
        mode=row[5],
        min_values=row[6],
        max_values=row[7],
        position=row[8],
        created_at=row[9],
        updated_at=row[10],
        display=row[11],
        show_counts=row[12],
    )


def _selfrole_option_from_row(row):
    return SelfroleOption(
        option_id=row[0],
        menu_id=row[1],
        guild_id=row[2],
        role_id=row[3],
        label=row[4],
        emoji=row[5],
        description=row[6],
        position=row[7],
        created_at=row[8],
    )


def get_selfrole_panel(panel_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            row = conn.execute(
                "SELECT panel_id, guild_id, channel_id, message_ids_json, render_mode, "
                "title, description, color, footer_text, show_overview, created_at, updated_at "
                "FROM guild_selfrole_panels WHERE panel_id = ? AND guild_id = ?",
                (panel_id, guild_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT panel_id, guild_id, channel_id, message_ids_json, render_mode, "
                "title, description, color, footer_text, show_overview, created_at, updated_at "
                "FROM guild_selfrole_panels WHERE panel_id = ?",
                (panel_id,),
            ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    return _selfrole_panel_from_row(row)


def list_selfrole_panels(guild_id):
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT panel_id, guild_id, channel_id, message_ids_json, render_mode, "
            "title, description, color, footer_text, show_overview, created_at, updated_at "
            "FROM guild_selfrole_panels WHERE guild_id = ? ORDER BY panel_id",
            (guild_id,),
        ).fetchall()
    finally:
        conn.close()

    return [_selfrole_panel_from_row(row) for row in rows]


def get_selfrole_menu(menu_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            row = conn.execute(
                "SELECT menu_id, panel_id, guild_id, name, placeholder, mode, "
                "min_values, max_values, position, created_at, updated_at, display, show_counts "
                "FROM guild_selfrole_menus WHERE menu_id = ? AND guild_id = ?",
                (menu_id, guild_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT menu_id, panel_id, guild_id, name, placeholder, mode, "
                "min_values, max_values, position, created_at, updated_at, display, show_counts "
                "FROM guild_selfrole_menus WHERE menu_id = ?",
                (menu_id,),
            ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    return _selfrole_menu_from_row(row)


def list_selfrole_menus(panel_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            rows = conn.execute(
                "SELECT menu_id, panel_id, guild_id, name, placeholder, mode, "
                "min_values, max_values, position, created_at, updated_at, display, show_counts "
                "FROM guild_selfrole_menus WHERE panel_id = ? AND guild_id = ? "
                "ORDER BY position, menu_id",
                (panel_id, guild_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT menu_id, panel_id, guild_id, name, placeholder, mode, "
                "min_values, max_values, position, created_at, updated_at, display, show_counts "
                "FROM guild_selfrole_menus WHERE panel_id = ? ORDER BY position, menu_id",
                (panel_id,),
            ).fetchall()
    finally:
        conn.close()

    return [_selfrole_menu_from_row(row) for row in rows]


def get_selfrole_option(option_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            row = conn.execute(
                "SELECT option_id, menu_id, guild_id, role_id, label, emoji, description, "
                "position, created_at FROM guild_selfrole_options "
                "WHERE option_id = ? AND guild_id = ?",
                (option_id, guild_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT option_id, menu_id, guild_id, role_id, label, emoji, description, "
                "position, created_at FROM guild_selfrole_options WHERE option_id = ?",
                (option_id,),
            ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    return _selfrole_option_from_row(row)


def list_selfrole_options(menu_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            rows = conn.execute(
                "SELECT option_id, menu_id, guild_id, role_id, label, emoji, description, "
                "position, created_at FROM guild_selfrole_options "
                "WHERE menu_id = ? AND guild_id = ? ORDER BY position, option_id",
                (menu_id, guild_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT option_id, menu_id, guild_id, role_id, label, emoji, description, "
                "position, created_at FROM guild_selfrole_options WHERE menu_id = ? "
                "ORDER BY position, option_id",
                (menu_id,),
            ).fetchall()
    finally:
        conn.close()

    return [_selfrole_option_from_row(row) for row in rows]


def list_guild_selfrole_options(guild_id):
    """List every self-role option configured in a guild, in panel/menu order."""
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT o.option_id, o.menu_id, o.guild_id, o.role_id, o.label, "
            "o.emoji, o.description, o.position, o.created_at "
            "FROM guild_selfrole_options o "
            "JOIN guild_selfrole_menus m ON m.menu_id = o.menu_id "
            "WHERE o.guild_id = ? AND m.guild_id = ? "
            "ORDER BY m.position, m.menu_id, o.position, o.option_id",
            (guild_id, guild_id),
        ).fetchall()
    finally:
        conn.close()

    return [_selfrole_option_from_row(row) for row in rows]


def create_selfrole_panel(
    guild_id,
    title,
    description=None,
    color=None,
    footer_text=None,
    show_overview=True,
):
    now = _selfrole_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "INSERT INTO guild_selfrole_panels "
            "(guild_id, title, description, color, footer_text, show_overview, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                guild_id,
                title,
                description,
                color,
                footer_text,
                1 if show_overview else 0,
                now,
                now,
            ),
        )
        panel_id = cursor.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_selfrole_panel(panel_id)


def _selfrole_panel_update(guild_id, panel_id, mutator):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT panel_id, guild_id, channel_id, message_ids_json, render_mode, "
            "title, description, color, footer_text, show_overview, created_at, updated_at "
            "FROM guild_selfrole_panels WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        ).fetchone()
        if row is None:
            return None
        panel = _selfrole_panel_from_row(row)
        mutator(panel)
        panel.updated_at = _selfrole_now()
        conn.execute(
            "UPDATE guild_selfrole_panels SET "
            "channel_id = ?, message_ids_json = ?, render_mode = ?, "
            "title = ?, description = ?, color = ?, footer_text = ?, "
            "show_overview = ?, updated_at = ? WHERE panel_id = ? AND guild_id = ?",
            (
                panel.channel_id,
                panel.message_ids_json,
                panel.render_mode,
                panel.title,
                panel.description,
                panel.color,
                panel.footer_text,
                panel.show_overview,
                panel.updated_at,
                panel.panel_id,
                guild_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return panel


def set_selfrole_panel_channel(guild_id, panel_id, channel_id):
    def mutate(panel):
        panel.channel_id = channel_id

    return _selfrole_panel_update(guild_id, panel_id, mutate)


def set_selfrole_panel_message_ids(
    guild_id, panel_id, message_ids, render_mode, channel_id=None
):
    import json

    def mutate(panel):
        panel.message_ids_json = json.dumps(message_ids)
        panel.render_mode = render_mode
        if channel_id is not None:
            panel.channel_id = channel_id

    return _selfrole_panel_update(guild_id, panel_id, mutate)


def update_selfrole_panel_config(
    guild_id,
    panel_id,
    *,
    title=_UNSET,
    description=_UNSET,
    color=_UNSET,
    footer_text=_UNSET,
    show_overview=_UNSET,
):
    def mutate(panel):
        if title is not _UNSET:
            panel.title = _selfrole_clean_text(title, "title", 256)
        if description is not _UNSET:
            panel.description = _selfrole_clean_text(description, "description", 2000)
        if color is not _UNSET:
            panel.color = _parse_selfrole_color(color)
        if footer_text is not _UNSET:
            panel.footer_text = _selfrole_clean_text(footer_text, "footer_text", 500)
        if show_overview is not _UNSET:
            panel.show_overview = 1 if show_overview else 0

    return _selfrole_panel_update(guild_id, panel_id, mutate)


def delete_selfrole_panel(guild_id, panel_id):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Delete options for all menus in this panel
        menu_rows = conn.execute(
            "SELECT menu_id FROM guild_selfrole_menus WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        ).fetchall()
        for menu_row in menu_rows:
            menu_id = menu_row[0]
            conn.execute(
                "DELETE FROM guild_selfrole_options WHERE menu_id = ? AND guild_id = ?",
                (menu_id, guild_id),
            )

        # Delete menus
        conn.execute(
            "DELETE FROM guild_selfrole_menus WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        )

        # Delete panel
        cursor = conn.execute(
            "DELETE FROM guild_selfrole_panels WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        )

        conn.commit()
        deleted = cursor.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


def create_selfrole_menu(
    guild_id,
    panel_id,
    name,
    placeholder=None,
    mode="toggle",
    min_values=0,
    max_values=None,
    display="dropdown",
    show_counts=False,
):
    mode = _validate_selfrole_mode(mode)
    display = _validate_selfrole_display(display)
    show_counts = _validate_selfrole_show_counts(show_counts)
    now = _selfrole_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Verify panel exists and belongs to guild
        panel = conn.execute(
            "SELECT panel_id FROM guild_selfrole_panels WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        ).fetchone()
        if panel is None:
            raise ValueError("Panel not found")

        # Get next position
        pos_row = conn.execute(
            "SELECT MAX(position) FROM guild_selfrole_menus WHERE panel_id = ? AND guild_id = ?",
            (panel_id, guild_id),
        ).fetchone()
        next_position = (pos_row[0] or -1) + 1

        cursor = conn.execute(
            "INSERT INTO guild_selfrole_menus "
            "(panel_id, guild_id, name, placeholder, mode, min_values, max_values, "
            "position, created_at, updated_at, display, show_counts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                panel_id,
                guild_id,
                name,
                placeholder,
                mode,
                min_values,
                max_values,
                next_position,
                now,
                now,
                display,
                show_counts,
            ),
        )
        menu_id = cursor.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_selfrole_menu(menu_id)


def _selfrole_menu_update(guild_id, menu_id, mutator):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT menu_id, panel_id, guild_id, name, placeholder, mode, "
            "min_values, max_values, position, created_at, updated_at, display, show_counts "
            "FROM guild_selfrole_menus WHERE menu_id = ? AND guild_id = ?",
            (menu_id, guild_id),
        ).fetchone()
        if row is None:
            return None
        menu = _selfrole_menu_from_row(row)
        mutator(menu)
        menu.updated_at = _selfrole_now()
        conn.execute(
            "UPDATE guild_selfrole_menus SET "
            "name = ?, placeholder = ?, mode = ?, min_values = ?, max_values = ?, "
            "position = ?, updated_at = ?, display = ?, show_counts = ? "
            "WHERE menu_id = ? AND guild_id = ?",
            (
                menu.name,
                menu.placeholder,
                menu.mode,
                menu.min_values,
                menu.max_values,
                menu.position,
                menu.updated_at,
                menu.display,
                menu.show_counts,
                menu.menu_id,
                guild_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return menu


def update_selfrole_menu_config(
    guild_id,
    menu_id,
    *,
    name=_UNSET,
    placeholder=_UNSET,
    mode=_UNSET,
    min_values=_UNSET,
    max_values=_UNSET,
    display=_UNSET,
    show_counts=_UNSET,
):
    mode = _validate_selfrole_mode(mode) if mode is not _UNSET else _UNSET
    display = (
        _validate_selfrole_display(display) if display is not _UNSET else _UNSET
    )
    show_counts = (
        _validate_selfrole_show_counts(show_counts)
        if show_counts is not _UNSET
        else _UNSET
    )

    def mutate(menu):
        if name is not _UNSET:
            menu.name = _selfrole_clean_text(name, "name", 80)
        if placeholder is not _UNSET:
            menu.placeholder = _selfrole_clean_text(placeholder, "placeholder", 150)
        if mode is not _UNSET:
            menu.mode = mode
        if min_values is not _UNSET:
            menu.min_values = max(0, int(min_values))
        if max_values is not _UNSET:
            menu.max_values = max_values if max_values is None else max(1, int(max_values))
        if display is not _UNSET:
            menu.display = display
        if show_counts is not _UNSET:
            menu.show_counts = show_counts

    return _selfrole_menu_update(guild_id, menu_id, mutate)


def delete_selfrole_menu(guild_id, menu_id):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Delete options for this menu
        conn.execute(
            "DELETE FROM guild_selfrole_options WHERE menu_id = ? AND guild_id = ?",
            (menu_id, guild_id),
        )

        # Delete menu
        cursor = conn.execute(
            "DELETE FROM guild_selfrole_menus WHERE menu_id = ? AND guild_id = ?",
            (menu_id, guild_id),
        )

        conn.commit()
        deleted = cursor.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


def reorder_selfrole_menus(guild_id, panel_id, menu_ids):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Verify all menus belong to the panel and guild
        placeholders = ",".join("?" * len(menu_ids))
        rows = conn.execute(
            f"SELECT menu_id FROM guild_selfrole_menus "
            f"WHERE panel_id = ? AND guild_id = ? AND menu_id IN ({placeholders})",
            (panel_id, guild_id) + tuple(menu_ids),
        ).fetchall()
        found_ids = {row[0] for row in rows}
        if len(found_ids) != len(menu_ids):
            raise ValueError("One or more menu IDs not found in this panel")

        # Update positions
        for index, menu_id in enumerate(menu_ids):
            conn.execute(
                "UPDATE guild_selfrole_menus SET position = ?, updated_at = ? "
                "WHERE menu_id = ? AND guild_id = ?",
                (index, _selfrole_now(), menu_id, guild_id),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


def create_selfrole_option(
    guild_id,
    menu_id,
    role_id,
    label,
    emoji=None,
    description=None,
):
    now = _selfrole_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Verify menu exists and belongs to guild
        menu = conn.execute(
            "SELECT menu_id FROM guild_selfrole_menus WHERE menu_id = ? AND guild_id = ?",
            (menu_id, guild_id),
        ).fetchone()
        if menu is None:
            raise ValueError("Menu not found")

        # Check role validity will be done at command level

        # Get next position
        pos_row = conn.execute(
            "SELECT MAX(position) FROM guild_selfrole_options WHERE menu_id = ? AND guild_id = ?",
            (menu_id, guild_id),
        ).fetchone()
        next_position = (pos_row[0] or -1) + 1

        cursor = conn.execute(
            "INSERT INTO guild_selfrole_options "
            "(menu_id, guild_id, role_id, label, emoji, description, position, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                menu_id,
                guild_id,
                role_id,
                label,
                emoji,
                description,
                next_position,
                now,
            ),
        )
        option_id = cursor.lastrowid
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_selfrole_option(option_id)


def _selfrole_option_update(guild_id, option_id, mutator):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT option_id, menu_id, guild_id, role_id, label, emoji, description, "
            "position, created_at FROM guild_selfrole_options "
            "WHERE option_id = ? AND guild_id = ?",
            (option_id, guild_id),
        ).fetchone()
        if row is None:
            return None
        option = _selfrole_option_from_row(row)
        mutator(option)
        conn.execute(
            "UPDATE guild_selfrole_options SET "
            "label = ?, emoji = ?, description = ?, position = ? "
            "WHERE option_id = ? AND guild_id = ?",
            (
                option.label,
                option.emoji,
                option.description,
                option.position,
                option.option_id,
                guild_id,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return option


def update_selfrole_option(
    guild_id,
    option_id,
    *,
    label=_UNSET,
    emoji=_UNSET,
    description=_UNSET,
):
    def mutate(option):
        if label is not _UNSET:
            option.label = _selfrole_clean_text(label, "label", 100)
        if emoji is not _UNSET:
            option.emoji = _selfrole_clean_text(emoji, "emoji", 50)
        if description is not _UNSET:
            option.description = _selfrole_clean_text(description, "description", 100)

    return _selfrole_option_update(guild_id, option_id, mutate)


def delete_selfrole_option(guild_id, option_id):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "DELETE FROM guild_selfrole_options WHERE option_id = ? AND guild_id = ?",
            (option_id, guild_id),
        )
        conn.commit()
        deleted = cursor.rowcount > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return deleted


def reorder_selfrole_options(guild_id, menu_id, option_ids):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        # Verify all options belong to the menu and guild
        placeholders = ",".join("?" * len(option_ids))
        rows = conn.execute(
            f"SELECT option_id FROM guild_selfrole_options "
            f"WHERE menu_id = ? AND guild_id = ? AND option_id IN ({placeholders})",
            (menu_id, guild_id) + tuple(option_ids),
        ).fetchall()
        found_ids = {row[0] for row in rows}
        if len(found_ids) != len(option_ids):
            raise ValueError("One or more option IDs not found in this menu")

        # Update positions
        for index, option_id in enumerate(option_ids):
            conn.execute(
                "UPDATE guild_selfrole_options SET position = ? "
                "WHERE option_id = ? AND guild_id = ?",
                (index, option_id, guild_id),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True


def count_selfrole_options(menu_id, guild_id=None):
    conn = db_connect()
    try:
        if guild_id is not None:
            row = conn.execute(
                "SELECT COUNT(*) FROM guild_selfrole_options "
                "WHERE menu_id = ? AND guild_id = ?",
                (menu_id, guild_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) FROM guild_selfrole_options WHERE menu_id = ?",
                (menu_id,),
            ).fetchone()
    finally:
        conn.close()

    return row[0] if row else 0


# --- REACTION ROLES ---
@dataclass
class ReactionRoleBinding:
    reaction_role_id: int
    guild_id: int
    channel_id: int
    message_id: int
    emoji_key: str
    emoji: str
    role_id: int
    created_at: str = None
    updated_at: str = None


def _reaction_role_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _reaction_role_from_row(row):
    return ReactionRoleBinding(
        reaction_role_id=row[0],
        guild_id=row[1],
        channel_id=row[2],
        message_id=row[3],
        emoji_key=row[4],
        emoji=row[5],
        role_id=row[6],
        created_at=row[7],
        updated_at=row[8],
    )


def create_reaction_role(
    guild_id,
    channel_id,
    message_id,
    emoji_key,
    emoji,
    role_id,
):
    now = _reaction_role_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                "INSERT INTO guild_reaction_roles "
                "(guild_id, channel_id, message_id, emoji_key, emoji, role_id, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    guild_id,
                    channel_id,
                    message_id,
                    emoji_key,
                    emoji,
                    role_id,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                "that emoji is already bound to a role on this message"
            ) from exc

        row = conn.execute(
            "SELECT reaction_role_id, guild_id, channel_id, message_id, "
            "emoji_key, emoji, role_id, created_at, updated_at "
            "FROM guild_reaction_roles WHERE reaction_role_id = ?",
            (cursor.lastrowid,),
        ).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return _reaction_role_from_row(row)


def get_reaction_role(guild_id, message_id, emoji_key):
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT reaction_role_id, guild_id, channel_id, message_id, "
            "emoji_key, emoji, role_id, created_at, updated_at "
            "FROM guild_reaction_roles "
            "WHERE guild_id = ? AND message_id = ? AND emoji_key = ?",
            (guild_id, message_id, emoji_key),
        ).fetchone()
    finally:
        conn.close()

    return _reaction_role_from_row(row) if row is not None else None


def delete_reaction_role(guild_id, message_id, emoji_key):
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT reaction_role_id, guild_id, channel_id, message_id, "
            "emoji_key, emoji, role_id, created_at, updated_at "
            "FROM guild_reaction_roles "
            "WHERE guild_id = ? AND message_id = ? AND emoji_key = ?",
            (guild_id, message_id, emoji_key),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None

        conn.execute(
            "DELETE FROM guild_reaction_roles "
            "WHERE guild_id = ? AND message_id = ? AND emoji_key = ?",
            (guild_id, message_id, emoji_key),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return _reaction_role_from_row(row)


def list_reaction_roles_for_guild(guild_id):
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT reaction_role_id, guild_id, channel_id, message_id, "
            "emoji_key, emoji, role_id, created_at, updated_at "
            "FROM guild_reaction_roles WHERE guild_id = ? "
            "ORDER BY message_id, created_at, reaction_role_id",
            (guild_id,),
        ).fetchall()
    finally:
        conn.close()

    return [_reaction_role_from_row(row) for row in rows]


# --- STUDY MILESTONES ---
STUDY_MILESTONE_MIN_HOURS = 1
STUDY_MILESTONE_MAX_HOURS = 10000
STUDY_MILESTONE_MAX_PER_GUILD = 25
STUDY_MILESTONE_BASES = (
    "today",
    "past_7_days",
    "past_30_days",
    "total_lifetime",
    "server",
)
STUDY_MILESTONE_PERIODIC_BASES = (
    "today",
    "past_7_days",
    "past_30_days",
)
STUDY_MILESTONE_CUMULATIVE_BASES = ("total_lifetime", "server")
_STUDY_MILESTONE_BASIS_SET = frozenset(STUDY_MILESTONE_BASES)
_STUDY_MILESTONE_BASIS_INDEX = {
    "today": 0,
    "past_7_days": 1,
    "past_30_days": 2,
    "total_lifetime": 3,
}
_STUDY_MILESTONE_BASIS_SECONDS = {
    "today": 86400,
    "past_7_days": 7 * 86400,
    "past_30_days": 30 * 86400,
}


@dataclass
class StudyMilestoneSettings:
    guild_id: int
    announce_channel_id: int = None
    announce_enabled: bool = True
    stack_roles: bool = True
    updated_at: str = None


@dataclass(frozen=True)
class StudyMilestone:
    guild_id: int
    hours: int
    role_id: int
    basis: str = "server"
    created_at: str = None


@dataclass(frozen=True)
class StudyMilestoneAward:
    guild_id: int
    user_id: int
    hours: int
    role_id: int
    awarded_at: str = None


@dataclass(frozen=True)
class StudyMilestoneCycle:
    guild_id: int
    user_id: int
    basis: str
    assigned_at: float
    next_change_at: float


@dataclass(frozen=True)
class StudyMilestoneRoleState:
    guild_id: int
    user_id: int
    hours: int
    role_id: int
    basis: str


def _study_milestone_now():
    return datetime.datetime.now(_config.IST).isoformat()


def _validate_study_milestone_basis(basis) -> str:
    if not isinstance(basis, str) or basis not in _STUDY_MILESTONE_BASIS_SET:
        allowed = ", ".join(STUDY_MILESTONE_BASES)
        raise ValueError(f"basis must be one of: {allowed}")
    return basis


def _next_study_milestone_boundary(basis: str, now_ts: float) -> float:
    now_ts = float(now_ts)
    if basis == "today":
        now_ist = datetime.datetime.fromtimestamp(now_ts, tz=_config.IST)
        next_midnight = (now_ist + datetime.timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return next_midnight.timestamp()
    return now_ts + _STUDY_MILESTONE_BASIS_SECONDS[basis]


def _validate_study_milestone_hours(hours) -> int:
    if isinstance(hours, bool) or not isinstance(hours, int):
        raise ValueError("hours must be an integer")
    if hours < STUDY_MILESTONE_MIN_HOURS or hours > STUDY_MILESTONE_MAX_HOURS:
        raise ValueError(
            f"hours must be between {STUDY_MILESTONE_MIN_HOURS} "
            f"and {STUDY_MILESTONE_MAX_HOURS}"
        )
    return hours


def _validate_study_milestone_role_id(role_id) -> int:
    if isinstance(role_id, bool) or not isinstance(role_id, int) or role_id <= 0:
        raise ValueError("role_id must be a positive integer")
    return role_id


def get_guild_user_study_seconds(guild_id, user_id) -> float:
    """Server-verified study seconds matching /study leaderboard semantics.

    Counts rows recorded for this guild plus legacy rows with guild_id IS NULL,
    using two indexed lookups on (user_id, guild_id).
    """
    gid = int(guild_id)
    uid = int(user_id)
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT "
            "COALESCE((SELECT SUM(duration) FROM study_sessions "
            "WHERE user_id = ? AND guild_id = ?), 0.0) + "
            "COALESCE((SELECT SUM(duration) FROM study_sessions "
            "WHERE user_id = ? AND guild_id IS NULL), 0.0)",
            (uid, gid, uid),
        ).fetchone()
    finally:
        conn.close()
    return float(row[0] or 0.0) if row is not None else 0.0


def get_study_milestone_settings(guild_id) -> StudyMilestoneSettings:
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT announce_channel_id, announce_enabled, stack_roles, "
            "updated_at FROM guild_study_milestone_settings "
            "WHERE guild_id = ?",
            (int(guild_id),),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return StudyMilestoneSettings(guild_id=int(guild_id))

    return StudyMilestoneSettings(
        guild_id=int(guild_id),
        announce_channel_id=row[0],
        announce_enabled=bool(row[1]),
        stack_roles=bool(row[2]),
        updated_at=row[3],
    )


def save_study_milestone_settings(
    settings: StudyMilestoneSettings,
) -> StudyMilestoneSettings:
    now = _study_milestone_now()
    channel_id = (
        int(settings.announce_channel_id)
        if settings.announce_channel_id is not None
        else None
    )
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO guild_study_milestone_settings "
            "(guild_id, announce_channel_id, announce_enabled, stack_roles, "
            "updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "announce_channel_id = excluded.announce_channel_id, "
            "announce_enabled = excluded.announce_enabled, "
            "stack_roles = excluded.stack_roles, "
            "updated_at = excluded.updated_at",
            (
                int(settings.guild_id),
                channel_id,
                1 if settings.announce_enabled else 0,
                1 if settings.stack_roles else 0,
                now,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return get_study_milestone_settings(settings.guild_id)


def update_study_milestone_settings(
    guild_id,
    *,
    announce_channel_id=_UNSET,
    announce_enabled=_UNSET,
    stack_roles=_UNSET,
) -> StudyMilestoneSettings:
    settings = get_study_milestone_settings(guild_id)
    if announce_channel_id is not _UNSET:
        settings.announce_channel_id = (
            int(announce_channel_id)
            if announce_channel_id is not None
            else None
        )
    if announce_enabled is not _UNSET:
        settings.announce_enabled = bool(announce_enabled)
    if stack_roles is not _UNSET:
        settings.stack_roles = bool(stack_roles)
    return save_study_milestone_settings(settings)


def list_study_milestones(guild_id) -> list:
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT guild_id, hours, role_id, basis, created_at "
            "FROM guild_study_milestones WHERE guild_id = ? "
            "ORDER BY hours ASC, role_id ASC",
            (int(guild_id),),
        ).fetchall()
    finally:
        conn.close()
    return [
        StudyMilestone(
            guild_id=int(row[0]),
            hours=int(row[1]),
            role_id=int(row[2]),
            basis=row[3],
            created_at=row[4],
        )
        for row in rows
    ]


def count_study_milestones(guild_id) -> int:
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM guild_study_milestones WHERE guild_id = ?",
            (int(guild_id),),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0] or 0) if row is not None else 0


def add_study_milestone(guild_id, hours, role_id, basis="server") -> str:
    """Add one (hours, role_id) milestone; returns 'added' or 'exists'."""
    valid_hours = _validate_study_milestone_hours(hours)
    rid = _validate_study_milestone_role_id(role_id)
    valid_basis = _validate_study_milestone_basis(basis)
    gid = int(guild_id)
    now = _study_milestone_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT basis FROM guild_study_milestones "
            "WHERE guild_id = ? AND hours = ? AND role_id = ?",
            (gid, valid_hours, rid),
        ).fetchone()
        if existing is not None:
            existing_basis = existing[0]
            conn.rollback()
            if existing_basis == valid_basis:
                return "exists"
            raise ValueError(
                f"This role is already configured for {valid_hours}h with "
                f"basis '{existing_basis}'. Remove it first to change basis."
            )

        count = conn.execute(
            "SELECT COUNT(*) FROM guild_study_milestones WHERE guild_id = ?",
            (gid,),
        ).fetchone()[0]
        if int(count or 0) >= STUDY_MILESTONE_MAX_PER_GUILD:
            raise ValueError(
                f"Maximum {STUDY_MILESTONE_MAX_PER_GUILD} study milestones "
                "per server reached"
            )

        conn.execute(
            "INSERT INTO guild_study_milestones "
            "(guild_id, hours, role_id, basis, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (gid, valid_hours, rid, valid_basis, now),
        )
        conn.commit()
        return "added"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def remove_study_milestone(guild_id, hours, role_id=None) -> int:
    valid_hours = _validate_study_milestone_hours(hours)
    gid = int(guild_id)
    rid = (
        _validate_study_milestone_role_id(role_id)
        if role_id is not None
        else None
    )
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if rid is None:
            affected_states = conn.execute(
                "SELECT DISTINCT user_id, basis FROM "
                "guild_study_milestone_role_state "
                "WHERE guild_id = ? AND hours = ?",
                (gid, valid_hours),
            ).fetchall()
            cursor = conn.execute(
                "DELETE FROM guild_study_milestones "
                "WHERE guild_id = ? AND hours = ?",
                (gid, valid_hours),
            )
            conn.execute(
                "DELETE FROM guild_study_milestone_role_state "
                "WHERE guild_id = ? AND hours = ?",
                (gid, valid_hours),
            )
        else:
            affected_states = conn.execute(
                "SELECT DISTINCT user_id, basis FROM "
                "guild_study_milestone_role_state "
                "WHERE guild_id = ? AND hours = ? AND role_id = ?",
                (gid, valid_hours, rid),
            ).fetchall()
            cursor = conn.execute(
                "DELETE FROM guild_study_milestones "
                "WHERE guild_id = ? AND hours = ? AND role_id = ?",
                (gid, valid_hours, rid),
            )
            conn.execute(
                "DELETE FROM guild_study_milestone_role_state "
                "WHERE guild_id = ? AND hours = ? AND role_id = ?",
                (gid, valid_hours, rid),
            )

        for user_id, basis in affected_states:
            remaining = conn.execute(
                "SELECT 1 FROM guild_study_milestone_role_state "
                "WHERE guild_id = ? AND user_id = ? AND basis = ? LIMIT 1",
                (gid, user_id, basis),
            ).fetchone()
            if remaining is None:
                conn.execute(
                    "DELETE FROM guild_study_milestone_cycles "
                    "WHERE guild_id = ? AND user_id = ? AND basis = ?",
                    (gid, user_id, basis),
                )

        conn.commit()
        return int(cursor.rowcount or 0)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_study_milestone_awards(guild_id, user_id) -> list:
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT guild_id, user_id, hours, role_id, awarded_at "
            "FROM guild_study_milestone_awards "
            "WHERE guild_id = ? AND user_id = ? "
            "ORDER BY hours ASC, role_id ASC",
            (int(guild_id), int(user_id)),
        ).fetchall()
    finally:
        conn.close()
    return [
        StudyMilestoneAward(
            guild_id=int(row[0]),
            user_id=int(row[1]),
            hours=int(row[2]),
            role_id=int(row[3]),
            awarded_at=row[4],
        )
        for row in rows
    ]


def record_study_milestone_award(guild_id, user_id, hours, role_id) -> bool:
    """Record a granted milestone award idempotently; True only on first insert."""
    valid_hours = _validate_study_milestone_hours(hours)
    rid = _validate_study_milestone_role_id(role_id)
    conn = db_connect()
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO guild_study_milestone_awards "
            "(guild_id, user_id, hours, role_id, awarded_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                int(guild_id),
                int(user_id),
                valid_hours,
                rid,
                _study_milestone_now(),
            ),
        )
        conn.commit()
        return cursor.rowcount == 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_study_milestone_basis_seconds(guild_id, user_id, basis) -> float:
    """Return seconds for one milestone basis using existing stats semantics."""
    valid_basis = _validate_study_milestone_basis(basis)
    if valid_basis == "server":
        return get_guild_user_study_seconds(guild_id, user_id)

    stats = _get_user_stats_sync(int(user_id))
    index = _STUDY_MILESTONE_BASIS_INDEX[valid_basis]
    return float(stats[index] or 0.0)


def upsert_study_milestone_cycle(
    guild_id, user_id, basis, now_ts=None
) -> StudyMilestoneCycle:
    valid_basis = _validate_study_milestone_basis(basis)
    if valid_basis not in STUDY_MILESTONE_PERIODIC_BASES:
        raise ValueError("Only periodic bases can have a cycle")
    gid = int(guild_id)
    uid = int(user_id)
    now = float(time.time() if now_ts is None else now_ts)
    next_change_at = _next_study_milestone_boundary(valid_basis, now)
    conn = db_connect()
    try:
        conn.execute(
            "INSERT INTO guild_study_milestone_cycles "
            "(guild_id, user_id, basis, assigned_at, next_change_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, basis) DO UPDATE SET "
            "assigned_at = excluded.assigned_at, "
            "next_change_at = excluded.next_change_at",
            (gid, uid, valid_basis, now, next_change_at),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return StudyMilestoneCycle(
        guild_id=gid,
        user_id=uid,
        basis=valid_basis,
        assigned_at=now,
        next_change_at=next_change_at,
    )


def get_study_milestone_cycle(guild_id, user_id, basis):
    valid_basis = _validate_study_milestone_basis(basis)
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT guild_id, user_id, basis, assigned_at, next_change_at "
            "FROM guild_study_milestone_cycles "
            "WHERE guild_id = ? AND user_id = ? AND basis = ?",
            (int(guild_id), int(user_id), valid_basis),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return StudyMilestoneCycle(
        guild_id=int(row[0]),
        user_id=int(row[1]),
        basis=row[2],
        assigned_at=float(row[3]),
        next_change_at=float(row[4]),
    )


def list_study_milestone_cycles(guild_id, user_id) -> list:
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT guild_id, user_id, basis, assigned_at, next_change_at "
            "FROM guild_study_milestone_cycles "
            "WHERE guild_id = ? AND user_id = ? "
            "ORDER BY next_change_at ASC, basis ASC",
            (int(guild_id), int(user_id)),
        ).fetchall()
    finally:
        conn.close()
    return [
        StudyMilestoneCycle(
            guild_id=int(row[0]),
            user_id=int(row[1]),
            basis=row[2],
            assigned_at=float(row[3]),
            next_change_at=float(row[4]),
        )
        for row in rows
    ]


def list_due_study_milestone_cycles(now_ts=None, limit=100) -> list:
    now = float(time.time() if now_ts is None else now_ts)
    query = (
        "SELECT guild_id, user_id, basis, assigned_at, next_change_at "
        "FROM guild_study_milestone_cycles "
        "WHERE next_change_at <= ? "
        "ORDER BY next_change_at ASC, guild_id ASC, user_id ASC"
    )
    params = [now]
    if limit is not None:
        query += " LIMIT ?"
        params.append(int(limit))

    conn = db_connect()
    try:
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [
        StudyMilestoneCycle(
            guild_id=int(row[0]),
            user_id=int(row[1]),
            basis=row[2],
            assigned_at=float(row[3]),
            next_change_at=float(row[4]),
        )
        for row in rows
    ]


def delete_study_milestone_cycle(guild_id, user_id, basis) -> int:
    valid_basis = _validate_study_milestone_basis(basis)
    conn = db_connect()
    try:
        cursor = conn.execute(
            "DELETE FROM guild_study_milestone_cycles "
            "WHERE guild_id = ? AND user_id = ? AND basis = ?",
            (int(guild_id), int(user_id), valid_basis),
        )
        conn.commit()
        return int(cursor.rowcount or 0)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_study_milestone_cycle_if_empty(
    guild_id, user_id, basis
) -> bool:
    valid_basis = _validate_study_milestone_basis(basis)
    gid = int(guild_id)
    uid = int(user_id)
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        remaining = conn.execute(
            "SELECT 1 FROM guild_study_milestone_role_state "
            "WHERE guild_id = ? AND user_id = ? AND basis = ? LIMIT 1",
            (gid, uid, valid_basis),
        ).fetchone()
        if remaining is not None:
            conn.rollback()
            return False
        cursor = conn.execute(
            "DELETE FROM guild_study_milestone_cycles "
            "WHERE guild_id = ? AND user_id = ? AND basis = ?",
            (gid, uid, valid_basis),
        )
        conn.commit()
        return int(cursor.rowcount or 0) > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_study_milestone_role_state(
    guild_id, user_id, hours, role_id, basis
) -> StudyMilestoneRoleState:
    valid_hours = _validate_study_milestone_hours(hours)
    rid = _validate_study_milestone_role_id(role_id)
    valid_basis = _validate_study_milestone_basis(basis)
    if valid_basis not in STUDY_MILESTONE_PERIODIC_BASES:
        raise ValueError("Only periodic bases can have role state")
    gid = int(guild_id)
    uid = int(user_id)
    conn = db_connect()
    try:
        conn.execute(
            "INSERT INTO guild_study_milestone_role_state "
            "(guild_id, user_id, hours, role_id, basis) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, hours, role_id) DO UPDATE SET "
            "basis = excluded.basis",
            (gid, uid, valid_hours, rid, valid_basis),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return StudyMilestoneRoleState(
        guild_id=gid,
        user_id=uid,
        hours=valid_hours,
        role_id=rid,
        basis=valid_basis,
    )


def list_study_milestone_role_states(
    guild_id, user_id, basis=None
) -> list:
    query = (
        "SELECT guild_id, user_id, hours, role_id, basis "
        "FROM guild_study_milestone_role_state "
        "WHERE guild_id = ? AND user_id = ?"
    )
    params = [int(guild_id), int(user_id)]
    if basis is not None:
        valid_basis = _validate_study_milestone_basis(basis)
        query += " AND basis = ?"
        params.append(valid_basis)
    query += " ORDER BY basis ASC, hours ASC, role_id ASC"

    conn = db_connect()
    try:
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [
        StudyMilestoneRoleState(
            guild_id=int(row[0]),
            user_id=int(row[1]),
            hours=int(row[2]),
            role_id=int(row[3]),
            basis=row[4],
        )
        for row in rows
    ]


def delete_study_milestone_role_state(
    guild_id, user_id, hours, role_id
) -> int:
    valid_hours = _validate_study_milestone_hours(hours)
    rid = _validate_study_milestone_role_id(role_id)
    conn = db_connect()
    try:
        cursor = conn.execute(
            "DELETE FROM guild_study_milestone_role_state "
            "WHERE guild_id = ? AND user_id = ? AND hours = ? "
            "AND role_id = ?",
            (int(guild_id), int(user_id), valid_hours, rid),
        )
        conn.commit()
        return int(cursor.rowcount or 0)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_study_milestone_member_state(
    guild_id, user_id, basis=None
) -> None:
    """Clear scheduler state for a member, or one basis of it."""
    gid = int(guild_id)
    uid = int(user_id)
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if basis is None:
            conn.execute(
                "DELETE FROM guild_study_milestone_role_state "
                "WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM guild_study_milestone_cycles "
                "WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
        else:
            valid_basis = _validate_study_milestone_basis(basis)
            conn.execute(
                "DELETE FROM guild_study_milestone_role_state "
                "WHERE guild_id = ? AND user_id = ? AND basis = ?",
                (gid, uid, valid_basis),
            )
            conn.execute(
                "DELETE FROM guild_study_milestone_cycles "
                "WHERE guild_id = ? AND user_id = ? AND basis = ?",
                (gid, uid, valid_basis),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
