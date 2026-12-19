"""Build tiny offline bundles without requiring the frozen host or a network."""

import base64
import hashlib
import runpy
import stat
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile

from vvpulse.components import COMPONENT_IDS, ComponentInstaller

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "packaging" / "windows"
bundle = runpy.run_path(str(WINDOWS / "make_components.py"))
VERSION = bundle["VERSION"]
MODULES = bundle["MODULES"]
make_components = bundle["make_components"]


def stage_fixture(stage):
    for name, modules in MODULES.items():
        package = f"vvpulse_{name}"
        root = stage / "components" / name
        info = f"{package}-{VERSION}.dist-info"
        files = {f"{package}/{module}.py": b"# synthetic\n" for module in modules}
        files.update({f"{package}/help/{item}": b"test" for item in bundle["HELP_FILES"]})
        files.update({
            f"{info}/METADATA": f"Name: vvpulse-{name}\nVersion: {VERSION}\n".encode(),
            f"{info}/entry_points.txt": f"[vvpulse.providers]\n{name} = {package}:provider\n".encode(),
            f"{info}/top_level.txt": f"{package}\n".encode(),
            f"{info}/WHEEL": b"Wheel-Version: 1.0\n",
            f"{info}/licenses/LICENSE": b"test",
        })
        lines = []
        for key, data in files.items():
            path = root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            lines.append(f"{key},sha256={digest},{len(data)}\n")
        lines.append(f"{info}/RECORD,,\n")
        (root / info / "RECORD").write_text("".join(lines), encoding="ascii")


class BundleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.stage = Path(temporary.name).resolve()
        stage_fixture(self.stage)
        self.teaching = self.stage / "components" / "teaching" / "vvpulse_teaching"

    def collection(self):
        manifest = {
            file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for root in (self.stage / "components").iterdir()
            for file in root.rglob("*") if file.is_file()
        }
        make_components(self.stage)
        path = self.stage / f"VVPulse-{VERSION}-offline-plugins.zip"
        return ComponentInstaller(self.stage, manifest), path

    def test_batch_consent_expiry_and_verified_selection(self):
        api, path = self.collection()
        packages = api.inspect_bundle(path)
        self.assertEqual(tuple(p.name for p in packages), COMPONENT_IDS)
        pair = packages[:2]
        self.assertFalse(api.add_selected(pair, lambda p: p is pair[0], allowed=lambda: True))
        rights = iter([True, True, True, False])
        self.assertFalse(api.add_selected(pair, lambda p: True, allowed=lambda: next(rights)))
        self.assertFalse(api.target.exists())
        with self.assertRaises(ValueError):
            api.add_selected(pair * 2, self.fail, allowed=lambda: True)
        with ZipFile(path, "a") as archive:
            archive.writestr("unlisted", b"unexpected")
        with self.assertRaises(ValueError):
            api.inspect_bundle(path)
        # The confirmed payload is the original, verified in-memory selection.
        self.assertEqual(api.add_selected(iter(pair), lambda p: True, allowed=lambda: True),
                         COMPONENT_IDS[:2])
        self.assertEqual(api.verified_ids(), tuple(sorted(COMPONENT_IDS[:2])))

    def test_batch_failure_preserves_preexisting_and_unrelated_files(self):
        api, path = self.collection()
        packages = api.inspect_bundle(path)
        api.add_selected(packages[:1], lambda p: True, allowed=lambda: True)
        note = api.target / "local.txt"
        note.write_text("keep")
        rename = Path.rename

        def fail_last(source, dest):
            if dest.name.endswith(".dist-info") and "logic" in dest.name:
                raise OSError("test failure")
            return rename(source, dest)

        with patch.object(Path, "rename", fail_last), self.assertRaisesRegex(OSError, "test failure"):
            api.add_selected(packages[1:3], lambda p: True, allowed=lambda: True)
        self.assertEqual(note.read_text(), "keep")
        self.assertEqual(api.verified_ids(), ("teaching",))

    def test_plugin_center_installs_exact_manifest_and_checksums(self):
        installer_dir = self.stage / "installer"
        installer_dir.mkdir()
        exe = installer_dir / f"VVPulse-{VERSION}-win-x64-setup.exe"
        exe.write_bytes(b"fixture")
        manifest = {
            file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for root in (self.stage / "components").iterdir()
            for file in root.rglob("*") if file.is_file()
        }
        make_components(self.stage)
        host = self.stage / "studio"
        host.mkdir()
        api = ComponentInstaller(host, manifest)
        bundles = list((self.stage / "offline").glob("*.vvpplugin"))
        self.assertEqual(len(bundles), len(COMPONENT_IDS))
        for path in bundles:
            with ZipFile(path) as archive:
                for member in archive.infolist():
                    self.assertTrue(stat.S_ISREG(member.external_attr >> 16))
                    self.assertIn(member.filename, manifest)
                    self.assertNotIn("\\", member.filename)
            name = api.add(path, lambda plugin: True)
            self.assertEqual(path.name, f"VVPulse-{VERSION}-{name}.vvpplugin")
        installed = {
            p.relative_to(api.target).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in api.target.rglob("*") if p.is_file()
        }
        self.assertEqual(installed, manifest)
        self.assertEqual(api.verified_ids(), tuple(sorted(COMPONENT_IDS)))
        sums = (self.stage / "SHA256SUMS.txt").read_text("ascii").splitlines()
        self.assertCountEqual(sums, [
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(self.stage).as_posix()}"
            for p in [*bundles, exe, self.stage / f"VVPulse-{VERSION}-offline-plugins.zip"]
        ])
        with self.assertRaises(FileExistsError):
            make_components(self.stage)

    def test_disallow_hidden_or_unexpected_data(self):
        for name in ("personal.py", ".env", "raw.csv", "token.txt", "direct_url.json",
                     "help/screenshot.png", "help/extra.mp4", "help/data.txt"):
            file = self.teaching / name
            file.write_bytes(b"fixture")
            with self.assertRaises(ValueError):
                make_components(self.stage)
            file.unlink()
        self.assertFalse((self.stage / "offline").exists())

    def test_tampering_and_absolute_record(self):
        source = self.teaching / "__init__.py"
        source.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            make_components(self.stage)
        source.write_bytes(b"# synthetic\n")
        record = self.teaching.parent / f"vvpulse_teaching-{VERSION}.dist-info" / "RECORD"
        for name in ("/absolute", "../outside", "C:/outside"):
            record.write_text(f"{name},,\n", encoding="ascii")
            with self.assertRaises(ValueError):
                make_components(self.stage)
        self.assertFalse((self.stage / "offline").exists())

    def test_reject_redirected_file(self):
        file = self.teaching / "__init__.py"
        try:
            (self.stage / "another-name").hardlink_to(file)
        except OSError:
            self.skipTest("Hard links unavailable")
        with self.assertRaises(ValueError):
            make_components(self.stage)

    def test_source_allowlist_and_bounded_uninstall(self):
        self.assertEqual(tuple(MODULES), COMPONENT_IDS)
        self.assertEqual({p.parent.name for p in (ROOT / "plugins").glob("*/pyproject.toml")},
                         set(COMPONENT_IDS))
        for name, modules in MODULES.items():
            package = ROOT / "plugins" / name / f"vvpulse_{name}"
            self.assertEqual({p.stem for p in package.glob("*.py")}, modules)
        script = (WINDOWS / "VVPulse.iss").read_text("utf-8")
        section = script.split("[UninstallDelete]")[1].split("\n[")[0]
        self.assertIn("uninstall-components.iss", section)
        self.assertNotIn("remove-components.iss", section)
        self.assertNotIn("*", section)
        self.assertNotIn("filesandordirs", section)

    def test_wheel_data_whitelist_matches_offline_packages(self):
        packages = [(ROOT, "vvpulse")]
        packages += [(ROOT / "plugins" / name, f"vvpulse_{name}") for name in MODULES]
        for root, package in packages:
            with self.subTest(package=package):
                data = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["tool"]["setuptools"]
                self.assertIs(data["include-package-data"], False)
                self.assertEqual(set(data["package-data"][package]),
                                 {"help/" + name for name in bundle["HELP_FILES"]})

    def test_uninstall_targets_only_staged_component_paths(self):
        root = self.stage / "components"
        bundle["BUILD"]["write_removal_list"](root)
        entries = (self.stage / "uninstall-components.iss").read_text("ascii").splitlines()
        expected = []
        for component in root.iterdir():
            for path in component.rglob("*"):
                relative = path.relative_to(component).as_posix().replace("/", "\\")
                action = "dirifempty" if path.is_dir() else "files"
                expected.append(f'Type: {action}; Name: "{{app}}\\user-plugins\\{relative}"')
        self.assertCountEqual(entries, expected)
        self.assertFalse(any("local-note.txt" in line for line in entries))
