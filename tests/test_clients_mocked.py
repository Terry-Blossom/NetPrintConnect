from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from netprintconnect import networkprint_client as np_mod
from netprintconnect import seven_client as seven_mod

# ==================== Regression tests for real bugs ====================


def test_networkprint_wait_for_url_does_not_match_start() -> None:
    pat = np_mod._LITE_UPLOAD_NEXT_URL_RE
    assert pat.search("https://networkprint.ne.jp/Lite/start?lang=jajp") is None
    assert pat.search("https://networkprint.ne.jp/Lite/image") is not None
    assert pat.search("https://networkprint.ne.jp/Lite/doc") is not None
    assert pat.search("https://networkprint.ne.jp/Lite/document?id=1") is not None
    assert pat.search("https://networkprint.ne.jp/Lite/preview#done") is not None


@pytest.mark.parametrize("mod", [np_mod, seven_mod])
def test_paper_pattern_l_does_not_match_2l(mod) -> None:
    l_pat = mod._build_paper_pattern("L")
    assert l_pat.search("L") is not None
    assert l_pat.search("L判") is not None
    assert l_pat.search("フォト用紙 L") is not None
    assert l_pat.search("2L") is None
    assert l_pat.search("2L判") is None
    assert l_pat.search("フォト用紙 2L") is None

    two_l_pat = mod._build_paper_pattern("2L")
    assert two_l_pat.search("2L") is not None
    assert two_l_pat.search("フォト用紙 2L") is not None
    assert two_l_pat.search("L") is None


def test_expires_at_regex_no_newline_bleed() -> None:
    np_text = "有効期限\n2026-12-29 13時頃まで\n次の行の文章"
    assert np_mod._extract_expires_at(np_text) == "2026-12-29 13時頃まで"

    np_bad_newline = "2026-12-29\n13時頃まで\n次の行"
    assert np_mod._extract_expires_at(np_bad_newline) is None

    seven_text = "プリント予約番号：AB12CD34\n有効期限：2026/12/22 23:59\n12345 次の行"
    assert seven_mod._extract_expires_at(seven_text) == "2026/12/22 23:59"

    seven_no_value = "有効期限：\n2026/12/22\n"
    assert seven_mod._extract_expires_at(seven_no_value) is None


def test_code_extraction_eliminates_false_matches() -> None:
    # Must NOT match bare URL/token 'NPCM0010'
    assert seven_mod._extract_print_code("URL: /usr/web/NPCM0010.seam ログイン画面") is None
    assert seven_mod._extract_print_code("プリント予約番号：AB12CD34") == "AB12CD34"

    # Must NOT match bare 10-char alphanumeric token
    assert np_mod._extract_user_code("Session ID: ABCDEF1234 logged in") is None
    assert np_mod._extract_user_code("ユーザー番号\nABCDE12345") == "ABCDE12345"


async def test_seven_detect_polling_error_no_false_positive() -> None:
    page = MagicMock()
    alert_loc = MagicMock()
    alert_loc.count = AsyncMock(return_value=0)
    page.locator.return_value = alert_loc

    # Normal help text mentioning 'エラー' must NOT raise
    normal = "エラーが発生した場合は店舗スタッフへお問い合わせください。"
    # Wait: the exact phrase 'エラーが発生しました' triggers; generic 'エラー時' / 'エラー' does not.
    assert await seven_mod._detect_polling_error(page, "※エラー時は再試行") is None
    assert await seven_mod._detect_polling_error(page, "処理中 受付中 エラーが発生しました") is None
    assert (
        await seven_mod._detect_polling_error(
            page, normal.replace("エラーが発生した場合は", "エラーが発生しました")
        )
        is not None
    )

    # Visible alert element triggers error
    alert_item = MagicMock()
    alert_item.is_visible = AsyncMock(return_value=True)
    alert_item.inner_text = AsyncMock(return_value="ファイルサイズ上限超過")
    alert_loc.count = AsyncMock(return_value=1)
    alert_loc.nth.return_value = alert_item
    assert await seven_mod._detect_polling_error(page, "通常画面") == "ファイルサイズ上限超過"


# ==================== Helper mock locator factory ====================


def _make_loc(
    *,
    count: int = 1,
    visible: bool = True,
    inner_text: str = "",
) -> MagicMock:
    loc = MagicMock()
    loc.first = loc
    loc.count = AsyncMock(return_value=count)
    loc.is_visible = AsyncMock(return_value=visible)
    loc.inner_text = AsyncMock(return_value=inner_text)
    loc.click = AsyncMock()
    loc.fill = AsyncMock()
    loc.check = AsyncMock()
    loc.set_input_files = AsyncMock()
    loc.wait_for = AsyncMock()
    loc.filter = MagicMock(return_value=loc)
    return loc


# ==================== Member mode failure & success tests ====================


async def test_networkprint_member_missing_doc_btn_raises(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = MagicMock()
    page.url = "https://networkprint.ne.jp/sharp_netprint/ja/mybox.aspx"
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.close = AsyncMock()

    def loc_map(selector: str) -> MagicMock:
        if selector in ("#txtId", "#txtPw", "#lnkLogin"):
            return _make_loc(count=1, visible=True)
        if "ui-dialog" in selector:
            return _make_loc(count=0, visible=False)
        if selector == "body":
            return _make_loc(count=1, visible=True, inner_text="マイボックス")
        if "文書を登録" in selector:
            return _make_loc(count=0, visible=False)
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map

    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)

    with pytest.raises(RuntimeError, match="文書登録リンク"):
        await np_mod.upload_to_networkprint(
            pdf, browser=browser, save_qr=False, user_id="u", password="p"
        )
    page.close.assert_awaited_once()


async def test_networkprint_member_missing_completion_raises_no_fake_success(
    tmp_path: Path,
) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = MagicMock()
    page.url = "https://networkprint.ne.jp/sharp_netprint/ja/upload.aspx"
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.close = AsyncMock()

    def loc_map(selector: str) -> MagicMock:
        if "ui-dialog" in selector:
            return _make_loc(count=0, visible=False)
        if selector == "body":
            return _make_loc(count=1, visible=True, inner_text="画面そのまま")
        if any(
            k in selector
            for k in (
                "#txtId",
                "#txtPw",
                "#lnkLogin",
                "文書を登録",
                "input[type='file']",
                "#registerButton",
            )
        ):
            return _make_loc(count=1, visible=True)
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map

    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)

    with pytest.raises(RuntimeError, match="登録完了を確認できません"):
        await np_mod.upload_to_networkprint(
            pdf, browser=browser, save_qr=False, user_id="u", password="p"
        )


async def test_networkprint_member_happy_path(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = MagicMock()
    page.url = "https://networkprint.ne.jp/sharp_netprint/ja/preview.aspx"
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.close = AsyncMock()

    body_text = "登録完了\nユーザー番号\nABCDE12345\n2026-12-30 15時頃まで\n3枚"

    def loc_map(selector: str) -> MagicMock:
        if "ui-dialog" in selector:
            return _make_loc(count=0, visible=False)
        if selector == "body":
            return _make_loc(count=1, visible=True, inner_text=body_text)
        if any(
            k in selector
            for k in (
                "#txtId",
                "#txtPw",
                "#lnkLogin",
                "文書を登録",
                "input[type='file']",
                "#registerButton",
            )
        ):
            return _make_loc(count=1, visible=True)
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map
    page.get_by_text.return_value = _make_loc(count=0, visible=False)

    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)

    res = await np_mod.upload_to_networkprint(
        pdf,
        browser=browser,
        save_qr=False,
        paper_size="A4",
        color_mode="mono",
        user_id="u",
        password="p",
    )
    assert res.print_code == "ABCDE12345"
    assert res.expires_at == "2026-12-30 15時頃まで"
    assert res.page_count == "3枚"
    assert res.color_mode == "mono"
    assert "60円" in (res.estimated_cost or "")


async def test_seven_member_missing_reg_link_raises(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = MagicMock()
    page.url = "https://www.printing.ne.jp/usr/web/NPCM0020.seam"
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.close = AsyncMock()

    def loc_map(selector: str) -> MagicMock:
        if "NPCM0010:" in selector:
            return _make_loc(count=1, visible=True)
        if selector == "body":
            return _make_loc(count=1, visible=True, inner_text="マイページ")
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map

    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)

    with pytest.raises(RuntimeError, match="文書登録リンク"):
        await seven_mod.upload_to_seven(
            pdf, browser=browser, save_qr=False, user_id="u", password="p"
        )


async def test_seven_member_no_fake_success_when_code_missing(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = MagicMock()
    page.url = "https://www.printing.ne.jp/usr/web/NPCM0030.seam"
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.close = AsyncMock()

    def loc_map(selector: str) -> MagicMock:
        if selector == "body":
            # Contains 8-char 'NPCM0010' which must NOT be mistaken for print code
            return _make_loc(count=1, visible=True, inner_text="NPCM0010 登録画面")
        if any(
            k in selector
            for k in ("NPCM0010:", "普通紙プリント", "input[type='file']", "input[type='submit']")
        ):
            return _make_loc(count=1, visible=True)
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map

    context = MagicMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = MagicMock()
    browser.new_context = AsyncMock(return_value=context)

    with pytest.raises(RuntimeError, match="プリント予約番号を取得できません"):
        await seven_mod.upload_to_seven(
            pdf, browser=browser, save_qr=False, user_id="u", password="p"
        )


async def test_seven_capture_qr_always_closes_popup_page(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    qr_page = MagicMock()
    qr_page.wait_for_load_state = AsyncMock()
    qr_page.locator.return_value = _make_loc(count=1, visible=True)
    qr_page.close = AsyncMock()

    page = MagicMock()

    def loc_map(selector: str) -> MagicMock:
        if "閉じる" in selector:
            return _make_loc(count=0, visible=False)
        if "コンビニでプリントする" in selector:
            return _make_loc(count=1, visible=True)
        return _make_loc(count=0, visible=False)

    page.locator.side_effect = loc_map

    class _ExpectPageCM:
        def __init__(self) -> None:
            self.value = AsyncMock(return_value=qr_page)()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    context = MagicMock()
    context.expect_page.return_value = _ExpectPageCM()

    with patch(
        "netprintconnect.seven_client.capture_qr_image",
        new=AsyncMock(side_effect=RuntimeError("screenshot failed")),
    ):
        saved = await seven_mod._capture_seven_qr(context, page, pdf, "AB12CD34")

    assert saved is None
    qr_page.close.assert_awaited_once()
