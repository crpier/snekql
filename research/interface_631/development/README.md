# Private SQLite holdout (#629)

Import `research.interface_629.holdout`. `TASKS` lists the two opaque IDs. Give each submission only the prompt returned by `prepare`, the resulting workspace, and the assigned stack's `STARTER.md` and standard offline docs. Do not mount this package, reuse evaluation data, or surface grading details before selection. `prepare` does not supply or vary any stack guidance.

For grading, create a fresh data directory, construct `Sandbox` with the absolute pinned stage and `strict_export=True`, and bind the runtime client to `partial(pilot._capture_call, sandbox, data)`. Pass the bound client and data directory to `evaluate`; pass the same sandbox and data directory to `evaluate_types`. Only the latter invokes ty. The contract checks do not replace separate source review for allowed persistence APIs.

From the research checkout, run the no-model self-check:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -c 'from pathlib import Path; from research.interface_629.holdout import selfcheck; selfcheck(Path.cwd() / ".git/v2-stage")'
```

Self-check runs each pinned reference and each single-defect control independently on both stacks. It requires the exact expected failed-check set for each control, with every other check passing. Self-check temporary files are confined to this directory and cleaned up on exit.
