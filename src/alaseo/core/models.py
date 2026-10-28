"""자료(Item)와 판단 결과(Decision).

Item 하나가 "던져진 것 하나"다. 텍스트든 사진이든 PDF든 같은 모양으로 다룬다.
그래야 입력·추출·판단·목적지 플러그인이 서로를 몰라도 Item만 주고받으며 이어진다.
"""

import secrets
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Status(StrEnum):
    INBOX = "inbox"  # 막 들어옴. 아직 아무 데도 안 보냄
    NEEDS_REVIEW = "needs_review"  # 판단했지만 확신이 낮음. 사용자에게 물어야 함
    ROUTED = "routed"  # 목적지로 보냄


def new_item_id(now: datetime) -> str:
    """사람이 읽을 수 있고 시간순으로 정렬되는 id. 예: 20261026-160501-a3f9

    뒤의 4자리는 같은 초에 두 개가 들어와도 겹치지 않게 하는 임의 값이다.
    """
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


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
    original_path: str | None = Field(
        default=None, description="원본 파일(사진·PDF)의 vault 안 상대 경로"
    )
    note_path: str | None = Field(default=None, description="마크다운 노트의 vault 안 상대 경로")
    updated_at: datetime | None = None


class Decision(BaseModel):
    """분류기의 판단. 목적지는 반드시 설정에 있는 이름이어야 한다(core가 확인한다)."""

    destination: str
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""
    tags: list[str] = Field(default_factory=list)
    summary: str | None = None
