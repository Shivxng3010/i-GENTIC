# i-GENTIC — SaaS Roadmap & Execution Plan

**Last updated:** 2027-01-02
**Current status:** Phase 0 ✅ complete. Phase 1 ✅ complete. Phase 2 ✅ complete. Phase 3 ✅ complete. Phase 4 ✅ complete. Phase 5 in progress (legal/hosting/billing decisions open). Phases 6–12, 13–16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30 implemented locally; Phase 22–28 live verification/smoke tests completed on PAWS as noted below. Phase 20 (`community.welcome` + Pillow banner card, `Pillow>=12.3.0`) completed at `b19db9a` with **794 passed, 5 warnings, 62 subtests passed**; Milestone 2 (docs & registry hygiene) at `49d3bad` brings baseline to **795 passed, 5 warnings, 62 subtests passed**. Phase 21 (`community.auto_roles`, `653ec71`), Phase 22 (`community.reaction_roles` Self Roles panels, `1c5a7db`), Phase 23 (self-role buttons + `/iam`, `60971af`), and Phase 24 (Carl-bot-style Self Roles polish, `6d7e5d7`) are in place. Phase 25 (classic emoji reaction roles, `2b28609`) passed live smoke testing on PAWS on 2027-01-01 and brought the offline suite to **982 passed, 463 warnings, 88 subtests passed**. Phase 26 (manual approval / form verification, `eb8f647`) passed live smoke testing on PAWS on 2027-01-01 (**1011 passed, 614 warnings, 88 subtests passed**). Phase 27 (`community.verification` auto-verify modes: button, math, code, keyword) is implemented locally and brings the full suite to **1038 passed, 618 warnings, 109 subtests passed**. Phase 28 (`9232512`) added verification auto-kick timers. Phase 29 (study hour role milestones) and Phase 30 (basis-selectable milestones with immediate grants, timeline boundaries, and background sync) are implemented locally and bring the full suite to **1106 passed, 634 warnings, 110 subtests passed**.
**Target:** Single-server study bot → public multi-server Discord SaaS.

---

## 1. Current State (verified)

### Files
- Entrypoint: `D:\Desktop\i-GENTIC\bot.py` (bot setup, `setup_hook`, `on_ready`); `i_GENTIC.py` is a compatibility shim re-exporting the cogs-based API. All modules pass `python -m py_compile`.
- Database: `D:\Desktop\i-GENTIC\bot_database.db`.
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
- Optionally initialize git in `D:\Desktop\i-GENTIC` for rollback.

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
- Gemini via `google-genai`; default model `gemini-3.5-flash-lite` (2.5-flash returns 404, 3.8-flash returns 503 on the operator's key). English error guidance for 400/401/403/404/429/500/503.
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
  - Map 401/403/404/429 to English guidance.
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
- `tests/test_phase2.py`: 23 offline tests; full suite is 42 passing tests.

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
- Transient Gemini 503/overload gets two short retries (1s, 2s) before the English overloaded message; non-transient errors fail immediately. Usage increments only after a successful generation.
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
- `generate_chat_reply` retries transient Gemini 503/overload errors twice with 1s then 2s backoff before re-raising for the normal English guidance. `ai_usage` is incremented only after a successful response.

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

## 10. Phase 7 — Reliable VC First-Join Notifications (implemented; live verification pending)

**Status 2026-12-11:** code and offline tests in place; not yet verified against live Discord reconnects.

- `cogs/voice.py` derives the first join from the cached non-bot member count of the destination VC (`0 -> 1`, excluding the event member), not from the in-memory `study_vc_members` flag alone. `sync_vc_notification_state()` runs before the ignored-VC/hub early returns, so moving from a normal VC to the hub or an ignored VC clears occupancy correctly.
- Persisted state: `vc_notifications` (one row per notified VC, `channel_id` PK + `guild_id`) in `db.py`. `vc_claim_notification` uses `INSERT OR IGNORE` before sending, so duplicate gateway events or a reconnect cannot double-ping. `vc_clear_notification` runs on the last non-bot leave and on channel delete. Helpers are synchronous on purpose so leave-then-rejoin keeps event ordering.
- Restart reconcile: `on_ready` seeds `study_vc_members` and then calls `VoiceCog.reconcile_notifications()`, which marks every occupied eligible VC in `vc_notifications` and deletes rows for channels that emptied while the bot was offline. A restart never re-pings an already-occupied VC.
- Eligible channels: normal VCs and `presence_voice_ids` VCs. Skipped: temp category channels, `temp_hub_id`, and `ignored_voice_ids` (the ignored path still returns early for kick/session handling).
- Logging: `notify_study_start` distinguishes unset `notification_channel_id`, missing channel, wrong channel type, missing `guild.me`, and missing permissions (names logged). Send failures catch `discord.Forbidden` at ERROR, other `discord.HTTPException` at WARNING with HTTP status/code, and unexpected exceptions via `logger.exception`; successes log an INFO audit line.
- Tests: `tests/test_phase7.py` (12 tests) covers first join + row persistence, second join silence, last-leave cleanup, leave/rejoin, occupied/empty restart reconcile, presence/ignored/hub/temp rules, channel-resolution warnings, Forbidden/HTTPException logging, and guild isolation. Full suite: **125 tests passing**.

---

## 11. Phase 8 — Persistent reminders/timers (implemented; live check pending)

**Status 2026-12-12:** code and offline tests in place; not yet verified live.

- `db.py` adds `task_reminders` (`guild_id`, `channel_id`, `user_id`, `task_text`, `created_at`, `due_at`, `status`) with `idx_task_reminders_due (status, due_at)`. Statuses: `pending`, `sent` (claimed for delivery), `failed`, `cancelled`. Timestamps are IST ISO strings.
- Helpers: `create_task_reminder`, `list_pending_task_reminders` (guild+user scoped, due order), `cancel_task_reminder` (owner/guild scoped, pending only), `fetch_due_task_reminders` (pending and `due_at <= now`, batch limit), `mark_task_reminder_sent` (atomic `pending -> sent` claim), `mark_task_reminder_failed` (`sent -> failed`), and `get_task_reminder` for diagnostics. All re-exported by `i_GENTIC.py`.
- `cogs/reminders.py` (`ReminderCog`): `parse_duration` accepts bare minutes (`45`), `25m`, `2h`, `1h 30m`/`1h30m`, days (`2d`, `1d 4h`, `1d 2h 30m`), and `H:MM` (`1:30`, `0:45`), rejecting empty/zero/negative/invalid input and capping at `MAX_DURATION_MINUTES` (one year). `/remind add|at|list|cancel` are guild-only, ephemeral, and per-user; cancel cannot touch another user's or guild's row.
- `/remind at date time task` supports absolute reminders in IST: date `YYYY-MM-DD` or `DD-MM-YYYY` (e.g. `30-10-2027`), `today`, or `tomorrow`; time `HH:MM` in 24-hour format (e.g. `00:00`). Past/equal times and dates more than one year ahead are rejected. The command hints explicitly show both date formats and the 24-hour time requirement. `/remind list` and `cancel` work for both relative and absolute reminders.
- Delivery: the `process_reminders` loop runs every 15 seconds, backed by testable `process_due_reminders_once()`. It claims each row with `mark_task_reminder_sent` **before** sending, so overlapping ticks or a restart cannot double-fire. It posts in the originating channel, pings the user, and falls back to DM when the channel is missing, deleted, or `Forbidden`; if both fail the row becomes `failed`. `AllowedMentions(users=True, roles=False, everyone=False)` plus escaped task text prevents `@everyone`/`@here` injection.
- Restart recovery: overdue `pending` rows are delivered on the next tick; claimed/sent rows are never reposted. The loop is started from the cog's `on_ready` listener (`is_running()` guard) and cancelled in `cog_unload`.
- Tests: `tests/test_phase8.py` (26 tests) covers parser forms (minutes/hours/days/H:MM), absolute date/time parsing and validation (ISO and DD-MM-YYYY, invalid day/month/year), create/list/order/scoping, owner-scoped cancel, atomic claim, due firing, duplicate suppression, overdue restart recovery, future and cancelled exclusion, channel `Forbidden` + missing-channel DM fallbacks, total-failure `failed`, the `/remind at` command callback, and the `/remind` command tree. Full suite: **151 tests passing**.

---

## 12. Phase 9 — Per-guild SON meme pools (implemented; live check pending)

**Status 2026-12-12:** code and offline tests in place; not yet verified live.

- Storage: `assets/son_memes/<guild_id>/normal/` and `assets/son_memes/<guild_id>/error/`. Each guild owns independent pools; DMs (`guild_id is None`) and missing/empty folders are skipped without failing the message. Uploaded assets are gitignored.
- `son_meme_pools.py` (self-contained, injectable RNG):
  - `guild_pool_dir(guild_id, pool, root_dir="assets/son_memes")` — allowlisted pools only (`normal`, `error`); relative roots resolve against the project root, not CWD.
  - `init_guild_son_pools(guild_id, root_dir=...)` — creates both folders idempotently.
  - `pick_normal_son_meme(guild_id, root_dir=..., odds=30, rng=None)` — `rng.randrange(30) == 0`, then a random valid image as `discord.File`; miss → `None`.
  - `pick_error_son_meme(guild_id, root_dir=..., rng=None)` — no roll; always one valid `error` image when available.
  - `count_pool_images(...)` — diagnostics for `/son_pool status` and tests.
  - `list_pool_files(...)`, `resolve_pool_file(...)`, `remove_pool_file(...)`, `clear_pool_files(...)` — safe pool management; preview/delete resolve one file and reject path separators, traversal, symlinks outside the pool, and missing files.
  - Validity: `.png/.jpg/.jpeg/.webp/.gif`, `size > 0`, regular files. Pickers never raise (missing folder, deleted-in-race file, `OSError` → `None` + warning).
- `cogs/son_memes.py`: `/son_pool` group (`guild_only`, `default_permissions=manage_guild` plus runtime `manage_guild` check):
  - `init` creates both pools for the current guild.
  - `add pool:<normal|error> image:<attachment>` validates extension and `MAX_SON_MEME_BYTES` (8 MiB), reads the attachment, writes via `asyncio.to_thread`, and picks a unique filename on collisions.
  - `status` shows both counts and the 1-in-30 normal-reply odds.
  - `list pool:<normal|error>` shows stored filenames (20 per page, long names truncated).
  - `show pool:<normal|error> name:<file>` previews one stored file as an ephemeral attachment; missing/invalid names are reported without crashing.
  - `remove pool:<normal|error> name:<file>` deletes one file by exact name; missing/invalid names are reported without crashing.
  - `clear pool:<normal|error> confirm:<true>` deletes every file in the chosen pool; without `confirm:true` it cancels and changes nothing.
  - `test` sends the real generic AI error text (`AI_ERROR_FALLBACK_TEXT`, shared with the AI chat handler) as a normal channel message with a random `error`-pool meme, for live testing without calling Gemini or spending quota. Empty pool still sends the error text.
- AI chat integration (`cogs/ai_chat.py`): `send_reply(text, *, error=False, file=_UNSET)` picks from the matching pool. Normal answers roll once per response and attach only to the first 1900-char chunk; `/reset` uses the normal pool. Error/guidance messages (missing key, busy, skipped images, quota, API error, generic failure) always use the error pool. On `discord.HTTPException` the file is closed and the text is retried without an attachment, so replies never fail because of the feature.
- Tests: `tests/test_phase9.py` (34 tests) covers guild isolation, pool path validation/traversal, invalid/empty file filtering, deterministic 1-in-30 hit/miss, error-pool always-attach without `randrange`, missing/empty/DM fallbacks, `/son_pool init/add/status/test/list/show/remove/clear`, non-admin/DM rejection, and the command tree. Full suite: **185 tests passing**.

### 12.1 English-only bot copy
- Every user-facing bot message is English: AI replies, Gemini errors, quota/busy/image notices, `/kb`, `/setup`, `/remind`, `/plan`, `/mystats`, `/leaderboard`, voice session DMs, and `/son_pool`.
- `CHAT_SYSTEM_PROMPT` and `DEFAULT_LANGUAGE_DIRECTIVE` require English regardless of the user's language; Hinglish/Hindi mirroring was removed.
- `tests/test_language.py` verifies the policy for English, Hinglish, Hindi, and other-script inputs. Full suite: **185 tests passing**.

### 12.2 Phase 10 — Normal-chat KB replies (implemented locally; not deployed)
- `cogs/knowledge.py`: a mention/reply listener answers guild KB questions anywhere outside the configured AI chat channels. A mention without a KB match replies with `ABSTAIN_TEXT` instead of guessing.
- `cogs/ai_chat.py`: configured AI chat channels get the guild KB context injected, so normal chat answers stay grounded in the same per-guild documents.
- Replies stay guild-scoped: retrieval never crosses server boundaries.
- Tests: `tests/test_phase10.py` (17 tests) covers mention/reply handling, abstention, channel exclusion, and guild isolation.

### 12.3 Phase 11 — Per-guild VC friend pings (implemented locally; not deployed)
**Status 2026-12-14:** code and offline tests in place; replaces the old `@everyone` join ping and is not yet live.

- `db.py`: `vc_friends (guild_id, user_id, friend_id, created_at)` with PK `(guild_id, user_id, friend_id)` and index `(guild_id, friend_id)`; `vc_friend_messages (guild_id, user_id, template, updated_at)` with PK `(guild_id, user_id)`. Async helpers: `add_vc_friend`, `remove_vc_friend`, `list_vc_friends`, `get_watchers_for_friend`, `set_vc_friend_message`, `get_vc_friend_message`; all scoped by `guild_id` and `user_id`.
- `cogs/voice.py`: `render_vc_friend_message()` substitutes `{user}`/`{user_that_added_friend}`, `{friend}`/`{your_friend}`, and `{channel}`/`{link_of_voice_channel}` with plain `str.replace`, so stray braces never raise; it prepends the watcher mention when the template omits it.
- Commands: `/friend_add`, `/remove_friend`, `/friend_list`, `/friend_ping_message` (guild-only, ephemeral, per-user). Self and bots are rejected; duplicate adds are idempotent; `default`/`reset` restores the default (`{user} {friend} is in {channel}, you can also join the VC!`); custom templates are capped at `VC_FRIEND_MESSAGE_MAX_CHARS` (400) and get `{user}` prepended when missing.
- `notify_study_start()` claims the persisted occupancy row first, then looks up only `(guild_id, friend_id)` watchers. It skips the joining member and watchers already in the same VC, sends one message per watcher, and never falls back to another guild.
- Mentions are restricted per message with `discord.AllowedMentions(users=[watcher], everyone=False, roles=False)`: only the watcher is pinged, and `@everyone`/`@here`, roles, or a custom `{friend}` mention cannot notify anyone else.
- With no watchers the join is silent; the occupancy claim remains until the last human leaves, matching the existing leave/rejoin clearing path.
- Tests: `tests/test_phase11.py` (27 tests) covers DB idempotency and guild/user scoping, template defaults/reset/aliases/stray braces, command validation and DM refusal, multi-watcher pings, same-VC and no-watcher silence, claim-once behavior, watcher-only mention filtering, and custom `@everyone` blocking. Full suite: **230 tests passing**.

### 12.4 Phase 12 — Per-member onboarding threads, backfill & bulk cleanup (implemented locally; ready for PAWS)
**Status 2026-12-15:** code and offline tests in place; full suite passing.

- Two parent text channels are configured per guild with `/setup onboarding chat-channel` and `/setup onboarding announce-channel`; `/setup onboarding enable|disable|status|backfill|remove-members|remove-all` controls the feature. Both parents and the bot's `View Channel`, `Manage Threads`, `Create Private Threads`, `Send Messages in Threads`, and `Read Message History` permissions are validated before enabling or backfilling. Private threads work on unboosted (Level 0) servers; no Boost Level 2 gate is enforced.
- On join, `onboarding_threads.ensure_onboarding_threads()` (guarded by `_CREATING` to prevent duplicate pairs on rapid events, with optional `send_welcome`) creates two private threads under those parents: `<name> • Chat` (member can send; 3-day auto-archive) and `<name> • Announcements` (member is read-only and thread is `locked`; 7-day auto-archive). The bot gets an explicit allow and `@everyone` gets an explicit send deny. Bots are skipped on join.
- Staff do not get explicit thread adds. Staff with **Manage Threads** can see private threads and admins/owner can always see them, matching Discord's private-thread visibility model (staff with Manage Threads can override the lock).
- Rejoins reuse the persisted thread IDs, unarchive them, and re-add the member. Leaves archive both threads without deleting history or DB rows. Notification paths do not call `ensure_onboarding_threads()` — thread creation happens only on join/rejoin and backfill.
- `send_member_thread_message(bot, guild_id, user_id, content, *, thread="announce", view=None)` handles thread delivery and ensures a member mention with `AllowedMentions(users=[member], everyone=False, roles=False)`:
  - **Friend VC pings (`cogs/voice.py`):** route with `thread="chat"` into the watcher's existing join-time `• Chat` thread. If the thread is missing, the ping is skipped with a debug log (no recreation, no public-channel or DM fallback).
  - **Other automatic events (`cogs/voice.py`, `cogs/reminders.py`, `cogs/planner.py`):** use the default `thread="announce"` path and keep their existing channel/DM fallback when unavailable.
- **Thread-scoped AI chat (`cogs/ai_chat.py`):** `is_ai_chat_allowed()` allows Gemini replies inside a member's own `• Chat` thread (verified via `is_member_chat_thread()`), keeping history keyed per `(channel_id, user_id)` and ignoring staff/other users in that thread as well as `• Announcements`.
- **Cap-aware backfill (`onboarding_backfill.py`):** `/setup onboarding backfill` supports `watchers` (default), `all` (`confirm:true`), and `member` (`member:@user`), respecting Discord's 1,000 active-thread cap with a 50-thread headroom buffer (`1000 - active_threads - 50`), ordering watchers first then newest joins, saving rows incrementally without welcome spam, and sending DM progress/summary. `/setup onboarding status` also displays current active threads against the cap.
- **Bulk removal (`onboarding_threads.py`, `cogs/setup.py`):**
  - `/setup onboarding remove-members` (`member1`–`member10`, `confirm:true`) deletes both registered threads for selected members and removes their DB rows (cleaning DB rows if already missing on Discord, and retaining DB records on deletion errors for retry).
  - `/setup onboarding remove-all` (`confirm:true`) runs a background purge of all registered onboarding threads in the guild (leaving unregistered/stray threads untouched), temporarily pausing `onboarding_enabled` during the purge and restoring its previous state on completion with DM progress/summary.
- `cogs/onboarding.py` handles `on_member_join`, `on_member_remove`, and blocks member slash commands inside `• Announcements` via a tree `interaction_check`; persistent task-view buttons still work because they are component interactions.
- Tests: `tests/test_phase12.py` (58 tests) covers DB helpers, setup/enable/backfill/remove commands (including Level 0 servers, cap-pending handling, missing-thread cleanup, failure retention, and purge state restoration), duplicate-safe thread creation, read-only overwrites/lock, rejoin/leave lifecycle, chat vs. announce delivery, watcher listing, and backfill ordering/idempotency. `tests/test_phase7.py` and `tests/test_phase11.py` cover chat-thread friend-ping routing, archived unarchiving, missing-thread skip, and error logging. Full suite: **289 tests passing**.

---

## 13. Phase 13 — Module Platform (implemented locally)

**Status 2026-12-16** (commit `8ff18a1`): code and offline tests in place; full suite passing.

- `module_registry.py`: canonical module registry with `ModuleSpec` dataclass (`id`, `name`, `description`, `category`, `implemented`, `commands`, `admin_commands`, `pro_only`, `dependencies`, `emoji`, `tagline`, `command_descriptions`). Presets: `STUDY_PRESET`, `COMMUNITY_PRESET`, `HYBRID_PRESET`, `LEGACY_SEED_MODULES`. `PRESET_VERSION = 1`.
- `modules_runtime.py`: per-guild enablement cache, `enabled_modules()`, `is_module_enabled()`, `apply_mode()`, `set_module_enabled()`, `seed_guild()`, `require_module()` check.
- `cogs/modules.py`: `/modules list|enable|disable`, `/help` with role-aware rendering (member vs admin), 3600-char embed budget, pagination via followups, quick-start embed on first join.
- `cogs/setup.py`: `/setup mode` (Study/Community/Hybrid/Custom) with preset application and `guild_module_state` + `guild_modules` persistence.
- `db.py`: `guild_module_state` (mode, preset_version, updated_at, updated_by) and `guild_modules` (guild_id, module_id, enabled, updated_at, updated_by) tables; idempotent migrations.
- Implemented modules at this milestone: `core`, `shared.reminders`, `shared.onboarding`, `study.voice`, `study.stats`, `study.planner`, `ai.chat`, `ai.knowledge`, `ai.memes`.
- Preset modules still `implemented=False` (planned, 3): `community.auto_roles`, `community.mod_logs`, `community.embeds`.
- Non-preset planned modules (14): `community.reaction_roles`, `community.custom_commands`, `community.giveaways`, `community.polls`, `community.starboard`, `community.birthdays`, `community.economy`, `community.achievements`, `community.invite_tracker`, `community.social_alerts`, `community.stats_channels`, `community.automations`, `community.temp_voice`, `community.verification`.
- Tests: `tests/test_phase13.py` (71 tests) covers offline registry, presets, DB, command tree, help.

---

## 14. Phase 14 — Entitlements & Monthly Caps (implemented locally)

**Status 2026-12-16** (commit `a8f519d`): code and offline tests in place; full suite passing.

- `db.py`: `guild_entitlements` table (`guild_id`, `plan`, `ai_monthly_requests_cap`, `ai_monthly_tokens_cap`, `updated_at`, `caps_version`). Tier-aware caps: Free and Pro have separate `AI_MONTHLY_REQUESTS_CAP_{FREE,PRO}` and `AI_MONTHLY_TOKENS_CAP_{FREE,PRO}` from env. `caps_version` migration backfills existing rows once.
- `usage_caps.py`: `check_quota(guild_id, feature, requests, tokens)`, `record_usage()`, `usage_summary()`. Rolling monthly windows keyed by `YYYY-MM` (UTC). `feature` values: `ai`, `kb_query`, `kb_ingest`.
- `cogs/owner.py`: `/provision tier:free|pro [guild]` (owner-only), `/usage [period:7d|30d|90d|all]`, `/guilds [plan:free|pro]`. Ephemeral, owner-gated.
- `cogs/ai_chat.py`, `cogs/knowledge.py`: per-request quota check before generation/ingest; limit reply includes reset time; usage recorded only on success.
- Tests: `tests/test_phase14.py` (65 tests) covers entitlements, caps, quotas, owner commands.

---

## 15. Phase 15 — Role-Aware Help & CTA Hooks (implemented locally)

**Status 2026-12-16** (commits `aea3828`, `efe2a41`, `d5e365a`): code and offline tests in place; full suite passing.

- `cogs/modules.py`: `_build_help_embeds()` packs whole category blocks into 3600-char embeds (Discord 6000-char total cap). Member view hides admin-only commands and admin-only module sections. Admin view shows padlock emoji (`🔒`) outside code spans, full command list, and footer `🔒 = admin-only. Change modules with /modules enable|disable.`
- Brand/guild name in embed title (`❓ i-GENTIC — <guild>`), mode label from `MODE_LABELS`, continuation title `(cont.)`.
- Quick-start embed on first join (system channel or first sendable text channel) with mode, `/setup mode`, `/setup show`, `/help` steps, and support URL.
- `/help` upgrades: rich Markdown descriptions, category taglines, pagination (`efe2a41`); multi-page followup split under 3600-char budget (`d5e365a`).
- `cogs/setup.py`: `/setup mode` reapplies preset, updates `guild_module_state`, clears cache, replies with enabled/disabled summary.
- Tests: `tests/test_phase15.py` (42 tests) covers metadata ASCII, admin/member help budgets, all-enabled help ≤ 3 embeds, command tree depth ≤ 3, preset membership.

---

## 16. Phase 16 — Community Levels (implemented locally)

**Status 2026-12-16** (commit `608fece`): code and offline tests in place; full suite passing.

- Registry: `community.levels` implemented, included in Community/Hybrid presets, excluded from Study/legacy seeds. `PRESET_VERSION = 1`.
- `cogs/levels.py`: XP from non-bot, non-webhook messages in allowed channels (cooldown + ignored channels). `level_from_xp(xp) = int(xp ** 0.55)`; rank cards embed. `/levels rank|leaderboard` (member), `/levels announce channel|toggle`, `/levels rewards add|remove|list`, `/levels ignored add|remove`, `/levels xp set|add|reset` (admin). Role rewards with bot permission/position checks.
- `leveling.py`: `level_from_xp()`, `xp_for_level()`.
- `db.py`: `guild_level_users`, `guild_level_settings`, `guild_level_rewards` tables; atomic upserts.
- Cog binding fix: `596cf04` (Fix app_commands Cog binding for levels, ai_chat, and study groups).
- Tests: `tests/test_phase16.py` (50 tests) covers XP math, leaderboard, rewards, announce, ignored channels, command tree, help embed budget.

---

## 17. Phase 17 — Community Moderation (implemented locally)

**Status 2026-12-16** (commits `e0494d4`, `a055f1f`, `91e47d6`): code and offline tests in place; full suite passing.

- Registry: `community.moderation` implemented, included in Community/Hybrid presets, excluded from Study/legacy seeds. `PRESET_VERSION = 1`.
- Storage: idempotent `guild_mod_settings` and `guild_mod_warnings` tables plus a guild/user warning index. Warning add/count and clear operations use `BEGIN IMMEDIATE`; no SQLite `RETURNING` dependency.
- Commands: `/mod warn`, `warnings`, `clearwarns`, `timeout`, `untimeout`, `purge`, `logchannel`, and `automod`, all depth 2 on a class-level cog group with verified command binding. Runtime permission and actor/bot role-hierarchy checks apply per leaf; only the guild owner bypasses actor-versus-target hierarchy.
- Purge: optional member filter, 1–100 inspected messages, bot Manage Messages + Read Message History checks, and ephemeral deferral before bulk deletion.
- Mod logs: bot-generated embeds only (no native Discord Audit Log ingestion). Log-channel configuration rejects non-text channels and missing Send Messages/Embed Links permissions; log failures do not roll back moderation actions.
- Automod: Free deletes Discord invites. Pro/White-Label adds external-link and six-messages-in-ten-seconds spam guards plus a configurable 1–20 warning threshold (`0` disables) with a 10-minute automatic timeout. Manual and system warnings count together; `/mod clearwarns` resets the count. Free Pro-rule configuration returns the upgrade CTA without partial writes, and entitlement is rechecked at runtime.
- Target-user DMs across all moderation actions (`a055f1f`).
- `/mod honeypot` anti-spam trap channel and migration (`91e47d6`).
- Note: `community.mod_logs` is a separate planned module (still `implemented=False`); the moderation log channel is part of `community.moderation`, not `community.mod_logs`.
- Tests: `tests/test_phase17.py` (44 tests) covers registry/binding, DB scoping/transactions, hierarchy and Administrator-timeout failures, moderation flows, filtered purge, mod-log embeds/failures, Free/Pro automod, threshold behavior, bypasses, pruning, `/setup show`, and `/help`.

---

## 18. Phase 18 — Community Tickets (implemented locally)

**Status 2026-12-29/30** (commits `4b7c9fd`, `7f5fcec`, `03f4809`, `112a4cd`, `2605c16`): code and offline tests in place; full suite passing.

- Registry: `community.tickets` implemented, included in Community/Hybrid presets, excluded from Study/legacy seeds. `PRESET_VERSION = 1`.
- `cogs/tickets.py`: `/ticket add|remove|rename|transcript`, `/ticket category add|list|remove|style`, `/ticket blacklist add|remove|list`, `/ticket customize` (Pro: `embed_color`, `welcome_message`, `footer_text`, `enable_ratings`), `/ticket autoclose` (hours + `warn_hours`), `/ticket triage` (Pro AI), `/ticket stats` (Pro), `/ticket close|claim|add|remove|rename|transcript` in-channel.
- `db.py`: `ticket_settings`, `ticket_panels`, `ticket_panel_categories`, `tickets`, `ticket_snippets`, `ticket_blacklist`, `ticket_transcripts` tables; activity tracking, auto-close, ratings, transcripts.
- Pro features (tier-checked at runtime): custom embed color, welcome message, footer, ratings, AI triage, auto-close warnings. Free tier gets upgrade CTA without partial writes.
- Panel buttons with persistent views (`TicketPanelView`), category buttons create private channels with role overwrites.
- Step 1 core foundation (`4b7c9fd`), Step 2 staff controls and guards (`7f5fcec`), Step 3 multi-categories and pre-ticket modal (`03f4809`), Step 4 HTML transcripts and close logs (`112a4cd`), Step 5 Pro features and AI triage (`2605c16`).
- Tests: `tests/test_phase18_tickets.py` (111 tests) covers registry, DB, panels, categories, tickets, snippets, blacklist, transcripts, Pro features, auto-close, ratings, triage, command tree, help budget ≤ 3 embeds.

---

## 19. Phase 19 — Community Applications (implemented locally)

**Status 2026-12-30/31** (commits `83be826`, `9cc50bc`, `ca6f98e`): code and offline tests in place; full suite passing.

- Registry: `community.applications` implemented, `pro_only=False`, `dependencies=()`. **Opt-in only**: absent from `STUDY_PRESET`, `COMMUNITY_PRESET`, `HYBRID_PRESET`, and `LEGACY_SEED_MODULES`. Existing guilds enable with `/modules enable community.applications` (moves to Custom mode).
- `cogs/applications.py`: `/application form create|config|list|toggle|delete`, `/application question add|list|remove|move`, `/application panel`, `/application status|withdraw`, `/application queue`, `/application review` (Pro AI summary), `/application export`, `/application stats`. 16 commands, all admin except `status` and `withdraw`.
- `db.py`: `application_forms`, `application_questions`, `application_submissions`, `application_answers` tables; `_UNSET_APPLICATION` sentinel for partial updates.
- Optional Interview Tickets workflow: `/application review action:interview` creates a ticket via `community.tickets` **at runtime** (checked via `modules_runtime.is_module_enabled(guild_id, "community.tickets")`); module spec keeps `dependencies=()` so standalone forms work without Tickets.
- Persistent Apply buttons (`ApplyView`) with ephemeral modal submission; reviewer role, accept/remove roles, cooldown, min account age.
- Step 1 schema, builder, and panels (`83be826`), Step 3 review engine, interview tickets, queue/review commands (`9cc50bc`), Step 4 Pro HTML exports, stats, AI summaries, interview embed fix (`ca6f98e`).
- Tests: `tests/test_phase19_applications.py` (76 tests) covers registry, DB, forms, questions, panels, submissions, review, export, stats, Interview Tickets integration, command tree, help budget (all-enabled ≤ 3 embeds).

---

## 20. Phase 20 — Community Welcome + Pillow Banner Card (implemented locally)

**Status 2026-12-31** (commit `b19db9a`): code and offline tests in place; full suite passing.

- Registry: `community.welcome` implemented, included in `STUDY_PRESET`, `COMMUNITY_PRESET`, `HYBRID_PRESET`, and `LEGACY_SEED_MODULES`. `PRESET_VERSION = 1`.
- `cogs/welcome.py`: `/welcome channel|message|embed|toggle|test|show|reset` (all admin, module-gated). Text/embed templates with placeholders `{user}`, `{name}`, `{server}`, `{member_count}` (single-pass `re.sub` anti-chaining). `embed_enabled=True` falls back to built-in default message/title. Limits: content ≤ 2000, title ≤ 256, description ≤ 4096, message ≤ 1000, embed description ≤ 2000. `embed_color` validates `#RRGGBB` / `RRGGBB` (0x000000–0xFFFFFF). `_UNSET` sentinel preserves omitted fields; explicit `""` clears to default.
- `db.py`: `guild_welcome_settings` (`guild_id`, `event CHECK('welcome','leave')`, `channel_id`, `enabled DEFAULT 1`, `message_template`, `embed_enabled DEFAULT 0`, `embed_title`, `embed_description`, `embed_color`, `updated_at`, PK(`guild_id`,`event`)). Atomic `BEGIN IMMEDIATE` upserts; read `try/finally`, write `try/except/finally`.
- Listeners: `on_member_join`/`on_member_remove` wrapped in `asyncio.to_thread` for DB; bots/guildless ignored; channel fallback via `bot.get_channel` with guild-ID verification; permission checks (`view_channel`, `send_messages`, `embed_links` when embed enabled); `AllowedMentions(users=[member])` for join, `AllowedMentions.none()` for leave/test; errors logged, not raised.
- Onboarding suppression: `is_public_welcome_suppressed(guild_id)` checks `shared.onboarding` module enabled AND `guild_config.onboarding_enabled` truthy; suppresses automatic public join welcome only (never leave); surfaces note in `/welcome show` and `/welcome test` ephemeral responses.
- **Pillow banner card** (`Pillow>=12.3.0` in `requirements.txt`): `render_welcome_card_png()` → 1024×400 RGBA PNG, 2× scale → LANCZOS downsample. Dark low-poly triangulated background, circular avatar (256px fetch, fallback monogram), heading `WELCOME` + accent bar (from `embed_color`), bold auto-fit display name (ellipsis), server icon (64px fetch, fallback monogram) + `Member #{count}`. `_fetch_asset_bytes()` with 5s timeout + graceful fallback. `build_welcome_card_file()` returns `discord.File("welcome-card.png")`. Attached on join/test when `embed_enabled=True` (sets `embed.set_image(url="attachment://welcome-card.png")`) or alongside plain content when `embed_enabled=False`. Never on leave. Missing `attach_files` permission or missing Pillow → clean fallback to text/embed only.
- **Live Discord preview verified:** `/welcome test event:welcome` renders and attaches the Pillow banner card correctly; real `on_member_join`/`on_member_remove` alt test optional if not yet run.
- Tests: `tests/test_phase20_welcome.py` (48 tests, 9 card-rendering tests) covers registry/tree, DB isolation/rollback/close, commands, rendering anti-chaining, title no-backslash/no-mention, default embed fallback, `_UNSET` vs `""`, onboarding suppression note, guild-mismatch channel guard, listener safety, card PNG bytes/dimensions, avatar/icon failure fallback, long/Unicode names, missing `attach_files`, Pillow-absent guard, test defer + suppression notice.
- Full suite: **794 passed, 5 warnings, 62 subtests passed** (after Phase 20); Milestone 2 (`49d3bad`) brings baseline to **795 passed, 5 warnings, 62 subtests passed**.

---

## 20.0 Phase 22 — Self Roles Panels (implemented locally)

**Status 2027-01-01**: code and offline tests in place (commit `1c5a7db`).

- Registry: `community.reaction_roles` implemented with `/selfrole` admin commands; panels, menus, and options persisted in `guild_selfrole_panels`, `guild_selfrole_menus`, and `guild_selfrole_options`. Presets and `PRESET_VERSION` unchanged.
- **Live verification (2027-01-01, `1c5a7db`):** Live-verified dropdown self-role panel on PAWS.

---

## 20.1 Phase 23 — Self-Role Buttons + `/iam` (implemented locally)

**Status 2027-01-01**: code and offline tests in place; full suite passing (914 passed, 5 warnings, 88 subtests passed).

- **Live verification (2027-01-01, `60971af`):** Live smoke-tested on PAWS (button toggle remove/add, `/iam` autocomplete toggle remove, `/iam` invalid-input ephemeral error). Note: single-mode sibling removal and module-disable blocking were not explicitly smoke-tested in Discord yet.

- Registry: `community.reaction_roles` description/tagline updated; `/iam` added as the only member-facing command (`member_commands == ("/iam",)`); the 13 admin `/selfrole` leaves are unchanged. No new registry slot; presets unchanged. Self Roles help descriptions compacted so all-enabled `/help` stays within 3 embeds.
- `db.py`: `guild_selfrole_menus.display TEXT NOT NULL DEFAULT 'dropdown'` appended as the last column; idempotent `PRAGMA table_info` + `ALTER TABLE` migration for legacy DBs; `SelfroleMenu.display`, `_validate_selfrole_display`, create/update CRUD updated; `list_guild_selfrole_options(guild_id)` returns configured options in menu/option order for `/iam` autocomplete.
- `cogs/self_roles.py`: `/selfrole menu add|edit` accept `display: dropdown|buttons` (validated). Buttons render via `discord.ui.Button` in `ActionRow` (≤5 per row) with custom IDs `sr_btn:{panel_id}:{menu_id}:{option_id}`, chunked at 25 buttons per message (5 rows) for both Components V2 and classic views; mixed dropdown/button menus preserve order; labels truncate to 80 chars. Shared `_compute_role_diff`, `_apply_and_reply_role_diff`, and `_resolve_selfrole_runtime`; `on_interaction` routes `sr_sel:` and `sr_btn:`. Toggle mode toggles only the clicked option; single mode adds the selected role and removes assignable siblings. Managed roles, roles above the bot's top role, deleted roles, and failed API batches are skipped/reported; batch failures fall back per role.
- `/iam`: member-facing slash command with autocomplete over existing guild self-role options (label/role-name filter, deduped by role, capped at 25, choice name `Label (@Role)`, value = `option_id`); rejects arbitrary role IDs, non-option values, and cross-guild options; reuses the same role-diff and batch-fallback logic; autocomplete and the command check are gated by `community.reaction_roles`.
- Tests: `tests/test_phase23_self_role_buttons_iam.py` (43 tests, 26 subtests) covers registry/tree, `/iam` binding/checks/help, DB `display` default/update/validation/migration + `list_guild_selfrole_options` ordering/isolation, V2/classic button builders/chunking/mixed menus/truncation, button toggle/single/routing/rejections/skips/batch fallback/errors, `/iam` flows/autocomplete, and `menu add|edit` display validation. Updated `tests/test_phase22_self_roles.py` for `/iam` and the `display` column.

---

## 20.2 Phase 24 — Carl-bot-Style Self Roles Polish (implemented locally)

**Status 2027-01-01**: code and offline tests in place; full suite passing (941 passed, 88 subtests passed).

- **Live verification (2027-01-01, `6d7e5d7`):** Live smoke-tested on PAWS (default overview heading with `show_counts` off, live `show_counts: True` in-place edit matching role member count 12, button-click debounced auto-refresh). Note: `/iam` count flip was not separately re-confirmed visually.
- `db.py`: `guild_selfrole_menus.show_counts INTEGER NOT NULL DEFAULT 0` appended as the last column; idempotent `PRAGMA table_info` + `ALTER TABLE` migration alongside `display`; `SelfroleMenu.show_counts`, validation, create/update CRUD, and guild-isolated partial updates added.
- Commands: `/selfrole menu add` accepts `show_counts: bool = False`; `/selfrole menu edit` accepts `show_counts: bool = None` (unset preserves current); `/selfrole menu edit` description now mentions counts. Registry description/tagline and help copy updated, staying within the 3-embed `/help` budget.
- Rendering: per-menu overview sections with `### <menu>` headings, option emojis, role mentions, and optional role member counts; counts are opt-in per menu and default off. When counts are enabled, button labels are count-only when paired with the menu's emoji/role list (`show_overview` rendered), otherwise `label (count)`; select option labels use `label (count)`. Role member counts are best-effort and tolerate missing/uncached/broken `role.members` by falling back to cached guild members.
- Components V2: message packing enforces both the 5-action-row cap and the 40-component per-message budget recursively across title, description, per-menu sections, separator, action rows, footer, and continuation headers; all controls are preserved across messages.
- Dynamic copy: dropdown-only, button-only, mixed, toggle, and single-select panels get accurate default description and footer text. Non-empty custom descriptions/footers remain untouched in DB; defaults are applied only at render time for new/empty values.
- Refresh: button, dropdown select, and `/iam` role changes schedule a per-panel debounced/coalesced refresh that edits existing persisted panel message IDs (multi-message panels supported, `discord.NotFound` skipped without aborting other messages, classic and V2 payloads supported). A periodic loop refreshes only posted panels with at least one count-enabled menu; `on_ready` starts it and `cog_unload()` cancels the loop and all pending debounce tasks cleanly.
- Tests: `tests/test_phase24_self_role_polish.py` (27 tests) covers registry/commands, DB migration/validation, dynamic copy/custom preservation, per-menu sections, opt-in counts and button label pairing, count fallbacks, V2 component budget, multi-message/NotFound refresh, debounce/coalescing, refresh triggers for buttons/selects/`/iam`, periodic count-enabled filtering, and `cog_unload()` cancellation. Updated `tests/test_phase22_self_roles.py` and `tests/test_phase23_self_role_buttons_iam.py` for the `show_counts` column.

---

## 20.3 Phase 25 — Classic Emoji Reaction Roles (live smoke-tested on PAWS 2027-01-01)

**Status 2027-01-01**: code and offline tests in place; full suite passing at implementation (982 passed, 463 warnings, 88 subtests passed). Live smoke-tested on PAWS on 2027-01-01 from `2b28609`.

- Live smoke (PAWS, 2027-01-01, `2b28609`): `/reactionrole add` rejected invalid input and accepted a valid raw message ID binding `❤️` -> `@Active Members`; `/reactionrole list` showed the jump link, binding, and `1 binding(s)` footer; legacy `!entitlement us` (`16-12-2026`) message received the seed reaction `❤️` and live-toggled the role in both directions via `on_raw_reaction_add` and `on_raw_reaction_remove`, including the `payload.member is None` fallback; `/reactionrole remove` removed the binding with `\ufe0f` normalization; empty `/reactionrole list` returned `No reaction roles are configured.`.
- Live smoke quirk: monochrome `♥` appears in command/list text while the reaction bar shows red `❤️` (cosmetic only); visual removal of the bot seed reaction on `!entitlement us` was not separately screenshot-confirmed.

- Registry: reuses `community.reaction_roles`; description/tagline/help updated to mention classic emoji reaction roles; `/reactionrole add`, `/reactionrole remove`, and `/reactionrole list` added as admin-only commands while `/iam` remains the only member command. Module ID, presets, and `PRESET_VERSION = 1` unchanged. Self Roles help copy compacted so all-enabled `/help` remains within 3 embeds / 3,600-character budget.
- `bot.py` / `i_GENTIC.py`: `intents.reactions = True`; `"cogs.reaction_roles"` added to `EXTENSIONS` and the offline extension load tuple with `reaction_roles` re-export.
- `db.py`: one new `# --- REACTION ROLES ---` section with `guild_reaction_roles` (`reaction_role_id` PK, `guild_id`, `channel_id`, `message_id`, `emoji_key`, `emoji`, `role_id`, `created_at`, `updated_at`, `UNIQUE (guild_id, message_id, emoji_key)`), index `idx_reaction_roles_message`, `ReactionRoleBinding`, and `create_reaction_role` / `get_reaction_role` / `delete_reaction_role` / `list_reaction_roles_for_guild`; duplicate bindings raise `ValueError`; listing is guild-isolated and ordered by `message_id, created_at, reaction_role_id`.
- `cogs/reaction_roles.py`: stdlib-only emoji normalization: custom emojis keyed by `custom:<id>` (static/animated/renamed share the ID; seed text rendered from name/id), Unicode trimmed, NFC-normalized, and `\ufe0f`-stripped; plain words/numbers rejected; raw message IDs and Discord message links parsed. `/reactionrole add` accepts raw IDs (channel option or current channel) or links, saves the binding before best-effort `message.add_reaction`, keeps the binding with a clear warning if the seed fails (`Forbidden`/`NotFound`/`HTTPException`), enforces non-admin invoker hierarchy (`role >= invoker.top_role` rejected; Administrator bypasses) and bot role guards (`@everyone`, managed roles, lost Manage Roles, role at/above bot top role, missing `guild.me`). `/reactionrole remove` deletes the binding and best-effort removes the seed reaction only when `guild.me` exists; `/reactionrole list` returns a grouped, filterable embed with bounded description truncation.
- Listeners: `on_raw_reaction_add` / `on_raw_reaction_remove` toggle-only V1 (unique/single-select deferred); ignores DMs, bots, self reactions, unknown guilds, and invalid emoji; checks `community.reaction_roles` enablement for the guild before hydrating that guild's in-memory binding cache so disabled guilds trigger zero reaction-role DB loads; cache hydrated lazily per guild and invalidated on CRUD/unload; `payload.member is None` resolved via `get_member` + `fetch_member` with `NotFound`/`Forbidden`/`HTTPException` safety; channel/message/guild binding checks and role safety re-checked before `add_roles` / `remove_roles` with `reason="Reaction role"`; failures logged, not raised. Decoupled from `cogs/self_roles.py` (no cross-call panel refresh; Phase 24's 60s periodic loop handles shared `show_counts` panels).
- Tests: `tests/test_phase25_reaction_roles.py` (41 tests) covers emoji normalization/rejection, custom ID key sharing, message reference parsing, registry/presets/tree/checks/help/intents, DB schema/CRUD/duplicates/isolation/migration, add/remove/list commands and guards/seed failures/cleanup failures, raw listeners/member fetch resolution/ignored payloads/role guards/disabled-module zero hydration/cache invalidation/guild isolation/decoupling. Updated `tests/test_phase22_self_roles.py` for the expanded command set and admin-only `/reactionrole` help.
- Full suite: **982 passed, 463 warnings, 88 subtests passed**.

---

## 20.4 Phase 26 — Manual Approval / Form Verification (implemented locally)

**Status 2027-01-01**: code and offline tests in place; full suite passing (1011 passed, 614 warnings, 88 subtests passed). Live smoke-tested on PAWS on 2027-01-01 from `eb8f647`.

- Live smoke (PAWS, 2027-01-01, `eb8f647`): `/application form create` built the `verify-test` verification form (ID `2`) and warned about the missing `remove_role` while printing the channel setup hint; autocomplete preserved the legacy `mod-app` form; a required short Q1 was added; `/application panel` posted with the default `Verify` button and copy; `Application #6` was approved with the `Account Created: 4 years ago` line persisted after refresh, the `Young account (< 3650 days at submission)` badge, disabled review buttons, and the applicant DM received.
- Live smoke not individually screenshot-confirmed: the already-verified click guard, the `Verification approved (#6)` audit-log entry, the mod-log embed, and the `remove_role` role swap.

- Option A: extends `cogs/applications.py` and the existing Applications tables. No new cog, no `/verify` namespace, no `bot.py` / `i_GENTIC.py` edits, module ID and presets unchanged, `PRESET_VERSION = 1`, Applications command count unchanged at 16.
- `db.py`: appended `verification_mode INTEGER NOT NULL DEFAULT 0` and `account_age_warning_days INTEGER NOT NULL DEFAULT 0` to `application_forms` in fresh `CREATE TABLE` and idempotent `PRAGMA table_info` + `ALTER TABLE ... ADD COLUMN` migration in `_init_db_sync()`. Updated `ApplicationForm`, `_APPLICATION_FORM_SELECT`, row mapping, `create_application_form`, and `update_application_form` with safe defaults (existing forms stay standard). Validates `account_age_warning_days >= 0` and rejects equal non-null `accept_role_id` / `remove_role_id`; `create_submission_with_answers()` enforces guild-wide duplicate pending/hold blocking across all verification-mode forms inside a transaction; `get_active_verification_submission()` added.
- Commands: `/application form create` and `/application form config` gained ASCII-described `verification` (`bool = False` on create, `Optional[bool] = None` on config) and `account_age_warning_days` (`Range[int, 0, 3650]`, default 0). Verification create defaults when omitted: button `Verify`, panel copy `Complete this form so staff can verify your account.`, cooldown `24` hours; explicit values override, and `cooldown_hours` / `button_label` are `Optional[...] = None` on create to detect omission. Success message includes a brief manual channel-permission setup hint (`View Channel` / `Manage Roles` for verified and unverified roles).
- Validation: `create` and `config` evaluate the merged resulting state and require `accept_role_id` when verification mode is enabled (reject clearing it while enabled). Rejects `@everyone`, managed/integration roles, missing `guild.me`, missing bot Manage Roles, roles at/above bot top role, and `accept_role_id == remove_role_id`. Invoker hierarchy is checked at config-time and approval-time; only `Administrator` or `guild.owner_id` bypasses (Manage Server alone does not). Join-time `@Unverified` assignment remains exclusively in `cogs/autoroles.py` (no join listener or cross-cog call); create/config read Autoroles DB state and warn if no `remove_role_id` is configured or it does not appear assigned by Autoroles.
- Approval: before the conditional DB claim (`UPDATE ... WHERE status IN ('pending','hold')`), reviewer permission/hierarchy and live bot/role safety are validated so temporary errors leave the submission `pending`. Verification forms reject applicants who already hold the verified role. Member left: records the decision and reports that no roles were changed. Already verified: skips adding it and proceeds to removing the unverified role if held. Grant `accept_role_id` first; if granting fails or the role is missing/unsafe, `remove_role_id` is not removed and the failure is reported clearly. Only after the verified role is held/granted is `remove_role_id` removed if held; removal failure or missing/unsafe role reports the partial outcome without crashing. Audit reason is `Verification approved (#{submission_id})` for verification forms; standard forms keep the existing reason.
- Review card & mod-log: initial and refreshed review cards render `Account Created: <t:...:R>` (applicant resolved during refresh; gracefully omitted if unfetchable). When `account_age_warning_days > 0` and the account was younger than that threshold at `submission.created_at` (not `now`), shows the non-blocking `Young account (< N days at submission)` badge; `min_account_days` remains the separate hard block. Best-effort verification embed posts to the existing `/mod logchannel` destination when `community.moderation` is enabled; failures never block or roll back decisions.
- Registry: `module_registry.py` description/tagline/help wording updated only; command lists, presets, and `PRESET_VERSION = 1` unchanged. All-enabled `/help` verified within 3 embeds / 3,600 characters.
- Tests: `tests/test_phase26_verification.py` (29 tests) covers schema/dataclass fields, double-init legacy DB migration, DB validation/merged updates, guild isolation, transactional duplicate guard and double-click race, registry/tree/presets/no `/verify` namespace/help budget, command parameters and defaults, verification create defaults/overrides, role/hierarchy/Autoroles guards, merged-state config + panel refresh, `account_age_warning_days` validation, eligibility across verification forms, warning vs hard age block, submission-time age badge, initial/refresh applicant resolution, approval grant-then-remove + audit reason, already-verified, pre-claim bot/role safety leaving submission pending, owner/Administrator-only hierarchy bypass, grant/removal/missing-role failure paths, member-left, standard-form reason preservation, best-effort mod-log failure, review button flow, and persistent panel/review views across restart. Updated `tests/test_phase19_applications.py` (4-line schema/dataclass expectation update only).
- Full suite: **1011 passed, 614 warnings, 88 subtests passed**.

---

## 20.5 Phase 27 — Auto-Verify Modes (live-verified on PAWS)

**Status 2027-01-02**: code, offline tests, and live PAWS smoke-test complete (`/verify config` button/math/code/keyword, `/verify panel`, modal pass & wrong-answer counter, `/verify approve`, `/verify unverify`, `/help` 3-embed layout).
- Architecture: dedicated `cogs/verification.py` implementing the reserved `community.verification` module; registered in `bot.py` `EXTENSIONS` with `register_verification_views(bot)` called from `on_ready`, added to the `i_GENTIC.py` offline extension tuple and re-exported. Small role-safety, actor-hierarchy, and mod-log helpers are copied locally instead of importing private Phase 26 code. `cogs/applications.py`, `PRESET_VERSION = 1`, and all presets are unchanged; zero new dependencies (stdlib only).
- Modes: `button` (1-click), `math`, `code`, and `keyword` (hashed rules-comprehension gate). `math`/`code` use `secrets` (unambiguous uppercase alphanumeric codes); `keyword` stores a per-guild random salted PBKDF2-HMAC-SHA256 digest (`salt_hex:digest_hex`) after NFKC + casefold + whitespace-collapse + trim, compared via `hmac.compare_digest`; plaintext keywords are never stored, echoed, or logged.
- State: durable `guild_verification_config` table (config + panel IDs) in `db.py`; active challenges (one per `(guild_id, user_id)`, 120s TTL), attempt counters, cooldowns, and account-age-hold log dedup live in bounded in-memory `OrderedDict`s with TTL pruning and oldest-entry eviction. Restarts clear ephemeral state but the persistent panel survives.
- Click guards (ordered): module enabled -> config enabled & valid -> member present -> already verified -> cooldown active -> account-age hold. Account-age hold sends a clear ephemeral reply plus a deduped mod-log flag, grants no role, and consumes no attempt; `/verify approve` bypasses the hold.
- Challenges: `button` defers ephemerally then grants roles; `math`/`code`/`keyword` open one `discord.ui.Modal` (never an ephemeral + modal double response) with a fixed short title and a single required field whose label is `<= 45` chars. Nonce validation/consumption is atomic before any awaited role call; wrong/expired submissions count one failed attempt (reaching `max_attempts` starts `cooldown_seconds`); stale/replaced/already-succeeded replays are rejected without granting roles or falsely triggering cooldowns. Button clicks and modal submits both re-check module + config enablement.
- Roles: verified role granted FIRST, then `unverified_role_id` removed only if configured and present; full role safety re-checked at config time and immediately before runtime changes (`@everyone`, managed/integration, deleted, missing `guild.me`, missing bot Manage Roles, role at/above bot top role, equal role IDs). Actor-hierarchy bypass is strictly `Administrator` or `guild.owner_id` (Manage Server alone does not bypass). Audit reasons: `Verification passed` (self-service), `Manual verification` (`/verify approve`), `Manual unverification` (`/verify unverify`).
- Commands: `/verify config|panel|approve|unverify|reset` — five ASCII-described, ephemeral, privileged subcommands (all admin; Verification is out of member `/help`). `/verify unverify` removes the verified role first and restores the configured unverified role if missing; join-time `@Unverified` assignment stays exclusively in `cogs/autoroles.py`. Mod-log goes to the dedicated `log_channel_id` when set, else `/mod logchannel` when `community.moderation` is enabled, best-effort.
- Registry / help: `community.verification` marked implemented with its five commands; redundant admin `/help` copy compacted (no commands dropped) so all-enabled `/help` stays within 3 embeds / 3,600 chars.
- Tests: `tests/test_phase27_verification.py` (27 tests) covers DB defaults/validation/panel CRUD/guild isolation, salted digest persistence + normalization + mode-switch clearing, no plaintext echo, registry/presets/slash surface/ASCII descriptions, config permission + role-safety + hierarchy + Autoroles warning + keyword validation, panel post/refresh/repost + cross-guild reject + persistent view restoration across restart, button/math/code/keyword happy paths, modal `<= 45` labels, wrong-answer/cooldown/reset, expired-challenge failure, nonce replay/double-click safety, bounded-memory eviction, already-verified/age-hold/disabled-module guards, role-mutation partial failures + member-left + best-effort log, and manual-override permissions/ordering. Updated `tests/test_phase13.py` (verification now implemented) and `tests/test_phase26_verification.py` (`/verify` now present).
- Full suite: **1038 passed, 618 warnings, 109 subtests passed**.

git status
git add db.py cogs/verification.py module_registry.py tests/test_phase27_verification.py tests/test_phase28_autokick.py PLAN.md
git commit -m "Phase 28: Add verification auto-kick timers"
git push
---

## 20.6 Phase 29 — Study Hour Role Milestones (implemented locally)

**Status 2027-01-02**: code and offline tests in place; `cogs/applications.py` untouched; `PRESET_VERSION = 1`; zero new dependencies.

- Registry / commands: `study.stats` now includes `/study milestones list` (member) plus admin leaves `/study milestones add|remove|config`. A shared `study_milestones_group` lives in `command_groups.py` and is owned by `StudyCog`. All-enabled `/help` remains within 3 embeds / 3,600 chars each.
- DB: `guild_study_milestone_settings`, `guild_study_milestones`, and `guild_study_milestone_awards` tables with strict validation, guild isolation, idempotent legacy-safe migration, and per-user award dedup. `get_guild_user_study_seconds()` matches leaderboard semantics (current guild + legacy NULL rows).
- Evaluation: `check_study_milestones()` runs immediately after a verified study session is saved through `VoiceCog._record_study_session()` on all three session-completion paths. It grants the matching Discord role right away, supports `stack_roles` and non-stacking highest-role behavior, removes lower stack roles safely, records awards idempotently, and posts announcements with channel fallback. Grant failures do not record an award; already-held roles are recorded and announced once.
- Management: `/study milestones add|remove|config` enforce Manage Server / admin gating, actor-role hierarchy, bot Manage Roles, role existence, and channel permissions. Removing a milestone deletes the criterion/config and scheduling state but leaves existing Discord roles on members.
- Tests: `tests/test_phase29_study_milestones.py` (25 tests) covers DB defaults/validation/CRUD/awards, evaluation early returns, stacking/non-stacking grants, announcement fallbacks, grant/DB failure isolation, role guards, all commands, voice session hook paths, registry, command depth, and `/help` budget. Updated `tests/test_phase1.py` and `tests/test_phase16.py`.

---

## 20.7 Phase 30 — Basis-Selectable Milestones, Timeline Sync & Background Backfill (implemented locally)

**Status 2027-01-02**: code and offline tests in place; full suite **1106 passed, 634 warnings, 110 subtests passed**.

- Five bases per milestone/role: `Today` (`today`), `Past 7 Days` (`past_7_days`), `Past 30 Days` (`past_30_days`), `Total Lifetime` (`total_lifetime`), and `Server study time` (`server`, the legacy/current-guild scope). Existing DB rows migrate to `server`. The four global bases read the same `db._get_user_stats_sync(user_id)` columns as `/study stats`; server study time uses `get_guild_user_study_seconds(guild_id, user_id)`.
- `/study milestones add` requires `basis`; the same `(hours, role_id)` cannot be re-added under a different basis (the existing basis is reported) — remove and re-add to change basis. List, progress, and announcements show the basis label. `/study milestones remove` still removes only the criterion/config and scheduling state, never existing Discord roles.
- Immediate grants and upgrades: whenever a member becomes eligible on any basis, the role is granted immediately. Cumulative bases (`total_lifetime`, `server`) never auto-remove. Periodic bases (`today`, `past_7_days`, `past_30_days`) only remove or downgrade at their boundary:
  - `Today`: next daily IST midnight.
  - `Past 7 Days`: `assigned_at + 7 days`.
  - `Past 30 Days`: `assigned_at + 30 days`.
- Cycles / role state: a per-member + per-basis cycle row is shared by active periodic roles in that basis; a mid-cycle new grant or upgrade re-anchors the shared cycle to `now`. Boundary reconciliation recomputes fresh stats, applies changes/removals, then clears expired state, allowing later re-grants. Periodic role-state is the active lock; `guild_study_milestone_awards` remains the cumulative/announcement dedup record and never blocks periodic re-grants. Scheduled boundary reconciliations are silent.
- Global interaction checks: `interaction_checks.py` provides named, priority-ordered hooks on one chained `tree.interaction_check` while preserving any pre-existing base callback. Onboarding registers its read-only thread guard at priority 10; Study registers its invoking-member milestone check at priority 20, so every bot slash command checks the invoking member. Hook errors are logged and isolated so commands never fail because of milestone sync errors.
- Background sync: `/study milestones add` and `/study milestones config` schedule a full-server member sync; concurrent requests coalesce to the latest requester. Sync errors never fail the commands. Verified study session completion still runs the evaluator for that member. `StudyCog.cog_load` / `on_ready` start the shared scheduler and backfill tasks; `cog_unload` cancels them and unregisters the check.
- Robustness: deleting a Discord role does not crash grants — they skip with a warning, `/study milestones list` shows `Deleted role (<id>)`, and stale state cleans up at the boundary (fix by removing and re-adding the milestone on the new role). Missing members/guilds and disabled modules are handled gracefully; disabled modules pause boundary reconciliation until re-enabled.
- Tests: `tests/test_phase30_study_milestones_basis.py` (33 tests) covers basis defaults/validation/duplicates/migration, stats-column parity, cycle/role-state CRUD, all five bases with immediate grants, 7/30-day timelines and IST midnight boundaries, shared-cycle re-anchoring, re-grants after rollover, cumulative no-auto-remove, immediate upgrade / boundary downgrade, silent boundary, chained/priority interaction checks, hook error isolation, coalescing, scheduler lifecycle, full-server backfill, add/config sync, deleted-role cleanup, and disabled-module pause. Full suite: **1106 passed, 634 warnings, 110 subtests passed**.

---

## 21. Risks & Gotchas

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
13. **SON meme storage:** uploads live on the host filesystem; ephemeral hosting wipes them on redeploy — mount persistent storage or re-upload after deploys.

---

## 14. Verification Checklist (per phase)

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
  - `/remind add|list|cancel` + due ping + DM fallback + restart backlog
  - `/son_pool init|add|status|test|list|show|remove|clear` + normal/error attachment behavior
- New phase-specific tests (see each phase).
- Backup before each phase.

---

## 15. Open Questions / Pending Confirmations

- [x] Token rotated by user? — **confirmed done 2026-11-29** (see §0.2).
- [ ] Billing provider: Discord App Subscriptions vs Razorpay? — **deferred**; provider and `premium`/`premium_until` schema to be decided later (§8.3).
- [ ] Bot verification timeline? — **deferred**; legal page URLs are published and set in the Discord Developer Portal, and the `message_content` justification is recorded in §8.2, but no verification date has been chosen.
- [x] Keep `repeat` for operator's server confirmed? — **confirmed 2026-11-29**; operator server stays auto-seeded as `repeat`, public default remains `once`.
- [ ] Premium feature list finalized? — **deferred**; candidate features are listed in §8.3 but none selected.

Additional intentionally open hosting decision: VPS provider and region, and whether to add `davey` for voice support (§8.1).

Legal pages are live at the §8.2 URLs and configured in the Discord Developer Portal; the `message_content` justification is recorded there too. Documentation, owner contact, and the temporary support/contact links are filled; a permanent Discord support-server invite can be added later. Token rotation and the operator server's `repeat` mode are confirmed. Billing provider/schema, verification timeline, premium features, and the §8.1 hosting choices (VPS provider/region and `davey`) remain deferred until explicitly decided.

---

## 16. How to Resume After Context Loss

1. Read this file.
2. Check which phase is complete by inspecting code/DB.
3. Run `python -m py_compile i_GENTIC.py` and the smoke tests.
4. Continue from the next unchecked phase.
5. Never skip Phase 0 token rotation before public deployment.