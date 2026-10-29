"""판단하지 않는 분류기.

항상 None을 돌려준다. 그러면 자료는 inbox에 남고, 사용자가 `alaseo route`로 직접 보낸다.
llm 분류기를 쓸 수 없을 때(SDK·키 없음)의 예비로 쓴다: `classifier: [llm, noop]`
"""

from alaseo.spec import Decision, DestinationConfig, Item, PluginContext


class NoopClassifier:
    name = "noop"

    def classify(
        self, item: Item, destinations: list[DestinationConfig], ctx: PluginContext
    ) -> Decision | None:
        return None
