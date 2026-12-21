from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PrintJobResult:
    service: str  # "networkprint" (Lawson/FamilyMart) or "seven" (Seven-Eleven)
    service_name: str  # 人間向けの名称
    file_name: str  # ファイル名
    print_code: str  # 予約番号 / ユーザー番号
    expires_at: str | None  # 有効期限
    page_count: str | None = None  # ページ数 / 枚数
    color_mode: str | None = None  # カラーモード
    estimated_cost: str | None = None  # 概算料金
    qr_code_path: str | None = None  # QRコード画像が保存されたパス（任意）
    details: str | None = None  # 追加補足情報
