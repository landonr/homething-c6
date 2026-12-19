"""Boolean and prism primitives shared across features.

The _fuse/_cut/_isect discipline lives here because every builder in the
package depends on it: build123d's operators hand back compounds and
ShapeLists that a later boolean silently throws away, and each of these three
is the version that stays one solid.
"""

import functools
import math

from build123d import (
    Cone,
    Cylinder,
    Edge,
    Face,
    Kind,
    Pos,
    RectangleRounded,
    Vector,
    Wire,
    extrude,
)

from OCP.TopAbs import TopAbs_FORWARD

import board
import params


def _offset_face(distance):
    edge = board.board_profile().outer_wire()
    return Face(edge.offset_2d(distance, kind=Kind.INTERSECTION))


def _face_reach(face, x, y, angle):
    """How far a plan face reaches from (x, y) along the ray at `angle` radians,
    measured on the face itself.

    An offset profile is not a circle around any one point, so the distance from
    an interior point to it is not the offset that built it. A caller that wants
    the real reach along one direction has to read the face, which is what this
    does.
    """
    far = 2 * face.bounding_box().diagonal
    ray = Edge.make_line(
        (x, y, 0), (x + far * math.cos(angle), y + far * math.sin(angle), 0)
    )
    inside = face.intersect(ray).edges()
    if len(inside) != 1:
        raise ValueError(
            f"the ray at {math.degrees(angle):.0f} degrees crosses this face "
            f"{len(inside)} times, so it has no one reach"
        )
    return inside[0].length


def _profiles():
    return _offset_face(params.BOARD_FIT), _offset_face(params.BOARD_FIT + params.WALL)


def _fuse(*shapes):
    """Union that stays one solid. The `+` operator leaves touching solids as a
    compound, and a later boolean against a compound silently discards most of it."""
    body = shapes[0]
    for shape in shapes[1:]:
        body = body.fuse(shape)
    return body.clean()


def _cut(body, *shapes):
    """Subtract one at a time. Cutting with a compound of disjoint solids leaves
    the cut volumes behind as inverted solids."""
    for shape in shapes:
        body = body.cut(shape)
    return body.clean()


def _isect(a, b):
    """Intersection, as one solid. `&` hands back a ShapeList."""
    return a.intersect(b).solids()[0]


def _slab(face, z0, z1):
    # dir is explicit: the profile comes off the board's bottom face, whose normal
    # points down, and extrude follows the normal.
    return Pos(0, 0, z0) * extrude(face, amount=z1 - z0, dir=(0, 0, 1))


def _ring(inner, outer, z0, z1):
    """A profile-offset band, with overlap available at either boundary."""
    return _cut(
        _slab(_offset_face(outer), z0, z1),
        _slab(_offset_face(inner), z0 - 1, z1 + 1),
    )


def _hole(x, y, diameter, z0, z1):
    return Pos(x, y, (z0 + z1) / 2) * Cylinder(radius=diameter / 2, height=z1 - z0)


def _chamfered_post(x, y, diameter, z0, z1, size, root, root_z=None):
    """Make a round post with a chamfer widest at its lower or upper root."""
    if root not in {"lower", "upper"}:
        raise ValueError(f"unknown post root: {root}")
    if size <= 0 or 2 * size >= z1 - z0:
        raise ValueError("post chamfer must be positive and shorter than half the post")

    root_z = (z0 if root == "lower" else z1) if root_z is None else root_z
    if not z0 <= root_z <= z1:
        raise ValueError("post root must be inside the post")
    post_r = diameter / 2
    chamfer_z = root_z + size / 2 if root == "lower" else root_z - size / 2
    chamfer = Pos(x, y, chamfer_z) * Cone(
        bottom_radius=post_r + size if root == "lower" else post_r,
        top_radius=post_r if root == "lower" else post_r + size,
        height=size,
    )
    return _fuse(_hole(x, y, diameter, z0, z1), chamfer)


def _rounded_prism(x, y, size, radius, z0, z1):
    """A prism on a rounded rectangle, centred on (x, y).

    `size` is one number for a square plan or (sx, sy) for a rectangular one,
    so a caller with a block rather than a post uses the same primitive.
    """
    sx, sy = (size, size) if isinstance(size, (int, float)) else size
    sketch = Pos(x, y, z0) * RectangleRounded(sx, sy, radius)
    return extrude(sketch, amount=z1 - z0, dir=(0, 0, 1))


def _squircle_points(cx, cy, ax, ay, n, count):
    """Closed point set on the superellipse |dx/ax|^n + |dy/ay|^n = 1, from the
    standard parameterisation x = ax |cos t|^(2/n) sgn(cos t).

    Here rather than in either caller because both the keypad recesses and the
    keycaps are drawn on it and they have to agree: a cap sitting in a dished
    face reads as the same family of shape only if it is literally the same
    curve.
    """
    out = []
    for i in range(count):
        t = 2 * math.pi * i / count
        c, s = math.cos(t), math.sin(t)
        out.append(
            (
                cx + ax * math.copysign(abs(c) ** (2 / n), c),
                cy + ay * math.copysign(abs(s) ** (2 / n), s),
            )
        )
    return out


@functools.cache
def _squircle_parameters(n, count):
    """Spline parameter of each of the `count` _squircle_points() of a unit,
    square-aspect superellipse, closed: the cumulative chord length.

    Chord length scales with the curve, so one list serves every size and every
    centre. A lifted ring gets the same list from its plan points, so its plan
    projection is the flat spline itself: interpolation at fixed parameters is
    linear in the data, and x and y do not see z.
    """
    points = _squircle_points(0.0, 0.0, 1.0, 1.0, n, count)
    out = [0.0]
    for i, point in enumerate(points):
        out.append(out[-1] + math.dist(point, points[(i + 1) % count]))
    return tuple(out)


def _squircle_spline(points, n):
    """One closed, periodic B-spline edge through `points`: the
    _squircle_points() of a square-aspect superellipse of exponent `n`, in
    order, each (x, y) or (x, y, z).

    A smooth curve rather than the polygon on the same points, so a wall built
    on it has no facets. It passes through every point and strays well under a
    micron from the true curve between them at KEY_SQUIRCLE_POINTS.
    """
    lifted = [(p[0], p[1], p[2] if len(p) > 2 else 0.0) for p in points]
    return Edge.make_spline(
        lifted, periodic=True, parameters=list(_squircle_parameters(n, len(points)))
    )


def _superellipse_support(cx, cy, half, n, angle):
    """The point of a square-aspect superellipse furthest along the unit normal
    at `angle`, and that furthest reach measured along the normal."""
    ux, uy = math.cos(angle), math.sin(angle)
    q = n / (n - 1)
    norm = (abs(ux) ** q + abs(uy) ** q) ** (1 / n)
    point = (
        cx + half * math.copysign(abs(ux) ** (1 / (n - 1)), ux) / norm,
        cy + half * math.copysign(abs(uy) ** (1 / (n - 1)), uy) / norm,
    )
    return point, ux * cx + uy * cy + half * (abs(ux) ** q + abs(uy) ** q) ** (1 - 1 / n)


HULL_DIRECTIONS = 1440
"""Directions _superellipse_hull() first reads the winning site at. It then
bisects each change it finds there to the exact direction, so this only has to
be fine enough not to step over a site that wins a narrow run."""


def _superellipse_hull(sites, n, count):
    """The convex hull of square-aspect superellipses as one closed wire, each
    site (x, y, half).

    The hull of convex shapes runs along whichever shape reaches furthest in
    each direction and crosses between two of them on the line tangent to
    both. So the wire is an arc of a site's own curve for each run of
    directions it wins, and a straight edge at each change, at the direction
    where both reach equally far. Each arc ends tangent to the edges on either
    side, so the outline has no corners.

    Each arc is a spline through the curve's own points, at no wider a spacing
    in the superellipse parameter than `count` points round the whole curve
    give.
    """
    sites = list(sites)

    def winner(angle):
        reach = [_superellipse_support(x, y, h, n, angle)[1] for x, y, h in sites]
        return max(range(len(sites)), key=reach.__getitem__)

    def change(lo, hi, a, b):
        """The direction between lo and hi where sites a and b reach equally."""
        for _ in range(60):
            mid = (lo + hi) / 2
            ra = _superellipse_support(*sites[a], n, mid)[1]
            rb = _superellipse_support(*sites[b], n, mid)[1]
            lo, hi = (mid, hi) if ra >= rb else (lo, mid)
        return (lo + hi) / 2

    steps = HULL_DIRECTIONS
    angles = [2 * math.pi * i / steps for i in range(steps)]
    wins = [winner(a) for a in angles]
    changes = []
    for i in range(steps):
        a, b = wins[i], wins[(i + 1) % steps]
        if a != b:
            changes.append((change(angles[i], angles[i] + 2 * math.pi / steps, a, b), a, b))
    if not changes:
        x, y, h = sites[wins[0]]
        return Wire([_squircle_spline(_squircle_points(x, y, h, h, n, count), n)])

    def parameter(site, point):
        x, y, h = site
        dx, dy = (point[0] - x) / h, (point[1] - y) / h
        return math.atan2(
            math.copysign(abs(dy) ** (n / 2), dy), math.copysign(abs(dx) ** (n / 2), dx)
        )

    edges = []
    for k, (start, _, site) in enumerate(changes):
        end, leaving, _ = changes[(k + 1) % len(changes)]
        if leaving != site:
            raise ValueError("superellipse hull: the winning sites do not chain")
        # The points use the angle as found. A flat pole turns the rounding
        # of angle + 2 pi into an open seam.
        found = end
        if end <= start:
            end += 2 * math.pi
        x, y, h = sites[site]
        a = _superellipse_support(x, y, h, n, start)[0]
        b = _superellipse_support(x, y, h, n, found)[0]
        t0 = parameter(sites[site], a)
        t1 = t0 + (parameter(sites[site], b) - t0) % (2 * math.pi)
        spans = max(2, math.ceil((t1 - t0) * count / (2 * math.pi)))
        inner = []
        for i in range(1, spans):
            t = t0 + (t1 - t0) * i / spans
            c, s = math.cos(t), math.sin(t)
            inner.append(
                (
                    x + h * math.copysign(abs(c) ** (2 / n), c),
                    y + h * math.copysign(abs(s) ** (2 / n), s),
                    0.0,
                )
            )
        edges.append(
            Edge.make_spline(
                [(*a, 0.0), *inner, (*b, 0.0)],
                tangents=[
                    (-math.sin(start), math.cos(start), 0.0),
                    (-math.sin(end), math.cos(end), 0.0),
                ],
            )
        )
        following = changes[(k + 1) % len(changes)][2]
        joint = _superellipse_support(*sites[following], n, found)[0]
        if math.dist(b, joint) > 1e-9:
            edges.append(Edge.make_line((*b, 0.0), (*joint, 0.0)))
    return Wire(edges)


CORNER_GAP = 1e-6
"""Distance under which two outline ends are one point, and turn in radians
under which the outline counts as smooth through a vertex."""


def _outline(face):
    """[(edge, start, end)] the outer wire of a plan face in order round it,
    counter-clockwise, with the end of each edge that the walk enters at and
    the end it leaves at."""
    # build123d param_at_point() gives the wrong end for a vertex of a reversed
    # edge, so every edge goes in forward.
    remaining = [
        Edge(edge.wrapped.Oriented(TopAbs_FORWARD)) for edge in face.outer_wire().edges()
    ]
    first = remaining.pop(0)
    chain = [(first, first.position_at(0), first.position_at(1))]
    while remaining:
        end = chain[-1][2]
        for i, edge in enumerate(remaining):
            a, b = edge.position_at(0), edge.position_at(1)
            if (a - end).length < CORNER_GAP:
                chain.append((edge, a, b))
                break
            if (b - end).length < CORNER_GAP:
                chain.append((edge, b, a))
                break
        else:
            raise ValueError("plan face outline does not close")
        remaining.pop(i)
    points = []
    for edge, a, _ in chain:
        ahead = (edge.position_at(0) - a).length < CORNER_GAP
        points += [edge.position_at(k / 4 if ahead else 1 - k / 4) for k in range(4)]
    area = sum(p.X * q.Y - q.X * p.Y for p, q in zip(points, points[1:] + points[:1]))
    if area < 0:
        chain = [(edge, b, a) for edge, a, b in reversed(chain)]
    return chain


def _heading(edge, start, point):
    """Unit tangent of `edge` at `point`, pointing the way the outline walks
    it from `start`."""
    tangent = edge.tangent_at(point)
    ahead = (edge.position_at(0) - start).length < CORNER_GAP
    return tangent if ahead else -tangent


def _roll_corner(chain, i, radius, inward=1):
    """`chain` from _outline() with the convex corner after edge `i` rounded
    by a disc of `radius` rolled inside the face, or None when the disc cannot
    roll along edge `i` there. `inward` is 1 when the face lies left of the
    walk and -1 when it lies right.

    The disc rolls along edge `i` toward the corner until it first touches the
    outline after the corner. A short edge after the corner can drop out, so
    the arc can end on a later edge or on a vertex. `_round_corners` tries the
    mirror image, rolling along the edge after the corner, when this fails.
    """
    count = len(chain)
    edge, start, corner = chain[i]
    others, run = [], 0.0
    for k in range(1, count):
        other = chain[(i + k) % count]
        others.append((i + k) % count)
        run += other[0].length
        if run > 4 * radius:
            break

    near, far_end = edge.param_at_point(corner), edge.param_at_point(start)

    def centre(t):
        point = edge.position_at(near + (far_end - near) * t)
        heading = _heading(edge, start, point)
        return point, point + Vector(-heading.Y, heading.X, 0) * (inward * radius)

    def gap(t):
        _, c = centre(t)
        return min(chain[k][0].distance_to(c) for k in others) - radius

    if gap(0.0) >= 0 or gap(1.0) <= 0:
        return None
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if gap(mid) < 0 else (lo, mid)
    touch, c = centre(hi)
    reach = min(others, key=lambda k: chain[k][0].distance_to(c))
    far = chain[reach][0].distance_to_with_closest_points(c)[1]
    bend = ((touch + far) / 2 - c).normalized() * radius + c
    out = []
    for k in range(count):
        e, a, b = chain[k]
        if k == i:
            out.append((e.trim(a, touch), a, touch))
            out.append((Edge.make_three_point_arc(touch, bend, far), touch, far))
        elif k == reach:
            if (b - far).length >= CORNER_GAP:
                kept = e if (a - far).length < CORNER_GAP else e.trim(far, b)
                out.append((kept, far, b))
        elif k not in others[: others.index(reach)]:
            out.append((e, a, b))
    return out


def _mirror(chain):
    """The same outline walked the other way, so `_roll_corner` can roll the
    disc along the edge after a corner."""
    return [(edge, b, a) for edge, a, b in reversed(chain)]


def _round_corners(face, radius):
    """`face` with every convex corner of its outline rounded the way a disc of
    `radius` rolled round the inside rounds it. Concave corners stay sharp.

    The result is the morphological opening of the face, for an outline whose
    smooth runs curve no tighter than `radius`. It is built here from the
    face's own edges and arcs, because a 2D offset of a spline outline comes
    back in short offset curves, and a second offset of those fails.
    """
    chain = _outline(face)
    for _ in range(4 * len(chain)):
        corner = None
        for i, (edge, start, end) in enumerate(chain):
            nxt, nstart, _ = chain[(i + 1) % len(chain)]
            t_in = _heading(edge, start, end)
            t_out = _heading(nxt, nstart, nstart)
            turn = math.atan2(t_in.X * t_out.Y - t_in.Y * t_out.X, t_in.dot(t_out))
            if turn > CORNER_GAP:
                corner = i
                break
        if corner is None:
            return Face(Wire([edge for edge, _, _ in chain]))
        rolled = _roll_corner(chain, corner, radius)
        if rolled is None:
            back = _mirror(chain)
            rolled = _roll_corner(back, (len(chain) - 2 - corner) % len(chain), radius, -1)
            if rolled is None:
                raise ValueError("no disc of this radius rounds the corner")
            rolled = _mirror(rolled)
        chain = rolled
    raise ValueError("rounding the corners did not converge")


def _squircle_prism(x, y, size, n, count, z0, z1):
    """A square-aspect superellipse prism: the keycap plan shape, and the two
    holes in the face that a cap passes through.

    Square aspect because a keytop is square, so one size is the whole shape.
    The two holes are the same curve at different sizes rather than offsets of
    it, which is what keeps CAP_FLANGE_OVERLAP and CAP_FLANGE_CLEARANCE meaning
    what they say: concentric similar superellipses sit their stated distance
    apart on the axes, and nowhere around the curve are they closer than that,
    so the axis figure is the worst case exactly as it was for a rounded
    square.

    The wall is one smooth spline through the `count` points, not a polygon
    on them, so it has no facets. The spline through points scaled about the
    centre is the spline scaled, so every size is still the same curve.
    """
    half = size / 2
    edge = _squircle_spline(_squircle_points(x, y, half, half, n, count), n)
    return _slab(Face(Wire([edge])), z0, z1)
