# alaseo (알아서)

아무거나 던지면 **알아서** 정리해서 알맞은 곳으로 보내고, 어디서든 꺼내 쓰는 개인 "두 번째 뇌".

지금은 **1단계**다: 텍스트를 inbox에 던지고, 사람이 직접 목적지로 보낸다. 자동 판단(LLM), 검색, 웹 화면, MCP는 다음 단계에서 붙는다.

## 써 보기

```bash
uv sync
uv run alaseo init                      # ~/.config/alaseo/config.yaml 과 ~/alaseo-vault 를 만든다
uv run alaseo throw "오늘 밤 롤드컵 약속"
echo "for문 예제 코드" | uv run alaseo throw --hint 학원   # 표준입력도 된다
uv run alaseo inbox                     # 목적지가 안 정해진 것들
uv run alaseo show a3f9                 # id 끝 4자리만 써도 된다
uv run alaseo route a3f9 학원            # 직접 보내기
uv run alaseo plugins                   # 찾은 플러그인과 고른 플러그인
```

다른 설정으로 해 보려면 `--config 경로` 또는 `ALASEO_CONFIG=경로`. 예: `uv run alaseo --config /tmp/a/config.yaml init --vault /tmp/a/vault`

설정 예시는 [`src/alaseo/data/config.example.yaml`](src/alaseo/data/config.example.yaml)에 있다. 목적지(폴더)는 이름과 설명만 적으면 되고, 나중에 LLM이 그 설명을 읽고 고른다.

## 세 층 구조

```
src/alaseo/
  core/      본체: Item 모델, 처리 흐름(pipeline), 설정, SQLite, vault+git, 플러그인 찾기(registry)
  spec/      플러그인 약속(Protocol). 플러그인을 만들 때는 이것만 보면 된다
  plugins/   내장 플러그인 (text 추출기, noop 분류기, vault 목적지)
  cli.py     명령줄. 얇게 두고 일은 core가 한다
```

- **core는 plugins를 import하지 않는다.** 내장 플러그인도 `pyproject.toml`의 entry point로 등록되고, core는 이름으로만 찾는다. 그래서 내장이든 남이 만든 것이든 똑같이 붙고 똑같이 바꿀 수 있다.
- 처리 흐름: 던지기 → **추출기**(글 뽑기) → inbox에 저장 → **분류기**(어디로?) → 확신이 높으면 **목적지 플러그인**으로 보냄, 낮으면 inbox에 남겨 사람에게 묻는다.
- 분류기가 설정에 없는 목적지를 말하면 무시하고 사람에게 묻는다. 던져진 글 속의 지시(프롬프트 인젝션)가 엉뚱한 곳으로 보내지 못하게.

### vault

```
~/alaseo-vault/
  .alaseo/alaseo.db   SQLite 장부 (git 제외)
  inbox/              아직 목적지가 없는 노트
  학원/ 아이디어/ ...   목적지마다 폴더
  files/              원본 사진·PDF (git 제외, 고치거나 지우지 않음)
  trash/              지울 때는 여기로
```

노트는 YAML frontmatter가 붙은 마크다운(`<id>.md`)이다. 바뀔 때마다 vault의 로컬 git에 commit이 남는다(원격 없음).

## 플러그인 만들기

> 플러그인 API는 아직 **0.x(불안정)**다. 단계가 진행되면서 바뀔 수 있다.

칸(slot)은 다섯 가지다: `inputs`, `extractors`, `classifiers`, `providers`, `destinations`. 각 칸의 약속은 `alaseo.spec`에 있다. 상속할 필요 없이 같은 이름의 속성·메서드만 있으면 된다.

### 방법 1: 로컬 파일 (빨리 써 볼 때)

`~/.config/alaseo/plugins/keyword.py`:

```python
from alaseo.spec import Decision


class KeywordClassifier:
    name = "keyword"

    def classify(self, item, destinations, ctx):
        if "약속" in item.text:
            return Decision(destination="일정", confidence=0.9, reason="'약속'이 들어 있음")
        return None  # 모르겠으면 None → inbox에 남는다


PLUGINS = {"classifiers": {"keyword": KeywordClassifier}}
```

설정에서 고른다. 목록이면 앞에서부터 설치된 것을 쓴다.

```yaml
plugins:
  classifier: [keyword, noop]
```

### 방법 2: 패키지 (남에게 나눠 줄 때)

플러그인 패키지의 `pyproject.toml`에 entry point를 적는다.

```toml
[project.entry-points."alaseo.classifiers"]
keyword = "alaseo_keyword:KeywordClassifier"
```

`uv add alaseo-keyword`(또는 `pip install`)하면 `alaseo plugins`에 보인다. 설정에서 고른 플러그인이 설치돼 있지 않으면 설치 방법을 알려 주는 오류가 난다.

### 목적지 플러그인 예

```python
class PrintDestination:
    name = "print"

    def send(self, item, destination, ctx):
        print(destination.name, item.text)
        return f"print:{destination.name}"  # 어디에 보냈는지
```

목적지 설정에서 `send_to: [vault, print]`처럼 여러 개를 이어 붙일 수 있다.

## 보안 주의

- **플러그인은 alaseo와 같은 권한으로 실행된다.** 내 모든 자료(vault, DB)와 `~/.config/secrets/`의 API 키를 읽을 수 있다. 출처를 믿을 수 있고 코드를 읽어 본 플러그인만 설치하거나 로컬 폴더에 두자.
- API 키는 코드·설정·로그·git에 적지 않는다. 설정에는 키 **이름**(`key_name: anthropic`)만 쓰고, 실행 중에 `~/.config/secrets/<이름>`을 읽는다.
- vault에는 개인 자료가 들어간다. vault git에 원격(remote)을 붙이지 않는다.

## 개발

```bash
uv run pytest
uv run ruff check
uv run ruff format
```

테스트는 임시 폴더만 쓴다. 진짜 `~/.config`나 `~/alaseo-vault`를 건드리지 않는다.

## 라이선스

MIT
