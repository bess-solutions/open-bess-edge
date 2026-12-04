#!/usr/bin/env python3
"""Verifica compuertas de cobertura: >=93% global y >=95% por módulo en safety/, control/ y modbus/."""
from __future__ import annotations

import json
import sys
from pathlib import Path

CRITICAL_PACKAGES = ("safety/", "control/", "modbus/")
GLOBAL_MIN = 93.0
MODULE_MIN = 95.0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    cov_path = Path(args[0] if args else "coverage.json")
    if not cov_path.exists():
        print(f"ERROR: no existe el archivo de cobertura {cov_path}")
        return 2

    data = json.loads(cov_path.read_text(encoding="utf-8"))
    total_pct = float(data["totals"]["percent_covered"])
    failures: list[str] = []

    print(f"Cobertura global: {total_pct:.2f}% (mínimo requerido: {GLOBAL_MIN:.1f}%)")
    if total_pct < GLOBAL_MIN:
        failures.append(f"cobertura global {total_pct:.2f}% < {GLOBAL_MIN:.1f}%")

    matched = 0
    for raw_path, info in sorted(data.get("files", {}).items()):
        norm = raw_path.replace("\\", "/")
        if "open_bess_edge/" not in norm:
            continue
        rel = norm.split("open_bess_edge/", 1)[1]
        if not rel.startswith(CRITICAL_PACKAGES):
            continue
        summary = info.get("summary", {})
        stmts = int(summary.get("num_statements", 0))
        if stmts == 0:
            continue
        matched += 1
        pct = float(summary.get("percent_covered", 0.0))
        ok = pct >= MODULE_MIN
        print(f"{'OK   ' if ok else 'FALLA'} {rel}: {pct:.2f}% (mínimo {MODULE_MIN:.1f}%)")
        if not ok:
            failures.append(f"{rel}: {pct:.2f}% < {MODULE_MIN:.1f}%")

    if matched == 0:
        failures.append("no se encontraron módulos de safety/, control/ o modbus/ en coverage.json")

    if failures:
        print("\nFALLOS DE COBERTURA:")
        for item in failures:
            print(f" - {item}")
        return 1

    print(f"\nCOMPUERTA OK: {matched} módulos críticos >= {MODULE_MIN:.1f}% y global >= {GLOBAL_MIN:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
