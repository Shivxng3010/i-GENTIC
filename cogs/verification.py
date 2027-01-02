"""Community verification: persistent Verify panels and manual overrides."""

import asyncio
import datetime
import functools
import hashlib
import hmac
import logging
import math
import secrets
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import db
import modules_runtime

logger = logging.getLogger("i_GENTIC.verification")

MODULE_ID = "community.verification"
AUTOROLES_MODULE_ID = "community.auto_roles"
MODERATION_MODULE_ID = "community.moderation"

MODE_LABELS = {
    "button": "Button (1-click)",
    "math": "Math challenge",
    "code": "Code challenge",
    "keyword": "Keyword",
}
DEFAULT_PANEL_TITLE = db.VERIFICATION_DEFAULT_PANEL_TITLE
DEFAULT_PANEL_DESCRIPTION = db.VERIFICATION_DEFAULT_PANEL_DESCRIPTION
DEFAULT_BUTTON_LABEL = db.VERIFICATION_DEFAULT_BUTTON_LABEL
MAX_ACCOUNT_AGE_DAYS = db.VERIFICATION_MIN_ACCOUNT_AGE_MAX_DAYS
MAX_ATTEMPTS_LIMIT = db.VERIFICATION_MAX_ATTEMPTS_MAX
MAX_COOLDOWN_SECONDS = db.VERIFICATION_COOLDOWN_MAX_SECONDS

CHALLENGE_TTL_SECONDS = 120
MAX_ACTIVE_CHALLENGES = 25000
MAX_ATTEMPT_ENTRIES = 50000
MAX_HOLD_ENTRIES = 50000
ATTEMPT_STATE_TTL_SECONDS = 86400
HOLD_LOG_DEDUP_SECONDS = 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6
KEYWORD_DIGEST_ITERATIONS = 60000
KEYWORD_MAX_LENGTH = 128
ANSWER_INPUT_MAX_LENGTH = 128
REASON_MAX_LENGTH = 500

MODAL_TITLE = "Server Verification"
MODAL_LABEL_MAX_LENGTH = 45
MODAL_PLACEHOLDER_MAX_LENGTH = 100
STAFF_PERMISSIONS = ("manage_guild", "manage_roles", "moderate_members")

PANEL_VIEW_PREFIX = "verification:panel:"
VERIFY_BUTTON_PREFIX = "verification:verify:"
PASS_AUDIT_REASON = "Verification passed"
APPROVE_AUDIT_REASON = "Manual verification"
UNVERIFY_AUDIT_REASON = "Manual unverification"
AUTOKICK_TIMEOUT_MIN = db.VERIFICATION_AUTOKICK_TIMEOUT_MIN_MINUTES
AUTOKICK_TIMEOUT_MAX = db.VERIFICATION_AUTOKICK_TIMEOUT_MAX_MINUTES
AUTOKICK_DEFAULT_TIMEOUT = db.VERIFICATION_AUTOKICK_DEFAULT_TIMEOUT_MINUTES
AUTOKICK_WARN_MAX = db.VERIFICATION_AUTOKICK_WARN_MAX_MINUTES
AUTOKICK_DEFAULT_WARN = db.VERIFICATION_AUTOKICK_DEFAULT_WARN_MINUTES
AUTOKICK_SWEEP_SECONDS = 60
AUTOKICK_BATCH_LIMIT = db.VERIFICATION_AUTOKICK_DEFAULT_BATCH_LIMIT
AUTOKICK_AUDIT_REASON = "Unverified auto-kick timeout"


def _has_permission(user, permission):
    permissions = getattr(user, "guild_permissions", None)
    return bool(
        getattr(permissions, "administrator", False)
        or getattr(permissions, permission, False)
    )


def _has_staff_permission(user):
    if _has_permission(user, "administrator"):
        return True
    permissions = getattr(user, "guild_permissions", None)
    return any(
        bool(getattr(permissions, permission, False))
        for permission in STAFF_PERMISSIONS
    )


async def _reply(interaction, text=None, *, embed=None, view=None):
    kwargs = {"embed": embed, "ephemeral": True}

    if view is not None:
        kwargs["view"] = view

    if interaction.response.is_done():
        return await interaction.followup.send(text, **kwargs)

    return await interaction.response.send_message(text, **kwargs)


def _config_required(callback):
    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        if not _has_permission(interaction.user, "manage_guild"):
            await _reply(
                interaction,
                "You need **Manage Server** to use this command.",
            )
            return None
        return await callback(self, interaction, *args, **kwargs)

    return wrapper


def _staff_required(callback):
    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        if not _has_staff_permission(interaction.user):
            await _reply(
                interaction,
                "You need **Manage Server**, **Manage Roles**, "
                "**Moderate Members**, or **Administrator** to use this "
                "command.",
            )
            return None
        return await callback(self, interaction, *args, **kwargs)

    return wrapper


def _get_guild_role(guild, role_id):
    if guild is None or role_id is None:
        return None

    getter = getattr(guild, "get_role", None)
    if callable(getter):
        role = getter(role_id)
        if role is not None:
            return role

    roles = getattr(guild, "roles", None)
    if isinstance(roles, dict):
        return roles.get(role_id)
    if roles:
        for role in roles:
            if getattr(role, "id", None) == role_id:
                return role
    return None


async def _fetch_fresh_guild_role(guild, role_id):
    if guild is None or role_id is None:
        return None

    fetcher = getattr(guild, "fetch_role", None)
    if callable(fetcher):
        try:
            return await fetcher(role_id)
        except discord.NotFound:
            return None
        except (discord.Forbidden, discord.HTTPException):
            pass

    return _get_guild_role(guild, role_id)


def _get_guild_channel(guild, channel_id):
    if guild is None or channel_id is None:
        return None

    getter = getattr(guild, "get_channel", None)
    if callable(getter):
        channel = getter(channel_id)
        if channel is not None:
            return channel
    return None


async def _fetch_fresh_guild_member(guild, user_id):
    if guild is None or user_id is None:
        return None

    fetcher = getattr(guild, "fetch_member", None)
    if callable(fetcher):
        try:
            member = await fetcher(user_id)
            if member is not None:
                return member
        except discord.NotFound:
            return None
        except (discord.Forbidden, discord.HTTPException):
            pass

    getter = getattr(guild, "get_member", None)
    if callable(getter):
        return getter(user_id)
    return None


def _user_has_role(member, role_id):
    if member is None or role_id is None:
        return False

    for role in getattr(member, "roles", None) or ():
        if getattr(role, "id", None) == role_id or role == role_id:
            return True
    return False


async def _member_add_role(member, role, *, reason):
    adder = getattr(member, "add_role", None)
    if callable(adder):
        return await adder(role, reason=reason)
    return await member.add_roles(role, reason=reason)


async def _member_remove_role(member, role, *, reason):
    remover = getattr(member, "remove_role", None)
    if callable(remover):
        return await remover(role, reason=reason)
    return await member.remove_roles(role, reason=reason)


def _role_is_default(guild, role):
    checker = getattr(role, "is_default", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            pass

    role_id = getattr(role, "id", None)
    guild_id = getattr(guild, "id", None)
    return role_id is not None and role_id == guild_id


def _bot_role_safety_error(guild, role, label="role"):
    if guild is None or role is None:
        return f"The {label} role no longer exists."

    me = getattr(guild, "me", None)
    if me is None:
        return (
            f"I could not resolve my server member, so I cannot manage the "
            f"{label} role."
        )

    permissions = getattr(me, "guild_permissions", None)
    if not getattr(permissions, "manage_roles", False):
        return f"I need **Manage Roles** to manage the {label} role."

    if _role_is_default(guild, role):
        return f"The {label} role cannot be @everyone."

    if getattr(role, "managed", False):
        return (
            f"The {label} role is managed by an integration and cannot be "
            "assigned or removed."
        )

    top_role = getattr(me, "top_role", None)
    if top_role is None:
        return f"I could not resolve my top role to manage the {label} role."

    if int(getattr(role, "position", 0) or 0) >= int(
        getattr(top_role, "position", 0) or 0
    ):
        return f"The {label} role must be below my top role."

    return None


def _actor_bypasses_hierarchy(guild, user):
    if user is None:
        return False
    if _has_permission(user, "administrator"):
        return True
    return getattr(user, "id", None) == getattr(guild, "owner_id", None)


def _invoker_role_hierarchy_error(guild, user, role, label="role"):
    if guild is None or role is None or user is None:
        return None

    if _actor_bypasses_hierarchy(guild, user):
        return None

    top_role = getattr(user, "top_role", None)
    if top_role is None:
        return f"I could not verify your top role against the {label} role."

    if int(getattr(role, "position", 0) or 0) >= int(
        getattr(top_role, "position", 0) or 0
    ):
        return f"The {label} role must be below your top role."

    return None


def _role_config_error(
    guild, actor, verified_role, unverified_role, *, check_actor=True
):
    if verified_role is None:
        return "The verified role no longer exists."

    if unverified_role is not None and getattr(
        verified_role, "id", None
    ) == getattr(unverified_role, "id", None):
        return "The verified role and unverified role must be different."

    for label, role in (
        ("verified", verified_role),
        ("unverified", unverified_role),
    ):
        if role is None:
            continue

        problem = _bot_role_safety_error(guild, role, label)
        if problem is not None:
            return problem

        if check_actor:
            problem = _invoker_role_hierarchy_error(
                guild, actor, role, label
            )
            if problem is not None:
                return problem

    return None


def _config_content_error(config):
    if config is None:
        return "Verification is not configured on this server."
    if config.mode not in db.VERIFICATION_MODES:
        return "Verification mode is invalid."
    if config.verified_role_id is None:
        return "The verified role is not configured."
    if (
        config.unverified_role_id is not None
        and config.unverified_role_id == config.verified_role_id
    ):
        return "The verified and unverified roles must be different."
    if config.mode == "keyword":
        if not _parse_keyword_digest(config.keyword_digest):
            return "Keyword verification is missing a valid keyword digest."
    return None


def _normalize_keyword(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.casefold()
    return " ".join(text.split())


def _make_keyword_digest(keyword):
    normalized = _normalize_keyword(keyword)
    if not normalized:
        raise ValueError("keyword cannot be empty")
    if len(normalized) > KEYWORD_MAX_LENGTH:
        raise ValueError(
            f"keyword must be {KEYWORD_MAX_LENGTH} characters or fewer"
        )

    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        normalized.encode("utf-8"),
        salt,
        KEYWORD_DIGEST_ITERATIONS,
    )
    return f"{salt.hex()}:{digest.hex()}"


def _parse_keyword_digest(digest):
    if not isinstance(digest, str) or ":" not in digest:
        return None

    parts = digest.split(":")
    if len(parts) != 2:
        return None

    salt_hex, digest_hex = parts
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return None

    if not salt or len(expected) != 32:
        return None
    return salt, expected


def _verify_keyword_digest(digest, answer):
    parsed = _parse_keyword_digest(digest)
    if parsed is None:
        return False

    salt, expected = parsed
    normalized = _normalize_keyword(answer)
    if not normalized or len(normalized) > KEYWORD_MAX_LENGTH:
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256",
        normalized.encode("utf-8"),
        salt,
        KEYWORD_DIGEST_ITERATIONS,
    )
    return hmac.compare_digest(actual, expected)


def _truncate_text(value, max_length):
    text = str(value or "").strip()
    if not text:
        return ""
    return text if len(text) <= max_length else text[:max_length]


def _clean_button_label(value):
    return (
        _truncate_text(value, db.VERIFICATION_BUTTON_LABEL_MAX_LENGTH)
        or DEFAULT_BUTTON_LABEL
    )


def _resolve_guild_channel(guild, bot, channel_id):
    channel = _get_guild_channel(guild, channel_id)
    if channel is not None:
        return channel

    if bot is None or channel_id is None:
        return None

    getter = getattr(bot, "get_channel", None)
    if callable(getter):
        try:
            return getter(channel_id)
        except Exception:
            return None
    return None


@dataclass
class VerificationChallenge:
    nonce: str
    mode: str
    expected: str
    created_at: float
    expires_at: float


@dataclass
class VerificationAttempts:
    failures: int = 0
    cooldown_until: float = 0.0
    updated_at: float = 0.0


def _member_account_age_days(member, now=None):
    created_at = getattr(member, "created_at", None)
    if not isinstance(created_at, datetime.datetime):
        return None

    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=datetime.timezone.utc)
    else:
        created_at = created_at.astimezone(datetime.timezone.utc)

    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    else:
        now = now.astimezone(datetime.timezone.utc)

    return max(0, int((now - created_at).total_seconds() // 86400))


def _account_age_hold(config, member, now=None):
    minimum = int(getattr(config, "min_account_age_days", 0) or 0)
    if minimum <= 0:
        return False, _member_account_age_days(member, now)
    actual = _member_account_age_days(member, now)
    return actual is None or actual < minimum, actual


def _format_autokick_duration(minutes):
    total = max(0, int(minutes or 0))
    if total == 0:
        return "Disabled"
    days, rem = divmod(total, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    return f"{' '.join(parts)} ({total} min)"


def _autokick_exempt_reason(guild, member, verify_config, autokick_config):
    if member is None:
        return "missing"
    if getattr(member, "bot", False):
        return "bot"
    if getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return "owner"
    if _has_permission(member, "administrator"):
        return "administrator"
    if verify_config is not None and _user_has_role(
        member, verify_config.verified_role_id
    ):
        return "verified"
    if (
        autokick_config is not None
        and autokick_config.exempt_role_id is not None
        and _user_has_role(member, autokick_config.exempt_role_id)
    ):
        return "exempt_role"
    return None


def _bot_kick_error(guild, member):
    if guild is None or member is None:
        return "The server or member could not be resolved."

    me = getattr(guild, "me", None)
    if me is None:
        return "I could not resolve my server member to kick members."

    permissions = getattr(me, "guild_permissions", None)
    if not getattr(permissions, "kick_members", False):
        return "I need **Kick Members** to auto-kick unverified members."

    if getattr(member, "id", None) == getattr(me, "id", None):
        return "I cannot kick myself."

    if getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return "I cannot kick the server owner."

    bot_top = getattr(me, "top_role", None)
    if bot_top is None:
        return "I could not resolve my top role."

    member_top = getattr(member, "top_role", None)
    if member_top is not None and int(
        getattr(member_top, "position", 0) or 0
    ) >= int(getattr(bot_top, "position", 0) or 0):
        return "The member's top role is at or above my top role."

    return None


def _verification_setup_hint(guild, verified_role_id, unverified_role_id):
    verified = _get_guild_role(guild, verified_role_id)
    verified_label = getattr(verified, "mention", "the verified role")
    unverified = _get_guild_role(guild, unverified_role_id)
    unverified_label = (
        getattr(unverified, "mention", "@Unverified")
        if unverified is not None
        else "@Unverified"
    )
    return (
        "Channel setup: deny View Channel for @everyone and "
        f"{unverified_label} on gated channels, allow {verified_label}, and "
        "keep the panel channel visible to unverified members."
    )


async def _verification_autorole_warning(guild, unverified_role_id):
    if unverified_role_id is None:
        return (
            "No unverified role is configured; verified members will only "
            "gain the verified role."
        )

    role = _get_guild_role(guild, unverified_role_id)
    role_label = getattr(role, "mention", f"<@&{unverified_role_id}>")

    try:
        module_enabled = modules_runtime.is_module_enabled(
            guild.id, AUTOROLES_MODULE_ID
        )
        enabled = await asyncio.to_thread(
            db.is_auto_roles_enabled, guild.id
        )
        entries = await asyncio.to_thread(
            db.get_auto_roles, guild.id, "human"
        )
    except Exception:
        logger.exception(
            "Could not read auto-role configuration for guild %s", guild.id
        )
        return (
            f"Could not verify Autoroles configuration for {role_label}; "
            "check `/autorole list`."
        )

    role_ids = {int(entry.role_id) for entry in entries}
    if (
        not module_enabled
        or not enabled
        or int(unverified_role_id) not in role_ids
    ):
        return (
            f"{role_label} is not assigned by Autoroles; configure "
            "`/autorole add` and `/autorole toggle` so new members receive it."
        )
    return None


def _resolve_cog(bot, explicit=None):
    if explicit is not None:
        return explicit
    if bot is None:
        return None
    getter = getattr(bot, "get_cog", None)
    if callable(getter):
        try:
            return getter("VerificationCog")
        except Exception:
            return None
    return None


class VerificationModal(discord.ui.Modal):
    """Single-field modal bound to one active verification nonce."""

    def __init__(
        self,
        cog,
        *,
        guild_id,
        user_id,
        nonce,
        mode,
        label,
        placeholder="",
    ):
        super().__init__(title=MODAL_TITLE, timeout=CHALLENGE_TTL_SECONDS)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.user_id = int(user_id)
        self.nonce = str(nonce)
        self.mode = str(mode)
        self.answer = discord.ui.TextInput(
            label=str(label)[:MODAL_LABEL_MAX_LENGTH],
            placeholder=str(placeholder)[:MODAL_PLACEHOLDER_MAX_LENGTH],
            required=True,
            max_length=ANSWER_INPUT_MAX_LENGTH,
        )
        self.add_item(self.answer)

    async def on_submit(self, interaction):
        cog = _resolve_cog(
            getattr(interaction, "client", None), self.cog
        )
        if cog is None:
            await _reply(
                interaction,
                "Verification is temporarily unavailable. Please try again.",
            )
            return

        await cog.handle_modal_submit(
            interaction,
            guild_id=self.guild_id,
            user_id=self.user_id,
            nonce=self.nonce,
            mode=self.mode,
            answer=str(self.answer.value),
        )


class VerificationPanelView(discord.ui.View):
    """Persistent per-guild Verify panel button."""

    def __init__(
        self,
        guild_id,
        *,
        button_label=DEFAULT_BUTTON_LABEL,
        bot=None,
        cog=None,
    ):
        super().__init__(timeout=None)
        self.guild_id = int(guild_id)
        self.bot = bot
        self.cog = cog
        self.custom_id = f"{PANEL_VIEW_PREFIX}{self.guild_id}"
        self.button_label = _clean_button_label(button_label)
        self.verify_button = discord.ui.Button(
            label=self.button_label,
            style=discord.ButtonStyle.primary,
            custom_id=f"{VERIFY_BUTTON_PREFIX}{self.guild_id}",
        )
        self.verify_button.callback = self._on_verify
        self.add_item(self.verify_button)

    async def _on_verify(self, interaction):
        cog = _resolve_cog(self.bot, self.cog)
        if cog is None:
            await _reply(
                interaction,
                "Verification is temporarily unavailable. Please try again.",
            )
            return
        await cog.handle_verify_click(interaction)


def _panel_view_cache(bot):
    if bot is None:
        return {}
    cache = getattr(bot, "_verification_panel_views", None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            setattr(bot, "_verification_panel_views", cache)
        except Exception:
            return {}
    return cache


def _store_panel_view(bot, view):
    if bot is None:
        return view

    cache = _panel_view_cache(bot)
    guild_id = view.guild_id
    existing = cache.get(guild_id)

    if existing is view:
        return view

    if existing is not None:
        remover = getattr(bot, "remove_view", None)
        if callable(remover):
            try:
                remover(existing)
            except Exception:
                logger.warning(
                    "Could not remove old verification panel view for guild %s",
                    guild_id,
                )

    adder = getattr(bot, "add_view", None)
    if callable(adder):
        adder(view)
    cache[guild_id] = view
    return view


def register_verification_panel_view(bot, config, *, cog=None):
    """Create or reuse the cached persistent view for one guild."""
    guild_id = int(config.guild_id)
    label = _clean_button_label(config.button_label)
    cache = _panel_view_cache(bot)
    existing = cache.get(guild_id)

    if (
        existing is not None
        and getattr(existing, "button_label", None) == label
        and getattr(existing, "guild_id", None) == guild_id
    ):
        if cog is not None:
            existing.cog = cog
        return existing

    view = VerificationPanelView(
        guild_id,
        button_label=label,
        bot=bot,
        cog=cog or _resolve_cog(bot),
    )
    return _store_panel_view(bot, view)


async def register_verification_views(bot):
    """Re-register persistent Verify panel views after startup."""
    if bot is None:
        return 0

    configs = await asyncio.to_thread(db.list_verification_panel_configs)
    registered = 0
    cog = _resolve_cog(bot)

    for config in configs:
        if config.panel_message_id is None:
            continue
        try:
            view = register_verification_panel_view(
                bot, config, cog=cog
            )
            if view is not None:
                registered += 1
        except Exception:
            logger.exception(
                "Could not restore verification panel view for guild %s",
                config.guild_id,
            )
    return registered


class VerificationCog(commands.Cog):
    """Persistent Verify panel, challenges, and manual verification staff tools."""

    verify_group = app_commands.Group(
        name="verify",
        description="Configure verification and manage member verification.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot
        self._challenges = OrderedDict()
        self._attempts = OrderedDict()
        self._hold_logged = OrderedDict()

    async def cog_load(self):
        if not self.autokick_sweep.is_running():
            self.autokick_sweep.start()

    async def cog_unload(self):
        if self.autokick_sweep.is_running():
            self.autokick_sweep.cancel()
        self._challenges.clear()
        self._attempts.clear()
        self._hold_logged.clear()

    @staticmethod
    def _state_key(guild_id, user_id):
        return (int(guild_id), int(user_id))

    def _prune_challenges(self, now):
        expired = [
            key
            for key, challenge in self._challenges.items()
            if challenge.expires_at <= now
        ]
        for key in expired:
            self._challenges.pop(key, None)

    def _store_challenge(self, guild_id, user_id, challenge):
        now = challenge.created_at
        self._prune_challenges(now)
        key = self._state_key(guild_id, user_id)
        self._challenges.pop(key, None)
        self._challenges[key] = challenge
        while len(self._challenges) > MAX_ACTIVE_CHALLENGES:
            self._challenges.popitem(last=False)

    def _create_challenge(self, guild_id, user_id, mode):
        now = time.monotonic()
        nonce = secrets.token_urlsafe(24)
        expected = ""

        if mode == "math":
            left = secrets.randbelow(19) + 1
            right = secrets.randbelow(19) + 1
            expected = str(left + right)
            label = f"Solve: {left} + {right}"
            placeholder = "Type the number"
        elif mode == "code":
            expected = "".join(
                secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH)
            )
            label = f"Enter code: {expected}"
            placeholder = "Type the code above"
        elif mode == "keyword":
            label = "Enter rules keyword"
            placeholder = "Type the keyword"
        else:
            raise ValueError("unsupported verification mode")

        challenge = VerificationChallenge(
            nonce=nonce,
            mode=mode,
            expected=expected,
            created_at=now,
            expires_at=now + CHALLENGE_TTL_SECONDS,
        )
        self._store_challenge(guild_id, user_id, challenge)
        return challenge, label[:MODAL_LABEL_MAX_LENGTH], placeholder

    def _discard_challenge_nonce(self, key, nonce):
        challenge = self._challenges.get(key)
        if challenge is not None and challenge.nonce == nonce:
            self._challenges.pop(key, None)

    def _prune_attempts(self, now):
        stale = [
            key
            for key, state in self._attempts.items()
            if now - state.updated_at > ATTEMPT_STATE_TTL_SECONDS
            and state.cooldown_until <= now
        ]
        for key in stale:
            self._attempts.pop(key, None)

    def _cooldown_remaining(self, key):
        now = time.monotonic()
        state = self._attempts.get(key)
        if state is None:
            return 0
        if state.cooldown_until > now:
            return max(1, math.ceil(state.cooldown_until - now))
        if state.cooldown_until:
            state.cooldown_until = 0.0
            state.failures = 0
            state.updated_at = now
        return 0

    def _record_failure(self, key, config):
        now = time.monotonic()
        self._prune_attempts(now)
        state = self._attempts.pop(key, None)

        if state is None or (
            state.cooldown_until and state.cooldown_until <= now
        ):
            state = VerificationAttempts()

        failures = state.failures + 1
        max_attempts = max(1, int(config.max_attempts or 1))
        cooldown_seconds = max(0, int(config.cooldown_seconds or 0))

        if failures >= max_attempts:
            state.failures = 0
            if cooldown_seconds > 0:
                state.cooldown_until = now + cooldown_seconds
                state.updated_at = now
                text = (
                    "Too many failed attempts. Try again in "
                    f"{cooldown_seconds} seconds."
                )
            else:
                state.cooldown_until = 0.0
                state.updated_at = now
                text = "Too many failed attempts. You can try again now."
        else:
            state.failures = failures
            state.cooldown_until = 0.0
            state.updated_at = now
            remaining = max_attempts - failures
            text = f"Attempts remaining: {remaining}."

        self._attempts[key] = state
        while len(self._attempts) > MAX_ATTEMPT_ENTRIES:
            self._attempts.popitem(last=False)
        return text

    def _clear_attempts(self, key):
        self._attempts.pop(key, None)

    def _clear_user_state(self, key):
        self._challenges.pop(key, None)
        self._attempts.pop(key, None)

    def _prune_hold_log(self, now):
        stale = [
            key
            for key, timestamp in self._hold_logged.items()
            if now - timestamp >= HOLD_LOG_DEDUP_SECONDS
        ]
        for key in stale:
            self._hold_logged.pop(key, None)

    def _claim_hold_log(self, key):
        now = time.monotonic()
        self._prune_hold_log(now)
        if key in self._hold_logged:
            return False
        self._hold_logged[key] = now
        while len(self._hold_logged) > MAX_HOLD_ENTRIES:
            self._hold_logged.popitem(last=False)
        return True

    @staticmethod
    def _challenge_answer_matches(challenge, config, answer):
        text = str(answer or "").strip()
        if challenge.mode == "math":
            return text == challenge.expected
        if challenge.mode == "code":
            return text.upper() == challenge.expected.upper()
        if challenge.mode == "keyword":
            return _verify_keyword_digest(config.keyword_digest, text)
        return False

    @staticmethod
    def _role_mention(guild, role_id, fallback="Not set"):
        if role_id is None:
            return fallback
        role = _get_guild_role(guild, role_id)
        if role is None:
            return f"`{role_id}` (deleted role)"
        return getattr(role, "mention", f"<@&{role_id}>")

    def _config_summary(self, guild, config):
        log_text = "Not set (falls back to /mod logchannel)"
        if config.log_channel_id is not None:
            log_text = (
                f"<#{config.log_channel_id}>"
                if _resolve_guild_channel(guild, self.bot, config.log_channel_id)
                is not None
                else f"`{config.log_channel_id}` (channel not cached)"
            )
        keyword_text = (
            "Configured (hashed, hidden)"
            if config.mode == "keyword"
            else "Not used"
        )
        return "\n".join(
            (
                f"**Status:** {'Enabled' if config.enabled else 'Disabled'}",
                f"**Mode:** {MODE_LABELS.get(config.mode, config.mode)}",
                "**Verified role:** "
                + self._role_mention(guild, config.verified_role_id),
                "**Unverified role:** "
                + self._role_mention(
                    guild, config.unverified_role_id, "Not set"
                ),
                f"**Log channel:** {log_text}",
                "**Minimum account age:** "
                f"{config.min_account_age_days} day(s)",
                f"**Max attempts:** {config.max_attempts}",
                f"**Cooldown:** {config.cooldown_seconds} second(s)",
                f"**Keyword:** {keyword_text}",
                f"**Panel title:** {config.panel_title}",
                f"**Panel description:** {config.panel_description}",
                f"**Button label:** {config.button_label}",
            )
        )

    async def _load_valid_config(
        self,
        guild,
        *,
        require_enabled=True,
        actor=None,
        enforce_actor=False,
    ):
        config = await asyncio.to_thread(db.get_verification_config, guild.id)
        if config is None:
            return None, None, None, (
                "Verification is not configured on this server."
            )
        if require_enabled and not config.enabled:
            return config, None, None, (
                "Verification is currently disabled on this server."
            )

        problem = _config_content_error(config)
        if problem is not None:
            return config, None, None, problem

        verified = await _fetch_fresh_guild_role(
            guild, config.verified_role_id
        )
        unverified = None
        if config.unverified_role_id is not None:
            unverified = await _fetch_fresh_guild_role(
                guild, config.unverified_role_id
            )
            if unverified is None:
                return config, verified, None, (
                    "The unverified role no longer exists."
                )

        problem = _role_config_error(
            guild,
            actor,
            verified,
            unverified,
            check_actor=enforce_actor,
        )
        if problem is not None:
            return config, verified, unverified, problem
        return config, verified, unverified, None

    async def _resolve_log_channel(self, guild, config):
        try:
            channel_id = config.log_channel_id
            if channel_id is None:
                if not modules_runtime.is_module_enabled(
                    guild.id, MODERATION_MODULE_ID
                ):
                    return None
                settings = await asyncio.to_thread(
                    db.get_mod_settings, guild.id
                )
                channel_id = getattr(settings, "mod_log_channel_id", None)
            if not channel_id:
                return None

            channel = _resolve_guild_channel(guild, self.bot, channel_id)
            if channel is not None:
                return channel

            fetcher = getattr(guild, "fetch_channel", None)
            if callable(fetcher):
                try:
                    return await fetcher(channel_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return None
            return None
        except Exception as error:
            logger.warning(
                "Could not resolve verification mod log channel for guild %s: %s",
                getattr(guild, "id", None),
                type(error).__name__,
            )
            return None

    async def _send_mod_log(self, guild, config, *, title, color, fields):
        try:
            channel = await self._resolve_log_channel(guild, config)
            if channel is None or not callable(getattr(channel, "send", None)):
                return False

            embed = discord.Embed(
                title=title,
                color=color,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            for name, value, inline in fields:
                embed.add_field(
                    name=str(name)[:256],
                    value=(str(value or "N/A"))[:1024],
                    inline=bool(inline),
                )
            await channel.send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except Exception as error:
            logger.warning(
                "Could not write verification mod log for guild %s: %s",
                getattr(guild, "id", None),
                type(error).__name__,
            )
            return False

    @staticmethod
    def _member_log_value(member):
        member_id = getattr(member, "id", None)
        return f"<@{member_id}> (`{member_id}`)"

    async def _flag_account_age_hold(
        self, guild, member, config, actual_days
    ):
        key = self._state_key(guild.id, member.id)
        if not self._claim_hold_log(key):
            return False

        age_text = (
            "Unknown"
            if actual_days is None
            else f"{actual_days} day(s)"
        )
        fields = [
            ("Member", self._member_log_value(member), False),
            ("Account age", age_text, True),
            (
                "Minimum age",
                f"{config.min_account_age_days} day(s)",
                True,
            ),
            (
                "Mode",
                MODE_LABELS.get(config.mode, config.mode),
                True,
            ),
        ]
        return await self._send_mod_log(
            guild,
            config,
            title="Verification held: account age",
            color=discord.Color.orange(),
            fields=fields,
        )

    @staticmethod
    def _role_error_detail(error):
        if isinstance(error, discord.Forbidden):
            return "I do not have permission to manage that role."
        if isinstance(error, discord.NotFound):
            return "The member or role no longer exists."
        if isinstance(error, discord.HTTPException):
            return "Discord returned an error while updating roles."
        return "Discord returned an unexpected error while updating roles."

    @classmethod
    def _role_change_error_text(cls, error, label):
        return f"{label}: {cls._role_error_detail(error)}"

    async def _apply_verified_roles(
        self,
        guild,
        member,
        config,
        verified_role,
        unverified_role,
        *,
        reason,
    ):
        notes = []
        verified_label = self._role_mention(
            guild, config.verified_role_id, "verified role"
        )
        unverified_label = self._role_mention(
            guild, config.unverified_role_id, "unverified role"
        )

        if _user_has_role(member, config.verified_role_id):
            notes.append(f"Verified role already held ({verified_label})")
        else:
            try:
                await _member_add_role(
                    member, verified_role, reason=reason
                )
            except Exception as error:
                logger.warning(
                    "Could not add verified role for member %s: %s",
                    getattr(member, "id", None),
                    type(error).__name__,
                )
                return (
                    "failed",
                    notes,
                    self._role_change_error_text(
                        error, "I could not grant the verified role"
                    ),
                )
            notes.append(f"Granted {verified_label}")

        if config.unverified_role_id is not None and _user_has_role(
            member, config.unverified_role_id
        ):
            try:
                await _member_remove_role(
                    member, unverified_role, reason=reason
                )
            except Exception as error:
                logger.warning(
                    "Could not remove unverified role for member %s: %s",
                    getattr(member, "id", None),
                    type(error).__name__,
                )
                return (
                    "partial",
                    notes,
                    self._role_change_error_text(
                        error, "I could not remove the unverified role"
                    ),
                )
            notes.append(f"Removed {unverified_label}")

        return "ok", notes, None

    async def _remove_verified_roles(
        self,
        guild,
        member,
        config,
        verified_role,
        unverified_role,
        *,
        reason,
    ):
        notes = []
        verified_label = self._role_mention(
            guild, config.verified_role_id, "verified role"
        )
        unverified_label = self._role_mention(
            guild, config.unverified_role_id, "unverified role"
        )
        had_verified = _user_has_role(member, config.verified_role_id)

        if had_verified:
            try:
                await _member_remove_role(
                    member, verified_role, reason=reason
                )
            except Exception as error:
                logger.warning(
                    "Could not remove verified role for member %s: %s",
                    getattr(member, "id", None),
                    type(error).__name__,
                )
                return (
                    "failed",
                    notes,
                    self._role_change_error_text(
                        error, "I could not remove the verified role"
                    ),
                )
            notes.append(f"Removed {verified_label}")
        else:
            notes.append("Verified role was not held")

        if (
            config.unverified_role_id is not None
            and unverified_role is not None
            and not _user_has_role(member, config.unverified_role_id)
        ):
            try:
                await _member_add_role(
                    member, unverified_role, reason=reason
                )
            except Exception as error:
                logger.warning(
                    "Could not restore unverified role for member %s: %s",
                    getattr(member, "id", None),
                    type(error).__name__,
                )
                prefix = (
                    "Verified role was removed, but"
                    if had_verified
                    else "Verified role was already absent, but"
                )
                return (
                    "partial",
                    notes,
                    f"{prefix} I could not restore the unverified role. "
                    + self._role_error_detail(error),
                )
            notes.append(f"Restored {unverified_label}")

        return "ok", notes, None

    async def _log_verification_result(
        self,
        guild,
        config,
        *,
        title,
        color,
        member_id,
        notes=None,
        mode=None,
        actor_id=None,
        reason=None,
    ):
        fields = [
            ("Member", f"<@{member_id}> (`{member_id}`)", False),
            (
                "Mode",
                MODE_LABELS.get(mode or config.mode, mode or config.mode),
                True,
            ),
        ]
        if actor_id is not None:
            fields.append(
                ("Moderator", f"<@{actor_id}> (`{actor_id}`)", True)
            )
        if notes:
            fields.append(
                (
                    "Role changes",
                    "\n".join(f"- {note}" for note in notes),
                    False,
                )
            )
        if reason:
            fields.append(("Reason", _truncate_text(reason, 1024), False))
        return await self._send_mod_log(
            guild, config, title=title, color=color, fields=fields
        )

    @staticmethod
    def _hold_reply_text(config, actual_days):
        minimum = int(config.min_account_age_days or 0)
        if actual_days is None:
            return (
                "Your account age could not be determined. Your account "
                f"must be at least {minimum} days old to verify."
            )
        return (
            "Your account is too new to verify yet. Your account must be "
            f"at least {minimum} days old (yours is {actual_days} days old)."
        )

    async def handle_verify_click(self, interaction):
        """Handle a click on a persistent Verify panel button."""
        guild = getattr(interaction, "guild", None)
        user = getattr(interaction, "user", None)
        if guild is None or user is None:
            await _reply(
                interaction,
                "Verification can only be used inside a server.",
            )
            return

        try:
            module_enabled = modules_runtime.is_module_enabled(
                guild.id, MODULE_ID
            )
        except Exception:
            logger.exception(
                "Verification module check failed for guild %s", guild.id
            )
            module_enabled = False
        if not module_enabled:
            await modules_runtime.send_module_disabled(
                interaction, MODULE_ID
            )
            return

        try:
            config, verified, unverified, problem = (
                await self._load_valid_config(guild, require_enabled=True)
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Verification is temporarily unavailable. Please try again.",
            )
            return

        if problem is not None:
            if config is None:
                text = "Verification is not configured on this server."
            elif not config.enabled:
                text = "Verification is currently disabled on this server."
            else:
                text = (
                    "Verification is not configured correctly right now: "
                    f"{problem}"
                )
            await _reply(interaction, text)
            return

        try:
            member = await _fetch_fresh_guild_member(guild, user.id)
        except Exception:
            member = None
        if member is None:
            await _reply(
                interaction,
                "I could not resolve your server membership. Please try again.",
            )
            return

        if _user_has_role(member, config.verified_role_id):
            await _reply(interaction, "You are already verified.")
            return

        key = self._state_key(guild.id, member.id)
        remaining = self._cooldown_remaining(key)
        if remaining > 0:
            await _reply(
                interaction,
                "You are on a verification cooldown. Try again in "
                f"{remaining} seconds.",
            )
            return

        held, actual_days = _account_age_hold(config, member)
        if held:
            await self._flag_account_age_hold(
                guild, member, config, actual_days
            )
            await _reply(
                interaction, self._hold_reply_text(config, actual_days)
            )
            return

        if config.mode == "button":
            await self._handle_button_click(
                interaction, guild, member, config
            )
            return

        try:
            challenge, label, placeholder = self._create_challenge(
                guild.id, member.id, config.mode
            )
        except ValueError:
            await _reply(
                interaction,
                "Verification mode is invalid. Please ask an admin to update "
                "`/verify config`.",
            )
            return

        modal = VerificationModal(
            self,
            guild_id=guild.id,
            user_id=member.id,
            nonce=challenge.nonce,
            mode=config.mode,
            label=label,
            placeholder=placeholder,
        )
        try:
            await interaction.response.send_modal(modal)
        except Exception as error:
            self._discard_challenge_nonce(key, challenge.nonce)
            logger.warning(
                "Could not open verification modal for guild %s: %s",
                guild.id,
                type(error).__name__,
            )

    async def _handle_button_click(
        self, interaction, guild, member, config
    ):
        key = self._state_key(guild.id, member.id)
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception as error:
            logger.warning(
                "Could not defer verification interaction for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            return

        try:
            fresh_member = await _fetch_fresh_guild_member(
                guild, member.id
            )
        except Exception:
            fresh_member = None
        if fresh_member is None:
            await interaction.followup.send(
                "I could not find your server membership. Please try again.",
                ephemeral=True,
            )
            return

        try:
            (
                current_config,
                verified,
                unverified,
                problem,
            ) = await self._load_valid_config(guild, require_enabled=True)
        except Exception:
            logger.exception(
                "Could not validate verification config for guild %s",
                guild.id,
            )
            await interaction.followup.send(
                "Verification is temporarily unavailable. Please try again.",
                ephemeral=True,
            )
            return

        if problem is not None:
            await interaction.followup.send(
                "Verification is not available right now: " f"{problem}",
                ephemeral=True,
            )
            return
        if current_config.mode != "button":
            await interaction.followup.send(
                "Verification settings changed. Please click Verify again.",
                ephemeral=True,
            )
            return
        if _user_has_role(fresh_member, current_config.verified_role_id):
            await interaction.followup.send(
                "You are already verified.", ephemeral=True
            )
            return

        held, actual_days = _account_age_hold(current_config, fresh_member)
        if held:
            await self._flag_account_age_hold(
                guild, fresh_member, current_config, actual_days
            )
            await interaction.followup.send(
                self._hold_reply_text(current_config, actual_days),
                ephemeral=True,
            )
            return

        status, notes, error = await self._apply_verified_roles(
            guild,
            fresh_member,
            current_config,
            verified,
            unverified,
            reason=PASS_AUDIT_REASON,
        )
        if status == "failed":
            await interaction.followup.send(
                f"Verification failed: {error}", ephemeral=True
            )
            return

        self._clear_user_state(key)
        await self._cancel_autokick_timer(guild.id, fresh_member.id)
        await self._log_verification_result(
            guild,
            current_config,
            title="Verification passed",
            color=discord.Color.green(),
            member_id=fresh_member.id,
            notes=notes,
            mode=current_config.mode,
        )
        if status == "partial":
            await interaction.followup.send(
                f"You are verified, but {error}", ephemeral=True
            )
            return
        await interaction.followup.send(
            "You are now verified.", ephemeral=True
        )

    async def handle_modal_submit(
        self,
        interaction,
        *,
        guild_id,
        user_id,
        nonce,
        mode,
        answer,
    ):
        """Validate and consume a challenge nonce, then apply roles."""
        guild = getattr(interaction, "guild", None)
        user = getattr(interaction, "user", None)
        if (
            guild is None
            or user is None
            or int(guild.id) != int(guild_id)
            or int(user.id) != int(user_id)
        ):
            await _reply(
                interaction,
                "This verification challenge is no longer valid. Please "
                "click Verify again.",
            )
            return

        try:
            module_enabled = modules_runtime.is_module_enabled(
                guild.id, MODULE_ID
            )
        except Exception:
            logger.exception(
                "Verification module check failed for guild %s", guild.id
            )
            module_enabled = False
        if not module_enabled:
            await modules_runtime.send_module_disabled(
                interaction, MODULE_ID
            )
            return

        try:
            config, verified, unverified, problem = (
                await self._load_valid_config(guild, require_enabled=True)
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Verification is temporarily unavailable. Please try again.",
            )
            return

        if problem is not None:
            if config is None:
                text = "Verification is not configured on this server."
            elif not config.enabled:
                text = "Verification is currently disabled on this server."
            else:
                text = (
                    "Verification is not configured correctly right now: "
                    f"{problem}"
                )
            await _reply(interaction, text)
            return

        key = self._state_key(guild.id, user.id)
        now = time.monotonic()
        challenge = self._challenges.get(key)
        nonce_matches = (
            challenge is not None
            and hmac.compare_digest(
                challenge.nonce.encode("utf-8"),
                str(nonce).encode("utf-8"),
            )
        )
        if not nonce_matches:
            await _reply(
                interaction,
                "This verification challenge is no longer active. Please "
                "click Verify again.",
            )
            return

        self._challenges.pop(key, None)
        if challenge.mode != mode or config.mode != mode:
            await _reply(
                interaction,
                "This verification challenge is no longer active. Please "
                "click Verify again.",
            )
            return

        if challenge.expires_at <= now:
            suffix = self._record_failure(key, config)
            await _reply(
                interaction,
                f"Your verification challenge expired. {suffix}",
            )
            return

        if not self._challenge_answer_matches(challenge, config, answer):
            suffix = self._record_failure(key, config)
            await _reply(interaction, f"Incorrect answer. {suffix}")
            return

        self._clear_attempts(key)
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception as error:
            logger.warning(
                "Could not defer verification modal for guild %s: %s",
                guild.id,
                type(error).__name__,
            )
            return

        try:
            member = await _fetch_fresh_guild_member(guild, user.id)
        except Exception:
            member = None
        if member is None:
            await interaction.followup.send(
                "I could not find your server membership. Please try again.",
                ephemeral=True,
            )
            return

        if _user_has_role(member, config.verified_role_id):
            await interaction.followup.send(
                "You are already verified.", ephemeral=True
            )
            return

        try:
            (
                current_config,
                verified,
                unverified,
                problem,
            ) = await self._load_valid_config(guild, require_enabled=True)
        except Exception:
            logger.exception(
                "Could not validate verification config for guild %s",
                guild.id,
            )
            await interaction.followup.send(
                "Verification is temporarily unavailable. Please try again.",
                ephemeral=True,
            )
            return

        if problem is not None:
            await interaction.followup.send(
                f"Verification is not available right now: {problem}",
                ephemeral=True,
            )
            return
        if current_config.mode != mode:
            await interaction.followup.send(
                "Verification settings changed. Please click Verify again.",
                ephemeral=True,
            )
            return
        if _user_has_role(member, current_config.verified_role_id):
            await interaction.followup.send(
                "You are already verified.", ephemeral=True
            )
            return

        held, actual_days = _account_age_hold(current_config, member)
        if held:
            await self._flag_account_age_hold(
                guild, member, current_config, actual_days
            )
            await interaction.followup.send(
                self._hold_reply_text(current_config, actual_days),
                ephemeral=True,
            )
            return

        status, notes, error = await self._apply_verified_roles(
            guild,
            member,
            current_config,
            verified,
            unverified,
            reason=PASS_AUDIT_REASON,
        )
        if status == "failed":
            await interaction.followup.send(
                f"Verification failed: {error}", ephemeral=True
            )
            return

        self._clear_user_state(key)
        await self._cancel_autokick_timer(guild.id, member.id)
        await self._log_verification_result(
            guild,
            current_config,
            title="Verification passed",
            color=discord.Color.green(),
            member_id=member.id,
            notes=notes,
            mode=current_config.mode,
        )
        if status == "partial":
            await interaction.followup.send(
                f"You are verified, but {error}", ephemeral=True
            )
            return
        await interaction.followup.send(
            "You are now verified.", ephemeral=True
        )

    @verify_group.command(
        name="config",
        description="Configure verification mode, roles, limits, and panel copy.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_config_required
    @app_commands.describe(
        mode="Verification challenge mode.",
        verified_role="Role granted after verification.",
        unverified_role="Role held before verification and restored on unverify.",
        log_channel="Dedicated verification log channel.",
        min_account_age_days="Minimum account age in days; 0 disables the hold.",
        max_attempts="Failed attempts allowed before a cooldown.",
        cooldown_seconds="Cooldown after too many failed attempts.",
        keyword="Keyword answer for keyword mode; stored as a salted hash.",
        panel_title="Title for the Verify panel embed.",
        panel_description="Description for the Verify panel embed.",
        button_label="Label for the Verify button.",
        enabled="Enable or disable verification.",
    )
    async def config(
        self,
        interaction: discord.Interaction,
        mode: Optional[Literal["button", "math", "code", "keyword"]] = None,
        verified_role: Optional[discord.Role] = None,
        unverified_role: Optional[discord.Role] = None,
        log_channel: Optional[discord.TextChannel] = None,
        min_account_age_days: Optional[
            app_commands.Range[int, 0, MAX_ACCOUNT_AGE_DAYS]
        ] = None,
        max_attempts: Optional[
            app_commands.Range[int, 1, MAX_ATTEMPTS_LIMIT]
        ] = None,
        cooldown_seconds: Optional[
            app_commands.Range[int, 0, MAX_COOLDOWN_SECONDS]
        ] = None,
        keyword: Optional[str] = None,
        panel_title: Optional[str] = None,
        panel_description: Optional[str] = None,
        button_label: Optional[str] = None,
        enabled: Optional[bool] = None,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None:
            await _reply(
                interaction,
                "Verification configuration can only be used in a server.",
            )
            return

        overrides_given = any(
            value is not None
            for value in (
                mode,
                verified_role,
                unverified_role,
                log_channel,
                min_account_age_days,
                max_attempts,
                cooldown_seconds,
                keyword,
                panel_title,
                panel_description,
                button_label,
                enabled,
            )
        )

        try:
            existing = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load verification configuration right now.",
            )
            return

        if existing is not None and not overrides_given:
            await _reply(
                interaction,
                "Current verification configuration:\n"
                + self._config_summary(guild, existing),
            )
            return

        if (
            log_channel is not None
            and getattr(getattr(log_channel, "guild", None), "id", guild.id)
            != guild.id
        ):
            await _reply(
                interaction, "That log channel belongs to another server."
            )
            return

        verified_role_id = (
            verified_role.id
            if verified_role is not None
            else (existing.verified_role_id if existing is not None else None)
        )
        if verified_role_id is None:
            await _reply(
                interaction,
                "Verification requires a verified role. Provide "
                "`verified_role` on the first configuration.",
            )
            return

        unverified_role_id = (
            unverified_role.id
            if unverified_role is not None
            else (
                existing.unverified_role_id if existing is not None else None
            )
        )
        if unverified_role_id == verified_role_id:
            await _reply(
                interaction,
                "The verified role and unverified role must be different.",
            )
            return

        try:
            verified_resolved = await _fetch_fresh_guild_role(
                guild, verified_role_id
            )
            unverified_resolved = None
            if unverified_role_id is not None:
                unverified_resolved = await _fetch_fresh_guild_role(
                    guild, unverified_role_id
                )
                if unverified_resolved is None:
                    await _reply(
                        interaction,
                        "The unverified role no longer exists.",
                    )
                    return
        except Exception:
            logger.exception(
                "Could not resolve verification roles for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not resolve verification roles right now.",
            )
            return

        if verified_resolved is None:
            await _reply(
                interaction, "The verified role no longer exists."
            )
            return

        problem = _role_config_error(
            guild,
            interaction.user,
            verified_resolved,
            unverified_resolved,
            check_actor=True,
        )
        if problem is not None:
            await _reply(
                interaction,
                f"Verification configuration rejected: {problem}",
            )
            return

        effective_mode = mode or (
            existing.mode if existing is not None else "button"
        )
        if effective_mode not in db.VERIFICATION_MODES:
            await _reply(
                interaction, "Mode must be button, math, code, or keyword."
            )
            return

        digest = None
        if effective_mode == "keyword":
            if keyword is not None:
                try:
                    digest = _make_keyword_digest(keyword)
                except ValueError as error:
                    await _reply(interaction, f"Keyword rejected: {error}.")
                    return
            elif existing is not None and existing.keyword_digest:
                digest = existing.keyword_digest
            else:
                await _reply(
                    interaction,
                    "Keyword mode requires a keyword. Provide `keyword` "
                    "when enabling keyword mode.",
                )
                return

        effective_enabled = (
            True
            if existing is None and enabled is None
            else (
                existing.enabled
                if existing is not None and enabled is None
                else bool(enabled)
            )
        )
        effective_min_days = (
            existing.min_account_age_days
            if existing is not None and min_account_age_days is None
            else (0 if min_account_age_days is None else int(min_account_age_days))
        )
        effective_attempts = (
            existing.max_attempts
            if existing is not None and max_attempts is None
            else (3 if max_attempts is None else int(max_attempts))
        )
        effective_cooldown = (
            existing.cooldown_seconds
            if existing is not None and cooldown_seconds is None
            else (60 if cooldown_seconds is None else int(cooldown_seconds))
        )
        effective_title = (
            existing.panel_title
            if existing is not None and panel_title is None
            else (
                panel_title
                if panel_title is not None
                else DEFAULT_PANEL_TITLE
            )
        )
        effective_description = (
            existing.panel_description
            if existing is not None and panel_description is None
            else (
                panel_description
                if panel_description is not None
                else DEFAULT_PANEL_DESCRIPTION
            )
        )
        effective_label = (
            existing.button_label
            if existing is not None and button_label is None
            else (
                button_label
                if button_label is not None
                else DEFAULT_BUTTON_LABEL
            )
        )
        effective_log_channel_id = (
            log_channel.id
            if log_channel is not None
            else (existing.log_channel_id if existing is not None else None)
        )

        try:
            updated = await asyncio.to_thread(
                db.upsert_verification_config,
                guild.id,
                enabled=effective_enabled,
                mode=effective_mode,
                verified_role_id=verified_role_id,
                unverified_role_id=unverified_role_id,
                log_channel_id=effective_log_channel_id,
                min_account_age_days=effective_min_days,
                max_attempts=effective_attempts,
                cooldown_seconds=effective_cooldown,
                keyword_digest=digest,
                panel_title=effective_title,
                panel_description=effective_description,
                button_label=effective_label,
            )
        except ValueError as error:
            await _reply(
                interaction,
                f"Could not save verification configuration: {error}.",
            )
            return
        except Exception:
            logger.exception(
                "Could not save verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not save verification configuration right now.",
            )
            return

        lines = [
            "Verification configuration saved.",
            self._config_summary(guild, updated),
            _verification_setup_hint(
                guild, verified_role_id, unverified_role_id
            ),
        ]
        try:
            autorole_warning = await _verification_autorole_warning(
                guild, unverified_role_id
            )
        except Exception:
            autorole_warning = (
                "Could not check Autoroles configuration; run "
                "`/autorole list`."
            )
        if autorole_warning:
            lines.append(f"Warning: {autorole_warning}")
        if updated.panel_message_id is not None:
            lines.append(
                "Run `/verify panel` to refresh the posted panel embed."
            )
        await _reply(interaction, "\n".join(lines))

    @verify_group.command(
        name="panel",
        description="Post or refresh the persistent Verify panel.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_config_required
    @app_commands.describe(
        channel="Text channel for the panel; defaults to this channel."
    )
    async def panel(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None:
            await _reply(
                interaction, "Verification panels can only be used in a server."
            )
            return

        try:
            config, _, _, problem = await self._load_valid_config(
                guild, require_enabled=False
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load verification configuration right now.",
            )
            return

        if config is None:
            await _reply(
                interaction,
                "Verification is not configured yet. Run `/verify config` "
                "first.",
            )
            return
        if problem is not None:
            await _reply(
                interaction,
                f"Cannot post the verification panel: {problem}",
            )
            return

        target = channel
        if target is None:
            current_channel = getattr(interaction, "channel", None)
            if callable(getattr(current_channel, "send", None)):
                target = current_channel
            else:
                target = _resolve_guild_channel(
                    guild, self.bot, config.channel_id
                )
        if target is None or not callable(getattr(target, "send", None)):
            await _reply(
                interaction,
                "I could not resolve a text channel for the panel.",
            )
            return

        target_guild = getattr(target, "guild", None)
        if (
            target_guild is not None
            and getattr(target_guild, "id", None) != guild.id
        ):
            await _reply(
                interaction, "That channel belongs to another server."
            )
            return

        embed = discord.Embed(
            title=config.panel_title,
            description=config.panel_description,
            color=discord.Color.blurple(),
        )

        try:
            view = register_verification_panel_view(
                self.bot, config, cog=self
            )
        except Exception:
            logger.exception(
                "Could not register verification panel view for guild %s",
                guild.id,
            )
            await _reply(
                interaction,
                "Could not register the persistent verification panel view.",
            )
            return

        message = None
        if (
            config.panel_message_id is not None
            and config.channel_id == getattr(target, "id", None)
            and callable(getattr(target, "fetch_message", None))
        ):
            try:
                message = await target.fetch_message(
                    config.panel_message_id
                )
            except discord.NotFound:
                message = None
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not fetch verification panel for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                await _reply(
                    interaction,
                    "I could not fetch the existing panel. Check my Read "
                    "Message History permission in that channel.",
                )
                return
            except Exception as error:
                logger.warning(
                    "Could not fetch verification panel for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                message = None

        action = "posted"
        if message is not None:
            try:
                await message.edit(embed=embed, view=view)
                action = "refreshed"
            except discord.NotFound:
                message = None
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not refresh verification panel for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                await _reply(
                    interaction,
                    "I could not refresh the existing panel. Check my Send "
                    "Messages and Embed Links permissions.",
                )
                return

        if message is None:
            try:
                message = await target.send(embed=embed, view=view)
            except (discord.Forbidden, discord.HTTPException) as error:
                logger.warning(
                    "Could not post verification panel for guild %s: %s",
                    guild.id,
                    type(error).__name__,
                )
                await _reply(
                    interaction,
                    "I could not post the verification panel. Check my Send "
                    "Messages and Embed Links permissions.",
                )
                return

        message_id = getattr(message, "id", None)
        if message_id is None:
            await _reply(
                interaction,
                "Discord did not return the posted verification panel message.",
            )
            return

        try:
            await asyncio.to_thread(
                db.set_verification_panel,
                guild.id,
                target.id,
                message_id,
            )
        except Exception:
            logger.exception(
                "Could not store verification panel message for guild %s",
                guild.id,
            )
            await _reply(
                interaction,
                "The panel was posted, but I could not save its message ID.",
            )
            return

        jump_url = getattr(message, "jump_url", None) or (
            f"https://discord.com/channels/{guild.id}/{target.id}/"
            f"{message_id}"
        )
        mention = getattr(target, "mention", f"<#{target.id}>")
        await _reply(
            interaction,
            f"Verification panel {action} in {mention}: {jump_url}",
        )

    @verify_group.command(
        name="approve",
        description="Manually verify a member and remove the unverified role.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_staff_required
    @app_commands.describe(
        member="Member to manually verify.",
        reason="Optional reason for the verification mod log.",
    )
    async def approve(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None or member is None:
            await _reply(
                interaction, "This command can only be used in a server."
            )
            return

        actor = interaction.user
        try:
            config, verified, unverified, problem = (
                await self._load_valid_config(
                    guild,
                    require_enabled=False,
                    actor=actor,
                    enforce_actor=True,
                )
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load verification configuration right now.",
            )
            return

        member_ref = getattr(
            member, "mention", f"<@{getattr(member, 'id', 'unknown')}>"
        )
        if config is None:
            await _reply(
                interaction,
                "Verification is not configured yet. Run `/verify config` "
                "first.",
            )
            return
        if problem is not None:
            await _reply(
                interaction, f"Could not verify {member_ref}: {problem}"
            )
            return

        try:
            fresh_member = await _fetch_fresh_guild_member(
                guild, member.id
            )
        except Exception:
            fresh_member = None
        if fresh_member is None:
            await _reply(
                interaction,
                "That member is no longer in the server.",
            )
            return

        try:
            (
                current_config,
                verified,
                unverified,
                problem,
            ) = await self._load_valid_config(
                guild,
                require_enabled=False,
                actor=actor,
                enforce_actor=True,
            )
        except Exception:
            logger.exception(
                "Could not validate verification roles for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not validate verification roles right now.",
            )
            return
        if problem is not None:
            await _reply(
                interaction, f"Could not verify {member_ref}: {problem}"
            )
            return

        status, notes, error = await self._apply_verified_roles(
            guild,
            fresh_member,
            current_config,
            verified,
            unverified,
            reason=APPROVE_AUDIT_REASON,
        )
        if status == "failed":
            await _reply(
                interaction, f"Could not verify {member_ref}: {error}"
            )
            return

        key = self._state_key(guild.id, fresh_member.id)
        self._clear_user_state(key)
        await self._cancel_autokick_timer(guild.id, fresh_member.id)
        reason_text = _truncate_text(reason, REASON_MAX_LENGTH) or None
        await self._log_verification_result(
            guild,
            current_config,
            title="Verification approved",
            color=discord.Color.green(),
            member_id=fresh_member.id,
            notes=notes,
            actor_id=getattr(actor, "id", None),
            reason=reason_text,
        )
        if status == "partial":
            await _reply(
                interaction,
                f"{member_ref} is verified, but {error}",
            )
            return
        await _reply(
            interaction, f"{member_ref} has been manually verified."
        )

    @verify_group.command(
        name="unverify",
        description="Remove verification and restore the unverified role.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_staff_required
    @app_commands.describe(
        member="Member to manually unverify.",
        reason="Optional reason for the verification mod log.",
    )
    async def unverify(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None or member is None:
            await _reply(
                interaction, "This command can only be used in a server."
            )
            return

        actor = interaction.user
        try:
            config, verified, unverified, problem = (
                await self._load_valid_config(
                    guild,
                    require_enabled=False,
                    actor=actor,
                    enforce_actor=True,
                )
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load verification configuration right now.",
            )
            return

        member_ref = getattr(
            member, "mention", f"<@{getattr(member, 'id', 'unknown')}>"
        )
        if config is None:
            await _reply(
                interaction,
                "Verification is not configured yet. Run `/verify config` "
                "first.",
            )
            return
        if problem is not None:
            await _reply(
                interaction, f"Could not unverify {member_ref}: {problem}"
            )
            return

        try:
            fresh_member = await _fetch_fresh_guild_member(
                guild, member.id
            )
        except Exception:
            fresh_member = None
        if fresh_member is None:
            await _reply(
                interaction, "That member is no longer in the server."
            )
            return

        try:
            (
                current_config,
                verified,
                unverified,
                problem,
            ) = await self._load_valid_config(
                guild,
                require_enabled=False,
                actor=actor,
                enforce_actor=True,
            )
        except Exception:
            logger.exception(
                "Could not validate verification roles for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not validate verification roles right now.",
            )
            return
        if problem is not None:
            await _reply(
                interaction, f"Could not unverify {member_ref}: {problem}"
            )
            return

        status, notes, error = await self._remove_verified_roles(
            guild,
            fresh_member,
            current_config,
            verified,
            unverified,
            reason=UNVERIFY_AUDIT_REASON,
        )
        if status == "failed":
            await _reply(
                interaction, f"Could not unverify {member_ref}: {error}"
            )
            return

        key = self._state_key(guild.id, fresh_member.id)
        self._clear_user_state(key)
        reason_text = _truncate_text(reason, REASON_MAX_LENGTH) or None
        log_notes = list(notes)
        if status == "partial":
            log_notes.append(f"Restore failed: {error}")
        await self._log_verification_result(
            guild,
            current_config,
            title="Verification removed",
            color=discord.Color.light_grey(),
            member_id=fresh_member.id,
            notes=log_notes,
            actor_id=getattr(actor, "id", None),
            reason=reason_text,
        )
        if status == "partial":
            await _reply(interaction, f"{member_ref}: {error}")
            return
        await _reply(
            interaction, f"{member_ref} is no longer verified."
        )

    @verify_group.command(
        name="reset",
        description="Clear a member's challenge, attempts, and cooldown.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_staff_required
    @app_commands.describe(
        member="Member whose verification state should be cleared."
    )
    async def reset(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None or member is None:
            await _reply(
                interaction, "This command can only be used in a server."
            )
            return

        key = self._state_key(guild.id, member.id)
        had_state = key in self._challenges or key in self._attempts
        self._clear_user_state(key)
        member_ref = getattr(
            member, "mention", f"<@{getattr(member, 'id', 'unknown')}>"
        )
        if had_state:
            await _reply(
                interaction,
                "Cleared the active verification challenge, attempts, and "
                f"cooldown for {member_ref}.",
            )
            return
        await _reply(
            interaction,
            f"No active verification challenge, attempts, or cooldown were "
            f"stored for {member_ref}.",
        )

    @staticmethod
    def _autokick_now():
        return time.time()

    async def _cancel_autokick_timer(self, guild_id, user_id):
        try:
            return await asyncio.to_thread(
                db.delete_verification_autokick_timer, guild_id, user_id
            )
        except Exception as error:
            logger.warning(
                "Could not cancel auto-kick timer for guild %s user %s: %s",
                guild_id,
                user_id,
                type(error).__name__,
            )
            return False

    def _autokick_summary(self, guild, config, pending_count):
        if config is None:
            return "\n".join(
                (
                    "**Status:** Disabled (not configured yet)",
                    "**Timeout:** "
                    + _format_autokick_duration(AUTOKICK_DEFAULT_TIMEOUT),
                    "**Warning DM:** Disabled",
                    "**Kick DM:** Enabled",
                    "**Exempt role:** Not set",
                    f"**Pending timers:** {pending_count}",
                )
            )

        warn_text = (
            f"{_format_autokick_duration(config.warn_before_minutes)} "
            "before kick"
            if config.warn_before_minutes > 0
            else "Disabled"
        )
        return "\n".join(
            (
                f"**Status:** {'Enabled' if config.enabled else 'Disabled'}",
                "**Timeout:** "
                + _format_autokick_duration(config.timeout_minutes),
                f"**Warning DM:** {warn_text}",
                "**Kick DM:** "
                + ("Enabled" if config.dm_on_kick else "Disabled"),
                "**Exempt role:** "
                + self._role_mention(guild, config.exempt_role_id, "Not set"),
                f"**Pending timers:** {pending_count}",
            )
        )

    async def _send_autokick_warning_dm(
        self, guild, member, verify_config, remaining_minutes
    ):
        guild_name = getattr(guild, "name", "this server")
        duration = _format_autokick_duration(remaining_minutes)
        panel_hint = (
            f" in <#{verify_config.channel_id}>"
            if verify_config is not None
            and verify_config.channel_id is not None
            else ""
        )
        message = (
            f"Reminder from **{guild_name}**: please complete server "
            f"verification{panel_hint} within **{duration}**, or you will "
            "be automatically removed for staying unverified."
        )
        try:
            await member.send(message)
            return True
        except Exception as error:
            logger.warning(
                "Could not send auto-kick warning DM to %s in guild %s: %s",
                getattr(member, "id", None),
                getattr(guild, "id", None),
                type(error).__name__,
            )
            return False

    async def _send_autokick_notice_dm(self, guild, member, timeout_minutes):
        guild_name = getattr(guild, "name", "this server")
        duration = _format_autokick_duration(timeout_minutes)
        message = (
            f"You have been removed from **{guild_name}** because you did "
            f"not complete verification within **{duration}**. You are "
            "welcome to rejoin and verify later."
        )
        try:
            await member.send(message)
            return True
        except Exception as error:
            logger.warning(
                "Could not send auto-kick notice DM to %s in guild %s: %s",
                getattr(member, "id", None),
                getattr(guild, "id", None),
                type(error).__name__,
            )
            return False

    async def run_autokick_sweep_once(self, now=None):
        """Process one bounded batch of due auto-kick warnings and kicks."""
        now_ts = self._autokick_now() if now is None else float(now)
        stats = {"warned": 0, "kicked": 0, "skipped": 0, "failed": 0}
        get_guild = getattr(self.bot, "get_guild", None)
        ready_check = getattr(self.bot, "is_ready", None)
        bot_ready = bool(ready_check()) if callable(ready_check) else True

        due_warnings = await asyncio.to_thread(
            db.list_due_verification_autokick_warnings,
            now_ts,
            AUTOKICK_BATCH_LIMIT,
        )
        for timer in due_warnings:
            guild = get_guild(timer.guild_id) if callable(get_guild) else None
            if guild is None:
                if bot_ready:
                    await self._cancel_autokick_timer(
                        timer.guild_id, timer.user_id
                    )
                stats["skipped"] += 1
                continue

            if not modules_runtime.is_module_enabled(guild.id, MODULE_ID):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            autokick_config = await asyncio.to_thread(
                db.get_verification_autokick_config, guild.id
            )
            verify_config = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
            if (
                autokick_config is None
                or not autokick_config.enabled
                or verify_config is None
                or not verify_config.enabled
                or verify_config.verified_role_id is None
            ):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            member = await _fetch_fresh_guild_member(guild, timer.user_id)
            if member is None or _autokick_exempt_reason(
                guild, member, verify_config, autokick_config
            ):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            claimed = await asyncio.to_thread(
                db.mark_verification_autokick_warned,
                timer.guild_id,
                timer.user_id,
                now_ts,
            )
            if not claimed:
                stats["skipped"] += 1
                continue

            remaining_minutes = max(
                1, math.ceil((timer.kick_at - now_ts) / 60.0)
            )
            await self._send_autokick_warning_dm(
                guild, member, verify_config, remaining_minutes
            )
            stats["warned"] += 1

        due_kicks = await asyncio.to_thread(
            db.list_due_verification_autokick_kicks,
            now_ts,
            AUTOKICK_BATCH_LIMIT,
        )
        for timer in due_kicks:
            guild = get_guild(timer.guild_id) if callable(get_guild) else None
            if guild is None:
                if bot_ready:
                    await self._cancel_autokick_timer(
                        timer.guild_id, timer.user_id
                    )
                stats["skipped"] += 1
                continue

            if not modules_runtime.is_module_enabled(guild.id, MODULE_ID):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            autokick_config = await asyncio.to_thread(
                db.get_verification_autokick_config, guild.id
            )
            verify_config = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
            if (
                autokick_config is None
                or not autokick_config.enabled
                or verify_config is None
                or not verify_config.enabled
                or verify_config.verified_role_id is None
            ):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            member = await _fetch_fresh_guild_member(guild, timer.user_id)
            if member is None or _autokick_exempt_reason(
                guild, member, verify_config, autokick_config
            ):
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                stats["skipped"] += 1
                continue

            kick_problem = _bot_kick_error(guild, member)
            if kick_problem is not None:
                await self._cancel_autokick_timer(
                    timer.guild_id, timer.user_id
                )
                await self._send_mod_log(
                    guild,
                    verify_config,
                    title="Verification auto-kick skipped",
                    color=discord.Color.orange(),
                    fields=[
                        ("Member", self._member_log_value(member), False),
                        ("Reason", kick_problem, False),
                    ],
                )
                stats["failed"] += 1
                continue

            claimed = await asyncio.to_thread(
                db.delete_verification_autokick_timer,
                timer.guild_id,
                timer.user_id,
            )
            if not claimed:
                stats["skipped"] += 1
                continue

            dm_sent = False
            if autokick_config.dm_on_kick:
                dm_sent = await self._send_autokick_notice_dm(
                    guild, member, autokick_config.timeout_minutes
                )

            try:
                await member.kick(reason=AUTOKICK_AUDIT_REASON)
            except discord.NotFound:
                stats["skipped"] += 1
                continue
            except Exception as error:
                logger.warning(
                    "Could not auto-kick member %s in guild %s: %s",
                    member.id,
                    guild.id,
                    type(error).__name__,
                )
                await self._send_mod_log(
                    guild,
                    verify_config,
                    title="Verification auto-kick failed",
                    color=discord.Color.red(),
                    fields=[
                        ("Member", self._member_log_value(member), False),
                        ("Error", type(error).__name__, True),
                    ],
                )
                stats["failed"] += 1
                continue

            self._clear_user_state(self._state_key(guild.id, member.id))
            await self._send_mod_log(
                guild,
                verify_config,
                title="Verification auto-kick",
                color=discord.Color.red(),
                fields=[
                    ("Member", self._member_log_value(member), False),
                    (
                        "Timeout",
                        _format_autokick_duration(
                            autokick_config.timeout_minutes
                        ),
                        True,
                    ),
                    (
                        "Warning DM",
                        "Sent" if timer.warned_at is not None else "Not sent",
                        True,
                    ),
                    (
                        "Kick DM",
                        "Sent"
                        if dm_sent
                        else (
                            "Disabled"
                            if not autokick_config.dm_on_kick
                            else "Failed"
                        ),
                        True,
                    ),
                    ("Reason", AUTOKICK_AUDIT_REASON, False),
                ],
            )
            stats["kicked"] += 1

        return stats

    @tasks.loop(seconds=AUTOKICK_SWEEP_SECONDS)
    async def autokick_sweep(self):
        try:
            await self.run_autokick_sweep_once()
        except Exception:
            logger.exception("Error during verification auto-kick sweep")

    @autokick_sweep.before_loop
    async def _before_autokick_sweep(self):
        waiter = getattr(self.bot, "wait_until_ready", None)
        if callable(waiter):
            try:
                await waiter()
            except RuntimeError:
                self.autokick_sweep.cancel()

    @commands.Cog.listener()
    async def on_member_join(self, member):
        guild = getattr(member, "guild", None)
        if guild is None or getattr(member, "bot", False):
            return

        try:
            if not modules_runtime.is_module_enabled(guild.id, MODULE_ID):
                return
            autokick_config = await asyncio.to_thread(
                db.get_verification_autokick_config, guild.id
            )
            if autokick_config is None or not autokick_config.enabled:
                return
            verify_config = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
            if (
                verify_config is None
                or not verify_config.enabled
                or verify_config.verified_role_id is None
            ):
                return
            if _autokick_exempt_reason(
                guild, member, verify_config, autokick_config
            ):
                return

            now_ts = self._autokick_now()
            kick_at = now_ts + (autokick_config.timeout_minutes * 60)
            warn_at = (
                kick_at - (autokick_config.warn_before_minutes * 60)
                if autokick_config.warn_before_minutes > 0
                else None
            )
            await asyncio.to_thread(
                db.upsert_verification_autokick_timer,
                guild.id,
                member.id,
                joined_at=now_ts,
                kick_at=kick_at,
                warn_at=warn_at,
            )
        except Exception:
            logger.exception(
                "Could not schedule auto-kick timer for member %s in guild %s",
                getattr(member, "id", None),
                getattr(guild, "id", None),
            )

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        guild = getattr(after, "guild", None)
        if guild is None or getattr(after, "bot", False):
            return

        before_ids = {
            getattr(role, "id", role)
            for role in (getattr(before, "roles", None) or ())
        }
        after_ids = {
            getattr(role, "id", role)
            for role in (getattr(after, "roles", None) or ())
        }
        if not (after_ids - before_ids):
            return

        try:
            timer = await asyncio.to_thread(
                db.get_verification_autokick_timer, guild.id, after.id
            )
            if timer is None:
                return
            verify_config = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
            autokick_config = await asyncio.to_thread(
                db.get_verification_autokick_config, guild.id
            )
            if _autokick_exempt_reason(
                guild, after, verify_config, autokick_config
            ):
                await self._cancel_autokick_timer(guild.id, after.id)
        except Exception:
            logger.exception(
                "Could not check auto-kick exemption for member %s in guild %s",
                getattr(after, "id", None),
                getattr(guild, "id", None),
            )

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        guild = getattr(member, "guild", None)
        if guild is None or getattr(member, "bot", False):
            return
        await self._cancel_autokick_timer(guild.id, member.id)

    @verify_group.command(
        name="autokick",
        description="Configure auto-kick timers for unverified new members.",
    )
    @modules_runtime.require_module(MODULE_ID)
    @_config_required
    @app_commands.describe(
        enabled="Enable or disable auto-kick for newly joining unverified members.",
        timeout_minutes="Minutes after joining before an unverified member is kicked.",
        warn_before_minutes="Minutes before kick to send a reminder DM; 0 disables.",
        dm_on_kick="Send a best-effort DM notice before kicking.",
        exempt_role="Role exempt from unverified auto-kick.",
        clear_exempt_role="Clear the saved exempt role.",
    )
    async def autokick(
        self,
        interaction: discord.Interaction,
        enabled: Optional[bool] = None,
        timeout_minutes: Optional[
            app_commands.Range[int, AUTOKICK_TIMEOUT_MIN, AUTOKICK_TIMEOUT_MAX]
        ] = None,
        warn_before_minutes: Optional[
            app_commands.Range[int, 0, AUTOKICK_WARN_MAX]
        ] = None,
        dm_on_kick: Optional[bool] = None,
        exempt_role: Optional[discord.Role] = None,
        clear_exempt_role: Optional[bool] = None,
    ):
        guild = getattr(interaction, "guild", None)
        if guild is None:
            await _reply(
                interaction,
                "Auto-kick configuration can only be used in a server.",
            )
            return

        overrides_given = any(
            value is not None
            for value in (
                enabled,
                timeout_minutes,
                warn_before_minutes,
                dm_on_kick,
                exempt_role,
                clear_exempt_role,
            )
        )

        try:
            existing = await asyncio.to_thread(
                db.get_verification_autokick_config, guild.id
            )
            pending_count = await asyncio.to_thread(
                db.count_verification_autokick_timers, guild.id
            )
        except Exception:
            logger.exception(
                "Could not load auto-kick config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load auto-kick configuration right now.",
            )
            return

        if not overrides_given:
            await _reply(
                interaction,
                "Current verification auto-kick configuration:\n"
                + self._autokick_summary(guild, existing, pending_count),
            )
            return

        if exempt_role is not None and clear_exempt_role:
            await _reply(
                interaction,
                "Provide either `exempt_role` or `clear_exempt_role`, not both.",
            )
            return

        if exempt_role is not None:
            if (
                getattr(getattr(exempt_role, "guild", None), "id", guild.id)
                != guild.id
            ):
                await _reply(
                    interaction,
                    "That exempt role belongs to another server.",
                )
                return
            if _role_is_default(guild, exempt_role):
                await _reply(
                    interaction, "The exempt role cannot be @everyone."
                )
                return

        effective_enabled = (
            bool(enabled)
            if enabled is not None
            else (existing.enabled if existing is not None else False)
        )
        effective_timeout = (
            int(timeout_minutes)
            if timeout_minutes is not None
            else (
                existing.timeout_minutes
                if existing is not None
                else AUTOKICK_DEFAULT_TIMEOUT
            )
        )
        effective_warn = (
            int(warn_before_minutes)
            if warn_before_minutes is not None
            else (
                existing.warn_before_minutes
                if existing is not None
                else AUTOKICK_DEFAULT_WARN
            )
        )
        effective_dm = (
            bool(dm_on_kick)
            if dm_on_kick is not None
            else (existing.dm_on_kick if existing is not None else True)
        )
        if clear_exempt_role:
            effective_exempt_role_id = None
        elif exempt_role is not None:
            effective_exempt_role_id = exempt_role.id
        else:
            effective_exempt_role_id = (
                existing.exempt_role_id if existing is not None else None
            )

        verify_config = None
        try:
            verify_config = await asyncio.to_thread(
                db.get_verification_config, guild.id
            )
        except Exception:
            logger.exception(
                "Could not load verification config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not load verification configuration right now.",
            )
            return

        if effective_enabled:
            if verify_config is None:
                await _reply(
                    interaction,
                    "Verification is not configured yet. Run `/verify config` "
                    "first before enabling auto-kick.",
                )
                return

            me = getattr(guild, "me", None)
            if me is None:
                await _reply(
                    interaction,
                    "Auto-kick configuration rejected: I could not resolve my "
                    "server member.",
                )
                return
            if not getattr(
                getattr(me, "guild_permissions", None), "kick_members", False
            ):
                await _reply(
                    interaction,
                    "Auto-kick configuration rejected: I need **Kick Members** "
                    "to enable auto-kick.",
                )
                return

        try:
            updated = await asyncio.to_thread(
                db.upsert_verification_autokick_config,
                guild.id,
                enabled=effective_enabled,
                timeout_minutes=effective_timeout,
                warn_before_minutes=effective_warn,
                dm_on_kick=effective_dm,
                exempt_role_id=effective_exempt_role_id,
            )
        except ValueError as error:
            await _reply(
                interaction,
                f"Could not save auto-kick configuration: {error}.",
            )
            return
        except Exception:
            logger.exception(
                "Could not save auto-kick config for guild %s", guild.id
            )
            await _reply(
                interaction,
                "Could not save auto-kick configuration right now.",
            )
            return

        cleared = 0
        if not updated.enabled:
            try:
                cleared = await asyncio.to_thread(
                    db.clear_guild_verification_autokick_timers, guild.id
                )
            except Exception:
                logger.exception(
                    "Could not clear pending auto-kick timers for guild %s",
                    guild.id,
                )
            pending_count = 0
        else:
            pending_count = await asyncio.to_thread(
                db.count_verification_autokick_timers, guild.id
            )

        lines = [
            "Verification auto-kick configuration saved.",
            self._autokick_summary(guild, updated, pending_count),
        ]
        if updated.enabled:
            lines.append(
                "Auto-kick applies only to newly joining unverified members; "
                "existing members are not affected."
            )
            if verify_config is not None and not verify_config.enabled:
                lines.append(
                    "Warning: Verification is currently disabled; auto-kick "
                    "timers will not schedule until verification is enabled."
                )
        elif cleared > 0:
            lines.append(f"Cleared {cleared} pending auto-kick timer(s).")

        await _reply(interaction, "\n".join(lines))


async def setup(bot):
    await bot.add_cog(VerificationCog(bot))
