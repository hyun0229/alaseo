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
        "classifier: [noop]", "classifier: [llm]"
    )
    config_path.write_text(text, encoding="utf-8")
    result = cli("throw", "메모")
    assert result.exit_code == 1
    assert "uv add alaseo-llm" in result.output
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
