"""입력(텔레그램 봇 등)의 주인 연결(pairing).

봇은 누구나 말을 걸 수 있다. 그래서 "내 계정"만 받도록 처음에 한 번 연결한다.

    1. 내 컴퓨터에서 `alaseo telegram pair` → 한 번만 쓰는 코드를 보여 준다 (10분 유효).
    2. 그 코드를 봇에게 `/pair 코드`로 보낸다. 가장 먼저 맞힌 계정이 주인이 된다.
    3. 그 뒤로 주인이 아닌 계정의 메시지는 모두 무시한다 (답하지 않고, 기록에는 id만).

코드는 DB에 해시로만 남긴다. 틀린 코드를 여러 번 보내면 코드를 없앤다(맞혀 보기 막기).
상태는 DB의 state 표에 둔다: `pair.<입력>` (대기 중인 코드), `owner.<입력>` (주인).
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from alaseo.core.db import Database

PAIR_MINUTES = 10
MAX_ATTEMPTS = 5
# 헷갈리는 글자(0/O, 1/I/L)를 뺀 대문자·숫자
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().replace("-", "").encode()).hexdigest()


def start_pairing(db: Database, name: str, *, now: datetime | None = None) -> tuple[str, datetime]:
    """새 코드를 만든다 (이전 대기 코드는 버린다). (보여 줄 코드, 만료 시각)."""
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    code = f"{raw[:4]}-{raw[4:]}"
    expires = (now or _now()) + timedelta(minutes=PAIR_MINUTES)
    db.set_state(f"pair.{name}", {"hash": _hash(code), "expires": expires.isoformat(), "tries": 0})
    return code, expires


def pending(db: Database, name: str, *, now: datetime | None = None) -> datetime | None:
    """대기 중인 코드의 만료 시각. 없거나 지났으면 None."""
    state = db.get_state(f"pair.{name}")
    if not state:
        return None
    expires = datetime.fromisoformat(state["expires"])
    return expires if (now or _now()) < expires else None


def claim(db: Database, name: str, code: str, user_id: int, *, now: datetime | None = None) -> bool:
    """코드가 맞고 아직 유효하면 user_id를 주인으로 정하고 코드를 없앤다."""
    key = f"pair.{name}"
    state = db.get_state(key)
    if not state:
        return False
    if (now or _now()) >= datetime.fromisoformat(state["expires"]):
        db.set_state(key, None)
        return False
    if not hmac.compare_digest(state["hash"], _hash(code)):
        state["tries"] = state.get("tries", 0) + 1
        db.set_state(key, None if state["tries"] >= MAX_ATTEMPTS else state)
        return False
    db.set_state(f"owner.{name}", {"id": int(user_id), "paired_at": (now or _now()).isoformat()})
    db.set_state(key, None)
    return True


def owner(db: Database, name: str) -> int | None:
    state = db.get_state(f"owner.{name}")
    return int(state["id"]) if state else None


def unpair(db: Database, name: str) -> None:
    db.set_state(f"owner.{name}", None)
    db.set_state(f"pair.{name}", None)
