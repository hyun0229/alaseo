"""텔레그램 봇 입력. 진짜 텔레그램 대신 가짜 Bot API(httpx2.MockTransport)로 확인한다.

네트워크를 쓰지 않는다. 토큰도 지어낸 값이다. LLM은 가짜 공급자다.
"""

import json
import logging
import threading
from datetime import timedelta

import pytest

from alaseo.core import pairing
from alaseo.core.hub import AlaseoHub
from alaseo.core.models import EventType, Status
from alaseo.core.pipeline import Alaseo

httpx2 = pytest.importorskip("httpx2")

from alaseo.plugins.telegram_input import (  # noqa: E402
    BotAPI,
    TelegramBot,
    TelegramInput,
    TelegramSettings,
    dest_key,
)

TOKEN = "123456789:FAKE-test-token-not-real_abcdefgh"
OWNER, STRANGER = 1001, 2002


class FakeTelegram:
    """Bot API 흉내. 받은 호출을 기록하고, 넣어 둔 업데이트를 돌려준다."""

    def __init__(self):
        self.updates: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, tuple[dict, bytes]] = {}
        self.fail_next = 0  # 이만큼 연결 실패를 흉내 낸다
        self.status_next: int | None = None
        self.after_get_updates = None  # getUpdates 뒤에 부를 함수 (루프 멈추기 등)
        self._message_id = 100

    def client(self) -> "httpx2.Client":
        return httpx2.Client(transport=httpx2.MockTransport(self.handler))

    def handler(self, request: "httpx2.Request") -> "httpx2.Response":
        path = request.url.path
        assert TOKEN in path  # 토큰은 주소에만 들어간다
        if path.startswith("/file/"):
            file_path = path.split(TOKEN + "/", 1)[1]
            data = next(d for meta, d in self.files.values() if meta["file_path"] == file_path)
            return httpx2.Response(200, content=data)
        method = path.rsplit("/", 1)[1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if self.fail_next:
            self.fail_next -= 1
            raise httpx2.ConnectError("연결 실패 흉내")
        if self.status_next is not None:
            status, self.status_next = self.status_next, None
            return httpx2.Response(
                status, json={"ok": False, "error_code": status, "description": "Unauthorized"}
            )
        result: object = True
        if method == "getMe":
            result = {"id": 1, "is_bot": True, "username": "alaseo_test_bot"}
        elif method == "getUpdates":
            offset = body.get("offset") or 0
            result = [u for u in self.updates if u["update_id"] >= offset]
            if self.after_get_updates:
                self.after_get_updates()
        elif method == "getFile":
            meta, _ = self.files[body["file_id"]]
            result = meta
        elif method == "sendMessage":
            self._message_id += 1
            result = {"message_id": self._message_id}
        return httpx2.Response(200, json={"ok": True, "result": result})

    # ---- 업데이트 만들기 ----
    def message(self, user: int, text: str | None = None, **extra) -> dict:
        update_id = len(self.updates) + 1
        msg = {
            "message_id": update_id,
            "from": {"id": user, "is_bot": False},
            "chat": {"id": user, "type": "private"},
            **extra,
        }
        if text is not None:
            msg["text"] = text
        update = {"update_id": update_id, "message": msg}
        self.updates.append(update)
        return update

    def callback(self, user: int, data: str, message_id: int = 101) -> dict:
        update = {
            "update_id": len(self.updates) + 1,
            "callback_query": {
                "id": f"cb{len(self.updates)}",
                "from": {"id": user},
                "message": {"message_id": message_id, "chat": {"id": user, "type": "private"}},
                "data": data,
            },
        }
        self.updates.append(update)
        return update

    def sent(self, method: str = "sendMessage") -> list[dict]:
        return [body for m, body in self.calls if m == method]


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def bot(alaseo: Alaseo, tg: FakeTelegram, fake_llm) -> TelegramBot:
    settings = TelegramSettings(poll_timeout=0)
    hub = AlaseoHub(alaseo, "telegram")
    return TelegramBot(BotAPI(TOKEN, settings, tg.client()), hub, settings)


def _pair(alaseo: Alaseo, user: int = OWNER) -> None:
    code, _ = pairing.start_pairing(alaseo.db, "telegram")
    assert pairing.claim(alaseo.db, "telegram", code, user)


def _buttons(body: dict) -> list[tuple[str, str]]:
    rows = (body.get("reply_markup") or {}).get("inline_keyboard", [])
    return [(b["text"], b["callback_data"]) for row in rows for b in row]


# ---- 주인 연결 ----
def test_pairing_and_strangers_are_ignored(alaseo: Alaseo, bot: TelegramBot, tg, caplog):
    caplog.set_level(logging.INFO, logger="alaseo.telegram")
    # 연결 전: 아무에게도 답하지 않는다 (틀린 /pair 포함)
    tg.message(STRANGER, "안녕")
    tg.message(STRANGER, "/pair AAAA-BBBB")
    tg.message(STRANGER, "/start")
    bot.poll_once()
    assert tg.sent() == [] and alaseo.inbox() == []

    code, _ = pairing.start_pairing(alaseo.db, "telegram")
    tg.message(OWNER, f"/pair {code.lower()}")  # 대소문자는 상관없다
    bot.poll_once()
    (reply,) = tg.sent()
    assert reply["chat_id"] == OWNER and "연결됐습니다" in reply["text"]
    assert pairing.owner(alaseo.db, "telegram") == OWNER

    # 같은 코드는 다시 못 쓴다. 주인이 아닌 계정의 메시지는 무시하고 저장하지 않는다
    tg.message(STRANGER, f"/pair {code}")
    tg.message(STRANGER, "비밀 메모 내용")
    bot.poll_once()
    assert len(tg.sent()) == 1 and pairing.owner(alaseo.db, "telegram") == OWNER
    assert alaseo.inbox() == [] and alaseo.db.list_by_status(Status.ROUTED) == []
    assert f"user id {STRANGER}" in caplog.text and "비밀 메모 내용" not in caplog.text


def test_pairing_code_expires_and_limits_guesses(alaseo: Alaseo):
    code, expires = pairing.start_pairing(alaseo.db, "telegram")
    assert not pairing.claim(alaseo.db, "telegram", code, OWNER, now=expires + timedelta(seconds=1))
    assert pairing.owner(alaseo.db, "telegram") is None

    code, _ = pairing.start_pairing(alaseo.db, "telegram")
    for _ in range(pairing.MAX_ATTEMPTS):
        assert not pairing.claim(alaseo.db, "telegram", "WRONG-CODE", STRANGER)
    assert not pairing.claim(alaseo.db, "telegram", code, STRANGER)  # 너무 많이 틀려 코드가 없어짐
    assert pairing.pending(alaseo.db, "telegram") is None


def test_group_chats_are_ignored(alaseo: Alaseo, bot: TelegramBot, tg):
    _pair(alaseo)
    update = tg.message(OWNER, "그룹에서 보낸 글")
    update["message"]["chat"] = {"id": -5, "type": "group"}
    bot.poll_once()
    assert tg.sent() == [] and alaseo.inbox() == []


# ---- 글 → 판단 → 답 ----
def test_text_is_thrown_and_reply_shows_decision(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    fake_llm.answer |= {"kind": "약속", "value": "보통"}
    tg.message(OWNER, "오늘 밤 롤드컵 약속")
    bot.poll_once()

    (item,) = alaseo.db.list_by_status(Status.ROUTED)
    assert item.source == "telegram" and item.destination == "일정·할 일"
    (reply,) = tg.sent()
    assert reply["text"] == "→ 일정·할 일 (0.93) · 약속 · 보통\n오늘 밤 롤드컵 시청 약속"
    assert _buttons(reply) == [("다른 곳으로 ▾", f"m|{item.id}")]
    assert "<document>" in fake_llm.calls[0]["user"]  # 텔레그램 글도 데이터로 감싸서 보낸다


def test_needs_review_buttons_and_callback_routing(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    fake_llm.answer |= {"destination": "학원", "runner_up": "회사", "confidence": 0.55}
    tg.message(OWNER, "파이썬 데코레이터 예제")
    bot.poll_once()
    (item,) = alaseo.inbox()
    (reply,) = tg.sent()
    assert reply["text"].startswith("확인 필요: 학원 (0.55)")
    assert _buttons(reply) == [
        ("학원", f"r|{item.id}|{dest_key('학원')}"),
        ("회사", f"r|{item.id}|{dest_key('회사')}"),
        ("다른 곳 ▾", f"m|{item.id}"),
        ("나중에", f"l|{item.id}"),
    ]

    # [다른 곳 ▾] → 모든 목적지 버튼으로 바뀐다
    tg.callback(OWNER, f"m|{item.id}")
    bot.poll_once()
    (markup,) = tg.sent("editMessageReplyMarkup")
    names = [text for text, _ in _buttons(markup)]
    assert names == [d.name for d in alaseo.config.destinations] + ["취소"]

    # [회사] → 직접 보냄 (정답 라벨), 메시지가 결과로 바뀐다
    tg.callback(OWNER, f"r|{item.id}|{dest_key('회사')}")
    bot.poll_once()
    routed = alaseo.get(item.id)
    assert routed.status == Status.ROUTED and routed.destination == "회사"
    label = alaseo.history(item.id)[-1]
    assert label.type == EventType.MANUAL_ROUTE and label.data["agreed_with_model"] is False
    edit = tg.sent("editMessageText")[-1]
    assert edit["text"].startswith("→ 회사 (직접 고름)") and edit["message_id"] == 101
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "→ 회사"

    # 이미 보낸 것도 [다른 곳으로]로 옮길 수 있다
    tg.callback(OWNER, f"r|{item.id}|{dest_key('학원')}")
    bot.poll_once()
    moved = alaseo.get(item.id)
    assert moved.destination == "학원" and moved.note_path.startswith("학원/")
    assert not (alaseo.config.vault_path / routed.note_path).exists()


def test_later_button_keeps_item_in_inbox(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    fake_llm.answer |= {"confidence": 0.3}
    tg.message(OWNER, "애매한 메모")
    bot.poll_once()
    (item,) = alaseo.inbox()
    tg.callback(OWNER, f"l|{item.id}")
    bot.poll_once()
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW
    edit = tg.sent("editMessageText")[-1]
    assert edit["text"].startswith("나중에") and "reply_markup" not in edit


def test_callback_data_is_validated(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    fake_llm.answer |= {"confidence": 0.3}
    tg.message(OWNER, "애매한 메모")
    bot.poll_once()
    (item,) = alaseo.inbox()
    before = len(tg.calls)

    # 주인이 아닌 계정의 버튼: 아무 일도 하지 않고 답하지도 않는다
    tg.callback(STRANGER, f"r|{item.id}|{dest_key('학원')}")
    bot.poll_once()
    assert [m for m, _ in tg.calls[before:]] == ["getUpdates"]
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW

    bad = [
        f"r|{item.id}|deadbeef",  # 설정에 없는 목적지
        f"r|{item.id}",  # 목적지 없음
        "r|20990101-000000-ffff|" + dest_key("학원"),  # 없는 자료
        "r|../../etc|" + dest_key("학원"),  # 이상한 id
        f"x|{item.id}",  # 모르는 동작
        "",
    ]
    for data in bad:
        tg.callback(OWNER, data)
    bot.poll_once()
    answers = [a["text"] for a in tg.sent("answerCallbackQuery")]
    assert answers == ["설정에 없는 목적지입니다."] * 2 + ["알 수 없는 버튼입니다."] * 4
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW
    assert tg.sent("editMessageText") == []


# ---- 비밀값 ----
def test_secret_is_blocked_and_user_is_told_to_delete(
    alaseo: Alaseo, bot: TelegramBot, tg, fake_llm
):
    _pair(alaseo)
    tg.message(OWNER, "서버 password: hunter22")
    bot.poll_once()
    (reply,) = tg.sent()
    assert reply["text"].startswith("막음") and "labeled_secret" in reply["text"]
    assert "텔레그램에서 지우는 것을 권합니다" in reply["text"] and "hunter22" not in reply["text"]
    assert fake_llm.calls == []  # LLM에 안 갔다
    (blocked,) = alaseo.blocked()
    assert blocked.source == "telegram" and blocked.text == ""
    notes = "".join(p.read_text(encoding="utf-8") for p in alaseo.config.vault_path.rglob("*.md"))
    assert "hunter22" not in notes


# ---- 파일 ----
def test_photo_is_saved_untouched_for_later(alaseo: Alaseo, bot: TelegramBot, tg):
    _pair(alaseo)
    data = b"\xff\xd8\xff fake jpeg bytes"
    tg.files["big-id"] = (
        {"file_id": "big-id", "file_path": "photos/file_7.jpg", "file_size": len(data)},
        data,
    )
    photo = [
        {"file_id": "small-id", "file_unique_id": "s1", "file_size": 10, "width": 90},
        {"file_id": "big-id", "file_unique_id": "b1", "file_size": len(data), "width": 1280},
    ]
    tg.message(OWNER, photo=photo, caption="칠판 사진")
    bot.poll_once()

    (item,) = alaseo.pending_files()
    assert item.kind == "image" and item.hint == "칠판 사진" and item.source == "telegram"
    stored = alaseo.config.vault_path / item.original_path
    assert item.original_path.startswith("files/telegram/") and stored.read_bytes() == data
    assert tg.sent("getFile") == [{"file_id": "big-id"}]  # 가장 큰 크기를 받는다
    assert tg.sent()[-1]["text"].startswith("저장했습니다 (image")
    assert alaseo.history(item.id)[-1].type == EventType.FILE_SAVED


def test_document_kind_and_size_limit(alaseo: Alaseo, bot: TelegramBot, tg):
    _pair(alaseo)
    pdf = b"%PDF-1.7 fake"
    tg.files["doc"] = (
        {"file_id": "doc", "file_path": "documents/file_1.pdf", "file_size": len(pdf)},
        pdf,
    )
    tg.message(OWNER, document={"file_id": "doc", "file_name": "../../강의 자료.pdf",
                                "mime_type": "application/pdf", "file_size": len(pdf)})  # fmt: skip
    big = {"file_id": "huge", "file_name": "big.zip", "file_size": 21 * 1024 * 1024}
    tg.message(OWNER, document=big)
    tg.message(OWNER, sticker={"file_id": "s"})
    bot.poll_once()

    (item,) = alaseo.pending_files()
    assert item.kind == "pdf" and item.original_path.endswith("강의_자료.pdf")
    assert ".." not in item.original_path
    texts = [m["text"] for m in tg.sent()]
    assert "너무 큽니다" in texts[1] and "아직 이 종류는 받지 못합니다" in texts[2]
    assert [b["file_id"] for b in tg.sent("getFile")] == ["doc"]  # 큰 파일은 받지도 않는다


def test_voice_is_saved_as_audio(alaseo: Alaseo, bot: TelegramBot, tg):
    _pair(alaseo)
    tg.files["v"] = ({"file_id": "v", "file_path": "voice/file_3.oga", "file_size": 4}, b"OggS")
    tg.message(OWNER, voice={"file_id": "v", "file_unique_id": "vv", "duration": 2, "file_size": 4})
    bot.poll_once()
    (item,) = alaseo.pending_files()
    assert item.kind == "audio" and item.original_path.endswith(".ogg")


# ---- 명령 ----
def test_commands_inbox_find_help(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    tg.message(OWNER, "/inbox")
    bot.poll_once()
    assert tg.sent()[-1]["text"] == "확인할 자료가 없습니다."

    fake_llm.answer |= {"confidence": 0.3}
    alaseo.throw("애매한 메모 하나")
    alaseo.throw("애매한 메모 둘")
    tg.message(OWNER, "/inbox@alaseo_test_bot")
    tg.message(OWNER, "/찾기 면접")
    tg.message(OWNER, "/find")
    tg.message(OWNER, "/help")
    tg.message(OWNER, "/없는명령")
    bot.poll_once()
    texts = [m["text"] for m in tg.sent()][1:]
    assert texts[0] == "확인할 자료 2개"
    assert texts[1].startswith("확인 필요") and texts[2].startswith("확인 필요")
    assert all(_buttons(m) for m in tg.sent()[2:4])  # 자료마다 버튼
    assert texts[3] == "찾지 못했습니다. 다른 낱말로 해 보세요."  # "/찾기 면접"
    assert texts[4].startswith("찾을 말을 같이 보내세요")  # "/find"만
    assert "/inbox" in texts[5] and texts[6].startswith("모르는 명령")


# ---- 폴링: offset, 다시 켜기, 오류 ----
def test_offset_is_persisted_and_not_reprocessed(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    tg.message(OWNER, "첫 메모")
    tg.message(OWNER, "둘째 메모")
    assert bot.poll_once() == 2
    assert alaseo.db.get_state("telegram.offset") == 3

    # 다시 켠다: 새 봇이 DB의 offset부터 읽어서 같은 메시지를 다시 처리하지 않는다
    settings = TelegramSettings(poll_timeout=0)
    again = TelegramBot(
        BotAPI(TOKEN, settings, tg.client()), AlaseoHub(alaseo, "telegram"), settings
    )
    assert again.poll_once() == 0
    assert tg.sent("getUpdates")[-1]["offset"] == 3
    assert len(fake_llm.calls) == 2


def test_one_bad_update_does_not_stop_the_rest(alaseo: Alaseo, bot: TelegramBot, tg, fake_llm):
    _pair(alaseo)
    tg.updates.append({"update_id": 1, "message": "이상한 모양"})
    tg.message(OWNER, "정상 메모")
    tg.updates[-1]["update_id"] = 2
    fake_llm.error = RuntimeError("예상 못 한 오류")  # 판단 중 버그가 나도
    assert bot.poll_once() == 2
    assert alaseo.db.get_state("telegram.offset") == 3


def _run(alaseo: Alaseo, tg: FakeTelegram, isolated_home, stop: threading.Event, waits: list):
    (isolated_home / "secrets").mkdir(exist_ok=True)
    (isolated_home / "secrets" / "telegram").write_text(TOKEN + "\n")
    alaseo.config.__pydantic_extra__["telegram"] = {"poll_timeout": 0}

    def wait(seconds: float) -> None:
        waits.append(seconds)

    plugin = TelegramInput(http_client=tg.client(), wait=wait)
    plugin.run(AlaseoHub(alaseo, "telegram"), alaseo.ctx, stop)


def test_network_errors_back_off_and_recover(alaseo: Alaseo, tg, isolated_home, fake_llm, caplog):
    caplog.set_level(logging.DEBUG)
    _pair(alaseo)
    tg.message(OWNER, "연결이 돌아온 뒤 메모")
    stop = threading.Event()
    tg.fail_next = 3  # getMe 실패, getMe 실패, getMe 실패 → 그다음 성공
    tg.after_get_updates = stop.set
    waits: list[float] = []
    _run(alaseo, tg, isolated_home, stop, waits)

    assert waits == [1.0, 2.0, 4.0]  # 1, 2, 4초 ... (최대 60초)
    assert [m for m, _ in tg.calls].count("getMe") == 4
    assert len(alaseo.db.list_by_status(Status.ROUTED)) == 1
    assert TOKEN not in caplog.text and TOKEN.split(":")[1] not in caplog.text


def test_rejected_token_stops_the_loop(alaseo: Alaseo, tg, isolated_home, caplog):
    tg.status_next = 401
    waits: list[float] = []
    _run(alaseo, tg, isolated_home, threading.Event(), waits)
    assert waits == [] and "토큰이 거부됐습니다" in caplog.text
    assert TOKEN not in caplog.text


def test_unavailable_without_token(alaseo: Alaseo):
    reason = TelegramInput().unavailable_reason(alaseo.ctx)
    assert "secret set telegram" in reason


# ---- CLI ----
def test_cli_pair_status_unpair(cli):
    cli("init")
    result = cli("telegram", "pair")
    assert result.exit_code == 0, result.output
    assert "/pair " in result.output and "까지" in result.output
    status = cli("telegram", "status").output
    assert "주인: 없음" in status and "대기 중" in status
    assert cli("telegram", "unpair").exit_code == 0
    assert "대기 중" not in cli("telegram", "status").output


def test_cli_serve_needs_inputs_and_token(cli, config_path):
    cli("init")
    nothing = cli("serve")
    assert nothing.exit_code == 1 and "serve: {inputs: [telegram]}" in nothing.output
    no_token = cli("serve", "--input", "telegram")
    assert no_token.exit_code == 1 and "secret set telegram" in no_token.output
    unknown = cli("serve", "--input", "kakaotalk")
    assert unknown.exit_code == 1 and "계속 도는 입력" in unknown.output
