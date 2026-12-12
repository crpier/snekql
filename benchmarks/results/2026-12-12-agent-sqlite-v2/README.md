# SQLite agent calibration, December 12, 2026

**Most submitted solutions worked. The main difference on the tasks both stacks solved was how much context the agent used.** This is a small calibration of the [redesigned API](../../agent_eval/sqlite-v2.md), not a library ranking. Four provider overloads prevented a usable Sol comparison. Do not pool these results with December 1.

## What ran

We froze the [protocol](../../agent_eval/sqlite-v2.md) at `4ed407b4868bd6b8d23c99510f21bdf12388f842`. Both targets used async library APIs; SQLAlchemy Core and ORM were allowed. The installed snekql wheel was staged from `f6248a477048f99374b13d2c001e63dc67f85356` (the package and bundled guides were unchanged by the evaluator commit). SQLAlchemy was 2.1.1. All 12 references passed and all 54 controls failed their specified checks on the frozen stage. See [manifest](manifest.json) and [offline checks](selfcheck.log).

| Model | Planned | Started | Submitted | Automated contract passes | Provider errors | Interrupted | Recorded Pi USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Terra | 32 | 32 | 31 | 28 | 0 | 1 | ≥0.5155338 |
| Sol | 32 | 8 | 3 | 3 | 4 | 1 | ≥0.2823956 |

**40 started; 34 submitted.** No submitted attempt failed just the consumer typing checks. The two `budget_stop` statuses mean the shared guard stopped an in-progress neighbor after a provider failure, not that $25 was spent. They are not timeouts. One has no priced event; the other has partial usage. Total recorded Pi estimate **$0.7979294**, not an invoice. No full spend or aggregate cost per success can be inferred. Even adding the two $4 allowances for unreported calls leaves the estimate well below the authorized cap. No model-based grading calls were made.

The initial execution used three parallel blocks. After inspecting provider errors, we continued **only unstarted** slots, first with [two workers](continuation.json), then [Terra first](continuation-2.json), then [Sol serially](continuation-3.json). The latter two continuations stopped queuing on an infrastructure error with known usage but let an already running neighbor finish. Each continuation deducted prior estimates and outstanding allowances. Prompts, inputs, grades, time limit and pair order stayed frozen; actual overlap changed. Sol returned “Our servers are currently overloaded” even serially. [24 Sol slots](unstarted.json) were left unstarted, not counted as failures. No trial was retried. There are **no fully submitted Sol pairs**. A new `calibrate --execute` starts a new campaign, not a continuation.

## Terra outcomes

Cells count frozen on-time contract passes / **submitted** attempts. Each was scheduled twice per target. Both targets passed every submitted dispatch, settlement and maintenance task. Treat those cells as ceiling candidates, not proof of equivalence.

| Work order | snekql | SQLAlchemy | What the comparison can tell us |
| --- | ---: | ---: | --- |
| Bounded allocation ledger | 0/1 | 2/2 | One snekql attempt was interrupted. The other passed 9/11 groups but needed 23 and 24 SQLite dispatches against a cap of 22. |
| Settlement export | 2/2 | 2/2 | Includes late invalid rows, signed exact balances, incremental reads, safe errors and typed callers. |
| Legacy dispatch | 2/2 | 2/2 | Missing, SQL NULL and malformed JSON cases were handled correctly. |
| Dispatch with introduction | 2/2 | 2/2 | No observed change in correctness. |
| Guarded expiration | 2/2 | 2/2 | Full durable state agreed with the receipt. |
| Preview on human starter | 2/2 | 2/2 | Legacy behavior and transfer bound held. |
| Preview on predecessor code | 2/2 | 2/2 | Each fresh session received the prior submission's code, not its conversation. |
| Port **to** named target | 2/2 | 0/2 | The two apparent failures were a grader problem; see below. |

For the **12 matched Terra pairs where both passed**, across settlement, dispatch and maintenance only, snekql work recorded $0.1990994 and SQLAlchemy $0.1055178. SQLAlchemy cost less in 11 pairs. The biggest token differences were input and cache reads, not generated output:

| Target | Ordinary input | Cache read | Cache write | Output | Median elapsed per success |
| --- | ---: | ---: | ---: | ---: | ---: |
| snekql | 132,148 | 323,328 | 0 | 10,157 | 22.0 s |
| SQLAlchemy | 60,607 | 34,816 | 0 | 8,634 | 18.2 s |

These are **conditional** costs, not the cost per pass across all attempts. They exclude the ledger and both migration directions. See the per-cell `estimated_usd_per_contract_pass` fields in the [Terra results](terra/results.json); those charge all attempts and remain null where incomplete or undefined. Reasoning tokens are already part of output. Wall time includes agent testing but not private grading. Caching, library familiarity, host load, provider availability and tiny sample sizes limit interpretation.

All four guided dispatch sessions issued a tool command mentioning `/quickstart.md`. Commands mentioning `/docs` fell from four to two across the two snekql runs per condition; they were zero for SQLAlchemy in both conditions. This did not translate into a clear cost improvement: standard versus guided totals were $0.0312718 versus $0.0318636 for snekql and $0.0147674 versus $0.0155820 for SQLAlchemy. These observations do not establish why agents looked things up. The two snekql predecessor applications were byte-identical, so chained results do not cover much variation in starter quality.

## A false negative in both ports to SQLAlchemy

Both Terra submissions used `INSERT ... ON CONFLICT DO NOTHING` when replaying a reservation. The grader compared the entire database including SQLite's private `sqlite_sequence`. The only difference was the receipt counter advancing **97 → 98**. All existing IDs, stock, receipts, pending events, schema and other application data were unchanged. The [work order](../../agent_eval/assets/library_port.md) requires idempotence, not gapless future IDs. Do not interpret the frozen floor flag as a library failure.

A [separate offline replay](port-recheck.json) at `5d17754f314ff740951bc5e57c9d8965fe384829` accepts receipt sequence gaps, checks unchanged business rows and outbox sequence, verifies the state after each conflict, and requires a subsequent real write. **All five submitted ports passed** that check; the bad stock-debit, split-transaction and filter controls still failed. There were no new agent attempts or changes to the original scores. Use the frozen revision for exact calibration reproduction, not the newer port grader.

## Evidence and limits

- [Terra trials](terra/results.json), [usage](terra/pi-usage.jsonl), [submitted Python](terra/submissions.json)
- [Sol trials](sol/results.json), [usage](sol/pi-usage.jsonl), [submitted Python](sol/submissions.json)
- [Frozen schedule and hashes](manifest.json), [checksums](SHA256SUMS). Verify with `sha256sum -c SHA256SUMS` inside this directory.

The JSON source bundles contain saved Python files other than the supplied smoke script, keyed by attempt ID. Treat them as untrusted examples, not library code. Usage exports keep accounting fields, settlement and overload status only. Raw transcripts, credentials, work directories and databases are not published. We checked source imports and inspected possible persistence bypasses separately from the automated score. The observed `sqlite3` uses were a constraint constant and test setup, not an application substitute. Raw catalog reads and ledger transaction control were allowed. This was not a blinded source grade or a general security audit. Consumer checks exercise the advertised public types, not every line inside a submission.

Before expanding, address the ledger's dispatch overhead and test whether cheaper information lookup helps on genuinely unfamiliar tasks. Do not use the incomplete Sol sample to claim a model difference or commission a larger run from these scores alone.
