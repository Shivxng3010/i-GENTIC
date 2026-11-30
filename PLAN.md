# i-GENTIC — SaaS Roadmap & Execution Plan

**Last updated:** 2026-11-30
**Current status:** Phase 0 ✅ complete. Phase 1 ✅ complete. Phase 2 ✅ complete. Phase 3 ✅ complete. Phase 4 ✅ complete. Phase 5 in progress (legal/hosting/billing decisions open). Phase 6 implemented, PAWS verification pending.
**Target:** Single-server study bot → public multi-server Discord SaaS.

---

## 1. Current State (verified)

### Files
- Entrypoint: `D:\Desktop\discord-bots\bot.py` (bot setup, `setup_hook`, `on_ready`); `i_GENTIC.py` is a compatibility shim re-exporting the cogs-based API. All modules pass `python -m py_compile`.
- Database: `D:\Desktop\discord-bots\bot_database.db`.
- Older unrelated copy: `C:\Users\Lenovo\OneDrive\Desktop\i-GENTIC_bot\i_GENTIC.py` — **do not use**.

### DB tables
| Table | Columns |
|---|---|
| `study_sessions` | `id, user_id, duration, session_date, guild_id` |
| `daily_tasks` | `id, user_id, task_name, time, is_done, guild_id, last_reminded_date` |
| `live_sessions` | `user_id, start_time, mode, channel_id, accumulated_seconds, resumed_at` |
| `temp_channels` | `channel_id, owner_id, created_at` |
| `guild_configs` | `guild_id, notification_channel_id, temp_hub_id, ignored_voice_ids, presence_voice_ids, chat_channel_ids, reminder_mode, premium, created_at, updated_at` |
| `ai_usage` | `user_id, usage_date, count` (PK: user_id + usage_date) |

`study_sessions.guild_id` was added for the per-server leaderboard. Old rows have `guild_id = NULL`. `daily_tasks` gained per-guild ownership and once-per-day reminder tracking in Phase 2; `ai_usage` backs the Phase 3 daily AI limit.

### Features already implemented
- Temp VC category detection from hub `1574747669602238524`; tracking via `on_guild_channel_create`; auto-delete after 10s empty; restart reconciliation.
- `StudyWithUs` (`1559489646239416341`) permanent presence VC: no camera/SS, no kick, never deleted.
- Ignored VC `1575162208189415424`: no kick, no session, no ping, no delete; 2-min jump grace for saving.
- Normal VCs: camera/screen-share required; 2-min pause buffer; resume within 2 min; kick after 2 min; 30-min minimum active time.
- Presence join DM exact text:
  `⏱️ **Study Timer Started!** STAY IN THIS VC FOR ATLEAST 30 MINUTES IN ORDER TO COUNT THIS SESSION IN YOUR STUDY TIME .`
- First-member `@everyone` notification for StudyWithUs + normal VCs; no ping for temp VCs.
- Per-server leaderboard: `WHERE guild_id = ?`, zero-time filter, current members only, legacy NULL rows counted only for current members, all qualifying users, pagination.
- `!plan <schedule>` with channel checklist (`ChecklistView`) tick buttons.
- Task reminders: 10-second loop, 6-minute window from scheduled start, plain DM `⏰ TIME FOR <task>` + `DMTaskView` tick button.
- DM tick syncs the channel plan message (embed + fresh checklist) via `plan_messages` memory map.
- Time parsing: `6`, `6:00`, `18:30`, and ranges like `15:38 to 15:59` (start time used).
- Bot prefix `!`. Commands: `reset` (`clear`, `newchat`), `mystats` (`stats`, `hours`), `leaderboard` (`lb`), `plan`.
- AI chat in configured `CHAT_CHANNEL_IDS` + DMs via OpenAI `gpt-6-astra` (`requests`).

### Current debt / constraints
- Hardcoded bot token in `bot.run(...)`; token exposed in chat/screenshots → **must rotate**.
- `load_dotenv()` and `DISCORD_BOT_TOKEN` are commented out.
- `CHAT_CHANNEL_IDS` defaults to `1539304161982681118`.
- All channel IDs are global constants (single-server design).
- `temp_category_id` is global, not per-guild.
- 19 direct `sqlite3.connect(DB_PATH)` calls, no timeout/WAL.
- `ChecklistView` adds one button per task; Discord max is 25 components/message → >25 tasks crashes.
- Views are non-persistent; buttons fail after bot restart.
- DM reminders repeat every 10s for 6 minutes — fine for operator's server, risky for public SaaS.
- `daily_tasks` has no `guild_id` and no per-day reminder tracking.

---

## 2. Locked Decisions

| Decision | Choice |
|---|---|
| Public default reminder mode | `once` (1 DM per task per day) |
| Operator's server | `repeat` (10s / 6 min), auto-seeded |
| Reminder tracking | `last_reminded_date TEXT`, **not** boolean `reminded` |
| Per-guild config | `guild_configs` table + `guild_config_cache` |
| Plan ownership | `daily_tasks.guild_id` (nullable; DM-created plan = NULL → `once`) |
| Slash commands | Hybrid (`!` prefix + `/` slash) |
| >25 tasks | Pagination / multiple plan messages (not silent cap) |
| Current server migration | Auto-seed from old hardcoded IDs |
| Phase order | 0 → 1 → 2 → 3 → 4 → 5 (Cogs split last) |
| Token | Rotate + `.env`; never commit |

---

## 3. Phase 0 — Safety & Environment ✅

### 0.1 Backup
- Copy `i_GENTIC.py` → `i_GENTIC.py.bak_20261129`.
- Copy `bot_database.db` → `bot_database.db.bak_20261129`.
- Optionally initialize git in `D:\Desktop\discord-bots` for rollback.

### 0.2 Token rotation (manual, user)
1. Discord Developer Portal → Applications → i-GENTIC → Bot → **Reset Token**.
2. Put new token only in `.env`.
3. Never paste it in chat or commit it.

**Status 2026-11-29:** token rotation confirmed done by the operator. The token is only in `.env`, which stays gitignored, untracked, and untouched by this workspace. No token value is recorded here or in source.

### 0.3 `.env`
```env
DISCORD_BOT_TOKEN=your_new_token_here
GEMINI_API_KEY=your_gemini_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
AI_DAILY_LIMIT=15
```

### 0.4 `.gitignore`
```gitignore
.env
*.db
*.db-wal
*.db-shm
__pycache__/
*.pyc
*.bak_*
```

### 0.5 Code changes
- Uncomment `load_dotenv()`.
- Load and validate `DISCORD_BOT_TOKEN`.
- Replace hardcoded `bot.run("...")` with `bot.run(DISCORD_BOT_TOKEN)`.
- Keep token out of source and logs.

### 0.6 Verification
- `python -m py_compile i_GENTIC.py`
- Bot starts and logs in with `.env` token.
- No old token string remains in source (`grep`).

---

## 4. Phase 1 — Gemini, SQLite, Pagination, Persistent Views ✅

**Completed 2026-11-29.** What shipped:
- Gemini via `google-genai`; default model `gemini-3.5-flash-lite` (2.5-flash returns 404, 3.8-flash returns 503 on the operator's key). Hinglish error mapping for 400/401/403/404/429/500/503.
- `db_connect()` + WAL + `busy_timeout`; actual direct-connect count was **17**, not 19.
- Absolute `DB_PATH` next to the script, `IGENTIC_DB_PATH` override for tests.
- 25-task pagination with `Page i/n`, multi-message refs, and per-page re-render.
- Persistent `DMTaskView` registry; startup re-registration; cleanup on re-plan.
- `tests/test_phase1.py`: 19 offline tests, all passing.
- Live T13 passed: login, Gemini round-trip (0.4s), restart + DM button.

### 4.1 Gemini 3.5 Flash Lite
- `pip install google-genai`.
- Remove `requests` import if unused after migration (currently only used by OpenAI call).
- Replace `generate_chat_reply(messages)`:
  - `from google import genai`, `from google.genai import types`.
  - `client = genai.Client(api_key=GEMINI_API_KEY)`.
  - Convert OpenAI-style messages:
    - `system` → `types.GenerateContentConfig(system_instruction=...)`.
    - `user` → `types.Content(role="user", parts=[types.Part(text=...)])`.
    - `assistant` → `types.Content(role="model", parts=[...])`.
  - `client.models.generate_content(model=GEMINI_MODEL, contents=..., config=...)`.
  - Return `response.text`; validate non-empty.
- Update `on_message` error handling:
  - Replace `requests.HTTPError` with Gemini `APIError` (or catch both during transition).
  - Map 401/403/404/429 to Hinglish guidance.
- Remove `CHAT_MODEL = "gpt-6-astra"`, `CHAT_API_KEY`, OpenAI endpoint.
- Keep `CHAT_SYSTEM_PROMPT` and 12-message history cap.

### 4.2 SQLite WAL + timeout
- Add helper:
  ```python
  def db_connect():
      conn = sqlite3.connect(DB_PATH, timeout=10)
      conn.execute("PRAGMA busy_timeout = 10000")
      return conn
  ```
- In `_init_db_sync()`:
  ```python
  conn.execute("PRAGMA journal_mode=WAL")
  ```
- Replace all 19 `sqlite3.connect(DB_PATH)` calls with `db_connect()`.
- Note: WAL creates `-wal` / `-shm` files; include them in backups.

### 4.3 25-button pagination
- Discord limit: 25 components per message (5 rows × 5).
- Recommended: send multiple plan messages, each with ≤25 task buttons.
- `plan` command:
  - Chunk `tasks_list` into groups of 25.
  - Send one embed + `ChecklistView` per chunk.
  - Store all message refs per user: `plan_messages[user_id] = [(channel_id, message_id), ...]`.
- `DMTaskView.sync_plan_message` updates **all** stored plan messages.
- Keep `ChecklistView` button label truncation at 80 chars.
- Do not silently drop tasks beyond 25.

### 4.4 Persistent views
- `DMTaskView`:
  - At startup, fetch all tasks (`id, task_name, user_id`) and `bot.add_view(DMTaskView(...))` for each.
  - Keep `task_views[task_id]` map; `bot.remove_view(...)` when a plan is replaced.
  - `custom_id = f"dm_task_{task_id}"` is unique per task.
- `ChecklistView`:
  - Needs persisted plan-message refs to reconstruct after restart.
  - Defer full persistence to Phase 2 (add `plan_messages` table), or register from in-memory refs only.
  - After pagination, each page has its own view with the same `task_{id}` custom_ids; register one view per page subset. Ensure no duplicate `custom_id` across registered views.
- Tradeoff: per-task persistent views can grow with many users. Add cleanup on `!plan` reset and on task completion if feasible.
- If persistence proves too heavy, document that old buttons fail after restart but new 10s DMs provide fresh buttons.

### 4.5 Phase 1 tests
- Compile + import (bot.run guarded by `__main__`).
- Mock Gemini response unit test (no live API needed).
- WAL enabled check (`PRAGMA journal_mode` returns `wal`).
- 30-task plan: 2 messages, 25 + 5 buttons, no crash.
- Restart test: DM button works after restart (if persistent views implemented).
- All old commands/events still present.

---

## 5. Phase 2 — Multi-Server Config + Reminder Modes ✅

**Completed 2026-11-29.** What shipped:
- `guild_configs` table + in-memory cache, safe `once`/empty defaults for new guilds, JSON-encoded ID lists and presence map.
- `daily_tasks.guild_id` + `last_reminded_date` migrations (idempotent, preserve legacy rows); `synchronous=NORMAL` alongside WAL.
- `once` (1 DM/task/day, restart-safe) vs `repeat` (10s/6min) reminder modes; NULL-guild DM plans always `once`.
- `/setup` group with `notification`, `temp-hub`, `ignored-vc`, `presence-vc`, `chat-channel`, `reminder-mode`, `show` (Manage Server gate).
- Per-guild config lookups and `temp_category_ids` keyed by guild; legacy operator server auto-seeded as `repeat` once, then never overwritten.
- Plans scoped per `(user_id, guild_id)`; DM-created plans use `guild_id = NULL`.
- Duplicate DM button fix: done-task views stay registered and a second tick returns ephemeral `✅ Ye task pehle hi complete ho chuka hai.` instead of timing out. Stale plan-message deletion wrapped in try/except.
- `tests/test_phase2.py`: 23 offline tests; full suite is 42 passing tests (`python -m unittest discover -s tests -v`).

### 5.1 `guild_configs` schema
```sql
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
);
```
- JSON text for lists/maps (`json` module).
- `presence_voice_ids` example: `{"1559489646239416341": "StudyWithUs"}`.
- `reminder_mode` values: `once`, `repeat`.

### 5.2 Config cache
```python
guild_config_cache = {}

def get_guild_config(guild_id): ...
def invalidate_guild_config(guild_id): ...
```
- Defaults if row missing: empty lists, `reminder_mode='once'`, `premium=0`.
- Invalidate after `/setup` writes.

### 5.3 `daily_tasks` migration
```sql
ALTER TABLE daily_tasks ADD COLUMN guild_id INTEGER;
ALTER TABLE daily_tasks ADD COLUMN last_reminded_date TEXT;
```
- `plan` command stores `ctx.guild.id` if in a guild, else `NULL`.
- New tasks start with `last_reminded_date = NULL`.

### 5.4 Reminder logic (`check_time`)
- Query: `SELECT id, user_id, guild_id, task_name, time, last_reminded_date FROM daily_tasks WHERE is_done = 0`.
- Resolve mode:
  - `guild_id` set → `get_guild_config(guild_id).reminder_mode`.
  - `NULL` → `once`.
- Window: `scheduled <= now < scheduled + 6 minutes` (keep current).
- `once`:
  - If `last_reminded_date == today` (IST) → skip.
  - Send one DM; on success set `last_reminded_date = today`.
  - Restart-safe: no duplicate same-day DM.
  - Next day: date differs → remind again.
- `repeat`:
  - Send every 10s in window (current behavior).
  - No `last_reminded_date` requirement.
- `is_done = 1` always stops reminders.
- DM keeps `DMTaskView` tick button.
- Do **not** use boolean `reminded`.

### 5.5 `/setup` command
- Permission: `manage_guild`.
- Subcommands:
  - `/setup notification channel:#...`
  - `/setup temp-hub channel:#...`
  - `/setup ignored-vc add channel:#... | remove channel:#...`
  - `/setup presence-vc add channel:#... label:StudyWithUs | remove channel:#...`
  - `/setup chat-channel add channel:#... | remove channel:#...`
  - `/setup reminder-mode mode:once|repeat`
  - `/setup show`
- Write to DB, invalidate cache, reply with current config.
- `await bot.tree.sync()` in `on_ready` (global; note propagation delay). For testing, sync per guild.

### 5.6 Remove hardcoded IDs
Replace with config lookups:
- `STUDY_NOTIFICATION_CHANNEL_ID` → `config.notification_channel_id`
- `TEMP_VC_HUB_ID` → `config.temp_hub_id`
- `IGNORED_VOICE_CHANNEL_IDS` → `config.ignored_voice_ids`
- `EXCLUDED_VOICE_CHANNEL_IDS` → covered by presence VC config
- `NAMED_PRESENCE_VCS` → `config.presence_voice_ids`
- `CHAT_CHANNEL_IDS` → `config.chat_channel_ids`

Functions to refactor:
- `is_temp_channel(channel)`
- `is_presence_vc(channel)`
- `is_ignored_vc(channel)`
- `notify_study_start`
- `on_message`
- `handle_presence_enter` / `handle_presence_exit`
- `on_voice_state_update`
- `on_guild_channel_create` / `on_guild_channel_delete`
- `reconcile_temp_channels`, `reconcile_presence_channels`, `reconcile_ignored_channels`
- `on_ready` category resolution

Per-guild state:
- `temp_category_ids = {}` keyed by guild ID (replaces global `temp_category_id`).
- Resolve each guild's hub category in `on_ready`.
- `study_vc_members` stays keyed by channel ID (globally unique).
- `temp_channel_ids` stays a global set; `is_temp_channel` uses guild config.

### 5.7 Auto-seed current server
- On first startup after migration, find the guild containing `TEMP_VC_HUB_ID` / notification channel.
- Insert config:
  - `notification_channel_id = 1559459459527614484`
  - `temp_hub_id = 1574747669602238524`
  - `ignored_voice_ids = [1575162208189415424]`
  - `presence_voice_ids = {"1559489646239416341": "StudyWithUs"}`
  - `chat_channel_ids = [1539304161982681118]`
  - `reminder_mode = 'repeat'`
- Other guilds: default `once`, empty config until `/setup`.
- This preserves the existing server's behavior.

### 5.8 Phase 2 tests
- Two test guilds with different configs; verify no cross-guild leakage.
- Current server still gets StudyWithUs/temp VC/ignored VC/notification/chat.
- `once` mode: 1 DM, no duplicate after restart; next day reminds again.
- `repeat` mode: 10s/6min.
- `/setup` updates config and cache.
- Plan in DM → `guild_id NULL` → `once`.
- Leaderboard still per-guild.

---

## 6. Phase 3 — Hybrid Slash Commands + AI Rate Limit ✅

**Completed 2026-11-29.** What shipped:
- `reset`, `mystats`, `leaderboard`, `plan` are hybrid commands: `/` slash names plus original `!` aliases. `/plan` takes a `schedule` string option; `await bot.tree.sync()` remains in `on_ready`.
- `ai_usage` table with `(user_id, usage_date)` PK; `AI_DAILY_LIMIT` default 15 (env). Count checked before the AI call, incremented only on success, limit reply shows IST-midnight reset time; rows older than 30 days cleaned on startup.
- Multimodal AI chat: up to 3 images/message, `image/png|jpeg|webp|gif`, 4 MB each, via `Part.from_bytes`; image-only messages get an empty-caption fallback. Images are used for the triggering message only and never stored in `chat_histories`; an image call counts as one usage.
- Human-to-human replies in AI chat channels are ignored before any AI call, so side-banter does not consume quota.
- Transient Gemini 503/overload gets two short retries (1s, 2s) before the Hinglish overloaded message; non-transient errors fail immediately. Usage increments only after a successful generation.
- `tests/test_phase3.py`: 26 offline tests; full suite is 68 passing tests.

### 6.1 Hybrid commands
Convert:
- `reset` (`clear`, `newchat`)
- `mystats` (`stats`, `hours`)
- `leaderboard` (`lb`)
- `plan` (`schedule_text: str`)

Use:
```python
@bot.hybrid_command(name="leaderboard", aliases=["lb"], description="...")
```
- Slash names: `/leaderboard`, `/mystats`, `/plan`, `/reset`.
- Prefix aliases remain.
- `ctx.send`, `ctx.author`, `ctx.guild` work in both.
- `plan` slash option: `schedule` string; document multiline usage.
- `await bot.tree.sync()` in `on_ready`; global sync may take time to propagate.
- For dev/testing, `await bot.tree.sync(guild=discord.Object(id=...))`.

### 6.2 AI daily limit
```sql
CREATE TABLE IF NOT EXISTS ai_usage (
    user_id INTEGER NOT NULL,
    usage_date TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, usage_date)
);
```
- `AI_DAILY_LIMIT` default 15 (env).
- Before AI call: check count for today's IST date.
- On success: UPSERT increment.
- On limit: reply with remaining reset time (IST midnight).
- Premium bypass later (`premium` flag / `premium_until`).
- Cleanup rows older than 30 days periodically.

### 6.3 Phase 3 tests
- Hybrid commands registered in prefix and slash trees; `!` aliases intact; `/plan` option is `schedule`.
- `ai_usage` schema, per-user/per-day increments, 30-day cleanup, IST reset-time text.
- Limit check blocks before the AI call and never increments on a failed call.
- Human-to-human and unresolved replies skip AI entirely; replies to the bot still trigger it.
- MIME/size/count validation, `Part.from_bytes` payloads, empty-caption fallback, no image blobs in `chat_histories`.
- 503/overload retried twice with 1s/2s backoff; non-transient errors not retried.

### 6.4 Multimodal image chat + chat-guard additions
- `prepare_image_attachments(attachments)` reads Discord attachments asynchronously and returns `(images, skipped)`. Allowed MIME: `image/png`, `image/jpeg`, `image/webp`, `image/gif`; max 4 MB each, max 3 accepted per message. Invalid/oversized/extra attachments are skipped with a brief channel note.
- `split_chat_messages` builds one user `Content` with a text part plus `types.Part.from_bytes(data=..., mime_type=...)` for each image. Empty caption falls back to `What's in this image?` (or `What's in these images?` for multiple).
- Images apply to the triggering message only; `chat_histories` keeps text-only dicts. One image message = one AI usage count.
- `is_human_reply(message, bot_id)` ignores replies whose target is another human (or cannot be resolved), preventing side-banter from consuming the 15/day quota.
- `generate_chat_reply` retries transient Gemini 503/overload errors twice with 1s then 2s backoff before re-raising for the normal Hinglish guidance. `ai_usage` is incremented only after a successful response.

---

## 7. Phase 4 — Cogs Split (last) ✅

**Completed 2026-11-29.** The full split is in place: `config.py`, `state.py`, `db.py`, `bot.py`, and `cogs/{voice,planner,ai_chat,study,setup}.py`. `i_GENTIC.py` is now a compatibility shim only. Full suite after the final step: **70 tests passing**. Details of each incremental step below.

**Post-split live fix (PAWS):** `cogs/ai_chat.py` was missing `get_guild_config` in its `db` imports, so guild-channel AI chat hit `NameError` and stopped replying. Fixed, and covered by two new tests that drive `AIChatCog.on_message` through the real (unpatched) `get_guild_config` path — configured channel replies, unconfigured channel is ignored. A static audit of all 11 modules/cogs for names resolved as module globals but never defined/imported now reports zero findings.

**Progress 2026-11-29:** Foundational modules landed — `config.py` (env vars, constants, DB path), `state.py` (shared mutable containers, no local imports, so no cycles), `db.py` (connection, WAL/migrations, guild config cache, AI usage, live-session/temp-channel/study-session helpers, task DB helpers). `i_GENTIC.py` re-exports all moved names; module-level write-through shims keep `app.DB_PATH` and `app.temp_channel_ids` assignment working for existing callers/tests. Source-hygiene tests now read `db.py` for DB assertions.

`cogs/voice.py` landed next: temp VC creation/deletion and reconciliation, presence VCs, ignored VCs with 2-min jump grace, and camera/accountability kick timers. Voice helpers became `VoiceCog` methods; the three voice events are `@commands.Cog.listener()` and load via `bot.load_extension("cogs.voice")`. Voice timers and `study_vc_members` live in `state.py`. `on_ready` still seeds occupants then calls `VoiceCog.reconcile_*` in the original order. `test_events_registered` now checks cog listeners for those three events. `i_GENTIC.py` re-exports the five config predicates so existing callers/tests are unchanged. Full suite after this step: **68 tests passing**.

`cogs/planner.py` landed next: plan creation/pagination, `DMTaskView` + `ChecklistView`, persistent task-view registration, and the `check_time` reminder loop. `plan` is now `PlannerCog.plan`; views and registration helpers live in the cog module and use `state.active_bot` plus the shared `plan_messages`/`task_views` containers. `check_time` stays a module-level `@tasks.loop` re-exported into `i_GENTIC.py`, still started from `on_ready` (not auto-started at import). All moved names remain re-exported, so `app.DMTaskView`, `app.register_task_views()` etc. are unchanged for callers/tests. Full suite after this step: **68 tests passing**.

`cogs/ai_chat.py` landed next: Gemini replies with 503/overload retry, multimodal image input, human-reply guard, daily AI usage check/increment, `on_message` routing, and `/reset` + `!clear`/`!newchat`. `on_message` is `AIChatCog`'s listener (no duplicate bot-level handler); Gemini helpers, image preparation, the reply guard, and usage helpers live in the cog module and remain re-exported from `i_GENTIC.py`. Because discord.py 2.7 rebuilds extension module objects in `load_extension`, the re-exports are bound from `sys.modules["cogs.ai_chat"]` after loading, so `app.ai_chat` and the cog's handlers share one module (test patch targets stay valid). `chat_histories`/`chat_busy` remain in `state.py`. Tests patch `app.ai_chat.*` for module globals and check `on_message` as a cog listener. Full suite after this step: **68 tests passing**.

`cogs/study.py` landed next: `format_time`, `/mystats` (`!stats`/`!hours`) and `/leaderboard` (`!lb`), including per-guild totals, legacy NULL-row handling, current-member filtering, and page splitting. Both are `StudyCog` hybrid commands with unchanged aliases; `format_time` stays re-exported from `i_GENTIC.py`. The last `@bot.hybrid_command` moved here, so the Phase 3 source-hygiene test now checks `cogs/study.py` for `commands.hybrid_command`. Full suite after this step: **68 tests passing**.

`cogs/setup.py` landed next: the whole `/setup` group (notification, temp-hub, ignored-vc, presence-vc, chat-channel, reminder-mode, show) plus its formatting/guard helpers. The group and nested groups are unchanged; the extension's `setup(bot)` registers `setup_group` with the tree instead of the entrypoint doing so. `temp_category_ids` writes now go through `state.temp_category_ids`. No source-hygiene assertions needed changes — the remaining ones target `i_GENTIC.py`, `db.py`, `cogs/ai_chat.py`, and `cogs/study.py`. Full suite after this step: **68 tests passing**.

`bot.py` landed last: clean entrypoint with intents/bot creation, `setup_hook` loading all five extensions (guarded by `bot.extensions`, so no duplicate loads), and `on_ready` with auto-seed, per-guild hub resolution, voice reconciliation, persistent view registration, AI-usage cleanup, tree sync, and `check_time` start. `i_GENTIC.py` now only imports the bot from `bot.py`, preloads extensions when `setup_hook` has not run (offline tests / legacy `python i_GENTIC.py`), re-exports the full legacy API, and keeps the `DB_PATH`/`temp_channel_ids` write-through shims. Verified: importing `bot.py` alone leaves extensions empty; `setup_hook()` loads the five cogs once; a second call and a later `i_GENTIC` import add nothing. `on_ready` comes from `bot.py`, and `app.ai_chat` is the actual loaded extension module. Full suite: **70 tests passing**.

### Target structure
```
bot.py              # entrypoint, intents, bot setup, extension loading
config.py           # env vars, constants, defaults
db.py               # DB helpers, migrations, guild config cache
cogs/
  voice.py          # temp VCs, presence, ignored VC, camera logic
  planner.py        # plan, checklist, reminders, persistent views
  ai_chat.py        # AI chat, rate limit, Gemini
  study.py          # mystats, leaderboard
  setup.py          # /setup, guild config
```

### Rules
- Move code without behavior changes; one module per commit/step.
- Shared state via `bot` attributes or a `state.py` module.
- `setup_hook` loads extensions.
- Move `check_time` loop to `planner.py`; start in `on_ready` or `setup_hook`.
- Move persistent view registration to the owning cog.
- Keep old commands/events behavior identical.
- Run full test matrix after each move.
- Do this only after Phases 0–3 are stable.

---

## 8. Phase 5 — Hosting, Legal, Billing, Launch

### 8.1 Hosting
- VPS: DigitalOcean / Hetzner, 1 GB RAM, Ubuntu 24.04.
- Python venv; `pip install -r requirements.txt`.
- systemd service:
  - `WorkingDirectory`, `EnvironmentFile=.env`, `Restart=always`, `RestartSec=5`.
- Logs: journald + logrotate.
- SQLite backups: daily `sqlite3 bot_database.db ".backup 'backup.db'"`; include `-wal`/`-shm`.
- Uptime monitoring + alerting.

**Status 2026-11-29:** VPS provider and region are intentionally deferred; no host has been provisioned. Whether to add `davey` for voice support is also open — it is not imported by source and is therefore absent from `requirements.txt`, but discord.py 2.7 logs "davey is not installed, voice will NOT be supported" at startup. Both choices are left to the operator.

### 8.2 Legal
- Privacy Policy and Terms of Service.
- GitHub Pages: `shivxng3010.github.io`.
- Disclose data: user IDs, study sessions, tasks, AI usage counts, transient chat history.
- Discord Developer Portal: privacy policy URL, ToS URL.
- Bot verification: 75–100+ servers, privileged intent justification (`message_content`).
- Support server + documentation.

**Status 2026-11-29 (pages live):**
- Files: `legal/privacy.html`, `legal/terms.html`, with a root `.nojekyll` so GitHub Pages serves the static files without Jekyll processing.
- Live URLs (adjusted from the originally suggested `/i-gentic/privacy.html` so the pages stay grouped under `legal/`): <https://shivxng3010.github.io/i-gentic/legal/privacy.html> and <https://shivxng3010.github.io/i-gentic/legal/terms.html>. Both pages cross-link to each other and carry a contact block.
- Published from the `shivxng3010.github.io` repository (`i-gentic/legal/privacy.html`, `i-gentic/legal/terms.html`, root `.nojekyll`) in commit `0c0559b`. Both URLs are set in the Discord Developer Portal as the bot's Privacy Policy URL and Terms of Service URL.
- Pages disclose Discord user IDs, guild/channel configuration (temp VC hub, ignored/presence VCs, AI chat channels, notification channel, reminder mode), study sessions/stats, daily tasks/reminders, daily AI usage counts, and transient AI chat history plus per-message image attachments; they explain retention, that `!reset`/`/reset` clears AI conversation memory only, non-sale of data, and how to request deletion.
- Contact blocks filled: documentation → `https://shivxng3010.github.io/i-gentic/`; owner contact → `https://github.com/shivxng3010` plus the project site; support/contact → project site and GitHub until a permanent Discord invite exists (no placeholder invite or "to be finalized" note remains in the HTML). Paths remain under `legal/` as recorded above.
- `message_content` privileged intent justification for the Discord Developer Portal: the bot must read message content to reply in configured AI chat channels (e.g. `#bot-chat`) and DMs, to receive image attachments sent with those messages, and to parse prefix commands such as `!plan`, `!reset`, `!mystats`, and `!leaderboard` without requiring an @mention. Least-privilege mitigations: only configured channels/DMs are processed, bot and webhook messages are ignored, human-to-human replies are skipped, and a daily AI limit applies per user.
- **Verification timeline: intentionally deferred.** The pages and intent justification are ready, but no verification date or server-count milestone has been selected.

### 8.3 Billing
- Discord App Subscriptions (global) or Razorpay (India).
- `premium` / `premium_until` in DB.
- Webhooks, idempotency, receipts, refunds.
- Premium features: higher AI limit, aggressive reminders, custom branding, analytics.
- Do not gate core study tracking.

**Status 2026-11-29:** billing provider (Discord App Subscriptions vs Razorpay), the `premium`/`premium_until` schema change, and the premium feature list are intentionally deferred. No billing code or schema migration has been added; `guild_configs` currently has only `premium`.

### 8.4 Launch
- Top.gg, Discord Bot List, demo screenshots.
- Outreach to JEE/NEET/UPSC/CAT/coding servers.
- 1-month Pro trial for admins.
- Feedback loop + analytics.

---

## 9. Phase 6 — Per-Guild Isolated RAG (implemented; PAWS verification pending)

**Status 2026-11-30:** code and offline tests in place; not yet verified live on PAWS.

- `cogs/knowledge.py` (`KnowledgeCog`): `/kb add|list|delete|clear` (admin, guild-only) and `/ask` (hybrid). `/ask` was checked against the existing command surface — no collision; admin commands stay grouped under `/kb`.
- Strict tenant isolation: `guild_id` is required on every KB table row, every SQL filter, every embedding-cache key, and every request-scoped citation alias map. No post-filter access control and no reliance on prompt instructions for isolation.
- Stable identities: `text_hash = sha256(normalize(chunk_text))`, `chunk_id = sha256(guild_id, doc_id, text_hash, occurrence_idx)`. `char_start`/`char_end`, source, parser version, and doc version are payload columns, never part of the ID. One versioned normalizer (`NORMALIZER_VERSION`); raw text retained for display.
- Embeddings via existing `google-genai` client (`client.models.embed_content`); cache key = guild + `sha256(exact embed input)` + model/config revision. No local ML packages; vectors stored as BLOBs in SQLite. Dense-only baseline; BM25/rerank/GraphRAG/HyDE deferred until evaluation justifies them.
- Re-ingest replaces one guild+doc's chunks atomically and prunes unused cache keys, so edits leave no orphaned chunks. `/ask` abstains with "I don't know — that is not found in this server's knowledge base." when no chunk clears `IGENTIC_RAG_MIN_SCORE`.
- Tier-aware capacity/quotas via existing entitlements: `rag_queries`, `rag_max_docs`, `rag_max_chunks` limits are separate for Free and Pro; pro guilds `1538888634835673168` / `1544032495895314595` get the Pro values.
- Env knobs: `IGENTIC_EMBED_MODEL`, `IGENTIC_RAG_CHUNK_CHARS`, `IGENTIC_RAG_OVERLAP_CHARS`, `IGENTIC_RAG_TOP_K`, `IGENTIC_RAG_MIN_SCORE`, `IGENTIC_RAG_MAX_DOC_BYTES`, `IGENTIC_RAG_MAX_{DOCS,CHUNKS}_PER_GUILD_{FREE,PRO}`, `IGENTIC_RAG_QUERY_LIMIT_{FREE,PRO}`.
- Tests: `tests/test_phase6.py` uses a fake embedder — stable IDs, occurrence handling, guild isolation, stale-chunk/cache cleanup, cache-key correctness, abstention, tier limits, command registration, and grounded `/ask` flow. Full suite: **111 tests passing**.

PAWS checklist before Orihost: ingest a small doc in staging guild A; ask a grounded and an unanswerable question; repeat from guild B and confirm zero cross-guild leakage; re-upload an edited doc and verify no orphan chunks/cache; check DB size and process RAM; confirm `requirements.txt` gained no heavy packages; only then promote.

---

## 10. Risks & Gotchas

1. **Token leak:** rotate before anything public; never commit `.env`.
2. **DM spam:** public default `once`; `repeat` only opt-in; 36 DMs/task can trigger reports.
3. **Persistent views:** per-task registration can grow; clean up on plan reset/completion.
4. **WAL backups:** copy `.db`, `-wal`, `-shm` or use `.backup`.
5. **Daily reset:** `last_reminded_date` must use IST date; boolean `reminded` is wrong.
6. **Slash sync delay:** global commands can take up to an hour; test per guild.
7. **25-component limit:** paginate, don't silently drop tasks.
8. **Cogs refactor:** high risk; do last, incrementally.
9. **Gemini quotas:** free tier limits; rate limit + graceful errors.
10. **Multi-server config:** missing config must not crash; use safe defaults.
11. **Current server regression:** auto-seed must run before removing old constants.
12. **Discord verification:** prepare legal pages early.

---

## 11. Verification Checklist (per phase)

- `python -m py_compile i_GENTIC.py`
- Import test (bot.run guarded by `__main__`).
- DB schema check (`PRAGMA table_info`).
- Old features smoke test:
  - Temp VC create/join/leave/delete
  - StudyWithUs presence + join DM
  - Ignored VC no kick/no ping
  - Camera pause/resume/kick
  - Leaderboard per-server
  - `!plan` + checklist + DM reminders + tick sync
- New phase-specific tests (see each phase).
- Backup before each phase.

---

## 12. Open Questions / Pending Confirmations

- [x] Token rotated by user? — **confirmed done 2026-11-29** (see §0.2).
- [ ] Billing provider: Discord App Subscriptions vs Razorpay? — **deferred**; provider and `premium`/`premium_until` schema to be decided later (§8.3).
- [ ] Bot verification timeline? — **deferred**; legal page URLs are published and set in the Discord Developer Portal, and the `message_content` justification is recorded in §8.2, but no verification date has been chosen.
- [x] Keep `repeat` for operator's server confirmed? — **confirmed 2026-11-29**; operator server stays auto-seeded as `repeat`, public default remains `once`.
- [ ] Premium feature list finalized? — **deferred**; candidate features are listed in §8.3 but none selected.

Additional intentionally open hosting decision: VPS provider and region, and whether to add `davey` for voice support (§8.1).

Legal pages are live at the §8.2 URLs and configured in the Discord Developer Portal; the `message_content` justification is recorded there too. Documentation, owner contact, and the temporary support/contact links are filled; a permanent Discord support-server invite can be added later. Token rotation and the operator server's `repeat` mode are confirmed. Billing provider/schema, verification timeline, premium features, and the §8.1 hosting choices (VPS provider/region and `davey`) remain deferred until explicitly decided.

---

## 13. How to Resume After Context Loss

1. Read this file.
2. Check which phase is complete by inspecting code/DB.
3. Run `python -m py_compile i_GENTIC.py` and the smoke tests.
4. Continue from the next unchecked phase.
5. Never skip Phase 0 token rotation before public deployment.