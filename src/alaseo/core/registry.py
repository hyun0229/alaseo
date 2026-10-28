"""플러그인 찾기.

플러그인은 두 곳에서 온다.
1. entry point: `pip install`(또는 `uv add`)한 패키지가 pyproject에 등록한 것. 내장 플러그인도 여기로 온다.
2. 로컬 파일: local_dir(기본 ~/.config/alaseo/plugins)의 *.py 파일. 패키지를 만들지 않고 빨리 써 볼 때.

로컬 파일은 모듈 변수 PLUGINS에 {칸: {이름: 클래스}}를 적는다.

    PLUGINS = {"classifiers": {"keyword": KeywordClassifier}}

이름이 겹치면 로컬 파일이 이긴다(내가 고친 버전을 먼저 쓰도록).
entry point는 실제로 고를 때만 import한다. 무거운 플러그인(Docling 등)을 안 쓰면 안 불러온다.
"""

import importlib.util
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from alaseo.core.errors import PluginNotFoundError
from alaseo.spec import SLOTS


@dataclass
class PluginInfo:
    slot: str
    name: str
    origin: str  # "entry point (패키지명)" 또는 로컬 파일 경로
    load: Callable[[], Any]  # 부르면 플러그인 클래스(또는 만드는 함수)를 돌려준다


@dataclass
class Registry:
    local_dir: Path | None = None
    plugins: dict[str, dict[str, PluginInfo]] = field(default_factory=dict)
    load_errors: list[str] = field(default_factory=list)  # 로컬 파일을 못 읽은 이유들

    @classmethod
    def discover(cls, local_dir: Path | None = None) -> "Registry":
        registry = cls(local_dir=local_dir, plugins={slot: {} for slot in SLOTS})
        registry._discover_entry_points()
        if local_dir is not None:
            registry._discover_local_files(local_dir)
        return registry

    def _discover_entry_points(self) -> None:
        for slot, group in SLOTS.items():
            for ep in entry_points(group=group):
                package = ep.dist.name if ep.dist else "?"
                self.plugins[slot][ep.name] = PluginInfo(
                    slot=slot, name=ep.name, origin=f"entry point ({package})", load=ep.load
                )

    def _discover_local_files(self, local_dir: Path) -> None:
        if not local_dir.is_dir():
            return
        for path in sorted(local_dir.glob("*.py")):
            try:
                module = _import_file(path)
            except Exception as exc:  # 남의 파일 하나 때문에 전체가 멈추지 않게
                self.load_errors.append(f"{path}: {type(exc).__name__}: {exc}")
                continue
            declared = getattr(module, "PLUGINS", None)
            if not isinstance(declared, dict):
                self.load_errors.append(f"{path}: PLUGINS 딕셔너리가 없습니다")
                continue
            for slot, by_name in declared.items():
                if slot not in SLOTS:
                    self.load_errors.append(
                        f"{path}: 모르는 칸 '{slot}' (가능한 칸: {', '.join(SLOTS)})"
                    )
                    continue
                for name, factory in by_name.items():
                    self.plugins[slot][name] = PluginInfo(
                        slot=slot, name=name, origin=str(path), load=lambda f=factory: f
                    )

    def names(self, slot: str) -> list[str]:
        return sorted(self.plugins[slot])

    def create(self, slot: str, name: str) -> Any:
        """이름으로 플러그인을 하나 만든다. 없으면 설치 방법을 알려 주는 오류."""
        info = self.plugins[slot].get(name)
        if info is None:
            raise PluginNotFoundError(_not_found_message(slot, [name], self.names(slot)))
        return info.load()()

    def create_first(self, slot: str, names: list[str]) -> Any:
        """예비 목록에서 앞에서부터 설치된 첫 플러그인을 만든다."""
        for name in names:
            if name in self.plugins[slot]:
                return self.create(slot, name)
        raise PluginNotFoundError(_not_found_message(slot, names, self.names(slot)))


def _import_file(path: Path) -> Any:
    module_name = f"alaseo_local_plugins.{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError("모듈로 읽을 수 없습니다")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _not_found_message(slot: str, wanted: list[str], installed: list[str]) -> str:
    wanted_text = ", ".join(wanted)
    first = wanted[0] if wanted else "<이름>"
    return (
        f"{slot} 칸의 플러그인 '{wanted_text}'이(가) 설치돼 있지 않습니다.\n"
        f"  설치된 것: {', '.join(installed) or '(없음)'}\n"
        f"  설치하려면: uv add alaseo-{first}   (또는 pip install alaseo-{first})\n"
        f"  직접 만들었다면: 로컬 플러그인 폴더에 .py 파일로 두고 PLUGINS에 등록하세요.\n"
        f"  확인: alaseo plugins"
    )
