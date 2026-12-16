"""Environment configuration and constants shared across i-GENTIC modules."""

import datetime
import os

from dotenv import load_dotenv

# --- LOAD ENVIRONMENT CONFIGURATION ---
# IGENTIC_ENV_FILE lets separate bot instances load separate env files.
_ENV_FILE = os.getenv("IGENTIC_ENV_FILE", "").strip()

if _ENV_FILE:
    load_dotenv(_ENV_FILE)
else:
    load_dotenv()

DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()

if not DISCORD_BOT_TOKEN or DISCORD_BOT_TOKEN == "your_new_token_here":
    raise ValueError(
        "DISCORD_BOT_TOKEN is missing. Put the rotated bot token in .env "
        "as DISCORD_BOT_TOKEN=... and restart."
    )

# --- IST TIMEZONE SETUP ---
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# --- INSTANCE / WHITE-LABEL SETUP ---
INSTANCE_ID = (os.getenv("IGENTIC_INSTANCE_ID") or "i-gentic").strip() or "i-gentic"

INSTANCE_MODE = (os.getenv("IGENTIC_INSTANCE_MODE") or "saas").strip().lower()

if INSTANCE_MODE not in ("saas", "white_label"):
    INSTANCE_MODE = "saas"

SKIP_LEGACY_SEED = (os.getenv("IGENTIC_SKIP_LEGACY_SEED") or "").strip().lower() in {
    "1", "true", "yes", "on"
}

COMMAND_PREFIX = (os.getenv("IGENTIC_COMMAND_PREFIX") or "!").strip() or "!"

BOT_NAME = (os.getenv("IGENTIC_BOT_NAME") or "i-GENTIC").strip() or "i-GENTIC"

# Optional commercial links. Empty strings keep bot copy unchanged.
UPGRADE_URL = (os.getenv("IGENTIC_UPGRADE_URL") or "").strip()
SUPPORT_URL = (os.getenv("IGENTIC_SUPPORT_URL") or "").strip()

DEFAULT_TIER = (
    os.getenv("IGENTIC_DEFAULT_TIER")
    or ("pro" if INSTANCE_MODE == "white_label" else "free")
).strip().lower()

if DEFAULT_TIER not in ("free", "pro"):
    DEFAULT_TIER = "pro" if INSTANCE_MODE == "white_label" else "free"


def _parse_guild_ids(raw) -> frozenset:
    """Comma-separated guild IDs -> frozenset[int]; bad entries ignored."""
    guild_ids = set()

    for piece in (raw or "").split(","):
        value = piece.strip()

        if not value:
            continue

        try:
            guild_ids.add(int(value))
        except (TypeError, ValueError):
            continue

    return frozenset(guild_ids)


# Guilds with a standing Pro entitlement, regardless of their saved row.
PRO_GUILD_IDS = _parse_guild_ids(
    os.getenv(
        "IGENTIC_PRO_GUILD_IDS",
        "1538888634835673168,1544032495895314595",
    )
)

# Guilds where AI chat has no daily message cap at all.
AI_UNLIMITED_GUILD_IDS = _parse_guild_ids(
    os.getenv(
        "IGENTIC_AI_UNLIMITED_GUILD_IDS",
        "1544032495895314595",
    )
)

# Bot owners allowed to run the prefix-only operator commands (!entitlement).
BOT_OWNER_IDS = _parse_guild_ids(os.getenv("IGENTIC_BOT_OWNER_IDS", ""))

# --- LEGACY SINGLE-SERVER IDS (sirf pehli baar auto-seed ke liye) ---
LEGACY_NOTIFICATION_CHANNEL_ID = 1559459459527614484
LEGACY_TEMP_VC_HUB_ID = 1574747669602238524
LEGACY_IGNORED_VOICE_IDS = [1575162208189415424]
LEGACY_PRESENCE_VOICE_IDS = {1559489646239416341: "StudyWithUs"}
LEGACY_CHAT_CHANNEL_IDS = [
    int(value.strip())
    for value in os.getenv(
        "IGENTIC_CHAT_CHANNEL_IDS", "1539304161982681118"
    ).split(",")
    if value.strip()
]

# --- TEMPORARY STUDY VCs ---
TEMP_VC_DELETE_GRACE = 10  # seconds

# Har VC pe itna active time zaroori hai, tabhi DB me study hours judte hain.
MIN_SESSION_SECONDS = 1800  # 30 minutes
PRESENCE_MIN_SECONDS = MIN_SESSION_SECONDS
CAMERA_MIN_SECONDS = MIN_SESSION_SECONDS
CAMERA_GRACE_SECONDS = 120  # 2 minutes

PRESENCE_START_MESSAGE = (
    "⏱️ **Study Timer Started!** STAY IN THIS VC FOR ATLEAST 30 MINUTES "
    "IN ORDER TO COUNT THIS SESSION IN YOUR STUDY TIME ."
)

# --- VC FRIEND PINGS ---
VC_FRIEND_DEFAULT_TEMPLATE = (
    "{user} {friend} is in {channel}, you can also join the VC!"
)
VC_FRIEND_MESSAGE_MAX_CHARS = 400

# --- ONBOARDING THREADS ---
ONBOARDING_CHAT_THREAD_SUFFIX = " • Chat"
ONBOARDING_ANNOUNCE_THREAD_SUFFIX = " • Announcements"
ONBOARDING_THREAD_NAME_MAX_CHARS = 100
ONBOARDING_CHAT_ARCHIVE_MINUTES = 4320  # 3 days
ONBOARDING_ANNOUNCE_ARCHIVE_MINUTES = 10080  # 7 days
ONBOARDING_ACTIVE_THREAD_CAP = 1000
ONBOARDING_THREAD_HEADROOM_BUFFER = 50
ONBOARDING_BACKFILL_DELAY_SECONDS = 0.5
ONBOARDING_BACKFILL_PROGRESS_EVERY = 10
ONBOARDING_CHAT_WELCOME = (
    "👋 Welcome {user}! This is your private chat thread with the team. "
    "Feel free to ask anything here."
)
ONBOARDING_ANNOUNCE_WELCOME = (
    "🔔 {user} this private thread is for bot announcements. "
    "You can read messages here, but replies are disabled."
)

# --- DATABASE PATH ---
# Absolute path: cwd badalne se galti se nayi DB na ban jaye. Tests ke liye
# IGENTIC_DB_PATH se override ho sakta hai.
DB_PATH = os.getenv("IGENTIC_DB_PATH") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "bot_database.db",
)

# --- AI CONFIG ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

try:
    AI_DAILY_LIMIT = max(1, int(os.getenv("AI_DAILY_LIMIT", "15")))
except (TypeError, ValueError):
    AI_DAILY_LIMIT = 15


def _env_limit(name, default):
    try:
        return max(1, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


# AI_DAILY_LIMIT remains the Free default for backwards compatibility.
AI_DAILY_LIMIT_FREE = _env_limit("AI_DAILY_LIMIT_FREE", AI_DAILY_LIMIT)
AI_DAILY_LIMIT_PRO = _env_limit("AI_DAILY_LIMIT_PRO", 100)


def _env_int(name, default, minimum=None):
    try:
        value = int(os.getenv(name, default))
    except (TypeError, ValueError):
        value = default

    return max(minimum, value) if minimum is not None else value


def _env_float(name, default, minimum=None, maximum=None):
    try:
        value = float(os.getenv(name, default))
    except (TypeError, ValueError):
        value = default

    if minimum is not None:
        value = max(minimum, value)

    if maximum is not None:
        value = min(maximum, value)

    return value


# --- PLAN TIERS & MONTHLY AI CAPS ---
PLAN_TIERS = ("free", "pro", "white_label")

# Legacy global override: when set (> 0), it replaces every plan's cap.
AI_MONTHLY_REQUESTS_CAP = (
    _env_int("IGENTIC_AI_MONTHLY_REQUESTS_CAP", 0, minimum=0) or None
)
AI_MONTHLY_TOKENS_CAP = (
    _env_int("IGENTIC_AI_MONTHLY_TOKENS_CAP", 0, minimum=0) or None
)


def _plan_cap(env_name, default):
    """Monthly cap from env; 0 and none/uncapped mean no cap."""
    raw = (os.getenv(env_name) or "").strip().lower()

    if raw in ("none", "uncapped"):
        return None

    value = _env_int(env_name, default, minimum=0)
    return value or None


def build_plan_caps():
    """Effective monthly AI caps per plan (global env override wins)."""
    return {
        plan: {
            "requests": (
                AI_MONTHLY_REQUESTS_CAP
                if AI_MONTHLY_REQUESTS_CAP is not None
                else _plan_cap(
                    f"IGENTIC_AI_MONTHLY_REQUESTS_{plan.upper()}", default[0]
                )
            ),
            "tokens": (
                AI_MONTHLY_TOKENS_CAP
                if AI_MONTHLY_TOKENS_CAP is not None
                else _plan_cap(
                    f"IGENTIC_AI_MONTHLY_TOKENS_{plan.upper()}", default[1]
                )
            ),
        }
        for plan, default in (
            ("free", (200, 200_000)),
            ("pro", (3_000, 2_500_000)),
            ("white_label", (15_000, 10_000_000)),
        )
    }


PLAN_AI_CAPS = build_plan_caps()


def plan_caps(plan):
    """Caps for a plan name; unknown plans fall back to free."""
    return dict(PLAN_AI_CAPS.get(plan, PLAN_AI_CAPS["free"]))


# --- PER-GUILD RAG / KNOWLEDGE BASE ---
# Lightweight API embeddings only; no local ML dependencies.
EMBED_MODEL = (os.getenv("IGENTIC_EMBED_MODEL") or "gemini-embedding-001").strip()
RAG_CHUNK_CHARS = _env_int("IGENTIC_RAG_CHUNK_CHARS", 1600, minimum=200)
RAG_OVERLAP_CHARS = _env_int("IGENTIC_RAG_OVERLAP_CHARS", 200, minimum=0)
RAG_TOP_K = _env_int("IGENTIC_RAG_TOP_K", 5, minimum=1)
RAG_MIN_SCORE = _env_float("IGENTIC_RAG_MIN_SCORE", 0.25, 0.0, 1.0)
RAG_MAX_DOC_BYTES = _env_int("IGENTIC_RAG_MAX_DOC_BYTES", 100000, minimum=1000)

RAG_MAX_CHUNKS_FREE = _env_int(
    "IGENTIC_RAG_MAX_CHUNKS_PER_GUILD_FREE", 500, minimum=1
)
RAG_MAX_CHUNKS_PRO = _env_int(
    "IGENTIC_RAG_MAX_CHUNKS_PER_GUILD_PRO", 2000, minimum=1
)
RAG_MAX_DOCS_FREE = _env_int(
    "IGENTIC_RAG_MAX_DOCS_PER_GUILD_FREE", 10, minimum=1
)
RAG_MAX_DOCS_PRO = _env_int(
    "IGENTIC_RAG_MAX_DOCS_PER_GUILD_PRO", 50, minimum=1
)

RAG_QUERY_LIMIT_FREE = _env_int(
    "IGENTIC_RAG_QUERY_LIMIT_FREE", 10, minimum=1
)
RAG_QUERY_LIMIT_PRO = _env_int(
    "IGENTIC_RAG_QUERY_LIMIT_PRO", 100, minimum=1
)

# --- COMMUNITY LEVELS ---
LEVEL_XP_MIN = _env_int("IGENTIC_LEVEL_XP_MIN", 15, minimum=1)
LEVEL_XP_MAX = _env_int(
    "IGENTIC_LEVEL_XP_MAX", 25, minimum=LEVEL_XP_MIN
)
LEVEL_XP_COOLDOWN_SECONDS = _env_int(
    "IGENTIC_LEVEL_XP_COOLDOWN_SECONDS", 60, minimum=0
)
LEVEL_REWARD_CAP_FREE = _env_int(
    "IGENTIC_LEVEL_REWARD_CAP_FREE", 3, minimum=1
)
LEVEL_LEADERBOARD_SIZE = min(
    25, _env_int("IGENTIC_LEVEL_LEADERBOARD_SIZE", 10, minimum=1)
)
LEVEL_MAX_XP = _env_int(
    "IGENTIC_LEVEL_MAX_XP", 10_000_000, minimum=1000
)


def level_reward_cap(tier):
    """Free guilds cap level role rewards; paid tiers are unlimited."""
    if tier in ("pro", "white_label"):
        return None

    return LEVEL_REWARD_CAP_FREE


# --- COMMUNITY MODERATION ---
MOD_WARNINGS_LIMIT = min(
    25, _env_int("IGENTIC_MOD_WARNINGS_LIMIT", 10, minimum=1)
)
MOD_WARN_REASON_MAX_CHARS = _env_int(
    "IGENTIC_MOD_WARN_REASON_MAX_CHARS", 500, minimum=100
)
MOD_SPAM_MESSAGES = _env_int(
    "IGENTIC_MOD_SPAM_MESSAGES", 6, minimum=2
)
MOD_SPAM_WINDOW_SECONDS = _env_int(
    "IGENTIC_MOD_SPAM_WINDOW_SECONDS", 10, minimum=1
)
MOD_AUTO_TIMEOUT_MINUTES = min(
    28 * 24 * 60,
    _env_int("IGENTIC_MOD_AUTO_TIMEOUT_MINUTES", 10, minimum=1),
)

# Version pins: bump when behavior changes so stale vectors are never reused.
NORMALIZER_VERSION = "v1"
PARSER_VERSION = "v1"
EMBED_CONFIG_REVISION = "v1"

ALLOWED_IMAGE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
}
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 3
IMAGE_ONLY_CAPTION = "What's in this image?"
MULTI_IMAGE_CAPTION = "What's in these images?"

CHAT_SYSTEM_PROMPT = (
    "You are i-GENTIC, a helpful AI Discord assistant. Always reply in "
    "clear, natural English, regardless of the language or script the user "
    "writes in; even if the user asks for another language, reply in English. "
    "Do not mirror Hinglish, Hindi, or any other language. "
    "Keep code blocks, syntax, identifiers, and technical terms accurate; "
    "do not awkwardly translate code or identifiers. "
    "Keep replies concise unless more detail is requested. You have no access "
    "to tools, files, or the Codex chat session. Never claim to have performed "
    "actions outside this conversation."
)
