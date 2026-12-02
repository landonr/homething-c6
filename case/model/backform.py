"""The back's contoured outer form: how deep it reaches below the board at
every point along it, and the fitted surface that turns that curve into a solid.

Its own module rather than part of shells.py, because hardware.py's closure
screw reads contour_depth() to find the floor under it while shells.py reads
both this and hardware.py. Keeping the curve below both breaks that cycle.
"""

import functools
import math

from build123d import Box, Face, Pos, Shell, Solid, Wire

import board
import params

from .cell import cell_span
from .shape import _isect
from .stack import SHELL_BACK, SHELL_FRONT, _basis, _bspline_patches, _fit, _plan


@functools.cache
def deep_span():
    """(y_min, y_max) of the back's full-depth run: from the board's grip edge to
    the cell's +Y end. The grip end stays at full depth because the end screw
    block and its -Y wall counterbore need the full section there."""
    lo, hi = cell_span()
    return min(lo, board.board_profile().bounding_box().min.Y), hi


@functools.cache
def under_board():
    """Read each component depth from STEP, with a fallback for absent models."""
    spans = []
    for solid in board.assembly_solids():
        box = solid.bounding_box()
        if box.min.Z < -0.05:
            spans.append((box.min.Y, box.max.Y, -box.min.Z))
    for ref, (_, y0, _, y1, side) in board.courtyards().items():
        if side != "bottom":
            continue
        try:
            board.part_envelope(ref)
        except ValueError:
            spans.append((y0, y1, params.UNMODELLED_DEPTH))
    return tuple(spans)


@functools.cache
def end_depth(sign):
    """Cavity plus floor at one tapered end, from whatever hangs below the board
    out past the cell on that side. CONTOUR_END_DEPTH is only the fallback."""
    lo, hi = deep_span()
    deepest = max(
        (d for y0, y1, d in under_board() if (y1 > hi if sign > 0 else y0 < lo)),
        default=0.0,
    )
    clear = max(params.CONTOUR_END_DEPTH, params.CELL_TOP_GAP + deepest)
    return clear + params.FLOOR


@functools.cache
def _ends(inset):
    """(y0, y1) of the grip and IR end walls of the profile at this inset."""
    box = board.board_profile().bounding_box()
    over = params.BOARD_FIT + params.WALL - inset
    return box.min.Y - over, box.max.Y + over


def _tip_lift(y, inset=0.0):
    """How far the back rolls up as it approaches the end of the case, so the
    bottom meets the end face tangentially. Keyed to the end of the profile at
    this inset and to that end's radius less the inset. The cavity's roll is then
    tangent to its own floor and its own end wall."""
    lo, hi = _ends(inset)
    if y - lo <= hi - y:
        d, r = y - lo, params.CONTOUR_TIP_R_GRIP - inset
    else:
        d, r = hi - y, params.CONTOUR_TIP_R - inset
    if r <= 0:
        raise ValueError(f"inset {inset} leaves no tip roll at this end")
    d = min(max(d, 0.0), r)
    return r - math.sqrt(max(r * r - (r - d) ** 2, 0.0))


def contour_depth(y, inset=0.0):
    """How deep the back reaches below the board at this point along it.

    Full depth from the grip edge to the cell's +Y end, tapering to each end's own derived
    depth past them, then rolling up through the tip radius of each end at the very
    ends. The inset gives the roll of an inset profile. The cell sits toward the
    bottom, so the deep part is where the hand is.
    """
    deep = -SHELL_BACK
    lo, hi = deep_span()
    if lo <= y <= hi:
        return deep - _tip_lift(y, inset)
    sign = 1 if y > hi else -1
    t = min((y - hi if sign > 0 else lo - y) / params.CONTOUR_BLEND, 1.0)
    base = deep + (end_depth(sign) - deep) * t * t * (3 - 2 * t)
    return base - _tip_lift(y, inset)


def back_edge_radius(y):
    """Bottom-edge radius at y, roundest over the full-depth run and smallest near U2.

    The blend shares the upper contour taper. This keeps the hand-held battery
    section fully domed, then makes one C1 transition to the slimmer IR end.
    """
    _, hi = deep_span()
    if y <= hi:
        return params.EDGE_R_BACK_CELL
    t = min((y - hi) / params.CONTOUR_BLEND, 1.0)
    blend = t * t * (3 - 2 * t)
    return (
        params.EDGE_R_BACK_CELL
        + (params.EDGE_R_BACK_IR - params.EDGE_R_BACK_CELL) * blend
    )


FORM_TOP = SHELL_FRONT + 10
"""Height of the form's flat top. Everything that reads the form stops well
below it, so the top only closes the solid."""

FORM_SPAN = 0.25
"""Longest knot span along the form where its section changes, in millimetres
of the form's parameter. The fit needs fewer, but the mesher places its nodes
from the knots, as FACE_SECTION_SPANS in stack.py records for the front."""

FORM_FIT_SAMPLES = 16
"""Fit points in each knot span of the form."""

FORM_FIT_TOLERANCE = 1e-5
"""Largest error that back_form() accepts in its fit of the sections, measured
in the plane of each section. A parameter change that the fit cannot follow
stops the build here."""

BREAK_GAP = 1e-6
"""Breaks in the form closer than this are one break."""


@functools.cache
def _plan_at(inset):
    """(x0, x1, corners) of the plan profile at this inset: its side walls and
    the (x, y, r) of each corner arc, keyed (right, ir) as stack._plan() keys
    them.

    The board's corners differ by a few tenths of a micron, so the two arcs at
    one end leave their side walls that far apart. A break between them would
    leave a sliver of a stretch, and a break at one of them leaves the other's
    turn inside a stretch, which the fit cannot follow. So both arcs at one end
    leave their walls at the same y, the one nearer the end wall, and each
    meets the end wall exactly. Each arc is then a fraction of a micron tighter
    than the board's, and the form stands that much outside the profile there,
    never inside it."""
    x0, x1, _, _, corners = _plan(params.BOARD_FIT + params.WALL - inset)
    ends = _ends(inset)
    out = {}
    for ir, end, pick in ((False, ends[0], min), (True, ends[1], max)):
        cy = pick(c[1] for (_, i), c in corners.items() if i == ir)
        r = abs(end - cy)
        out[(False, ir)] = (x0 + r, cy, r)
        out[(True, ir)] = (x1 - r, cy, r)
    return x0, x1, out


def _plan_x(inset, y):
    """(x0, x1) of the plan profile at this inset across y."""
    x0, x1, corners = _plan_at(inset)
    out = [x0, x1]
    for (right, ir), (cx, cy, r) in corners.items():
        if (y > cy) if ir else (y < cy):
            dy = min(abs(y - cy), r)
            out[right] = cx + (1 if right else -1) * math.sqrt(r * r - dy * dy)
    return out


def _section(y, inset, lift, corner_inset):
    """(x0, x1, depth, radius) of the form's section at y: the plan's side walls,
    how far below the board the bottom is, and the radius of its two rounds."""
    x0, x1 = _plan_x(inset, y)
    return (
        x0,
        x1,
        contour_depth(y, inset) - lift,
        back_edge_radius(y) - corner_inset,
    )


def _form_reach():
    """How far in from each end wall the form's parameter turns with a quarter
    circle: past the larger tip roll and the plan corners."""
    radii = (r for _, _, r in _plan_at(0.0)[2].values())
    return max(params.CONTOUR_TIP_R, params.CONTOUR_TIP_R_GRIP, *radii)


def _form_y(s, inset):
    """(y, dy/ds) at parameter s along the form.

    Within _form_reach() of an end wall, s is arc length round a quarter circle
    of that radius, and y is the circle's own rise. Every tip roll and plan
    corner stands vertical at the wall, and each one is a smooth function of s
    there, where none is a smooth function of y. Between the two ends s is y."""
    y0, y1 = _ends(inset)
    reach = _form_reach()
    quarter = reach * math.pi / 2
    total = 2 * quarter + y1 - y0 - 2 * reach
    if s < quarter:
        return y0 + reach * (1 - math.cos(s / reach)), math.sin(s / reach)
    if s > total - quarter:
        a = (total - s) / reach
        return y1 - reach * (1 - math.cos(a)), math.sin(a)
    return y0 + reach + s - quarter, 1.0


def _form_s(y, inset):
    """The parameter at y, the inverse of _form_y()."""
    y0, y1 = _ends(inset)
    reach = _form_reach()
    quarter = reach * math.pi / 2
    total = 2 * quarter + y1 - y0 - 2 * reach
    if y - y0 < reach:
        return reach * math.acos(1 - (y - y0) / reach)
    if y1 - y < reach:
        return total - reach * math.acos(1 - (y1 - y) / reach)
    return quarter + y - y0 - reach


def _form_breaks(inset):
    """Where the section stops being one smooth function along the form: each
    end wall, where each tip roll and each end's plan corners meet a straight
    run, and each end of each taper. Each stretch between two breaks is fitted
    on its own, and the stretches meet with the same tangent."""
    y0, y1 = _ends(inset)
    lo, hi = deep_span()
    blend = params.CONTOUR_BLEND
    joints = {c[1] for c in _plan_at(inset)[2].values()}
    inside = {
        lo - blend,
        lo,
        hi,
        hi + blend,
        *joints,
        y0 + params.CONTOUR_TIP_R_GRIP - inset,
        y1 - params.CONTOUR_TIP_R + inset,
    }
    out = [y0]
    for y in sorted(y for y in inside if y0 < y < y1 - BREAK_GAP):
        if y - out[-1] > BREAK_GAP:
            out.append(y)
    return out + [y1]


def _section_slope(y, key, side):
    """d/dy of each section quantity at y, one-sided toward side, to second
    order. One side of every break is one smooth function, so it reads that
    side alone."""
    import numpy as np

    h = 1e-4 * side
    f0, f1, f2 = (np.array(_section(y + k * h, *key)) for k in (0, 1, 2))
    return (-3 * f0 + 4 * f1 - f2) / (2 * h)


def _break_slope(y, key):
    """d/dy of each section quantity at an inner break, the same on both sides.
    A quantity that is flat on either side is flat at the break."""
    import numpy as np

    left, right = _section_slope(y, key, -1), _section_slope(y, key, 1)
    return np.where((left == 0) | (right == 0), 0.0, (left + right) / 2)


def _section_error(miss):
    """Largest distance between two sections whose quantities differ by miss,
    one row per section: the sides, the bottom, and each round's centre plus
    its radius."""
    import numpy as np

    dx0, dx1, dd, dr = miss.T
    rounds = np.maximum(
        np.hypot(dx0 + dr, dr - dd), np.hypot(dx1 - dr, dr - dd)
    ) + np.abs(dr)
    return float(np.max(np.maximum.reduce([np.abs(dx0), np.abs(dx1), np.abs(dd), rounds])))


def _form_stretch(key, ya, yb, slope_a, slope_b):
    """(knots, poles, error) of the form between two breaks: the knot vector in
    s and the poles of y, x0, x1, depth and radius along it.

    Each end holds the section at its break. At an inner break it also holds
    slope_a or slope_b, so the next stretch meets it with the same tangent. At
    an end wall the poles of y alone are held level, so the form meets the end
    wall vertically. A quantity that is constant over the stretch keeps every
    pole at that value, and a stretch where all are constant is one span."""
    import numpy as np

    inset = key[0]
    sa, sb = _form_s(ya, inset), _form_s(yb, inset)
    probe = np.array([_section(y, *key) for y in np.linspace(ya, yb, 33)])
    still = np.ptp(probe, axis=0) == 0
    spans = 1 if still.all() else max(2, math.ceil((sb - sa) / FORM_SPAN))
    inner = [sa + (sb - sa) * k / spans for k in range(1, spans)]
    knots = [sa] * 4 + inner + [sb] * 4
    ss = np.linspace(sa, sb, spans * FORM_FIT_SAMPLES + 1)
    basis = _basis(knots, ss)
    last = basis.shape[1] - 1
    lead, tail = (knots[4] - sa) / 3, (sb - knots[-5]) / 3
    da, db = _form_y(sa, inset)[1], _form_y(sb, inset)[1]

    wanted = np.array([_form_y(s, inset)[0] for s in ss])
    py = _fit(
        basis, wanted, {0: ya, 1: ya + da * lead, last - 1: yb - db * tail, last: yb}
    )
    data = np.array([_section(y, *key) for y in basis @ py])
    fa, fb = _section(ya, *key), _section(yb, *key)
    poles = [py]
    for i in range(4):
        if still[i]:
            poles.append(np.full(last + 1, fa[i]))
            continue
        fixed = {0: fa[i], last: fb[i]}
        if slope_a is not None:
            fixed[1] = fa[i] + slope_a[i] * da * lead
        if slope_b is not None:
            fixed[last - 1] = fb[i] - slope_b[i] * db * tail
        poles.append(_fit(basis, data[:, i], fixed))

    mid = _basis(knots, (ss[:-1] + ss[1:]) / 2)
    fitted = np.stack([mid @ p for p in poles[1:]], axis=1)
    target = np.array([_section(y, *key) for y in mid @ py])
    return knots, poles, _section_error(fitted - target)


def _form_faces(knots, poles):
    """The faces of one stretch, one for each piece of the section: the top,
    each side, each round, and the bottom. Each round is an exact quarter circle
    at every section, so the pieces meet with the same tangent everywhere."""
    py, p0, p1, pd, pr = poles
    top, w = FORM_TOP, math.sqrt(0.5)

    def rows(*points):
        return [[point(j) for j in range(len(py))] for point in points]

    def at(x, z):
        return lambda j: (x(j), py[j], z(j))

    x0, x1 = (lambda j: p0[j]), (lambda j: p1[j])
    up, floor = (lambda j: top), (lambda j: -pd[j])
    base = lambda j: pr[j] - pd[j]  # noqa: E731
    pieces = [
        rows(at(x0, up), at(x1, up)),
        rows(at(x1, up), at(x1, base)),
        rows(at(x1, base), at(x1, floor), at(lambda j: p1[j] - pr[j], floor)),
        rows(at(lambda j: p1[j] - pr[j], floor), at(lambda j: p0[j] + pr[j], floor)),
        rows(at(lambda j: p0[j] + pr[j], floor), at(x0, floor), at(x0, base)),
        rows(at(x0, base), at(x0, up)),
    ]
    faces = []
    for grid in pieces:
        degree = len(grid) - 1
        u_knots = [0.0] * (degree + 1) + [1.0] * (degree + 1)
        weights = None
        if degree == 2:
            weights = [[1.0] * len(py), [w] * len(py), [1.0] * len(py)]
        faces += _bspline_patches(
            grid, u_knots, knots, weights, (degree, 3), len(knots)
        )
    return faces


@functools.cache
def back_form(inset, lift, corner_inset=0.0):
    """The back's outer surface as a solid, or with inset and lift, its cavity.

    Each section across y is the plan profile at this inset, closed by a flat
    bottom contour_depth() less lift below the board and two rounds of
    back_edge_radius() less corner_inset that meet the bottom and the walls
    tangentially. corner_inset offsets the round for an inner cavity. The round
    lands tangent to the wall the whole way round, the plan's corners included.
    The form's walls are the plan profile itself, so a caller cuts the form at
    a height with back_body() and never intersects it with the plan prism, which
    would share those walls.

    The surface is a cubic spline along y, fitted to the sections as face_body()
    is fitted to the front. A loft through sampled sections either creased at
    every section, which showed as facets and kept the USB boot rim round from
    closing, or overshot between them. Each stretch between two breaks of
    _form_breaks() is fitted on its own, and the stretches meet with the same
    tangent. The parameter turns with each end wall (_form_y()), so the form
    meets each end wall vertically and that wall closes it flat. The build stops
    if the fit strays more than FORM_FIT_TOLERANCE from the sections.
    """
    import numpy as np

    key = (inset, lift, corner_inset)
    breaks = _form_breaks(inset)
    slopes = [None] + [_break_slope(y, key) for y in breaks[1:-1]] + [None]
    faces, error = [], 0.0
    for i, (ya, yb) in enumerate(zip(breaks, breaks[1:])):
        knots, poles, miss = _form_stretch(key, ya, yb, slopes[i], slopes[i + 1])
        _, x0, x1, depth, radius = poles
        if np.any(radius <= 0) or np.any(2 * radius >= x1 - x0):
            raise ValueError(f"back_form{key} has no room for its rounds near y {ya:.2f}")
        if np.any(radius - depth >= FORM_TOP):
            raise ValueError(f"back_form{key} rounds reach FORM_TOP near y {ya:.2f}")
        error = max(error, miss)
        faces += _form_faces(knots, poles)
    if error > FORM_FIT_TOLERANCE:
        raise ValueError(
            f"back_form{key} strays {error:.2g} from its sections, more than "
            f"FORM_FIT_TOLERANCE {FORM_FIT_TOLERANCE:g}"
        )

    def on_wall(edge, y):
        return all(abs(p.Y - y) < 1e-9 for p in (edge @ 0, edge @ 0.5, edge @ 1))

    walls = [
        Face(Wire([e for f in faces for e in f.edges() if on_wall(e, y)]))
        for y in (breaks[0], breaks[-1])
    ]
    body = Solid(Shell([*faces, *walls]))
    if not body.is_valid or body.volume <= 0:
        raise ValueError(f"back_form{key} did not close into a valid solid")
    return body


@functools.cache
def back_body(inset, lift, corner_inset, top):
    """back_form() cut flat at top: the back's exterior, its cavity, or an
    envelope between them. The plan prism is not needed, because the form's
    walls are the plan's own."""
    form = back_form(inset, lift, corner_inset)
    box = form.bounding_box()
    bottom = box.min.Z - 1
    cutter = Pos(box.center().X, box.center().Y, (bottom + top) / 2) * Box(
        box.size.X + 2, box.size.Y + 2, top - bottom
    )
    return _isect(cutter, form)
