"""PDF・画像のページ数取得ユーティリティ"""

from __future__ import annotations

import logging
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff"}
)


def get_pdf_page_count(path: Path) -> int | None:
    """
    PDFファイルのページ数を返す。
    - 非PDFファイルの場合は None を返す。
    - 暗号化PDFの場合は分かりやすい ValueError を送出する。
    - 破損などで読み取れない場合は警告ログを出力して None を返す。
    """
    if path.suffix.lower() != ".pdf":
        return None

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise ValueError(
                "暗号化（パスワード保護）されたPDFは処理できません。"
                "パスワードを解除したファイルを使用してください。"
            )
        return len(reader.pages)
    except ValueError:
        raise
    except PdfReadError as exc:
        logger.warning("PDFページ数の取得に失敗しました (%s): %s", path.name, exc)
        return None


def detect_page_count_label(path: Path) -> str | None:
    """
    PDFまたは画像ファイルからページ数/枚数ラベル (例: '3枚') を取得する。
    判定できない拡張子や読み取り不能時は None を返す。
    """
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return "1枚"
    if suffix == ".pdf":
        count = get_pdf_page_count(path)
        return f"{count}枚" if count is not None else None
    return None
