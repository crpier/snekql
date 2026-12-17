"""Capture source-derived cases on a trusted disposable fixture, never by importing the app."""

from dataclasses import astuple
from typing import TYPE_CHECKING

from research.candidate_lab_643.core import Read, Row
from research.candidate_lab_643.preflight import (
    Catalog,
    Finding,
    FixtureProbe,
    Prepared,
)
from research.candidate_lab_643.source_check import (
    FORMAT,
    OUTCOMES,
    analyze,
    digest,
    is_digest,
)

if TYPE_CHECKING:
    from pathlib import Path


def migration_revision(migrations: dict[str, str]) -> str:
    """Hash the labelled migration texts in application order."""
    return digest(tuple(migrations.items()))


def _outcome(observed: Prepared | Finding) -> str:
    if isinstance(observed, Prepared):
        return "native.prepared"
    if observed.kind == "invalid" and observed.location in OUTCOMES:
        return observed.location
    return (
        "binding.marker"
        if observed.location == "binding.marker"
        else "native.unverified"
    )


async def capture_snapshot(
    source: Path,
    function: str,
    probe: FixtureProbe,
    revision: str,
) -> dict[str, object]:
    """Caller attests that its private, quiescent fixture is at this migration digest."""
    if not is_digest(revision):
        msg = "Supply the independently computed fixture migration digest."
        raise ValueError(msg)
    plan = analyze(source, function, probe.dialect)
    catalog = await probe.catalog()
    if not isinstance(catalog, Catalog) or not catalog.columns:
        msg = "Capture requires sampled catalog facts from the disposable fixture."
        raise ValueError(msg)
    results: list[dict[str, str]] = []
    for case in plan.cases:
        read: Read[Row] = Read(probe.dialect, case.sql, case.params, lambda row: row)
        observed = await probe.check(read)
        if isinstance(observed, Prepared) and observed.catalog != catalog:
            msg = "Catalog changed during capture; reset the fixture and retry."
            raise ValueError(msg)
        results.append({"dispatch": case.fingerprint(), "code": _outcome(observed)})
    if await probe.catalog() != catalog:
        msg = "Catalog changed during capture; reset the fixture and retry."
        raise ValueError(msg)
    return {
        "format": FORMAT,
        "source": plan.source,
        "revision": revision,
        "method": probe.method,
        "backend": probe.dialect.name.lower(),
        "versions": probe.versions,
        "catalog": digest(astuple(catalog)),
        "cases": results,
    }
