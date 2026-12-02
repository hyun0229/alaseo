"""공통 대화 층(ChatCore). 플랫폼 없이 hub만으로 확인한다. LLM은 가짜 공급자다."""

from alaseo.core import chat, pairing
from alaseo.core.chat import ChatCore, Choices, dest_key
from alaseo.core.hub import AlaseoHub
from alaseo.core.models import EventType, Status
from alaseo.core.pipeline import Alaseo

OWNER, STRANGER = 7, 8


def _core(alaseo: Alaseo, **kw) -> ChatCore:
    kw.setdefault("max_file_bytes", 1000)
    return ChatCore(
        AlaseoHub(alaseo, "testchat"), name="testchat", platform="테스트", help_text="도움말", **kw
    )


def _pair(alaseo: Alaseo, user: int = OWNER) -> None:
    code, _ = pairing.start_pairing(alaseo.db, "testchat")
    assert pairing.claim(alaseo.db, "testchat", code, user)


def test_pair_and_owner_check(alaseo: Alaseo):
    core = _core(alaseo)
    assert not core.is_owner(OWNER) and not core.accept(OWNER)
    assert core.pair(STRANGER, "WRONG-CODE") is None  # 틀리면 답하지 않는다
    code, _ = pairing.start_pairing(alaseo.db, "testchat")
    answer = core.pair(OWNER, f"  {code.lower()} ")
    assert answer.startswith(chat.PAIRED) and answer.endswith("도움말")
    assert core.pair(OWNER, "아무거나") == chat.ALREADY_PAIRED
    assert core.pair(STRANGER, code) is None  # 같은 코드는 다시 못 쓴다
    assert core.accept(OWNER) and not core.accept(STRANGER) and not core.accept(None)


def test_reply_text_and_choices(alaseo: Alaseo, fake_llm):
    core = _core(alaseo)
    names = tuple(d.name for d in alaseo.config.destinations)
    fake_llm.answer |= {"kind": "약속", "value": "보통"}
    item, reply = core.throw("오늘 밤 롤드컵 약속")
    assert reply.text == "→ 일정·할 일 (0.93) · 약속 · 보통\n오늘 밤 롤드컵 시청 약속"
    assert reply.item_id == item.id
    assert reply.choices == Choices(menu=names, menu_label="다른 곳으로 ▾")

    fake_llm.answer |= {"destination": "학원", "runner_up": "없는곳", "confidence": 0.5}
    item, reply = core.throw("애매한 메모")
    assert reply.text.startswith("확인 필요: 학원 (0.50)") and reply.text.endswith(
        "어디로 보낼까요?"
    )
    # 설정에 없는 2순위는 버튼으로 만들지 않는다
    assert reply.choices == Choices(top=("학원",), menu=names, menu_label="다른 곳 ▾", later=True)
    assert core.choices(item, expanded=True) == Choices(top=names, cancel=True)


def test_blocked_reply_has_no_choices(alaseo: Alaseo, fake_llm):
    core = _core(alaseo)
    item, reply = core.throw("password: hunter22")
    assert item.status == Status.BLOCKED and reply.choices is None
    assert "테스트에서 지우는 것을 권합니다" in reply.text and "hunter22" not in reply.text
    assert "보낸 메시지는 지웠습니다" in core.blocked_text(item, deleted=True)
    assert fake_llm.calls == []


def test_act_validates_everything(alaseo: Alaseo, fake_llm):
    core = _core(alaseo)
    _pair(alaseo)
    fake_llm.answer |= {"confidence": 0.3}
    item, _ = core.throw("애매한 메모")

    assert core.act(STRANGER, chat.ROUTE, item.id, dest_key("학원")) is None  # 주인 아님: 조용히
    bad = [
        (chat.ROUTE, "../../etc", dest_key("학원"), chat.UNKNOWN_BUTTON),
        (chat.ROUTE, "20990101-000000-ffff", dest_key("학원"), chat.UNKNOWN_BUTTON),
        ("explode", item.id, None, chat.UNKNOWN_BUTTON),
        (chat.ROUTE, item.id, "deadbeef", chat.UNKNOWN_DEST),
        (chat.ROUTE, item.id, None, chat.UNKNOWN_DEST),
    ]
    for action, item_id, key, notice in bad:
        outcome = core.act(OWNER, action, item_id, key)
        assert outcome is not None and not outcome.ok and outcome.notice == notice
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW

    more = core.act(OWNER, chat.MORE, item.id)
    assert more.ok and more.text is None and more.choices.cancel
    later = core.act(OWNER, chat.LATER, item.id)
    assert later.text.startswith("나중에") and later.choices is None
    cancel = core.act(OWNER, chat.CANCEL, item.id)
    assert cancel.text is None and cancel.choices.later

    routed = core.act(OWNER, chat.ROUTE, item.id, dest_key("회사"))
    assert routed.ok and routed.notice == "→ 회사"
    assert routed.text.startswith("→ 회사 (직접 고름)")
    assert alaseo.get(item.id).destination == "회사"
    assert alaseo.history(item.id)[-1].type == EventType.MANUAL_ROUTE


def test_inbox_list_and_limit(alaseo: Alaseo, fake_llm):
    core = _core(alaseo, max_inbox=2)
    assert [r.text for r in core.inbox()] == [chat.NO_ITEMS]
    fake_llm.answer |= {"confidence": 0.3}
    for n in range(3):
        core.throw(f"애매한 메모 {n}")
    head, *items = core.inbox()
    assert head.text == "확인할 자료 3개 (처음 2개)" and head.choices is None
    assert len(items) == 2 and all(r.choices and r.item_id for r in items)
    assert core.find("") == chat.FIND_USAGE
    assert core.find("면접") == chat.FIND_NONE
    found = core.find("애매한 메모")
    assert found.startswith("'애매한 메모' 찾은 것 3개") and "1. 확인 필요 · " in found


def test_file_flow(alaseo: Alaseo):
    core = _core(alaseo, max_file_bytes=10)
    assert core.too_big(None) is None and core.too_big(10) is None
    assert "너무 큽니다" in core.too_big(11)
    item, reply = core.save_file(b"x" * 11, filename="a.bin", kind="document")
    assert item is None and "너무 큽니다" in reply.text  # 크기를 몰랐던 것도 받은 뒤 다시 확인
    item, reply = core.save_file(b"%PDF", filename="../a.pdf", kind="pdf", caption="강의")
    assert item.status == Status.PENDING_EXTRACTION and item.hint == "강의"
    assert item.original_path.startswith("files/testchat/") and reply.text.startswith(
        "저장했습니다"
    )
    item, reply = core.save_file(b"img", filename="a.jpg", kind="image", caption="password: x1y2z3")
    assert item.status == Status.BLOCKED and reply.text.startswith("막음")


def test_file_kind():
    assert chat.file_kind("application/pdf") == "pdf"
    assert chat.file_kind("image/png") == "image"
    assert chat.file_kind("audio/ogg; codecs=opus") == "audio"
    assert chat.file_kind(None) == chat.file_kind("application/zip") == "document"
