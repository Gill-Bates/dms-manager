#!/usr/bin/env python3
#
# tools/export_contracts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Write the code-owned contract artifacts to .agents/contracts (not the hand-kept capability matrix)."""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The repository root is not on sys.path when the file is started as a script.
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="output tree; the artifacts always come from this repository's code"
    )
    parser.add_argument("--with-openapi", action="store_true", help="also write the OpenAPI document")
    args = parser.parse_args(argv)
    if args.root.resolve() != ROOT and (args.root / "app" / "contract_export.py").exists():
        parser.error(f"{args.root} holds its own project code, which this script does not use; run it from that tree")
    contract_export = importlib.import_module("app.contract_export")
    base = args.root / contract_export.CONTRACTS_DIR
    artifacts = dict(contract_export.generated_artifacts())
    if args.with_openapi:
        artifacts[contract_export.OPENAPI_PATH] = contract_export.openapi_document()
    for relative, data in artifacts.items():
        target = base / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contract_export.dumps(data), encoding="utf-8")
    print(f"wrote {len(artifacts)} contract artifacts to {base}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
