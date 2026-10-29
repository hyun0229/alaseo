"""비밀값 거르개: API 키, 비밀번호, 계좌번호처럼 밖에 나가면 안 되는 글을 찾는다.

여기서 걸린 자료는 core가 막는다(blocked). LLM에 보내지 않고, vault·git에 쓰지 않는다.
메모 하나 때문에 키가 외부 API 기록이나 git 기록에 영원히 남는 일을 막으려는 것이다.

규칙 (이름: 찾는 것)
- anthropic_key, openai_key, aws_access_key, github_token, slack_token, google_api_key:
  잘 알려진 키 모양 (sk-ant-…, sk-…, AKIA…, ghp_…/github_pat_…, xoxb-…, AIza…)
- jwt: eyJ… 로 시작하는 세 조각 토큰
- private_key: -----BEGIN … PRIVATE KEY----- 블록
- labeled_secret: "password: …", "비번 …", "token=…"처럼 이름표 뒤에 붙은 값
  (주소 안의 `pwd=`는 통과: Zoom 같은 회의 초대 링크에 늘 붙어 있다)
- connection_string: 주소 안에 아이디:비밀번호가 들어 있는 것 (postgres://user:pw@host)
- high_entropy: 32자 이상, 대·소문자·숫자가 섞인 무작위 같은 문자열 (주소 안은 제외)
- bank_account: 한국 계좌번호 모양 (숫자 묶음 3~4개, 전화번호·날짜 제외) 또는 은행 이름 옆 긴 숫자
- resident_id: 주민등록번호 모양, card_number: 카드 번호 (Luhn 검사 통과)
- lone_password: 메모 전체가 낱말 하나이고 영문·숫자·특수문자(!@#$%^&*?~)가 모두 섞인 것.
  나에게 보내는 메모에 비밀번호만 적어 두는 경우가 많아서 둔 규칙이다 (예: abcd12!)
- bank_account(숫자만): 메모 전체가 10~14자리 숫자뿐인 것 (휴대폰 번호 제외)

오탐(괜히 막는 것)도 줄이려고 했다. 보통 한국어 메모, 주소(URL), 3.9.13 같은 버전 번호,
전화번호, 날짜, git 커밋 해시는 통과해야 한다. 테스트에서 양쪽 다 확인한다.
"""

import math
import re
from collections import Counter

from alaseo.spec import FilterHit, PluginContext

# ---- 모양이 정해진 키 ----
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai_key", re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    (
        "private_key",
        re.compile(
            r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----(?:.*?-----END (?:[A-Z]+ )*PRIVATE KEY-----)?",
            re.DOTALL,
        ),
    ),
    # scheme://아이디:비밀번호@호스트  (https://example.com 같은 보통 주소는 ':'와 '@'가 없어 통과)
    ("connection_string", re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@[^\s]+")),
    (
        "resident_id",
        re.compile(r"(?<![\d-])\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-[1-4]\d{6}(?![\d-])"),
    ),
]

# ---- 이름표 + 값 ----
# 비밀번호류: 숫자만 있는 값(PIN)도 비밀로 본다
_PASSWORD_LABELS = r"password|passwd|pwd|pw|passcode|비번|비밀번호|패스워드|암호"
# 토큰류: 숫자만 있는 값은 보통 설정값(max token: 4096)이라 통과
_TOKEN_LABELS = r"client[_ ]?secret|secret[_ ]?key|secret|api[_ ]?key|access[_ ]?token|auth[_ ]?token|token|apikey"
_LABELED = re.compile(
    rf"(?i)(?<![A-Za-z0-9_])(?P<label>{_PASSWORD_LABELS}|{_TOKEN_LABELS})(?![A-Za-z0-9_])"
    r"(?P<sep>\s*[:=]\s*|\s*(?:은|는|이|가)?\s+|(?:은|는)\s*)"
    r"[\"'`]?(?P<value>[^\s\"'`,;]+)"
)
_HANGUL = re.compile(r"[\uac00-\ud7a3\u3131-\u318e]")

# ---- 무작위 같은 긴 문자열 ----
_TOKENISH = re.compile(r"[A-Za-z0-9+/=_\-]{32,}")
_URL = re.compile(r"https?://\S+")

# ---- 계좌·카드 ----
_DASHED_NUMBER = re.compile(r"(?<![\d.\-])\d{2,6}(?:[- ]\d{2,7}){2,3}(?![\d.\-])")
_BANK_WORDS = (
    r"은행|계좌|입금|송금|국민|신한|우리|하나|농협|기업|카카오뱅크|카뱅|토스|케이뱅크|우체국|새마을|"
    r"수협|신협|IBK|KB|NH|SC|씨티"
)
_BANK_NEAR_NUMBER = re.compile(rf"(?:{_BANK_WORDS})\D{{0,15}}?(?P<num>\d[\d\- ]{{8,18}}\d)")
_CARD = re.compile(r"(?<!\d)\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{4}(?!\d)")


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(c / len(text) * math.log2(c / len(text)) for c in counts.values())


def _looks_random(token: str) -> bool:
    """대·소문자·숫자가 모두 섞였고 글자가 고르게 퍼져 있으면 무작위(키)로 본다.

    소문자 16진수(git 해시), 단어를 이은 긴 이름(snake_case)은 섞임이 부족해 통과한다.
    """
    classes = sum(bool(re.search(p, token)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    return classes == 3 and _entropy(token) >= 4.0


def _secret_value(label: str, value: str) -> bool:
    """이름표 뒤의 값이 진짜 비밀값처럼 보이는지. '비밀번호 바꿔야 함' 같은 보통 문장은 통과."""
    value = value.strip(".")
    if len(value) < 4 or _HANGUL.search(value):
        return False
    if re.fullmatch(rf"(?i){_PASSWORD_LABELS}", label):
        # 비밀번호: 숫자(PIN)도 비밀. 영어 낱말 하나(reset, change ...)는 통과
        return bool(re.search(r"\d", value)) or bool(re.search(r"[^A-Za-z]", value))
    # 토큰·키: 숫자만이면 설정값(4096 등)으로 보고 통과. 8자 이상이고 숫자나 기호가 섞여야 함
    if value.isdigit() or len(value) < 8:
        return False
    return bool(re.search(r"[\d_\-+/=]", value))


def _is_phone_or_date(groups: list[str]) -> bool:
    digits = "".join(groups)
    if groups[0].startswith("01") and len(groups) == 3 and len(digits) in (10, 11):
        return True  # 휴대폰 010-1234-5678
    if groups[0] in ("02", "031", "032", "051", "070", "080", "1588", "1577", "1544"):
        return len(groups) == 3  # 지역번호·대표번호
    if len(groups) == 3 and len(groups[0]) == 4 and groups[0][:2] in ("19", "20"):
        return len(groups[1]) <= 2 and len(groups[2]) <= 2  # 날짜 2025-01-02
    return False


def _luhn(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


_EMAIL = re.compile(r"^[\w.+\-]+@[\w\-]+(\.[\w\-]+)+$")


def _lone_token_hits(text: str) -> list[FilterHit]:
    """메모 전체가 낱말 하나일 때만 보는 규칙들 (비밀번호만, 계좌번호만 적어 둔 메모)."""
    stripped = text.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        return []
    start = text.index(stripped)
    span = {"start": start, "end": start + len(stripped)}
    if (
        6 <= len(stripped) <= 40
        and not _HANGUL.search(stripped)
        and not _EMAIL.match(stripped)
        and "://" not in stripped
        and re.search(r"[A-Za-z]", stripped)
        and re.search(r"\d", stripped)
        and re.search(r"[!@#$%^&*?~]", stripped)
    ):
        return [FilterHit(rule="lone_password", **span)]
    if re.fullmatch(r"\d[\d\-]*\d", stripped):
        groups = stripped.split("-")
        digits = "".join(groups)
        phone = len(groups) == 1 and digits.startswith("01") and len(digits) in (10, 11)
        if 10 <= len(digits) <= 14 and not phone and not _is_phone_or_date(groups):
            return [FilterHit(rule="bank_account", **span)]
    return []


def find_secrets(text: str) -> list[FilterHit]:
    """글에서 비밀값처럼 보이는 곳을 모두 찾는다. 겹치는 곳도 그대로 돌려준다(가릴 때 합친다)."""
    hits: list[FilterHit] = _lone_token_hits(text)
    for rule, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            # "sk-hynix-semiconductor-report" 같은 낱말 이음은 키가 아니다: 숫자와 대문자가 섞여야 키
            if rule == "openai_key" and not (
                re.search(r"\d", m.group()) and re.search(r"[A-Z]", m.group())
            ):
                continue
            hits.append(FilterHit(rule=rule, start=m.start(), end=m.end()))

    url_spans = [m.span() for m in _URL.finditer(text)]
    for m in _LABELED.finditer(text):
        # 회의 링크(Zoom 등)의 `?pwd=…`는 링크를 아는 사람이면 누구나 들어오는 초대용 값이라 통과
        in_url = any(s <= m.start() < e for s, e in url_spans)
        if in_url and m.group("label").lower() == "pwd":
            continue
        if _secret_value(m.group("label"), m.group("value")):
            hits.append(
                FilterHit(rule="labeled_secret", start=m.start("value"), end=m.end("value"))
            )

    for m in _TOKENISH.finditer(text):
        inside_url = any(s <= m.start() < e for s, e in url_spans)
        if not inside_url and _looks_random(m.group()):
            hits.append(FilterHit(rule="high_entropy", start=m.start(), end=m.end()))

    card_spans = []
    for m in _CARD.finditer(text):
        if _luhn(re.sub(r"\D", "", m.group())):
            hits.append(FilterHit(rule="card_number", start=m.start(), end=m.end()))
            card_spans.append(m.span())

    for m in _DASHED_NUMBER.finditer(text):
        groups = re.split(r"[- ]", m.group())
        digits = "".join(groups)
        if " " in m.group() and "-" not in m.group():
            continue  # 띄어쓰기만으로 나뉜 숫자는 보통 다른 뜻 (점수, 개수 ...)
        if not 10 <= len(digits) <= 14 or _is_phone_or_date(groups):
            continue
        if any(s <= m.start() < e for s, e in card_spans):
            continue
        hits.append(FilterHit(rule="bank_account", start=m.start(), end=m.end()))
    for m in _BANK_NEAR_NUMBER.finditer(text):
        num = m.group("num")
        digits = re.sub(r"\D", "", num)
        groups = re.split(r"[- ]+", num)
        if 10 <= len(digits) <= 14 and not _is_phone_or_date(groups):
            hits.append(FilterHit(rule="bank_account", start=m.start("num"), end=m.end("num")))
    return hits


class SecretFilter:
    name = "secrets"

    def check(self, text: str, ctx: PluginContext) -> list[FilterHit]:
        return find_secrets(text)
