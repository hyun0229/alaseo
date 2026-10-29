"""카카오톡 대화 내보내기(.txt) 입력 플러그인. `alaseo import kakaotalk FILE`

세 가지 형식을 읽는다. 한 파일 안에서는 보통 한 형식만 쓰이지만, 줄마다 모든 형식을 시도한다.

Android
    OOO 님과 카카오톡 대화
    저장한 날짜 : 2025년 1월 2일 오후 9:10

    2025년 1월 2일 오후 9:04                 ← 날짜(구분) 줄
    2025년 1월 2일 오후 9:04, 이름 : 내용     ← 메시지
    여러 줄 메시지는 다음 줄로 이어진다

PC (Windows/Mac)
    --------------- 2025년 1월 2일 목요일 ---------------
    [이름] [오후 9:04] 내용

iOS
    2025년 1월 2일 목요일
    2025. 1. 2. 오후 9:04, 이름 : 내용

메시지 앞 형식에 맞지 않는 줄은 앞 메시지의 다음 줄로 본다(여러 줄 메시지).
"사진", "동영상", "이모티콘", "파일: 이름" 같은 알림은 kind로 표시만 하고, 버리는 것은 core가 한다.
"""

import re
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

from alaseo.spec import ImportRecord, PluginContext

_AMPM = r"(?P<ampm>오전|오후)\s*(?P<h>\d{1,2}):(?P<m>\d{2})"
_ANDROID_MSG = re.compile(
    rf"^(?P<y>\d{{4}})년 (?P<mo>\d{{1,2}})월 (?P<d>\d{{1,2}})일 {_AMPM}, (?P<who>.+?) : (?P<text>.*)$"
)
_IOS_MSG = re.compile(
    rf"^(?P<y>\d{{4}})\. (?P<mo>\d{{1,2}})\. (?P<d>\d{{1,2}})\.? {_AMPM}, (?P<who>.+?) : (?P<text>.*)$"
)
_PC_MSG = re.compile(rf"^\[(?P<who>[^\]]+)\] \[{_AMPM}\] (?P<text>.*)$")
_PC_DATE = re.compile(r"^-{3,}\s*(?P<y>\d{4})년 (?P<mo>\d{1,2})월 (?P<d>\d{1,2})일.*?-{3,}\s*$")
# 메시지가 아닌 시간 줄: 날짜 구분 줄, 들어옴/나감 같은 알림 (" : "가 없음)
_ANDROID_TS_LINE = re.compile(rf"^\d{{4}}년 \d{{1,2}}월 \d{{1,2}}일 {_AMPM}(,.*)?$")
_IOS_TS_LINE = re.compile(rf"^\d{{4}}\. \d{{1,2}}\. \d{{1,2}}\.? {_AMPM}(,.*)?$")
_DAY_LINE = re.compile(r"^\d{4}년 \d{1,2}월 \d{1,2}일 [월화수목금토일]요일$")
_HEADER = re.compile(r"(님과 카카오톡 대화|카카오톡 대화$|^저장한 날짜\s*:)")

_MEDIA = [
    (re.compile(r"^사진(\s*\d+장)?$"), "photo"),
    (re.compile(r"^동영상(\s*\d+개)?$"), "video"),
    (re.compile(r"^(이모티콘|\(이모티콘\)|스티커)$"), "emoticon"),
    (re.compile(r"^음성메시지(\s*\(\d+:\d+\))?$"), "voice"),
    (re.compile(r"^(삭제된 메시지입니다\.?|메시지가 삭제되었습니다\.?)$"), "deleted"),
    (re.compile(r"^파일\s*:\s*\S.*$"), "file"),
]


def _hour24(ampm: str, hour: int) -> int:
    hour %= 12  # 오전 12시 = 0시, 오후 12시 = 12시
    return hour + 12 if ampm == "오후" else hour


def _kind(text: str) -> str:
    stripped = text.strip()
    if "\n" not in stripped:
        for pattern, kind in _MEDIA:
            if pattern.match(stripped):
                return kind
    return "text"


def parse_lines(lines: list[str]) -> Iterator[ImportRecord]:
    current: dict | None = None
    pc_day: date | None = None

    def finish() -> ImportRecord | None:
        if current is None:
            return None
        text = "\n".join(current["lines"]).strip()
        return ImportRecord(
            created_at=current["at"], text=text, sender=current["who"], kind=_kind(text)
        )

    for i, raw in enumerate(lines):
        line = raw.rstrip("\r")
        if i < 3 and _HEADER.search(line):
            continue

        m = _ANDROID_MSG.match(line) or _IOS_MSG.match(line)
        if m:
            done = finish()
            if done:
                yield done
            at = datetime(
                int(m["y"]), int(m["mo"]), int(m["d"]), _hour24(m["ampm"], int(m["h"])), int(m["m"])
            )
            current = {"at": at, "who": m["who"].strip(), "lines": [m["text"]]}
            continue

        m = _PC_MSG.match(line)
        if m and pc_day is not None:
            done = finish()
            if done:
                yield done
            at = datetime.combine(pc_day, datetime.min.time()).replace(
                hour=_hour24(m["ampm"], int(m["h"])), minute=int(m["m"])
            )
            current = {"at": at, "who": m["who"].strip(), "lines": [m["text"]]}
            continue

        m = _PC_DATE.match(line)
        if m or _ANDROID_TS_LINE.match(line) or _IOS_TS_LINE.match(line) or _DAY_LINE.match(line):
            # 날짜 구분 줄이나 알림 줄: 앞 메시지를 끝낸다
            if m:
                pc_day = date(int(m["y"]), int(m["mo"]), int(m["d"]))
            done = finish()
            if done:
                yield done
            current = None
            continue

        if current is not None:
            current["lines"].append(line)  # 여러 줄 메시지의 다음 줄 (빈 줄 포함)

    done = finish()
    if done:
        yield done


class KakaoTalkInput:
    name = "kakaotalk"

    def read(self, path: Path, ctx: PluginContext) -> Iterator[ImportRecord]:
        # utf-8-sig: 파일 앞의 BOM을 떼어 낸다. 줄 끝은 \r\n, \n이 섞여 있어도 된다.
        text = path.read_text(encoding="utf-8-sig")
        return parse_lines(text.splitlines())
