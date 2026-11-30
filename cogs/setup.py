"""Setup cog: /setup command group and per-guild configuration helpers."""

import discord
from discord import app_commands

import state
from db import get_guild_config, save_guild_config


# --- /setup ---
setup_group = app_commands.Group(
    name="setup",
    description="Configure i-GENTIC for this server.",
    guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True),
)


async def _setup_guard(interaction) -> bool:
    """True means the interaction was already answered with a denial."""
    if interaction.guild is None:
        await interaction.response.send_message(
            "❌ Ye command sirf server ke andar chal sakta hai.",
            ephemeral=True,
        )
        return True

    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "❌ Ye command sirf Manage Server permission wale members "
            "use kar sakte hain.",
            ephemeral=True,
        )
        return True

    return False


def _channel_text(channel_id) -> str:
    return f"<#{channel_id}>" if channel_id else "Not set"


def _id_list_text(values) -> str:
    if not values:
        return "None"

    return ", ".join(f"<#{value}>" for value in sorted(values))


def _presence_map_text(config) -> str:
    if not config.presence_voice_ids:
        return "Not set"

    return "\n".join(
        f"<#{channel_id}> — {label}"
        for channel_id, label in config.presence_voice_ids.items()
    )


@setup_group.command(
    name="notification",
    description="Set the channel where @everyone study pings go.",
)
@app_commands.describe(channel="Target text channel.")
@app_commands.guild_only()
async def setup_notification(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.notification_channel_id = channel.id
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ Study notifications ab {channel.mention} me jayengi.",
        ephemeral=True,
    )


@setup_group.command(
    name="temp-hub",
    description="Set the hub VC whose category holds temporary study VCs.",
)
@app_commands.describe(channel="The join-to-create hub voice channel.")
@app_commands.guild_only()
async def setup_temp_hub(
    interaction: discord.Interaction,
    channel: discord.VoiceChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.temp_hub_id = channel.id
    save_guild_config(config)

    state.temp_category_ids[interaction.guild.id] = channel.category_id

    await interaction.response.send_message(
        f"✅ Temp VC hub {channel.mention} set ho gaya.",
        ephemeral=True,
    )


ignored_vc_group = app_commands.Group(
    name="ignored-vc",
    description="Voice channels i-GENTIC must fully ignore.",
)


@ignored_vc_group.command(
    name="add",
    description="Ignore a VC: no kick, no session, no ping, no delete.",
)
@app_commands.describe(channel="Voice channel to ignore.")
@app_commands.guild_only()
async def ignored_vc_add(
    interaction: discord.Interaction,
    channel: discord.VoiceChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.ignored_voice_ids.add(channel.id)
    save_guild_config(config)

    state.temp_channel_ids.discard(channel.id)

    await interaction.response.send_message(
        f"✅ {channel.mention} ab poori tarah ignored hai.",
        ephemeral=True,
    )


@ignored_vc_group.command(
    name="remove",
    description="Stop ignoring a voice channel.",
)
@app_commands.describe(channel="Voice channel to un-ignore.")
@app_commands.guild_only()
async def ignored_vc_remove(
    interaction: discord.Interaction,
    channel: discord.VoiceChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if channel.id not in config.ignored_voice_ids:
        await interaction.response.send_message(
            f"ℹ️ {channel.mention} ignored list me nahi hai.",
            ephemeral=True,
        )
        return

    config.ignored_voice_ids.discard(channel.id)
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ {channel.mention} ab ignored nahi hai.",
        ephemeral=True,
    )


presence_vc_group = app_commands.Group(
    name="presence-vc",
    description="Permanent VCs where join-to-leave time counts.",
)


@presence_vc_group.command(
    name="add",
    description="Track a permanent VC by presence only (no camera needed).",
)
@app_commands.describe(
    channel="Permanent voice channel.",
    label="Name shown in session DMs.",
)
@app_commands.guild_only()
async def presence_vc_add(
    interaction: discord.Interaction,
    channel: discord.VoiceChannel,
    label: str = "StudyWithUs",
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.presence_voice_ids[channel.id] = label[:80]
    save_guild_config(config)

    state.temp_channel_ids.discard(channel.id)

    await interaction.response.send_message(
        f"✅ {channel.mention} ab presence VC hai ({label[:80]}).",
        ephemeral=True,
    )


@presence_vc_group.command(
    name="remove",
    description="Stop tracking a permanent presence VC.",
)
@app_commands.describe(channel="Voice channel to remove.")
@app_commands.guild_only()
async def presence_vc_remove(
    interaction: discord.Interaction,
    channel: discord.VoiceChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if channel.id not in config.presence_voice_ids:
        await interaction.response.send_message(
            f"ℹ️ {channel.mention} presence list me nahi hai.",
            ephemeral=True,
        )
        return

    del config.presence_voice_ids[channel.id]
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ {channel.mention} ab presence VC nahi hai.",
        ephemeral=True,
    )


chat_channel_group = app_commands.Group(
    name="chat-channel",
    description="Channels where messages get an AI reply without a mention.",
)


@chat_channel_group.command(
    name="add",
    description="Enable AI chat in a text channel.",
)
@app_commands.describe(channel="Text channel for AI chat.")
@app_commands.guild_only()
async def chat_channel_add(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.chat_channel_ids.add(channel.id)
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ {channel.mention} me ab AI chat on hai.",
        ephemeral=True,
    )


@chat_channel_group.command(
    name="remove",
    description="Disable AI chat in a text channel.",
)
@app_commands.describe(channel="Text channel to disable.")
@app_commands.guild_only()
async def chat_channel_remove(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if channel.id not in config.chat_channel_ids:
        await interaction.response.send_message(
            f"ℹ️ {channel.mention} chat list me nahi hai.",
            ephemeral=True,
        )
        return

    config.chat_channel_ids.discard(channel.id)
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ {channel.mention} me ab AI chat off hai.",
        ephemeral=True,
    )


@setup_group.command(
    name="reminder-mode",
    description="Choose how often task reminder DMs repeat.",
)
@app_commands.describe(mode="once = 1 DM/day; repeat = every 10s for 6 min.")
@app_commands.choices(
    mode=[
        app_commands.Choice(
            name="once — 1 DM per task per day", value="once"
        ),
        app_commands.Choice(
            name="repeat — every 10s for 6 minutes", value="repeat"
        ),
    ]
)
@app_commands.guild_only()
async def setup_reminder_mode(
    interaction: discord.Interaction,
    mode: app_commands.Choice[str],
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.reminder_mode = mode.value
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ Reminder mode ab **{mode.value}** hai.",
        ephemeral=True,
    )


@setup_group.command(
    name="show",
    description="Show this server's i-GENTIC configuration.",
)
@app_commands.guild_only()
async def setup_show(interaction: discord.Interaction):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id)

    embed = discord.Embed(
        title=f"⚙️ i-GENTIC setup — {interaction.guild.name}",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Study notifications",
        value=_channel_text(config.notification_channel_id),
        inline=False,
    )
    embed.add_field(
        name="Temp VC hub",
        value=_channel_text(config.temp_hub_id),
        inline=False,
    )
    embed.add_field(
        name="Ignored VCs",
        value=_id_list_text(config.ignored_voice_ids),
        inline=False,
    )
    embed.add_field(
        name="Presence VCs",
        value=_presence_map_text(config),
        inline=False,
    )
    embed.add_field(
        name="AI chat channels",
        value=_id_list_text(config.chat_channel_ids),
        inline=False,
    )
    embed.add_field(
        name="Reminder mode",
        value=f"`{config.reminder_mode}`",
        inline=False,
    )
    embed.add_field(
        name="Premium",
        value="Yes" if config.premium else "No",
        inline=False,
    )

    await interaction.response.send_message(embed=embed, ephemeral=True)


setup_group.add_command(ignored_vc_group)
setup_group.add_command(presence_vc_group)
setup_group.add_command(chat_channel_group)
async def setup(bot):
    bot.tree.add_command(setup_group)
