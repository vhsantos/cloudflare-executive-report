from pathlib import Path

from cloudflare_executive_report import exits
from cloudflare_executive_report.config import AppConfig
from cloudflare_executive_report.sync.orchestrator import run_clean


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig(
        api_token="x",
        cache_dir=str(tmp_path / "cache"),
        history_dir=str(tmp_path / "history"),
    )


def test_run_clean_scope_history_all(tmp_path: Path):
    cfg = _cfg(tmp_path)
    history_dir = cfg.history_path()
    history_dir.mkdir(parents=True, exist_ok=True)
    (history_dir / "cf_report_2026-01-01.json").write_text("{}", encoding="utf-8")
    code = run_clean(
        cfg,
        older_than=None,
        scope_cache=False,
        scope_history=True,
        quiet=True,
    )
    assert code == exits.SUCCESS
    assert not history_dir.exists()


def test_run_clean_scope_history_older_than(tmp_path: Path):
    cfg = _cfg(tmp_path)
    history_dir = cfg.history_path()
    history_dir.mkdir(parents=True, exist_ok=True)
    old_file = history_dir / "cf_report_2020-01-01.json"
    new_file = history_dir / "cf_report_2099-01-01.json"
    old_file.write_text("{}", encoding="utf-8")
    new_file.write_text("{}", encoding="utf-8")
    code = run_clean(
        cfg,
        older_than=30,
        scope_cache=False,
        scope_history=True,
        quiet=True,
    )
    assert code == exits.SUCCESS
    assert not old_file.exists()
    assert new_file.exists()


def test_run_clean_scope_history_older_than_with_timestamp_filenames(tmp_path: Path):
    cfg = _cfg(tmp_path)
    history_dir = cfg.history_path()
    history_dir.mkdir(parents=True, exist_ok=True)
    old_file = history_dir / "cf_report_2020-01-01_010203.json"
    new_file = history_dir / "cf_report_2099-01-01_010203.json"
    old_file.write_text("{}", encoding="utf-8")
    new_file.write_text("{}", encoding="utf-8")
    code = run_clean(
        cfg,
        older_than=30,
        scope_cache=False,
        scope_history=True,
        quiet=True,
    )
    assert code == exits.SUCCESS
    assert not old_file.exists()
    assert new_file.exists()


def test_run_clean_older_than_moves_index_earliest(tmp_path: Path):
    from datetime import timedelta

    from cloudflare_executive_report.cache import (
        IndexStream,
        ZoneIndex,
        load_zone_index,
        save_zone_index,
    )
    from cloudflare_executive_report.common.dates import format_ymd, utc_today
    from cloudflare_executive_report.fetchers.registry import day_cache_path

    cfg = AppConfig(cache_dir=str(tmp_path / "cache"), history_dir=str(tmp_path / "out"))
    root = cfg.cache_path()
    zid = "abc123"
    today = utc_today()
    old, mid, new = (format_ymd(today - timedelta(days=n)) for n in (20, 5, 2))
    for ds, sid in [(old, "dns"), (old, "http"), (mid, "dns"), (new, "dns"), (old, "cache")]:
        p = day_cache_path(root, zid, ds, sid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
    save_zone_index(
        root,
        ZoneIndex(
            zone_id=zid,
            zone_name="example.com",
            streams={
                "dns": IndexStream(earliest=old, latest=new),
                "http": IndexStream(earliest=old, latest=old),
                "cache": IndexStream(earliest=old, latest=new),
                "security": IndexStream(earliest=new, latest=new),
            },
        ),
    )

    code = run_clean(cfg, older_than=10, scope_cache=True, scope_history=False, quiet=True)

    assert code == exits.SUCCESS
    idx = load_zone_index(root, zid, "")
    assert idx.zone_name == "example.com"
    # dns keeps its latest and starts at the first remaining day
    assert idx.streams["dns"] == IndexStream(earliest=mid, latest=new)
    # nothing left for http/cache, so they are dropped and incremental starts fresh
    assert "http" not in idx.streams
    assert "cache" not in idx.streams
    # untouched when nothing was pruned
    assert idx.streams["security"] == IndexStream(earliest=new, latest=new)


def test_run_clean_cache_all_keeps_lock_gate(tmp_path: Path):
    cfg = _cfg(tmp_path)
    root = cfg.cache_path()
    (root / "abc123" / "2026-01-01").mkdir(parents=True)

    code = run_clean(cfg, older_than=None, scope_cache=True, scope_history=False, quiet=True)

    assert code == exits.SUCCESS
    assert not (root / "abc123").exists()
    # The gate is held during the wipe, so deleting it would let another run in
    assert (root / ".lock.flock").exists()


def test_run_clean_reindex_saves_under_directory_id(tmp_path: Path):
    import json
    from datetime import timedelta

    from cloudflare_executive_report.common.dates import format_ymd, utc_today
    from cloudflare_executive_report.fetchers.registry import day_cache_path

    cfg = _cfg(tmp_path)
    root = cfg.cache_path()
    zid = "abc123"
    old = format_ymd(utc_today() - timedelta(days=20))
    new = format_ymd(utc_today() - timedelta(days=2))
    for ds in (old, new):
        p = day_cache_path(root, zid, ds, "dns")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
    (root / zid / "_index.json").write_text(
        json.dumps(
            {"zone_id": "other999", "zone_name": "x", "dns": {"earliest": old, "latest": new}}
        )
    )

    run_clean(cfg, older_than=10, scope_cache=True, scope_history=False, quiet=True)

    assert json.loads((root / zid / "_index.json").read_text())["dns"]["earliest"] == new
    assert not (root / "other999").exists()


def test_run_clean_history_wipe_refused_when_cache_inside(tmp_path: Path):
    cfg = AppConfig(
        api_token="x", cache_dir=str(tmp_path / "out" / "cache"), history_dir=str(tmp_path / "out")
    )
    (tmp_path / "out" / "cache" / "abc123").mkdir(parents=True)

    code = run_clean(cfg, older_than=None, scope_cache=False, scope_history=True, quiet=True)

    assert code == exits.INVALID_PARAMS
    assert (tmp_path / "out" / "cache" / "abc123").exists()
