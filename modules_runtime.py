"""Module enablement guards, preset application, and disable hooks.

Enablement is cached per guild in ``state`` and invalidated by every DB write.
Hooks are strictly guild-scoped: disabling a module in one guild must never
touch another guild's timers, views, or histories.
"""

import logging

from discord import app_commands

import db
import module_registry as registry
import state

logger = logging.getLogger("i_GENTIC.modules")

_disable_hooks = {}


def register_disable_hook(module_id, hook):
    """Register an async hook called as hook(guild_id) after a disable."""
    _disable_hooks[module_id] = hook


def clear_disable_hooks():
    _disable_hooks.clear()


def enabled_modules(guild_id):
    """Enabled module IDs for a guild, or None when there is no guild."""
    if guild_id is None:
        return None

    cached = state.module_enabled_cache.get(guild_id)

    if cached is not None:
        return cached

    row = db.get_guild_module_state(guild_id)

    if row is None:
        enabled = frozenset({registry.CORE_MODULE_ID})
    else:
        stored = db.get_guild_modules(guild_id)
        enabled = frozenset(
            {registry.CORE_MODULE_ID}
            | {module_id for module_id, on in stored.items() if on}
        )

    state.module_enabled_cache[guild_id] = enabled
    return enabled


def is_module_enabled(guild_id, module_id):
    if module_id == registry.CORE_MODULE_ID:
        return True

    spec = registry.MODULE_SPECS.get(module_id)

    if spec is None or not spec.implemented:
        return False

    enabled = enabled_modules(guild_id)

    if enabled is None:
        return False

    return module_id in enabled


def get_guild_mode(guild_id):
    if guild_id is None:
        return registry.MODE_UNCONFIGURED

    cached = state.module_mode_cache.get(guild_id)

    if cached is not None:
        return cached

    row = db.get_guild_module_state(guild_id)
    mode = row.mode if row is not None else registry.MODE_UNCONFIGURED

    if mode not in registry.PRESETS:
        mode = registry.MODE_CUSTOM

    state.module_mode_cache[guild_id] = mode
    return mode


def seed_guild(guild_id, legacy=False, updated_by=None):
    """Create the module row once, using the legacy preset for operator guilds."""
    if db.get_guild_module_state(guild_id) is not None:
        return False

    if legacy:
        mode = registry.MODE_STUDY
        modules = registry.enabled_modules_for_legacy_seed()
    else:
        mode = registry.MODE_UNCONFIGURED
        modules = registry.enabled_modules_for_preset(mode)

    db.ensure_guild_module_state(
        guild_id,
        mode,
        modules,
        registry.PRESET_VERSION,
        updated_by,
    )
    return True


async def apply_mode(guild_id, mode, updated_by=None):
    """Switch presets, preserving all data. Returns (enabled, disabled)."""
    if mode not in registry.PRESETS:
        raise ValueError(f"unknown mode: {mode}")

    before = enabled_modules(guild_id) or frozenset({registry.CORE_MODULE_ID})

    if mode == registry.MODE_CUSTOM:
        target = frozenset(before)
    else:
        target = registry.enabled_modules_for_preset(mode)

    db.set_guild_mode(
        guild_id,
        mode,
        target,
        registry.PRESET_VERSION,
        updated_by,
    )
    state.module_enabled_cache[guild_id] = target
    state.module_mode_cache[guild_id] = mode

    enabled = frozenset(target - before)
    disabled = frozenset(before - target)
    await run_disable_hooks(guild_id, disabled)
    return enabled, disabled


async def set_module_enabled(guild_id, module_id, enabled, updated_by=None):
    """Toggle one module and move the guild to custom mode."""
    spec = registry.MODULE_SPECS.get(module_id)

    if spec is None:
        raise KeyError(module_id)

    if not spec.implemented:
        raise ValueError(f"module {module_id} is not implemented")

    if module_id == registry.CORE_MODULE_ID:
        raise ValueError("core cannot be toggled")

    before = enabled_modules(guild_id) or frozenset({registry.CORE_MODULE_ID})

    if enabled:
        target = frozenset(before | registry.dependency_closure(module_id))
    else:
        target = frozenset(
            before - registry.dependent_closure(module_id)
        )

    db.set_guild_mode(
        guild_id,
        registry.MODE_CUSTOM,
        target,
        registry.PRESET_VERSION,
        updated_by,
    )
    state.module_enabled_cache[guild_id] = target
    state.module_mode_cache[guild_id] = registry.MODE_CUSTOM

    enabled_ids = frozenset(target - before)
    disabled_ids = frozenset(before - target)
    await run_disable_hooks(guild_id, disabled_ids)
    return enabled_ids, disabled_ids


async def run_disable_hooks(guild_id, module_ids):
    for module_id in sorted(module_ids):
        hook = _disable_hooks.get(module_id)

        if hook is None:
            continue

        try:
            await hook(guild_id)
        except Exception:
            logger.exception(
                "Disable hook for %s failed in guild %s", module_id, guild_id
            )


async def send_module_disabled(interaction, module_id):
    spec = registry.MODULE_SPECS.get(module_id)
    label = spec.name if spec is not None else module_id
    text = (
        f"❌ **{label}** is disabled on this server. "
        "An admin can enable it with `/modules enable`."
    )

    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


def require_module(module_id):
    """Slash-command check that replies ephemerally when a module is off."""

    async def predicate(interaction):
        guild = getattr(interaction, "guild", None)

        if guild is None:
            return True

        if is_module_enabled(guild.id, module_id):
            return True

        await send_module_disabled(interaction, module_id)
        return False

    return app_commands.check(predicate)
