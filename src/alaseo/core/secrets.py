"""API 키 읽기.

키는 `~/.config/secrets/<이름>` 파일에 있다(사용자가 `secret set <이름>`으로 넣는다).
설정에는 키의 **이름**만 적고, 값은 실행 중에 이 모듈이 파일에서 읽어 SDK에 바로 넘긴다.

지켜야 할 것:
- 키 값을 로그, 오류 메시지, 처리 기록(events), DB, git에 남기지 않는다.
- 그래서 이 모듈의 오류 메시지에는 키 이름만 들어가고 값은 절대 들어가지 않는다.
"""

import re
from pathlib import Path

from alaseo.core.errors import SecretMissingError

SECRETS_DIR = Path("~/.config/secrets")

# 이름이 경로를 벗어나지 못하게 (예: "../../etc/passwd")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def secret_path(name: str) -> Path:
    if not _SAFE_NAME.match(name):
        raise SecretMissingError(f"키 이름 '{name}'은 쓸 수 없습니다 (영문, 숫자, _ . - 만)")
    return SECRETS_DIR.expanduser() / name


def has_secret(name: str) -> bool:
    """키 파일이 있는지만 본다. 내용은 읽지 않는다."""
    try:
        return secret_path(name).is_file()
    except SecretMissingError:
        return False


def read_secret(name: str) -> str:
    """키 값을 읽어 돌려준다. 돌려받은 값은 SDK에 넘기기만 하고 어디에도 적지 않는다."""
    path = secret_path(name)
    if not path.is_file():
        raise SecretMissingError(
            f"API 키 '{name}'가 없습니다. SSH에서 `secret set {name}`으로 넣으세요."
        )
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise SecretMissingError(f"API 키 '{name}' 파일이 비어 있습니다.")
    return value
