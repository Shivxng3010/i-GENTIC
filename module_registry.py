"""Static module registry, presets, and validation for i-GENTIC.

Pure data: no discord, db, or state imports, so tests and the DB layer can
use it without pulling in the bot.
"""

from dataclasses import dataclass, field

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
    MODE_UNCONFIGURED: "Unconfigured – core commands only",
    MODE_STUDY: "Study – timers, stats, planner, and AI",
    MODE_COMMUNITY: "Community – reminders and community modules",
    MODE_HYBRID: "Hybrid – study plus community modules",
    MODE_CUSTOM: "Custom – manual module toggles",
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
    emoji: str = "🧩"
    tagline: str = ""
    command_descriptions: dict = field(default_factory=dict)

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

    def description_for(self, command):
        """English help text for one registered command."""
        return self.command_descriptions.get(command, "").strip()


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
        emoji="🧭",
        tagline="Help, modules, and the essential server controls.",
        command_descriptions={
            "/help": "Show the commands available to you on this server",
            "/modules list": "List feature modules and whether they are enabled",
            "/modules enable": "Enable a feature module for this server",
            "/modules disable": "Disable a feature module while keeping its data",
            "/setup mode": "Choose the server's Study, Community, Hybrid, or Custom mode",
            "/setup show": "Review the current setup, plan, and AI usage",
        },
    ),
    "shared.reminders": ModuleSpec(
        id="shared.reminders",
        name="Reminders",
        description="Personal study timers and task reminder DMs.",
        category="shared",
        commands=("/remind add", "/remind at", "/remind list", "/remind cancel"),
        emoji="⏰",
        tagline="Personal reminders that keep study and tasks on track.",
        command_descriptions={
            "/remind add": "Create a personal reminder for later",
            "/remind at": "Schedule a reminder for a specific date and time",
            "/remind list": "List your pending reminders",
            "/remind cancel": "Cancel one of your pending reminders",
        },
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
        emoji="👋",
        tagline="Private onboarding chats and announcements for new members.",
        command_descriptions={
            "/setup onboarding chat-channel": "Set the parent channel for private member chats",
            "/setup onboarding announce-channel": "Set the parent channel for member announcements",
            "/setup onboarding enable": "Enable private onboarding threads for new members",
            "/setup onboarding disable": "Disable onboarding threads without deleting history",
            "/setup onboarding status": "Check onboarding configuration and thread health",
            "/setup onboarding backfill": "Create onboarding threads for existing members",
            "/setup onboarding remove-members": "Remove selected members' onboarding threads",
            "/setup onboarding remove-all": "Remove every onboarding thread for this server",
        },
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
        emoji="🎧",
        tagline="Voice accountability, temporary study rooms, and friend pings.",
        command_descriptions={
            "/setup study notification": "Set the channel for study session notifications",
            "/setup study temp-hub": "Set the voice hub that creates temporary study VCs",
            "/setup study ignored-vc": "Exclude a voice channel from study tracking",
            "/setup study presence-vc": "Track camera presence in a voice channel",
            "/setup study reminder-mode": "Choose how study reminders are delivered",
            "/study friend add": "Add a study friend for session ping messages",
            "/study friend remove": "Remove a study friend from your ping list",
            "/study friend list": "List your current study friends",
            "/study friend message": "Set the message used for study friend pings",
        },
    ),
    "study.stats": ModuleSpec(
        id="study.stats",
        name="Study Stats",
        description="Verified study statistics and the server leaderboard.",
        category="study",
        commands=(
            "/study stats",
            "/study leaderboard",
            "/study milestones list",
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        ),
        admin_commands=(
            "/study milestones add",
            "/study milestones remove",
            "/study milestones config",
        ),
        emoji="📊",
        tagline="Verified study statistics and server leaderboards.",
        command_descriptions={
            "/study stats": "View your verified study time and session stats",
            "/study leaderboard": "See this server's study time leaderboard",
            "/study milestones list": "View study milestones",
            "/study milestones add": "Add milestone role",
            "/study milestones remove": "Remove milestone",
            "/study milestones config": "Configure milestones",
        },
    ),
    "study.planner": ModuleSpec(
        id="study.planner",
        name="Study Planner",
        description="Daily study plans, checklists, and task alerts.",
        category="study",
        commands=("/study plan",),
        emoji="✅",
        tagline="Daily study plans, checklists, and task alerts.",
        command_descriptions={
            "/study plan": "Plan today's tasks and manage your study checklist",
        },
    ),
    "ai.chat": ModuleSpec(
        id="ai.chat",
        name="AI Chat",
        description="Gemini replies in configured channels and DMs.",
        category="ai",
        commands=("/ai reset", "/setup ai chat-channel"),
        admin_commands=("/setup ai chat-channel",),
        emoji="💬",
        tagline="Gemini-powered conversations in configured channels and DMs.",
        command_descriptions={
            "/ai reset": "Clear your AI chat history in this channel",
            "/setup ai chat-channel": "Choose which channels should answer with AI chat",
        },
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
        emoji="📚",
        tagline="Server documents with grounded, cited answers.",
        command_descriptions={
            "/kb add": "Add a document to this server's knowledge base",
            "/kb list": "List the documents stored in the knowledge base",
            "/kb delete": "Delete one document from the knowledge base",
            "/kb clear": "Clear every document from the knowledge base",
            "/kb ask": "Ask a question answered from the server knowledge base",
        },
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
        emoji="🖼️",
        tagline="Server meme pools attached to AI replies.",
        command_descriptions={
            "/memes init": "Create this server's normal and error meme pools",
            "/memes add": "Upload an image to one of the meme pools",
            "/memes status": "Check how many memes are in each pool",
            "/memes list": "List the files stored in a meme pool",
            "/memes show": "Show one meme from a pool by filename",
            "/memes remove": "Delete one meme from a pool",
            "/memes clear": "Delete every meme from a pool",
            "/memes test": "Send a test AI error reply with a meme",
        },
    ),
    "community.welcome": ModuleSpec(
        id="community.welcome",
        name="Welcome",
        description="Join and leave messages with text and embed templates.",
        category="community",
        commands=(
            "/welcome channel",
            "/welcome message",
            "/welcome embed",
            "/welcome toggle",
            "/welcome test",
            "/welcome show",
            "/welcome reset",
        ),
        admin_commands=(
            "/welcome channel",
            "/welcome message",
            "/welcome embed",
            "/welcome toggle",
            "/welcome test",
            "/welcome show",
            "/welcome reset",
        ),
        emoji="👋",
        tagline="Join and leave messages.",
        command_descriptions={
            "/welcome channel": "Set the message channel",
            "/welcome message": "Set the text template",
            "/welcome embed": "Set the embed template",
            "/welcome toggle": "Enable or disable messages",
            "/welcome test": "Send a test message",
            "/welcome show": "Show current settings",
            "/welcome reset": "Reset settings to defaults",
        },
    ),
    "community.auto_roles": ModuleSpec(
        id="community.auto_roles",
        name="Auto Roles",
        description="Assign roles automatically when members or bots join.",
        category="community",
        commands=(
            "/autorole add",
            "/autorole remove",
            "/autorole list",
            "/autorole toggle",
            "/autorole clear",
        ),
        admin_commands=(
            "/autorole add",
            "/autorole remove",
            "/autorole list",
            "/autorole toggle",
            "/autorole clear",
        ),
        emoji="🤖",
        tagline="Automatic role assignment on join.",
        command_descriptions={
            "/autorole add": "Add a role to assign on join (human or bot)",
            "/autorole remove": "Remove a role from auto-assign list",
            "/autorole list": "Show configured auto-roles",
            "/autorole toggle": "Enable or disable auto-roles",
            "/autorole clear": "Remove all auto-roles",
        },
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
        emoji="🛡️",
        tagline="Warnings, timeouts, purge, automod, and honeypot traps.",
        command_descriptions={
            "/mod warn": "Warn a member and record the reason",
            "/mod warnings": "Show a member's recent warnings",
            "/mod clearwarns": "Clear every warning for a member",
            "/mod timeout": "Temporarily time out a server member",
            "/mod untimeout": "Remove a member's timeout",
            "/mod purge": "Bulk delete recent messages in a channel",
            "/mod logchannel": "Set or clear the moderation log channel",
            "/mod honeypot": "Set or clear the anti-spam honeypot trap channel",
            "/mod automod": "View or update invite, link, spam, and timeout guards",
        },
    ),
    "community.reaction_roles": ModuleSpec(
        id="community.reaction_roles",
        name="Self Roles",
        description="Self-role panels with dropdowns, buttons, counts, /iam, and classic emoji reaction roles.",
        category="community",
        commands=(
            "/selfrole panel create",
            "/selfrole panel config",
            "/selfrole panel post",
            "/selfrole panel list",
            "/selfrole panel delete",
            "/selfrole menu add",
            "/selfrole menu edit",
            "/selfrole menu remove",
            "/selfrole menu reorder",
            "/selfrole option add",
            "/selfrole option edit",
            "/selfrole option remove",
            "/selfrole option reorder",
            "/reactionrole add",
            "/reactionrole remove",
            "/reactionrole list",
            "/iam",
        ),
        admin_commands=(
            "/selfrole panel create",
            "/selfrole panel config",
            "/selfrole panel post",
            "/selfrole panel list",
            "/selfrole panel delete",
            "/selfrole menu add",
            "/selfrole menu edit",
            "/selfrole menu remove",
            "/selfrole menu reorder",
            "/selfrole option add",
            "/selfrole option edit",
            "/selfrole option remove",
            "/selfrole option reorder",
            "/reactionrole add",
            "/reactionrole remove",
            "/reactionrole list",
        ),
        emoji="🎭",
        tagline="Self-role panels, /iam, and classic emoji reaction roles.",
        command_descriptions={
            "/selfrole panel create": "Create a panel",
            "/selfrole panel config": "Edit title, text, color, footer",
            "/selfrole panel post": "Post or refresh panel",
            "/selfrole panel list": "List server panels",
            "/selfrole panel delete": "Delete a panel",
            "/selfrole menu add": "Add dropdown/button menu",
            "/selfrole menu edit": "Edit placeholder, mode, display, counts",
            "/selfrole menu remove": "Remove a menu",
            "/selfrole menu reorder": "Reorder menus",
            "/selfrole option add": "Add a role option",
            "/selfrole option edit": "Edit label, emoji, text",
            "/selfrole option remove": "Remove an option",
            "/selfrole option reorder": "Reorder options",
            "/reactionrole add": "Bind message emoji to role",
            "/reactionrole remove": "Remove reaction role",
            "/reactionrole list": "List reaction roles",
            "/iam": "Toggle self-role",
        },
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
        emoji="🏆",
        tagline="Activity XP, rank cards, and level role rewards.",
        command_descriptions={
            "/levels rank": "View your level, XP, and leaderboard rank",
            "/levels leaderboard": "See this server's XP leaderboard",
            "/levels announce channel": "Set the channel for level-up announcements",
            "/levels announce toggle": "Turn level-up announcements on or off",
            "/levels rewards add": "Add a role reward for reaching a level",
            "/levels rewards remove": "Remove a level role reward",
            "/levels rewards list": "List configured level role rewards",
            "/levels ignored add": "Stop awarding XP in a channel",
            "/levels ignored remove": "Resume awarding XP in a channel",
            "/levels ignored list": "List channels that earn no XP",
            "/levels xp set": "Set a member's total XP",
            "/levels xp reset": "Reset a member's XP and level to zero",
        },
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
        description="Private support ticket channels and panel buttons.",
        category="community",
        commands=(
            "/ticket setup",
            "/ticket panel",
            "/ticket add",
            "/ticket remove",
            "/ticket rename",
            "/ticket transcript",
            "/ticket category add",
            "/ticket category list",
            "/ticket category remove",
            "/ticket category style",
            "/ticket blacklist add",
            "/ticket blacklist remove",
            "/ticket blacklist list",
            "/ticket customize",
            "/ticket autoclose",
            "/ticket stats",
            "/ticket triage",
            "/ticket snippet add",
            "/ticket snippet remove",
            "/ticket snippet list",
            "/ticket snippet send",
        ),
        admin_commands=(
            "/ticket setup",
            "/ticket panel",
            "/ticket add",
            "/ticket remove",
            "/ticket rename",
            "/ticket transcript",
            "/ticket category add",
            "/ticket category list",
            "/ticket category remove",
            "/ticket category style",
            "/ticket blacklist add",
            "/ticket blacklist remove",
            "/ticket blacklist list",
            "/ticket customize",
            "/ticket autoclose",
            "/ticket triage",
            "/ticket snippet add",
            "/ticket snippet remove",
        ),
        emoji="🎫",
        tagline="Private tickets with category panels and transcripts.",
        command_descriptions={
            "/ticket setup": "Configure the ticket category, support role, and log channel",
            "/ticket panel": "Post a persistent panel that opens support tickets",
            "/ticket add": "Add a member to the current ticket channel",
            "/ticket remove": "Remove a member from the current ticket channel",
            "/ticket rename": "Rename the current ticket channel",
            "/ticket transcript": "Export the current ticket channel as an HTML transcript",
            "/ticket category add": "Add a category option to a ticket panel",
            "/ticket category list": "List configured ticket panel categories",
            "/ticket category remove": "Remove a category option from a ticket panel",
            "/ticket category style": "Switch a ticket panel between button and dropdown",
            "/ticket blacklist add": "Blacklist a user from opening tickets",
            "/ticket blacklist remove": "Remove a user from the ticket blacklist",
            "/ticket blacklist list": "List users blacklisted from opening tickets",
            "/ticket customize": "Customize Pro ticket embeds, welcome text, footer, ratings",
            "/ticket autoclose": "Set Pro auto-close hours and optional warning window",
            "/ticket stats": "Show Pro ticket statistics and staff leaderboard",
            "/ticket triage": "Toggle Pro AI triage for new tickets",
            "/ticket snippet add": "Save or update a Pro staff ticket snippet",
            "/ticket snippet remove": "Delete a saved Pro staff ticket snippet",
            "/ticket snippet list": "List saved Pro staff ticket snippets",
            "/ticket snippet send": "Send a saved Pro snippet to this ticket",
        },
    ),
    "community.applications": ModuleSpec(
        id="community.applications",
        name="Applications",
        description="Application forms, question builders, persistent panels, and manual verification.",
        category="community",
        commands=(
            "/application form create",
            "/application form config",
            "/application form list",
            "/application form toggle",
            "/application form delete",
            "/application question add",
            "/application question list",
            "/application question remove",
            "/application question move",
            "/application panel",
            "/application status",
            "/application withdraw",
            "/application queue",
            "/application review",
            "/application export",
            "/application stats",
        ),
        admin_commands=(
            "/application form create",
            "/application form config",
            "/application form list",
            "/application form toggle",
            "/application form delete",
            "/application question add",
            "/application question list",
            "/application question remove",
            "/application question move",
            "/application panel",
            "/application queue",
            "/application review",
            "/application export",
            "/application stats",
        ),
        emoji="📝",
        tagline="Forms, panels, and manual verification.",
        command_descriptions={
            "/application form create": "Create an application or verification form",
            "/application form config": "Update form settings and panel",
            "/application form list": "List forms and panel status",
            "/application form toggle": "Open or close a form",
            "/application form delete": "Delete a form and its panel",
            "/application question add": "Add a question to a form",
            "/application question list": "List a form's questions",
            "/application question remove": "Remove a question",
            "/application status": "View your application status",
            "/application withdraw": "Withdraw a pending application",
            "/application question move": "Reorder a form question",
            "/application panel": "Post or refresh a form panel",
            "/application queue": "List pending submissions (Manage Server/reviewer)",
            "/application review": "Review submissions or AI summaries (Manage Server/reviewer)",
            "/application export": "Export submissions as HTML (Manage Server/reviewer)",
            "/application stats": "Show stats and top reviewers (Manage Server/reviewer)",
        },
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
        description="Self-service Verify panels, challenges, and manual overrides.",
        category="community",
        commands=(
            "/verify config",
            "/verify panel",
            "/verify approve",
            "/verify unverify",
            "/verify reset",
            "/verify autokick",
        ),
        admin_commands=(
            "/verify config",
            "/verify panel",
            "/verify approve",
            "/verify unverify",
            "/verify reset",
            "/verify autokick",
        ),
        emoji="✅",
        tagline="Verify panel with button, math, code, keyword, and auto-kick.",
        command_descriptions={
            "/verify config": "Set mode, roles, limits, and panel copy",
            "/verify panel": "Post or refresh the Verify panel",
            "/verify approve": "Manually verify a member",
            "/verify unverify": "Remove verification from a member",
            "/verify reset": "Clear challenge, attempts, and cooldown",
            "/verify autokick": "Auto-kick timers for unverified joins",
        },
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
        "community.tickets",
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

            if not spec.emoji.strip():
                raise ValueError(f"{module_id} is missing a help emoji")

            if not spec.tagline.strip():
                raise ValueError(f"{module_id} is missing a help tagline")

            for command in spec.commands:
                if not spec.description_for(command):
                    raise ValueError(
                        f"{module_id} command {command} has no description"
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
