import pytest

from cloudflare_executive_report.config import (
    AppConfig,
    EmailConfig,
    ExecutiveConfig,
    PdfConfig,
    PortfolioConfig,
    ZoneEntry,
    save_config_template,
    save_zones,
)


def test_default_history_dir_separate_from_cache():
    cfg = AppConfig()
    assert cfg.history_dir == "~/.cf-report/history"
    assert cfg.cache_dir == "~/.cf-report/cache"
    assert str(cfg.history_path()).endswith("/history")


def test_from_yaml_dict_disabled_rules() -> None:
    cfg = AppConfig.from_yaml_dict(
        {
            "zones": [],
            "executive": {"disabled_rules": ["dnssec", r"^ssl_"]},
        }
    )
    assert cfg.executive.disabled_rules == ["dnssec", r"^ssl_"]


def test_api_token_from_env_when_missing(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_API_TOKEN", "cfat_env_token")
    cfg = AppConfig.from_yaml_dict({"zones": []})
    assert cfg.api_token == "cfat_env_token"


def test_api_token_empty_string_uses_env(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_API_TOKEN", "cfat_env_token")
    cfg = AppConfig.from_yaml_dict({"api_token": "", "zones": []})
    assert cfg.api_token == "cfat_env_token"


def test_api_token_env_precedence_cf_report_over_cloudflare(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_API_TOKEN", "cfat_primary")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cfat_fallback")
    cfg = AppConfig.from_yaml_dict({"zones": []})
    assert cfg.api_token == "cfat_primary"


def test_cf_report_env_token_overrides_config(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_API_TOKEN", "cfat_env_token")
    cfg = AppConfig.from_yaml_dict({"api_token": "cfat_config_token", "zones": []})
    assert cfg.api_token == "cfat_env_token"


def test_shared_cloudflare_env_token_does_not_override_config(monkeypatch) -> None:
    monkeypatch.delenv("CF_REPORT_API_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cfat_wrangler_token")
    cfg = AppConfig.from_yaml_dict({"api_token": "cfat_config_token", "zones": []})
    assert cfg.api_token == "cfat_config_token"


def test_template_placeholder_token_counts_as_empty(monkeypatch) -> None:
    from cloudflare_executive_report.config import TEMPLATE_API_TOKEN

    monkeypatch.delenv("CF_REPORT_API_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cfat_env_token")
    cfg = AppConfig.from_yaml_dict({"api_token": TEMPLATE_API_TOKEN, "zones": []})
    assert cfg.api_token == "cfat_env_token"


def test_config_api_token_used_without_env(monkeypatch) -> None:
    monkeypatch.delenv("CF_REPORT_API_TOKEN", raising=False)
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    cfg = AppConfig.from_yaml_dict({"api_token": "cfat_config_token", "zones": []})
    assert cfg.api_token == "cfat_config_token"


def test_config_ai_key_beats_shared_env_key(monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-env")
    cfg = AppConfig.from_yaml_dict({"zones": [], "ai_summary": {"api_key": "sk-config"}})
    assert cfg.ai_summary.api_key == "sk-config"


def test_smtp_password_from_env_when_missing(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_SMTP_PASSWORD", "smtp_env_password")
    cfg = AppConfig.from_yaml_dict({"zones": [], "email": {"enabled": True, "smtp_host": "x"}})
    assert cfg.email.smtp_password == "smtp_env_password"


def test_env_smtp_password_overrides_config(monkeypatch) -> None:
    monkeypatch.setenv("CF_REPORT_SMTP_PASSWORD", "smtp_env_password")
    cfg = AppConfig.from_yaml_dict(
        {
            "zones": [],
            "email": {"enabled": True, "smtp_host": "x", "smtp_password": "smtp_cfg_password"},
        }
    )
    assert cfg.email.smtp_password == "smtp_env_password"


def test_to_yaml_dict_round_trip_disabled_rules() -> None:
    cfg = AppConfig(executive=ExecutiveConfig(disabled_rules=["cert_expire_30"]))
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.executive.disabled_rules == ["cert_expire_30"]


def test_pdf_include_appendix_yaml_round_trip() -> None:
    cfg = AppConfig(executive=ExecutiveConfig(include_appendix=False))
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.executive.include_appendix is False
    default_back = AppConfig.from_yaml_dict({"zones": []})
    assert default_back.executive.include_appendix is True


def test_save_config_template_includes_comments_and_sections(tmp_path) -> None:
    out = tmp_path / "config.yaml"
    save_config_template(AppConfig(), out)
    text = out.read_text(encoding="utf-8")
    assert "# Core settings" in text
    assert "pdf:" in text
    assert "executive:" in text
    assert "email:" in text
    assert "portfolio:" in text
    assert "exclude_types:" in text


def test_portfolio_sort_by_yaml_round_trip() -> None:
    cfg = AppConfig(portfolio=PortfolioConfig(sort_by="zone_name"))
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.portfolio.sort_by == "zone_name"


def test_portfolio_sort_by_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match=r"portfolio\.sort_by"):
        AppConfig.from_yaml_dict({"zones": [], "portfolio": {"sort_by": "critical_risks"}})


def test_pdf_profile_yaml_round_trip() -> None:
    cfg = AppConfig(pdf=PdfConfig(profile="minimal"))
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.pdf.profile == "minimal"


def test_pdf_profile_defaults_to_detailed() -> None:
    cfg = AppConfig.from_yaml_dict({"zones": []})
    assert cfg.pdf.profile == "detailed"


def test_pdf_profile_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match=r"pdf\.profile"):
        AppConfig.from_yaml_dict({"zones": [], "pdf": {"profile": "full"}})


def test_pdf_colors_yaml_round_trip() -> None:
    cfg = AppConfig(
        pdf=PdfConfig(
            profile="executive",
            primary_color="#0f4c81",
            accent_color="#f38020",
        )
    )
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.pdf.primary_color == "#0f4c81"
    assert back.pdf.accent_color == "#f38020"


def test_pdf_colors_reject_invalid_hex() -> None:
    with pytest.raises(ValueError, match=r"pdf\.colors\.primary"):
        AppConfig.from_yaml_dict({"zones": [], "pdf": {"colors": {"primary": "orange"}}})


def test_email_ssl_and_starttls_both_true_rejected() -> None:
    with pytest.raises(ValueError, match=r"email\.smtp_ssl"):
        AppConfig.from_yaml_dict(
            {
                "zones": [],
                "email": {"smtp_ssl": True, "smtp_starttls": True, "smtp_host": "x"},
            }
        )


def test_email_yaml_round_trip() -> None:
    cfg = AppConfig(
        email=EmailConfig(
            enabled=True,
            smtp_host="smtp.example.com",
            smtp_port=465,
            smtp_ssl=True,
            smtp_starttls=False,
            smtp_user="u@example.com",
            smtp_password="secret",
            smtp_from="Reports <reports@example.com>",
            recipients=["a@b.com"],
            subject="S {{date}}",
            body="B {{period}}",
        )
    )
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.email.enabled is True
    assert back.email.smtp_ssl is True
    assert back.email.smtp_starttls is False
    assert back.email.smtp_from.startswith("Reports")
    assert back.email.subject == "S {{date}}"
    assert back.email.body == "B {{period}}"


def test_exclude_types_yaml_round_trip() -> None:
    cfg = AppConfig(exclude_types=["email", "cache"])
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.exclude_types == ["email", "cache"]


def test_exclude_types_rejects_non_list() -> None:
    with pytest.raises(TypeError, match="exclude_types"):
        AppConfig.from_yaml_dict({"zones": [], "exclude_types": "email"})


def test_save_zones_keeps_other_keys_and_skips_env_secrets(tmp_path, monkeypatch) -> None:
    import yaml

    monkeypatch.setenv("CF_REPORT_SMTP_PASSWORD", "smtp_env_password")
    p = tmp_path / "config.yaml"
    p.write_text(
        "api_token: ''\nemail:\n  smtp_host: x\nai_summary:\n  api_key: sk-file\nzones: []\n",
        encoding="utf-8",
    )
    save_zones([ZoneEntry(id="abc123", name="example.com")], p)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    assert raw["zones"] == [{"id": "abc123", "name": "example.com"}]
    assert raw["ai_summary"]["api_key"] == "sk-file"
    assert raw["api_token"] == ""
    assert "smtp_password" not in raw["email"]


def test_save_zones_new_file_is_owner_only(tmp_path) -> None:
    p = tmp_path / "new" / "config.yaml"
    save_zones([], p)
    assert p.stat().st_mode & 0o777 == 0o600


def test_save_config_template_is_owner_only(tmp_path) -> None:
    p = tmp_path / "config.yaml"
    save_config_template(AppConfig(api_token="cfat_secret"), p)
    assert p.stat().st_mode & 0o777 == 0o600


def test_save_zones_writes_through_symlink(tmp_path) -> None:
    import yaml

    target = tmp_path / "dotfiles" / "config.yaml"
    target.parent.mkdir()
    target.write_text("log_level: info\nzones: []\n", encoding="utf-8")
    link = tmp_path / "config.yaml"
    link.symlink_to(target)

    save_zones([ZoneEntry(id="abc123", name="example.com")], link)

    assert link.is_symlink()
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert raw["zones"] == [{"id": "abc123", "name": "example.com"}]
    assert raw["log_level"] == "info"


def test_save_zones_keeps_existing_file_mode(tmp_path) -> None:
    p = tmp_path / "config.yaml"
    p.write_text("zones: []\n", encoding="utf-8")
    p.chmod(0o640)
    save_zones([], p)
    assert p.stat().st_mode & 0o777 == 0o640


def test_ai_template_keeps_models_and_limits_out_of_config() -> None:
    ai = AppConfig().to_yaml_dict()["ai_summary"]
    assert ai == {"enabled": False}


def test_ai_custom_model_round_trips_without_fallbacks() -> None:
    cfg = AppConfig.from_yaml_dict({"zones": [], "ai_summary": {"model": "openai/gpt-x"}})
    assert cfg.ai_summary.model == "openai/gpt-x"
    assert cfg.ai_summary.fallback_models == []
    back = AppConfig.from_yaml_dict(cfg.to_yaml_dict())
    assert back.ai_summary.model == "openai/gpt-x"


def test_ai_legacy_init_config_keeps_builtin_fallbacks() -> None:
    legacy = {
        "enabled": True,
        "model": "openrouter/meta-llama/llama-3.2-3b-instruct:free",
        "max_tokens": 1500,
        "fallback_models": ["openrouter/google/gemma-2-9b-it:free"],
    }
    cfg = AppConfig.from_yaml_dict({"zones": [], "ai_summary": legacy})
    assert cfg.ai_summary.model == legacy["model"]
    assert cfg.ai_summary.fallback_models == AppConfig().ai_summary.fallback_models
    assert cfg.ai_summary.fallback_models[-1] == "openrouter/openrouter/free"
