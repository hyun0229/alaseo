"""플러그인 약속(Protocol). 플러그인을 만들 때는 이 모듈만 보면 된다.

주의: 플러그인 API는 아직 0.x(불안정)다. 2단계 이후 바뀔 수 있다.

플러그인 칸(slot)은 다섯 가지이고, 각각 entry point 그룹이 있다.

    칸           entry point 그룹       하는 일
    inputs       alaseo.inputs         자료가 들어오는 곳 (웹 업로드, 텔레그램 ...)
    extractors   alaseo.extractors     자료에서 글을 뽑는다 (텍스트, PDF, 사진 OCR ...)
    classifiers  alaseo.classifiers    어느 목적지로 보낼지 판단한다
    providers    alaseo.providers      LLM 공급자 어댑터 (Anthropic, OpenAI 호환 ...)
    destinations alaseo.destinations   목적지로 실제로 보낸다 (vault 폴더, 구글드라이브 ...)

Protocol은 "이런 속성과 메서드가 있으면 된다"는 뜻이다. 상속하지 않아도 된다.
플러그인 클래스는 인자 없이 만들어질 수 있어야 하고, 필요한 것은 매번 ctx로 받는다.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from alaseo.core.config import AppConfig, DestinationConfig
from alaseo.core.models import Decision, Item

API_VERSION = "0.1"

SLOTS: dict[str, str] = {
    "inputs": "alaseo.inputs",
    "extractors": "alaseo.extractors",
    "classifiers": "alaseo.classifiers",
    "providers": "alaseo.providers",
    "destinations": "alaseo.destinations",
}


@dataclass(frozen=True)
class PluginContext:
    """플러그인이 쓸 수 있는 환경. 전역 상태 대신 이걸 넘겨서 테스트하기 쉽게 한다."""

    config: AppConfig

    @property
    def vault_path(self) -> Path:
        return self.config.vault_path


@runtime_checkable
class Input(Protocol):
    """자료가 들어오는 곳. submit(text, kind, hint)를 불러 inbox에 넣는다.

    1단계에서는 CLI(`alaseo throw`)가 직접 넣으므로 내장 Input 플러그인은 없다.
    """

    name: str

    def run(self, submit: Callable[..., Item], ctx: PluginContext) -> None: ...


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
    """

    name: str

    def classify(
        self, item: Item, destinations: list[DestinationConfig], ctx: PluginContext
    ) -> Decision | None: ...


@runtime_checkable
class ModelProvider(Protocol):
    """LLM 공급자 어댑터. 매번 짧게 새로 부른다(세션을 열어 두지 않는다)."""

    name: str

    def complete(
        self, system: str, user: str, *, model: str, max_tokens: int, ctx: PluginContext
    ) -> str: ...


@runtime_checkable
class Destination(Protocol):
    """목적지로 실제로 보낸다. 어디에 저장했는지(경로나 URL)를 돌려준다."""

    name: str

    def send(self, item: Item, destination: DestinationConfig, ctx: PluginContext) -> str: ...


__all__ = [
    "API_VERSION",
    "SLOTS",
    "Classifier",
    "Decision",
    "Destination",
    "DestinationConfig",
    "Extractor",
    "Input",
    "Item",
    "ModelProvider",
    "PluginContext",
]
