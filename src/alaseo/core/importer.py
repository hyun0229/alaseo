"""가져오기(import) 계획 세우기: 내보내기 파일의 메시지 → 판단할 자료 목록.

API를 부르기 전에, 돈이 들지 않는 규칙으로 먼저 거른다. 순서대로:

    1. --since 이전 메시지
    2. 사진·동영상·이모티콘 같은 알림, "파일: 이름"만 있는 메시지 (입력 플러그인이 kind로 알려 줌)
    3. 빈 메시지
    4. 설정 import.drop_patterns 정규식에 맞는 메시지
    5. 글이 똑같은 메시지 (가장 최근 것만 남긴다)
    6. 이미 가져온 메시지 (source_keys에 열쇠가 있음)
    7. (선택) 몇 분 안에 이어 보낸 메시지를 하나로 묶기 (--merge-within)
    8. (선택) 표본(--sample, 해마다 고르게) 또는 앞에서부터 N개(--limit)
    9. 비밀값 거르개 → 막힘(blocked). 판단하지 않는다

이 모듈은 계산만 한다. DB·vault에 쓰는 일은 pipeline이 한다. 그래서 --dry-run이 쉽다.
"""

import hashlib
import random
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from alaseo.core.config import AppConfig
from alaseo.core.models import FilterHit, ImportRecord

# kind별로 사람에게 보여 줄 이름. 여기 없는 kind도 text가 아니면 버린다.
MEDIA_KINDS = {
    "photo": "사진",
    "video": "동영상",
    "emoticon": "이모티콘",
    "voice": "음성메시지",
    "deleted": "삭제된 메시지",
    "system": "시스템 알림",
}


def source_key(record: ImportRecord) -> str:
    """메시지 하나의 변하지 않는 열쇠: 시간 + 보낸 사람 + 글의 해시.

    시간은 파일에 적힌 그대로(시간대 없이) 쓴다. 컴퓨터 시간대가 바뀌어도 열쇠는 같다.
    같은 내보내기 파일이나 더 새 파일을 다시 가져오면 이 열쇠로 이미 가져온 것을 건너뛴다.
    """
    ts = record.created_at.replace(tzinfo=None).isoformat(timespec="minutes")
    raw = f"{ts}\x1f{record.sender or ''}\x1f{record.text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class Candidate:
    """판단할 자료 하나. 묶기를 켜면 메시지 여러 개가 하나가 된다."""

    created_at: datetime
    text: str
    keys: list[str]
    messages: int = 1
    last_at: datetime | None = None  # 묶인 마지막 메시지 시간 (묶기 계산용)

    @property
    def end(self) -> datetime:
        return self.last_at or self.created_at


@dataclass
class ImportPlan:
    total: int = 0
    steps: list[tuple[str, int]] = field(default_factory=list)  # (규칙 이름, 줄어든 수)
    merge_preview: dict[int, int] = field(default_factory=dict)  # 분 → 묶으면 줄어드는 수
    blocked: list[tuple[Candidate, list[FilterHit]]] = field(default_factory=list)
    to_classify: list[Candidate] = field(default_factory=list)
    est_input_tokens: int = 0
    est_output_tokens: int = 0
    est_cost_usd: float | None = None  # 캐시 없이
    est_cost_cached_usd: float | None = None  # 고정 부분(시스템 프롬프트)이 캐시에서 읽힐 때

    @property
    def blocked_by_rule(self) -> Counter[str]:
        counts: Counter[str] = Counter()
        for _, hits in self.blocked:
            counts.update({h.rule for h in hits})
        return counts


def merge_bursts(candidates: list[Candidate], minutes: int) -> list[Candidate]:
    """앞 메시지와 minutes분 이내로 이어 보낸 메시지를 하나로 묶는다 (시간순 목록)."""
    merged: list[Candidate] = []
    for cand in candidates:
        last = merged[-1] if merged else None
        if last and (cand.created_at - last.end).total_seconds() <= minutes * 60:
            last.text = f"{last.text}\n{cand.text}"
            last.keys = last.keys + cand.keys
            last.messages += cand.messages
            last.last_at = cand.created_at
        else:
            merged.append(
                Candidate(cand.created_at, cand.text, list(cand.keys), cand.messages, cand.last_at)
            )
    return merged


def stratified_sample(candidates: list[Candidate], n: int, seed: int) -> list[Candidate]:
    """해(year)마다 개수에 비례해 고르게 n개를 뽑는다. 같은 seed면 늘 같은 결과."""
    if n >= len(candidates):
        return list(candidates)
    by_year: dict[int, list[Candidate]] = {}
    for cand in candidates:
        by_year.setdefault(cand.created_at.year, []).append(cand)
    years = sorted(by_year)
    # 비례 배분 + 남는 자리는 소수점이 큰 해부터 (최대 나머지 방식). 해마다 최소 1개(가능하면).
    quotas = {y: n * len(by_year[y]) / len(candidates) for y in years}
    alloc = {y: int(quotas[y]) for y in years}
    if n >= len(years):
        for y in years:
            alloc[y] = max(alloc[y], 1)
    while sum(alloc.values()) > n:
        y = max((y for y in years if alloc[y] > 1), key=lambda y: alloc[y] - quotas[y])
        alloc[y] -= 1
    for y in sorted(years, key=lambda y: quotas[y] - int(quotas[y]), reverse=True):
        if sum(alloc.values()) >= n:
            break
        if alloc[y] < len(by_year[y]):
            alloc[y] += 1
    rng = random.Random(seed)
    picked = [c for y in years for c in rng.sample(by_year[y], min(alloc[y], len(by_year[y])))]
    return sorted(picked, key=lambda c: c.created_at)


# 답 형식(JSON Schema)과 요청 틀이 차지하는 입력 토큰 어림값
SCHEMA_OVERHEAD_TOKENS = 150


def estimate_tokens(text: str) -> int:
    """API 없이 토큰 수를 어림한다. 한글은 한 글자에 약 2.2토큰, 그 밖은 약 3글자에 1토큰.

    Claude Haiku 5.5로 한국어 메모를 판단해 본 실제 값에 맞춘 어림값이다. 모델·토크나이저가 바뀌면
    달라질 수 있고, 미리보기용이라 실제와 10~20% 다를 수 있다. 실제 값은 처리 기록(events)에 남는다.
    """
    hangul = sum(1 for ch in text if "가" <= ch <= "힣")
    return int(hangul * 2.2 + (len(text) - hangul) / 3.0) + 1


def plan_import(
    records: Iterable[ImportRecord],
    *,
    config: AppConfig,
    known_keys: set[str],
    screen: Callable[[str], list[FilterHit]],
    prompt_tokens: Callable[[Candidate], tuple[int, int]] | None = None,
    since: date | None = None,
    limit: int | None = None,
    sample: int | None = None,
    seed: int = 0,
    merge_within: int | None = None,
) -> ImportPlan:
    plan = ImportPlan()
    items = sorted(records, key=lambda r: r.created_at)
    plan.total = len(items)

    def step(label: str, kept: list) -> list:
        plan.steps.append((label, len(current) - len(kept)))
        return kept

    current: list = items
    if since is not None:
        current = step("--since 이전", [r for r in current if r.created_at.date() >= since])
    current = step(
        "사진·동영상·이모티콘 등 알림",
        [r for r in current if r.kind in ("text", "file")],
    )
    current = step("'파일: 이름'만 있는 메시지", [r for r in current if r.kind == "text"])
    current = step("빈 메시지", [r for r in current if r.text.strip()])
    patterns = [re.compile(p) for p in config.import_.drop_patterns]
    current = step(
        "drop_patterns에 맞음",
        [r for r in current if not any(p.search(r.text.strip()) for p in patterns)],
    )
    # 같은 글은 가장 최근 것만 남긴다 (시간순이므로 뒤에서부터 본다).
    # "이미 가져옴"보다 먼저 한다: 그래야 다시 가져올 때 옛 사본이 새로 들어오지 않는다.
    seen: set[str] = set()
    latest: list = []
    for r in reversed(current):
        norm = " ".join(r.text.split())
        if norm not in seen:
            seen.add(norm)
            latest.append(r)
    current = step("같은 글 중복 (최신만 남김)", list(reversed(latest)))
    current = [(r, source_key(r)) for r in current]
    current = step("이미 가져온 메시지", [(r, k) for r, k in current if k not in known_keys])

    cands = [Candidate(r.created_at, r.text.strip(), [k]) for r, k in current]
    plan.merge_preview = {m: len(cands) - len(merge_bursts(cands, m)) for m in (1, 2)}
    if merge_within:
        current = cands
        cands = step(f"{merge_within}분 안의 메시지 묶기", merge_bursts(cands, merge_within))
    current = cands
    if sample is not None:
        current = step(f"표본 {sample}개 (seed {seed})", stratified_sample(current, sample, seed))
    elif limit is not None:
        current = step(f"앞에서부터 {limit}개", current[:limit])

    for cand in current:
        hits = screen(cand.text)
        if hits:
            plan.blocked.append((cand, hits))
        else:
            plan.to_classify.append(cand)
    plan.steps.append(("비밀값 의심 → 막힘(blocked)", len(plan.blocked)))

    if prompt_tokens is not None and plan.to_classify:
        parts = [prompt_tokens(c) for c in plan.to_classify]
        fixed = sum(f for f, _ in parts)
        varying = sum(v for _, v in parts)
        plan.est_input_tokens = fixed + varying
        plan.est_output_tokens = config.import_.expected_output_tokens * len(plan.to_classify)
        llm = config.llm
        plan.est_cost_usd = llm.estimate_cost(plan.est_input_tokens, plan.est_output_tokens)
        # 캐시: 처음 동시에 나가는 몇 개는 캐시에 쓰고(1.25배), 나머지는 읽는다(0.1배)
        writes = min(config.import_.concurrency, len(parts))
        write_tokens = sum(f for f, _ in parts[:writes])
        plan.est_cost_cached_usd = llm.estimate_cost(
            varying, plan.est_output_tokens, fixed - write_tokens, write_tokens
        )
    return plan
