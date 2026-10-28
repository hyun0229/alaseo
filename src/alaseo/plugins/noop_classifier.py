"""판단하지 않는 분류기 (1단계용 자리 표시).

항상 None을 돌려준다. 그러면 자료는 inbox에 남고, 사용자가 `alaseo route`로 직접 보낸다.
2단계에서 LLM 분류기를 만들면 설정의 plugins.classifier만 바꾸면 된다.
"""

from alaseo.spec import Decision, DestinationConfig, Item, PluginContext


class NoopClassifier:
    name = "noop"

    def classify(
        self, item: Item, destinations: list[DestinationConfig], ctx: PluginContext
    ) -> Decision | None:
        return None
