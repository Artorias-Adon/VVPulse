import unittest
from importlib.metadata import EntryPoint
from unittest.mock import Mock, patch

from vvpulse.core import Project, Runtime
from vvpulse.sdk import PluginError, discover


class TestProvider:
    id = "unit-test"
    title = "测试入口"
    description = "用于接口测试"

    def open(self, parent):
        self.parent = parent
        return Runtime(Project("测试", (), (), ()))


def entry(name):
    return EntryPoint(name=name, value="absent.module:provider", group="vvpulse.providers")


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("vvpulse.sdk.entry_points", return_value=())
        self.entries = patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_selected_provider_is_loaded(self):
        selected = entry("unit-test")
        self.entries.return_value = [entry("zzz"), selected]
        provider = TestProvider()
        parent = object()
        with patch.object(EntryPoint, "load", autospec=True, return_value=provider) as load:
            plugins = discover()
            self.entries.assert_called_once_with(group="vvpulse.providers")
            load.assert_not_called()
            self.assertEqual([item.id for item in plugins], ["unit-test", "zzz"])
            self.assertEqual(plugins[0].title, "Unit Test")
            self.assertIsInstance(plugins[0].open(parent), Runtime)
            self.assertIs(provider.parent, parent)
            load.assert_called_once_with(selected)

    def test_entry_point_class_and_cancel(self):
        self.entries.return_value = [entry("unit-test")]
        with patch.object(EntryPoint, "load", return_value=TestProvider):
            self.assertIsInstance(discover()[0].open(None), Runtime)
        provider = TestProvider()
        provider.open = Mock(return_value=None)
        self.entries.return_value = []
        plugin, = discover(providers=[provider])
        self.assertEqual(plugin.title, provider.title)
        provider.open.assert_not_called()
        self.assertIsNone(plugin.open(None))

    def test_conflict_is_quarantined(self):
        self.entries.return_value = [entry("unit-test"), entry("UNIT_TEST"), entry("other")]
        with self.assertWarns(UserWarning):
            plugins = discover(providers=[TestProvider()])
        self.assertEqual([plugin.id for plugin in plugins], ["other"])
        self.entries.return_value = [entry("unit-test")]
        with self.assertWarns(UserWarning):
            self.assertEqual(discover(providers=[TestProvider()]), ())

    def test_reject_mismatched_provider_id_before_open(self):
        self.entries.return_value = [entry("wrong")]
        provider = TestProvider()
        provider.open = Mock()
        with patch.object(EntryPoint, "load", return_value=provider):
            with self.assertRaises(PluginError):
                discover()[0].open(None)
        provider.open.assert_not_called()

    def test_report_load_and_provider_failures(self):
        self.entries.return_value = [entry("unit-test")]
        with patch.object(EntryPoint, "load", side_effect=ImportError("missing")):
            with self.assertRaisesRegex(PluginError, "unit-test"):
                discover()[0].open(None)
        self.entries.return_value = []
        provider = TestProvider()
        for action in (Mock(return_value=False), Mock(side_effect=OSError()), None):
            provider.open = action
            with self.assertRaises(PluginError):
                discover(providers=[provider])[0].open(None)
        self.entries.side_effect = OSError()
        with self.assertRaises(PluginError):
            discover()
