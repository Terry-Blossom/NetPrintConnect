from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page

from .browser import (
    capture_qr_image,
    new_print_context,
    retry_async,
    shared_browser,
)
from .models import PrintJobResult
from .pdf_utils import detect_page_count_label
from .pricing import estimate_cost
from .security import (
    sanitize_error_message,
    validate_color_mode,
    validate_paper_size,
    validate_pin,
    validate_upload_file,
)

logger = logging.getLogger(__name__)

_PRINT_CODE_RE = re.compile(r"プリント予約番号[ \t：:]*([A-Z0-9]{8})\b")
_EXPIRES_AT_RE = re.compile(r"有効期限[：:][ \t]*([0-9/]+(?:[ \t]+[0-9:]+)?)")
_PAGE_COUNT_RE = re.compile(r"(\d+枚)")
_POLL_ERROR_PHRASE_RE = re.compile(
    r"(?:登録エラー|エラーが発生しました|アップロードに失敗しました|"
    r"印刷できません|ファイル形式が正しくありません)"
)
_PIN_SET_LABEL_RE = re.compile(r"^\s*設定する\s*$")


def _build_paper_pattern(paper_size: str) -> re.Pattern[str]:
    """用紙サイズの厳密一致パターンを生成する（'L' が '2L' に誤マッチしない）。"""
    if paper_size == "L":
        return re.compile(r"^\s*(?:フォト用紙[\s\u3000]*)?L(?:判)?\s*$")
    if paper_size == "2L":
        return re.compile(r"^\s*(?:フォト用紙[\s\u3000]*)?2L(?:判)?\s*$")
    if paper_size == "フォト用紙 L":
        return re.compile(r"^\s*フォト用紙[\s\u3000]*L(?:判)?\s*$")
    if paper_size == "フォト用紙 2L":
        return re.compile(r"^\s*フォト用紙[\s\u3000]*2L(?:判)?\s*$")
    return re.compile(rf"^\s*(?:普通紙[\s\u3000]*)?{re.escape(paper_size)}\s*$")


def _build_color_pattern(color_mode: str) -> re.Pattern[str]:
    """カラーモードの厳密一致パターンを生成する。"""
    if color_mode == "mono":
        return re.compile(r"^\s*白黒(?:\s|\(|（|$)")
    return re.compile(r"^\s*(?:フル)?カラー(?:\s|\(|（|$)")


def _extract_print_code(text: str) -> str | None:
    """'プリント予約番号' ラベルにアンカーして8桁英数字コードのみ抽出する。"""
    match = _PRINT_CODE_RE.search(text)
    return match.group(1).strip() if match else None


def _extract_expires_at(text: str) -> str | None:
    """有効期限を改行を跨がずに抽出する。"""
    match = _EXPIRES_AT_RE.search(text)
    return match.group(1).strip() if match else None


def _extract_page_count(text: str) -> str | None:
    """枚数表記を抽出する。"""
    match = _PAGE_COUNT_RE.search(text)
    return match.group(1).strip() if match else None


async def _detect_polling_error(page: Page, body_text: str) -> str | None:
    """ポーリング中の実エラーのみ検知する（本文の一般的な 'エラー' 語句は誤検知しない）。"""
    if "受付中" in body_text:
        return None

    alert_loc = page.locator("[role='alert'], .errorMessage, .errors, .error, .alert-danger")
    count = await alert_loc.count()
    for idx in range(count):
        item = alert_loc.nth(idx)
        if await item.is_visible():
            alert_text = (await item.inner_text()).strip()
            if alert_text:
                return alert_text[:200]

    if _POLL_ERROR_PHRASE_RE.search(body_text):
        return body_text.strip()[:200]

    return None


async def _apply_seven_options(
    page: Page,
    path: Path,
    target_size: str | None,
    normalized_color: str | None,
    validated_pin: str | None,
) -> None:
    """用紙サイズ・カラーモード・暗証番号を厳密一致でフォームへ適用する。"""
    ext = path.suffix.lower()

    if target_size:
        size_pattern = _build_paper_pattern(target_size)
        size_label = page.locator("label, span, option").filter(has_text=size_pattern).first
        if await size_label.count() > 0 and await size_label.is_visible():
            await size_label.click()
    elif ext in {".jpg", ".jpeg", ".png"}:
        try:
            from PIL import Image

            with Image.open(path) as img:
                w, h = img.size
                ratio = max(w, h) / min(w, h)
                if ratio < 1.25 or ratio > 1.55:
                    a4_label = (
                        page.locator("label, span")
                        .filter(has_text=_build_paper_pattern("A4"))
                        .first
                    )
                    if await a4_label.count() > 0 and await a4_label.is_visible():
                        await a4_label.click()
        except Exception as exc:
            logger.debug("Skipped image aspect-ratio auto paper sizing: %s", exc)

    if normalized_color:
        color_pattern = _build_color_pattern(normalized_color)
        c_label = page.locator("label, span, option").filter(has_text=color_pattern).first
        if await c_label.count() > 0 and await c_label.is_visible():
            await c_label.click()

    if validated_pin:
        pin_radio = page.locator("label, span").filter(has_text=_PIN_SET_LABEL_RE).first
        if await pin_radio.count() > 0 and await pin_radio.is_visible():
            await pin_radio.click()
            pin_input = page.locator("input[type='password'], input[maxlength='4']").first
            await pin_input.wait_for(state="visible", timeout=5000)
            await pin_input.fill(validated_pin)


async def _capture_seven_qr(
    context: BrowserContext,
    page: Page,
    path: Path,
    print_code: str,
) -> str | None:
    """セブン-イレブンのQRコードタブを開き、必ず close() しつつ安全に保存する。"""
    qr_page: Page | None = None
    try:
        close_modal_btn = page.locator("button:has-text('閉じる')").first
        if await close_modal_btn.count() > 0 and await close_modal_btn.is_visible():
            await close_modal_btn.click()

        show_qr_btn = page.locator("button:has-text('コンビニでプリントする')").first
        if await show_qr_btn.count() > 0 and await show_qr_btn.is_visible():
            async with context.expect_page(timeout=10000) as new_page_info:
                await show_qr_btn.click()
            qr_page = await new_page_info.value
            await qr_page.wait_for_load_state("domcontentloaded", timeout=15000)
            img_locator = qr_page.locator("img[src^='blob:'], img").first
            try:
                await img_locator.wait_for(state="visible", timeout=10000)
            except Exception as exc:
                logger.debug("QR popup wait ended without visible img: %s", exc)
            return await capture_qr_image(qr_page, path, print_code)

        # 同一画面にQR画像がある場合のフォールバック（会員画面等）
        qr_link = page.locator("a:has-text('QRコード'), button:has-text('QRコード')").first
        if await qr_link.count() > 0 and await qr_link.is_visible():
            await qr_link.click()
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
            return await capture_qr_image(page, path, print_code)
    except Exception as exc:
        logger.warning("Failed to capture Seven-Eleven QR code: %s", exc)
    finally:
        if qr_page is not None:
            try:
                await qr_page.close()
            except Exception as exc:
                logger.debug("Failed to close Seven-Eleven QR popup: %s", exc)
    return None


async def _upload_member_mode(
    context: BrowserContext,
    path: Path,
    target_size: str | None,
    normalized_color: str | None,
    validated_pin: str | None,
    detected_page_count: str | None,
    save_qr: bool,
    user_id: str,
    password: str,
) -> PrintJobResult:
    page = await context.new_page()
    try:
        await page.goto(
            "https://www.printing.ne.jp/usr/web/NPCM0010.seam",
            timeout=60000,
            wait_until="domcontentloaded",
        )
        await page.locator("input[name='NPCM0010:userIdOrMailads-txt']").fill(user_id)
        await page.locator("input[name='NPCM0010:password-pwd']").fill(password)
        await page.locator("input[name='NPCM0010:login-btn']").click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        body_text = await page.locator("body").inner_text()
        if (
            "NPCM0010.seam" in page.url
            or "ログインできません" in body_text
            or "正しくありません" in body_text
        ):
            error_elem = page.locator(".errorMessage, .errors, [class*='error']")
            err_detail = "ユーザーIDまたはパスワードをご確認ください。"
            if await error_elem.count() > 0:
                err_detail = (await error_elem.first.inner_text()).strip()
            safe_detail = sanitize_error_message(err_detail, (password, validated_pin))
            raise RuntimeError(f"ネットプリント(セブン)のログインに失敗しました: {safe_detail}")

        reg_link = page.locator("a:has-text('普通紙プリント'), a:has-text('文書プリント')").first
        if await reg_link.count() == 0 or not await reg_link.is_visible():
            raise RuntimeError(
                "ネットプリント(セブン・会員)の文書登録リンクが見つかりませんでした。"
                "ログイン後の画面構成が変更された可能性があります。"
            )
        await reg_link.click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        file_input = page.locator("input[type='file']").first
        if await file_input.count() == 0:
            raise RuntimeError(
                "ネットプリント(セブン・会員)のファイル選択要素が見つかりませんでした。"
            )
        await file_input.set_input_files(str(path))

        await _apply_seven_options(page, path, target_size, normalized_color, validated_pin)

        sub_btn = page.locator("input[type='submit'][value*='登録'], button:has-text('登録')").first
        if await sub_btn.count() == 0 or not await sub_btn.is_visible():
            raise RuntimeError("ネットプリント(セブン・会員)の登録ボタンが見つかりませんでした。")
        await sub_btn.click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        result_text = await page.locator("body").inner_text()
        code = _extract_print_code(result_text)
        if not code:
            raise RuntimeError(
                "ネットプリント(セブン・会員)からプリント予約番号を取得できませんでした。"
            )

        expires_at = _extract_expires_at(result_text) or "最長7日間 (会員有効期限)"
        page_count = _extract_page_count(result_text) or detected_page_count
        qr_path = await _capture_seven_qr(context, page, path, code) if save_qr else None

        cost = estimate_cost("seven", target_size or "A4", normalized_color, page_count)
        return PrintJobResult(
            service="seven",
            service_name="ネットプリント (セブン-イレブン・会員)",
            file_name=path.name,
            print_code=code,
            expires_at=expires_at,
            page_count=page_count,
            color_mode=normalized_color or "店舗選択",
            estimated_cost=cost,
            qr_code_path=qr_path,
            details=(
                "セブン-イレブンのマルチコピー機で「ネットプリント」を選び、"
                "予約番号を入力してください。"
            ),
        )
    finally:
        try:
            await page.close()
        except Exception as exc:
            logger.debug("Failed to close Seven-Eleven member page: %s", exc)


async def _upload_guest_mode(
    context: BrowserContext,
    path: Path,
    target_size: str | None,
    normalized_color: str | None,
    validated_pin: str | None,
    detected_page_count: str | None,
    save_qr: bool,
) -> PrintJobResult:
    page = await context.new_page()
    try:
        await page.goto(
            "https://lite.printing.ne.jp/web",
            timeout=60000,
            wait_until="domcontentloaded",
        )

        checkbox = page.locator("input[type='checkbox']").first
        await checkbox.wait_for(state="attached", timeout=10000)
        await checkbox.check(force=True)

        file_input = page.locator("input[type='file']").first
        await file_input.wait_for(state="attached", timeout=10000)
        await file_input.set_input_files(str(path))

        register_btn = page.locator("button:has-text('登録する')").first
        await register_btn.wait_for(state="visible", timeout=15000)

        await _apply_seven_options(page, path, target_size, normalized_color, validated_pin)

        await register_btn.click()
        await page.wait_for_url("**/web/result**", wait_until="commit", timeout=60000)

        code = None
        expires_at = None
        page_count = None

        for _ in range(30):
            text = await page.locator("body").inner_text()
            code = _extract_print_code(text)
            if code:
                expires_at = _extract_expires_at(text)
                page_count = _extract_page_count(text)
                break

            err_text = await _detect_polling_error(page, text)
            if err_text:
                raise RuntimeError(f"Netprint returned an error during processing: {err_text}")

            await asyncio.sleep(1.0)

        if not code:
            raise RuntimeError("Timed out waiting for Netprint reservation code.")

        page_count = page_count or detected_page_count
        qr_path = await _capture_seven_qr(context, page, path, code) if save_qr else None

        cost = estimate_cost("seven", target_size or "A4", normalized_color, page_count)
        return PrintJobResult(
            service="seven",
            service_name="ネットプリント (セブン-イレブン)",
            file_name=path.name,
            print_code=code,
            expires_at=expires_at,
            page_count=page_count,
            color_mode=normalized_color or "店舗選択",
            estimated_cost=cost,
            qr_code_path=qr_path,
            details=(
                "セブン-イレブンのマルチコピー機で「プリント」→「ネットプリント」を選び、"
                "8桁の予約番号を入力してください。"
            ),
        )
    finally:
        try:
            await page.close()
        except Exception as exc:
            logger.debug("Failed to close Seven-Eleven guest page: %s", exc)


async def upload_to_seven(
    file_path: str | Path,
    browser: Browser | None = None,
    save_qr: bool = True,
    paper_size: str | None = None,
    color_mode: str | None = None,
    pin: str | None = None,
    user_id: str | None = None,
    password: str | None = None,
) -> PrintJobResult:
    """
    セブン-イレブン ネットプリントへアップロード（会員ログインまたはゲスト/かんたんnetprint）
    """
    path = validate_upload_file(file_path, max_size_mb=10.0)
    target_size = validate_paper_size(paper_size)
    normalized_color = validate_color_mode(color_mode)
    validated_pin = validate_pin(pin)

    if bool(user_id and user_id.strip()) != bool(password):
        raise ValueError(
            "会員ログインを利用する場合は、ユーザーIDとパスワードの両方を指定してください。"
        )

    detected_page_count = detect_page_count_label(path)

    async def _run_once() -> PrintJobResult:
        async with shared_browser(browser) as active_browser:
            async with new_print_context(active_browser) as context:
                if user_id and password:
                    return await _upload_member_mode(
                        context=context,
                        path=path,
                        target_size=target_size,
                        normalized_color=normalized_color,
                        validated_pin=validated_pin,
                        detected_page_count=detected_page_count,
                        save_qr=save_qr,
                        user_id=user_id,
                        password=password,
                    )
                return await _upload_guest_mode(
                    context=context,
                    path=path,
                    target_size=target_size,
                    normalized_color=normalized_color,
                    validated_pin=validated_pin,
                    detected_page_count=detected_page_count,
                    save_qr=save_qr,
                )

    return await retry_async(
        _run_once,
        max_retries=2,
        operation_name="seven upload",
    )
