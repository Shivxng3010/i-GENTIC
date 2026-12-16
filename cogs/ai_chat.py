"""AI chat cog: Gemini replies, image input, quota guard, /reset."""

import asyncio
import datetime
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands
from google import genai
from google.genai import types
from google.genai.errors import APIError

import modules_runtime
import state
import usage_caps
from config import (
    ALLOWED_IMAGE_MIMES,
    CHAT_SYSTEM_PROMPT,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    IMAGE_ONLY_CAPTION,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_MESSAGE,
    MULTI_IMAGE_CAPTION,
)
from db import (
    check_quota,
    get_guild_config,
    record_usage,
)
from son_meme_pools import pick_error_son_meme, pick_normal_son_meme

try:
    from onboarding_threads import is_member_chat_thread
except ImportError:
    try:
        from db import is_member_chat_thread
    except ImportError:
        from db import get_onboarding_thread

        async def is_member_chat_thread(
            guild_id, channel_id, user_id
        ) -> bool:
            row = await get_onboarding_thread(guild_id, user_id)
            return row is not None and row[0] == channel_id

logger = logging.getLogger("i_GENTIC")

_UNSET = object()

AI_ERROR_FALLBACK_TEXT = (
    "The AI could not answer right now. Please try again in a moment."
)


_gemini_client = None


def get_gemini_client():
    global _gemini_client

    if _gemini_client is None:
        _gemini_client = genai.Client(api_key=GEMINI_API_KEY)

    return _gemini_client


async def prepare_image_attachments(attachments):
    """Discord attachments -> Gemini-ready image dicts + skipped count."""
    attachments = list(attachments or [])
    images = []
    skipped = 0

    for attachment in attachments:
        if len(images) >= MAX_IMAGES_PER_MESSAGE:
            skipped += 1
            continue

        mime_type = getattr(attachment, "content_type", None)

        try:
            size = int(getattr(attachment, "size", 0) or 0)
        except (TypeError, ValueError):
            size = 0

        if mime_type not in ALLOWED_IMAGE_MIMES or (
            size and size > MAX_IMAGE_BYTES
        ):
            skipped += 1
            continue

        try:
            data = await attachment.read()
        except Exception:
            skipped += 1
            continue

        if not data or len(data) > MAX_IMAGE_BYTES:
            skipped += 1
            continue

        images.append({"data": data, "mime_type": mime_type})

    return images, skipped


def split_chat_messages(messages):
    """OpenAI-style messages -> (system_instruction, Gemini contents)."""
    system_parts = []
    contents = []

    for message in messages:
        role = message.get("role")
        text = message.get("content") or ""

        if role == "system":
            system_parts.append(text)
        elif role == "assistant":
            contents.append(
                types.Content(role="model", parts=[types.Part(text=text)])
            )
        else:
            image_parts = []

            for image in message.get("images") or []:
                try:
                    image_parts.append(
                        types.Part.from_bytes(
                            data=image["data"],
                            mime_type=image["mime_type"],
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue

            if not text and image_parts:
                text = (
                    MULTI_IMAGE_CAPTION
                    if len(image_parts) > 1
                    else IMAGE_ONLY_CAPTION
                )

            parts = [types.Part(text=text)] + image_parts
            contents.append(types.Content(role="user", parts=parts))

    return "\n\n".join(system_parts), contents


def _is_transient_gemini_error(error) -> bool:
    if getattr(error, "code", None) == 503:
        return True

    detail = (getattr(error, "message", "") or "").lower()
    return "overload" in detail or "503" in detail


def gemini_error_guidance(error) -> str:
    status = getattr(error, "code", None)
    detail = (getattr(error, "message", "") or "").lower()

    if status == 400:
        if "api key" in detail or "api_key" in detail:
            return (
                "GEMINI_API_KEY is invalid. Check the key in .env and "
                "restart the bot."
            )

        return (
            "Gemini rejected the request (400). Check the message and "
            "model settings."
        )

    guidance = {
        401: (
            "GEMINI_API_KEY is invalid or missing. Check the key in .env "
            "and restart the bot."
        ),
        403: (
            "This key does not have permission for the Gemini API. Check "
            "project access in Google AI Studio."
        ),
        404: (
            f"The Gemini model '{GEMINI_MODEL}' is not available for this "
            "key. Check GEMINI_MODEL."
        ),
        429: (
            "The Gemini quota or rate limit was reached. Check the "
            "free-tier limits and try again later."
        ),
        500: "Gemini had a server error. Please try again later.",
        503: "Gemini is overloaded right now. Please try again later.",
    }

    return guidance.get(
        status, "The Gemini request failed. Please try again later."
    )


# --- LANGUAGE POLICY ---
DEFAULT_LANGUAGE_DIRECTIVE = (
    "Always reply in clear, natural English, regardless of the language or "
    "script the user writes in. Even if the user asks for another language, "
    "reply in English. Do not mirror Hinglish, Hindi, or any other language."
)


def language_instruction_for(_message_text=None) -> str:
    """Return the English-only policy for every user message."""
    return DEFAULT_LANGUAGE_DIRECTIVE


def _estimate_tokens(chars):
    """Rough fallback: about four characters per token."""
    return max(1, chars // 4) if chars > 0 else 0


def estimate_usage(messages, answer):
    """Approximate token usage when Gemini metadata is unavailable."""
    prompt_chars = sum(
        len(message.get("content", ""))
        for message in messages
        if isinstance(message.get("content"), str)
    )
    return {
        "input_tokens": _estimate_tokens(prompt_chars),
        "output_tokens": _estimate_tokens(len(answer or "")),
    }


def _usage_from_response(response, messages, answer):
    """Prompt/completion tokens, including billed thinking tokens."""
    meta = getattr(response, "usage_metadata", None)
    input_tokens = getattr(meta, "prompt_token_count", None)
    output_tokens = getattr(meta, "candidates_token_count", None)
    thoughts = getattr(meta, "thoughts_token_count", None) or 0

    if input_tokens is None or output_tokens is None:
        estimate = estimate_usage(messages, answer)

        if input_tokens is None:
            input_tokens = estimate["input_tokens"]

        if output_tokens is None:
            output_tokens = estimate["output_tokens"]

    return {
        "input_tokens": max(0, int(input_tokens or 0)),
        "output_tokens": max(0, int(output_tokens or 0))
        + max(0, int(thoughts or 0)),
    }


def split_generation_result(result, messages):
    """Accept (answer, usage) from real calls or a plain string from mocks."""
    if isinstance(result, tuple) and len(result) == 2:
        answer, usage = result
    else:
        answer, usage = result, None

    if not isinstance(usage, dict):
        usage = estimate_usage(messages, answer)

    return answer, {
        "input_tokens": max(0, int(usage.get("input_tokens") or 0)),
        "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
    }


def generate_chat_reply(messages, with_usage=False):
    system_instruction, contents = split_chat_messages(messages)

    # Real chat turns carry our own prompt; custom callers keep theirs intact.
    if system_instruction.startswith(CHAT_SYSTEM_PROMPT):
        system_instruction = (
            f"{system_instruction}\n\n{DEFAULT_LANGUAGE_DIRECTIVE}"
        )

    config = types.GenerateContentConfig(
        system_instruction=system_instruction or None,
        max_output_tokens=4096,
    )

    # 503/overload hai to chhoti backoff ke saath do baar dobara try karo.
    for attempt in range(3):
        try:
            response = get_gemini_client().models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=config,
            )
            break
        except APIError as error:
            if attempt < 2 and _is_transient_gemini_error(error):
                time.sleep(1 if attempt == 0 else 2)
                continue
            raise

    candidates = response.candidates or []

    if (
        candidates
        and candidates[0].finish_reason == types.FinishReason.MAX_TOKENS
    ):
        raise ValueError("AI response exceeded completion budget")

    answer = response.text

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Empty AI response")

    answer = answer.strip()

    if with_usage:
        return answer, _usage_from_response(response, messages, answer)

    return answer


def bot_user_id():
    return getattr(getattr(state.active_bot, "user", None), "id", None)


def is_human_reply(message, bot_id) -> bool:
    """True when a message replies to anyone other than the bot."""
    reference = getattr(message, "reference", None)

    if reference is None:
        return False

    resolved = getattr(reference, "resolved", None)
    author = getattr(resolved, "author", None) if resolved is not None else None

    if author is None:
        author = getattr(message, "referred_user", None)

    if author is None:
        # Reply target resolve na ho paaye to bhi quota bachane ke liye skip.
        return True

    return getattr(author, "id", None) != bot_id


async def is_ai_chat_allowed(message, config) -> bool:
    """True for configured AI channels or the author's own onboarding chat thread."""
    if message.channel.id in config.chat_channel_ids:
        return True

    channel = message.channel

    if (
        config.onboarding_enabled
        and isinstance(channel, discord.Thread)
        and getattr(channel, "parent_id", None)
        == config.onboarding_chat_channel_id
    ):
        return await is_member_chat_thread(
            message.guild.id, channel.id, message.author.id
        )

    return False


class AIChatCog(commands.Cog):
    """Gemini chat handling for configured channels and DMs."""

    # Class-level group so CogMeta binds ``reset_chat`` to the cog instance.
    # A module-level group added with ``tree.add_command`` leaves
    # ``binding = None``, so discord.py would call reset_chat(interaction)
    # without self and report CommandSignatureMismatch.
    ai_group = app_commands.Group(
        name="ai",
        description="AI chat controls.",
    )

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message):
        # Ignore bots/webhooks, including our own replies, to prevent reply loops.
        if message.author.bot or message.webhook_id:
            return

        ctx = await self.bot.get_context(message)
        if ctx.prefix is not None:
            # Prefix commands (including !entitlement) are handled once by
            # Bot.process_commands; AI chat must never reply to them.
            return

        if message.guild is not None and not modules_runtime.is_module_enabled(
            message.guild.id, "ai.chat"
        ):
            return

        if message.guild is not None:
            config = get_guild_config(message.guild.id)

            if not await is_ai_chat_allowed(message, config):
                return

        # Do logon ki aapasi baat par AI trigger mat karo; quota bachega.
        if is_human_reply(message, bot_user_id()):
            return

        images, skipped_images = await prepare_image_attachments(
            getattr(message, "attachments", ())
        )

        if not message.content.strip() and not images:
            return

        key = (message.channel.id, message.author.id)
        guild_id = message.guild.id if message.guild is not None else None

        async def send_reply(text, *, error=False, file=_UNSET):
            attachment = file

            if attachment is _UNSET:
                if guild_id is not None and not modules_runtime.is_module_enabled(
                    guild_id, "ai.memes"
                ):
                    attachment = None
                else:
                    picker = (
                        pick_error_son_meme if error else pick_normal_son_meme
                    )
                    attachment = await asyncio.to_thread(picker, guild_id)

            try:
                await message.reply(
                    text,
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                    file=attachment,
                )
            except discord.HTTPException:
                if attachment is not None:
                    attachment.close()

                await message.reply(
                    text,
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )

        if not GEMINI_API_KEY:
            await send_reply(
                "Set GEMINI_API_KEY in .env and restart the bot to use Gemini.",
                error=True,
            )
            return

        if key in state.chat_busy:
            await send_reply(
                "Please wait for the current reply before sending another "
                "message.",
                error=True,
            )
            return

        request_id = object()
        state.chat_busy[key] = request_id

        try:
            if skipped_images:
                await send_reply(
                    f"⚠️ Skipped {skipped_images} image(s) "
                    "(only PNG/JPEG/WebP/GIF, ≤4 MB, max 3).",
                    error=True,
                )

            quota = await asyncio.to_thread(
                check_quota, message.author.id, "ai_messages", guild_id
            )

            if not quota.allowed:
                await send_reply(
                    usage_caps.append_cta(
                        f"❌ The daily limit of {quota.limit} AI messages has "
                        f"been reached. It resets in {quota.reset_text}."
                    ),
                    error=True,
                )
                return

            if guild_id is not None:
                cap = await asyncio.to_thread(
                    usage_caps.check_guild_cap, guild_id
                )

                if not cap.allowed:
                    await send_reply(
                        usage_caps.cap_block_message(cap), error=True
                    )
                    return

            system_prompt = CHAT_SYSTEM_PROMPT

            if guild_id is not None and message.content.strip():
                # Local import: cogs.knowledge imports this module at load.
                from cogs.knowledge import kb_context_for

                kb = await kb_context_for(guild_id, message.content)

                if kb is not None:
                    kb_context, aliases = kb
                    system_prompt = (
                        f"{CHAT_SYSTEM_PROMPT}\n\n"
                        "When the server knowledge base context below is "
                        "relevant, answer from it and cite labels like "
                        f"[A1]. Otherwise answer normally.\n\n{kb_context}"
                    )
                    state.kb_aliases[(guild_id, message.author.id)] = aliases

            history = list(state.chat_histories.get(key, []))
            user_message = {
                "role": "user",
                "content": message.content[:4000],
            }

            if images:
                user_message["images"] = images

            messages = [
                {"role": "system", "content": system_prompt},
                *history,
                user_message,
            ]

            async with message.channel.typing():
                result = await asyncio.to_thread(
                    generate_chat_reply, messages, True
                )

            answer, usage = split_generation_result(result, messages)

            if state.chat_busy.get(key) is not request_id:
                return

            # Increment sirf successful reply par; 503 ya kisi bhi error par nahi.
            try:
                await asyncio.to_thread(
                    record_usage, message.author.id, "ai_messages", guild_id
                )

                if guild_id is not None:
                    await asyncio.to_thread(
                        usage_caps.record_ai_usage,
                        guild_id,
                        "ai.chat",
                        usage["input_tokens"],
                        usage["output_tokens"],
                    )
            except Exception as error:
                logger.warning("Could not record AI usage: %s", error)

            for index, start in enumerate(range(0, len(answer), 1900)):
                if state.chat_busy.get(key) is not request_id:
                    return

                chunk = answer[start:start + 1900]

                if index == 0:
                    # Roll once per response; later chunks stay text-only.
                    await send_reply(chunk)
                else:
                    await send_reply(chunk, file=None)

            if state.chat_busy.get(key) is not request_id:
                return

            # Images history me store mat karo; blobs memory mein na rahein.
            state.chat_histories[key] = (
                history
                + [
                    {"role": "user", "content": user_message["content"]},
                    {"role": "assistant", "content": answer},
                ]
            )[-12:]

            state.chat_histories.move_to_end(key)

            while len(state.chat_histories) > 200:
                state.chat_histories.popitem(last=False)

        except APIError as error:
            logger.warning(
                "Gemini chat request failed (HTTP %s)",
                getattr(error, "code", None),
            )

            if state.chat_busy.get(key) is request_id:
                await send_reply(gemini_error_guidance(error), error=True)

        except discord.HTTPException:
            logger.warning(
                "Could not deliver chat reply in channel %s",
                message.channel.id,
            )

        except Exception as error:
            logger.warning("AI chat failed: %s", type(error).__name__)

            if state.chat_busy.get(key) is request_id:
                await send_reply(AI_ERROR_FALLBACK_TEXT, error=True)

        finally:
            if state.chat_busy.get(key) is request_id:
                state.chat_busy.pop(key, None)

    @ai_group.command(
        name="reset",
        description="Clear your AI conversation in this channel or DM.",
    )
    @modules_runtime.require_module("ai.chat")
    async def reset_chat(self, interaction: discord.Interaction):
        """Clear your AI conversation in this channel or DM and start fresh."""
        key = (interaction.channel_id, interaction.user.id)
        state.chat_histories.pop(key, None)

        # Invalidate any pending reply so it cannot restore the old conversation.
        # The HTTP request may finish in its worker thread, but its result is ignored.
        state.chat_busy.pop(key, None)

        text = (
            "Conversation reset! Your AI memory for this channel/DM has "
            "been cleared. Start a new conversation. Old Discord messages "
            "were not deleted."
        )
        guild_id = (
            interaction.guild.id if interaction.guild is not None else None
        )
        meme = await asyncio.to_thread(pick_normal_son_meme, guild_id)

        try:
            await interaction.response.send_message(
                text,
                allowed_mentions=discord.AllowedMentions.none(),
                file=meme,
            )
        except discord.HTTPException:
            if meme is not None:
                meme.close()

            await interaction.response.send_message(
                text,
                allowed_mentions=discord.AllowedMentions.none(),
            )


async def _disable_ai_chat(guild_id):
    """Forget this guild's channel histories; DMs and other guilds stay."""
    bot = state.active_bot
    guild = bot.get_guild(guild_id) if bot is not None else None
    channel_ids = (
        {channel.id for channel in guild.channels}
        if guild is not None
        else set()
    )

    for key in [key for key in state.chat_histories if key[0] in channel_ids]:
        state.chat_histories.pop(key, None)
        state.chat_busy.pop(key, None)


async def setup(bot):
    modules_runtime.register_disable_hook("ai.chat", _disable_ai_chat)
    await bot.add_cog(AIChatCog(bot))