"""처리 흐름: 던지기 → inbox → 글 뽑기 → 판단 → 목적지.

    throw()  : 자료를 Item으로 만들고, 추출기로 글을 뽑고, inbox에 저장한 뒤 분류기에 묻는다.
    route()  : Item을 목적지로 보낸다. 분류기가 확신할 때 자동으로, 또는 사용자가 직접(`alaseo route`).

플러그인은 registry에서 이름으로 꺼낸다. 이 파일은 alaseo.plugins를 import하지 않는다.
"""

from datetime import datetime
from pathlib import Path

from alaseo.core import vault
from alaseo.core.config import AppConfig
from alaseo.core.db import Database
from alaseo.core.errors import AlaseoError
from alaseo.core.models import Decision, Item, Status, new_item_id
from alaseo.core.registry import Registry
from alaseo.spec import Classifier, Destination, Extractor, PluginContext


def _now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


class Alaseo:
    """설정, DB, 플러그인을 한데 묶은 본체. CLI·웹·MCP가 모두 이것을 부른다."""

    def __init__(self, config: AppConfig, registry: Registry | None = None):
        self.config = config
        self.registry = registry or Registry.discover(config.local_plugin_dir)
        self.ctx = PluginContext(config=config)
        if not config.vault_path.exists():
            raise AlaseoError(
                f"vault가 없습니다: {config.vault_path}\n먼저 `alaseo init`을 실행하세요."
            )
        self.db = Database(config.db_path)

    def close(self) -> None:
        self.db.close()

    # ---- 던지기 ----
    def throw(
        self, raw_text: str, *, hint: str | None = None, source: str = "cli", kind: str = "text"
    ) -> Item:
        if not raw_text.strip():
            raise AlaseoError("빈 내용은 던질 수 없습니다.")
        now = _now()
        item = Item(
            id=new_item_id(now),
            created_at=now,
            source=source,
            kind=kind,
            raw_text=raw_text,
            hint=(hint or None),
        )

        item.text = self._extractor_for(kind).extract(item, self.ctx)
        item.note_path = vault.write_inbox_note(self.config, item)
        self.db.save(item)
        vault.commit(self.config.vault_path, f"alaseo: {item.id} inbox에 들어옴")

        return self._classify(item)

    def _extractor_for(self, kind: str) -> Extractor:
        """설정 순서대로 보면서, 설치돼 있고 이 종류를 맡는 첫 추출기를 쓴다."""
        chosen = self.config.plugins.extractor
        installed = [n for n in chosen if n in self.registry.plugins["extractors"]]
        if not installed:
            self.registry.create_first("extractors", chosen)  # 설치 안내 오류를 낸다
        for name in installed:
            extractor: Extractor = self.registry.create("extractors", name)
            if kind in extractor.kinds:
                return extractor
        raise AlaseoError(
            f"'{kind}' 자료를 맡을 추출기가 없습니다. 설정 plugins.extractor: {chosen}"
        )

    # ---- 판단 ----
    def _classify(self, item: Item) -> Item:
        classifier: Classifier = self.registry.create_first(
            "classifiers", self.config.plugins.classifier
        )
        decision = classifier.classify(item, self.config.destinations, self.ctx)
        if decision is None:
            return item  # 판단 보류: inbox에 남는다
        if not self._is_confident(decision):
            # 확신이 낮거나 설정에 없는 목적지를 말함 → 보내지 않고 사용자에게 묻는다
            item.status = Status.NEEDS_REVIEW
            item.tags, item.summary = decision.tags, decision.summary
            item.updated_at = _now()
            vault.write_inbox_note(self.config, item)  # frontmatter의 status도 맞춘다
            self.db.save(item)
            vault.commit(self.config.vault_path, f"alaseo: {item.id} 확인 필요")
            return item
        return self.route(item.id, decision.destination, decision=decision)

    def _is_confident(self, decision: Decision) -> bool:
        known = self.config.destination(decision.destination) is not None
        return known and decision.confidence >= self.config.routing.min_confidence

    # ---- 목적지로 보내기 ----
    def route(
        self, item_id: str, destination_name: str, *, decision: Decision | None = None
    ) -> Item:
        destination = self.config.destination(destination_name)
        if destination is None:
            names = ", ".join(d.name for d in self.config.destinations)
            raise AlaseoError(
                f"'{destination_name}' 목적지는 설정에 없습니다. 가능한 목적지: {names}"
            )

        item = self.db.get(item_id)
        if item.status == Status.ROUTED:
            raise AlaseoError(f"{item.id}는 이미 '{item.destination}'(으)로 보냈습니다.")

        updates: dict = {
            "status": Status.ROUTED,
            "destination": destination.name,
            "updated_at": _now(),
        }
        if decision is not None:
            updates |= {"tags": decision.tags, "summary": decision.summary}
        routed = item.model_copy(update=updates)

        # 목적지 플러그인을 모두 실행한다. 하나라도 실패하면 DB는 그대로(inbox에 남음).
        locations = []
        for plugin_name in destination.send_to:
            plugin: Destination = self.registry.create("destinations", plugin_name)
            locations.append(plugin.send(routed, destination, self.ctx))

        # vault 안의 파일을 돌려준 목적지가 있으면 그것이 새 노트 위치다
        new_note = next((loc for loc in locations if self._is_vault_file(loc)), None)
        if new_note and new_note != item.note_path:
            vault.remove_note(self.config, item.note_path)
            routed.note_path = new_note

        self.db.save(routed)
        vault.commit(self.config.vault_path, f"alaseo: {item.id} → {destination.name}")
        return routed

    def _is_vault_file(self, location: str) -> bool:
        path = Path(location)
        return not path.is_absolute() and (self.config.vault_path / path).is_file()

    # ---- 조회 ----
    def inbox(self) -> list[Item]:
        return self.db.list_by_status(Status.INBOX, Status.NEEDS_REVIEW)

    def get(self, item_id: str) -> Item:
        return self.db.get(item_id)
