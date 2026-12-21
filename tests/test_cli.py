from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner

from netprintconnect.cli import PAPER_CHOICES, cli
from netprintconnect.models import PrintJobResult


def _fake_shared_browser(fake_browser: object):
    @asynccontextmanager
    async def _cm():
        yield fake_browser

    return _cm


def test_paper_choices_complete() -> None:
    expected = [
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
    assert PAPER_CHOICES == expected


def test_upload_json_output_includes_estimated_cost(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    fake_browser = MagicMock()

    np_res = PrintJobResult(
        service="networkprint",
        service_name="ネットワークプリント",
        file_name="sample.pdf",
        print_code="ABCDE12345",
        expires_at="2026-12-29 12時頃まで",
        page_count="2枚",
        color_mode="mono",
        estimated_cost="約40円 (白黒 2枚 × 20円)",
        details="案内",
    )

    runner = CliRunner()
    with (
        patch("netprintconnect.cli.shared_browser", _fake_shared_browser(fake_browser)),
        patch("netprintconnect.cli.upload_to_networkprint", new=AsyncMock(return_value=np_res)),
    ):
        result = runner.invoke(
            cli,
            [
                "upload",
                str(pdf),
                "--target",
                "networkprint",
                "--paper",
                "フォト用紙 L",
                "--json-output",
            ],
        )

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["success"] is True
    assert data["results"][0]["estimated_cost"] == "約40円 (白黒 2枚 × 20円)"
    assert data["errors"] == []


def test_upload_all_failed_exits_nonzero(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    fake_browser = MagicMock()

    runner = CliRunner()
    with (
        patch("netprintconnect.cli.shared_browser", _fake_shared_browser(fake_browser)),
        patch(
            "netprintconnect.cli.upload_to_networkprint",
            new=AsyncMock(side_effect=RuntimeError("np fail")),
        ),
        patch(
            "netprintconnect.cli.upload_to_seven",
            new=AsyncMock(side_effect=RuntimeError("seven fail")),
        ),
    ):
        result = runner.invoke(cli, ["upload", str(pdf), "--json-output"])

    assert result.exit_code == 1
    data = json.loads(result.output)
    assert data["success"] is False
    assert len(data["errors"]) == 2


def test_upload_pin_warning_emitted_once_and_shares_browser(tmp_path: Path) -> None:
    f1 = tmp_path / "a.pdf"
    f2 = tmp_path / "b.pdf"
    f1.write_bytes(b"%PDF-1.4\n")
    f2.write_bytes(b"%PDF-1.4\n")
    fake_browser = MagicMock()
    seen_browsers: list[object] = []

    async def fake_np(file_path, browser=None, **_kwargs):
        seen_browsers.append(browser)
        return PrintJobResult(
            service="networkprint",
            service_name="NP",
            file_name=Path(file_path).name,
            print_code="ABCDE12345",
            expires_at="2026-12-29",
            color_mode="店舗選択",
            estimated_cost="1ページあたり 約20〜60円 (店舗選択)",
            details="ok",
        )

    async def fake_seven(file_path, browser=None, **_kwargs):
        seen_browsers.append(browser)
        return PrintJobResult(
            service="seven",
            service_name="Seven",
            file_name=Path(file_path).name,
            print_code="12345678",
            expires_at="2026/12/22 23:59",
            color_mode="店舗選択",
            estimated_cost="1ページあたり 約20〜60円 (店舗選択)",
            details="ok",
        )

    runner = CliRunner()
    with (
        patch("netprintconnect.cli.shared_browser", _fake_shared_browser(fake_browser)),
        patch("netprintconnect.cli.upload_to_networkprint", side_effect=fake_np),
        patch("netprintconnect.cli.upload_to_seven", side_effect=fake_seven),
    ):
        result = runner.invoke(
            cli,
            ["upload", str(f1), str(f2), "--target", "all", "--pin", "1234", "--verbose"],
        )

    assert result.exit_code == 0, result.output
    assert result.output.count("PINはセブン-イレブンにのみ適用されます") == 1
    assert len(seen_browsers) == 4
    assert all(b is fake_browser for b in seen_browsers)


def test_clean_dry_run_recursive_and_symlink_skip(tmp_path: Path) -> None:
    top_qr = tmp_path / "doc_123_qr.png"
    top_qr.write_bytes(b"png")
    sub = tmp_path / "nested"
    sub.mkdir()
    nested_qr = sub / "debug_page.png"
    nested_qr.write_bytes(b"png")
    keep = tmp_path / "photo.png"
    keep.write_bytes(b"keep")

    link = tmp_path / "link_qr.png"
    symlink_created = False
    try:
        link.symlink_to(keep)
        symlink_created = True
    except OSError:
        symlink_created = False

    runner = CliRunner()

    dry = runner.invoke(cli, ["clean", "--dir", str(tmp_path), "--dry-run", "--recursive"])
    assert dry.exit_code == 0
    assert "[DRY-RUN]" in dry.output
    assert top_qr.exists()
    assert nested_qr.exists()
    assert keep.exists()

    real = runner.invoke(cli, ["clean", "--dir", str(tmp_path), "--recursive"])
    assert real.exit_code == 0
    assert not top_qr.exists()
    assert not nested_qr.exists()
    assert keep.exists()
    if symlink_created:
        assert link.is_symlink()
        assert "シンボリックリンク" in real.output


def test_setup_claude_includes_allowed_dirs() -> None:
    runner = CliRunner()
    result = runner.invoke(cli, ["setup-claude"])
    assert result.exit_code == 0
    json_start = result.output.index("{")
    cfg = json.loads(result.output[json_start:])
    env = cfg["mcpServers"]["netprintconnect"]["env"]
    assert "NETPRINT_ALLOWED_DIRS" in env
    assert env["NETPRINT_ALLOWED_DIRS"]
