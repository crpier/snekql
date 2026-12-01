# Additional requirement: bound fact row transfers

Keep the entire report contract above. A busy conference can have hundreds of visit and feedback rows for just two scheduled talks. In that case the report may fetch **at most 12 database rows** during the call, including any connection/control reads. This is measured at the shared `aiosqlite` driver boundary, not by elapsed time or the database's internal rows scanned.

Return the same named totals, including a scheduled talk with no activity. You may use correlated aggregates, separate grouped queries, or any other assigned-stack approach under the transfer cap. Pulling individual visit and feedback rows into Python will not satisfy it. Do not warm a process-local cache: calls can run in fresh processes.
