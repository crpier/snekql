"""Run the branch library benchmark for its two built-in applications."""

import argparse
import asyncio
from textwrap import indent

from benchmarks.evolution import snekql_app, sqlalchemy_app
from benchmarks.evolution.contract import Application
from benchmarks.evolution.grade import grade

_APPLICATIONS: tuple[tuple[str, Application], ...] = (
    ("snekql_app", snekql_app),
    ("sqlalchemy_app", sqlalchemy_app),
)


async def _compare() -> int:
    failed = False
    for name, app in _APPLICATIONS:
        print(name)
        for result in await grade(app):
            if result.failure is None:
                print(f"  PASS {result.stage}")
            else:
                failed = True
                print(f"  FAIL {result.stage}")
                print(indent(result.failure, "    "))
    return int(failed)


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    return asyncio.run(_compare())


if __name__ == "__main__":
    raise SystemExit(main())
