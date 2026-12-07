"""디스코드 봇 입력. `alaseo serve`가 돌린다.

설치: `uv sync --extra discord` (discord.py, MIT). 말을 주고받는 일은 공통 대화 층(core.chat.ChatCore)이
하고, 여기서는 디스코드 모양(메시지, 버튼, 고르기 메뉴, 첨부 파일, 슬래시 명령)으로 옮기기만 한다.

- **게이트웨이 연결**: 봇이 디스코드 서버에 밖으로 나가는 연결(WebSocket)을 연다. 밖에서 들어오는
  주소를 열지 않는다. 끊기면 discord.py가 다시 잇는다. 처음 연결이 안 되면 1, 2, 4 ... 최대 60초 쉬고 다시 해 본다.
- **어디서 받나**: 봇과의 DM(기본), 그리고 설정 `discord.channel_id`에 적은 비공개 채널 하나.
  다른 서버·채널의 메시지는 보지 않는다.
- **주인만**: `alaseo discord pair` → 10분 안에 `/pair 코드` (또는 DM에 글로 `!pair 코드`).
  다른 계정의 메시지·버튼·명령에는 답하지 않는다 (기록에는 계정 id만).
- **MESSAGE CONTENT INTENT**: DM이 아닌 채널의 글 내용을 읽으려면 개발자 포털에서 켜야 한다.
  꺼져 있으면 연결할 때 거부되고, 봇을 멈추고 알린다.
- **버튼 값은 믿지 않는다**: custom_id(`alaseo:r:<자료 id>:<목적지 열쇠>`)는 누구나 흉내 낼 수 있으므로
  공통 층이 주인인지, 자료가 있는지, 목적지가 설정에 있는지 확인한다. 콜백을 메모리에 두지 않고
  custom_id로 처리하므로 봇을 다시 켜도 예전 메시지의 버튼이 그대로 동작한다.
- **스레드**: hub(SQLite)는 run()을 부른 스레드에서만 쓴다. 디스코드 이벤트 루프는 다른 스레드에서 돌고,
  hub 일은 줄(queue)에 넣어 run 스레드가 하나씩 처리한다. 그래서 LLM 판단 중에도 연결(heartbeat)이 끊기지 않는다.
- **토큰**: 키 파일에서 실행 중에 읽어 discord.py에 넘기기만 한다. 로그·오류에 넣지 않는다.
- 메시지 글은 남이 쓴 글일 수 있다(전달된 메시지 등). core의 분류기가 데이터로만 다룬다.
"""

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from alaseo.core import chat
from alaseo.core.chat import ChatCore, ChatReply, Choices, dest_key
from alaseo.core.errors import ConfigError
from alaseo.spec import Hub, Item, PluginContext, Status

log = logging.getLogger("alaseo.discord")

INSTALL_HINT = "설치: uv sync --extra discord  (또는 pip install 'alaseo[discord]')"
NAME = "discord"
PREFIX = "alaseo"  # 우리 버튼의 custom_id 앞머리

# 슬래시 명령. 디스코드는 대소문자가 없는 글자(한글 등)를 명령 이름에 허락한다.
CMD_PAIR, CMD_FIND, CMD_INBOX, CMD_HELP = "pair", "찾기", "inbox", "도움말"
CMD_ASK = "질문"
HELP = (
    "글을 보내면 알아서 정리합니다. 사진·PDF·음성 같은 첨부 파일은 원본을 저장해 두고 나중에 처리합니다.\n"
    f"/{CMD_ASK} 질문: 내 메모를 찾아서 출처와 함께 답하기\n/{CMD_FIND} 찾을 말: 메모 목록 찾기\n"
    f"/{CMD_INBOX} 확인이 필요한 자료\n/{CMD_HELP} 이 안내\n"
    "(슬래시 명령이 아직 안 보이면 DM에 !질문, !찾기, !inbox, !도움말 로 써도 됩니다)\n\n"
    "비밀번호·API 키는 보내지 마세요. 보내면 저장하지 않고 막지만 디스코드 서버에는 남습니다."
)
_TEXT_COMMANDS = {
    "!inbox": CMD_INBOX,
    "!찾기": CMD_FIND,
    "!질문": CMD_ASK,
    "!ask": CMD_ASK,
    "!find": CMD_FIND,
    "!도움말": CMD_HELP,
    "!help": CMD_HELP,
}
MAX_TOP_BUTTONS = 20  # 한 메시지에 버튼 줄은 5개, 줄마다 5개까지. 마지막 줄은 메뉴 자리
MAX_MENU_OPTIONS = 25  # 고르기 메뉴 하나에 25개까지


class DiscordSettings(BaseModel):
    """설정의 `discord:` 칸."""

    model_config = ConfigDict(extra="forbid")

    key_name: str = "discord"
    channel_id: int | None = Field(
        default=None, description="DM 말고도 받을 비공개 채널 하나의 id (비우면 DM만)"
    )
    max_file_mb: float = Field(
        default=10, gt=0, le=500, description="이보다 큰 첨부 파일은 받지 않는다"
    )
    max_inbox: int = Field(default=10, ge=1, le=50, description="/inbox에 보여 줄 최대 개수")
    sync_commands: bool = Field(
        default=True, description="슬래시 명령이 바뀌었으면 시작할 때 디스코드에 등록한다"
    )
    delete_secret_messages: bool = Field(
        default=True,
        description="채널에서 비밀값이 보이면 그 메시지를 지워 본다 (메시지 관리 권한이 있을 때만)",
    )
    retry_base_seconds: float = Field(default=1.0, gt=0)
    retry_max_seconds: float = Field(default=60.0, gt=0)

    @property
    def max_file_bytes(self) -> int:
        return int(self.max_file_mb * 1024 * 1024)


def load_settings(ctx: PluginContext) -> DiscordSettings:
    try:
        return DiscordSettings.model_validate(ctx.config.plugin_settings(NAME))
    except ValidationError as exc:
        raise ConfigError(f"설정 discord: 내용이 잘못됐습니다\n{exc}") from exc


# ---- hub를 run 스레드에서 쓰게 하는 줄 ----
class HubCaller:
    """디스코드 루프(다른 스레드)가 `await caller(fn, ...)`로 hub 일을 맡기면 run 스레드가 처리한다."""

    def __init__(self) -> None:
        self.jobs: queue.Queue = queue.Queue()

    async def __call__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.jobs.put((fn, args, kwargs, loop, future))
        return await future

    def run_pending(self, timeout: float) -> bool:
        """일 하나를 처리한다 (없으면 timeout만큼 기다린다). 처리했으면 True."""
        try:
            fn, args, kwargs, loop, future = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return False
        try:
            result, error = fn(*args, **kwargs), None
        except Exception as exc:
            result, error = None, exc

        def settle() -> None:
            if future.done():  # 기다리던 쪽이 취소됨 (끄는 중 등)
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)

        with contextlib.suppress(RuntimeError):  # 루프가 이미 닫힘
            loop.call_soon_threadsafe(settle)
        return True


# ---- Choices → 디스코드 버튼·메뉴 ----
def make_view(choices: Choices | None, item_id: str | None) -> Any:
    """공통 층의 Choices를 버튼 + 고르기 메뉴로 그린다. 콜백 없이 custom_id만 둔다."""
    import discord

    if choices is None or item_id is None:
        return None
    view = discord.ui.View(timeout=None)
    for name in choices.top[:MAX_TOP_BUTTONS]:
        view.add_item(
            discord.ui.Button(
                label=name[:80],
                style=discord.ButtonStyle.primary,
                custom_id=f"{PREFIX}:r:{item_id}:{dest_key(name)}",
            )
        )
    if choices.later:
        view.add_item(
            discord.ui.Button(
                label="나중에",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{PREFIX}:l:{item_id}",
            )
        )
    if choices.cancel:
        view.add_item(
            discord.ui.Button(
                label="취소", style=discord.ButtonStyle.secondary, custom_id=f"{PREFIX}:c:{item_id}"
            )
        )
    if choices.menu:
        options = [
            discord.SelectOption(label=name[:100], value=dest_key(name))
            for name in choices.menu[:MAX_MENU_OPTIONS]
        ]
        view.add_item(
            discord.ui.Select(
                custom_id=f"{PREFIX}:s:{item_id}",
                placeholder="다른 곳으로 보내기",
                options=options,
            )
        )
    view.stop()  # 콜백을 기다리지 않는다 (custom_id로 on_interaction에서 처리). 메모리에 쌓이지 않게
    return view


_ACTION_CODES = {"r": chat.ROUTE, "s": chat.ROUTE, "l": chat.LATER, "c": chat.CANCEL}


class DiscordBot:
    """디스코드 이벤트를 공통 층(ChatCore)으로 옮긴다. 네트워크 객체는 discord.py가 넘겨준다."""

    def __init__(
        self,
        core: ChatCore,
        settings: DiscordSettings,
        call: Callable[..., Any],
    ):
        self.chat = core
        self.settings = settings
        self.call = call  # await self.call(fn, ...) → hub 스레드에서 fn 실행

    @property
    def hub(self) -> Hub:
        return self.chat.hub

    # ---- 어디서 온 것인가 ----
    def in_scope(self, channel: Any, guild: Any) -> bool:
        """봇과의 DM, 또는 설정한 채널 하나만."""
        if guild is None:
            return True
        cid = self.settings.channel_id
        return cid is not None and getattr(channel, "id", None) == cid

    # ---- 메시지 ----
    async def on_message(self, message: Any) -> None:
        author = message.author
        if getattr(author, "bot", False) or not self.in_scope(message.channel, message.guild):
            return
        text = (message.content or "").strip()
        first = text.split(maxsplit=1)[0].lower() if text else ""
        if first.startswith("/"):  # 슬래시 명령이 아직 안 보일 때 글로 친 "/inbox"도 같은 뜻으로
            first = "!" + first[1:]
        if first == "!pair":
            if message.guild is None:  # 글로 쓰는 연결은 DM에서만 (채널에서는 /pair 명령)
                code = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
                answer = await self.call(self.chat.pair, author.id, code)
                if answer:
                    await self._send(message.channel, ChatReply(answer))
            return
        if not await self.call(self.chat.accept, author.id):
            return
        if first in _TEXT_COMMANDS:
            query = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
            for reply in await self._command(_TEXT_COMMANDS[first], query):
                await self._send(message.channel, reply)
            return
        if message.attachments:
            await self._on_attachments(message, text or None)
            return
        if not text:
            await self._send(message.channel, ChatReply(chat.UNSUPPORTED))
            return
        async with message.channel.typing():
            item, reply = await self.call(self.chat.throw, text)
        if item.status == Status.BLOCKED:
            await self._on_blocked(message, item)
            return
        await self._send(message.channel, reply)

    async def _on_attachments(self, message: Any, caption: str | None) -> None:
        import discord

        for attachment in message.attachments:
            too_big = self.chat.too_big(attachment.size)
            if too_big:
                await self._send(message.channel, ChatReply(f"{attachment.filename}: {too_big}"))
                continue
            try:
                data = await attachment.read()
            except (discord.HTTPException, OSError) as exc:
                log.warning("첨부 파일 내려받기 실패: %s", type(exc).__name__)
                await self._send(message.channel, ChatReply(chat.FILE_FAILED))
                continue
            kind = chat.file_kind(attachment.content_type)
            item, reply = await self.call(
                self.chat.save_file,
                data,
                filename=attachment.filename,
                kind=kind,
                caption=caption,
            )
            if item is not None and item.status == Status.BLOCKED:
                await self._on_blocked(message, item)  # 설명(caption)에 비밀값
                return
            await self._send(message.channel, reply)

    async def _on_blocked(self, message: Any, item: Item) -> None:
        """비밀값: 저장하지 않았다고 알린다. 채널이면 원래 메시지를 지워 본다 (DM은 못 지운다)."""
        import discord

        deleted = False
        if message.guild is not None and self.settings.delete_secret_messages:
            try:
                await message.delete()
                deleted = True
            except discord.HTTPException as exc:  # 권한 없음(Forbidden) 등
                log.info("비밀값 메시지를 지우지 못함: %s", type(exc).__name__)
        await self._send(message.channel, ChatReply(self.chat.blocked_text(item, deleted=deleted)))

    async def _command(self, name: str, query: str = "") -> list[ChatReply]:
        if name == CMD_INBOX:
            return await self.call(self.chat.inbox)
        if name == CMD_FIND:
            return [ChatReply(await self.call(self.chat.find, query))]
        if name == CMD_ASK:
            return [ChatReply(await self.call(self.chat.ask, query))]
        return [ChatReply(HELP)]

    # ---- 슬래시 명령 ----
    async def _begin(self, interaction: Any) -> bool:
        """범위 안이면 '생각 중'으로 먼저 답해 둔다 (3초 안에 답해야 하고, hub가 바쁠 수 있다)."""
        if not self.in_scope(interaction.channel, interaction.guild):
            return False
        await interaction.response.defer(thinking=True)
        return True

    async def _ignore(self, interaction: Any) -> None:
        """주인이 아니면 '생각 중'을 지운다 (아무 답도 남기지 않는다)."""
        try:
            await interaction.delete_original_response()
        except Exception as exc:
            log.debug("응답 지우기 실패: %s", type(exc).__name__)

    async def slash_pair(self, interaction: Any, code: str) -> None:
        if not await self._begin(interaction):
            return
        answer = await self.call(self.chat.pair, interaction.user.id, code)
        if answer:
            await interaction.edit_original_response(content=answer)
        else:
            await self._ignore(interaction)

    async def slash(self, interaction: Any, name: str, query: str = "") -> None:
        """/inbox, /찾기, /질문, /도움말."""
        if not await self._begin(interaction):
            return
        if not await self.call(self.chat.accept, interaction.user.id, f"/{name}"):
            await self._ignore(interaction)
            return
        replies = await self._command(name, query)
        first, rest = replies[0], replies[1:]
        await interaction.edit_original_response(
            content=first.text[:2000], view=make_view(first.choices, first.item_id)
        )
        for reply in rest:
            await interaction.followup.send(**_message_kwargs(reply))

    # ---- 버튼, 고르기 메뉴 ----
    async def on_component(self, interaction: Any) -> None:
        data = interaction.data or {}
        custom_id = str(data.get("custom_id") or "")
        if not custom_id.startswith(f"{PREFIX}:"):
            return  # 우리 버튼이 아님
        if not self.in_scope(interaction.channel, interaction.guild):
            return
        parts = custom_id.split(":")
        code = parts[1] if len(parts) > 1 else ""
        item_id = parts[2] if len(parts) > 2 else ""
        if code == "s":
            values = data.get("values") or []
            key = str(values[0]) if values else None
        else:
            key = parts[3] if len(parts) == 4 else None
        # 바로 받아 둔다 (화면에는 아무것도 안 보인다). 주인 확인은 hub에서 하고, 그동안 3초가 지날 수 있다
        await interaction.response.defer()
        outcome = await self.call(
            self.chat.act, interaction.user.id, _ACTION_CODES.get(code, ""), item_id, key
        )
        if outcome is None:  # 주인 아님: 아무것도 하지 않는다
            return
        if not outcome.ok:
            await interaction.followup.send(
                content=outcome.notice or chat.UNKNOWN_BUTTON, ephemeral=True
            )
            return
        edit: dict[str, Any] = {"view": make_view(outcome.choices, item_id)}
        if outcome.text is not None:
            edit["content"] = outcome.text[:2000]
        await interaction.edit_original_response(**edit)

    # ---- 보내기 ----
    async def _send(self, channel: Any, reply: ChatReply) -> None:
        await channel.send(**_message_kwargs(reply))


def _message_kwargs(reply: ChatReply) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"content": reply.text[:2000]}
    view = make_view(reply.choices, reply.item_id)
    if view is not None:
        kwargs["view"] = view
    return kwargs


# ---- discord.py 클라이언트 ----
def build_client(bot: DiscordBot, settings: DiscordSettings, call: Callable[..., Any]) -> Any:
    """진짜 discord.py 클라이언트를 만든다. 슬래시 명령을 붙이고 이벤트를 bot으로 넘긴다."""
    import discord
    from discord import app_commands

    intents = discord.Intents.default()
    intents.message_content = True  # 개발자 포털에서 MESSAGE CONTENT INTENT도 켜야 한다
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    def scoped(fn: Any) -> Any:
        # 봇 DM과 서버 채널에서 쓸 수 있게 (그룹 DM 제외). 서버에 설치한 봇으로만
        fn = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=False)(fn)
        return app_commands.allowed_installs(guilds=True, users=False)(fn)

    @tree.command(name=CMD_PAIR, description="주인 연결: `alaseo discord pair`가 보여 준 코드")
    @app_commands.rename(code="코드")
    @app_commands.describe(code="예: ABCD-EFGH")
    @scoped
    async def pair(interaction: discord.Interaction, code: str) -> None:
        await bot.slash_pair(interaction, code)

    @tree.command(name=CMD_INBOX, description="확인이 필요한 자료 보기")
    @scoped
    async def inbox(interaction: discord.Interaction) -> None:
        await bot.slash(interaction, CMD_INBOX)

    @tree.command(name=CMD_FIND, description="찾기")
    @app_commands.rename(query="검색어")
    @app_commands.describe(query="찾을 말")
    @scoped
    async def find(interaction: discord.Interaction, query: str = "") -> None:
        await bot.slash(interaction, CMD_FIND, query)

    @tree.command(name=CMD_ASK, description="내 메모로 답하기 (출처 포함)")
    @app_commands.rename(query="질문")
    @app_commands.describe(query="물어볼 것")
    @scoped
    async def ask(interaction: discord.Interaction, query: str = "") -> None:
        await bot.slash(interaction, CMD_ASK, query)

    @tree.command(name=CMD_HELP, description="쓰는 법")
    @scoped
    async def help_(interaction: discord.Interaction) -> None:
        await bot.slash(interaction, CMD_HELP)

    async def setup_hook() -> None:
        if not settings.sync_commands:
            return
        signature = commands_signature(tree)
        if await call(bot.hub.state_get, "commands") == signature:
            return
        # 전역 명령으로 등록 (봇 DM에서도 보인다). 하루 등록 횟수 제한이 있어 바뀌었을 때만
        await tree.sync()
        await call(bot.hub.state_set, "commands", signature)
        log.info("슬래시 명령을 등록했습니다. 폰에 보이기까지 잠깐 걸릴 수 있습니다.")

    client.setup_hook = setup_hook

    @client.event
    async def on_ready() -> None:
        log.info("디스코드 봇 %s 연결됨", client.user)
        if await call(bot.hub.owner_id) is None:
            log.warning("아직 주인이 연결되지 않았습니다. `alaseo discord pair`로 연결하세요.")

    @client.event
    async def on_message(message: discord.Message) -> None:
        await _guard(bot.on_message(message), "메시지")

    @client.event
    async def on_interaction(interaction: discord.Interaction) -> None:
        if interaction.type == discord.InteractionType.component:
            await _guard(bot.on_component(interaction), "버튼")

    client.alaseo_tree = tree
    return client


def commands_signature(tree: Any) -> str:
    """등록할 명령 모양의 해시. 바뀌었을 때만 다시 등록한다."""
    shape = [c.to_dict(tree) for c in tree.get_commands()]
    raw = json.dumps(shape, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


async def _guard(coro: Any, what: str) -> None:
    """이벤트 하나 때문에 봇 전체가 멈추지 않게. 오류 내용(남의 글일 수 있음) 대신 종류만 남긴다."""
    try:
        await coro
    except Exception as exc:
        log.error("%s 처리 중 오류: %s", what, type(exc).__name__)


# ---- 입력 플러그인 ----
class DiscordInput:
    name = NAME

    def __init__(self, client_factory: Callable[..., Any] | None = None):
        # 테스트에서 가짜 클라이언트를 넣으려고 둔다. 평소엔 None (build_client).
        self.client_factory = client_factory

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        if importlib.util.find_spec("discord") is None:
            return f"discord.py 패키지가 없습니다. {INSTALL_HINT}"
        key_name = load_settings(ctx).key_name
        if not ctx.has_secret(key_name):
            return f"봇 토큰 '{key_name}'이 없습니다. SSH에서 `secret set {key_name}`으로 넣으세요"
        return None

    def run(self, hub: Hub, ctx: PluginContext, stop: threading.Event) -> None:
        settings = load_settings(ctx)
        token = ctx.read_secret(settings.key_name)
        caller = HubCaller()
        core = ChatCore(
            hub,
            name=NAME,
            platform="디스코드",
            help_text=HELP,
            max_file_bytes=settings.max_file_bytes,
            max_inbox=settings.max_inbox,
        )
        bot = DiscordBot(core, settings, caller)
        factory = self.client_factory or build_client

        gateway = threading.Thread(
            target=lambda: asyncio.run(_gateway(factory, bot, settings, caller, token, stop)),
            name="discord-gateway",
            daemon=True,
        )
        gateway.start()
        # 이 스레드는 hub 일만 한다 (SQLite 연결이 이 스레드 것)
        while gateway.is_alive():
            caller.run_pending(timeout=0.2)
        while caller.run_pending(timeout=0):  # 남은 일 비우기
            pass


async def _gateway(
    factory: Callable[..., Any],
    bot: DiscordBot,
    settings: DiscordSettings,
    caller: HubCaller,
    token: str,
    stop: threading.Event,
) -> None:
    """디스코드에 연결해 stop이 켜질 때까지 둔다. 처음 연결 실패는 쉬었다가 다시 해 본다."""
    import aiohttp
    import discord

    failures = 0
    while not stop.is_set():
        client = factory(bot, settings, caller)

        async def watch_stop(client: Any = client) -> None:
            while not stop.is_set() and not client.is_closed():
                await asyncio.sleep(0.2)
            await client.close()

        watcher = asyncio.create_task(watch_stop())
        try:
            async with client:
                await client.start(token, reconnect=True)
            failures = 0
        except discord.LoginFailure:
            log.error(
                "디스코드 봇을 멈춥니다: 토큰이 거부됐습니다. `secret test %s`로 확인하세요.",
                settings.key_name,
            )
            return
        except discord.PrivilegedIntentsRequired:
            log.error(
                "디스코드 봇을 멈춥니다: 개발자 포털 Bot 탭에서 MESSAGE CONTENT INTENT를 켜세요."
            )
            return
        except (OSError, aiohttp.ClientError, discord.DiscordException) as exc:
            failures += 1
            delay = min(
                settings.retry_base_seconds * 2 ** (failures - 1), settings.retry_max_seconds
            )
            log.warning(
                "디스코드 연결 문제 (%s). %.0f초 뒤 다시 시도합니다.", type(exc).__name__, delay
            )
            waited = 0.0
            while waited < delay and not stop.is_set():
                await asyncio.sleep(min(0.2, delay))
                waited += 0.2
        finally:
            watcher.cancel()
        if not stop.is_set() and failures == 0:
            # 우리가 끄지 않았는데 연결이 끝남 (discord.py가 다시 잇기를 포기함)
            log.error("디스코드 연결이 끝났습니다. 봇을 멈춥니다.")
            return
