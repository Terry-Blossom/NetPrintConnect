from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from netprintconnect.browser import (
    capture_qr_image,
    is_retryable_error,
    new_print_context,
    retry_async,
    shared_browser,
)


def test_is_retryable_error() -> None:
    assert is_retryable_error(TimeoutError("timed out")) is True
    assert is_retryable_error(ConnectionError("reset")) is True
    assert is_retryable_error(PlaywrightTimeoutError("nav timeout")) is True
    assert is_retryable_error(PlaywrightError("net::ERR_CONNECTION_RESET")) is True
    assert is_retryable_error(PlaywrightError("Strict mode violation")) is False

    # Never retry validation / auth / RuntimeError
    assert is_retryable_error(ValueError("bad input")) is False
    assert is_retryable_error(FileNotFoundError("missing")) is False
    assert is_retryable_error(PermissionError("denied")) is False
    assert is_retryable_error(RuntimeError("login failed")) is False


async def test_retry_async_retries_transient_then_succeeds() -> None:
    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("temporary")
        return "ok"

    result = await retry_async(flaky, max_retries=2, base_delay=0.0, operation_name="flaky")
    assert result == "ok"
    assert attempts == 3


async def test_retry_async_does_not_retry_runtime_error() -> None:
    attempts = 0

    async def auth_fail() -> str:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("auth failed")

    with pytest.raises(RuntimeError, match="auth failed"):
        await retry_async(auth_fail, max_retries=2, base_delay=0.0)
    assert attempts == 1


async def test_shared_browser_borrows_without_closing() -> None:
    caller_browser = MagicMock()
    caller_browser.close = AsyncMock()

    async with shared_browser(caller_browser) as active:
        assert active is caller_browser

    caller_browser.close.assert_not_awaited()


async def test_shared_browser_launches_and_closes_own() -> None:
    mock_browser = MagicMock()
    mock_browser.close = AsyncMock()
    mock_pw = MagicMock()
    mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw.stop = AsyncMock()

    mock_starter = MagicMock()
    mock_starter.start = AsyncMock(return_value=mock_pw)

    with patch("netprintconnect.browser.async_playwright", return_value=mock_starter):
        async with shared_browser(None) as active:
            assert active is mock_browser

    mock_browser.close.assert_awaited_once()
    mock_pw.stop.assert_awaited_once()


async def test_new_print_context_closes_on_error() -> None:
    mock_ctx = MagicMock()
    mock_ctx.close = AsyncMock()
    mock_browser = MagicMock()
    mock_browser.new_context = AsyncMock(return_value=mock_ctx)

    with pytest.raises(RuntimeError, match="boom"):
        async with new_print_context(mock_browser) as ctx:
            assert ctx is mock_ctx
            raise RuntimeError("boom")

    mock_ctx.close.assert_awaited_once()


async def test_capture_qr_image_prefers_blob(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(b"%PDF-1.4\n")

    blob_img = MagicMock()
    blob_img.is_visible = AsyncMock(return_value=True)
    blob_img.bounding_box = AsyncMock(return_value={"width": 120, "height": 120})
    blob_img.screenshot = AsyncMock()

    page = MagicMock()

    def locator_side_effect(selector: str) -> MagicMock:
        loc = MagicMock()
        if selector == "img[src^='blob:']":
            loc.all = AsyncMock(return_value=[blob_img])
        else:
            loc.all = AsyncMock(return_value=[])
        return loc

    page.locator.side_effect = locator_side_effect

    with patch("netprintconnect.browser.restrict_file_permissions") as restrict_mock:
        saved = await capture_qr_image(page, src, "ABCDE12345")

    assert saved == str(tmp_path / "doc_ABCDE12345_qr.png")
    blob_img.screenshot.assert_awaited_once()
    restrict_mock.assert_called_once()


async def test_capture_qr_image_fallback_and_none(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(b"%PDF-1.4\n")

    big_img = MagicMock()
    big_img.is_visible = AsyncMock(return_value=True)
    big_img.bounding_box = AsyncMock(return_value={"width": 180, "height": 180})
    big_img.screenshot = AsyncMock()

    small_img = MagicMock()
    small_img.is_visible = AsyncMock(return_value=True)
    small_img.bounding_box = AsyncMock(return_value={"width": 40, "height": 40})

    page = MagicMock()

    def locator_side_effect(selector: str) -> MagicMock:
        loc = MagicMock()
        if selector == "img[src^='blob:']":
            loc.all = AsyncMock(return_value=[])
        else:
            loc.all = AsyncMock(return_value=[small_img, big_img])
        return loc

    page.locator.side_effect = locator_side_effect
    saved = await capture_qr_image(page, src, "12345678")
    assert saved is not None
    big_img.screenshot.assert_awaited_once()

    def empty_locator(_selector: str) -> MagicMock:
        loc = MagicMock()
        loc.all = AsyncMock(return_value=[small_img])
        return loc

    page.locator.side_effect = empty_locator
    assert await capture_qr_image(page, src, "12345678") is None
