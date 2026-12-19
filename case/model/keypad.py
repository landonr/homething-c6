"""The keys themselves: how big each one can be, the one continuous concave
recess sunk into the front face around them and around the wheel, and the soft
pad that carries a stem and a plunger under every switch.

The recess has two superellipse basins and one angular-blend wheel basin. Two
necks join them into one C1 depth field, cut under one smooth floor. Read
recess_spine() and face_depth_at() first: everything else about it, including
every check, is built off those two."""

import bisect
import functools
import math
from collections import namedtuple

from build123d import (
    Axis,
    Box,
    BuildLine,
    BuildSketch,
    Circle,
    Cone,
    Edge,
    Face,
    Kind,
    Locations,
    Plane,
    Polyline,
    Pos,
    RectangleRounded,
    Shell,
    Solid,
    Wire,
    chamfer,
    extrude,
    fillet,
    make_face,
    offset,
)

import board
import cache
import params

from .cap_marks import keytop_mark_faces, mark_cutters
from .mic import mic_duct_or, mic_port
from .shape import (
    _cut,
    _face_reach,
    _fuse,
    _hole,
    _isect,
    _offset_face,
    _round_corners,
    _rounded_prism,
    _slab,
    _squircle_points,
    _squircle_prism,
    _superellipse_hull,
)
from .stack import (
    CAP_BOTTOM,
    EXTERIOR,
    FDM_FACE,
    LEGACY_SWITCH_TOP,
    MERGE,
    PAD_SKIRT_BOTTOM,
    PAD_WEB_BOTTOM,
    PAD_WEB_TOP,
    SHELL_FRONT,
    STIFFENED_WALL,
    SWITCH_TOP,
    WHEEL_OPENING_R,
    _height_field_patches,
    cap_top,
    face_z,
    stem_top,
)
from .wheel_ring import (
    led_ring_face_r,
    led_ring_flange_outer_r,
    led_ring_flange_z,
    pad_keepouts,
)


def key_pitch():
    """Closest spacing of any two switches, which is what the keys have to fit in.

    Taken as the minimum rather than an average because the grid is not exact:
    SW4 sits 0.057 off its column and 0.026 off its row, so the tightest pair is
    12.42 where the nominal is 12.446.
    """
    parts = board.components()
    pts = [parts[ref][:2] for ref in board.refs("SW")]
    return min(
        math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1 :]
    )


def key_size(ref=None):
    """Side of the square key footprint: the grid pitch less KEY_GAP. Every
    switch takes the same size, so `ref` is accepted for the callers that name
    a switch and does not change the answer."""
    return key_pitch() - params.KEY_GAP


def island_refs(name):
    """The switches one keyed recess covers: KEYPAD_ISLAND_2 for "second",
    everything else for "grid". One reader, because the recess's own coverage
    box, the pad lobe under it and every per-key check have to agree on which
    keys belong where."""
    if name == "second":
        return [ref for ref in board.refs("SW") if ref in params.KEYPAD_ISLAND_2]
    return [ref for ref in board.refs("SW") if ref not in params.KEYPAD_ISLAND_2]


def _key_bounds(refs):
    xs, ys = [], []
    parts = board.components()
    for ref in refs:
        x, y = parts[ref][:2]
        half = key_size(ref) / 2
        xs += [x - half, x + half]
        ys += [y - half, y + half]
    return xs, ys


def keypad_coverage():
    """[(name, x0, y0, x1, y1)] the plan footprint each keyed recess has to
    contain: the nine-key grid, and KEYPAD_ISLAND_2 (SW1, SW2) plus the mic
    inlet, each the bounding box of what it covers padded by KEYPAD_MARGIN on
    every side.

    Not the recess itself. keypad_recesses() grows a superellipse around each
    of these, because a superellipse only touches its own bounding box at the
    four edge midpoints and the corner keys sit nowhere near those.
    """
    out = []
    for name in ("grid", "second"):
        xs, ys = _key_bounds(island_refs(name))
        if name == "second":
            # KEYPAD_ISLAND_2's recess also covers the mic inlet, the other
            # aperture up at that end of the board.
            mx, my = mic_port()
            r = mic_duct_or()
            xs += [mx - r, mx + r]
            ys += [my - r, my + r]
        out.append(
            (
                name,
                min(xs) - params.KEYPAD_MARGIN,
                min(ys) - params.KEYPAD_MARGIN,
                max(xs) + params.KEYPAD_MARGIN,
                max(ys) + params.KEYPAD_MARGIN,
            )
        )
    return out


def exterior_x_bounds():
    """(x0, x1) of the case's own exterior side walls, the LAP_OUT profile's
    own extent. What KEYPAD_EDGE_MARGIN is measured from, and where the face
    meets the wall at FACE_WALL_TOP."""
    return EXTERIOR[0], EXTERIOR[2]


def exterior_y_bounds():
    """(y0, y1) of the case's own exterior end walls, the same profile the
    other way. keypad_recesses() caps the half axes on this axis as well, so a
    layout change cannot walk a recess off the end of the case."""
    return EXTERIOR[1], EXTERIOR[3]


def _centres():
    """The x of the three coverage centres and of the wheel's own centre."""
    xs = [(x0 + x1) / 2 for _, x0, _, x1, _ in keypad_coverage()]
    return xs + [board.wheel_center()[0]]


@functools.cache
def centerline_x():
    """The x every recess is centred on and mirrored about.

    The three coverage centres and the wheel's own centre agree to a few
    hundredths on this board, which is what makes the whole recess a single
    column along y and so what makes one spine and one loft possible at all.
    They are averaged rather than one of them being picked, and check.py holds
    the spread, so a layout that pulled them apart would fail loudly instead of
    quietly shearing a dish sideways.
    """
    xs = _centres()
    return sum(xs) / len(xs)


def centerline_spread():
    """How far the furthest of those centres sits from centerline_x()."""
    return max(abs(x - centerline_x()) for x in _centres())


Recess = namedtuple("Recess", "name cy ax ay depth n rounding soft lift")
"""One basin on the spine: where its centre sits along y, its two superellipse
half axes, its depth at that centre, and the exponent of its outline. Then how
far its outline rounds toward a circle on the axes (see _level()), the depth of
its soft rim, and its lip lift (see _spine_depth()). All three basins share
centerline_x()."""


@functools.cache
def keypad_recesses():
    """{name: Recess} for the three dishes the merged front-face recess is
    built from: the grid, the second island, and the wheel, in that order along
    y and disjoint in y.

    Each is a superellipse of its own exponent about its own centre, with a
    depth that is zero on that curve and greatest at the centre. They are not
    separate cuts: keypad_necks() bridges them into one recess and
    recess_spine() is the merged field. What survives per dish is the outboard
    half of its rim, its own depth, and its own deepest point.

    The two keyed recesses are sized to *bound* their coverage box rather than
    to be inscribed in it. A superellipse inscribed in a box touches it only at
    the four edge midpoints and passes well inside the corners, which on this
    layout would put the rim straight through the four corner keys' own holes.
    Growing both half axes by 2^(1/n) is what puts the box's corners on the
    curve instead, and at n=4 that is about a fifth.

    Except in x on this board, where that reaches inside KEYPAD_EDGE_MARGIN.
    The x half axis is capped there and the y one is left alone rather than
    both being scaled back together: the cap costs dish beyond the coverage
    box's corners, and taking it out of one axis leaves more of the margin
    around the corner keys themselves than taking it out of both would. The
    same cap applies in y, which no basin reaches on this board.

    The wheel's is not sized off a coverage box at all. It has no keys under
    it, so its half axes are stated outright, WHEEL_BASIN_SPREAD past the bore on
    each axis and square, and what the bore does not swallow is the seat ring
    around the knob. WHEEL_RIM_LEDGE used to be that spread and is only the floor
    now: sizing the basin on the clearance minimum is what left the ring as
    narrow as the minimum. Its full axis rounding gives the cardinal axes
    circular curvature. WHEEL_SQUIRCLE_N keeps exact superellipse reach on the
    diagonals.

    That sizing rule still delivers WHEEL_RIM_LEDGE at every angle, and it does
    so for the same reason at either exponent. Above n=2 a superellipse's own
    axes are where it comes closest to its centre, so the half axis *is* the
    clearance, and the diagonals only ever stand further out. Below n=2 that
    inverts and the rule would stop holding, which is why check.py measures the
    clearance around the whole curve rather than trusting the arithmetic.
    """
    keyed = params.KEYPAD_SQUIRCLE_N
    grow = 2 ** (1 / keyed)
    ex0, ey0, ex1, ey1 = EXTERIOR
    cx = centerline_x()
    room_x = min(cx - ex0, ex1 - cx) - params.KEYPAD_EDGE_MARGIN

    def room_y(cy):
        return min(cy - ey0, ey1 - cy) - params.KEYPAD_EDGE_MARGIN

    soft = {
        "grid": "KEYPAD_RIM_SOFT",
        "second": "KEYPAD_RIM_SOFT_2",
        "wheel": "WHEEL_RIM_SOFT",
    }
    out = {}
    for name, x0, y0, x1, y1 in keypad_coverage():
        cy = (y0 + y1) / 2
        depth = params.KEYPAD_DISH_DEPTH_2 if name == "second" else params.KEYPAD_DISH_DEPTH
        out[name] = Recess(
            name,
            cy,
            min((x1 - x0) / 2 * grow, room_x),
            min((y1 - y0) / 2 * grow, room_y(cy)),
            depth,
            keyed,
            0.0,
            getattr(params, soft[name]),
            params.KEYPAD_LIP_LIFT,
        )
    _, wy = board.wheel_center()
    half = WHEEL_OPENING_R + params.WHEEL_BASIN_SPREAD
    out["wheel"] = Recess(
        "wheel",
        wy,
        min(half, room_x),
        min(half, room_y(wy)),
        params.WHEEL_DISH_DEPTH,
        params.WHEEL_SQUIRCLE_N,
        1.0,
        getattr(params, soft["wheel"]),
        0.0,
    )
    for recess in out.values():
        if not 0.0 <= recess.soft < recess.depth:
            raise ValueError(
                f"{soft[recess.name]} {recess.soft:.2f} must be at least zero and "
                f"less than the {recess.name} basin's depth {recess.depth:.2f}, "
                f"or the dish centre loses depth"
            )
    if not 0.0 <= params.KEYPAD_LIP_LIFT <= 1.0:
        raise ValueError(
            f"KEYPAD_LIP_LIFT {params.KEYPAD_LIP_LIFT:.2f} must be from zero to "
            "one, or the key dish floors rise above the face"
        )
    return {name: out[name] for name in sorted(out, key=lambda n: out[n].cy)}


def recess_span():
    """(y0, y1) the merged recess runs between: the outboard rim of the first
    dish to the outboard rim of the last."""
    dishes = list(keypad_recesses().values())
    return dishes[0].cy - dishes[0].ay, dishes[-1].cy + dishes[-1].ay


def _level(x, v, n, rounding):
    """How far out the normalized point (x, v) = (|dx/ax|, |dy/ay|) sits in a
    basin: zero at its centre and one on its rim.

    With no rounding it is the superellipse level (x^n + v^n)^(1/n). The
    rounding blends the outline's radius toward the unit circle by cos^2 of
    twice the point's angle. As a result, the curvature on each axis is
    circular and the reach on the diagonals stays the superellipse's own."""
    h = math.hypot(x, v)
    if h == 0.0:
        return 0.0
    squircle = h / (x**n + v**n) ** (1 / n)
    blend = rounding * ((x * x - v * v) / (h * h)) ** 2
    return h / (squircle + blend * (1.0 - squircle))


def _rim_x(v, n, rounding):
    """Half width of a basin's plan outline at v = |dy/ay|, over its x half
    axis: where _level() reaches one. A plain superellipse has a closed form.
    A rounded one is bisected, its rim lying inside 2^(1/2 - 1/n)."""
    if v >= 1.0:
        return 0.0
    if rounding == 0.0:
        return (1.0 - v**n) ** (1 / n)
    lo, hi = 0.0, 2 ** (0.5 - 1 / n)
    for _ in range(52):
        mid = (lo + hi) / 2
        if _level(mid, v, n, rounding) < 1.0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


Spine = namedtuple("Spine", "width depth shape n rounding edge soft lift")
"""Everything the cross-section at one y needs: the half width, the depth on
the centerline, the shape |dy/ay|^n, the exponent, the axis rounding, the half
width over the x half axis, the soft rim depth, and the lip lift."""

SPINE_LIMITS = (
    (0.0, math.inf),
    (0.0, math.inf),
    (0.0, 1.0),
    (2.0, math.inf),
    (0.0, 1.0),
    (0.0, math.inf),
    (0.0, math.inf),
    (0.0, 1.0),
)
"""The range each Spine field of a neck is held to. A cubic with end slopes
can overshoot its two ends."""


def _basin_spine(recess, y):
    """One basin's own Spine at y.

    The shape is the only thing besides the depth, the half width and the
    exponent that the basin's cross-section depends on. That is what lets the
    merged field be exact inside a basin and still be built from one Spine per
    station. The centerline depth is the superellipse's own sag: at dx=0 the
    exponent drops out and the profile is a plain circular arc in |dy/ay|."""
    v = min(abs(y - recess.cy) / recess.ay, 1.0)
    edge = _rim_x(v, recess.n, recess.rounding)
    return Spine(
        recess.ax * edge,
        recess.depth * math.sqrt(max(0.0, 1.0 - v * v)),
        v**recess.n,
        recess.n,
        recess.rounding,
        edge,
        recess.soft,
        recess.lift,
    )


def wheel_basin_width(y):
    """Half width of the unjoined wheel basin outline at y."""
    return _basin_spine(keypad_recesses()["wheel"], y).width


SLOPE_STEP = 1e-6
"""Step the junction slopes are read off the basin's Spine with, by central
difference rather than by differentiating each field by hand. At this step
the slope is right to about a part in a million, so the tangent break it leaves
at a junction is nine orders of magnitude under a print layer; check.py
measures the continuity rather than trusting it."""


def _basin_slope(recess, y):
    """d/dy of one basin's Spine at y. The fields that are constant in a basin
    come out exactly zero."""
    above = _basin_spine(recess, y + SLOPE_STEP)
    below = _basin_spine(recess, y - SLOPE_STEP)
    return Spine(*((a - b) / (2 * SLOPE_STEP) for a, b in zip(above, below)))


Neck = namedtuple("Neck", "name lower upper reach y0 y1 ends floor")
"""One join between two basins: which two, how far into each it reaches (a pair,
lower then upper), and the two y stations the bridge runs between. `ends` is
the lower basin's Spine and its slope at y0, then the upper basin's at y1.
`floor` is the centreline depth across the join, see _neck_floor()."""


KEY_ROW_FLATTEN = 3.0
"""How far in from its key row nearest a neck a keyed basin's centreline floor
turns flat. The basin's own floor still climbs about 0.02 per mm at that row,
and over this length the turn stays gentle and inside the row's counterbores."""


def _depth_and_slope(recess, y):
    return _basin_spine(recess, y).depth, _basin_slope(recess, y).depth


def _piece(ya, da, ma, yb, db, mb):
    """A Hermite piece (y0, y1, d0, m0, d1, m1) of depth, in y order."""
    return (ya, yb, da, ma, db, mb) if ya < yb else (yb, ya, db, mb, da, ma)


def _neck_floor(lower, upper):
    """[(y0, y1, d0, m0, d1, m1)]: the two Hermite pieces, in y order, that the
    centreline depth follows across the join of a keyed basin and the wheel
    basin.

    The floor must not rise between the two basins. Each basin's own depth falls
    toward its rim, so a bridge between those two ends leaves a ridge across the
    join. Here the keyed basin's floor turns flat at its key row nearest the
    wheel, over KEY_ROW_FLATTEN. From that row the depth grows as the cube of
    the distance, so the floor leaves the row flat and then only falls. The
    cube meets the wheel basin's own profile at the point where its end slope
    equals the wheel's own slope. On this board that point is inside the bore.
    The plan outline does not change, because only the depth is bridged."""
    keyed, wheel = (upper, lower) if lower.name == "wheel" else (lower, upper)
    toward = 1.0 if wheel.cy > keyed.cy else -1.0
    rows = [board.components()[ref][1] for ref in island_refs(keyed.name)]
    row = max(rows) if toward > 0 else min(rows)
    start = row - toward * min(KEY_ROW_FLATTEN, abs(row - keyed.cy))
    level = _basin_spine(keyed, row).depth
    if _basin_spine(wheel, wheel.cy).depth <= level:
        raise ValueError(
            f"the wheel basin must be deeper than the {keyed.name} basin's key "
            "row, or the floor across their join cannot fall into the wheel"
        )

    def short(y):
        depth, slope = _depth_and_slope(wheel, y)
        return slope * (y - row) > 3 * (depth - level)

    near, far = row, wheel.cy
    for _ in range(60):
        mid = (near + far) / 2
        near, far = (mid, far) if short(mid) else (near, mid)
    meet = (near + far) / 2
    return sorted(
        [
            _piece(start, *_depth_and_slope(keyed, start), row, level, 0.0),
            _piece(row, level, 0.0, meet, *_depth_and_slope(wheel, meet)),
        ]
    )


@functools.cache
def keypad_necks():
    """[Neck] joining consecutive dishes along the spine, one per adjacent pair.

    A join starts each basin's own KEYPAD_JOIN_REACH inside that basin's rim, so
    the bridge has a finite slope to match at both ends and the two ends can be
    reached differently. Matching at the rims themselves is not possible: the
    sag's tangent there is vertical, and a bridge leaving a rim at a vertical
    tangent dives straight through zero.

    Where the bridge starts inside a basin, that basin's own inboard rim stops
    existing. That is the point of the merge, and it is why only the outboard
    halves of the outer two rims are still the superellipse. It is also what the
    reach buys: the further in it starts, the more width the outline has to turn
    through and the rounder the join reads.
    """
    dishes = list(keypad_recesses().values())
    out = []
    for lower, upper in zip(dishes, dishes[1:]):
        for recess in (lower, upper):
            if recess.name not in params.KEYPAD_JOIN_REACH:
                raise ValueError(
                    f"no KEYPAD_JOIN_REACH entry for the {recess.name} basin: it "
                    "was renamed and how far a join may reach into it is unstated"
                )
        reach = (
            params.KEYPAD_JOIN_REACH[lower.name],
            params.KEYPAD_JOIN_REACH[upper.name],
        )
        y0 = lower.cy + lower.ay - reach[0]
        y1 = upper.cy - upper.ay + reach[1]
        ends = (
            _basin_spine(lower, y0),
            _basin_slope(lower, y0),
            _basin_spine(upper, y1),
            _basin_slope(upper, y1),
        )
        name = f"{lower.name}-{upper.name}"
        floor = _neck_floor(lower, upper)
        out.append(Neck(name, lower, upper, reach, y0, y1, ends, floor))
    return out


NECK_WAIST_SAMPLES = 400
"""How finely a join is walked to find its own waist and its own radius. Both
fall out of the bridge rather than being set, so both are measured."""


def _neck_walk(neck):
    """[(y, half width)] at NECK_WAIST_SAMPLES even steps across one join, both
    ends included."""
    span = neck.y1 - neck.y0
    count = NECK_WAIST_SAMPLES
    ys = [neck.y0 + span * i / count for i in range(count + 1)]
    return [(y, recess_spine(y).width) for y in ys]


def neck_waist(neck):
    """(y, half_width, depth) at the narrowest point of one join.

    Measured, not set. The bridge is a single cubic from one dish's width to the
    other's, so where it is narrowest and how narrow that is are whatever the
    two ends and the reach leave.
    """
    width, y = min((width, y) for y, width in _neck_walk(neck))
    return y, width, face_depth_at(centerline_x(), y)


def neck_radius(neck):
    """Tightest radius the plan outline turns through anywhere in one join.

    This is what "rounder" means and it is the number to read when changing a
    reach. The outline is x = centerline_x() +/- the spine's own width, so its
    curvature is the width function's, and a join that pinches shows up here as
    a small radius long before it shows up as a narrow waist.
    """
    widths = [width for _, width in _neck_walk(neck)]
    step = (neck.y1 - neck.y0) / NECK_WAIST_SAMPLES
    tightest = math.inf
    for i in range(2, NECK_WAIST_SAMPLES - 1):
        first = (widths[i + 1] - widths[i - 1]) / (2 * step)
        second = (widths[i + 1] - 2 * widths[i] + widths[i - 1]) / step**2
        if abs(second) > 1e-12:
            tightest = min(tightest, (1 + first * first) ** 1.5 / abs(second))
    return tightest


def _hermite(t, p0, m0, p1, m1, span):
    """Cubic Hermite on [0, 1], with the end slopes given per unit y and the
    interval's own length so they can be."""
    return (
        (2 * t**3 - 3 * t**2 + 1) * p0
        + (t**3 - 2 * t**2 + t) * span * m0
        + (-2 * t**3 + 3 * t**2) * p1
        + (t**3 - t**2) * span * m1
    )


def recess_spine(y):
    """The Spine at y: everything the cross-section at that station needs.

    Inside a dish's body it is that dish's own _basin_spine(). Inside a neck,
    each field but the depth is one Hermite cubic across the whole join. The
    cubic matches the value and the slope of each basin at its end of the join,
    so the merged field is C1 across a junction rather than only continuous.
    The exponent, the axis rounding, the soft rim and the lip lift are constant
    in a basin, so they leave either end with zero slope. The section then morphs from one
    basin's curve to the other's without a tangent break of its own.

    The depth follows the neck's own floor instead (_neck_floor()), from the
    key row nearest the wheel into the wheel basin, so the floor does not rise
    between the two. It is C1 as well.

    The outline has no waypoint of its own: it turns from one rim into the
    other. What the waist comes out as is measured (neck_waist()) and bounded
    from below (KEYPAD_NECK_MIN) rather than set.

    Joins are tested first because their intervals deliberately reach inside the
    dishes they bridge.
    """
    spine = _plain_spine(y)
    for neck in keypad_necks():
        for y0, y1, *ends in neck.floor:
            if y0 <= y <= y1:
                depth = _hermite((y - y0) / (y1 - y0), *ends, y1 - y0)
                return spine._replace(depth=max(depth, 0.0))
        if neck.y0 <= y <= neck.y1:
            side = neck.lower if y < neck.floor[0][0] else neck.upper
            return spine._replace(depth=_basin_spine(side, y).depth)
    return spine


def _plain_spine(y):
    """recess_spine() before a neck's floor sets the depth."""
    for neck in keypad_necks():
        if neck.y0 <= y <= neck.y1:
            span = neck.y1 - neck.y0
            t = (y - neck.y0) / span
            return Spine(
                *(
                    min(max(_hermite(t, *ends, span), lo), hi)
                    for *ends, (lo, hi) in zip(*neck.ends, SPINE_LIMITS)
                )
            )
    for recess in keypad_recesses().values():
        if abs(y - recess.cy) <= recess.ay:
            return _basin_spine(recess, y)
    return Spine(0.0, 0.0, 1.0, params.KEYPAD_SQUIRCLE_N, 0.0, 0.0, 0.0, 0.0)


def _cross(spine, u):
    """The cross-section profile across x, normalised to one on the centerline
    and zero at the rim: u is |dx| over the local half width.

    This is the basin's own section rather than a shape of its own, which is
    what makes the merged field exactly the basin's own field inside a basin
    body. With v = shape^(1/n), the point sits at (u * edge, v) and the rim at
    (edge, v). Their _level() values rho and rim give the section
    sqrt((rim^2 - rho^2) / (rim^2 - v^2)). Inside a basin the rim level is one,
    so depth * _cross() is the basin's own depth * sqrt(1 - rho^2).
    """
    if u >= 1.0:
        return 0.0
    _, _, shape, n, rounding, edge, _, _ = spine
    v = shape ** (1 / n)
    rim = _level(edge, v, n, rounding)
    span = rim * rim - v * v
    if span <= 0.0:
        return 0.0
    rho = _level(u * edge, v, n, rounding)
    return math.sqrt(max(0.0, rim * rim - rho * rho) / span)


def face_depth_at(x, y):
    """The merged recess's depth field at (x, y): how far its floor sits below
    the built face, stack.face_z(). It is zero outside the start of the rim
    chamfer's top round, RECESS_CHAMFER_ROUND_OUT outside the rim.

    Every basin is cut down from that face, and the dish's own zero contour is
    the rim, the recess_outline() plan outline. The face lowers each
    floor by its own drop off the crown, but it does not move the rim. In the
    two key basins, the lip lift gives part of that drop back, see
    _spine_depth(). The soft rim roll, _soft_rim(), is set to zero, because
    the rim chamfer replaces it.

    The one piece of recess arithmetic in the model. The cutter is built from it,
    check.py measures the built solid against it, and mic.py opens the inlet at
    whatever it says the floor is over the board's acoustic port, so none of
    the three can drift from the others.

    Within RECESS_CHAMFER_W inside the rim, the depth is the rim chamfer's
    (_cut_floor()). In each section normal to the rim, a round leaves the
    face at the rim for RECESS_CHAMFER_ROUND_W, and a second round meets the
    dish floor RECESS_CHAMFER_W in, RECESS_CHAMFER_INNER_ROUND_W wide
    (_rim_section()). keypad_recess() cuts both under one smooth floor.
    """
    return _field_depth(recess_spine(y), x, y)


def _field_depth(spine, x, y):
    """face_depth_at() at (x, y), from a recess_spine(y) result already in hand:
    the chamfer's depth from where its top round leaves the face to the
    chamfer's inner edge, the dish's own depth inside that edge, and zero
    outside the top round's start."""
    width, out = params.RECESS_CHAMFER_W, params.RECESS_CHAMFER_ROUND_OUT
    if width <= 0.0:
        raise ValueError("RECESS_CHAMFER_W is zero, and the recess needs its rim chamfer")
    y0, y1 = recess_span()
    if not y0 - out < y < y1 + out or abs(x - centerline_x()) >= _rim_widest() + out:
        return 0.0
    s, px, py, nx, ny = _rim_signed(spine, x, y)
    if s <= -out:
        return 0.0
    if s >= width:
        return _spine_depth(spine, x, y, 0.0)
    return max(0.0, face_z(x, y) - _rim_section(px, py, nx, ny)(s))


RIM_SAMPLES = 40001
"""Stations along y that _rim_loop() reads the rim's half width at. They
crowd toward both tips, where the rim turns fastest."""

RIM_STEP = 0.004
"""Arc length between two points of _rim_loop(). The polyline then stands
less than a nanometre off the rim."""


def _rim_widest():
    """Largest half width of the rim."""
    return max(recess.ax for recess in keypad_recesses().values())


@functools.cache
def _rim_loop():
    """(points, tree): the rim of the merged recess as a closed polyline at
    even arc length, counter-clockwise, and a KD-tree of its points.

    The rim is the dish's own zero contour: recess_spine(y).width either side
    of the centerline, between the two tips of recess_span(). The chamfer's
    sections stand on this line, not on the polygon of recess_outline(), so
    the chamfer has no corner at a station."""
    import numpy as np
    from scipy.spatial import cKDTree

    cx = centerline_x()
    y0, y1 = recess_span()
    turn = np.linspace(0.0, math.pi, RIM_SAMPLES)
    ys = (y0 + y1) / 2 - (y1 - y0) / 2 * np.cos(turn)
    ys[0], ys[-1] = y0, y1
    widths = np.array([recess_spine(float(y)).width for y in ys])
    widths[0] = widths[-1] = 0.0
    loop = np.concatenate(
        [
            np.column_stack([cx + widths, ys]),
            np.column_stack([cx - widths[-2:0:-1], ys[-2:0:-1]]),
        ]
    )
    closed = np.vstack([loop, loop[:1]])
    steps = np.diff(closed, axis=0)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(steps[:, 0], steps[:, 1]))])
    even = np.linspace(0.0, s[-1], int(s[-1] / RIM_STEP), endpoint=False)
    points = np.column_stack(
        [np.interp(even, s, closed[:, 0]), np.interp(even, s, closed[:, 1])]
    )
    return tuple(map(tuple, points.tolist())), cKDTree(points)


def _rim_foot(x, y):
    """(distance, px, py, tx, ty): the point of _rim_loop() nearest to (x, y)
    and the unit tangent of its segment, counter-clockwise."""
    points, tree = _rim_loop()
    nearest = int(tree.query((x, y))[1])
    best = None
    for j in (nearest - 1, nearest):
        ax, ay = points[j]
        bx, by = points[(j + 1) % len(points)]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        t = min(max(((x - ax) * dx + (y - ay) * dy) / (length * length), 0.0), 1.0)
        px, py = ax + t * dx, ay + t * dy
        d = math.hypot(x - px, y - py)
        if best is None or d < best[0]:
            best = (d, px, py, dx / length, dy / length)
    return best


RIM_ON = 1e-6
"""Under this distance from the rim, a point takes the rim's own normal. The
direction from the foot to the point is not defined on the rim itself."""


def _rim_signed(spine, x, y):
    """(s, px, py, nx, ny) for (x, y), from a recess_spine(y) result already
    in hand: its distance s from the rim, negative outside, its nearest rim
    point, and the inward normal of the section through both."""
    d, px, py, tx, ty = _rim_foot(x, y)
    inside = spine.width > 0.0 and abs(x - centerline_x()) < spine.width
    if d < RIM_ON:
        return (d if inside else -d), px, py, -ty, tx
    sign = 1.0 if inside else -1.0
    return sign * d, px, py, sign * (x - px) / d, sign * (y - py) / d


def _spine_depth(spine, x, y, least=None):
    """The dish's own depth at (x, y), from a recess_spine(y) result already in
    hand, with no rim chamfer. A softened depth under `least`, RIM_DEPTH_MIN by
    default, is zero. The recess cutter reads it with no cutoff.

    The lip lift then multiplies the softened depth by one less spine.lift
    times _lip_rise(). The floor then sits closer to the face toward the side
    walls, so a key dish has a crest near its outer key columns. The
    cutoff reads the depth before the lift, so the rim does not move."""
    if spine.width <= 0.0 or spine.depth <= 0.0:
        return 0.0
    dx = abs(x - centerline_x())
    soft = _soft_rim(spine.depth * _cross(spine, dx / spine.width), spine.soft)
    if soft < (RIM_DEPTH_MIN if least is None else least):
        return 0.0
    if spine.lift <= 0.0:
        return soft
    return soft * (1.0 - spine.lift * _lip_rise(dx, y))


def _lip_rise(dx, y):
    """Smoothstep, from zero on the centerline to one at and past
    KEYPAD_LIP_CREST, of the face drop at dx from the centerline over the drop
    at KEYPAD_LIP_CREST. The drop is read at the same y, so the rise follows
    the superellipse and not dx itself."""
    cx = centerline_x()
    crown = face_z(cx, y)
    reach = crown - face_z(cx + params.KEYPAD_LIP_CREST, y)
    if reach <= 1e-9:
        return 1.0
    t = min(max((crown - face_z(cx + dx, y)) / reach, 0.0), 1.0)
    return t * t * (3.0 - 2.0 * t)


RIM_DEPTH_MIN = 0.005
"""Least dish depth that _spine_depth() keeps by default. A softened depth
under this is zero.

recess_stations() reads the dish with this cutoff where it places the stations
of recess_outline(). The recess cutter and face_depth_at() read the dish with
no cutoff, because the rim chamfer replaces the dish near the rim."""


def _soft_rim(d, c):
    """Depth d with its last c rolled into the face: d^3 (3c - 2d) / c^3 below
    c, and d itself from c down.

    The plain section meets its rim with a vertical tangent. This map has value
    c and slope one at d = c, and it goes as 3 d^3 / c^2 near zero. As a
    result, the floor meets the face with zero slope, and nothing deeper than c
    changes. Every basin has its own c, and the necks blend between them. See
    WHEEL_RIM_SOFT."""
    if c <= 0.0 or d >= c:
        return d
    return d**3 * (3 * c - 2 * d) / c**3


def face_floor_at(x, y):
    """The z of the built recessed front's outer surface at (x, y): the depth
    field under the built face. It is the face itself outside the rim, the
    rim chamfer just inside it, and the dish further in. It is never above
    the face, because every basin is cut down from the face."""
    return face_z(x, y) - face_depth_at(x, y)


FLOOR_OVER_SAMPLES = 80
"""How finely face_floor_over() walks each axis across a footprint. Over a
counterbore's own width it puts the samples about 0.15 apart. Five times as
many rows moves no land by more than a nanometre."""


def face_floor_over(x, y, half):
    """Lowest the built surface gets anywhere over an axis-aligned square of
    side 2*half centred at (x, y).

    The surface is the built face less the depth field, the rim chamfer's
    depth near the rim and the dish further in. Across x the face falls away from the
    crown and the dish gets shallower away from the centerline. As a result,
    the lowest point can be inside the square, so both axes are walked. The
    centerline is added to the x samples, because the dish is deepest there.
    """
    cx = centerline_x()
    count = FLOOR_OVER_SAMPLES
    steps = [2 * half * i / count - half for i in range(count + 1)]
    xs = [x + step for step in steps]
    if x - half < cx < x + half:
        xs.append(cx)
    lowest = math.inf
    for py in (y + step for step in steps):
        spine = recess_spine(py)
        lowest = min(
            lowest, *(face_z(px, py) - _field_depth(spine, px, py) for px in xs)
        )
    return lowest


def face_plan_margin(x, y, half, samples=None):
    """Least recess left in plan between a keycap counterbore of side 2*half
    centred at (x, y) and the merged rim, measured across the recess.

    The counterbore is a superellipse of KEY_SQUIRCLE_N, the cap chain's own
    exponent, so it is sampled as one rather than as the rounded square it used
    to be. That tightens the reading rather than loosening it: a superellipse
    pulls in from a rounded square's corner, so the hole's outermost point is
    nearer the centre than it was. The exponent is the caps' rather than the
    rim's because it is a cap-chain width being measured; the two were one
    number until the caps got their flanks bowed out.

    What a key hole actually has to satisfy. KEYPAD_MARGIN is stated on the
    coverage box's own edges, and the superellipse bounding that box reaches
    further than the box on the axes and less far at the corners, so the margin
    a corner key really gets is neither of those numbers and has to be
    measured. The rim is x = centerline_x() +/- recess_spine()'s own width, so
    the distance to it across the recess is that width less the point's own
    offset; negative means the rim runs through the hole, and a point past
    either end of the spine reads negative because the width there is zero.
    """
    cx = centerline_x()
    count = params.KEY_SQUIRCLE_POINTS if samples is None else samples
    outline = _squircle_points(x, y, half, half, params.KEY_SQUIRCLE_N, count)
    return min(recess_spine(py).width - abs(px - cx) for px, py in outline)


RING_RELIEF_ANGLES = 720
RING_RELIEF_RADII = 21
"""How the shell over the flange relief is walked, round the wheel and out
along the radius. The face falls along the arc and across it, so neither axis
alone finds the thinnest point."""


@functools.cache
def ring_relief_roof_left():
    """Thinnest shell left over the ceiling of led_ring_flange_relief(), face side.

    This is the one wall the recessed front still keeps over the LED ring. The
    insert's flange stands under it, so it is also the insert's retention.

    The ceiling is flat, PCBWAY_ASSEMBLY_CLEARANCE over the flange top. So the
    wall is thinnest where the built face dishes lowest over the annulus from
    led_ring_face_r() out to the relief. That is near the X axis, where the
    wheel basin runs closest to the bore.
    """
    wx, wy = board.wheel_center()
    clearance = params.PCBWAY_ASSEMBLY_CLEARANCE
    ceiling = led_ring_flange_z()[1] + clearance
    r0 = led_ring_face_r()
    r1 = led_ring_flange_outer_r() + clearance
    thinnest = math.inf
    for i in range(RING_RELIEF_ANGLES):
        a = 2 * math.pi * i / RING_RELIEF_ANGLES
        for j in range(RING_RELIEF_RADII):
            r = r0 + (r1 - r0) * j / (RING_RELIEF_RADII - 1)
            x, y = wx + r * math.cos(a), wy + r * math.sin(a)
            thinnest = min(thinnest, face_floor_at(x, y) - ceiling)
    return thinnest


LEDGE_SAMPLES = 2000
"""Points the merged rim is walked at when measuring its clearance from the
wheel opening's bore. Dense because the closest approach is on the wheel
basin's own flanks, where the rim runs nearly parallel to the bore and the
minimum is shallow in y."""


def wheel_ledge_left():
    """Closest the merged rim comes to the wheel opening's bore, radially.

    Measured on the built spine rather than on the wheel basin's own formula,
    so it answers for the joins as well: their bridges take over the outline
    either side of the basin and are free to run somewhere the formula says
    nothing about. Negative would mean the rim crossing into the bore, which
    would put a step in the seat instead of a dished ring.

    It used to read a hundredth under WHEEL_RIM_LEDGE, the basin having been
    sized on exactly that clearance; WHEEL_BASIN_SPREAD sizes it now and this
    stands well clear. The hundredth is still there and TOLERANCE still absorbs
    it: the basin is centred on the shared centreline while the bore is centred
    on the wheel's own centre, and centerline_x() averages the two apart by that
    much.
    """
    cx = centerline_x()
    wx, wy = board.wheel_center()
    y0, y1 = recess_span()
    best = float("inf")
    for i in range(LEDGE_SAMPLES + 1):
        y = y0 + (y1 - y0) * i / LEDGE_SAMPLES
        width = recess_spine(y).width
        if width <= 0:
            continue
        for x in (cx - width, cx + width):
            best = min(best, math.hypot(x - wx, y - wy) - WHEEL_OPENING_R)
    return best


def _base_stations():
    """The y values recess_stations() refines, sorted.

    Per dish, stations at the superellipse's own parameter rather than at even
    steps in y: both the half width and the depth turn fastest at a rim and
    barely at all in the middle, and even steps in the parameter put the
    stations where the turning is. The outermost is KEYPAD_TIP_WIDTH of a half
    axis wide rather than a point, since a degenerate section is what makes a
    loft come back non-manifold; the superellipse's own end is flat to within
    microns over that width, so the blunt tip it leaves is faithful rather than
    a compromise.

    Plus even steps across each neck, and the ends of each neck's floor pieces,
    where the floor's curvature steps. Stations closer than STATION_GAP_MIN
    merge into one, but the two tips stay where they are.
    """
    count = params.KEYPAD_RECESS_STATIONS
    ys = set()
    for recess in keypad_recesses().values():
        n = recess.n
        offsets = [
            recess.ay * math.sin((math.pi / 2) * k / count) ** (2 / n)
            for k in range(count)
        ]
        offsets.append(recess.ay * (1 - params.KEYPAD_TIP_WIDTH**n) ** (1 / n))
        for dy in offsets:
            ys.add(recess.cy + dy)
            ys.add(recess.cy - dy)
    for neck in keypad_necks():
        steps = params.KEYPAD_NECK_STATIONS
        ys.update(neck.y0 + (neck.y1 - neck.y0) * i / steps for i in range(steps + 1))
        ys.update(y for piece in neck.floor for y in piece[:2])
    ys = sorted(ys)
    out = [ys[0]]
    for y in ys[1:-1]:
        if y - out[-1] >= STATION_GAP_MIN and ys[-1] - y >= STATION_GAP_MIN:
            out.append(y)
    return out + [ys[-1]]


PROFILE_SAMPLES = 800
"""Points each base station is sampled at to place the profile points."""


@functools.cache
def _profile_u():
    """The u = dx / half width of each profile point, rim to rim, that every
    station uses: KEYPAD_PROFILE_POINTS + 1 values from -1 to 1.

    Half of the points go by arc length and half by how far the floor turns.
    The arc length and the turn at each u are the most any base station has
    there, mirrored about the centerline. One set for every station keeps each
    ruling of the loft at one u, so no patch twists where two stations would
    have placed their points differently."""
    count = PROFILE_SAMPLES
    dense = [math.sin(-math.pi / 2 + math.pi * k / count) for k in range(count + 1)]
    length = [0.0] * count
    turn = [0.0] * (count + 1)
    for y in _base_stations():
        points = _floor_points(y, dense)
        width = max(recess_spine(y).width, SECTION_MIN_WIDTH)
        angles = []
        for k in range(count):
            (xa, _, za), (xb, _, zb) = points[k], points[k + 1]
            length[k] = max(length[k], math.hypot(xb - xa, zb - za) / width)
            angles.append(math.atan2(zb - za, xb - xa))
        for k in range(1, count):
            turn[k] = max(turn[k], abs(angles[k] - angles[k - 1]))
    weight = [
        length[k] / sum(length) + (turn[k] + turn[k + 1]) / sum(turn)
        for k in range(count)
    ]
    weight = [(w + v) / 2 for w, v in zip(weight, reversed(weight))]
    total = [0.0]
    for w in weight:
        total.append(total[-1] + w)
    out = []
    for i in range(1, params.KEYPAD_PROFILE_POINTS):
        target = total[-1] * i / params.KEYPAD_PROFILE_POINTS
        k = bisect.bisect_left(total, target)
        f = (target - total[k - 1]) / (total[k] - total[k - 1])
        out.append(dense[k - 1] + f * (dense[k] - dense[k - 1]))
    return (-1.0, *out, 1.0)


def _floor_points(y, us):
    """[(x, y, z)] of the floor at station y at each u: the built face less the
    softened depth after the lip lift, with no RIM_DEPTH_MIN cut."""
    spine = recess_spine(y)
    width = max(spine.width, SECTION_MIN_WIDTH)
    xs = [centerline_x() + u * width for u in us]
    return [(x, y, face_z(x, y) - _spine_depth(spine, x, y, 0.0)) for x in xs]


FACET_ANGLE = 2.0
"""Largest angle, in degrees, the loft may leave between the normals of two
neighbouring patches across a station, or between two corners of one patch.
recess_stations() halves every span that leaves more."""

STATION_GAP_MIN = 0.025
"""Closest two stations may sit. recess_stations() does not halve a span
shorter than twice this, so no loft face becomes a sliver."""


def _patch_normal(p00, p10, p01, p11, u, v):
    """Unit normal of the ruled patch on four corners at (u, v): u runs from
    p00 to p10 across a station, v from p00 to p01 along y."""
    su = [(1 - v) * (b - a) + v * (d - c) for a, b, c, d in zip(p00, p10, p01, p11)]
    sv = [(1 - u) * (c - a) + u * (d - b) for a, b, c, d in zip(p00, p10, p01, p11)]
    n = (
        su[1] * sv[2] - su[2] * sv[1],
        su[2] * sv[0] - su[0] * sv[2],
        su[0] * sv[1] - su[1] * sv[0],
    )
    size = math.sqrt(sum(c * c for c in n)) or 1.0
    return [c / size for c in n]


def _angle(a, b):
    return math.acos(max(-1.0, min(1.0, sum(p * q for p, q in zip(a, b)))))


def _crease(a, m, b):
    """Largest angle at section m between the patches from a to m and m to b."""
    return max(
        _angle(
            _patch_normal(a[k], a[k + 1], m[k], m[k + 1], 0.5, 1.0),
            _patch_normal(m[k], m[k + 1], b[k], b[k + 1], 0.5, 0.0),
        )
        for k in range(len(m) - 1)
    )


def _twist(a, b):
    """Largest angle between opposite corners of a patch from a to b."""
    worst = 0.0
    for k in range(len(a) - 1):
        corners = (a[k], a[k + 1], b[k], b[k + 1])
        for (u, v), (s, t) in (((0, 0), (1, 1)), ((1, 0), (0, 1))):
            n0 = _patch_normal(*corners, u, v)
            worst = max(worst, _angle(n0, _patch_normal(*corners, s, t)))
    return worst


@functools.cache
def recess_stations():
    """The y values the merged recess is lofted through, sorted.

    It starts from _base_stations(). Then it halves each span whose patches
    crease or twist more than FACET_ANGLE, or that shows such a crease at its
    midpoint. At a station that creases, it halves the spans on both sides.
    The rims, the end roll and the necks bend the floor fastest, so the
    new stations go there. It does not halve a span shorter than twice
    STATION_GAP_MIN.
    """
    ys = _base_stations()
    inner = _profile_u()[1:-1]
    section = functools.lru_cache(maxsize=None)(lambda y: _floor_points(y, inner))
    limit = math.radians(FACET_ANGLE)
    while True:
        split = set()
        for i, (ya, yb) in enumerate(zip(ys, ys[1:])):
            if yb - ya < 2 * STATION_GAP_MIN:
                continue
            a, b = section(ya), section(yb)
            if _twist(a, b) > limit or _crease(a, section((ya + yb) / 2), b) > limit:
                split.add(i)
        for i in range(1, len(ys) - 1):
            if _crease(section(ys[i - 1]), section(ys[i]), section(ys[i + 1])) > limit:
                split.update(
                    j for j in (i - 1, i) if ys[j + 1] - ys[j] >= 2 * STATION_GAP_MIN
                )
        if not split:
            return tuple(ys)
        ys = sorted(set(ys) | {(ys[i] + ys[i + 1]) / 2 for i in split})


SECTION_MIN_WIDTH = 0.01
"""Floor under a station's own half width, so one landing exactly on a rim
still makes a closed wire rather than a line and the loft has something to work
with. recess_stations() keeps every station KEYPAD_TIP_WIDTH of a half axis
clear of a rim, so this never fires on the present layout; it is here so that a
future station list cannot turn a loft into a crash."""


CUT_RAMP = 1.0
"""Curvature, per mm, of the cutter floor's rise above the face outside the
top round's start. The floor leaves the face there with the face's own slope,
so the cutter and the face do not run together past the rim."""

CUT_BLEND_START = 0.3
"""Distance outside the top round's start where the cutter's floor starts to
leave the face for CUT_FLAT_RISE."""

CUT_BLEND_END = 1.0
"""Distance outside the top round's start where the cutter's floor is flat.
It must not be more than KEYPAD_EDGE_MARGIN less RECESS_CHAMFER_ROUND_OUT, or
the floor still follows the face at a side wall, where the face is vertical."""

CUT_FLAT_RISE = 0.3
"""Height of the cutter's flat floor above the crown, SHELL_FRONT. It must be
less than MERGE, the height of the cutter's top."""

CUT_PAD = 0.5
"""Flat floor that the cutter keeps past CUT_BLEND_END on every side."""

RECESS_GRID = 0.125
"""Spacing, in mm, of the grid that the cutter's floor is interpolated on. At
this spacing the spline stands under 0.001 off the field on the dish and the
chamfer."""

RECESS_PATCH_SPANS = 8
"""Knot spans in each direction of one patch of the cutter's floor. See
FACE_PATCH_SPANS."""

RECESS_FIT_STRIDE = 5
"""_recess_spline() reads its fit at the centre of every cell this far apart
in both directions."""

RECESS_FIT_TOLERANCE = 0.0015
"""Largest error that _recess_spline() accepts on the surface that the cut
leaves. A parameter change that the grid cannot follow stops the build."""

RECESS_FIT_CLEAR = 0.002
"""Where the field stands at least this far above the face, the spline must
also stand above the face, or the cutter marks the face outside the rim."""


def _cut_floor(x, y):
    """z of the recess cutter's floor over (x, y).

    Inside the chamfer's inner edge it is the dish, face_z() less
    _spine_depth(). From there out to RECESS_CHAMFER_ROUND_OUT outside the rim
    it is the rim chamfer, _rim_section(), on the section through the nearest
    rim point. That section starts CHAMFER_RIM_LIFT above the face with the
    face's slope, so the floor crosses the face a little inside that start.

    Further out the floor is air. It rises from the face on a parabola of
    CUT_RAMP, and between CUT_BLEND_START and CUT_BLEND_END it goes over to a
    flat CUT_FLAT_RISE above the crown. The field has no step and no crease
    anywhere, so one spline can follow it."""
    spine = recess_spine(y)
    s, px, py, nx, ny = _rim_signed(spine, x, y)
    width, out = params.RECESS_CHAMFER_W, params.RECESS_CHAMFER_ROUND_OUT
    if s >= width:
        return face_z(x, y) - _spine_depth(spine, x, y, 0.0)
    if s > -out:
        return _rim_section(px, py, nx, ny)(s)
    e = -s - out
    flat = SHELL_FRONT + CUT_FLAT_RISE
    if e >= CUT_BLEND_END:
        return flat
    near = face_z(x, y) + CHAMFER_RIM_LIFT + CUT_RAMP * e * e / 2
    t = min(max((e - CUT_BLEND_START) / (CUT_BLEND_END - CUT_BLEND_START), 0.0), 1.0)
    return near + t * t * t * (t * (6 * t - 15) + 10) * (flat - near)


@functools.cache
def _recess_grid():
    """(xs, ys, heights): _cut_floor() on a grid of RECESS_GRID, heights[i][j]
    at (xs[i], ys[j]). The grid reaches CUT_PAD past the flat floor's start on
    every side of the rim."""
    import numpy as np

    if params.RECESS_CHAMFER_W <= 0.0:
        raise ValueError("RECESS_CHAMFER_W is zero, and the recess needs its rim chamfer")
    if CUT_BLEND_END > params.KEYPAD_EDGE_MARGIN - params.RECESS_CHAMFER_ROUND_OUT:
        raise ValueError(
            "the recess cutter's floor still follows the face at a side wall: "
            "CUT_BLEND_END is more than KEYPAD_EDGE_MARGIN less "
            "RECESS_CHAMFER_ROUND_OUT"
        )
    step = RECESS_GRID
    reach = params.RECESS_CHAMFER_ROUND_OUT + CUT_BLEND_END + CUT_PAD
    y0, y1 = recess_span()
    nx = math.ceil(2 * (_rim_widest() + reach) / step)
    ny = math.ceil((y1 - y0 + 2 * reach) / step)
    xs = centerline_x() - nx * step / 2 + step * np.arange(nx + 1)
    ys = (y0 + y1) / 2 - ny * step / 2 + step * np.arange(ny + 1)
    heights = np.array([[_cut_floor(float(x), float(y)) for y in ys] for x in xs])
    return xs, ys, heights


def recess_cut_span():
    """(x0, x1, y0, y1) of the recess cutter's plan, a rectangle."""
    xs, ys, _ = _recess_grid()
    return float(xs[0]), float(xs[-1]), float(ys[0]), float(ys[-1])


def recess_floor_min():
    """(z, x, y) of the lowest grid point of the recess cutter's floor.

    It is not always the deepest dish centre. The face can put a point of the
    chamfer near a side wall lower than any floor under the crown."""
    xs, ys, heights = _recess_grid()
    i, j = divmod(int(heights.argmin()), heights.shape[1])
    return float(heights[i, j]), float(xs[i]), float(ys[j])


@functools.cache
def _recess_spline():
    """The cubic spline surface z(x, y) through _recess_grid(), with its fit
    proven at cell centres, where an interpolant strays most.

    On the surface that the cut leaves, the spline must stand within
    RECESS_FIT_TOLERANCE of _cut_floor(). Where the field is RECESS_FIT_CLEAR
    or more above the face, the spline must be above the face too."""
    from scipy.interpolate import RectBivariateSpline

    xs, ys, heights = _recess_grid()
    spline = RectBivariateSpline(xs, ys, heights, kx=3, ky=3, s=0)
    step, stride = RECESS_GRID, RECESS_FIT_STRIDE
    for x in xs[stride // 2 : -1 : stride] + step / 2:
        for y in ys[stride // 2 : -1 : stride] + step / 2:
            x, y = float(x), float(y)
            want, got, face = _cut_floor(x, y), float(spline.ev(x, y)), face_z(x, y)
            if want < face and abs(got - want) > RECESS_FIT_TOLERANCE:
                raise ValueError(
                    f"the recess spline strays {got - want:+.4f} from its field "
                    f"at ({x:.2f}, {y:.2f}), more than RECESS_FIT_TOLERANCE "
                    f"{RECESS_FIT_TOLERANCE}"
                )
            if want >= face + RECESS_FIT_CLEAR and got <= face:
                raise ValueError(
                    f"the recess spline dips under the face outside the rim at "
                    f"({x:.2f}, {y:.2f})"
                )
    return spline


@cache.solid
def keypad_recess():
    """The whole front-face recess as the one solid the shell cuts: the dish
    and its rim chamfer under one smooth floor.

    The floor is one cubic B-spline surface, z over (x, y), through
    _cut_floor() on the grid of _recess_grid(). The three basins, the two
    joins and the rim chamfer are one C1 field, so the surface has no crease
    and no facet anywhere. The cut therefore leaves a smooth face in the STEP
    and in the STL.

    The floor was a ruled loft through polyline sections, with the chamfer as
    planar triangles. Both were polygonal by construction, and a print showed
    the facets round the keys. A fitted loft through that many sections
    diverged, see recess_solid_sane() in checks/keypad.py. A spline that
    interpolates a height field on a grid has no such failure, because each
    pole depends only on the grid points near it.

    The floor is built in patches of RECESS_PATCH_SPANS, as face_body() is.
    Four plane walls on the grid's boundary carry it up to a flat top MERGE
    above the crown. Outside the rim the floor is above the face, so only the
    recess is cut."""
    spline = _recess_spline()
    u_knots, v_knots, flat = spline.tck[:3]
    heights = flat.reshape(len(u_knots) - 4, len(v_knots) - 4)
    patches = _height_field_patches(u_knots, v_knots, heights, RECESS_PATCH_SPANS)
    x0, x1, y0, y1 = recess_cut_span()
    top = SHELL_FRONT + MERGE

    def on(edge, axis, value):
        return all(
            abs(getattr(p, axis) - value) < 1e-7
            for p in (edge @ 0, edge @ 0.5, edge @ 1)
        )

    walls = []
    for axis, value in (("X", x0), ("X", x1), ("Y", y0), ("Y", y1)):
        edges = [e for patch in patches for e in patch.edges() if on(e, axis, value)]
        ends = sorted(
            (p for e in edges for p in (e @ 0, e @ 1)), key=lambda p: (p.X, p.Y)
        )
        a, b = ends[0], ends[-1]
        walls.append(
            Face(
                Wire(
                    [
                        *edges,
                        Edge.make_line(b, (b.X, b.Y, top)),
                        Edge.make_line((b.X, b.Y, top), (a.X, a.Y, top)),
                        Edge.make_line((a.X, a.Y, top), a),
                    ]
                )
            )
        )
    lid = Face(
        Wire.make_polygon(
            [(x0, y0, top), (x1, y0, top), (x1, y1, top), (x0, y1, top)], close=True
        )
    )
    recess = Solid(Shell([*patches, *walls, lid]))
    if not recess.is_valid or recess.volume <= 0.0:
        raise ValueError("the recess cutter did not close into a valid solid")
    return recess


def recess_outline():
    """The merged recess's plan outline, as one closed face in the z=0 plane.

    Built from the same half widths the loft's own sections are, read at the
    same recess_stations(), so the line the FDM front draws in its face is the
    rim the recessed front has there and not an approximation of it. Up the
    right-hand side and back down the left: the field is one interval in x per
    station by construction, which is what makes the outline a single closed
    polygon rather than several loops.

    Nothing clamps it. On the recessed front the rim runs where the face
    already turns down toward the side walls. On the FDM front a small chamfer
    leaves flat face for it.
    Clamping the outline was the other way round and it
    showed: it flat-sided the line over most of its length and carried it into
    the LED ring channel.
    """
    with BuildSketch(Plane.XY) as sketch:
        with BuildLine(Plane.XY):
            Polyline(*_outline_points(), close=True)
        make_face()
    return sketch.sketch.faces()[0]


@functools.cache
def _outline_points():
    """[(x, y)] of the outline polygon, counter-clockwise: up the right-hand
    rim at each recess_stations() station and back down the left."""
    cx = centerline_x()
    rim = [(recess_spine(y).width, y) for y in recess_stations()]
    points = [(cx + width, y) for width, y in rim]
    points += [(cx - width, y) for width, y in reversed(rim)]
    return tuple(points)


@cache.solid
def keypad_outline_groove():
    """The FDM front's face marking: recess_outline() as a shallow slot.

    A true 2D offset either side of the outline rather than the outline's own
    half width moved in x. The two differ wherever the outline turns away from
    the y axis, which is both tips and the outboard flank of every rim, and
    moving x there leaves the slot wider than it was asked for and closes it to
    a filled blob at the tips, where the outline's own width falls under the
    offset. Kind.ARC rounds the outside of a convex turn, which is what a
    constant-width slot around a closed curve is.

    Cut to FDM_OUTLINE_DEPTH and carried MERGE past the face, so the cut
    breaks through the plane rather than leaving a skin of it behind.
    """
    face = recess_outline()
    band = offset(
        face, amount=params.FDM_OUTLINE_W / 2, kind=Kind.ARC
    ) - offset(face, amount=-params.FDM_OUTLINE_W / 2, kind=Kind.ARC)
    groove = extrude(band, amount=params.FDM_OUTLINE_DEPTH + MERGE)
    return Pos(0, 0, FDM_FACE - params.FDM_OUTLINE_DEPTH) * groove


CHAMFER_RIM_LIFT = 0.001
"""How far above the face the rim chamfer's section starts,
RECESS_CHAMFER_ROUND_OUT outside the rim.

The round leaves the face with the face's own slope. A cutter floor that
starts on the face itself is tangent to the face all the way round, and the
cut then fails without an error and leaves the face whole. With this lift the
floor crosses the face at an angle, less than 0.1 inside the round's start,
and it stands above the face everywhere outside that line."""

CHAMFER_SLOPE_STEP = 0.005
"""Step, in mm along the inward normal, of the differences that read the
face's slope at the top round's start and the dish's slope at the chamfer's
inner edge."""


def _dish_z(x, y):
    """z of the dish floor over (x, y), with no rim chamfer and no depth
    cutoff: the face itself on and outside the rim."""
    return face_z(x, y) - _spine_depth(recess_spine(y), x, y, 0.0)


def _rim_section(px, py, nx, ny):
    """z(t), the rim chamfer's section at t in from rim point (px, py)
    along the inward normal (nx, ny). t is negative outside the rim.

    The top round is a parabola from RECESS_CHAMFER_ROUND_OUT outside the
    rim, where it leaves the face with the face's slope, to
    RECESS_CHAMFER_ROUND_W inside it. For RECESS_CHAMFER_INNER_ROUND_W before
    RECESS_CHAMFER_W it is a second parabola that meets the dish floor there
    with the floor's slope. Between them it is straight, tangent to both. If
    the two rounds fill the width, the section is one S-curve. Past
    RECESS_CHAMFER_W it runs on, tangent. The start point stands
    CHAMFER_RIM_LIFT above the face."""
    width, out = params.RECESS_CHAMFER_W, params.RECESS_CHAMFER_ROUND_OUT
    top, inner = params.RECESS_CHAMFER_ROUND_W, params.RECESS_CHAMFER_INNER_ROUND_W
    if top < 0.0 or inner < 0.0 or out < 0.0 or top + inner > width:
        raise ValueError(
            f"RECESS_CHAMFER_ROUND_W {top:.2f}, RECESS_CHAMFER_INNER_ROUND_W "
            f"{inner:.2f} and RECESS_CHAMFER_ROUND_OUT {out:.2f} must not be "
            "negative, and the two rounds inside the outline must not be wider "
            f"than RECESS_CHAMFER_W, {width:.2f}"
        )
    step = CHAMFER_SLOPE_STEP
    sx, sy = px - out * nx, py - out * ny
    z0 = face_z(sx, sy) + CHAMFER_RIM_LIFT
    zw = _dish_z(px + width * nx, py + width * ny)
    face_slope = (face_z(sx + step * nx, sy + step * ny) - face_z(sx, sy)) / step
    dish = _dish_z(px + (width + step) * nx, py + (width + step) * ny)
    dish_slope = (dish - zw) / step
    span, reach = width + out, top + out
    slope = (zw - z0 - dish_slope * inner / 2 - face_slope * reach / 2) / (
        span - (reach + inner) / 2
    )
    z_top = z0 + (face_slope + slope) * reach / 2

    def z(t):
        u = t + out
        if u < reach:
            return z0 + u * (face_slope + (slope - face_slope) * u / (2 * reach))
        if t >= width:
            return zw + (dish_slope if inner else slope) * (t - width)
        if t > width - inner:
            v = width - t
            return zw - v * (dish_slope + (slope - dish_slope) * v / (2 * inner))
        return z_top + slope * (u - reach)

    return z


def keypad_recess_cut():
    """What the recessed front cuts for its recess: keypad_recess(), the dish
    and the rim chamfer in one solid.

    Between RECESS_CHAMFER_ROUND_OUT outside the rim and RECESS_CHAMFER_W
    inside it, the surface is the chamfer: the top round from the face, any
    straight section, and the inner round into the dish floor
    (_rim_section()). Inside that it is the dish."""
    return keypad_recess()


def outline_length():
    """Length of the outline's own centreline, for a pass that wants the mean
    width the built groove came out as rather than the one it was asked for."""
    return recess_outline().outer_wire().length


def keypad_recess_facts():
    """What the merged recess came out as: one entry per dish and one per neck,
    plus how close the whole thing comes to the exterior wall.

    Shared by case.py's summary print and check.py's guards, so both read the
    same numbers rather than each re-deriving them.
    """
    ex0, ex1 = exterior_x_bounds()
    cx = centerline_x()
    parts = board.components()
    out = {"dishes": {}, "necks": {}}
    for name, recess in keypad_recesses().items():
        depths = [
            face_depth_at(*parts[ref][:2]) for ref in island_refs(name)
        ] if name != "wheel" else []
        out["dishes"][name] = {
            "center": (cx, recess.cy),
            "half": (recess.ax, recess.ay),
            "depth": recess.depth,
            "n": recess.n,
            "key_depths": (min(depths), max(depths)) if depths else None,
        }
    for neck in keypad_necks():
        out["necks"][neck.name] = {
            "reach": neck.reach,
            "span": (neck.y0, neck.y1),
            "waist": neck_waist(neck),
            "radius": neck_radius(neck),
            "floor": min(face_depth_at(cx, y) for y, _ in _neck_walk(neck)),
            "ends": (neck.ends[0].width, neck.ends[2].width),
        }
    widest = max(r.ax for r in keypad_recesses().values())
    out["edge_gap"] = min(cx - widest - ex0, ex1 - cx - widest)
    out["centerline"] = (cx, centerline_spread())
    out["stations"] = len(recess_stations())
    return out


def centerline_keys_span():
    """(y0, y1) between the outermost key rows of the two keyed islands: the
    grid's own top row's far edge and the second island's bottom row's far
    edge, each taken at the counterbore rather than the switch centre.

    What the recess has to stay open across, which is what check.py's neck
    continuity pass measures. Not the neck's own span: a neck that pinched
    apart would still be a neck, and what would be lost is the recess running
    unbroken from one island's keys to the other's.
    """
    parts = board.components()
    grid = max(parts[ref][1] for ref in island_refs("grid"))
    second = min(parts[ref][1] for ref in island_refs("second"))
    return grid + key_size() / 2, second - key_size() / 2


def pad_reach(ref):
    """How far the pad's web reaches past the centre of switch `ref`: half the
    rigid cap's flange, cap_flange(), plus PAD_MARGIN.

    The flange is the widest part over the pad. The fused TPU and FDM keytops,
    the stems, the plungers and the switch bodies are all narrower, so a pad
    that covers the flange covers all of them.

    PAD_MARGIN must put the edge PCBWAY_ASSEMBLY_CLEARANCE or more outside the
    counterbore wall, cap_counterbore(). A smaller value leaves the edge a
    short distance from the wall, which PCBWay reads as a clearance fault."""
    from .caps import cap_flange

    least = params.CAP_FLANGE_CLEARANCE + params.PCBWAY_ASSEMBLY_CLEARANCE
    if params.PAD_MARGIN < least - 1e-9:
        raise ValueError(
            f"PAD_MARGIN {params.PAD_MARGIN:.2f} is less than CAP_FLANGE_CLEARANCE "
            f"plus PCBWAY_ASSEMBLY_CLEARANCE, {least:.2f}"
        )
    return cap_flange(ref) / 2 + params.PAD_MARGIN


def _lobe_sites(name, v2=False):
    """[(x, y, half)] what one lobe carries: each switch centre with the half
    size pad_reach() gives its keytop.

    `v2` gives the V2 top pad's lobe. It keeps the V3 stems and keytops, so it
    keeps the V3 sites. It also has to carry a nib over each V2 switch, which
    sits nearer the wheel. Each nib only needs PLUNGER_D wide plus PAD_MARGIN,
    so its site reaches that far past each V2 centre and no further. A wider
    edge would reach further into the ring insert's arc over D6. The V2
    switch bodies stand past that edge, under the web, and the skirt breaks
    over them."""
    parts = board.components()
    sites = [(*parts[ref][:2], pad_reach(ref)) for ref in island_refs(name)]
    if v2:
        legacy = board.legacy_components()
        nib = params.PLUNGER_D / 2 + params.PAD_MARGIN
        sites += [(*legacy[ref][:2], nib) for ref in island_refs(name)]
    return sites


def pad_lobe_box(name, v2=False):
    """(x0, y0, x1, y1) of one lobe: the bounding box of pad_lobe_face(), which
    is each site of _lobe_sites() grown by its own half size. `v2` gives the V2
    top pad's lobe."""
    sites = _lobe_sites(name, v2)
    return (
        min(x - h for x, _, h in sites),
        min(y - h for _, y, h in sites),
        max(x + h for x, _, h in sites),
        max(y + h for _, y, h in sites),
    )


def pad_lobes():
    """[(name, x0, y0, x1, y1)] the bounding box of each keypad island's lobe,
    from pad_lobe_box().

    The switches alone. The mic is not in it, unlike the recess above: the pad
    is there to carry stems, keytops and plungers, and the inlet's duct comes
    down outside it.

    The lobes used to grow off the cap footprint by a millimetre. That left
    about four millimetres of web round each stem, and the edge nearest the
    wheel stood inside the D6 and D7 lobes of the ring insert.
    """
    return [(name, *pad_lobe_box(name)) for name in ("grid", "second")]


def pad_keepout_overlap(v2=False):
    """Largest plan area, in mm2, that either lobe shares with pad_keepouts().
    `v2` reads the V2 top pad's lobe in place of the V3 second lobe.

    Zero when each notch is cut. The keep-outs hold the lip's rotating
    clearance, the LEDs' sight line and the ring insert's dome ring free of
    silicone."""
    worst = 0.0
    for face in (pad_lobe_face("grid"), pad_lobe_face("second", v2)):
        for keepout in pad_keepouts():
            hit = face & keepout
            if hit is not None:
                worst = max(worst, sum(f.area for f in hit.faces()))
    return worst


def _pad_limit():
    """The stiffened wall, inset by PAD_FIT: what each lobe is clipped inside.

    Idle at the present outline, because both lobes stop short of it. It stays
    as a limit, so a wider lobe cannot reach the wall. Taken off STIFFENED_WALL
    everywhere, so the plain IR end keeps a wider gap than PAD_FIT."""
    wall = _offset_face(STIFFENED_WALL)
    return Face(wall.outer_wire().offset_2d(-params.PAD_FIT, kind=Kind.INTERSECTION))


def _mic_clearance_radius():
    """Radius of the mic duct's open-edge clearance circle, shared by the 2D
    lobe outline and the 3D `_mic_clearance()` cut so the two cannot drift."""
    return mic_duct_or() + params.STANDOFF_CHAMFER + params.PAD_MIC_CLEARANCE


def pad_mic_notch(name, v2=False):
    """True if the mic clearance circle reaches into this lobe's box, so the lobe
    has to give up a notch for the duct.

    Derived, not set. The second lobe grows to cover the SW1 and SW2 cap
    flanges, which takes it into the circle on both V3 and V2."""
    if name != "second":
        return False
    x0, y0, x1, y1 = pad_lobe_box(name, v2)
    mx, my = mic_port()
    dx = max(x0 - mx, 0.0, mx - x1)
    dy = max(y0 - my, 0.0, my - y1)
    return math.hypot(dx, dy) < _mic_clearance_radius()


def pad_tabs(name, v2=False):
    """[(x0, y0, x1, y1)] the two locating tabs of one lobe, one on each long
    side, as plan boxes. `v2` gives the V2 top pad's lobe.

    The lobes stop well short of the side walls, so without the tabs the pad
    could sit about 1.5 off centre in x, more than SOCKET_LEAD catches. Each tab
    runs out to the PAD_FIT line of _pad_limit(), so the pad floats no more than
    PAD_FIT each way. Each sits at its lobe's mid-length, where the wall is
    straight and the front has no ledge, catch or post at web height. Each box
    reaches PAD_TAB_RADIUS and MERGE into the lobe, so its inner round corners
    are buried in the web."""
    x0, y0, x1, y1 = pad_lobe_box(name, v2)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half = params.PAD_TAB_W / 2
    limit = _pad_limit()
    buried = params.PAD_TAB_RADIUS + MERGE
    out = []
    for side, edge in ((-1, x0), (1, x1)):
        outer = cx + side * _face_reach(limit, cx, cy, 0.0 if side > 0 else math.pi)
        inner = edge - side * buried
        out.append((min(inner, outer), cy - half, max(inner, outer), cy + half))
    return out


def _tab_chamfers(name, v2=False):
    """[solid] a 45 degree chamfer under each of pad_tabs(), from the tab's
    outer edge down into the skirt, so the tab prints with no support. Each
    stays inside its tab's plan outline, so the wall gap does not change. Its
    inner face stands PAD_SKIRT_T / 2 inside the lobe edge, in the skirt."""
    x0, _, x1, _ = pad_lobe_box(name, v2)
    top = PAD_WEB_BOTTOM + MERGE
    out = []
    for (tx0, ty0, tx1, ty1), side, edge in zip(pad_tabs(name, v2), (-1, 1), (x0, x1)):
        outer = tx0 if side < 0 else tx1
        inner = edge - side * params.PAD_SKIRT_T / 2
        foot = PAD_WEB_BOTTOM - abs(outer - inner)
        wedge = extrude(
            Face(Wire.make_polygon(
                [
                    (outer, ty0, top),
                    (inner, ty0, top),
                    (inner, ty0, foot),
                    (outer, ty0, PAD_WEB_BOTTOM),
                ],
                close=True,
            )),
            amount=ty1 - ty0,
            dir=(0, 1, 0),
        )
        with BuildSketch() as tab:
            with Locations(((tx0 + tx1) / 2, (ty0 + ty1) / 2)):
                RectangleRounded(tx1 - tx0, ty1 - ty0, params.PAD_TAB_RADIUS)
        out.append(_isect(wedge, _slab(tab.sketch.faces()[0], foot - 1, top + 1)))
    return out


def pad_lobe_face(name, v2=False, tabs=True):
    """The lobe outline, clipped inside the stiffened wall, with its locating
    tabs. `v2` gives the V2 top pad's lobe, see _lobe_sites(). `tabs` False
    leaves the tabs off, which is the outline the skirt follows.

    The outline is the convex hull of the keycap superellipse, KEY_SQUIRCLE_N,
    drawn at each site's half size. So every corner is the corner cap's flange
    curve grown by PAD_MARGIN, and the straight runs join the outer keys
    tangent to both, so the outline is smooth and its walls have no facets.

    Where pad_mic_notch() says the mic clearance circle reaches the lobe, the
    lobe loses that circle, and the two corners where it meets the top edge
    take PAD_JOIN_RADIUS.

    The lobe also loses each of pad_keepouts() that it reaches, and every
    convex corner that this leaves takes PAD_JOIN_RADIUS. The keycap corners
    curve more gently than that radius, so the round does not move them.

    The tabs go on after the clip. Each ends on the PAD_FIT line itself, and a
    clip edge that lies on a face edge leaves a sliver."""
    contour = Face(
        _superellipse_hull(
            _lobe_sites(name, v2), params.KEY_SQUIRCLE_N, params.KEY_SQUIRCLE_POINTS
        )
    )
    y1 = pad_lobe_box(name, v2)[3]
    if pad_mic_notch(name, v2):
        mx, my = mic_port()
        radius = _mic_clearance_radius()
        with BuildSketch() as notch:
            with Locations((mx, my)):
                Circle(radius)
        contour = contour - notch.sketch.faces()[0]
        corners = [
            vertex for vertex in contour.vertices()
            if abs(vertex.Y - y1) < 1e-6 and abs(vertex.X - mx) < radius + 0.1
        ]
        contour = contour.fillet_2d(params.PAD_JOIN_RADIUS, corners)
    whole = contour.area
    for keepout in pad_keepouts():
        contour = max((contour - keepout).faces(), key=lambda face: face.area)
    if contour.area < whole - 1e-6:
        # A disc rolled round the inside rounds only the convex corners.
        contour = _round_corners(contour, params.PAD_JOIN_RADIUS)
    clipped = extrude(contour, amount=1, dir=(0, 0, 1)) & extrude(
        _pad_limit(), amount=1, dir=(0, 0, 1)
    )
    if tabs:
        prisms = [
            extrude(face, amount=1, dir=(0, 0, 1)) for face in _tab_faces(name, v2)
        ]
        clipped = _fuse(clipped.solids()[0], *prisms)
    return clipped.faces().sort_by()[0]


def _tab_faces(name, v2=False):
    """[face] the plan outline of each of pad_tabs(), with its corner rounds."""
    out = []
    for tx0, ty0, tx1, ty1 in pad_tabs(name, v2):
        with BuildSketch() as tab:
            with Locations(((tx0 + tx1) / 2, (ty0 + ty1) / 2)):
                RectangleRounded(tx1 - tx0, ty1 - ty0, params.PAD_TAB_RADIUS)
        out.append(tab.sketch.faces()[0])
    return out


def _grid_axes(axis):
    """Ordered grid row or column coordinates, read from SW3 through SW11.

    SW4 and SW7 are slightly off their nominal column or row. Group positions
    within 0.1 mm so each physical grid line still produces one coordinate.
    """
    index = 0 if axis == "x" else 1
    values = sorted(board.components()[ref][index] for ref in island_refs("grid"))
    groups = []
    for value in values:
        if not groups or value - groups[-1][-1] > 0.1:
            groups.append([value])
        else:
            groups[-1].append(value)
    if len(groups) != 3:
        raise ValueError(f"nine-button grid has {len(groups)} {axis} lines, not three")
    return [sum(group) / len(group) for group in groups]


def _pad_groove_specs():
    """FDM isolation-groove plan data derived from the nine switch coordinates.

    Each tuple is (orientation, centre, run0, run1). A vertical groove runs
    along Y between adjacent switch columns. A horizontal groove runs along X
    between adjacent switch rows. Only the grid lobe appears here.
    """
    _, x0, y0, x1, y1 = next(box for box in pad_lobes() if box[0] == "grid")
    columns = _grid_axes("x")
    rows = _grid_axes("y")
    edge = -params.FDM_PAD_GROOVE_EDGE_OVERTRAVEL
    return tuple(
        ("vertical", (a + b) / 2, y0 + edge, y1 - edge)
        for a, b in zip(columns, columns[1:])
    ) + tuple(
        ("horizontal", (a + b) / 2, x0 + edge, x1 - edge)
        for a, b in zip(rows, rows[1:])
    )


def _pad_grooves():
    """Rounded flat-bottom FDM cuts for each grid centreline, from the keytop face only.

    The plunger face stays flat for supports.
    """
    width = params.FDM_PAD_GROOVE_W
    depth = params.FDM_PAD_GROOVE_DEPTH
    if width <= 0 or depth <= 0:
        raise ValueError("pad groove width and depth must be positive")
    if depth >= params.PAD_WEB_T:
        raise ValueError("FDM pad groove depth leaves no web")
    chamfer = params.FDM_PAD_GRID_CHAMFER
    if not 0 < chamfer <= depth:
        raise ValueError("FDM pad groove chamfer must be positive and at most the groove depth")
    cuts = []
    for orientation, centre, run0, run1 in _pad_groove_specs():
        length = run1 - run0
        if length <= width:
            raise ValueError("pad groove edge treatment leaves no groove run")
        x, y = ((centre, (run0 + run1) / 2) if orientation == "vertical"
                else ((run0 + run1) / 2, centre))
        size_x, size_y = ((width, length) if orientation == "vertical"
                          else (length, width))
        with BuildSketch() as sketch:
            with Locations((x, y)):
                # build123d requires a radius strictly below half the narrow
                # dimension. One micron preserves the intended semicircle.
                RectangleRounded(size_x, size_y, width / 2 - 0.001)
        face = sketch.sketch.faces()[0]
        cut = _slab(face, PAD_WEB_TOP - depth, PAD_WEB_TOP + MERGE)
        # Negative taper grows the slot 1 mm per 1 mm of height (45 degrees).
        flare = extrude(Pos(0, 0, PAD_WEB_TOP - chamfer) * face,
                        amount=chamfer + MERGE, taper=-45)
        cuts.append(_fuse(cut, flare))
    return cuts


def _stem(ref):
    """The soft stem a cap sits over, raised out of the pad where a keytop was.

    Square rather than round, because the legend on the cap has an orientation
    and a round stem holds none. It starts inside the web rather than on it, so
    it merges into one solid, and it reaches the socket ceiling, so a press
    drives through the stem rather than through the flange.

    A plain prism, no barb. The flange retains the cap now, and a barb would put
    an undercut on every stem in a moulded pad while fighting the blind assembly
    that seats nine of them at once.

    It stops at stem_top(ref), which is one level for every key.
    """
    x, y = board.components()[ref][:2]
    return _rounded_prism(
        x, y, params.STEM_W, params.STEM_R, PAD_WEB_BOTTOM, stem_top(ref)
    )


def fdm_cap_body(ref):
    """Side of an integrated FDM keytop."""
    flange = key_size(ref) - 2 * params.CAP_FLANGE_TRIM
    face_hole = flange - 2 * params.CAP_FLANGE_OVERLAP
    return face_hole - 2 * params.FDM_CAP_GUIDE_CLEARANCE


def fdm_keycap_bottom():
    """Bottom of each integrated FDM keytop, flush with its lobe web."""
    return PAD_WEB_TOP


def fdm_mark_faces(ref, blank=None):
    """Planar marks fitted to the flat face of an integrated keytop."""
    if blank is None:
        blank = fdm_keycap(ref, legend=False)
    return keytop_mark_faces(ref, blank, pad=True)


def fdm_legend_solids(ref, blank=None, legend_depth=None):
    """Cutters for legends on the fused FDM and TPU keytops."""
    return mark_cutters(ref, fdm_mark_faces(ref, blank), legend_depth)


def fdm_keycap(ref, legend=True, legend_depth=None):
    """One solid keytop for the FDM pad, fused across its lobe web.

    It keeps the normal cap's visible superellipse, exposed-top fillet, and
    debossed legend, but it has no flange or socket. Its bottom is flush with
    the web, which removes the cap-to-stem step. The keytops stop short of the
    grid grooves, so each button still has independent flex. `legend=False`
    leaves the top blank for geometry checks.
    """
    x, y = board.components()[ref][:2]
    body = _squircle_prism(
        x,
        y,
        fdm_cap_body(ref),
        params.KEY_SQUIRCLE_N,
        params.KEY_SQUIRCLE_POINTS,
        fdm_keycap_bottom(),
        cap_top(ref),
    )
    top_edges = [
        edge
        for edge in body.edges()
        if edge.bounding_box().min.Z > cap_top(ref) - 0.01
    ]
    if not top_edges:
        raise ValueError(f"{ref}'s FDM keytop has no top perimeter edges to fillet")
    blank = fillet(top_edges, params.CAP_TOP_FILLET).clean()
    return _cut(blank, *fdm_legend_solids(ref, blank, legend_depth)) if legend else blank


def _mic_clearance():
    """Open-edge clearance around the mic duct's widest ceiling chamfer."""
    x, y = mic_port()
    return _hole(
        x, y, 2 * _mic_clearance_radius(), PAD_SKIRT_BOTTOM - 1, PAD_WEB_TOP + 1
    )


def plunger(x, y, contact=SWITCH_TOP, extension=params.PLUNGER_SWITCH_EXTENSION):
    """Build one plunger with a 45 degree lower-edge chamfer and flat contact.

    `contact` is the switch top it engages and `extension` how far it reaches
    below it. The V2 top pad's nibs pass LEGACY_SWITCH_TOP and
    LEGACY_NIB_EXTENSION, so they engage a V2 switch by a shorter extension.
    """
    z0 = contact - extension
    size = params.PLUNGER_LOWER_CHAMFER
    radius = params.PLUNGER_D / 2
    if size <= 0 or size >= radius or size >= PAD_WEB_TOP - z0:
        raise ValueError("plunger lower chamfer must leave a flat contact and upper shaft")
    contact_radius = radius - size
    chamfer = Pos(x, y, z0 + size / 2) * Cone(
        bottom_radius=contact_radius,
        top_radius=radius,
        height=size,
    )
    shaft = _hole(x, y, params.PLUNGER_D, z0 + size, PAD_WEB_TOP)
    return _fuse(chamfer, shaft)


@functools.cache
def _skirt_ring(name, bottom, v2=False):
    """The moulded skirt before any break: lobe outline less its PAD_SKIRT_T
    inset. `v2` gives the V2 top pad's lobe. The skirt follows the lobe outline
    without its tabs. Each tab has a 45 degree chamfer under it, see
    _tab_chamfers(), so a break over a part also opens the chamfer."""
    face = pad_lobe_face(name, v2, tabs=False)
    inner = Face(face.outer_wire().offset_2d(-params.PAD_SKIRT_T, kind=Kind.ARC))
    ring = _cut(
        _slab(face, bottom, PAD_WEB_BOTTOM + MERGE),
        _slab(inner, bottom - 1, PAD_WEB_BOTTOM + MERGE + 1),
    )
    return _fuse(ring, *_tab_chamfers(name, v2))


@functools.cache
def switch_bodies(v2=False):
    """[(ref, solid)] a SWITCH_BODY square box for each switch, from the board
    face up to the switch top. `v2` places them for a V2 board: at the V2
    placements, on a board SUPPORT_GAP lower.

    The STEP assembly has no switch bodies, because the footprint's model is
    VRML and the export drops it. Without these boxes the skirt rule could not
    see the switches. The box reaches the actuator top over its whole plan, so
    it is an envelope and not the part."""
    placements = board.legacy_components() if v2 else board.components()
    top = LEGACY_SWITCH_TOP if v2 else SWITCH_TOP
    base = top - params.SWITCH_HEIGHT
    side = params.SWITCH_BODY
    return [
        (ref, Pos(*placements[ref][:2], (base + top) / 2) * Box(side, side, top - base))
        for ref in board.refs("SW")
    ]


@functools.cache
def _v3_skirt_obstacles():
    """[(ref, solid)] every V3 assembly solid under its STEP component
    reference, and a box for each switch body, see switch_bodies()."""
    return [
        (ref, solid)
        for ref, solids in sorted(board.placement_groups().items())
        for solid in solids
    ] + switch_bodies()


def _skirt_breaks(name, obstacles, bottom, v2=False):
    """[(ref, box)] cuts that open a skirt of the given `bottom` over each of
    `obstacles`, a list of (ref, solid). `v2` reads the V2 top pad's lobe."""
    clear = params.PAD_SKIRT_CLEARANCE
    ring = _skirt_ring(name, bottom, v2)
    ring_box = ring.bounding_box()
    groups = {}
    for ref, solid in obstacles:
        box = solid.bounding_box()
        if box.max.Z <= bottom - clear:
            continue
        if (box.max.X + clear < ring_box.min.X or box.min.X - clear > ring_box.max.X
                or box.max.Y + clear < ring_box.min.Y or box.min.Y - clear > ring_box.max.Y):
            continue
        reach = Pos((box.min.X + box.max.X) / 2, (box.min.Y + box.max.Y) / 2, 0) * Box(
            box.max.X - box.min.X + 2 * clear,
            box.max.Y - box.min.Y + 2 * clear,
            100,
        )
        hit = ring.intersect(reach)
        if hit is None or not hit.solids():
            continue
        groups.setdefault(ref, []).append(box)
    z0, z1 = bottom - 1, PAD_WEB_BOTTOM + MERGE + 1
    out = []
    for ref in sorted(groups):
        boxes = groups[ref]
        lo_x = min(b.min.X for b in boxes) - clear
        hi_x = max(b.max.X for b in boxes) + clear
        lo_y = min(b.min.Y for b in boxes) - clear
        hi_y = max(b.max.Y for b in boxes) + clear
        out.append((ref, Pos((lo_x + hi_x) / 2, (lo_y + hi_y) / 2, (z0 + z1) / 2)
                    * Box(hi_x - lo_x, hi_y - lo_y, z1 - z0)))
    return out


def pad_skirt_breaks(name):
    """[(ref, box)] cuts that open the skirt over each board part it would touch.

    A part counts if its top is above PAD_SKIRT_BOTTOM less PAD_SKIRT_CLEARANCE
    and its plan box, grown by PAD_SKIRT_CLEARANCE, reaches the skirt. One box
    per nearest placement, over all of that part's solids. The switch bodies
    count, see switch_bodies().

    On the V3 board this gives C1 for the grid lobe and R1 for the second
    lobe. PAD_MARGIN puts the outline inside PAD_SKIRT_CLEARANCE of each. The
    outline stays clear of the switch bodies. A moved part opens the wall and
    does not land on it.
    """
    return _skirt_breaks(name, _v3_skirt_obstacles(), PAD_SKIRT_BOTTOM)


def pad_skirt(name):
    """The moulded lobe's skirt: a PAD_SKIRT_T wall flush with the lobe outline.

    It drops PAD_SKIRT_DEPTH from the web and is cut open over any board part
    still in its way. On the V3 board the wall is open over C1 and over R1.
    The moulded and TPU pads share it.
    """
    return _cut(
        _skirt_ring(name, PAD_SKIRT_BOTTOM),
        *(box for _, box in pad_skirt_breaks(name)),
    )


@functools.cache
def legacy_skirt_obstacles():
    """[(ref, solid)] what the V2 top pad's skirt must clear, in the case frame
    with the V2 board in place: the V3 body of each V2 top-side part moved to
    its V2 placement and dropped SUPPORT_GAP, and a box for each V2 switch
    body, see switch_bodies().

    Every V2 part on the top side that has a V3 body is moved. The break rule
    then keeps only those that reach the second lobe's skirt.
    """
    legacy = board.legacy_components()
    out = []
    for ref in sorted(board.placement_groups()):
        if ref not in legacy or legacy[ref][3] != "top":
            continue
        for solid in board.legacy_part_solids(ref):
            out.append((ref, Pos(0, 0, -params.SUPPORT_GAP) * solid))
    return out + switch_bodies(v2=True)


def legacy_pad_skirt():
    """The V2 top pad's skirt, on that pad's own outline: bottom level with the
    V3 pad's skirt (PAD_SKIRT_BOTTOM), broken over the V2 obstacles.

    The V3 pad needs no breaks, because its own wall clears every V3 part. This
    one still does: it pairs with a V2 board, whose parts this wall knows
    nothing about until legacy_skirt_obstacles() moves them. The V2 SW1 and SW2
    bodies stand under the lobe's wheel-side edge, so the wall opens over each.
    An edge past them would reach further into the ring insert's arc over D6."""
    return _cut(
        _skirt_ring("second", PAD_SKIRT_BOTTOM, True),
        *(box for _, box in legacy_skirt_breaks()),
    )


def legacy_skirt_breaks():
    """[(name, box)] the V2 top pad's skirt breaks, by the same rule as
    pad_skirt_breaks() over legacy_skirt_obstacles()."""
    return _skirt_breaks(
        "second", legacy_skirt_obstacles(), PAD_SKIRT_BOTTOM, v2=True
    )


@cache.solid
def button_pad(fdm=False, skirt=None, grooves=True, legend=True, v2=False):
    """Build two pad lobes supported by their switch plungers.

    Each lobe is the hull of its own keytops, see pad_lobe_face(). Both lobes stop outside the wheel clearance band. With fdm=True, the
    printed keytops and legends are fused to their lobe webs in this export.
    `skirt` adds the perimeter skirt and defaults to the moulded pad only.
    `grooves` applies only when `fdm` is true; False gives the FDM pad a plain grid web with no grooves and no edge chamfer.
    `legend` False leaves every printed keytop blank. `v2` swaps the second lobe for `legacy_top_pad`, so one part fits a V2 board.
    """
    v3_tpu = fdm and skirt is True and not grooves and not v2
    web_bottom = PAD_WEB_TOP - params.TPU_PAD_WEB_T if v3_tpu else PAD_WEB_BOTTOM
    legend_depth = params.TPU_LEGEND_DEPTH if v3_tpu else None
    return _fuse(
        *(
            legacy_top_pad(skirt=bool(skirt), fdm=fdm, legend=legend)
            if v2 and name == "second"
            else _pad_lobe(
                name,
                fdm,
                skirt=skirt,
                grooves=grooves,
                legend=legend,
                web_bottom=web_bottom,
                legend_depth=legend_depth,
            )
            for name, *_ in pad_lobes()
        )
    )


def _pad_lobe(
    name,
    fdm,
    nibs=(),
    plunger_extension=params.PLUNGER_SWITCH_EXTENSION,
    skirt=None,
    grooves=True,
    skirt_part=None,
    legend=True,
    v2=False,
    web_bottom=PAD_WEB_BOTTOM,
    legend_depth=None,
):
    """Build one pad lobe. Each (x, y) in `nibs` adds a plunger to a V2 switch.

    `skirt` None means a skirt only when `fdm` is false. `skirt_part` replaces
    the lobe's own skirt solid. `plunger_extension` is how far each of the lobe's own
    plungers reaches below SWITCH_TOP. `grooves` applies only when `fdm` is true.
    `legend` False leaves the printed keytops blank. `v2` builds the lobe on the
    V2 top pad's outline, see pad_lobe_box().
    """
    parts = board.components()
    face = pad_lobe_face(name, v2)
    body = _slab(face, web_bottom, PAD_WEB_TOP)
    skirt = not fdm if skirt is None else skirt
    c = params.FDM_PAD_EDGE_CHAMFER
    if c > params.PAD_MARGIN + 1e-9:
        raise ValueError(
            f"FDM_PAD_EDGE_CHAMFER {c:.2f} is wider than PAD_MARGIN "
            f"{params.PAD_MARGIN:.2f}, so it cuts under the outer keytops"
        )
    if fdm and grooves and name == "grid" and c > 0:
        # A tapered extrude of the spline outline meshes non-manifold at the
        # tab roots. A chamfer on the top edges is the same 45 degree cut.
        # The chamfer fails across a tab root, so the lobe and each tab take
        # it apart and then fuse.
        slabs = [
            _slab(face, web_bottom, PAD_WEB_TOP)
            for face in (pad_lobe_face(name, v2, tabs=False), *_tab_faces(name, v2))
        ]
        body = _fuse(*(
            chamfer(slab.faces().sort_by(Axis.Z)[-1].outer_wire().edges(), c)
            for slab in slabs
        ))
    if skirt:
        body = _fuse(body, pad_skirt(name) if skirt_part is None else skirt_part)
    raised = []
    for ref in island_refs(name):
        x, y = parts[ref][:2]
        raised.append(_stem(ref))
        raised.append(plunger(x, y, extension=plunger_extension))
        if fdm:
            raised.append(fdm_keycap(ref, legend=legend, legend_depth=legend_depth))
    raised.extend(
        plunger(x, y, LEGACY_SWITCH_TOP, params.LEGACY_NIB_EXTENSION)
        for x, y in nibs
    )
    cuts = []
    if pad_mic_notch(name, v2):
        cuts.append(_mic_clearance())
    elif fdm and grooves and name == "grid":
        cuts.extend(_pad_grooves())
    return _cut(_fuse(body, *raised), *cuts)


@cache.solid
def legacy_top_pad(skirt=False, fdm=True, legend=True):
    """Build the pad's SW1/SW2 lobe for a V2 board only.

    It keeps the V3 plungers and adds one nib at each V2 switch, which sits
    further -Y and lower, on the back ledges. Nibs and kept plungers both
    extend LEGACY_NIB_EXTENSION below their own switch top, so the plungers
    stay SUPPORT_GAP above the nibs.
    The lobe has its own outline, pad_lobe_box(v2=True), which reaches the nibs.
    The nibs fall inside the V3 outline, so this lobe takes the same notch from
    the ring insert's arc over D6.
    `skirt` adds the one-piece TPU pad's skirt, ending level with the V3 pad's
    skirt (PAD_SKIRT_BOTTOM) and broken over the V2 parts. With `fdm` false the lobe is the
    moulded pad's: plain web, stems for the separate caps, no fused keytops.
    `legend` False leaves the fused keytops blank.
    """
    legacy = board.legacy_components()
    nibs = [legacy[ref][:2] for ref in island_refs("second")]
    return _pad_lobe(
        "second",
        fdm=fdm,
        nibs=nibs,
        plunger_extension=params.LEGACY_NIB_EXTENSION,
        skirt=skirt,
        skirt_part=legacy_pad_skirt() if skirt else None,
        legend=legend,
        v2=True,
    )
