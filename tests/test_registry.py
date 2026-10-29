from pathlib import Path

import pytest

from alaseo.core.errors import PluginNotFoundError
from alaseo.core.registry import Registry
from alaseo.spec import Classifier, Destination, Extractor, ModelProvider


def test_builtin_plugins_come_from_entry_points():
    registry = Registry.discover()
    assert "text" in registry.names("extractors")
    assert "noop" in registry.names("classifiers")
    assert "vault" in registry.names("destinations")
    assert registry.plugins["extractors"]["text"].origin == "entry point (alaseo)"


def test_builtin_plugins_follow_protocols():
    registry = Registry.discover()
    assert isinstance(registry.create("extractors", "text"), Extractor)
    assert isinstance(registry.create("classifiers", "noop"), Classifier)
    assert isinstance(registry.create("classifiers", "llm"), Classifier)
    assert isinstance(registry.create("providers", "anthropic"), ModelProvider)
    assert isinstance(registry.create("providers", "openai-compat"), ModelProvider)
    assert isinstance(registry.create("destinations", "vault"), Destination)


def test_missing_plugin_gives_install_hint():
    registry = Registry.discover()
    with pytest.raises(PluginNotFoundError) as exc:
        registry.create("classifiers", "magic")
    message = str(exc.value)
    assert "설치돼 있지 않습니다" in message
    assert "uv add alaseo-magic" in message
    assert "noop" in message  # 설치된 것 목록


def test_fallback_list_uses_first_installed():
    registry = Registry.discover()
    plugin = registry.create_first("classifiers", ["magic", "noop"])
    assert plugin.name == "noop"


LOCAL_PLUGIN = """
class KeywordClassifier:
    name = "keyword"
    def classify(self, item, destinations, ctx):
        return None

PLUGINS = {"classifiers": {"keyword": KeywordClassifier}}
"""


def test_local_plugin_file_is_loaded(tmp_path: Path):
    (tmp_path / "mine.py").write_text(LOCAL_PLUGIN)
    registry = Registry.discover(tmp_path)
    assert "keyword" in registry.names("classifiers")
    assert registry.plugins["classifiers"]["keyword"].origin == str(tmp_path / "mine.py")
    assert registry.create("classifiers", "keyword").name == "keyword"


def test_broken_local_plugin_is_reported_not_raised(tmp_path: Path):
    (tmp_path / "broken.py").write_text("raise RuntimeError('고장')")
    (tmp_path / "no_plugins.py").write_text("x = 1")
    (tmp_path / "bad_slot.py").write_text("PLUGINS = {'magic': {}}")
    registry = Registry.discover(tmp_path)
    errors = "\n".join(registry.load_errors)
    assert "고장" in errors
    assert "PLUGINS 딕셔너리가 없습니다" in errors
    assert "모르는 칸 'magic'" in errors
    assert "noop" in registry.names("classifiers")  # 나머지는 정상
