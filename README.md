<div align="center">

# alaseo (알아서)

**던지면 알아서 정리하는 개인 "두 번째 뇌"**

메모를 분류 없이 던지면 LLM이 알맞은 곳에 보관하고, 나중에 물으면 내 메모를 근거로 출처와 함께 답한다.

![status](https://img.shields.io/badge/status-preview%200.x-orange)
![python](https://img.shields.io/badge/python-3.12-blue)
![license](https://img.shields.io/badge/license-MIT-green)
![built with](https://img.shields.io/badge/built%20with-Claude%20Code-d97757)

</div>

> **Preview**: 만든 사람이 매일 쓰면서 고치고 있다. 설정 형식과 플러그인 규격은 바뀔 수 있다.

## 어떻게 동작하나

```mermaid
flowchart LR
    A[텔레그램 · CLI<br/>카카오톡 가져오기] --> B[비밀값<br/>거르개]
    B --> C[LLM 판단<br/>목적지 · 요약 · 태그]
    C -->|확신 높음| D[(vault<br/>목적지 폴더)]
    C -->|확신 낮음| E[inbox<br/>사람에게 묻기]
    E --> D
```

```
나   ▸ 오늘 저녁에 롤 약속
봇   ▸ → 일정·할 일 (0.85) · 약속 · 낮음
       오늘 저녁 롤 약속이 있음
       태그: 롤, 약속, 리그 오브 레전드        [다른 곳으로 ▾]
```

- **설정만으로 분류**: 목적지는 YAML에 이름과 설명만 적는다. LLM은 그 목록 안에서만 고른다(구조화 출력).
- **모르면 묻는다**: 확신이 낮으면 보내지 않고 inbox에 남긴다. 사람이 고친 결과는 평가용 정답으로 쌓인다.
- **비밀값은 미리 막는다**: API 키·비밀번호 같은 알려진 패턴은 LLM에 보내기 전에 걸러 낸다.
- **원본은 그대로**: 자료마다 전문 마크다운 + 요약·태그. vault는 로컬 git으로 변경 기록을 남긴다.
- **한국어 검색**: SQLite FTS5 + BM25에 형태소 분석(Kiwi)을 붙였다. 짧은 메모까지 찾는다.
- **메모로 답하기 (RAG)**: 찾은 메모만 근거로 LLM이 답하고 `[1]`처럼 출처를 단다. 검색 품질은 평가 세트(Recall@k, MRR, nDCG)로 잰다.
- **플러그인으로 확장**: 입력, 분류기, 모델 공급자(Claude, OpenAI 호환), 목적지, 검색기를 바꿔 끼운다.

## 지금 어디까지

| | 단계 | 상태 |
|---|---|---|
| 1–3 | 분류, 처리 기록, 평가(`alaseo eval`), 비밀값 거르개, 카카오톡 가져오기 | ✅ |
| 4 | 텔레그램·디스코드 봇 | ✅ |
| 5 | 실사용 시작, 백업 | 🔶 진행 중 |
| 6 | RAG: BM25(한국어 형태소) ✅ 메모로 답하기 ✅ 검색 평가 ✅ → 벡터 → 하이브리드 → 재순위 | 🔶 진행 중 |
| 7 | MCP 서버 | 예정 |
| 8 | PDF·사진 글 추출 (지금은 원본만 저장) | 예정 |

## 빠르게 써 보기

```bash
uv sync --extra anthropic
uv run alaseo init                        # 설정 파일과 vault 만들기
uv run alaseo throw "오늘 밤 롤드컵 약속"   # → 일정·할 일 (확신 0.85)
uv run alaseo inbox                       # 확인이 필요한 것들
uv run alaseo search "롤드컵"              # 찾기 (봇에서는 /찾기 롤드컵)
uv run alaseo ask "롤드컵 약속 언제였지?"   # 내 메모로 답하기 (봇에서는 /ask)
```

API 키 넣는 법과 전체 명령은 [시작하기](docs/getting-started.md)에 있다.

## 문서

| 문서 | 내용 |
|---|---|
| [시작하기](docs/getting-started.md) | 설치, API 키, 전체 명령 |
| [분류와 평가](docs/classification.md) | 분류 방식, 모델 바꾸기, 정확도 재기 |
| [검색과 RAG](docs/search.md) | BM25, 한국어 토크나이저, 메모로 답하기, 검색 평가 |
| [텔레그램·디스코드 봇](docs/bots.md) | 봇 만들기, 주인 연결, systemd 서비스 |
| [가져오기](docs/import.md) | 카카오톡 대화 등 지난 자료 한꺼번에 넣기 |
| [비밀값과 보안](docs/security.md) | 거르개가 찾는 것, 플러그인 주의 |
| [구조](docs/architecture.md) | 세 층 구조, vault 모양 |
| [플러그인 만들기](docs/plugins.md) | 로컬 파일·패키지로 칸 채우기 |
| [개발](docs/development.md) | 테스트, 린트 |

## 라이선스

MIT
