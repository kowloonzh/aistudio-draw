#!/usr/bin/env python3
"""Standalone Google AI Studio image generation CLI powered by Playwright.

Replaces the legacy opencli plugin with a self-contained persistent Chrome profile
driver (modelled after gflow-cli's browser architecture):
  - `draw.py login`  : interactive one-time Google sign-in saved to persistent profile
  - `draw.py doctor` : environment & profile health check
  - `draw.py draw`   : generate or edit an image with Nano Banana 3 / Pro in AI Studio
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Ensure sibling module import works whether invoked via symlink or direct path.
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from browser import (  # noqa: E402
    GOOGLE_REJECTED_ROUTE,
    AuthRejectedError,
    BrowserContextHandle,
    BrowserError,
    channel_for_profile,
    default_profile_dir,
    default_window_mode,
    find_chrome_executable,
    find_cookies_file,
    installed_chromium_version,
    is_playwright_chrome_channel_available,
    profile_last_version,
    read_browser_strategy,
    run_bare_chrome_login,
    write_browser_strategy,
)

DEFAULT_MODEL = "gemini-nano-banana-3"
RATIOS = [
    "Auto",
    "1:1",
    "9:16",
    "16:9",
    "3:4",
    "4:3",
    "3:2",
    "2:3",
    "5:4",
    "4:5",
    "21:9",
    "4:1",
    "1:4",
    "8:1",
    "1:8",
]
RESOLUTIONS: dict[str, int] = {
    "AUTO": 0,
    "1K": 1000,
    "2K": 1900,
    "4K": 3800,
    "8K": 7600,
}
THINKING_LEVELS = ["Minimal", "Medium", "High"]

RUN_BUTTON = "button.ctrl-enter-submits"
PROMPT_BOX = 'textarea[aria-label="Enter a prompt"]'
GROUNDING_OFF = 'button[aria-label="Remove Grounding with Google Search"]'

IMAGES_JS = """() => [...document.querySelectorAll('img')]
    .filter((i) => i.complete && i.naturalWidth >= 256)
    .map((i) => ({ src: i.currentSrc || i.src, w: i.naturalWidth, h: i.naturalHeight }))"""

DENIED_JS = r"""() => {
    const m = document.body.innerText.match(/[^\n]{0,40}(权限遭拒|Permission denied)[^\n]{0,60}/i);
    return m ? m[0] : '';
}"""


class ArgumentError(ValueError):
    """CLI argument validation error (exit code 2)."""


class DrawExecutionError(RuntimeError):
    """AI Studio execution error (exit code 1)."""


class PermissionDeniedError(DrawExecutionError):
    """Intermittent AI Studio permission-denied refusal (eligible for retry)."""


class AuthRequiredError(DrawExecutionError):
    """AI Studio redirected to Google sign-in."""


# ---------------------------------------------------------------------------
# Cross-platform image conversion (Pillow -> sips -> convert -> ffmpeg -> copy)
# ---------------------------------------------------------------------------


def detect_image_converter() -> str:
    """Return the name of the active image format conversion backend."""
    try:
        import PIL.Image  # noqa: F401

        return "pillow"
    except ImportError:
        pass
    if sys.platform == "darwin" and shutil.which("sips"):
        return "sips"
    if shutil.which("magick"):
        return "magick"
    if shutil.which("convert"):
        return "convert"
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    return "raw-copy"


def save_image_with_format(raw_bytes: bytes, out_path: Path) -> str:
    """Write image bytes to `out_path`, converting to PNG/JPEG/WebP by extension."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ext = out_path.suffix.lower().lstrip(".")
    target_fmt = {
        "png": "PNG",
        "jpg": "JPEG",
        "jpeg": "JPEG",
        "webp": "WEBP",
    }.get(ext)

    if not target_fmt:
        out_path.write_bytes(raw_bytes)
        return "raw-copy"

    # 1. Preferred: Python Pillow (fast, cross-platform, in-memory)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            save_img = img
            save_kwargs: dict[str, Any] = {}
            if target_fmt == "JPEG":
                if save_img.mode not in ("RGB", "L"):
                    save_img = save_img.convert("RGB")
                save_kwargs["quality"] = 95
            tmp_path = out_path.with_name(f".{out_path.name}.tmp")
            try:
                save_img.save(tmp_path, format=target_fmt, **save_kwargs)
                os.replace(tmp_path, out_path)
            finally:
                tmp_path.unlink(missing_ok=True)
        return "pillow"
    except ImportError:
        pass

    # 2. Fallbacks using temporary file
    with tempfile.NamedTemporaryFile(
        prefix=".aistudio-", suffix=".img", dir=out_path.parent, delete=False
    ) as tmp:
        tmp.write(raw_bytes)
        tmp_src = Path(tmp.name)

    try:
        if sys.platform == "darwin" and shutil.which("sips") and target_fmt in ("PNG", "JPEG"):
            sips_fmt = "png" if target_fmt == "PNG" else "jpeg"
            subprocess.run(
                ["sips", "-s", "format", sips_fmt, str(tmp_src), "--out", str(out_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            return "sips"

        for tool in ("magick", "convert"):
            if shutil.which(tool):
                subprocess.run(
                    [tool, str(tmp_src), str(out_path)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                return tool

        if shutil.which("ffmpeg"):
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp_src), str(out_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            return "ffmpeg"

        shutil.copyfile(tmp_src, out_path)
        return "raw-copy"
    finally:
        tmp_src.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# AI Studio DOM helpers
# ---------------------------------------------------------------------------


def _is_google_login_url(url: str) -> bool:
    lower = url.lower()
    return "accounts.google.com" in lower or "/signin" in lower


_ONBOARDING_BTN_RE = re.compile(
    r"^\s*(跳过|Skip|Get started|开始使用|继续|Continue)(\s+arrow_forward)?\s*$",
    re.IGNORECASE,
)


async def _bypass_onboarding(page: Any, target_url: str | None = None) -> bool:
    """Dismiss cookie banner and AI Studio's multi-step /onboarding welcome flow."""
    acted = False
    try:
        ok_btn = page.get_by_role("button", name="OK, got it").first
        if await ok_btn.count() > 0 and await ok_btn.is_visible(timeout=500):
            await ok_btn.click(timeout=3_000)
            acted = True
    except Exception:
        pass

    for _step in range(5):
        if "/onboarding" not in page.url.lower():
            break
        clicked = False
        # Prefer explicit Skip/跳过 first, then Get started / Continue (never "Skip to main content")
        for pat in (
            re.compile(r"^\s*(跳过|Skip)\s*$", re.IGNORECASE),
            _ONBOARDING_BTN_RE,
        ):
            try:
                btn = page.get_by_role("button", name=pat).first
                if await btn.count() > 0 and await btn.is_visible(timeout=1_000):
                    await btn.click(timeout=5_000)
                    acted = True
                    clicked = True
                    await asyncio.sleep(2.0)
                    break
            except Exception:
                continue
        if not clicked:
            break

    if target_url and "/onboarding" not in page.url.lower() and "new_chat" not in page.url.lower():
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(2.0)
        except Exception:
            pass
    return acted


async def _wait_for_prompt_box_or_auth(
    page: Any, timeout_s: int, target_url: str | None = None
) -> None:
    """Wait until AI Studio's prompt box & controls appear, handling onboarding & sign-in."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _is_google_login_url(page.url):
            raise AuthRequiredError(
                "Google AI Studio redirected to sign-in. "
                "Please run `draw.sh login` once to sign in and save the browser profile."
            )
        if "/onboarding" in page.url.lower():
            await _bypass_onboarding(page, target_url=target_url)
            await asyncio.sleep(1.0)
            continue
        ready = await page.evaluate(
            """([promptSel]) => {
                const prompt = document.querySelector(promptSel);
                const res = document.querySelector('mat-select[aria-label="Resolution"]');
                const ar = document.querySelector('mat-select[aria-label="Aspect ratio"]');
                return !!(prompt && res && ar && res.offsetParent !== null && ar.offsetParent !== null);
            }""",
            [PROMPT_BOX],
        )
        if ready:
            await _bypass_onboarding(page)
            return
        await asyncio.sleep(1.0)

    where = await page.evaluate(
        """() => location.href + ' | ' + document.title + ' | ' +
            document.body.innerText.slice(0, 200).replace(/\\s+/g, ' ')"""
    )
    raise DrawExecutionError(f"AI Studio: prompt box did not appear ({where})")


async def _wait_for_js(page: Any, js_expr: str, timeout_s: int, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if await page.evaluate(js_expr):
            return
        await asyncio.sleep(0.5)
    where = await page.evaluate(
        """() => location.href + ' | ' + document.title + ' | ' +
            document.body.innerText.slice(0, 200).replace(/\\s+/g, ' ')"""
    )
    raise DrawExecutionError(f"AI Studio: {what} did not appear ({where})")


async def _choose_option(page: Any, label: str, value: str) -> None:
    """Select an Angular Material `mat-select` option and verify it stuck."""
    select_css = f'mat-select[aria-label="{label}"]'
    read_js = """(sel) => document.querySelector(sel)?.innerText.trim() || ''"""

    for _attempt in range(2):
        current = await page.evaluate(read_js, select_css)
        if current == value:
            return

        await page.locator(select_css).first.click(timeout=10_000)
        await _wait_for_js(
            page,
            "() => document.querySelectorAll('mat-option').length > 0",
            10,
            f"{label} options",
        )

        marked = await page.evaluate(
            """(target) => {
                document.querySelectorAll('[data-aistudio-opt]').forEach(
                    (x) => x.removeAttribute('data-aistudio-opt')
                );
                const opts = [...document.querySelectorAll('mat-option')];
                const match = opts.find((x) => x.innerText.trim() === target);
                if (!match) return { ok: false, available: opts.map((x) => x.innerText.trim()) };
                match.setAttribute('data-aistudio-opt', '1');
                return { ok: true, available: [] };
            }""",
            value,
        )
        if not marked.get("ok"):
            avail = ", ".join(marked.get("available") or [])
            raise ArgumentError(
                f'AI Studio has no {label} option "{value}" (available: {avail})'
            )

        await page.locator('mat-option[data-aistudio-opt="1"]').first.click(timeout=10_000)
        await asyncio.sleep(0.8)

    actual = await page.evaluate(read_js, select_css)
    if actual != value:
        raise DrawExecutionError(
            f'AI Studio {label} stayed "{actual}" instead of "{value}"'
        )


async def _set_prompt(page: Any, text: str) -> None:
    pb = page.locator(PROMPT_BOX).first
    await pb.click(timeout=10_000)
    await pb.fill(text, timeout=10_000)
    await asyncio.sleep(0.5)


async def _upload_references(page: Any, refs: list[Path]) -> None:
    count_js = "() => document.querySelectorAll('img, ms-image-chunk, ms-file-chunk').length"
    before = int(await page.evaluate(count_js))
    file_input = page.locator('input[type="file"]').first
    await file_input.set_input_files([str(p) for p in refs])
    for _ in range(8):
        await asyncio.sleep(1.0)
        if int(await page.evaluate(count_js)) > before:
            break
    await asyncio.sleep(2.0)


async def _run_draw_once(
    *,
    prompt: str,
    out_path: Path,
    ratio: str,
    res: str,
    thinking_label: str,
    model: str,
    refs: list[Path],
    timeout_s: int,
    profile_dir: Path,
    window_mode: str,
    proxy: str | None,
    window_position: str | None,
) -> dict[str, Any]:
    effective_prompt = (
        f"以附带的参考图为基础编辑生成新图片。{prompt}" if refs else prompt
    )

    async with BrowserContextHandle(
        profile_dir=profile_dir,
        window_mode=window_mode,
        proxy=proxy,
        window_position=window_position,
    ) as ctx:
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            url = f"https://aistudio.google.com/prompts/new_chat?model={model}"
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(3.0)

            await _wait_for_prompt_box_or_auth(page, 30, target_url=url)

            has_model = await page.evaluate(
                "(m) => document.body.innerText.includes(m)", model
            )
            if not has_model:
                raise DrawExecutionError(
                    f"AI Studio did not select {model} ({page.url})"
                )

            # Turn off Grounding with Google Search if enabled by default.
            grounding_loc = page.locator(GROUNDING_OFF).first
            if await grounding_loc.count() > 0:
                try:
                    if await grounding_loc.is_visible(timeout=1000):
                        await grounding_loc.click(timeout=5_000)
                        await asyncio.sleep(0.8)
                except Exception:
                    pass

            await _choose_option(page, "Aspect ratio", ratio)
            await _choose_option(page, "Resolution", "Auto" if res == "AUTO" else res)

            if thinking_label:
                has_thinking = await page.evaluate(
                    '() => !!document.querySelector(\'mat-select[aria-label="Thinking Level"]\')'
                )
                if not has_thinking:
                    raise ArgumentError(f"--thinking is not supported by {model}")
                await _choose_option(page, "Thinking Level", thinking_label)

            if refs:
                await _upload_references(page, refs)

            await _set_prompt(page, effective_prompt)
            seen = {item["src"] for item in await page.evaluate(IMAGES_JS)}

            # Click Run and verify the prompt textarea clears.
            started = False
            for _attempt in range(3):
                if started:
                    break
                await _wait_for_js(
                    page,
                    f"""() => {{
                        const b = document.querySelector('{RUN_BUTTON}');
                        return !!b && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
                            && !b.classList.contains('showing-add');
                    }}""",
                    30,
                    "enabled Run button",
                )
                await page.locator(RUN_BUTTON).first.click(timeout=10_000)
                for _ in range(10):
                    await asyncio.sleep(1.0)
                    cleared = await page.evaluate(
                        "(sel) => (document.querySelector(sel)?.value || '').trim() === ''",
                        PROMPT_BOX,
                    )
                    if cleared:
                        started = True
                        break

            if not started:
                raise DrawExecutionError("AI Studio: Run did not start the prompt")

            # Wait for generated image (preview -> full resolution) to appear and stabilize.
            min_width = RESOLUTIONS[res]
            deadline = time.monotonic() + timeout_s
            best: dict[str, Any] | None = None
            stable = 0
            denied = ""

            while time.monotonic() < deadline:
                await asyncio.sleep(3.0)
                denied = str(await page.evaluate(DENIED_JS) or "")
                if denied:
                    break
                imgs = await page.evaluate(IMAGES_JS)
                fresh = [i for i in imgs if i["src"] not in seen]
                if not fresh:
                    continue
                top = max(fresh, key=lambda i: max(i["w"], i["h"]))
                stable = stable + 1 if best and best["src"] == top["src"] else 1
                best = top
                longest = max(top["w"], top["h"])
                if min_width > 0 and longest >= min_width and stable >= 2:
                    break
                if min_width == 0 and stable >= 5:
                    break
                if stable >= 8:
                    break

            link = str(page.url)
            if denied and not best:
                raise PermissionDeniedError(
                    f"AI Studio refused: {denied} ({link})"
                )
            if not best:
                if time.monotonic() >= deadline:
                    raise DrawExecutionError(
                        f"Timed out after {timeout_s}s waiting for generated image. Check {link}"
                    )
                raise DrawExecutionError(
                    f"No generated image detected. Check {link}"
                )

            data_url = await page.evaluate(
                """async (src) => {
                    const r = await fetch(src);
                    const b = await r.blob();
                    return await new Promise((ok, bad) => {
                        const f = new FileReader();
                        f.onloadend = () => ok(String(f.result));
                        f.onerror = bad;
                        f.readAsDataURL(b);
                    });
                }""",
                best["src"],
            )
            if not isinstance(data_url, str) or not re.match(r"^data:image/", data_url):
                raise DrawExecutionError(f"Failed to export generated image ({link})")

            b64 = re.sub(r"^data:[^;]+;base64,", "", data_url)
            raw_bytes = base64.b64decode(b64)
            converter = save_image_with_format(raw_bytes, out_path)

            full = max(best["w"], best["h"]) >= min_width
            status = (
                "saved"
                if full
                else f"saved-preview ({res} not delivered{': ' + denied if denied else ''})"
            )
            return {
                "status": status,
                "file": str(out_path),
                "width": int(best["w"]),
                "height": int(best["h"]),
                "converter": converter,
                "link": link,
            }
        finally:
            try:
                await page.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Subcommands: login / doctor / draw
# ---------------------------------------------------------------------------


async def cmd_login(args: argparse.Namespace) -> int:
    profile_dir = default_profile_dir(args.profile)
    login_url = f"https://aistudio.google.com/prompts/new_chat?model={DEFAULT_MODEL}"

    if args.bare or not is_playwright_chrome_channel_available():
        await run_bare_chrome_login(
            profile_dir,
            login_url,
            timeout_seconds=args.timeout,
            proxy=args.proxy,
        )
        print(f"登录流程结束，profile 目录：{profile_dir}")
        return 0

    print(
        "\n[aistudio-draw] 正在打开 Google Chrome 进行登录：\n"
        f"  Profile 目录：{profile_dir}\n"
        "  1. 请在浏览器中登录 Google 账号并进入 AI Studio 聊天界面。\n"
        "  2. 确认页面左下角显示 PRO，输入框旁显示「No API key selected」。\n"
        "  3. 检测到 AI Studio 输入框加载完成后会自动关闭浏览器并保存登录态（也可手动关闭）。\n",
        file=sys.stderr,
        flush=True,
    )

    fallback_reason: str | None = None
    try:
        async with BrowserContextHandle(
            profile_dir=profile_dir,
            window_mode="foreground",
            proxy=args.proxy,
            for_login=True,
        ) as ctx:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(login_url, wait_until="domcontentloaded", timeout=60_000)

            try:
                if await page.evaluate("() => navigator.webdriver"):
                    print(
                        "[aistudio-draw] 警告：当前浏览器仍暴露 navigator.webdriver，若 Google 拒绝登录将自动回退裸 Chrome 模式。",
                        file=sys.stderr,
                        flush=True,
                    )
            except Exception:
                pass

            deadline = time.monotonic() + args.timeout
            signed_in = False
            while time.monotonic() < deadline:
                if page.is_closed():
                    break
                url = page.url
                if GOOGLE_REJECTED_ROUTE in url:
                    raise AuthRejectedError("Google rejected automated browser sign-in")
                if "aistudio.google.com" in url and not _is_google_login_url(url):
                    try:
                        ready = await page.evaluate(
                            "(sel) => !!document.querySelector(sel)", PROMPT_BOX
                        )
                        if ready:
                            signed_in = True
                            break
                    except Exception:
                        pass
                await asyncio.sleep(2.0)

            if signed_in:
                print(
                    "[aistudio-draw] 检测到 AI Studio 已登录，正在保存登录态并关闭浏览器…",
                    file=sys.stderr,
                    flush=True,
                )
                await asyncio.sleep(1.5)
                write_browser_strategy(profile_dir, "chrome")
            elif page.is_closed():
                print(
                    "[aistudio-draw] 浏览器窗口已关闭，已保留当前 profile 数据。",
                    file=sys.stderr,
                    flush=True,
                )
                if find_cookies_file(profile_dir) is not None:
                    write_browser_strategy(profile_dir, "chrome")
            else:
                raise BrowserError(f"等待登录超时（{args.timeout}s）")
    except AuthRejectedError:
        print(
            "[aistudio-draw] Google 拒绝了受控浏览器登录，自动回退为裸 Chrome 启动模式…",
            file=sys.stderr,
            flush=True,
        )
        fallback_reason = "browser_rejected"
    except BrowserError:
        raise
    except Exception as exc:
        print(
            f"[aistudio-draw] Playwright 启动失败（{type(exc).__name__}: {exc}），回退为裸 Chrome 模式…",
            file=sys.stderr,
            flush=True,
        )
        fallback_reason = "launch_failed"

    if fallback_reason:
        await run_bare_chrome_login(
            profile_dir,
            login_url,
            timeout_seconds=args.timeout,
            proxy=args.proxy,
        )

    cookies = find_cookies_file(profile_dir)
    print(
        json.dumps(
            {
                "status": "ok",
                "profile_dir": str(profile_dir),
                "strategy": read_browser_strategy(profile_dir),
                "cookies_found": cookies is not None,
            },
            ensure_ascii=False,
        )
    )
    return 0


async def cmd_doctor(args: argparse.Namespace) -> int:
    profile_dir = default_profile_dir(args.profile)
    playwright_ok = False
    playwright_version = None
    try:
        import importlib.metadata

        import playwright  # noqa: F401

        playwright_ok = True
        try:
            playwright_version = importlib.metadata.version("playwright")
        except Exception:
            playwright_version = "installed"
    except ImportError:
        pass

    chrome_bin = find_chrome_executable()
    pw_chrome_channel = is_playwright_chrome_channel_available()
    cookies = find_cookies_file(profile_dir)
    converter = detect_image_converter()

    report: dict[str, Any] = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "playwright_installed": playwright_ok,
        "playwright_version": playwright_version,
        "chrome_binary": chrome_bin,
        "playwright_chrome_channel_available": pw_chrome_channel,
        "effective_channel": channel_for_profile(profile_dir),
        "bundled_chromium_version": installed_chromium_version() if playwright_ok else None,
        "profile_dir": str(profile_dir),
        "profile_exists": profile_dir.exists(),
        "profile_strategy": read_browser_strategy(profile_dir),
        "profile_last_version": profile_last_version(profile_dir),
        "cookies_found": cookies is not None,
        "image_converter": converter,
    }

    if args.check_session and playwright_ok:
        session_ok = False
        session_detail = ""
        try:
            async with BrowserContextHandle(
                profile_dir=profile_dir,
                window_mode=default_window_mode(args.window_mode),
                proxy=args.proxy,
            ) as ctx:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                try:
                    check_url = f"https://aistudio.google.com/prompts/new_chat?model={DEFAULT_MODEL}"
                    await page.goto(
                        check_url,
                        wait_until="domcontentloaded",
                        timeout=45_000,
                    )
                    await asyncio.sleep(2.5)
                    await _wait_for_prompt_box_or_auth(page, 20, target_url=check_url)
                    session_ok = True
                    session_detail = page.url
                finally:
                    await page.close()
        except Exception as exc:
            session_detail = str(exc)
        report["session_authenticated"] = session_ok
        report["session_detail"] = session_detail

    print(json.dumps(report, ensure_ascii=False, indent=2))
    ready = playwright_ok and (pw_chrome_channel or bool(report["bundled_chromium_version"]))
    if args.check_session:
        ready = ready and bool(report.get("session_authenticated"))
    return 0 if ready else 1


def _validate_draw_args(args: argparse.Namespace) -> tuple[Path, str, str, str, str, list[Path]]:
    out_path = Path(args.out).expanduser().resolve()
    ratio = str(args.rt or "Auto").strip()
    if ratio not in RATIOS:
        raise ArgumentError(f"--rt must be one of {', '.join(RATIOS)}")

    res = str(args.res or "2K").strip().upper()
    if res not in RESOLUTIONS:
        raise ArgumentError("--res must be Auto, 1K, 2K, 4K or 8K")

    thinking = str(args.thinking or "").strip()
    thinking_label = ""
    if thinking:
        matches = [t for t in THINKING_LEVELS if t.lower() == thinking.lower()]
        if not matches:
            raise ArgumentError(f"--thinking must be one of {', '.join(THINKING_LEVELS)}")
        thinking_label = matches[0]

    model = str(args.model or DEFAULT_MODEL).strip()
    if not re.fullmatch(r"[a-z0-9.-]+", model):
        raise ArgumentError("--model must look like gemini-nano-banana-3")

    refs: list[Path] = []
    if args.ref:
        for raw in str(args.ref).split(","):
            item = raw.strip()
            if not item:
                continue
            p = Path(item).expanduser().resolve()
            if not p.is_file():
                raise ArgumentError(f"Reference image not found: {p}")
            refs.append(p)

    return out_path, ratio, res, thinking_label, model, refs


async def cmd_draw(args: argparse.Namespace) -> int:
    out_path, ratio, res, thinking_label, model, refs = _validate_draw_args(args)
    profile_dir = default_profile_dir(args.profile)
    window_mode = default_window_mode(args.window_mode)

    max_attempts = 1 if args.no_retry else 2
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = await _run_draw_once(
                prompt=args.prompt,
                out_path=out_path,
                ratio=ratio,
                res=res,
                thinking_label=thinking_label,
                model=model,
                refs=refs,
                timeout_s=args.timeout,
                profile_dir=profile_dir,
                window_mode=window_mode,
                proxy=args.proxy,
                window_position=args.window_position,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except PermissionDeniedError as exc:
            last_err = exc
            if attempt < max_attempts:
                print(
                    "AI Studio 拒绝了这次请求，10 秒后重试一次…",
                    file=sys.stderr,
                    flush=True,
                )
                await asyncio.sleep(10.0)
                continue
            raise
    if last_err:
        raise last_err
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="draw.py",
        description="Generate or edit images in Google AI Studio using Playwright (no opencli).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="Open Chrome to sign in to Google AI Studio")
    p_login.add_argument("--profile", default=None, help="Persistent Chrome profile directory")
    p_login.add_argument("--timeout", type=int, default=600, help="Sign-in timeout in seconds")
    p_login.add_argument("--proxy", default=None, help="Optional browser proxy URL")
    p_login.add_argument(
        "--bare",
        action="store_true",
        help="Force bare Chrome subprocess (no Playwright automation surface)",
    )

    p_doc = sub.add_parser("doctor", help="Check Playwright, Chrome, profile, and image tools")
    p_doc.add_argument("--profile", default=None, help="Persistent Chrome profile directory")
    p_doc.add_argument("--proxy", default=None, help="Optional browser proxy URL")
    p_doc.add_argument(
        "--check-session",
        action="store_true",
        help="Launch browser and verify AI Studio login state online",
    )
    p_doc.add_argument(
        "--window-mode",
        choices=("background", "minimized", "foreground"),
        default=None,
        help="Window placement during --check-session (default: background)",
    )

    p_draw = sub.add_parser("draw", help="Generate or edit an image in Google AI Studio")
    p_draw.add_argument("prompt", help="Image prompt")
    p_draw.add_argument("--out", required=True, help="Output file path")
    p_draw.add_argument("--rt", default="Auto", help=f"Aspect ratio: {', '.join(RATIOS)}")
    p_draw.add_argument(
        "--res", default="2K", help="Resolution: Auto, 1K, 2K, 4K, 8K (default: 2K)"
    )
    p_draw.add_argument(
        "--thinking", default="", help="Thinking level (Nano Banana 3): Minimal, Medium, High"
    )
    p_draw.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="AI Studio model id (default: gemini-nano-banana-3)",
    )
    p_draw.add_argument(
        "--ref", default="", help="Comma-separated paths of reference images"
    )
    p_draw.add_argument(
        "--timeout", type=int, default=300, help="Max seconds to wait for image"
    )
    p_draw.add_argument("--profile", default=None, help="Persistent Chrome profile directory")
    p_draw.add_argument("--proxy", default=None, help="Optional browser proxy URL")
    p_draw.add_argument(
        "--window-position",
        default=None,
        help="Optional window position X,Y when headed (e.g. -30000,-30000)",
    )
    p_draw.add_argument(
        "--window-mode",
        choices=("background", "minimized", "foreground"),
        default=None,
        help="Headed window placement: background (default, non-intrusive), minimized, or foreground",
    )
    p_draw.add_argument(
        "--no-retry",
        action="store_true",
        help="Disable automatic single retry on intermittent permission denied",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "login":
            return asyncio.run(cmd_login(args))
        if args.command == "doctor":
            return asyncio.run(cmd_doctor(args))
        if args.command == "draw":
            return asyncio.run(cmd_draw(args))
        parser.error(f"Unknown command: {args.command}")
    except ArgumentError as exc:
        print(f"参数错误: {exc}", file=sys.stderr)
        return 2
    except (BrowserError, DrawExecutionError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"执行失败 ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
