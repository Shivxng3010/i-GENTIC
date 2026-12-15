"""Offline tests for per-guild isolated RAG (no network / no real embeddings)."""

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

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase6_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase6.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402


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


def patched_embed(stack):
    stack.enter_context(
        mock.patch.object(app.knowledge, "_call_embed", side_effect=fake_embed)
    )


async def ingest(guild_id, title, text):
    doc_id = app.knowledge.doc_id_for(guild_id, title)
    chunks = app.knowledge.build_chunks(guild_id, doc_id, text)

    with ExitStack() as stack:
        patched_embed(stack)
        blobs, keys = await app.knowledge.embed_texts(
            guild_id,
            [chunk["normalized_text"] for chunk in chunks],
            "RETRIEVAL_DOCUMENT",
        )

    for chunk, blob, key in zip(chunks, blobs, keys):
        chunk["embedding"] = blob
        chunk["embed_input_hash"] = key.split(":", 1)[0]
        chunk["embed_model_revision"] = ":".join(key.split(":")[1:])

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
    return doc_id, [chunk["chunk_id"] for chunk in chunks]


class TestChunkIdentity(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_chunk_id_is_stable_when_text_moves(self):
        prefix = "x" * 40
        target = "alpha beta gamma"

        with mock.patch.object(app.config, "RAG_CHUNK_CHARS", 40), mock.patch.object(
            app.config, "RAG_OVERLAP_CHARS", 0
        ):
            doc_id = app.knowledge.doc_id_for(1, "guide")
            before = app.knowledge.build_chunks(1, doc_id, target)
            after = app.knowledge.build_chunks(1, doc_id, prefix + target)

        before_ids = {chunk["chunk_id"] for chunk in before}
        after_ids = {chunk["chunk_id"] for chunk in after}

        self.assertTrue(before_ids & after_ids)

    def test_occurrence_index_disambiguates_identical_text(self):
        with mock.patch.object(app.config, "RAG_CHUNK_CHARS", 12), mock.patch.object(
            app.config, "RAG_OVERLAP_CHARS", 0
        ):
            doc_id = app.knowledge.doc_id_for(1, "dupes")
            chunks = app.knowledge.build_chunks(
                1, doc_id, "repeat me\n\nrepeat me\n\nrepeat me"
            )
        ids = [chunk["chunk_id"] for chunk in chunks]

        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            sorted(chunk["occurrence_idx"] for chunk in chunks),
            [0, 1, 2],
        )

    def test_char_offsets_are_payload_not_identity(self):
        doc_id = app.knowledge.doc_id_for(1, "offsets")
        chunks = app.knowledge.build_chunks(1, doc_id, "hello world")

        self.assertTrue(all(chunk["char_start"] >= 0 for chunk in chunks))
        self.assertTrue(
            all(chunk["char_end"] > chunk["char_start"] for chunk in chunks)
        )
        self.assertTrue(all(len(chunk["chunk_id"]) == 64 for chunk in chunks))


class TestIncrementalUpdates(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_reingest_removes_stale_chunks_and_cache(self):
        doc_id, old_ids = asyncio.run(
            ingest(10, "notes", "alpha beta gamma")
        )

        self.assertEqual(
            {row[0] for row in app.kb_fetch_vectors(10)}, set(old_ids)
        )

        _, new_ids = asyncio.run(
            ingest(10, "notes", "completely different words")
        )

        rows = {row[0] for row in app.kb_fetch_vectors(10)}
        self.assertEqual(rows, set(new_ids))
        self.assertFalse(rows & set(old_ids))

        conn = app.db_connect()
        cache_keys = {
            row[0]
            for row in conn.execute(
                "SELECT cache_key FROM kb_embedding_cache WHERE guild_id = 10"
            )
        }
        conn.close()

        for key in cache_keys:
            self.assertIn(":", key)

        self.assertEqual(len(cache_keys), 1)

    def test_clear_and_delete_are_guild_scoped(self):
        asyncio.run(ingest(11, "alpha", "alpha content"))
        other_id, _ = asyncio.run(ingest(12, "beta", "beta content"))

        self.assertEqual(app.kb_delete_document(11, other_id), 0)
        app.kb_clear_guild(11)

        self.assertEqual(app.kb_fetch_vectors(11), [])
        self.assertTrue(app.kb_fetch_vectors(12))


class TestRetrievalAndIsolation(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_query_never_returns_other_guild_chunks(self):
        asyncio.run(
            ingest(21, "alpha", "secret alpha keyword private")
        )
        asyncio.run(
            ingest(22, "beta", "shared beta keyword public")
        )

        with mock.patch.object(app.config, "RAG_MIN_SCORE", 0.0):
            with ExitStack() as stack:
                patched_embed(stack)
                hits = asyncio.run(
                    app.knowledge.retrieve(22, "beta keyword")
                )

        self.assertTrue(hits)
        self.assertTrue(all(hit[2] for hit in hits))

        conn = app.db_connect()
        guild_ids = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT guild_id FROM kb_chunks WHERE chunk_id IN ("
                + ",".join("?" for _ in hits)
                + ")",
                [hit[1] for hit in hits],
            )
        }
        conn.close()

        self.assertEqual(guild_ids, {22})

    def test_abstain_when_no_chunks(self):
        with ExitStack() as stack:
            patched_embed(stack)
            hits = asyncio.run(app.knowledge.retrieve(99, "anything"))

        self.assertEqual(hits, [])
        self.assertIn("don't know", app.knowledge.ABSTAIN_TEXT)

    def test_cache_key_uses_exact_input_and_revision(self):
        with ExitStack() as stack:
            patched_embed(stack)
            keys_doc = asyncio.run(
                app.knowledge.embed_texts(31, ["hello world"], "RETRIEVAL_DOCUMENT")
            )[1]
            keys_query = asyncio.run(
                app.knowledge.embed_texts(31, ["hello world"], "RETRIEVAL_QUERY")
            )[1]

        self.assertNotEqual(keys_doc[0], keys_query[0])

        with mock.patch.object(app.config, "EMBED_CONFIG_REVISION", "v2"):
            with ExitStack() as stack:
                patched_embed(stack)
                keys_v2 = asyncio.run(
                    app.knowledge.embed_texts(
                        31, ["hello world"], "RETRIEVAL_DOCUMENT"
                    )
                )[1]

        self.assertNotEqual(keys_doc[0], keys_v2[0])


class TestRagQuotaAndCommands(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_rag_quota_limits_follow_tier(self):
        free = app.check_quota(7001, "rag_queries", 9999)
        pro = app.check_quota(7001, "rag_queries", 1538888634835673168)

        self.assertEqual(free.limit, app.RAG_QUERY_LIMIT_FREE)
        self.assertEqual(pro.limit, app.RAG_QUERY_LIMIT_PRO)

    def test_kb_capacity_limits_follow_tier(self):
        free = app.get_entitlement(9999, 7001)
        pro = app.get_entitlement(1538888634835673168, 7001)

        self.assertEqual(
            app.feature_limit(free, "rag_max_docs"), app.RAG_MAX_DOCS_FREE
        )
        self.assertEqual(
            app.feature_limit(pro, "rag_max_docs"), app.RAG_MAX_DOCS_PRO
        )
        self.assertEqual(
            app.feature_limit(free, "rag_max_chunks"), app.RAG_MAX_CHUNKS_FREE
        )
        self.assertEqual(
            app.feature_limit(pro, "rag_max_chunks"), app.RAG_MAX_CHUNKS_PRO
        )

    def test_commands_register_without_collision(self):
        cog = app.bot.get_cog("KnowledgeCog")
        self.assertIsNotNone(cog)

        kb = app.bot.tree.get_command("kb")
        self.assertIsNotNone(kb)
        self.assertEqual(
            {child.name for child in kb.commands},
            {"add", "list", "delete", "clear", "ask"},
        )

        # Canonical namespace surface.
        for name in (
            "study",
            "ai",
            "memes",
            "remind",
            "setup",
            "modules",
            "help",
        ):
            self.assertIsNotNone(app.bot.tree.get_command(name))

    def test_ask_grounded_flow(self):
        cog = app.bot.get_cog("KnowledgeCog")
        ctx = SimpleNamespace(
            guild=SimpleNamespace(id=41),
            author=SimpleNamespace(id=7001),
            sent=[],
        )

        async def send(text):
            ctx.sent.append(text)

        ctx.send = send
        hits = [(0.9, "chunk-1", "doc-1", "answer from context")]

        with mock.patch.object(
            app.knowledge, "retrieve", new=mock.AsyncMock(return_value=hits)
        ), mock.patch.object(
            app.knowledge,
            "generate_chat_reply",
            new=mock.Mock(return_value="Grounded answer [A1]"),
        ), mock.patch.object(
            app.knowledge, "record_usage"
        ) as recorded:
            asyncio.run(cog.ask(ctx, question="what?"))

        self.assertEqual(ctx.sent, ["Grounded answer [A1]"])
        recorded.assert_called_once()
        self.assertIn("chunk-1", app.state.kb_aliases[(41, 7001)].values())


class _DeniedResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class _DeniedInteraction:
    def __init__(self, guild_id=51):
        self.guild = SimpleNamespace(id=guild_id)
        self.user = SimpleNamespace(
            id=7001,
            guild_permissions=SimpleNamespace(manage_guild=False),
        )
        self.response = _DeniedResponse()


class TestKbPermissions(unittest.TestCase):
    def setUp(self):
        reset_all()

    def tearDown(self):
        reset_all()

    def test_kb_group_default_requires_manage_guild(self):
        cog = app.bot.get_cog("KnowledgeCog")

        self.assertTrue(cog.kb.default_permissions.manage_guild)
        self.assertTrue(
            app.bot.tree.get_command("kb").default_permissions.manage_guild
        )

    def test_management_commands_deny_without_manage_guild(self):
        asyncio.run(ingest(51, "keep", "keep this content"))
        before = app.kb_document_counts(51)
        cog = app.bot.get_cog("KnowledgeCog")
        interactions = []

        interaction = _DeniedInteraction()
        asyncio.run(cog.kb_add.callback(cog, interaction, "new doc"))
        interactions.append(interaction)

        interaction = _DeniedInteraction()
        asyncio.run(cog.kb_delete.callback(cog, interaction, "abc"))
        interactions.append(interaction)

        interaction = _DeniedInteraction()
        asyncio.run(cog.kb_clear.callback(cog, interaction))
        interactions.append(interaction)

        for interaction in interactions:
            self.assertEqual(len(interaction.response.messages), 1)
            content, kwargs = interaction.response.messages[0]
            self.assertIn("Manage Server", content)
            self.assertTrue(kwargs.get("ephemeral"))

        self.assertEqual(app.kb_document_counts(51), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
