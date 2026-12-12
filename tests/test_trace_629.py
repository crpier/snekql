"""A business-state snapshot cannot prove reads and writes shared a transaction."""

import sqlite3
from contextlib import closing

from snektest import assert_eq, test

from research.interface_629.trace import Timeline


@test(mark="fast")
def a_noop_write_can_establish_the_transaction_before_reading() -> None:
    timeline = Timeline()
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("CREATE TABLE staff(x); CREATE TABLE crew_members(x);")
        timeline.watch(conn)
        conn.execute("UPDATE crew_members SET x=x WHERE 0")
        conn.execute("SELECT x FROM staff").fetchall()
        conn.execute("INSERT INTO crew_members VALUES(1)")
        conn.commit()
    assert_eq(timeline.shared(), True)


@test(mark="fast")
def detect_unprotected_reads_even_if_the_write_commits() -> None:
    for begin, split, expected in (
        (False, False, False),
        (True, False, True),
        (True, True, False),
    ):
        timeline = Timeline()
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE staff(x); CREATE TABLE crew_members(x);")
            timeline.watch(conn)
            if begin:
                conn.execute("BEGIN")
            conn.execute("SELECT x FROM staff").fetchall()
            if split:
                conn.commit()
            conn.execute("INSERT INTO crew_members VALUES(1)")
            conn.commit()
        assert_eq(timeline.shared(), expected)
