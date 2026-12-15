"""Offline tests for guild-scoped KB replies in normal chat (no /ask)."""

import asyncio
import os
import struct
import sys
import tempfile
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase10_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase10.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402

BOT_ID = 999


def reset_all():
    conn = app.db_connect()
    for table in (
        "kb_chunks",
        "kb_documents",
        "kb_embedding_cache",
        "kb_query_log",
        "ai_usage",
        "feature_usage",
        "guild_configs",
        "onboarding_threads",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.commit()
    conn.close()

    app.guild_config_cache.clear()
    app.state.kb_aliases.clear()
    app.state.chat_busy.clear()
    app.state.chat_histories.clear()
    app.state.module_enabled_cache.clear()
    app.state.module_mode_cache.clear()

    for guild_id in (41, 42, 51):
        app.modules_runtime.seed_guild(guild_id, legacy=True)


def fake_embed(texts, task_type):
    """Deterministic tiny embeddings derived from tokens; no network."""
    blobs = []

    for text in texts:
        values = [0.0] * 16

        for token in (text or "").lower().split():
            index = sum(ord(char) for char in token) % 16
            values[index] += 1.0

        blobs.append(struct.pack(f"<{len(values)}f", *values))

    return blobs


async def ingest(guild_id, title, text):
    doc_id = app.knowledge.doc_id_for(guild_id, title)
    chunks = app.knowledge.build_chunks(guild_id, doc_id, text)

    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(
                app.knowledge, "_call_embed", side_effect=fake_embed
            )
        )
        blobs, keys = await app.knowledge.embed_texts(
            guild_id,
            [chunk["normalized_text"] for chunk in chunks],
            "RETRIEVAL_DOCUMENT",
        )

    for chunk, blob, key in zip(chunks, blobs, keys):
        chunk["embedding"] = blob
        chunk["embed_input_hash"] = key.split(":", 1)[0]
        chunk["embed_model_revision"] = ":".join(key.split(":", 1)[1:])

    app.kb_save_document(
        guild_id,
        {
            "doc_id": doc_id,
            "title": title,
            "source_ref": "test",
            "content_hash": app.knowledge.text_hash(text),
            "parser_version": app.PARSER_VERSION,
            "uploader_id": 7001,
        },
        chunks,
    )
    return [chunk["chunk_id"] for chunk in chunks]


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeMessage:
    def __init__(
        self,
        content,
        *,
        guild_id=41,
        channel_id=500,
        author_id=7001,
        author_bot=False,
        mentions=(),
        reply_to=None,
    ):
        self.content = content
        self.guild = None if guild_id is None else SimpleNamespace(id=guild_id)
        self.channel = SimpleNamespace(
            id=channel_id,
            sent=[],
            typing=lambda: _Typing(),
        )
        self.channel.send = self._channel_send
        self.author = SimpleNamespace(id=author_id, bot=author_bot)
        self.mentions = [
            SimpleNamespace(id=user_id) for user_id in mentions
        ]
        self.webhook_id = None
        self.attachments = ()
        self.referred_user = None
        self.replied = []

        if reply_to is None:
            self.reference = None
        else:
            self.reference = SimpleNamespace(
                resolved=SimpleNamespace(
                    author=SimpleNamespace(id=reply_to, bot=True)
                )
            )

    async def _channel_send(self, text):
        self.channel.sent.append(text)

    async def reply(self, text, **kwargs):
        self.replied.append(text)


class BaseCase(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()


class TestGuildIsolation(BaseCase):
    def test_retrieval_only_sees_own_guild_documents(self):
        with ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    app.knowledge, "_call_embed", side_effect=fake_embed
                )
            )
            guild_a_chunks = asyncio.run(
                ingest(41, "A doc", "alpha unique keyword for server a")
            )
            guild_b_chunks = asyncio.run(
                ingest(42, "B doc", "beta unique keyword for server b")
            )

            hits_a = asyncio.run(
                app.knowledge.retrieve(41, "alpha unique keyword server a")
            )
            hits_b = asyncio.run(
                app.knowledge.retrieve(42, "beta unique keyword server b")
            )

        ids_a = {hit[1] for hit in hits_a}
        ids_b = {hit[1] for hit in hits_b}

        self.assertTrue(ids_a)
        self.assertTrue(ids_b)
        self.assertTrue(ids_a <= set(guild_a_chunks))
        self.assertTrue(ids_b <= set(guild_b_chunks))
        self.assertFalse(ids_a & set(guild_b_chunks))
        self.assertFalse(ids_b & set(guild_a_chunks))

    def test_unknown_guild_never_falls_back(self):
        with ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    app.knowledge, "_call_embed", side_effect=fake_embed
                )
            )
            asyncio.run(ingest(41, "A doc", "alpha keyword"))

            context = asyncio.run(
                app.knowledge.kb_context_for(77, "alpha keyword")
            )

        self.assertIsNone(context)

    def test_empty_kb_returns_none_without_retrieval(self):
        with mock.patch.object(
            app.knowledge, "retrieve", new=mock.AsyncMock()
        ) as retrieve:
            context = asyncio.run(
                app.knowledge.kb_context_for(41, "anything")
            )

        self.assertIsNone(context)
        retrieve.assert_not_called()

    def test_retrieval_failure_returns_none(self):
        with mock.patch.object(
            app.knowledge,
            "kb_document_counts",
            return_value=(1, 1),
        ), mock.patch.object(
            app.knowledge,
            "retrieve",
            new=mock.AsyncMock(side_effect=RuntimeError("boom")),
        ):
            context = asyncio.run(
                app.knowledge.kb_context_for(41, "anything")
            )

        self.assertIsNone(context)

    def test_dm_scope_returns_none(self):
        context = asyncio.run(app.knowledge.kb_context_for(None, "anything"))
        self.assertIsNone(context)


class TestMentionReplyFlow(BaseCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("KnowledgeCog")
        self.active_bot = mock.patch.object(
            app.state,
            "active_bot",
            SimpleNamespace(user=SimpleNamespace(id=BOT_ID)),
        )
        self.active_bot.start()
        self.context = mock.patch.object(
            app.bot,
            "get_context",
            new=mock.AsyncMock(
                return_value=SimpleNamespace(prefix=None)
            ),
        )
        self.context.start()

    def tearDown(self):
        self.context.stop()
        self.active_bot.stop()
        super().tearDown()

    def test_mention_triggers_kb_answer(self):
        message = FakeMessage(f"<@{BOT_ID}> what is the rule?", mentions=[BOT_ID])

        with mock.patch.object(
            app.knowledge,
            "kb_context_for",
            new=mock.AsyncMock(return_value=("CTX", {"A1": "chunk-1"})),
        ), mock.patch.object(
            app.knowledge,
            "generate_chat_reply",
            new=mock.Mock(return_value="Grounded answer [A1]"),
        ):
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, ["Grounded answer [A1]"])
        self.assertEqual(
            app.state.kb_aliases[(41, 7001)], {"A1": "chunk-1"}
        )

    def test_reply_to_bot_triggers_kb_answer(self):
        message = FakeMessage("what is the rule?", reply_to=BOT_ID)

        with mock.patch.object(
            app.knowledge,
            "kb_context_for",
            new=mock.AsyncMock(return_value=("CTX", {"A1": "chunk-1"})),
        ), mock.patch.object(
            app.knowledge,
            "generate_chat_reply",
            new=mock.Mock(return_value="Grounded answer [A1]"),
        ):
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, ["Grounded answer [A1]"])

    def test_bot_messages_ignored(self):
        message = FakeMessage(f"<@{BOT_ID}> hi", author_bot=True, mentions=[BOT_ID])

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()

    def test_dm_messages_ignored(self):
        message = FakeMessage(
            f"<@{BOT_ID}> hi",
            guild_id=None,
            mentions=[BOT_ID],
        )

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()

    def test_empty_mention_ignored(self):
        message = FakeMessage(f"<@{BOT_ID}>", mentions=[BOT_ID])

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()

    def test_plain_message_ignored(self):
        message = FakeMessage("just chatting here")

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()

    def test_prefix_command_short_circuits(self):
        message = FakeMessage("!ask question?")
        self.context.stop()
        self.context = mock.patch.object(
            app.bot,
            "get_context",
            new=mock.AsyncMock(
                return_value=SimpleNamespace(prefix="!")
            ),
        )
        self.context.start()

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()

    def test_no_match_abstains(self):
        message = FakeMessage(f"<@{BOT_ID}> nonsense?", mentions=[BOT_ID])

        with mock.patch.object(
            app.knowledge,
            "kb_context_for",
            new=mock.AsyncMock(return_value=None),
        ):
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [app.knowledge.ABSTAIN_TEXT])

    def test_configured_chat_channel_skipped(self):
        app.save_guild_config(
            app.GuildConfig(guild_id=41, chat_channel_ids={500})
        )
        message = FakeMessage(f"<@{BOT_ID}> question?", mentions=[BOT_ID])

        with mock.patch.object(
            app.knowledge, "kb_context_for", new=mock.AsyncMock()
        ) as kb:
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, [])
        kb.assert_not_called()


class TestAIChatKBIntegration(BaseCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("AIChatCog")
        app.save_guild_config(
            app.GuildConfig(guild_id=41, chat_channel_ids={500})
        )

    def _patch_chat_deps(self, stack, kb):
        stack.enter_context(
            mock.patch.object(
                app.bot,
                "get_context",
                new=mock.AsyncMock(
                    return_value=SimpleNamespace(prefix=None)
                ),
            )
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat,
                "prepare_image_attachments",
                new=mock.AsyncMock(return_value=([], 0)),
            )
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat,
                "check_quota",
                return_value=SimpleNamespace(
                    allowed=True, limit=100, reset_text=""
                ),
            )
        )
        stack.enter_context(
            mock.patch.object(app.ai_chat, "record_usage")
        )
        stack.enter_context(
            mock.patch.object(
                app.ai_chat,
                "pick_normal_son_meme",
                return_value=None,
            )
        )
        generate = mock.Mock(return_value="AI answer [A1]")
        stack.enter_context(
            mock.patch.object(
                app.ai_chat,
                "generate_chat_reply",
                new=generate,
            )
        )
        kb_mock = mock.AsyncMock(return_value=kb)
        stack.enter_context(
            mock.patch.object(
                app.knowledge, "kb_context_for", new=kb_mock
            )
        )
        return generate, kb_mock

    def test_normal_chat_uses_guild_kb_context(self):
        message = FakeMessage("what is the rule?")

        with ExitStack() as stack:
            generate, _ = self._patch_chat_deps(
                stack, ("KBCTX", {"A1": "chunk-1"})
            )
            asyncio.run(self.cog.on_message(message))

        self.assertEqual(message.replied, ["AI answer [A1]"])
        call_messages = generate.call_args.args[0]
        self.assertIn("KBCTX", call_messages[0]["content"])
        self.assertEqual(
            app.state.kb_aliases[(41, 7001)], {"A1": "chunk-1"}
        )

    def test_normal_chat_without_match_keeps_plain_prompt(self):
        message = FakeMessage("what is the rule?")

        with ExitStack() as stack:
            generate, _ = self._patch_chat_deps(stack, None)
            asyncio.run(self.cog.on_message(message))

        call_messages = generate.call_args.args[0]
        self.assertEqual(
            call_messages[0]["content"], app.CHAT_SYSTEM_PROMPT
        )

    def test_dm_never_uses_guild_kb(self):
        message = FakeMessage("what is the rule?", guild_id=None)

        with ExitStack() as stack:
            _, kb_mock = self._patch_chat_deps(
                stack, ("KBCTX", {"A1": "chunk-1"})
            )
            asyncio.run(self.cog.on_message(message))

        kb_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
