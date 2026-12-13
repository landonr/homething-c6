"""The clearance band the pad keeps around the wheel, the shell's own wheel
opening, and the LED ring channel. The seat around that opening is the rotary
keypad recess's now, built in keypad.py as a dish centred on the wheel rather
than as a recess of its own here.

The fixed radii these are built from live in stack.py, since the keypad's
pockets and the checks read them too; the pad's own bore and the channel's
radii are derived here off the LED placements instead. There used to be a
moulded light-pipe ring here, a plug rising through a countersunk shell
window off a flange that reached out over the LEDs; the translucent case
material diffuses better than the silicone did, so the pad gets out of the
light's way entirely and the light pipe is now a void inside the shell: an
annular channel circling the wheel opening, open to the cavity below, under a
roof of translucent shell. Only the FDM front keeps that channel now. The
inner wall is upright below a 45 degree bevel at the ceiling, so the web to
the wheel's bore is at least LED_RING_WALL. The bevel shortens where the
channel is shallow.
The outer wall is plumb at the mouth, then rakes in at 45 degrees up to the
ceiling. Where the ceiling is above the arch, the rake starts that much higher,
so the roof flat keeps its width. The light enters across the flare of the
rake. The six LEDs fire up into the channel, and the channel carries their
light around the wheel, so the face shows a ring and not six dots.

That roof came out at 0.86 at the east and west sides, under the minimum wall
PCBWay publishes for SLS, and nothing in the stack reached it. So on the
recessed front the roof is not shell at all. led_ring_window() cuts it away,
and with it the web in to the bore, and led_ring_insert() is the part that
fills both. The shell then keeps one opening from the bore out to the roof
flat, with no thin sheet anywhere, and the lit band runs to the knob. The FDM
front keeps its own roof and web, which are thick enough.

The one-piece front is the recessed front with the insert fused in, for a clear
print. It keeps the ring as shell, fuses the arcs of the dome ring, and closes
the fit over each arc with led_ring_lobe_fills().
"""

import functools
import math

from build123d import (
    Axis,
    Box,
    Bezier,
    BuildLine,
    BuildSketch,
    CenterArc,
    Circle,
    GeomType,
    Line,
    Locations,
    Mode,
    Plane,
    Polyline,
    Pos,
    Rectangle,
    Rot,
    Shell,
    Solid,
    Spline,
    extrude,
    make_face,
    revolve,
)

import board
import cache
import params

from .shape import _cut, _face_reach, _fuse, _hole, _isect, _offset_face, _slab
from .stack import (
    BOARD_TOP,
    CAVITY_FRONT,
    FDM_FACE,
    LIP_CLEAR_R,
    MERGE,
    PAD_SKIRT_BOTTOM,
    PAD_WEB_TOP,
    SHELL_FRONT,
    SHELL_SEAM,
    SKIRT_BOTTOM,
    SKIRT_OUT,
    STIFFENED_WALL,
    WHEEL_OPENING_R,
)

LED_RING_TOP = SHELL_FRONT - params.LED_RING_ROOF
"""Crown of the recessed front's channel arch, on the crown line. The arch is
lower everywhere off the crown line: led_ring_ceiling_at() gives it at each x.
The arch sets where the outer rake ends, see led_ring_flat_outer_r(). The
ceiling rises off the arch under the face: led_ring_ceiling_under() gives it.
The FDM channel depth comes from this value."""

LED_RING_FOOT = CAVITY_FRONT + params.WHEEL_LIP_RELIEF
"""The plane the channel's inner wall stands on.

wheel_lip_relief() lifts the ceiling off the ENC1 lip out to
led_ring_inner_r(), so the inner wall's foot is this high rather than
CAVITY_FRONT. The mouth, the rake and the outer wall still start at
CAVITY_FRONT, because the relief does not reach them.

Where the channel is shallow, at the east and west sides, this leaves less
height for the inner bevel. led_ring_bevel() shortens the leg there, the same
way it already did against CAVITY_FRONT."""


def led_ring_top(fdm=False):
    """Height the FDM front's flat channel ceiling sits at, and the reference
    depth it is a fraction of.

    The recessed front has no channel ceiling of its own, so its value here is
    a reference and not a surface: LED_RING_TOP, which LED_RING_ROOF sets under
    SHELL_FRONT. The FDM front keeps a real channel and takes
    FDM_LED_RING_DEPTH_RATIO of that depth over CAVITY_FRONT, because its own
    face sits lower and a full-depth channel would thin its roof.
    """
    if not fdm:
        return LED_RING_TOP
    return CAVITY_FRONT + params.FDM_LED_RING_DEPTH_RATIO * (
        LED_RING_TOP - CAVITY_FRONT
    )


def _plan_box(x0, y0, x1, y1):
    with BuildSketch() as sketch:
        with Locations(((x0 + x1) / 2, (y0 + y1) / 2)):
            Rectangle(x1 - x0, y1 - y0)
    return sketch.sketch.faces()[0]


@functools.cache
def pad_keepouts():
    """[Face] what the pad's lobes stay out of round the wheel, in plan: the
    lip's own rotating clearance, each LED body grown by PAD_LED_CLEARANCE, and
    each arc of the dome ring grown by PAD_SKIRT_CLEARANCE.

    An arc counts only where it stands between the skirt bottom and the web
    top, because its part above the ceiling stands inside the flange and not
    in the cavity. Its keep-out is a sector of the wheel that holds the arc's
    part in that slab with the clearance all round. All of them come off the
    placements, so a moved LED moves its keep-out. pad_lobe_face() notches each
    lobe round these, so the pad still covers the cap flanges everywhere
    else."""
    wx, wy = board.wheel_center()
    with BuildSketch() as lip:
        with Locations((wx, wy)):
            Circle(LIP_CLEAR_R)
    out = [lip.sketch.faces()[0]]
    parts = board.components()
    for ref in board.refs("D")[1:]:
        x, y, rot = parts[ref][:3]
        a = math.radians(rot)
        half = (
            params.LED_BODY / 2 * (abs(math.cos(a)) + abs(math.sin(a)))
            + params.PAD_LED_CLEARANCE
        )
        out.append(_plan_box(x - half, y - half, x + half, y + half))
    grow = params.PAD_SKIRT_CLEARANCE
    z0, z1 = PAD_SKIRT_BOTTOM - grow, PAD_WEB_TOP + grow
    slab = Pos(0, 0, (z0 + z1) / 2) * Box(1000, 1000, z1 - z0)
    for (start, end), lobe in zip(led_ring_lobe_extents(), led_ring_lobes()):
        section = lobe & slab
        if not section.solids():
            continue
        radii = [math.hypot(v.X - wx, v.Y - wy) for v in section.vertices()]
        inner, outer = min(radii) - grow, max(radii) + grow
        # The angle that the clearance takes at the inner radius covers it
        # at every radius.
        turn = grow / inner
        out.append(_sector_face(inner, outer, start - turn, end + turn))
    return out


def _sector_face(inner, outer, start, end):
    """Plan face of the wheel's annulus from radius `inner` to `outer`, between
    the bearings `start` and `end` in radians from +X."""
    wx, wy = board.wheel_center()

    def at(r, a):
        return wx + r * math.cos(a), wy + r * math.sin(a)

    sweep = math.degrees(end - start)
    with BuildSketch() as sketch:
        with BuildLine():
            CenterArc((wx, wy), outer, math.degrees(start), sweep)
            Line(at(outer, end), at(inner, end))
            CenterArc((wx, wy), inner, math.degrees(end), -sweep)
            Line(at(inner, start), at(outer, start))
        make_face()
    return sketch.sketch.faces()[0]


def _opening_clip():
    """Plan-view boundary the wheel opening is kept inside of, clear of the
    case's own side wall by WHEEL_OPENING_EDGE. Idle at the opening's current
    radius, which stops well short of it. The LED ring channel used to share
    this clip and has _channel_clip() instead, because the channel is wanted
    flush to the cavity wall rather than held a ledge off it."""
    return _offset_face(params.BOARD_FIT - params.WHEEL_OPENING_EDGE)


def _channel_clip():
    """Plan-view boundary the LED ring channel is kept inside of: the cavity
    wall itself, so where the channel runs out to the wall it stops flush
    against it.

    Live near the X axis, where the mouth's own radius reaches past the wall and
    the ring narrows against two chords. Those chords are the wall, not a ledge
    short of it, so the channel opens into the cavity along the wall the same
    way its mouth opens into the cavity everywhere else, and the roof over it
    lands on a full-height wall rather than on a strip of ceiling. Holding it a
    ledge short left a square corner against the cavity ceiling instead, which
    this removes rather than breaks.

    The ring stays continuous because the wall sits well outside the channel's
    inner wall at either end.

    The wheel sits on the long sides, where skirt_stiffener() carries the wall
    SIDE_SKIRT_THICKEN inboard of the board fit up to the ceiling. At the fit
    itself the channel cut a notch into that wall below the ceiling."""
    return _offset_face(STIFFENED_WALL)


@functools.cache
def led_ring_clip_reach(angle):
    """How far from the wheel centre _channel_clip() lets the channel run, along
    the ray at `angle` radians, measured on the clip face rather than worked
    back out of BOARD_FIT.

    Near the X axis this comes in short of led_ring_mouth_outer_r() and the
    channel is chorded off against the cavity wall there. Everywhere else it
    lands far outside the channel and the clip does nothing.
    """
    x, y = board.wheel_center()
    return _face_reach(_channel_clip(), x, y, angle)


def led_radial_reach():
    """(nearest, furthest) any status LED's body reaches from the wheel
    centre, radially: the band the channel has to straddle."""
    wx, wy = board.wheel_center()
    parts = board.components()
    radii = [
        math.hypot(parts[ref][0] - wx, parts[ref][1] - wy)
        for ref in board.refs("D")[1:]
    ]
    return min(radii) - params.LED_BODY / 2, max(radii) + params.LED_BODY / 2


def led_ring_inner_r():
    """The inner wall's radius: LED_RING_WALL of web outside the wheel opening's
    bore. The wall is a plain cylinder, so it holds this radius over the
    channel's whole height and the web is the full LED_RING_WALL at every one of
    them. Also what the LEDs have to sit outside of; the light_path check is
    what catches a layout where the wall grows past an LED's inner edge."""
    return WHEEL_OPENING_R + params.LED_RING_WALL


def led_ring_outer_r():
    """The outer wall's nominal radius: LED_RING_OVER past the furthest LED's
    body edge, derived off the placements so moving an LED outward widens the
    channel rather than leaving it half covered. This wall rakes, so it crosses
    this radius LED_RING_CHAMFER above the foot of the rake rather than holding
    it."""
    return led_radial_reach()[1] + params.LED_RING_OVER


def led_ring_mouth_outer_r():
    """Channel outer wall at the mouth, its widest. On the recessed front the
    outer wall is plumb at this radius up to led_ring_rake_foot(). What
    _channel_clip() has to answer for, rather than any radius above it."""
    return led_ring_outer_r() + params.LED_RING_CHAMFER


def led_ring_roof_inner_r():
    """Inner edge of the channel roof after the full LED_RING_INNER_CHAMFER.
    This is the FDM front's on every bearing, and the recessed front's wherever
    its bevel is full. led_ring_bevel_edge_r() gives the recessed front's on
    each bearing."""
    return led_ring_inner_r() + params.LED_RING_INNER_CHAMFER


def led_ring_roof_outer_r(fdm=False):
    """Channel outer wall where its rake meets the roof on the crown line. On
    the recessed front this is led_ring_flat_outer_r() at its nearest the
    wheel, because the arch is highest on the crown line."""
    return led_ring_mouth_outer_r() - led_ring_wall_height(fdm)


def led_ring_roof_flat(fdm=False):
    """Width of the flat at the roof between the inner bevel and the outer
    rake, at its narrowest, on the crown line. This is the surface the ring
    glows through; light_path proves it still covers the LEDs."""
    return led_ring_roof_outer_r(fdm) - led_ring_roof_inner_r()


def led_ring_web_left():
    """Width of the band between the bore and the channel's inner wall.

    It is the FDM front's web, shell on that front from the ceiling to the
    face. The recessed front has no web: the ring runs from the bore outward in
    one piece, and the light reaches the knob across it."""
    return led_ring_inner_r() - WHEEL_OPENING_R


@functools.cache
def led_ring_face_r():
    """Radius of the ring: one circle on every bearing.

    This is the opening in the shell face. The insert is a smaller circle
    inside it, and the radial gap lets the insert pass the cavity wall.

    RING_LIFT_CLEAR inside that wall where the wall comes in closest, which is
    near the X axis. Everywhere else the wall stands further out and the circle
    clears it by more.

    The ring used to run out to led_ring_mouth_outer_r(), 1.85 further, under a
    shell roof that came back at 0.86 against an SLS minimum of 1.00. Near the
    X axis the cavity wall chorded both the channel and the insert flat. Pulling
    the ring inside the wall answers both at once: no shell covers the ring, so
    no sheet over it can be thin, and no chord cuts the circle. What the roof
    used to do, carrying each LED's light up to the face, the insert does, and
    led_ring_lobes() is how the light gets into it."""
    return (
        min(led_ring_clip_reach(angle) for angle in _ring_angles())
        - params.RING_LIFT_CLEAR
    )


def led_ring_insert_outer_r():
    """Radius of the insert at its joint with the front shell."""
    return led_ring_face_r() - params.RING_INSERT_FACE_FIT


def led_ring_flange_outer_r():
    return led_ring_face_r() + params.RING_FLANGE_OVERLAP


def led_ring_flange_z():
    bottom = CAVITY_FRONT - params.RING_FLANGE_DROP
    return bottom, bottom + params.RING_FLANGE_T


def led_ring_flange(reach=0.0):
    """The annular flange below the visible seam, with overlap into the band.
    `reach` runs its inner face that far inside LIP_CLEAR_R and its outer face
    that far past led_ring_flange_outer_r(), see _ring_support()."""
    x, y = board.wheel_center()
    bottom, top = led_ring_flange_z()
    root = LIP_CLEAR_R - reach
    return _cut(
        _hole(x, y, 2 * (led_ring_flange_outer_r() + reach), bottom, top),
        _hole(x, y, 2 * root, bottom - MERGE, top + MERGE),
    )


def _flange_path():
    """The cylinder that the flange sweeps as the insert rises in."""
    x, y = board.wheel_center()
    _, top = led_ring_flange_z()
    clearance = params.PCBWAY_ASSEMBLY_CLEARANCE
    return _hole(
        x, y, 2 * (led_ring_flange_outer_r() + clearance),
        SKIRT_BOTTOM - MERGE, top + clearance,
    )


def led_ring_flange_relief():
    """Clear the flange along its full insertion path from inside the shell.

    Beside the wheel, the cylinder would leave a skirt wall under FAB_MIN_WALL
    on each long side. led_ring_skirt_notches() removes that wall."""
    path = _flange_path()
    notches = led_ring_skirt_notches()
    return _fuse(path, *notches) if notches else path


def led_ring_skirt_notches():
    """[Solid]: one notch through the front skirt on each long side, where
    the flange relief would leave a skirt wall under FAB_MIN_WALL.

    The skirt is hidden inside the back's lap, so the notch does not show.
    The notch stops at SHELL_SEAM, because the wall above the seam is thick.
    Each end is square to the skirt. An end keeps RING_SKIRT_NOTCH_MARGIN
    over the minimum wall, or it stands past a support break.

    Past the notch, the relief also cuts the skirt. Where that cut crosses a
    skirt lead-in, it leaves an edge of 75 to 78 degrees, and checks/fab.py
    reads that edge as a taper. So the notch takes each lead-in that the
    relief reaches, and it ends MERGE past the support break of that lead-in."""
    from .shells import skirt_lead_in_cuts  # shells imports this module.

    wx, wy = board.wheel_center()
    box = board.board_profile().bounding_box()
    relief = led_ring_flange_outer_r() + params.PCBWAY_ASSEMBLY_CLEARANCE
    least = params.FAB_MIN_WALL[params.FAB_PROCESS] + params.RING_SKIRT_NOTCH_MARGIN
    path = _flange_path()
    leads = skirt_lead_in_cuts().solids()
    out = []
    for side, edge in ((-1, box.min.X), (1, box.max.X)):
        face = abs(edge - wx) + SKIRT_OUT
        inner = face - least
        if relief <= inner:
            continue
        half = math.sqrt(relief ** 2 - inner ** 2)
        low, high = wy - half, wy + half
        for lead in leads:
            bounds = lead.bounding_box()
            if (bounds.center().X < wx) != (side < 0):
                continue
            if low <= bounds.min.Y and bounds.max.Y <= high:
                continue
            common = path.intersect(lead)
            if common is None or sum(s.volume for s in common.solids()) < 1e-6:
                continue
            if bounds.center().Y < wy:
                low = min(low, bounds.min.Y - MERGE)
            else:
                high = max(high, bounds.max.Y + MERGE)
        straight = [
            e.bounding_box()
            for e in board.board_profile().outer_wire().edges()
            if e.geom_type == GeomType.LINE
            and e.bounding_box().size.X < 1e-6
            and abs(e.bounding_box().min.X - edge) < 1e-6
        ]
        if not any(b.min.Y <= low and high <= b.max.Y for b in straight):
            raise ValueError(
                f"the ring flange skirt notch at {low:.2f} to {high:.2f} "
                "leaves the straight long side"
            )
        # Past the relief, the notch must reach the skirt's inner face.
        skirt_in = abs(edge - wx) + STIFFENED_WALL
        x0, x1 = wx + side * (skirt_in - MERGE), wx + side * (face + MERGE)
        z0, z1 = SKIRT_BOTTOM - 1, SHELL_SEAM
        out.append(
            Pos((x0 + x1) / 2, (low + high) / 2, (z0 + z1) / 2)
            * Box(abs(x1 - x0), high - low, z1 - z0)
        )
    return out


def led_ring_lobe_refs():
    """The LEDs that the dome ring covers: all six status LEDs."""
    return board.refs("D")[1:]


def _lobe_at(ref):
    """(bearing in radians from +X, radius from the wheel axis) of `ref`."""
    wx, wy = board.wheel_center()
    x, y = board.components()[ref][:2]
    return math.atan2(y - wy, x - wx) % (2 * math.pi), math.hypot(x - wx, y - wy)


def _lobe_half(ref):
    """Half the arc that the dome covers over `ref`, in radians:
    RING_LOBE_SIDE past that LED's own corners, the same clearance that the
    dome keeps beside it radially."""
    _, r = _lobe_at(ref)
    return math.asin((params.LED_BODY / 2 + params.RING_LOBE_SIDE) / r)


LOBE_GAP_STEP = math.radians(0.5)
"""Bearing step at which _lobe_gap_clear() reads the cavity wall across a gap
between two LEDs."""


@functools.cache
def led_ring_lobe_spans():
    """((start, end, refs), ...): the arcs of the dome ring. `start` and `end`
    are bearings in radians from +X, with start < end. `refs` names the LEDs
    under the arc in bearing order.

    The dome covers each LED out to RING_LOBE_SIDE past its corners. Where the
    gap to the next LED is clear, see _lobe_gap_clear(), the dome continues
    across the gap, so the two arcs are one. A smooth revolved arc has fewer
    faces and edges than separate lobes.

    A full ring cannot rise past the cavity wall near the X axis. So the ring
    has two arcs: D4 through D6 to D3, and D2 through D7 to D5. Q2 stands
    between D2 and D7, and led_ring_lobe_pockets() opens the ring over it.

    On each arc of this function, the ring has its full section. Each built
    arc runs on past both ends, see led_ring_lobe_extents()."""
    order = sorted(led_ring_lobe_refs(), key=lambda ref: _lobe_at(ref)[0])
    arcs = [
        (_lobe_at(ref)[0] - _lobe_half(ref), _lobe_at(ref)[0] + _lobe_half(ref), ref)
        for ref in order
    ]
    count = len(arcs)
    joined = [
        _lobe_gap_clear(
            arcs[i][1], arcs[(i + 1) % count][0] + (math.tau if i == count - 1 else 0.0)
        )
        for i in range(count)
    ]
    if all(joined):
        return ((0.0, math.tau, tuple(order)),)
    first = (joined.index(False) + 1) % count
    base = arcs[first][0]
    spans, current = [], None
    for k in range(count):
        i = (first + k) % count
        start, end, ref = arcs[i]
        shift = math.tau * math.floor((start - base) / math.tau)
        start, end = start - shift, end - shift
        if current is None:
            current = (start, end, (ref,))
        else:
            current = (current[0], end, current[2] + (ref,))
        if not joined[i]:
            turns = math.tau * math.floor(current[0] / math.tau)
            spans.append((current[0] - turns, current[1] - turns, current[2]))
            current = None
    return tuple(sorted(spans))


def _lobe_gap_clear(start, end):
    """Whether the dome ring can continue with its full section across the
    bearings `start` to `end`.

    The cavity wall must stand PCBWAY_ASSEMBLY_CLEARANCE or more outside the
    ring's outer face, so the insert can rise past it. The wall is read every
    LOBE_GAP_STEP. A part in the way does not stop the ring, see
    led_ring_lobe_pockets()."""
    if end <= start:
        return True
    need = led_ring_lobe_outer_r() + params.PCBWAY_ASSEMBLY_CLEARANCE
    steps = math.ceil((end - start) / LOBE_GAP_STEP)
    return not any(
        led_ring_clip_reach((start + (end - start) * k / steps) % math.tau) < need
        for k in range(steps + 1)
    )


def _lobe_taper_clear(bearing):
    """Whether the dome ring can stand at `bearing` with its outer face cut
    back to the cavity wall.

    Near the X axis the wall stands inside the ring's outer face. The ring
    continues there, and _lobe_clip() cuts its outer face back to
    PCBWAY_ASSEMBLY_CLEARANCE inside the wall. The ring stops where that face
    comes inside the flange rim. Nearer to the X axis, the ring would stand
    only under the flange, where _flange_contour_cut() makes the underside.

    The ring also stops where its cut end has no room for a full wall.
    _lobe_lands() gives the cut end a wall of RING_LOBE_WALL, and the dome at
    the wall's inner edge must stand RING_LOBE_WALL or more under the ring's
    flat top, read at the outer corner of the end plane. Nearer to the X axis the dome stands higher there, and the wall
    was a wedge with a sharp lower edge."""
    bearing %= math.tau
    reach = led_ring_clip_reach(bearing)
    room = reach - params.PCBWAY_ASSEMBLY_CLEARANCE
    if room < led_ring_flange_outer_r():
        return False
    if room >= led_ring_lobe_outer_r():
        return True
    wall = params.RING_LOBE_WALL
    turn = min(abs(bearing - axis) for axis in (0.0, math.pi, math.tau))
    face = led_ring_clip_reach(0.0) - params.PCBWAY_ASSEMBLY_CLEARANCE
    edge = math.hypot(face - wall, face * math.tan(turn))
    return (
        led_ring_lobe_dome_z(min(led_ring_lobe_rim_r(), edge))
        <= led_ring_lobe_flat() - wall
    )


@functools.cache
def led_ring_lobe_extents():
    """((start, end), ...): the bearings that each built arc of the dome ring
    covers, one for each arc of led_ring_lobe_spans().

    Each arc runs on past the ends of its span toward the X axis, in steps of
    LOBE_GAP_STEP, while _lobe_taper_clear() holds. It stops halfway to the
    next arc at the latest. So the ring leaves only a short gap at the east
    and at the west side of the wheel."""
    spans = led_ring_lobe_spans()
    if len(spans) == 1 and spans[0][1] - spans[0][0] >= math.tau - 1e-9:
        return ((spans[0][0], spans[0][1]),)
    out = []
    for i, (start, end, _) in enumerate(spans):
        before = spans[i - 1][1] - (math.tau if i == 0 else 0.0)
        after = spans[(i + 1) % len(spans)][0] + (
            math.tau if i == len(spans) - 1 else 0.0
        )
        low, high = (before + start) / 2, (end + after) / 2
        while start - LOBE_GAP_STEP > low and _lobe_taper_clear(start - LOBE_GAP_STEP):
            start -= LOBE_GAP_STEP
        while end + LOBE_GAP_STEP < high and _lobe_taper_clear(end + LOBE_GAP_STEP):
            end += LOBE_GAP_STEP
        out.append((start, end))
    return tuple(out)


def _lobe_clip():
    """Plan face that every arc of the dome ring stays inside: the cavity
    wall of _channel_clip(), PCBWAY_ASSEMBLY_CLEARANCE further in. Idle over
    each arc of led_ring_lobe_spans()."""
    return _offset_face(STIFFENED_WALL - params.PCBWAY_ASSEMBLY_CLEARANCE)


def _lobe_pocket_refs():
    """Names of the parts other than the status LEDs that stand in the dome
    ring's annulus, on the front of the board.

    The annulus runs from the dome blend out to PCBWAY_ASSEMBLY_CLEARANCE past
    the ring's outer face. Each part counts by its courtyard."""
    wx, wy = board.wheel_center()
    with BuildSketch() as sketch:
        with Locations((wx, wy)):
            Circle(led_ring_lobe_outer_r() + params.PCBWAY_ASSEMBLY_CLEARANCE)
            Circle(led_ring_lobe_blend_r(), mode=Mode.SUBTRACT)
    annulus = sketch.sketch.faces()[0]
    leds = set(led_ring_lobe_refs())
    out = []
    for ref, (x0, y0, x1, y1, side) in sorted(board.courtyards().items()):
        if side == "bottom" or ref in leds:
            continue
        common = _plan_box(x0, y0, x1, y1) & annulus
        if common is not None and common.vertices():
            out.append(ref)
    return tuple(out)


def led_ring_lobe_pockets():
    """[Solid]: the cuts that open the dome ring over each part of
    _lobe_pocket_refs().

    Each pocket is a sector of the wheel that holds the box of the part's
    body with PCBWAY_ASSEMBLY_CLEARANCE on each side, up to
    RING_LOBE_POCKET_TOP over its top. Its sides are radial, so it cuts the ring's wall square. A
    box cut that wall at an angle and left a sharp end on it. Above the
    pocket, the ring keeps its roof, so the ring continues over the part.
    That roof must keep FAB_MIN_WALL of FAB_PROCESS.

    Under the RING_LOBE_SHOULDER chamfer, that roof would be thinner than
    RING_LOBE_WALL. So outside the chamfer's top edge, the pocket goes through
    the top of the ring."""
    wx, wy = board.wheel_center()
    grow = params.PCBWAY_ASSEMBLY_CLEARANCE
    flat = led_ring_lobe_flat()
    floor = led_ring_lobe_rim_z() - MERGE
    edge = led_ring_lobe_outer_r() - params.RING_LOBE_SHOULDER
    reach = led_ring_lobe_outer_r() + 2
    out = []
    for ref in _lobe_pocket_refs():
        box = board.part_solid(ref).bounding_box()
        x0, y0 = box.min.X - grow, box.min.Y - grow
        x1, y1 = box.max.X + grow, box.max.Y + grow
        roof = box.max.Z + params.RING_LOBE_POCKET_TOP
        least = params.FAB_MIN_WALL[params.FAB_PROCESS]
        if flat - roof < least - 1e-9:
            raise ValueError(
                f"the dome ring's pocket over {ref} leaves {flat - roof:.2f} of "
                f"roof under the ring's flat top, under FAB_MIN_WALL "
                f"{least:.2f}: the part stands too high for a pocket with "
                f"RING_LOBE_POCKET_TOP {params.RING_LOBE_POCKET_TOP:.2f}"
            )
        if x0 <= wx <= x1 and y0 <= wy <= y1:
            raise ValueError(f"{ref} stands on the wheel axis, so it has no sector")
        centre = math.atan2((y0 + y1) / 2 - wy, (x0 + x1) / 2 - wx)
        turns = [
            (math.atan2(y - wy, x - wx) - centre + math.pi) % math.tau - math.pi
            for x in (x0, x1) for y in (y0, y1)
        ]
        start, end = centre + min(turns), centre + max(turns)
        inner = math.hypot(
            min(max(wx, x0), x1) - wx, min(max(wy, y0), y1) - wy
        )
        out.append(_slab(_sector_face(inner, reach, start, end), floor, roof))
        if edge > inner:
            out.append(_slab(
                _sector_face(edge, reach, start, end),
                roof - MERGE, _lobe_top() + MERGE,
            ))
    return out


LOBE_LAND_POINTS = 24
"""Points of the exact dome that each spline of _lobe_lands() goes through."""
LOBE_LAND_STEP = 0.05
"""Distance past the inner corner of an arc's end plane where the land of
_lobe_lands() stops its rise. So the edge of the flat does not lie on the end
plane."""


def _lobe_lands(flange=False):
    """[Solid]: the cuts that give each end of an arc a wall and a land where
    _lobe_clip() cuts its outer face back. `flange` gives the cuts of the
    two-part insert, whose arcs run on under the flange, see _lobe_land_ramp().

    The clip's face is plumb, and the dome rises inward from it. So the two
    met in a sharp edge along each cut end, thinner than any wall. On its full
    section, the ring has RING_LOBE_WALL of wall outside the dome's rim, with
    a flat land under it. Each cut gives the cut end the same: inside the
    clip's face, a band RING_LOBE_WALL wide loses all that stands under the
    height of the dome at the band's inner edge.

    Under each arc the land follows the dome up to the arc's end plane. The
    end plane is radial, so its inner corner is nearer to the X axis than its
    outer corner, and the dome stands higher there. The land stops its rise
    LOBE_LAND_STEP past that corner, so the flat part of the cut stands only
    in the gap between the arcs. A flat at RING_LOBE_WALL under the top left a
    small flat wedge on each arc end.

    The wall over the land at that corner is thinner than RING_LOBE_WALL, and
    this function holds it to FAB_MIN_WALL of FAB_PROCESS. A land that
    followed the dome to the X axis left a shelf of 0.66 under the top.

    On the two-part insert, the middle of the cut is the profile of
    _lobe_land_ramp() in place of one flat.

    The band must stay outside the cut of _flange_contour_cut(), which would
    leave a flake under its floor. This function makes sure of it.

    The cavity wall is straight along each long side, so the land is that
    height drawn along the wall, two splines and the flat between them,
    extruded across the band. The function stops if the wall is not straight
    there."""
    wx, wy = board.wheel_center()
    wall = params.RING_LOBE_WALL
    rim, rim_z = led_ring_lobe_rim_r(), led_ring_lobe_rim_z()
    low = rim_z - MERGE
    least = params.FAB_MIN_WALL[params.FAB_PROCESS]
    contour_outer = _flatten(_flange_contour())[0][0]
    out = []
    for side, axis in ((1, 0.0), (-1, math.pi)):
        room = led_ring_clip_reach(axis) - params.PCBWAY_ASSEMBLY_CLEARANCE
        inner = room - wall
        near = math.pi / 4
        for start, end in led_ring_lobe_extents():
            for bearing in (start, end):
                turn = abs((bearing - axis + math.pi) % math.tau - math.pi)
                if turn > math.pi / 4:
                    continue
                near = min(near, turn)
                here = led_ring_clip_reach(bearing % math.tau) * math.cos(turn)
                if abs(here - led_ring_clip_reach(axis)) > 1e-3:
                    raise ValueError(
                        f"the cavity wall is not straight at "
                        f"{math.degrees(bearing) % 360:.1f} degrees, so the "
                        f"dome ring's land cannot follow it"
                    )
                edge = math.hypot(inner, room * math.tan(turn))
                if edge <= contour_outer:
                    raise ValueError(
                        f"the dome ring's cut end at "
                        f"{math.degrees(bearing) % 360:.1f} degrees starts at "
                        f"{edge:.3f}, inside the flange's contour cut at "
                        f"{contour_outer:.3f}"
                    )
        if not led_ring_lobe_blend_r() < inner < rim:
            raise ValueError(
                f"the dome ring's land starts at {inner:.3f}, not between the "
                f"dome blend and its rim"
            )
        half = math.sqrt(rim * rim - inner * inner)
        corner = max(0.0, inner * math.tan(near) - LOBE_LAND_STEP)
        under = led_ring_lobe_dome_z(min(rim, math.hypot(inner, corner)))
        cap = led_ring_lobe_dome_z(min(rim, math.hypot(inner, corner)))
        if led_ring_lobe_flat() - under < least - 1e-9:
            raise ValueError(
                f"the dome ring's land leaves {led_ring_lobe_flat() - under:.2f} "
                f"of wall under the ring's flat top at the arc end "
                f"{math.degrees(near):.1f} degrees from the X axis, under "
                f"FAB_MIN_WALL {least:.2f}"
            )
        if led_ring_lobe_dome_z(inner) <= cap:
            raise ValueError(
                f"the dome stands under {cap:.2f} at the land's inner edge, so "
                f"the land needs no cap"
            )
        # Bisection for the radius where the dome stands at the cap.
        lo, hi = inner, rim
        for _ in range(60):
            mid = (lo + hi) / 2
            if led_ring_lobe_dome_z(mid) > cap:
                lo = mid
            else:
                hi = mid
        flat_half = math.sqrt(hi * hi - inner * inner)
        rise = [
            (y, led_ring_lobe_dome_z(min(rim, math.hypot(inner, y))))
            for y in (
                flat_half + (half - flat_half) * k / (LOBE_LAND_POINTS - 1)
                for k in range(LOBE_LAND_POINTS)
            )
        ]
        fall = [(-y, z) for y, z in reversed(rise)]
        if flange:
            line_y, _, top_y, top, back = _lobe_land_ramp(axis)
            rise = [
                (y, led_ring_lobe_dome_z(min(rim, math.hypot(inner, y))))
                for y in (
                    line_y + (half - line_y) * k / (LOBE_LAND_POINTS - 1)
                    for k in range(LOBE_LAND_POINTS)
                )
            ]
            fall = [(-y, z) for y, z in reversed(rise)]
            middle = [fall[-1], (-top_y, top), (top_y, top), rise[0]]
        else:
            back = 0.0
            middle = [fall[-1], rise[0]]
        with BuildSketch(Plane.YZ) as sketch:
            with BuildLine():
                Spline(*fall)
                Polyline(*middle)
                Spline(*rise)
                Polyline(rise[-1], (half, low), (-half, low), fall[0])
            make_face()
        tool = extrude(
            sketch.sketch.faces()[0], amount=wall + 2 + back, dir=(side, 0, 0)
        )
        out.append(Pos(wx + side * (inner - back), wy, 0) * tool)
    return out


def led_ring_lobe_rim_z():
    """Height of the dome's rim, RING_LOBE_WRAP under the LEDs' top face.

    The lowest the insert reaches. It is under the LED top on purpose: that is
    what makes the dome wrap each LED rather than sit over it."""
    return BOARD_TOP + params.LED_HEIGHT - params.RING_LOBE_WRAP


def led_ring_lobe_blend_r():
    """Radius where the dome runs back into the ring's own underside,
    RING_LOBE_SIDE inside the body edge of the LED nearest the axis.

    The six LEDs stand within a micrometre of one radius, but not on it. Every
    arc takes the same revolved dome, so the flange's underside can take that
    surface all round, see _flange_contour()."""
    near = min(_lobe_at(ref)[1] for ref in led_ring_lobe_refs())
    return near - params.LED_BODY / 2 - params.RING_LOBE_SIDE


def _dome_z(rim_r, blend_r, r):
    """Height at radius `r` of a dome rising from its rim to the cavity ceiling.

    RING_LOBE_STRAIGHT mixes a straight cone with a parabola that meets the
    ring's underside flat. The parabola on its own is highest in the middle,
    under the step from the flange top down to the arc's flat top, so the mix
    sets the roof there. See led_ring_lobe_roof().

    Both ends are fixed whatever the mix. The rim sits under the LED's top
    face, so the surface has to climb over that LED's outer corner on its way
    in, and led_ring_lobe_rim_r() is what sets the rim radius that leaves
    RING_LOBE_GAP there."""
    w = params.RING_LOBE_STRAIGHT
    u = (rim_r - r) / (rim_r - blend_r)
    rim_z = led_ring_lobe_rim_z()
    return rim_z + (CAVITY_FRONT - rim_z) * (w * u + (1 - w) * u * (2 - u))


@functools.cache
def led_ring_lobe_rim_r():
    """Radius of the dome's outer rim.

    Solved, not set. The rim is RING_LOBE_WRAP under the LED's top face, so
    where the rim sits decides how much air the dome leaves over that LED's
    outer top corner. A rim too near the package grazes it. One too far out
    drags the whole ring outward and buys nothing. This is the radius that
    leaves RING_LOBE_GAP over the corner of the LED furthest from the axis, so
    each other LED keeps a little more.

    The dome's height over any fixed radius rises with the rim radius, so a
    bisection finds it."""
    ref = max(led_ring_lobe_refs(), key=lambda name: _lobe_at(name)[1])
    _, led_r = _lobe_at(ref)
    led_out = led_r + params.LED_BODY / 2
    blend = led_ring_lobe_blend_r()
    want = BOARD_TOP + params.LED_HEIGHT + params.RING_LOBE_GAP
    lo, hi = led_out, led_out + 4.0
    if _dome_z(hi, blend, led_out) < want:
        raise ValueError(
            f"the dome over {ref} cannot clear its own LED: a rim 4.00 past the "
            f"package still leaves only "
            f"{_dome_z(hi, blend, led_out) - BOARD_TOP - params.LED_HEIGHT:.2f} "
            f"over its outer corner, against RING_LOBE_GAP "
            f"{params.RING_LOBE_GAP:.2f}. RING_LOBE_WRAP "
            f"{params.RING_LOBE_WRAP:.2f} is too deep a wrap for a package this "
            f"wide"
        )
    for _ in range(60):
        mid = (lo + hi) / 2
        if _dome_z(mid, blend, led_out) < want:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


DOME_SAMPLE = 0.01
"""Distance between two neighbouring points of _dome_points() and of a
flattened section. The builders revolve the exact curves. Only the functions
that measure a distance read these points, and at this spacing a chord strays
from its curve by much less than a micrometre."""


def _dome_raw(r):
    """Height at radius `r` of the dome before the web arc: _dome_z() from
    the solved rim to the blend."""
    return _dome_z(led_ring_lobe_rim_r(), led_ring_lobe_blend_r(), r)


def _dome_slope(r):
    """dz/dr of _dome_raw() at radius `r`. The dome is a quadratic in r, so a
    central difference gives the slope exactly."""
    return (_dome_raw(r + 1e-3) - _dome_raw(r - 1e-3)) / 2e-3


def _web_corner():
    """(r, z) of the corner where the band's outer face meets the flange
    top."""
    return led_ring_insert_outer_r(), led_ring_flange_z()[1]


@functools.cache
def _dome_plan():
    """Where the dome leaves its own quadratic to go round the corner of the
    band and the flange top.

    The dome must keep RING_FLANGE_WEB plus RING_FLANGE_WEB_MARGIN off that
    corner. So inside that distance it follows a circle about the corner, the
    web arc, in to the blend. Where the quadratic meets the web arc, the
    underside has a groove. A round of RING_FLANGE_WEB_ROUND fills the groove,
    tangent to both curves. The round only adds material, so the web arc
    still sets the least wall.

    Returns a dict: `web_r` is the web arc's radius and `web_a0` the angle on
    it where the round leaves it. `join_r` is the radius where the quadratic
    meets the round. `round` is (centre, a0, a1) of the round, or None at a
    radius of zero. Angles are in radians from +r toward +z."""
    rim, blend = led_ring_lobe_rim_r(), led_ring_lobe_blend_r()
    corner = _web_corner()
    web_r = params.RING_FLANGE_WEB + params.RING_FLANGE_WEB_MARGIN
    radius = params.RING_FLANGE_WEB_ROUND

    def off(r):
        return math.dist((r, _dome_raw(r)), corner) - web_r

    if off(blend) >= 0 or off(rim) <= 0:
        raise ValueError(
            f"the dome stands {off(blend) + web_r:.3f} off the corner of the "
            f"band and the flange top at its blend and {off(rim) + web_r:.3f} "
            f"at its rim. The web arc of {web_r:.2f} must start outside the "
            f"blend and run in to it: RING_FLANGE_DROP "
            f"{params.RING_FLANGE_DROP:.2f}, RING_FLANGE_T "
            f"{params.RING_FLANGE_T:.2f} or RING_FLANGE_WEB "
            f"{params.RING_FLANGE_WEB:.2f} has moved the corner or the arc"
        )
    lo, hi = blend, rim
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if off(mid) < 0 else (lo, mid)
    entry = (lo + hi) / 2
    if radius <= 0:
        z = _dome_raw(entry)
        return {
            "web_r": web_r,
            "web_a0": math.atan2(z - corner[1], entry - corner[0]),
            "join_r": entry,
            "round": None,
        }

    def centre(r):
        slope = _dome_slope(r)
        norm = math.hypot(slope, 1.0)
        return r + radius * slope / norm, _dome_raw(r) - radius / norm

    def short(r):
        return math.dist(centre(r), corner) - (web_r + radius)

    lo, hi = entry, min(rim, entry + 4 * radius)
    if short(hi) <= 0:
        raise ValueError(
            f"RING_FLANGE_WEB_ROUND {radius:.2f} is too large to stand in the "
            f"groove between the dome and the web arc"
        )
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if short(mid) < 0 else (lo, mid)
    join = (lo + hi) / 2
    cr, cz = centre(join)
    return {
        "web_r": web_r,
        "web_a0": math.atan2(cz - corner[1], cr - corner[0]),
        "join_r": join,
        "round": (
            (cr, cz),
            math.atan2(_dome_raw(join) - cz, join - cr),
            math.atan2(corner[1] - cz, corner[0] - cr),
        ),
    }


def _web_arc(end_r=None, start_r=None):
    """The web arc as a piece of a section, from where the groove round
    leaves it in to the radius `end_r`. See _path_face() for the pieces.
    Without `end_r`, it runs on to the height of the corner, where it is
    plumb. With `start_r`, it starts at that radius.

    Each builder that revolves it takes the same centre and radius. So the
    dome on the arcs and the dome under the flange are one torus, and the
    boolean does not meet two surfaces that differ only by rounding."""
    plan = _dome_plan()
    corner = _web_corner()
    def at(r):
        return -math.acos((r - corner[0]) / plan["web_r"])

    return (
        "arc", corner, plan["web_r"],
        plan["web_a0"] if start_r is None else at(start_r),
        -math.pi if end_r is None else at(end_r),
    )


def _dome_pieces(end_r=None):
    """The dome that every arc and the flange's underside share, as exact
    pieces from the rim in to `end_r`, or to the blend: the dome's own
    quadratic, the groove round, and the web arc. See _dome_plan()."""
    plan = _dome_plan()
    rim = led_ring_lobe_rim_r()
    join = plan["join_r"]
    start, end = (rim, _dome_raw(rim)), (join, _dome_raw(join))
    pieces = [(
        "quad",
        start,
        ((rim + join) / 2, start[1] + _dome_slope(rim) * (join - rim) / 2),
        end,
    )]
    if plan["round"] is not None:
        centre, a0, a1 = plan["round"]
        pieces.append(("arc", centre, params.RING_FLANGE_WEB_ROUND, a0, a1))
    pieces.append(_web_arc(led_ring_lobe_blend_r() if end_r is None else end_r))
    return pieces


def _piece_points(piece):
    """[(r, z)] along one exact piece of a section, both ends included, at
    most DOME_SAMPLE apart."""
    if piece[0] == "quad":
        _, a, c, b = piece
        count = max(2, math.ceil((math.dist(a, c) + math.dist(c, b)) / DOME_SAMPLE))
        return [
            tuple(
                (1 - t) ** 2 * a[k] + 2 * t * (1 - t) * c[k] + t * t * b[k]
                for k in (0, 1)
            )
            for t in (i / count for i in range(count + 1))
        ]
    _, (cr, cz), radius, a0, a1 = piece
    count = max(2, math.ceil(abs(a1 - a0) * radius / DOME_SAMPLE))
    return [
        (cr + radius * math.cos(a), cz + radius * math.sin(a))
        for a in (a0 + (a1 - a0) * i / count for i in range(count + 1))
    ]


def _flatten(path):
    """[(r, z)] of a section path, with each exact piece as its points. For
    the functions that measure a distance, and never for a builder."""
    out = []
    for item in path:
        for point in _piece_points(item) if isinstance(item[0], str) else [item]:
            if not out or math.dist(out[-1], point) > 1e-9:
                out.append(point)
    return out


def _path_face(path):
    """The sketch face on the XZ plane that the closed (r, z) `path`
    encloses.

    An item of a path is a point or an exact piece. A straight edge joins
    each item to the next, and the last to the first. A piece is
    ("quad", start, control, end), a quadratic Bezier, or
    ("arc", centre, radius, a0, a1), a circular arc from the angle a0 to a1.
    Revolved, a piece gives one smooth face. A polyline in its place gave one
    cone for each chord, and the print showed them."""
    with BuildLine(Plane.XZ) as outline:
        first = at = None
        for item in path:
            points = _piece_points(item) if isinstance(item[0], str) else [item]
            if first is None:
                first = points[0]
            if at is not None and math.dist(at, points[0]) > 1e-9:
                Line(at, points[0])
            if item[0] == "quad":
                Bezier(*item[1:])
            elif item[0] == "arc":
                _, centre, radius, a0, a1 = item
                CenterArc(centre, radius, math.degrees(a0), math.degrees(a1 - a0))
            at = points[-1]
        if math.dist(at, first) > 1e-9:
            Line(at, first)
    # Not in a BuildSketch, which cleans the face and warns that it cannot.
    return make_face(outline.edges())


def led_ring_lobe_dome_z(r):
    """Height of the built dome at radius `r`, read on the exact curve that
    the builders revolve, see _dome_pieces(). Past the rim, the dome's own
    quadratic continues."""
    plan = _dome_plan()
    if r >= plan["join_r"]:
        return _dome_raw(r)
    (cr, cz), web_r = _web_corner(), plan["web_r"]
    if plan["round"] is not None and r > cr + web_r * math.cos(plan["web_a0"]):
        (fr, fz), radius = plan["round"][0], params.RING_FLANGE_WEB_ROUND
        return fz + math.sqrt(max(radius**2 - (r - fr) ** 2, 0.0))
    return cz - math.sqrt(max(web_r**2 - (r - cr) ** 2, 0.0))


@functools.cache
def _dome_points():
    """((r, z), ...) along the exact dome of _dome_pieces(), from the rim in
    to the blend, DOME_SAMPLE apart. For the functions that measure a
    distance to the dome. No builder revolves these points."""
    return tuple(_flatten(_dome_pieces()))


def led_ring_dome_cross_r():
    """Radius where the shared dome rises through the flange's base on its
    way in.

    Inside it, the flange's underside follows the dome, see _flange_contour().
    Outside it, the base stays flat out to the flange rim."""
    base, _ = led_ring_flange_z()
    blend, rim = led_ring_lobe_blend_r(), led_ring_lobe_rim_r()
    r = blend
    while led_ring_lobe_dome_z(r) > base and r < rim:
        r += DOME_SAMPLE
    if r == blend or r >= rim:
        raise ValueError(
            f"the dome runs {led_ring_lobe_dome_z(rim):.2f} to "
            f"{led_ring_lobe_dome_z(blend):.2f} and does not cross the flange "
            f"base at {base:.2f}: RING_FLANGE_DROP "
            f"{params.RING_FLANGE_DROP:.2f} has moved the base out of its reach"
        )
    lo, hi = r - DOME_SAMPLE, r
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if led_ring_lobe_dome_z(mid) > base else (lo, mid)
    return (lo + hi) / 2


def _flange_contour():
    """The pieces of the dome that _flange_contour_cut() puts under the
    flange: the web arc, from where the groove round leaves it in and up to
    the height of the corner. Inside LIP_CLEAR_R, it is the face of
    _web_fill().

    The cut crosses the flange base at led_ring_dome_cross_r() and the flange's
    inner face at LIP_CLEAR_R, so both ends of the contour come from the cut.
    It takes the whole web arc and not those two ends, so on an arc of the
    dome ring the cut lies on the arc's own torus, see _web_arc(). The outer
    end of the web arc must stand under the flange base, so the cut takes all
    of the dome that stands over the base."""
    base, _ = led_ring_flange_z()
    cross = led_ring_dome_cross_r()
    blend = led_ring_lobe_blend_r()
    if not blend <= LIP_CLEAR_R < cross:
        raise ValueError(
            f"the flange's contour needs the dome blend at {blend:.3f} at or "
            f"inside LIP_CLEAR_R {LIP_CLEAR_R:.3f}, and its crossing with the "
            f"flange base at {cross:.3f} outside it"
        )
    arc = _web_arc()
    start = _piece_points(arc)[0]
    if start[1] >= base or led_ring_lobe_dome_z(_dome_plan()["join_r"]) >= base:
        raise ValueError(
            f"the web arc starts at {start[1]:.3f}, not under the flange base "
            f"at {base:.3f}, so the dome outside it would also stand in the "
            f"flange"
        )
    return [arc]


def led_ring_flange_web():
    """Least insert between the dome and the corner of the band and the
    flange top, measured normal to the dome.

    The dome rises under the band, but the band's outer face meets the flange
    top in a corner over it, and that corner sets the least wall.
    _flange_contour_cut() holds this to RING_FLANGE_WEB, and _dome_plan()
    keeps RING_FLANGE_WEB_MARGIN over it. Read on points of the exact curve
    that the builders revolve. checks/wheel_ring.py reads the same wall on
    the built insert."""
    _, top = led_ring_flange_z()
    band = led_ring_insert_outer_r()
    rim = led_ring_flange_outer_r()
    lid = [(band, SHELL_FRONT), (band, top), (rim, top)]
    return _polyline_gap([p for p in _dome_points() if p[0] <= rim], lid)


def _polyline_gap(first, second):
    """Least distance between the (r, z) polylines `first` and `second`."""
    return min(
        min(_point_to_segment(p, a, b) for p in first for a, b in zip(second, second[1:])),
        min(_point_to_segment(p, a, b) for p in second for a, b in zip(first, first[1:])),
    )


def led_ring_wall_height(fdm=False):
    """Height of the outer rake on the crown line, from CAVITY_FRONT up to
    led_ring_top(). Not the cut's own height, which starts a millimetre lower;
    that overrun is inside the cavity, where there is no wall. The rake is at
    45 degrees, so this is also how far the wall travels radially, which closes
    the roof flat to led_ring_roof_flat().

    On the recessed front the rake has this height on the crown line too, but
    the walls are taller where the ceiling rises off the arch. The outer wall is
    plumb at the mouth below the rake, up to led_ring_rake_foot(), and the inner
    wall carries its bevel up to the raised ceiling. Where the ceiling is lower
    than the arch's crown, at the east and west sides, the walls are shorter."""
    return led_ring_top(fdm) - CAVITY_FRONT


LED_RING_STATIONS = 144
"""Bearings the ring insert's band is built through, at equal intervals from
+X: 2.5 degrees, or about 0.8 mm of arc at the face circle. _ring_body() puts
one smooth surface through the section at every station, so the band has no
facets between them. Each multiple of 90 degrees is a station, so a probe on
one of those bearings reads one section exactly."""

RING_PATCH_STATIONS = 8
"""Stations along each face patch of the band and of the one-piece front's
round cut. A boolean tests each tool face against every patch that it
overlaps, so one face round the whole ring makes each boolean slow. The mesher
also drops the nodes of a spline face that are closer than a fixed fraction of
the face's range. On one face round the whole ring, that left steps of nearly
two degrees on the round."""

RING_STATION_SPANS = 3
"""Knot spans between two neighbouring stations, round the ring. One span
holds the band exactly. But the export meshes the bore round on a grid that
starts from its knots, see cache.GRID_FACE_R. At one or two spans, that mesh
had seven times as many steps of 2 to 5 degrees."""

RING_FIT_TOLERANCE = 1e-4
"""Largest distance that _ring_body() accepts between a section's spline and
the points that it is fit to. A parameter change that the spline cannot follow
stops the build here."""


def _ring_angles():
    """The bearings of the ring insert's stations, in radians from +X."""
    return [2 * math.pi * i / LED_RING_STATIONS for i in range(LED_RING_STATIONS)]


def wheel_lip_relief():
    """The ceiling lifted clear of the ENC1 lip, out to the ring channel's
    inner wall.

    A plain annular lift rather than a step in _ring_section(), because the
    channel's inner wall is only LED_RING_INNER_FOOT_MIN tall at the east and
    west sides. A section step there would invert. As a cut of its own it
    merges with the channel wherever the two meet, and takes the whole wall
    where the wall is shorter than the lift.

    It reaches MERGE below CAVITY_FRONT so it breaks through the ceiling
    rather than ending on it. The annulus holds nothing: the pad's bore is at
    LIP_CLEAR_R, further out, and the lip is the only part under it.
    """
    x, y = board.wheel_center()
    top = CAVITY_FRONT + params.WHEEL_LIP_RELIEF
    tool = _hole(x, y, 2 * led_ring_inner_r(), CAVITY_FRONT - MERGE, top)
    return _isect(tool, _slab(_channel_clip(), CAVITY_FRONT - MERGE - 1, top + 1))


RING_INSERT_TOP_POINTS = 33
"""Points along the ring insert's top that its spline is fit to, at equal
intervals from where led_ring_bore_round() leaves the dish out to the insert's
outer face. The top is the one face that has to land flush with the shell's
own."""

RING_TOP_SPANS = 4
"""Spline spans across the insert's top. The dish is smooth over the band, so
a few spans follow it well inside RING_FIT_TOLERANCE."""

RING_ROUND_SPANS = 16
"""Spline spans along the bore round. This many hold the arc to well under a
micrometre. More spans do not change the exported mesh, because the mesher
adds its own nodes across the round, see cache.GRID_DEFLECTION."""


def _line(a, b):
    """A straight piece of a ring section, from (r, z) `a` to `b`, in one span.
    See _ring_body()."""
    d = (b[0] - a[0], b[1] - a[1])
    return 1, [a, b], d, d


def _round_piece(angle, trim=0.0, inward=True):
    """The led_ring_bore_round() arc on the bearing `angle` as a curved piece of
    a ring section, with its exact tangent at each end. See _ring_body().

    `inward` runs the arc from the dish down to the bore, in the order of
    led_ring_bore_round(). Otherwise it runs from the bore up to the dish."""
    radius = params.RING_BORE_ROUND
    points = led_ring_bore_round(angle, trim)
    centre_r = WHEEL_OPENING_R + radius
    centre_z = points[-1][1] - radius * math.sin(trim)
    if not inward:
        points = points[::-1]
    # Measured off the bore side, so that the bore end reads pi and not -pi.
    first, last = (
        math.pi - math.atan2(z - centre_z, centre_r - r)
        for r, z in (points[0], points[-1])
    )

    def tangent(a):
        sweep = (last - first) * radius
        return -sweep * math.sin(a), sweep * math.cos(a)

    return RING_ROUND_SPANS, points, tangent(first), tangent(last)


def _insert_section(angle, *, step_radius=LIP_CLEAR_R):
    """The ring insert's band on the bearing `angle`, as the pieces that
    _ring_body() takes.

    The ring without its lobes: a plain band from the wheel bore out to
    led_ring_face_r(), under the dish, standing on the cavity ceiling. Its one
    plumb side is the circle that shows at the face, so that side takes
    RING_INSERT_FACE_FIT. The top lands flush with the shell's own. The bore
    faces the knob, where the shell's seat used to stand, so it keeps that
    radius and WHEEL_OPENING_CLEARANCE with it, and takes no fit.
    The top meets the bore on led_ring_bore_round(), not on a sharp edge.

    The underside stands at LED_RING_FOOT inside the step and drops to
    CAVITY_FRONT outside it. With the flange, the step clears the analytic
    cylinder at LIP_CLEAR_R. Adhesive holds the insert in place. The dome
    ring catches it if the adhesive fails, and the flange retains it at the
    front.

    The pieces run clockwise in (r, z): up the bore, over the round, out along
    the top, down the outer face, and back in along the underside. The top
    leaves the round on the round's own tangent, so the two meet with no
    crease.
    """
    from .keypad import face_floor_at

    wx, wy = board.wheel_center()
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    outer = led_ring_insert_outer_r()
    round_piece = _round_piece(angle, inward=False)
    _, arc, _, (tr, tz) = round_piece
    bore, leave = arc[0], arc[-1]
    count = RING_INSERT_TOP_POINTS
    top = [leave] + [
        (r, face_floor_at(wx + r * cos_a, wy + r * sin_a))
        for r in (
            leave[0] + (outer - leave[0]) * i / (count - 1) for i in range(1, count)
        )
    ]
    reach = outer - leave[0]
    return [
        _line((WHEEL_OPENING_R, LED_RING_FOOT), bore),
        round_piece,
        (RING_TOP_SPANS, top, (reach, reach * tz / tr), None),
        _line(top[-1], (outer, CAVITY_FRONT)),
        _line((outer, CAVITY_FRONT), (step_radius, CAVITY_FRONT)),
        _line((step_radius, CAVITY_FRONT), (step_radius, LED_RING_FOOT)),
        _line((step_radius, LED_RING_FOOT), (WHEEL_OPENING_R, LED_RING_FOOT)),
    ]


RING_BORE_ROUND_POINTS = 2 * RING_ROUND_SPANS + 1
"""Points along the round on the ring's inner edge, at equal steps of angle
from the dish down to the bore. _ring_body() fits the round's spline to
them, two to each span."""


def led_ring_bore_round(angle, trim=0.0):
    """[(r, z)] of the round on the ring's inner edge on the bearing `angle`.

    The points run from where the round leaves the dish down to where it meets
    the plumb bore at WHEEL_OPENING_R. The arc has radius RING_BORE_ROUND and
    is tangent to both.

    The dish is not level at the bore. It falls outward on the X axis, where
    the face rolls off, and rises on the crown. So the round takes the dish's
    slope where it leaves it, and the arc's centre stands RING_BORE_ROUND out
    from the bore on every bearing.

    `trim` stops the arc that many radians short of each tangent point.
    _insert_section() ends the insert's top on the whole arc, and
    led_ring_bore_round_cut() cuts the trimmed arc into the one-piece front.
    """
    from .keypad import face_floor_at

    wx, wy = board.wheel_center()
    cos_a, sin_a = math.cos(angle), math.sin(angle)

    def dish(r):
        return face_floor_at(wx + r * cos_a, wy + r * sin_a)

    radius = params.RING_BORE_ROUND
    centre_r = WHEEL_OPENING_R + radius
    leave = centre_r
    step = 0.01
    for _ in range(4):
        slope = math.atan((dish(leave + step) - dish(leave - step)) / (2 * step))
        leave = centre_r - radius * math.sin(slope)
    centre_z = dish(leave) - radius * math.cos(slope)
    if centre_z <= LED_RING_FOOT:
        raise ValueError(
            f"RING_BORE_ROUND {radius:.2f} takes the whole bore wall at "
            f"{math.degrees(angle):.0f} degrees: the round meets the bore at "
            f"{centre_z:.2f}, at or under the insert's foot at {LED_RING_FOOT:.2f}"
        )
    first, last = math.pi / 2 + slope + trim, math.pi - trim
    return [
        (
            centre_r + radius * math.cos(first + (last - first) * i / (RING_BORE_ROUND_POINTS - 1)),
            centre_z + radius * math.sin(first + (last - first) * i / (RING_BORE_ROUND_POINTS - 1)),
        )
        for i in range(RING_BORE_ROUND_POINTS)
    ]


BORE_ROUND_CUT_STEP = 0.01
"""How far the one-piece front's round cut stops short of the dish and of the
bore, measured normal to each.

A cut that meets either surface on its tangent line meshes torn, because the
two surfaces touch along that line and do not cross it. Stopped this far
short, each end of the cut crosses its surface at an angle. The step it
leaves is under any print's resolution.

At the bore, the cut runs on down the arc's own tangent and through the bore,
rather than in square from the arc's end. A square end leaves a ledge parallel
to the underside, and checks/fab.py reads that as a sheet and not an edge."""


def _bore_round_cut_section(angle):
    """The material the round takes off the one-piece front on the bearing
    `angle`, as the pieces that _ring_body() takes: under the air over the
    dish, over the trimmed arc, down its tangent into the bore, and MERGE into
    the bore so the cut leaves the solid rather than ending on its surface. The
    pieces run clockwise in (r, z)."""
    trim = math.acos(1 - BORE_ROUND_CUT_STEP / params.RING_BORE_ROUND)
    round_piece = _round_piece(angle, trim)
    (top_r, top_z), (low_r, low_z) = round_piece[1][0], round_piece[1][-1]
    over = top_z + 1
    past = WHEEL_OPENING_R - BORE_ROUND_CUT_STEP
    below = low_z - (low_r - past) / math.tan(trim)
    inside = WHEEL_OPENING_R - MERGE
    return [
        round_piece,
        _line((low_r, low_z), (past, below)),
        _line((past, below), (inside, below)),
        _line((inside, below), (inside, over)),
        _line((inside, over), (top_r, over)),
        _line((top_r, over), (top_r, top_z)),
    ]


def led_ring_bore_round_cut():
    """The cut that rounds the one-piece front's inner ring edge.

    _ring_body() builds it through the same stations as led_ring_insert(), off
    the same led_ring_bore_round() arc, trimmed by BORE_ROUND_CUT_STEP at each
    end. So the one-piece front carries the insert's round to within that
    step."""
    return _ring_body(_bore_round_cut_section)


LOBE_FLANGE_STOP = 0.15
"""How far outside LIP_CLEAR_R the dome of each arc stops on the two-part
insert, see _lobe_path(). The section goes straight up from there, inside the
flange. The radius is clear of the band's step and of _groove_fill(), so the
face that closes the section lies on no other face."""

LOBE_WEDGE_POINTS = 12
"""Points on the arc of the plan wedge each arc of the dome ring is cut to.
The wedge's arc stands a millimetre outside the ring's outer face. At this
count, its chords do not reach in that far on an arc of up to one turn."""


def led_ring_lobe_flat():
    """Height of the flat top of the dome ring: RING_LOBE_FIT under the cavity
    ceiling, so it clears the shell outside the flange relief."""
    return CAVITY_FRONT - params.RING_LOBE_FIT


def _lobe_top():
    """Height of the dome ring's top inside the flange rim: midway between the
    cavity ceiling and the flange top.

    So the ring overlaps the flange on the two-part insert and the shell on
    the one-piece front, and does not only touch them. It stays under the
    flange top, so nothing stands over the flange top outside the band."""
    return (CAVITY_FRONT + led_ring_flange_z()[1]) / 2


def _lobe_step():
    """[(r, z)] of the chamfer that joins the flange rim to the flat top of the
    dome ring: its top end on the rim, and its bottom end on the flat top.

    The chamfer stands at 45 degrees. It is tangent to a circle of radius
    RING_LOBE_FIT whose centre stands that far outside the flange rim at the
    cavity ceiling. The relief stands PCBWAY_ASSEMBLY_CLEARANCE outside the
    rim. While the two values are equal, the centre is the bottom edge of the
    relief, so the chamfer keeps that clearance to the edge. The chamfer is
    the same on every arc.

    The step was a round on that circle. A round is tangent to the rim, and
    two faces that touch along a tangent line mesh torn. The chamfer meets the
    rim at an angle and revolves into one cone."""
    radius = params.RING_LOBE_FIT
    rim = led_ring_flange_outer_r()
    return [
        (rim, CAVITY_FRONT - radius * (math.sqrt(2) - 1)),
        (rim + radius * (2 - math.sqrt(2)), led_ring_lobe_flat()),
    ]


def led_ring_lobe_outer_r():
    """Radius of the dome ring's vertical outer face: RING_LOBE_WALL outside
    the dome rim."""
    return led_ring_lobe_rim_r() + params.RING_LOBE_WALL


def led_ring_lobe_lid():
    """[(r, z)] of the two-part insert's top over the dome ring, from the
    band's outer face outward.

    The flange top out to the flange rim, down the rim to the chamfer of
    _lobe_step(), the chamfer down to the flat top, and the RING_LOBE_SHOULDER chamfer down to the
    vertical outer face. Nothing stands over the flange top outside the band,
    so the front shell needs no pocket over the ring. The chamfer keeps a
    pressed cap flange off the corner, see RING_LOBE_SHOULDER."""
    _, flange_top = led_ring_flange_z()
    rim = led_ring_flange_outer_r()
    arc = _lobe_step()
    flat = led_ring_lobe_flat()
    outer = led_ring_lobe_outer_r()
    leg = params.RING_LOBE_SHOULDER
    if outer - max(leg, 0.0) <= arc[-1][0]:
        raise ValueError(
            f"RING_LOBE_SHOULDER {leg:.2f} runs past the step of the dome ring "
            f"at {arc[-1][0]:.2f}, so the ring has no flat top left"
        )
    lid = [(led_ring_insert_outer_r(), flange_top), (rim, flange_top), *arc]
    if leg <= 0:
        return lid + [(outer, flat)]
    return lid + [(outer - leg, flat), (outer, flat - leg)]


def _lobe_path(flange=False):
    """The section of the dome ring as a path for _path_face(), in radius
    from the wheel axis and height.

    Going round from inside the flange: the line of the _lobe_step() chamfer
    down through the flange rim to the flat top, the RING_LOBE_SHOULDER chamfer,
    the outer face down to the rim, the rim land, and the dome back in and up
    to the ring's underside. Inside the flange rim, the top is _lobe_top().
    The dome is exact curves, so it revolves into smooth faces.

    With `flange`, the dome stops LOBE_FLANGE_STOP outside LIP_CLEAR_R, and
    the section goes straight up from there into the flange. The blend stands
    inside LIP_CLEAR_R, where _ring_support() cuts the flange back. A section
    that went up at the blend left a fin there, from the cavity ceiling up to
    _lobe_top(), on every arc. Inside that point, _flange_contour_cut() gives
    the flange's underside the same dome.

    The dome is open on the inner side. A wall there would have to stand
    between the LED's inner edge and the ENC1 lip, and LIP_CLEAR_R leaves 0.20
    of room for one. Nothing is lost by leaving it out: the band sits directly
    over that half of the package and takes its light.

    The dome is _dome_pieces(), so on the two-part insert the flange's contour
    continues the dome between the arcs, see _flange_contour().
    """
    top = _lobe_top()
    (cross_r, cross_z), (r0, z0) = _lobe_step()
    inner = r0 - (top - z0) * (r0 - cross_r) / (cross_z - z0)
    lid = led_ring_lobe_lid()
    tail = lid[-2:] if params.RING_LOBE_SHOULDER > 0 else lid[-1:]
    end = LIP_CLEAR_R + LOBE_FLANGE_STOP if flange else led_ring_lobe_blend_r()
    if flange:
        base, _ = led_ring_flange_z()
        if led_ring_lobe_dome_z(end) < base:
            raise ValueError(
                f"the dome of the dome ring stops at "
                f"{led_ring_lobe_dome_z(end):.3f}, under the flange base at "
                f"{base:.3f}, so the arc would close outside the flange"
            )
    return [
        (inner, top),
        (r0, z0),
        *tail,
        (led_ring_lobe_outer_r(), led_ring_lobe_rim_z()),
        *_dome_pieces(end),
        (end, top),
    ]


def _lobe_section(flange=False):
    """[(r, z)] of the dome ring's section, _lobe_path() with each curve as
    its points. For the functions that measure a distance to the section."""
    return _flatten(_lobe_path(flange))


def led_ring_lobe_roof():
    """Least material between the dome and the two-part insert's top over it,
    led_ring_lobe_lid().

    Measured normal to that top and not vertically, because checks/fab.py reads
    by inward rays. The least wall is under the chamfer of _lobe_step(), where the top falls from
    the flange to the ring's flat top. RING_FLANGE_OVERLAP sets where that is.

    Read on points of the exact dome, because its slope changes all the way
    along. Only the dome under the flange base counts. Inside
    led_ring_dome_cross_r(), the dome is the flange's underside on every
    bearing, and led_ring_flange_web() reads the wall over it. The vertical
    outer face is not read, because RING_LOBE_WALL sets it."""
    flange_rim = led_ring_flange_outer_r()
    bottom, _ = led_ring_flange_z()
    dome = [(r, z) for r, z in _dome_points() if r >= flange_rim or z <= bottom]
    return _polyline_gap(dome, led_ring_lobe_lid())


def _point_to_segment(p, a, b):
    """Distance from (r, z) `p` to the segment `a` to `b` in the same plane."""
    dr, dz = b[0] - a[0], b[1] - a[1]
    t = ((p[0] - a[0]) * dr + (p[1] - a[1]) * dz) / (dr * dr + dz * dz)
    t = max(0.0, min(1.0, t))
    return math.hypot(p[0] - (a[0] + t * dr), p[1] - (a[1] + t * dz))


LOBE_END_LAP = 0.2
"""Height above the flange's underside where the cut of _lobe_land_ramp()
stops, so the land cut goes through that underside and does not end on it."""

LOBE_LAND_MARGIN = 0.05
"""Wall over FAB_MIN_WALL under the ring's flat top at the point where the
land of _lobe_land_ramp() leaves the dome."""

LOBE_LAND_BACK = 0.1
"""Distance past the dome where the cut of _lobe_land_ramp() starts, inside
the band's inner edge, so the cut's side does not lie on the dome."""

LOBE_END_RUN = 0.3
"""Distance along the face of _lobe_clip() from the top of that cut to the
end plane of an arc, so the end plane stands in the flange only."""


def _lobe_land_ramp(axis):
    """(line_y, meet_y, top_y, top, back): the land of _lobe_lands() past
    each arc end on the two-part insert, as distances from the X axis along
    the face of _lobe_clip() on the side `axis`.

    Each arc runs on past its end, under the flange. Its land follows the
    dome up to `line_y`, where FAB_MIN_WALL of FAB_PROCESS plus
    LOBE_LAND_MARGIN stays under the ring's flat top. From there the land is
    one straight line on the dome's slope at that point. It goes under the
    flange rim and meets the flange's underside at `meet_y`. So the land has
    no flat and no step, and the arc has no end face and needs no chamfer.

    The wall under the flat top thins along the line, down to the flange
    rim. The dome's slope falls toward the X axis, so the line stays above
    the dome and outside _flange_contour_cut(). A land under the dome left a
    foot of 0.76 between the dome and the clip face, and this function stops
    if the line goes under the dome. The cut goes on along the line to
    `top_y`, at the height `top`.

    The line and the flange's underside stand above the dome at the band's
    inner edge, so a cut that started there left a plumb step on that edge.
    `back` is how far inside that edge the cut starts: LOBE_LAND_BACK past
    the last point where the dome stands under the line or under the
    flange's underside. So the land and the underside run in to the dome."""
    wall = params.RING_LOBE_WALL
    rim = led_ring_lobe_rim_r()
    room = led_ring_clip_reach(axis) - params.PCBWAY_ASSEMBLY_CLEARANCE
    inner = room - wall
    under = led_ring_flange_z()[0]
    least = params.FAB_MIN_WALL[params.FAB_PROCESS] + LOBE_LAND_MARGIN
    floor = led_ring_lobe_flat() - least
    half = math.sqrt(rim * rim - inner * inner)

    def dome(y):
        return led_ring_lobe_dome_z(min(rim, math.hypot(inner, y)))

    # Bisection for the distance where the dome stands at the floor.
    lo, hi = 0.0, half
    for _ in range(60):
        mid = (lo + hi) / 2
        if dome(mid) > floor:
            lo = mid
        else:
            hi = mid
    line_y = hi
    step = 1e-4
    slope = (dome(line_y - step) - dome(line_y + step)) / (2 * step)
    if slope <= 0:
        raise ValueError(
            f"the dome does not rise toward the X axis {line_y:.2f} from it, "
            f"so the dome ring's land has no slope to go on with"
        )
    top = under + LOBE_END_LAP
    meet_y = line_y - (under - floor) / slope
    top_y = line_y - (top - floor) / slope
    if top_y - LOBE_END_RUN <= 0:
        raise ValueError(
            f"the dome ring's land cut stops {top_y:.2f} from the X axis, "
            f"with no room for LOBE_END_RUN {LOBE_END_RUN:.2f}"
        )
    for k in range(LOBE_LAND_POINTS + 1):
        y = meet_y + (line_y - meet_y) * k / LOBE_LAND_POINTS
        if floor + (line_y - y) * slope < dome(y) - 1e-6:
            raise ValueError(
                f"the dome ring's land goes under the dome {y:.2f} from the "
                f"X axis, which leaves a foot at the clip face"
            )
    cross = led_ring_dome_cross_r()
    back = 0.0
    for k in range(4 * LOBE_LAND_POINTS + 1):
        y = line_y * k / (4 * LOBE_LAND_POINTS)
        level = min(under, floor + (line_y - y) * slope)
        if dome(y) >= level:
            continue
        # Bisection for the radius where the dome stands at the level.
        lo, hi = cross - 1.0, math.hypot(inner, y)
        if led_ring_lobe_dome_z(lo) < level:
            raise ValueError(
                f"the dome stands under {level:.2f} more than 1.0 inside "
                f"_flange_contour_cut(), {y:.2f} from the X axis"
            )
        for _ in range(60):
            mid = (lo + hi) / 2
            if led_ring_lobe_dome_z(mid) >= level:
                lo = mid
            else:
                hi = mid
        back = max(back, inner - math.sqrt(max(0.0, lo * lo - y * y)))
    return line_y, meet_y, top_y, top, back + LOBE_LAND_BACK


def _lobe_end_bearing(bearing):
    """Bearing of the end plane of the arc end on `bearing`, on the two-part
    insert. The plane stands where the arc has material only in the flange:
    LOBE_END_RUN nearer to the X axis than the top of the cut of
    _lobe_land_ramp(), and with the band's inner edge LOBE_END_RUN inside
    _flange_contour_cut()."""
    axis = round(bearing / math.pi) * math.pi
    turn = bearing - axis
    room = led_ring_clip_reach(axis % math.tau) - params.PCBWAY_ASSEMBLY_CLEARANCE
    inner = room - params.RING_LOBE_WALL
    cross = led_ring_dome_cross_r() - LOBE_END_RUN
    if cross <= inner:
        raise ValueError(
            f"the flange's contour cut at {led_ring_dome_cross_r():.3f} does "
            f"not reach LOBE_END_RUN {LOBE_END_RUN:.2f} past the inner edge "
            f"of the dome ring's land at {inner:.3f}"
        )
    stop = min(
        math.atan2(_lobe_land_ramp(axis % math.tau)[2] - LOBE_END_RUN, room),
        math.acos(inner / cross),
    )
    if abs(turn) <= stop:
        return bearing
    return axis + math.copysign(stop, turn)


def _lobe_end_turn():
    """Largest angle that an arc of the dome ring runs on past its end, on
    the two-part insert."""
    return max(
        abs(bearing - _lobe_end_bearing(bearing))
        for extent in led_ring_lobe_extents()
        for bearing in extent
    )


def _lobe_solid(extent, path, corners=False):
    """One arc of the dome ring, or its fill: the (r, z) section `path`
    revolved about the wheel axis and cut to the plan wedge of `extent` and
    to _lobe_clip(), see led_ring_lobe_extents() and _path_face().

    The wedge comes first. The clip can cut a full turn of a narrow section
    into two pieces, and _isect() keeps only one.

    With `corners`, each end of the arc runs on to _lobe_end_bearing(). Only
    the two-part insert has the flange that the arc runs on under. The clip
    then also keeps all that stands inside the flange rim. So the land of
    _lobe_land_ramp() runs on past the clip's face to the rim, and no plumb
    step stays under the rim where the land goes under it. The relief of
    led_ring_flange_relief() already clears that radius."""
    wx, wy = board.wheel_center()
    start, end = extent
    if corners and end - start < math.tau - 1e-9:
        start, end = _lobe_end_bearing(start), _lobe_end_bearing(end)
    body = Pos(wx, wy, 0) * revolve(_path_face(path), Axis.Z)
    zs = [z for _, z in _flatten(path)]
    low, high = min(zs) - 1, max(zs) + 1
    if end - start < math.tau - 1e-9:
        reach = led_ring_lobe_outer_r() + 1
        plan = [(wx, wy)]
        for i in range(LOBE_WEDGE_POINTS + 1):
            a = start + (end - start) * i / LOBE_WEDGE_POINTS
            plan.append((wx + reach * math.cos(a), wy + reach * math.sin(a)))
        with BuildSketch() as wedge:
            with BuildLine():
                Polyline(*plan, close=True)
            make_face()
        body = _isect(body, _slab(wedge.sketch.faces()[0], low, high))
    kept = _isect(body, _slab(_lobe_clip(), low, high))
    if not corners:
        return kept
    with BuildSketch() as rim:
        with Locations((wx, wy)):
            Circle(led_ring_flange_outer_r())
    return _fuse(kept, _isect(body, _slab(rim.sketch.faces()[0], low, high)))


def led_ring_lobes(flange=False):
    """The dome ring on the insert's underside, one solid for each arc of
    led_ring_lobe_spans(). `flange` gives the arcs of the two-part insert,
    see _lobe_section().

    The band stops short of the LEDs, at led_ring_face_r(), so none of it sits
    over the outer half of a package. The dome ring reaches out and down
    instead: a dome that wraps the LEDs, a wall outside the dome's rim, and a
    flat top under the cavity ceiling. Inside the flange rim, the ring stands
    up into the band and the flange, so the three fuse. The flange holds the
    insert, so the ring only carries light.

    Each arc is one revolved section, so the dome has no rounds or sides
    between two LEDs on one arc. The section's curves are exact, so the dome
    has no facets, and the chamfer of _lobe_step() is one cone.
    """
    top = _lobe_top()
    _, flange_top = led_ring_flange_z()
    if not CAVITY_FRONT < top < flange_top:
        raise ValueError(
            f"the dome ring stands to {top:.2f} inside the flange rim, not "
            f"between the cavity ceiling at {CAVITY_FRONT:.2f} and the flange "
            f"top at {flange_top:.2f}: RING_FLANGE_T "
            f"{params.RING_FLANGE_T:.2f} or RING_FLANGE_DROP "
            f"{params.RING_FLANGE_DROP:.2f} has taken the flange top too low"
        )
    least = params.RING_LOBE_WALL
    roof = led_ring_lobe_roof()
    if roof < least - 1e-9:
        raise ValueError(
            f"the dome leaves {roof:.3f} of insert above it, under "
            f"RING_LOBE_WALL {least:.2f}: RING_FLANGE_OVERLAP "
            f"{params.RING_FLANGE_OVERLAP:.2f} puts the step down to the "
            f"ring's flat top over too high a part of the dome, or "
            f"RING_LOBE_WRAP {params.RING_LOBE_WRAP:.2f}, RING_LOBE_GAP "
            f"{params.RING_LOBE_GAP:.2f} or RING_LOBE_SHOULDER "
            f"{params.RING_LOBE_SHOULDER:.2f} has thinned it"
        )
    path = _lobe_path(flange)
    # The pockets come first and the lands in reverse. In the other order,
    # the second land cut of one arc came back with more volume than it had.
    cuts = [*led_ring_lobe_pockets(), *reversed(_lobe_lands(flange))]
    out = []
    for extent in led_ring_lobe_extents():
        whole = _lobe_solid(extent, path, corners=flange)
        arc = _cut(whole, *cuts)
        if not arc.is_valid or len(arc.solids()) != 1 or arc.volume >= whole.volume:
            raise ValueError(
                f"the cuts of the dome ring's arc at "
                f"{math.degrees(extent[0]) % 360:.1f} degrees left "
                f"{arc.volume:.3f} of {whole.volume:.3f}, not one valid solid "
                f"with less volume"
            )
        out.append(arc)
    return out


def _lobe_fill_section():
    """[(r, z)] of the fill that closes the fit over the dome ring on the
    one-piece front.

    Outside the flange rim, the insert's ring stops RING_LOBE_FIT under the
    cavity ceiling. The one-piece front fills this gap to join the ring to the
    shell.

    The fill starts RING_LOBE_FIT under the ring's flat top, inside the ring,
    and stops MERGE over the ceiling, inside the shell. So each of its joints
    overlaps material and does not only touch it.

    Its outer side continues the RING_LOBE_SHOULDER chamfer up to the ceiling.
    The chamfer stays one plane, so a pressed SW6 flange meets the same surface
    as on the two-part build. Under the ring's flat top, the outer side goes
    plumb down from the chamfer's top edge, inside the ring. So the fill lies
    on the chamfer only above the ring. A fill that also lay on the ring's
    own chamfer left that face invalid where _lobe_clip() cuts both.

    Its inner end stands at led_ring_dome_cross_r(), where the ring stands
    over the ceiling. So its inner corners are inside the ring and the shell,
    and the fill also closes the gap over the chamfer of _lobe_step(). Each fill covers the
    bearings of its arc, see led_ring_lobe_extents(). An arc stops where
    _lobe_clip() reaches the flange rim, so the fill is wider than
    RING_LOBE_WALL at its ends too. A fill that stopped short of its arc left
    an invalid face on the chamfer that the two share.
    """
    flat = led_ring_lobe_flat()
    outer = led_ring_lobe_outer_r()
    leg = params.RING_LOBE_SHOULDER
    top = CAVITY_FRONT + MERGE
    dip = min(params.RING_LOBE_FIT, leg) if leg > 0 else params.RING_LOBE_FIT
    low = flat - dip
    start = led_ring_dome_cross_r()
    dome = led_ring_lobe_dome_z(start)
    if dome >= low:
        raise ValueError(
            f"the fill over the dome ring starts at r {start:.2f}, where the "
            f"dome stands at {dome:.2f}, over the fill's bottom at {low:.2f}: "
            f"the fill would hang below the ring"
        )
    if leg <= 0:
        return [(start, low), (outer, low), (outer, top), (start, top)]
    corner = outer - leg
    return [
        (start, low),
        (corner, low),
        (corner, flat),
        (corner - (top - flat), top),
        (start, top),
    ]


def led_ring_lobe_fills():
    """The fills that close the fit over the dome ring on the one-piece front,
    one for each arc of led_ring_lobe_spans().

    front_shell(one_piece=True) fuses them before its key cuts. So a
    counterbore that reaches over the ring stays open, and the gap under it
    stays the gap a cap needs."""
    section = _lobe_fill_section()
    return [_lobe_solid(extent, section) for extent in led_ring_lobe_extents()]


def _section_poles(spans, points, start, end):
    """(poles, error): one piece of a ring section as a clamped cubic B-spline
    of `spans` equal spans, fit by least squares to the (r, z) `points`, which
    stand at equal steps of the piece's parameter.

    The end poles are held on the piece's two ends. Where `start` or `end`
    gives the derivative at that end, the next pole in is held on it too, so
    the piece leaves that end on that exact tangent. error is the largest
    distance from the spline to a point."""
    import numpy as np

    from .stack import _basis, _fit

    count = spans + 3
    data = np.asarray(points, float)
    held = {0: data[0], count - 1: data[-1]}
    if start is not None:
        held[1] = data[0] + np.asarray(start, float) / (3 * spans)
    if end is not None:
        held[count - 2] = data[-1] - np.asarray(end, float) / (3 * spans)
    knots = [0.0] * 4 + [i / spans for i in range(1, spans)] + [1.0] * 4
    basis = _basis(knots, np.linspace(0.0, 1.0, len(data)))
    if len(held) == count:
        poles = np.array([held[i] for i in range(count)])
    else:
        poles = np.stack(
            [
                _fit(basis, data[:, k], {i: p[k] for i, p in held.items()})
                for k in (0, 1)
            ],
            axis=1,
        )
    return poles, float(np.max(np.hypot(*(basis @ poles - data).T)))


def _ring_body(section):
    """The closed band round the wheel axis that has the section
    `section(angle)` on every station's bearing.

    A section is a list of pieces in order, clockwise in (r, z), so that the
    surface faces out of the band. Each piece is (spans, points, start, end),
    and _section_poles() fits it with a clamped cubic of that many spans. The
    joints between pieces are the only corners in a section, and a piece that
    gives the tangent at a joint meets its neighbour there with no crease.
    Each piece must have the same spans at every station.

    Round the ring, each pole runs on a periodic cubic spline through its
    place at every station. So the band is one smooth surface between those
    joints, and on each station's bearing it is that station's section
    exactly. The surface goes in as patches, RING_PATCH_STATIONS long and one
    piece wide, which a shell sews closed.

    Nothing clips the band. The ring stands inside the cavity wall on every
    bearing, so there is no chord to cut. The cavity wall used to cut both the
    channel and the insert flat near the X axis, and that flat is what stopped
    the part going in."""
    import numpy as np

    from .stack import _basis, _bspline_patches

    wx, wy = board.wheel_center()
    angles = _ring_angles()
    count = len(angles)
    if count % RING_PATCH_STATIONS:
        raise ValueError(
            f"RING_PATCH_STATIONS {RING_PATCH_STATIONS} does not divide "
            f"LED_RING_STATIONS {count}"
        )
    rows, spans = [], None
    for angle in angles:
        pieces = section(angle)
        if spans is None:
            spans = [piece[0] for piece in pieces]
        elif [piece[0] for piece in pieces] != spans:
            raise ValueError(
                f"the LED ring section at {math.degrees(angle):.1f} degrees has "
                f"other spans than the first station's"
            )
        poles = []
        for i, piece in enumerate(pieces):
            fitted, error = _section_poles(*piece)
            if error > RING_FIT_TOLERANCE:
                raise ValueError(
                    f"piece {i} of the LED ring section at "
                    f"{math.degrees(angle):.1f} degrees strays {error:.2g} from "
                    f"its points, more than RING_FIT_TOLERANCE "
                    f"{RING_FIT_TOLERANCE:g}"
                )
            poles.extend(fitted if not poles else fitted[1:])
        if math.dist(poles[0], poles[-1]) > 1e-9:
            raise ValueError(
                f"the LED ring section at {math.degrees(angle):.1f} degrees "
                f"does not close"
            )
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        rows.append([(wx + r * cos_a, wy + r * sin_a, z) for r, z in poles])

    u_knots, joints = [0.0] * 4, [0.0]
    for m in spans:
        start = joints[-1]
        u_knots += [start + k for k in range(1, m)] + [start + m] * 3
        joints.append(start + m)
    u_knots.append(joints[-1])

    # Periodic interpolation through the stations: (c[k-1] + 4c[k] + c[k+1])/6
    # is the value at station k.
    places = np.array(rows).reshape(count, -1)
    eye = np.eye(count)
    ring = (4 * eye + np.roll(eye, 1, axis=1) + np.roll(eye, -1, axis=1)) / 6
    c = np.linalg.solve(ring, places)
    # One period of that spline is a clamped one with a knot at each station,
    # and RING_STATION_SPANS only adds knots. So the least squares fit to dense
    # samples of it is exact.
    spans_v = RING_STATION_SPANS * count
    v = np.linspace(0.0, count, 4 * spans_v + 1)
    k = np.minimum(np.floor(v).astype(int), count - 1)
    s = (v - k)[:, None]
    weights = (
        (1 - s) ** 3 / 6,
        (3 * s**3 - 6 * s**2 + 4) / 6,
        (-3 * s**3 + 3 * s**2 + 3 * s + 1) / 6,
        s**3 / 6,
    )
    values = sum(w * c[(k + j - 1) % count] for j, w in enumerate(weights))
    v_knots = (
        [0.0] * 4
        + [count * i / spans_v for i in range(1, spans_v)]
        + [float(count)] * 4
    )
    v_poles = np.linalg.lstsq(_basis(v_knots, v), values, rcond=None)[0]
    poles = v_poles.reshape(spans_v + 3, -1, 3).transpose(1, 0, 2)

    patches = _bspline_patches(
        poles.tolist(),
        u_knots,
        v_knots,
        u_breaks=joints,
        v_breaks=[float(i) for i in range(0, count + 1, RING_PATCH_STATIONS)],
    )
    body = Solid(Shell(patches))
    if not body.is_valid or body.volume <= 0:
        raise ValueError(
            "the LED ring band did not close into a valid solid. A section "
            "that runs counterclockwise turns it inside out"
        )
    return body


@cache.solid
def led_ring_insert(flange=True):
    """The translucent ring that fills the void the shell leaves round the
    wheel.

    It is a light guide rather than a window. A dome ring in three arcs
    reaches down over the six LEDs and feeds the band, and the band carries
    that light round to the east and west, where no LED sits and the face
    would otherwise read as six dots.

    It goes in from inside the shell and rises straight up. The band and the
    dome ring clear the cavity wall along that path.

    The flange is what holds it. The flange stands under the ceiling of
    led_ring_flange_relief(), so the part cannot pass outward through the face
    at all. Nothing of it stands over the flange top outside the band, so the
    shell needs no other cut. The part can still drop back into the cavity, so
    it needs adhesive the way the IR window does. Glue it while the front
    shell lies face down, before the board goes in.

    If the bond lets go, the dome ring catches the part. Its arcs stand over
    the board on both sides of each axis of the wheel, so the part comes down
    level and stops before it reaches the ENC1 flange. The insert had six feet
    for that before the dome ring went round the wheel. They stood lower than
    the dome ring's rim by less than the air that the dome keeps over the
    LEDs, so they did not touch first.

    It also carries the band the shell used to hold between the ring and the
    bore, so the lit face runs to the knob with no shell sheet anywhere in it.

    Print it in UTR-8100 by SLA, with the translucent finish. The Somos
    Taurus shell is opaque, so this part is the only path the light has to
    the face. A polished clear part shows six bright points and no band,
    because clear resin does not scatter light.

    The flange blocks the sightline through the face seam. Its underside takes
    the dome all round, so the arcs and the flange read as one surface, see
    _flange_contour(). The flange can be omitted for comparison with the
    one-piece front.
    """
    step_radius = LIP_CLEAR_R
    if flange:
        step_radius += params.RING_FLANGE_LOFT_CLEARANCE
    body = _fuse(
        _ring_body(functools.partial(_insert_section, step_radius=step_radius)),
        *led_ring_lobes(flange),
        *_ring_support(flange),
    )
    if not flange:
        return body
    # _web_fill() joins after the cut. Fused before it, the cut left an insert
    # from which a box cut came back empty between 30 and 60 degrees.
    return _fuse(_cut(body, _flange_contour_cut()), _web_fill())


def _ring_support(flange):
    """[Solid]: the flange of led_ring_insert() with _groove_fill(), joined,
    with one inner face on LIP_CLEAR_R and one rim.

    The parts reach MERGE inside LIP_CLEAR_R, and one cylinder cuts them back
    to it after the fuse. Parts that each had their own face on that cylinder
    left it in pieces, and a later box cut from the insert came back empty.
    The rim is the same case on a second cylinder. So the flange reaches MERGE
    past led_ring_flange_outer_r(), and one tube cuts it back to it."""
    if not flange:
        return []
    wx, wy = board.wheel_center()
    rim = led_ring_flange_outer_r()
    low = led_ring_flange_z()[0] - 2 * MERGE
    high = max(CAVITY_FRONT, led_ring_flange_z()[1]) + 2 * MERGE
    body = _cut(
        _fuse(led_ring_flange(reach=MERGE), _groove_fill()),
        _hole(wx, wy, 2 * LIP_CLEAR_R, low, high),
    )
    return [_cut(body, _cut(
        _hole(wx, wy, 2 * (rim + 2 * MERGE), low, high),
        _hole(wx, wy, 2 * rim, low - MERGE, high + MERGE),
    ))]


def _groove_fill():
    """A ring that closes the groove between the flange top and the band's
    underside, inside the band's step.

    The step stands RING_FLANGE_LOFT_CLEARANCE outside LIP_CLEAR_R, and the
    flange top stands under LED_RING_FOOT, so the two leave a groove there.
    Over _flange_contour(), the groove floor would stand on a web under
    FAB_MIN_WALL. The ring runs from inside the flange up into the band, so
    each of its faces is inside material. Its inner face stands MERGE / 2
    inside LIP_CLEAR_R, off the flange's own, see _ring_support(). Its bottom
    stands midway between the dome ring's top and the flange top, so no face
    of the two is on one plane."""
    x, y = board.wheel_center()
    _, top = led_ring_flange_z()
    outer = LIP_CLEAR_R + 2 * params.RING_FLANGE_LOFT_CLEARANCE
    low = (_lobe_top() + top) / 2
    high = LED_RING_FOOT + MERGE / 2
    return _cut(
        _hole(x, y, 2 * outer, low, high),
        _hole(x, y, 2 * (LIP_CLEAR_R - MERGE / 2), low - MERGE, high + MERGE),
    )


WEB_FILL_START = 0.25
"""How far outside LIP_CLEAR_R the section of _web_fill() reaches. The radius
is inside the flange and off LOBE_FLANGE_STOP, so the faces that close the
section lie on no other face."""


def _web_fill():
    """A ring that carries the web arc on from the flange's inner face up to
    the band's underside.

    The flange's inner face stands on LIP_CLEAR_R. The band's outer face
    stands RING_FLANGE_WEB less than that far outside it. So from the flange
    top up to LED_RING_FOOT, the band was a neck thinner than RING_FLANGE_WEB
    between those two faces, and PCBWay measured it. The ring fills the
    corner under the band inside LIP_CLEAR_R: the web arc up to the height of
    the corner, then a plumb face up to the band's underside. So the corner
    of the band and the flange top keeps the web arc's radius of insert in
    each direction.

    The ring stands over the top of the ENC1 lip and nearer to the wheel axis
    than LIP_CLEAR_R. checks/wheel_ring.py holds its clearance to the lip.
    Outside LIP_CLEAR_R, the section closes on a plumb face and a slope
    inside the flange and the band, off the web arc. So the ring shares the
    arc's torus with no other part. The one-piece front has no such corner
    and takes no ring."""
    wx, wy = board.wheel_center()
    corner_r, corner_z = _web_corner()
    inner = corner_r - _dome_plan()["web_r"]
    if not corner_z < LED_RING_FOOT or inner >= LIP_CLEAR_R:
        raise ValueError(
            f"the web fill needs the flange top at {corner_z:.2f} under the "
            f"band's foot at {LED_RING_FOOT:.2f}, and its plumb face at "
            f"{inner:.2f} inside LIP_CLEAR_R {LIP_CLEAR_R:.2f}"
        )
    root = LIP_CLEAR_R + WEB_FILL_START
    high = LED_RING_FOOT + MERGE / 4
    return Pos(wx, wy, 0) * revolve(
        _path_face([
            _web_arc(start_r=LIP_CLEAR_R), (inner, high), (root, high),
            (root, (corner_z + LED_RING_FOOT) / 2),
        ]),
        Axis.Z,
    )


def _flange_contour_cut():
    """The cut that gives the flange's underside _flange_contour() all round.

    led_ring_insert() makes it after the fuse. The dome of each arc inside
    led_ring_dome_cross_r() is then inside the flange, so the cut makes that
    face. Outside the crossing and inside LIP_CLEAR_R, the cut lies on each
    arc's own dome, on one torus, see _flange_contour().

    Its floor stands MERGE under the contour's lowest point, under the flange
    base. It takes the contour only in to LIP_CLEAR_R, the flange's inner
    face. Inside that radius, its top stays flat at the height where the
    contour meets the face. _web_fill() joins after this cut and makes the
    rest of the contour."""
    least = params.RING_FLANGE_WEB
    web = led_ring_flange_web()
    if web < least:
        raise ValueError(
            f"the flange's contour leaves {web:.3f} of insert under the corner "
            f"of the band and the flange top, under RING_FLANGE_WEB "
            f"{least:.2f}: RING_FLANGE_WEB_MARGIN "
            f"{params.RING_FLANGE_WEB_MARGIN:.2f} is under zero"
        )
    wx, wy = board.wheel_center()
    points = _flatten(_flange_contour())
    outer = points[0][0]
    floor = min(z for _, z in points) - MERGE
    contour = [_web_arc(end_r=LIP_CLEAR_R)]
    inner_z = _flatten(contour)[-1][1]
    root = LIP_CLEAR_R - MERGE
    return Pos(wx, wy, 0) * revolve(
        _path_face([(root, floor), (outer, floor), *contour, (root, inner_z)]),
        Axis.Z,
    )


def led_ring_channel(fdm=False):
    """The void the LED ring lives in, as the cut. The two fronts take very
    different shapes.

    The recessed front has no channel at all any more. Its cut is one plain
    bore at led_ring_face_r(), from under the cavity ceiling clear through the
    face. So the shell keeps no roof, no inner wall and no web over the ring,
    and led_ring_insert() is the whole of what the light passes through. That
    is the point: the roof read 0.86 at the east and west sides, under the SLS
    minimum, and nothing in the stack reached it.

    front_shell() also cuts led_ring_flange_relief() for the insert's flange.
    The dome ring stays under the flange top inside the relief and under the
    cavity ceiling outside it, so the shell has no pocket over the ring.

    The FDM front keeps the old channel, because its own face sits lower and
    its roof and web are thick enough to print. It is one section revolved: an
    inner wall at led_ring_inner_r() under a 45 degree bevel, a flat ceiling at
    led_ring_top(True), and an outer wall that rakes in at 45 degrees from the
    mouth. The mouth is the flared end because that is where the light enters,
    off LEDs firing up out of the cavity.

    The overrun below the cavity ceiling holds the mouth radii, so the cut
    breaks through into the cavity and leaves that ceiling a clean edge rather
    than a feather.
    """
    x, y = board.wheel_center()
    if not fdm:
        # No clip. The circle stands inside the cavity wall on every bearing,
        # which is the whole job of led_ring_face_r().
        return _hole(x, y, 2 * led_ring_face_r(), CAVITY_FRONT - 1, SHELL_FRONT + 1)
    z0, z1 = CAVITY_FRONT - 1, led_ring_top(fdm)
    if params.LED_RING_INNER_CHAMFER >= led_ring_wall_height(fdm):
        raise ValueError("LED_RING_INNER_CHAMFER consumes the LED channel wall")
    inner, mouth_outer = led_ring_inner_r(), led_ring_mouth_outer_r()
    top = z1
    with BuildSketch(Plane.XZ) as section:
        with BuildLine():
            Polyline(
                (inner, z0),
                (mouth_outer, z0),
                (mouth_outer, CAVITY_FRONT),
                (led_ring_roof_outer_r(fdm), top),
                (led_ring_roof_inner_r(), top),
                (inner, z1 - params.LED_RING_INNER_CHAMFER),
                close=True,
            )
        make_face()
    channel = Pos(x, y, 0) * revolve(section.sketch, Axis.Z)
    return _isect(channel, _slab(_channel_clip(), z0, top))


def fdm_wheel_opening_r():
    """Radius of the FDM front's own bore: WHEEL_OPENING_R plus
    FDM_WHEEL_OPENING_CLEARANCE.

    The recessed front's bore stays at WHEEL_OPENING_R, and so does
    led_ring_inner_r(), which is derived off it. The extra radius is spent out
    of the web on this one shell rather than by moving the LED ring channel,
    which is the whole reason the FDM front carries a clearance of its own."""
    return WHEEL_OPENING_R + params.FDM_WHEEL_OPENING_CLEARANCE


def fdm_wheel_mouth_r():
    """Widest the FDM front's wheel opening gets, at the face itself, once
    FDM_WHEEL_OPENING_CHAMFER has opened the bore out at 45 degrees.

    What the budget against LED_RING_WALL is measured on, and what the flat face
    has to resume outside of."""
    return fdm_wheel_opening_r() + params.FDM_WHEEL_OPENING_CHAMFER


def _fdm_mouth_budget():
    """Keep the FDM bore and cone clear of the channel where their heights meet.

    The printed channel stops below the recessed front's channel. A wide mouth
    above that roof can cross its inner radius in plan without opening the
    channel. At the printed channel's actual top, the cone is widest of all
    heights that can meet it. Keep that radius strictly inside its inner wall;
    coincident edges can tear the exported mesh even when the solid is valid.
    """
    base = FDM_FACE - params.FDM_WHEEL_OPENING_CHAMFER
    overlap_height = max(0, led_ring_top(True) - base)
    spent = params.FDM_WHEEL_OPENING_CLEARANCE + overlap_height
    if spent >= params.LED_RING_WALL:
        raise ValueError(
            f"the FDM wheel mouth reaches {spent:.2f} into the "
            f"{params.LED_RING_WALL:.2f} LED_RING_WALL web at the printed "
            f"channel roof; FDM_WHEEL_OPENING_CHAMFER "
            f"{params.FDM_WHEEL_OPENING_CHAMFER:.2f} cuts into the channel"
        )


def wheel_opening(z0, z1, fdm=False):
    """The shell's wheel opening: one plain bore at WHEEL_OPENING_R, ceiling
    underside to the face, so below the keypad recess's wheel basin the face closes in flush
    to the wheel's fixed bezel with only WHEEL_OPENING_CLEARANCE between
    them. The top of the bore is opened out by that recess instead, a dish on
    the same axis whose floor the bore breaks through. No countersink and no
    window any more: nothing seats in it, and the LEDs show through the
    translucent face itself rather than through an opening.

    `fdm` swaps that bore for the printed front's own, the way
    stack.front_face(fdm) swaps the face it rises to. Two things change and
    both follow from that face being flat. The bore widens by
    FDM_WHEEL_OPENING_CLEARANCE, because a printed bore comes back tighter than
    the solid and there is no dish above it taking the fit off the knob. And a
    truncated cone is fused onto the cut, standing at the bore's own radius
    FDM_WHEEL_OPENING_CHAMFER below the face and opening out by that much again
    at it, so the arris the flat face would otherwise leave becomes a 45 degree
    lead-in. The cone carries on past the face at the same rake, so the cut
    breaks through rather than ending on a surface coincident with it.

    The bore stays inside the web, and _fdm_mouth_budget() holds the cone clear
    of the shorter FDM ring channel where their heights meet.
    Neither touches WHEEL_OPENING_R, since led_ring_inner_r() is derived off it
    and the LED ring channel would travel with any change to it.

    The cone is fused before the clip rather than after, so it is trimmed at
    the case's own side wall exactly as the bore is, rather than reaching past
    a boundary the bore respects."""
    x, y = board.wheel_center()
    if not fdm:
        tool = _hole(x, y, 2 * WHEEL_OPENING_R, z0, z1)
        return _isect(tool, _slab(_opening_clip(), z0, z1))

    _fdm_mouth_budget()
    bore = fdm_wheel_opening_r()
    base = FDM_FACE - params.FDM_WHEEL_OPENING_CHAMFER
    # The rake runs on past the face by MERGE so the cone leaves the solid
    # rather than ending in its surface, the same overrun every other cut here
    # takes for the same reason.
    reach = params.FDM_WHEEL_OPENING_CHAMFER + MERGE
    with BuildSketch(Plane.XZ) as section:
        with BuildLine():
            Polyline(
                (bore, base),
                (bore + reach, base + reach),
                (bore, base + reach),
                close=True,
            )
        make_face()
    cone = Pos(x, y, 0) * revolve(section.sketch, Axis.Z)
    tool = _fuse(_hole(x, y, 2 * bore, z0, z1), cone)
    return _isect(tool, _slab(_opening_clip(), z0, z1))
