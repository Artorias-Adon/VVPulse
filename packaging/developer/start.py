"""Run from an extracted VVPulse developer kit using a standard CPython installation."""

import argparse
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
MARKER = ENV / "vvpulse-dev-kit.txt"


def run(*args):
    subprocess.run([str(PYTHON), "-I", "-X", "utf8", *args], check=True, cwd=ROOT)


def setup():
    if sys.version_info < (3, 11):
        raise SystemExit("请使用 Python 3.11 或更新版本，推荐 Windows x64 Python 3.12。")
    if not ENV.exists():
        venv.EnvBuilder(with_pip=True).create(ENV)
        MARKER.write_text(str(ROOT), "utf-8")
    if not MARKER.is_file() or MARKER.read_text("utf-8") != str(ROOT):
        raise SystemExit("已有其他或移动过的 .venv。请将开发包解压到新目录，保留原工程。")
    wheel, = ROOT.glob("vvpulse-*.whl")
    run("-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:",
        "setuptools>=77.0.3", "wheel", "PySide6==6.12.1")
    run("-m", "pip", "install", "--no-index", "--no-deps", "--force-reinstall", str(wheel))
    run("-m", "pip", "install", "--no-index", "--no-build-isolation", "--no-deps", "-e", "example")
    run("-m", "pip", "check")
    run("-m", "vvpulse", "plugin", "check", "lab-meter")
    print("开发环境已就绪。运行 python start.py test 或 python start.py run。")


def main():
    parser = argparse.ArgumentParser(description="VVPulse 插件开发预览包")
    parser.add_argument("command", choices=("setup", "test", "run", "list"))
    args = parser.parse_args()
    if args.command == "setup":
        setup()
        return
    if not PYTHON.is_file() or not MARKER.is_file() or MARKER.read_text("utf-8") != str(ROOT):
        raise SystemExit("请在全新解压的目录中先执行 python start.py setup。")
    if args.command == "test":
        run("-m", "vvpulse", "plugin", "check", "lab-meter", "--trust")
        run("example/test_meter.py")
        run("-m", "unittest", "discover", "-s", "example/tests", "-v")
        run("check_example.py")
    elif args.command == "list":
        run("-m", "vvpulse", "plugin", "list")
    else:
        run("-m", "vvpulse", "open")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
