"""セキュリティ・入力検証および安全なファイル操作ヘルパー"""

from __future__ import annotations

import os
import re
from pathlib import Path

ALLOWED_PRINT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".jpg",
        ".jpeg",
        ".png",
        ".bmp",
        ".gif",
        ".tif",
        ".tiff",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".rtf",
        ".xps",
    }
)

ALLOWED_TARGETS: frozenset[str] = frozenset({"all", "seven", "networkprint"})

_PAPER_SIZE_MAP: dict[str, str] = {
    "a4": "A4",
    "b5": "B5",
    "b4": "B4",
    "a3": "A3",
    "l": "L",
    "2l": "2L",
    "フォト用紙 l": "フォト用紙 L",
    "フォト用紙 2l": "フォト用紙 2L",
    "はがき": "はがき",
}

MONO_COLOR_MODES: frozenset[str] = frozenset({"mono", "monochrome", "black", "bw", "白黒"})
COLOR_COLOR_MODES: frozenset[str] = frozenset({"color", "カラー"})
ALLOWED_COLOR_MODES: frozenset[str] = MONO_COLOR_MODES | COLOR_COLOR_MODES

_PRINT_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PIN_RE = re.compile(r"^\d{4}$")


def _norm_path(path: Path) -> Path:
    """比較用にパスを正規化する（Windowsの大文字小文字・区切り文字差を吸収）。"""
    return Path(os.path.normcase(str(path)))


def validate_target(target: str) -> str:
    """アップロード対象サービス名を検証・正規化する。"""
    normalized = (target or "").strip().lower()
    if normalized not in ALLOWED_TARGETS:
        allowed = ", ".join(sorted(ALLOWED_TARGETS))
        raise ValueError(f"無効な対象サービスです: {target!r} (許可値: {allowed})")
    return normalized


def validate_paper_size(paper_size: str | None) -> str | None:
    """用紙サイズを検証・正規化する（セレクタインジェクション防止）。"""
    if paper_size is None:
        return None
    normalized = paper_size.strip().lower()
    if normalized not in _PAPER_SIZE_MAP:
        raise ValueError(f"無効な用紙サイズです: {paper_size!r}")
    return _PAPER_SIZE_MAP[normalized]


def validate_color_mode(color_mode: str | None) -> str | None:
    """カラーモードを検証し、正規値 ('color' / 'mono') に変換する。"""
    if color_mode is None:
        return None
    normalized = color_mode.strip().lower()
    if normalized in MONO_COLOR_MODES:
        return "mono"
    if normalized in COLOR_COLOR_MODES:
        return "color"
    raise ValueError(f"無効なカラーモードです: {color_mode!r}")


def validate_pin(pin: str | None) -> str | None:
    """暗証番号（4桁半角数字）を検証する。"""
    if pin is None:
        return None
    cleaned = str(pin).strip()
    if not _PIN_RE.match(cleaned):
        raise ValueError("暗証番号 (PIN) は半角数字4桁で指定してください。")
    return cleaned


def validate_credentials_scope(target: str, user_id: str | None, password: str | None) -> None:
    """
    認証情報の指定スコープを検証する。
    - 異なる第三者サービス（セブン/ネットワークプリント）両方へ同一資格情報を送信しない
    - IDとパスワードの片側のみ指定による意図しないゲストフォールバックを防ぐ
    """
    has_user = bool(user_id and user_id.strip())
    has_pass = bool(password)
    if has_user != has_pass:
        raise ValueError(
            "会員ログインを利用する場合は、ユーザーIDとパスワードの両方を指定してください。"
        )
    if target == "all" and has_user and has_pass:
        raise ValueError(
            "セキュリティ保護のため、target='all' で共通の認証情報を直接指定することはできません。"
            "サービスを限定するか、環境変数 (NETWORKPRINT_* / SEVEN_*) を使用してください。"
        )


def validate_upload_file(file_path: str | Path, max_size_mb: float = 10.0) -> Path:
    """
    アップロード対象ファイルの安全性・形式・サイズを検証する。
    環境変数 NETPRINT_ALLOWED_DIRS が設定されている場合、存在確認より前に
    許可ディレクトリ配下か検証する（ディレクトリ外の存在オラクル防止）。
    """
    path = Path(file_path).expanduser().resolve()

    allowed_dirs_env = os.environ.get("NETPRINT_ALLOWED_DIRS", "").strip()
    if allowed_dirs_env:
        allowed_dirs = [
            Path(d).expanduser().resolve() for d in allowed_dirs_env.split(os.pathsep) if d.strip()
        ]
        if allowed_dirs:
            norm_path = _norm_path(path)
            if not any(norm_path.is_relative_to(_norm_path(d)) for d in allowed_dirs):
                raise PermissionError(
                    f"許可されたディレクトリ外のファイルはアップロードできません: {path.name}"
                )

    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not path.is_file():
        raise ValueError(f"通常ファイルのみアップロード可能です: {path}")

    if path.suffix.lower() not in ALLOWED_PRINT_EXTENSIONS:
        raise ValueError(
            f"未対応のファイル形式です: {path.suffix or '(拡張子なし)'}。"
            "PDFまたは対応する画像・文書ファイルのみ指定してください。"
        )

    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        raise ValueError("空のファイルはアップロードできません。")

    size_mb = size_bytes / (1024 * 1024)
    if size_mb > max_size_mb:
        raise ValueError(
            f"ファイルサイズが上限（{max_size_mb:g}MB）を超えています: {size_mb:.2f}MB"
        )

    return path


def get_chromium_launch_args() -> list[str]:
    """
    Chromium 起動引数を返す。
    --no-sandbox はサンドボックス保護を無効化するためデフォルトでは付与せず、
    コンテナ環境等で必要な場合のみ NETPRINT_CHROMIUM_NO_SANDBOX=1 で明示的に有効化する。
    """
    args = ["--disable-blink-features=AutomationControlled"]
    if os.environ.get("NETPRINT_CHROMIUM_NO_SANDBOX", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        args.append("--no-sandbox")
    return args


def build_safe_qr_path(source_path: Path, print_code: str) -> Path:
    """予約番号から安全なQRコード保存先パスを生成し、パストラバーサルおよびシンボリックリンク上書きを防ぐ。"""
    cleaned_code = (print_code or "").strip()
    if not _PRINT_CODE_RE.match(cleaned_code):
        raise ValueError("QRコード保存用の予約番号フォーマットが不正です。")

    parent_dir = source_path.parent.resolve()
    dest = parent_dir / f"{source_path.stem}_{cleaned_code}_qr.png"
    if _norm_path(dest.parent.resolve()) != _norm_path(parent_dir):
        raise ValueError("QRコードの保存先パスが不正です。")
    if dest.is_symlink():
        raise ValueError(f"シンボリックリンクへの上書きは禁止されています: {dest}")
    return dest


def restrict_file_permissions(path: Path) -> None:
    """POSIX環境で生成ファイル（QRコード等）のパーミッションを所有者のみ読み書き可能 (0600) に制限する。"""
    if os.name == "posix" and path.exists() and not path.is_symlink():
        os.chmod(path, 0o600)


def sanitize_error_message(message: str, secrets: tuple[str | None, ...] = ()) -> str:
    """エラーメッセージから機密情報（パスワード・暗証番号等）をマスクする。"""
    sanitized = str(message)
    for secret in secrets:
        if secret and len(secret) >= 3:
            sanitized = sanitized.replace(secret, "****")
    return sanitized
