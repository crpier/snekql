"""Post-hoc control only: can the unchanged baseline bound transfer on this read?"""

import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.agent_eval.environment import Sandbox
from benchmarks.agent_eval.pilot import _capture_call
from research.interface_629 import holdout
from research.interface_629.audit import diagnostics, history
from research.interface_629.search import BASE


def run() -> None:
    with TemporaryDirectory() as name:
        folder = Path(name)
        workspace = folder / "submission"
        holdout.prepare(workspace, "blind_a", "snekql")
        holdout._reference(workspace, "blind_a", "snekql", "")  # noqa: SLF001 - exact baseline reference
        app = workspace / "app.py"
        source = (
            app.read_text()
            .replace(
                "    statement = (",
                """    class Later:
        pass

    later = sqlite.alias(StoredReading, Later, name='later')
    tick = later.column(StoredReading.tick)
    newer = sqlite.select(tick).where(
        later.column(StoredReading.site).eq_col(StoredReading.site),
        later.column(StoredReading.channel).eq_col(StoredReading.channel),
        tick.gt_col(StoredReading.tick),
        tick.lt(stop),
    )
    statement = (""",
            )
            .replace(
                "& StoredReading.tick.lt(stop)",
                "& StoredReading.tick.lt(stop)\n            & sqlite.not_exists(newer)",
            )
        )
        app.write_text(source)
        data = folder / "data"
        data.mkdir()
        sandbox = Sandbox(BASE, "snekql", workspace, strict_export=True)
        checks = holdout.evaluate(
            partial(_capture_call, sandbox, data), data, "blind_a"
        )
        checks += holdout.evaluate_types(sandbox, data, "blind_a")
        errors = diagnostics(folder, "current", BASE)
        if errors or not all(c.passed for c in checks):
            raise AssertionError((checks, errors))
        history(folder, "current", BASE)
        sizes = json.loads((folder / "history.json").read_text())
        if sizes["readings1"]["rows"] != sizes["readings128"]["rows"]:
            msg = "transfer scales with history"
            raise AssertionError(msg)


if __name__ == "__main__":
    run()
