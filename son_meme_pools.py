"""Per-guild SON meme pools: normal (1-in-30) and error (always).

Each guild owns two folders under ``assets/son_memes/<guild_id>/``:
``normal/`` for occasional chat replies and ``error/`` for error replies.
Pickers never raise: a missing/empty pool or an unreadable file returns
``None`` so the caller can still send its message without an attachment.
"""

import logging
import random
from pathlib import Path

import discord

logger = logging.getLogger("i_GENTIC")

POOL_NORMAL = "normal"
POOL_ERROR = "error"
POOLS = (POOL_NORMAL, POOL_ERROR)
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_ROOT = "assets/son_memes"
_PROJECT_ROOT = Path(__file__).resolve().parent


def _resolve_root(root_dir):
    root = Path(root_dir)

    if root.is_absolute():
        return root

    return _PROJECT_ROOT / root


def guild_pool_dir(guild_id, pool, root_dir=DEFAULT_ROOT):
    """Return the folder for one guild and pool; reject unknown pools."""
    if pool not in POOLS:
        raise ValueError(f"Unknown SON meme pool: {pool!r}")

    return _resolve_root(root_dir) / str(int(guild_id)) / pool


def init_guild_son_pools(guild_id, root_dir=DEFAULT_ROOT):
    """Create both pool folders for a guild and return their paths."""
    normal_dir = guild_pool_dir(guild_id, POOL_NORMAL, root_dir)
    error_dir = guild_pool_dir(guild_id, POOL_ERROR, root_dir)
    normal_dir.mkdir(parents=True, exist_ok=True)
    error_dir.mkdir(parents=True, exist_ok=True)
    return normal_dir, error_dir


def _valid_images(pool_dir):
    """Sorted list of non-empty images with an allowed extension."""
    try:
        entries = sorted(pool_dir.iterdir(), key=lambda path: path.name)
    except OSError:
        return []

    images = []

    for path in entries:
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue

        try:
            if path.is_file() and path.stat().st_size > 0:
                images.append(path)
        except OSError:
            continue

    return images


def count_pool_images(guild_id, pool, root_dir=DEFAULT_ROOT):
    """Number of usable images in one guild pool (0 on any failure)."""
    if guild_id is None:
        return 0

    try:
        return len(_valid_images(guild_pool_dir(guild_id, pool, root_dir)))
    except (OSError, TypeError, ValueError):
        return 0


def _pick_from_pool(guild_id, pool, root_dir, rng):
    if guild_id is None:
        return None

    try:
        images = _valid_images(guild_pool_dir(guild_id, pool, root_dir))
    except (OSError, TypeError, ValueError) as error:
        logger.warning(
            "SON meme pool %s for guild %s unavailable: %s",
            pool,
            guild_id,
            error,
        )
        return None

    if not images:
        return None

    path = rng.choice(images)

    try:
        return discord.File(path)
    except (OSError, ValueError) as error:
        logger.warning("Could not open SON meme %s: %s", path, error)
        return None


def pick_normal_son_meme(
    guild_id,
    root_dir=DEFAULT_ROOT,
    odds=30,
    rng=None,
):
    """1-in-``odds`` chance of a file from the guild's ``normal`` pool."""
    if guild_id is None or odds <= 0:
        return None

    chooser = rng or random

    if chooser.randrange(odds) != 0:
        return None

    return _pick_from_pool(guild_id, POOL_NORMAL, root_dir, chooser)


def pick_error_son_meme(guild_id, root_dir=DEFAULT_ROOT, rng=None):
    """Always pick a file from the guild's ``error`` pool when available."""
    if guild_id is None:
        return None

    return _pick_from_pool(guild_id, POOL_ERROR, root_dir, rng or random)


def list_pool_files(guild_id, pool, root_dir=DEFAULT_ROOT):
    """Sorted filenames stored in one guild pool ([] on failure)."""
    if guild_id is None:
        return []

    try:
        pool_dir = guild_pool_dir(guild_id, pool, root_dir)
        entries = sorted(pool_dir.iterdir(), key=lambda path: path.name)
    except (OSError, TypeError, ValueError):
        return []

    files = []

    for path in entries:
        try:
            if path.is_file():
                files.append(path.name)
        except OSError:
            continue

    return files


def resolve_pool_file(guild_id, pool, name, root_dir=DEFAULT_ROOT):
    """Resolve one file inside a guild pool; reject traversal and misses."""
    if guild_id is None:
        return None

    requested = (name or "").strip()

    if not requested or Path(requested).name != requested:
        return None

    try:
        pool_dir = guild_pool_dir(guild_id, pool, root_dir).resolve()
        target = (pool_dir / requested).resolve()
    except (OSError, TypeError, ValueError):
        return None

    if target.parent != pool_dir or not target.is_file():
        return None

    return target


def remove_pool_file(guild_id, pool, name, root_dir=DEFAULT_ROOT):
    """Delete one file from a guild pool; reject paths and missing files."""
    target = resolve_pool_file(guild_id, pool, name, root_dir)

    if target is None:
        return False

    try:
        target.unlink()
        return True
    except OSError:
        return False


def clear_pool_files(guild_id, pool, root_dir=DEFAULT_ROOT):
    """Delete every regular file in one guild pool; return the count."""
    if guild_id is None:
        return 0

    deleted = 0

    for name in list_pool_files(guild_id, pool, root_dir):
        if remove_pool_file(guild_id, pool, name, root_dir):
            deleted += 1

    return deleted
