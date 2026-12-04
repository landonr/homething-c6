"""Remember what each pass decided, so an unchanged pass is not run twice.

A verdict is a pure function of the solids the pass probes and of the code that
does the probing. deps.py finds both from the source: the key of a pass covers
every function and parameter that the pass can reach, in checks/ and in model/,
and so every builder of every solid that it reads. A run replays each pass
whose key did not move and runs the others. An edit to the ring insert
therefore runs the passes that can read the ring and replays the rest.

A stale verdict is worse than a stale solid. The next pass to probe a stale
solid usually trips over it. A stale verdict is the answer itself, and it reads
green while describing the case the model used to be. deps.py says why a key
cannot be too narrow, and audit.py proves it against a real run.

A pass that raised is never stored. A crash is as often the environment as the
geometry, a missing trimesh or an unlinked 3D model, and freezing one would
outlive the fix. Only a pass that ran to a verdict has decided anything.

`CASE_NO_CACHE=1` bypasses this with the solids. `--recheck` is the narrower
tool: it keeps the solids warm and runs every pass again, which is what to reach
for when a pass is wrong about something no key covers.
"""

import functools
import hashlib
import json
import os
import pickle
import uuid
from pathlib import Path

import cache
import deps

HERE = Path(__file__).resolve().parent
CASE = HERE.parent

STORED = ("feature", "name", "passed", "output", "elapsed", "problems")
"""The fields of a record that survive the trip. `crashed` is deliberately not
among them, because a record that carries it is never written."""

_FORCE = False


def force():
    """Run every pass again this run, and still store what they decide."""
    global _FORCE
    _FORCE = True


def reading():
    """True when a stored verdict may stand in for running the pass."""
    return cache.enabled() and not _FORCE


KEEP = 8
"""How many verdicts to keep for each pass, the live one included."""

RUNNER = ("_run_pass", "_report")
"""The functions in checks/cli.py that shape every record."""


@functools.cache
def pass_key(feature, name):
    """The key of one pass: what it can read, and how its record is made."""
    graph = deps.graph()
    function = f"_{name}" if f"_{name}" in graph.nodes else name
    digest = hashlib.sha256(deps.key(function).encode())
    for runner in RUNNER:
        digest.update(deps.key(runner).encode())
    return digest.hexdigest()[:16]


def _dir():
    return cache.CACHE / "verdicts"


def _path(feature, name):
    return _dir() / f"{feature}.{name}.{pass_key(feature, name)}.json"


def load(feature, name):
    """The stored record for this pass, or None if there is not a sound one."""
    if not reading():
        return None
    path = _path(feature, name)
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    if not all(field in record for field in STORED):
        return None
    cache._use(path)
    record["cached"] = True
    return record


def store(record):
    """Keep a verdict, unless the pass crashed rather than decided."""
    if not cache.enabled() or record.get("crashed"):
        return
    path = _path(record["feature"], record["name"])
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({field: record[field] for field in STORED}, indent=1)
    partial = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.partial")
    partial.write_bytes((payload + "\n").encode())
    partial.replace(path)
    if not os.environ.get("CASE_CACHE_PARALLEL"):
        cache._trim(_dir(), f"{record['feature']}.{record['name']}", ".json")


MEASURED_KEEP = 300
"""How many measured() results to keep, over every function and subject."""


def measured(function, subject, *args):
    """function(*args), kept on disk under `subject` and the key of `function`.

    A pass that reads many parts one after the other spends most of its time on
    parts that did not change. This keeps the reading of each part, so the pass
    runs again but measures only the parts that moved. `subject` must name
    every input that is not in the source: cache.identity() of a shape, or
    cache.file_identity() of a file. The key of `function` covers its code and
    every parameter that it can read. With no subject, nothing is kept.

    `--recheck` measures again and replaces what was kept.
    """
    if subject is None or not cache.enabled():
        return function(*args)
    digest = hashlib.sha256(
        f"{subject}\0{deps.key(function.__name__)}".encode()
    ).hexdigest()[:16]
    path = _dir() / f"measured.{function.__name__}.{digest}.pickle"
    if reading():
        try:
            result = pickle.loads(path.read_bytes())
            cache._use(path)
            return result
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError):
            pass
    result = function(*args)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.partial")
    partial.write_bytes(pickle.dumps(result))
    partial.replace(path)
    if not os.environ.get("CASE_CACHE_PARALLEL"):
        kept = sorted(
            _dir().glob("measured.*.pickle"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for stale in kept[MEASURED_KEEP:]:
            stale.unlink(missing_ok=True)
    return result


def provenance(hits, total):
    """One line saying how much of this run the stored verdicts answered."""
    if not cache.enabled():
        return "verdicts: disabled by CASE_NO_CACHE, running every pass"
    if _FORCE:
        return f"verdicts: --recheck, running all {total} passes again"
    if not hits:
        return f"verdicts: no key matches, running all {total} passes"
    return f"verdicts: {hits} of {total} passes replayed, {total - hits} to run"
