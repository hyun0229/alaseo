"""설정 읽기.

개인 설정(폴더 이름, 경로, 모델)은 코드에 넣지 않고 YAML 하나에 둔다.
Pydantic 모델로 읽어서 오타나 빠진 값이 있으면 시작할 때 바로 알려 준다.

설정 파일 위치 우선순위: --config 옵션 > ALASEO_CONFIG 환경변수 > ~/.config/alaseo/config.yaml
"""

import os
import re
from importlib import resources
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from alaseo.core.errors import ConfigError

DEFAULT_CONFIG_PATH = Path("~/.config/alaseo/config.yaml")

# vault 안에서 alaseo가 따로 쓰는 폴더. 목적지 이름으로 쓸 수 없다.
RESERVED_DIR_NAMES = {"inbox", "files", "trash", ".alaseo", ".git"}


class DestinationConfig(BaseModel):
    """목적지(폴더) 하나. LLM은 description을 읽고 어디로 보낼지 고른다."""

    name: str
    description: str
    send_to: list[str] = Field(
        default_factory=lambda: ["vault"],
        description="이 목적지로 갈 때 실행할 목적지 플러그인들. 모두 차례로 실행한다",
    )

    @field_validator("name")
    @classmethod
    def _safe_name(cls, name: str) -> str:
        # 이름이 그대로 폴더 이름이 되므로 경로를 벗어나는 이름을 막는다.
        name = name.strip()
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise ValueError(f"목적지 이름 '{name}'은 폴더 이름으로 쓸 수 없습니다")
        if name in RESERVED_DIR_NAMES:
            raise ValueError(f"'{name}'은 alaseo가 쓰는 폴더 이름이라 목적지로 쓸 수 없습니다")
        return name


class PluginsConfig(BaseModel):
    """칸(slot)마다 어떤 플러그인을 쓸지. 목록이면 앞에서부터 설치된 것을 쓴다(예비 순서)."""

    local_dir: Path = Path("~/.config/alaseo/plugins")
    extractor: list[str] = Field(default_factory=lambda: ["text"])
    classifier: list[str] = Field(default_factory=lambda: ["noop"])

    @field_validator("extractor", "classifier", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        # "noop"처럼 하나만 써도 되고 [llm, noop]처럼 목록으로 써도 된다.
        return [value] if isinstance(value, str) else value


class LLMConfig(BaseModel):
    """판단에 쓸 모델. 1단계에서는 읽기만 하고 쓰지 않는다."""

    provider: str = "anthropic"
    model: str = "claude-haiku-5-5"
    key_name: str = Field(
        default="anthropic", description="~/.config/secrets/<key_name> 파일에서 키를 읽는다"
    )
    base_url: str | None = None


class RoutingConfig(BaseModel):
    min_confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="이보다 확신이 낮으면 보내지 않고 사용자에게 묻는다",
    )


class AppConfig(BaseModel):
    vault: Path = Path("~/alaseo-vault")
    db: Path | None = Field(default=None, description="비우면 <vault>/.alaseo/alaseo.db")
    destinations: list[DestinationConfig]
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)

    @model_validator(mode="after")
    def _unique_destinations(self) -> "AppConfig":
        names = [d.name for d in self.destinations]
        duplicates = {n for n in names if names.count(n) > 1}
        if duplicates:
            raise ValueError(f"목적지 이름이 겹칩니다: {', '.join(sorted(duplicates))}")
        return self

    # ---- 경로 계산 (~ 를 풀어서 돌려준다) ----
    @property
    def vault_path(self) -> Path:
        return self.vault.expanduser()

    @property
    def db_path(self) -> Path:
        if self.db is not None:
            return self.db.expanduser()
        return self.vault_path / ".alaseo" / "alaseo.db"

    @property
    def local_plugin_dir(self) -> Path:
        return self.plugins.local_dir.expanduser()

    def destination(self, name: str) -> DestinationConfig | None:
        return next((d for d in self.destinations if d.name == name), None)


def resolve_config_path(cli_path: Path | None = None) -> Path:
    if cli_path is not None:
        return cli_path.expanduser()
    env = os.environ.get("ALASEO_CONFIG")
    if env:
        return Path(env).expanduser()
    return DEFAULT_CONFIG_PATH.expanduser()


def load_config(path: Path) -> AppConfig:
    if not path.exists():
        raise ConfigError(f"설정 파일이 없습니다: {path}\n먼저 `alaseo init`을 실행하세요.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"설정 파일 YAML 형식이 잘못됐습니다: {path}\n{exc}") from exc
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"설정 파일 내용이 잘못됐습니다: {path}\n{exc}") from exc


def example_config_text() -> str:
    """패키지에 같이 들어 있는 config.example.yaml 내용."""
    return resources.files("alaseo.data").joinpath("config.example.yaml").read_text("utf-8")


def write_initial_config(path: Path, vault: Path | None = None) -> None:
    """예시 설정을 복사해 새 설정 파일을 만든다. 주석을 살리려고 YAML을 다시 쓰지 않고 글자로 바꾼다."""
    text = example_config_text()
    if vault is not None:
        text = re.sub(r"(?m)^vault: .*$", f"vault: {vault}", text, count=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
