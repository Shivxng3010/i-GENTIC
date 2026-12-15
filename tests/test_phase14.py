"""Phase 14 offline tests: entitlements and monthly AI/KB usage caps."""

import asyncio
import datetime
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase14_")

os.environ["IGENTIC_DB_PATH"] = os.path.join(TMP_DIR, "phase14.db")
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"

import i_GENTIC as app  # noqa: E402
from google.genai.errors import APIError  # noqa: E402

usage_caps = app.usage_caps
config = app.config

GUILD_A = 140000000000000001
GUILD_B = 140000000000000002
USER_ID = 14001
CHANNEL_ID = 140000000000009001
UTC = datetime.timezone.utc

PRO_GUILD = 1538888634835673168
UNLIMITED_GUILD = 1544032495895314595

TABLES = (
    "guild_module_state",
    "guild_modules",
    "guild_usage_monthly",
    "guild_entitlements",
    "guild_configs",
    "feature_usage",
    "ai_usage",
)


def reset_all():
    conn = app.db_connect()

    for table in TABLES:
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()

    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()
    app.state.guild_entitlement_cache.clear()
    app.state.guild_config_cache.clear()
    app.state.chat_histories.clear()
    app.state.chat_busy.clear()
    app.state.kb_aliases.clear()


class FakePermissions:
    def __init__(self, manage_guild=True):
        self.manage_guild = manage_guild


class FakeUser:
    def __init__(self, user_id=USER_ID, manage_guild=True):
        self.id = user_id
        self.display_name = f"user-{user_id}"
        self.mention = f"<@{user_id}>"
        self.bot = False
        self.guild_permissions = FakePermissions(manage_guild)


class FakeGuild:
    def __init__(self, guild_id, name="Phase 14 Guild"):
        self.id = guild_id
        self.name = name
        self.channels = []


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.done = False

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.messages.append((content, kwargs))
        return SimpleNamespace(id=len(self.messages))


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append((content, kwargs))
        return SimpleNamespace(id=1000 + len(self.messages))


class FakeInteraction:
    def __init__(self, guild, user=None):
        self.guild = guild
        self.user = user or FakeUser()
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.channel_id = CHANNEL_ID


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeChannel:
    def __init__(self, channel_id=CHANNEL_ID):
        self.id = channel_id
        self.replies = []
        self.sent = []

    def typing(self):
        return _Typing()

    async def send(self, text, **kwargs):
        self.sent.append(text)


class FakeMessage:
    def __init__(
        self,
        content="",
        *,
        guild_id=GUILD_A,
        author_id=USER_ID,
        channel_id=CHANNEL_ID,
        author_bot=False,
        mentions=(),
        reply_to=None,
    ):
        self.content = content
        self.guild = None if guild_id is None else SimpleNamespace(id=guild_id)
        self.channel = FakeChannel(channel_id)
        self.author = SimpleNamespace(
            id=author_id, bot=author_bot, display_name=f"user{author_id}"
        )
        self.mentions = [SimpleNamespace(id=user_id) for user_id in mentions]
        self.webhook_id = None
        self.attachments = []
        self.referred_user = None
        self.reference = None

        if reply_to is not None:
            self.reference = SimpleNamespace(
                resolved=SimpleNamespace(
                    author=SimpleNamespace(id=reply_to, bot=True)
                )
            )

    async def reply(self, text, **kwargs):
        self.channel.replies.append(text)


def configure_ai_chat(guild_id, channel_id=CHANNEL_ID):
    app.modules_runtime.seed_guild(guild_id, legacy=True)
    app.save_guild_config(
        app.GuildConfig(guild_id=guild_id, chat_channel_ids={channel_id})
    )


def run_chat_turn(message, generate=None, extra=()):
    """Drive the AIChatCog listener without Discord or network."""
    if generate is None:
        generate = mock.Mock(
            return_value=(
                "OK",
                {"input_tokens": 10, "output_tokens": 5},
            )
        )

    ctx = SimpleNamespace(prefix=None)

    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(
                app.bot,
                "get_context",
                new=mock.AsyncMock(return_value=ctx),
            )
        )
        stack.enter_context(
            mock.patch.object(app.ai_chat, "bot_user_id", return_value=999)
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat, "generate_chat_reply", new=generate
            )
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat, "pick_normal_son_meme", return_value=None
            )
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat, "pick_error_son_meme", return_value=None
            )
        )

        for patcher in extra:
            stack.enter_context(patcher)

        cog = app.bot.get_cog("AIChatCog")
        asyncio.run(cog.on_message(message))

    return generate


class TestPlanCaps(unittest.TestCase):
    def test_default_plan_caps(self):
        self.assertEqual(
            config.PLAN_AI_CAPS["free"],
            {"requests": 200, "tokens": 200_000},
        )
        self.assertEqual(
            config.PLAN_AI_CAPS["pro"],
            {"requests": 3_000, "tokens": 2_500_000},
        )
        self.assertEqual(
            config.PLAN_AI_CAPS["white_label"],
            {"requests": 15_000, "tokens": 10_000_000},
        )

    def test_plan_caps_returns_a_copy(self):
        caps = config.plan_caps("pro")
        caps["requests"] = 1
        self.assertEqual(config.plan_caps("pro")["requests"], 3_000)

    def test_unknown_plan_falls_back_to_free(self):
        self.assertEqual(
            config.plan_caps("enterprise"), config.plan_caps("free")
        )

    def test_build_plan_caps_reads_per_plan_env(self):
        with mock.patch.dict(
            os.environ,
            {
                "IGENTIC_AI_MONTHLY_REQUESTS_FREE": "42",
                "IGENTIC_AI_MONTHLY_TOKENS_PRO": "none",
            },
        ):
            caps = config.build_plan_caps()

        self.assertEqual(caps["free"]["requests"], 42)
        self.assertEqual(caps["free"]["tokens"], 200_000)
        self.assertIsNone(caps["pro"]["tokens"])

    def test_global_override_wins_over_plan_envs(self):
        with mock.patch.object(
            config, "AI_MONTHLY_REQUESTS_CAP", 7
        ), mock.patch.object(config, "AI_MONTHLY_TOKENS_CAP", None):
            caps = config.build_plan_caps()

        self.assertEqual(
            {plan: caps[plan]["requests"] for plan in config.PLAN_TIERS},
            {"free": 7, "pro": 7, "white_label": 7},
        )


class TestEntitlementResolution(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_missing_row_uses_plan_caps(self):
        entitlement = app.get_entitlement(GUILD_A)
        caps = config.plan_caps(entitlement.tier)

        self.assertEqual(
            entitlement.limits["ai_monthly_requests"], caps["requests"]
        )
        self.assertEqual(
            entitlement.limits["ai_monthly_tokens"], caps["tokens"]
        )

    def test_stored_caps_win_over_plan_defaults(self):
        app.set_guild_entitlement(GUILD_A, "pro", 11, 22)

        entitlement = app.get_entitlement(GUILD_A)

        self.assertEqual(entitlement.tier, "pro")
        self.assertEqual(entitlement.limits["ai_monthly_requests"], 11)
        self.assertEqual(entitlement.limits["ai_monthly_tokens"], 22)

    def test_stored_none_means_uncapped(self):
        app.set_guild_entitlement(GUILD_A, "free", None, None)

        entitlement = app.get_entitlement(GUILD_A)

        self.assertIsNone(entitlement.limits["ai_monthly_requests"])
        self.assertIsNone(entitlement.limits["ai_monthly_tokens"])

    def test_omitted_caps_use_plan_defaults(self):
        app.set_guild_entitlement(GUILD_A, "white_label")
        caps = config.plan_caps("white_label")

        row = app.get_guild_entitlement_row(GUILD_A)

        self.assertEqual(row["ai_monthly_requests_cap"], caps["requests"])
        self.assertEqual(row["ai_monthly_tokens_cap"], caps["tokens"])
        self.assertEqual(row["caps_version"], 1)

    def test_set_rejects_unknown_plan(self):
        with self.assertRaises(ValueError):
            app.set_guild_entitlement(GUILD_A, "enterprise")

    def test_set_invalidates_cached_row(self):
        app.ensure_guild_entitlement(GUILD_A, "free")
        first = app.get_entitlement(GUILD_A)
        self.assertEqual(first.tier, "free")

        app.set_guild_entitlement(GUILD_A, "pro", 1000, 5000)
        second = app.get_entitlement(GUILD_A)

        self.assertEqual(second.tier, "pro")
        self.assertEqual(second.limits["ai_monthly_requests"], 1000)
        self.assertEqual(second.limits["ai_monthly_tokens"], 5000)

    def test_pro_guild_config_forces_pro_caps(self):
        entitlement = app.get_entitlement(PRO_GUILD)

        self.assertEqual(entitlement.tier, "pro")
        self.assertEqual(
            entitlement.limits["ai_monthly_requests"],
            config.plan_caps("pro")["requests"],
        )

    def test_unlimited_guild_has_no_monthly_caps(self):
        entitlement = app.get_entitlement(UNLIMITED_GUILD)

        self.assertIsNone(entitlement.limits["ai_monthly_requests"])
        self.assertIsNone(entitlement.limits["ai_monthly_tokens"])

    def test_white_label_counts_as_pro(self):
        entitlement = app.Entitlement(
            guild_id=GUILD_A,
            tier="white_label",
            premium_until=None,
            mode="white_label",
            limits={},
        )

        self.assertTrue(entitlement.is_pro)


class TestCapsBackfill(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def _insert_legacy_row(self, plan, requests=None, tokens=None):
        conn = app.db_connect()
        conn.execute(
            "INSERT INTO guild_entitlements "
            "(guild_id, plan, ai_monthly_requests_cap, "
            "ai_monthly_tokens_cap, updated_at, caps_version) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00', 0)",
            (GUILD_A, plan, requests, tokens),
        )
        conn.commit()
        conn.close()

    def test_legacy_row_backfills_plan_caps(self):
        self._insert_legacy_row("pro")

        self.assertEqual(app.backfill_entitlement_caps(), 1)

        row = app.get_guild_entitlement_row(GUILD_A)
        caps = config.plan_caps("pro")

        self.assertEqual(row["ai_monthly_requests_cap"], caps["requests"])
        self.assertEqual(row["ai_monthly_tokens_cap"], caps["tokens"])
        self.assertEqual(row["caps_version"], 1)

    def test_backfill_skips_configured_rows(self):
        app.set_guild_entitlement(GUILD_A, "free", None, None)

        self.assertEqual(app.backfill_entitlement_caps(), 0)

        row = app.get_guild_entitlement_row(GUILD_A)

        self.assertIsNone(row["ai_monthly_requests_cap"])
        self.assertIsNone(row["ai_monthly_tokens_cap"])
        self.assertEqual(row["caps_version"], 1)

    def test_backfill_uses_free_caps_for_unknown_plan(self):
        self._insert_legacy_row("legacy_unknown")

        app.backfill_entitlement_caps()

        row = app.get_guild_entitlement_row(GUILD_A)
        caps = config.plan_caps("free")

        self.assertEqual(row["ai_monthly_requests_cap"], caps["requests"])
        self.assertEqual(row["ai_monthly_tokens_cap"], caps["tokens"])


class TestUsagePeriod(unittest.TestCase):
    def test_period_is_utc(self):
        ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        moment = datetime.datetime(2026, 1, 1, 0, 30, tzinfo=ist)

        self.assertEqual(app.usage_period(moment), "2025-12")

    def test_naive_datetime_used_as_is(self):
        self.assertEqual(
            app.usage_period(datetime.datetime(2026, 3, 1)), "2026-03"
        )

    def test_month_reset_text_rolls_over_year(self):
        moment = datetime.datetime(2026, 12, 15, tzinfo=UTC)

        self.assertEqual(
            usage_caps.month_reset_text(moment),
            "1 January 2027 (UTC)",
        )


class TestUsageCaps(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_record_is_combined_across_features(self):
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 100, 50)
        usage_caps.record_ai_usage(GUILD_A, "ai.knowledge", 30, 20)

        self.assertEqual(usage_caps.usage_totals(GUILD_A), (2, 200))

    def test_record_ignores_dms(self):
        self.assertIsNone(
            usage_caps.record_ai_usage(None, "ai.chat", 5, 5)
        )
        self.assertEqual(usage_caps.usage_totals(None), (0, 0))

    def test_record_clamps_negative_tokens(self):
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", -5, -7)

        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 0))

    def test_request_cap_blocks_at_limit(self):
        app.set_guild_entitlement(GUILD_A, "free", 2, 1000)

        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 1, 1)
        self.assertTrue(usage_caps.check_guild_cap(GUILD_A).allowed)

        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 1, 1)
        status = usage_caps.check_guild_cap(GUILD_A)

        self.assertFalse(status.allowed)
        self.assertEqual(status.blocked, "requests")
        self.assertEqual(status.requests, 2)
        self.assertEqual(status.request_cap, 2)

    def test_token_cap_blocks_at_limit(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 150)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 100, 50)

        status = usage_caps.check_guild_cap(GUILD_A)

        self.assertFalse(status.allowed)
        self.assertEqual(status.blocked, "tokens")
        self.assertEqual(status.tokens, 150)

    def test_usage_is_scoped_to_the_utc_month(self):
        app.set_guild_entitlement(GUILD_A, "free", 5, 5000)
        january = datetime.datetime(2026, 1, 15, tzinfo=UTC)
        february = datetime.datetime(2026, 2, 15, tzinfo=UTC)

        usage_caps.record_ai_usage(
            GUILD_A, "ai.chat", 10, 10, now=january
        )

        self.assertEqual(usage_caps.usage_totals(GUILD_A, january), (1, 20))
        self.assertEqual(usage_caps.usage_totals(GUILD_A, february), (0, 0))
        self.assertTrue(usage_caps.check_guild_cap(GUILD_A, february).allowed)

    def test_uncapped_guild_stays_allowed(self):
        app.set_guild_entitlement(GUILD_A, "free", None, None)

        for _ in range(3):
            usage_caps.record_ai_usage(
                GUILD_A, "ai.chat", 1_000_000, 1_000_000
            )

        status = usage_caps.check_guild_cap(GUILD_A)

        self.assertTrue(status.allowed)
        self.assertIsNone(status.request_cap)
        self.assertIsNone(status.token_cap)

    def test_dm_status_is_allowed(self):
        status = usage_caps.check_guild_cap(None)

        self.assertTrue(status.allowed)
        self.assertIsNone(status.request_cap)
        self.assertIsNone(status.token_cap)
        self.assertEqual((status.requests, status.tokens), (0, 0))

    def test_cap_block_message_mentions_reset(self):
        app.set_guild_entitlement(GUILD_A, "free", 1, 100)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 1, 1)

        message = usage_caps.cap_block_message(
            usage_caps.check_guild_cap(GUILD_A)
        )

        self.assertIn("monthly AI request limit", message)
        self.assertIn("resets on", message)

    def test_usage_summary_reports_plan_and_usage(self):
        app.set_guild_entitlement(GUILD_A, "pro", 1000, 2000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 10, 5)

        summary = usage_caps.usage_summary(GUILD_A)

        self.assertEqual(summary["plan"], "pro")
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["request_cap"], 1000)
        self.assertEqual(summary["tokens"], 15)
        self.assertEqual(summary["token_cap"], 2000)
        self.assertEqual(summary["period"], app.usage_period())


class TestUsageExtraction(unittest.TestCase):
    def test_thoughts_tokens_added_to_output(self):
        meta = SimpleNamespace(
            prompt_token_count=100,
            candidates_token_count=40,
            thoughts_token_count=60,
        )
        response = SimpleNamespace(usage_metadata=meta, text="ok")

        usage = app.ai_chat._usage_from_response(
            response, [{"role": "user", "content": "hi"}], "ok"
        )

        self.assertEqual(
            usage, {"input_tokens": 100, "output_tokens": 100}
        )

    def test_missing_thoughts_count_is_zero(self):
        meta = SimpleNamespace(
            prompt_token_count=10,
            candidates_token_count=4,
            thoughts_token_count=None,
        )
        response = SimpleNamespace(usage_metadata=meta, text="ok")

        usage = app.ai_chat._usage_from_response(response, [], "ok")

        self.assertEqual(
            usage, {"input_tokens": 10, "output_tokens": 4}
        )

    def test_missing_metadata_falls_back_to_estimate(self):
        response = SimpleNamespace(usage_metadata=None, text="Hello")

        usage = app.ai_chat._usage_from_response(
            response, [{"role": "user", "content": "hello"}], "Hello"
        )

        self.assertGreater(usage["input_tokens"], 0)
        self.assertGreater(usage["output_tokens"], 0)

    def test_split_generation_result_accepts_tuple(self):
        answer, usage = app.ai_chat.split_generation_result(
            ("Hi", {"input_tokens": 3, "output_tokens": 4}), []
        )

        self.assertEqual(answer, "Hi")
        self.assertEqual(
            usage, {"input_tokens": 3, "output_tokens": 4}
        )

    def test_split_generation_result_estimates_for_string(self):
        answer, usage = app.ai_chat.split_generation_result(
            "Hello world", [{"role": "user", "content": "hi"}]
        )

        self.assertEqual(answer, "Hello world")
        self.assertGreater(usage["output_tokens"], 0)

    def test_generate_chat_reply_returns_usage(self):
        response = SimpleNamespace(
            candidates=[],
            text="Hi",
            usage_metadata=SimpleNamespace(
                prompt_token_count=5,
                candidates_token_count=2,
                thoughts_token_count=3,
            ),
        )
        client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=mock.Mock(return_value=response)
            )
        )

        with mock.patch.object(
            app.ai_chat, "get_gemini_client", return_value=client
        ):
            answer, usage = app.ai_chat.generate_chat_reply(
                [{"role": "user", "content": "hello"}],
                with_usage=True,
            )

        self.assertEqual(answer, "Hi")
        self.assertEqual(
            usage, {"input_tokens": 5, "output_tokens": 5}
        )

    def test_generate_chat_reply_default_returns_string(self):
        response = SimpleNamespace(
            candidates=[], text="Hi", usage_metadata=None
        )
        client = SimpleNamespace(
            models=SimpleNamespace(
                generate_content=mock.Mock(return_value=response)
            )
        )

        with mock.patch.object(
            app.ai_chat, "get_gemini_client", return_value=client
        ):
            answer = app.ai_chat.generate_chat_reply(
                [{"role": "user", "content": "hello"}]
            )

        self.assertEqual(answer, "Hi")


class TestChatMonthlyCaps(unittest.TestCase):
    def setUp(self):
        reset_all()
        configure_ai_chat(GUILD_A)

    def tearDown(self):
        reset_all()

    def test_request_cap_blocks_before_gemini(self):
        app.set_guild_entitlement(GUILD_A, "free", 1, 100_000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 5, 5)
        message = FakeMessage("hi")

        generate = run_chat_turn(message)

        generate.assert_not_called()
        self.assertTrue(
            any(
                "monthly AI request limit" in reply
                for reply in message.channel.replies
            )
        )
        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 10))

    def test_token_cap_blocks_before_gemini(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 10)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 6, 4)
        message = FakeMessage("hi")

        generate = run_chat_turn(message)

        generate.assert_not_called()
        self.assertTrue(
            any(
                "monthly AI token limit" in reply
                for reply in message.channel.replies
            )
        )

    def test_successful_call_records_usage(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 100_000)
        generate = mock.Mock(
            return_value=(
                "Hello",
                {"input_tokens": 11, "output_tokens": 7},
            )
        )
        message = FakeMessage("hi")

        run_chat_turn(message, generate=generate)

        self.assertEqual(message.channel.replies, ["Hello"])
        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 18))

    def test_failed_call_does_not_record_usage(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 100_000)
        error = APIError(503, {"error": {"message": "overloaded"}})
        generate = mock.Mock(side_effect=error)
        message = FakeMessage("hi")

        run_chat_turn(
            message,
            generate=generate,
            extra=[mock.patch.object(app.ai_chat.time, "sleep")],
        )

        self.assertEqual(usage_caps.usage_totals(GUILD_A), (0, 0))

    def test_plain_string_mock_still_records_estimate(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 100_000)
        generate = mock.Mock(return_value="Hello there")
        message = FakeMessage("hi")

        run_chat_turn(message, generate=generate)

        requests, tokens = usage_caps.usage_totals(GUILD_A)
        self.assertEqual(requests, 1)
        self.assertGreater(tokens, 0)

    def test_dm_skips_guild_cap_and_usage(self):
        app.set_guild_entitlement(GUILD_A, "free", 1, 1)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 5, 5)
        message = FakeMessage("hi", guild_id=None)

        generate = run_chat_turn(message)

        generate.assert_called_once()
        self.assertEqual(message.channel.replies, ["OK"])
        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 10))

    def test_prefix_command_never_reaches_ai_chat(self):
        message = FakeMessage("!entitlement show 123")
        prefix_ctx = SimpleNamespace(prefix="!")

        generate = run_chat_turn(
            message,
            extra=[
                mock.patch.object(
                    app.bot,
                    "get_context",
                    new=mock.AsyncMock(return_value=prefix_ctx),
                )
            ],
        )

        generate.assert_not_called()
        self.assertEqual(message.channel.replies, [])


def run_kb_listener(message, generate=None):
    if generate is None:
        generate = mock.Mock(
            return_value=(
                "Grounded [A1]",
                {"input_tokens": 20, "output_tokens": 10},
            )
        )

    ctx = SimpleNamespace(prefix=None)

    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(
                app.bot,
                "get_context",
                new=mock.AsyncMock(return_value=ctx),
            )
        )
        stack.enter_context(
            mock.patch.object(app.knowledge, "bot_user_id", return_value=999)
        )
        stack.enter_context(
            mock.patch.object(
                app.knowledge,
                "kb_context_for",
                new=mock.AsyncMock(return_value=("CTX", {"A1": "chunk-1"})),
            )
        )
        stack.enter_context(
            mock.patch.object(
                app.knowledge, "generate_chat_reply", new=generate
            )
        )

        cog = app.bot.get_cog("KnowledgeCog")
        asyncio.run(cog.on_message(message))

    return generate


class TestKnowledgeMonthlyCaps(unittest.TestCase):
    def setUp(self):
        reset_all()
        app.modules_runtime.seed_guild(GUILD_A, legacy=True)

    def tearDown(self):
        reset_all()

    def test_listener_cap_blocks_before_retrieval(self):
        app.set_guild_entitlement(GUILD_A, "free", 1, 100_000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 1, 1)
        message = FakeMessage(
            "<@999> what is the rule?", mentions=[999]
        )

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            generate = run_kb_listener(message)

        generate.assert_not_called()
        kb.assert_not_called()
        self.assertTrue(
            any(
                "monthly AI request limit" in reply
                for reply in message.channel.replies
            )
        )

    def test_listener_records_usage(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 100_000)
        message = FakeMessage(
            "<@999> what is the rule?", mentions=[999]
        )

        run_kb_listener(message)

        self.assertEqual(message.channel.replies, ["Grounded [A1]"])
        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 30))

    def test_ask_command_cap_blocks_before_retrieval(self):
        app.set_guild_entitlement(GUILD_A, "free", 1, 100_000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 1, 1)
        cog = app.bot.get_cog("KnowledgeCog")
        ctx = SimpleNamespace(
            guild=SimpleNamespace(id=GUILD_A),
            author=SimpleNamespace(id=USER_ID),
            sent=[],
        )

        async def send(text):
            ctx.sent.append(text)

        ctx.send = send

        with mock.patch.object(
            app.knowledge, "retrieve", new=mock.AsyncMock()
        ) as retrieve:
            asyncio.run(cog.ask(ctx, question="what?"))

        retrieve.assert_not_called()
        self.assertTrue(
            any("monthly AI request limit" in text for text in ctx.sent)
        )

    def test_ask_command_records_usage(self):
        app.set_guild_entitlement(GUILD_A, "free", 100, 100_000)
        cog = app.bot.get_cog("KnowledgeCog")
        ctx = SimpleNamespace(
            guild=SimpleNamespace(id=GUILD_A),
            author=SimpleNamespace(id=USER_ID),
            sent=[],
        )

        async def send(text):
            ctx.sent.append(text)

        ctx.send = send
        hits = [(0.9, "chunk-1", "doc-1", "answer from context")]
        generate = mock.Mock(
            return_value=(
                "Grounded answer [A1]",
                {"input_tokens": 12, "output_tokens": 8},
            )
        )

        with mock.patch.object(
            app.knowledge,
            "retrieve",
            new=mock.AsyncMock(return_value=hits),
        ), mock.patch.object(
            app.knowledge, "generate_chat_reply", new=generate
        ), mock.patch.object(app.knowledge, "record_usage"):
            asyncio.run(cog.ask(ctx, question="what?"))

        self.assertEqual(ctx.sent, ["Grounded answer [A1]"])
        self.assertEqual(usage_caps.usage_totals(GUILD_A), (1, 20))


class TestSetupShowUsage(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def show_embed(self, guild_id=GUILD_A):
        interaction = FakeInteraction(FakeGuild(guild_id))
        asyncio.run(app.setup.setup_show.callback(interaction))
        return interaction.response.messages[0][1]["embed"]

    def usage_field(self, embed):
        return next(
            field.value
            for field in embed.fields
            if field.name.startswith("AI usage (")
        )

    def test_show_reports_plan_and_usage(self):
        app.set_guild_entitlement(GUILD_A, "pro", 1000, 2000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 10, 5)

        embed = self.show_embed()
        fields = {field.name: field.value for field in embed.fields}
        usage = self.usage_field(embed)

        self.assertEqual(fields["Plan"], "pro")
        usage_name = next(
            name for name in fields if name.startswith("AI usage (")
        )
        self.assertTrue(usage_name.endswith("UTC)"))
        self.assertIn("Requests: 1 / 1,000", usage)
        self.assertIn("Tokens: 15 / 2,000", usage)

    def test_show_reports_uncapped(self):
        app.set_guild_entitlement(GUILD_A, "free", None, None)

        usage = self.usage_field(self.show_embed())

        self.assertIn("Requests: 0 / uncapped", usage)
        self.assertIn("Tokens: 0 / uncapped", usage)

    def test_show_hides_legacy_premium_flag(self):
        app.save_guild_config(
            app.GuildConfig(guild_id=GUILD_A, premium=1)
        )

        names = {field.name for field in self.show_embed().fields}

        self.assertNotIn("Premium", names)
        self.assertNotIn("Premium until", names)

    def test_show_reports_premium_expiry_only_when_set(self):
        app.save_guild_config(
            app.GuildConfig(
                guild_id=GUILD_A, premium_until="2099-12-31"
            )
        )

        fields = {
            field.name: field.value
            for field in self.show_embed().fields
        }

        self.assertNotIn("Premium", fields)
        self.assertEqual(fields["Premium until"], "2099-12-31")

    def test_show_hides_expired_premium_until(self):
        app.save_guild_config(
            app.GuildConfig(
                guild_id=GUILD_A, premium_until="2020-01-01"
            )
        )

        fields = {
            field.name: field.value
            for field in self.show_embed().fields
        }

        self.assertEqual(fields["Plan"], "free")
        self.assertNotIn("Premium until", fields)


class FakeContext:
    def __init__(self, author_id=USER_ID):
        self.author = SimpleNamespace(id=author_id)
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


class TestOwnerCommands(unittest.TestCase):
    def setUp(self):
        reset_all()
        self.cog = app.bot.get_cog("OwnerCog")
        self.owner = app.owner_cog

    def tearDown(self):
        reset_all()

    def run_command(self, name, ctx, *args):
        command = self.cog.entitlement_group.get_command(name)
        self.assertIsNotNone(command)
        asyncio.run(command.callback(self.cog, ctx, *args))
        return ctx

    def test_parse_cap_accepts_values(self):
        self.assertEqual(self.owner.parse_cap("250"), 250)
        self.assertIsNone(self.owner.parse_cap("none"))
        self.assertIsNone(self.owner.parse_cap("uncapped"))
        self.assertIsNone(self.owner.parse_cap("0"))
        self.assertIs(self.owner.parse_cap(None), self.owner._MISSING)

    def test_parse_cap_rejects_invalid(self):
        for value in ("-1", "-500", "abc", "1.5", ""):
            with self.assertRaises(ValueError):
                self.owner.parse_cap(value)

    def test_set_stores_plan_and_caps(self):
        ctx = self.run_command(
            "set", FakeContext(), GUILD_A, "pro", "500", "9000"
        )

        row = app.get_guild_entitlement_row(GUILD_A)

        self.assertEqual(row["plan"], "pro")
        self.assertEqual(row["ai_monthly_requests_cap"], 500)
        self.assertEqual(row["ai_monthly_tokens_cap"], 9000)
        self.assertIn("set to `pro`", ctx.sent[0])

    def test_set_omitted_caps_use_plan_defaults(self):
        self.run_command("set", FakeContext(), GUILD_A, "white_label")

        row = app.get_guild_entitlement_row(GUILD_A)
        caps = config.plan_caps("white_label")

        self.assertEqual(row["ai_monthly_requests_cap"], caps["requests"])
        self.assertEqual(row["ai_monthly_tokens_cap"], caps["tokens"])

    def test_set_accepts_uncapped_sentinels(self):
        self.run_command(
            "set", FakeContext(), GUILD_A, "free", "none", "0"
        )

        row = app.get_guild_entitlement_row(GUILD_A)

        self.assertIsNone(row["ai_monthly_requests_cap"])
        self.assertIsNone(row["ai_monthly_tokens_cap"])

    def test_set_rejects_bad_plan(self):
        ctx = self.run_command(
            "set", FakeContext(), GUILD_A, "enterprise"
        )

        self.assertIn("Plan must be one of", ctx.sent[0])
        self.assertIsNone(app.get_guild_entitlement_row(GUILD_A))

    def test_set_rejects_negative_cap(self):
        ctx = self.run_command(
            "set", FakeContext(), GUILD_A, "free", "-5"
        )

        self.assertIn("cannot be negative", ctx.sent[0])
        self.assertIsNone(app.get_guild_entitlement_row(GUILD_A))

    def test_show_reports_caps_and_usage(self):
        app.set_guild_entitlement(GUILD_A, "pro", 500, 9000)
        usage_caps.record_ai_usage(GUILD_A, "ai.chat", 20, 10)

        ctx = self.run_command("show", FakeContext(), GUILD_A)
        text = ctx.sent[0]

        self.assertIn("Plan: `pro`", text)
        self.assertIn("Requests cap: 500", text)
        self.assertIn("Tokens cap: 9,000", text)
        self.assertIn("1 requests, 30 tokens", text)

    def test_owner_check_allows_configured_id(self):
        check = self.cog.entitlement_group.checks[0]
        ctx = SimpleNamespace(
            author=SimpleNamespace(id=USER_ID),
            bot=SimpleNamespace(
                is_owner=mock.AsyncMock(return_value=False)
            ),
        )

        with mock.patch.object(
            config, "BOT_OWNER_IDS", frozenset({USER_ID})
        ):
            self.assertTrue(asyncio.run(check(ctx)))

    def test_owner_check_falls_back_to_is_owner(self):
        check = self.cog.entitlement_group.checks[0]
        bot = SimpleNamespace(
            is_owner=mock.AsyncMock(return_value=True)
        )
        ctx = SimpleNamespace(author=SimpleNamespace(id=USER_ID), bot=bot)

        with mock.patch.object(config, "BOT_OWNER_IDS", frozenset()):
            self.assertTrue(asyncio.run(check(ctx)))

        bot.is_owner.assert_awaited_once()

    def test_owner_check_rejects_others(self):
        check = self.cog.entitlement_group.checks[0]
        bot = SimpleNamespace(
            is_owner=mock.AsyncMock(return_value=False)
        )
        ctx = SimpleNamespace(author=SimpleNamespace(id=USER_ID), bot=bot)

        with mock.patch.object(config, "BOT_OWNER_IDS", frozenset()):
            self.assertFalse(asyncio.run(check(ctx)))

    def test_entitlement_is_prefix_only(self):
        self.assertIsNotNone(app.bot.get_command("entitlement"))
        self.assertIsNone(app.bot.tree.get_command("entitlement"))


if __name__ == "__main__":
    unittest.main(verbosity=2)






