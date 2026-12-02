"""설정 읽기.

개인 설정(폴더 이름, 경로, 모델)은 코드에 넣지 않고 YAML 하나에 둔다.
Pydantic 모델로 읽어서 오타나 빠진 값이 있으면 시작할 때 바로 알려 준다.

설정 파일 위치 우선순위: --config 옵션 > ALASEO_CONFIG 환경변수 > ~/.config/alaseo/config.yaml
"""

import os
import re
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from alaseo.core.errors import ConfigError

DEFAULT_CONFIG_PATH = Path("~/.config/alaseo/config.yaml")

# 가져오기에서 확신이 낮은 지난 자료를 모아 두는 내장 폴더 (설정 import.low_confidence: archive)
ARCHIVE = "미분류"

# vault 안에서 alaseo가 따로 쓰는 폴더. 목적지 이름으로 쓸 수 없다.
RESERVED_DIR_NAMES = {"inbox", "files", "trash", ".alaseo", ".git", ARCHIVE}

# 가져오기(import) 때 분류기가 고를 수 있는 "버리기" 선택지. 목적지 이름으로 쓸 수 없다.
EXCLUDE = "제외"

# 분류기가 매기는 "나중에 다시 찾고 싶을까?" 값
VALUES = ["높음", "보통", "낮음"]


class DestinationConfig(BaseModel):
    """목적지(폴더) 하나. LLM은 description을 읽고 어디로 보낼지 고른다."""

    name: str
    description: str
    send_to: list[str] = Field(
        default_factory=lambda: ["vault"],
        description="이 목적지로 갈 때 실행할 목적지 플러그인들. 모두 차례로 실행한다",
    )
    kinds: list[str] | None = Field(
        default=None,
        description="이 목적지 안의 세부 종류(kind) 목록. 있으면 분류기는 이 중에서만 고른다. "
        "없으면 자유 태그",
    )

    @field_validator("kinds")
    @classmethod
    def _clean_kinds(cls, kinds: list[str] | None) -> list[str] | None:
        if kinds is None:
            return None
        cleaned = list(dict.fromkeys(k.strip() for k in kinds if k and k.strip()))
        return cleaned or None

    @field_validator("name")
    @classmethod
    def _safe_name(cls, name: str) -> str:
        # 이름이 그대로 폴더 이름이 되므로 경로를 벗어나는 이름을 막는다.
        name = name.strip()
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise ValueError(f"목적지 이름 '{name}'은 폴더 이름으로 쓸 수 없습니다")
        if name in RESERVED_DIR_NAMES:
            raise ValueError(f"'{name}'은 alaseo가 쓰는 폴더 이름이라 목적지로 쓸 수 없습니다")
        if name == EXCLUDE:
            raise ValueError(
                f"'{EXCLUDE}'는 가져오기에서 '버리기'를 뜻하는 이름이라 목적지로 쓸 수 없습니다"
            )
        return name


class PluginsConfig(BaseModel):
    """칸(slot)마다 어떤 플러그인을 쓸지. 목록이면 앞에서부터 설치된 것을 쓴다(예비 순서)."""

    local_dir: Path = Path("~/.config/alaseo/plugins")
    extractor: list[str] = Field(default_factory=lambda: ["text"])
    classifier: list[str] = Field(default_factory=lambda: ["llm", "noop"])
    # 거르개(filter)는 예비 순서가 아니라 "모두" 실행한다. 하나라도 걸리면 막는다.
    filter: list[str] = Field(
        default_factory=lambda: ["secrets"],
        description="LLM 호출·vault 저장 전에 모든 자료를 검사할 거르개들. 비우면 검사하지 않는다",
    )
    retriever: list[str] = Field(
        default_factory=lambda: ["bm25"], description="검색기 (예비 순서: 앞에서부터 쓸 수 있는 것)"
    )

    @field_validator("extractor", "classifier", "filter", "retriever", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        # "noop"처럼 하나만 써도 되고 [llm, noop]처럼 목록으로 써도 된다.
        return [value] if isinstance(value, str) else value


class PriceConfig(BaseModel):
    """모델 가격 (USD, 토큰 100만 개당). 비용을 '추정'해서 기록에 남기는 데만 쓴다.

    가격은 바뀔 수 있으니 공급자 가격표를 보고 직접 적는다. 비워 두면 비용은 기록하지 않는다.
    """

    input: float = Field(ge=0.0, description="입력 토큰 100만 개당 USD")
    output: float = Field(ge=0.0, description="출력 토큰 100만 개당 USD")


class LLMConfig(BaseModel):
    """판단에 쓸 모델. provider 이름으로 모델 공급자 플러그인(providers 칸)을 고른다."""

    provider: str = "anthropic"
    model: str = "claude-haiku-5-5"
    key_name: str | None = Field(
        default="anthropic",
        description="~/.config/secrets/<key_name> 파일에서 키를 읽는다. Ollama처럼 키가 필요 없으면 비운다",
    )
    base_url: str | None = Field(default=None, description="OpenAI 호환 공급자의 주소 (Ollama 등)")
    effort: str | None = Field(
        default="low", description="Anthropic 모델의 생각 깊이 (low/medium/high). 분류는 low로 충분"
    )
    max_input_chars: int = Field(
        default=4000, gt=0, description="판단할 때 모델에 보내는 글자 수. 앞부분만 봐도 분류는 된다"
    )
    max_output_tokens: int = Field(default=2048, gt=0, description="답의 최대 토큰 수(생각 포함)")
    timeout_seconds: float = Field(default=60.0, gt=0)
    price_per_mtok: PriceConfig | None = None

    @field_validator("key_name", "base_url", "effort", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # YAML에서 `key_name:` 처럼 비워 두거나 "" 로 쓰면 None으로 본다
        return None if isinstance(value, str) and not value.strip() else value

    def estimate_cost(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> float | None:
        """설정의 가격으로 비용(USD)을 추정한다. 가격이 없으면 None.

        캐시 토큰은 Anthropic 가격 규칙(읽기 0.1배, 쓰기 1.25배)으로 입력 가격에서 계산한다.
        """
        if self.price_per_mtok is None:
            return None
        price = self.price_per_mtok
        effective_input = input_tokens + cache_read_tokens * 0.1 + cache_write_tokens * 1.25
        return (effective_input * price.input + output_tokens * price.output) / 1_000_000


class RoutingConfig(BaseModel):
    min_confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="이보다 확신이 낮으면 보내지 않고 사용자에게 묻는다",
    )


DEFAULT_EXCLUDE_REASONS = ["지난학교자료", "무의미", "감정토로", "타인개인정보", "기타"]


class ImportConfig(BaseModel):
    """대화 내보내기 같은 지난 자료를 한꺼번에 가져올 때의 규칙 (`alaseo import`)."""

    drop_patterns: list[str] = Field(
        default_factory=list,
        description="이 정규식에 맞는 메시지는 API를 부르지 않고 버린다 (앞뒤 공백을 뺀 글 전체에 search)",
    )
    allow_exclude: bool = Field(
        default=False,
        description="true면 분류기가 '제외'(저장할 가치 없음)를 고를 수 있다. 제외된 것은 DB에만 남는다",
    )
    exclude_rules: str = Field(
        default="", description="무엇을 제외할지 분류기에게 주는 설명 (자유 글)"
    )
    exclude_reasons: list[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDE_REASONS),
        description="제외 이유로 고를 수 있는 값들 (enum)",
    )
    concurrency: int = Field(default=4, ge=1, le=16, description="동시에 보내는 판단 요청 수")
    expected_output_tokens: int = Field(
        default=200, gt=0, description="비용 미리보기에서 자료 하나당 예상하는 출력 토큰 수"
    )
    context_messages: int = Field(
        default=3,
        ge=0,
        le=10,
        description="판단할 때 같은 날 앞뒤 메시지를 이만큼씩 참고용(CONTEXT)으로 함께 보낸다. 0이면 끔",
    )
    near_duplicate_ratio: float | None = Field(
        default=0.9,
        gt=0.0,
        le=1.0,
        description="글이 이 비율 이상 비슷한 더 최근 메시지가 있으면 옛것을 버린다. 비우면 끔",
    )
    near_duplicate_min_chars: int = Field(
        default=15,
        ge=1,
        description="이보다 짧은 메시지는 '비슷한 글' 검사를 하지 않는다 (짧은 글은 한 글자 차이도 뜻이 다름)",
    )
    low_confidence: Literal["review", "archive"] = Field(
        default="review",
        description="확신이 낮은 지난 자료: review = inbox에 남겨 묻기, "
        "archive = 긴 것은 '미분류' 폴더로, 짧은 것은 DB에만 (skipped_short)",
    )
    archive_min_chars: int = Field(
        default=50, ge=0, description="low_confidence: archive일 때 '미분류'로 보낼 최소 글자 수"
    )
    min_confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="가져오기에서만 쓰는 자동 보내기 기준. 비우면 routing.min_confidence. "
        "지난 자료는 짧고 맥락이 없어 확신이 낮게 나오기 쉬워서 따로 낮출 수 있게 둔다",
    )

    @field_validator("drop_patterns")
    @classmethod
    def _valid_regex(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(
                    f"drop_patterns의 정규식이 잘못됐습니다: {pattern!r} ({exc})"
                ) from exc
        return patterns

    @field_validator("exclude_reasons")
    @classmethod
    def _non_empty_reasons(cls, reasons: list[str]) -> list[str]:
        reasons = [r.strip() for r in reasons if r.strip()]
        if not reasons:
            raise ValueError("exclude_reasons가 비어 있습니다")
        return reasons


class ServeConfig(BaseModel):
    """`alaseo serve`가 계속 돌릴 입력 플러그인들 (텔레그램 봇 등)."""

    inputs: list[str] = Field(default_factory=list)

    @field_validator("inputs", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        if value is None:
            return []
        return [value] if isinstance(value, str) else value


class AppConfig(BaseModel):
    """설정 전체.

    여기 없는 맨 위 칸(예: `telegram:`)은 그 이름의 플러그인 설정으로 보고 그대로 둔다.
    플러그인이 `config.plugin_settings("telegram")`으로 꺼내 자기 모델로 검사한다.
    """

    vault: Path = Path("~/alaseo-vault")
    db: Path | None = Field(default=None, description="비우면 <vault>/.alaseo/alaseo.db")
    destinations: list[DestinationConfig]
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    glossary: dict[str, str] = Field(
        default_factory=dict,
        description="용어집 (줄임말·고유명사 → 뜻). 분류기가 태그를 풀어 쓸 때 참고한다",
    )
    # "import"는 Python 예약어라 속성 이름은 import_로, YAML에서는 import:로 쓴다
    import_: ImportConfig = Field(default_factory=ImportConfig, alias="import")
    serve: ServeConfig = Field(default_factory=ServeConfig)

    model_config = {"populate_by_name": True, "extra": "allow"}

    def plugin_settings(self, name: str) -> dict[str, Any]:
        """맨 위 `<name>:` 칸 (플러그인 설정). 없거나 비었으면 빈 dict."""
        value = (self.model_extra or {}).get(name)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ConfigError(f"설정 '{name}:'은(는) 항목 묶음(dict)이어야 합니다")
        return value

    @field_validator("glossary", mode="before")
    @classmethod
    def _glossary_none_is_empty(cls, value: object) -> object:
        return {} if value is None else value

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
