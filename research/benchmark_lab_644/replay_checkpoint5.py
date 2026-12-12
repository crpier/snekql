"""Offline replay of the public row-contract diagnostics evidence."""

import argparse
import asyncio
import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import gettempdir

from .__main__ import _baseline
from .checkpoint5 import check_evidence, observe
from .pilot import Backend, open_lab


def _encode(value: object) -> dict[str, str]:
    if type(value) is Decimal:
        return {"python_type": "Decimal", "value": str(value)}
    msg = f"Unexpected Python value in fixture evidence: {type(value).__name__}"
    raise TypeError(msg)


async def _selfcheck(backend: Backend) -> bool:
    async with open_lab(backend, Path(gettempdir())) as lab:
        baseline = await _baseline(lab, backend)
        observations = await observe(lab, backend)
    grades = check_evidence(backend, observations)
    ok = all(not grade.findings for grade in grades)
    report = {
        "baseline": baseline,
        "ok": ok,
        "checks": [asdict(grade) for grade in grades],
        "observations": [
            {"case": case, "fixture": fixture, "binds": binds, **asdict(observation)}
            for (case, fixture, binds), observation in observations.items()
        ],
    }
    print(json.dumps(report, indent=2, default=_encode))
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", required=True, choices=("sqlite", "mariadb"))
    args = parser.parse_args()
    return 0 if asyncio.run(_selfcheck(args.backend)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
