import runpy
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


FIXTURE_DIRECTORY = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/dev-config.py"))["fixture_directory"]


class FixtureDirectoryTests(unittest.TestCase):
    def test_image_repository_names_stay_valid_and_collisions_preserve_existing_directory(self):
        with tempfile.TemporaryDirectory(prefix="brewstack_parent_") as tmp:
            parent = Path(tmp).resolve()
            existing = parent / ("brewstack-dev-" + "a" * 24)
            existing.mkdir()
            existing.joinpath("keep").touch()
            with patch("tempfile.gettempdir", return_value=tmp), patch(
                "secrets.token_hex", side_effect=["a" * 24, "c" * 24]
            ):
                result = FIXTURE_DIRECTORY()
            self.assertEqual(result.parent, parent)
            self.assertRegex(result.name, r"^brewstack-dev-[0-9a-f]{24}$")
            self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o700)
            self.assertTrue(existing.joinpath("keep").is_file())
