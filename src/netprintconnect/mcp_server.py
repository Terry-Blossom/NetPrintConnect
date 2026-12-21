from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from .browser import configure_logging, shared_browser
from .models import PrintJobResult
from .networkprint_client import upload_to_networkprint
from .security import (
    sanitize_error_message,
    validate_color_mode,
    validate_credentials_scope,
    validate_paper_size,
    validate_pin,
    validate_target,
    validate_upload_file,
)
from .seven_client import upload_to_seven

logger = logging.getLogger(__name__)
mcp = MCPServer("netprintconnect-server")

DEFAULT_MAX_CONCURRENCY = 2


async def _run_service(
    semaphore: asyncio.Semaphore,
    svc_name: str,
    path: Path,
    browser: Any,
    *,
    save_qr: bool,
    paper_size: str,
    color_mode: str | None,
    pin: str | None,
    user_id: str | None,
    password: str | None,
) -> PrintJobResult:
    async with semaphore:
        if svc_name == "networkprint":
            return await upload_to_networkprint(
                path,
                browser=browser,
                save_qr=save_qr,
                paper_size=paper_size,
                color_mode=color_mode,
                user_id=user_id,
                password=password,
            )
        return await upload_to_seven(
            path,
            browser=browser,
            save_qr=save_qr,
            paper_size=paper_size,
            color_mode=color_mode,
            pin=pin,
            user_id=user_id,
            password=password,
        )


def _format_result(
    res: PrintJobResult,
    paper_size: str,
    validated_pin: str | None,
) -> str:
    if res.service == "networkprint":
        return (
            f"【{res.service_name}】\n"
            f"・ユーザー番号: {res.print_code}\n"
            f"・用紙サイズ: {paper_size}\n"
            f"・カラーモード: {res.color_mode or '店舗選択'}\n"
            f"・ページ数: {res.page_count or '未取得'}\n"
            f"・概算料金: {res.estimated_cost or '要確認'}\n"
            f"・有効期限: {res.expires_at}\n"
            f"・案内: {res.details}\n"
            + (f"・QRコード画像: {res.qr_code_path}\n" if res.qr_code_path else "")
        )
    return (
        f"【{res.service_name}】\n"
        f"・プリント予約番号: {res.print_code}\n"
        f"・用紙サイズ: {paper_size}\n"
        f"・カラーモード: {res.color_mode or '店舗選択'}\n"
        f"・ページ数: {res.page_count or '未取得'}\n"
        f"・概算料金: {res.estimated_cost or '要確認'}\n"
        f"・有効期限: {res.expires_at}\n"
        + ("・暗証番号: 設定済み (****)\n" if validated_pin else "")
        + f"・案内: {res.details}\n"
        + (f"・QRコード画像: {res.qr_code_path}\n" if res.qr_code_path else "")
    )


@mcp.tool()
async def upload_document_for_print(
    file_path: str,
    target: str = "all",
    paper_size: str = "A4",
    color_mode: str | None = None,
    pin: str | None = None,
    save_qr: bool = True,
) -> str:
    """
    指定したPDF・画像等のファイルをコンビニ印刷（ネットワークプリント / ネットプリント）にヘッドレスでアップロードし、
    店舗マルチコピー機で入力する予約番号・ユーザー番号を発行します。

    セキュリティ方針:
    - 会員ログイン認証情報はツール引数では受け付けず、環境変数からのみ取得します:
      NETWORKPRINT_USER / NETWORKPRINT_PASSWORD (ファミマ/ローソン等)
      SEVEN_USER / SEVEN_PASSWORD (セブン-イレブン)
    - アップロード許可ディレクトリを制限するため、環境変数 NETPRINT_ALLOWED_DIRS の設定を推奨します。

    :param file_path: アップロードするファイルの絶対パスまたは相対パス (PDF, JPG, PNG等)
    :param target: 対象サービス ('all': 両方, 'seven': セブン-イレブン, 'networkprint': ファミマ/ローソン等)
    :param paper_size: 用紙サイズ ('A4', 'B5', 'B4', 'A3', 'L', '2L', 'フォト用紙 L', 'フォト用紙 2L', 'はがき')
    :param color_mode: カラー設定 ('color': カラー, 'mono': 白黒)
    :param pin: 暗証番号 (数字4桁、セブン-イレブンのみ対応)
    :param save_qr: QRコード画像をファイルと同じディレクトリに保存するかどうか
    """
    configure_logging(verbose=False)

    np_user = os.environ.get("NETWORKPRINT_USER")
    np_pass = os.environ.get("NETWORKPRINT_PASSWORD")
    seven_user = os.environ.get("SEVEN_USER")
    seven_pass = os.environ.get("SEVEN_PASSWORD")
    secrets = (pin, np_pass, seven_pass)

    try:
        validated_target = validate_target(target)
        validated_paper = validate_paper_size(paper_size) or "A4"
        validated_color = validate_color_mode(color_mode)
        validated_pin = validate_pin(pin)
        if validated_target in {"all", "networkprint"}:
            validate_credentials_scope("networkprint", np_user, np_pass)
        if validated_target in {"all", "seven"}:
            validate_credentials_scope("seven", seven_user, seven_pass)
        path = validate_upload_file(file_path, max_size_mb=10.0)
    except (FileNotFoundError, PermissionError, ValueError) as exc:
        return f"エラー: {sanitize_error_message(str(exc), secrets)}"

    results: list[str] = []
    errors: list[str] = []
    notes: list[str] = []

    if validated_pin and validated_target in {"all", "networkprint"}:
        notes.append(
            "※ ネットワークプリント (ファミマ/ローソン等) は暗証番号 (PIN) 非対応のため、"
            "PIN はセブン-イレブンにのみ適用されます（networkprint では無視されました）。"
        )

    services: list[tuple[str, str | None, str | None, str | None]] = []
    if validated_target in {"all", "networkprint"}:
        services.append(("networkprint", None, np_user, np_pass))
    if validated_target in {"all", "seven"}:
        services.append(("seven", validated_pin, seven_user, seven_pass))

    semaphore = asyncio.Semaphore(DEFAULT_MAX_CONCURRENCY)
    async with shared_browser() as browser:
        coros = [
            _run_service(
                semaphore,
                svc_name,
                path,
                browser,
                save_qr=save_qr,
                paper_size=validated_paper,
                color_mode=validated_color,
                pin=svc_pin,
                user_id=svc_user,
                password=svc_pass,
            )
            for svc_name, svc_pin, svc_user, svc_pass in services
        ]
        outcomes = await asyncio.gather(*coros, return_exceptions=True)

    for (svc_name, _, _, _), outcome in zip(services, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            safe_err = sanitize_error_message(str(outcome), secrets)
            logger.error("MCP upload failed (%s): %s", svc_name, safe_err)
            label = (
                "ネットワークプリント (ファミマ/ローソン)"
                if svc_name == "networkprint"
                else "セブン-イレブン ネットプリント"
            )
            errors.append(f"{label} アップロード失敗: {safe_err}")
        else:
            results.append(_format_result(outcome, validated_paper, validated_pin))

    output_lines: list[str] = []
    if notes:
        output_lines.extend(notes)
        output_lines.append("")
    if results:
        output_lines.append("アップロードが完了し、印刷用番号が発行されました：\n")
        output_lines.extend(results)
    if errors:
        output_lines.append("\n一部エラーが発生しました：")
        output_lines.extend(errors)

    return "\n".join(output_lines)


def run_mcp_server() -> None:
    mcp.run()


if __name__ == "__main__":
    run_mcp_server()
