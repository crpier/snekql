"""Staging and Linux tool isolation; the Pi process itself keeps host authentication."""

import json
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).parent
ASSETS = PACKAGE / "assets"
ROOT = PACKAGE.parent.parent
STACKS = ("snekql", "sqlalchemy")
TASKS = ("reservations", "order_feed")
QUICKSTART_PATH = "/quickstart.md"
_SANDBOX_TMP = "/tmp"  # noqa: S108 - fresh private tmpfs inside bwrap


def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    return subprocess.run(command, check=True, **kwargs)  # noqa: S603


def stage(target: Path, sqlalchemy_docs: Path) -> None:
    if not (sqlalchemy_docs / "orm/extensions/asyncio.rst").is_file():
        message = "Point --sqlalchemy-docs at the pinned SQLAlchemy source release's doc/build directory"
        raise ValueError(message)
    target.mkdir()
    wheels = target / "wheels"
    run(["uv", "build", "--wheel", "--out-dir", str(wheels)], cwd=ROOT)
    constraints = target / "constraints.txt"
    with constraints.open("w") as stream:
        run(
            [
                "uv",
                "export",
                "--locked",
                "--format",
                "requirements-txt",
                "--no-hashes",
                "--no-emit-project",
            ],
            cwd=ROOT,
            stdout=stream,
        )
    [wheel] = wheels.glob("*.whl")
    for stack, dependency in (
        ("sqlalchemy", "sqlalchemy[asyncio]"),
        ("snekql", f"{wheel}[aiosqlite]"),
    ):
        run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                str(target / stack),
                "-c",
                str(constraints),
                dependency,
                "aiosqlite",
                "pydantic",
            ]
        )
    shutil.copytree(sqlalchemy_docs, target / "sqlalchemy-docs")


@dataclass(frozen=True)
class Sandbox:
    target: Path
    stack: str
    workspace: Path
    quickstart: Path | None = None
    strict_export: bool = False

    @property
    def docs(self) -> Path:
        if self.stack == "snekql":
            return self.target / "snekql" / "snekql" / "docs"
        return self.target / "sqlalchemy-docs"

    def command(self, *command: str, data: Path | None = None) -> list[str]:
        mounts = ["--ro-bind", "/usr", "/usr"]
        for path in ("/bin", "/lib", "/lib64", "/sbin"):
            if Path(path).exists():
                mounts += ["--ro-bind", path, path]
        args = [
            "bwrap",
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            *mounts,
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            _SANDBOX_TMP,
            "--ro-bind",
            sys.base_prefix,
            "/python",
            "--ro-bind",
            str(self.target / self.stack),
            "/packages",
            "--ro-bind",
            str(self.docs),
            "/docs",
            "--setenv",
            "PATH",
            "/python/bin:/usr/bin:/bin",
            "--setenv",
            "HOME",
            _SANDBOX_TMP,
            "--setenv",
            "PYTHONPATH",
            "/packages",
            "--setenv",
            "PYTHONDONTWRITEBYTECODE",
            "1",
        ]
        if self.strict_export:
            for source, name in (
                ("export_contract.py.txt", "export_contract.py"),
                ("export-validation.md", "validation.md"),
                ("export-ty.toml", "ty.toml"),
            ):
                args += ["--ro-bind", str(ASSETS / source), f"/export-contract/{name}"]
            args += [
                "--ro-bind",
                str(Path(sys.executable).with_name("ty")),
                "/bench-tools/ty",
                "--setenv",
                "PATH",
                "/bench-tools:/python/bin:/usr/bin:/bin",
                "--setenv",
                "PYTHONPATH",
                "/packages:/export-contract",
                "--setenv",
                "PYTHON_CONTEXT_AWARE_WARNINGS",
                "1",
            ]
        if data is None:
            args += ["--bind", str(self.workspace), "/work"]
            if self.quickstart is not None:
                args += ["--ro-bind", str(self.quickstart), QUICKSTART_PATH]
        else:
            args += [
                "--ro-bind",
                str(self.workspace),
                "/work",
                "--bind",
                str(data),
                "/data",
                "--ro-bind",
                str(ASSETS / "driver.py.txt"),
                "/driver.py",
            ]
        return [*args, "--chdir", "/work", "--", *command]


def stage_workspace(workspace: Path, task: str, stack: str) -> str:
    workspace.mkdir()
    schemas = {
        "order_feed": "schema.sql",
        "hold_maintenance": "hold_maintenance_schema.sql",
    }
    source = f"{task}-{stack}.py.txt" if task in schemas else f"{task}.py.txt"
    shutil.copyfile(ASSETS / source, workspace / "app.py")
    shutil.copyfile(ASSETS / f"smoke-{task}.py.txt", workspace / "smoke.py")
    if task in schemas:
        shutil.copyfile(ASSETS / schemas[task], workspace / "schema.sql")
    name = (
        "snekql"
        if stack == "snekql"
        else "SQLAlchemy ORM (async mapped models and AsyncSession)"
    )
    readme = (
        f"Assigned persistence stack: **{name}**.\n\n"
        + (ASSETS / f"connect-{stack}.txt").read_text()
    )
    (workspace / "STARTER.md").write_text(readme)
    return (
        ASSETS / f"{task}.md"
    ).read_text() + f"\nYour assigned stack is {name}. See STARTER.md.\n"


def _pi_config(pi_files: Path, credentials: Path) -> list[str]:
    pi_files.mkdir(mode=0o700)
    for name in ("auth.json", "models.json", "models-store.json"):
        source = credentials / name
        if source.is_file():
            (pi_files / name).symlink_to(source)
    return [
        "pi",
        "--agent-dir",
        str(pi_files),
        "--mode",
        "json",
        "--no-session",
        "--no-mcp",
        "--no-context-files",
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-approve",
    ]


def isolated_pi(sandbox: Sandbox, pi_files: Path, credentials: Path) -> list[str]:
    command = _pi_config(pi_files, credentials)
    # These are host-only: the only model tool invokes the bwrap wrapper below.
    shell = pi_files / "sandbox-shell"
    shell.write_text(
        "#!/bin/sh\nexec " + shlex.join(sandbox.command("/usr/bin/bash")) + ' "$@"\n'
    )
    shell.chmod(0o700)
    (pi_files / "settings.json").write_text(
        json.dumps({"shellPath": str(shell), "retry": {"enabled": False}})
    )
    return [*command, "--tools", "bash"]


def review_pi(pi_files: Path, credentials: Path) -> list[str]:
    command = _pi_config(pi_files, credentials)
    (pi_files / "settings.json").write_text(json.dumps({"retry": {"enabled": False}}))
    return [*command, "--no-tools"]
