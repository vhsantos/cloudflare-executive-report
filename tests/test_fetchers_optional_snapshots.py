from datetime import UTC, date, datetime, timedelta

from cloudflare_executive_report.fetchers.audit import fetch_audit_snapshot
from cloudflare_executive_report.fetchers.certificates import fetch_certificates_snapshot
from cloudflare_executive_report.fetchers.dns_records import fetch_dns_records_snapshot


def _expiry_in(days: int) -> str:
    """Expiry timestamp relative to now, since the fetcher compares against the real clock."""
    return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")


def test_fetch_dns_records_snapshot_parses_counts():
    class FakeClient:
        def get_zone(self, _zone_id: str):
            return {"name": "example.com"}

        def list_dns_records(self, _zone_id: str, *, per_page: int = 100):
            _ = per_page
            return [
                {"type": "A", "name": "example.com", "proxied": False},
                {"type": "A", "name": "www.example.com", "proxied": True},
                {"type": "TXT", "name": "example.com"},
            ]

    out = fetch_dns_records_snapshot(FakeClient(), "z", date(2026, 4, 1))
    assert out["total_records"] == 3
    assert out["proxied_records"] == 1
    assert out["dns_only_records"] == 1
    assert out["apex_unproxied_a_aaaa"] == 1


def test_fetch_audit_snapshot_parses_basic():
    class FakeClient:
        def get_zone(self, _zone_id: str):
            return {"account": {"id": "acc"}}

        def list_account_audit_logs(
            self, _account_id: str, *, since: str, before: str, limit: int = 100
        ):
            _ = (since, before, limit)
            return [
                {"action": {"type": "update"}, "actor": {"email": "a@example.com"}},
                {"action": {"type": "update"}, "actor": {"email": "a@example.com"}},
            ]

    out = fetch_audit_snapshot(
        FakeClient(),
        "z",
        "2026-04-01T00:00:00Z",
        "2026-04-02T00:00:00Z",
        date(2026, 4, 1),
    )
    assert out["total_events"] == 2
    assert out["top_actions"][0]["value"] == "update"


def test_fetch_certificates_snapshot_parses_expiry():
    class FakeClient:
        def list_zone_certificate_packs(self, _zone_id: str):
            return [
                {
                    "status": "active",
                    "certificates": [
                        {"expires_on": soon},
                        {"expires_on": _expiry_in(80)},
                    ],
                }
            ]

    soon = _expiry_in(19)
    out = fetch_certificates_snapshot(FakeClient(), "z", date(2026, 4, 1))
    assert out["total_certificate_packs"] == 1
    assert out["expiring_in_30_days"] == 1
    assert out["soonest_expiry"] == soon


def test_fetch_certificates_snapshot_ignores_backup_issued():
    class FakeClient:
        def list_zone_certificate_packs(self, _zone_id: str):
            return [
                {
                    "status": "active",
                    "certificates": [
                        {"expires_on": far},
                    ],
                },
                {
                    "status": "backup_issued",
                    "certificates": [
                        {"expires_on": _expiry_in(19)},
                    ],
                },
            ]

    far = _expiry_in(141)

    out = fetch_certificates_snapshot(FakeClient(), "z", date(2026, 4, 1))
    # Both packs are counted in total_certificate_packs
    assert out["total_certificate_packs"] == 2
    # The backup_issued pack expiring in 19 days is ignored, and the active one is far away
    assert out["expiring_in_30_days"] == 0
    # soonest_expiry should reflect the active pack since the backup_issued one is ignored
    assert out["soonest_expiry"] == far
    # Status breakdown should still record both
    status_values = {item["value"]: item["count"] for item in out["status_breakdown"]}
    assert status_values["active"] == 1
    assert status_values["backup_issued"] == 1
