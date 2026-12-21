"""共有Playwrightブラウザ管理・リトライ・QRコード保存ヘルパー"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .security import (
    build_safe_qr_path,
    get_chromium_launch_args,
    restrict_file_permissions,
)

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)

_TRANSIENT_PLAYWRIGHT_MARKERS: tuple[str, ...] = (
    "net::err_",
    "timeout",
    "timed out",
    "econnreset",
    "etimedout",
    "connection reset",
    "connection closed",
    "temporarily unavailable",
)


def configure_logging(verbose: bool = False) -> None:
    """標準 logging を設定する（--json-output を壊さないよう stderr に出力）。"""
    env_level = os.environ.get("NETPRINT_LOG_LEVEL", "").strip().upper()
    level_name = "DEBUG" if verbose else (env_level or "WARNING")
    level = getattr(logging, level_name, logging.WARNING)

    pkg_logger = logging.getLogger("netprintconnect")
    pkg_logger.setLevel(level)
    if not pkg_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        pkg_logger.addHandler(handler)
    pkg_logger.propagate = False


def is_retryable_error(exc: BaseException) -> bool:
    """
    一時的なネットワーク・タイムアウト例外かどうかを判定する。
    入力検証エラー・認証エラー・RuntimeError 等は絶対にリトライしない。
    """
    if isinstance(exc, (ValueError, FileNotFoundError, PermissionError, RuntimeError)):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError, PlaywrightTimeoutError)):
        return True
    if isinstance(exc, OSError):
        return True
    if isinstance(exc, PlaywrightError):
        msg = str(exc).lower()
        return any(marker in msg for marker in _TRANSIENT_PLAYWRIGHT_MARKERS)
    return False


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 2,
    base_delay: float = 1.0,
    max_delay: float = 8.0,
    operation_name: str = "operation",
) -> T:
    """一時的なネットワーク・タイムアウト例外に限り指数バックオフ付きでリトライする。"""
    attempt = 0
    while True:
        try:
            return await operation()
        except Exception as exc:
            if attempt >= max_retries or not is_retryable_error(exc):
                raise
            delay = min(base_delay * (2**attempt), max_delay)
            attempt += 1
            logger.warning(
                "%s failed transiently (%s). Retrying %d/%d in %.1fs...",
                operation_name,
                type(exc).__name__,
                attempt,
                max_retries,
                delay,
            )
            await asyncio.sleep(delay)


@asynccontextmanager
async def shared_browser(browser: Browser | None = None) -> AsyncIterator[Browser]:
    """
    Playwright / Chromium Browser のライフサイクルを管理する非同期コンテキストマネージャ。
    既存 browser が渡された場合はそれをそのまま借り、終了時に閉じない。
    """
    if browser is not None:
        yield browser
        return

    playwright = await async_playwright().start()
    launched_browser: Browser | None = None
    try:
        launched_browser = await playwright.chromium.launch(
            headless=True,
            args=get_chromium_launch_args(),
        )
        yield launched_browser
    finally:
        if launched_browser is not None:
            try:
                await launched_browser.close()
            except Exception as exc:
                logger.warning("Failed to close browser cleanly: %s", exc)
        try:
            await playwright.stop()
        except Exception as exc:
            logger.warning("Failed to stop Playwright cleanly: %s", exc)


@asynccontextmanager
async def new_print_context(browser: Browser) -> AsyncIterator[BrowserContext]:
    """コンビニプリント用の標準ロケール・UA設定の BrowserContext を生成・確実にクローズする。"""
    context = await browser.new_context(
        user_agent=DEFAULT_USER_AGENT,
        locale="ja-JP",
        ignore_https_errors=False,
    )
    try:
        yield context
    finally:
        try:
            await context.close()
        except Exception as exc:
            logger.warning("Failed to close browser context cleanly: %s", exc)


async def capture_qr_image(
    page: Page,
    source_path: Path,
    print_code: str,
    *,
    min_blob_size: int = 100,
    min_fallback_size: int = 150,
) -> str | None:
    """
    QRコード画像を探索して安全にスクリーンショット保存する。
    1. blob: URL の可視画像 (min_blob_size 以上)
    2. 画面上の大きな可視画像 (min_fallback_size 以上)
    保存時は build_safe_qr_path と restrict_file_permissions を適用する。
    """
    target_img = None

    blob_imgs = await page.locator("img[src^='blob:']").all()
    for img in blob_imgs:
        if await img.is_visible():
            box = await img.bounding_box()
            if box and box["width"] >= min_blob_size and box["height"] >= min_blob_size:
                target_img = img
                break

    if target_img is None:
        all_imgs = await page.locator("img").all()
        for img in all_imgs:
            if await img.is_visible():
                box = await img.bounding_box()
                if box and box["width"] >= min_fallback_size and box["height"] >= min_fallback_size:
                    target_img = img
                    break

    if target_img is None:
        logger.info("QR code image was not found on page for code %s.", print_code)
        return None

    dest = build_safe_qr_path(source_path, print_code)
    await target_img.screenshot(path=str(dest))
    restrict_file_permissions(dest)
    return str(dest)
