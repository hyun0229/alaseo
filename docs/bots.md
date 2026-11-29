# 텔레그램·디스코드 봇

[← README](../README.md)

## 텔레그램 봇

폰에서 글·사진·문서·음성을 봇에게 보내면 던진 것과 같다. 봇 프레임워크 없이 Bot API를 직접 부르고(`httpx2`), **긴 폴링**(getUpdates)으로 받는다. 밖에서 들어오는 주소(웹훅)를 열지 않는다.

```bash
uv sync --extra anthropic --extra telegram
# 1. 텔레그램 @BotFather에서 봇을 만들고 토큰을 받는다
# 2. SSH에서 토큰을 넣는다 (채팅에 붙이지 않는다)
secret set telegram
# 3. 설정에 켜기
#    serve:
#      inputs: [telegram]
# 4. 봇 켜기
uv run alaseo serve
# 5. 다른 터미널에서 주인 연결 코드를 만들고, 10분 안에 봇에게 "/pair 코드"를 보낸다
uv run alaseo telegram pair
uv run alaseo telegram status           # 주인, 어디까지 읽었는지
uv run alaseo telegram unpair           # 연결 끊기
```

- **주인만 받는다**: `/pair 코드`를 가장 먼저 맞힌 계정이 주인이다. 그 뒤 다른 계정의 메시지·버튼은 답하지 않고 무시한다(로그에는 계정 id만). 연결 전에는 맞는 `/pair` 말고는 아무에게도 답하지 않는다. 코드는 DB에 해시로만 남고, 5번 틀리면 없어진다. 그룹 대화는 받지 않는다.
- **글**: 판단 결과를 답한다. `→ 일정·할 일 (0.86) · 약속 · 보통` + 요약 + [다른 곳으로 ▾]. 확인이 필요하면 [후보1] [후보2] / [다른 곳 ▾] [나중에] 버튼. 버튼으로 고르면 직접 보낸 것(정답 라벨)으로 기록되고 메시지가 결과로 바뀐다. 이미 보낸 것도 옮길 수 있다.
- **버튼 값은 믿지 않는다**: 누른 사람이 주인인지, 자료 id가 있는지, 목적지가 설정에 있는지 확인한다.
- **비밀값**: 막고(저장 안 함) 경고한다. 텔레그램 서버에는 메시지가 남으므로 텔레그램에서 지우라고 알려 준다.
- **사진·문서·음성**: 원본을 `<vault>/files/telegram/`에 그대로 저장하고 "추출 대기"(`pending_extraction`)로 둔다. 글 뽑기(OCR, PDF)는 다음 단계에서 한다. `telegram.max_file_mb`(기본 20MB = Bot API 한도)보다 크면 받지 않는다. 설명(caption)은 힌트로 남는다.
- **명령**: `/inbox`(확인할 자료, 자료마다 버튼), `/find`·`/찾기`(검색은 다음 단계), `/help`.
- **다시 켜도 괜찮다**: 어디까지 읽었는지(update offset)를 DB에 남긴다. 처리하기 전에 남기므로 같은 메시지가 두 번 저장되지 않는다.
- **네트워크 오류**: 1, 2, 4 ... 최대 60초 쉬었다가 다시 시도한다. 토큰이 거부되면(401) 멈추고 알린다.
- **토큰**: 요청 주소에 들어가므로 HTTP 라이브러리의 요청 로그를 끄고, 로그에 토큰 모양이 보이면 가린다.

## 디스코드 봇

폰의 디스코드 앱에서 봇에게 DM으로 글·사진·PDF·음성을 보내면 던진 것과 같다. `discord.py`(MIT)로 디스코드에 **밖으로 나가는 연결**(게이트웨이 WebSocket)만 연다. 밖에서 들어오는 주소를 열지 않으므로 Tailscale 밖으로 아무것도 공개되지 않는다.

### 처음 설정 (한 번만)

1. **봇 만들기**: 브라우저에서 <https://discord.com/developers/applications> → 오른쪽 위 **New Application** → 이름(예: `alaseo`) → 약관 동의 → **Create**.
2. **남이 못 데려가게**: 왼쪽 **Installation** 탭 → *Installation Contexts*에서 **Guild Install**만 켜고(User Install 끔), *Install Link*를 **None**으로 → Save. 그다음 왼쪽 **Bot** 탭 → **Public Bot** 끔 → Save. (Install Link가 None이 아니면 Public Bot을 끌 때 오류가 난다.)
3. **글 내용 읽기 허락**: 같은 **Bot** 탭 아래 *Privileged Gateway Intents* → **MESSAGE CONTENT INTENT** 켬 → **Save Changes**. 이걸 안 켜면 `alaseo serve`가 "MESSAGE CONTENT INTENT를 켜세요"라고 알리고 멈춘다.
4. **토큰 받기**: **Bot** 탭 → **Reset Token** → (2단계 인증 확인) → 나온 토큰을 **복사만** 한다. 토큰은 이때 한 번만 보인다. 잃어버리면 다시 Reset하면 된다.
5. **토큰 넣기**: alaseo가 도는 서버에 SSH로 들어가서
   ```bash
   secret set discord        # 붙여 넣기. 토큰을 채팅(Claude 포함)·메모·설정 파일에 붙이지 않는다
   secret test discord       # 들어갔는지 확인
   ```
6. **봇을 내 서버에 데려오기**: 왼쪽 **OAuth2** 탭 → *OAuth2 URL Generator*
   - *Scopes*: **bot**, **applications.commands**
   - *Bot Permissions*: **View Channels**, **Send Messages** (DM만 쓸 거면 이 둘로 충분하다. 아래 채널을 쓰고 비밀값 메시지를 봇이 지우게 하려면 **Manage Messages**도)
   - *Integration Type*: **Guild Install**
   - 맨 아래 생성된 URL을 열고 → 내 **비공개 서버**를 골라 → 승인. 서버가 없으면 디스코드 앱에서 왼쪽 **+** → *직접 만들기* → *나와 친구들을 위한 서버*로 하나 만든다(나 혼자 있는 서버).
   - 봇과 DM을 하려면 같은 서버에 있어야 한다. 서버를 만든 뒤에는 서버에서 아무것도 안 해도 된다.
7. **설정 켜기**: `~/.config/alaseo/config.yaml`
   ```yaml
   serve:
     inputs: [discord]          # 텔레그램도 같이 쓰면 [discord, telegram]
   discord:
     key_name: discord
     # channel_id: 123456789012345678   # (선택) DM 말고 받을 비공개 채널 하나
   ```
   채널 id는 디스코드 *설정 → 고급 → 개발자 모드*를 켠 뒤 채널을 길게 눌러(우클릭) **ID 복사**.
8. **봇 켜기**:
   ```bash
   uv sync --extra anthropic --extra discord
   uv run alaseo serve                   # "디스코드 봇 alaseo#1234 연결됨"이 보이면 성공
   ```
9. **주인 연결**: 다른 터미널에서
   ```bash
   uv run alaseo discord pair            # 코드: ABCD-EFGH (10분 유효, 한 번만)
   ```
   폰 디스코드 → 내 서버 → 멤버 목록에서 봇 → **메시지 보내기**(DM) → `/pair` 명령에 코드를 넣어 보낸다. 슬래시 명령이 아직 안 보이면 글로 `!pair ABCD-EFGH`를 보내도 된다. "연결됐습니다"가 오면 끝.
10. 이제 DM에 아무 글이나 보내 본다. `uv run alaseo discord status`로 주인과 명령 등록 상태를 본다. 끊으려면 `uv run alaseo discord unpair`.

### 동작

- **어디서 받나**: 봇과의 DM(기본)과, 설정한 채널 하나(`discord.channel_id`). 다른 서버·채널의 글은 보지 않는다.
- **주인만 받는다**: 코드를 가장 먼저 맞힌 계정이 주인이다. 다른 계정의 메시지·버튼·명령에는 답하지 않는다(로그에는 계정 id만). 코드는 DB에 해시로만 남고 5번 틀리면 없어진다.
- **글**: 판단 결과를 답한다. `→ 일정·할 일 (0.86) · 약속 · 보통` + 요약 + **다른 곳으로 보내기** 메뉴. 확인이 필요하면 [후보1] [후보2] [나중에] 버튼 + 모든 목적지가 든 고르기 메뉴. 고르면 직접 보낸 것(정답 라벨)으로 기록되고 원래 답이 결과로 바뀐다. 이미 보낸 것도 옮길 수 있다.
- **버튼 값은 믿지 않는다**: 누른 사람이 주인인지, 자료 id가 있는지, 목적지가 설정에 있는지 확인한다. 버튼은 메모리 속 콜백이 아니라 버튼 값으로 처리하므로 봇을 다시 켜도 예전 답의 버튼이 동작한다.
- **슬래시 명령**: `/inbox`(확인할 자료, 자료마다 버튼), `/찾기`(검색은 다음 단계), `/도움말`, `/pair`. 디스코드는 한글 명령 이름을 허락한다. 처음 켤 때(그리고 명령 모양이 바뀌었을 때만) 전역 명령으로 등록한다. **폰에 보이기까지 몇 분(길면 1시간) 걸릴 수 있고**, 앱을 껐다 켜면 빨리 보인다. 그동안은 DM에 글로 `!inbox`, `!찾기`, `!도움말`을 써도 된다.
- **비밀값**: 막고(저장 안 함, LLM에 안 보냄) 경고한다. 디스코드 서버에는 메시지가 남으므로 지우라고 알려 준다. 설정한 채널에서는 봇에게 Manage Messages 권한이 있으면 봇이 그 메시지를 지운다. DM에서는 봇이 내 메시지를 지울 수 없다(디스코드 규칙).
- **첨부 파일**(사진, PDF, 음성 메시지 ...): 원본을 `<vault>/files/discord/`에 그대로 저장하고 "추출 대기"로 둔다. 같이 쓴 글은 힌트로 남는다. `discord.max_file_mb`(기본 10MB)보다 크면 내려받지 않는다.
- **연결**: 끊기면 discord.py가 다시 잇는다. 켤 때 연결이 안 되면 1, 2, 4 ... 최대 60초 쉬었다가 다시 해 본다. 토큰이 거부되거나 MESSAGE CONTENT INTENT가 꺼져 있으면 멈추고 알린다.
- **LLM 판단 중에도 끊기지 않게**: 디스코드 연결은 따로 스레드에서 돌고, DB·판단 일은 줄을 서서 한 스레드가 처리한다.

## systemd 사용자 서비스 (예시, 설치는 직접)

`alaseo serve`는 설정 `serve.inputs`에 적은 봇(디스코드, 텔레그램, 둘 다)을 한 번에 돌린다. 컴퓨터가 켜질 때 저절로 돌게 하려면 `~/.config/systemd/user/alaseo.service`:

```ini
[Unit]
Description=alaseo (디스코드·텔레그램 봇)
After=network-online.target

[Service]
WorkingDirectory=%h/projects/alaseo
ExecStart=%h/.local/bin/uv run alaseo serve
Restart=on-failure
RestartSec=10
# SIGTERM을 받으면 봇 연결을 정리하고 끈다
TimeoutStopSec=20

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now alaseo
journalctl --user -u alaseo -f          # 로그 보기
loginctl enable-linger $USER            # 로그아웃해도 계속 돌게 (한 번만)
```
