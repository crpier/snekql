"""Compare the two dispatch applications against the same public workload."""

import asyncio

from .contract import Application
from .grade import grade


def main() -> int:
    # The framework and its controls can be imported without either application.
    from . import snekql_app, sqlalchemy_app  # noqa: PLC0415

    apps: tuple[tuple[str, Application], ...] = (
        ("snekql_app", snekql_app),
        ("sqlalchemy_app", sqlalchemy_app),
    )
    failed = False
    for name, app in apps:
        for case in asyncio.run(grade(app)):
            if case.failure is None:
                print(f"{name}: PASS {case.name}")
            else:
                failed = True
                print(f"{name}: FAIL {case.name} — {case.failure}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
