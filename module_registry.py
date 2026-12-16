"""Static module registry, presets, and validation for i-GENTIC.

Pure data: no discord, db, or state imports, so tests and the DB layer can
use it without pulling in the bot.
"""

from dataclasses import dataclass

PRESET_VERSION = 1

CORE_MODULE_ID = "core"

MODE_UNCONFIGURED = "unconfigured"
MODE_STUDY = "study"
MODE_COMMUNITY = "community"
MODE_HYBRID = "hybrid"
MODE_CUSTOM = "custom"

MODES = (
    MODE_UNCONFIGURED,
    MODE_STUDY,
    MODE_COMMUNITY,
    MODE_HYBRID,
    MODE_CUSTOM,
)

MODE_LABELS = {
    MODE_UNCONFIGURED: "Unconfigured — core commands only",
    MODE_STUDY: "Study — timers, stats, planner, AI, and onboarding",
    MODE_COMMUNITY: "Community — reminders and community modules",
    MODE_HYBRID: "Hybrid — study plus community modules",
    MODE_CUSTOM: "Custom — manual module toggles",
}


@dataclass(frozen=True)
class ModuleSpec:
    id: str
    name: str
    description: str
    category: str
    implemented: bool = True
    commands: tuple = ()
    admin_commands: tuple = ()
    pro_only: bool = False
    dependencies: tuple = ()

    @property
    def member_commands(self):
        """Commands a regular member may see and use."""
        admin = frozenset(self.admin_commands)
        return tuple(
            command for command in self.commands if command not in admin
        )

    @property
    def admin_only_commands(self):
        """Commands gated behind Manage Server or Administrator."""
        admin = frozenset(self.admin_commands)
        return tuple(
            command for command in self.commands if command in admin
        )


MODULE_SPECS = {
    CORE_MODULE_ID: ModuleSpec(
        id=CORE_MODULE_ID,
        name="Core",
        description="Help, module management, and server setup.",
        category="core",
        commands=(
            "/help",
            "/modules list",
            "/modules enable",
            "/modules disable",
            "/setup mode",
            "/setup show",
        ),
        admin_commands=(
            "/modules list",
            "/modules enable",
            "/modules disable",
            "/setup mode",
            "/setup show",
        ),
    ),
    "shared.reminders": ModuleSpec(
        id="shared.reminders",
        name="Reminders",
        description="Personal study timers and task reminder DMs.",
        category="shared",
        commands=("/remind add", "/remind at", "/remind list", "/remind cancel"),
    ),
    "shared.onboarding": ModuleSpec(
        id="shared.onboarding",
        name="Onboarding",
        description="Private per-member chat and announcement threads.",
        category="shared",
        commands=(
            "/setup onboarding chat-channel",
            "/setup onboarding announce-channel",
            "/setup onboarding enable",
            "/setup onboarding disable",
            "/setup onboarding status",
            "/setup onboarding backfill",
            "/setup onboarding remove-members",
            "/setup onboarding remove-all",
        ),
        admin_commands=(
            "/setup onboarding chat-channel",
            "/setup onboarding announce-channel",
            "/setup onboarding enable",
            "/setup onboarding disable",
            "/setup onboarding status",
            "/setup onboarding backfill",
            "/setup onboarding remove-members",
            "/setup onboarding remove-all",
        ),
    ),
    "study.voice": ModuleSpec(
        id="study.voice",
        name="Study Voice",
        description="Voice accountability timers, temp VCs, and friend pings.",
        category="study",
        commands=(
            "/setup study notification",
            "/setup study temp-hub",
            "/setup study ignored-vc",
            "/setup study presence-vc",
            "/setup study reminder-mode",
            "/study friend add",
            "/study friend remove",
            "/study friend list",
            "/study friend message",
        ),
        admin_commands=(
            "/setup study notification",
            "/setup study temp-hub",
            "/setup study ignored-vc",
            "/setup study presence-vc",
            "/setup study reminder-mode",
        ),
    ),
    "study.stats": ModuleSpec(
        id="study.stats",
        name="Study Stats",
        description="Verified study statistics and the server leaderboard.",
        category="study",
        commands=("/study stats", "/study leaderboard"),
    ),
    "study.planner": ModuleSpec(
        id="study.planner",
        name="Study Planner",
        description="Daily study plans, checklists, and task alerts.",
        category="study",
        commands=("/study plan",),
    ),
    "ai.chat": ModuleSpec(
        id="ai.chat",
        name="AI Chat",
        description="Gemini replies in configured channels and DMs.",
        category="ai",
        commands=("/ai reset", "/setup ai chat-channel"),
        admin_commands=("/setup ai chat-channel",),
    ),
    "ai.knowledge": ModuleSpec(
        id="ai.knowledge",
        name="Knowledge Base",
        description="Per-server documents and grounded question answering.",
        category="ai",
        commands=("/kb add", "/kb list", "/kb delete", "/kb clear", "/kb ask"),
        admin_commands=(
            "/kb add",
            "/kb list",
            "/kb delete",
            "/kb clear",
        ),
    ),
    "ai.memes": ModuleSpec(
        id="ai.memes",
        name="AI Memes",
        description="Server meme pools attached to AI replies.",
        category="ai",
        commands=(
            "/memes init",
            "/memes add",
            "/memes status",
            "/memes list",
            "/memes show",
            "/memes remove",
            "/memes clear",
            "/memes test",
        ),
        admin_commands=(
            "/memes init",
            "/memes add",
            "/memes status",
            "/memes list",
            "/memes show",
            "/memes remove",
            "/memes clear",
            "/memes test",
        ),
        dependencies=("ai.chat",),
    ),
    "community.welcome": ModuleSpec(
        id="community.welcome",
        name="Welcome",
        description="Join and leave messages.",
        category="community",
        implemented=False,
    ),
    "community.auto_roles": ModuleSpec(
        id="community.auto_roles",
        name="Auto Roles",
        description="Roles applied on join or by button.",
        category="community",
        implemented=False,
    ),
    "community.mod_logs": ModuleSpec(
        id="community.mod_logs",
        name="Mod Logs",
        description="Audit trail for moderation actions.",
        category="community",
        implemented=False,
    ),
    "community.embeds": ModuleSpec(
        id="community.embeds",
        name="Embeds",
        description="Saved and scheduled rich embeds.",
        category="community",
        implemented=False,
    ),
    "community.moderation": ModuleSpec(
        id="community.moderation",
        name="Moderation",
        description=(
            "Warnings, timeouts, purge, automod, and moderation log embeds."
        ),
        category="community",
        commands=(
            "/mod warn",
            "/mod warnings",
            "/mod clearwarns",
            "/mod timeout",
            "/mod untimeout",
            "/mod purge",
            "/mod logchannel",
            "/mod honeypot",
            "/mod automod",
        ),
        admin_commands=(
            "/mod warn",
            "/mod warnings",
            "/mod clearwarns",
            "/mod timeout",
            "/mod untimeout",
            "/mod purge",
            "/mod logchannel",
            "/mod honeypot",
            "/mod automod",
        ),
    ),
    "community.reaction_roles": ModuleSpec(
        id="community.reaction_roles",
        name="Reaction Roles",
        description="Role menus driven by reactions.",
        category="community",
        implemented=False,
    ),
    "community.levels": ModuleSpec(
        id="community.levels",
        name="Levels",
        description="Activity XP, rank cards, and level role rewards.",
        category="community",
        commands=(
            "/levels rank",
            "/levels leaderboard",
            "/levels announce channel",
            "/levels announce toggle",
            "/levels rewards add",
            "/levels rewards remove",
            "/levels rewards list",
            "/levels ignored add",
            "/levels ignored remove",
            "/levels ignored list",
            "/levels xp set",
            "/levels xp reset",
        ),
        admin_commands=(
            "/levels announce channel",
            "/levels announce toggle",
            "/levels rewards add",
            "/levels rewards remove",
            "/levels rewards list",
            "/levels ignored add",
            "/levels ignored remove",
            "/levels ignored list",
            "/levels xp set",
            "/levels xp reset",
        ),
    ),
    "community.custom_commands": ModuleSpec(
        id="community.custom_commands",
        name="Custom Commands",
        description="Server-defined text responses.",
        category="community",
        implemented=False,
    ),
    "community.giveaways": ModuleSpec(
        id="community.giveaways",
        name="Giveaways",
        description="Timed giveaways with entry buttons.",
        category="community",
        implemented=False,
    ),
    "community.polls": ModuleSpec(
        id="community.polls",
        name="Polls",
        description="Button and reaction polls.",
        category="community",
        implemented=False,
    ),
    "community.tickets": ModuleSpec(
        id="community.tickets",
        name="Tickets",
        description="Private support ticket channels.",
        category="community",
        implemented=False,
    ),
    "community.starboard": ModuleSpec(
        id="community.starboard",
        name="Starboard",
        description="Highlight highly reacted messages.",
        category="community",
        implemented=False,
    ),
    "community.birthdays": ModuleSpec(
        id="community.birthdays",
        name="Birthdays",
        description="Birthday tracking and announcements.",
        category="community",
        implemented=False,
    ),
    "community.economy": ModuleSpec(
        id="community.economy",
        name="Economy",
        description="Currency, shops, and rewards.",
        category="community",
        implemented=False,
    ),
    "community.achievements": ModuleSpec(
        id="community.achievements",
        name="Achievements",
        description="Badges and milestone rewards.",
        category="community",
        implemented=False,
    ),
    "community.invite_tracker": ModuleSpec(
        id="community.invite_tracker",
        name="Invite Tracker",
        description="Invite attribution and join sources.",
        category="community",
        implemented=False,
    ),
    "community.social_alerts": ModuleSpec(
        id="community.social_alerts",
        name="Social Alerts",
        description="YouTube, Twitch, and RSS notifications.",
        category="community",
        implemented=False,
    ),
    "community.stats_channels": ModuleSpec(
        id="community.stats_channels",
        name="Stats Channels",
        description="Live member and activity counters.",
        category="community",
        implemented=False,
    ),
    "community.automations": ModuleSpec(
        id="community.automations",
        name="Automations",
        description="Trigger and action rules.",
        category="community",
        implemented=False,
    ),
    "community.temp_voice": ModuleSpec(
        id="community.temp_voice",
        name="Temp Voice",
        description="Join-to-create voice channels.",
        category="community",
        implemented=False,
    ),
    "community.verification": ModuleSpec(
        id="community.verification",
        name="Verification",
        description="Join gates and verification prompts.",
        category="community",
        implemented=False,
    ),
}


STUDY_PRESET = frozenset(
    {
        "shared.reminders",
        "study.voice",
        "study.stats",
        "study.planner",
        "ai.chat",
        "ai.knowledge",
        "community.welcome",
        "community.auto_roles",
        "community.mod_logs",
        "community.embeds",
    }
)

COMMUNITY_PRESET = frozenset(
    {
        "shared.reminders",
        "community.welcome",
        "community.auto_roles",
        "community.mod_logs",
        "community.embeds",
        "community.levels",
        "community.moderation",
    }
)

HYBRID_PRESET = frozenset(STUDY_PRESET | COMMUNITY_PRESET)

PRESETS = {
    MODE_UNCONFIGURED: frozenset({CORE_MODULE_ID}),
    MODE_STUDY: STUDY_PRESET,
    MODE_COMMUNITY: COMMUNITY_PRESET,
    MODE_HYBRID: HYBRID_PRESET,
    MODE_CUSTOM: frozenset(),
}

LEGACY_SEED_MODULES = frozenset(STUDY_PRESET | {"shared.onboarding", "ai.memes"})


def implemented_modules():
    """Implemented specs in registry order."""
    return [spec for spec in MODULE_SPECS.values() if spec.implemented]


def implemented_module_ids():
    return frozenset(spec.id for spec in implemented_modules())


def enabled_modules_for_preset(mode):
    """Preset members that exist today; planned modules stay off until built."""
    if mode == MODE_CUSTOM:
        return frozenset({CORE_MODULE_ID})

    return frozenset(
        {CORE_MODULE_ID}
        | {module_id for module_id in PRESETS[mode] if module_id in implemented_module_ids()}
    )


def enabled_modules_for_legacy_seed():
    return frozenset(
        {CORE_MODULE_ID}
        | {
            module_id
            for module_id in LEGACY_SEED_MODULES
            if module_id in implemented_module_ids()
        }
    )


def dependency_closure(module_id):
    """The module plus every implemented dependency it needs."""
    if module_id not in MODULE_SPECS:
        raise KeyError(module_id)

    resolved = {module_id}
    pending = [module_id]

    while pending:
        current = MODULE_SPECS[pending.pop()]

        for dependency in current.dependencies:
            if dependency in resolved:
                continue

            if dependency not in MODULE_SPECS:
                raise ValueError(
                    f"{current.id} depends on unknown module {dependency}"
                )

            resolved.add(dependency)
            pending.append(dependency)

    return frozenset(resolved)


def dependent_closure(module_id):
    """The module plus every implemented module that depends on it."""
    resolved = {module_id}
    changed = True

    while changed:
        changed = False

        for spec in MODULE_SPECS.values():
            if spec.id in resolved:
                continue

            if any(dependency in resolved for dependency in spec.dependencies):
                resolved.add(spec.id)
                changed = True

    return frozenset(resolved)


def validate_registry():
    """Raise ValueError when the registry or presets are inconsistent."""
    if not MODULE_SPECS:
        raise ValueError("module registry is empty")

    if CORE_MODULE_ID not in MODULE_SPECS:
        raise ValueError("core module is missing")

    if not MODULE_SPECS[CORE_MODULE_ID].implemented:
        raise ValueError("core module must be implemented")

    if PRESET_VERSION < 1:
        raise ValueError("preset version must be positive")

    for module_id, spec in MODULE_SPECS.items():
        if spec.id != module_id:
            raise ValueError(f"module key {module_id} does not match {spec.id}")

        if not module_id or module_id != module_id.strip():
            raise ValueError(f"invalid module id: {module_id!r}")

        if len(set(spec.commands)) != len(spec.commands):
            raise ValueError(f"{module_id} has duplicate commands")

        if len(set(spec.admin_commands)) != len(spec.admin_commands):
            raise ValueError(f"{module_id} has duplicate admin commands")

        unknown_admin = set(spec.admin_commands) - set(spec.commands)
        if unknown_admin:
            raise ValueError(
                f"{module_id} marks unknown admin commands: "
                f"{sorted(unknown_admin)}"
            )

        if module_id == CORE_MODULE_ID and spec.pro_only:
            raise ValueError("core module cannot be Pro-only")

        for dependency in spec.dependencies:
            if dependency not in MODULE_SPECS:
                raise ValueError(
                    f"{module_id} depends on unknown module {dependency}"
                )

            if dependency == module_id:
                raise ValueError(f"{module_id} depends on itself")

        if spec.implemented:
            for dependency in spec.dependencies:
                if not MODULE_SPECS[dependency].implemented:
                    raise ValueError(
                        f"{module_id} depends on unimplemented {dependency}"
                    )

    for mode in MODES:
        if mode not in PRESETS:
            raise ValueError(f"preset missing for mode {mode}")

    for mode, preset in PRESETS.items():
        if mode == MODE_CUSTOM:
            if preset:
                raise ValueError("custom mode cannot define a preset")
            continue

        if CORE_MODULE_ID not in enabled_modules_for_preset(mode):
            raise ValueError(f"preset {mode} does not resolve the core module")

        for module_id in preset:
            if module_id not in MODULE_SPECS:
                raise ValueError(
                    f"preset {mode} references unknown module {module_id}"
                )

    if not LEGACY_SEED_MODULES <= set(MODULE_SPECS):
        raise ValueError("legacy seed references unknown modules")

    return True


validate_registry()
