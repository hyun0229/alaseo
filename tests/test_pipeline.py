import subprocess
from pathlib import Path

import pytest
import yaml

from alaseo.core.db import MIGRATIONS, Database
from alaseo.core.errors import AlaseoError, ItemNotFoundError
from alaseo.core.models import Decision, Status
from alaseo.core.pipeline import Alaseo


def _git_log(vault: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(vault), "log", "--format=%s"], capture_output=True, text=True, check=True
    )
    return out.stdout.splitlines()


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


def test_throw_puts_item_in_inbox(alaseo: Alaseo):
    item = alaseo.throw("  오늘 밤 롤드컵 약속  ", hint="일정")
    assert item.status == Status.INBOX
    assert item.text == "오늘 밤 롤드컵 약속"  # text 추출기가 앞뒤 공백 정리
    assert item.note_path == f"inbox/{item.id}.md"

    note = alaseo.config.vault_path / item.note_path
    meta = _frontmatter(note)
    assert meta["id"] == item.id and meta["hint"] == "일정" and meta["status"] == "inbox"
    assert [i.id for i in alaseo.inbox()] == [item.id]
    assert f"alaseo: {item.id} inbox에 들어옴" in _git_log(alaseo.config.vault_path)


def test_empty_throw_is_rejected(alaseo: Alaseo):
    with pytest.raises(AlaseoError):
        alaseo.throw("   ")


def test_route_moves_note_and_commits(alaseo: Alaseo):
    item = alaseo.throw("for문 예제 코드")
    routed = alaseo.route(item.id[-4:], "학원")  # 끝 4자리로도 찾는다
    vault = alaseo.config.vault_path

    assert routed.status == Status.ROUTED and routed.destination == "학원"
    assert routed.note_path == f"학원/{item.id}.md"
    assert not (vault / "inbox" / f"{item.id}.md").exists()
    assert _frontmatter(vault / routed.note_path)["destination"] == "학원"
    assert alaseo.inbox() == []
    assert _git_log(vault)[0] == f"alaseo: {item.id} → 학원"

    with pytest.raises(AlaseoError, match="이미"):
        alaseo.route(item.id, "정보")


def test_route_to_unknown_destination_fails(alaseo: Alaseo):
    item = alaseo.throw("메모")
    with pytest.raises(AlaseoError, match="설정에 없습니다"):
        alaseo.route(item.id, "없는곳")
    assert alaseo.get(item.id).status == Status.INBOX


def test_unknown_item(alaseo: Alaseo):
    with pytest.raises(ItemNotFoundError):
        alaseo.get("없는id")


class _FixedClassifier:
    """테스트용: 정해진 판단을 돌려주는 분류기."""

    name = "fixed"

    def __init__(self, decision: Decision):
        self.decision = decision

    def classify(self, item, destinations, ctx):
        return self.decision


def _with_classifier(alaseo: Alaseo, decision: Decision) -> Alaseo:
    alaseo.registry.plugins["classifiers"]["noop"].load = lambda: lambda: _FixedClassifier(decision)
    return alaseo


def test_confident_decision_routes_automatically(alaseo: Alaseo):
    _with_classifier(alaseo, Decision(destination="아이디어", confidence=0.9, tags=["앱"]))
    item = alaseo.throw("이런 앱 어떨까?")
    assert item.status == Status.ROUTED and item.destination == "아이디어"
    assert item.tags == ["앱"]


@pytest.mark.parametrize(
    "decision",
    [
        Decision(destination="아이디어", confidence=0.3),  # 확신 낮음
        Decision(destination="해킹폴더", confidence=1.0),  # 설정에 없는 목적지
    ],
)
def test_unsure_or_unknown_decision_waits_for_user(alaseo: Alaseo, decision: Decision):
    _with_classifier(alaseo, decision)
    item = alaseo.throw("애매한 메모")
    assert item.status == Status.NEEDS_REVIEW
    assert item.destination is None
    assert [i.id for i in alaseo.inbox()] == [item.id]


def test_migrations_are_idempotent(tmp_path: Path):
    db = Database(tmp_path / "a.db")
    assert db.migrate() == len(MIGRATIONS)
    db.close()
    db = Database(tmp_path / "a.db")  # 다시 열어도 같은 버전, 오류 없음
    assert db.migrate() == len(MIGRATIONS)
    db.close()


def test_vault_gitignore_excludes_files_and_db(alaseo: Alaseo):
    vault = alaseo.config.vault_path
    (vault / "files" / "원본.pdf").write_bytes(b"%PDF")
    alaseo.throw("아무거나")
    tracked = subprocess.run(
        ["git", "-C", str(vault), "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    assert "files/" not in tracked
    assert ".alaseo" not in tracked
    assert alaseo.config.db_path.exists()
