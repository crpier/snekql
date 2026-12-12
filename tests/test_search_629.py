"""Research spending and allocation controls; never invoke a provider."""

from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, assert_raises, test

from research.interface_629 import search


@test(mark="medium")
def accounting_survives_phase_boundaries_and_stops_on_damage() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        assert_eq(search.remaining(root), 50.0)
        first = root / "development"
        first.mkdir()
        (first / "manifest.json").write_text("{}")
        trial = first / "a"
        trial.mkdir()
        with assert_raises(ValueError):
            search.remaining(root)
        report = trial / "trial.json"
        report.write_text(
            '{"status":"timeout","usage":{"complete":false,"cost_usd":{"total":1.25}}}'
        )
        assert_eq(search.remaining(root), 44.75)
        for price in ("null", "-1", "NaN", "0"):
            report.write_text(
                '{"status":"submitted","usage":{"complete":true,"cost_usd":{"total":'
                + price
                + "}}}"
            )
            with assert_raises(ValueError):
                search.remaining(root)


@test(mark="fast")
def screen_rotates_the_first_arm_and_uses_fresh_slots() -> None:
    slots = search.schedule(("a", "b"), 3)
    assert_eq(len(slots), 18)
    assert_eq(len(set(slots)), 18)
    for key in ("a", "b"):
        subset = [arm for task, _, arm in slots if task == key]
        for i in range(3):
            assert_eq(set(subset[i::3]), set(search.ARMS))
