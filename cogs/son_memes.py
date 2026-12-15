"""Per-guild SON meme pool management: the /son_pool command group."""

import asyncio
import logging
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from cogs.ai_chat import AI_ERROR_FALLBACK_TEXT
import modules_runtime
from son_meme_pools import (
    ALLOWED_EXTENSIONS,
    DEFAULT_ROOT,
    POOL_ERROR,
    POOL_NORMAL,
    clear_pool_files,
    count_pool_images,
    guild_pool_dir,
    init_guild_son_pools,
    list_pool_files,
    pick_error_son_meme,
    remove_pool_file,
    resolve_pool_file,
)

logger = logging.getLogger("i_GENTIC")

MAX_SON_MEME_BYTES = 8 * 1024 * 1024
LIST_LIMIT = 20
LIST_NAME_CHARS = 60
POOL_CHOICES = [
    app_commands.Choice(name=POOL_NORMAL, value=POOL_NORMAL),
    app_commands.Choice(name=POOL_ERROR, value=POOL_ERROR),
]


def _unique_destination(directory, filename):
    """Pick a non-colliding path, keeping the original extension."""
    name = Path(filename).name or "meme"
    stem = Path(name).stem or "meme"
    suffix = Path(name).suffix.lower()
    candidate = directory / f"{stem}{suffix}"
    counter = 1

    while candidate.exists():
        candidate = directory / f"{stem}_{counter}{suffix}"
        counter += 1

    return candidate


class SonMemeCog(commands.Cog):
    """Admin commands for this server's normal/error SON meme pools."""

    son_pool = app_commands.Group(
        name="memes",
        description="Manage this server's SON meme pools.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot):
        self.bot = bot

    async def _require_guild(self, interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ This command can only be used inside a server.",
                ephemeral=True,
            )
            return None

        if not modules_runtime.is_module_enabled(
            interaction.guild.id, "ai.memes"
        ):
            await modules_runtime.send_module_disabled(interaction, "ai.memes")
            return None

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "❌ You need the Manage Server permission to use this command.",
                ephemeral=True,
            )
            return None

        return interaction.guild.id

    @son_pool.command(
        name="init",
        description="Create the normal and error meme folders for this server.",
    )
    async def son_pool_init(self, interaction: discord.Interaction):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        normal_dir, error_dir = await asyncio.to_thread(
            init_guild_son_pools, guild_id, DEFAULT_ROOT
        )

        await interaction.response.send_message(
            "✅ SON meme pools ready.\n"
            f"• normal: `{normal_dir}`\n"
            f"• error: `{error_dir}`",
            ephemeral=True,
        )

    @son_pool.command(
        name="add",
        description="Upload an image into one of this server's meme pools.",
    )
    @app_commands.describe(
        pool="Which pool should receive the image?",
        image="Image file (.png, .jpg, .jpeg, .webp, .gif).",
    )
    @app_commands.choices(pool=POOL_CHOICES)
    async def son_pool_add(
        self,
        interaction: discord.Interaction,
        pool: str,
        image: discord.Attachment,
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        filename = Path(image.filename or "").name
        suffix = Path(filename).suffix.lower()

        if not filename or suffix not in ALLOWED_EXTENSIONS:
            await interaction.response.send_message(
                "❌ Only PNG, JPEG, WebP, and GIF images are allowed.",
                ephemeral=True,
            )
            return

        if image.size > MAX_SON_MEME_BYTES:
            await interaction.response.send_message(
                "❌ The image must be "
                f"{MAX_SON_MEME_BYTES // (1024 * 1024)} MB or smaller.",
                ephemeral=True,
            )
            return

        try:
            data = await image.read()
        except Exception as error:
            logger.warning("Could not read SON meme upload: %s", error)
            await interaction.response.send_message(
                "❌ Could not read the image.", ephemeral=True
            )
            return

        if not data or len(data) > MAX_SON_MEME_BYTES:
            await interaction.response.send_message(
                "❌ The image is empty or larger than the size limit.",
                ephemeral=True,
            )
            return

        destination_dir = guild_pool_dir(guild_id, pool, DEFAULT_ROOT)
        destination = _unique_destination(destination_dir, filename)

        try:
            await asyncio.to_thread(
                destination_dir.mkdir, parents=True, exist_ok=True
            )
            await asyncio.to_thread(destination.write_bytes, data)
        except OSError as error:
            logger.warning("Could not save SON meme %s: %s", destination, error)
            await interaction.response.send_message(
                "❌ Could not save the image.", ephemeral=True
            )
            return

        count = await asyncio.to_thread(
            count_pool_images, guild_id, pool, DEFAULT_ROOT
        )

        await interaction.response.send_message(
            f"✅ Saved `{destination.name}` to the **{pool}** pool. "
            f"This pool now has **{count}** image(s).",
            ephemeral=True,
        )

    @son_pool.command(
        name="status",
        description="Show this server's meme pool counts.",
    )
    async def son_pool_status(self, interaction: discord.Interaction):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        normal_count = await asyncio.to_thread(
            count_pool_images, guild_id, POOL_NORMAL, DEFAULT_ROOT
        )
        error_count = await asyncio.to_thread(
            count_pool_images, guild_id, POOL_ERROR, DEFAULT_ROOT
        )

        await interaction.response.send_message(
            "📊 **SON meme pools**\n"
            f"• normal: **{normal_count}** image(s) — 1 in 30 normal replies\n"
            f"• error: **{error_count}** image(s) — every error reply",
            ephemeral=True,
        )

    @son_pool.command(
        name="list",
        description="List files stored in one of this server's pools.",
    )
    @app_commands.describe(pool="Which pool to list.")
    @app_commands.choices(pool=POOL_CHOICES)
    async def son_pool_list(
        self, interaction: discord.Interaction, pool: str
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        files = await asyncio.to_thread(
            list_pool_files, guild_id, pool, DEFAULT_ROOT
        )

        if not files:
            await interaction.response.send_message(
                f"📭 The **{pool}** pool is empty.", ephemeral=True
            )
            return

        lines = "\n".join(
            f"• `{name[:LIST_NAME_CHARS]}`" for name in files[:LIST_LIMIT]
        )
        extra = ""

        if len(files) > LIST_LIMIT:
            extra = f"\n…and {len(files) - LIST_LIMIT} more file(s)."

        await interaction.response.send_message(
            f"📂 **{pool}** pool ({len(files)} file(s)):\n{lines}{extra}",
            ephemeral=True,
        )

    @son_pool.command(
        name="show",
        description="Preview one file from a pool.",
    )
    @app_commands.describe(
        pool="Which pool contains the file?",
        name="Exact filename shown by /son_pool list.",
    )
    @app_commands.choices(pool=POOL_CHOICES)
    async def son_pool_show(
        self,
        interaction: discord.Interaction,
        pool: str,
        name: str,
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        path = await asyncio.to_thread(
            resolve_pool_file, guild_id, pool, name, DEFAULT_ROOT
        )

        if path is None:
            await interaction.response.send_message(
                "❌ File not found (or invalid name). "
                "Use `/son_pool list` to see exact filenames.",
                ephemeral=True,
            )
            return

        try:
            file = discord.File(path)
        except (OSError, ValueError) as error:
            logger.warning("Could not open SON meme %s: %s", path, error)
            await interaction.response.send_message(
                "❌ Could not open the image.", ephemeral=True
            )
            return

        await interaction.response.send_message(
            f"🖼️ **{pool}** / `{path.name}`",
            file=file,
            ephemeral=True,
        )

    @son_pool.command(
        name="remove",
        description="Delete one file from a pool by its exact name.",
    )
    @app_commands.describe(
        pool="Which pool contains the file?",
        name="Exact filename shown by /son_pool list.",
    )
    @app_commands.choices(pool=POOL_CHOICES)
    async def son_pool_remove(
        self,
        interaction: discord.Interaction,
        pool: str,
        name: str,
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        removed = await asyncio.to_thread(
            remove_pool_file, guild_id, pool, name, DEFAULT_ROOT
        )

        if removed:
            message = (
                f"🗑️ Deleted `{Path(name).name}` from the **{pool}** pool."
            )
        else:
            message = (
                "❌ File not found (or invalid name). "
                "Use `/son_pool list` to see exact filenames."
            )

        await interaction.response.send_message(message, ephemeral=True)

    @son_pool.command(
        name="clear",
        description="Delete every file in one of this server's pools.",
    )
    @app_commands.describe(
        pool="Which pool to clear?",
        confirm="Set true to confirm deleting every file in the pool.",
    )
    @app_commands.choices(pool=POOL_CHOICES)
    async def son_pool_clear(
        self,
        interaction: discord.Interaction,
        pool: str,
        confirm: bool,
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        if not confirm:
            await interaction.response.send_message(
                "⚠️ Cancelled. The pool will not be cleared without "
                "`confirm:true`.",
                ephemeral=True,
            )
            return

        deleted = await asyncio.to_thread(
            clear_pool_files, guild_id, pool, DEFAULT_ROOT
        )

        await interaction.response.send_message(
            f"🗑️ Deleted **{deleted}** file(s) from the **{pool}** pool.",
            ephemeral=True,
        )

    @son_pool.command(
        name="test",
        description="Send a real-style AI error reply with the error-pool meme.",
    )
    async def son_pool_test(self, interaction: discord.Interaction):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        await interaction.response.defer(thinking=False)
        meme = await asyncio.to_thread(
            pick_error_son_meme, guild_id, DEFAULT_ROOT
        )

        try:
            await interaction.followup.send(
                AI_ERROR_FALLBACK_TEXT,
                file=meme,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            if meme is not None:
                meme.close()

            await interaction.followup.send(
                AI_ERROR_FALLBACK_TEXT,
                allowed_mentions=discord.AllowedMentions.none(),
            )


async def setup(bot):
    await bot.add_cog(SonMemeCog(bot))
