"""vault 목적지: <vault>/<목적지 이름>/<id>.md 로 마크다운 노트를 쓴다.

예전 위치(inbox/)의 노트를 지우고 git commit하는 것은 core가 한다.
목적지 플러그인은 "보내기"만 하고, 돌려준 위치(vault 안 상대 경로)를 core가 기록한다.
"""

from alaseo.core.vault import note_filename, render_note
from alaseo.spec import DestinationConfig, Item, PluginContext


class VaultDestination:
    name = "vault"

    def send(self, item: Item, destination: DestinationConfig, ctx: PluginContext) -> str:
        relative = f"{destination.name}/{note_filename(item)}"
        path = ctx.vault_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_note(item), encoding="utf-8")
        return relative
