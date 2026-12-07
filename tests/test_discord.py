"""디스코드 봇 입력. 진짜 디스코드 대신 가짜 메시지·상호작용 객체로 확인한다.

네트워크를 쓰지 않는다. 토큰도 지어낸 값이다. LLM은 가짜 공급자다.
"""

import asyncio
import logging
import threading
import types
from typing import Any

import pytest

from alaseo.core import chat, pairing
from alaseo.core.chat import ChatCore, dest_key
from alaseo.core.hub import AlaseoHub
from alaseo.core.models import EventType, Status
from alaseo.core.pipeline import Alaseo

discord = pytest.importorskip("discord")

from alaseo.plugins.discord_input import (  # noqa: E402
    CMD_FIND,
    CMD_HELP,
    CMD_INBOX,
    HELP,
    DiscordBot,
    DiscordInput,
    DiscordSettings,
    HubCaller,
    build_client,
    commands_signature,
)

TOKEN = "MTAxMDEwMTAxMDEwMTAxMDEw.GaBcDe.FAKE_token_not_real_abcdefghijklmn"
OWNER, STRANGER, CHANNEL = 1001, 2002, 555


# ---- 가짜 디스코드 객체 ----
class FakeChannel:
    def __init__(self, cid: int = 9):
        self.id = cid
        self.sent: list[dict] = []

    async def send(self, **kwargs: Any) -> None:
        self.sent.append(kwargs)

    def typing(self) -> Any:
        class _Typing:
            async def __aenter__(self) -> None: ...

            async def __aexit__(self, *exc: Any) -> None: ...

        return _Typing()

    def texts(self) -> list[str]:
        return [m["content"] for m in self.sent]


class FakeAttachment:
    def __init__(
        self, filename: str, data: bytes, content_type: str | None, size: int | None = None
    ):
        self.filename, self.data, self.content_type = filename, data, content_type
        self.size = len(data) if size is None else size
        self.reads = 0

    async def read(self) -> bytes:
        self.reads += 1
        return self.data


class FakeMessage:
    def __init__(self, user: int, content: str = "", *, channel=None, guild=None, attachments=()):
        self.author = types.SimpleNamespace(id=user, bot=False)
        self.content = content
        self.channel = channel or FakeChannel()
        self.guild = guild
        self.attachments = list(attachments)
        self.deleted = False
        self.delete_error: Exception | None = None

    async def delete(self) -> None:
        if self.delete_error:
            raise self.delete_error
        self.deleted = True


class FakeInteraction:
    """슬래시 명령·버튼 상호작용. 받은 응답을 순서대로 기록한다."""

    def __init__(self, user: int, data: dict | None = None, *, channel=None, guild=None):
        self.user = types.SimpleNamespace(id=user)
        self.data = data or {}
        self.channel = channel or FakeChannel()
        self.guild = guild
        self.log: list[tuple[str, dict]] = []
        outer = self

        class _Response:
            async def defer(self, **kwargs: Any) -> None:
                outer.log.append(("defer", kwargs))

        class _Followup:
            async def send(self, **kwargs: Any) -> None:
                outer.log.append(("followup", kwargs))

        self.response, self.followup = _Response(), _Followup()

    async def edit_original_response(self, **kwargs: Any) -> None:
        self.log.append(("edit", kwargs))

    async def delete_original_response(self) -> None:
        self.log.append(("delete", {}))

    def kinds(self) -> list[str]:
        return [k for k, _ in self.log]


async def direct(fn, *args, **kwargs):
    """테스트에서는 hub를 같은 스레드에서 바로 부른다."""
    return fn(*args, **kwargs)


def _bot(alaseo: Alaseo, **settings: Any) -> DiscordBot:
    s = DiscordSettings(**settings)
    core = ChatCore(
        AlaseoHub(alaseo, "discord"),
        name="discord",
        platform="디스코드",
        help_text=HELP,
        max_file_bytes=s.max_file_bytes,
        max_inbox=s.max_inbox,
    )
    return DiscordBot(core, s, direct)


def _pair(alaseo: Alaseo, user: int = OWNER) -> None:
    code, _ = pairing.start_pairing(alaseo.db, "discord")
    assert pairing.claim(alaseo.db, "discord", code, user)


def _components(view: Any) -> list[tuple[str, str, Any]]:
    """view → [(종류, custom_id, 이름 또는 메뉴 항목들)]."""
    out = []
    for c in view.children if view else []:
        if isinstance(c, discord.ui.Select):
            out.append(("select", c.custom_id, [(o.label, o.value) for o in c.options]))
        else:
            out.append(("button", c.custom_id, c.label))
    return out


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---- 주인 연결, 범위 ----
def test_pairing_by_dm_text_and_strangers_ignored(alaseo: Alaseo, caplog):
    caplog.set_level(logging.INFO, logger="alaseo.discord")
    bot = _bot(alaseo)
    ch = FakeChannel()

    async def scenario() -> None:
        await bot.on_message(FakeMessage(STRANGER, "안녕", channel=ch))
        await bot.on_message(FakeMessage(STRANGER, "!pair AAAA-BBBB", channel=ch))
        assert ch.sent == []
        code, _ = pairing.start_pairing(alaseo.db, "discord")
        # 서버 채널에서 글로 쓴 !pair는 받지 않는다 (DM에서만)
        guild = types.SimpleNamespace(id=1)
        await bot.on_message(FakeMessage(OWNER, f"!pair {code}", channel=ch, guild=guild))
        assert pairing.owner(alaseo.db, "discord") is None
        await bot.on_message(FakeMessage(OWNER, f"!pair {code.lower()}", channel=ch))
        await bot.on_message(FakeMessage(STRANGER, "비밀 메모 내용", channel=ch))

    run(scenario())
    (reply,) = ch.texts()
    assert reply.startswith(chat.PAIRED) and "/inbox" in reply
    assert pairing.owner(alaseo.db, "discord") == OWNER
    assert alaseo.inbox() == [] and alaseo.db.list_by_status(Status.ROUTED) == []
    assert f"user id {STRANGER}" in caplog.text and "비밀 메모 내용" not in caplog.text


def test_only_dm_and_configured_channel(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    guild = types.SimpleNamespace(id=1)
    other, mine = FakeChannel(123), FakeChannel(CHANNEL)

    async def scenario(bot: DiscordBot) -> None:
        await bot.on_message(FakeMessage(OWNER, "다른 채널 글", channel=other, guild=guild))
        await bot.on_message(FakeMessage(OWNER, "설정한 채널 글", channel=mine, guild=guild))
        bot_msg = FakeMessage(OWNER, "봇이 쓴 글", channel=mine, guild=guild)
        bot_msg.author.bot = True
        await bot.on_message(bot_msg)

    run(scenario(_bot(alaseo)))  # channel_id 없음: DM만
    assert other.sent == mine.sent == []
    run(scenario(_bot(alaseo, channel_id=CHANNEL)))
    assert other.sent == [] and len(mine.sent) == 1
    assert [i.text for i in alaseo.db.list_by_status(Status.ROUTED)] == ["설정한 채널 글"]


# ---- 글 → 판단 → 답 ----
def test_text_reply_with_buttons_and_menu(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    ch = FakeChannel()
    names = [d.name for d in alaseo.config.destinations]
    fake_llm.answer |= {"kind": "약속", "value": "보통"}
    run(bot.on_message(FakeMessage(OWNER, "오늘 밤 롤드컵 약속", channel=ch)))
    (item,) = alaseo.db.list_by_status(Status.ROUTED)
    assert item.source == "discord"
    (sent,) = ch.sent
    assert sent["content"] == "→ 일정·할 일 (0.93) · 약속 · 보통\n오늘 밤 롤드컵 시청 약속"
    ((kind, cid, options),) = _components(sent["view"])  # 보낸 것: [다른 곳으로] 메뉴만
    assert kind == "select" and cid == f"alaseo:s:{item.id}"
    assert options == [(n, dest_key(n)) for n in names]
    assert sent["view"].is_finished()  # 콜백을 메모리에 붙잡아 두지 않는다

    fake_llm.answer |= {"destination": "학원", "runner_up": "회사", "confidence": 0.55}
    run(bot.on_message(FakeMessage(OWNER, "파이썬 데코레이터 예제", channel=ch)))
    (review,) = alaseo.inbox()
    assert ch.sent[-1]["content"].startswith("확인 필요: 학원 (0.55)")
    assert [(k, c, label) for k, c, label in _components(ch.sent[-1]["view"])][:3] == [
        ("button", f"alaseo:r:{review.id}:{dest_key('학원')}", "학원"),
        ("button", f"alaseo:r:{review.id}:{dest_key('회사')}", "회사"),
        ("button", f"alaseo:l:{review.id}", "나중에"),
    ]
    assert _components(ch.sent[-1]["view"])[3][0] == "select"


# ---- 버튼, 메뉴 ----
def _review_item(alaseo: Alaseo, fake_llm, bot: DiscordBot):
    fake_llm.answer |= {"destination": "학원", "runner_up": "회사", "confidence": 0.55}
    run(bot.on_message(FakeMessage(OWNER, "파이썬 데코레이터 예제")))
    (item,) = alaseo.inbox()
    return item


def test_button_and_select_route(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    item = _review_item(alaseo, fake_llm, bot)

    press = FakeInteraction(OWNER, {"custom_id": f"alaseo:r:{item.id}:{dest_key('회사')}"})
    run(bot.on_component(press))
    assert press.kinds() == ["defer", "edit"]
    edit = press.log[1][1]
    assert edit["content"].startswith("→ 회사 (직접 고름)")
    assert [k for k, _, _ in _components(edit["view"])] == ["select"]
    routed = alaseo.get(item.id)
    assert routed.destination == "회사"
    label = alaseo.history(item.id)[-1]
    assert label.type == EventType.MANUAL_ROUTE and label.data["agreed_with_model"] is False

    # 메뉴에서 다른 곳으로 옮긴다 (이미 보낸 것도)
    pick = FakeInteraction(
        OWNER, {"custom_id": f"alaseo:s:{item.id}", "values": [dest_key("학원")]}
    )
    run(bot.on_component(pick))
    moved = alaseo.get(item.id)
    assert moved.destination == "학원" and moved.note_path.startswith("학원/")
    assert not (alaseo.config.vault_path / routed.note_path).exists()
    assert pick.log[-1][1]["content"].startswith("→ 학원 (직접 고름)")


def test_later_button(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    item = _review_item(alaseo, fake_llm, bot)
    later = FakeInteraction(OWNER, {"custom_id": f"alaseo:l:{item.id}"})
    run(bot.on_component(later))
    edit = later.log[-1][1]
    assert edit["content"].startswith("나중에") and edit["view"] is None
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW


def test_component_values_are_validated(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    item = _review_item(alaseo, fake_llm, bot)

    stranger = FakeInteraction(STRANGER, {"custom_id": f"alaseo:r:{item.id}:{dest_key('학원')}"})
    run(bot.on_component(stranger))
    assert stranger.kinds() == ["defer"]  # 받아만 두고 아무것도 하지 않는다

    other = FakeInteraction(OWNER, {"custom_id": "someone-else:button"})
    run(bot.on_component(other))
    assert other.log == []  # 우리 버튼이 아니면 손대지 않는다

    bad = [
        ({"custom_id": f"alaseo:r:{item.id}:deadbeef"}, chat.UNKNOWN_DEST),
        ({"custom_id": f"alaseo:s:{item.id}", "values": ["deadbeef"]}, chat.UNKNOWN_DEST),
        ({"custom_id": f"alaseo:s:{item.id}", "values": []}, chat.UNKNOWN_DEST),
        ({"custom_id": f"alaseo:r:20990101-000000-ffff:{dest_key('학원')}"}, chat.UNKNOWN_BUTTON),
        ({"custom_id": "alaseo:r:../../etc:x"}, chat.UNKNOWN_BUTTON),
        ({"custom_id": f"alaseo:x:{item.id}"}, chat.UNKNOWN_BUTTON),
        ({"custom_id": "alaseo:"}, chat.UNKNOWN_BUTTON),
    ]
    for data, notice in bad:
        inter = FakeInteraction(OWNER, data)
        run(bot.on_component(inter))
        assert inter.kinds() == ["defer", "followup"], data
        assert inter.log[1][1] == {"content": notice, "ephemeral": True}
    assert alaseo.get(item.id).status == Status.NEEDS_REVIEW


# ---- 비밀값 ----
def test_secret_in_dm_is_blocked_and_user_told_to_delete(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    msg = FakeMessage(OWNER, "서버 password: hunter22")
    run(bot.on_message(msg))
    (text,) = msg.channel.texts()
    assert text.startswith("막음") and "labeled_secret" in text
    assert "디스코드에서 지우는 것을 권합니다" in text and "hunter22" not in text
    assert not msg.deleted and fake_llm.calls == []
    (blocked,) = alaseo.blocked()
    assert blocked.source == "discord" and blocked.text == ""


def test_secret_in_channel_is_deleted_if_allowed(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo, channel_id=CHANNEL)
    guild = types.SimpleNamespace(id=1)
    msg = FakeMessage(OWNER, "password: hunter22", channel=FakeChannel(CHANNEL), guild=guild)
    run(bot.on_message(msg))
    assert msg.deleted and "보낸 메시지는 지웠습니다" in msg.channel.texts()[0]

    # 권한이 없으면 지우지 못했다고 보고 지우라고 권한다
    msg = FakeMessage(OWNER, "password: hunter33", channel=FakeChannel(CHANNEL), guild=guild)
    msg.delete_error = discord.Forbidden(types.SimpleNamespace(status=403, reason="x"), "no")
    run(bot.on_message(msg))
    assert not msg.deleted and "디스코드에서 지우는 것을 권합니다" in msg.channel.texts()[0]


# ---- 첨부 파일 ----
def test_attachments_are_saved_untouched(alaseo: Alaseo):
    _pair(alaseo)
    bot = _bot(alaseo, max_file_mb=1)
    jpg = FakeAttachment("칠판.jpg", b"\xff\xd8\xff fake", "image/jpeg")
    pdf = FakeAttachment("../../강의 자료.pdf", b"%PDF-1.7", "application/pdf")
    voice = FakeAttachment("voice-message.ogg", b"OggS", "audio/ogg")
    huge = FakeAttachment("big.zip", b"", "application/zip", size=2 * 1024 * 1024)
    msg = FakeMessage(OWNER, "칠판 사진", attachments=[jpg, pdf, voice, huge])
    run(bot.on_message(msg))

    items = {i.kind: i for i in alaseo.pending_files()}
    assert set(items) == {"image", "pdf", "audio"}
    assert items["image"].hint == "칠판 사진" and items["image"].source == "discord"
    stored = alaseo.config.vault_path / items["image"].original_path
    assert items["image"].original_path.startswith("files/discord/")
    assert stored.read_bytes() == jpg.data
    assert ".." not in items["pdf"].original_path and items["pdf"].original_path.endswith(".pdf")
    texts = msg.channel.texts()
    assert [t.startswith("저장했습니다") for t in texts] == [True, True, True, False]
    assert "big.zip" in texts[3] and "너무 큽니다" in texts[3]
    assert huge.reads == 0  # 큰 파일은 받지도 않는다


def test_sticker_only_message(alaseo: Alaseo):
    _pair(alaseo)
    msg = FakeMessage(OWNER, "")
    run(_bot(alaseo).on_message(msg))
    assert msg.channel.texts() == [chat.UNSUPPORTED]


# ---- 명령 ----
def test_slash_commands(alaseo: Alaseo, fake_llm):
    _pair(alaseo)
    bot = _bot(alaseo)
    empty = FakeInteraction(OWNER)
    run(bot.slash(empty, CMD_INBOX))
    assert empty.kinds() == ["defer", "edit"] and empty.log[1][1]["content"] == chat.NO_ITEMS

    fake_llm.answer |= {"confidence": 0.3}
    alaseo.throw("애매한 메모 하나")
    alaseo.throw("애매한 메모 둘")
    inbox = FakeInteraction(OWNER)
    run(bot.slash(inbox, CMD_INBOX))
    assert inbox.kinds() == ["defer", "edit", "followup", "followup"]
    assert inbox.log[1][1]["content"] == "확인할 자료 2개"
    assert all(_components(kw["view"]) for k, kw in inbox.log[2:])

    find = FakeInteraction(OWNER)
    run(bot.slash(find, CMD_FIND, "면접"))
    assert find.log[-1][1]["content"] == chat.FIND_NONE
    helped = FakeInteraction(OWNER)
    run(bot.slash(helped, CMD_HELP))
    assert helped.log[-1][1]["content"] == HELP

    # 주인이 아니면 '생각 중'을 지우고 끝. 범위 밖(다른 서버 채널)이면 아예 답하지 않는다
    stranger = FakeInteraction(STRANGER)
    run(bot.slash(stranger, CMD_INBOX))
    assert stranger.kinds() == ["defer", "delete"]
    outside = FakeInteraction(OWNER, guild=types.SimpleNamespace(id=1))
    run(bot.slash(outside, CMD_INBOX))
    assert outside.log == []


def test_slash_pair(alaseo: Alaseo):
    bot = _bot(alaseo)
    wrong = FakeInteraction(STRANGER)
    run(bot.slash_pair(wrong, "AAAA-BBBB"))
    assert wrong.kinds() == ["defer", "delete"]
    code, _ = pairing.start_pairing(alaseo.db, "discord")
    right = FakeInteraction(OWNER)
    run(bot.slash_pair(right, code))
    assert right.log[-1][1]["content"].startswith(chat.PAIRED)
    assert pairing.owner(alaseo.db, "discord") == OWNER


def test_text_commands_in_dm(alaseo: Alaseo):
    _pair(alaseo)
    bot = _bot(alaseo)
    ch = FakeChannel()

    async def scenario() -> None:
        for text in ("!inbox", "!찾기 면접", "!도움말", "/inbox"):
            await bot.on_message(FakeMessage(OWNER, text, channel=ch))

    run(scenario())
    assert ch.texts() == [chat.NO_ITEMS, chat.FIND_NONE, HELP, chat.NO_ITEMS]
    assert alaseo.inbox() == []  # 명령은 던지지 않는다


# ---- 슬래시 명령 등록 ----
def test_korean_command_names_and_sync_only_when_changed(alaseo: Alaseo, monkeypatch):
    bot = _bot(alaseo)

    async def scenario() -> list[int]:
        client = build_client(bot, bot.settings, direct)
        tree = client.alaseo_tree
        names = sorted(c.name for c in tree.get_commands())
        assert names == sorted(["pair", "inbox", "찾기", "질문", "도움말"])
        shape = tree.get_command("찾기").to_dict(tree)
        assert shape["contexts"] == [0, 1] and shape["options"][0]["name"] == "검색어"
        synced: list[int] = []

        async def fake_sync(**_: Any) -> list:
            synced.append(1)
            return []

        monkeypatch.setattr(tree, "sync", fake_sync)
        await client.setup_hook()
        await client.setup_hook()  # 그대로면 다시 등록하지 않는다
        assert alaseo.db.get_state("discord.commands") == commands_signature(tree)
        await client.close()
        return synced

    assert run(scenario()) == [1]


# ---- run: 스레드, 연결, 끄기 ----
class FakeClient:
    """discord.Client 흉내. start에서 할 일을 넣을 수 있다."""

    def __init__(self, on_start):
        self.on_start = on_start
        self.closed = asyncio.Event()

    async def __aenter__(self) -> "FakeClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.closed.set()

    async def start(self, token: str, *, reconnect: bool = True) -> None:
        assert token == TOKEN
        await self.on_start(self)
        await self.closed.wait()

    async def close(self) -> None:
        self.closed.set()

    def is_closed(self) -> bool:
        return self.closed.is_set()


def _setup_run(alaseo: Alaseo, isolated_home) -> None:
    (isolated_home / "secrets").mkdir(exist_ok=True)
    (isolated_home / "secrets" / "discord").write_text(TOKEN + "\n")
    alaseo.config.__pydantic_extra__["discord"] = {"retry_base_seconds": 0.01}


def test_run_uses_hub_on_its_own_thread_and_stops(alaseo: Alaseo, isolated_home, fake_llm):
    _setup_run(alaseo, isolated_home)
    _pair(alaseo)
    stop = threading.Event()
    seen: dict[str, Any] = {}
    channel = FakeChannel()

    def factory(bot: DiscordBot, settings, caller):
        assert isinstance(caller, HubCaller)

        async def on_start(_client) -> None:
            seen["loop_thread"] = threading.current_thread()
            # 디스코드 루프 스레드에서 온 메시지 → hub 일은 run 스레드가 한다 (SQLite가 거기 있음)
            await bot.on_message(FakeMessage(OWNER, "스레드 너머 메모", channel=channel))
            stop.set()

        return FakeClient(on_start)

    DiscordInput(client_factory=factory).run(AlaseoHub(alaseo, "discord"), alaseo.ctx, stop)
    assert seen["loop_thread"] is not threading.current_thread()
    assert [i.text for i in alaseo.db.list_by_status(Status.ROUTED)] == ["스레드 너머 메모"]
    assert channel.texts()[0].startswith("→ 일정·할 일")


def test_run_retries_network_errors_and_stops_on_bad_token(alaseo: Alaseo, isolated_home, caplog):
    caplog.set_level(logging.INFO)
    _setup_run(alaseo, isolated_home)
    stop = threading.Event()
    attempts: list[int] = []

    def factory(bot, settings, caller):
        async def on_start(_client) -> None:
            attempts.append(1)
            if len(attempts) < 3:
                raise OSError("연결 실패 흉내")
            stop.set()

        return FakeClient(on_start)

    DiscordInput(client_factory=factory).run(AlaseoHub(alaseo, "discord"), alaseo.ctx, stop)
    assert len(attempts) == 3 and caplog.text.count("디스코드 연결 문제") == 2

    def bad_token(bot, settings, caller):
        async def on_start(_client) -> None:
            raise discord.LoginFailure("Improper token has been passed.")

        return FakeClient(on_start)

    DiscordInput(client_factory=bad_token).run(
        AlaseoHub(alaseo, "discord"), alaseo.ctx, threading.Event()
    )
    assert "토큰이 거부됐습니다" in caplog.text and TOKEN not in caplog.text

    def no_intent(bot, settings, caller):
        async def on_start(_client) -> None:
            raise discord.PrivilegedIntentsRequired(None)

        return FakeClient(on_start)

    DiscordInput(client_factory=no_intent).run(
        AlaseoHub(alaseo, "discord"), alaseo.ctx, threading.Event()
    )
    assert "MESSAGE CONTENT INTENT" in caplog.text


def test_unavailable_without_token(alaseo: Alaseo):
    assert "secret set discord" in DiscordInput().unavailable_reason(alaseo.ctx)


def test_log_filter_hides_discord_token():
    from alaseo.cli import _RedactTokens

    record = logging.LogRecord("x", logging.INFO, "", 0, "token=%s", (TOKEN,), None)
    _RedactTokens().filter(record)
    assert TOKEN not in record.getMessage() and "<숨김>" in record.getMessage()


# ---- CLI ----
def test_cli_pair_status_unpair(cli):
    cli("init")
    result = cli("discord", "pair")
    assert result.exit_code == 0, result.output
    assert "/pair " in result.output and "!pair " in result.output
    status = cli("discord", "status").output
    assert "주인: 없음" in status and "대기 중" in status and "받는 곳: 봇과의 DM" in status
    assert cli("discord", "unpair").exit_code == 0
    assert "대기 중" not in cli("discord", "status").output


def test_cli_serve_needs_token(cli):
    cli("init")
    no_token = cli("serve", "--input", "discord")
    assert no_token.exit_code == 1 and "secret set discord" in no_token.output
