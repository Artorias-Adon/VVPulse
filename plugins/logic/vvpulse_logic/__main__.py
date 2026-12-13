"""Non-interactive logic operations, with no Qt imports or compiler invocation."""

import argparse
import json
import sys
from pathlib import Path

from .compiler import SCHEMA, compile_graph, read_json


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vvpulse_logic")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run", "export"):
        sub = commands.add_parser(name)
        sub.add_argument("graph", type=Path)
        if name == "run":
            sub.add_argument("inputs", type=Path)
        if name == "export":
            sub.add_argument("destination", type=Path)
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        program = compile_graph(read_json(args.graph))
        result = {
            "ok": True, "schema": SCHEMA, "inputs": program.inputs,
            "outputs": program.outputs, "slots": program.slot_count,
        }
        if args.command == "run":
            result["values"] = program.run(read_json(args.inputs))
        elif args.command == "export":
            if args.destination.suffix.lower() != ".c":
                raise ValueError("请指定新的 .c 文件")
            source = program.c99()
            with args.destination.open("x", encoding="ascii", newline="\n") as stream:
                stream.write(source)
            result["file"] = str(args.destination)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=args.json, indent=None if args.json else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
