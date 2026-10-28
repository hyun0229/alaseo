"""SQLite 저장소 (표준 라이브러리 sqlite3).

DB는 "지금 상태를 빨리 찾는 장부"다. 자료의 진짜 내용은 vault의 마크다운에도 있으므로,
DB가 망가져도 나중에 vault에서 다시 만들 수 있게 하는 것이 목표다.

스키마는 번호 붙은 migration으로 관리한다. PRAGMA user_version에 마지막으로 적용한 번호를 적어 두고,
새 번호만 차례로 적용한다. 그래서 이미 쓰던 DB도 안전하게 새 버전으로 올라간다.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from alaseo.core.errors import ItemNotFoundError
from alaseo.core.models import Item, Status

# 순서대로 적용된다. 이미 배포한 항목은 고치지 말고 새 항목을 뒤에 붙인다.
MIGRATIONS: list[str] = [
    # 1: items 표
    """
    CREATE TABLE items (
        id            TEXT PRIMARY KEY,
        created_at    TEXT NOT NULL,
        updated_at    TEXT,
        source        TEXT NOT NULL,
        kind          TEXT NOT NULL,
        raw_text      TEXT NOT NULL DEFAULT '',
        text          TEXT NOT NULL DEFAULT '',
        hint          TEXT,
        status        TEXT NOT NULL,
        destination   TEXT,
        tags          TEXT NOT NULL DEFAULT '[]',  -- JSON 배열
        summary       TEXT,
        original_path TEXT,
        note_path     TEXT
    );
    CREATE INDEX items_status ON items(status);
    """,
]

_COLUMNS = [
    "id", "created_at", "updated_at", "source", "kind", "raw_text", "text", "hint",
    "status", "destination", "tags", "summary", "original_path", "note_path",
]  # fmt: skip


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.migrate()

    def close(self) -> None:
        self.conn.close()

    def migrate(self) -> int:
        """아직 적용 안 된 migration을 적용하고 현재 버전을 돌려준다."""
        current = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for number, sql in enumerate(MIGRATIONS, start=1):
            if number <= current:
                continue
            # BEGIN~COMMIT을 한 transaction으로: 중간에 실패하면 이 번호는 통째로 적용 안 된다
            try:
                self.conn.executescript(f"BEGIN; {sql}; PRAGMA user_version = {number}; COMMIT;")
            except sqlite3.Error:
                if self.conn.in_transaction:
                    self.conn.rollback()
                raise
        return self.conn.execute("PRAGMA user_version").fetchone()[0]

    # ---- items ----
    def save(self, item: Item) -> None:
        """있으면 고치고 없으면 넣는다."""
        row = _to_row(item)
        placeholders = ", ".join("?" for _ in _COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in _COLUMNS if c != "id")
        with self.conn:
            self.conn.execute(
                f"INSERT INTO items ({', '.join(_COLUMNS)}) VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                [row[c] for c in _COLUMNS],
            )

    def get(self, item_id: str) -> Item:
        """정확한 id 또는 겹치지 않는 앞부분/뒷부분(예: 끝 4자리)으로 찾는다."""
        row = self.conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is not None:
            return _from_row(row)
        rows = self.conn.execute(
            "SELECT * FROM items WHERE id LIKE ? OR id LIKE ? LIMIT 2",
            (f"{item_id}%", f"%{item_id}"),
        ).fetchall()
        if len(rows) == 1:
            return _from_row(rows[0])
        if len(rows) > 1:
            raise ItemNotFoundError(
                f"'{item_id}'에 해당하는 자료가 여러 개입니다. id를 더 길게 쓰세요."
            )
        raise ItemNotFoundError(f"'{item_id}' 자료가 없습니다. `alaseo inbox`로 id를 확인하세요.")

    def list_by_status(self, *statuses: Status) -> list[Item]:
        marks = ", ".join("?" for _ in statuses)
        rows = self.conn.execute(
            f"SELECT * FROM items WHERE status IN ({marks}) ORDER BY created_at",
            [s.value for s in statuses],
        ).fetchall()
        return [_from_row(r) for r in rows]


def _to_row(item: Item) -> dict:
    data = item.model_dump()
    data["created_at"] = item.created_at.isoformat()
    data["updated_at"] = item.updated_at.isoformat() if item.updated_at else None
    data["status"] = item.status.value
    data["tags"] = json.dumps(item.tags, ensure_ascii=False)
    return data


def _from_row(row: sqlite3.Row) -> Item:
    data = dict(row)
    data["created_at"] = datetime.fromisoformat(data["created_at"])
    if data["updated_at"]:
        data["updated_at"] = datetime.fromisoformat(data["updated_at"])
    data["tags"] = json.loads(data["tags"])
    return Item.model_validate(data)
