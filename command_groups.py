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

study_milestones_group = app_commands.Group(
    name="milestones",
    description="View and configure verified study hour role milestones.",
    parent=study_group,
)


def bind_group_commands(group, cog):
    """Bind the leaves of a shared group that are defined on ``cog``.

    Groups created inside a cog class are bound by ``CogMeta``, but a
    module-level group added with ``tree.add_command`` never passes through
    that machinery, so its callbacks keep ``binding = None`` and discord.py
    invokes them without ``self``. Several cogs share ``study_group``, so each
    cog binds only the leaves whose callback lives on its own class.
    """

    prefix = f"{type(cog).__qualname__}."
    bound = []

    for command in group.walk_commands():
        if not isinstance(command, app_commands.Command):
            continue

        callback = command.callback
        qualname = getattr(callback, "__qualname__", "")

        if qualname.startswith(prefix) and command.binding is not cog:
            command.binding = cog
            bound.append(command)

    return bound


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
