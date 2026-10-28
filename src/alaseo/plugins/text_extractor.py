"""텍스트 추출기: 텍스트는 이미 글이므로 그대로 돌려준다.

PDF·사진 추출기도 같은 모양(kinds + extract)이다. 그래서 나중에 추가해도 core는 바뀌지 않는다.
"""

from alaseo.spec import Item, PluginContext


class TextExtractor:
    name = "text"
    kinds = ("text",)

    def extract(self, item: Item, ctx: PluginContext) -> str:
        return item.raw_text.strip()
