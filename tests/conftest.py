"""테스트 공통 준비. 진짜 ~/.config 나 ~/alaseo-vault 를 절대 건드리지 않도록 HOME을 임시 폴더로 바꾼다."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from alaseo.cli import app
from alaseo.core import secrets
from alaseo.core.config import load_config, write_initial_config
from alaseo.core.models import Completion, Usage
from alaseo.core.pipeline import Alaseo
from alaseo.core.registry import PluginInfo, Registry
from alaseo.core.vault import init_vault


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ALASEO_CONFIG", raising=False)
    # 진짜 API 키를 절대 읽지 않도록 키 폴더도 임시 폴더로 (HOME을 바꿨지만 한 번 더)
    monkeypatch.setattr(secrets, "SECRETS_DIR", home / "secrets")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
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


class FakeProvider:
    """테스트용 모델 공급자. 네트워크 없이 정해 둔 답을 돌려주고, 받은 프롬프트를 기록한다."""

    name = "fake"

    def __init__(self):
        self.answer: dict = {
            "reason": "약속 시간이 있음",
            "destination": "일정·할 일",
            "runner_up": "일상",
            "confidence": 0.93,
            "summary": "오늘 밤 롤드컵 시청 약속",
            "tags": ["롤드컵", "리그 오브 레전드 월드 챔피언십"],
        }
        self.error: Exception | None = None
        self.calls: list[dict] = []
        # 자료마다 다른 답을 주고 싶으면: answer_for(user 프롬프트) -> 답 dict (None이면 answer)
        self.answer_for = None

    def unavailable_reason(self, ctx):
        return None

    def complete_json(self, *, system, user, schema, ctx):
        self.calls.append({"system": system, "user": user, "schema": schema})
        if self.error:
            raise self.error
        answer = (self.answer_for(user) if self.answer_for else None) or self.answer
        return Completion(
            data=dict(answer),
            usage=Usage(input_tokens=1000, output_tokens=200),
            model="fake-1",
        )


def use_fake_provider(registry: Registry, config) -> FakeProvider:
    fake = FakeProvider()
    registry.plugins["providers"]["fake"] = PluginInfo(
        slot="providers", name="fake", origin="test", load=lambda: lambda: fake
    )
    config.llm.provider = "fake"
    config.llm.key_name = None
    return fake


@pytest.fixture
def fake_llm(alaseo: Alaseo) -> FakeProvider:
    """alaseo 본체가 llm 분류기 + 가짜 공급자를 쓰게 한다."""
    return use_fake_provider(alaseo.registry, alaseo.config)
