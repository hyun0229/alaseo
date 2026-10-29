"""eval: 정확도·정밀도·재현율 계산과 `alaseo eval classify` 명령. 진짜 LLM은 부르지 않는다."""

import json
from pathlib import Path

import pytest
import yaml

from alaseo.core.config import load_config
from alaseo.core.errors import ConfigError
from alaseo.core.evaluate import NO_ANSWER, CaseResult, compute_metrics, load_dataset

REPO = Path(__file__).resolve().parents[1]


def _r(id, expected, predicted, confidence=0.9, auto=True):
    return CaseResult(
        id=id,
        expected=expected,
        predicted=predicted,
        confidence=confidence,
        auto_routed=auto,
        correct=expected == predicted,
        input_tokens=100,
        output_tokens=10,
    )


def test_metrics_by_hand():
    results = [
        _r("1", "학원", "학원"),
        _r("2", "학원", "회사"),  # 학원을 회사로 틀림
        _r("3", "회사", "회사"),
        _r("4", "회사", "회사", confidence=0.4, auto=False),  # 맞았지만 확인 필요
        _r("5", "일정", NO_ANSWER, confidence=None, auto=False),
    ]
    m = compute_metrics(results, ["학원", "회사", "일정"])

    assert m["accuracy"] == pytest.approx(3 / 5)
    # 학원: 모델이 학원이라 한 것 1개 중 1개 맞음 → 정밀도 1.0, 진짜 학원 2개 중 1개 → 재현율 0.5
    assert m["per_label"]["학원"]["precision"] == 1.0
    assert m["per_label"]["학원"]["recall"] == 0.5
    # 회사: 회사라고 한 3개 중 2개 맞음, 진짜 회사 2개 모두 맞힘
    assert m["per_label"]["회사"]["precision"] == pytest.approx(2 / 3)
    assert m["per_label"]["회사"]["recall"] == 1.0
    assert m["per_label"]["일정"]["precision"] is None  # 일정이라고 한 적 없음
    assert m["confusion"]["학원"]["회사"] == 1
    assert m["confusion"]["일정"][NO_ANSWER] == 1
    assert m["needs_review"] == 2 and m["needs_review_rate"] == pytest.approx(0.4)
    assert m["auto_routed"] == 3 and m["auto_accuracy"] == pytest.approx(2 / 3)
    assert m["review_caught_errors"] == 1  # 확인 필요로 빠진 2개 중 1개가 실제로 틀린 것
    assert m["input_tokens"] == 500 and m["cost_usd"] is None


def test_bundled_korean_dataset_matches_example_config(config_path):
    config = load_config(config_path)
    dataset = load_dataset(REPO / "evals" / "classify_ko.yaml", config)
    assert len(dataset.items) == 24
    assert {c.expected for c in dataset.items} == {d.name for d in config.destinations}
    assert sum(c.hint is not None for c in dataset.items) >= 2


def test_dataset_with_unknown_label_is_rejected(config_path, tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"items": [{"id": "a", "text": "x", "expected": "없는곳"}]}))
    with pytest.raises(ConfigError, match="없는곳"):
        load_dataset(path, load_config(config_path))


KEYWORD_PLUGIN = """
from alaseo.spec import Decision, Usage


class Keyword:
    name = "keyword"

    def classify(self, item, destinations, ctx):
        if "약속" in item.text:
            return Decision(destination="일정·할 일", confidence=0.9,
                            usage=Usage(input_tokens=1000, output_tokens=100))
        if "수업" in item.text:
            return Decision(destination="학원", confidence=0.5)
        return None


PLUGINS = {"classifiers": {"keyword": Keyword}}
"""


def test_eval_command_prints_report_and_writes_json(cli, config_path, tmp_path):
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "kw.py").write_text(KEYWORD_PLUGIN)
    text = config_path.read_text(encoding="utf-8").replace(
        "classifier: [llm, noop]", "classifier: [keyword]"
    )
    config_path.write_text(text, encoding="utf-8")
    dataset = tmp_path / "set.yaml"
    dataset.write_text(
        yaml.safe_dump(
            {
                "items": [
                    {"id": "a", "text": "오늘 밤 약속", "expected": "일정·할 일"},
                    {"id": "b", "text": "수업 예제", "expected": "학원"},
                    {"id": "c", "text": "그냥 일기", "expected": "일상"},
                ]
            },
            allow_unicode=True,
        )
    )

    result = cli("eval", "classify", str(dataset))
    assert result.exit_code == 0, result.output
    assert "정확도: 67% (2/3)" in result.output
    assert "확인 필요(자동으로 안 보냄): 67% (2개)" in result.output
    assert "자동 처리 정확도: 100% (1/1)" in result.output
    assert "혼동 행렬" in result.output
    assert "X c  정답 일상, 판단 (없음)" in result.output

    reports = list((tmp_path / "results").glob("set-*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["metrics"]["correct"] == 2 and len(report["results"]) == 3
    assert report["metrics"]["cost_usd"] == pytest.approx((1000 * 0.10 + 100 * 0.50) / 1e6)
    assert not (tmp_path / "vault").exists()  # vault는 건드리지 않는다
