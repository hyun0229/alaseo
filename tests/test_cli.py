from pathlib import Path

import yaml

from alaseo.cli import app


def test_init_creates_config_and_vault(tmp_path: Path):
    from typer.testing import CliRunner

    config = tmp_path / "새설정" / "config.yaml"
    vault = tmp_path / "내vault"
    result = CliRunner().invoke(app, ["--config", str(config), "init", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(config.read_text())["vault"] == str(vault)
    for name in ["inbox", "files", "trash", "학원", "정보", ".git"]:
        assert (vault / name).is_dir()
    assert "files/" in (vault / ".gitignore").read_text()

    again = CliRunner().invoke(app, ["--config", str(config), "init"])  # 두 번 해도 괜찮다
    assert again.exit_code == 0
    assert "이미 있습니다" in again.output


def test_throw_inbox_show_route(cli):
    assert cli("init").exit_code == 0

    thrown = cli("throw", "수업 예제: for문", "--hint", "학원")
    assert thrown.exit_code == 0, thrown.output
    item_id = thrown.output.split()[0]

    piped = cli("throw", input="표준입력으로 던진 메모\n")
    assert piped.exit_code == 0, piped.output

    listing = cli("inbox")
    assert item_id in listing.output and "(힌트: 학원)" in listing.output
    assert "표준입력으로 던진 메모" in listing.output

    shown = cli("show", item_id)
    assert "상태: inbox" in shown.output and "수업 예제: for문" in shown.output

    routed = cli("route", item_id, "학원")
    assert routed.exit_code == 0, routed.output
    assert "→ 학원" in routed.output
    assert item_id not in cli("inbox").output

    again = cli("route", item_id, "회사")  # 이미 보낸 것은 --move 없이 옮기지 않는다
    assert again.exit_code == 1 and "--move" in again.output
    moved = cli("route", item_id, "회사", "--move")
    assert moved.exit_code == 0, moved.output
    assert "→ 회사" in moved.output
    assert "목적지: 회사" in cli("show", item_id).output


def test_errors_are_messages_not_tracebacks(cli):
    cli("init")
    result = cli("route", "없는id", "학원")
    assert result.exit_code == 1
    assert "자료가 없습니다" in result.output
    assert "Traceback" not in result.output

    result = cli("throw", "x")
    item_id = result.output.split()[0]
    result = cli("route", item_id, "없는곳")
    assert result.exit_code == 1 and "설정에 없습니다" in result.output


def test_missing_config_message(tmp_path: Path):
    from typer.testing import CliRunner

    result = CliRunner().invoke(app, ["--config", str(tmp_path / "x.yaml"), "inbox"])
    assert result.exit_code == 1
    assert "alaseo init" in result.output


def test_missing_selected_plugin_message(cli, config_path: Path):
    cli("init")
    text = config_path.read_text(encoding="utf-8").replace(
        "classifier: [llm, noop]", "classifier: [magic]"
    )
    config_path.write_text(text, encoding="utf-8")
    result = cli("throw", "메모")
    assert result.exit_code == 1
    assert "uv add alaseo-magic" in result.output
    assert "Traceback" not in result.output


def test_plugins_command(cli, tmp_path: Path):
    cli("init")
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "mine.py").write_text(
        "class K:\n    name='keyword'\n    def classify(self, i, d, c):\n        return None\n"
        "PLUGINS = {'classifiers': {'keyword': K}}\n"
    )
    result = cli("plugins")
    assert result.exit_code == 0, result.output
    assert "* text" in result.output
    assert "* noop" in result.output
    assert "* vault" in result.output
    assert "keyword" in result.output and str(plugin_dir / "mine.py") in result.output


FAKE_PROVIDER_PLUGIN = """
from alaseo.spec import Completion, Usage


class Fake:
    name = "fake"

    def unavailable_reason(self, ctx):
        return None

    def complete_json(self, *, system, user, schema, ctx):
        sure = "약속" in user
        return Completion(
            data={
                "reason": "테스트",
                "destination": "일정·할 일" if sure else "학원",
                "runner_up": "일상" if sure else "회사",
                "confidence": 0.95 if sure else 0.5,
                "summary": "요약 한 줄",
                "tags": ["태그"],
            },
            usage=Usage(input_tokens=800, output_tokens=60),
            model="fake-model",
        )


PLUGINS = {"providers": {"fake": Fake}}
"""


def _use_fake_provider(config_path: Path, tmp_path: Path) -> None:
    """로컬 플러그인 파일로 가짜 모델 공급자를 붙인다 (네트워크 없음)."""
    (tmp_path / "plugins").mkdir(exist_ok=True)
    (tmp_path / "plugins" / "fake.py").write_text(FAKE_PROVIDER_PLUGIN, encoding="utf-8")
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  provider: anthropic\n", "  provider: fake\n").replace(
        "  key_name: anthropic ", "  key_name: '' "
    )
    config_path.write_text(text, encoding="utf-8")


def test_throw_classifies_and_show_has_history(cli, config_path, tmp_path):
    cli("init")
    _use_fake_provider(config_path, tmp_path)

    sure = cli("throw", "오늘 밤 롤드컵 약속")
    assert sure.exit_code == 0, sure.output
    assert "→ 일정·할 일 (확신 0.95)  요약 한 줄" in sure.output
    sure_id = sure.output.split()[0]

    unsure = cli("throw", "재귀 함수 설명")
    assert "[확인 필요] 제안: 학원 0.50, 다음 후보: 회사" in unsure.output
    unsure_id = unsure.output.split()[0]
    assert "[확인 필요: 학원? 0.50]" in cli("inbox").output

    shown = cli("show", sure_id)
    assert "처리 기록:" in shown.output
    assert "던짐 (cli)" in shown.output
    assert "판단 llm/fake-model: 일정·할 일 0.95 (다음: 일상)  토큰 800+60" in shown.output
    assert "자동으로 보냄 → 일정·할 일" in shown.output

    cli("route", unsure_id, "회사")
    shown = cli("show", unsure_id)
    assert "확인 필요 (확신 낮음, 기준 0.7)" in shown.output
    assert "직접 보냄 → 회사, 모델 제안은 학원" in shown.output


def test_classify_command(cli, config_path, tmp_path):
    cli("init")
    first = cli("throw", "약속 메모").output.split()[0]  # 키가 없어 noop으로 inbox에 남음
    assert first in cli("inbox").output

    _use_fake_provider(config_path, tmp_path)
    assert cli("classify").exit_code == 1  # id도 --inbox도 없음
    result = cli("classify", "--inbox")
    assert result.exit_code == 0, result.output
    assert "1개를 판단합니다." in result.output and "→ 일정·할 일" in result.output
    assert cli("inbox").output.strip() == "inbox가 비어 있습니다."
    assert "이미" in cli("classify", first).output


def test_throw_warns_when_falling_back_to_noop(cli):
    cli("init")
    result = cli("throw", "메모")
    assert result.exit_code == 0
    assert "[inbox]" in result.output
    assert "경고: 분류기 'noop'을(를) 대신 씁니다" in result.output
    assert "secret set anthropic" in result.output
