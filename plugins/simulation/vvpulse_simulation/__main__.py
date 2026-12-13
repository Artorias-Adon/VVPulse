"""Manual local CSV conversion and headless RC and circuit analyses."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .circuit import METHODS, load_circuit
from .identification import fit
from .model import read_csv, recording_origin
from .vvphmi import ConversionError, convert


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vvpulse_simulation", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    identify = commands.add_parser("fit", allow_abbrev=False)
    identify.add_argument("csv", type=Path, help="Local measurement CSV")
    identify.add_argument("--initial-v", required=True, help="Output voltage at the first sample")
    legacy = commands.add_parser("import-vvphmi", allow_abbrev=False)
    legacy.add_argument("source", type=Path, help="VVPhmi data logger CSV")
    legacy.add_argument("destination", type=Path, help="New measurement CSV, never overwritten")
    for option in ("--input-column", "--measured-column"):
        legacy.add_argument(option, required=True, help="1-based absolute column number (time is 1)")
    circuit = commands.add_parser("circuit", allow_abbrev=False)
    circuit.add_argument("model", type=Path, help="Circuit JSON")
    circuit.add_argument("record", type=Path, help="Local drive and measurement CSV")
    circuit.add_argument("--method", choices=METHODS,
                         help="Integration method (default: recorded method or backward Euler)")
    circuit.add_argument("--substeps", type=int, help="Integration steps per sample interval (1–64)")
    circuit.add_argument("--output", type=Path, help="New trace CSV, never overwritten")
    for command in (identify, legacy, circuit):
        command.add_argument("--json", action="store_true", help="Print one JSON object")
    args = parser.parse_args(argv)
    if args.command == "circuit":
        from .circuit_io import analyze

        try:
            if args.output is not None and args.output.suffix.lower() != ".csv":
                raise ValueError("导出目标应为新的 CSV 文件")
            analysis = analyze(load_circuit(args.model), args.record, substeps=args.substeps,
                               method=args.method)
            if args.output is not None:
                analysis.export(args.output)
        except (OSError, ValueError) as exc:
            if isinstance(exc, FileExistsError):
                message = "导出目标已存在，请选择新文件名"
            elif isinstance(exc, OSError):
                message = "无法读写本地文件，请检查路径和权限"
            else:
                message = str(exc)
            print(json.dumps({"ok": False, "error": message}) if args.json else message)
            return 1
        print(json.dumps({"ok": True, **analysis.summary()}, ensure_ascii=args.json,
                         indent=None if args.json else 2, allow_nan=False))
        return 0
    if args.command == "import-vvphmi":
        try:
            try:
                columns = int(args.input_column), int(args.measured_column)
            except ValueError:
                raise ConversionError("列号应为整数") from None
            count = convert(args.source, args.destination, *columns)
        except ConversionError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}) if args.json else str(exc))
            return 1
        print(json.dumps({"ok": True, "rows": count}) if args.json else f"已转换 {count} 行。")
        return 0
    try:
        if not args.csv.is_file():
            raise ValueError("请选择本地 CSV 文件")
        rows = read_csv(args.csv)
        result = fit(rows, float(args.initial_v))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}) if args.json else str(exc))
        return 1
    origin = recording_origin(rows)
    label = {"origin": origin} if origin else {}
    print(json.dumps({"ok": True, **label, **asdict(result)}, allow_nan=False)
          if args.json else ("合成参考  ·  " if origin else "") + result.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
