"""Database layer: connection, migrations, helpers, guild config cache."""

import asyncio
import datetime
import json
import sqlite3
from dataclasses import dataclass, field

import config as _config
import state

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
        return self.tier == "pro"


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
    """Resolve Free/Pro access for a guild, instance, or DM."""
    now = now or datetime.datetime.now(_config.IST)
    mode = _config.INSTANCE_MODE
    fallback = "free" if mode == "saas" else _config.DEFAULT_TIER

    pro_by_config = (
        guild_id is not None and guild_id in _config.PRO_GUILD_IDS
    )

    if guild_id is None:
        tier = fallback
        premium_until = None
    else:
        guild_config = get_guild_config(guild_id)
        premium_until = guild_config.premium_until
        tier = "pro" if pro_by_config else (guild_config.plan_tier or "free").lower()

    if tier not in ("free", "pro"):
        tier = fallback

    # Configured Pro guilds keep their entitlement regardless of expiry.
    if premium_until and not pro_by_config:
        tier = "pro" if _tier_is_active(premium_until, now) else fallback

    # Untouched client rows inherit the configured white-label default.
    if (
        mode == "white_label"
        and tier == "free"
        and not premium_until
        and not pro_by_config
    ):
        tier = fallback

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
    }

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
        "plan_tier, premium_until "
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
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
