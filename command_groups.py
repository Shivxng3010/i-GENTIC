"""Shared application-command groups.

These live outside the extension modules so every cog attaches its commands to
the same group object. discord.py re-executes extension modules on load, which
would otherwise create a second, orphaned group.
"""

from discord import app_commands

study_group = app_commands.Group(
    name="study",
    description="Study stats, leaderboard, plan, and VC friend pings.",
    guild_only=True,
)

study_friend_group = app_commands.Group(
    name="friend",
    description="Get pinged when a friend joins a study VC.",
    parent=study_group,
)


class InteractionContext:
    """Adapts an Interaction to the ctx-style helpers the cogs already use."""

    def __init__(self, interaction):
        self.interaction = interaction
        self.guild = interaction.guild
        self.author = interaction.user

    async def send(self, content=None, **kwargs):
        kwargs.setdefault("ephemeral", True)

        if self.interaction.response.is_done():
            return await self.interaction.followup.send(content, **kwargs)

        return await self.interaction.response.send_message(content, **kwargs)


def interaction_context(interaction):
    return InteractionContext(interaction)
