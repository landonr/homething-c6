"""Persistent solid cache, so an unchanged builder reloads instead of rebuilding.

Each cached builder has a key of its own. deps.py finds, from the source,
every function and parameter that the builder can read, and hashes them with
the board files, the fonts, the glyphs and the library versions. The key
names a BREP blob under .cache/parts. An edit moves only the keys of the
builders that can read the edited code, so a change to the ring insert does
not rebuild the back shell. deps.py says why a key cannot be too narrow, and
audit.py proves it against a real run.

A blob outlives the run that wrote it. Its name is a hash of its inputs, so an
old blob cannot hold a stale solid. Keeping a few costs disk and nothing else,
and a parameter that is tried and then reverted replays from disk.

STL bytes are cached beside the BREPs because a BREP round trip does not
reproduce them: the geometry is identical to the last digit but the tessellation
is not, so a warm run copies the STL it wrote cold rather than re-meshing.

key() is still one hash over every input. It names the directory for the files
that have no builder of their own, such as the feature map.

`CASE_NO_CACHE=1` bypasses both read and write.
"""

import functools
import hashlib
import inspect
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from build123d import Compound, export_brep, import_brep

import deps
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_BSplineSurface
from OCP.IMeshTools import IMeshTools_Parameters
from OCP.StlAPI import StlAPI_Writer

HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("CASE_CACHE_DIR") or HERE / ".cache")
"""CASE_CACHE_DIR moves the cache, for a run that must start cold and leave
the working cache alone."""
PARTS = CACHE / "parts"
"""One BREP or STL file per builder call and per key of that builder."""

RESERVED = ("parts", "verdicts")
"""Directories under CACHE that are not named after key()."""

STL_DEFLECTION = 0.005
STL_ANGULAR_DEFLECTION = 0.03
"""Absolute chord deflection in mm and angular deflection in radians for every
exported STL. A relative deflection grows with the face, so the large curved
faces of the front showed facets that PCBWay flagged as rough. The angular
deflection sets the file size: 0.01 rad made each back about 170 MB, and 0.05
rad brought back facet steps near the ones PCBWay flagged."""

GRID_STLS = ("c6remote-ring-insert.stl", "c6remote-case-front-one-piece.stl")
GRID_FACE_R = 1.0
GRID_DEFLECTION = 0.0001
"""In the two GRID_STLS, a spline face that curves tighter than GRID_FACE_R in
mm anywhere is meshed first, without deflection control, at this chord
deflection in mm.

These are the parts that carry the ring's bore round. With deflection control,
the mesher splits the round's triangles in every direction at once, so the
round takes many thin triangles, and the nodes near its edges do not line up
with the edge nodes. Without control, the nodes sit on a grid that follows the
curvature in each direction. On the ring insert this gave a smaller file and
far fewer facet steps over 3 degrees. The other faces keep deflection control,
because the front's large faces lost volume without it."""

CACHE_KEEP = 4
"""How many blobs to keep for each builder call, the live one included.

Each blob is one state of one solid, so the budget is disk, not risk.
CASE_CACHE_KEEP overrides it. Set it to 1 to keep only the live blob.
"""

USED = "last-used"
"""Marker whose mtime is when a run last opened this key directory.

Recency must follow reads and not only writes. The directory a revert wants is
one that nothing has written to for a while, so a ranking by write time would
evict the very key the next revert asks for.
"""


def enabled():
    return not os.environ.get("CASE_NO_CACHE")


def _parallel():
    """True when independent check workers can write this cache key."""
    return bool(os.environ.get("CASE_CACHE_PARALLEL"))


def _partial(path):
    """A process-unique adjacent temporary path for an atomic cache write."""
    return path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.partial")


def _write_bytes(path, data):
    partial = _partial(path)
    partial.write_bytes(data)
    partial.replace(path)


def _sources():
    """Every file whose bytes can change what a cached builder returns."""
    import board

    paths = [HERE / "params.py", HERE / "board.py", HERE / "cache.py"]
    paths += sorted((HERE / "model").glob("*.py"))
    for directory in (HERE / "fonts", HERE / "glyphs"):
        paths += sorted(p for p in directory.rglob("*") if p.is_file())
    paths += [
        board.KICAD_PCB,
        board.POS_CSV,
        board.BOARD_ONLY_STEP,
        board.ASSEMBLY_STEP,
        board.LEGACY_BOARD_ONLY_STEP,
        board.LEGACY_POS_CSV,
    ]
    return paths


@functools.cache
def manifest():
    """{path: sha256} over _sources(), paths relative to the repo root.

    Content hashes, not mtimes: a checkout, a stash pop or a regenerated export
    all move an mtime without moving the geometry, and the reverse (a rewritten
    file keeping its mtime) is what makes an mtime cache silently stale.
    """
    root = HERE.parent
    out = {}
    for path in _sources():
        name = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        out[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""
    return out


@functools.cache
def key():
    digest = hashlib.sha256()
    for name, file_hash in sorted(manifest().items()):
        digest.update(f"{name}\0{file_hash}\0".encode())
    return digest.hexdigest()[:16]


def _keep():
    raw = os.environ.get("CASE_CACHE_KEEP")
    if raw is None:
        return CACHE_KEEP
    try:
        return max(1, int(raw))
    except ValueError:
        return CACHE_KEEP


def _touch(target):
    """Stamp a key directory as used by this run.

    Best effort: a cache that cannot record its recency must still serve blobs.
    """
    try:
        (target / USED).touch()
    except OSError:
        pass


def _last_used(directory):
    marker = directory / USED
    try:
        return (marker if marker.exists() else directory).stat().st_mtime
    except OSError:
        return 0.0


def _evict(target):
    """Remove all but the _keep() most recently used directories.

    `target` is always kept and always counts, so the budget is the number of
    directories on disk and not the number of spare ones.
    """
    others = sorted(
        (
            d
            for d in CACHE.iterdir()
            if d.is_dir() and d != target and d.name not in RESERVED
        ),
        key=_last_used,
        reverse=True,
    )
    for stale in others[_keep() - 1:]:
        shutil.rmtree(stale, ignore_errors=True)


@functools.cache
def _dir():
    target = CACHE / key()
    if target.is_dir():
        _touch(target)
    return target


@functools.cache
def _open_for_write():
    """The blob directory, created, with its manifest written.

    Serial callers evict down to the budget. Concurrent workers evict nothing,
    because another process can still read or write a directory they would take.
    """
    target = _dir()
    target.mkdir(parents=True, exist_ok=True)
    _write_bytes(
        target / "manifest.json",
        (json.dumps({"key": key(), "files": manifest()}, indent=2, sort_keys=True) + "\n").encode(),
    )
    _touch(target)
    if not _parallel():
        _evict(target)
    return target


def provenance():
    """One line saying where this run's geometry comes from."""
    if not enabled():
        return "cache: disabled by CASE_NO_CACHE, building everything"
    blobs = len(list(PARTS.glob("*.brep"))) if PARTS.is_dir() else 0
    return f"cache: source {key()}, one key per builder, {blobs} solids on disk"


def _blob_name(name, args, kwargs):
    fields = [name, *(str(a) for a in args), *(f"{k}{v}" for k, v in sorted(kwargs.items()))]
    return re.sub(r"[^A-Za-z0-9_.-]", "_", "-".join(fields))


def _use(blob):
    """Stamp a blob as read by this run, so the least recently used one goes
    first. Best effort: a cache that cannot record its recency still serves."""
    try:
        os.utime(blob)
    except OSError:
        pass


def _trim(directory, stem, suffix):
    """Keep the _keep() most recently used files named <stem>.<key><suffix>."""
    if _parallel():
        return
    variants = sorted(
        directory.glob(f"{stem}.{'?' * 16}{suffix}"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for stale in variants[_keep():]:
        stale.unlink(missing_ok=True)


def _part(builder, args, kwargs):
    """(blob name, blob path) of one builder call under the builder's own key.

    The name holds only the arguments that are not at their default, by
    parameter name. So `front_blank()`, `front_blank(False)` and
    `front_blank(fdm=False)` are one blob.
    """
    signature = inspect.signature(builder)
    bound = signature.bind(*args, **kwargs)
    given = {
        name: value
        for name, value in bound.arguments.items()
        if signature.parameters[name].default != value
    }
    name = _blob_name(builder.__name__, (), given)
    return name, PARTS / f"{name}.{deps.key(builder.__name__)}.brep"


def _tag(shape, name, content):
    """Remember which blob a shape is, for identity().

    `content` is the hash of the blob bytes, not the key of the builder. An
    edit that moves the key and builds the same bytes keeps the identity, so
    the readings of that part stay. The third field is the shape itself. A moved copy shares its geometry, and
    the result of a boolean does not, so that field tells the two apart.
    """
    try:
        shape.case_blob = (name, content, shape.wrapped)
    except AttributeError:
        pass
    return shape


def cached(builder, *args, **kwargs):
    """True when this builder's blob for these arguments is already on disk.

    Read only. It writes nothing and evicts nothing, it just asks after the
    blob `solid` would look for. A caller uses it to decide whether a build is
    worth doing before a pool of workers starts.
    """
    if not enabled():
        return False
    return _part(builder, args, kwargs)[1].exists()


def solid(builder):
    """Decorator: back a no-side-effect shape builder with a BREP blob.

    On a miss the freshly built shape is returned, not the blob just written, so
    a cold run never depends on the round trip.
    """

    @functools.wraps(builder)
    def wrapped(*args, **kwargs):
        if not enabled():
            return builder(*args, **kwargs)
        name, blob = _part(builder, args, kwargs)
        if blob.exists():
            _use(blob)
            return _tag(import_brep(blob), name, file_identity(blob))
        shape = builder(*args, **kwargs)
        PARTS.mkdir(parents=True, exist_ok=True)
        partial = _partial(blob)
        export_brep(shape, partial)
        partial.replace(blob)
        _trim(PARTS, name, ".brep")
        return _tag(shape, name, file_identity(blob))

    return wrapped


def bytes_cached(name, build):
    """Return the bytes for `name`, calling `build()` only on a miss.

    For a file that is derived from the geometry but is not itself a solid, so
    the BREP blobs cannot stand in for it. The features export needs this: the
    builders it measures are almost all uncached, so a warm run that rebuilt
    them for their bounding boxes would cost as much as a cold one.
    """
    if not enabled():
        return build()
    blob = _dir() / name
    if blob.exists():
        return blob.read_bytes()
    data = build()
    _open_for_write()
    _write_bytes(blob, data)
    return data


def _mesh_parameters(control, deflection=STL_DEFLECTION):
    p = IMeshTools_Parameters()
    p.Deflection, p.Angle = deflection, STL_ANGULAR_DEFLECTION
    p.Relative, p.InParallel = False, True
    p.ControlSurfaceDeflection = control
    return p


def _grid_faces(shape):
    """The spline faces of `shape` that curve tighter than GRID_FACE_R at any
    point of a 7 by 7 grid across their parameter range."""
    found = []
    for face in shape.faces():
        surface = BRepAdaptor_Surface(face.wrapped)
        if surface.GetType() != GeomAbs_BSplineSurface:
            continue
        u0, u1 = surface.FirstUParameter(), surface.LastUParameter()
        v0, v1 = surface.FirstVParameter(), surface.LastVParameter()
        props = BRepLProp_SLProps(surface, 2, 1e-7)
        for i in range(7):
            for j in range(7):
                props.SetParameters(
                    u0 + (u1 - u0) * (i + 0.5) / 7, v0 + (v1 - v0) * (j + 0.5) / 7
                )
                if props.IsCurvatureDefined() and max(
                    abs(props.MaxCurvature()), abs(props.MinCurvature())
                ) > 1 / GRID_FACE_R:
                    found.append(face)
                    break
            else:
                continue
            break
    return found


def _write_stl(shape, dest):
    # Raw OCP because build123d's export_stl always meshes with a relative deflection.
    if dest.name in GRID_STLS:
        BRepTools.Clean_s(shape.wrapped)
        grid = _grid_faces(shape)
        if grid:
            BRepMesh_IncrementalMesh(
                Compound(grid).wrapped, _mesh_parameters(False, GRID_DEFLECTION)
            ).Perform()
        # This pass keeps the meshes of the grid faces and of their edges, so
        # each neighbour takes the same nodes along a shared edge.
        BRepMesh_IncrementalMesh(shape.wrapped, _mesh_parameters(True)).Perform()
    else:
        BRepMesh_IncrementalMesh(
            shape.wrapped, STL_DEFLECTION, False, STL_ANGULAR_DEFLECTION, True
        ).Perform()
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    if not writer.Write(shape.wrapped, str(dest)):
        raise RuntimeError(f"STL write failed: {dest}")


def identity(shape):
    """A string that names this shape and its place, or None.

    Only a shape that a cached builder returned has one, moved or not. The
    result of a boolean has none, because no key covers how it was made.
    """
    tag = getattr(shape, "case_blob", None)
    if tag is None or not shape.wrapped.IsPartner(tag[2]):
        return None
    name, content, _ = tag
    trsf = shape.wrapped.Location().Transformation()
    place = [round(trsf.Value(row, column), 9) for row in (1, 2, 3) for column in (1, 2, 3, 4)]
    return f"{name}\0{content}\0{place}"


def file_identity(path):
    """A string that names the bytes of one file."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _stl_blob(shape, dest):
    """(where the cached bytes of this export are, the stem to trim by).

    The mesh depends on the shape and on where it is, and identity() names
    both. A shape without one falls back to the directory of key(), which
    every edit moves, and has no stem.
    """
    name = identity(shape)
    if name is None:
        return _dir() / dest.name, None
    digest = hashlib.sha256(
        f"{name}\0{deps.key('_write_stl')}".encode()
    ).hexdigest()[:16]
    return PARTS / f"{dest.name}.{digest}.stl", dest.name


def export_stl_cached(shape, dest):
    """Write dest, from the cached bytes if this shape has been meshed before."""
    dest = Path(dest)
    if not enabled():
        _write_stl(shape, dest)
        return
    blob, stem = _stl_blob(shape, dest)
    if blob.exists():
        _use(blob)
        shutil.copyfile(blob, dest)
        return
    _write_stl(shape, dest)
    if stem is None:
        _open_for_write()
    else:
        PARTS.mkdir(parents=True, exist_ok=True)
    partial = _partial(blob)
    shutil.copyfile(dest, partial)
    partial.replace(blob)
    if stem is not None:
        _trim(PARTS, stem, ".stl")
