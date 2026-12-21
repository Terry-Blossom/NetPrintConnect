from __future__ import annotations

import os
from pathlib import Path

import pytest

from netprintconnect.security import (
    build_safe_qr_path,
    get_chromium_launch_args,
    sanitize_error_message,
    validate_color_mode,
    validate_credentials_scope,
    validate_paper_size,
    validate_pin,
    validate_target,
    validate_upload_file,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("all", "all"), (" SEVEN ", "seven"), ("NetworkPrint", "networkprint")],
)
def test_validate_target_valid(raw: str, expected: str) -> None:
    assert validate_target(raw) == expected


@pytest.mark.parametrize("raw", ["", "lawson", "seven;rm -rf /"])
def test_validate_target_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        validate_target(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("a4", "A4"),
        ("B5", "B5"),
        ("b4", "B4"),
        ("A3", "A3"),
        ("l", "L"),
        ("2l", "2L"),
        ("フォト用紙 l", "フォト用紙 L"),
        ("フォト用紙 2L", "フォト用紙 2L"),
        ("はがき", "はがき"),
    ],
)
def test_validate_paper_size_valid(raw: str | None, expected: str | None) -> None:
    assert validate_paper_size(raw) == expected


def test_validate_paper_size_invalid() -> None:
    with pytest.raises(ValueError):
        validate_paper_size("A4'][onclick='x")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("color", "color"),
        ("COLOR", "color"),
        ("カラー", "color"),
        ("mono", "mono"),
        ("monochrome", "mono"),
        ("black", "mono"),
        ("bw", "mono"),
        ("白黒", "mono"),
    ],
)
def test_validate_color_mode_normalizes(raw: str | None, expected: str | None) -> None:
    assert validate_color_mode(raw) == expected


def test_validate_color_mode_invalid() -> None:
    with pytest.raises(ValueError):
        validate_color_mode("sepia")


def test_validate_pin() -> None:
    assert validate_pin(None) is None
    assert validate_pin("0123") == "0123"
    assert validate_pin(" 9876 ") == "9876"
    for bad in ("123", "12345", "abcd", "12a4", ""):
        with pytest.raises(ValueError):
            validate_pin(bad)


def test_validate_credentials_scope() -> None:
    validate_credentials_scope("all", None, None)
    validate_credentials_scope("seven", "u", "p")
    validate_credentials_scope("networkprint", "u", "p")

    with pytest.raises(ValueError):
        validate_credentials_scope("seven", "u", None)
    with pytest.raises(ValueError):
        validate_credentials_scope("seven", None, "p")
    with pytest.raises(ValueError):
        validate_credentials_scope("all", "u", "p")


def test_validate_upload_file_allowed_dir_checked_before_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside_missing = tmp_path / "outside" / "nonexistent.pdf"
    monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(allowed))

    # Must raise PermissionError BEFORE FileNotFoundError (no existence oracle)
    with pytest.raises(PermissionError):
        validate_upload_file(outside_missing)


def test_validate_upload_file_case_insensitive_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path / "AllowedDir"
    allowed.mkdir()
    pdf = allowed / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    if os.name == "nt":
        monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(allowed).lower())
        assert validate_upload_file(str(pdf).upper()) == pdf.resolve()
    else:
        monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(allowed))
        assert validate_upload_file(pdf) == pdf.resolve()


def test_validate_upload_file_symlink_escape_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.pdf"
    secret.write_bytes(b"%PDF-1.4\n%%EOF\n")
    link = allowed / "escape.pdf"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privileges")

    monkeypatch.setenv("NETPRINT_ALLOWED_DIRS", str(allowed))
    with pytest.raises(PermissionError):
        validate_upload_file(link)


def test_validate_upload_file_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NETPRINT_ALLOWED_DIRS", raising=False)

    with pytest.raises(FileNotFoundError):
        validate_upload_file(tmp_path / "missing.pdf")

    with pytest.raises(ValueError):
        validate_upload_file(tmp_path)

    bad_ext = tmp_path / "script.exe"
    bad_ext.write_bytes(b"mz")
    with pytest.raises(ValueError):
        validate_upload_file(bad_ext)

    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(ValueError):
        validate_upload_file(empty)

    big = tmp_path / "big.pdf"
    big.write_bytes(b"x" * (1024 * 1024 + 10))
    with pytest.raises(ValueError):
        validate_upload_file(big, max_size_mb=1.0)


def test_get_chromium_launch_args(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NETPRINT_CHROMIUM_NO_SANDBOX", raising=False)
    assert "--no-sandbox" not in get_chromium_launch_args()

    monkeypatch.setenv("NETPRINT_CHROMIUM_NO_SANDBOX", "1")
    assert "--no-sandbox" in get_chromium_launch_args()


def test_build_safe_qr_path(tmp_path: Path) -> None:
    src = tmp_path / "doc.pdf"
    src.write_bytes(b"%PDF-1.4\n")
    dest = build_safe_qr_path(src, "ABCDE12345")
    assert dest == tmp_path.resolve() / "doc_ABCDE12345_qr.png"

    for bad in ("../evil", "a/b", "", "a" * 40):
        with pytest.raises(ValueError):
            build_safe_qr_path(src, bad)


def test_sanitize_error_message() -> None:
    msg = "Login failed for pass=SuperSecret123 pin=4321 ok=ab"
    result = sanitize_error_message(msg, ("SuperSecret123", "4321", "ab", None))
    assert "SuperSecret123" not in result
    assert "4321" not in result
    assert "****" in result
    assert "ok=ab" in result
