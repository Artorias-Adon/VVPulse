"""Launch Studio or inspect a project without importing Qt or plugins."""

import argparse
import json
import sys
from collections.abc import Sequence

from . import __version__
from .core import SCHEMA, Project, ProjectError
from .permissions import ACCESS


def _open_options(parser):
    parser.add_argument("path", nargs="?", help="工程文件路径")
    parser.add_argument("--access", choices=tuple(ACCESS), default="engineering",
                        help="会话权限，依次为工程、离线分析和只看工程")


class _WindowParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("请使用 [open] [--access engineering|offline|view] [工程路径]")


def parse_open_args(args: Sequence[str]):
    """Windowed executable parser. Never assume stdout/stderr are available."""
    parser = _WindowParser(add_help=False, allow_abbrev=False)
    _open_options(parser)
    return parser.parse_args(args[1:] if args and args[0] == "open" else args)


def _read(command: str, path: str, as_json: bool) -> int:
    try:
        project = Project.load(path)
    except (OSError, ProjectError) as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"无法读取工程，{exc}", file=sys.stderr)
        return 1

    if command == "inspect":
        print(json.dumps(project.to_dict(), ensure_ascii=as_json, indent=None if as_json else 2))
    elif as_json:
        print(json.dumps({
            "ok": True,
            "schema": SCHEMA,
            "name": project.name,
            "nodes": len(project.nodes),
            "links": len(project.links),
            "signals": len(project.signals),
        }))
    else:
        print(f"工程有效，{len(project.nodes)} 个节点，{len(project.links)} 条连线，"
              f"{len(project.signals)} 个信号")
    return 0


def main(argv: Sequence[str] | None = None, *, installer=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="vvpulse", description="VVPulse Studio")
    parser.add_argument("--version", action="version", version=f"VVPulse {__version__}")
    commands = parser.add_subparsers(dest="command")
    studio = commands.add_parser("open", help="打开工作台，可省略 open", allow_abbrev=False)
    _open_options(studio)
    for command, help_text in (("validate", "校验工程"), ("inspect", "输出工程结构")):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("path", help="工程文件路径")
        sub.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    if not args or args[0].partition("=")[0] == "--access" or (
            not args[0].startswith("-") and args[0] not in commands.choices):
        args.insert(0, "open")
    options = parser.parse_args(args)
    if options.command in ("validate", "inspect"):
        return _read(options.command, options.path, options.json)

    from .studio import run

    if options.access == "engineering" and installer is None:
        return run(options.path)
    return run(options.path, installer=installer, access=options.access)


if __name__ == "__main__":
    raise SystemExit(main())
