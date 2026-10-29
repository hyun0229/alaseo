"""플러그인 약속(Protocol). 플러그인을 만들 때는 이 모듈만 보면 된다.

주의: 플러그인 API는 아직 0.x(불안정)다. 단계가 진행되면서 바뀔 수 있다.

플러그인 칸(slot)은 여섯 가지이고, 각각 entry point 그룹이 있다.

    칸           entry point 그룹       하는 일
    inputs       alaseo.inputs         자료가 들어오는 곳 (대화 내보내기 파일, 웹 업로드, 텔레그램 ...)
    extractors   alaseo.extractors     자료에서 글을 뽑는다 (텍스트, PDF, 사진 OCR ...)
    filters      alaseo.filters        LLM·vault 전에 위험한 자료를 막는다 (비밀값 ...)
    classifiers  alaseo.classifiers    어느 목적지로 보낼지 판단한다
    providers    alaseo.providers      LLM 공급자 어댑터 (Anthropic, OpenAI 호환 ...)
    destinations alaseo.destinations   목적지로 실제로 보낸다 (vault 폴더, 구글드라이브 ...)

Protocol은 "이런 속성과 메서드가 있으면 된다"는 뜻이다. 상속하지 않아도 된다.
플러그인 클래스는 인자 없이 만들어질 수 있어야 하고, 필요한 것은 매번 ctx로 받는다.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from alaseo.core import secrets
from alaseo.core.config import AppConfig, DestinationConfig
from alaseo.core.errors import PluginNotFoundError
from alaseo.core.models import Completion, Decision, FilterHit, ImportRecord, Item, Usage

API_VERSION = "0.3"

SLOTS: dict[str, str] = {
    "inputs": "alaseo.inputs",
    "extractors": "alaseo.extractors",
    "filters": "alaseo.filters",
    "classifiers": "alaseo.classifiers",
    "providers": "alaseo.providers",
    "destinations": "alaseo.destinations",
}


@dataclass(frozen=True)
class PluginContext:
    """플러그인이 쓸 수 있는 환경. 전역 상태 대신 이걸 넘겨서 테스트하기 쉽게 한다."""

    config: AppConfig
    # 다른 칸의 플러그인을 이름으로 만드는 함수 (core의 registry가 넣어 준다).
    # 예: llm 분류기가 설정의 llm.provider 이름으로 모델 공급자를 꺼낼 때.
    load_plugin: Callable[[str, str], Any] | None = None

    @property
    def vault_path(self) -> Path:
        return self.config.vault_path

    def read_secret(self, name: str) -> str:
        """API 키를 읽는다. 받은 값은 SDK에 넘기기만 하고 로그·오류·기록에 남기지 않는다."""
        return secrets.read_secret(name)

    def has_secret(self, name: str) -> bool:
        return secrets.has_secret(name)

    def provider(self) -> "ModelProvider":
        """설정(llm.provider)에서 고른 모델 공급자 플러그인."""
        if self.load_plugin is None:
            raise PluginNotFoundError("모델 공급자를 찾을 수 없습니다 (load_plugin이 없음)")
        return self.load_plugin("providers", self.config.llm.provider)


@runtime_checkable
class Input(Protocol):
    """자료가 계속 들어오는 곳 (웹 업로드, 텔레그램 ...). submit(text, kind, hint)를 불러 넣는다.

    아직 내장 구현은 없다. 파일을 한꺼번에 가져오는 입력은 아래 FileInput을 쓴다.
    """

    name: str

    def run(self, submit: Callable[..., Item], ctx: PluginContext) -> None: ...


@runtime_checkable
class FileInput(Protocol):
    """내보내기 파일(카카오톡 대화 등)을 읽어 메시지를 돌려주는 입력. `alaseo import <name> FILE`.

    플러그인은 파일 형식만 안다: 메시지를 시간·보낸 사람·글·종류(kind)로 나눠 돌려준다.
    무엇을 버릴지(사진 알림, 중복, 비밀값 ...)와 판단·저장은 core가 한다.
    """

    name: str

    def read(self, path: Path, ctx: PluginContext) -> Iterable[ImportRecord]: ...


@runtime_checkable
class Filter(Protocol):
    """자료를 LLM에 보내거나 vault에 쓰기 전에 검사한다. 걸린 곳들을 돌려준다(없으면 빈 목록).

    하나라도 걸리면 core가 자료를 막는다(blocked): LLM에 보내지 않고, 글을 vault·git에 쓰지 않고,
    DB에는 가린 미리보기와 규칙 이름만 남긴다. 걸린 글자 자체는 돌려주지 말고 위치만 돌려준다.
    """

    name: str

    def check(self, text: str, ctx: PluginContext) -> list[FilterHit]: ...


@dataclass(frozen=True)
class ExcludeOption:
    """가져오기에서 분류기에게 '제외'(저장할 가치 없음)를 허락할 때 넘기는 것.

    분류기 클래스에 `supports_exclude = True`가 있으면 core가 classify(..., exclude=이것)으로 부른다.
    분류기는 Decision(destination="제외", exclude_reason=<reasons 중 하나>)를 돌려줄 수 있다.
    """

    rules: str
    reasons: list[str] = field(default_factory=list)
    name: str = "제외"


@runtime_checkable
class Extractor(Protocol):
    """자료에서 글을 뽑는다. kinds에 적힌 종류의 자료만 맡는다."""

    name: str
    kinds: tuple[str, ...]

    def extract(self, item: Item, ctx: PluginContext) -> str: ...


@runtime_checkable
class Classifier(Protocol):
    """목적지를 고른다. 모르겠으면 None을 돌려준다(그러면 inbox에 남는다).

    destinations 밖의 이름을 돌려주면 core가 무시하고 사용자에게 묻는다.

    선택: `unavailable_reason(ctx) -> str | None` 메서드가 있으면 core가 먼저 불러 본다.
    이유를 돌려주면(예: SDK 미설치) 설정 목록의 다음 분류기를 쓰고 경고를 보여 준다.
    """

    name: str

    def classify(
        self, item: Item, destinations: list[DestinationConfig], ctx: PluginContext
    ) -> Decision | None: ...


@runtime_checkable
class ModelProvider(Protocol):
    """LLM 공급자 어댑터 (Anthropic, OpenAI 호환 ...).

    매번 짧게 새로 부른다. 세션(대화)을 열어 두지 않는다: 자료 하나마다 독립된 한 번의 호출.
    모델 이름·키 이름·주소는 ctx.config.llm에서 읽는다.

    complete_json은 schema(JSON Schema)에 맞춘 답을 dict로 돌려준다. 공급자의 "구조화된 출력"
    기능을 써서, 모델이 형식을 어기거나 목록 밖의 값을 지어내지 못하게 한다.
    실패하면 alaseo.core.errors.ProviderError를 낸다(키 값은 메시지에 넣지 않는다).
    """

    name: str

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        """지금 쓸 수 없으면 그 이유(SDK 미설치, 키 없음 ...), 쓸 수 있으면 None."""
        ...

    def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], ctx: PluginContext
    ) -> Completion: ...


@runtime_checkable
class Destination(Protocol):
    """목적지로 실제로 보낸다. 어디에 저장했는지(경로나 URL)를 돌려준다."""

    name: str

    def send(self, item: Item, destination: DestinationConfig, ctx: PluginContext) -> str: ...


__all__ = [
    "API_VERSION",
    "SLOTS",
    "Classifier",
    "Completion",
    "Decision",
    "Destination",
    "DestinationConfig",
    "ExcludeOption",
    "Extractor",
    "FileInput",
    "Filter",
    "FilterHit",
    "ImportRecord",
    "Input",
    "Item",
    "ModelProvider",
    "PluginContext",
    "Usage",
]
