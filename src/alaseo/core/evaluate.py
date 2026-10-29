"""분류 정확도 재기 (eval).

정답이 붙은 예시 자료(데이터셋)를 분류기에 넣어 보고, 정답과 얼마나 맞는지 센다.
vault와 DB에는 아무것도 쓰지 않는다. 프롬프트나 목적지 설명을 고친 뒤 다시 돌려서 비교하는 용도다.

용어 (목적지 하나, 예를 들어 '학원'을 기준으로)
- 정밀도(precision): 모델이 '학원'이라고 한 것 중 진짜 '학원'인 비율.
  낮으면 → 엉뚱한 자료가 학원 폴더에 섞여 들어온다.
- 재현율(recall): 진짜 '학원'인 것 중 모델이 '학원'이라고 맞힌 비율.
  낮으면 → 학원 자료가 다른 폴더로 새어 나간다.
- 혼동 행렬(confusion matrix): 행 = 정답, 열 = 모델 판단. 대각선이 맞힌 것, 나머지가 틀린 것.
  어느 두 목적지를 헷갈리는지 한눈에 보인다.
- 확인 필요 비율: 확신이 min_confidence보다 낮아 자동으로 보내지 않고 사람에게 물을 비율.
- 자동 처리 정확도: 실제로 자동으로 보냈을 것들만 놓고 본 정확도. 이게 높아야 믿고 맡길 수 있다.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from alaseo.core.config import AppConfig
from alaseo.core.errors import AlaseoError, ConfigError
from alaseo.core.models import Decision, Item
from alaseo.spec import Classifier, PluginContext

NO_ANSWER = "(없음)"  # 분류기가 None을 돌려줬거나 오류가 난 경우의 '판단'


class EvalCase(BaseModel):
    id: str
    text: str
    expected: str = Field(description="정답 목적지")
    hint: str | None = None
    note: str | None = Field(default=None, description="왜 어려운 예시인지 (사람이 읽는 메모)")


class EvalDataset(BaseModel):
    description: str | None = None
    items: list[EvalCase]


class CaseResult(BaseModel):
    id: str
    expected: str
    predicted: str  # 판단한 목적지 또는 NO_ANSWER
    confidence: float | None = None
    runner_up: str | None = None
    auto_routed: bool = Field(description="실제로 돌렸다면 자동으로 보냈을지 (확신 >= 기준)")
    correct: bool
    summary: str | None = None
    tags: list[str] = Field(default_factory=list)
    reason: str | None = None
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    note: str | None = None


def load_dataset(path: Path, config: AppConfig) -> EvalDataset:
    if not path.is_file():
        raise ConfigError(f"데이터셋 파일이 없습니다: {path}")
    try:
        dataset = EvalDataset.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValidationError) as exc:
        raise ConfigError(f"데이터셋 형식이 잘못됐습니다: {path}\n{exc}") from exc
    names = {d.name for d in config.destinations}
    unknown = sorted({c.expected for c in dataset.items} - names)
    if unknown:
        raise ConfigError(
            f"데이터셋의 정답 {unknown}이(가) 설정의 목적지에 없습니다. 설정 목적지: {sorted(names)}"
        )
    ids = [c.id for c in dataset.items]
    if len(ids) != len(set(ids)):
        raise ConfigError("데이터셋의 id가 겹칩니다.")
    return dataset


def run_case(
    case: EvalCase, classifier: Classifier, ctx: PluginContext, min_confidence: float
) -> CaseResult:
    """자료 하나를 판단해 본다. Item은 메모리에만 만들고 저장하지 않는다."""
    item = Item(
        id=case.id,
        created_at=datetime.now().astimezone(),
        source="eval",
        kind="text",
        raw_text=case.text,
        text=case.text.strip(),
        hint=case.hint,
    )
    names = {d.name for d in ctx.config.destinations}
    base = {"id": case.id, "expected": case.expected, "note": case.note}
    try:
        decision: Decision | None = classifier.classify(item, ctx.config.destinations, ctx)
    except AlaseoError as exc:
        return CaseResult(
            **base, predicted=NO_ANSWER, auto_routed=False, correct=False, error=str(exc)
        )
    if decision is None:
        return CaseResult(**base, predicted=NO_ANSWER, auto_routed=False, correct=False)
    predicted = decision.destination if decision.destination in names else NO_ANSWER
    usage = decision.usage
    return CaseResult(
        **base,
        predicted=predicted,
        confidence=decision.confidence,
        runner_up=decision.runner_up,
        auto_routed=predicted != NO_ANSWER and decision.confidence >= min_confidence,
        correct=predicted == case.expected,
        summary=decision.summary,
        tags=decision.tags,
        reason=decision.reason,
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        cache_read_tokens=usage.cache_read_input_tokens if usage else 0,
        cache_write_tokens=usage.cache_creation_input_tokens if usage else 0,
    )


def run_eval(
    dataset: EvalDataset,
    classifier: Classifier,
    ctx: PluginContext,
    on_result: Callable[[CaseResult], None] | None = None,
) -> list[CaseResult]:
    results = []
    for case in dataset.items:
        result = run_case(case, classifier, ctx, ctx.config.routing.min_confidence)
        results.append(result)
        if on_result:
            on_result(result)
    return results


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def compute_metrics(
    results: list[CaseResult], labels: list[str], config: AppConfig | None = None
) -> dict[str, Any]:
    """정확도, 목적지별 정밀도/재현율, 혼동 행렬, 확인 필요 비율, 토큰·비용을 계산한다.

    여기서 정확도와 정밀도/재현율은 "확신과 상관없이 모델이 1등으로 고른 목적지" 기준이다.
    확신 기준(min_confidence)을 넣은 결과는 needs_review_rate와 auto_accuracy로 따로 본다.
    """
    total = len(results)
    correct = sum(r.correct for r in results)
    columns = [*labels, NO_ANSWER]

    confusion = {exp: dict.fromkeys(columns, 0) for exp in labels}
    for r in results:
        confusion[r.expected][r.predicted] += 1

    per_label = {}
    for label in labels:
        tp = confusion[label][label]
        predicted_as = sum(confusion[e][label] for e in labels)
        actual = sum(confusion[label].values())
        precision, recall = _ratio(tp, predicted_as), _ratio(tp, actual)
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision is not None and recall is not None and precision + recall > 0
            else None
        )
        per_label[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": actual,
            "predicted": predicted_as,
        }

    auto = [r for r in results if r.auto_routed]
    input_tokens = sum(r.input_tokens for r in results)
    output_tokens = sum(r.output_tokens for r in results)
    cache_read = sum(r.cache_read_tokens for r in results)
    cache_write = sum(r.cache_write_tokens for r in results)
    cost = (
        config.llm.estimate_cost(input_tokens, output_tokens, cache_read, cache_write)
        if config
        else None
    )
    return {
        "total": total,
        "correct": correct,
        "accuracy": _ratio(correct, total),
        "per_label": per_label,
        "confusion": confusion,
        "columns": columns,
        "needs_review": total - len(auto),
        "needs_review_rate": _ratio(total - len(auto), total),
        "auto_routed": len(auto),
        "auto_correct": sum(r.correct for r in auto),
        "auto_accuracy": _ratio(sum(r.correct for r in auto), len(auto)),
        # 확인 필요로 빠진 것 중 실제로 틀렸을 것: 기준이 '틀릴 것'을 잘 걸러 내는지 본다
        "review_caught_errors": sum(not r.correct for r in results if not r.auto_routed),
        "errors": sum(r.error is not None for r in results),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cost_usd": cost,
    }
