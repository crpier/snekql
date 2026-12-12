# December 1, 2026: GPT-6.2 Sol on the hardest SQLite greenfield task

GPT-6.2 Sol finished **5/6 attempts on time with all 11 groups passing**, versus **3/6** for GPT-6.1 Terra. Both models went 3/3 with SQLAlchemy; the difference was in the snekql arm. The sixth Sol workspace passed all 11 groups after Pi was stopped at the 240-second cap; it is not an on-time pass.

## Matched comparison

Three paired fresh sessions per model and stack used the [same task](../../agent_eval/assets/allocation_skew.md), byte-identical prompts, grader, stage, Pi 1.7.0, low thinking, and the same cap and schedule. The [Terra evidence](../2026-12-01-agent-hard/skew/) was recorded before this rerun. The revision changed only in documentation and archived results. This comparison permits SQLAlchemy Core operations within SQLAlchemy submissions; they do not disqualify an on-time behavioral pass on either model. The older ORM-only audit remains a record of the original stricter scoring, not the result used here. Both models received the same original ORM-oriented instructions, not a new Core-permissive prompt.

| Model | Assigned stack | On-time passes | Pi-estimated USD | Total tokens | Median elapsed per trial |
| --- | --- | ---: | ---: | ---: | ---: |
| GPT-6.1 Terra | snekql | 0/3 | $0.1189874 | 234,657 | 47.11 s |
| GPT-6.2 Sol | snekql | 2/3 | ≥$0.5998396 | ≥956,867 | 239.56 s |
| GPT-6.1 Terra | SQLAlchemy | 3/3 | $0.0954990 | 89,039 | 93.81 s |
| GPT-6.2 Sol | SQLAlchemy | 3/3 | $0.3806112 | 241,544 | 206.86 s |

Sol ran for a summed 1,276.51 trial seconds and at least $0.9804508 in estimated usage, compared with 489.59 trial seconds and $0.2144864 for Terra. These are aggregate agent costs and elapsed durations, not application runtime or campaign wall-clock time; the two early Terra exits count toward its snekql median. The timed-out Sol attempt preserves completed usage events; tokens and costs for the interrupted request might be missing. The automated summary therefore reports full snekql spend as unknown rather than substituting the lower bound. Three replicates per cell are calibration evidence, not a general model or library ranking.

| Pair | Assigned stack | Groups | Outcome | Pi-estimated USD | Total tokens | Elapsed |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| 1 | snekql | 11/11 | Timeout | ≥$0.1808380 | ≥326,391 | 240.10 s |
| 1 | SQLAlchemy | 11/11 | Pass | $0.0962144 | 53,492 | 149.51 s |
| 2 | SQLAlchemy | 11/11 | Pass (includes Core-table updates) | $0.1693296 | 100,264 | 206.86 s |
| 2 | snekql | 11/11 | Pass | $0.2063572 | 305,549 | 239.56 s |
| 3 | snekql | 11/11 | Pass | $0.2126444 | 324,927 | 222.18 s |
| 3 | SQLAlchemy | 11/11 | Pass | $0.1150672 | 87,788 | 218.30 s |

GPT-6.2 Astra independently matched the Pi event totals to the six trial records, verified the prompts, and checked that ordinary persistence did not bypass the assigned libraries. Its review used 63,618 tokens and an estimated $0.1889824 separately from the benchmark trials.

## Reproduction

The frozen [manifest](skew/manifest.json), [trial results](skew/results.json), and [usage-only events](skew/pi-usage.jsonl) are covered by `skew/SHA256SUMS`. The runner's hard-coded model default was overridden in its process only; no grader or prompt was edited. Use the runner at the recorded revision with the [offline stage](../../agent_eval/README.md):

```sh
uv run --locked python -c 'from benchmarks.agent_eval import pilot; pilot.MODEL = "openai/gpt-6.2-sol"; pilot.main()' \
  run /path/to/stage /path/to/new-output --suite greenfield-skew --jobs 3
```
