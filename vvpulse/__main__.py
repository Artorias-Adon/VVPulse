"""Launch Studio or inspect a project without importing Qt or plugins."""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict

from . import __version__
from .core import SCHEMA, ProjectError
from .permissions import ACCESS
from .project_files import (
    PACKAGE, PROJECT_SUFFIX, Document, check_requirements, checked_path,
    export_manifest, load_document, plugin_versions, save_as,
)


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


def _error(exc, as_json, **extra):
    if isinstance(exc, FileExistsError):
        message = "输出文件已存在，请选择新的文件名。"
    elif isinstance(exc, OSError):
        message = "无法读写本地文件，请核对路径与访问权限。"
    else:
        message = str(exc)
    if as_json:
        print(json.dumps({"ok": False, "error": message, **extra}))
    else:
        print(message, file=sys.stderr)
        if extra.get("backup_saved"):
            print("完整原件备份已写入，请妥善保管。", file=sys.stderr)
    return 1


def _output(data, compact):
    print(json.dumps(data, ensure_ascii=compact, indent=None if compact else 2))


def _read(options) -> int:
    command, as_json = options.command, options.json
    try:
        doc = load_document(options.path)
        project = doc.project
        if command == "manifest":
            if options.output:
                export_manifest(doc, options.output)
            _output(doc.manifest(), as_json)
            return 0
        if command == "deps":
            from .sdk import discover
            providers = discover() if doc.requirements else ()
            checks = check_requirements(doc, plugin_versions(providers))
            ready = all(check.status == "ok" for check in checks)
            _output({"ok": ready, "checks": [asdict(c) for c in checks]}, as_json)
            return 0 if ready else 3
    except (OSError, ValueError) as exc:
        return _error(exc, as_json)

    if command == "inspect":
        _output(project.to_dict(), as_json)
    elif as_json:
        print(json.dumps({
            "ok": True,
            "schema": PACKAGE if doc.portable else SCHEMA,
            "name": project.name,
            "nodes": len(project.nodes),
            "links": len(project.links),
            "signals": len(project.signals),
        }))
    else:
        print(f"工程有效，{len(project.nodes)} 个节点，{len(project.links)} 条连线，"
              f"{len(project.signals)} 个信号")
    return 0


def _migrate(options) -> int:
    from .legacy import convert, read_legacy
    backup_saved = False
    try:
        source = read_legacy(options.path)
        migration = convert(source, keep_names=options.keep_names, keep_units=not options.drop_units)
        if options.backup and not options.output:
            raise ProjectError("请同时指定 --output 和独立的 --backup 路径。")
        if options.output:
            target = checked_path(options.output)
            if not target.name.lower().endswith(PROJECT_SUFFIX):
                raise ProjectError("转换目标必须使用 .vvp.json 扩展名。")
            if target.exists():
                raise FileExistsError
            if options.backup:
                if checked_path(options.backup) == target:
                    raise ProjectError("原件备份与转换结果必须使用不同文件。")
                source.backup(options.backup)
                backup_saved = True
            save_as(Document(migration.project), target)
    except (OSError, ValueError) as exc:
        return _error(exc, options.json, backup_saved=backup_saved)
    _output({"ok": True, "saved": bool(options.output), "backup_saved": backup_saved,
             **migration.summary()}, options.json)
    return 0


def main(argv: Sequence[str] | None = None, *, installer=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="vvpulse", description="VVPulse Studio")
    parser.add_argument("--version", action="version", version=f"VVPulse {__version__}")
    commands = parser.add_subparsers(dest="command")
    studio = commands.add_parser("open", help="打开工作台，可省略 open", allow_abbrev=False)
    _open_options(studio)
    plugins = commands.add_parser("plugin", help="创建或检查 Python 插件", allow_abbrev=False)
    actions = plugins.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="仅列出可发现的入口元数据", allow_abbrev=False)
    new = actions.add_parser("new", help="创建含示例和测试的新目录", allow_abbrev=False)
    new.add_argument("id")
    new.add_argument("--directory", help="目标目录，默认使用插件 ID")
    check = actions.add_parser("check", help="默认仅检查入口元数据", allow_abbrev=False)
    check.add_argument("id")
    check.add_argument("--trust", action="store_true", help="信任并执行插件导入，检查接口与面板声明")
    for command, help_text in (("validate", "校验工程"), ("inspect", "输出设备图结构"),
                               ("manifest", "输出不含名称和配置的清单"), ("deps", "检查插件需求"),
                               ("migrate", "预览或另存 VVPhmi 工程结构")):
        sub = commands.add_parser(command, help=help_text, allow_abbrev=False)
        sub.add_argument("path", help="工程文件路径")
        sub.add_argument("--json", action="store_true", help="输出机器可读 JSON")
        if command in ("manifest", "migrate"):
            sub.add_argument("--output", help="写入新文件，默认只输出摘要")
        if command == "migrate":
            sub.add_argument("--keep-names", action="store_true", help="尝试保留名称，可能包含私密信息")
            sub.add_argument("--drop-units", action="store_true", help="移除全部单位")
            sub.add_argument("--backup", help="完整原件备份新路径，含未经脱敏的原始内容，请独立保管")
    if not args or args[0].partition("=")[0] == "--access" or (
            not args[0].startswith("-") and args[0] not in commands.choices):
        args.insert(0, "open")
    options = parser.parse_args(args)
    if options.command == "plugin":
        from .plugin_dev import run as plugin_command
        try:
            result = plugin_command(options)
        except (ValueError, OSError) as exc:
            return _error(exc, True)
        _output({"ok": True, **result}, True)
        return 0
    if options.command == "migrate":
        return _migrate(options)
    if options.command != "open":
        return _read(options)

    from .studio import run

    if options.access == "engineering" and installer is None:
        return run(options.path)
    return run(options.path, installer=installer, access=options.access)


if __name__ == "__main__":
    raise SystemExit(main())
