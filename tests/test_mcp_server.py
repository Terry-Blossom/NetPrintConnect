from __future__ import annotations

import inspect
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from netprintconnect.mcp_server import upload_document_for_print
from netprintconnect.models import PrintJobResult


def _fake_shared_browser(fake_browser: object):
    @asynccontextmanager
    async def _cm():
        yield fake_browser

    return _cm


def test_mcp_tool_has_no_credential_arguments() -> None:
    sig = inspect.signature(upload_document_for_print)
    assert "user_id" not in sig.parameters
    assert "password" not in sig.parameters
    assert list(sig.parameters.keys()) == [
        "file_path",
        "target",
        "paper_size",
        "color_mode",
        "pin",
        "save_qr",
    ]


async def test_mcp_tool_formats_color_page_count_and_pin_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(tmp_path))
    monkeypatch.delenv("NETWORKPRINT_USER", raising=False)
    monkeypatch.delenv("NETWORKPRINT_PASSWORD", raising=False)
    monkeypatch.delenv("SEVEN_USER", raising=False)
    monkeypatch.delenv("SEVEN_PASSWORD", raising=False)

    fake_browser = MagicMock()
    np_res = PrintJobResult(
        service="networkprint",
        service_name="ネットワークプリント",
        file_name="report.pdf",
        print_code="ABCDE12345",
        expires_at="2026-12-29 12時頃まで",
        page_count=None,
        color_mode="mono",
        estimated_cost="1ページあたり 約20円 (白黒)",
        details="案内NP",
    )
    seven_res = PrintJobResult(
        service="seven",
        service_name="ネットプリント",
        file_name="report.pdf",
        print_code="12345678",
        expires_at="2026/12/22 23:59",
        page_count=None,
        color_mode="mono",
        estimated_cost="1ページあたり 約20円 (白黒)",
        details="案内Seven",
    )

    with (
        patch("netprintconnect.mcp_server.shared_browser", _fake_shared_browser(fake_browser)),
        patch(
            "netprintconnect.mcp_server.upload_to_networkprint",
            new=AsyncMock(return_value=np_res),
        ) as np_mock,
        patch(
            "netprintconnect.mcp_server.upload_to_seven",
            new=AsyncMock(return_value=seven_res),
        ) as seven_mock,
    ):
        output = await upload_document_for_print(
            file_path=str(pdf),
            target="all",
            paper_size="A4",
            color_mode="白黒",
            pin="1234",
        )

    assert "PIN はセブン-イレブンにのみ適用されます" in output
    assert "・カラーモード: mono" in output
    assert "・ページ数: 未取得" in output
    assert "ABCDE12345" in output
    assert "12345678" in output
    assert np_mock.await_args.kwargs["browser"] is fake_browser
    assert seven_mock.await_args.kwargs["browser"] is fake_browser


async def test_mcp_tool_rejects_partial_env_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(tmp_path))
    monkeypatch.setenv("SEVEN_USER", "user@example.com")
    monkeypatch.delenv("SEVEN_PASSWORD", raising=False)

    output = await upload_document_for_print(file_path=str(pdf), target="seven")
    assert output.startswith("エラー:")
    assert "両方" in output
