"""Prove the keys of deps.py against a real run.

deps.py gives each builder and each pass the set of names that it can read,
from the source alone. This script runs the checks and records what each one
does read: every function of a tracked file that it calls, and every
parameter that it takes from params.py. It fails if one of them is outside
the set. A key that is too wide costs time. A key that is too narrow serves a
stale result, and this is the run that finds it.

    python audit.py                 audit every pass, on the warm solid cache
    python audit.py --cold          also audit every builder, from an empty
                                    cache in a temporary directory
    python audit.py --only ir       audit one feature's passes

Every other argument goes to check.py. A warm run audits no builder, because
a builder that loads its blob runs no code. Run `--cold` after a change to
deps.py, and after a change to how a module reads its parameters.

The audit has one limit. A helper under functools.cache runs once for each
process, so only its first caller records what the helper reads. The key of
each later caller still holds the helper, because deps.py reads the source.
"""

import contextlib
import functools
import json
import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import deps  # noqa: E402

_SUBJECTS = []

PLUMBING = ("cache.py", "deps.py", "audit.py", os.path.join("checks", "verdicts.py"))
"""Files that keep and name results. They measure nothing, so a call into one
is not a reading of the model."""
"""The builders and the pass that are running now: (name, calls, parameters)."""

_OWNERS = {}
_REAL = {}


class _Params(types.ModuleType):
    """params.py, with each read given to every subject that is running."""

    def __init__(self, real):
        super().__init__("params")
        object.__setattr__(self, "_real", real)

    def __getattribute__(self, name):
        if _SUBJECTS and not name.startswith("__"):
            for subject in _SUBJECTS:
                subject[2].add(name)
        return getattr(object.__getattribute__(self, "_real"), name)


def _owner(code):
    """The deps node that holds this code object, or "" for untracked code."""
    filename = _REAL.get(code.co_filename)
    if filename is None:
        filename = _REAL[code.co_filename] = os.path.realpath(code.co_filename)
    graph = deps.graph()
    if filename not in graph.lines or code.co_name == "<module>":
        return ""
    if os.path.relpath(filename, HERE) in PLUMBING:
        return ""
    return graph.owner(filename, code.co_firstlineno) or f"?{filename}:{code.co_firstlineno}"


def _hook(frame, event, arg):
    if event != "call" or not _SUBJECTS:
        return
    code = frame.f_code
    name = _OWNERS.get(code)
    if name is None:
        name = _OWNERS[code] = _owner(code)
    if name:
        for subject in _SUBJECTS:
            subject[1].add(name)


@functools.cache
def _parameters():
    return frozenset(deps.Graph([HERE / "params.py"]).nodes)


@contextlib.contextmanager
def _subject(name):
    entry = (name, set(), set())
    _SUBJECTS.append(entry)
    try:
        yield
    finally:
        _SUBJECTS.pop()
        allowed = set(deps.closure(name))
        from checks import verdicts

        for runner in verdicts.RUNNER:
            allowed |= deps.closure(runner)
        outside = sorted((entry[1] | (entry[2] & _parameters())) - allowed)
        with open(os.environ["CASE_AUDIT_LOG"], "a") as log:
            log.write(
                json.dumps(
                    {
                        "subject": name,
                        "calls": len(entry[1]),
                        "parameters": len(entry[2] & _parameters()),
                        "allowed": len(allowed),
                        "outside": outside,
                    }
                )
                + "\n"
            )


def install():
    """Put the recorders in place. This must run before model/ is imported."""
    import params

    sys.modules["params"] = _Params(params)
    import cache

    plain = cache.solid

    def solid(builder):
        @functools.wraps(builder)
        def traced(*args, **kwargs):
            with _subject(builder.__name__):
                return builder(*args, **kwargs)

        return plain(traced)

    cache.solid = solid
    import checks.cli as cli

    run_pass = cli._run_pass

    def audited(feature, run, solids):
        with _subject(run.__name__):
            return run_pass(feature, run, solids)

    cli._run_pass = audited
    sys.setprofile(_hook)
    return cli


def main(argv):
    cold = "--cold" in argv
    argv = [arg for arg in argv if arg != "--cold"]
    with tempfile.TemporaryDirectory(prefix="case-audit-") as scratch:
        log = Path(scratch) / "audit.jsonl"
        log.touch()
        os.environ["CASE_AUDIT_LOG"] = str(log)
        if cold:
            os.environ["CASE_CACHE_DIR"] = str(Path(scratch) / "cache")
        cli = install()
        try:
            cli.main(["--recheck", "--json", str(Path(scratch) / "checks.json"), *argv])
        except SystemExit as stop:
            checks_failed = bool(stop.code)
        records = [json.loads(line) for line in log.read_text().splitlines()]
    bad = [record for record in records if record["outside"]]
    for record in bad:
        print(f"audit: {record['subject']} reads outside its key: {', '.join(record['outside'])}")
    print(
        f"audit: {len(records)} runs of {len({r['subject'] for r in records})} "
        f"builders and passes, {len(bad)} outside their keys"
    )
    widest = max(records, key=lambda r: r["calls"], default=None)
    if widest:
        print(
            f"audit: widest run {widest['subject']}, {widest['calls']} functions and "
            f"{widest['parameters']} parameters read, {widest['allowed']} names in its key"
        )
    sys.exit(1 if bad or checks_failed else 0)


if __name__ in ("__main__", "__mp_main__"):
    if __name__ == "__mp_main__":
        install()
    else:
        main(sys.argv[1:])
