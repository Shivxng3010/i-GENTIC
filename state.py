"""Shared mutable state for i-GENTIC.

No imports from config, db, or the bot module: cogs can import this freely
without creating circular imports.
"""

from collections import OrderedDict

# Set once by the entrypoint so helper modules can reach the bot without
# importing it (which would create a cycle).
active_bot = None

# Config cache, keyed by guild_id.
guild_config_cache = {}

# Module enablement, keyed by guild_id. A missing entry means "load from DB".
module_enabled_cache = {}
module_mode_cache = {}

# guild_id -> raw guild_entitlements row (dict) or None; invalidated on write.
guild_entitlement_cache = {}

# guild_id -> temporary-VC hub category_id (resolved at startup).
temp_category_ids = {}

# Temp channels seen while the bot is running.
temp_channel_ids = set()

# (user_id, guild_id) -> [(channel_id, message_id), ...].
plan_messages = {}

# Per-channel/per-user AI conversation and in-flight request guards.
chat_histories = OrderedDict()
chat_busy = {}

# task_id -> persistent DMTaskView.
task_views = {}

# Task-alert user/DM caches for the reminder loop.
task_alert_users = {}
task_alert_channels = {}

# Voice accountability timers, keyed by (guild_id, member_id).
kick_timers = {}
voice_warning_sent = set()
ignored_channel_timers = {}

# channel_id -> human occupants, tracked before each await on join.
study_vc_members = {}

# (guild_id, user_id) -> {alias: chunk_id} for the latest grounded answer.
kb_aliases = {}

# (guild_id, user_id) -> monotonic timestamp of the last XP award.
level_cooldowns = {}

# (guild_id, user_id) -> recent monotonic message timestamps for automod spam.
mod_spam_messages = {}
