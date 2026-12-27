"""The installer can be checked from a source tree without freezing Qt."""

import os
import runpy
import sys
import tempfile
import tomllib
import unittest
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

from vvpulse import __version__
from vvpulse.components import COMPONENT_IDS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "packaging" / "windows"
build = runpy.run_path(str(WINDOWS / "build.py"))
launcher = runpy.run_path(str(WINDOWS / "launcher.py"))


class InstallerTests(unittest.TestCase):
    def test_freezer_does_not_inherit_build_machine_tool_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            windows = Path(tmp).resolve() / "Windows"
            tools = str(windows.parent / "unrelated tools")
            with patch.dict(os.environ, {"SystemRoot": str(windows), "PATH": tools}):
                env = build["freeze_environment"]()
                self.assertEqual(os.environ["PATH"], tools)
                self.assertEqual(env["PATH"].split(os.pathsep), [
                    str(Path(sys.executable).parent), str(windows / "System32"), str(windows)])
                self.assertEqual(sum(k.upper() == "PATH" for k in env), 1)

    def test_freezer_refuses_relative_system_path(self):
        with patch.dict(os.environ, {"SystemRoot": "relative"}):
            with self.assertRaisesRegex(ValueError, "SystemRoot"):
                build["freeze_environment"]()

    def test_unreviewed_windows_runtime_stops_freeze(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "PySide6").mkdir()
            (root / "PySide6" / "Qt6Core.dll").touch()
            build["check_runtime_files"](root)
            for name in ("UCRTBASE.DLL", "api-ms-win-crt-test.dll"):
                with self.subTest(name=name):
                    file = root / "PySide6" / name
                    file.touch()
                    with self.assertRaisesRegex(ValueError, "Windows runtime"):
                        build["check_runtime_files"](root)
                    file.unlink()

    def test_release_version_matches_installer_and_host(self):
        host = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(host["version"], __version__)
        self.assertEqual(host["license"], "MIT")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build["write_removal_list"](root / "components")
            entries = (root / "upgrade-components.iss").read_text("ascii")
            self.assertNotIn(f"-{__version__}.dist-info", entries)

    def test_frozen_studio_excludes_local_host_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            internal = work / "staged" / "_internal"
            info = internal / f"vvpulse-{__version__}.dist-info"
            info.mkdir(parents=True)
            (info / "direct_url.json").write_text('{"url":"file:///X:/private/old.whl"}')
            (info / "RECORD").write_text("direct_url.json,old-digest,123")
            runtime = internal / "vvpulse"
            runtime.mkdir()
            (runtime / "asset").write_bytes(b"current")
            build["isolate_build_metadata"](internal, work)
            self.assertFalse(info.exists())
            self.assertEqual((runtime / "asset").read_bytes(), b"current")

    def test_other_local_install_metadata_blocks_packaging(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            internal = work / "staged" / "_internal"
            info = internal / "nested" / "other-1.dist-info"
            info.mkdir(parents=True)
            (info / "direct_url.json").touch()
            with self.assertRaisesRegex(ValueError, "installation source"):
                build["isolate_build_metadata"](internal, work)
            self.assertTrue(info.exists())

    def test_local_probe_keeps_release_files_but_isolates_user_integration(self):
        script = runpy.run_path(str(WINDOWS / "check_install.py"))["test_script"]
        source = WINDOWS / "VVPulse.iss"
        stage = Path("build") / "staged"
        target = Path("build") / "test install"
        isolated = script(source, stage, target)
        self.assertIn("AppId=VVPulse.Test.", isolated)
        self.assertIn("CreateUninstallRegKey=no", isolated)
        self.assertIn(f"DefaultDirName={target}", isolated)
        self.assertIn("OutputDir=.", isolated)
        self.assertNotIn("{userprograms}", isolated)
        self.assertNotIn("VVPulse.Studio.Preview", isolated)
        release = source.read_text("utf-8-sig")
        expected = release.split("[Types]")[1].split("[Icons]")[0]
        self.assertEqual(isolated.split("[Types]")[1].split("[Icons]")[0],
                         expected.replace(r"..\..\dist\windows", str(stage)))
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "new.iss"
            changed.write_text(release + "\n[Run]\n", "utf-8")
            with self.assertRaises(ValueError):
                script(changed, stage, target)

    def test_release_versions_and_plugin_licenses_match(self):
        self.assertEqual(build["VERSION"], __version__)
        self.assertIn(f'#define PreviewVersion "{__version__}"', (WINDOWS / "VVPulse.iss").read_text("utf-8"))
        for name in COMPONENT_IDS:
            source = ROOT / "plugins" / name
            project = tomllib.loads((source / "pyproject.toml").read_text("utf-8"))["project"]
            self.assertEqual(project["version"], __version__)
            self.assertEqual(project["dependencies"], [f"vvpulse=={__version__}"])
            self.assertEqual(project["license"], "MIT")
            self.assertEqual((source / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())

    def test_preview_upgrade_only_removes_known_wheel_files_then_empty_directories(self):
        manifest = (WINDOWS / "VVPulse.iss").read_text("utf-8")
        section = manifest.split("[InstallDelete]")[1].split("\n[")[0]
        self.assertIn("upgrade-components.iss", section)
        self.assertNotIn("*", section)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build["write_removal_list"](root / "components")
            entries = (root / "upgrade-components.iss").read_text("ascii").splitlines()
        expected = []
        for name in COMPONENT_IDS:
            for version in ("2.0.0.dev1", "2.0.0.dev2", "2.0.0.dev3", "2.0.0rc1"):
                folder = rf"{{app}}\user-plugins\vvpulse_{name}-{version}.dist-info"
                for known in ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD", r"licenses\LICENSE"):
                    expected.append(f'Type: files; Name: "{folder}\\{known}"')
                expected.append(f'Type: dirifempty; Name: "{folder}\\licenses"')
                expected.append(f'Type: dirifempty; Name: "{folder}"')
        # No Components predicate: stale metadata must disappear whether the
        # user keeps this plugin, removes it or adds it offline after upgrading.
        self.assertEqual(entries, expected)
        self.assertNotIn("upgrade-components.iss", manifest.split("[UninstallDelete]")[1])

    def test_build_probe_is_opt_in_and_runs_the_integrated_lesson(self):
        from vvpulse.sdk import discover

        with patch.dict(os.environ, {"VVPULSE_BUILD_CHECK": "0"}):
            self.assertIsNone(launcher["check_experiment"](()))
        paths = [str(ROOT / "plugins" / name) for name in COMPONENT_IDS]
        with patch.object(sys, "path", [*paths, *sys.path]), patch("vvpulse.sdk.entry_points", return_value=()), \
                patch.dict(os.environ, {"VVPULSE_BUILD_CHECK": "1"}):
            import vvpulse_designer
            import vvpulse_logic
            import vvpulse_simulation

            providers = discover(providers=(vvpulse_logic.provider, vvpulse_designer.provider,
                                            vvpulse_simulation.provider))
            project = launcher["check_experiment"](providers)
            self.assertEqual(len(project.nodes), 5)
            self.assertEqual(len(project.signals), 6)

    @unittest.skipUnless(sys.platform == "win32", "Windows build environment")
    def test_offline_notices_include_open_source_licenses_and_relative_paths(self):
        try:
            metadata.version("PyInstaller")
        except metadata.PackageNotFoundError:
            self.skipTest("PyInstaller is only required in the installer build job")
        from PySide6.QtCore import qVersion

        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp)
            dll = host / "_internal" / "PySide6" / "Qt6Core.dll"
            dll.parent.mkdir(parents=True)
            dll.touch()
            build["notices"](host)
            folder = host / "licenses"
            for file in ("Python.txt", "PyInstaller-COPYING.txt", "THIRD-PARTY-NOTICES.md"):
                self.assertTrue((folder / file).stat().st_size)
            self.assertEqual((folder / "LGPL-3.0-only.txt").read_text("utf-8"),
                             (ROOT / "LICENSES/LGPL-3.0-only.txt").read_text("utf-8"))
            self.assertEqual((folder / "GPL-3.0.txt").read_text("utf-8"),
                             (ROOT / "LICENSES/GPL-3.0.txt").read_text("utf-8"))
            self.assertEqual((folder / "VVPulse.txt").read_bytes(), (ROOT / "LICENSE").read_bytes())
            self.assertTrue((folder / "VVPulse.txt").read_text("utf-8").startswith("MIT License"))
            versions = (folder / "components.txt").read_text("utf-8")
            self.assertIn("_internal/PySide6/Qt6Core.dll", versions)
            self.assertNotIn(tmp, versions)
            self.assertIn("qt5.git/tree/?h=v" + qVersion(), versions)
            for name in ("PySide6-Essentials", "shiboken6"):
                self.assertIn("pyside-setup.git/tree/?h=v" + metadata.version(name), versions)

    def test_search_paths_exclude_project_and_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp).resolve() / "host"
            bundle = host / "_internal"
            bundle.mkdir(parents=True)
            plugins = host / "user-plugins"
            paths = ["", ".", str(Path.cwd()), str(host.parent / "project"),
                     str(bundle), str(bundle / "base_library.zip")]
            allowed = launcher["search_paths"]
            self.assertEqual(allowed(host / "VVPulse.exe", bundle, paths), paths[-2:])
            plugins.mkdir()
            self.assertEqual(allowed(host / "VVPulse.exe", bundle, paths), paths[-2:])
            self.assertEqual(allowed(host / "VVPulse.exe", bundle, paths, verified=True),
                             paths[-2:] + [str(plugins)])

    def test_components_and_bounded_removal(self):
        manifest = (WINDOWS / "VVPulse.iss").read_text("utf-8")
        self.assertEqual(build["PLUGINS"], COMPONENT_IDS)
        self.assertIn("PrivilegesRequired=lowest", manifest)
        self.assertTrue(manifest.startswith("\ufeff"))
        self.assertIn('Name: "studio"; Description: "仅安装工作台"', manifest)
        self.assertIn('Name: "full"; Description: "工作台和全部插件"', manifest)
        self.assertIn('Name: "custom"; Description: "自定义安装"', manifest)
        self.assertIn("WizardSelectComponents=选择组件", manifest)
        self.assertIn("AppPublisherURL=https://github.com/Artorias-Adon/VVPulse", manifest)
        self.assertIn(r"SetupIconFile={#Stage}\VVPulse.ico", manifest)
        with tempfile.TemporaryDirectory() as tmp:
            components = Path(tmp) / "components"
            for name in build["PLUGINS"]:
                package = components / name / f"vvpulse_{name}"
                package.mkdir(parents=True)
                (package / "__init__.py").touch()
                self.assertRegex(manifest, f'Name: "{name}"; Description: "[^"]*[一-鿿]')
                self.assertIn(f"Components: {name};", manifest)
            build["write_removal_list"](components)
            lines = (Path(tmp) / "remove-components.iss").read_text("ascii").splitlines()
            offline = (Path(tmp) / "uninstall-components.iss").read_text("ascii").splitlines()
            self.assertEqual(offline, [line.split("; Components:")[0] for line in lines])
            self.assertTrue(all("Components:" not in line for line in offline))
            self.assertEqual(len(lines), len(build["PLUGINS"]) * 2)
            for line in lines:
                self.assertIn(r"{app}\user-plugins\vvpulse_", line)
                self.assertIn("Components: not ", line)
                self.assertNotIn("*", line)
                self.assertNotIn("filesandordirs", line)

    def test_installer_uses_separate_removal_lists(self):
        manifest = (WINDOWS / "VVPulse.iss").read_text("utf-8")
        install = manifest.split("[InstallDelete]")[1].split("\n[")[0]
        self.assertIn("remove-components.iss", install)
        self.assertNotIn("uninstall-components.iss", install)
        workflow = (ROOT / ".github/workflows/installer.yml").read_text("utf-8")
        self.assertIn("-Wait -PassThru -WindowStyle Hidden", workflow)
        self.assertNotIn(".WaitForExit(", workflow)
        self.assertIn("[IO.Path]::GetRelativePath", workflow)
        self.assertIn("$remaining.Count -eq 1", workflow)
        self.assertIn("Uninstall removed or changed an unrelated file", workflow)

    def test_frozen_plugin_instructions(self):
        from PySide6.QtWidgets import QApplication, QLabel
        from vvpulse.studio import MainWindow, _Plugins

        app = QApplication.instance() or QApplication([])
        with patch.object(sys, "frozen", True, create=True):
            window = MainWindow(providers=[])
            dialog = _Plugins(window)
            labels = " ".join(x.text() for x in dialog.findChildren(QLabel))
            self.assertNotIn("pip install", labels)
            self.assertIn("安装程序", labels)
            window.close()
            window.deleteLater()
            app.processEvents()
