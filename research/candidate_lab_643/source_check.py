"""Offline checker for one explicitly selected, source-visible report factory."""

import argparse
import ast
import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from research.candidate_lab_643.core import Dialect

FORMAT = "candidate-lab-source-v1"
METHODS = {Dialect.SQLITE: "sqlite-explain", Dialect.MARIADB: "mariadb-prepare"}
_VERSION_LABELS = {
    Dialect.SQLITE: ("sqlite/", "aiosqlite/"),
    Dialect.MARIADB: ("mariadb/", "aiomysql/", "pymysql/"),
}
_LIMIT = 64 * 1024
_DIGEST_LENGTH = 2 * hashlib.sha256().digest_size


@dataclass(frozen=True)
class Site:
    filename: str
    line: int = 1
    column: int = 1

    def at(self, node: ast.stmt | ast.expr | ast.arg) -> Site:
        return Site(self.filename, node.lineno, node.col_offset + 1)


@dataclass(frozen=True)
class Diagnostic:
    filename: str
    line: int
    column: int
    kind: str
    code: str
    repair: str


def _diagnostic(site: Site, kind: str, code: str, repair: str) -> Diagnostic:
    return Diagnostic(site.filename, site.line, site.column, kind, code, repair)


class SourceRefusalError(Exception):
    def __init__(
        self, site: Site, code: str, repair: str, *, kind: str = "unsupported"
    ) -> None:
        self.diagnostic = _diagnostic(site, kind, code, repair)
        super().__init__(repair)


def digest(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def is_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == _DIGEST_LENGTH
        and set(value) <= set("0123456789abcdef")
    )


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        msg = "Expected a regular file."
        raise OSError(msg)
    with path.open("rb") as source:
        return source.read(_LIMIT + 1)


def _module(path: Path) -> tuple[list[ast.stmt], str]:
    site = Site(path.name)
    try:
        data = _read(path)
        if len(data) > _LIMIT:
            raise SourceRefusalError(
                site, "source.size", "Keep this source module under 64 KiB."
            )
        module = ast.parse(data.decode("utf-8"), filename=path.name)
    except (OSError, UnicodeError, RecursionError) as exc:
        raise SourceRefusalError(
            site, "source.input", "Use a readable, bounded UTF-8 module."
        ) from exc
    except SyntaxError as exc:
        raise SourceRefusalError(
            Site(path.name, exc.lineno or 1, exc.offset or 1),
            "source.syntax",
            "Fix Python syntax before checking SQL.",
            kind="invalid",
        ) from exc
    body = module.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    return body, hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Case:
    site: Site
    sql: str = field(repr=False)
    params: tuple[int, ...] = field(repr=False)

    def fingerprint(self) -> str:
        return digest((self.site.line, self.site.column, self.sql, self.params))


@dataclass(frozen=True)
class Plan:
    source: str
    cases: tuple[Case, ...]


def _template(
    site: Site, term: ast.expr, marker: str, sample: dict[str, int]
) -> tuple[str, tuple[int, ...]]:
    if not isinstance(term, ast.TemplateStr):
        raise SourceRefusalError(
            site.at(term),
            "source.expression",
            "Use a source-visible t-string, not a call or computed SQL.",
        )
    pieces: list[str] = []
    params: list[int] = []
    for node in term.values:
        match node:
            case ast.Constant(value=str(text)):
                pieces.append(text)
            case ast.Interpolation(
                value=ast.Name(id=name), conversion=-1, format_spec=None
            ) if name in sample:
                pieces.append(marker)
                params.append(sample[name])
            case _:
                raise SourceRefusalError(
                    site.at(node),
                    "source.hole",
                    "Bind a plain integer parameter name without formatting or computation.",
                )
    return "".join(pieces), tuple(params)


def _fragment(source: Path, declaration: ast.ImportFrom) -> tuple[str, str, str]:
    site = Site(source.name).at(declaration)
    module = declaration.module
    if (
        declaration.level != 1
        or module is None
        or not module.isascii()
        or not module.isidentifier()
        or len(declaration.names) != 1
        or declaration.names[0].asname is not None
    ):
        raise SourceRefusalError(
            site,
            "source.import",
            "Import one unaliased t-string constant from a sibling module.",
        )
    name = declaration.names[0].name
    path = source.with_name(module + ".py")
    if path == source or not name.isascii() or not name.isupper():
        raise SourceRefusalError(
            site,
            "source.import",
            "Use an uppercase constant in a separate sibling file.",
        )
    body, fingerprint = _module(path)
    match body:
        case [ast.Assign(targets=[ast.Name(id=target)], value=value)] if target == name:
            text, _ = _template(Site(path.name), value, "", {})
        case _:
            position = Site(path.name).at(body[0]) if body else Site(path.name)
            raise SourceRefusalError(
                position,
                "source.fragment",
                "Keep only the imported constant assignment in the fragment module.",
            )
    return name, text, fingerprint


def _parameters(site: Site, fn: ast.FunctionDef) -> tuple[dict[str, int], set[str]]:
    args = fn.args
    if (
        fn.decorator_list
        or fn.type_params
        or args.posonlyargs
        or args.kwonlyargs
        or args.defaults
        or args.vararg
        or args.kwarg
        or not isinstance(fn.returns, ast.Name)
        or fn.returns.id != "Template"
    ):
        raise SourceRefusalError(
            site.at(fn),
            "source.signature",
            "Use an undecorated factory with plain int/bool parameters and a Template return annotation.",
        )
    sample: dict[str, int] = {}
    flags: set[str] = set()
    for param in args.args:
        if param.arg in sample or param.arg in flags or param.arg == "__debug__":
            raise SourceRefusalError(
                site.at(param),
                "source.parameter",
                "Use distinct, assignable parameter names.",
            )
        match param.annotation:
            case ast.Name(id="int"):
                sample[param.arg] = len(sample) + 1
            case ast.Name(id="bool"):
                flags.add(param.arg)
            case _:
                raise SourceRefusalError(
                    site.at(param),
                    "source.parameter",
                    "Annotate each parameter as int or bool.",
                )
    return sample, flags


def _branches(
    site: Site, fn: ast.FunctionDef, flags: set[str]
) -> tuple[ast.Return, ...]:
    match fn.body:
        case [ast.Return(value=value) as done] if value is not None:
            return (done,)
        case [
            ast.If(
                test=ast.Name(id=flag), body=[ast.Return(value=yes) as left], orelse=[]
            ),
            ast.Return(value=no) as right,
        ] if flag in flags and yes is not None and no is not None:
            return left, right
        case _:
            raise SourceRefusalError(
                site.at(fn.body[0]),
                "source.control_flow",
                "Use one return, or one if on a bool parameter that returns early followed by a fallback return.",
            )


def _lower(
    site: Site,
    done: ast.Return,
    dialect: Dialect,
    sample: dict[str, int],
    fragment: tuple[str, str, str] | None,
) -> Case:
    term = done.value
    prefix = ""
    if isinstance(term, ast.BinOp) and isinstance(term.op, ast.Add):
        if (
            fragment is None
            or not isinstance(term.left, ast.Name)
            or term.left.id != fragment[0]
        ):
            raise SourceRefusalError(
                site.at(term),
                "source.expression",
                "Only prepend the declared sibling fragment to a t-string.",
            )
        prefix = fragment[1]
        term = term.right
    assert term is not None  # noqa: S101 - only nonempty returns are admitted by _branches
    text, params = _template(site, term, dialect.marker, sample)
    return Case(site.at(term), prefix + text, params)


def analyze(source: Path, function: str, dialect: Dialect) -> Plan:
    """Derive cases from UTF-8 source only; filenames in output are basenames."""
    site = Site(source.name)
    body, fingerprint = _module(source)
    match body:
        case [
            ast.ImportFrom(
                module="string.templatelib",
                level=0,
                names=[ast.alias(name="Template", asname=None)],
            ),
            *rest,
        ]:
            pass
        case _:
            position = site.at(body[0]) if body else site
            raise SourceRefusalError(
                position,
                "source.module",
                "Start with only the Template import, optional fragment import, and selected factory.",
            )
    fragment = None
    if rest and isinstance(declaration := rest[0], ast.ImportFrom):
        fragment = _fragment(source, declaration)
        rest = rest[1:]
    match rest:
        case [ast.FunctionDef(name=name) as fn] if name == function and name not in {
            "__debug__",
            "Template",
        }:
            pass
        case _:
            position = site.at(rest[0]) if rest else site
            raise SourceRefusalError(
                position,
                "source.module",
                "Keep only the selected factory in this module; move other code out.",
            )
    sample, flags = _parameters(site, fn)
    if fragment is not None and fragment[0] in {*sample, *flags, "Template", fn.name}:
        raise SourceRefusalError(
            site.at(fn),
            "source.shadowing",
            "Give the fragment and factory distinct names that parameters do not shadow.",
        )
    cases = tuple(
        _lower(site, done, dialect, sample, fragment)
        for done in _branches(site, fn, flags)
    )
    return Plan(
        digest((source.name, fingerprint, function, fragment[2] if fragment else None)),
        cases,
    )


OUTCOMES = {
    "native.prepared": (
        "observed",
        "None for this snapshot case; keep runtime validation.",
    ),
    "native.name": (
        "invalid",
        "Check aliases and column/table names in this branch and its fragment against the fixture revision.",
    ),
    "native.syntax": (
        "invalid",
        "Review this branch and its fragment for the target dialect's SQL syntax.",
    ),
    "binding": (
        "invalid",
        "Check marker style and arity; use only t-string holes for bindings.",
    ),
    "binding.marker": (
        "unverified",
        "Use driver slots for parameters; leave literal question-mark text unverified.",
    ),
    "native.unverified": (
        "unverified",
        "Check preparation support and fixture policy; do not treat this case as checked.",
    ),
}


def _offline(
    source: Path, function: str, artifact: Path, dialect: Dialect, revision: str
) -> list[Diagnostic]:
    if not is_digest(revision):
        raise SourceRefusalError(
            Site(source.name),
            "snapshot.revision",
            "Supply the expected migration digest independently of the snapshot.",
            kind="unverified",
        )
    plan = analyze(source, function, dialect)
    site = plan.cases[0].site
    try:
        data = _read(artifact)
        evidence: object = json.loads(data) if len(data) <= _LIMIT else None
    except ValueError, RecursionError, OSError:
        evidence = None
    if not isinstance(evidence, dict):
        raise SourceRefusalError(
            site,
            "snapshot.input",
            "Capture a readable fixture snapshot first.",
            kind="unverified",
        )
    expected = {
        "format": FORMAT,
        "source": plan.source,
        "revision": revision,
        "method": METHODS[dialect],
        "backend": dialect.name.lower(),
    }
    if any(evidence.get(key) != value for key, value in expected.items()):
        raise SourceRefusalError(
            site,
            "snapshot.provenance",
            "Recapture on the requested backend and fixture revision for these source files.",
            kind="stale",
        )
    versions = evidence.get("versions")
    labels = _VERSION_LABELS[dialect]
    if (
        not isinstance(versions, list)
        or len(versions) != len(labels)
        or not all(
            isinstance(value, str)
            and value.startswith(label)
            and len(value) > len(label)
            for value, label in zip(versions, labels, strict=True)
        )
    ):
        raise SourceRefusalError(
            site,
            "snapshot.environment",
            "Recapture with fixture engine and driver versions recorded.",
            kind="unverified",
        )
    results = evidence.get("cases")
    if (
        not isinstance(results, list)
        or len(results) != len(plan.cases)
        or not is_digest(evidence.get("catalog"))
    ):
        raise SourceRefusalError(
            site,
            "snapshot.coverage",
            "Recapture all source-derived cases and sampled catalog facts.",
            kind="unverified",
        )
    diagnostics: list[Diagnostic] = []
    for case, result in zip(plan.cases, results, strict=True):
        if not isinstance(result, dict) or result.get("dispatch") != case.fingerprint():
            raise SourceRefusalError(
                case.site,
                "snapshot.dispatch",
                "Recapture the exact source-derived dispatches for this fixture.",
                kind="stale",
            )
        code = result.get("code")
        if not isinstance(code, str) or code not in OUTCOMES:
            raise SourceRefusalError(
                case.site,
                "snapshot.outcome",
                "Recapture with this checker's supported snapshot format.",
                kind="unverified",
            )
        kind, repair = OUTCOMES[code]
        diagnostics.append(_diagnostic(case.site, kind, code, repair))
    return diagnostics


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--function", required=True)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--backend", required=True, choices=("sqlite", "mariadb"))
    parser.add_argument(
        "--revision",
        required=True,
        help="expected SHA-256 from the intended migration manifest",
    )
    args = parser.parse_args()
    dialect = Dialect[args.backend.upper()]
    try:
        diagnostics = _offline(
            args.source, args.function, args.snapshot, dialect, args.revision
        )
    except SourceRefusalError as exc:
        diagnostics = [exc.diagnostic]
    print(json.dumps([asdict(diagnostic) for diagnostic in diagnostics]))
    return 0 if all(d.kind == "observed" for d in diagnostics) else 1


if __name__ == "__main__":
    raise SystemExit(main())
