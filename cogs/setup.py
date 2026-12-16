"""Setup cog: /setup command group and per-guild configuration helpers."""

from typing import Literal

import discord
from discord import app_commands

import config as bot_config
import module_registry as registry
import modules_runtime
import state
import usage_caps
import onboarding_backfill
import onboarding_threads
from db import (
    count_level_rewards,
    get_entitlement,
    get_guild_config,
    get_guild_module_state,
    get_level_settings,
    get_mod_settings,
    list_onboarding_threads,
    save_guild_config,
)


# --- /setup ---
setup_group = app_commands.Group(
    name="setup",
    description="Configure i-GENTIC for this server.",
    guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True),
)

setup_study_group = app_commands.Group(
    name="study",
    description="Study voice, notifications, and reminder settings.",
    parent=setup_group,
)

setup_ai_group = app_commands.Group(
    name="ai",
    description="AI chat settings.",
    parent=setup_group,
)


async def _setup_guard(interaction) -> bool:
    """True means the interaction was already answered with a denial."""
    if interaction.guild is None:
        await interaction.response.send_message(
            "❌ This command can only be used inside a server.",
            ephemeral=True,
        )
        return True

    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "❌ You need the Manage Server permission to use this command.",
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


def _cap_text(value) -> str:
    return f"{value:,}" if value is not None else "uncapped"


@setup_study_group.command(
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
        f"✅ Study notifications will now be sent to {channel.mention}.",
        ephemeral=True,
    )


@setup_study_group.command(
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
        f"✅ Temporary VC hub set to {channel.mention}.",
        ephemeral=True,
    )


@setup_study_group.command(
    name="ignored-vc",
    description="Add or remove a VC that i-GENTIC must fully ignore.",
)
@app_commands.describe(
    action="add = ignore this VC; remove = stop ignoring it.",
    channel="Voice channel to ignore or un-ignore.",
)
@app_commands.guild_only()
async def ignored_vc_command(
    interaction: discord.Interaction,
    action: Literal["add", "remove"],
    channel: discord.VoiceChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if action == "add":
        config.ignored_voice_ids.add(channel.id)
        save_guild_config(config)
        state.temp_channel_ids.discard(channel.id)
        text = f"✅ {channel.mention} is now fully ignored."
    else:
        if channel.id not in config.ignored_voice_ids:
            await interaction.response.send_message(
                f"ℹ️ {channel.mention} is not in the ignored list.",
                ephemeral=True,
            )
            return

        config.ignored_voice_ids.discard(channel.id)
        save_guild_config(config)
        text = f"✅ {channel.mention} is no longer ignored."

    await interaction.response.send_message(text, ephemeral=True)


@setup_study_group.command(
    name="presence-vc",
    description="Add or remove a permanent VC tracked by presence only.",
)
@app_commands.describe(
    action="add = track this VC; remove = stop tracking it.",
    channel="Permanent voice channel.",
    label="Name shown in session DMs (add only).",
)
@app_commands.guild_only()
async def presence_vc_command(
    interaction: discord.Interaction,
    action: Literal["add", "remove"],
    channel: discord.VoiceChannel,
    label: str = "StudyWithUs",
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if action == "add":
        config.presence_voice_ids[channel.id] = label[:80]
        save_guild_config(config)
        state.temp_channel_ids.discard(channel.id)
        text = f"✅ {channel.mention} is now a presence VC ({label[:80]})."
    else:
        if channel.id not in config.presence_voice_ids:
            await interaction.response.send_message(
                f"ℹ️ {channel.mention} is not in the presence list.",
                ephemeral=True,
            )
            return

        del config.presence_voice_ids[channel.id]
        save_guild_config(config)
        text = f"✅ {channel.mention} is no longer a presence VC."

    await interaction.response.send_message(text, ephemeral=True)


@setup_ai_group.command(
    name="chat-channel",
    description="Add or remove a channel where messages get an AI reply.",
)
@app_commands.describe(
    action="add = enable AI chat here; remove = disable it.",
    channel="Text channel for AI chat.",
)
@app_commands.guild_only()
async def chat_channel_command(
    interaction: discord.Interaction,
    action: Literal["add", "remove"],
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if action == "add":
        config.chat_channel_ids.add(channel.id)
        save_guild_config(config)
        text = f"✅ AI chat is now enabled in {channel.mention}."
    else:
        if channel.id not in config.chat_channel_ids:
            await interaction.response.send_message(
                f"ℹ️ {channel.mention} is not in the chat list.",
                ephemeral=True,
            )
            return

        config.chat_channel_ids.discard(channel.id)
        save_guild_config(config)
        text = f"✅ AI chat is now disabled in {channel.mention}."

    await interaction.response.send_message(text, ephemeral=True)


@setup_study_group.command(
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
        f"✅ Reminder mode is now **{mode.value}**.",
        ephemeral=True,
    )


@setup_group.command(
    name="mode",
    description="Apply a module preset to this server.",
)
@app_commands.describe(
    mode="Preset to apply. Stored data and history are always kept."
)
@app_commands.choices(
    mode=[
        app_commands.Choice(name=registry.MODE_LABELS[value][:100], value=value)
        for value in (
            registry.MODE_UNCONFIGURED,
            registry.MODE_STUDY,
            registry.MODE_COMMUNITY,
            registry.MODE_HYBRID,
            registry.MODE_CUSTOM,
        )
    ]
)
@app_commands.guild_only()
async def setup_mode(
    interaction: discord.Interaction,
    mode: app_commands.Choice[str],
):
    if await _setup_guard(interaction):
        return

    enabled, disabled = await modules_runtime.apply_mode(
        interaction.guild.id, mode.value, interaction.user.id
    )

    def _names(values):
        return ", ".join(
            registry.MODULE_SPECS[value].name for value in sorted(values)
        )

    text = f"✅ Mode set to **{mode.value}**."

    if enabled:
        text += f"\nEnabled: {_names(enabled)}."

    if disabled:
        text += f"\nDisabled: {_names(disabled)}."

    text += "\nStored data and history were kept."
    await interaction.response.send_message(text, ephemeral=True)


@setup_group.command(
    name="show",
    description="Show this server's i-GENTIC configuration.",
)
@app_commands.guild_only()
async def setup_show(interaction: discord.Interaction):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id)
    guild_id = interaction.guild.id
    mode = modules_runtime.get_guild_mode(guild_id)
    enabled = modules_runtime.enabled_modules(guild_id) or frozenset()
    module_state = get_guild_module_state(guild_id)
    entitlement = get_entitlement(guild_id)
    summary = usage_caps.usage_summary(guild_id)

    embed = discord.Embed(
        title=(
            f"⚙️ {bot_config.BOT_NAME} setup — {interaction.guild.name}"
        )[:256],
        color=discord.Color.blurple(),
    )
    embed.add_field(name="Mode", value=f"`{mode}`", inline=True)
    embed.add_field(
        name="Preset version",
        value=str(
            module_state.preset_version
            if module_state is not None
            else registry.PRESET_VERSION
        ),
        inline=True,
    )
    embed.add_field(
        name="Plan",
        value=entitlement.tier,
        inline=True,
    )
    embed.add_field(
        name="Enabled modules",
        value=(
            ", ".join(
                registry.MODULE_SPECS[value].name
                for value in sorted(enabled)
                if value != registry.CORE_MODULE_ID
                and registry.MODULE_SPECS[value].implemented
            )
            or "Core only"
        ),
        inline=False,
    )
    if "community.levels" in enabled:
        level_settings = get_level_settings(guild_id)
        reward_count = count_level_rewards(guild_id)
        reward_cap = bot_config.level_reward_cap(entitlement.tier)
        embed.add_field(
            name="Levels",
            value=(
                "Announcements: "
                f"{'on' if level_settings.announce_enabled else 'off'} in "
                f"{_channel_text(level_settings.announce_channel_id)}\n"
                "Role rewards: "
                f"{reward_count}"
                + ("" if reward_cap is None else f" / {reward_cap}")
            ),
            inline=False,
        )

    if "community.moderation" in enabled:
        mod_settings = get_mod_settings(guild_id)
        guards = [
            label
            for label, enabled_guard in (
                ("invites", mod_settings.invite_guard_enabled),
                ("links", mod_settings.link_guard_enabled),
                ("spam", mod_settings.spam_guard_enabled),
            )
            if enabled_guard
        ]
        threshold = mod_settings.auto_timeout_threshold
        embed.add_field(
            name="Moderation",
            value=(
                f"Mod log: {_channel_text(mod_settings.mod_log_channel_id)}\n"
                "Honeypot: "
                f"{_channel_text(mod_settings.honeypot_channel_id)}\n"
                f"Guards: {', '.join(guards) if guards else 'off'}\n"
                "Auto-timeout: "
                + (
                    f"at {threshold} warning(s)"
                    if threshold is not None
                    else "off"
                )
            ),
            inline=False,
        )

    embed.add_field(
        name=f"AI usage ({summary['period']} UTC)",
        value=(
            f"Requests: {summary['requests']:,} / "
            f"{_cap_text(summary['request_cap'])}\n"
            f"Tokens: {summary['tokens']:,} / "
            f"{_cap_text(summary['token_cap'])}"
        ),
        inline=False,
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
        name="Onboarding chat",
        value=_channel_text(config.onboarding_chat_channel_id),
        inline=True,
    )
    embed.add_field(
        name="Onboarding announcements",
        value=_channel_text(config.onboarding_announce_channel_id),
        inline=True,
    )
    embed.add_field(
        name="Onboarding enabled",
        value="Yes" if config.onboarding_enabled else "No",
        inline=True,
    )
    # The Plan field is the entitlement source of truth; only surface the
    # legacy expiry when the guild is actually entitled and one is set.
    if entitlement.is_pro and config.premium_until:
        embed.add_field(
            name="Premium until",
            value=str(config.premium_until),
            inline=False,
        )

    await interaction.response.send_message(embed=embed, ephemeral=True)


onboarding_group = app_commands.Group(
    name="onboarding",
    description="Configure private member onboarding threads.",
    parent=setup_group,
)


def _onboarding_missing_permissions(channel, guild):
    if guild.me is None:
        return ["bot member not cached"]

    permissions = channel.permissions_for(guild.me)
    checks = (
        ("View Channel", permissions.view_channel),
        ("Manage Threads", permissions.manage_threads),
        ("Create Private Threads", permissions.create_private_threads),
        ("Send Messages in Threads", permissions.send_messages_in_threads),
        ("Read Message History", permissions.read_message_history),
    )
    return [label for label, granted in checks if not granted]


async def _validate_onboarding_channel(interaction, channel):
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message(
            "❌ Pick a normal text channel, not a voice/forum channel.",
            ephemeral=True,
        )
        return False

    missing = _onboarding_missing_permissions(channel, interaction.guild)

    if missing:
        await interaction.response.send_message(
            f"❌ Missing bot permissions in {channel.mention}: "
            f"{', '.join(missing)}.",
            ephemeral=True,
        )
        return False

    return True


@onboarding_group.command(
    name="chat-channel",
    description="Parent channel for the private member chat thread.",
)
@app_commands.describe(channel="Text channel that will contain the threads.")
@app_commands.guild_only()
async def onboarding_chat_channel(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    if not await _validate_onboarding_channel(interaction, channel):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.onboarding_chat_channel_id = channel.id
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ Member chat threads will be created under {channel.mention}.",
        ephemeral=True,
    )


@onboarding_group.command(
    name="announce-channel",
    description="Parent channel for the bot-only announcement thread.",
)
@app_commands.describe(channel="Text channel that will contain the threads.")
@app_commands.guild_only()
async def onboarding_announce_channel(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
):
    if await _setup_guard(interaction):
        return

    if not await _validate_onboarding_channel(interaction, channel):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.onboarding_announce_channel_id = channel.id
    save_guild_config(config)

    await interaction.response.send_message(
        f"✅ Bot announcement threads will be created under "
        f"{channel.mention}.",
        ephemeral=True,
    )


@onboarding_group.command(
    name="enable",
    description="Start creating private threads for new members.",
)
@app_commands.guild_only()
async def onboarding_enable(interaction: discord.Interaction):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()

    if not (
        config.onboarding_chat_channel_id
        and config.onboarding_announce_channel_id
    ):
        await interaction.response.send_message(
            "❌ Set both `chat-channel` and `announce-channel` first.",
            ephemeral=True,
        )
        return

    for channel_id in (
        config.onboarding_chat_channel_id,
        config.onboarding_announce_channel_id,
    ):
        channel = interaction.guild.get_channel(channel_id)

        if not await _validate_onboarding_channel(interaction, channel):
            return

    config.onboarding_enabled = 1
    save_guild_config(config)

    await interaction.response.send_message(
        "✅ Onboarding threads enabled. New members will get two private "
        "threads. Staff need **Manage Threads** to see them; the "
        "announcement thread is read-only for the member.",
        ephemeral=True,
    )


@onboarding_group.command(
    name="disable",
    description="Stop creating onboarding threads for new members.",
)
@app_commands.guild_only()
async def onboarding_disable(interaction: discord.Interaction):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id).clone()
    config.onboarding_enabled = 0
    save_guild_config(config)

    await interaction.response.send_message(
        "✅ Onboarding threads disabled. Existing threads are unchanged.",
        ephemeral=True,
    )


@onboarding_group.command(
    name="status",
    description="Show onboarding thread configuration and health.",
)
@app_commands.guild_only()
async def onboarding_status(interaction: discord.Interaction):
    if await _setup_guard(interaction):
        return

    config = get_guild_config(interaction.guild.id)
    rows = await list_onboarding_threads(interaction.guild.id)
    created = sum(1 for row in rows if row[1] or row[2])

    embed = discord.Embed(
        title="🧵 Onboarding threads",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Enabled",
        value="Yes" if config.onboarding_enabled else "No",
        inline=True,
    )
    embed.add_field(name="Created threads", value=str(created), inline=True)
    embed.add_field(
        name="Active threads",
        value=(
            f"{onboarding_backfill.active_thread_count(interaction.guild)}"
            f" / {onboarding_backfill.ONBOARDING_ACTIVE_THREAD_CAP}"
        ),
        inline=True,
    )
    embed.add_field(
        name="Chat parent",
        value=_channel_text(config.onboarding_chat_channel_id),
        inline=False,
    )
    embed.add_field(
        name="Announcement parent",
        value=_channel_text(config.onboarding_announce_channel_id),
        inline=False,
    )

    warnings = []

    for label, channel_id in (
        ("Chat", config.onboarding_chat_channel_id),
        ("Announcement", config.onboarding_announce_channel_id),
    ):
        channel = (
            interaction.guild.get_channel(channel_id)
            if channel_id
            else None
        )

        if channel is None:
            warnings.append(f"{label}: channel missing")
            continue

        missing = _onboarding_missing_permissions(
            channel, interaction.guild
        )

        if missing:
            warnings.append(f"{label}: missing {', '.join(missing)}")

    embed.add_field(
        name="Health",
        value="\n".join(warnings) if warnings else "✅ Permissions look good",
        inline=False,
    )
    embed.add_field(
        name="Staff access",
        value=(
            "Staff need **Manage Threads** to see private threads. "
            "Admins/owner can always see them."
        ),
        inline=False,
    )

    await interaction.response.send_message(embed=embed, ephemeral=True)


@onboarding_group.command(
    name="backfill",
    description="Create threads for members who joined before onboarding.",
)
@app_commands.describe(
    scope="watchers = friend-ping users, all = every member, member = one user",
    member="Required when scope is member.",
    confirm="Required for scope=all.",
)
@app_commands.choices(
    scope=[
        app_commands.Choice(
            name="watchers — only users with friend pings", value="watchers"
        ),
        app_commands.Choice(
            name="all — every non-bot member", value="all"
        ),
        app_commands.Choice(
            name="member — one specific member", value="member"
        ),
    ]
)
@app_commands.guild_only()
async def onboarding_backfill_command(
    interaction: discord.Interaction,
    scope: str = "watchers",
    member: discord.Member = None,
    confirm: bool = False,
):
    if await _setup_guard(interaction):
        return

    guild = interaction.guild
    config = get_guild_config(guild.id)

    if not config.onboarding_enabled:
        await interaction.response.send_message(
            "❌ Onboarding is disabled. Run `/setup onboarding enable` first.",
            ephemeral=True,
        )
        return

    if onboarding_threads.is_purge_running(guild.id):
        await interaction.response.send_message(
            "⏳ An onboarding purge is running in this server. Wait for it "
            "to finish first.",
            ephemeral=True,
        )
        return

    chat_channel = guild.get_channel(config.onboarding_chat_channel_id)
    announce_channel = guild.get_channel(
        config.onboarding_announce_channel_id
    )

    if chat_channel is None or announce_channel is None:
        await interaction.response.send_message(
            "❌ An onboarding parent channel is missing. Set `chat-channel` "
            "and `announce-channel` again.",
            ephemeral=True,
        )
        return

    for channel in (chat_channel, announce_channel):
        if not await _validate_onboarding_channel(interaction, channel):
            return

    if scope == "member" and member is None:
        await interaction.response.send_message(
            "❌ `member:@user` is required with `scope:member`.",
            ephemeral=True,
        )
        return

    if scope == "all" and not confirm:
        await interaction.response.send_message(
            "❌ `scope:all` creates threads for every member. "
            "Set `confirm:true` to continue.",
            ephemeral=True,
        )
        return

    if onboarding_backfill.is_backfill_running(guild.id):
        await interaction.response.send_message(
            "⏳ A backfill is already running in this server.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)

    result = await onboarding_backfill.prepare_backfill(
        guild, scope, member, config
    )

    if not result.selected and not result.remaining:
        if result.targets == 0:
            text = "ℹ️ No eligible members were found."
        else:
            text = (
                f"✅ All {result.already} eligible members already have "
                "their threads."
            )

        await interaction.followup.send(text, ephemeral=True)
        return

    if not result.selected:
        await interaction.followup.send(
            f"⚠️ The active-thread cap is too close; {result.remaining} "
            "members are pending. Threads archive after 3–7 days; run "
            "backfill again afterward.",
            ephemeral=True,
        )
        return

    started = onboarding_backfill.start_backfill(
        interaction.client,
        guild,
        config,
        result.selected,
        result.remaining,
        interaction.user,
    )

    if not started:
        await interaction.followup.send(
            "⏳ A backfill is already running in this server.",
            ephemeral=True,
        )
        return

    text = (
        f"🧵 Backfill started for **{len(result.selected)}** members.\n"
        f"New thread slots: **{result.needed}** "
        f"(headroom {result.headroom}).\n"
        f"Already ready: **{result.already}**"
    )

    if result.remaining:
        text += f"\nPending because of the cap: **{result.remaining}**"

    text += "\nProgress and the final summary will be sent by DM."
    await interaction.followup.send(text, ephemeral=True)


@onboarding_group.command(
    name="remove-members",
    description="Delete registered onboarding threads for up to 10 members.",
)
@app_commands.describe(
    member1="First member whose onboarding threads will be deleted.",
    member2="Optional 2nd member.",
    member3="Optional 3rd member.",
    member4="Optional 4th member.",
    member5="Optional 5th member.",
    member6="Optional 6th member.",
    member7="Optional 7th member.",
    member8="Optional 8th member.",
    member9="Optional 9th member.",
    member10="Optional 10th member.",
    confirm="Required: permanently deletes their onboarding threads.",
)
@app_commands.guild_only()
async def onboarding_remove_members(
    interaction: discord.Interaction,
    member1: discord.Member,
    member2: discord.Member = None,
    member3: discord.Member = None,
    member4: discord.Member = None,
    member5: discord.Member = None,
    member6: discord.Member = None,
    member7: discord.Member = None,
    member8: discord.Member = None,
    member9: discord.Member = None,
    member10: discord.Member = None,
    confirm: bool = False,
):
    if await _setup_guard(interaction):
        return

    if not confirm:
        await interaction.response.send_message(
            "❌ This permanently deletes the selected members' onboarding "
            "threads and messages. Set `confirm:true` to continue.",
            ephemeral=True,
        )
        return

    guild = interaction.guild

    if onboarding_threads.is_purge_running(guild.id):
        await interaction.response.send_message(
            "⏳ A server-wide onboarding purge is already running in this "
            "server.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)

    selected = [
        m
        for m in (
            member1,
            member2,
            member3,
            member4,
            member5,
            member6,
            member7,
            member8,
            member9,
            member10,
        )
        if m is not None
    ]

    result = await onboarding_threads.remove_members_onboarding_threads(
        interaction.client, guild, selected
    )

    lines = [
        f"🧹 Processed **{result.checked}** member(s).",
        f"• Members cleaned: **{result.cleaned_members}**",
        f"• Threads deleted: **{result.deleted_threads}**",
    ]

    if result.missing_threads:
        lines.append(
            f"• Threads already missing (DB cleaned): "
            f"**{result.missing_threads}**"
        )

    if result.not_found_members:
        lines.append(
            f"• Not registered in DB: **{result.not_found_members}**"
        )

    if result.failed_members:
        lines.append(
            f"• Failed (DB record kept for retry): "
            f"**{len(result.failed_members)}**"
        )

    await interaction.followup.send("\n".join(lines), ephemeral=True)


@onboarding_group.command(
    name="remove-all",
    description="Delete every registered onboarding thread in this server.",
)
@app_commands.describe(
    confirm="Required: permanently deletes all registered onboarding threads."
)
@app_commands.guild_only()
async def onboarding_remove_all(
    interaction: discord.Interaction,
    confirm: bool = False,
):
    if await _setup_guard(interaction):
        return

    if not confirm:
        await interaction.response.send_message(
            "❌ `remove-all` permanently deletes every registered onboarding "
            "thread in this server. Set `confirm:true` to continue.",
            ephemeral=True,
        )
        return

    guild = interaction.guild

    if onboarding_backfill.is_backfill_running(guild.id):
        await interaction.response.send_message(
            "⏳ An onboarding backfill is currently running in this server. "
            "Wait for it to finish first.",
            ephemeral=True,
        )
        return

    if onboarding_threads.is_purge_running(guild.id):
        await interaction.response.send_message(
            "⏳ An onboarding purge is already running in this server.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)

    rows = await list_onboarding_threads(guild.id)

    if not rows:
        await interaction.followup.send(
            "ℹ️ No registered onboarding threads were found in this server.",
            ephemeral=True,
        )
        return

    started = onboarding_threads.start_onboarding_purge(
        interaction.client, guild, rows, interaction.user
    )

    if not started:
        await interaction.followup.send(
            "⏳ An onboarding purge is already running in this server.",
            ephemeral=True,
        )
        return

    await interaction.followup.send(
        f"🧹 Onboarding purge started for **{len(rows)}** registered "
        "member(s).\n"
        "Onboarding is temporarily paused while the purge runs and will "
        "automatically restore its previous state when finished.\n"
        "Progress and the final summary will be sent by DM.",
        ephemeral=True,
    )


async def setup(bot):
    bot.tree.add_command(setup_group)