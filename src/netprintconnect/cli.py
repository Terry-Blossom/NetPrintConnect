from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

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
)
from .seven_client import upload_to_seven

logger = logging.getLogger(__name__)

console = Console()
err_console = Console(stderr=True)

PAPER_CHOICES = [
    "A4",
    "B5",
    "B4",
    "A3",
    "L",
    "2L",
    "フォト用紙 L",
    "フォト用紙 2L",
    "はがき",
]

DEFAULT_MAX_CONCURRENCY = 2


@click.group(invoke_without_command=True)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """ネットワークプリント & ネットプリント ヘッドレスアップロードツール"""
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())


@cli.command("upload")
@click.argument(
    "file_paths",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--target",
    "-t",
    type=click.Choice(["all", "seven", "networkprint"], case_sensitive=False),
    default="all",
    show_default=True,
    help="アップロード対象 (all: 両方, seven: セブン-イレブン, networkprint: ファミマ/ローソン等)",
)
@click.option(
    "--paper",
    "-p",
    type=click.Choice(PAPER_CHOICES, case_sensitive=False),
    default="A4",
    show_default=True,
    help="用紙サイズ (A4, B5, B4, A3, L, 2L, フォト用紙 L, フォト用紙 2L, はがき)",
)
@click.option(
    "--color",
    "-c",
    type=click.Choice(["color", "mono"], case_sensitive=False),
    default=None,
    help="カラーモード (color: カラー, mono: 白黒)",
)
@click.option(
    "--pin",
    type=str,
    default=None,
    help="暗証番号 (4桁数字、セブン-イレブンのみ対応)",
)
@click.option(
    "--no-qr",
    is_flag=True,
    default=False,
    help="QRコード画像の保存をスキップ",
)
@click.option(
    "--user",
    "-u",
    default=None,
    help="会員ユーザー名 / メールアドレス (環境変数: NETWORKPRINT_USER / SEVEN_USER)",
)
@click.option(
    "--password",
    "-P",
    default=None,
    help="会員パスワード (環境変数: NETWORKPRINT_PASSWORD / SEVEN_PASSWORD)",
)
@click.option(
    "--json-output",
    is_flag=True,
    default=False,
    help="結果をJSON形式で標準出力に出力（AI・スクリプト連携用）",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="詳細ログ（DEBUGレベル）を標準エラー出力へ表示",
)
def upload_command(
    file_paths: tuple[Path, ...],
    target: str,
    paper: str,
    color: str | None,
    pin: str | None,
    no_qr: bool,
    user: str | None,
    password: str | None,
    json_output: bool,
    verbose: bool,
) -> None:
    """指定したファイル（単一または複数）をコンビニプリントにアップロードし、予約番号を発行します。"""
    configure_logging(verbose=verbose)

    try:
        validated_target = validate_target(target)
        validated_paper = validate_paper_size(paper) or "A4"
        validated_color = validate_color_mode(color)
        validated_pin = validate_pin(pin)
        validate_credentials_scope(validated_target, user, password)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc

    if password and not json_output:
        err_console.print(
            "[yellow]警告: --password (-P) 引数はプロセス一覧やシェル履歴に残る可能性があります。"
            "環境変数 (NETWORKPRINT_PASSWORD / SEVEN_PASSWORD) の使用を推奨します。[/yellow]"
        )

    exit_code = asyncio.run(
        _run_upload_all(
            file_paths,
            validated_target,
            paper_size=validated_paper,
            color_mode=validated_color,
            pin=validated_pin,
            save_qr=not no_qr,
            user=user,
            password=password,
            json_output=json_output,
        )
    )
    if exit_code != 0:
        sys.exit(exit_code)


async def _run_single_service_upload(
    semaphore: asyncio.Semaphore,
    file_path: Path,
    svc_name: str,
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
                file_path,
                browser=browser,
                save_qr=save_qr,
                paper_size=paper_size,
                color_mode=color_mode,
                user_id=user_id,
                password=password,
            )
        return await upload_to_seven(
            file_path,
            browser=browser,
            save_qr=save_qr,
            paper_size=paper_size,
            color_mode=color_mode,
            pin=pin,
            user_id=user_id,
            password=password,
        )


async def _run_upload_all(
    file_paths: tuple[Path, ...],
    target: str,
    paper_size: str,
    color_mode: str | None,
    pin: str | None,
    save_qr: bool,
    user: str | None,
    password: str | None,
    json_output: bool,
) -> int:
    all_results: list[PrintJobResult] = []
    all_errors: list[dict[str, str]] = []

    np_user = user or os.environ.get("NETWORKPRINT_USER")
    np_pass = password or os.environ.get("NETWORKPRINT_PASSWORD")
    seven_user = user or os.environ.get("SEVEN_USER")
    seven_pass = password or os.environ.get("SEVEN_PASSWORD")

    np_member_enabled = bool(np_user and np_pass)
    seven_member_enabled = bool(seven_user and seven_pass)
    member_active = (target in {"all", "networkprint"} and np_member_enabled) or (
        target in {"all", "seven"} and seven_member_enabled
    )

    secrets = (
        password,
        pin,
        os.environ.get("NETWORKPRINT_PASSWORD"),
        os.environ.get("SEVEN_PASSWORD"),
    )

    if pin and target in {"all", "networkprint"} and not json_output:
        console.print(
            "[dim yellow]※ ネットワークプリント (ファミマ/ローソン) はゲスト暗証番号非対応のため、"
            "PINはセブン-イレブンにのみ適用されます。[/dim yellow]"
        )

    if not json_output:
        for file_path in file_paths:
            console.print(f"[bold cyan]ファイル:[/bold cyan] {file_path.resolve()}")
            console.print(
                f"[bold cyan]対象サービス:[/bold cyan] {target} | "
                f"[bold cyan]サイズ:[/bold cyan] {paper_size}"
                + (f" | [bold cyan]カラー:[/bold cyan] {color_mode}" if color_mode else "")
                + (" | [bold cyan]暗証番号:[/bold cyan] ****" if pin else "")
                + (" | [bold cyan]会員モード:[/bold cyan] 有効" if member_active else "")
                + "\n"
            )

    semaphore = asyncio.Semaphore(DEFAULT_MAX_CONCURRENCY)
    job_meta: list[tuple[Path, str]] = []

    async with shared_browser() as browser:
        coros = []
        for file_path in file_paths:
            if target in {"all", "networkprint"}:
                job_meta.append((file_path, "networkprint"))
                coros.append(
                    _run_single_service_upload(
                        semaphore,
                        file_path,
                        "networkprint",
                        browser,
                        save_qr=save_qr,
                        paper_size=paper_size,
                        color_mode=color_mode,
                        pin=None,
                        user_id=np_user,
                        password=np_pass,
                    )
                )
            if target in {"all", "seven"}:
                job_meta.append((file_path, "seven"))
                coros.append(
                    _run_single_service_upload(
                        semaphore,
                        file_path,
                        "seven",
                        browser,
                        save_qr=save_qr,
                        paper_size=paper_size,
                        color_mode=color_mode,
                        pin=pin,
                        user_id=seven_user,
                        password=seven_pass,
                    )
                )

        outcomes = await asyncio.gather(*coros, return_exceptions=True)

    for (file_path, svc_name), outcome in zip(job_meta, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            safe_err = sanitize_error_message(str(outcome), secrets)
            all_errors.append({"file": file_path.name, "service": svc_name, "error": safe_err})
            logger.error("Upload failed (%s / %s): %s", file_path.name, svc_name, safe_err)
            if not json_output:
                console.print(f"[bold red]× {svc_name} エラー:[/bold red] {safe_err}")
        else:
            all_results.append(outcome)

    if json_output:
        output_data = {
            "success": len(all_results) > 0,
            "results": [
                {
                    "service": r.service,
                    "service_name": r.service_name,
                    "file_name": r.file_name,
                    "print_code": r.print_code,
                    "expires_at": r.expires_at,
                    "page_count": r.page_count,
                    "color_mode": r.color_mode,
                    "estimated_cost": r.estimated_cost,
                    "qr_code_path": r.qr_code_path,
                    "details": r.details,
                }
                for r in all_results
            ],
            "errors": all_errors,
        }
        print(json.dumps(output_data, ensure_ascii=False, indent=2))
        return 1 if (not all_results and all_errors) else 0

    if all_results:
        table = Table(
            title="コンビニプリント 予約番号一覧",
            show_header=True,
            header_style="bold magenta",
        )
        table.add_column("ファイル名", style="bold")
        table.add_column("対象コンビニ", style="cyan")
        table.add_column("予約コード / ユーザー番号", style="bold yellow")
        table.add_column("ページ数", style="blue")
        table.add_column("概算料金", style="magenta")
        table.add_column("有効期限", style="green")
        table.add_column("QRコード", style="dim")

        for r in all_results:
            table.add_row(
                r.file_name,
                r.service_name,
                r.print_code,
                r.page_count or "ー",
                r.estimated_cost or "ー",
                r.expires_at or "ー",
                Path(r.qr_code_path).name if r.qr_code_path else "なし",
            )
        console.print(table)
        console.print()

        for r in all_results:
            panel_content = (
                f"[bold]{r.file_name}[/bold] ({r.service_name})\n"
                f"予約番号: [bold yellow]{r.print_code}[/bold yellow]\n"
                f"有効期限: {r.expires_at}\n"
                f"概算料金: [bold magenta]{r.estimated_cost or '要確認'}[/bold magenta]\n"
                f"ページ数: {r.page_count or '未取得'} | カラー設定: {r.color_mode}\n"
                f"操作案内: {r.details}"
            )
            if r.qr_code_path:
                panel_content += f"\nQRコード画像: {r.qr_code_path}"
            console.print(Panel(panel_content, border_style="green"))

            try:
                import qrcode

                qr = qrcode.QRCode(border=1)
                qr.add_data(r.print_code)
                qr.make(fit=True)
                buf = io.StringIO()
                qr.print_ascii(out=buf, invert=True)
                console.print(f"[bold cyan]ターミナル用QRコード ({r.service_name}):[/bold cyan]")
                print(buf.getvalue())
            except Exception as exc:
                logger.debug("Skipped terminal ASCII QR rendering: %s", exc)

    return 1 if (not all_results and all_errors) else 0


@cli.command("clean")
@click.option(
    "--dir",
    "-d",
    "target_dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
    help="クリーンアップ対象ディレクトリ",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="削除対象の一覧のみ表示し、実際の削除は行わない",
)
@click.option(
    "--recursive",
    "-r",
    is_flag=True,
    default=False,
    help="サブディレクトリも再帰的に探索する",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="詳細ログを表示する",
)
def clean_command(
    target_dir: Path,
    dry_run: bool,
    recursive: bool,
    verbose: bool,
) -> None:
    """生成されたQRコード画像や一時ファイルを一括削除します。"""
    configure_logging(verbose=verbose)

    count = 0
    skipped = 0
    seen: set[Path] = set()
    glob_fn = target_dir.rglob if recursive else target_dir.glob

    for pattern in ("*_qr.png", "debug_*.png"):
        for file in sorted(glob_fn(pattern)):
            if file in seen:
                continue
            seen.add(file)

            if file.is_symlink():
                skipped += 1
                logger.info("Skipped symlink: %s", file)
                console.print(f"[dim]スキップ (シンボリックリンク): {file}[/dim]")
                continue
            if not file.is_file():
                skipped += 1
                logger.info("Skipped non-file: %s", file)
                continue

            if dry_run:
                console.print(f"[yellow][DRY-RUN] 削除予定: {file}[/yellow]")
                count += 1
                continue

            try:
                file.unlink()
                count += 1
            except OSError as exc:
                skipped += 1
                logger.warning("Failed to remove %s: %s", file, exc)
                err_console.print(f"[red]削除失敗: {file} ({exc})[/red]")

    if dry_run:
        console.print(
            f"[bold cyan]{count} 個の一時ファイルが削除対象です（スキップ: {skipped}）。[/bold cyan]"
        )
    else:
        console.print(
            f"[bold green]{count} 個の一時ファイルをクリーンアップしました（スキップ: {skipped}）。[/bold green]"
        )


@cli.command("setup-claude")
def setup_claude_command() -> None:
    """Claude Desktop 用の MCP 設定スニペットを表示します。"""
    default_allowed_dir = str(Path.home() / "Documents" / "PrintQueue")
    cfg = {
        "mcpServers": {
            "netprintconnect": {
                "command": sys.executable,
                "args": ["-m", "netprintconnect.mcp_server"],
                "env": {
                    "NETPRINT_ALLOWED_DIRS": default_allowed_dir,
                },
            }
        }
    }
    console.print(
        '[bold cyan]以下のJSONを claude_desktop_config.json の "mcpServers" に追加してください:[/bold cyan]\n'
    )
    print(json.dumps(cfg, ensure_ascii=False, indent=2))


@cli.command("server")
def server_command() -> None:
    """MCP (Model Context Protocol) サーバーとして起動します。"""
    from .mcp_server import run_mcp_server

    run_mcp_server()


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
