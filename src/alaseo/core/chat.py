"""대화형 입력(텔레그램, 디스코드 ...)이 함께 쓰는 층.

봇마다 다른 것은 "메시지를 어떻게 받고 보내는가"뿐이다. 무엇을 답하고, 어떤 버튼을 보여 주고,
버튼을 눌렀을 때 무엇을 확인하는지는 같다. 그래서 그 부분을 여기에 모았다.

    플랫폼 플러그인                         이 층 (ChatCore)
    메시지·버튼·파일을 받는다      →       주인인가? 연결 코드인가? 던지기, 파일 저장, 버튼 동작 확인
    버튼·메뉴·답장으로 바꿔 보낸다  ←       ChatReply(글 + Choices) / ActionOutcome

- 이 층은 플랫폼 API를 모른다. 글과 "고를 거리"(Choices)만 돌려준다.
  텔레그램은 Choices를 인라인 버튼으로, 디스코드는 버튼 + 고르기 메뉴로 그린다.
- 버튼 값(자료 id, 목적지 열쇠)은 밖에서 온 값이라 믿지 않는다: act()가 주인인지, 자료가 있는지,
  목적지가 설정에 있는지 확인하고 나서야 hub.route를 부른다.
- core 안쪽(Alaseo, DB)은 만지지 않고 hub(spec.Hub)만 쓴다.
"""

import hashlib
import logging
import re
from dataclasses import dataclass, field

from alaseo.core.config import DestinationConfig
from alaseo.core.errors import AlaseoError
from alaseo.core.models import Item, Status

ITEM_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")

# 버튼 동작 이름. 플랫폼은 자기 버튼 값에 짧게 줄여 담아도 된다 (텔레그램: r, m, l, c)
ROUTE, MORE, LATER, CANCEL = "route", "more", "later", "cancel"
ACTIONS = (ROUTE, MORE, LATER, CANCEL)

UNKNOWN_BUTTON = "알 수 없는 버튼입니다."
UNKNOWN_DEST = "설정에 없는 목적지입니다."
NO_ITEMS = "확인할 자료가 없습니다."
FIND_USAGE = "찾을 말을 같이 보내세요. 예: /찾기 누리테크 면접"
FIND_NONE = "찾지 못했습니다. 다른 낱말로 해 보세요."
ASK_USAGE = "질문을 같이 보내세요. 예: /ask 면접에서 뭐 물어봤었지?"
FILE_FAILED = "파일을 받지 못했습니다. 다시 보내 주세요."
UNSUPPORTED = "아직 이 종류는 받지 못합니다. 글, 사진, 문서, 음성만 됩니다."
ALREADY_PAIRED = "이미 연결돼 있습니다."
PAIRED = "연결됐습니다. 이제 이 계정의 메시지만 받습니다."

# 검색 결과에서 목적지가 없는 자료의 자리에 보일 이름
STATUS_LABELS = {
    Status.ARCHIVED: "미분류",
    Status.SKIPPED_SHORT: "짧은 메모",
    Status.INBOX: "inbox",
    Status.NEEDS_REVIEW: "확인 필요",
}


def dest_key(name: str) -> str:
    """버튼 값에 넣을 목적지의 짧은 해시 (이름은 길 수 있고 버튼 값은 짧아야 한다)."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def one_line(text: str, width: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def file_kind(mime: str | None) -> str:
    """파일 종류(MIME)로 자료 종류를 정한다: pdf, image, audio, document."""
    mime = (mime or "").split(";", 1)[0].strip().lower()
    if mime == "application/pdf":
        return "pdf"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    return "document"


@dataclass(frozen=True)
class Choices:
    """답에 붙일 고를 거리. 플랫폼이 버튼·메뉴로 그린다.

    top: 바로 누를 목적지 버튼 (모델의 1, 2순위. 펼친 상태면 전부)
    menu: "다른 곳" 메뉴에 넣을 목적지 (전부). menu_label은 그 메뉴(또는 펼치기 버튼)의 이름
    later: [나중에] 버튼, cancel: [취소] 버튼 (펼친 것을 접는다)
    """

    top: tuple[str, ...] = ()
    menu: tuple[str, ...] = ()
    menu_label: str = ""
    later: bool = False
    cancel: bool = False


@dataclass(frozen=True)
class ChatReply:
    """보낼 답 하나. choices가 있으면 item_id도 있다 (버튼 값에 넣는다)."""

    text: str
    choices: Choices | None = None
    item_id: str | None = None


@dataclass(frozen=True)
class ActionOutcome:
    """버튼 하나를 처리한 결과.

    ok가 False면 notice만 보여 주고 원래 메시지는 그대로 둔다.
    ok가 True면 원래 메시지를 바꾼다: text가 None이면 글은 두고 버튼만 choices로 바꾸고,
    choices가 None이면 버튼을 없앤다. notice는 짧은 알림(텔레그램의 버튼 답 등)이다.
    """

    ok: bool
    notice: str | None = None
    text: str | None = None
    choices: Choices | None = None
    item: Item | None = None


@dataclass
class ChatCore:
    """플랫폼과 상관없는 대화 처리. hub는 spec.Hub (core.hub.AlaseoHub)."""

    hub: object
    name: str  # 입력 이름 (로그 이름 alaseo.<name>)
    platform: str  # 사람에게 보여 줄 이름 ("텔레그램", "디스코드")
    help_text: str
    max_file_bytes: int
    max_inbox: int = 10
    max_find: int = 5
    log: logging.Logger = field(init=False)

    def __post_init__(self) -> None:
        self.log = logging.getLogger(f"alaseo.{self.name}")

    @property
    def destinations(self) -> list[DestinationConfig]:
        return self.hub.destinations

    # ---- 누가 보냈나 ----
    def is_owner(self, user_id: int | None) -> bool:
        owner = self.hub.owner_id()
        return owner is not None and user_id == owner

    def accept(self, user_id: int | None, what: str = "") -> bool:
        """주인이면 True. 아니면 기록에 계정 id만 남기고 False (답하지 않는다)."""
        if self.is_owner(user_id):
            return True
        self.log.info("무시: %suser id %s (주인 아님)", f"{what}, " if what else "", user_id)
        return False

    def pair(self, user_id: int, code: str) -> str | None:
        """연결 코드 처리. 답할 글, 또는 None(틀린 코드: 답하지 않는다)."""
        if self.is_owner(user_id):
            return ALREADY_PAIRED
        if code.strip() and self.hub.claim_pairing(code.strip(), user_id):
            self.log.info("주인 연결됨: user id %s", user_id)
            return f"{PAIRED}\n\n{self.help_text}"
        self.log.info("잘못된 연결 코드 무시: user id %s", user_id)
        return None

    # ---- 답 만들기 ----
    def item_text(self, item: Item, *, manual: bool = False) -> str:
        summary = item.summary or one_line(item.text or item.raw_text)
        extras = "".join(f" · {p}" for p in (item.subkind, item.value) if p)
        conf = f" ({item.confidence:.2f})" if item.confidence is not None else ""
        if item.status == Status.ROUTED:
            how = " (직접 고름)" if manual else conf
            return f"→ {item.destination}{how}{extras}\n{summary}"
        if item.status == Status.NEEDS_REVIEW:
            return f"확인 필요: {item.suggestion or '?'}{conf}{extras}\n{summary}\n어디로 보낼까요?"
        return f"inbox에 남겼습니다 (판단하지 못함).\n{summary}"

    def choices(self, item: Item, *, expanded: bool = False) -> Choices:
        names = [d.name for d in self.destinations]
        if expanded:
            return Choices(top=tuple(names), cancel=True)
        if item.status == Status.ROUTED:
            return Choices(menu=tuple(names), menu_label="다른 곳으로 ▾")
        top = tuple(n for n in (item.suggestion, item.runner_up) if n and n in names)
        return Choices(top=top, menu=tuple(names), menu_label="다른 곳 ▾", later=True)

    def blocked_text(self, item: Item, *, deleted: bool = False) -> str:
        where = (
            "보낸 메시지는 지웠습니다."
            if deleted
            else f"이 메시지는 {self.platform} 서버에 남아 있으니 {self.platform}에서 지우는 것을 권합니다."
        )
        return (
            f"막음: 비밀값으로 보이는 것이 있어 저장하지 않았습니다 ({', '.join(item.blocked_rules)}).\n"
            f"LLM에 보내지 않았고 vault에도 쓰지 않았습니다.\n{where}"
        )

    def reply_for(self, item: Item) -> ChatReply:
        """던진 결과를 알리는 답. 막힌 것은 버튼 없이 경고만."""
        if item.status == Status.BLOCKED:
            return ChatReply(self.blocked_text(item))
        return ChatReply(self.item_text(item), self.choices(item), item.id)

    # ---- 글, 명령 ----
    def throw(self, text: str) -> tuple[Item, ChatReply]:
        item = self.hub.throw(text)
        return item, self.reply_for(item)

    def inbox(self) -> list[ChatReply]:
        """확인할 자료 목록: 머리말 하나 + 자료마다 버튼 달린 답."""
        items = self.hub.review_items()
        if not items:
            return [ChatReply(NO_ITEMS)]
        shown = items[: self.max_inbox]
        more = f" (처음 {len(shown)}개)" if len(items) > len(shown) else ""
        head = ChatReply(f"확인할 자료 {len(items)}개{more}")
        return [head, *(ChatReply(self.item_text(i), self.choices(i), i.id) for i in shown)]

    def find(self, query: str = "") -> str:
        """검색 결과를 한 덩어리 글로: 몇 번째 · 목적지 · 날짜 · 요약 (id 끝 4자리)."""
        query = query.strip()
        if not query:
            return FIND_USAGE
        try:
            results = self.hub.search(query, self.max_find)
        except AlaseoError as exc:
            return f"검색하지 못했습니다: {str(exc)[:180]}"
        if not results:
            return FIND_NONE
        lines = [f"'{one_line(query, 30)}' 찾은 것 {len(results)}개"]
        for r in results:
            item = r.item
            where = item.destination or STATUS_LABELS.get(item.status, item.status.value)
            summary = item.summary or one_line(item.text or item.raw_text)
            lines.append(
                f"{r.rank}. {where} · {item.created_at:%Y-%m-%d}\n   {one_line(summary)} ({item.id[-4:]})"
            )
        return "\n".join(lines)

    def ask(self, question: str = "") -> str:
        """내 메모로 답하기: 답 + 출처 목록 (번호는 답 안의 [n]과 같다)."""
        question = question.strip()
        if not question:
            return ASK_USAGE
        try:
            result = self.hub.ask(question)
        except AlaseoError as exc:
            return f"답하지 못했습니다: {str(exc)[:180]}"
        if not result.sources:
            return result.text
        lines = [result.text, "", "출처"]
        for r in result.sources:
            item = r.item
            where = item.destination or STATUS_LABELS.get(item.status, item.status.value)
            summary = item.summary or one_line(item.text or item.raw_text)
            lines.append(
                f"[{r.rank}] {where} · {item.created_at:%Y-%m-%d} · {one_line(summary, 40)} ({item.id[-4:]})"
            )
        return "\n".join(lines)

    # ---- 버튼 ----
    def act(
        self, user_id: int | None, action: str, item_id: str, key: str | None = None
    ) -> ActionOutcome | None:
        """버튼(또는 메뉴) 하나를 처리한다. 주인이 아니면 None (아무 답도 하지 않는다).

        key는 목적지 이름의 dest_key다 (action이 route일 때).
        """
        if not self.accept(user_id, "버튼"):
            return None
        item = self.hub.get(item_id) if ITEM_ID.match(item_id or "") else None
        if item is None or action not in ACTIONS:
            return ActionOutcome(False, UNKNOWN_BUTTON)

        if action == ROUTE:
            by_key = {dest_key(d.name): d.name for d in self.destinations}
            name = by_key.get(key or "")
            if name is None:
                return ActionOutcome(False, UNKNOWN_DEST)
            try:
                item = self.hub.route(item.id, name)
            except AlaseoError as exc:
                return ActionOutcome(False, str(exc)[:180])
            return ActionOutcome(
                True,
                f"→ {name}",
                self.item_text(item, manual=True),
                self.choices(item),
                item,
            )
        if action == MORE:
            return ActionOutcome(True, None, None, self.choices(item, expanded=True), item)
        if action == LATER:
            summary = item.summary or one_line(item.text or item.raw_text)
            return ActionOutcome(
                True, "inbox에 남겨 둡니다.", f"나중에: inbox에 남겨 둠\n{summary}"
            )
        return ActionOutcome(True, None, None, self.choices(item), item)  # 취소: 원래 버튼으로

    # ---- 파일 ----
    @property
    def max_file_mb(self) -> float:
        return self.max_file_bytes / 1024 / 1024

    def too_big(self, size: int | None) -> str | None:
        """크기가 한도를 넘으면 알릴 글, 괜찮으면 None (크기를 모르면 받아 보고 다시 확인)."""
        if (size or 0) > self.max_file_bytes:
            return f"파일이 너무 큽니다 (최대 {self.max_file_mb:g}MB). 저장하지 않았습니다."
        return None

    def save_file(
        self, data: bytes, *, filename: str, kind: str, caption: str | None = None
    ) -> tuple[Item | None, ChatReply]:
        """원본을 vault의 files/<입력>/에 그대로 저장하고 "추출 대기"로 둔다."""
        too_big = self.too_big(len(data))
        if too_big:
            return None, ChatReply(too_big)
        item = self.hub.save_file(data, filename=filename, kind=kind, caption=caption)
        if item.status == Status.BLOCKED:
            return item, self.reply_for(item)
        return item, ChatReply(
            f"저장했습니다 ({kind}, {len(data) / 1024:.0f}KB). 글 뽑기와 정리는 다음 단계에서 합니다."
        )
