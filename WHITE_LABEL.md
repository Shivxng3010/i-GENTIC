# i-GENTIC — White-Label Client Onboarding

This checklist is for running one i-GENTIC bot instance per client. It does **not** change the SaaS operator instance. Only env vars and per-client files should differ between instances; runtime code is shared.

## 1. Per-client env file and isolated database

1. Copy `.env.white_label.example` to a client-specific file, e.g. `.env.client-acme`. Never edit or commit the real `.env`.
2. Fill in the client's **own** Discord bot token, Gemini key, instance ID, bot name, and command prefix. Use placeholder-free, unique values per client. `IGENTIC_BOT_NAME` is the branding source for `/help`, `/setup show`, and the new-guild quick-start message. Optionally set `IGENTIC_UPGRADE_URL` and `IGENTIC_SUPPORT_URL`; both are omitted from bot messages when blank.
3. Set `IGENTIC_DB_PATH` to an **absolute, client-specific** path, e.g. `D:\bots\clients\acme\bot_database.db`. Two instances must never point at the same DB file (WAL creates `-wal`/`-shm` files alongside it).
4. Keep `IGENTIC_INSTANCE_MODE=white_label` and `IGENTIC_SKIP_LEGACY_SEED=1`. This prevents the client from inheriting the operator's hardcoded VC/channel IDs.
5. Start the process with the client env file selected:

   ```powershell
   $env:IGENTIC_ENV_FILE = "D:\Desktop\discord-bots\.env.client-acme"
   python bot.py
   ```

   `config.py` loads `IGENTIC_ENV_FILE` before reading the other settings. Run each client as a separate process; `state.py` is in-process only, so there is no shared memory between instances.
6. Set quotas with `AI_DAILY_LIMIT_FREE` / `AI_DAILY_LIMIT_PRO`. `IGENTIC_DEFAULT_TIER=pro` is the default for untouched client guild rows; `plan_tier` / `premium_until` in `guild_configs` can override per guild.

## 2. Discord application setup

1. Create a Discord application and bot for the client; rotate its token and put it **only** in `.env.client-*`.
2. Enable privileged intents: **Message Content** (reads `#bot-chat` messages, attachments, and prefix commands) and **Voice States** (study sessions).
3. Invite the bot with the permissions it needs: send messages/embeds, read message history, mention `@everyone`, connect/move/disconnect in voice channels, and read message content. For onboarding threads, also grant **Manage Threads**, **Create Private Threads**, **Send Messages in Threads**, and **View Channel**. These must be effective in both onboarding parent channels (chat and announcements), so check for channel-level overrides.
4. In the Discord Developer Portal, set:
   - Privacy Policy URL: `https://shivxng3010.github.io/i-gentic/legal/privacy.html`
   - Terms of Service URL: `https://shivxng3010.github.io/i-gentic/legal/terms.html`
   - Support server and documentation links are still placeholders in the published pages; update those before client rollout.
5. Configure the client's channels in Discord with `/setup` (notification channel, temp VC hub, ignored/presence VCs, AI chat channels, reminder mode). Do not reuse operator channel IDs.
6. Set up onboarding (optional, per client), in this order:
   1. `/setup onboarding chat-channel` and `/setup onboarding announce-channel`. Both validate the bot's permissions and reject non-text channels.
   2. `/setup onboarding enable`. New members get their private threads automatically after this.
   3. `/setup onboarding backfill` for members who joined earlier. `enable` does not create their threads. Use `scope:watchers` first, and `scope:all confirm:true` only when needed.
   4. `/setup onboarding status` and check that the Health field says "Permissions look good" and that Active threads stays well below 1000.

## 3. Secret hygiene and verification

- `.env` is gitignored. Filled `.env.client-*` files must also be kept out of git — commit only `.env.white_label.example`.
- Verify before committing:

  ```powershell
  git check-ignore -v .env
  git status --short
  git diff --check
  ```

- Confirm no real tokens or API keys appear in tracked files (use `git grep` for token-shaped strings).
- Run the full offline suite from the repo root:

  ```powershell
  python -m unittest discover -s tests
  ```

  All tests must pass before rolling out a client.

## 4. Hosting notes (24/7 — to be finalized per client)

- Install into a Python venv per client or one shared venv; use `pip install -r requirements.txt`.
- Run under a service manager (e.g. systemd) with `WorkingDirectory` set, `EnvironmentFile` pointing at the client env (or `IGENTIC_ENV_FILE` exported), `Restart=always`, and `RestartSec=5`.
- Capture logs via journald/logrotate; keep one log stream per client.
- Back up each client DB with `sqlite3 bot_database.db ".backup 'backup.db'"` and include `-wal`/`-shm` files. Never back up multiple client DBs into one archive.
- Add uptime monitoring/alerting per client.
- Open decisions from the main plan: VPS provider/region, verification timeline, billing provider/schema, premium feature list, and whether to add `davey` for voice support (discord.py warns when it is absent).