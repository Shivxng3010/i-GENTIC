"""Offline tests for i-GENTIC's English-only reply policy."""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_language_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "language.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402


class _Models:
    def __init__(self):
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text="ok", candidates=[])


def system_instruction_for(user_text, history=()):
    """Run the real chat path and return the system instruction Gemini sees."""
    messages = [
        {"role": "system", "content": app.CHAT_SYSTEM_PROMPT},
        *history,
        {"role": "user", "content": user_text},
    ]
    models = _Models()
    client = SimpleNamespace(models=models)

    with mock.patch.object(
        app.ai_chat, "get_gemini_client", return_value=client
    ):
        app.generate_chat_reply(messages)

    assert len(models.calls) == 1
    return models.calls[0]["config"].system_instruction


class TestLanguageRules(unittest.TestCase):
    def test_english_input_gets_english_policy(self):
        instruction = system_instruction_for("Explain photosynthesis simply.")

        self.assertIn(app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, instruction)
        self.assertIn("Always reply in clear, natural English", instruction)

    def test_short_ambiguous_and_nonnlinguistic_input_gets_english_policy(self):
        for text in ("hi", "hello", "ok", "hm", "🙂", "123", "😂", "print(1)"):
            with self.subTest(text=text):
                instruction = system_instruction_for(text)
                self.assertIn(
                    app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, instruction
                )

    def test_hinglish_input_still_gets_english_policy(self):
        instruction = system_instruction_for("kya kar rahe ho?")

        self.assertIn(app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, instruction)
        self.assertNotIn("Mirror the user's Hinglish", instruction)

    def test_hindi_input_still_gets_english_policy(self):
        instruction = system_instruction_for("तुम क्या कर रहे हो?")

        self.assertIn(app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, instruction)
        self.assertNotIn("Devanagari", instruction)

    def test_other_language_input_still_gets_english_policy(self):
        instruction = system_instruction_for("¿Qué pasa?")

        self.assertIn(app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, instruction)
        self.assertNotIn("Mirror the user's language", instruction)

    def test_latest_message_does_not_change_policy(self):
        hinglish_history = (
            {"role": "user", "content": "kya kar rahe ho?"},
            {"role": "assistant", "content": "I am studying."},
        )
        english_instruction = system_instruction_for(
            "Please answer in English.", history=hinglish_history
        )
        self.assertIn(
            app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, english_instruction
        )

        english_history = (
            {"role": "user", "content": "What are you studying?"},
            {"role": "assistant", "content": "I am studying biology."},
        )
        hinglish_instruction = system_instruction_for(
            "ab kya padhu?", history=english_history
        )
        self.assertIn(
            app.ai_chat.DEFAULT_LANGUAGE_DIRECTIVE, hinglish_instruction
        )

    def test_prompt_states_english_only_rule(self):
        prompt = app.CHAT_SYSTEM_PROMPT.lower()

        self.assertIn("always reply in clear, natural english", prompt)
        self.assertIn("regardless of the language or script", prompt)
        self.assertIn(
            "do not mirror hinglish, hindi, or any other language", prompt
        )
        self.assertIn("even if the user asks for another language", prompt)
        self.assertIn("identifiers", prompt)

    def test_custom_system_prompt_is_unchanged(self):
        messages = [
            {"role": "system", "content": "SYS PROMPT"},
            {"role": "user", "content": "kya kar rahe ho?"},
        ]
        models = _Models()
        client = SimpleNamespace(models=models)

        with mock.patch.object(
            app.ai_chat, "get_gemini_client", return_value=client
        ):
            app.generate_chat_reply(messages)

        self.assertEqual(
            models.calls[0]["config"].system_instruction,
            "SYS PROMPT",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
