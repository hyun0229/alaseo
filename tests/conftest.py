"""테스트 공통 준비. 진짜 ~/.config 나 ~/alaseo-vault 를 절대 건드리지 않도록 HOME을 임시 폴더로 바꾼다."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from alaseo.cli import app
from alaseo.core.config import load_config, write_initial_config
from alaseo.core.pipeline import Alaseo
from alaseo.core.vault import init_vault


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ALASEO_CONFIG", raising=False)
    return home


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    """임시 vault를 가리키는 설정 파일. 로컬 플러그인 폴더도 임시 폴더로 둔다."""
    path = tmp_path / "config" / "config.yaml"
    write_initial_config(path, vault=tmp_path / "vault")
    text = path.read_text(encoding="utf-8").replace(
        "local_dir: ~/.config/alaseo/plugins", f"local_dir: {tmp_path / 'plugins'}"
    )
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def alaseo(config_path: Path):
    config = load_config(config_path)
    init_vault(config)
    app_ = Alaseo(config)
    yield app_
    app_.close()


@pytest.fixture
def cli(config_path: Path):
    """설정 경로를 붙여 CLI를 부르는 함수."""
    runner = CliRunner()

    def run(*args: str, input: str | None = None):
        return runner.invoke(app, ["--config", str(config_path), *args], input=input)

    return run
