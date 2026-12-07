"""처리 흐름: 던지기 → inbox → 글 뽑기 → 판단 → 목적지.

    throw()    : 자료를 Item으로 만들고, 추출기로 글을 뽑고, inbox에 저장한 뒤 분류기에 묻는다.
    classify() : inbox에 있는 자료를 (다시) 분류기에 묻는다.
    route()    : Item을 목적지로 보낸다. 분류기가 확신할 때 자동으로, 또는 사용자가 직접(`alaseo route`).
    import_*() : 내보내기 파일의 메시지를 한꺼번에 가져온다 (계획은 core.importer가 세운다).

모든 자료는 LLM에 보내거나 vault에 쓰기 전에 거르개(filter)를 지난다. 비밀값이 보이면 막는다(blocked):
글은 어디에도 쓰지 않고 DB에 가린 미리보기와 규칙 이름만 남긴다.

한 단계마다 처리 기록(events)을 남긴다. 나중에 "왜 여기로 갔지?", "얼마 들었지?"를 볼 수 있게.

플러그인은 registry에서 이름으로 꺼낸다. 이 파일은 alaseo.plugins를 import하지 않는다.
"""

import hashlib
import json
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

from alaseo.core import answer, vault
from alaseo.core.config import ARCHIVE, EXCLUDE, AppConfig
from alaseo.core.db import Database
from alaseo.core.errors import AlaseoError
from alaseo.core.importer import (
    SCHEMA_OVERHEAD_TOKENS,
    Candidate,
    ImportPlan,
    estimate_tokens,
)
from alaseo.core.models import (
    Decision,
    Event,
    EventType,
    FilterHit,
    ImportRecord,
    Item,
    ItemContext,
    SearchResult,
    Status,
    new_item_id,
)
from alaseo.core.registry import Registry
from alaseo.spec import (
    Classifier,
    Destination,
    ExcludeOption,
    Extractor,
    FileInput,
    PluginContext,
    Retriever,
)

PREVIEW_CHARS = 40  # 막힌 자료의 가린 미리보기 길이


def mask(text: str, hits: list[FilterHit], width: int = PREVIEW_CHARS) -> str:
    """걸린 곳을 ●●●●로 가린 짧은 미리보기. 걸린 글자는 한 글자도 남기지 않는다."""
    spans = sorted((h.start, h.end) for h in hits)
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, pos = [], 0
    for start, end in merged:
        out.append(text[pos:start])
        out.append("●●●●")
        pos = end
    out.append(text[pos:])
    preview = " ".join("".join(out).split())
    return preview if len(preview) <= width else preview[: width - 1] + "…"


def _now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


def make_context(config: AppConfig, registry: Registry) -> PluginContext:
    return PluginContext(config=config, load_plugin=registry.create)


def pick_available(
    slot: str,
    chosen: list[str],
    label: str,
    registry: Registry,
    ctx: PluginContext,
    warnings: list[str],
) -> Any:
    """설정 순서대로 보면서 "설치돼 있고 지금 쓸 수 있는" 첫 플러그인을 고른다.

    예: classifier: [llm, noop] 인데 anthropic SDK가 없거나 키가 없으면 llm을 건너뛰고 noop을 쓴다.
    건너뛴 이유는 warnings에 적어 사용자에게 보여 준다(조용히 바뀌면 왜 안 되는지 모르니까).
    """
    skipped: list[str] = []
    for name in chosen:
        if name not in registry.plugins[slot]:
            skipped.append(f"'{name}' 설치 안 됨")
            continue
        plugin = registry.create(slot, name)
        check = getattr(plugin, "unavailable_reason", None)
        reason = check(ctx) if callable(check) else None
        if reason:
            skipped.append(f"'{name}' 못 씀: {reason}")
            continue
        if skipped:
            warnings.append(f"{label} '{name}'을(를) 대신 씁니다. ({'; '.join(skipped)})")
        return plugin
    if not any(n in registry.plugins[slot] for n in chosen):
        registry.create_first(slot, chosen)  # 설치 안내 오류를 낸다
    raise AlaseoError(f"쓸 수 있는 {label}가 없습니다: " + "; ".join(skipped))


def pick_classifier(
    config: AppConfig, registry: Registry, ctx: PluginContext, warnings: list[str]
) -> Classifier:
    return pick_available(
        "classifiers", config.plugins.classifier, "분류기", registry, ctx, warnings
    )


def decision_record(decision: Decision, config: AppConfig) -> dict[str, Any]:
    """처리 기록(events)에 남길 판단 내용. 비용은 설정의 가격으로 추정한다."""
    data: dict[str, Any] = {
        "destination": decision.destination,
        "exclude_reason": decision.exclude_reason,
        "confidence": decision.confidence,
        "runner_up": decision.runner_up,
        "summary": decision.summary,
        "subkind": decision.subkind,
        "value": decision.value,
        "tags": decision.tags,
        "reason": decision.reason,
    }
    if decision.model:
        data["model"] = decision.model
    if decision.usage:
        usage = decision.usage
        data["input_tokens"] = usage.input_tokens
        data["output_tokens"] = usage.output_tokens
        if usage.cache_read_input_tokens or usage.cache_creation_input_tokens:
            data["cache_read_tokens"] = usage.cache_read_input_tokens
            data["cache_write_tokens"] = usage.cache_creation_input_tokens
        cost = config.llm.estimate_cost(
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_input_tokens,
            usage.cache_creation_input_tokens,
        )
        if cost is not None:
            data["cost_usd"] = round(cost, 8)
    data.update(decision.meta)
    return data


class Alaseo:
    """설정, DB, 플러그인을 한데 묶은 본체. CLI·웹·MCP가 모두 이것을 부른다."""

    def __init__(self, config: AppConfig, registry: Registry | None = None):
        self.config = config
        self.registry = registry or Registry.discover(config.local_plugin_dir)
        self.ctx = make_context(config, self.registry)
        # 사용자에게 보여 줄 경고 (분류기 대체, 판단 실패 ...). CLI가 출력한다.
        self.warnings: list[str] = []
        self._classifier: Classifier | None = None
        self._retriever: Retriever | None = None
        self._filters: list | None = None
        self._defer_commit = False  # 가져오기 중에는 commit을 모아서 끝에 한 번만
        if not config.vault_path.exists():
            raise AlaseoError(
                f"vault가 없습니다: {config.vault_path}\n먼저 `alaseo init`을 실행하세요."
            )
        self.db = Database(config.db_path)

    def close(self) -> None:
        self.db.close()

    def _record(self, item_id: str, type: EventType, data: dict[str, Any] | None = None) -> None:
        self.db.add_event(Event(item_id=item_id, ts=_now(), type=type, data=data or {}))

    def _commit(self, message: str) -> None:
        if not self._defer_commit:
            vault.commit(self.config.vault_path, message)

    # ---- 거르개 (비밀값 검사) ----
    def screen(self, text: str) -> list[FilterHit]:
        """설정의 거르개를 모두 돌려 걸린 곳을 돌려준다. 거르개가 설치돼 있지 않으면 오류(조용히 넘기지 않음)."""
        if self._filters is None:
            self._filters = [self.registry.create("filters", n) for n in self.config.plugins.filter]
        hits: list[FilterHit] = []
        for plugin in self._filters:
            hits += plugin.check(text, self.ctx)
        return hits

    def _block(self, item: Item, text: str, hits: list[FilterHit]) -> Item:
        """막는다: 글은 지우고 가린 미리보기·규칙만 DB에 남긴다. vault·git·LLM에는 아무것도 안 간다."""
        rules = sorted({h.rule for h in hits})
        preview = mask(text, hits)
        blocked = item.model_copy(
            update={
                "raw_text": "",
                "text": "",
                "hint": None,
                "status": Status.BLOCKED,
                "summary": preview,
                "blocked_rules": rules,
                "updated_at": _now(),
            }
        )
        self.db.save(blocked)
        self._record(item.id, EventType.BLOCKED, {"rules": rules, "preview": preview})
        return blocked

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
        # vault에 쓰거나 LLM에 보내기 전에 검사한다. 던진 글, 뽑은 글, 힌트를 모두 본다.
        checked = "\n".join(t for t in (item.raw_text, item.text, item.hint or "") if t)
        hits = self.screen(checked)
        if hits:
            self._record(item.id, EventType.THROWN, {"source": source, "kind": kind})
            return self._block(item, checked, hits)

        item.note_path = vault.write_inbox_note(self.config, item)
        self.db.save(item)
        self._record(item.id, EventType.THROWN, {"source": source, "kind": kind, "hint": item.hint})
        self._commit(f"alaseo: {item.id} inbox에 들어옴")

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
    @property
    def classifier(self) -> Classifier:
        """한 번 고른 분류기를 계속 쓴다(경고도 한 번만)."""
        if self._classifier is None:
            self._classifier = pick_classifier(self.config, self.registry, self.ctx, self.warnings)
        return self._classifier

    def classify(self, item_id: str) -> Item:
        """inbox(또는 확인 필요)에 있는 자료를 다시 판단한다."""
        item = self.db.get(item_id)
        if item.status == Status.ROUTED:
            raise AlaseoError(f"{item.id}는 이미 '{item.destination}'(으)로 보냈습니다.")
        if item.status not in (Status.INBOX, Status.NEEDS_REVIEW):
            raise AlaseoError(
                f"{item.id}는 {item.status.value} 상태라 다시 판단하지 않습니다. "
                "직접 보내려면: alaseo route <id> <목적지>"
            )
        return self._classify(item)

    def classify_inbox(self) -> list[Item]:
        return [self._classify(item) for item in self.inbox()]

    def _classify(self, item: Item, exclude: ExcludeOption | None = None) -> Item:
        return self._apply(item, self._decide(item, exclude), exclude)

    def _decide(
        self, item: Item, exclude: ExcludeOption | None = None
    ) -> Decision | AlaseoError | None:
        """분류기에 묻기만 한다(DB·vault를 건드리지 않음). 그래서 여러 개를 동시에 물을 수 있다."""
        classifier = self.classifier
        try:
            if exclude is not None and getattr(classifier, "supports_exclude", False):
                return classifier.classify(
                    item, self.config.destinations, self.ctx, exclude=exclude
                )
            return classifier.classify(item, self.config.destinations, self.ctx)
        except AlaseoError as exc:
            return exc

    def _apply(
        self,
        item: Item,
        outcome: Decision | AlaseoError | None,
        exclude: ExcludeOption | None,
        low_confidence: str = "review",
        min_confidence: float | None = None,
    ) -> Item:
        """판단 결과를 반영한다: 자동으로 보냄 / 제외 / 확인 필요 / 판단 보류 / 오류.

        low_confidence="archive"(가져오기에서만): 확신이 낮으면 묻지 않고, 긴 자료는 '미분류' 폴더로,
        짧은 자료는 DB에만(skipped_short) 둔다. 지난 자료 수백 개를 하나하나 묻지 않으려는 것이다.
        """
        classifier = self.classifier
        if isinstance(outcome, AlaseoError):
            # 네트워크·키·API 오류 등. 자료는 inbox에 남기고 기록만 한다.
            self._record(
                item.id, EventType.ERROR, {"classifier": classifier.name, "error": str(outcome)}
            )
            self.warnings.append(f"{item.id} 판단 실패 (inbox에 남김): {outcome}")
            return self._keep_in_inbox(item)

        if outcome is None:
            self._record(item.id, EventType.CLASSIFIED, {"classifier": classifier.name})
            return self._keep_in_inbox(item)  # 판단 보류: inbox에 남는다

        decision = outcome
        record = {"classifier": classifier.name} | decision_record(decision, self.config)
        self._record(item.id, EventType.CLASSIFIED, record)

        problem = self._why_not_route(decision, exclude, min_confidence)
        if problem is None and decision.destination == EXCLUDE:
            return self._exclude(item, decision)
        if problem is None:
            return self.route(item.id, decision.destination, decision=decision)
        if problem == "low_confidence" and low_confidence == "archive":
            if len((item.text or item.raw_text).strip()) >= self.config.import_.archive_min_chars:
                return self._archive(item, decision, exclude)
            return self._skip_short(item, decision, exclude)

        # 확신이 낮거나 설정에 없는 목적지를 말함 → 보내지 않고 사용자에게 묻는다.
        # 모델의 제안(suggestion, runner_up)은 남겨 두어 확인할 때 참고한다.
        item = item.model_copy(update=self._decision_fields(decision, exclude))
        item.status = Status.NEEDS_REVIEW
        item.updated_at = _now()
        item.note_path = vault.write_inbox_note(self.config, item)  # frontmatter의 status도 맞춘다
        self.db.save(item)
        self._record(
            item.id,
            EventType.NEEDS_REVIEW,
            {
                "why": problem,
                "min_confidence": min_confidence or self.config.routing.min_confidence,
            },
        )
        self._commit(f"alaseo: {item.id} 확인 필요")
        return item

    def _keep_in_inbox(self, item: Item) -> Item:
        """inbox에 남긴다. 가져오기처럼 아직 노트가 없으면 이때 inbox 노트를 쓴다."""
        if item.note_path is None:
            item.note_path = vault.write_inbox_note(self.config, item)
            self.db.save(item)
            self._commit(f"alaseo: {item.id} inbox에 들어옴")
        return item

    def _exclude(self, item: Item, decision: Decision) -> Item:
        """제외: DB에만 남긴다. vault 노트는 쓰지 않고, 있었다면 지운다."""
        excluded = item.model_copy(
            update=self._decision_fields(decision, None)
            | {
                "status": Status.EXCLUDED,
                "exclude_reason": decision.exclude_reason,
                "suggestion": EXCLUDE,
                "updated_at": _now(),
            }
        )
        if item.note_path:
            vault.remove_note(self.config, item.note_path)
            excluded.note_path = None
            self._commit(f"alaseo: {item.id} 제외")
        self.db.save(excluded)
        self._record(
            item.id,
            EventType.EXCLUDED,
            {"reason": decision.exclude_reason, "confidence": decision.confidence},
        )
        return excluded

    def _guess_tag(self, decision: Decision) -> str:
        guess = decision.destination
        if decision.destination == EXCLUDE and decision.exclude_reason:
            guess = f"{EXCLUDE}({decision.exclude_reason})"
        return f"추측:{guess}"

    def _archive(self, item: Item, decision: Decision, exclude: ExcludeOption | None) -> Item:
        """확신이 낮은 긴 지난 자료 → vault의 '미분류' 폴더. 모델의 첫 짐작은 '추측:<목적지>' 태그로."""
        fields = self._decision_fields(decision, exclude)
        fields["tags"] = [*fields["tags"], self._guess_tag(decision)]
        archived = item.model_copy(
            update=fields | {"status": Status.ARCHIVED, "updated_at": _now()}
        )
        archived.note_path = vault.write_note(self.config, archived, ARCHIVE)
        if item.note_path and item.note_path != archived.note_path:
            vault.remove_note(self.config, item.note_path)
        self.db.save(archived)
        self._record(
            item.id,
            EventType.ARCHIVED,
            {"guess": decision.destination, "confidence": decision.confidence},
        )
        self._commit(f"alaseo: {item.id} → {ARCHIVE}")
        return archived

    def _skip_short(self, item: Item, decision: Decision, exclude: ExcludeOption | None) -> Item:
        """확신이 낮은 짧은 지난 자료 → DB에만 둔다 (vault 노트 없음)."""
        fields = self._decision_fields(decision, exclude)
        fields["tags"] = [*fields["tags"], self._guess_tag(decision)]
        skipped = item.model_copy(
            update=fields | {"status": Status.SKIPPED_SHORT, "updated_at": _now()}
        )
        if item.note_path:
            vault.remove_note(self.config, item.note_path)
            skipped.note_path = None
            self._commit(f"alaseo: {item.id} 짧아서 DB에만")
        self.db.save(skipped)
        self._record(
            item.id,
            EventType.SKIPPED_SHORT,
            {"guess": decision.destination, "confidence": decision.confidence},
        )
        return skipped

    def _why_not_route(
        self,
        decision: Decision,
        exclude: ExcludeOption | None = None,
        min_confidence: float | None = None,
    ) -> str | None:
        """자동으로 보내면 안 되는 이유. 보내도 되면 None.

        분류기(LLM)의 말을 그대로 믿지 않고 core가 한 번 더 확인한다. 프롬프트 인젝션으로
        엉뚱한 이름이 나와도, 설정에 있는 목적지가 아니면 절대 보내지 않는다.
        '제외'는 가져오기에서 허락했을 때만 받아들인다.
        """
        allowed_exclude = exclude is not None and decision.destination == EXCLUDE
        if self.config.destination(decision.destination) is None and not allowed_exclude:
            return "unknown_destination"
        if min_confidence is None:
            min_confidence = self.config.routing.min_confidence
        if decision.confidence < min_confidence:
            return "low_confidence"
        return None

    def _decision_fields(
        self, decision: Decision, exclude: ExcludeOption | None = None
    ) -> dict[str, Any]:
        def known(name: str) -> bool:
            return self.config.destination(name) is not None

        suggestion = decision.destination if known(decision.destination) else None
        if exclude is not None and decision.destination == EXCLUDE:
            suggestion = EXCLUDE  # 확인 화면에서 "제외할까요?"로 보인다
        return {
            "tags": decision.tags,
            "summary": decision.summary,
            "subkind": decision.subkind,
            "value": decision.value,
            "suggestion": suggestion,
            "exclude_reason": decision.exclude_reason,
            "confidence": decision.confidence,
            "runner_up": decision.runner_up
            if decision.runner_up and known(decision.runner_up)
            else None,
        }

    # ---- 목적지로 보내기 ----
    def route(
        self,
        item_id: str,
        destination_name: str,
        *,
        decision: Decision | None = None,
        move: bool = False,
    ) -> Item:
        """목적지로 보낸다. decision이 없으면 사람이 직접 보낸 것으로 기록한다(정답 라벨).

        move=True면 이미 보낸 자료도 다른 목적지로 옮긴다 (텔레그램의 [다른 곳으로] 버튼).
        """
        destination = self.config.destination(destination_name)
        if destination is None:
            names = ", ".join(d.name for d in self.config.destinations)
            raise AlaseoError(
                f"'{destination_name}' 목적지는 설정에 없습니다. 가능한 목적지: {names}"
            )

        item = self.db.get(item_id)
        if item.status == Status.ROUTED and item.destination == destination.name and move:
            return item  # 이미 거기 있다
        if item.status == Status.ROUTED and not move:
            raise AlaseoError(
                f"{item.id}는 이미 '{item.destination}'(으)로 보냈습니다. "
                f"옮기려면: alaseo route {item.id} {destination.name} --move"
            )
        if item.status == Status.BLOCKED:
            raise AlaseoError(
                f"{item.id}는 비밀값이 보여 막힌 자료라 글이 저장돼 있지 않습니다. "
                "비밀값을 지우고 다시 던지세요."
            )

        updates: dict = {
            "status": Status.ROUTED,
            "destination": destination.name,
            "updated_at": _now(),
        }
        if item.status == Status.EXCLUDED:
            updates["exclude_reason"] = None  # 제외에서 건져 냄
        if decision is not None:
            updates |= self._decision_fields(decision)
        else:
            # 사람이 고름: '추측:…' 태그는 더 필요 없다. 다른 곳으로 보냈으면 모델의 세부 종류도 지운다
            updates["tags"] = [t for t in item.tags if not t.startswith("추측:")]
            if item.suggestion != destination.name:
                updates["subkind"] = None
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
        if decision is not None:
            self._record(
                item.id,
                EventType.ROUTED,
                {"destination": destination.name, "confidence": decision.confidence},
            )
        else:
            # 사람이 고른 목적지 = 정답. 모델 제안과 같았는지도 남겨 두면 나중에 정확도를 잴 수 있다.
            self._record(
                item.id,
                EventType.MANUAL_ROUTE,
                {
                    "destination": destination.name,
                    "previous_status": item.status.value,
                    "previous_destination": item.destination,
                    "suggestion": item.suggestion,
                    "runner_up": item.runner_up,
                    "confidence": item.confidence,
                    "agreed_with_model": (
                        item.suggestion == destination.name if item.suggestion else None
                    ),
                },
            )
        self._commit(f"alaseo: {item.id} → {destination.name}")
        return routed

    def _is_vault_file(self, location: str) -> bool:
        path = Path(location)
        return not path.is_absolute() and (self.config.vault_path / path).is_file()

    # ---- 가져오기 ----
    def file_input(self, name: str) -> FileInput:
        plugin = self.registry.create("inputs", name)
        if not callable(getattr(plugin, "read", None)):
            raise AlaseoError(f"입력 플러그인 '{name}'은 파일 가져오기(read)를 지원하지 않습니다.")
        return plugin

    def read_records(self, name: str, path: Path) -> list[ImportRecord]:
        if not path.is_file():
            raise AlaseoError(f"파일이 없습니다: {path}")
        return list(self.file_input(name).read(path, self.ctx))

    def exclude_option(self) -> ExcludeOption | None:
        settings = self.config.import_
        if not settings.allow_exclude:
            return None
        return ExcludeOption(rules=settings.exclude_rules, reasons=list(settings.exclude_reasons))

    def prompt_tokens(self, cand: Candidate, source: str) -> tuple[int, int]:
        """이 자료를 판단할 때 보낼 (고정 부분, 바뀌는 부분) 입력 토큰 어림값.

        고정 부분 = 시스템 프롬프트 + 답 형식(스키마). 분류기가 prompt_parts를 안 주면 (0, 0).
        """
        prompt_parts = getattr(self.classifier, "prompt_parts", None)
        if not callable(prompt_parts):
            return 0, 0
        item = self._new_import_item(cand, source)
        system, user = prompt_parts(
            item, self.config.destinations, self.ctx, exclude=self.exclude_option()
        )
        return estimate_tokens(system) + SCHEMA_OVERHEAD_TOKENS, estimate_tokens(user)

    def keep_import_file(self, source: str, path: Path) -> tuple[str, bool]:
        """가져온 내보내기 파일 원본을 <vault>/files/imports/에 그대로 복사하고 sha256을 남긴다.

        (vault 안 상대 경로, 새로 복사했는지). 같은 sha256이 이미 있으면 복사하지 않는다.
        files/는 git에 넣지 않는다.
        """
        digest = vault.sha256_file(path)
        known = self.db.import_file(digest)
        if known is not None:
            return known["path"], False
        folder = self.config.vault_path / vault.FILES_DIR / "imports"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{digest[:12]}-{vault.safe_filename(path.name, 'export')}"
        shutil.copyfile(path, target)
        relative = target.relative_to(self.config.vault_path).as_posix()
        self.db.add_import_file(digest, source, path.name, relative, _now())
        return relative, True

    def run_import(
        self,
        plan: ImportPlan,
        source: str,
        on_item: Callable[[Item], None] | None = None,
    ) -> list[Item]:
        """계획대로 가져온다: 막힌 것은 DB에만 기록, 나머지는 판단해서 보내거나 제외하거나 inbox에.

        판단(API 호출)은 import.concurrency개씩 동시에 하고, DB·vault 쓰기는 이 스레드에서만 한다
        (SQLite 연결은 한 스레드에서만 쓰는 것이 안전하다). git commit은 끝에 한 번만 한다.
        중간에 멈추면 아직 판단하지 않은 메시지는 기록되지 않으므로, 다시 가져오면 이어서 한다.
        """
        exclude = self.exclude_option()
        policy = self.config.import_.low_confidence
        results: list[Item] = []
        self._defer_commit = True
        try:
            for cand, hits in plan.blocked:
                item = self._new_import_item(cand, source)
                self._record(item.id, EventType.THROWN, {"source": source, "kind": "text"})
                blocked = self._block(item, cand.text, hits)
                self.db.add_source_keys(item.id, source, cand.keys)
                results.append(blocked)
                if on_item:
                    on_item(blocked)

            if plan.to_classify:
                _ = self.classifier  # 분류기를 먼저 고른다 (경고도 한 번만, 스레드 밖에서)
            items = [self._new_import_item(c, source) for c in plan.to_classify]
            workers = self.config.import_.concurrency
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(self._decide, item, exclude): (item, cand)
                           for item, cand in zip(items, plan.to_classify, strict=True)}  # fmt: skip
                for future in as_completed(futures):
                    item, cand = futures[future]
                    self.db.save(item)
                    self.db.add_source_keys(item.id, source, cand.keys)
                    self._record(
                        item.id,
                        EventType.THROWN,
                        {"source": source, "kind": "text", "messages": cand.messages},
                    )
                    done = self._apply(
                        item,
                        future.result(),
                        exclude,
                        policy,
                        min_confidence=self.config.import_.min_confidence,
                    )
                    results.append(done)
                    if on_item:
                        on_item(done)
        finally:
            self._defer_commit = False
            vault.commit(self.config.vault_path, f"alaseo: {source}에서 {len(results)}개 가져옴")
        return sorted(results, key=lambda i: i.created_at)

    def _new_import_item(self, cand: Candidate, source: str) -> Item:
        created = cand.created_at
        if created.tzinfo is None:
            created = created.astimezone()  # 파일의 시간은 이 컴퓨터의 시간대로 본다
        item = Item(
            id=new_item_id(created),
            created_at=created,
            source=source,
            kind="text",
            raw_text=cand.text,
        )
        item.text = self._extractor_for("text").extract(item, self.ctx)
        if cand.context_before or cand.context_after:
            item.context = ItemContext(before=cand.context_before, after=cand.context_after)
        return item

    # ---- 파일 받기 (사진·문서·음성) ----
    def save_file(
        self,
        data: bytes,
        *,
        filename: str,
        source: str,
        kind: str,
        caption: str | None = None,
    ) -> Item:
        """파일 원본을 <vault>/files/<source>/에 그대로 저장하고 '추출 대기' 자료를 만든다.

        글 뽑기(사진 OCR, PDF 글자 ...)는 다음 단계에서 한다. 설명(caption)은 힌트로 둔다.
        파일 이름과 설명도 비밀값 검사를 한다. 걸리면 파일을 저장하지 않고 막는다.
        """
        now = _now()
        item = Item(
            id=new_item_id(now),
            created_at=now,
            source=source,
            kind=kind,
            hint=(caption or "").strip() or None,
        )
        checked = "\n".join(t for t in (filename, item.hint or "") if t)
        hits = self.screen(checked)
        if hits:
            self._record(item.id, EventType.THROWN, {"source": source, "kind": kind})
            return self._block(item, checked, hits)
        item.original_path = vault.store_original(
            self.config, data, source, f"{item.id}-{vault.safe_filename(filename)}"
        )
        item.status = Status.PENDING_EXTRACTION
        self.db.save(item)
        self._record(item.id, EventType.THROWN, {"source": source, "kind": kind, "hint": item.hint})
        self._record(
            item.id, EventType.FILE_SAVED, {"path": item.original_path, "bytes": len(data)}
        )
        return item

    # ---- 조회 ----
    def inbox(self) -> list[Item]:
        return self.db.list_by_status(Status.INBOX, Status.NEEDS_REVIEW)

    def blocked(self) -> list[Item]:
        return self.db.list_by_status(Status.BLOCKED)

    def excluded(self, *, include_skipped: bool = False) -> list[Item]:
        if include_skipped:
            return self.db.list_by_status(Status.EXCLUDED, Status.SKIPPED_SHORT)
        return self.db.list_by_status(Status.EXCLUDED)

    def archived(self) -> list[Item]:
        return self.db.list_by_status(Status.ARCHIVED)

    def pending_files(self) -> list[Item]:
        return self.db.list_by_status(Status.PENDING_EXTRACTION)

    def get(self, item_id: str) -> Item:
        return self.db.get(item_id)

    # ---- 검색 ----
    @property
    def retriever(self) -> Retriever:
        if self._retriever is None:
            self._retriever = pick_available(
                "retrievers", self.config.plugins.retriever, "검색기",
                self.registry, self.ctx, self.warnings,
            )  # fmt: skip
        return self._retriever

    def sync_index(self) -> tuple[int, int]:
        """DB와 검색 색인을 맞춘다. 바뀐 자료만 다시 넣는다. (넣은 수, 뺀 수)를 돌려준다.

        자료마다 '지문'(색인에 들어가는 내용의 해시)을 index_state에 남겨 두고 지금 DB와 비교한다.
        검색기의 fingerprint(토크나이저 등)도 지문에 섞여서, 그게 바뀌면 전부 다시 색인된다.
        """
        retriever = self.retriever
        fingerprint = getattr(retriever, "fingerprint", None)
        method = fingerprint(self.ctx) if callable(fingerprint) else retriever.name
        current = {
            item.id: (item, _index_sig(item, method))
            for item in self.db.list_by_status(*SEARCHABLE)
        }
        indexed = self.db.index_signatures(retriever.name)
        changed = [item for item_id, (item, sig) in current.items() if indexed.get(item_id) != sig]
        removed = [item_id for item_id in indexed if item_id not in current]
        if changed:
            retriever.add(changed, self.ctx)
        if removed:
            retriever.remove(removed, self.ctx)
        if changed or removed:
            self.db.set_index_signatures(
                retriever.name, {i.id: current[i.id][1] for i in changed}, removed
            )
        return len(changed), len(removed)

    def rebuild_index(self) -> int:
        """색인을 지우고 처음부터 다시 만든다. 넣은 수를 돌려준다."""
        retriever = self.retriever
        indexed = list(self.db.index_signatures(retriever.name))
        if indexed:
            retriever.remove(indexed, self.ctx)
            self.db.set_index_signatures(retriever.name, {}, indexed)
        return self.sync_index()[0]

    def search(
        self, query: str, k: int = 10, *, include_excluded: bool = False
    ) -> list[SearchResult]:
        """질문으로 자료를 찾는다. 검색 전에 색인을 맞춘다.

        '제외'된 자료는 기본으로 빼고 보여 준다(include_excluded로 포함).
        """
        query = query.strip()
        if not query:
            return []
        self.sync_index()
        # 제외된 것을 걸러 낼 몫까지 넉넉히 받아 온다
        hits = self.retriever.search(query, k if include_excluded else k * 2 + 10, self.ctx)
        results: list[SearchResult] = []
        for hit in hits:
            if not self.db.exists(hit.item_id):
                continue
            item = self.db.get(hit.item_id)
            if item.status == Status.EXCLUDED and not include_excluded:
                continue
            results.append(SearchResult(item=item, score=hit.score, rank=len(results) + 1))
            if len(results) == k:
                break
        return results

    def ask(self, question: str, k: int = 5) -> answer.Answer:
        """질문에 내 메모를 근거로 답한다 (RAG). 검색 상위 k개를 LLM에게 주고 출처를 달아 답하게 한다."""
        question = question.strip()
        if not question:
            raise AlaseoError("질문이 비었습니다.")
        if self.screen(question):
            raise AlaseoError("질문에 비밀값으로 보이는 것이 있어 LLM에 보내지 않았습니다.")
        results = self.search(question, k)
        if not results:
            return answer.Answer(
                question=question,
                text="관련 메모를 찾지 못했습니다. 다른 낱말로 물어보세요.",
                enough=False,
                sources=[],
                candidates=[],
            )
        provider = self.ctx.provider()
        reason = provider.unavailable_reason(self.ctx)
        if reason:
            raise AlaseoError(f"답을 쓸 모델을 쓸 수 없습니다: {reason}")
        completion = provider.complete_json(
            system=answer.SYSTEM,
            user=answer.build_user_prompt(question, results, _now().date()),
            schema=answer.SCHEMA,
            ctx=self.ctx,
        )
        text, sources = answer.pick_sources(completion.data, results)
        usage = completion.usage
        return answer.Answer(
            question=question,
            text=text,
            enough=bool(completion.data.get("enough", True)) and bool(sources),
            sources=sources,
            candidates=results,
            model=completion.model,
            usage=usage,
            cost_usd=self.config.llm.estimate_cost(
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_input_tokens,
                usage.cache_creation_input_tokens,
            ),
        )

    def history(self, item_id: str) -> list[Event]:
        return self.db.events(item_id=self.db.get(item_id).id)


# 검색 색인에 넣는 자료. 막힌 것(글을 저장 안 함)과 추출 대기(아직 글이 없음)는 뺀다.
SEARCHABLE = (
    Status.ROUTED,
    Status.ARCHIVED,
    Status.SKIPPED_SHORT,
    Status.INBOX,
    Status.NEEDS_REVIEW,
    Status.EXCLUDED,
)


def _index_sig(item: Item, method: str) -> str:
    """색인에 들어가는 내용의 지문. 이 중 하나라도 바뀌면 다시 색인한다."""
    payload = [method, item.status.value, item.text or item.raw_text, item.summary, item.tags,
               item.destination, item.subkind]  # fmt: skip
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()
