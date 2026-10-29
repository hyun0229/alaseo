"""비밀값 거르개: 막아야 할 것은 막고, 보통 메모는 통과시키는지 양쪽 다 확인한다.

여기 나오는 키·번호는 모두 지어낸 가짜 값이다.
"""

import subprocess

import pytest

from alaseo.core.models import EventType, Status
from alaseo.core.pipeline import Alaseo, mask
from alaseo.plugins.secret_filter import find_secrets


def _rules(text: str) -> set[str]:
    return {h.rule for h in find_secrets(text)}


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("키는 sk-ant-api03-Ab12Cd34Ef56Gh78Ij90KlMnOp 이거", "anthropic_key"),
        ("OPENAI sk-proj-Ab12Cd34Ef56Gh78Ij90KlMnOpQr", "openai_key"),
        ("aws AKIAIOSFODNN7EXAMPLE", "aws_access_key"),
        ("ghp_" + "Ab1" * 12, "github_token"),
        ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "github_token"),
        ("slack xoxb-1234567890-abcdefghij", "slack_token"),
        ("AIza" + "Sy" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7", "google_api_key"),
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9Pl",
            "jwt",
        ),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaA\n-----END OPENSSH PRIVATE KEY-----",
            "private_key",
        ),
        ("password: hunter22", "labeled_secret"),
        ("PW=Qwer1234!", "labeled_secret"),
        ("와이파이 비번 12345678", "labeled_secret"),
        ("서버 비밀번호는 abcd1234!", "labeled_secret"),
        ("client_secret: 9f8e7d6c5b4a3", "labeled_secret"),
        ("pwd=Qwer1234!", "labeled_secret"),  # 주소 밖의 pwd= 는 여전히 막는다
        ("https://api.example.com/v1?token=AbC123dEf456GhI789", "labeled_secret"),
        ("DB postgres://admin:s3cretpw@db.example.com:5432/app", "connection_string"),
        ("Zx8Qp2Lm9Rt4Vb7Nc1Kd6Hf3Gj5Ws0YaTe", "high_entropy"),
        ("국민은행 123456-01-234567 홍길동", "bank_account"),
        ("신한 110-123-456789로 보내 줘", "bank_account"),
        ("계좌 3333012345678", "bank_account"),
        ("주민번호 900101-1234567", "resident_id"),
        ("카드 4111-1111-1111-1111", "card_number"),
        ("secret99!", "lone_password"),
        ("  Abc#2024  ", "lone_password"),
        ("980126901234", "bank_account"),
        ("123-456789-01-234", "bank_account"),
    ],
)
def test_secrets_are_found(text: str, rule: str):
    assert rule in _rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "오늘 밤 롤드컵 약속",
        "파이썬 3.9.13 설치하고 pip 23.0.1로 올리기",
        "참고 https://github.com/someone/some-repo/blob/main/README.md",
        "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view 수업 자료",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "회의 2025-01-02 오후 3시, 마감 2025.01.10",
        "010-1234-5678로 연락 주세요. 사무실 02-123-4567",
        "비밀번호 바꿔야 함",
        "비밀번호가 기억이 안 나서 재설정함",
        "password reset 메일이 안 옴",
        "token 수 계산해 보기, max token: 4096",
        "API key 발급받기",
        "커밋 3f2a9c1e5b7d9f0a1c3e5b7d9f0a1c3e5b7d9f0a 되돌리기",
        "sk-hynix-semiconductor-report 읽기",
        "변수 이름 very_long_function_name_for_testing_purposes_only",
        "점수 100 95 87 92 88 합계",
        "주문번호 20250102-000123",
        "1 2 3 4 5 6 7 8 9 10 11 12",
        "secret 프로젝트 이름 정하기",
        "v3.9.13",
        "C++17",
        "someone1@example.com",
        "hello!",
        "01012345678",
        "1011",
        "2025-01-02",
        "정말요?! 3번",
        # 회의 초대 링크의 pwd= 는 통과 (사용자 결정)
        "회의 https://us02web.zoom.us/j/81234567890?pwd=Q2xVbW5aT0RyN3hKUmZ0dz09 오후 3시",
        "https://zoom.us/j/123456789?pwd=abc123XYZ",
    ],
)
def test_normal_memos_pass(text: str):
    assert _rules(text) == set(), text


def test_mask_hides_every_matched_character():
    text = "서버 비번 Qwer1234! 그리고 키 sk-ant-api03-Ab12Cd34Ef56Gh78Ij90KlMnOp 끝"
    preview = mask(text, find_secrets(text), width=200)
    assert "Qwer1234" not in preview and "sk-ant" not in preview
    assert "●●●●" in preview and preview.startswith("서버 비번")
    assert len(mask("가" * 100 + " pw: abcd1234", find_secrets("가" * 100 + " pw: abcd1234"))) <= 40


def test_throw_with_secret_is_blocked_and_never_stored(alaseo: Alaseo, fake_llm):
    secret = "Qwer1234!zx"
    item = alaseo.throw(f"회사 서버 비밀번호: {secret}")

    assert item.status == Status.BLOCKED
    assert item.blocked_rules == ["labeled_secret"]
    assert fake_llm.calls == []  # LLM에 보내지 않았다
    stored = alaseo.get(item.id)
    assert stored.raw_text == "" and stored.text == "" and secret not in (stored.summary or "")
    assert stored.note_path is None

    vault = alaseo.config.vault_path
    for path in vault.rglob("*"):
        if path.is_file() and ".git" not in path.parts and path.suffix == ".md":
            assert secret not in path.read_text(encoding="utf-8")
    log = subprocess.run(
        ["git", "-C", str(vault), "log", "-p", "--all"], capture_output=True, text=True, check=True
    ).stdout
    assert secret not in log
    # DB 파일 어디에도 비밀값이 없다 (처리 기록 포함)
    assert secret.encode() not in alaseo.config.db_path.read_bytes()

    events = alaseo.history(item.id)
    assert [e.type for e in events] == [EventType.THROWN, EventType.BLOCKED]
    assert alaseo.blocked() == [stored]
    assert alaseo.inbox() == []


def test_secret_in_hint_is_also_blocked(alaseo: Alaseo):
    item = alaseo.throw("그냥 메모", hint="pw: Abcd12345")
    assert item.status == Status.BLOCKED


def test_blocked_item_cannot_be_routed(alaseo: Alaseo):
    item = alaseo.throw("aws AKIAIOSFODNN7EXAMPLE")
    with pytest.raises(Exception, match="막힌 자료"):
        alaseo.route(item.id, "정보")


def test_filter_can_be_turned_off(alaseo: Alaseo):
    alaseo.config.plugins.filter = []
    item = alaseo.throw("aws AKIAIOSFODNN7EXAMPLE")
    assert item.status == Status.INBOX


def test_cli_throw_warns_and_lists_blocked(cli):
    cli("init")
    result = cli("throw", "와이파이 비번 87654321")
    assert result.exit_code == 0
    assert "막음" in result.output and "labeled_secret" in result.output
    assert "87654321" not in result.output
    listing = cli("blocked")
    assert "labeled_secret" in listing.output and "87654321" not in listing.output
