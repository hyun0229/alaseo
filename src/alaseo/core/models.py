"""자료(Item), 판단 결과(Decision), 처리 기록(Event), LLM 호출 결과(Completion).

Item 하나가 "던져진 것 하나"다. 텍스트든 사진이든 PDF든 같은 모양으로 다룬다.
그래야 입력·추출·판단·목적지 플러그인이 서로를 몰라도 Item만 주고받으며 이어진다.
"""

import secrets
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Status(StrEnum):
    INBOX = "inbox"  # 막 들어옴. 아직 아무 데도 안 보냄
    NEEDS_REVIEW = "needs_review"  # 판단했지만 확신이 낮음. 사용자에게 물어야 함
    ROUTED = "routed"  # 목적지로 보냄
    BLOCKED = "blocked"  # 비밀값(API 키, 비밀번호 ...)이 보여서 막음. 글은 저장하지 않는다
    EXCLUDED = "excluded"  # 가져오기 때 분류기가 '제외'를 고름. DB에만 있고 vault에는 없다
    # 가져오기에서 확신이 낮은 지난 자료 (설정 import.low_confidence: archive)
    ARCHIVED = "archived"  # 긴 것: vault의 '미분류' 폴더에 둔다. 나중에 검색할 수 있다
    SKIPPED_SHORT = "skipped_short"  # 짧은 것: DB에만 남긴다 (`alaseo excluded --all`)
    # 파일(사진·PDF·음성 ...)을 받아 원본만 저장함. 글 뽑기(추출)는 다음 단계에서 한다
    PENDING_EXTRACTION = "pending_extraction"


def new_item_id(now: datetime) -> str:
    """사람이 읽을 수 있고 시간순으로 정렬되는 id. 예: 20261026-160501-a3f9

    뒤의 4자리는 같은 초에 두 개가 들어와도 겹치지 않게 하는 임의 값이다.
    """
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


class ItemContext(BaseModel):
    """판단할 때만 참고로 보는 주변 글 (같은 날 앞뒤 메시지). 저장하지 않는다."""

    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)


class Item(BaseModel):
    id: str
    created_at: datetime
    source: str = Field(description="어디로 들어왔는지 (cli, web, mcp ...)")
    kind: str = Field(description="자료 종류 (text, image, pdf ...). 추출기를 고를 때 쓴다")
    raw_text: str = Field(default="", description="던져진 그대로의 텍스트")
    text: str = Field(default="", description="추출기가 뽑은 글. 판단과 검색은 이것을 본다")
    hint: str | None = Field(default=None, description="사용자가 붙인 힌트 한마디")
    status: Status = Status.INBOX
    destination: str | None = None
    tags: list[str] = Field(default_factory=list)
    summary: str | None = None
    subkind: str | None = Field(
        default=None, description="목적지 안의 세부 종류 (분류기가 고름. 예: 면접복기, 자소서)"
    )
    value: str | None = Field(
        default=None, description="나중에 다시 찾고 싶을 값: 높음/보통/낮음 (분류기가 매김)"
    )
    # 분류기의 마지막 판단. 확인 화면에서 "모델은 이렇게 생각했다"를 보여 주려고 남긴다.
    suggestion: str | None = Field(default=None, description="분류기가 고른 목적지")
    confidence: float | None = Field(default=None, description="그 판단의 확신(0~1)")
    runner_up: str | None = Field(default=None, description="두 번째 후보 목적지")
    original_path: str | None = Field(
        default=None, description="원본 파일(사진·PDF)의 vault 안 상대 경로"
    )
    note_path: str | None = Field(default=None, description="마크다운 노트의 vault 안 상대 경로")
    exclude_reason: str | None = Field(default=None, description="제외(excluded)된 이유")
    blocked_rules: list[str] = Field(
        default_factory=list, description="막힌(blocked) 자료가 걸린 거르개 규칙 이름들"
    )
    updated_at: datetime | None = None
    # 판단할 때만 쓰는 참고 글. DB·노트에 저장하지 않는다(exclude=True)
    context: ItemContext | None = Field(default=None, exclude=True)


class Usage(BaseModel):
    """LLM 한 번 부를 때 쓴 토큰 수. 비용은 이것과 설정의 가격으로 계산한다."""

    input_tokens: int = 0  # 캐시를 쓰지 않은 입력 토큰
    output_tokens: int = 0
    # 프롬프트 캐시 (Anthropic). 같은 시스템 프롬프트를 되풀이해 보낼 때 싸진다.
    cache_read_input_tokens: int = 0  # 캐시에서 읽음 (입력 가격의 약 0.1배)
    cache_creation_input_tokens: int = 0  # 캐시에 씀 (입력 가격의 약 1.25배)


class Completion(BaseModel):
    """모델 공급자가 돌려주는 것: 스키마에 맞춘 JSON(dict)과 토큰 사용량."""

    data: dict[str, Any]
    usage: Usage = Field(default_factory=Usage)
    model: str = Field(description="실제로 답한 모델 id")


class FilterHit(BaseModel):
    """거르개(filter)가 찾은 것 하나: 어떤 규칙에, 글의 어디(start~end)가 걸렸는지.

    걸린 글자 자체는 담지 않는다. 위치만 있으면 core가 가려서(mask) 보여 줄 수 있다.
    """

    rule: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class Decision(BaseModel):
    """분류기의 판단. 목적지는 반드시 설정에 있는 이름이어야 한다(core가 확인한다)."""

    destination: str
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""
    tags: list[str] = Field(default_factory=list)
    summary: str | None = None
    subkind: str | None = Field(default=None, description="목적지 안의 세부 종류 (kind)")
    value: str | None = Field(default=None, description="다시 찾고 싶을 값: 높음/보통/낮음")
    runner_up: str | None = Field(default=None, description="두 번째 후보. 확인 화면에서 쓴다")
    exclude_reason: str | None = Field(
        default=None, description="destination이 '제외'일 때 그 이유 (가져오기에서만)"
    )
    # 아래는 처리 기록(events)에 남길 정보. LLM을 안 쓰는 분류기는 비워 둔다.
    model: str | None = None
    usage: Usage | None = None
    meta: dict[str, Any] = Field(
        default_factory=dict, description="분류기가 기록에 남기고 싶은 것 (프롬프트 버전 등)"
    )


class EventType(StrEnum):
    """처리 기록의 종류. 자료 하나가 어떤 일을 겪었는지 시간순으로 남긴다."""

    THROWN = "thrown"  # 던져짐
    CLASSIFIED = "classified"  # 분류기가 판단함 (모델, 토큰, 비용, 판단 내용)
    ROUTED = "routed"  # 분류기 판단으로 자동으로 보냄
    NEEDS_REVIEW = "needs_review"  # 확신이 낮아 사람에게 물음
    MANUAL_ROUTE = "manual_route"  # 사람이 직접 보냄 = 정답 라벨 (나중에 정확도 계산에 쓴다)
    ERROR = "error"  # 판단 중 오류
    BLOCKED = "blocked"  # 비밀값이 보여 막음 (가린 미리보기와 규칙 이름만 남긴다)
    EXCLUDED = "excluded"  # 분류기가 '제외'를 고름 (가져오기에서만)
    ARCHIVED = "archived"  # 확신이 낮은 지난 자료를 '미분류'에 둠 (가져오기에서만)
    SKIPPED_SHORT = "skipped_short"  # 확신이 낮고 짧은 지난 자료를 DB에만 둠 (가져오기에서만)
    FILE_SAVED = "file_saved"  # 파일 원본을 vault의 files/에 저장함


class Event(BaseModel):
    id: int | None = None
    item_id: str
    ts: datetime
    type: EventType
    data: dict[str, Any] = Field(default_factory=dict)


class ImportRecord(BaseModel):
    """가져오기 입력 플러그인이 파일에서 읽은 메시지(또는 글) 하나.

    kind가 "text"가 아니면(사진, 동영상, 이모티콘, 파일 이름만 ...) core가 API 없이 버린다.
    그래서 입력 플러그인은 "이건 사진 알림이다"처럼 형식만 알려 주고, 버릴지는 core가 정한다.
    """

    created_at: datetime
    text: str
    sender: str | None = Field(default=None, description="보낸 사람. 중복 확인 열쇠에만 쓴다")
    kind: str = Field(default="text", description="text, photo, video, emoticon, file ...")


class SearchHit(BaseModel):
    """검색기 플러그인이 돌려주는 것: 자료 id와 점수(클수록 잘 맞음)."""

    item_id: str
    score: float


class SearchResult(BaseModel):
    """core가 사용자에게 돌려주는 검색 결과: 자료 전체와 점수, 몇 번째인지."""

    item: Item
    score: float
    rank: int
