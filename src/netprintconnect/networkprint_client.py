from __future__ import annotations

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
    validate_upload_file,
)

logger = logging.getLogger(__name__)

_USER_CODE_RE = re.compile(r"ユーザー番号[ \t:：\r\n]+([A-Z0-9]{10})\b")
_EXPIRES_AT_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[ \t]*\d{1,2}時[^\n]*)")
_PAGE_COUNT_RE = re.compile(r"(\d+[ \t]*(?:枚|ページ))")
_LITE_UPLOAD_NEXT_URL_RE = re.compile(r"/Lite/(?:image|doc|document|preview)(?:[/?#]|$)")
_MEMBER_COMPLETION_RE = re.compile(
    r"(?:登録完了|登録しました|登録を受け付けました|マイボックスに登録)"
)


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


def _extract_user_code(text: str) -> str | None:
    """'ユーザー番号' ラベルにアンカーして10桁英数字コードのみ抽出する。"""
    match = _USER_CODE_RE.search(text)
    return match.group(1).strip() if match else None


def _extract_expires_at(text: str) -> str | None:
    """有効期限を改行を跨がずに抽出する。"""
    match = _EXPIRES_AT_RE.search(text)
    return match.group(1).strip() if match else None


def _extract_page_count(text: str) -> str | None:
    """ページ数/枚数表記を抽出する。"""
    match = _PAGE_COUNT_RE.search(text)
    return match.group(1).strip() if match else None


async def _apply_networkprint_options(
    page: Page,
    paper_size: str,
    color_mode: str | None,
) -> None:
    """用紙サイズ・カラーモード選択要素があれば厳密一致で適用する。"""
    paper_pattern = _build_paper_pattern(paper_size)
    combobox = page.locator(".selectPaperSize .v-field").first
    if await combobox.count() > 0 and await combobox.is_visible():
        await combobox.click()
        options_list = page.locator(".v-overlay-container .v-list-item, [role='option']")
        await options_list.first.wait_for(state="visible", timeout=10000)
        option = options_list.filter(has_text=paper_pattern).first
        if await option.count() > 0 and await option.is_visible():
            await option.click()
    else:
        direct_paper = (
            page.locator("label, option, [role='option']").filter(has_text=paper_pattern).first
        )
        if await direct_paper.count() > 0 and await direct_paper.is_visible():
            await direct_paper.click()

    if color_mode:
        color_pattern = _build_color_pattern(color_mode)
        color_option = (
            page.locator("label, [role='option'], button").filter(has_text=color_pattern).first
        )
        if await color_option.count() > 0 and await color_option.is_visible():
            await color_option.click()


async def _capture_networkprint_qr(
    page: Page,
    path: Path,
    user_code: str,
) -> str | None:
    """QRコード表示ボタンがあれば開いて安全に保存する。"""
    try:
        qr_btn = page.get_by_text("QRコードを表示").first
        if await qr_btn.count() > 0 and await qr_btn.is_visible():
            await qr_btn.click()
            img_locator = page.locator("img[src^='blob:'], .v-dialog img, .modal img").first
            try:
                await img_locator.wait_for(state="visible", timeout=10000)
            except Exception as exc:
                logger.debug("QR modal wait ended without matching image selector: %s", exc)
            return await capture_qr_image(page, path, user_code)
    except Exception as exc:
        logger.warning("Failed to capture NetworkPrint QR code: %s", exc)
    return None


async def _upload_member_mode(
    context: BrowserContext,
    path: Path,
    normalized_paper: str,
    normalized_color: str | None,
    detected_page_count: str | None,
    save_qr: bool,
    user_id: str,
    password: str,
) -> PrintJobResult:
    page = await context.new_page()
    try:
        await page.goto(
            "https://networkprint.ne.jp/sharp_netprint/ja/top.aspx",
            timeout=60000,
            wait_until="domcontentloaded",
        )
        await page.locator("#txtId").fill(user_id)
        await page.locator("#txtPw").fill(password)
        await page.locator("#lnkLogin").click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        error_modal = page.locator(
            ".ui-dialog:visible, .modal:visible, text=ログインできませんでした"
        )
        if await error_modal.count() > 0 and await error_modal.first.is_visible():
            modal_text = sanitize_error_message(
                (await error_modal.first.inner_text()).strip()[:100],
                (password,),
            )
            raise RuntimeError(f"ネットワークプリントのログインに失敗しました: {modal_text}")

        initial_text = await page.locator("body").inner_text()
        if "top.aspx" in page.url and "ログインできませんでした" in initial_text:
            raise RuntimeError(
                "ネットワークプリントのログインに失敗しました: "
                "ログイン名またはパスワードをご確認ください。"
            )

        user_code = _extract_user_code(initial_text)

        doc_btn = page.locator(
            "a:has-text('文書を登録'), button:has-text('文書を登録'), a:has-text('ファイルを登録')"
        ).first
        if await doc_btn.count() == 0 or not await doc_btn.is_visible():
            raise RuntimeError(
                "ネットワークプリント(会員)の文書登録リンクが見つかりませんでした。"
                "ログイン後の画面構成が変更されたか、認証に失敗した可能性があります。"
            )
        await doc_btn.click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        file_input = page.locator("input[type='file']").first
        if await file_input.count() == 0:
            raise RuntimeError(
                "ネットワークプリント(会員)のファイル選択要素が見つかりませんでした。"
            )
        await file_input.set_input_files(str(path))

        await _apply_networkprint_options(page, normalized_paper, normalized_color)

        reg_btn = page.locator(
            "#registerButton, input[value*='登録'], button:has-text('登録')"
        ).first
        if await reg_btn.count() == 0 or not await reg_btn.is_visible():
            raise RuntimeError("ネットワークプリント(会員)の登録ボタンが見つかりませんでした。")
        await reg_btn.click()
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        result_text = await page.locator("body").inner_text()
        has_completion = bool(
            _MEMBER_COMPLETION_RE.search(result_text)
            or "preview" in page.url.lower()
            or "complete" in page.url.lower()
        )
        user_code = _extract_user_code(result_text) or user_code

        if not has_completion:
            raise RuntimeError("ネットワークプリント(会員)の登録完了を確認できませんでした。")
        if not user_code:
            raise RuntimeError("ネットワークプリント(会員)からユーザー番号を取得できませんでした。")

        expires_at = _extract_expires_at(result_text)
        page_count = _extract_page_count(result_text) or detected_page_count
        qr_path = await _capture_networkprint_qr(page, path, user_code) if save_qr else None

        cost = estimate_cost("networkprint", normalized_paper, normalized_color, page_count)
        return PrintJobResult(
            service="networkprint",
            service_name="ネットワークプリント (ファミマ/ローソン等・会員)",
            file_name=path.name,
            print_code=user_code,
            expires_at=expires_at or "最長30日間 (会員有効期限)",
            page_count=page_count,
            color_mode=normalized_color or "店舗選択",
            estimated_cost=cost,
            qr_code_path=qr_path,
            details=(
                f"会員マイボックスに登録されました。"
                f"ご自身のユーザー番号({user_code})でマルチコピー機から印刷できます。"
            ),
        )
    finally:
        try:
            await page.close()
        except Exception as exc:
            logger.debug("Failed to close NetworkPrint member page: %s", exc)


async def _upload_guest_mode(
    context: BrowserContext,
    path: Path,
    normalized_paper: str,
    normalized_color: str | None,
    detected_page_count: str | None,
    save_qr: bool,
) -> PrintJobResult:
    page = await context.new_page()
    try:
        await page.goto(
            "https://networkprint.ne.jp/Lite/start?lang=jajp",
            timeout=60000,
            wait_until="domcontentloaded",
        )

        agreement = page.locator("#agreement")
        await agreement.wait_for(state="attached", timeout=15000)
        await agreement.check(force=True)

        file_input = page.locator("input[type='file']").first
        if await file_input.count() == 0:
            raise RuntimeError("NetworkPrint file input element was not found.")
        await file_input.set_input_files(str(path))

        await page.wait_for_url(_LITE_UPLOAD_NEXT_URL_RE, timeout=40000)
        await page.wait_for_load_state("domcontentloaded", timeout=30000)

        if (
            "document" in page.url
            or "/Lite/doc" in page.url
            or await page.locator("text=文書プリントの登録").count() > 0
        ):
            await _apply_networkprint_options(page, normalized_paper, normalized_color)

        register_btn = page.locator(
            "#registerButton, input[value='ファイルを登録'], "
            "button:has-text('ファイルを登録'), button:has-text('そのまま登録'), "
            "a:has-text('そのまま登録')"
        ).first
        if await register_btn.count() > 0 and await register_btn.is_visible():
            await register_btn.click()

        await page.wait_for_url("**/Lite/preview**", wait_until="commit", timeout=40000)
        await page.wait_for_load_state("domcontentloaded", timeout=30000)
        await (
            page.locator("body")
            .filter(has_text="ユーザー番号")
            .first.wait_for(state="visible", timeout=20000)
        )

        body_text = await page.locator("body").inner_text()
        user_code = _extract_user_code(body_text)
        if not user_code:
            raise RuntimeError("Failed to retrieve user number from NetworkPrint preview page.")

        expires_at = _extract_expires_at(body_text)
        page_count = _extract_page_count(body_text) or detected_page_count
        qr_path = await _capture_networkprint_qr(page, path, user_code) if save_qr else None

        cost = estimate_cost("networkprint", normalized_paper, normalized_color, page_count)
        return PrintJobResult(
            service="networkprint",
            service_name="ネットワークプリント (ファミマ/ローソン/ポプラ/ミニストップ)",
            file_name=path.name,
            print_code=user_code,
            expires_at=expires_at,
            page_count=page_count,
            color_mode=normalized_color or "店舗選択",
            estimated_cost=cost,
            qr_code_path=qr_path,
            details=(
                "マルチコピー機で「ネットワークプリント」を選択し、ユーザー番号を入力してください。"
            ),
        )
    finally:
        try:
            await page.close()
        except Exception as exc:
            logger.debug("Failed to close NetworkPrint guest page: %s", exc)


async def upload_to_networkprint(
    file_path: str | Path,
    browser: Browser | None = None,
    save_qr: bool = True,
    paper_size: str = "A4",
    color_mode: str | None = None,
    user_id: str | None = None,
    password: str | None = None,
) -> PrintJobResult:
    """
    ファミリーマート・ローソン・ポプラグループ・ミニストップ系
    SHARP ネットワークプリントへアップロード（会員ログインまたはゲスト/Lite）
    """
    path = validate_upload_file(file_path, max_size_mb=10.0)
    normalized_paper = validate_paper_size(paper_size) or "A4"
    normalized_color = validate_color_mode(color_mode)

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
                        normalized_paper=normalized_paper,
                        normalized_color=normalized_color,
                        detected_page_count=detected_page_count,
                        save_qr=save_qr,
                        user_id=user_id,
                        password=password,
                    )
                return await _upload_guest_mode(
                    context=context,
                    path=path,
                    normalized_paper=normalized_paper,
                    normalized_color=normalized_color,
                    detected_page_count=detected_page_count,
                    save_qr=save_qr,
                )

    return await retry_async(
        _run_once,
        max_retries=2,
        operation_name="networkprint upload",
    )
