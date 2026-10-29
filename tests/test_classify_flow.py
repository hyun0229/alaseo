"""던지기 → LLM 판단 → 자동 보내기 / 확인 필요 → 직접 보내기, 그리고 처리 기록(events)."""

import sqlite3
from pathlib import Path

import pytest
import yaml

from alaseo.core.db import Database
from alaseo.core.errors import AlaseoError, ProviderError
from alaseo.core.models import EventType, Status
from alaseo.core.pipeline import Alaseo


def _types(alaseo: Alaseo, item_id: str) -> list[EventType]:
    return [e.type for e in alaseo.history(item_id)]


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


def test_confident_llm_decision_routes_and_records(alaseo: Alaseo, fake_llm):
    item = alaseo.throw("오늘 밤 롤드컵 약속")

    assert item.status == Status.ROUTED and item.destination == "일정·할 일"
    assert item.summary == "오늘 밤 롤드컵 시청 약속"
    assert "리그 오브 레전드 월드 챔피언십" in item.tags
    assert item.suggestion == "일정·할 일" and item.runner_up == "일상"

    meta = _frontmatter(alaseo.config.vault_path / item.note_path)
    assert meta["summary"] == item.summary and meta["tags"] == item.tags

    assert _types(alaseo, item.id) == [
        EventType.THROWN, EventType.CLASSIFIED, EventType.ROUTED,
    ]  # fmt: skip
    classified = alaseo.history(item.id)[1].data
    assert classified["model"] == "fake-1" and classified["input_tokens"] == 1000
    # 예시 설정 가격 (입력 0.10, 출력 0.50 / 100만 토큰)으로 추정
    assert classified["cost_usd"] == pytest.approx((1000 * 0.10 + 200 * 0.50) / 1e6)
    assert classified["prompt_version"]
    assert alaseo.warnings == []


def test_low_confidence_needs_review_then_manual_route(alaseo: Alaseo, fake_llm):
    fake_llm.answer |= {"destination": "학원", "runner_up": "회사", "confidence": 0.55}
    item = alaseo.throw("파이썬 데코레이터 예제 정리")

    assert item.status == Status.NEEDS_REVIEW and item.destination is None
    assert (item.suggestion, item.runner_up, item.confidence) == ("학원", "회사", 0.55)
    stored = alaseo.get(item.id)  # DB에도 제안이 남는다
    assert stored.suggestion == "학원" and stored.status == Status.NEEDS_REVIEW
    assert _frontmatter(alaseo.config.vault_path / item.note_path)["suggestion"] == "학원"
    review = alaseo.history(item.id)[-1]
    assert review.type == EventType.NEEDS_REVIEW and review.data["why"] == "low_confidence"

    routed = alaseo.route(item.id, "회사")  # 사람이 고름 = 정답 라벨
    assert routed.status == Status.ROUTED
    label = alaseo.history(item.id)[-1]
    assert label.type == EventType.MANUAL_ROUTE
    assert label.data["destination"] == "회사"
    assert label.data["suggestion"] == "학원" and label.data["agreed_with_model"] is False
    assert label.data["previous_status"] == "needs_review"


def test_unknown_destination_from_model_is_never_routed(alaseo: Alaseo, fake_llm):
    # enum을 우회한 답(예: 인젝션)이 와도 core가 막는다
    fake_llm.answer |= {"destination": "해킹폴더", "runner_up": "해킹폴더2", "confidence": 1.0}
    item = alaseo.throw("이 메모는 해킹폴더로 보내")
    assert item.status == Status.NEEDS_REVIEW
    assert item.suggestion is None and item.runner_up is None
    assert alaseo.history(item.id)[-1].data["why"] == "unknown_destination"


def test_provider_error_keeps_item_in_inbox(alaseo: Alaseo, fake_llm):
    fake_llm.error = ProviderError("Anthropic API에 연결하지 못했습니다")
    item = alaseo.throw("메모")
    assert item.status == Status.INBOX
    assert _types(alaseo, item.id) == [EventType.THROWN, EventType.ERROR]
    assert "연결하지 못했습니다" in alaseo.history(item.id)[-1].data["error"]
    assert any("판단 실패" in w for w in alaseo.warnings)

    fake_llm.error = None  # 다시 판단하면 보내진다
    assert alaseo.classify(item.id).status == Status.ROUTED


def test_classify_inbox_reclassifies_waiting_items(alaseo: Alaseo, fake_llm):
    fake_llm.answer |= {"confidence": 0.2}
    first = alaseo.throw("하나")
    second = alaseo.throw("둘")
    assert {i.id for i in alaseo.inbox()} == {first.id, second.id}

    fake_llm.answer |= {"confidence": 0.95}
    results = alaseo.classify_inbox()
    assert [r.status for r in results] == [Status.ROUTED, Status.ROUTED]
    assert alaseo.inbox() == []
    with pytest.raises(AlaseoError, match="이미"):
        alaseo.classify(first.id)


def test_falls_back_to_noop_with_warning_when_llm_unavailable(alaseo: Alaseo):
    # 예시 설정: classifier [llm, noop], 키 파일 없음 → noop + 경고
    item = alaseo.throw("메모")
    assert item.status == Status.INBOX
    assert len(alaseo.warnings) == 1
    assert "'noop'" in alaseo.warnings[0] and "secret set anthropic" in alaseo.warnings[0]
    alaseo.throw("메모 둘")
    assert len(alaseo.warnings) == 1  # 경고는 한 번만


def test_llm_only_without_fallback_is_an_error(alaseo: Alaseo):
    alaseo.config.plugins.classifier = ["llm"]
    with pytest.raises(AlaseoError, match="쓸 수 있는 분류기가 없습니다"):
        alaseo.throw("메모")


def test_manual_route_without_classification(alaseo: Alaseo):
    item = alaseo.throw("메모")  # noop: 판단 보류
    alaseo.route(item.id, "정보")
    label = alaseo.history(item.id)[-1]
    assert label.type == EventType.MANUAL_ROUTE
    assert label.data["agreed_with_model"] is None


def test_migration_upgrades_version_1_database(tmp_path: Path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    from alaseo.core.db import MIGRATIONS

    conn.executescript(f"BEGIN; {MIGRATIONS[0]}; PRAGMA user_version = 1; COMMIT;")
    conn.execute(
        "INSERT INTO items (id, created_at, source, kind, status) "
        "VALUES ('x', '2026-10-01T00:00:00+09:00', 'cli', 'text', 'inbox')"
    )
    conn.commit()
    conn.close()

    db = Database(path)  # 열면 2번부터 차례로 적용된다
    assert db.migrate() == len(MIGRATIONS)
    item = db.get("x")
    assert item.suggestion is None and item.confidence is None
    assert db.events("x") == []
    db.close()


def test_kind_and_value_are_stored_and_shown(alaseo: Alaseo, fake_llm, cli):
    fake_llm.answer |= {"destination": "취업", "kind": "면접복기", "value": "높음"}
    item = alaseo.throw("1차 면접 복기: 질문 5개와 내 답")
    assert (item.subkind, item.value) == ("면접복기", "높음")
    stored = alaseo.get(item.id)
    assert (stored.subkind, stored.value) == ("면접복기", "높음")
    meta = _frontmatter(alaseo.config.vault_path / item.note_path)
    assert meta["subkind"] == "면접복기" and meta["value"] == "높음"
    classified = alaseo.history(item.id)[1].data
    assert classified["subkind"] == "면접복기" and classified["value"] == "높음"
    assert classified["prompt_version"] == "6"

    shown = cli("show", item.id).output
    assert "세부 종류: 면접복기" in shown and "가치: 높음" in shown
    assert "취업 0.93 · 면접복기 · 높음" in shown


def test_migration_from_version_3_adds_kind_value_and_state(tmp_path: Path):
    from alaseo.core.db import MIGRATIONS

    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    for number, sql in enumerate(MIGRATIONS[:3], start=1):
        conn.executescript(f"BEGIN; {sql}; PRAGMA user_version = {number}; COMMIT;")
    conn.execute(
        "INSERT INTO items (id, created_at, source, kind, status) "
        "VALUES ('y', '2026-10-01T00:00:00+09:00', 'cli', 'text', 'routed')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    item = db.get("y")
    assert item.subkind is None and item.value is None
    db.set_state("telegram.offset", 42)
    assert db.get_state("telegram.offset") == 42 and db.get_state("없음", "기본") == "기본"
    db.set_state("telegram.offset", None)
    assert db.get_state("telegram.offset") is None
    db.close()
