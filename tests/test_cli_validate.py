"""CLI exit codes and summary for ``cf-report validate``."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from cloudflare_executive_report import exits
from cloudflare_executive_report.cli import app
from cloudflare_executive_report.config import AppConfig, ZoneEntry
from cloudflare_executive_report.validate.runner import (
    STATUS_ERROR,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_SKIPPED,
    PermissionResult,
    ValidationReport,
)


class _FakeClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _run(monkeypatch: pytest.MonkeyPatch, results: list[PermissionResult]) -> Any:
    cfg = AppConfig(api_token="token", zones=[ZoneEntry(id="z1", name="example.com")])
    monkeypatch.setattr("cloudflare_executive_report.cli.load_app_config", lambda _p: cfg)
    monkeypatch.setattr("cloudflare_executive_report.cli.validate_api_token", lambda _c: None)
    monkeypatch.setattr("cloudflare_executive_report.cli.setup_logging", lambda **_k: None)
    monkeypatch.setattr("cloudflare_executive_report.cli.CloudflareClient", _FakeClient)
    monkeypatch.setattr(
        "cloudflare_executive_report.cli.validate_token_permissions",
        lambda *_a, **_k: ValidationReport(permissions=results),
    )
    return CliRunner().invoke(app, ["validate"])


def _res(perm: str, status: str, used_by: tuple[str, ...] = ("dns",)) -> PermissionResult:
    return PermissionResult(permission=perm, status=status, used_by=used_by)


def test_validate_all_ok_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run(monkeypatch, [_res("A", STATUS_OK), _res("B", STATUS_OK)])
    assert result.exit_code == exits.SUCCESS
    assert "All required permissions are available." in result.output


def test_validate_fails_when_nothing_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run(monkeypatch, [_res("A", STATUS_SKIPPED), _res("B", STATUS_SKIPPED)])
    assert result.exit_code == exits.GENERAL_ERROR
    assert "All required permissions are available." not in result.output
    assert "no permission could be verified" in result.output
    assert "Could not verify these permissions:" in result.output
    assert "  - A" in result.output
    assert "  - B" in result.output


def test_validate_lists_unverified_without_claiming_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _run(
        monkeypatch,
        [
            _res("A", STATUS_OK),
            _res("B", STATUS_ERROR),
            _res("C", STATUS_SKIPPED, used_by=()),
        ],
    )
    assert result.exit_code == exits.SUCCESS
    assert "All required permissions are available." not in result.output
    assert "Could not verify these permissions:" in result.output
    assert "  - B" in result.output
    assert "  - C" not in result.output


def test_validate_missing_still_auth_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run(monkeypatch, [_res("A", STATUS_OK), _res("B", STATUS_MISSING)])
    assert result.exit_code == exits.AUTH_FAILED
