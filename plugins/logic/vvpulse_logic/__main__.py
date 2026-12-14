"""Non-interactive logic operations, with no Qt imports or compiler invocation."""

import argparse
import json
import sys
from pathlib import Path

from .compiler import DISCRETE, Program, compile_graph, export_c99, read_json


def _series(program: Program, rows: object) -> list[dict[str, float]]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("多拍输入须为非空 JSON 数组，每项对应一拍的输入对象")
    # Large fan-out or very long output IDs can amplify a small input file.
    row_size = sum(len(json.dumps(key)) + 40 for key in program.outputs)
    if (len(rows) > 100_000 or len(rows) * program.slot_count > 10_000_000
            or len(rows) * row_size > 16 * 1024 * 1024):
        raise ValueError("多拍输入过大，请使用 Python 会话逐拍计算")
    session = program.new_session()
    result = []
    for index, values in enumerate(rows, 1):
        try:
            result.append(session.step(values))
        except ValueError as exc:
            raise ValueError(f"第 {index} 拍计算失败，{exc}") from exc
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vvpulse_logic")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run", "series", "export"):
        sub = commands.add_parser(name)
        sub.add_argument("graph", type=Path)
        if name in ("run", "series"):
            sub.add_argument("inputs", type=Path)
        if name == "export":
            sub.add_argument("destination", type=Path)
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        program = compile_graph(read_json(args.graph))
        result = {
            "ok": True, "schema": program.schema, "inputs": program.inputs,
            "outputs": program.outputs, "slots": program.slot_count,
        }
        if program.schema == DISCRETE:
            result.update(sample_ns=program.sample_ns, input_units=dict(program.input_units),
                          output_units=dict(program.output_units))
            if program.name is not None:
                result["name"] = program.name
        if args.command == "run":
            result["values"] = program.run(read_json(args.inputs))
        elif args.command == "series":
            result["values"] = _series(program, read_json(args.inputs))
        elif args.command == "export":
            export_c99(program, args.destination)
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
