"""Developer commands for installed Python entry points. No Qt import on discovery."""

from inspect import signature
from pathlib import Path
import re

from . import __version__, sdk
from .panel_api import declarations
from .project_files import checked_path

_RESERVED = {"designer", "teaching", "recordings", "logic", "simulation", "bridge"}
_SLUG = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")

_PROJECT = '''[build-system]
requires = ["setuptools>=77.0.3", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "vvp-ext-@id@"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["vvpulse==@version@"]

[project.entry-points."vvpulse.providers"]
"@id@" = "@module@:provider"

[tool.setuptools]
py-modules = ["@module@"]
'''

_PROVIDER = r'''"""An offline example. Change the readings and restart Studio to see your edits."""

from vvpulse.core import Node, Project, Runtime, Sample, Signal
from vvpulse.sdk import PanelSpec


def create_meter(parent, session):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    label = QLabel(parent)
    label.setTextFormat(Qt.PlainText)
    label.setAlignment(Qt.AlignCenter)
    label.setWordWrap(True)
    signals = session.project.signals
    first = signals[0] if signals else None
    latest = {}

    def render(changes, *, reset):
        if reset:
            latest.clear()
        if first is None:
            label.setText("工程没有信号")
            return
        if first.id in changes:
            latest[first.id] = changes[first.id]
        sample = latest.get(first.id)
        if sample is None:
            label.setText(f"{first.name} · 未采样")
        else:
            label.setText(f"{first.name}\n{sample.value} {first.unit}\n"
                          f"{sample.timestamp_ns} ns · {sample.quality}")

    def recolor(theme):
        label.setStyleSheet(f"background: {theme.paper}; color: {theme.ink}; padding: 12px;")

    recolor(session.theme)
    session.on_theme_changed(recolor)
    render(session.snapshot(), reset=True)
    session.subscribe(render)
    return label


class Meter:
    id = "@id@"
    title = "示例仪表"
    description = "普通打开生成合成工程，面板观察当前工程的第一路信号。"
    panels = {("meter", 1): PanelSpec("示例仪表", create_meter)}

    def open(self, parent):
        project = Project("合成电源", (Node("supply", "电源", 80, 80),), (),
                          (Signal("voltage", "supply", "输出电压", "V"),))
        runtime = Runtime(project, mode="simulation")
        runtime.apply([Sample("voltage", 12.5, 1000, "simulation_synthetic")])
        return runtime


provider = Meter()
'''

_TEST = '''import unittest

from @module@ import provider


class MeterTest(unittest.TestCase):
    def test_synthetic_project(self):
        self.assertEqual(provider.id, "@id@")
        runtime = provider.open(None)
        self.assertEqual(runtime.latest("voltage").value, 12.5)
        self.assertIn(("meter", 1), provider.panels)


if __name__ == "__main__":
    unittest.main()
'''


def scaffold(identifier, directory):
    """Create a fresh installable project. Never merge with an existing directory."""
    if not _SLUG.fullmatch(identifier) or len(identifier) > 48 or identifier in _RESERVED:
        raise ValueError("请使用小写字母开头、最多 48 字符的英文小写字母、数字和单连字符，避开官方 ID")
    module = "vvp_ext_" + identifier.replace("-", "_")
    target = checked_path(directory)
    target.mkdir()
    for name, template in (("pyproject.toml", _PROJECT), (module + ".py", _PROVIDER),
                           ("test_meter.py", _TEST)):
        content = template.replace("@id@", identifier).replace("@module@", module).replace("@version@", __version__)
        with (target / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    return {"id": identifier, "directory": str(target), "module": module}


def _accepts(callback, count, label):
    try:
        signature(callback).bind(*([None] * count))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 应接受 {count} 个位置参数") from exc


def inspect_plugin(plugins, identifier, *, trust=False):
    plugin = next((p for p in plugins if p.id == identifier), None)
    if not plugin:
        raise ValueError("未找到唯一可用的插件入口。请核对当前 Python 环境、完整 ID 及同名入口冲突。")
    result = {**plugin.metadata(), "loaded": False}
    if not trust:
        return result
    try:
        provider = plugin._provider()
        _accepts(provider.open, 1, "open(parent)")
        specs = declarations(provider) if getattr(provider, "panels", None) is not None else {}
        for name, spec in specs.items():
            _accepts(spec.create, 2, f"{name}(parent, session)")
    except Exception as exc:
        raise ValueError(f"插件接口检查失败，{type(exc).__name__}: {exc}") from exc
    return {**result, "loaded": True, "panels": list(specs)}


def run(options):
    if options.action == "new":
        return scaffold(options.id, options.directory or Path(options.id))
    plugins = sdk.discover()
    if options.action == "list":
        return {"plugins": [plugin.metadata() for plugin in plugins]}
    return inspect_plugin(plugins, options.id, trust=options.trust)
