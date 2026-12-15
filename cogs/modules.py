"""Module management and dynamic help."""

import discord
from discord import app_commands
from discord.ext import commands

import module_registry as registry
import modules_runtime


def _mode_label(guild_id):
    mode = modules_runtime.get_guild_mode(guild_id)
    return registry.MODE_LABELS.get(mode, mode)


async def _module_autocomplete(interaction, current):
    guild = getattr(interaction, "guild", None)
    guild_id = guild.id if guild is not None else None
    enabled = modules_runtime.enabled_modules(guild_id) or frozenset()
    needle = (current or "").lower()
    choices = []

    for spec in registry.implemented_modules():
        if spec.id == registry.CORE_MODULE_ID:
            continue

        state_text = "on" if spec.id in enabled else "off"
        label = f"{spec.name} — {state_text} ({spec.id})"

        if needle and needle not in label.lower():
            continue

        choices.append(app_commands.Choice(name=label[:100], value=spec.id))

    return choices[:25]


class ModulesCog(commands.Cog):
    """Toggle feature modules and render the per-guild command list."""

    modules = app_commands.Group(
        name="modules",
        description="Enable or disable i-GENTIC feature modules.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot):
        self.bot = bot

    async def _require_manager(self, interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return False

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "❌ You need the Manage Server permission to use this command.",
                ephemeral=True,
            )
            return False

        return True

    @modules.command(
        name="list",
        description="List this server's feature modules and their state.",
    )
    async def modules_list(self, interaction: discord.Interaction):
        if not await self._require_manager(interaction):
            return

        guild_id = interaction.guild.id
        enabled = modules_runtime.enabled_modules(guild_id) or frozenset()

        embed = discord.Embed(
            title=f"🧩 Modules — {interaction.guild.name}",
            description=(
                f"**Mode:** {_mode_label(guild_id)}\n"
                "Toggle any module with `/modules enable` or "
                "`/modules disable`."
            ),
            color=discord.Color.blurple(),
        )

        for category, label in (
            ("shared", "Shared"),
            ("study", "Study"),
            ("ai", "AI"),
            ("community", "Community"),
        ):
            specs = [
                spec
                for spec in registry.implemented_modules()
                if spec.category == category
            ]

            if not specs:
                continue

            lines = [
                f"{'✅' if spec.id in enabled else '⬜'} **{spec.name}** — "
                f"`{spec.id}`"
                for spec in specs
            ]
            embed.add_field(name=label, value="\n".join(lines), inline=False)

        embed.set_footer(text="Planned modules appear once they ship.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @modules.command(
        name="enable",
        description="Enable a feature module on this server.",
    )
    @app_commands.describe(module="Module ID from /modules list.")
    @app_commands.autocomplete(module=_module_autocomplete)
    async def modules_enable(
        self, interaction: discord.Interaction, module: str
    ):
        if not await self._require_manager(interaction):
            return

        module_id = (module or "").strip().lower()
        spec = registry.MODULE_SPECS.get(module_id)

        if spec is None:
            await interaction.response.send_message(
                f"❌ Unknown module `{module_id}`. Run `/modules list`.",
                ephemeral=True,
            )
            return

        if not spec.implemented:
            await interaction.response.send_message(
                f"❌ **{spec.name}** is not available yet. It ships in a "
                "later update.",
                ephemeral=True,
            )
            return

        if modules_runtime.is_module_enabled(interaction.guild.id, module_id):
            await interaction.response.send_message(
                f"ℹ️ **{spec.name}** is already enabled.",
                ephemeral=True,
            )
            return

        enabled, _ = await modules_runtime.set_module_enabled(
            interaction.guild.id, module_id, True, interaction.user.id
        )
        names = [
            registry.MODULE_SPECS[value].name
            for value in sorted(enabled)
        ]
        text = f"✅ Enabled: {', '.join(names)}."

        if spec.dependencies:
            text += " Required dependencies were enabled too."

        text += "\nMode is now **custom**."
        await interaction.response.send_message(text, ephemeral=True)

    @modules.command(
        name="disable",
        description="Disable a feature module on this server.",
    )
    @app_commands.describe(module="Module ID from /modules list.")
    @app_commands.autocomplete(module=_module_autocomplete)
    async def modules_disable(
        self, interaction: discord.Interaction, module: str
    ):
        if not await self._require_manager(interaction):
            return

        module_id = (module or "").strip().lower()
        spec = registry.MODULE_SPECS.get(module_id)

        if spec is None:
            await interaction.response.send_message(
                f"❌ Unknown module `{module_id}`. Run `/modules list`.",
                ephemeral=True,
            )
            return

        if module_id == registry.CORE_MODULE_ID:
            await interaction.response.send_message(
                "❌ The core module cannot be disabled.",
                ephemeral=True,
            )
            return

        if not modules_runtime.is_module_enabled(interaction.guild.id, module_id):
            await interaction.response.send_message(
                f"ℹ️ **{spec.name}** is already disabled.",
                ephemeral=True,
            )
            return

        _, disabled = await modules_runtime.set_module_enabled(
            interaction.guild.id, module_id, False, interaction.user.id
        )
        names = [
            registry.MODULE_SPECS[value].name
            for value in sorted(disabled)
        ]
        await interaction.response.send_message(
            f"✅ Disabled: {', '.join(names)}.\n"
            "Stored data and history are kept. Mode is now **custom**.",
            ephemeral=True,
        )

    @app_commands.command(
        name="help",
        description="Show the commands available on this server.",
    )
    @app_commands.guild_only()
    async def help_command(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        enabled = modules_runtime.enabled_modules(guild_id) or frozenset()
        bot_name = self.bot.user.name if self.bot.user else "i-GENTIC"

        embed = discord.Embed(
            title=f"❓ {bot_name} — {interaction.guild.name}",
            description=f"**Mode:** {_mode_label(guild_id)}",
            color=discord.Color.blurple(),
        )

        for spec in registry.implemented_modules():
            if spec.id not in enabled:
                continue

            value = (
                "\n".join(f"`{command}`" for command in spec.commands)
                if spec.commands
                else "—"
            )
            embed.add_field(name=spec.name, value=value, inline=False)

        embed.set_footer(
            text="Admins can change this list with /modules enable|disable."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ModulesCog(bot))
