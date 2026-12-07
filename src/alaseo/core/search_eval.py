"""검색 품질 재기 (eval search).

질문마다 "이 질문이면 이 자료들이 나와야 한다"는 정답(relevant)을 적어 둔 데이터셋으로,
지금 검색기가 정답을 몇 번째에 내놓는지 잰다. vault와 DB에는 아무것도 쓰지 않는다(색인만 맞춘다).
검색기나 토크나이저, 무게를 바꾼 뒤 같은 데이터셋으로 다시 돌려서 비교하는 용도다.

용어 (질문마다 계산해서 평균을 낸다)
- Recall@k: 정답 자료 중 상위 k개 안에 들어온 비율. 정답이 2개인데 상위 5개에 1개만 있으면 0.5.
- MRR(Mean Reciprocal Rank): 첫 정답이 나온 순위의 역수. 1등이면 1, 2등이면 0.5, 10등 안에 없으면 0.
  "맨 위 몇 개만 보는" 봇 검색에서 체감과 가장 가깝다.
- nDCG@k: 정답이 위에 있을수록 점수를 더 주는 순위 품질. 정답이 전부 맨 위에 있으면 1.

질문 종류(type)를 나눠 두면 어느 쪽이 약한지 보인다.
- keyword: 질문과 자료가 특이한 낱말을 같이 가진다. BM25가 잘한다.
- paraphrase: 같은 뜻을 다른 말로 묻는다. 벡터 검색이 필요한 곳이다.
- short: 한두 낱말뿐인 짧은 메모를 찾는다.
"""

import math
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError

from alaseo.core.errors import ConfigError

KS = (1, 3, 5, 10)


class SearchCase(BaseModel):
    id: str
    query: str
    relevant: list[str] = Field(min_length=1, description="정답 자료 id (하나 이상)")
    type: str = Field(default="keyword", description="keyword, paraphrase, short ...")
    note: str | None = Field(default=None, description="왜 이게 정답인지 (사람이 읽는 메모)")


class SearchDataset(BaseModel):
    description: str | None = None
    questions: list[SearchCase]


class SearchCaseResult(BaseModel):
    id: str
    type: str
    query: str
    relevant: list[str]
    retrieved: list[str] = Field(description="검색기가 돌려준 자료 id, 순위대로")
    recall: dict[int, float]
    reciprocal_rank: float
    ndcg: float
    first_rank: int | None = Field(description="첫 정답의 순위 (없으면 None)")


def load_search_dataset(path: Path, known_ids: set[str] | None = None) -> SearchDataset:
    """데이터셋을 읽는다. known_ids를 주면 정답 id가 모두 DB에 있는지 확인한다."""
    if not path.is_file():
        raise ConfigError(f"데이터셋 파일이 없습니다: {path}")
    try:
        dataset = SearchDataset.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValidationError) as exc:
        raise ConfigError(f"데이터셋 형식이 잘못됐습니다: {path}\n{exc}") from exc
    ids = [q.id for q in dataset.questions]
    if len(ids) != len(set(ids)):
        raise ConfigError("데이터셋의 질문 id가 겹칩니다.")
    if known_ids is not None:
        unknown = sorted({r for q in dataset.questions for r in q.relevant} - known_ids)
        if unknown:
            raise ConfigError(f"정답 id가 DB에 없습니다: {', '.join(unknown[:10])}")
    return dataset


def score(retrieved: list[str], relevant: list[str], ks: tuple[int, ...] = KS) -> dict:
    """순위 목록 하나를 정답과 비교한다 (정답은 맞다/아니다 둘 중 하나로 본다)."""
    wanted = set(relevant)
    ranks = [i for i, item_id in enumerate(retrieved, start=1) if item_id in wanted]
    depth = max(ks)
    dcg = sum(1 / math.log2(r + 1) for r in ranks if r <= depth)
    ideal = sum(1 / math.log2(r + 1) for r in range(1, min(len(wanted), depth) + 1))
    return {
        "recall": {k: sum(1 for r in ranks if r <= k) / len(wanted) for k in ks},
        "reciprocal_rank": 1 / ranks[0] if ranks else 0.0,
        "ndcg": dcg / ideal,
        "first_rank": ranks[0] if ranks else None,
    }


def run_search_eval(
    dataset: SearchDataset,
    search: Callable[[str, int], list[str]],
    ks: tuple[int, ...] = KS,
    on_result: Callable[[SearchCaseResult], None] | None = None,
) -> list[SearchCaseResult]:
    """search(질문, 몇 개)는 자료 id를 순위대로 돌려주는 함수다."""
    results = []
    for case in dataset.questions:
        retrieved = search(case.query, max(ks))
        result = SearchCaseResult(
            id=case.id,
            type=case.type,
            query=case.query,
            relevant=case.relevant,
            retrieved=retrieved,
            **score(retrieved, case.relevant, ks),
        )
        results.append(result)
        if on_result:
            on_result(result)
    return results


def summarize(results: list[SearchCaseResult], ks: tuple[int, ...] = KS) -> dict:
    """전체와 질문 종류별 평균."""

    def mean(rows: list[SearchCaseResult]) -> dict:
        n = len(rows)
        return {
            "count": n,
            "recall": {k: sum(r.recall[k] for r in rows) / n for k in ks},
            "mrr": sum(r.reciprocal_rank for r in rows) / n,
            "ndcg": sum(r.ndcg for r in rows) / n,
        }

    groups: dict[str, list[SearchCaseResult]] = {}
    for r in results:
        groups.setdefault(r.type, []).append(r)
    return {"all": mean(results), "by_type": {t: mean(rows) for t, rows in sorted(groups.items())}}
