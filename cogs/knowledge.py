"""Per-guild isolated RAG: ingest, index, retrieve, and grounded answers."""

import asyncio
import datetime
import hashlib
import json
import logging
import re
import struct
import time
import unicodedata

import discord
from discord import app_commands
from discord.ext import commands
from google.genai import types
from google.genai.errors import APIError

import config
import state
from cogs.ai_chat import (
    generate_chat_reply,
    get_gemini_client,
    language_instruction_for,
    latest_user_text,
)
from db import (
    check_quota,
    feature_limit,
    get_entitlement,
    kb_clear_guild,
    kb_delete_document,
    kb_document_counts,
    kb_fetch_vectors,
    kb_get_cached_embedding,
    kb_get_document,
    kb_get_documents,
    kb_log_query,
    kb_put_cached_embedding,
    kb_save_document,
    record_usage,
)

logger = logging.getLogger("i_GENTIC")

DOC_PREFIX = "passage: "
QUERY_PREFIX = "query: "
ABSTAIN_TEXT = "I don't know — that is not found in this server's knowledge base."


# --- DETERMINISTIC, VERSIONED TEXT HANDLING ---
def normalize_text(text) -> str:
    """One versioned normalizer; raw text is kept separately for display."""
    value = unicodedata.normalize("NFC", text or "")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def text_hash(text) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def doc_id_for(guild_id, title) -> str:
    raw = f"{guild_id}|{(title or '').strip().casefold()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def chunk_id_for(guild_id, doc_id, text_digest, occurrence_idx) -> str:
    raw = f"{guild_id}|{doc_id}|{text_digest}|{occurrence_idx}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cache_key_for(embed_input, model_revision) -> str:
    return f"{text_hash(embed_input)}:{model_revision}"


def chunk_raw_text(raw_text):
    """Yield (raw_chunk, normalized_chunk, char_start, char_end)."""
    raw_text = raw_text or ""
    total = len(raw_text)
    start = 0

    while start < total:
        end = min(total, start + config.RAG_CHUNK_CHARS)
        window = raw_text[start:end]

        if end < total:
            paragraph = window.rfind("\n\n")
            line = window.rfind("\n")
            boundary = paragraph if paragraph >= len(window) * 0.6 else line

            if boundary >= len(window) * 0.6:
                end = start + boundary

        piece = raw_text[start:end]
        stripped = piece.strip()

        if stripped:
            offset = piece.index(stripped)
            yield stripped, normalize_text(stripped), start + offset, start + offset + len(stripped)

        if end >= total:
            break

        start = max(end - config.RAG_OVERLAP_CHARS, start + 1)


def build_chunks(guild_id, doc_id, raw_text):
    chunks = []
    occurrences = {}

    for seq_idx, (raw, normalized, char_start, char_end) in enumerate(
        chunk_raw_text(raw_text)
    ):
        digest = text_hash(normalized)
        occurrence = occurrences.get(digest, 0)
        occurrences[digest] = occurrence + 1

        chunks.append(
            {
                "chunk_id": chunk_id_for(
                    guild_id, doc_id, digest, occurrence
                ),
                "seq_idx": seq_idx,
                "occurrence_idx": occurrence,
                "text_hash": digest,
                "text": raw,
                "normalized_text": normalized,
                "char_start": char_start,
                "char_end": char_end,
            }
        )

    return chunks


# --- EMBEDDINGS (API only, no local ML) ---
def _embedding_blob(values):
    return struct.pack(f"<{len(values)}f", *[float(value) for value in values])


def _embedding_values(blob):
    count = len(blob) // 4

    if count == 0:
        return []

    return list(struct.unpack(f"<{count}f", blob))


def _call_embed(texts, task_type):
    client = get_gemini_client()

    for attempt in range(3):
        try:
            response = client.models.embed_content(
                model=config.EMBED_MODEL,
                contents=texts,
                config=types.EmbedContentConfig(task_type=task_type),
            )
            break
        except APIError as error:
            transient = getattr(error, "code", None) == 503 or (
                "overload" in (getattr(error, "message", "") or "").lower()
            )

            if transient and attempt < 2:
                time.sleep(1 if attempt == 0 else 2)
                continue

            raise

    embeddings = getattr(response, "embeddings", None) or []

    if len(embeddings) != len(texts):
        raise ValueError("Embedding service returned an unexpected count")

    return [_embedding_blob(item.values) for item in embeddings]


async def embed_texts(guild_id, texts, task_type):
    """Cache by guild + exact embed input + model/config revision."""
    prefix = DOC_PREFIX if task_type == "RETRIEVAL_DOCUMENT" else QUERY_PREFIX
    inputs = [prefix + (text or "") for text in texts]
    revision = (
        f"{config.EMBED_MODEL}|{config.EMBED_CONFIG_REVISION}|{task_type}"
    )
    keys = [cache_key_for(value, revision) for value in inputs]

    result = [None] * len(texts)
    missing = []

    for index, key in enumerate(keys):
        cached = kb_get_cached_embedding(guild_id, key)

        if cached is None:
            missing.append(index)
        else:
            result[index] = cached

    if missing:
        blobs = await asyncio.to_thread(
            _call_embed, [inputs[index] for index in missing], task_type
        )

        for position, index in enumerate(missing):
            result[index] = blobs[position]
            kb_put_cached_embedding(guild_id, keys[index], blobs[position])

    return result, keys


def cosine_similarity(left, right):
    if not left or not right or len(left) != len(right):
        return 0.0

    dot = sum(a * b for a, b in zip(left, right))
    norm_a = sum(a * a for a in left) ** 0.5
    norm_b = sum(b * b for b in right) ** 0.5

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return dot / (norm_a * norm_b)


# --- RETRIEVAL ---
async def retrieve(guild_id, question):
    vectors, _ = await embed_texts(
        guild_id, [normalize_text(question)], "RETRIEVAL_QUERY"
    )
    query_vector = _embedding_values(vectors[0])
    rows = kb_fetch_vectors(guild_id)

    scored = []

    for chunk_id, doc_id, text, blob in rows:
        score = cosine_similarity(query_vector, _embedding_values(blob))

        if score >= config.RAG_MIN_SCORE:
            scored.append((score, chunk_id, doc_id, text))

    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[: config.RAG_TOP_K]


class KnowledgeCog(commands.Cog):
    """Server-scoped knowledge base and grounded question answering."""

    kb = app_commands.Group(
        name="kb",
        description="Manage this server's knowledge base.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot

    async def _require_guild(self, interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "❌ Ye command sirf server ke andar chal sakta hai.",
                ephemeral=True,
            )
            return None

        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "❌ Sirf Manage Server permission wale members ye command "
                "use kar sakte hain.",
                ephemeral=True,
            )
            return None

        return interaction.guild.id

    def _resolve_doc_id(self, guild_id, prefix):
        prefix = (prefix or "").strip()

        for row in kb_get_documents(guild_id):
            if row[0].startswith(prefix):
                return row[0]

        return None

    @kb.command(
        name="add",
        description="Add a document to this server's knowledge base.",
    )
    @app_commands.describe(
        title="Document title.",
        text="Document text (or attach a .txt/.md file).",
        attachment="Optional .txt/.md attachment.",
    )
    @app_commands.guild_only()
    async def kb_add(
        self,
        interaction: discord.Interaction,
        title: str,
        text: str = None,
        attachment: discord.Attachment = None,
    ):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        title = (title or "").strip()

        if not title:
            await interaction.response.send_message(
                "❌ Title zaroori hai.", ephemeral=True
            )
            return

        raw_text = (text or "").strip()

        if attachment is not None:
            name = (attachment.filename or "").lower()

            if not name.endswith((".txt", ".md", ".markdown")):
                await interaction.response.send_message(
                    "❌ Sirf .txt / .md attachments support hote hain.",
                    ephemeral=True,
                )
                return

            if attachment.size > config.RAG_MAX_DOC_BYTES:
                await interaction.response.send_message(
                    f"❌ File {config.RAG_MAX_DOC_BYTES} bytes se choti honi chahiye.",
                    ephemeral=True,
                )
                return

            try:
                data = await attachment.read()
                raw_text = data.decode("utf-8", errors="replace").strip()
            except Exception as error:
                logger.warning("Could not read KB attachment: %s", error)
                await interaction.response.send_message(
                    "❌ Attachment padhi nahi ja saki.", ephemeral=True
                )
                return

        if not raw_text:
            await interaction.response.send_message(
                "❌ Text ya attachment do mein se ek zaroori hai.",
                ephemeral=True,
            )
            return

        if len(raw_text.encode("utf-8")) > config.RAG_MAX_DOC_BYTES:
            await interaction.response.send_message(
                f"❌ Document {config.RAG_MAX_DOC_BYTES} bytes se chota hona chahiye.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        entitlement = get_entitlement(guild_id, interaction.user.id)
        docs, chunks = kb_document_counts(guild_id)
        doc_id = doc_id_for(guild_id, title)
        replacing = kb_get_document(guild_id, doc_id) is not None
        proposed_chunks = build_chunks(guild_id, doc_id, raw_text)

        max_docs = feature_limit(entitlement, "rag_max_docs", 10)
        max_chunks = feature_limit(entitlement, "rag_max_chunks", 500)

        if not replacing and docs >= max_docs:
            await interaction.followup.send(
                f"❌ Is server ki {max_docs} document limit poori ho gayi hai.",
                ephemeral=True,
            )
            return

        if len(proposed_chunks) > max_chunks:
            await interaction.followup.send(
                f"❌ Ye document {max_chunks} chunk limit se zyada hai.",
                ephemeral=True,
            )
            return

        try:
            blobs, keys = await embed_texts(
                guild_id,
                [chunk["normalized_text"] for chunk in proposed_chunks],
                "RETRIEVAL_DOCUMENT",
            )
        except APIError as error:
            logger.warning("KB embed failed: %s", error)
            await interaction.followup.send(
                "❌ Embedding service abhi available nahi hai. Thodi der baad try karo.",
                ephemeral=True,
            )
            return

        for chunk, blob, key in zip(proposed_chunks, blobs, keys):
            chunk["embedding"] = blob
            chunk["embed_input_hash"] = key.split(":", 1)[0]
            chunk["embed_model_revision"] = ":".join(key.split(":")[1:])

        kb_save_document(
            guild_id,
            {
                "doc_id": doc_id,
                "title": title,
                "source_ref": (
                    attachment.url if attachment is not None else "paste"
                ),
                "content_hash": text_hash(raw_text),
                "parser_version": config.PARSER_VERSION,
                "uploader_id": interaction.user.id,
                "doc_version": 1,
            },
            proposed_chunks,
        )

        await interaction.followup.send(
            f"✅ **{title}** index ho gaya ({len(proposed_chunks)} chunks). "
            f"Doc ID: `{doc_id[:8]}`",
            ephemeral=True,
        )

    @kb.command(
        name="list", description="List this server's knowledge documents."
    )
    @app_commands.guild_only()
    async def kb_list(self, interaction: discord.Interaction):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        rows = kb_get_documents(guild_id)

        if not rows:
            await interaction.response.send_message(
                "Is server ka knowledge base abhi khali hai.", ephemeral=True
            )
            return

        lines = [
            f"`{row[0][:8]}` — {row[1]}" for row in rows[:15]
        ]
        await interaction.response.send_message(
            "**Server knowledge base:**\n" + "\n".join(lines),
            ephemeral=True,
        )

    @kb.command(
        name="delete", description="Delete one document from this server's KB."
    )
    @app_commands.describe(doc_id="Document ID (short or full).")
    @app_commands.guild_only()
    async def kb_delete(self, interaction: discord.Interaction, doc_id: str):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        resolved = self._resolve_doc_id(guild_id, doc_id)

        if resolved is None:
            await interaction.response.send_message(
                "❌ Ye doc is server ke knowledge base me nahi hai.",
                ephemeral=True,
            )
            return

        kb_delete_document(guild_id, resolved)
        await interaction.response.send_message(
            "✅ Document aur uske chunks delete ho gaye.", ephemeral=True
        )

    @kb.command(
        name="clear", description="Clear this server's entire knowledge base."
    )
    @app_commands.describe(confirm="Type true to confirm deletion.")
    @app_commands.guild_only()
    async def kb_clear(self, interaction: discord.Interaction, confirm: bool = False):
        guild_id = await self._require_guild(interaction)

        if guild_id is None:
            return

        if not confirm:
            await interaction.response.send_message(
                "❌ Poori KB delete karne ke liye `/kb clear confirm:True` "
                "chalaayein.",
                ephemeral=True,
            )
            return

        kb_clear_guild(guild_id)
        await interaction.response.send_message(
            "✅ Is server ka knowledge base clear ho gaya.", ephemeral=True
        )

    @commands.hybrid_command(
        name="ask", description="Ask a question from this server's knowledge base."
    )
    @app_commands.describe(question="Your question.")
    async def ask(self, ctx, *, question: str):
        if ctx.guild is None:
            await ctx.send("❌ Ye command sirf server ke andar chal sakta hai.")
            return

        guild_id = ctx.guild.id
        started = time.monotonic()
        quota = check_quota(ctx.author.id, "rag_queries", guild_id)

        if not quota.allowed:
            await ctx.send(
                f"❌ Aaj ki {quota.limit} knowledge questions ki limit khatam "
                f"ho gayi. Limit {quota.reset_text} me reset hogi."
            )
            return

        question = (question or "").strip()

        if not question:
            await ctx.send("❌ Question likho.")
            return

        try:
            hits = await retrieve(guild_id, question)
        except APIError as error:
            logger.warning("KB retrieval failed: %s", error)
            await ctx.send(
                "❌ Knowledge search abhi available nahi hai. Thodi der baad try karo."
            )
            kb_log_query(
                guild_id, ctx.author.id, "error", _elapsed_ms(started), []
            )
            return

        if not hits:
            await ctx.send(ABSTAIN_TEXT)
            record_usage(ctx.author.id, "rag_queries", guild_id)
            kb_log_query(
                guild_id, ctx.author.id, "abstain", _elapsed_ms(started), []
            )
            return

        titles = {
            row[0]: row[1] for row in kb_get_documents(guild_id)
        }
        lines = []

        for index, (score, chunk_id, doc_id, text) in enumerate(hits, start=1):
            source = titles.get(doc_id, "document")
            lines.append(
                f"[A{index}] (source: {source})\n{text}"
            )

        context = "\n\n".join(lines)
        aliases = {f"A{index}": item[1] for index, item in enumerate(hits, 1)}
        state.kb_aliases[(guild_id, ctx.author.id)] = aliases

        system_prompt = (
            "Answer the user's question using ONLY the CONTEXT provided. "
            "Do not use outside knowledge. If the context is insufficient, "
            "reply exactly: \"" + ABSTAIN_TEXT + "\". "
            "Cite evidence with the short labels like [A1] that appear in "
            "the context.\n\n"
            + language_instruction_for(latest_user_text([{"role": "user", "content": question}]))
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": f"CONTEXT:\n{context}\n\nQUESTION:\n{question}",
            },
        ]

        try:
            answer = await asyncio.to_thread(generate_chat_reply, messages)
        except APIError as error:
            logger.warning("KB answer generation failed: %s", error)
            await ctx.send(
                "❌ Jawab abhi generate nahi ho paaya. Thodi der baad try karo."
            )
            kb_log_query(
                guild_id, ctx.author.id, "error", _elapsed_ms(started), []
            )
            return

        await ctx.send(answer)
        record_usage(ctx.author.id, "rag_queries", guild_id)
        kb_log_query(
            guild_id,
            ctx.author.id,
            "answered",
            _elapsed_ms(started),
            [item[1] for item in hits],
        )


def _elapsed_ms(started):
    return int((time.monotonic() - started) * 1000)


async def setup(bot):
    await bot.add_cog(KnowledgeCog(bot))
