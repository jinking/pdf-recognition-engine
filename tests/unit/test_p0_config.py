from __future__ import annotations

import pytest

from pdf_recognition_engine.config import ConfigurationError, Settings


def test_missing_paddle_key_is_explicit_without_disclosing_values() -> None:
    config = Settings.from_env({"PADDLEOCR_ACCESS_TOKEN": "do-not-print-this"})
    with pytest.raises(ConfigurationError, match="PADDLEOCR_ACCESS_TOKEN"):
        Settings.from_env({}).require_paddle()
    assert "do-not-print-this" not in str(config)


def test_mineru_uses_documented_default_endpoint_and_requires_key() -> None:
    config = Settings.from_env({})
    assert config.mineru_endpoint == "https://mineru.net/api/v4"
    with pytest.raises(ConfigurationError) as caught:
        config.require_mineru()
    assert "MINERU_API_KEY" in str(caught.value)


def test_dpi_must_be_positive() -> None:
    with pytest.raises(ConfigurationError, match="positive integer"):
        Settings.from_env({"PDF_ENGINE_RENDER_DPI": "0"})


def test_default_settings_loads_dotenv_without_disclosing_secret(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MINERU_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "export MINERU_API_KEY='dotenv-test-secret'\nMINERU_MODE=vlm\n",
        encoding="utf-8",
    )

    config = Settings.from_env()

    assert config.mineru_api_key == "dotenv-test-secret"
    assert config.mineru_mode == "vlm"
    assert "dotenv-test-secret" not in repr(config)


def test_allowed_provider_ip_networks_are_read_from_the_environment() -> None:
    config = Settings.from_env(
        {"PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS": "198.18.0.0/15, 10.0.0.0/8"}
    )
    assert [str(network) for network in config.allowed_provider_ip_networks] == [
        "198.18.0.0/15",
        "10.0.0.0/8",
    ]
    assert Settings.from_env({}).allowed_provider_ip_networks == ()


def test_invalid_provider_ip_network_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="invalid CIDR"):
        Settings.from_env({"PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS": "not-a-cidr"})


def test_dotenv_provider_ip_networks_reach_the_settings(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "PDF_ENGINE_ALLOWED_PROVIDER_IP_NETWORKS=198.18.0.0/15\n", encoding="utf-8"
    )

    config = Settings.from_env()

    assert [str(network) for network in config.allowed_provider_ip_networks] == [
        "198.18.0.0/15"
    ]


def test_process_environment_overrides_dotenv(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MINERU_MODE=pipeline\n", encoding="utf-8")
    monkeypatch.setenv("MINERU_MODE", "vlm")

    assert Settings.from_env().mineru_mode == "vlm"
