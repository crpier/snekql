from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, test

from benchmarks.agent_eval import hold_maintenance
from benchmarks.agent_eval.grade import Call, Result, sqlite_fixture


@test(mark="medium")
def right_receipt_does_not_hide_extra_expiration() -> None:
    def check_batch(*, release_extra: bool) -> bool:
        with TemporaryDirectory() as temp:
            data = Path(temp)

            def submission(db: str, *calls: Call) -> list[Result]:
                match calls:
                    case (("expire_holds", "West'Wing", 5, 2),):
                        receipt = [81, 5]
                        released = [*receipt, 24] if release_extra else receipt
                    case (("expire_holds", "West'Wing", 5, 10),):
                        released = receipt = [81, 5, 24]
                    case _:
                        return [{"error": "NotImplementedError"} for _ in calls]
                with sqlite_fixture(data, db) as con:
                    con.executemany(
                        "UPDATE holds SET state = 'released' WHERE site = ? AND hold_id = ?",
                        (("West'Wing", id_) for id_ in released),
                    )
                return [{"result": receipt}]

            checks = {
                check.name: check.passed
                for check in hold_maintenance.evaluate_maintenance(submission, data)
            }
        return checks["eligible_batch_and_receipt"]

    assert_eq(check_batch(release_extra=False), True)
    assert_eq(check_batch(release_extra=True), False)


@test(mark="medium")
def right_preview_does_not_hide_unbounded_row_transfer() -> None:
    def submission(_db: str, *calls: Call) -> list[Result]:
        if calls == (("__bench_sqlite_io__", "preview_expiration", "West'Wing", 5, 3),):
            return [
                {
                    "result": {
                        "hold_ids": [81, 5, 24],
                        "due_count": 1203,
                        "next_expiry": 6,
                    },
                    "io": {"rows": 1203},
                }
            ]
        return [{"error": "NotImplementedError"} for _ in calls]

    with TemporaryDirectory() as temp:
        checks = {
            check.name: check
            for check in hold_maintenance.evaluate(submission, Path(temp))
        }
    bounded = checks["bounded_preview_transfer"]
    assert_eq(bounded.passed, False)
    assert_eq("got 1203" in bounded.detail, True)
