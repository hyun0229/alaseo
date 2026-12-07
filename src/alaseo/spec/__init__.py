"""플러그인 약속(Protocol). 플러그인을 만들 때는 이 모듈만 보면 된다.

주의: 플러그인 API는 아직 0.x(불안정)다. 단계가 진행되면서 바뀔 수 있다.

플러그인 칸(slot)은 일곱 가지이고, 각각 entry point 그룹이 있다.

    칸           entry point 그룹       하는 일
    inputs       alaseo.inputs         자료가 들어오는 곳 (대화 내보내기 파일, 웹 업로드, 텔레그램, 디스코드 ...)
    extractors   alaseo.extractors     자료에서 글을 뽑는다 (텍스트, PDF, 사진 OCR ...)
    filters      alaseo.filters        LLM·vault 전에 위험한 자료를 막는다 (비밀값 ...)
    classifiers  alaseo.classifiers    어느 목적지로 보낼지 판단한다
    providers    alaseo.providers      LLM 공급자 어댑터 (Anthropic, OpenAI 호환 ...)
    destinations alaseo.destinations   목적지로 실제로 보낸다 (vault 폴더, 구글드라이브 ...)
    retrievers   alaseo.retrievers     자료를 색인하고 질문으로 찾는다 (BM25, 벡터 ...)

Protocol은 "이런 속성과 메서드가 있으면 된다"는 뜻이다. 상속하지 않아도 된다.
플러그인 클래스는 인자 없이 만들어질 수 있어야 하고, 필요한 것은 매번 ctx로 받는다.
"""

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from alaseo.core import secrets
from alaseo.core.chat import ActionOutcome, ChatCore, ChatReply, Choices
from alaseo.core.config import AppConfig, DestinationConfig
from alaseo.core.errors import PluginNotFoundError
from alaseo.core.models import (
    Completion,
    Decision,
    FilterHit,
    ImportRecord,
    Item,
    SearchHit,
    SearchResult,
    Status,
    Usage,
)

API_VERSION = "0.6"

SLOTS: dict[str, str] = {
    "inputs": "alaseo.inputs",
    "extractors": "alaseo.extractors",
    "filters": "alaseo.filters",
    "classifiers": "alaseo.classifiers",
    "providers": "alaseo.providers",
    "destinations": "alaseo.destinations",
    "retrievers": "alaseo.retrievers",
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

    def index_path(self, name: str) -> Path:
        """검색기 플러그인이 자기 색인 파일을 둘 곳 (DB 옆, 예: <vault>/.alaseo/index-bm25.db)."""
        return self.config.db_path.parent / f"index-{name}.db"

    def provider(self) -> "ModelProvider":
        """설정(llm.provider)에서 고른 모델 공급자 플러그인."""
        if self.load_plugin is None:
            raise PluginNotFoundError("모델 공급자를 찾을 수 없습니다 (load_plugin이 없음)")
        return self.load_plugin("providers", self.config.llm.provider)


class Hub(Protocol):
    """계속 도는 입력이 core에 일을 맡기는 창구 (core.hub.AlaseoHub가 구현한다).

    입력은 이것만 쓴다. Alaseo나 DB를 직접 만지지 않는다.
    """

    @property
    def destinations(self) -> list[DestinationConfig]: ...

    def throw(self, text: str, *, hint: str | None = None) -> Item:
        """던진다. 비밀값 검사 → 판단 → 보내기/확인 필요까지 core가 한다."""
        ...

    def save_file(
        self, data: bytes, *, filename: str, kind: str, caption: str | None = None
    ) -> Item:
        """파일 원본을 vault의 files/에 그대로 저장한다 (상태 pending_extraction)."""
        ...

    def route(self, item_id: str, destination: str) -> Item:
        """사람이 고른 곳으로 보낸다(이미 보낸 것도 옮긴다). 정답 라벨로 기록된다."""
        ...

    def get(self, item_id: str) -> Item | None: ...

    def review_items(self) -> list[Item]:
        """inbox와 확인 필요 자료."""
        ...

    def search(self, query: str, k: int = 5) -> list[SearchResult]:
        """질문으로 자료를 찾는다 (설정의 검색기). 제외된 자료는 빼고 돌려준다."""
        ...

    def ask(self, question: str) -> Any:
        """내 메모를 근거로 답한다 (검색 + LLM). core.answer.Answer를 돌려준다."""
        ...

    def state_get(self, key: str, default: Any = None) -> Any: ...

    def state_set(self, key: str, value: Any) -> None: ...

    def owner_id(self) -> int | None:
        """주인으로 연결된 계정 id. 아직 없으면 None (`alaseo <입력> pair`)."""
        ...

    def claim_pairing(self, code: str, user_id: int) -> bool: ...


@runtime_checkable
class Input(Protocol):
    """자료가 계속 들어오는 곳 (텔레그램 봇, 웹 업로드 ...). `alaseo serve`가 돌린다.

    run은 stop이 켜질 때까지 돈다. 네트워크 오류로 멈추지 말고 쉬었다가 다시 시도한다.
    hub는 run을 부른 스레드에서만 쓴다. 파일을 한꺼번에 가져오는 입력은 아래 FileInput을 쓴다.

    대화형 봇(텔레그램, 디스코드 ...)은 ChatCore(hub, ...)를 만들어 쓰면 된다. 주인 연결, 답 글,
    고를 거리(Choices), 버튼 확인, 파일 저장, /inbox를 공통으로 해 준다. 플러그인은 자기 플랫폼의
    메시지·버튼·파일 모양으로 옮기기만 한다 (plugins/telegram_input.py, discord_input.py 참고).

    선택: `unavailable_reason(ctx) -> str | None` (패키지·키가 없으면 그 이유).
    """

    name: str

    def run(self, hub: Hub, ctx: PluginContext, stop: threading.Event) -> None: ...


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


@runtime_checkable
class Retriever(Protocol):
    """자료를 색인하고 질문으로 찾는다 (BM25, 벡터 ...).

    무엇을 색인할지는 core가 정한다. 검색 전에 core가 DB와 색인을 맞춘다:
    새로 생기거나 바뀐 자료는 add로(이미 있으면 바꿔 넣는다), 없어진 자료는 remove로 넘긴다.
    그래서 색인은 언제든 DB에서 다시 만들 수 있는 사본이다. 파일은 ctx.index_path(name)에 둔다.

    search는 점수가 큰 것부터 최대 k개를 돌려준다. 자료를 거르는 일(제외된 것 빼기 등)은 core가 한다.

    선택:
    - `unavailable_reason(ctx) -> str | None` (패키지가 없으면 그 이유)
    - `fingerprint(ctx) -> str`: 색인 방식을 나타내는 값(토크나이저 이름 등). 바뀌면 core가 전부 다시 색인한다.
    """

    name: str

    def add(self, items: list[Item], ctx: PluginContext) -> None: ...

    def remove(self, item_ids: list[str], ctx: PluginContext) -> None: ...

    def search(self, query: str, k: int, ctx: PluginContext) -> list[SearchHit]: ...


__all__ = [
    "API_VERSION",
    "SLOTS",
    "ActionOutcome",
    "ChatCore",
    "ChatReply",
    "Choices",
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
    "Hub",
    "ImportRecord",
    "Input",
    "Item",
    "ModelProvider",
    "PluginContext",
    "Retriever",
    "SearchHit",
    "SearchResult",
    "Status",
    "Usage",
]
