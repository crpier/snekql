"""Equal transfer need not mean equal work inside SQLite."""

import sqlite3
from contextlib import closing

from snektest import assert_eq, test

from research.interface_631.work import Work


@test(mark="fast")
def detect_repeated_aggregation_with_the_same_result() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE germination_trials (k INTEGER, n INTEGER);
            WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<3000)
            INSERT INTO germination_trials SELECT i%3, i FROM seq;
        """)
        single = Work()
        single.watch(db)
        once = db.execute(
            "SELECT k, count(*), sum(n) FROM germination_trials GROUP BY k ORDER BY k"
        ).fetchall()
        repeated = Work()
        repeated.watch(db)
        twice = db.execute("""
            WITH a AS (SELECT k, count(*) c FROM germination_trials GROUP BY k),
                 b AS (SELECT k, sum(n) s FROM germination_trials GROUP BY k)
            SELECT k, c, s FROM a JOIN b USING (k) ORDER BY k
        """).fetchall()
        assert_eq(once, twice)
        assert_eq(single.groups, 1)
        assert_eq(repeated.groups, 2)
        assert repeated.ticks > single.ticks > 0
