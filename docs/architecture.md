# 구조

[← README](../README.md)

```
src/alaseo/
  core/      본체: Item 모델, 처리 흐름(pipeline), 설정, SQLite, vault+git, 플러그인 찾기(registry)
  spec/      플러그인 약속(Protocol). 플러그인을 만들 때는 이것만 보면 된다
  plugins/   내장 플러그인 (kakaotalk·telegram·discord 입력, text 추출기, secrets 거르개, llm·noop 분류기,
             anthropic·openai-compat 공급자, vault 목적지)
  cli.py     명령줄. 얇게 두고 일은 core가 한다
```

- **core는 plugins를 import하지 않는다.** 내장 플러그인도 `pyproject.toml`의 entry point로 등록되고, core는 이름으로만 찾는다. 그래서 내장이든 남이 만든 것이든 똑같이 붙고 똑같이 바꿀 수 있다.
- 처리 흐름: 던지기 → **추출기**(글 뽑기) → **거르개**(비밀값이면 막음) → inbox에 저장 → **분류기**(어디로?) → 확신이 높으면 **목적지 플러그인**으로 보냄, 낮으면 inbox에 남겨 사람에게 묻는다.
- 분류기가 설정에 없는 목적지를 말하면 무시하고 사람에게 묻는다. 던져진 글 속의 지시(프롬프트 인젝션)가 엉뚱한 곳으로 보내지 못하게.

## vault

```
~/alaseo-vault/
  .alaseo/alaseo.db   SQLite 장부: 자료(items), 처리 기록(events), 가져온 메시지 열쇠(source_keys),
                      작은 상태 값(state: 봇 주인·텔레그램 offset), 가져온 원본 파일(import_files) (git 제외)
                      막힌 자료는 가린 미리보기만, 제외된 자료는 글이 여기에만 있다
  inbox/              아직 목적지가 없는 노트
  학원/ 아이디어/ ...   목적지마다 폴더
  미분류/              가져오기에서 확신이 낮았던 긴 지난 자료 (import.low_confidence: archive)
  files/              원본 사진·PDF (git 제외, 고치거나 지우지 않음)
    imports/          가져오기에 쓴 내보내기 파일 원본
    telegram/         텔레그램으로 받은 사진·문서·음성
    discord/          디스코드로 받은 첨부 파일
  trash/              지울 때는 여기로
```

노트는 YAML frontmatter가 붙은 마크다운(`<id>.md`)이다. 바뀔 때마다 vault의 로컬 git에 commit이 남는다(원격 없음).
