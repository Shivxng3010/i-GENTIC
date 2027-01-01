"""Backward-compatible import surface for the cogs-based i-GENTIC.

The real entrypoint is bot.py. Importing this module preloads the extensions
only when setup_hook has not run (offline tests and legacy scripts), then
re-exports everything older callers and tests expect.
"""

import asyncio
import logging
import sys
import types as _std_types

import config
import db
import leveling
import module_registry
import modules_runtime
import onboarding_backfill
import onboarding_threads
import state
import usage_caps

from config import (
    IST,
    INSTANCE_ID,
    INSTANCE_MODE,
    SKIP_LEGACY_SEED,
    COMMAND_PREFIX,
    BOT_NAME,
    UPGRADE_URL,
    SUPPORT_URL,
    DEFAULT_TIER,
    PRO_GUILD_IDS,
    AI_UNLIMITED_GUILD_IDS,
    DISCORD_BOT_TOKEN,
    LEGACY_NOTIFICATION_CHANNEL_ID,
    LEGACY_TEMP_VC_HUB_ID,
    LEGACY_IGNORED_VOICE_IDS,
    LEGACY_PRESENCE_VOICE_IDS,
    LEGACY_CHAT_CHANNEL_IDS,
    TEMP_VC_DELETE_GRACE,
    MIN_SESSION_SECONDS,
    PRESENCE_MIN_SECONDS,
    CAMERA_MIN_SECONDS,
    CAMERA_GRACE_SECONDS,
    PRESENCE_START_MESSAGE,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    AI_DAILY_LIMIT,
    AI_DAILY_LIMIT_FREE,
    AI_DAILY_LIMIT_PRO,
    EMBED_MODEL,
    RAG_CHUNK_CHARS,
    RAG_OVERLAP_CHARS,
    RAG_TOP_K,
    RAG_MIN_SCORE,
    RAG_MAX_DOC_BYTES,
    RAG_MAX_CHUNKS_FREE,
    RAG_MAX_CHUNKS_PRO,
    RAG_MAX_DOCS_FREE,
    RAG_MAX_DOCS_PRO,
    RAG_QUERY_LIMIT_FREE,
    RAG_QUERY_LIMIT_PRO,
    NORMALIZER_VERSION,
    PARSER_VERSION,
    EMBED_CONFIG_REVISION,
    ALLOWED_IMAGE_MIMES,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_MESSAGE,
    IMAGE_ONLY_CAPTION,
    MULTI_IMAGE_CAPTION,
    CHAT_SYSTEM_PROMPT,
    LEVEL_XP_MIN,
    LEVEL_XP_MAX,
    LEVEL_XP_COOLDOWN_SECONDS,
    LEVEL_REWARD_CAP_FREE,
    LEVEL_LEADERBOARD_SIZE,
    LEVEL_MAX_XP,
    level_reward_cap,
)

from state import (
    guild_config_cache,
    temp_category_ids,
    plan_messages,
    chat_histories,
    chat_busy,
    task_views,
    task_alert_users,
    task_alert_channels,
    level_cooldowns,
)

from db import (
    GuildConfig,
    Entitlement,
    QuotaStatus,
    db_connect,
    ai_usage_date,
    get_ai_usage,
    increment_ai_usage,
    cleanup_ai_usage,
    ai_limit_reset_text,
    get_entitlement,
    set_guild_plan_tier,
    feature_limit,
    get_feature_usage,
    increment_feature_usage,
    check_quota,
    record_usage,
    _json_id_list,
    _json_presence_map,
    get_guild_config,
    invalidate_guild_config,
    save_guild_config,
    resolve_reminder_mode,
    guild_config_exists,
    seed_legacy_config_for_guild,
    auto_seed_legacy_configs,
    _init_db_sync,
    _start_live_session_sync,
    start_live_session,
    _get_live_session_sync,
    get_live_session,
    _set_live_session_mode_sync,
    set_live_session_mode,
    _pause_live_session_sync,
    pause_live_session,
    _resume_live_session_sync,
    resume_live_session,
    _end_live_session_sync,
    end_live_session,
    _add_temp_channel_sync,
    add_temp_channel,
    _remove_temp_channel_sync,
    remove_temp_channel,
    vc_get_notification,
    vc_claim_notification,
    vc_clear_notification,
    vc_reconcile_guild_notifications,
    add_vc_friend,
    remove_vc_friend,
    list_vc_friends,
    list_vc_watchers,
    get_watchers_for_friend,
    set_vc_friend_message,
    get_vc_friend_message,
    get_onboarding_thread,
    save_onboarding_thread,
    delete_onboarding_thread,
    get_onboarding_thread_by_announce,
    list_onboarding_threads,
    GuildModuleState,
    usage_period,
    get_guild_module_state,
    get_guild_modules,
    ensure_guild_module_state,
    set_guild_mode,
    get_guild_entitlement_row,
    ensure_guild_entitlement,
    set_guild_entitlement,
    list_guild_entitlements,
    get_guild_usage_monthly,
    top_guild_usage,
    increment_guild_usage,
    backfill_entitlement_caps,
    _save_study_session_sync,
    save_study_session,
    _get_user_stats_sync,
    get_user_stats,
    complete_task,
    save_plan_tasks,
    mark_task_reminded,
    create_task_reminder,
    list_pending_task_reminders,
    cancel_task_reminder,
    fetch_due_task_reminders,
    mark_task_reminder_sent,
    mark_task_reminder_failed,
    get_task_reminder,
    kb_document_counts,
    kb_get_documents,
    kb_get_document,
    kb_fetch_vectors,
    kb_save_document,
    kb_delete_document,
    kb_clear_guild,
    kb_get_cached_embedding,
    kb_put_cached_embedding,
    kb_log_query,
    LevelSettings,
    LevelProfile,
    LevelChange,
    get_level_profile,
    record_level_activity,
    set_level_xp,
    reset_level_profile,
    get_level_leaderboard,
    get_level_rank,
    get_level_settings,
    save_level_settings,
    set_level_announce_channel,
    set_level_announce_enabled,
    add_level_ignored_channel,
    remove_level_ignored_channel,
    list_level_rewards,
    count_level_rewards,
    add_level_reward,
    remove_level_reward,
)

from leveling import (
    LEVEL_BASE_XP,
    LEVEL_STEP_XP,
    xp_for_level,
    level_from_xp,
    level_progress,
    progress_bar,
)

from usage_caps import (
    MonthlyCapStatus,
    usage_totals,
    check_guild_cap,
    record_ai_usage,
    month_reset_text,
    cta_line,
    append_cta,
    pro_required_message,
    cap_block_message,
    usage_summary,
)

from bot import bot

logger = logging.getLogger("i_GENTIC")

# Offline callers/tests import this module without running bot.py's setup_hook.
# Load the extensions here in that case; setup_hook itself is guarded too, so
# a later bot.run() never loads a second copy.
if not bot.extensions:
    for extension in (
        "cogs.voice",
        "cogs.planner",
        "cogs.reminders",
        "cogs.son_memes",
        "cogs.ai_chat",
        "cogs.study",
        "cogs.levels",
        "cogs.moderation",
        "cogs.tickets",
        "cogs.applications",
        "cogs.welcome",
        "cogs.autoroles",
        "cogs.self_roles",
        "cogs.reaction_roles",
        "cogs.verification",
        "cogs.setup",
        "cogs.knowledge",
        "cogs.onboarding",
        "cogs.modules",
        "cogs.owner",
    ):
        asyncio.run(bot.load_extension(extension))

# discord.py rebuilds extension module objects during load_extension. Bind the
# loaded copies so re-exports and patch targets are the same modules the
# cogs' handlers execute in.
voice = sys.modules["cogs.voice"]
planner = sys.modules["cogs.planner"]
reminders = sys.modules["cogs.reminders"]
son_memes = sys.modules["cogs.son_memes"]
ai_chat = sys.modules["cogs.ai_chat"]
study = sys.modules["cogs.study"]
levels = sys.modules["cogs.levels"]
moderation = sys.modules["cogs.moderation"]
tickets = sys.modules["cogs.tickets"]
applications = sys.modules["cogs.applications"]
welcome = sys.modules["cogs.welcome"]
autoroles = sys.modules["cogs.autoroles"]
self_roles = sys.modules["cogs.self_roles"]
reaction_roles = sys.modules["cogs.reaction_roles"]
verification = sys.modules["cogs.verification"]
setup = sys.modules["cogs.setup"]
knowledge = sys.modules["cogs.knowledge"]
onboarding = sys.modules["cogs.onboarding"]
modules_cog = sys.modules["cogs.modules"]
owner_cog = sys.modules["cogs.owner"]

from cogs.planner import (
    PLAN_PAGE_SIZE,
    chunk_tasks,
    make_embed,
    DMTaskView,
    ChecklistView,
    register_task_view,
    remove_task_view,
    register_task_views,
    TASK_REMINDER_WINDOW,
    parse_task_time,
    is_task_due,
    should_remind,
    check_time,
)
from cogs.voice import (
    is_temp_hub,
    is_ignored_only_vc,
    is_temp_channel,
    is_presence_vc,
    is_ignored_vc,
)
from cogs.reminders import parse_duration
from son_meme_pools import (
    clear_pool_files,
    count_pool_images,
    guild_pool_dir,
    init_guild_son_pools,
    list_pool_files,
    pick_error_son_meme,
    pick_normal_son_meme,
    remove_pool_file,
    resolve_pool_file,
)
from cogs.ai_chat import (
    get_gemini_client,
    prepare_image_attachments,
    split_chat_messages,
    gemini_error_guidance,
    generate_chat_reply,
    bot_user_id,
    is_human_reply,
)
from cogs.study import format_time

# Purane callers/tests app.DB_PATH aur app.temp_channel_ids assign karte hain.
# Naye modules owner hain, isliye assignment unhein forward karo.
class _IGenticModule(_std_types.ModuleType):
    @property
    def DB_PATH(self):
        return config.DB_PATH

    @DB_PATH.setter
    def DB_PATH(self, value):
        config.DB_PATH = value
        db.DB_PATH = value

    @property
    def temp_channel_ids(self):
        return state.temp_channel_ids

    @temp_channel_ids.setter
    def temp_channel_ids(self, value):
        state.temp_channel_ids = value


sys.modules[__name__].__class__ = _IGenticModule


if __name__ == "__main__":
    bot.run(DISCORD_BOT_TOKEN)
