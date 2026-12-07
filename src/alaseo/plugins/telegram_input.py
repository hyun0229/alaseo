"""텔레그램 봇 입력. `alaseo serve`가 돌린다.

설치: `uv sync --extra telegram` (HTTP 라이브러리 httpx2). 봇 프레임워크는 쓰지 않고 Bot API를 직접 부른다.

- **긴 폴링(getUpdates)**: 봇이 텔레그램 서버에 "새 메시지 있어?"를 길게(기본 30초) 물어본다.
  밖에서 들어오는 주소(웹훅)를 열지 않아도 된다. 서버는 밖으로 나가는 연결만 쓴다.
- **어디까지 읽었는지(offset)**: DB에 남긴다. 다시 켜도 같은 메시지를 두 번 처리하지 않는다.
  메시지를 처리하기 **전에** 남긴다: 처리 중 꺼지면 그 메시지 하나는 놓칠 수 있지만, 두 번 저장되지는 않는다.
- **주인만**: `alaseo telegram pair`로 연결한 계정의 메시지만 받는다. 다른 계정은 답하지 않고 무시한다
  (기록에는 계정 id만). 연결 전에는 맞는 `/pair 코드` 말고는 아무에게도 답하지 않는다.
- **공통 대화 층**: 주인 확인·연결, 답 글, 버튼 고르기·확인, 파일 저장, /inbox는 core.chat.ChatCore가 한다
  (디스코드 봇과 같이 씀). 여기서는 텔레그램 모양(업데이트, 인라인 버튼, getFile)으로 옮기기만 한다.
- **글**: core의 throw로 던진다 (비밀값 검사 → 판단 → 보내기). 결과를 답하고 버튼을 붙인다.
  확인 필요면 [후보1] [후보2] / [다른 곳 ▾] [나중에]. 버튼을 누르면 직접 보낸 것(정답 라벨)으로 기록된다.
- **버튼 값은 믿지 않는다**: 누른 사람이 주인인지, 자료 id가 있는지, 목적지가 설정에 있는지 확인한다.
  목적지는 이름 대신 이름의 짧은 해시로 담는다 (버튼 값은 64바이트까지라서).
- **사진·문서·음성**: 원본을 vault의 files/telegram/에 그대로 저장하고 "추출 대기"로 둔다.
  글 뽑기는 다음 단계에서 한다. 크기 한도는 설정 telegram.max_file_mb (Bot API 내려받기 한도 20MB).
- **네트워크 오류**: 잠깐 쉬었다가(1, 2, 4 ... 최대 60초) 다시 시도한다. 루프는 멈추지 않는다.
  토큰이 거부되면(401) 더 해 봐야 소용없으므로 멈추고 알린다.
- **토큰**: 요청 주소 안에 들어간다. 그래서 HTTP 라이브러리의 요청 로그를 끄고, 오류 메시지에
  주소를 넣지 않는다. 토큰은 키 파일에서 실행 중에 읽기만 한다.
- 메시지 글은 남이 쓴 글일 수 있다(전달된 메시지 등). core의 분류기가 데이터로만 다룬다.
"""

import importlib.util
import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from alaseo.core import chat
from alaseo.core.chat import ChatCore, ChatReply, Choices, dest_key
from alaseo.core.errors import AlaseoError, ConfigError
from alaseo.spec import Hub, PluginContext

log = logging.getLogger("alaseo.telegram")

INSTALL_HINT = "설치: uv sync --extra telegram  (또는 pip install 'alaseo[telegram]')"
NAME = "telegram"
COMMANDS = [
    ("inbox", "확인이 필요한 자료 보기"),
    ("ask", "물어보기: /ask 질문 (내 메모로 답함)"),
    ("find", "찾기: /find 찾을 말"),
    ("help", "쓰는 법"),
]
HELP = (
    "글을 보내면 알아서 정리합니다. 사진·문서·음성은 원본을 저장해 두고 나중에 처리합니다.\n"
    "/ask 질문 (또는 /물어 질문): 내 메모를 찾아서 출처와 함께 답하기\n"
    "/find 찾을 말 (또는 /찾기 찾을 말): 메모 목록 찾기\n"
    "/inbox 확인이 필요한 자료\n/help 이 안내\n\n"
    "비밀번호·API 키는 보내지 마세요. 보내면 저장하지 않고 막지만 텔레그램 서버에는 남습니다."
)


class TelegramSettings(BaseModel):
    """설정의 `telegram:` 칸."""

    model_config = ConfigDict(extra="forbid")

    key_name: str = "telegram"
    max_file_mb: float = Field(default=20, gt=0, le=20, description="Bot API 내려받기 한도 20MB")
    poll_timeout: int = Field(default=30, ge=0, le=50, description="긴 폴링 대기 시간(초)")
    retry_base_seconds: float = Field(default=1.0, gt=0)
    retry_max_seconds: float = Field(default=60.0, gt=0)
    max_inbox: int = Field(default=10, ge=1, le=50, description="/inbox에 보여 줄 최대 개수")
    api_base: str = Field(default="https://api.telegram.org", description="Bot API 주소")

    @property
    def max_file_bytes(self) -> int:
        return int(self.max_file_mb * 1024 * 1024)


def load_settings(ctx: PluginContext) -> TelegramSettings:
    try:
        return TelegramSettings.model_validate(ctx.config.plugin_settings(NAME))
    except ValidationError as exc:
        raise ConfigError(f"설정 telegram: 내용이 잘못됐습니다\n{exc}") from exc


class TelegramError(AlaseoError):
    """Bot API 호출 실패. 메시지에 요청 주소(토큰 포함)를 넣지 않는다."""

    def __init__(self, message: str, *, retry_after: float | None = None, fatal: bool = False):
        super().__init__(message)
        self.retry_after = retry_after
        self.fatal = fatal


class BotAPI:
    """Bot API를 부르는 얇은 층. 테스트에서는 가짜 HTTP 클라이언트(MockTransport)를 넣는다."""

    def __init__(self, token: str, settings: TelegramSettings, http_client: Any = None):
        import httpx2

        self._httpx = httpx2
        self._base = f"{settings.api_base.rstrip('/')}/bot{token}"
        self._file_base = f"{settings.api_base.rstrip('/')}/file/bot{token}"
        self._client = http_client or httpx2.Client(timeout=settings.poll_timeout + 15)
        self._settings = settings

    def close(self) -> None:
        self._client.close()

    def call(self, method: str, **params: Any) -> Any:
        payload = {k: v for k, v in params.items() if v is not None}
        timeout = self._settings.poll_timeout + 15 if method == "getUpdates" else 30
        try:
            response = self._client.post(f"{self._base}/{method}", json=payload, timeout=timeout)
        except self._httpx.TransportError as exc:  # 연결 실패, 시간 초과 ...
            raise TelegramError(f"{method}: 연결 실패 ({type(exc).__name__})") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("ok"):
            return body.get("result")
        code = body.get("error_code", response.status_code)
        description = str(body.get("description", ""))[:200]
        retry_after = (body.get("parameters") or {}).get("retry_after")
        if code in (401, 404):
            raise TelegramError(
                f"{method}: 토큰이 거부됐습니다 ({code}). `secret test {self._settings.key_name}`로"
                " 확인하세요.",
                fatal=True,
            )
        raise TelegramError(f"{method}: 오류 {code} {description}", retry_after=retry_after)

    def download(self, file_path: str, max_bytes: int) -> bytes:
        """getFile이 준 file_path의 파일을 내려받는다. max_bytes를 넘으면 멈춘다."""
        if not re.fullmatch(r"[\w./-]+", file_path) or ".." in file_path:
            raise TelegramError("파일 경로가 이상합니다")
        chunks, size = [], 0
        try:
            with self._client.stream("GET", f"{self._file_base}/{file_path}", timeout=60) as r:
                if r.status_code != 200:
                    raise TelegramError(f"파일 내려받기 오류 {r.status_code}")
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise TelegramError("파일이 한도보다 큽니다")
                    chunks.append(chunk)
        except self._httpx.TransportError as exc:
            raise TelegramError(f"파일 내려받기: 연결 실패 ({type(exc).__name__})") from None
        return b"".join(chunks)


def keyboard(choices: Choices | None, item_id: str | None) -> dict | None:
    """공통 층의 Choices를 텔레그램 인라인 버튼으로 그린다. 버튼 값: 동작|자료 id|목적지 열쇠."""
    if choices is None or item_id is None:
        return None

    def button(text: str, data: str) -> dict:
        return {"text": text, "callback_data": data}

    def route(name: str) -> dict:
        return button(name, f"r|{item_id}|{dest_key(name)}")

    tops = [route(n) for n in choices.top]
    if choices.cancel:  # 펼친 상태: 목적지를 두 개씩, 맨 아래 [취소]
        rows = [tops[i : i + 2] for i in range(0, len(tops), 2)]
        rows.append([button("취소", f"c|{item_id}")])
        return {"inline_keyboard": rows}
    rows = [tops] if tops else []
    last = []
    if choices.menu:
        last.append(button(choices.menu_label, f"m|{item_id}"))
    if choices.later:
        last.append(button("나중에", f"l|{item_id}"))
    if last:
        rows.append(last)
    return {"inline_keyboard": rows}


_ACTION_CODES = {"r": chat.ROUTE, "m": chat.MORE, "l": chat.LATER, "c": chat.CANCEL}


class TelegramBot:
    """업데이트 하나하나를 텔레그램 모양에서 공통 층(ChatCore)으로 옮기고, 답을 다시 텔레그램 모양으로 보낸다."""

    def __init__(self, api: BotAPI, hub: Hub, settings: TelegramSettings):
        self.api = api
        self.hub = hub
        self.settings = settings
        self.chat = ChatCore(
            hub,
            name=NAME,
            platform="텔레그램",
            help_text=HELP,
            max_file_bytes=settings.max_file_bytes,
            max_inbox=settings.max_inbox,
        )

    # ---- 시작, 폴링 ----
    def start(self) -> None:
        me = self.api.call("getMe") or {}
        log.info("텔레그램 봇 @%s 시작", me.get("username", "?"))
        self.api.call(
            "setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS]
        )
        if self.hub.owner_id() is None:
            log.warning("아직 주인이 연결되지 않았습니다. `alaseo telegram pair`로 연결하세요.")

    def poll_once(self) -> int:
        """getUpdates를 한 번 부르고 받은 것을 처리한다. 처리한 수를 돌려준다."""
        offset = self.hub.state_get("offset")
        updates = self.api.call(
            "getUpdates",
            offset=offset,
            timeout=self.settings.poll_timeout,
            allowed_updates=["message", "callback_query"],
        )
        for update in updates or []:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                # 처리하기 전에 남긴다: 두 번 저장되는 것보다 답 하나를 놓치는 편이 낫다
                self.hub.state_set("offset", update_id + 1)
            try:
                self.handle(update)
            except TelegramError as exc:
                log.warning("업데이트 %s 답하기 실패: %s", update_id, exc)
            except Exception as exc:  # 메시지 하나 때문에 봇 전체가 멈추지 않게
                log.error("업데이트 %s 처리 중 오류: %s", update_id, type(exc).__name__)
        return len(updates or [])

    # ---- 누가 보냈나 ----
    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._on_callback(update["callback_query"])
            return
        message = update.get("message")
        if not isinstance(message, dict):
            return
        user_id = (message.get("from") or {}).get("id")
        chat_ = message.get("chat") or {}
        if not isinstance(user_id, int) or chat_.get("type") != "private":
            return  # 그룹·채널은 받지 않는다
        text = message.get("text") or ""

        if text.startswith("/pair"):
            parts = text.split(maxsplit=1)
            answer = self.chat.pair(user_id, parts[1] if len(parts) > 1 else "")
            if answer:
                self._send(chat_["id"], answer)
            return
        if not self.chat.accept(user_id):
            return
        self._on_owner_message(message)

    # ---- 주인의 메시지 ----
    def _on_owner_message(self, message: dict) -> None:
        chat_id = message["chat"]["id"]
        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            self._on_command(chat_id, text)
            return
        if text:
            _, reply = self.chat.throw(text)
            self._reply(chat_id, reply)
            return
        for field_name, handler in (
            ("photo", self._on_photo),
            ("document", self._on_document),
            ("voice", self._on_voice),
        ):
            if message.get(field_name):
                handler(chat_id, message)
                return
        self._send(chat_id, chat.UNSUPPORTED)

    def _on_command(self, chat_id: int, text: str) -> None:
        command, *rest = text.split(maxsplit=1)
        command = command.split("@", 1)[0].lower()
        rest = rest[0] if rest else ""
        if command in ("/start", "/help"):
            self._send(chat_id, HELP)
        elif command == "/inbox":
            for reply in self.chat.inbox():
                self._reply(chat_id, reply)
        elif command in ("/find", "/찾기"):
            self._send(chat_id, self.chat.find(rest))
        elif command in ("/ask", "/물어", "/질문"):
            self._send(chat_id, self.chat.ask(rest))
        else:
            self._send(chat_id, "모르는 명령입니다. /help")

    def _reply(self, chat_id: int, reply: ChatReply) -> None:
        self._send(chat_id, reply.text, keyboard(reply.choices, reply.item_id))

    # ---- 버튼 ----
    def _on_callback(self, query: dict) -> None:
        user_id = (query.get("from") or {}).get("id")
        if not self.chat.accept(user_id, "버튼"):
            return
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        parts = str(query.get("data") or "").split("|")
        action = _ACTION_CODES.get(parts[0], "")
        item_id = parts[1] if len(parts) > 1 else ""
        key = parts[2] if len(parts) == 3 else None
        if chat_id is None:
            self._answer(query, chat.UNKNOWN_BUTTON)
            return
        outcome = self.chat.act(user_id, action, item_id, key)
        if outcome is None:
            return
        self._answer(query, outcome.notice)
        if not outcome.ok:
            return
        markup = keyboard(outcome.choices, item_id)
        if outcome.text is None:
            self._edit_markup(chat_id, message_id, markup)
        else:
            self._edit(chat_id, message_id, outcome.text, markup)

    # ---- 파일 ----
    def _on_photo(self, chat_id: int, message: dict) -> None:
        photo = message["photo"][-1]  # 가장 큰 크기
        name = f"photo-{photo.get('file_unique_id', 'image')}.jpg"
        self._save_file(chat_id, photo, name, "image", message.get("caption"))

    def _on_document(self, chat_id: int, message: dict) -> None:
        doc = message["document"]
        kind = chat.file_kind(doc.get("mime_type"))
        kind = "document" if kind == "audio" else kind  # 문서로 보낸 소리 파일은 문서로 둔다
        name = doc.get("file_name") or f"document-{doc.get('file_unique_id', 'file')}"
        self._save_file(chat_id, doc, name, kind, message.get("caption"))

    def _on_voice(self, chat_id: int, message: dict) -> None:
        voice = message["voice"]
        name = f"voice-{voice.get('file_unique_id', 'audio')}.ogg"
        self._save_file(chat_id, voice, name, "audio", message.get("caption"))

    def _save_file(
        self, chat_id: int, meta: dict, filename: str, kind: str, caption: str | None
    ) -> None:
        too_big = self.chat.too_big(meta.get("file_size"))
        if too_big:
            self._send(chat_id, too_big)
            return
        info = self.api.call("getFile", file_id=meta.get("file_id")) or {}
        if not info.get("file_path"):
            self._send(chat_id, chat.FILE_FAILED)
            return
        too_big = self.chat.too_big(info.get("file_size"))
        if too_big:
            self._send(chat_id, too_big)
            return
        try:
            data = self.api.download(info["file_path"], self.chat.max_file_bytes)
        except TelegramError as exc:
            log.warning("파일 내려받기 실패: %s", exc)
            self._send(chat_id, chat.FILE_FAILED)
            return
        _, reply = self.chat.save_file(data, filename=filename, kind=kind, caption=caption)
        self._reply(chat_id, reply)

    # ---- Bot API 호출 ----
    def _send(self, chat_id: int, text: str, keyboard: dict | None = None) -> None:
        self.api.call("sendMessage", chat_id=chat_id, text=text[:4000], reply_markup=keyboard)

    def _edit(self, chat_id: int, message_id: int, text: str, keyboard: dict | None) -> None:
        self.api.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=text[:4000],
            reply_markup=keyboard,
        )

    def _edit_markup(self, chat_id: int, message_id: int, keyboard: dict) -> None:
        self.api.call(
            "editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup=keyboard
        )

    def _answer(self, query: dict, text: str | None = None) -> None:
        self.api.call("answerCallbackQuery", callback_query_id=query.get("id"), text=text)


def quiet_http_logs() -> None:
    """HTTP 라이브러리는 INFO에 요청 주소를 남긴다. 주소에 토큰이 있으므로 끈다."""
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)


class TelegramInput:
    name = NAME

    def __init__(self, http_client: Any = None, wait: Callable[[float], None] | None = None):
        # 테스트에서 가짜 HTTP 클라이언트와 "쉬기" 함수를 넣으려고 둔다. 평소엔 None.
        self.http_client = http_client
        self.wait = wait

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        if importlib.util.find_spec("httpx2") is None:
            return f"httpx2 패키지가 없습니다. {INSTALL_HINT}"
        key_name = load_settings(ctx).key_name
        if not ctx.has_secret(key_name):
            return f"봇 토큰 '{key_name}'이 없습니다. SSH에서 `secret set {key_name}`으로 넣으세요"
        return None

    def run(self, hub: Hub, ctx: PluginContext, stop: threading.Event) -> None:
        quiet_http_logs()
        settings = load_settings(ctx)
        api = BotAPI(ctx.read_secret(settings.key_name), settings, self.http_client)
        bot = TelegramBot(api, hub, settings)
        wait = self.wait or stop.wait
        failures, started = 0, False
        try:
            while not stop.is_set():
                try:
                    if not started:
                        bot.start()
                        started = True
                    bot.poll_once()
                    failures = 0
                except TelegramError as exc:
                    if exc.fatal:
                        log.error("텔레그램 봇을 멈춥니다: %s", exc)
                        return
                    failures += 1
                    delay = exc.retry_after or min(
                        settings.retry_base_seconds * 2 ** (failures - 1),
                        settings.retry_max_seconds,
                    )
                    log.warning("텔레그램 연결 문제 (%s). %.0f초 뒤 다시 시도합니다.", exc, delay)
                    wait(delay)
        finally:
            if self.http_client is None:
                api.close()
