# December 1, 2026: hardest SQLite task after the snekql fixes

The updated snekql package gave Terra **one additional on-time pass (0/3 → 1/3)**. Sol remained at **2/3 on time**; as in its earlier run, the third saved workspace met the full contract but its agent session timed out. The unchanged SQLAlchemy control stayed at **3/3 for both models**, counting Core DML as valid.

## Setup

This repeats the [bounded-working-set allocation ledger](../../agent_eval/assets/allocation_skew.md) used for the [Terra baseline](../2026-12-01-agent-hard/skew/) and [Sol baseline](../2026-12-01-agent-sol/skew/). We changed the installed snekql wheel to one built from `main` at `42072a1`. The wheel includes the runnable quickstart (#619), empty-safe collection membership (#620), and actionable model and predicate errors (#621). See [package identities and hashes](stage-summary.json); both wheels report version 0.9.0. The installed SQLAlchemy packages and docs matched the previous stage, as did the locked constraints, Python, SQLite, and Pi versions.

The 12 prompts were byte-identical to their respective baselines, with no new hint directing agents to the quickstart. The grader source, pair order, three fresh attempts per stack, low thinking, and the 240-second cap were unchanged. The runs used three pairs in parallel, with arms within each pair run serially; the Terra campaign ran before Sol. SQLAlchemy Core operations were allowed in scoring, not required. The historical instructions were not rewritten to advertise this. We did not run the separately planned docs-only experiment.

## Before → after

| Model / assigned stack | On-time passes | Saved-workspace passes | Pi-estimated USD | Total tokens | Median elapsed per trial |
| --- | ---: | ---: | ---: | ---: | ---: |
| Terra / snekql | 0/3 → 1/3 | 0/3 → 1/3 | $0.1189874 → $0.0868640 | 234,657 → 193,236 | 47.11 → 53.36 s |
| Terra / SQLAlchemy | 3/3 → 3/3 | 3/3 → 3/3 | $0.0954990 → $0.0867218 | 89,039 → 79,717 | 93.81 → 81.79 s |
| Sol / snekql | 2/3 → 2/3 | 3/3 → 3/3 | ≥$0.5998396 → ≥$0.5985920 | ≥956,867 → ≥771,780 | 239.56 → 233.60 s |
| Sol / SQLAlchemy | 3/3 → 3/3 | 3/3 → 3/3 | $0.3806112 → $0.3178388 | 241,544 → 159,785 | 206.86 → 151.22 s |

An on-time pass requires a submitted attempt with all 11 groups passing. A saved-workspace pass only requires that the saved code passed all groups; it can include a timeout. Budget and elapsed time measure the agent, not application runtime. Pi costs and tokens for both Sol/snekql runs are lower bounds: in-flight usage from one capped session in each campaign may be missing. The rerun cost $0.1735858 for Terra and at least $0.9164308 for Sol, before review overhead.

- **Terra/snekql:** The passing attempt took 152.15 seconds, consulted the quickstart, and used `in_values()` for bounded working-set queries including an empty hold-key collection. This is the same input shape that caused a baseline failure. The other attempts stopped at 53.36 and 9.85 seconds with `apply_batch()` and `initialize()` still unimplemented respectively. Lower total spend here does not prove a faster route to a working solution.
- **Sol/snekql:** All three submissions referenced the quickstart in tool commands and used `in_values()` in the saved app. Two finished and passed, at 216.86 and 233.60 seconds. The third hit the session cap but passed all 11 checks when graded afterward, as did its baseline counterpart. Median time among only the two on-time passes was 230.87 seconds before and 225.23 after. Completed bash calls fell from 46 to 40 and failed calls from 13 to 11; neither measures how many independent defects were fixed.
- **Unchanged control:** SQLAlchemy sped up for both models without an installed-package change. Provider load, caching, and ordinary trial variation remain plausible explanations for timing and cost changes. The runs support a concrete example of the new API being used successfully, not a causal estimate for any individual fix or a general library ranking.

GPT-6.2 Astra independently reconciled the trial records against Pi usage, verified the matched prompts and grading setup, and found no disallowed persistence bypass in the submissions. Its review used 183,115 tokens and an estimated $0.4489584, not included in the rerun costs.

## Evidence and reproduction

Each model directory contains the manifest, all six individual grades and tool-activity summaries, and sanitized Pi usage events. Run `sha256sum -c SHA256SUMS` inside either `terra/` or `sol/`. The private raw transcripts and workspaces are not published. Both evaluator reference solutions passed all 11 groups on the new stage, and both deliberate full-tenant-loading controls failed only the working-set group.

Use the [runner instructions](../../agent_eval/README.md) at the recorded runner revision, with the snekql wheel built separately from the package source revision in `stage-summary.json`. Run `--suite greenfield-skew --seed 617 --replicates 3 --jobs 3` with `--model openai/gpt-6.1-terra` and `--model openai/gpt-6.2-sol` in separate output directories.
