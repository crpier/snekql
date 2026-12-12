# December 1, 2026: SQLite coding-agent calibration

**The pilot saturated.** GPT-6.1 Terra passed all 12 attempts using its assigned stack. Every task × stack cell was 3/3: there is no evidence about which stack yields better correctness on harder work. Terra spent more Pi-estimated USD and more elapsed time with snekql in all six matched pairs in this sample. That is a useful diagnostic on these two tasks, not a general estimate of agent efficiency or a result for MariaDB or library migrations.

| Assigned stack | Strict passes | Total Pi-estimated USD | USD per strict pass | Total tokens | Median elapsed per attempt |
| --- | ---: | ---: | ---: | ---: | ---: |
| snekql | 6/6 | 0.0911056 | 0.0151843 | 148,832 | 30.71 s |
| async SQLAlchemy ORM | 6/6 | 0.0621664 | 0.0103611 | 46,116 | 20.73 s |

| Assigned stack | Input | Output | Cache read | Cache write | Reasoning (within output) |
| --- | ---: | ---: | ---: | ---: | ---: |
| snekql | 54,918 | 6,362 | 87,552 | 0 | 159 |
| async SQLAlchemy ORM | 37,193 | 4,955 | 3,968 | 0 | 53 |

Cache-read tokens account for most of the gap in Pi's total-token counter and cost less than uncached input. The observed Pi tariffs were $1 per million uncached input tokens, $5 per million output tokens, and $0.05 per million cache-read tokens. No cache writes were reported. The estimates use the event's `cost.total`, not a rate-card recomputation or invoice. All attempts submitted within 41 seconds of the 240-second cap. Three matched pairs could be in flight at a time; agent elapsed time includes model/tool latency, and shared scheduling and provider-side caching were not controlled. It is not application runtime.

## All attempts

Order below is the seeded schedule, not completion order. Group results are pass counts of five required behavioral groups. All submissions also passed the actual library-use review.

| Task | Pair | Assigned stack | Groups | Elapsed (s) | Pi-est. USD | Input | Output | Cache read | Total tokens |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| reservations | 1 | SQLAlchemy ORM | 5/5 | 28.95 | 0.0152160 | 9,241 | 1,195 | 0 | 10,436 |
| reservations | 1 | snekql | 5/5 | 40.23 | 0.0170692 | 8,396 | 1,558 | 17,664 | 27,618 |
| reservations | 3 | snekql | 5/5 | 39.46 | 0.0228296 | 14,442 | 1,474 | 20,352 | 36,268 |
| reservations | 3 | SQLAlchemy ORM | 5/5 | 26.85 | 0.0107342 | 4,653 | 1,206 | 1,024 | 6,883 |
| reservations | 2 | SQLAlchemy ORM | 5/5 | 29.62 | 0.0136782 | 7,382 | 1,249 | 1,024 | 9,655 |
| reservations | 2 | snekql | 5/5 | 35.66 | 0.0176168 | 9,877 | 1,379 | 16,896 | 28,152 |
| order feed | 2 | snekql | 5/5 | 25.76 | 0.0097186 | 5,931 | 650 | 10,752 | 17,333 |
| order feed | 2 | SQLAlchemy ORM | 5/5 | 12.24 | 0.0074320 | 5,347 | 417 | 0 | 5,764 |
| order feed | 1 | snekql | 5/5 | 21.73 | 0.0106414 | 6,602 | 685 | 12,288 | 19,575 |
| order feed | 1 | SQLAlchemy ORM | 5/5 | 13.12 | 0.0092350 | 7,045 | 438 | 0 | 7,483 |
| order feed | 3 | SQLAlchemy ORM | 5/5 | 14.60 | 0.0058710 | 3,525 | 450 | 1,920 | 5,895 |
| order feed | 3 | snekql | 5/5 | 20.87 | 0.0132300 | 9,670 | 616 | 9,600 | 19,886 |

## Validation and evidence

- Measurement revision: `04316b24b2a3d5e6025c9fd3958b6e61c2d306d0`. Pi 1.7.0, Terra at low thinking, CPython 3.15.0, SQLite 3.53.1, aiosqlite 0.22.1, snekql 0.9.0, SQLAlchemy 2.1.1. Both task contracts and the grader were frozen before the pilot. See the [reproduction protocol](../../agent_eval/README.md).
- [Manifest](manifest.json), [trial results](results.json), and [Pi usage-only records](pi-usage.jsonl). `pi-usage.jsonl` strips conversation text, tools and workspace paths. Each line identifies the authoritative event in a trial's raw log. The 52 assistant messages contained all reported model usage; there were no compaction or ancillary usage entries in the scored runs. Run `sha256sum -c SHA256SUMS` from this directory to verify those three evidence files. Complete transcripts and submissions were retained locally, not committed.
- The four references passed all groups; the four deliberate near-misses failed their intended groups. GPT-6.2 Astra reviewed the design, independently reconciled model usage and completion counts, and checked that all 12 submissions used the assigned library. Astra's three design/review sessions totaled **$0.9871808** and **376,996 tokens** in Pi, separate from the **$0.1532720** and **194,948 tokens** of the 12 scored Terra attempts. This excludes development sessions and an unscored participant sandbox smoke probe.
- Reservation concurrency calls used independent processes, but the grader did not prove that the transactions overlapped. A pass cannot certify every interleaving. The order-feed task did not grade query count or database runtime. No infrastructure errors or timeouts were observed.

Keep this result as a calibration baseline. The [next calibration design](../../agent_eval/follow-up.md) increases difficulty with synchronized contention, durable events, and legacy-preserving schema upgrades. MariaDB and both library-port directions are designed there, not measured here.
