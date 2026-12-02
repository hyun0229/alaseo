"""BM25 검색기 (SQLite FTS5 + 한국어 토크나이저).

BM25는 "질문의 낱말이 이 자료에 얼마나 자주, 얼마나 드물게 나오는가"로 점수를 매긴다.
- 자료 안에 질문 낱말이 많이 나올수록 점수가 오른다 (단, 계속 늘지는 않고 점점 덜 오른다).
- 모든 자료에 흔한 낱말(예: "오늘")보다 드문 낱말(예: "누리테크")이 맞을 때 점수가 훨씬 크다.
- 긴 자료는 낱말이 우연히 들어 있을 가능성이 커서 조금 깎는다.
SQLite에 FTS5(전문 검색)와 bm25() 함수가 들어 있어서 따로 검색 서버가 필요 없다.

한국어는 낱말에 조사·어미가 붙는다("누리테크에", "누리테크를"). 띄어쓰기로만 나누면 "누리테크"로 찾을 수 없다.
그래서 색인에 넣기 전에 우리가 직접 토큰으로 나눠서, 공백으로 이은 글을 FTS5에 넣는다.
- kiwi: 형태소 분석기 Kiwi(kiwipiepy, `uv sync --extra ko`). 조사·어미를 떼고 명사·동사 어간 등만 남긴다.
- bigram: Kiwi가 없을 때. 한글을 두 글자씩 겹쳐 자른다("누리테크" → 누리, 리테, 테크). 설치할 것은 없지만 덜 정확하다.

색인 파일은 <vault>/.alaseo/index-bm25.db 다. 지워도 다음 검색 때 DB에서 다시 만든다.
"""

import importlib.util
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, Field

from alaseo.core.models import Item, SearchHit
from alaseo.spec import PluginContext

NAME = "bm25"

# Kiwi 품사 중 색인에 남길 것: 일반·고유 명사, 수사, 외국어, 한자, 숫자, 어근, 동사·형용사 어간.
# 조사(J*), 어미(E*), 접사(XS*), 기호(S*의 나머지), 의존 명사(NNB: 것, 때 ...)는 버린다.
KIWI_KEEP = {"NNG", "NNP", "NR", "SL", "SH", "SN", "XR", "VV", "VA"}

HANGUL = re.compile(r"[가-힣]+")
WORD = re.compile(r"\w+")


class BM25Settings(BaseModel):
    """설정 파일의 `bm25:` 칸."""

    tokenizer: Literal["auto", "kiwi", "bigram"] = Field(
        default="auto", description="auto: Kiwi가 설치돼 있으면 kiwi, 없으면 bigram"
    )
    # 칸마다 무게. 태그 칸에는 분류기가 풀어 쓴 말("롤" → "리그 오브 레전드")과 목적지·세부 종류가 들어 있다.
    weight_text: float = Field(default=1.0, ge=0.0)
    weight_summary: float = Field(default=1.0, ge=0.0)
    weight_tags: float = Field(default=1.0, ge=0.0)


def load_settings(ctx: PluginContext) -> BM25Settings:
    return BM25Settings.model_validate(ctx.config.plugin_settings(NAME))


def kiwi_installed() -> bool:
    return importlib.util.find_spec("kiwipiepy") is not None


def resolve_tokenizer(settings: BM25Settings) -> str:
    if settings.tokenizer == "auto":
        return "kiwi" if kiwi_installed() else "bigram"
    return settings.tokenizer


# ---- 토크나이저 ----
_kiwi = None
_kiwi_lock = threading.Lock()


def _get_kiwi():
    """Kiwi는 불러오는 데 1~2초, 메모리 수백 MB가 든다. 처음 쓸 때 한 번만 만든다."""
    global _kiwi
    with _kiwi_lock:
        if _kiwi is None:
            from kiwipiepy import Kiwi

            _kiwi = Kiwi()
        return _kiwi


def tokenize_kiwi(text: str) -> list[str]:
    tokens = _get_kiwi().tokenize(text)
    return [t.form.lower() for t in tokens if t.tag in KIWI_KEEP or t.tag.startswith("W_")]


def tokenize_bigram(text: str) -> list[str]:
    """한글은 두 글자씩 겹쳐 자르고(한 글자면 그대로), 나머지 낱말은 소문자로 그대로."""
    tokens: list[str] = []
    for word in WORD.findall(text):
        rest = HANGUL.sub(" ", word).split()
        tokens.extend(w.lower() for w in rest)
        for run in HANGUL.findall(word):
            if len(run) == 1:
                tokens.append(run)
            else:
                tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


TOKENIZERS = {"kiwi": tokenize_kiwi, "bigram": tokenize_bigram}


def tokenize(text: str, tokenizer: str) -> list[str]:
    return TOKENIZERS[tokenizer](text)


def match_query(tokens: list[str]) -> str:
    """토큰을 FTS5 질의로: 하나라도 맞으면 찾고(OR), 많이 맞을수록 BM25 점수가 높다.

    토큰마다 큰따옴표로 감싼다. 사용자가 쓴 AND, NEAR, * 같은 글자가 FTS5 문법으로 읽히지 않게.
    """
    unique = list(dict.fromkeys(tokens))
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in unique)


# ---- 플러그인 ----
SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(
    item_id UNINDEXED, text, summary, tags,
    tokenize = 'unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class BM25Retriever:
    name = NAME

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        settings = load_settings(ctx)
        if settings.tokenizer == "kiwi" and not kiwi_installed():
            return "Kiwi(kiwipiepy)가 설치돼 있지 않습니다: uv sync --extra ko"
        return None

    def fingerprint(self, ctx: PluginContext) -> str:
        """토크나이저가 바뀌거나 색인 파일이 새로 생기면(지웠다가 다시 만듦) 전부 다시 색인해야 한다."""
        with closing(self._connect(ctx)) as conn:
            index_id = conn.execute("SELECT value FROM meta WHERE key = 'index_id'").fetchone()[0]
        return f"bm25:{resolve_tokenizer(load_settings(ctx))}:{index_id}"

    def _connect(self, ctx: PluginContext) -> sqlite3.Connection:
        conn = sqlite3.connect(ctx.index_path(NAME))
        conn.executescript(SCHEMA)
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('index_id', ?)",
                (uuid.uuid4().hex,),
            )
        return conn

    def add(self, items: list[Item], ctx: PluginContext) -> None:
        tokenizer = resolve_tokenizer(load_settings(ctx))

        def joined(text: str | None) -> str:
            return " ".join(tokenize(text or "", tokenizer))

        rows = [
            (
                item.id,
                joined(item.text or item.raw_text),
                joined(item.summary),
                # 목적지 이름·세부 종류도 태그 칸에 같이 넣는다 ("아이디어", "면접복기"로도 찾게)
                joined(" ".join([*item.tags, item.destination or "", item.subkind or ""])),
            )
            for item in items
        ]
        with closing(self._connect(ctx)) as conn, conn:
            conn.executemany("DELETE FROM docs WHERE item_id = ?", [(r[0],) for r in rows])
            conn.executemany(
                "INSERT INTO docs (item_id, text, summary, tags) VALUES (?, ?, ?, ?)", rows
            )

    def remove(self, item_ids: list[str], ctx: PluginContext) -> None:
        with closing(self._connect(ctx)) as conn, conn:
            conn.executemany("DELETE FROM docs WHERE item_id = ?", [(i,) for i in item_ids])

    def search(self, query: str, k: int, ctx: PluginContext) -> list[SearchHit]:
        settings = load_settings(ctx)
        tokens = tokenize(query, resolve_tokenizer(settings))
        if not tokens:
            return []
        # bm25()는 작을수록 잘 맞는 값(음수)을 준다. 부호를 바꿔 "클수록 잘 맞음"으로 돌려준다.
        # 무게는 칸 순서대로: item_id(색인 안 함), text, summary, tags
        sql = (
            "SELECT item_id, bm25(docs, 0, ?, ?, ?) AS rank FROM docs "
            "WHERE docs MATCH ? ORDER BY rank LIMIT ?"
        )
        args = (
            settings.weight_text,
            settings.weight_summary,
            settings.weight_tags,
            match_query(tokens),
            k,
        )
        with closing(self._connect(ctx)) as conn:
            rows = conn.execute(sql, args).fetchall()
        return [SearchHit(item_id=r[0], score=-r[1]) for r in rows]
