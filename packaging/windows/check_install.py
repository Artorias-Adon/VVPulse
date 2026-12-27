"""Exercise a trusted local build with an isolated Inno identity and no Start menu entry."""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


def test_script(source, stage, target):
    """Use the release file and cleanup lists. Keep setup integration out of the user's profile."""
    text = source.read_text("utf-8-sig")
    substitutions = [
        ("AppId=VVPulse.Studio.Preview", f"AppId=VVPulse.Test.{uuid4().hex}\n"
         "CreateUninstallRegKey=no\nUsePreviousAppDir=no\nChangesAssociations=no"),
        (r"DefaultDirName={localappdata}\Programs\VVPulse Preview", f"DefaultDirName={target}"),
        (r"OutputDir={#Stage}\installer", "OutputDir=."),
        ('Name: "{userprograms}\\VVPulse Studio Preview"; Filename: "{app}\\VVPulse.exe"; '
         'WorkingDir: "{app}"', ""),
    ]
    for old, new in substitutions:
        if text.count(old) != 1:
            raise ValueError(f"Review changed installer directive: {old}")
        text = text.replace(old, new)
    if any(c in str(stage) + str(target) for c in '{}";\r\n'):
        raise ValueError("Use a plain build directory")
    if text.split("[Icons]")[-1].strip() or "[Registry]" in text or "[Run]" in text:
        raise ValueError("Review unexpected installer side effects")
    return text.replace(r"..\..\dist\windows", str(stage))


def run(exe, *args, expected=0):
    result = subprocess.run([exe, *args], cwd=exe.parent, timeout=180,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            env={**os.environ, "VVPULSE_BUILD_CHECK": "1", "QT_QPA_PLATFORM": "offscreen"})
    if result.returncode != expected:
        raise RuntimeError(f"{exe.name} {args} returned {result.returncode}, expected {expected}")


def check(stage, scratch, compiler):
    from vvpulse.components import COMPONENT_IDS, ComponentInstaller

    target = scratch / "安装 验收"
    script = scratch / "isolated.iss"
    source = stage.parents[1] / "packaging/windows/VVPulse.iss"
    script.write_text(test_script(source, stage, target), "utf-8-sig")
    run(compiler, "/Q", "/Fisolated", str(script))
    setup = scratch / "isolated.exe"
    exe = target / "VVPulse.exe"
    uninstaller = target / "unins000.exe"
    silent = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    options = (*silent, "/CURRENTUSER", f"/DIR={target}")
    plugins = target / "user-plugins"
    sentinel = target / "示例工程.vvp.json"

    def uninstall():
        run(uninstaller, *silent)
        # Inno may delegate the final cleanup to a temporary child.
        for _ in range(150):
            if not any(p.exists() for p in (exe, uninstaller, target / "_internal")):
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Uninstall left Studio files behind")
        if sentinel.read_bytes() != original:
            raise RuntimeError("Unrelated project changed")

    run(setup, *options)
    run(exe, "--check-components")
    original = (stage.parents[1] / "docs/plugin-tasks/fixtures/demo.vvp.json").read_bytes()
    sentinel.write_bytes(original)
    run(setup, *options, "/TYPE=full")
    run(exe, "--check-components", *COMPONENT_IDS)
    run(exe, "--check-preview")
    print("PASS Studio, full install, integrated preview", flush=True)

    # Simulate metadata from previous preview wheels, including one unrelated note.
    old = []
    for version in ("2.0.0.dev1", "2.0.0.dev2", "2.0.0.dev3", "2.0.0rc1"):
        for name in COMPONENT_IDS:
            root = plugins / f"vvpulse_{name}-{version}.dist-info"
            (root / "licenses").mkdir(parents=True)
            for filename in ("METADATA", "WHEEL", "RECORD", "entry_points.txt",
                             "top_level.txt", "licenses/LICENSE"):
                old.append(root / filename)
                old[-1].write_bytes(b"old")
    note = old[-1].with_name("keep.txt")
    note.write_bytes(b"keep")
    custom = (*options, "/TYPE=custom", "/COMPONENTS=studio,teaching")
    run(setup, *custom)
    if any(p.exists() for p in old) or note.read_bytes() != b"keep":
        raise RuntimeError("Previous metadata cleanup mismatch")
    run(exe, "--check-components", "teaching", expected=1)
    note.rename(scratch / "saved-note.txt")
    run(setup, *custom)
    run(exe, "--check-components", "teaching")
    uninstall()
    print("PASS dev1/dev2/dev3/rc1 metadata, unknown file, custom reinstall, uninstall", flush=True)

    run(setup, *options)
    run(exe, "--check-components")
    manifest = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for folder in (stage / "components").iterdir()
                for p in folder.rglob("*") if p.is_file()}
    installer = ComponentInstaller(target, manifest)
    bundle, = stage.glob("*-offline-plugins.zip")
    packages = installer.inspect_bundle(bundle)
    single, = (stage / "offline").glob(f"*-{packages[0].name}.vvpplugin")
    installer.add(single, lambda name: False)
    broken = scratch / "broken.vvpplugin"
    broken.write_bytes(single.read_bytes()[:100])
    try:
        installer.add(broken, lambda name: True)
    except ValueError:
        pass
    else:
        raise RuntimeError("Accepted broken component")
    run(exe, "--check-components")
    installer.add(single, lambda name: True)
    run(exe, "--check-components", packages[0].name)
    installer.add_selected(packages[1:], lambda package: True, allowed=lambda: True)
    run(exe, "--check-components", *COMPONENT_IDS)
    run(exe, "--check-preview")
    extra = plugins / "vvpulse_teaching/help/local-note.txt"
    extra.write_bytes(b"keep")
    uninstall()
    if {p for p in plugins.rglob("*") if p.is_file()} != {extra} or extra.read_bytes() != b"keep":
        raise RuntimeError("Unexpected offline component leftovers or missing user file")
    print("PASS cancellation, corrupt package, single + bundle, user file preservation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    with tempfile.TemporaryDirectory(dir=root / "build", prefix="install-") as work:
        check(root / "dist/windows", Path(work), args.compiler.resolve(strict=True))
