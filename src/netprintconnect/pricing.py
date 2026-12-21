"""料金計算ロジック"""

from __future__ import annotations

import re

_PAGE_COUNT_RE = re.compile(r"(\d+)")

_PHOTO_L_KEYS: frozenset[str] = frozenset({"l", "フォト用紙 l"})
_PHOTO_2L_KEYS: frozenset[str] = frozenset({"2l", "フォト用紙 2l"})
_MONO_MODES: frozenset[str] = frozenset({"mono", "monochrome", "black", "bw", "白黒"})
_COLOR_MODES: frozenset[str] = frozenset({"color", "カラー"})


def _parse_page_count(page_count_str: str | None) -> int | None:
    """ページ数表記から正の整数を抽出する。取得できない場合は None。"""
    if not page_count_str:
        return None
    match = _PAGE_COUNT_RE.search(page_count_str)
    if not match:
        return None
    count = int(match.group(1))
    return count if count > 0 else None


def _normalize_color_mode(color_mode: str | None) -> str | None:
    """カラーモードを 'mono' / 'color' / None に正規化する。"""
    if not color_mode:
        return None
    normalized = color_mode.strip().lower()
    if normalized in _MONO_MODES:
        return "mono"
    if normalized in _COLOR_MODES:
        return "color"
    return None


def estimate_cost(
    service: str,
    paper_size: str | None,
    color_mode: str | None,
    page_count_str: str | None,
) -> str:
    """
    コンビニ印刷の概算料金を算出する。
    - color_mode が None（店舗選択）の場合はレンジ表記を返す。
    - page_count_str が None（未取得）の場合は 1ページ/1枚あたりの表記を返す。
    """
    pages = _parse_page_count(page_count_str)
    normalized_color = _normalize_color_mode(color_mode)
    paper = (paper_size or "A4").strip().lower()

    is_seven = service == "seven"

    # 写真用紙 (L / 2L / フォト用紙 L / フォト用紙 2L)
    if paper in _PHOTO_L_KEYS or paper in _PHOTO_2L_KEYS:
        if paper in _PHOTO_2L_KEYS:
            unit = 100 if is_seven else 80
        else:
            unit = 40 if is_seven else 30
        if pages is None:
            return f"1枚あたり 約{unit}円 (写真用紙)"
        return f"約{unit * pages}円 (写真用紙 {pages}枚 × {unit}円)"

    # 普通紙 / はがき
    mono_unit = 20
    color_unit = 100 if paper == "a3" else 60

    if normalized_color == "mono":
        if pages is None:
            return f"1ページあたり 約{mono_unit}円 (白黒)"
        return f"約{mono_unit * pages}円 (白黒 {pages}枚 × {mono_unit}円)"

    if normalized_color == "color":
        if pages is None:
            return f"1ページあたり 約{color_unit}円 (カラー)"
        return f"約{color_unit * pages}円 (カラー {pages}枚 × {color_unit}円)"

    # 店舗選択 (color_mode is None)
    if pages is None:
        return f"1ページあたり 約{mono_unit}〜{color_unit}円 (店舗選択)"
    return f"約{mono_unit * pages}〜{color_unit * pages}円 (店舗選択 {pages}枚)"
