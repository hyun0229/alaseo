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
from typing import Any

from alaseo.core.errors import ItemNotFoundError
from alaseo.core.models import Event, EventType, Item, Status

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
    # 2: 처리 기록(events) 표 + 분류기의 마지막 판단을 items에 남길 칸
    #    events는 고치지 않고 덧붙이기만 한다(append-only). 그래야 "무슨 일이 있었는지"가 그대로 남는다.
    #    manual_route 기록은 사람이 직접 고른 정답이라, 나중에 분류 정확도를 잴 때 쓸 수 있다.
    """
    CREATE TABLE events (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id  TEXT NOT NULL REFERENCES items(id),
        ts       TEXT NOT NULL,
        type     TEXT NOT NULL,
        data     TEXT NOT NULL DEFAULT '{}'  -- JSON: 모델, 토큰, 추정 비용, 판단 내용 ...
    );
    CREATE INDEX events_item ON events(item_id, id);
    CREATE INDEX events_type ON events(type);
    ALTER TABLE items ADD COLUMN suggestion TEXT;
    ALTER TABLE items ADD COLUMN confidence REAL;
    ALTER TABLE items ADD COLUMN runner_up  TEXT;
    """,
    # 3: 막힘(blocked)·제외(excluded) 정보 + 가져온 메시지의 열쇠(source_keys)
    #    source_keys는 원본 메시지 하나당 한 줄이다(여러 메시지를 묶은 자료는 여러 줄).
    #    같은 내보내기 파일이나 더 새 파일을 다시 가져올 때 이미 가져온 메시지를 건너뛰는 데 쓴다.
    """
    ALTER TABLE items ADD COLUMN exclude_reason TEXT;
    ALTER TABLE items ADD COLUMN blocked_rules  TEXT NOT NULL DEFAULT '[]';  -- JSON 배열
    CREATE TABLE source_keys (
        key      TEXT PRIMARY KEY,  -- UNIQUE: 같은 메시지는 두 번 들어오지 않는다
        item_id  TEXT NOT NULL REFERENCES items(id),
        source   TEXT NOT NULL
    );
    CREATE INDEX source_keys_item ON source_keys(item_id);
    """,
    # 4: 분류기의 세부 종류(subkind)·가치(value), 작은 상태 저장소(state), 가져온 원본 파일 기록
    #    state: 입력 플러그인이 다시 켜져도 이어 가도록 남기는 값 (텔레그램 update offset, 주인 id ...)
    #    import_files: 가져오기에 쓴 내보내기 파일의 sha256. 원본은 <vault>/files/imports/에 그대로 둔다
    """
    ALTER TABLE items ADD COLUMN subkind TEXT;
    ALTER TABLE items ADD COLUMN value   TEXT;
    CREATE TABLE state (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL  -- JSON
    );
    CREATE TABLE import_files (
        sha256       TEXT PRIMARY KEY,
        source       TEXT NOT NULL,
        name         TEXT NOT NULL,  -- 원래 파일 이름
        path         TEXT NOT NULL,  -- vault 안 상대 경로
        imported_at  TEXT NOT NULL
    );
    """,
    # 5: 검색 색인에 무엇을 넣었는지 (검색기마다, 자료마다 지문 하나)
    #    지문(sig)은 색인에 들어가는 내용(글, 요약, 태그, 상태 ...)의 해시다. DB와 비교해서
    #    바뀐 자료만 다시 색인한다. 색인 파일 자체는 검색기 플러그인이 따로 가진다.
    """
    CREATE TABLE index_state (
        retriever  TEXT NOT NULL,
        item_id    TEXT NOT NULL,
        sig        TEXT NOT NULL,
        PRIMARY KEY (retriever, item_id)
    );
    """,
]

_COLUMNS = [
    "id", "created_at", "updated_at", "source", "kind", "raw_text", "text", "hint",
    "status", "destination", "tags", "summary", "original_path", "note_path",
    "suggestion", "confidence", "runner_up", "exclude_reason", "blocked_rules",
    "subkind", "value",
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

    def item_ids(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT id FROM items")}

    def exists(self, item_id: str) -> bool:
        """정확한 id가 있는지만 본다 (텔레그램 버튼처럼 밖에서 온 id를 확인할 때)."""
        row = self.conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone()
        return row is not None

    # ---- index_state (검색 색인에 넣은 지문) ----
    def index_signatures(self, retriever: str) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT item_id, sig FROM index_state WHERE retriever = ?", (retriever,)
        )
        return {r[0]: r[1] for r in rows}

    def set_index_signatures(
        self, retriever: str, upserts: dict[str, str], removed: list[str]
    ) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT INTO index_state (retriever, item_id, sig) VALUES (?, ?, ?) "
                "ON CONFLICT(retriever, item_id) DO UPDATE SET sig = excluded.sig",
                [(retriever, item_id, sig) for item_id, sig in upserts.items()],
            )
            self.conn.executemany(
                "DELETE FROM index_state WHERE retriever = ? AND item_id = ?",
                [(retriever, item_id) for item_id in removed],
            )

    # ---- state (작은 상태 저장소) ----
    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return default if row is None else json.loads(row[0])

    def set_state(self, key: str, value: Any) -> None:
        """value가 None이면 지운다."""
        with self.conn:
            if value is None:
                self.conn.execute("DELETE FROM state WHERE key = ?", (key,))
            else:
                self.conn.execute(
                    "INSERT INTO state (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value, ensure_ascii=False)),
                )

    # ---- import_files (가져온 원본 파일) ----
    def import_file(self, sha256: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM import_files WHERE sha256 = ?", (sha256,)).fetchone()
        return dict(row) if row else None

    def add_import_file(self, sha256: str, source: str, name: str, path: str, at: datetime) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO import_files (sha256, source, name, path, imported_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (sha256, source, name, path, at.isoformat()),
            )

    # ---- source_keys (가져온 메시지의 열쇠) ----
    def add_source_keys(self, item_id: str, source: str, keys: list[str]) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT INTO source_keys (key, item_id, source) VALUES (?, ?, ?)",
                [(key, item_id, source) for key in keys],
            )

    def known_source_keys(self, source: str) -> set[str]:
        rows = self.conn.execute("SELECT key FROM source_keys WHERE source = ?", (source,))
        return {r[0] for r in rows}

    def usage_for_source(self, source: str) -> tuple[int, int, float | None, int] | None:
        """이 입력으로 가져온 자료의 판단에 쓴 (입력, 출력, 추정 비용, 캐시 읽기) 합계."""
        row = self.conn.execute(
            "SELECT SUM(json_extract(data, '$.input_tokens')), "
            "SUM(json_extract(data, '$.output_tokens')), SUM(json_extract(data, '$.cost_usd')), "
            "COALESCE(SUM(json_extract(data, '$.cache_read_tokens')), 0) "
            "FROM events WHERE type = 'classified' AND item_id IN "
            "(SELECT item_id FROM source_keys WHERE source = ?)",
            (source,),
        ).fetchone()
        return None if row is None or row[0] is None else (row[0], row[1], row[2], row[3])

    # ---- events (처리 기록) ----
    def add_event(self, event: Event) -> Event:
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO events (item_id, ts, type, data) VALUES (?, ?, ?, ?)",
                (
                    event.item_id,
                    event.ts.isoformat(),
                    event.type.value,
                    json.dumps(event.data, ensure_ascii=False),
                ),
            )
        return event.model_copy(update={"id": cursor.lastrowid})

    def events(self, item_id: str | None = None, type: EventType | None = None) -> list[Event]:
        """기록을 오래된 것부터 돌려준다. item_id나 type으로 거를 수 있다."""
        where, args = [], []
        if item_id is not None:
            where.append("item_id = ?")
            args.append(item_id)
        if type is not None:
            where.append("type = ?")
            args.append(type.value)
        sql = "SELECT * FROM events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = self.conn.execute(sql + " ORDER BY id", args).fetchall()
        return [
            Event(
                id=r["id"],
                item_id=r["item_id"],
                ts=datetime.fromisoformat(r["ts"]),
                type=EventType(r["type"]),
                data=json.loads(r["data"]),
            )
            for r in rows
        ]


def _to_row(item: Item) -> dict:
    data = item.model_dump()
    data["created_at"] = item.created_at.isoformat()
    data["updated_at"] = item.updated_at.isoformat() if item.updated_at else None
    data["status"] = item.status.value
    data["tags"] = json.dumps(item.tags, ensure_ascii=False)
    data["blocked_rules"] = json.dumps(item.blocked_rules, ensure_ascii=False)
    return data


def _from_row(row: sqlite3.Row) -> Item:
    data = dict(row)
    data["created_at"] = datetime.fromisoformat(data["created_at"])
    if data["updated_at"]:
        data["updated_at"] = datetime.fromisoformat(data["updated_at"])
    data["tags"] = json.loads(data["tags"])
    data["blocked_rules"] = json.loads(data["blocked_rules"])
    return Item.model_validate(data)
