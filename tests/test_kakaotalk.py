"""카카오톡 내보내기 파싱. 모두 지어낸(합성) 대화다."""

from datetime import datetime
from pathlib import Path

from alaseo.plugins.kakaotalk_input import KakaoTalkInput, parse_lines

ANDROID = (
    "﻿테스트 님과 카카오톡 대화\r\n"
    "저장한 날짜 : 2025년 1월 3일 오전 9:00\r\n"
    "\r\n"
    "\r\n"
    "2024년 12월 31일 오후 11:58\r\n"
    "2024년 12월 31일 오후 11:58, 나 : 올해 마지막 메모\n"
    "\n"
    "2025년 1월 2일 오전 12:05\n"
    "2025년 1월 2일 오전 12:05, 나 : 여러 줄 메모 첫 줄\n"
    "둘째 줄\n"
    "\n"
    "넷째 줄 (빈 줄 다음)\n"
    "2025년 1월 2일 오후 12:30, 나 : 사진\n"
    "2025년 1월 2일 오후 12:31, 나 : 사진 3장\n"
    "2025년 1월 2일 오후 12:32, 나 : 파일: 강의자료.pdf\n"
    "2025년 1월 2일 오후 12:33, 나 : 이모티콘\n"
    "2025년 1월 2일 오후 1:04, 나 : 시간 : 콜론이 들어간 내용\n"
    "\n"
)

PC = (
    "테스트 님과 카카오톡 대화\n"
    "저장한 날짜 : 2025-01-03 09:00:00\n"
    "\n"
    "--------------- 2025년 1월 2일 목요일 ---------------\n"
    "[나] [오후 9:04] PC 형식 메모\n"
    "[나] [오후 9:05] 두 줄 메모\n"
    "이어지는 줄\n"
    "--------------- 2025년 1월 3일 금요일 ---------------\n"
    "[나] [오전 12:01] 자정 지나서\n"
    "[나] [오전 10:00] 동영상\n"
)

IOS = (
    "테스트 님과 카카오톡 대화\n"
    "저장한 날짜 : 2025. 1. 3. 오전 9:00\n"
    "\n"
    "2025년 1월 2일 목요일\n"
    "2025. 1. 2. 오후 9:04, 나 : iOS 형식 메모\n"
    "2025. 1. 2. 오후 12:00, 나 : 정오 메모\n"
    "다음 줄\n"
)


def _parse(text: str):
    return list(parse_lines(text.splitlines()))


def test_android_format(tmp_path: Path):
    path = tmp_path / "talk.txt"
    path.write_bytes(ANDROID.encode("utf-8"))  # BOM, \r\n과 \n 섞임
    records = list(KakaoTalkInput().read(path, ctx=None))

    texts = [r.text for r in records]
    assert texts[0] == "올해 마지막 메모"
    assert records[0].created_at == datetime(2024, 12, 31, 23, 58)
    assert texts[1] == "여러 줄 메모 첫 줄\n둘째 줄\n\n넷째 줄 (빈 줄 다음)"
    assert records[1].created_at == datetime(2025, 1, 2, 0, 5)  # 오전 12시 = 0시
    assert [r.kind for r in records[2:6]] == ["photo", "photo", "file", "emoticon"]
    assert records[2].created_at.hour == 12  # 오후 12시 = 12시
    assert texts[6] == "시간 : 콜론이 들어간 내용"  # 첫 " : "에서만 나눈다
    assert records[6].created_at == datetime(2025, 1, 2, 13, 4)
    assert all(r.sender == "나" for r in records)
    assert len(records) == 7  # 머리말, 날짜 줄은 메시지가 아니다


def test_pc_format():
    records = _parse(PC)
    assert [r.text for r in records] == [
        "PC 형식 메모",
        "두 줄 메모\n이어지는 줄",
        "자정 지나서",
        "동영상",
    ]
    assert records[0].created_at == datetime(2025, 1, 2, 21, 4)
    assert records[2].created_at == datetime(2025, 1, 3, 0, 1)
    assert records[3].kind == "video"


def test_ios_format():
    records = _parse(IOS)
    assert [r.text for r in records] == ["iOS 형식 메모", "정오 메모\n다음 줄"]
    assert records[0].created_at == datetime(2025, 1, 2, 21, 4)
    assert records[1].created_at == datetime(2025, 1, 2, 12, 0)


def test_media_word_inside_longer_text_is_text():
    records = _parse("2025년 1월 2일 오후 1:00, 나 : 사진 찍는 법 정리\n")
    assert records[0].kind == "text"
