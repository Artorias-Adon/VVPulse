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
description = "VVPulse 离线合成仪表示例"
readme = "README.md"
license = "GPL-3.0-or-later"
license-files = ["LICENSE"]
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


_README = '''# 示例仪表 · @id@

vvp-ext-@id@ 0.1.0，GPL-3.0-or-later。适配 VVPulse @version@ 同版 Python 开发包。
普通打开生成一条合成读数，面板观察当前工程的第一路信号。详见[使用说明](docs/usage.md)。

先审阅源码，再从本目录使用独立开发环境的 python 执行以下命令。

~~~powershell
python -I -m pip install --no-index --no-build-isolation --no-deps -e .
python -I -m vvpulse plugin check @id@
python -I -m vvpulse plugin check @id@ --trust
python -I -m unittest discover -s tests -v
python -I test_meter.py
python -I -m pip wheel --no-index --no-build-isolation --no-deps --no-cache-dir . -w out
python -I -m pip uninstall vvp-ext-@id@
~~~

使用标准版 Python 3.12 和已准备的 setuptools、wheel。在另一独立环境只装同版宿主及其依赖，
再安装可信的 out/@module@-0.1.0-py3-none-any.whl。安装、卸载后重启工作台。
新任务先登记 ID，再更新本说明、标题、入口、合成数据和测试。不要分发运行目录。
'''

_USAGE = '''# 使用说明

在工程模式的插件中心确认来源，信任并打开 @id@，再信任并打开面板。
examples/sample.json 是预期结果，时间相对实验起点。示例无需文件、网络或设备。
回放重置后不显示旧样本，空工程显示未采样或没有信号。关闭面板结束观察。
不会写配置或导出数据。工作台与插件同进程，请只运行可信代码。
'''

_SAMPLE = '''{"signal":"voltage","unit":"V","value":12.5,"timestamp_ns":1000,"quality":"simulation_synthetic"}
'''

_CONTRACT = '''import json
from pathlib import Path
import unittest

from @module@ import provider


class Contract(unittest.TestCase):
    def setUp(self):
        self.runtime = provider.open(None)
        self.sample = self.runtime.latest("voltage")

    def test_identity(self):
        self.assertEqual(provider.id, "@id@")

    def test_panel(self):
        self.assertTrue(callable(provider.panels["meter", 1].create))

    def test_mode(self):
        self.assertEqual(self.runtime.mode, "simulation")

    def test_timestamp(self):
        self.assertEqual(self.sample.timestamp_ns, 1000)

    def test_isolation(self):
        self.assertIsNot(self.runtime, provider.open(None))

    def test_fixture(self):
        example = Path(__file__).resolve().parents[1] / "examples/sample.json"
        expected = json.loads(example.read_text("utf-8"))
        self.assertEqual(self.runtime.project.signals[0].unit, expected.pop("unit"))
        self.assertEqual({key: getattr(self.sample, key) for key in expected}, expected)
'''


def _license_text():
    # Source checkout (including kit builds) or the license shipped in our wheel.
    from hashlib import sha256
    from importlib.metadata import distribution, PackageNotFoundError

    source = Path(__file__).resolve().parents[1] / "LICENSE"
    digest = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
    if (source.parent / "pyproject.toml").is_file() and source.is_file():
        text = source.read_text("utf-8")
    else:
        try:
            text = distribution("vvpulse").read_text("licenses/LICENSE") or ""
        except PackageNotFoundError:
            text = ""
    if sha256(text.encode()).hexdigest() != digest:
        raise ValueError("找不到匹配的模板许可，请检查开发包")
    return text


def scaffold(identifier, directory):
    """Create a fresh installable project. Never merge with an existing directory."""
    if (not _SLUG.fullmatch(identifier) or len(identifier) > 48
            or identifier in _RESERVED or identifier.startswith("vvpulse-")):
        raise ValueError("请使用小写字母开头、最多 48 字符的英文小写字母、数字和单连字符，避开官方 ID")
    module = "vvp_ext_" + identifier.replace("-", "_")
    target = checked_path(directory)
    license_text = _license_text()
    target.mkdir()
    for folder in ("docs", "tests", "examples"):
        (target / folder).mkdir()
    for name, template in (("pyproject.toml", _PROJECT), (module + ".py", _PROVIDER),
                           ("test_meter.py", _TEST), ("tests/test_contract.py", _CONTRACT),
                           ("examples/sample.json", _SAMPLE), ("README.md", _README),
                           ("docs/usage.md", _USAGE), ("LICENSE", license_text),
                           ("CHANGELOG.md", "# 0.1.0\n\n初始合成仪表示例，适配 @version@。\n")):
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
