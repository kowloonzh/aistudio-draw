"""Unit tests for aistudio-draw Playwright browser manager and CLI."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import browser  # noqa: E402
import draw  # noqa: E402


class BrowserManagerTests(unittest.TestCase):
    def test_disable_translate_offer_creates_and_preserves_prefs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "prof"
            browser.disable_translate_offer(prof)
            prefs = json.loads((prof / "Default" / "Preferences").read_text("utf-8"))
            self.assertIs(prefs["translate"]["enabled"], False)

            # Preserves unrelated preferences on subsequent calls
            prefs["profile"] = {"name": "Test"}
            prefs["translate"]["enabled"] = True
            (prof / "Default" / "Preferences").write_text(json.dumps(prefs), "utf-8")

            browser.disable_translate_offer(prof)
            updated = json.loads((prof / "Default" / "Preferences").read_text("utf-8"))
            self.assertEqual(updated["profile"], {"name": "Test"})
            self.assertIs(updated["translate"]["enabled"], False)

    def test_strategy_marker_and_channel_selection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "prof"
            with mock.patch.object(browser, "is_playwright_chrome_channel_available", return_value=True):
                self.assertEqual(browser.channel_for_profile(prof), "chrome")
                browser.write_browser_strategy(prof, "chromium")
                self.assertEqual(browser.read_browser_strategy(prof), "chromium")
                self.assertIsNone(browser.channel_for_profile(prof))
                browser.write_browser_strategy(prof, "chrome")
                self.assertEqual(browser.channel_for_profile(prof), "chrome")

            with mock.patch.object(browser, "is_playwright_chrome_channel_available", return_value=False):
                self.assertIsNone(browser.channel_for_profile(prof))

    def test_downgrade_guard_blocks_older_bundled_chromium(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "prof"
            prof.mkdir()
            (prof / "Last Version").write_text("149.0.7827.200", encoding="utf-8")
            with mock.patch.object(browser, "installed_chromium_version", return_value="145.0.0.0"):
                with self.assertRaises(browser.ProfileDowngradeError):
                    browser.ensure_profile_engine_compatible(prof, channel=None)
                # Real Chrome channel bypasses bundled-Chromium downgrade guard
                browser.ensure_profile_engine_compatible(prof, channel="chrome")

    def test_profile_lease_prevents_same_process_reentry(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as td:
                prof = Path(td) / "prof"
                prof.mkdir()
                async with browser.ProfileLease(prof):
                    with self.assertRaises(browser.ProfileLockedError):
                        async with browser.ProfileLease(prof):
                            pass
                # Re-acquiring after release succeeds
                async with browser.ProfileLease(prof):
                    pass

        asyncio.run(_run())

    def test_disable_features_args_parses_local_playwright_bundle(self) -> None:
        args = browser.disable_features_args()
        if args:
            self.assertEqual(len(args), 1)
            self.assertTrue(args[0].startswith("--disable-features="))
            self.assertIn("Translate", args[0])
            self.assertIn("CloudSyncedFolderChecker", args[0])

    def test_launch_kwargs_contain_anti_detection_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            prof = Path(td) / "prof"
            login_kw = browser.login_launch_kwargs(prof, channel="chrome")
            self.assertFalse(login_kw["headless"])
            self.assertTrue(login_kw["no_viewport"])
            self.assertIn("--enable-automation", login_kw["ignore_default_args"])
            self.assertIn("--disable-blink-features=AutomationControlled", login_kw["args"])
            self.assertEqual(login_kw["channel"], "chrome")

            gen_kw = browser.generation_launch_kwargs(
                prof, channel="chrome", window_position="-30000,-30000", window_mode="background"
            )
            self.assertFalse(gen_kw["headless"])
            self.assertIn("--disable-blink-features=AutomationControlled", gen_kw["args"])
            self.assertIn("--window-position=-30000,-30000", gen_kw["args"])


class DrawCliTests(unittest.TestCase):
    def test_validate_draw_args_rejects_invalid_inputs(self) -> None:
        parser = draw.build_parser()
        with tempfile.TemporaryDirectory() as td:
            out_file = str(Path(td) / "out.png")

            ns = parser.parse_args(["draw", "cat", "--out", out_file, "--rt", "99:1"])
            with self.assertRaises(draw.ArgumentError):
                draw._validate_draw_args(ns)

            ns = parser.parse_args(["draw", "cat", "--out", out_file, "--res", "16K"])
            with self.assertRaises(draw.ArgumentError):
                draw._validate_draw_args(ns)

            ns = parser.parse_args(["draw", "cat", "--out", out_file, "--thinking", "Extreme"])
            with self.assertRaises(draw.ArgumentError):
                draw._validate_draw_args(ns)

            ns = parser.parse_args(["draw", "cat", "--out", out_file, "--ref", "/nonexistent/x.png"])
            with self.assertRaises(draw.ArgumentError):
                draw._validate_draw_args(ns)

            ns = parser.parse_args(["draw", "cat", "--out", out_file, "--rt", "16:9", "--res", "2k", "--thinking", "high"])
            out_p, ratio, res, thinking, model, refs = draw._validate_draw_args(ns)
            self.assertEqual(out_p, Path(out_file).resolve())
            self.assertEqual(ratio, "16:9")
            self.assertEqual(res, "2K")
            self.assertEqual(thinking, "High")
            self.assertEqual(model, draw.DEFAULT_MODEL)
            self.assertEqual(refs, [])

    def test_save_image_with_format_converts_jpg_to_png_and_jpeg(self) -> None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (32, 16), color=(12, 34, 56)).save(buf, format="JPEG")
        jpg_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            png_path = Path(td) / "nested" / "result.png"
            backend = draw.save_image_with_format(jpg_bytes, png_path)
            self.assertEqual(backend, "pillow")
            self.assertTrue(png_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

            jpg_path = Path(td) / "result.jpg"
            draw.save_image_with_format(png_path.read_bytes(), jpg_path)
            self.assertTrue(jpg_path.read_bytes().startswith(b"\xff\xd8\xff"))

    def test_shell_wrapper_doctor_and_arg_validation(self) -> None:
        draw_sh = REPO_ROOT / "draw.sh"
        res_doc = subprocess.run(
            [str(draw_sh), "doctor"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_doc.returncode, 0, msg=res_doc.stderr)
        data = json.loads(res_doc.stdout)
        self.assertTrue(data["playwright_installed"])
        self.assertIn(data["image_converter"], ("pillow", "sips", "magick", "convert", "ffmpeg", "raw-copy"))

        res_usage = subprocess.run(
            [str(draw_sh)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_usage.returncode, 2)


if __name__ == "__main__":
    unittest.main()
