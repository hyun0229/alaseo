"""명령줄 도구 `alaseo`.

CLI는 얇게 둔다. 실제 일은 core.pipeline.Alaseo가 하고, 여기서는 입력을 받고 결과를 보여 주기만 한다.
나중에 웹 화면과 MCP도 같은 Alaseo를 부른다.
"""

import json
import logging
import re
import signal
import sys
import threading
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

import typer

from alaseo.core import evaluate, importer, pairing, search_eval
from alaseo.core.config import load_config, resolve_config_path, write_initial_config
from alaseo.core.errors import AlaseoError
from alaseo.core.hub import AlaseoHub
from alaseo.core.models import Event, EventType, Item, Status
from alaseo.core.pipeline import Alaseo, make_context, pick_classifier
from alaseo.core.registry import Registry
from alaseo.core.vault import init_vault
from alaseo.spec import SLOTS

app = typer.Typer(
    help="알아서: 던지면 알아서 정리해 알맞은 곳으로 보낸다.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

eval_app = typer.Typer(help="정확도 확인. vault에는 아무것도 쓰지 않는다.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")

telegram_app = typer.Typer(help="텔레그램 봇: 주인 연결과 상태.", no_args_is_help=True)
app.add_typer(telegram_app, name="telegram")

discord_app = typer.Typer(help="디스코드 봇: 주인 연결과 상태.", no_args_is_help=True)
app.add_typer(discord_app, name="discord")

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


def _warn(message: str) -> None:
    typer.secho(f"경고: {message}", fg=typer.colors.YELLOW, err=True)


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
            for warning in alaseo.warnings:
                _warn(warning)
            alaseo.close()


def _one_line(item: Item, width: int = 50) -> str:
    text = " ".join((item.text or item.raw_text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _kind_value(item: Item) -> str:
    """' · 면접복기 · 높음' 처럼 세부 종류와 가치. 없으면 빈 글."""
    parts = [p for p in (item.subkind, item.value) if p]
    return "".join(f" · {p}" for p in parts)


def _decision_line(item: Item) -> str:
    """던지기·판단 결과 한 줄. 예: 20261028-...-a3f9 → 일정 (확신 0.95) · 약속 · 보통  롤드컵 약속"""
    summary = item.summary or _one_line(item)
    if item.status == Status.ROUTED:
        conf = f" (확신 {item.confidence:.2f})" if item.confidence is not None else ""
        return f"{item.id} → {item.destination}{conf}{_kind_value(item)}  {summary}"
    if item.status in (Status.ARCHIVED, Status.SKIPPED_SHORT):
        where = "미분류" if item.status == Status.ARCHIVED else "짧음, DB에만"
        guess = next((t for t in item.tags if t.startswith("추측:")), "추측:?")
        conf = f" {item.confidence:.2f}" if item.confidence is not None else ""
        return f"{item.id} [{where}: {guess}{conf}]{_kind_value(item)}  {summary}"
    if item.status == Status.PENDING_EXTRACTION:
        return f"{item.id} [파일 저장됨, 추출 대기: {item.kind}]  {item.original_path}"
    if item.status == Status.BLOCKED:
        return f"{item.id} [막힘: {', '.join(item.blocked_rules)}]  {item.summary}"
    if item.status == Status.EXCLUDED:
        conf = f" {item.confidence:.2f}" if item.confidence is not None else ""
        return f"{item.id} [제외: {item.exclude_reason}{conf}]  {summary}"
    if item.status == Status.NEEDS_REVIEW:
        guess = f"제안: {item.suggestion or '?'}"
        if item.exclude_reason:
            guess += f"({item.exclude_reason})"
        if item.confidence is not None:
            guess += f" {item.confidence:.2f}"
        if item.runner_up:
            guess += f", 다음 후보: {item.runner_up}"
        return f"{item.id} [확인 필요] {guess}{_kind_value(item)}  {summary}"
    return f"{item.id} [inbox]  {summary}"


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
    """텍스트를 던진다. 분류기가 바로 판단해서 보내거나, 확신이 낮으면 inbox에 남겨 묻는다."""
    if text is None or text == "-":
        if sys.stdin.isatty():
            _fail('던질 텍스트를 주세요. 예: alaseo throw "오늘 밤 롤드컵 약속"')
        text = sys.stdin.read()
    with _app() as alaseo:
        item = alaseo.throw(text, hint=hint)
        if item.status == Status.BLOCKED:
            typer.secho(
                f"막음: 비밀값으로 보이는 것이 있습니다 ({', '.join(item.blocked_rules)}).\n"
                "  LLM에 보내지 않았고 vault·git에도 쓰지 않았습니다. 가린 미리보기만 DB에 남겼습니다.\n"
                f"  미리보기: {item.summary}\n"
                "  비밀값을 빼고 다시 던지세요. 목록: alaseo blocked",
                fg=typer.colors.YELLOW,
                err=True,
            )
            typer.echo(_decision_line(item))
            return
        typer.echo(_decision_line(item))
        if item.status == Status.NEEDS_REVIEW:
            typer.echo(f"  보내려면: alaseo route {item.id[-4:]} <목적지>")


@app.command()
def classify(
    item_id: Annotated[str | None, typer.Argument(help="자료 id (끝 4자리만 써도 됨)")] = None,
    inbox: Annotated[
        bool, typer.Option("--inbox", help="inbox의 모든 자료를 다시 판단한다")
    ] = False,
) -> None:
    """inbox에 있는 자료를 (다시) 판단한다. LLM을 부르므로 개수만큼 비용이 든다."""
    if (item_id is None) == (not inbox):
        _fail("자료 id 하나 또는 --inbox 중 하나만 주세요.")
    with _app() as alaseo:
        if inbox:
            items = alaseo.inbox()
            if not items:
                typer.echo("inbox가 비어 있습니다.")
                return
            typer.echo(f"{len(items)}개를 판단합니다.")
            for item in items:
                typer.echo(_decision_line(alaseo.classify(item.id)))
        else:
            typer.echo(_decision_line(alaseo.classify(item_id)))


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
        mark = ""
        if item.status == Status.NEEDS_REVIEW:
            guess = f"{item.suggestion}? {item.confidence:.2f}" if item.suggestion else "?"
            mark = f" [확인 필요: {guess}]" if item.confidence is not None else " [확인 필요]"
        typer.echo(f"{item.id}{mark}  {_one_line(item)}{hint}")


@app.command()
def show(item_id: Annotated[str, typer.Argument(help="자료 id (끝 4자리만 써도 됨)")]) -> None:
    """자료 하나를 자세히 보여 준다. 처리 기록(던짐 → 판단 → 보냄)도 함께."""
    with _app() as alaseo:
        item = alaseo.get(item_id)
        events = alaseo.history(item.id)
    fields = {
        "id": item.id,
        "들어온 때": item.created_at.isoformat(timespec="seconds"),
        "들어온 곳": item.source,
        "종류": item.kind,
        "힌트": item.hint,
        "상태": item.status.value,
        "목적지": item.destination,
        "세부 종류": item.subkind,
        "가치": item.value,
        "태그": ", ".join(item.tags) or None,
        "요약": item.summary,
        "모델 제안": (
            f"{item.suggestion} (확신 {item.confidence:.2f}, 다음 후보: {item.runner_up or '-'})"
            if item.suggestion and item.confidence is not None
            else None
        ),
        "제외 이유": item.exclude_reason,
        "막힌 규칙": ", ".join(item.blocked_rules) or None,
        "노트": item.note_path,
        "원본": item.original_path,
    }
    for key, value in fields.items():
        if value:
            typer.echo(f"{key}: {value}")
    typer.echo("")
    if item.status == Status.BLOCKED:
        typer.echo(f"(글은 저장하지 않았습니다. 가린 미리보기: {item.summary})")
    else:
        typer.echo(item.text or item.raw_text)
    if events:
        typer.echo("")
        typer.secho("처리 기록:", bold=True)
        for event in events:
            typer.echo(f"  {event.ts:%Y-%m-%d %H:%M:%S}  {_event_text(event)}")


def _event_text(event: Event) -> str:
    """처리 기록 한 줄."""
    d = event.data
    match event.type:
        case EventType.THROWN:
            hint = f", 힌트: {d['hint']}" if d.get("hint") else ""
            return f"던짐 ({d.get('source')}{hint})"
        case EventType.CLASSIFIED:
            if "destination" not in d:
                return f"판단 보류 ({d.get('classifier')})"
            who = d.get("classifier", "?") + (f"/{d['model']}" if d.get("model") else "")
            text = f"판단 {who}: {d['destination']} {d.get('confidence', 0):.2f}"
            if d.get("exclude_reason"):
                text += f" ({d['exclude_reason']})"
            for key in ("subkind", "value"):
                if d.get(key):
                    text += f" · {d[key]}"
            if d.get("runner_up"):
                text += f" (다음: {d['runner_up']})"
            if "input_tokens" in d:
                text += f"  토큰 {d['input_tokens']}+{d['output_tokens']}"
                if d.get("cache_read_tokens"):
                    text += f" (캐시 읽기 {d['cache_read_tokens']})"
            if d.get("cost_usd") is not None:
                text += f"  ${d['cost_usd']:.6f}"
            if d.get("reason"):
                text += f"\n{'':22}이유: {d['reason']}"
            return text
        case EventType.ROUTED:
            return f"자동으로 보냄 → {d.get('destination')}"
        case EventType.NEEDS_REVIEW:
            why = {"low_confidence": "확신 낮음", "unknown_destination": "모르는 목적지"}
            return (
                f"확인 필요 ({why.get(d.get('why'), d.get('why'))}, 기준 {d.get('min_confidence')})"
            )
        case EventType.MANUAL_ROUTE:
            agreed = d.get("agreed_with_model")
            note = {True: ", 모델 제안과 같음", False: f", 모델 제안은 {d.get('suggestion')}"}
            return f"직접 보냄 → {d.get('destination')}{note.get(agreed, '')}"
        case EventType.ERROR:
            return f"오류: {d.get('error')}"
        case EventType.BLOCKED:
            return f"막음 (비밀값 의심: {', '.join(d.get('rules', []))})"
        case EventType.EXCLUDED:
            return f"제외 ({d.get('reason')}, 확신 {d.get('confidence', 0):.2f})"
        case EventType.ARCHIVED:
            return f"미분류에 둠 (추측 {d.get('guess')}, 확신 {d.get('confidence', 0):.2f})"
        case EventType.SKIPPED_SHORT:
            return f"짧아서 DB에만 둠 (추측 {d.get('guess')}, 확신 {d.get('confidence', 0):.2f})"
        case EventType.FILE_SAVED:
            return f"파일 저장 {d.get('path')} ({d.get('bytes', 0):,} bytes)"
    return f"{event.type.value} {json.dumps(d, ensure_ascii=False)}"


@app.command()
def route(
    item_id: Annotated[str, typer.Argument(help="자료 id (끝 4자리만 써도 됨)")],
    destination: Annotated[str, typer.Argument(help="목적지 이름 (설정의 destinations)")],
    move: Annotated[
        bool, typer.Option("--move", help="이미 보낸 자료를 다른 목적지로 옮긴다")
    ] = False,
) -> None:
    """자료를 직접 목적지로 보낸다. 제외(excluded)된 자료를 건져 낼 때도 쓴다."""
    with _app() as alaseo:
        item = alaseo.route(item_id, destination, move=move)
    typer.echo(f"{item.id} → {item.destination}  ({item.note_path})")


@app.command()
def blocked() -> None:
    """비밀값이 보여 막힌 자료 (가린 미리보기와 걸린 규칙만 보여 준다)."""
    with _app() as alaseo:
        items = alaseo.blocked()
    if not items:
        typer.echo("막힌 자료가 없습니다.")
        return
    for item in items:
        typer.echo(f"{item.id}  [{', '.join(item.blocked_rules)}]  {item.summary}")
    typer.echo(
        f"\n{len(items)}개. 글은 저장돼 있지 않습니다. 필요하면 비밀값을 빼고 다시 던지세요."
    )


@app.command()
def excluded(
    all_: Annotated[
        bool,
        typer.Option("--all", help="확신이 낮고 짧아서 DB에만 둔 것(skipped_short)도 함께"),
    ] = False,
) -> None:
    """가져오기에서 분류기가 제외한 자료 (DB에만 있음). 건지려면: alaseo route <id> <목적지>"""
    with _app() as alaseo:
        items = alaseo.excluded(include_skipped=all_)
    if not items:
        typer.echo("제외된 자료가 없습니다.")
        return
    for item in items:
        conf = f" {item.confidence:.2f}" if item.confidence is not None else ""
        if item.status == Status.SKIPPED_SHORT:
            guess = next((t for t in item.tags if t.startswith("추측:")), "추측:?")
            label = f"짧음 {guess}"
        else:
            label = str(item.exclude_reason)
        typer.echo(f"{item.id}  [{label}{conf}]  {item.created_at:%Y-%m-%d}  {_one_line(item)}")
    typer.echo(f"\n{len(items)}개. 건지려면: alaseo route <id 끝 4자리> <목적지>")


@app.command()
def archived() -> None:
    """가져오기에서 확신이 낮아 '미분류' 폴더에 둔 자료. 옮기려면: alaseo route <id> <목적지>"""
    with _app() as alaseo:
        items = alaseo.archived()
    if not items:
        typer.echo("미분류 자료가 없습니다.")
        return
    for item in items:
        typer.echo(_decision_line(item))
    typer.echo(f"\n{len(items)}개. 옮기려면: alaseo route <id 끝 4자리> <목적지>")


# ---- 검색 ----
STATUS_LABELS = {
    Status.ARCHIVED: "미분류",
    Status.SKIPPED_SHORT: "짧은 메모",
    Status.EXCLUDED: "제외",
    Status.INBOX: "inbox",
    Status.NEEDS_REVIEW: "확인 필요",
}


@app.command()
def search(
    query: Annotated[str, typer.Argument(help='찾을 말 (예: "누리테크 면접")')],
    k: Annotated[int, typer.Option("-k", "--top", min=1, max=100, help="몇 개까지")] = 10,
    all_: Annotated[bool, typer.Option("--all", help="'제외'된 자료도 포함한다")] = False,
) -> None:
    """질문으로 자료를 찾는다 (설정의 검색기, 기본 BM25). 짧은 메모·미분류도 찾는다."""
    with _app() as alaseo:
        results = alaseo.search(query, k, include_excluded=all_)
    if not results:
        typer.echo("찾지 못했습니다. 다른 낱말로 해 보세요.")
        return
    for r in results:
        item = r.item
        where = item.destination or STATUS_LABELS.get(item.status, item.status.value)
        summary = item.summary or _one_line(item)
        typer.echo(
            f"{r.rank:>2}. {r.score:6.2f}  {item.id}  {item.created_at:%Y-%m-%d}  [{where}]  {summary}"
        )
    typer.echo("\n자세히: alaseo show <id 끝 4자리>")


@app.command()
def ask(
    question: Annotated[str, typer.Argument(help='질문 (예: "면접에서 뭐 물어봤었지?")')],
    k: Annotated[int, typer.Option("-k", "--top", min=1, max=20, help="LLM에게 줄 메모 수")] = 5,
) -> None:
    """내 메모를 근거로 답한다 (RAG): 검색 상위 k개를 LLM에게 주고 출처를 달아 답하게 한다."""
    with _app() as alaseo:
        result = alaseo.ask(question, k)
    typer.echo(result.text)
    if result.sources:
        typer.echo("\n출처")
        for r in result.sources:
            item = r.item
            where = item.destination or STATUS_LABELS.get(item.status, item.status.value)
            summary = item.summary or _one_line(item)
            typer.echo(f"  [{r.rank}] {item.id}  {item.created_at:%Y-%m-%d}  [{where}]  {summary}")
    if result.usage:
        u = result.usage
        cost = f", 추정 ${result.cost_usd:.5f}" if result.cost_usd is not None else ""
        typer.secho(
            f"\n메모 {len(result.candidates)}개 참고 · {result.model} · "
            f"토큰 {u.input_tokens}+{u.output_tokens} (캐시 읽기 {u.cache_read_input_tokens}){cost}",
            dim=True,
        )


@app.command()
def index(
    rebuild: Annotated[
        bool, typer.Option("--rebuild", help="색인을 지우고 처음부터 다시 만든다")
    ] = False,
) -> None:
    """검색 색인을 DB와 맞춘다. 검색할 때 저절로 하므로 보통은 안 해도 된다."""
    with _app() as alaseo:
        if rebuild:
            added = alaseo.rebuild_index()
            typer.echo(f"색인을 다시 만들었습니다: {added}개 ({alaseo.retriever.name})")
        else:
            added, removed = alaseo.sync_index()
            typer.echo(f"색인 맞춤: {added}개 넣음, {removed}개 뺌 ({alaseo.retriever.name})")


# ---- 가져오기 ----
def _print_plan(plan: importer.ImportPlan, merge_within: int | None) -> None:
    typer.secho("미리보기 (아직 API를 부르지 않았습니다)", bold=True)
    w = max(_width(label) for label, _ in plan.steps) + 2
    typer.echo(_pad("읽은 메시지", w) + f"{plan.total:>6}")
    left = plan.total
    for label, removed in plan.steps:
        left -= removed
        typer.echo(_pad(label, w) + f"{-removed:>6}   → {left}")
    typer.secho(_pad("판단할 자료", w) + f"{len(plan.to_classify):>6}", bold=True)
    if plan.blocked:
        rules = ", ".join(f"{r} {n}" for r, n in plan.blocked_by_rule.most_common())
        typer.echo(f"  막힘 규칙별: {rules}  (한 자료가 여러 규칙에 걸릴 수 있음)")
    if not merge_within:
        typer.echo(
            "  묶기를 켜면(--merge-within): "
            + ", ".join(f"{m}분 → {n}개 줄어듦" for m, n in plan.merge_preview.items())
        )
    typer.echo(
        f"  예상 토큰: 입력 약 {plan.est_input_tokens:,} + 출력 약 {plan.est_output_tokens:,}"
    )
    if plan.est_cost_usd is not None:
        typer.echo(
            f"  예상 비용: 약 ${plan.est_cost_usd:.4f}"
            f" (프롬프트 캐시가 맞으면 약 ${plan.est_cost_cached_usd:.4f})"
            "  — 어림값, 설정 llm.price_per_mtok 기준"
        )


@app.command("import")
def import_(
    source: Annotated[str, typer.Argument(help="입력 플러그인 이름 (예: kakaotalk)")],
    file: Annotated[Path, typer.Argument(help="내보내기 파일")],
    limit: Annotated[int | None, typer.Option(help="앞에서부터 N개만 (거른 뒤 기준)")] = None,
    since: Annotated[str | None, typer.Option(help="이 날짜(YYYY-MM-DD)부터의 메시지만")] = None,
    sample: Annotated[
        int | None, typer.Option(help="해마다 고르게 N개 표본 (거른 뒤 기준)")
    ] = None,
    seed: Annotated[int, typer.Option(help="표본을 뽑을 때의 seed (같으면 같은 표본)")] = 0,
    merge_within: Annotated[
        int | None, typer.Option("--merge-within", help="N분 안에 이어 보낸 메시지를 하나로 묶기")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="미리보기만 하고 멈춘다 (API 안 부름)")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="확인 없이 진행")] = False,
) -> None:
    """내보내기 파일(카카오톡 대화 등)을 한꺼번에 가져온다. API를 부르기 전에 미리보기와 비용을 보여 준다."""
    if limit is not None and sample is not None:
        _fail("--limit과 --sample은 함께 쓸 수 없습니다.")
    try:
        since_date = date.fromisoformat(since) if since else None
    except ValueError:
        _fail(f"--since 날짜 형식은 YYYY-MM-DD 입니다: {since}")
    with _app() as alaseo:
        records = alaseo.read_records(source, file)
        plan = importer.plan_import(
            records,
            config=alaseo.config,
            known_keys=alaseo.db.known_source_keys(source),
            screen=alaseo.screen,
            prompt_tokens=lambda c: alaseo.prompt_tokens(c, source),
            since=since_date,
            limit=limit,
            sample=sample,
            seed=seed,
            merge_within=merge_within,
        )
        _print_plan(plan, merge_within)
        if dry_run:
            typer.echo("--dry-run: 여기서 멈춥니다.")
            return
        if not plan.to_classify and not plan.blocked:
            typer.echo("가져올 것이 없습니다.")
            return
        if not yes and not typer.confirm(f"{len(plan.to_classify)}개를 판단합니다. 진행할까요?"):
            typer.echo("취소했습니다.")
            return

        counts: dict[str, int] = {}

        def progress(item: Item) -> None:
            key = item.destination if item.status == Status.ROUTED else item.status.value
            counts[key] = counts.get(key, 0) + 1
            typer.echo(f"  {_decision_line(item)}")

        stored, copied = alaseo.keep_import_file(source, file)
        typer.echo(f"원본 파일: {stored}" + ("" if copied else " (이미 있음, 복사 안 함)"))
        alaseo.run_import(plan, source, on_item=progress)
        typer.echo("")
        typer.secho("결과: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), bold=True)
        spent = alaseo.db.usage_for_source(source)
        if spent and spent[0]:
            typer.echo(
                f"이 입력({source})으로 지금까지 쓴 토큰: 입력 {spent[0]:,}"
                f" (+ 캐시 읽기 {spent[3]:,}) + 출력 {spent[1]:,}"
                + (f", 추정 ${spent[2]:.4f}" if spent[2] is not None else "")
            )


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
        "filters": config.plugins.filter,
        "destinations": sorted({p for d in config.destinations for p in d.send_to}),
        "retrievers": config.plugins.retriever,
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


# ---- eval ----
def _width(text: str) -> int:
    """터미널에서 차지하는 칸 수. 한글은 두 칸이다."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _pad(text: str, width: int, right: bool = False) -> str:
    space = " " * max(width - _width(text), 0)
    return space + text if right else text + space


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def _print_metrics(metrics: dict, labels: list[str]) -> None:
    m = metrics
    typer.echo("")
    typer.secho(f"정확도: {_pct(m['accuracy'])} ({m['correct']}/{m['total']})", bold=True)
    typer.echo(
        f"확인 필요(자동으로 안 보냄): {_pct(m['needs_review_rate'])} ({m['needs_review']}개)"
        f"  — 그중 실제로 틀렸을 것: {m['review_caught_errors']}개"
    )
    typer.echo(
        f"자동 처리 정확도: {_pct(m['auto_accuracy'])} ({m['auto_correct']}/{m['auto_routed']})"
    )
    if m["errors"]:
        typer.secho(f"오류: {m['errors']}개", fg=typer.colors.RED)

    typer.echo("")
    w = max(_width(x) for x in [*labels, "목적지"]) + 2
    typer.echo(_pad("목적지", w) + "정밀도  재현율   F1  정답수  판단수")
    for label in labels:
        s = m["per_label"][label]
        typer.echo(
            _pad(label, w)
            + f"{_pct(s['precision']):>6}  {_pct(s['recall']):>6} {_pct(s['f1']):>5}"
            + f"  {s['support']:>6}  {s['predicted']:>6}"
        )

    typer.echo("")
    typer.echo("혼동 행렬 (행 = 정답, 열 = 모델 판단)")
    cols = m["columns"]
    cw = max(_width(c) for c in cols) + 1
    typer.echo(_pad("", w) + "".join(_pad(c, cw, right=True) for c in cols))
    for label in labels:
        row = m["confusion"][label]
        cells = [str(row[c]) if row[c] else "." for c in cols]
        typer.echo(_pad(label, w) + "".join(_pad(c, cw, right=True) for c in cells))

    typer.echo("")
    cost = f", 추정 비용 ${m['cost_usd']:.5f}" if m["cost_usd"] is not None else ""
    cached = f" (캐시 읽기 {m['cache_read_tokens']})" if m.get("cache_read_tokens") else ""
    typer.echo(f"토큰: 입력 {m['input_tokens']}{cached} + 출력 {m['output_tokens']}{cost}")


@eval_app.command("classify")
def eval_classify(
    dataset: Annotated[Path, typer.Argument(help="정답이 붙은 예시 자료 YAML")],
    out: Annotated[
        Path | None, typer.Option(help="JSON 보고서 경로 (기본: 데이터셋 옆 results/)")
    ] = None,
) -> None:
    """분류기를 데이터셋에 돌려 정확도, 정밀도/재현율, 혼동 행렬, 비용을 보여 준다."""
    warnings: list[str] = []
    try:
        config = load_config(_config_path())
        data = evaluate.load_dataset(dataset, config)
        registry = Registry.discover(config.local_plugin_dir)
        ctx = make_context(config, registry)
        classifier = pick_classifier(config, registry, ctx, warnings)
    except AlaseoError as exc:
        _fail(str(exc))
    for warning in warnings:
        _warn(warning)

    model = f"{config.llm.provider}/{config.llm.model}" if classifier.name == "llm" else "-"
    typer.echo(f"{len(data.items)}개를 분류기 '{classifier.name}'({model})로 판단합니다.")

    def show(r: evaluate.CaseResult) -> None:
        conf = f"{r.confidence:.2f}" if r.confidence is not None else "-"
        auto = "" if r.auto_routed else " [확인 필요]"
        if r.correct:
            typer.echo(f"  O {r.id}  {r.predicted} {conf}{auto}")
        else:
            extra = f"  오류: {r.error}" if r.error else ""
            typer.secho(
                f"  X {r.id}  정답 {r.expected}, 판단 {r.predicted} {conf}{auto}{extra}",
                fg=typer.colors.RED,
            )

    results = evaluate.run_eval(data, classifier, ctx, on_result=show)
    labels = [d.name for d in config.destinations]
    metrics = evaluate.compute_metrics(results, labels, config)
    _print_metrics(metrics, labels)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = out or dataset.parent / "results" / f"{dataset.stem}-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "dataset": str(dataset),
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "classifier": classifier.name,
        "provider": config.llm.provider,
        "model": config.llm.model,
        "effort": config.llm.effort,
        "prompt_version": getattr(classifier, "prompt_version", None),
        "min_confidence": config.routing.min_confidence,
        "metrics": metrics,
        "results": [r.model_dump() for r in results],
    }
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(f"보고서: {path}")


@eval_app.command("search")
def eval_search(
    dataset: Annotated[Path, typer.Argument(help="질문과 정답 자료 id를 적은 YAML")],
    out: Annotated[
        Path | None, typer.Option(help="JSON 보고서 경로 (기본: 데이터셋 옆 results/)")
    ] = None,
) -> None:
    """검색기를 질문 세트에 돌려 Recall@k, MRR, nDCG를 보여 준다. 질문 종류별로도 나눈다."""
    ks = search_eval.KS
    with _app() as alaseo:
        data = search_eval.load_search_dataset(dataset, alaseo.db.item_ids())
        alaseo.sync_index()
        retriever = alaseo.retriever
        fingerprint = getattr(retriever, "fingerprint", None)
        method = fingerprint(alaseo.ctx) if callable(fingerprint) else retriever.name
        typer.echo(f"질문 {len(data.questions)}개를 검색기 '{retriever.name}'로 찾습니다.")

        def show(r: search_eval.SearchCaseResult) -> None:
            found = sum(1 for i in r.retrieved if i in set(r.relevant))
            first = f"첫 정답 {r.first_rank}등" if r.first_rank else "10위 안에 없음"
            line = f"  {r.id} [{r.type}] {found}/{len(r.relevant)} · {first}  {r.query}"
            color = (
                typer.colors.GREEN if r.first_rank == 1 else
                None if r.first_rank else typer.colors.RED
            )  # fmt: skip
            typer.secho(line, fg=color)

        def search(query: str, k: int) -> list[str]:
            return [r.item.id for r in alaseo.search(query, k)]

        results = search_eval.run_search_eval(data, search, ks, on_result=show)
    summary = search_eval.summarize(results, ks)

    head = "".join(f"{f'R@{k}':>7}" for k in ks) + f"{'MRR':>7}{'nDCG':>7}"
    typer.echo(f"\n{'':<12}{'개수':>4}{head}")
    rows = [("전체", summary["all"]), *summary["by_type"].items()]
    for name, m in rows:
        cells = "".join(f"{m['recall'][k]:>7.2f}" for k in ks)
        typer.echo(f"{_pad(name, 12)}{m['count']:>5}{cells}{m['mrr']:>7.2f}{m['ndcg']:>7.2f}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = out or dataset.parent / "results" / f"{dataset.stem}-{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "dataset": str(dataset),
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "retriever": retriever.name,
        "method": method,
        "summary": summary,
        "results": [r.model_dump() for r in results],
    }
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(f"보고서: {path}")


# ---- 계속 도는 입력 (텔레그램 봇 등) ----
class _RedactTokens(logging.Filter):
    """혹시 로그에 봇 토큰이 찍혀도 가린다.

    텔레그램: 주소 안의 bot123456:ABC... → bot<숨김>. 디스코드: 점 두 개로 나뉜 세 덩어리 → <숨김>.
    """

    _TOKENS = (
        (re.compile(r"bot\d{5,}:[A-Za-z0-9_-]{20,}"), "bot<숨김>"),
        (re.compile(r"[A-Za-z0-9_-]{23,30}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}"), "<숨김>"),
    )

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = message
        for pattern, replacement in self._TOKENS:
            redacted = pattern.sub(replacement, redacted)
        if redacted != message:
            record.msg, record.args = redacted, None
        return True


def _setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(_RedactTokens())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):  # 요청 주소(토큰 포함)를 남기지 않게
        logging.getLogger(name).setLevel(logging.WARNING)


@app.command()
def serve(
    inputs: Annotated[
        list[str] | None,
        typer.Option("--input", help="돌릴 입력 (기본: 설정 serve.inputs). 여러 번 쓸 수 있다"),
    ] = None,
) -> None:
    """계속 도는 입력(디스코드·텔레그램 봇 등)을 켠다. Ctrl+C 또는 SIGTERM으로 끈다."""
    try:
        config = load_config(_config_path())
        if not config.vault_path.exists():
            raise AlaseoError(
                f"vault가 없습니다: {config.vault_path}\n먼저 `alaseo init`을 실행하세요."
            )
        names = inputs or config.serve.inputs
        if not names:
            raise AlaseoError(
                "돌릴 입력이 없습니다. 설정에 `serve: {inputs: [discord]}` 또는"
                " `serve: {inputs: [telegram]}`을 적으세요 (둘 다도 된다)."
            )
        registry = Registry.discover(config.local_plugin_dir)
        ctx = make_context(config, registry)
        plugins = {}
        for name in names:
            plugin = registry.create("inputs", name)
            if not callable(getattr(plugin, "run", None)):
                raise AlaseoError(f"입력 '{name}'은 계속 도는 입력(run)이 아닙니다.")
            check = getattr(plugin, "unavailable_reason", None)
            reason = check(ctx) if callable(check) else None
            if reason:
                raise AlaseoError(f"입력 '{name}'을 켤 수 없습니다: {reason}")
            plugins[name] = plugin
    except AlaseoError as exc:
        _fail(str(exc))

    _setup_logging()
    log = logging.getLogger("alaseo.serve")
    stop = threading.Event()

    def on_signal(signum, _frame) -> None:
        log.info("끄는 중 (%s)...", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    def worker(name: str, plugin) -> None:
        # SQLite 연결은 스레드마다 따로 만든다
        alaseo = None
        try:
            alaseo = Alaseo(config, registry)
            plugin.run(AlaseoHub(alaseo, name), alaseo.ctx, stop)
        except Exception as exc:
            log.error(
                "입력 '%s'이 멈췄습니다: %s",
                name,
                exc if isinstance(exc, AlaseoError) else type(exc).__name__,
            )
        finally:
            if alaseo is not None:
                for warning in alaseo.warnings:
                    log.warning(warning)
                alaseo.close()

    threads = [
        threading.Thread(target=worker, args=(n, p), name=f"input-{n}", daemon=True)
        for n, p in plugins.items()
    ]
    for thread in threads:
        thread.start()
    log.info("켬: %s (끄려면 Ctrl+C)", ", ".join(plugins))
    while not stop.is_set() and any(t.is_alive() for t in threads):
        stop.wait(1)
    stop.set()
    for thread in threads:
        # 긴 폴링·연결 끊기 중이면 바로 안 끝날 수 있다. 조금만 기다리고 끈다
        # (텔레그램은 어디까지 읽었는지가 이미 DB에 있다)
        thread.join(timeout=10)
    log.info("껐습니다.")


# ---- 대화형 봇의 주인 연결 (텔레그램, 디스코드) ----
_BOTS = {
    "telegram": ("텔레그램", "봇에게 이렇게 보내세요:  /pair {code}"),
    "discord": (
        "디스코드",
        "봇과의 DM(또는 설정한 채널)에서 슬래시 명령  /pair {code}\n"
        "  (명령이 아직 안 보이면 DM에 글로  !pair {code})",
    ),
}


def _bot_pair(name: str) -> None:
    label, how = _BOTS[name]
    with _app() as alaseo:
        current = pairing.owner(alaseo.db, name)
        code, expires = pairing.start_pairing(alaseo.db, name)
    if current is not None:
        typer.secho(
            f"이미 주인(user id {current})이 있습니다. 새 코드로 연결하면 주인이 바뀝니다.",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"코드: {code}  ({expires:%H:%M}까지, 한 번만 쓸 수 있음)")
    typer.echo(how.format(code=code))
    typer.echo(f"`alaseo serve`가 켜져 있어야 합니다. 가장 먼저 맞힌 {label} 계정이 주인이 됩니다.")


def _bot_owner_lines(name: str, alaseo: Alaseo) -> None:
    owner = pairing.owner(alaseo.db, name)
    waiting = pairing.pending(alaseo.db, name)
    typer.echo(f"주인: {f'user id {owner}' if owner else f'없음 (alaseo {name} pair)'}")
    if waiting:
        typer.echo(f"연결 코드 대기 중: {waiting:%H:%M}까지")


def _bot_unpair(name: str) -> None:
    with _app() as alaseo:
        pairing.unpair(alaseo.db, name)
    typer.echo("주인 연결을 끊었습니다.")


@telegram_app.command("pair")
def telegram_pair() -> None:
    """주인 연결 코드를 만든다. 10분 안에 봇에게 `/pair 코드`를 보내면 그 계정이 주인이 된다."""
    _bot_pair("telegram")


@telegram_app.command("status")
def telegram_status() -> None:
    """주인 연결 상태와 어디까지 읽었는지 보여 준다."""
    with _app() as alaseo:
        _bot_owner_lines("telegram", alaseo)
        offset = alaseo.db.get_state("telegram.offset")
    typer.echo(f"다음에 읽을 update: {offset if offset is not None else '-'}")


@telegram_app.command("unpair")
def telegram_unpair() -> None:
    """주인 연결을 끊는다. 다시 연결할 때까지 봇은 아무에게도 답하지 않는다."""
    _bot_unpair("telegram")


@discord_app.command("pair")
def discord_pair() -> None:
    """주인 연결 코드를 만든다. 10분 안에 봇에게 `/pair 코드`를 보내면 그 계정이 주인이 된다."""
    _bot_pair("discord")


@discord_app.command("status")
def discord_status() -> None:
    """주인 연결 상태, 받는 곳, 슬래시 명령 등록 여부를 보여 준다."""
    with _app() as alaseo:
        _bot_owner_lines("discord", alaseo)
        synced = alaseo.db.get_state("discord.commands")
        settings = alaseo.config.plugin_settings("discord")
    channel = settings.get("channel_id")
    typer.echo(f"받는 곳: 봇과의 DM{f' + 채널 {channel}' if channel else ''}")
    typer.echo(f"슬래시 명령: {'등록함' if synced else '아직 (serve가 처음 연결할 때 등록)'}")


@discord_app.command("unpair")
def discord_unpair() -> None:
    """주인 연결을 끊는다. 다시 연결할 때까지 봇은 아무에게도 답하지 않는다."""
    _bot_unpair("discord")
