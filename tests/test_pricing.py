from __future__ import annotations

import pytest

from netprintconnect.pricing import _parse_page_count, estimate_cost


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("不明", None),
        ("0枚", None),
        ("1枚", 1),
        ("12ページ", 12),
    ],
)
def test_parse_page_count(raw: str | None, expected: int | None) -> None:
    assert _parse_page_count(raw) == expected


def test_estimate_cost_plain_paper_known_pages() -> None:
    assert estimate_cost("seven", "A4", "mono", "3枚") == "約60円 (白黒 3枚 × 20円)"
    assert estimate_cost("seven", "A4", "color", "2枚") == "約120円 (カラー 2枚 × 60円)"
    assert estimate_cost("seven", "A3", "color", "2枚") == "約200円 (カラー 2枚 × 100円)"
    assert estimate_cost("networkprint", "B4", "白黒", "4枚") == "約80円 (白黒 4枚 × 20円)"
    assert estimate_cost("networkprint", "A3", "カラー", "1枚") == "約100円 (カラー 1枚 × 100円)"
    assert estimate_cost("seven", "はがき", "color", "2枚") == "約120円 (カラー 2枚 × 60円)"


def test_estimate_cost_photo_sizes_strict() -> None:
    assert estimate_cost("seven", "L", None, "2枚") == "約80円 (写真用紙 2枚 × 40円)"
    assert estimate_cost("seven", "フォト用紙 L", None, "1枚") == "約40円 (写真用紙 1枚 × 40円)"
    assert estimate_cost("seven", "2L", None, "2枚") == "約200円 (写真用紙 2枚 × 100円)"
    assert estimate_cost("seven", "フォト用紙 2L", None, "1枚") == "約100円 (写真用紙 1枚 × 100円)"

    assert estimate_cost("networkprint", "L", None, "2枚") == "約60円 (写真用紙 2枚 × 30円)"
    assert (
        estimate_cost("networkprint", "フォト用紙 L", None, "1枚") == "約30円 (写真用紙 1枚 × 30円)"
    )
    assert estimate_cost("networkprint", "2L", None, "2枚") == "約160円 (写真用紙 2枚 × 80円)"
    assert (
        estimate_cost("networkprint", "フォト用紙 2L", None, "1枚")
        == "約80円 (写真用紙 1枚 × 80円)"
    )


def test_estimate_cost_store_choice_and_unknown_pages() -> None:
    assert estimate_cost("seven", "A4", None, "2枚") == "約40〜120円 (店舗選択 2枚)"
    assert estimate_cost("seven", "A3", None, "1枚") == "約20〜100円 (店舗選択 1枚)"
    assert estimate_cost("networkprint", "A4", None, None) == "1ページあたり 約20〜60円 (店舗選択)"
    assert estimate_cost("seven", "A4", "mono", None) == "1ページあたり 約20円 (白黒)"
    assert estimate_cost("seven", "A3", "color", None) == "1ページあたり 約100円 (カラー)"
    assert estimate_cost("networkprint", "L", None, None) == "1枚あたり 約30円 (写真用紙)"
