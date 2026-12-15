"""Phase 9 offline tests: per-guild SON meme pools."""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP_DIR = tempfile.mkdtemp(prefix="igentic_phase9_")

os.environ.setdefault(
    "IGENTIC_DB_PATH", os.path.join(TMP_DIR, "phase9.db")
)
os.environ["DISCORD_BOT_TOKEN"] = "test-token-not-real"
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

import i_GENTIC as app  # noqa: E402
import son_meme_pools as pools  # noqa: E402

GUILD_A = 910000000000000001
GUILD_B = 910000000000000002
USER_ID = 910000000000030001


class StubRng:
    """Deterministic randrange/choice stub with call recording."""

    def __init__(self, rolls=(), choice_index=0):
        self.rolls = list(rolls)
        self.choice_index = choice_index
        self.randrange_calls = []
        self.choice_calls = []

    def randrange(self, stop):
        self.randrange_calls.append(stop)

        if not self.rolls:
            raise AssertionError("randrange must not be called")

        return self.rolls.pop(0)

    def choice(self, sequence):
        sequence = list(sequence)
        self.choice_calls.append(sequence)
        return sequence[self.choice_index]


def file_bytes(file):
    try:
        return file.fp.read()
    finally:
        file.close()


class PoolTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="igentic_phase9_pool_"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def make_image(self, guild_id, pool, name, data=b"image-bytes"):
        folder = pools.guild_pool_dir(guild_id, pool, self.root)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(data)
        return path


class TestPoolHelpers(PoolTestCase):
    def test_guild_pool_dir_is_isolated_and_validated(self):
        normal_a = pools.guild_pool_dir(GUILD_A, "normal", self.root)
        normal_b = pools.guild_pool_dir(GUILD_B, "normal", self.root)
        error_a = pools.guild_pool_dir(GUILD_A, "error", self.root)

        self.assertNotEqual(normal_a, normal_b)
        self.assertNotEqual(normal_a, error_a)
        self.assertEqual(normal_a.name, "normal")
        self.assertEqual(error_a.name, "error")
        self.assertIn(str(GUILD_A), str(normal_a))

        for bad_pool in ("other", "../normal", "normal/error", ""):
            with self.subTest(pool=bad_pool):
                with self.assertRaises(ValueError):
                    pools.guild_pool_dir(GUILD_A, bad_pool, self.root)

    def test_init_creates_both_pools_idempotently(self):
        normal_dir, error_dir = pools.init_guild_son_pools(
            GUILD_A, self.root
        )

        self.assertTrue(normal_dir.is_dir())
        self.assertTrue(error_dir.is_dir())

        again_normal, again_error = pools.init_guild_son_pools(
            GUILD_A, self.root
        )

        self.assertEqual(normal_dir, again_normal)
        self.assertEqual(error_dir, again_error)

    def test_relative_root_resolves_against_project_root(self):
        path = pools.guild_pool_dir(
            GUILD_A, "normal", "assets/son_memes_relative_test"
        )
        expected = (
            Path(pools.__file__).resolve().parent
            / "assets"
            / "son_memes_relative_test"
            / str(GUILD_A)
            / "normal"
        )

        self.assertEqual(path, expected)

    def test_count_pool_images_ignores_invalid_files(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        self.make_image(GUILD_A, "normal", "b.jpg", b"b")
        self.make_image(GUILD_A, "normal", "empty.png", b"")
        self.make_image(GUILD_A, "normal", "note.txt", b"text")

        self.assertEqual(
            pools.count_pool_images(GUILD_A, "normal", self.root), 2
        )
        self.assertEqual(
            pools.count_pool_images(GUILD_B, "normal", self.root), 0
        )
        self.assertEqual(
            pools.count_pool_images(None, "normal", self.root), 0
        )


class TestNormalPick(PoolTestCase):
    def test_hit_returns_file_and_rolls_once(self):
        self.make_image(GUILD_A, "normal", "a.png", b"normal-a")
        rng = StubRng(rolls=[0])

        file = pools.pick_normal_son_meme(
            GUILD_A, self.root, odds=30, rng=rng
        )

        self.assertIsNotNone(file)
        self.assertEqual(file_bytes(file), b"normal-a")
        self.assertEqual(rng.randrange_calls, [30])
        self.assertEqual(len(rng.choice_calls), 1)

    def test_miss_returns_none_without_choice(self):
        self.make_image(GUILD_A, "normal", "a.png", b"normal-a")
        rng = StubRng(rolls=[1])

        self.assertIsNone(
            pools.pick_normal_son_meme(GUILD_A, self.root, rng=rng)
        )
        self.assertEqual(rng.randrange_calls, [30])
        self.assertEqual(rng.choice_calls, [])

    def test_invalid_and_empty_files_are_skipped(self):
        self.make_image(GUILD_A, "normal", "empty.png", b"")
        self.make_image(GUILD_A, "normal", "note.txt", b"text")
        self.make_image(GUILD_A, "normal", "ok.JPG", b"upper-ext")

        file = pools.pick_normal_son_meme(
            GUILD_A, self.root, rng=StubRng(rolls=[0])
        )

        self.assertIsNotNone(file)
        self.assertEqual(file_bytes(file), b"upper-ext")

    def test_missing_and_empty_pools_return_none(self):
        self.assertIsNone(
            pools.pick_normal_son_meme(
                GUILD_A, self.root, rng=StubRng(rolls=[0])
            )
        )

        pools.guild_pool_dir(GUILD_A, "normal", self.root).mkdir(
            parents=True
        )

        self.assertIsNone(
            pools.pick_normal_son_meme(
                GUILD_A, self.root, rng=StubRng(rolls=[0])
            )
        )

    def test_dm_and_non_positive_odds_return_none_without_roll(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        dm_rng = StubRng()

        self.assertIsNone(
            pools.pick_normal_son_meme(None, self.root, rng=dm_rng)
        )
        self.assertEqual(dm_rng.randrange_calls, [])

        odds_rng = StubRng()

        self.assertIsNone(
            pools.pick_normal_son_meme(
                GUILD_A, self.root, odds=0, rng=odds_rng
            )
        )
        self.assertEqual(odds_rng.randrange_calls, [])


class TestErrorPick(PoolTestCase):
    def test_always_attaches_without_randrange(self):
        self.make_image(GUILD_A, "error", "err.png", b"error-a")
        rng = StubRng(choice_index=0)

        file = pools.pick_error_son_meme(GUILD_A, self.root, rng=rng)

        self.assertIsNotNone(file)
        self.assertEqual(file_bytes(file), b"error-a")
        self.assertEqual(rng.randrange_calls, [])
        self.assertEqual(len(rng.choice_calls), 1)

    def test_missing_pool_and_dm_return_none(self):
        rng = StubRng()

        self.assertIsNone(
            pools.pick_error_son_meme(GUILD_A, self.root, rng=rng)
        )
        self.assertIsNone(
            pools.pick_error_son_meme(None, self.root, rng=rng)
        )
        self.assertEqual(rng.randrange_calls, [])

    def test_pools_do_not_mix_between_guilds(self):
        self.make_image(GUILD_A, "error", "a.png", b"error-A")
        self.make_image(GUILD_B, "error", "b.png", b"error-B")

        file_a = pools.pick_error_son_meme(
            GUILD_A, self.root, rng=StubRng()
        )
        file_b = pools.pick_error_son_meme(
            GUILD_B, self.root, rng=StubRng()
        )

        self.assertEqual(file_bytes(file_a), b"error-A")
        self.assertEqual(file_bytes(file_b), b"error-B")


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.deferred = []

    async def send_message(self, content, **kwargs):
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        self.deferred.append(kwargs)


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content, **kwargs):
        self.messages.append((content, kwargs))


class FakePermissions:
    def __init__(self, manage_guild=True):
        self.manage_guild = manage_guild


class FakeUser:
    def __init__(self, manage_guild=True):
        self.id = USER_ID
        self.guild_permissions = FakePermissions(manage_guild)


class FakeInteraction:
    def __init__(self, guild_id=GUILD_A, manage_guild=True):
        self.guild = (
            SimpleNamespace(id=guild_id) if guild_id is not None else None
        )
        self.user = FakeUser(manage_guild)
        self.response = FakeResponse()
        self.followup = FakeFollowup()


class FakeAttachment:
    def __init__(self, filename, data=b"meme-bytes", size=None):
        self.filename = filename
        self.data = data
        self.size = len(data) if size is None else size

    async def read(self):
        return self.data


class CommandTestCase(PoolTestCase):
    def setUp(self):
        super().setUp()
        self.cog = app.bot.get_cog("SonMemeCog")
        self.assertIsNotNone(self.cog)
        app.state.module_enabled_cache.clear()

        for guild_id in (GUILD_A, GUILD_B):
            app.modules_runtime.seed_guild(guild_id, legacy=True)

        self.patch = mock.patch.object(
            app.son_memes, "DEFAULT_ROOT", str(self.root)
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def invoke(self, name, interaction, *args):
        command = self.cog.son_pool.get_command(name)
        self.assertIsNotNone(command)
        asyncio.run(command.callback(self.cog, interaction, *args))
        return interaction


class TestSonPoolCommands(CommandTestCase):
    def test_init_creates_folders(self):
        interaction = self.invoke("init", FakeInteraction())

        normal_dir = pools.guild_pool_dir(GUILD_A, "normal", self.root)
        error_dir = pools.guild_pool_dir(GUILD_A, "error", self.root)

        self.assertTrue(normal_dir.is_dir())
        self.assertTrue(error_dir.is_dir())
        self.assertIn("SON meme pools ready", interaction.response.messages[0][0])
        self.assertTrue(interaction.response.messages[0][1].get("ephemeral"))

    def test_add_saves_image_and_avoids_name_collisions(self):
        first = self.invoke(
            "add", FakeInteraction(), "normal", FakeAttachment("meme.png", b"one")
        )
        second = self.invoke(
            "add", FakeInteraction(), "normal", FakeAttachment("meme.png", b"two")
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertEqual((folder / "meme.png").read_bytes(), b"one")
        self.assertEqual((folder / "meme_1.png").read_bytes(), b"two")
        self.assertIn("Saved", first.response.messages[0][0])
        self.assertIn("**normal**", second.response.messages[0][0])

    def test_add_rejects_invalid_extension(self):
        interaction = self.invoke(
            "add", FakeInteraction(), "normal", FakeAttachment("notes.txt")
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertFalse(folder.exists())
        self.assertIn("Only PNG", interaction.response.messages[0][0])

    def test_add_rejects_oversize_and_empty_files(self):
        oversize = self.invoke(
            "add",
            FakeInteraction(),
            "normal",
            FakeAttachment(
                "big.png", b"x", size=app.son_memes.MAX_SON_MEME_BYTES + 1
            ),
        )
        empty = self.invoke(
            "add", FakeInteraction(), "error", FakeAttachment("empty.png", b"")
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)
        error_folder = pools.guild_pool_dir(GUILD_A, "error", self.root)

        self.assertFalse(folder.exists())
        self.assertFalse(error_folder.exists())
        self.assertIn("8 MB or smaller", oversize.response.messages[0][0])
        self.assertIn("empty", empty.response.messages[0][0])

    def test_status_reports_counts_and_odds(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        self.make_image(GUILD_A, "normal", "b.png", b"b")
        self.make_image(GUILD_A, "error", "e.png", b"e")

        interaction = self.invoke("status", FakeInteraction())
        content = interaction.response.messages[0][0]

        self.assertIn("normal: **2**", content)
        self.assertIn("error: **1**", content)
        self.assertIn("1 in 30", content)

    def test_list_shows_pool_files(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        self.make_image(GUILD_A, "error", "e.png", b"e")

        normal = self.invoke("list", FakeInteraction(), "normal")
        error = self.invoke("list", FakeInteraction(), "error")

        self.assertIn("a.png", normal.response.messages[0][0])
        self.assertIn("e.png", error.response.messages[0][0])

    def test_list_empty_pool(self):
        interaction = self.invoke("list", FakeInteraction(), "normal")

        self.assertIn("empty", interaction.response.messages[0][0])

    def test_show_sends_selected_image(self):
        self.make_image(GUILD_A, "normal", "a.png", b"show-me")

        interaction = self.invoke(
            "show", FakeInteraction(), "normal", "a.png"
        )

        content, kwargs = interaction.response.messages[0]

        self.assertIn("a.png", content)
        self.assertIsNotNone(kwargs.get("file"))
        self.assertEqual(file_bytes(kwargs["file"]), b"show-me")

    def test_show_missing_or_traversal_file_is_rejected(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")

        missing = self.invoke(
            "show", FakeInteraction(), "normal", "missing.png"
        )
        traversal = self.invoke(
            "show", FakeInteraction(), "normal", "../normal/a.png"
        )

        self.assertIsNone(missing.response.messages[0][1].get("file"))
        self.assertIsNone(traversal.response.messages[0][1].get("file"))
        self.assertIn("not found", missing.response.messages[0][0])

    def test_show_rejects_non_admin(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")

        interaction = self.invoke(
            "show", FakeInteraction(manage_guild=False), "normal", "a.png"
        )

        self.assertIn("Manage Server", interaction.response.messages[0][0])

    def test_remove_deletes_only_requested_file(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        self.make_image(GUILD_A, "normal", "b.png", b"b")

        interaction = self.invoke(
            "remove", FakeInteraction(), "normal", "a.png"
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertFalse((folder / "a.png").exists())
        self.assertTrue((folder / "b.png").exists())
        self.assertIn(
            "Deleted", interaction.response.messages[0][0]
        )

    def test_remove_missing_or_traversal_file_is_rejected(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")

        missing = self.invoke(
            "remove", FakeInteraction(), "normal", "missing.png"
        )
        traversal = self.invoke(
            "remove", FakeInteraction(), "normal", "../normal/a.png"
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertTrue((folder / "a.png").exists())
        self.assertIn("not found", missing.response.messages[0][0])
        self.assertIn("not found", traversal.response.messages[0][0])

    def test_clear_requires_confirmation(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")

        interaction = self.invoke(
            "clear", FakeInteraction(), "normal", False
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertTrue((folder / "a.png").exists())
        self.assertIn("Cancel", interaction.response.messages[0][0])

    def test_clear_only_removes_selected_pool(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")
        self.make_image(GUILD_A, "normal", "b.png", b"b")
        self.make_image(GUILD_A, "error", "e.png", b"e")

        interaction = self.invoke(
            "clear", FakeInteraction(), "normal", True
        )

        normal = pools.guild_pool_dir(GUILD_A, "normal", self.root)
        error = pools.guild_pool_dir(GUILD_A, "error", self.root)

        self.assertEqual(list(normal.iterdir()), [])
        self.assertTrue((error / "e.png").exists())
        self.assertIn("**2**", interaction.response.messages[0][0])

    def test_clear_empty_pool_reports_zero(self):
        interaction = self.invoke(
            "clear", FakeInteraction(), "normal", True
        )

        self.assertIn("**0**", interaction.response.messages[0][0])

    def test_delete_commands_reject_non_admin(self):
        self.make_image(GUILD_A, "normal", "a.png", b"a")

        interaction = self.invoke(
            "clear", FakeInteraction(manage_guild=False), "normal", True
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertTrue((folder / "a.png").exists())
        self.assertIn("Manage Server", interaction.response.messages[0][0])

    def test_non_admin_is_rejected(self):
        interaction = self.invoke(
            "init", FakeInteraction(manage_guild=False)
        )

        folder = pools.guild_pool_dir(GUILD_A, "normal", self.root)

        self.assertFalse(folder.exists())
        self.assertIn("Manage Server", interaction.response.messages[0][0])

    def test_dm_is_rejected(self):
        interaction = self.invoke("status", FakeInteraction(guild_id=None))

        self.assertIn(
            "inside a server", interaction.response.messages[0][0]
        )

    def test_test_command_sends_real_error_with_error_meme(self):
        self.make_image(GUILD_A, "error", "err.png", b"err-bytes")

        interaction = self.invoke("test", FakeInteraction())

        self.assertTrue(interaction.response.deferred)
        content, kwargs = interaction.followup.messages[0]

        self.assertEqual(content, app.ai_chat.AI_ERROR_FALLBACK_TEXT)
        self.assertIsNotNone(kwargs.get("file"))
        self.assertEqual(file_bytes(kwargs["file"]), b"err-bytes")

    def test_test_command_without_error_pool_still_sends_text(self):
        interaction = self.invoke("test", FakeInteraction())

        content, kwargs = interaction.followup.messages[0]

        self.assertEqual(content, app.ai_chat.AI_ERROR_FALLBACK_TEXT)
        self.assertIsNone(kwargs.get("file"))

    def test_test_command_rejects_non_admin(self):
        interaction = self.invoke("test", FakeInteraction(manage_guild=False))

        self.assertFalse(interaction.response.deferred)
        self.assertEqual(interaction.followup.messages, [])
        self.assertIn("Manage Server", interaction.response.messages[0][0])


class TestCommandTree(unittest.TestCase):
    def test_memes_group_and_subcommands(self):
        group = app.bot.tree.get_command("memes")

        self.assertIsNotNone(group)
        self.assertEqual(
            {child.name for child in group.commands},
            {
                "add",
                "clear",
                "init",
                "list",
                "remove",
                "show",
                "status",
                "test",
            },
        )
        self.assertTrue(group.default_permissions.manage_guild)
        self.assertTrue(group.guild_only)


if __name__ == "__main__":
    unittest.main(verbosity=2)
