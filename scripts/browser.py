"""Playwright persistent-profile Chrome manager for aistudio-draw.

Design adapted from gflow-cli's browser architecture:
- Uses Playwright's private CDP channel (never exposes --remote-debugging-port).
- Reuses a dedicated persistent user-data-dir (never contends with daily Chrome).
- Prefers system Google Chrome (`channel="chrome"`) when installed at Playwright's
  expected paths, guarded by a `.browser_strategy` marker and major-version
  downgrade check to protect Chromium's cookie store.
- Applies measured anti-detection flags (`--disable-blink-features=AutomationControlled`,
  `ignore_default_args=["--enable-automation"]`, `navigator.webdriver` init script).
- Falls back to launching bare system Chrome as a plain subprocess during login if
  Google rejects the automated sign-in or `channel="chrome"` is unavailable.
- Enforces exclusive access to the profile directory via a kernel file lock
  (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    from types import TracebackType


APP_NAME = "aistudio-draw"
STRATEGY_MARKER = ".aistudio_browser_strategy"
GOOGLE_REJECTED_ROUTE = "accounts.google.com/v3/signin/rejected"

_CONTEXT_CLOSE_TIMEOUT_S = 30.0
_FORCE_CLOSE_TIMEOUT_S = 5.0
_PROFILE_IN_USE_MARKER = "profile is already in use by another instance"

_EXTRA_DISABLED_FEATURES = ("Translate", "CloudSyncedFolderChecker")
_PW_LIST_RE = re.compile(
    r"disabledFeatures = \[(?P<body>[^\]]*)\]\.filter\("
    r'(?P<filter>Boolean|\((?P<arg>\w+)\) => (?P=arg)(?: && (?P=arg) !== "[^"]+")*)\)'
)
_PW_SWITCH_USE = '"--disable-features=" + disabledFeatures.join(",")'
_DISABLE_FEATURES_CACHE: dict[Path, tuple[str, ...]] = {}

_SAFE_NAME_RE = re.compile(r"[^\w\-]")
_PROCESS_START_TIME = time.time()
_REGISTRY: dict[Path, ProfileLease] = {}
_REGISTRY_GUARD = threading.Lock()


class BrowserError(RuntimeError):
    """Base error for browser lifecycle and profile issues."""


class ProfileLockedError(BrowserError):
    """Raised when another process or Chrome instance holds the profile."""


class ProfileDowngradeError(BrowserError):
    """Raised when bundled Chromium is older than the browser that wrote the profile."""


class AuthRejectedError(BrowserError):
    """Raised when Google rejects the automated sign-in page."""


# ---------------------------------------------------------------------------
# Default paths & Chrome discovery
# ---------------------------------------------------------------------------


def default_home_dir() -> Path:
    """Platform-standard data directory for aistudio-draw profiles and locks."""
    env_home = os.environ.get("AISTUDIO_DRAW_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / APP_NAME


def default_profile_dir(override: str | Path | None = None) -> Path:
    """Resolve the persistent browser profile directory."""
    if override:
        return Path(override).expanduser().resolve()
    env_profile = os.environ.get("AISTUDIO_DRAW_PROFILE", "").strip()
    if env_profile:
        return Path(env_profile).expanduser().resolve()
    return (default_home_dir() / "profile_default").resolve()


def locks_dir(profile_dir: Path) -> Path:
    """Store lock files alongside the profile directory."""
    return profile_dir.parent / "locks"


def find_chrome_executable() -> str | None:
    """Locate system Chrome (or Chromium fallback) for bare subprocess login."""
    env_override = os.environ.get("CHROME_BINARY", "").strip()
    if env_override and Path(env_override).exists():
        return env_override

    for candidate in ("google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser"):
        found = shutil.which(candidate)
        if found:
            return found

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:
        candidates = [
            Path("/opt/google/chrome/chrome"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/google-chrome-stable"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
        ]

    for p in candidates:
        if p.exists():
            return str(p)
    return None


def is_playwright_chrome_channel_available() -> bool:
    """True only when Google Chrome exists at Playwright's hardcoded channel='chrome' paths."""
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        paths = [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        paths = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:
        paths = [
            Path("/opt/google/chrome/chrome"),
        ]
    return any(p.exists() for p in paths)


def find_cookies_file(profile_dir: Path) -> Path | None:
    """Return the Chrome/Chromium Cookies SQLite path if it exists."""
    for candidate in (
        profile_dir / "Default" / "Network" / "Cookies",
        profile_dir / "Default" / "Cookies",
        profile_dir / "Cookies",
    ):
        if candidate.exists():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Strategy marker & Chromium downgrade guard
# ---------------------------------------------------------------------------


def read_browser_strategy(profile_dir: Path) -> str | None:
    marker = profile_dir / STRATEGY_MARKER
    try:
        val = marker.read_text(encoding="utf-8").strip()
        return val or None
    except OSError:
        return None


def write_browser_strategy(profile_dir: Path, strategy: str) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / STRATEGY_MARKER).write_text(strategy, encoding="utf-8")


def channel_for_profile(profile_dir: Path) -> str | None:
    """Choose Playwright channel ('chrome' or None) for this profile."""
    strategy = read_browser_strategy(profile_dir)
    if strategy == "chromium":
        return None
    if strategy == "chrome":
        return "chrome" if is_playwright_chrome_channel_available() else None
    # Unmarked profile: prefer real Chrome when available.
    return "chrome" if is_playwright_chrome_channel_available() else None


def profile_last_version(profile_dir: Path) -> str | None:
    try:
        text = (profile_dir / "Last Version").read_text(encoding="utf-8").strip()
        return text or None
    except (OSError, UnicodeDecodeError):
        return None


def _playwright_package_dir() -> Path:
    mod = importlib.import_module("playwright")
    return Path(str(mod.__file__)).parent


def installed_chromium_version() -> str | None:
    """Read Playwright's bundled Chromium version from browsers.json."""
    try:
        registry_path = _playwright_package_dir() / "driver" / "package" / "browsers.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        for browser in registry.get("browsers", []):
            if browser.get("name") == "chromium":
                version = browser.get("browserVersion")
                return str(version) if version else None
    except Exception:
        return None
    return None


def _major_version(version: str) -> int | None:
    try:
        return int(version.split(".", 1)[0])
    except ValueError:
        return None


def ensure_profile_engine_compatible(profile_dir: Path, channel: str | None) -> None:
    """Refuse to open a newer Chrome profile with an older bundled Chromium."""
    if channel is not None:
        return
    prof_ver = profile_last_version(profile_dir)
    eng_ver = installed_chromium_version()
    if not prof_ver or not eng_ver:
        return
    prof_major = _major_version(prof_ver)
    eng_major = _major_version(eng_ver)
    if prof_major is None or eng_major is None or eng_major >= prof_major:
        return
    raise ProfileDowngradeError(
        f"Profile {profile_dir} was last written by Chromium {prof_ver}, "
        f"but Playwright's bundled Chromium is older ({eng_ver}). "
        "Install Google Chrome or re-run `draw.sh login` with a fresh profile."
    )


# ---------------------------------------------------------------------------
# Chrome preferences & launch arguments
# ---------------------------------------------------------------------------


def disable_translate_offer(profile_dir: Path) -> None:
    """Disable Chrome's translate bubble in Default/Preferences (atomic write)."""
    prefs_path = profile_dir / "Default" / "Preferences"
    try:
        raw: object = json.loads(prefs_path.read_text("utf-8")) if prefs_path.exists() else {}
        if not isinstance(raw, dict):
            return
        translate = raw.setdefault("translate", {})
        if not isinstance(translate, dict):
            return
        if translate.get("enabled") is False:
            return
        translate["enabled"] = False
        prefs_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = prefs_path.with_name("Preferences.aistudio-tmp")
        tmp.unlink(missing_ok=True)
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(raw))
            os.replace(tmp, prefs_path)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, ValueError):
        return


def disable_features_args() -> tuple[str, ...]:
    """Build a single merged --disable-features switch preserving Playwright's defaults."""
    try:
        bundle = _playwright_package_dir() / "driver" / "package" / "lib" / "coreBundle.js"
    except ImportError:
        return ()
    if (cached := _DISABLE_FEATURES_CACHE.get(bundle)) is not None:
        return cached
    try:
        js = bundle.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ()
    match = _PW_LIST_RE.search(js)
    body = re.sub(r"//[^\n]*", "", match["body"]) if match else ""
    listed = re.findall(r'"([^"]+)"', body)
    if (
        match is None
        or not listed
        or _PW_SWITCH_USE not in js
        or re.sub(r'"[^"]*"|[\s,]', "", body)
    ):
        return ()
    excluded = set(re.findall(r'!== "([^"]+)"', match["filter"]))
    features = [f for f in listed if f not in excluded]
    extra = [f for f in _EXTRA_DISABLED_FEATURES if f not in features]
    result = ("--disable-features=" + ",".join([*features, *extra]),)
    _DISABLE_FEATURES_CACHE[bundle] = result
    return result


def browser_proxy_kwargs(proxy: str | None = None) -> dict[str, Any]:
    val = (proxy if proxy is not None else os.environ.get("AISTUDIO_DRAW_PROXY", "")).strip()
    return {"proxy": {"server": val}} if val else {}


def window_position_args(position: str | None = None) -> list[str]:
    val = (
        position
        if position is not None
        else os.environ.get("AISTUDIO_DRAW_WINDOW_POSITION", "")
    ).strip()
    return [f"--window-position={val}"] if val else []


def login_launch_kwargs(
    profile_dir: Path,
    *,
    channel: str | None = None,
    proxy: str | None = None,
) -> dict[str, Any]:
    """Playwright launch_persistent_context kwargs for interactive Google sign-in."""
    args = [
        "--disable-blink-features=AutomationControlled",
        "--window-size=1440,960",
        "--window-position=0,0",
        "--password-store=basic",
        *(["--use-mock-keychain"] if sys.platform == "darwin" else []),
        *disable_features_args(),
    ]
    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": False,
        "no_viewport": True,
        "chromium_sandbox": True,
        "ignore_default_args": ["--enable-automation"],
        "args": args,
        **browser_proxy_kwargs(proxy),
    }
    if channel:
        kwargs["channel"] = channel
    return kwargs


def generation_launch_kwargs(
    profile_dir: Path,
    *,
    channel: str | None = None,
    proxy: str | None = None,
    window_position: str | None = None,
    window_mode: str = "background",
) -> dict[str, Any]:
    """Playwright launch_persistent_context kwargs for headed AI Studio generation.

    Never uses headless mode so Google anti-bot checks stay happy and the user can
    always focus the browser window on demand to observe execution.
    """
    args = [
        "--disable-blink-features=AutomationControlled",
        "--password-store=basic",
        "--disable-dev-shm-usage",
        "--window-size=1440,960",
        *(["--use-mock-keychain"] if sys.platform == "darwin" else []),
        # On Linux with DISPLAY (X11 or Wayland+XWayland), X11 ozone enables
        # non-foreground window management (below / minimize) while keeping the
        # window focusable from Dock / Alt+Tab whenever the user wants to inspect it.
        *(
            ["--ozone-platform=x11"]
            if sys.platform.startswith("linux")
            and window_mode in ("background", "minimized")
            and os.environ.get("DISPLAY")
            else []
        ),
        *window_position_args(window_position),
        *disable_features_args(),
    ]
    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": False,
        "viewport": {"width": 1440, "height": 960},
        "ignore_default_args": ["--enable-automation"],
        "args": args,
        **browser_proxy_kwargs(proxy),
    }
    if channel:
        kwargs["channel"] = channel
    return kwargs


# ---------------------------------------------------------------------------
# Cross-platform non-intrusive headed window management (Linux + macOS + Win)
# ---------------------------------------------------------------------------


def default_window_mode(override: str | None = None) -> str:
    val = (
        override
        if override is not None
        else os.environ.get("AISTUDIO_DRAW_WINDOW_MODE", "background")
    ).strip().lower()
    if val in ("background", "minimized", "foreground"):
        return val
    return "background"


def _capture_desktop_focus_state() -> dict[str, Any]:
    """Snapshot currently focused app/window before launching Chrome."""
    state: dict[str, Any] = {}
    if sys.platform == "darwin" and shutil.which("osascript"):
        try:
            res = subprocess.run(
                [
                    "osascript",
                    "-e",
                    'tell application "System Events" to get name of first application process whose frontmost is true',
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            front_app = res.stdout.strip()
            if front_app:
                state["mac_front_app"] = front_app
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        if shutil.which("wmctrl"):
            try:
                res = subprocess.run(
                    ["wmctrl", "-l"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                state["linux_wids"] = {
                    line.split()[0] for line in res.stdout.splitlines() if line.strip()
                }
            except Exception:
                pass
        if shutil.which("xdotool"):
            try:
                res = subprocess.run(
                    ["xdotool", "getactivewindow"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                wid = res.stdout.strip()
                if wid.isdigit():
                    state["linux_active_wid"] = wid
            except Exception:
                pass
    return state


async def _minimize_via_cdp(ctx: Any, page: Any) -> bool:
    try:
        cdp = await ctx.new_cdp_session(page)
        try:
            win = await cdp.send("Browser.getWindowForTarget")
            await cdp.send(
                "Browser.setWindowBounds",
                {"windowId": win["windowId"], "bounds": {"windowState": "minimized"}},
            )
            return True
        finally:
            with contextlib.suppress(Exception):
                await cdp.detach()
    except Exception:
        return False


async def _apply_window_mode(
    ctx: Any,
    page: Any,
    window_mode: str,
    prior_focus: dict[str, Any],
) -> None:
    """Place the headed Chrome window behind current work while keeping it focusable."""
    if window_mode == "foreground":
        return
    if window_mode == "minimized":
        await _minimize_via_cdp(ctx, page)
        return

    # window_mode == "background":
    if sys.platform == "darwin":
        front_app = prior_focus.get("mac_front_app", "")
        if front_app and front_app.lower() != "google chrome" and shutil.which("osascript"):
            try:
                # Re-activate the user's previous app so Chrome sits cleanly on layer 2.
                safe_app = front_app.replace("\\", "\\\\").replace('"', '\\"')
                res = subprocess.run(
                    ["osascript", "-e", f'tell application "{safe_app}" to activate'],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if res.returncode == 0:
                    return
            except Exception:
                pass
        await _minimize_via_cdp(ctx, page)
        return

    if sys.platform.startswith("linux"):
        placed_below = False
        if shutil.which("wmctrl"):
            prior_wids: set[str] = prior_focus.get("linux_wids") or set()
            new_wids: list[str] = []
            for _ in range(8):
                try:
                    res = subprocess.run(
                        ["wmctrl", "-l"],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                    for line in res.stdout.splitlines():
                        parts = line.split()
                        if parts and parts[0] not in prior_wids:
                            new_wids.append(parts[0])
                    if new_wids:
                        break
                except Exception:
                    break
                await asyncio.sleep(0.15)
            for wid in new_wids:
                with contextlib.suppress(Exception):
                    r = subprocess.run(
                        ["wmctrl", "-i", "-r", wid, "-b", "add,below"],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                    if r.returncode == 0:
                        placed_below = True

        # On pure X11, restore focus to the previous X11 window so Chrome stays on layer 2+.
        # On Wayland, xdotool cannot see native Wayland windows; minimize via CDP so GNOME
        # immediately returns focus to the user's Wayland app (still one click from Dock/Alt+Tab).
        active_wid = prior_focus.get("linux_active_wid")
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or (
            os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        )
        if placed_below and active_wid and not is_wayland and shutil.which("xdotool"):
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["xdotool", "windowactivate", str(active_wid)],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                return

        await _minimize_via_cdp(ctx, page)
        return

    # Windows / other platforms fallback: minimize via CDP.
    await _minimize_via_cdp(ctx, page)


def build_bare_chrome_args(
    chrome_exe: str,
    profile_dir: Path,
    url: str,
    *,
    proxy: str | None = None,
) -> list[str]:
    """Plain Chrome subprocess args (zero automation surface, no debug port)."""
    args = [
        chrome_exe,
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1440,960",
        "--window-position=0,0",
        "--password-store=basic",
        *(["--use-mock-keychain"] if sys.platform == "darwin" else []),
        "--disable-features=CloudSyncedFolderChecker",
    ]
    val = (proxy if proxy is not None else os.environ.get("AISTUDIO_DRAW_PROXY", "")).strip()
    if val:
        args.append(f"--proxy-server={val}")
    args.append(url)
    return args


def profile_in_use_error(exc: BaseException, profile_dir: Path) -> ProfileLockedError | None:
    msg = str(exc)
    if _PROFILE_IN_USE_MARKER not in msg or "Lock file can not be created" in msg:
        return None
    return ProfileLockedError(
        f"Chrome reports profile {profile_dir} is already in use by another Chrome window. "
        "Close any Chrome window using this profile and retry, or pass --profile <other-dir>."
    )


# ---------------------------------------------------------------------------
# Cross-process profile lease (advisory kernel lock)
# ---------------------------------------------------------------------------


def _lock_nonblocking(fd: int) -> None:
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _read_lock_owner(fd: int) -> dict[str, Any] | None:
    try:
        os.lseek(fd, 1, os.SEEK_SET)
        raw = os.read(fd, 4095)
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _lock_filename(canonical: Path) -> str:
    digest = hashlib.sha256(str(canonical).encode("utf-8", "surrogateescape")).hexdigest()
    safe = _SAFE_NAME_RE.sub("_", canonical.name) or "profile"
    return f"{safe}-{digest[:16]}.lock"


class ProfileLease:
    """Exclusive cross-process lease on a persistent browser profile directory."""

    def __init__(
        self,
        profile_dir: Path | str,
        *,
        wait_seconds: float | None = None,
        lock_dir: Path | None = None,
    ) -> None:
        self._canonical = Path(profile_dir).expanduser().resolve()
        self.lock_path = (lock_dir or locks_dir(self._canonical)) / _lock_filename(self._canonical)
        if wait_seconds is None:
            raw_wait = os.environ.get("AISTUDIO_DRAW_LEASE_WAIT_SECONDS", "0").strip()
            try:
                wait_seconds = max(0.0, float(raw_wait))
            except ValueError:
                wait_seconds = 0.0
        self._wait_seconds = float(wait_seconds)
        self._fd: int | None = None

    def _register_same_process(self) -> None:
        with _REGISTRY_GUARD:
            if self._canonical in _REGISTRY:
                raise ProfileLockedError(
                    f"Profile {self._canonical} is already locked in this process."
                )
            _REGISTRY[self._canonical] = self

    def _unregister(self) -> None:
        with _REGISTRY_GUARD:
            if _REGISTRY.get(self._canonical) is self:
                del _REGISTRY[self._canonical]

    def _acquire_kernel_lock(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.lock_path.is_symlink():
            raise BrowserError(f"Refusing to follow symlinked lock file: {self.lock_path}")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(self.lock_path, flags, 0o600)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
            try:
                _lock_nonblocking(fd)
            except OSError as exc:
                owner = _read_lock_owner(fd)
                owner_info = f" (owner PID {owner.get('pid')})" if owner and owner.get("pid") else ""
                raise ProfileLockedError(
                    f"Profile {self._canonical} is in use by another process{owner_info}. "
                    "Wait for the other draw/login run to finish, or set "
                    "AISTUDIO_DRAW_LEASE_WAIT_SECONDS=60 to queue automatically."
                ) from exc

            payload = json.dumps(
                {
                    "version": 1,
                    "pid": os.getpid(),
                    "started": _PROCESS_START_TIME,
                    "profile": self._canonical.name,
                    "token": uuid.uuid4().hex,
                }
            ).encode("utf-8")
            os.lseek(fd, 1, os.SEEK_SET)
            os.write(fd, payload)
            os.ftruncate(fd, 1 + len(payload))
        except Exception:
            os.close(fd)
            raise
        self._fd = fd

    async def aacquire(self) -> ProfileLease:
        self._register_same_process()
        deadline = time.monotonic() + self._wait_seconds if self._wait_seconds > 0 else None
        try:
            while True:
                try:
                    self._acquire_kernel_lock()
                    return self
                except ProfileLockedError:
                    if deadline is None or time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(min(0.5, max(0.05, deadline - time.monotonic())))
        except BaseException:
            self._unregister()
            raise

    def release(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                _unlock(fd)
            finally:
                os.close(fd)
        self._unregister()

    async def __aenter__(self) -> ProfileLease:
        return await self.aacquire()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


# ---------------------------------------------------------------------------
# Bounded context teardown
# ---------------------------------------------------------------------------


async def close_context_bounded(context: Any) -> bool:
    """Gracefully close a Playwright BrowserContext with bounded fallback."""
    try:
        await asyncio.wait_for(context.close(), timeout=_CONTEXT_CLOSE_TIMEOUT_S)
        return True
    except BaseException as exc:
        try:
            browser = context.browser
            if browser is not None:
                await asyncio.wait_for(browser.close(), timeout=_FORCE_CLOSE_TIMEOUT_S)
        except Exception:
            pass
        if not isinstance(exc, Exception):
            raise
        return False


async def _terminate_and_reap(proc: asyncio.subprocess.Process) -> None:
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        with contextlib.suppress(BaseException):
            await proc.wait()


async def run_bare_chrome_login(
    profile_dir: Path,
    url: str,
    *,
    timeout_seconds: int = 600,
    proxy: str | None = None,
) -> None:
    """Fallback login: spawn plain system Chrome and wait for the user to close it."""
    chrome_exe = find_chrome_executable()
    if not chrome_exe:
        raise BrowserError(
            "Google Chrome / Chromium not found. Install Google Chrome or set CHROME_BINARY."
        )
    profile_dir.mkdir(parents=True, exist_ok=True)
    args = build_bare_chrome_args(chrome_exe, profile_dir, url, proxy=proxy)
    print(
        "\n[aistudio-draw] 正在启动本机 Chrome（无自动化标志模式）：\n"
        "  1. 请在打开的 Chrome 窗口中登录 Google 账号并进入 AI Studio 聊天界面。\n"
        "  2. 确认左下角显示 PRO 且未选择 API key（No API key selected）。\n"
        "  3. 登录完成后，请手动关闭该 Chrome 窗口以保存登录态。\n",
        file=sys.stderr,
        flush=True,
    )
    async with ProfileLease(profile_dir):
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=float(timeout_seconds))
        except asyncio.CancelledError:
            await _terminate_and_reap(proc)
            raise
        except TimeoutError:
            await _terminate_and_reap(proc)
            raise BrowserError(f"Login timed out after {timeout_seconds}s.") from None
    if is_playwright_chrome_channel_available():
        write_browser_strategy(profile_dir, "chrome")


@dataclass
class BrowserContextHandle:
    """Managed persistent Playwright context with profile lease and bounded teardown."""

    profile_dir: Path
    window_mode: str = "background"
    proxy: str | None = None
    window_position: str | None = None
    for_login: bool = False
    _lease: ProfileLease | None = None
    _pw_cm: Any = None
    _ctx: Any = None
    channel: str | None = None

    async def __aenter__(self) -> Any:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise BrowserError(
                "Python package 'playwright' is required. Install with: "
                "pip install playwright (and optionally `playwright install chromium` if Chrome is absent)."
            ) from exc

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._lease = await ProfileLease(self.profile_dir).aacquire()
        try:
            self.channel = channel_for_profile(self.profile_dir)
            if not self.for_login:
                ensure_profile_engine_compatible(self.profile_dir, self.channel)
            disable_translate_offer(self.profile_dir)

            prior_focus = (
                {}
                if self.for_login or self.window_mode == "foreground"
                else _capture_desktop_focus_state()
            )

            self._pw_cm = async_playwright()
            pw = await self._pw_cm.__aenter__()

            if self.for_login:
                kwargs = login_launch_kwargs(
                    self.profile_dir,
                    channel=self.channel,
                    proxy=self.proxy,
                )
            else:
                kwargs = generation_launch_kwargs(
                    self.profile_dir,
                    channel=self.channel,
                    proxy=self.proxy,
                    window_position=self.window_position,
                    window_mode=self.window_mode,
                )

            try:
                self._ctx = await pw.chromium.launch_persistent_context(**kwargs)
            except Exception as exc:
                if (in_use := profile_in_use_error(exc, self.profile_dir)) is not None:
                    raise in_use from exc
                raise

            await self._ctx.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
            )

            if not self.for_login and self.window_mode != "foreground":
                initial_page = (
                    self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
                )
                await _apply_window_mode(self._ctx, initial_page, self.window_mode, prior_focus)

            return self._ctx
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        try:
            if self._ctx is not None:
                ctx, self._ctx = self._ctx, None
                await close_context_bounded(ctx)
            if self._pw_cm is not None:
                pw_cm, self._pw_cm = self._pw_cm, None
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(pw_cm.__aexit__(None, None, None), timeout=10.0)
        finally:
            if self._lease is not None:
                lease, self._lease = self._lease, None
                lease.release()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()
