from pathlib import Path

import pytest
import yaml

from alaseo.core.config import AppConfig, load_config, resolve_config_path
from alaseo.core.errors import ConfigError


def test_example_config_loads(config_path: Path, tmp_path: Path):
    config = load_config(config_path)
    names = [d.name for d in config.destinations]
    assert names == ["학원", "회사", "취업", "기술", "일정·할 일", "아이디어", "일상", "정보"]
    assert config.vault_path == tmp_path / "vault"
    assert config.db_path == tmp_path / "vault" / ".alaseo" / "alaseo.db"
    assert config.plugins.classifier == ["llm", "noop"]
    assert config.llm.model == "claude-haiku-5-5"
    assert config.llm.key_name == "anthropic"
    assert config.llm.price_per_mtok is not None
    assert config.destination("학원").send_to == ["vault"]


def test_missing_config_tells_to_run_init(tmp_path: Path):
    with pytest.raises(ConfigError, match="alaseo init"):
        load_config(tmp_path / "없음.yaml")


@pytest.mark.parametrize("bad", ["../밖", "inbox", ".git", "a/b", ""])
def test_unsafe_destination_names_rejected(bad: str):
    with pytest.raises(ValueError):
        AppConfig.model_validate({"destinations": [{"name": bad, "description": "x"}]})


def test_duplicate_destinations_rejected(tmp_path: Path):
    path = tmp_path / "c.yaml"
    dests = [{"name": "학원", "description": "a"}, {"name": "학원", "description": "b"}]
    path.write_text(yaml.safe_dump({"destinations": dests}, allow_unicode=True))
    with pytest.raises(ConfigError, match="겹칩니다"):
        load_config(path)


def test_single_plugin_name_becomes_list():
    config = AppConfig.model_validate({"destinations": [], "plugins": {"classifier": "noop"}})
    assert config.plugins.classifier == ["noop"]


def test_config_path_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ALASEO_CONFIG", str(tmp_path / "env.yaml"))
    assert resolve_config_path(None) == tmp_path / "env.yaml"
    assert resolve_config_path(tmp_path / "cli.yaml") == tmp_path / "cli.yaml"
    monkeypatch.delenv("ALASEO_CONFIG")
    assert resolve_config_path(None) == Path.home() / ".config/alaseo/config.yaml"


def test_llm_settings_empty_values_and_cost():
    config = AppConfig.model_validate(
        {
            "destinations": [{"name": "a", "description": "a"}],
            "llm": {"key_name": "", "base_url": " ", "price_per_mtok": {"input": 1, "output": 5}},
        }
    )
    assert config.llm.key_name is None and config.llm.base_url is None  # 비우면 None
    assert config.llm.estimate_cost(1_000_000, 200_000) == pytest.approx(2.0)
    no_price = AppConfig.model_validate({"destinations": [{"name": "a", "description": "a"}]})
    assert no_price.llm.estimate_cost(10, 10) is None
