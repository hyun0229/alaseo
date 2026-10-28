"""명령줄 도구 `alaseo`.

CLI는 얇게 둔다. 실제 일은 core.pipeline.Alaseo가 하고, 여기서는 입력을 받고 결과를 보여 주기만 한다.
나중에 웹 화면과 MCP도 같은 Alaseo를 부른다.
"""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from alaseo.core.config import load_config, resolve_config_path, write_initial_config
from alaseo.core.errors import AlaseoError
from alaseo.core.models import Item
from alaseo.core.pipeline import Alaseo
from alaseo.core.registry import Registry
from alaseo.core.vault import init_vault
from alaseo.spec import SLOTS

app = typer.Typer(
    help="알아서: 던지면 알아서 정리해 알맞은 곳으로 보낸다.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

_state: dict[str, Path | None] = {"config": None}


@app.callback()
def main(
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="설정 파일 경로 (기본: ALASEO_CONFIG 또는 ~/.config/alaseo/config.yaml)",
        ),
    ] = None,
) -> None:
    _state["config"] = config


def _config_path() -> Path:
    return resolve_config_path(_state["config"])


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


@contextmanager
def _app() -> Iterator[Alaseo]:
    """설정을 읽어 본체를 만든다. 사용자가 고칠 수 있는 오류는 traceback 없이 보여 준다."""
    alaseo = None
    try:
        alaseo = Alaseo(load_config(_config_path()))
        yield alaseo
    except AlaseoError as exc:
        _fail(str(exc))
    finally:
        if alaseo is not None:
            alaseo.close()


def _one_line(item: Item, width: int = 50) -> str:
    text = " ".join((item.text or item.raw_text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


@app.command()
def init(
    vault: Annotated[
        Path | None, typer.Option(help="vault 위치 (설정 파일이 새로 만들어질 때만 적용)")
    ] = None,
) -> None:
    """설정 파일(없으면 예시에서 복사)과 vault 폴더, vault의 git 저장소를 만든다."""
    path = _config_path()
    if path.exists():
        typer.echo(f"설정 파일이 이미 있습니다: {path}")
    else:
        write_initial_config(path, vault.expanduser().resolve() if vault else None)
        typer.echo(f"설정 파일을 만들었습니다: {path}  (목적지 이름·설명을 확인하세요)")
    try:
        config = load_config(path)
        for line in init_vault(config):
            typer.echo(line)
    except AlaseoError as exc:
        _fail(str(exc))
    typer.echo(f"vault 준비 완료: {config.vault_path}")


@app.command()
def throw(
    text: Annotated[
        str | None, typer.Argument(help="던질 텍스트. 비우거나 '-'면 표준입력에서 읽는다")
    ] = None,
    hint: Annotated[str | None, typer.Option("--hint", help="힌트 한마디 (예: 학원)")] = None,
) -> None:
    """텍스트를 inbox에 던진다."""
    if text is None or text == "-":
        if sys.stdin.isatty():
            _fail('던질 텍스트를 주세요. 예: alaseo throw "오늘 밤 롤드컵 약속"')
        text = sys.stdin.read()
    with _app() as alaseo:
        item = alaseo.throw(text, hint=hint)
    where = f"→ {item.destination}" if item.destination else f"[{item.status.value}]"
    typer.echo(f"{item.id} {where}  {_one_line(item)}")


@app.command()
def inbox() -> None:
    """아직 목적지가 정해지지 않은 자료를 보여 준다."""
    with _app() as alaseo:
        items = alaseo.inbox()
    if not items:
        typer.echo("inbox가 비어 있습니다.")
        return
    for item in items:
        hint = f" (힌트: {item.hint})" if item.hint else ""
        mark = " [확인 필요]" if item.status.value == "needs_review" else ""
        typer.echo(f"{item.id}{mark}  {_one_line(item)}{hint}")


@app.command()
def show(item_id: Annotated[str, typer.Argument(help="자료 id (끝 4자리만 써도 됨)")]) -> None:
    """자료 하나를 자세히 보여 준다."""
    with _app() as alaseo:
        item = alaseo.get(item_id)
    fields = {
        "id": item.id,
        "들어온 때": item.created_at.isoformat(timespec="seconds"),
        "들어온 곳": item.source,
        "종류": item.kind,
        "힌트": item.hint,
        "상태": item.status.value,
        "목적지": item.destination,
        "태그": ", ".join(item.tags) or None,
        "요약": item.summary,
        "노트": item.note_path,
        "원본": item.original_path,
    }
    for key, value in fields.items():
        if value:
            typer.echo(f"{key}: {value}")
    typer.echo("")
    typer.echo(item.text or item.raw_text)


@app.command()
def route(
    item_id: Annotated[str, typer.Argument(help="자료 id (끝 4자리만 써도 됨)")],
    destination: Annotated[str, typer.Argument(help="목적지 이름 (설정의 destinations)")],
) -> None:
    """자료를 직접 목적지로 보낸다."""
    with _app() as alaseo:
        item = alaseo.route(item_id, destination)
    typer.echo(f"{item.id} → {item.destination}  ({item.note_path})")


@app.command()
def plugins() -> None:
    """칸마다 찾은 플러그인과 지금 고른 플러그인을 보여 준다."""
    try:
        config = load_config(_config_path())
    except AlaseoError as exc:
        _fail(str(exc))
    registry = Registry.discover(config.local_plugin_dir)
    selected = {
        "extractors": config.plugins.extractor,
        "classifiers": config.plugins.classifier,
        "providers": [config.llm.provider],
        "destinations": sorted({p for d in config.destinations for p in d.send_to}),
    }
    for slot in SLOTS:
        typer.secho(f"[{slot}]", bold=True)
        wanted = selected.get(slot, [])
        found = registry.plugins[slot]
        for name in sorted(found):
            mark = "*" if name in wanted else " "
            typer.echo(f"  {mark} {name:<12} {found[name].origin}")
        for name in wanted:
            if name not in found:
                typer.secho(
                    f"  ! {name:<12} 설정에서 골랐지만 설치돼 있지 않음", fg=typer.colors.YELLOW
                )
        if not found and not wanted:
            typer.echo("    (없음)")
    typer.echo("\n* = 설정에서 고른 것")
    typer.echo(f"로컬 플러그인 폴더: {config.local_plugin_dir}")
    for error in registry.load_errors:
        typer.secho(f"로컬 플러그인을 못 읽음: {error}", fg=typer.colors.YELLOW, err=True)
