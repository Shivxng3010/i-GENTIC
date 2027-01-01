"""i-GENTIC entrypoint: bot setup, extension loading, and startup hooks."""

import asyncio
import logging

import discord
from discord.ext import commands

import config
import modules_runtime
import state
from config import BOT_NAME, COMMAND_PREFIX, DISCORD_BOT_TOKEN, INSTANCE_ID
from config import PRO_GUILD_IDS
from db import (
    auto_seed_legacy_configs,
    cleanup_ai_usage,
    ensure_guild_entitlement,
    get_guild_config,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("i_GENTIC")

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.members = True
intents.reactions = True

bot = commands.Bot(command_prefix=COMMAND_PREFIX, intents=intents)
bot.help_command = None
state.active_bot = bot

EXTENSIONS = (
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
)

tree_synced = False


async def setup_hook():
    """Load every cog once, before the bot connects to Discord."""
    for extension in EXTENSIONS:
        if extension not in bot.extensions:
            await bot.load_extension(extension)


bot.setup_hook = setup_hook


@bot.event
async def on_ready():
    logger.info(
        f"{BOT_NAME} [{INSTANCE_ID}] logged in as "
        f"{bot.user.name} (ID: {bot.user.id})"
    )

    # Pehli baar purane hardcoded IDs se config banao (sirf operator server).
    seeded = auto_seed_legacy_configs(bot.guilds)

    if seeded:
        logger.info(f"Auto-seeded guild config for: {seeded}")

    # Module presets are seeded once per guild: the operator guilds keep their
    # current feature set, every other guild starts unconfigured (core only).
    for guild in bot.guilds:
        try:
            if modules_runtime.seed_guild(
                guild.id, legacy=guild.id in PRO_GUILD_IDS
            ):
                logger.info(f"Seeded module state for guild {guild.id}")

            ensure_guild_entitlement(guild.id)
        except Exception as e:
            logger.warning(
                f"Could not seed module state for guild {guild.id}: {e}"
            )

    # Per-guild hub category resolve karo.
    state.temp_category_ids.clear()

    for guild in bot.guilds:
        guild_config = get_guild_config(guild.id)
        hub = (
            guild.get_channel(guild_config.temp_hub_id)
            if guild_config.temp_hub_id
            else None
        )

        if isinstance(hub, discord.VoiceChannel):
            state.temp_category_ids[guild.id] = hub.category_id
            logger.info(
                f"Temp VC category for guild {guild.id} resolved to "
                f"{hub.category_id}"
            )
        else:
            logger.warning(
                f"Temp VC hub not configured or missing in guild "
                f"{guild.id}; temp VC features disabled there."
            )

    # Config me reserved VCs (presence/ignored/hub) kabhi temp na mane jayein.
    reserved_voice_ids = set()

    for guild in bot.guilds:
        guild_config = get_guild_config(guild.id)
        reserved_voice_ids.update(guild_config.presence_voice_ids)
        reserved_voice_ids.update(guild_config.ignored_voice_ids)

        if guild_config.temp_hub_id:
            reserved_voice_ids.add(guild_config.temp_hub_id)

    state.temp_channel_ids.difference_update(reserved_voice_ids)

    # Record existing occupants when the bot starts or reconnects.
    state.study_vc_members.clear()

    for guild in bot.guilds:
        for channel in guild.voice_channels:
            state.study_vc_members[channel.id] = {
                member.id
                for member in channel.members
                if not member.bot
            }

    voice_cog = bot.get_cog("VoiceCog")

    if voice_cog is not None:
        await voice_cog.reconcile_notifications()
        await voice_cog.reconcile_temp_channels()
        await voice_cog.reconcile_presence_channels()
        await voice_cog.reconcile_ignored_channels()

    # Restart ke baad DM tick buttons dobara register karo. Done tasks bhi
    # register hote hain taaki duplicate click timeout na ho.
    from cogs.planner import check_time, register_task_views

    try:
        registered = await register_task_views()
        logger.info(f"Registered {registered} persistent task views")
    except Exception as e:
        logger.warning(f"Could not register persistent task views: {e}")

    # Restart ke baad ticket panel/control buttons dobara register karo.
    from cogs.tickets import register_ticket_views

    try:
        registered = await register_ticket_views(bot)
        logger.info(f"Registered {registered} persistent ticket views")
    except Exception as e:
        logger.warning(f"Could not register persistent ticket views: {e}")

    # Restart ke baad application panel Apply buttons dobara register karo.
    from cogs.applications import register_application_views

    try:
        registered = await register_application_views(bot)
        logger.info(
            f"Registered {registered} persistent application panel views"
        )
    except Exception as e:
        logger.warning(
            f"Could not register persistent application panel views: {e}"
        )

    # Restart ke baad verification panel Verify buttons dobara register karo.
    from cogs.verification import register_verification_views

    try:
        registered = await register_verification_views(bot)
        logger.info(
            f"Registered {registered} persistent verification panel views"
        )
    except Exception as e:
        logger.warning(
            f"Could not register persistent verification panel views: {e}"
        )

    # 30 din se purane AI usage rows hatana (per-user daily limit table).
    try:
        await asyncio.to_thread(cleanup_ai_usage)
    except Exception as e:
        logger.warning(f"Could not clean old AI usage rows: {e}")

    global tree_synced

    if not tree_synced:
        try:
            synced = await bot.tree.sync()
            logger.info(f"Synced {len(synced)} application commands")
            tree_synced = True
        except Exception as e:
            logger.warning(f"Could not sync application commands: {e}")

    if not check_time.is_running():
        check_time.start()


if __name__ == "__main__":
    bot.run(DISCORD_BOT_TOKEN)
