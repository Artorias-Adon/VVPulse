"""Manual local CSV conversion and headless RC identification."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .identification import fit
from .model import read_csv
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
    for command in (identify, legacy):
        command.add_argument("--json", action="store_true", help="Print one JSON object")
    args = parser.parse_args(argv)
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
        result = fit(read_csv(args.csv), float(args.initial_v))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}) if args.json else str(exc))
        return 1
    print(json.dumps({"ok": True, **asdict(result)}, allow_nan=False)
          if args.json else result.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
