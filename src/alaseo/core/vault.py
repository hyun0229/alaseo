"""vault 폴더와 그 안의 로컬 git.

vault 구조:
    <vault>/
      .alaseo/alaseo.db   SQLite (git 제외)
      inbox/              아직 목적지가 정해지지 않은 노트
      <목적지>/            목적지마다 폴더 하나 (설정의 destinations)
      미분류/              가져오기에서 확신이 낮았던 긴 지난 자료 (import.low_confidence: archive)
      files/              원본 사진·PDF (git 제외, 고치거나 지우지 않음)
        imports/          가져오기에 쓴 내보내기 파일 원본
      trash/              지울 때는 여기로 옮긴다
      .gitignore

마크다운이 바뀔 때마다 git commit을 남긴다. 실수로 지우거나 잘못 옮겨도 되돌릴 수 있게.
원격(remote)은 두지 않는다. 개인 자료가 밖으로 나가지 않게.
"""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from alaseo.core.config import ARCHIVE, AppConfig
from alaseo.core.errors import AlaseoError
from alaseo.core.models import Item

INBOX_DIR = "inbox"
FILES_DIR = "files"
TRASH_DIR = "trash"

GITIGNORE = """\
# alaseo가 만든 파일. 원본 파일과 DB는 git에 넣지 않는다.
files/
.alaseo/
"""

# commit 작성자를 alaseo로 고정한다. 사용자 git 설정이 없어도 commit이 되게.
_GIT_IDENTITY = [
    "-c", "user.name=alaseo", "-c", "user.email=alaseo@localhost", "-c", "commit.gpgsign=false",
]  # fmt: skip


def init_vault(config: AppConfig) -> list[str]:
    """vault 폴더들과 git 저장소를 만든다. 이미 있으면 빠진 것만 채운다. 한 일을 돌려준다."""
    vault = config.vault_path
    done: list[str] = []
    dirs = [
        INBOX_DIR, FILES_DIR, TRASH_DIR, ".alaseo", ARCHIVE, *(d.name for d in config.destinations)
    ]  # fmt: skip
    for name in dirs:
        path = vault / name
        if not path.exists():
            path.mkdir(parents=True)
            done.append(f"폴더 만듦: {path}")
        # git은 빈 폴더를 기록하지 않으므로 표시 파일을 둔다
        if name not in (FILES_DIR, ".alaseo"):
            (path / ".gitkeep").touch()

    gitignore = vault / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(GITIGNORE, encoding="utf-8")
        done.append(f"만듦: {gitignore}")

    if not (vault / ".git").exists():
        _git(vault, "init", "--quiet")
        _git(vault, "config", "core.quotepath", "false")  # 한글 파일 이름을 그대로 보여 준다
        done.append(f"git 저장소 만듦: {vault} (원격 없음)")
    if commit(vault, "alaseo: vault 준비"):
        done.append("첫 commit")
    return done


def commit(vault: Path, message: str) -> bool:
    """바뀐 것이 있으면 commit한다. commit했으면 True."""
    if not (vault / ".git").exists():
        return False
    _git(vault, "add", "--all")
    staged = subprocess.run(["git", "-C", str(vault), "diff", "--cached", "--quiet"], check=False)
    if staged.returncode == 0:
        return False  # 바뀐 게 없음
    _git(vault, *_GIT_IDENTITY, "commit", "--quiet", "-m", message)
    return True


def _git(vault: Path, *args: str) -> None:
    if shutil.which("git") is None:
        raise AlaseoError("git이 설치돼 있지 않습니다. vault 변경 기록에 git이 필요합니다.")
    result = subprocess.run(
        ["git", "-C", str(vault), *args], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise AlaseoError(f"git {args[-1]} 실패: {result.stderr.strip()}")


# ---- 마크다운 노트 ----
def render_note(item: Item) -> str:
    """Item을 YAML frontmatter가 붙은 마크다운으로 만든다.

    frontmatter는 yaml.safe_dump로 만든다. 사용자가 던진 글에 이상한 문자가 있어도 형식이 깨지지 않게.
    본문은 던져진 글 그대로다(추출된 글이 있으면 그것).
    """
    meta = {
        "id": item.id,
        "created_at": item.created_at.isoformat(timespec="seconds"),
        "source": item.source,
        "kind": item.kind,
        "hint": item.hint,
        "status": item.status.value,
        "destination": item.destination,
        "subkind": item.subkind,  # 목적지 안의 세부 종류 (분류기가 고름)
        "value": item.value,  # 다시 찾고 싶을 값: 높음/보통/낮음
        "tags": item.tags,
        "summary": item.summary,
        "suggestion": item.suggestion,  # 분류기가 고른 목적지 (확인 필요일 때 참고)
        "confidence": item.confidence,
        "runner_up": item.runner_up,
        "original": item.original_path,
    }
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    body = item.text or item.raw_text
    return f"---\n{front}\n---\n\n{body.rstrip()}\n"


def note_filename(item: Item) -> str:
    return f"{item.id}.md"


def write_inbox_note(config: AppConfig, item: Item) -> str:
    """inbox/에 노트를 쓰고 vault 안 상대 경로를 돌려준다."""
    return write_note(config, item, INBOX_DIR)


def write_note(config: AppConfig, item: Item, folder: str) -> str:
    """<folder>/<id>.md 에 노트를 쓰고 vault 안 상대 경로를 돌려준다."""
    relative = f"{folder}/{note_filename(item)}"
    path = config.vault_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_note(item), encoding="utf-8")
    return relative


def remove_note(config: AppConfig, relative: str | None) -> None:
    """옮긴 뒤 예전 위치의 노트를 지운다. 기록은 git에 남는다."""
    if relative:
        (config.vault_path / relative).unlink(missing_ok=True)


# ---- 원본 파일 (files/) ----
_UNSAFE = re.compile(r"[^\w.\-가-힣]+")


def safe_filename(name: str, fallback: str = "file") -> str:
    """경로를 벗어나거나 이상한 글자가 든 파일 이름을 안전하게 바꾼다. 확장자는 지킨다."""
    name = Path(name.replace("\\", "/")).name.strip()
    name = _UNSAFE.sub("_", name).strip("._")
    return (name or fallback)[:120]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def store_original(config: AppConfig, data: bytes, subdir: str, filename: str) -> str:
    """원본 파일을 files/<subdir>/에 그대로 저장하고 vault 안 상대 경로를 돌려준다.

    이미 같은 이름이 있으면 덮어쓰지 않고 이름 앞에 번호를 붙인다(원본은 고치거나 지우지 않는다).
    """
    folder = config.vault_path / FILES_DIR / subdir
    folder.mkdir(parents=True, exist_ok=True)
    name = safe_filename(filename)
    target = folder / name
    n = 1
    while target.exists():
        target = folder / f"{n}-{name}"
        n += 1
    with target.open("xb") as f:
        f.write(data)
    return target.relative_to(config.vault_path).as_posix()
