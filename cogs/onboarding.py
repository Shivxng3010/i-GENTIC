"""Onboarding cog: member join/leave lifecycle and read-only thread guard."""

import discord
from discord.ext import commands

import interaction_checks
import modules_runtime
import onboarding_threads

ONBOARDING_CHECK_KEY = "onboarding.readonly_announce_threads"


class OnboardingCog(commands.Cog):
    """Manage per-member private onboarding threads."""

    def __init__(self, bot):
        self.bot = bot
        interaction_checks.register_interaction_check(
            bot,
            ONBOARDING_CHECK_KEY,
            self.interaction_check,
            priority=10,
        )

    def cog_unload(self):
        interaction_checks.unregister_interaction_check(
            self.bot,
            ONBOARDING_CHECK_KEY,
            self.interaction_check,
        )

    async def interaction_check(
        self, interaction: discord.Interaction
    ) -> bool:
        if interaction.guild is None or interaction.channel_id is None:
            return True

        if await onboarding_threads.is_announce_thread(
            interaction.guild.id, interaction.channel_id
        ):
            await interaction.response.send_message(
                "❌ This announcement thread is read-only. Use your chat "
                "thread or a normal channel for commands.",
                ephemeral=True,
            )
            return False

        return True

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if member is None or getattr(member, "bot", False):
            return

        if not modules_runtime.is_module_enabled(
            member.guild.id, "shared.onboarding"
        ):
            return

        await onboarding_threads.ensure_onboarding_threads(self.bot, member)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        if member is None or getattr(member, "bot", False):
            return

        if not modules_runtime.is_module_enabled(
            member.guild.id, "shared.onboarding"
        ):
            return

        await onboarding_threads.archive_member_threads(self.bot, member)


async def setup(bot):
    await bot.add_cog(OnboardingCog(bot))