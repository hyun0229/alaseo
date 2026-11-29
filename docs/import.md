# 가져오기 (카카오톡 대화 등)

[← README](../README.md)

```bash
uv run alaseo import kakaotalk 대화.txt --dry-run
uv run alaseo import kakaotalk 대화.txt [--since 2024-01-01] [--limit N | --sample N --seed 0] [--merge-within 2] [--yes]
```

카카오톡 "대화 내보내기" 텍스트 파일을 읽는다(Android, PC, iOS 형식). 메시지마다 원래 시간이 `created_at`이 된다. API를 부르기 **전에** 돈이 들지 않는 규칙으로 먼저 거르고, 규칙마다 몇 개가 빠졌는지와 예상 토큰·비용을 보여 준 뒤 확인을 받는다(`--yes`면 묻지 않음, `--dry-run`이면 미리보기만).

거르는 순서:

1. `--since` 이전 메시지
2. 사진·동영상·이모티콘 같은 알림, `파일: 이름`만 있는 메시지
3. 빈 메시지, 설정 `import.drop_patterns`(정규식)에 맞는 메시지
4. 글이 똑같은 메시지 (가장 최근 것만 남김)
5. 글이 거의 같은 메시지: `import.near_duplicate_ratio`(기본 0.9) 이상 비슷한 더 최근 메시지가 있으면 옛것을 버린다(고쳐 쓴 메모). `near_duplicate_min_chars`(기본 15)보다 짧은 글은 한 글자 차이도 뜻이 달라서 보지 않는다
6. 이미 가져온 메시지: 메시지마다 (시간 + 보낸 사람 + 글)의 해시를 DB에 UNIQUE로 남겨서, 같은 파일이나 더 새 내보내기 파일을 다시 가져와도 겹치지 않는다
7. (선택) `--merge-within N`: N분 안에 이어 보낸 메시지를 하나로 묶는다. 기본은 끔. 미리보기에 1분·2분으로 묶으면 몇 개가 줄어드는지 나온다
8. (선택) `--sample N`(해마다 고르게, seed가 같으면 같은 표본) 또는 `--limit N`(앞에서부터)
9. 비밀값 거르개 → 막힘

**제외**: 설정 `import.allow_exclude: true`면 분류기가 목적지 대신 "제외"를 고를 수 있다. 이유는 `import.exclude_reasons`(기본: 지난학교자료, 무의미, 감정토로, 타인개인정보, 기타) 중에서 고르고, 무엇을 제외할지는 `import.exclude_rules`(자유 글)로 알려 준다. 제외된 것은 **DB에만** 남고 vault에는 쓰지 않는다. `alaseo excluded`로 보고, `alaseo route <id> <목적지>`로 건진다. 평소 `throw`에서는 제외가 아예 보이지 않는다. 확신이 낮은 제외는 바로 제외하지 않고 확인 필요로 남긴다.

**확신이 낮은 지난 자료** (`import.low_confidence`):

- `review`(기본): inbox에 남겨 하나씩 묻는다.
- `archive`: 묻지 않는다. 글이 `archive_min_chars`(기본 50)자 이상이면 vault의 `미분류/` 폴더에 두고(나중에 검색된다), 모델의 첫 짐작은 `추측:<목적지>` 태그로 남긴다. 더 짧으면 DB에만 둔다(`skipped_short`, `alaseo excluded --all`). 어느 쪽이든 `alaseo route <id> <목적지>`로 옮길 수 있고, 그러면 `추측:` 태그는 빠진다. 지난 메모 수백 개를 하나하나 묻지 않으려는 것이다.

**원본 파일**: 실제로 가져올 때(`--dry-run`이 아닐 때) 내보내기 파일을 `<vault>/files/imports/`에 그대로 복사하고 sha256을 DB에 남긴다. 같은 파일이면 다시 복사하지 않는다. `files/`는 git에 넣지 않는다.

판단은 `import.concurrency`(기본 4)개씩 동시에 부른다. 중간에 멈춰도 판단을 마친 것만 기록되므로 다시 실행하면 이어서 한다. git commit은 끝에 한 번만 한다.

> **TODO**: 수천 개 이상을 가져올 때는 Message Batches API(약 50% 할인, 비동기)를 쓰는 편이 낫다. 아직은 동기 호출이다.

입력 플러그인도 플러그인이다(`alaseo.inputs` 칸). 파일 형식만 알면 된다: `read(path, ctx)`가 `ImportRecord`(시간, 보낸 사람, 글, 종류)를 돌려주면 거르기·판단·저장은 core가 한다.
