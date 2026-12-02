# 플러그인 만들기

[← README](../README.md)

> 플러그인 API는 아직 **0.x(불안정)**다. 단계가 진행되면서 바뀔 수 있다.

칸(slot)은 일곱 가지다: `inputs`, `extractors`, `filters`, `classifiers`, `providers`, `destinations`, `retrievers`(검색기, [검색](search.md) 참고). 각 칸의 약속은 `alaseo.spec`에 있다. 상속할 필요 없이 같은 이름의 속성·메서드만 있으면 된다.

입력은 두 모양이다. 파일을 한꺼번에 읽는 `FileInput.read(path, ctx)`(카카오톡)와, `alaseo serve`가 계속 돌리는 `Input.run(hub, ctx, stop)`(텔레그램). 계속 도는 입력은 core를 직접 만지지 않고 `hub`(던지기, 파일 저장, 직접 보내기, 확인 필요 목록, 자기 상태 값, 주인 연결)만 쓴다. 대화형 봇은 `alaseo.spec.ChatCore`(공통 대화 층)를 쓰면 주인 연결, 답 글, 고를 거리(`Choices`), 버튼 확인, 파일 저장, `/inbox`를 그대로 얻는다. 플러그인은 자기 플랫폼 모양(메시지, 버튼, 파일)으로 옮기기만 하면 된다(`plugins/telegram_input.py`, `plugins/discord_input.py` 참고). 플러그인 설정은 설정 파일 맨 위에 플러그인 이름으로 적고(`telegram:`), 플러그인이 `ctx.config.plugin_settings("telegram")`으로 꺼내 직접 검사한다.

### 방법 1: 로컬 파일 (빨리 써 볼 때)

`~/.config/alaseo/plugins/keyword.py`:

```python
from alaseo.spec import Decision


class KeywordClassifier:
    name = "keyword"

    def classify(self, item, destinations, ctx):
        if "약속" in item.text:
            return Decision(destination="일정·할 일", confidence=0.9, reason="'약속'이 들어 있음")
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

### 모델 공급자 플러그인 예

`complete_json`이 JSON Schema에 맞춘 답(dict)과 토큰 수를 돌려주면 된다. llm 분류기는 공급자를 몰라도 된다.

```python
from alaseo.spec import Completion, Usage


class MyProvider:
    name = "my-llm"

    def unavailable_reason(self, ctx):
        return None  # 못 쓰면 이유를 돌려준다 (SDK 미설치, 키 없음 ...)

    def complete_json(self, *, system, user, schema, ctx):
        data = ...  # ctx.config.llm.model 로 부르고, 키는 ctx.read_secret(ctx.config.llm.key_name)
        return Completion(data=data, usage=Usage(input_tokens=0, output_tokens=0), model="...")


PLUGINS = {"providers": {"my-llm": MyProvider}}
```

### 목적지 플러그인 예

```python
class PrintDestination:
    name = "print"

    def send(self, item, destination, ctx):
        print(destination.name, item.text)
        return f"print:{destination.name}"  # 어디에 보냈는지
```

목적지 설정에서 `send_to: [vault, print]`처럼 여러 개를 이어 붙일 수 있다.
