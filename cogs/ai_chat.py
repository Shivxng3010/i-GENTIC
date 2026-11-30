"""AI chat cog: Gemini replies, image input, quota guard, /reset."""

import asyncio
import datetime
import logging
import re
import time

import discord
from discord.ext import commands
from google import genai
from google.genai import types
from google.genai.errors import APIError

import state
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

logger = logging.getLogger("i_GENTIC")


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
                "GEMINI_API_KEY invalid hai. .env me key check karke "
                "bot dobara run karo."
            )

        return (
            "Gemini ne request reject kar di (400). Message ya model "
            "settings check karo."
        )

    guidance = {
        401: (
            "GEMINI_API_KEY invalid ya missing hai. .env me key check "
            "karke bot dobara run karo."
        ),
        403: (
            "Gemini API ne is key ko permission nahi di. Google AI Studio "
            "me project access check karo."
        ),
        404: (
            f"Gemini model '{GEMINI_MODEL}' is key ke liye available nahi "
            "hai. GEMINI_MODEL check karo."
        ),
        429: (
            "Gemini quota ya rate limit aa gayi. Free-tier limits check "
            "karo aur thodi der baad try karo."
        ),
        500: "Gemini server error hai. Thodi der baad try karo.",
        503: "Gemini abhi overloaded hai. Thodi der baad try karo.",
    }

    return guidance.get(
        status, "Gemini request fail hui. Thodi der baad try karo."
    )


# --- PER-TURN LANGUAGE RULES ---
DEFAULT_LANGUAGE_DIRECTIVE = "Reply in clear, natural English."
HINGLISH_LANGUAGE_DIRECTIVE = (
    "Mirror the user's Hinglish (Latin-script Hindi): reply in the same "
    "romanized Hindi/Hinglish style."
)
HINDI_LANGUAGE_DIRECTIVE = (
    "Mirror the user's Hindi language and Devanagari script in your reply."
)
OTHER_LANGUAGE_DIRECTIVE = (
    "Mirror the user's language and script in your reply."
)

_HINGLISH_MARKERS = (
    "kya",
    "kyun",
    "kyon",
    "kaise",
    "kahin",
    "hai",
    "hain",
    "tha",
    "thi",
    "nahi",
    "nahin",
    "haan",
    "accha",
    "acha",
    "theek",
    "thik",
    "batao",
    "bataiye",
    "padhai",
    "padho",
    "yaar",
    "thoda",
    "thodi",
    "mujhe",
    "tum",
    "aap",
    "chahiye",
    "samajh",
    "karunga",
    "karungi",
    "raha",
    "rahi",
    "dekho",
    "bhai",
    "milta",
    "milti",
    "sab",
    "kuch",
    "aur",
    "abhi",
    "aaj",
    "kal",
    "chalo",
    "sirf",
    "bahut",
    "zyada",
)
_HINGLISH_RE = re.compile(
    r"\b(?:" + "|".join(_HINGLISH_MARKERS) + r")\b", re.IGNORECASE
)


def _has_devanagari(text) -> bool:
    return any("\u0900" <= char <= "\u097f" for char in text)


def _has_other_script(text) -> bool:
    return any(
        char.isalpha()
        and not char.isascii()
        and not ("\u0900" <= char <= "\u097f")
        for char in text
    )


def language_instruction_for(message_text) -> str:
    """Pick the language rule for the latest user message."""
    text = message_text or ""

    if _has_devanagari(text):
        return HINDI_LANGUAGE_DIRECTIVE

    if _has_other_script(text):
        return OTHER_LANGUAGE_DIRECTIVE

    if _HINGLISH_RE.search(text):
        return HINGLISH_LANGUAGE_DIRECTIVE

    return DEFAULT_LANGUAGE_DIRECTIVE


def latest_user_text(messages) -> str:
    """Latest user message wins when the user switches languages."""
    for message in reversed(messages or []):
        if message.get("role") == "user":
            return message.get("content") or ""

    return ""


def generate_chat_reply(messages):
    system_instruction, contents = split_chat_messages(messages)

    # Real chat turns carry our own prompt; custom callers keep theirs intact.
    if system_instruction == CHAT_SYSTEM_PROMPT:
        system_instruction = (
            f"{system_instruction}\n\n"
            f"{language_instruction_for(latest_user_text(messages))}"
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

    return answer.strip()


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


class AIChatCog(commands.Cog):
    """Gemini chat handling for configured channels and DMs."""

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message):
        # Ignore bots/webhooks, including our own replies, to prevent reply loops.
        if message.author.bot or message.webhook_id:
            return

        ctx = await self.bot.get_context(message)
        if ctx.prefix is not None:
            await self.bot.invoke(ctx)
            return

        if message.guild is not None:
            config = get_guild_config(message.guild.id)

            if message.channel.id not in config.chat_channel_ids:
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

        async def send_reply(text):
            await message.reply(
                text,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        if not GEMINI_API_KEY:
            await send_reply(
                "Gemini ke liye GEMINI_API_KEY .env me set karke bot dobara run karo."
            )
            return

        if key in state.chat_busy:
            await send_reply(
                "Pehle message ka jawab aa raha hai; uske baad agla message bhejo."
            )
            return

        request_id = object()
        state.chat_busy[key] = request_id

        try:
            if skipped_images:
                await send_reply(
                    f"⚠️ {skipped_images} image skip ho gayi "
                    "(sirf PNG/JPEG/WebP/GIF, ≤4 MB, max 3)."
                )

            guild_id = message.guild.id if message.guild is not None else None
            quota = await asyncio.to_thread(
                check_quota, message.author.id, "ai_messages", guild_id
            )

            if not quota.allowed:
                await send_reply(
                    f"❌ Aaj ki {quota.limit} AI messages ki limit khatam ho gayi. "
                    f"Limit {quota.reset_text} me reset hogi."
                )
                return

            history = list(state.chat_histories.get(key, []))
            user_message = {
                "role": "user",
                "content": message.content[:4000],
            }

            if images:
                user_message["images"] = images

            messages = [
                {"role": "system", "content": CHAT_SYSTEM_PROMPT},
                *history,
                user_message,
            ]

            async with message.channel.typing():
                answer = await asyncio.to_thread(generate_chat_reply, messages)

            if state.chat_busy.get(key) is not request_id:
                return

            # Increment sirf successful reply par; 503 ya kisi bhi error par nahi.
            try:
                await asyncio.to_thread(
                    record_usage, message.author.id, "ai_messages", guild_id
                )
            except Exception as error:
                logger.warning("Could not record AI usage: %s", error)

            for start in range(0, len(answer), 1900):
                if state.chat_busy.get(key) is not request_id:
                    return
                await send_reply(answer[start:start + 1900])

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
                await send_reply(gemini_error_guidance(error))

        except discord.HTTPException:
            logger.warning(
                "Could not deliver chat reply in channel %s",
                message.channel.id,
            )

        except Exception as error:
            logger.warning("AI chat failed: %s", type(error).__name__)

            if state.chat_busy.get(key) is request_id:
                await send_reply(
                    "Abhi AI se jawab nahi aa paaya. Thodi der baad try karo."
                )

        finally:
            if state.chat_busy.get(key) is request_id:
                state.chat_busy.pop(key, None)

    @commands.hybrid_command(
        name="reset",
        aliases=["clear", "newchat"],
        description="Clear your AI conversation in this channel or DM.",
    )
    async def reset_chat(self, ctx):
        """Clear your AI conversation in this channel or DM and start fresh."""
        key = (ctx.channel.id, ctx.author.id)
        state.chat_histories.pop(key, None)

        # Invalidate any pending reply so it cannot restore the old conversation.
        # The HTTP request may finish in its worker thread, but its result is ignored.
        state.chat_busy.pop(key, None)

        await ctx.send(
            "Conversation reset ho gayi! Tumhari is channel/DM ki AI memory clear hai. "
            "Ab nayi baat shuru karo. Discord ke purane messages delete nahi hue.",
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    await bot.add_cog(AIChatCog(bot))
