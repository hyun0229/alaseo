"""가져오기: 규칙으로 거르기 → 비밀값 막기 → 판단(제외 포함) → 다시 가져와도 겹치지 않기.

대화는 모두 지어낸 합성 데이터다. LLM은 가짜 공급자를 쓴다.
"""

import hashlib
import subprocess
from datetime import date, datetime
from pathlib import Path

import pytest

from alaseo.core.config import EXCLUDE
from alaseo.core.importer import (
    Candidate,
    merge_bursts,
    near_duplicates,
    plan_import,
    source_key,
    stratified_sample,
)
from alaseo.core.models import EventType, ImportRecord, Status
from alaseo.core.pipeline import Alaseo
from alaseo.plugins.llm_classifier import build_schema, build_system_prompt


def _rec(ts: str, text: str, kind: str = "text") -> ImportRecord:
    return ImportRecord(created_at=datetime.fromisoformat(ts), text=text, sender="나", kind=kind)


RECORDS = [
    _rec("2023-03-01T10:00", "파이썬 for문 예제 만들기"),
    _rec("2023-03-01T10:01", "사진", kind="photo"),
    _rec("2023-03-01T10:02", "파일: 자료.pdf", kind="file"),
    _rec("2023-03-02T09:00", "   "),
    _rec("2023-03-02T09:30", "오늘의 브리핑이 도착했어요."),
    _rec("2023-03-03T08:00", "같은 메모"),
    _rec("2024-05-01T08:00", "같은 메모"),
    _rec("2024-05-01T08:01", "바로 이어서 쓴 메모"),
    _rec("2024-06-01T12:00", "와이파이 비번 87654321"),
    _rec("2025-01-01T00:00", "ㅋㅋㅋㅋ"),
]


def _plan(alaseo: Alaseo, records=RECORDS, **kwargs):
    alaseo.config.import_.drop_patterns = [r"^오늘의 브리핑이 도착했어요\.?$"]
    return plan_import(
        records,
        config=alaseo.config,
        known_keys=alaseo.db.known_source_keys("kakaotalk"),
        screen=alaseo.screen,
        prompt_tokens=lambda c: alaseo.prompt_tokens(c, "kakaotalk"),
        **kwargs,
    )


def test_plan_counts_each_rule(alaseo: Alaseo):
    plan = _plan(alaseo)
    steps = dict(plan.steps)
    assert plan.total == 10
    assert steps["사진·동영상·이모티콘 등 알림"] == 1
    assert steps["'파일: 이름'만 있는 메시지"] == 1
    assert steps["빈 메시지"] == 1
    assert steps["drop_patterns에 맞음"] == 1
    assert steps["같은 글 중복 (최신만 남김)"] == 1
    assert steps["비밀값 의심 → 막힘(blocked)"] == 1
    assert plan.blocked_by_rule == {"labeled_secret": 1}
    texts = [c.text for c in plan.to_classify]
    assert texts == ["파이썬 for문 예제 만들기", "같은 메모", "바로 이어서 쓴 메모", "ㅋㅋㅋㅋ"]
    assert plan.to_classify[1].created_at.year == 2024  # 중복은 최신 것을 남긴다
    assert plan.merge_preview == {1: 1, 2: 1}  # 08:00, 08:01이 묶일 수 있다
    # 예시 설정에는 llm 분류기가 있지만 키가 없으면 noop → 토큰 0. 가짜 공급자를 쓰면 어림값이 나온다
    assert plan.est_input_tokens >= 0


def test_plan_since_limit_and_merge(alaseo: Alaseo):
    plan = _plan(alaseo, since=date(2024, 1, 1), merge_within=2)
    texts = [c.text for c in plan.to_classify]
    assert texts == ["같은 메모\n바로 이어서 쓴 메모", "ㅋㅋㅋㅋ"]
    assert plan.to_classify[0].messages == 2 and len(plan.to_classify[0].keys) == 2

    limited = _plan(alaseo, limit=1)
    assert [c.text for c in limited.to_classify] == ["파이썬 for문 예제 만들기"]


def test_merge_bursts_uses_gap_from_previous_message():
    t = datetime(2025, 1, 1, 9, 0)
    cands = [Candidate(t.replace(minute=m), str(m), [str(m)]) for m in (0, 1, 2, 5)]
    merged = merge_bursts(cands, 1)
    assert [c.text for c in merged] == ["0\n1\n2", "5"]
    assert cands[0].text == "0"  # 원본은 바꾸지 않는다


def test_stratified_sample_is_deterministic_and_spread_over_years():
    cands = [
        Candidate(datetime(year, 1 + i % 12, 1), f"{year}-{i}", [f"{year}-{i}"])
        for year, n in [(2022, 50), (2023, 100), (2024, 30), (2025, 5)]
        for i in range(n)
    ]
    first = stratified_sample(cands, 20, seed=7)
    again = stratified_sample(cands, 20, seed=7)
    assert [c.text for c in first] == [c.text for c in again]
    assert len(first) == 20
    years = [c.created_at.year for c in first]
    assert set(years) == {2022, 2023, 2024, 2025}  # 적은 해도 빠지지 않는다
    assert years.count(2023) > years.count(2022) > years.count(2025)
    assert first == sorted(first, key=lambda c: c.created_at)
    assert stratified_sample(cands, 1000, seed=1) == cands


def test_source_key_is_stable_and_timezone_free():
    a = _rec("2025-01-01T09:00", "메모")
    b = ImportRecord(
        created_at=datetime.fromisoformat("2025-01-01T09:00+09:00"), text="메모 ", sender="나"
    )
    assert source_key(a) == source_key(b)
    assert source_key(a) != source_key(_rec("2025-01-01T09:01", "메모"))


def _answer_by_text(user: str) -> dict:
    base = {"runner_up": None, "summary": "요약", "tags": ["태그"], "reason": "이유"}
    if "ㅋㅋㅋ" in user:
        return base | {"destination": EXCLUDE, "confidence": 0.95, "exclude_reason": "무의미"}
    if "for문" in user:
        return base | {"destination": "학원", "confidence": 0.9, "exclude_reason": None}
    return base | {"destination": "아이디어", "confidence": 0.4, "exclude_reason": None}


def test_run_import_routes_excludes_blocks_and_skips_on_reimport(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.allow_exclude = True
    alaseo.config.import_.exclude_rules = "의미 없는 문자열은 제외"
    fake_llm.answer_for = _answer_by_text

    plan = _plan(alaseo)
    items = alaseo.run_import(plan, "kakaotalk")
    by_text = {i.text or i.summary: i for i in items}

    hakwon = by_text["파이썬 for문 예제 만들기"]
    assert hakwon.status == Status.ROUTED and hakwon.destination == "학원"
    assert hakwon.created_at.date() == date(2023, 3, 1)  # 원래 시간을 지킨다
    assert hakwon.source == "kakaotalk" and hakwon.id.startswith("20230301-1000")
    assert (alaseo.config.vault_path / hakwon.note_path).is_file()

    excluded = by_text["ㅋㅋㅋㅋ"]
    assert excluded.status == Status.EXCLUDED and excluded.exclude_reason == "무의미"
    assert excluded.note_path is None  # vault에 쓰지 않는다
    assert [i.id for i in alaseo.excluded()] == [excluded.id]

    review = by_text["같은 메모"]
    assert review.status == Status.NEEDS_REVIEW and review.note_path.startswith("inbox/")

    blocked = [i for i in items if i.status == Status.BLOCKED]
    assert len(blocked) == 1 and "87654321" not in blocked[0].summary
    assert len(fake_llm.calls) == 4  # 막힌 것은 LLM에 안 갔다
    # 가져오기에서는 '제외'를 고를 수 있다
    schema = fake_llm.calls[0]["schema"]
    assert EXCLUDE in schema["properties"]["destination"]["enum"]
    assert "의미 없는 문자열은 제외" in fake_llm.calls[0]["system"]

    vault = alaseo.config.vault_path
    log = subprocess.run(
        ["git", "-C", str(vault), "log", "--format=%s"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert log[0] == "alaseo: kakaotalk에서 5개 가져옴"  # commit은 끝에 한 번
    assert len(log) == 2  # vault 준비 + 가져오기
    all_notes = "".join(p.read_text(encoding="utf-8") for p in vault.rglob("*.md"))
    assert "ㅋㅋㅋㅋ" not in all_notes and "87654321" not in all_notes

    # 같은 파일을 다시 가져오면 모두 건너뛴다
    again = _plan(alaseo)
    assert dict(again.steps)["이미 가져온 메시지"] == 5
    assert dict(again.steps)["같은 글 중복 (최신만 남김)"] == 1
    assert again.to_classify == [] and again.blocked == []


def test_excluded_item_can_be_rescued_with_route(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.allow_exclude = True
    fake_llm.answer_for = _answer_by_text
    items = alaseo.run_import(_plan(alaseo), "kakaotalk")
    excluded = next(i for i in items if i.status == Status.EXCLUDED)

    rescued = alaseo.route(excluded.id, "일상")
    assert rescued.status == Status.ROUTED and rescued.exclude_reason is None
    assert (
        (alaseo.config.vault_path / rescued.note_path)
        .read_text(encoding="utf-8")
        .endswith("ㅋㅋㅋㅋ\n")
    )
    assert alaseo.history(excluded.id)[-1].type == EventType.MANUAL_ROUTE


def test_low_confidence_exclude_waits_for_user(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.allow_exclude = True
    fake_llm.answer |= {"destination": EXCLUDE, "confidence": 0.5, "exclude_reason": "기타"}
    plan = _plan(alaseo, records=[_rec("2025-01-01T00:00", "애매한 메모")])
    (item,) = alaseo.run_import(plan, "kakaotalk")
    assert item.status == Status.NEEDS_REVIEW
    assert item.suggestion == EXCLUDE and item.exclude_reason == "기타"


def test_exclude_is_not_allowed_unless_configured(alaseo: Alaseo, fake_llm):
    # allow_exclude: false(기본) → 스키마에 '제외'가 없고, 와도 core가 받아 주지 않는다
    fake_llm.answer |= {"destination": EXCLUDE, "confidence": 1.0}
    plan = _plan(alaseo, records=[_rec("2025-01-01T00:00", "메모")])
    (item,) = alaseo.run_import(plan, "kakaotalk")
    assert EXCLUDE not in fake_llm.calls[0]["schema"]["properties"]["destination"]["enum"]
    assert item.status == Status.NEEDS_REVIEW
    assert alaseo.history(item.id)[-1].data["why"] == "unknown_destination"


def test_throw_never_offers_exclude(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.allow_exclude = True  # 가져오기 설정이 켜져 있어도
    alaseo.throw("ㅋㅋㅋㅋ")
    call = fake_llm.calls[0]
    assert EXCLUDE not in call["schema"]["properties"]["destination"]["enum"]
    assert "exclude_reason" not in call["schema"]["properties"]


def test_schema_and_prompt_with_exclude_and_glossary(alaseo: Alaseo):
    from alaseo.spec import ExcludeOption

    option = ExcludeOption(rules="지난 학교 자료는 제외", reasons=["지난학교자료", "기타"])
    names = [d.name for d in alaseo.config.destinations]
    schema = build_schema(names, option)
    assert schema["properties"]["destination"]["enum"][-1] == EXCLUDE
    assert EXCLUDE not in schema["properties"]["runner_up"]["anyOf"][0]["enum"]
    assert schema["properties"]["exclude_reason"]["anyOf"][0]["enum"] == ["지난학교자료", "기타"]
    assert set(schema["required"]) == set(schema["properties"])

    system = build_system_prompt(alaseo.config.destinations, {"ABC": "어떤 회사"}, option)
    assert "- ABC: 어떤 회사" in system and "지난 학교 자료는 제외" in system
    assert "절대 지어내지 않는다" in system
    plain = build_system_prompt(alaseo.config.destinations, {})
    assert "# 용어집" not in plain and EXCLUDE not in plain


def test_example_glossary_reaches_the_prompt(alaseo: Alaseo, fake_llm):
    alaseo.throw("롤드컵 같이 보기")
    assert "- 롤드컵: 리그 오브 레전드 월드 챔피언십" in fake_llm.calls[0]["system"]


# ---- CLI ----
TALK = (
    "﻿테스트 님과 카카오톡 대화\n"
    "저장한 날짜 : 2025년 1월 3일 오전 9:00\n\n"
    "2023년 3월 1일 오전 10:00, 나 : 파이썬 for문 예제 만들기\n"
    "2023년 3월 1일 오전 10:01, 나 : 사진\n"
    "2024년 6월 1일 오후 12:00, 나 : 와이파이 비번 87654321\n"
    "2025년 1월 1일 오전 12:00, 나 : ㅋㅋㅋㅋ\n"
)


@pytest.fixture
def talk_file(tmp_path: Path) -> Path:
    path = tmp_path / "talk.txt"
    path.write_text(TALK, encoding="utf-8")
    return path


def test_cli_import_dry_run_calls_nothing(cli, talk_file: Path):
    cli("init")
    result = cli("import", "kakaotalk", str(talk_file), "--dry-run")
    assert result.exit_code == 0, result.output
    assert "미리보기" in result.output and "--dry-run: 여기서 멈춥니다." in result.output
    assert "판단할 자료" in result.output and "labeled_secret 1" in result.output
    assert "87654321" not in result.output
    assert "1분 →" in result.output
    assert cli("inbox").output.strip() == "inbox가 비어 있습니다."


def test_cli_import_asks_before_spending(cli, talk_file: Path):
    cli("init")
    result = cli("import", "kakaotalk", str(talk_file), input="n\n")
    assert "진행할까요?" in result.output and "취소했습니다." in result.output
    assert cli("blocked").output.strip() == "막힌 자료가 없습니다."


def test_cli_import_yes_without_llm_keeps_items_in_inbox(cli, talk_file: Path):
    cli("init")
    result = cli("import", "kakaotalk", str(talk_file), "--yes")
    assert result.exit_code == 0, result.output
    assert "결과:" in result.output
    assert "파이썬 for문" in cli("inbox").output  # 키가 없어 noop → inbox
    assert "labeled_secret" in cli("blocked").output
    again = cli("import", "kakaotalk", str(talk_file), "--dry-run")
    assert "이미 가져온 메시지" in again.output


def test_cli_import_rejects_bad_options(cli, talk_file: Path):
    cli("init")
    assert cli("import", "kakaotalk", str(talk_file), "--since", "어제").exit_code == 1
    both = cli("import", "kakaotalk", str(talk_file), "--limit", "1", "--sample", "1")
    assert both.exit_code == 1
    missing = cli("import", "kakaotalk", "/없는/파일.txt", "--dry-run")
    assert missing.exit_code == 1 and "파일이 없습니다" in missing.output
    unknown = cli("import", "없는입력", str(talk_file), "--dry-run")
    assert unknown.exit_code == 1 and "설치돼 있지 않습니다" in unknown.output
    not_file = cli("import", "telegram", str(talk_file), "--dry-run")  # 계속 도는 입력
    assert not_file.exit_code == 1 and "read" in not_file.output


# ---- 비슷한 글 중복, 앞뒤 메시지(context), 확신 낮은 지난 자료(archive), 원본 파일 보관 ----
def test_near_duplicates_keep_only_latest():
    texts = [
        "면접 준비: 자기소개 1분, 지원 동기, 프로젝트 설명",  # 0 → 2와 거의 같음
        "완전히 다른 내용의 메모입니다 여기에",  # 1
        "면접 준비: 자기소개 1분, 지원 동기, 프로젝트 설명!",  # 2 (고쳐 쓴 최신)
        "짧은 글 1",  # 3: 너무 짧아 검사 안 함
        "짧은 글 2",  # 4
    ]
    assert near_duplicates(texts, 0.9, 15) == {0}
    assert near_duplicates(texts, 0.8, 1) == {0, 3}  # 짧은 글도 보면 3이 4와 83% 비슷
    assert near_duplicates(texts, 1.0, 15) == set()


def test_plan_reports_near_duplicates_and_attaches_context(alaseo: Alaseo):
    records = [
        _rec("2025-03-01T09:00", "어제 회의 내용 정리: 일정 조정, 예산 검토, 담당자 지정"),
        _rec("2025-03-01T09:01", "비번 Qwer1234!"),  # 비밀값 → 참고 글에서도 빠진다
        _rec("2025-03-01T09:02", "사진", kind="photo"),  # 버린 메시지 → 참고 글에도 없다
        _rec("2025-03-01T09:03", "그거 3시"),
        _rec("2025-03-01T09:04", "어제 회의 내용 정리: 일정 조정, 예산 검토, 담당자 지정함"),
        _rec("2025-03-02T10:00", "다음 날 메모"),
    ]
    plan = _plan(alaseo, records=records)
    assert dict(plan.steps)["비슷한 글 중복 (90% 이상, 최신만 남김)"] == 1
    by_text = {c.text: c for c in plan.to_classify}
    target = by_text["그거 3시"]
    assert target.context_before == []  # 09:00은 비슷한 글로 버려짐, 09:01은 비밀값
    assert target.context_after == [
        "09:04 어제 회의 내용 정리: 일정 조정, 예산 검토, 담당자 지정함"
    ]
    assert by_text["다음 날 메모"].context_before == []  # 다른 날은 참고하지 않는다

    alaseo.config.import_.context_messages = 0
    alaseo.config.import_.near_duplicate_ratio = None
    plain = _plan(alaseo, records=records)
    assert all(not c.context_before and not c.context_after for c in plain.to_classify)
    assert not any("비슷한 글" in label for label, _ in plain.steps)


def test_context_reaches_the_model_but_is_not_stored(alaseo: Alaseo, fake_llm):
    records = [_rec("2025-03-01T09:00", "내일 면접 장소 확인"), _rec("2025-03-01T09:05", "3시")]
    items = alaseo.run_import(_plan(alaseo, records=records), "kakaotalk")
    short = next(c for c in fake_llm.calls if "\n3시\n" in c["user"])
    assert "[앞] 09:00 내일 면접 장소 확인" in short["user"]
    item = next(i for i in items if i.text == "3시")
    note = (alaseo.config.vault_path / item.note_path).read_text(encoding="utf-8")
    assert "면접 장소" not in note  # 참고 글은 노트에 쓰지 않는다
    assert alaseo.history(item.id)[1].data["context_messages"] == 1


def test_merge_keeps_outer_context():
    t = datetime(2025, 1, 1, 9, 0)
    cands = [
        Candidate(t, "a", ["a"], context_before=["08:50 x"], context_after=["09:01 b"]),
        Candidate(
            t.replace(minute=1), "b", ["b"], context_before=["09:00 a"], context_after=["09:30 c"]
        ),
    ]
    (merged,) = merge_bursts(cands, 2)
    assert merged.context_before == ["08:50 x"] and merged.context_after == ["09:30 c"]


def _low(user: str) -> dict:
    return {
        "reason": "애매함",
        "destination": "아이디어",
        "runner_up": "정보",
        "kind": "구상",
        "value": "보통",
        "confidence": 0.4,
        "summary": "요약",
        "tags": ["태그"],
        "exclude_reason": None,
    }


def test_low_confidence_archive_policy(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.low_confidence = "archive"
    alaseo.config.import_.archive_min_chars = 20
    fake_llm.answer_for = _low
    records = [
        _rec("2025-01-01T09:00", "긴 메모입니다. 나중에 다시 보고 싶은 내용이 조금 있어요."),
        _rec("2025-01-02T09:00", "짧은 메모"),
    ]
    long_, short = alaseo.run_import(_plan(alaseo, records=records), "kakaotalk")

    assert long_.status == Status.ARCHIVED and long_.note_path.startswith("미분류/")
    assert "추측:아이디어" in long_.tags and long_.subkind == "구상" and long_.value == "보통"
    assert long_.suggestion == "아이디어"
    assert (alaseo.config.vault_path / long_.note_path).is_file()
    assert alaseo.history(long_.id)[-1].type == EventType.ARCHIVED
    assert [i.id for i in alaseo.archived()] == [long_.id]

    assert short.status == Status.SKIPPED_SHORT and short.note_path is None
    assert "추측:아이디어" in short.tags
    assert alaseo.history(short.id)[-1].type == EventType.SKIPPED_SHORT
    assert alaseo.excluded() == []
    assert [i.id for i in alaseo.excluded(include_skipped=True)] == [short.id]
    assert alaseo.inbox() == []  # 묻지 않는다

    # 사람이 옮기면 '추측' 태그가 빠지고 미분류 노트는 옮겨진다
    moved = alaseo.route(long_.id, "정보")
    assert moved.status == Status.ROUTED and moved.note_path.startswith("정보/")
    assert not any(t.startswith("추측:") for t in moved.tags) and moved.subkind is None
    assert not (alaseo.config.vault_path / long_.note_path).exists()
    rescued = alaseo.route(short.id, "아이디어")
    assert rescued.subkind == "구상"  # 모델 제안과 같은 곳이면 세부 종류는 남긴다


def test_review_policy_is_default(alaseo: Alaseo, fake_llm):
    fake_llm.answer_for = _low
    (item,) = alaseo.run_import(
        _plan(alaseo, records=[_rec("2025-01-01T09:00", "짧은 메모")]), "kakaotalk"
    )
    assert item.status == Status.NEEDS_REVIEW


def test_import_min_confidence_only_applies_to_import(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.min_confidence = 0.35  # _low는 0.4
    fake_llm.answer_for = _low
    (item,) = alaseo.run_import(
        _plan(alaseo, records=[_rec("2025-01-01T09:00", "짧은 메모")]), "kakaotalk"
    )
    assert item.status == Status.ROUTED and item.destination == "아이디어"

    thrown = alaseo.throw("평소에 던진 메모")  # 평소 던지기는 routing.min_confidence(0.7) 그대로
    assert thrown.status == Status.NEEDS_REVIEW


def test_low_confidence_exclude_is_archived_with_guess(alaseo: Alaseo, fake_llm):
    alaseo.config.import_.allow_exclude = True
    alaseo.config.import_.low_confidence = "archive"
    fake_llm.answer |= {"destination": EXCLUDE, "confidence": 0.5, "exclude_reason": "기타"}
    (item,) = alaseo.run_import(
        _plan(alaseo, records=[_rec("2025-01-01T00:00", "애매")]), "kakaotalk"
    )
    assert item.status == Status.SKIPPED_SHORT and "추측:제외(기타)" in item.tags


def test_keep_import_file_copies_once(alaseo: Alaseo, talk_file: Path):
    path, copied = alaseo.keep_import_file("kakaotalk", talk_file)
    stored = alaseo.config.vault_path / path
    assert (
        copied
        and path.startswith("files/imports/")
        and stored.read_bytes() == talk_file.read_bytes()
    )
    again, copied_again = alaseo.keep_import_file("kakaotalk", talk_file)
    assert again == path and not copied_again
    assert len(list(stored.parent.iterdir())) == 1
    assert alaseo.db.import_file(hashlib.sha256(talk_file.read_bytes()).hexdigest())["path"] == path


def test_cli_import_copies_original_and_lists_skipped(cli, talk_file: Path, config_path: Path):
    cli("init")
    result = cli("import", "kakaotalk", str(talk_file), "--yes")
    assert "원본 파일: files/imports/" in result.output
    vault = config_path.parent.parent / "vault"
    assert len(list((vault / "files" / "imports").iterdir())) == 1
    git_files = subprocess.run(
        ["git", "-C", str(vault), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    assert "files/" not in git_files  # 원본은 git에 넣지 않는다
    assert cli("excluded", "--all").exit_code == 0
    assert cli("archived").output.strip() == "미분류 자료가 없습니다."
