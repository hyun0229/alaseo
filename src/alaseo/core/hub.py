"""계속 도는 입력 플러그인(텔레그램 봇 등)에게 넘기는 창구.

입력 플러그인은 core 안쪽(Alaseo, DB)을 직접 만지지 않고 이 창구의 메서드만 쓴다.
그래서 플러그인이 할 수 있는 일이 정해져 있다: 던지기, 파일 저장, 직접 보내기, 확인 필요 목록,
검색, 자기 이름의 상태 값(update offset 등), 주인 연결.

이 객체는 만든 스레드에서만 쓴다 (SQLite 연결이 스레드마다 따로다).
"""

from typing import Any

from alaseo.core import pairing
from alaseo.core.answer import Answer
from alaseo.core.config import DestinationConfig
from alaseo.core.errors import ItemNotFoundError
from alaseo.core.models import Item, SearchResult
from alaseo.core.pipeline import Alaseo


class AlaseoHub:
    def __init__(self, alaseo: Alaseo, input_name: str):
        self.alaseo = alaseo
        self.input_name = input_name

    @property
    def destinations(self) -> list[DestinationConfig]:
        return self.alaseo.config.destinations

    def throw(self, text: str, *, hint: str | None = None) -> Item:
        """던진다 (비밀값 검사 → 판단 → 보내기/확인 필요). 출처는 입력 이름."""
        return self.alaseo.throw(text, hint=hint, source=self.input_name)

    def save_file(
        self, data: bytes, *, filename: str, kind: str, caption: str | None = None
    ) -> Item:
        return self.alaseo.save_file(
            data, filename=filename, source=self.input_name, kind=kind, caption=caption
        )

    def route(self, item_id: str, destination: str) -> Item:
        """사람이 고른 목적지로 보낸다 (이미 보낸 것도 옮긴다). 정답 라벨로 기록된다."""
        return self.alaseo.route(item_id, destination, move=True)

    def get(self, item_id: str) -> Item | None:
        """정확한 id로만 찾는다 (밖에서 온 id라 앞부분 일치로 찾지 않는다)."""
        if not self.alaseo.db.exists(item_id):
            return None
        try:
            return self.alaseo.get(item_id)
        except ItemNotFoundError:  # pragma: no cover - 바로 위에서 확인함
            return None

    def review_items(self) -> list[Item]:
        """inbox(판단 못 함)와 확인 필요 자료."""
        return self.alaseo.inbox()

    def search(self, query: str, k: int = 5) -> list[SearchResult]:
        """질문으로 찾는다. 제외된 자료는 빼고 돌려준다."""
        return self.alaseo.search(query, k)

    def ask(self, question: str) -> Answer:
        """내 메모를 근거로 답한다 (검색 + LLM, 출처 포함)."""
        return self.alaseo.ask(question)

    # ---- 이 입력의 상태 값 ----
    def state_get(self, key: str, default: Any = None) -> Any:
        return self.alaseo.db.get_state(f"{self.input_name}.{key}", default)

    def state_set(self, key: str, value: Any) -> None:
        self.alaseo.db.set_state(f"{self.input_name}.{key}", value)

    # ---- 주인 연결 ----
    def owner_id(self) -> int | None:
        return pairing.owner(self.alaseo.db, self.input_name)

    def claim_pairing(self, code: str, user_id: int) -> bool:
        return pairing.claim(self.alaseo.db, self.input_name, code, user_id)
