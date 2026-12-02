# 시작하기

[← README](../README.md)

```bash
uv sync --extra anthropic               # Claude로 판단하려면 anthropic SDK도 설치
uv run alaseo init                      # ~/.config/alaseo/config.yaml 과 ~/alaseo-vault 를 만든다
uv run alaseo throw "오늘 밤 롤드컵 약속"
#  20261028-...-a3f9 → 일정·할 일 (확신 0.85)  오늘 밤 롤드컵 관람 약속이 있음
echo "for문 예제 코드" | uv run alaseo throw --hint 학원   # 표준입력도 된다
uv run alaseo inbox                     # 목적지가 안 정해진 것들 (확인 필요면 모델 제안도 보인다)
uv run alaseo show a3f9                 # id 끝 4자리만 써도 된다. 처리 기록(판단, 토큰, 비용)도 보인다
uv run alaseo route a3f9 학원            # 직접 보내기 (사람이 고른 정답으로 기록된다)
uv run alaseo classify a3f9             # 다시 판단하기
uv run alaseo classify --inbox          # inbox에 있는 것 모두 다시 판단하기 (개수만큼 비용)
uv run alaseo plugins                   # 찾은 플러그인과 고른 플러그인
uv run alaseo blocked                   # 비밀값이 보여 막힌 것들 (가린 미리보기만)
uv run alaseo search "누리테크 면접"        # 찾기 ([검색](search.md) 참고, 한국어 형태소: uv sync --extra ko)

# 지난 자료 한꺼번에 가져오기 ([가져오기](import.md) 참고)
uv run alaseo import kakaotalk 대화.txt --dry-run       # 미리보기만: 규칙별 개수, 예상 토큰·비용
uv run alaseo import kakaotalk 대화.txt --sample 50     # 해마다 고르게 50개만 먼저 해 보기
uv run alaseo excluded                  # 가져오기에서 '제외'된 것들 (건지려면 alaseo route)
uv run alaseo excluded --all            # + 확신이 낮고 짧아서 DB에만 둔 것들
uv run alaseo archived                  # 가져오기에서 확신이 낮아 '미분류' 폴더에 둔 것들

# 텔레그램 봇 ([봇](bots.md) 참고. 디스코드도 같은 모양: alaseo discord ...)
uv run alaseo serve                     # 봇 켜기 (Ctrl+C로 끔)
uv run alaseo telegram pair             # 다른 터미널에서: 주인 연결 코드
```

## API 키 넣기

alaseo는 키를 `~/.config/secrets/<이름>` 파일에서 실행 중에 읽는다. 설정에는 키 **이름**만 쓴다(`key_name: anthropic`).

1. [Claude Console](https://console.anthropic.com/)의 API Keys에서 키를 만든다. 알아보기 쉬운 이름을 붙이고, Limits에서 월 사용 한도를 걸어 두면 안심이다.
2. 키를 파일에 넣는다. 채팅·메모·설정 파일·셸 기록에 남기지 않는다.
   ```bash
   mkdir -p ~/.config/secrets && chmod 700 ~/.config/secrets
   (umask 077; read -rs -p "키 붙여 넣기: " k && printf '%s' "$k" > ~/.config/secrets/anthropic); echo
   ```
   비밀값 관리 도구가 같은 위치에 파일을 쓴다면 그것을 써도 된다. 이 문서에 나오는 `secret set <이름>`은 이렇게 `<이름>` 파일을 만든다는 뜻이다.
3. `uv run alaseo throw "테스트"`로 확인한다. 키가 틀렸거나 만료되면 401 오류가 나온다. 그때는 새 키를 만들어 같은 파일에 덮어쓴다.

키나 SDK가 없으면 경고를 보여 주고 판단 없이 inbox에 남긴다(설정 `classifier: [llm, noop]`의 예비 순서).

다른 설정으로 해 보려면 `--config 경로` 또는 `ALASEO_CONFIG=경로`. 예: `uv run alaseo --config /tmp/a/config.yaml init --vault /tmp/a/vault`

설정 예시는 [`src/alaseo/data/config.example.yaml`](../src/alaseo/data/config.example.yaml)에 있다. 목적지(폴더)는 이름과 설명만 적으면 되고, LLM이 그 설명을 읽고 고른다. 예시의 목적지는 8개다: 학원, 회사, 취업, 기술, 일정·할 일, 아이디어, 일상, 정보. 내 상황에 맞게 이름과 설명을 고친다(설명이 구체적일수록 잘 고른다).
