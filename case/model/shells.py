"""The two shells and their joint features: the front skirt, the end catch
windows, the back lap with its seam shadow groove, and the detents.
"""

import functools
import math

from build123d import (
    Box,
    GeomType,
    Plane,
    Pos,
    Polygon,
    Rectangle,
    RectangleRounded,
    Compound,
    chamfer,
    extrude,
    loft,
)

import board
import cache
import params

from .backform import back_body
from .caps import _key_prism, cap_counterbore, cap_face_hole, cap_face_hole_lead_in
from .hardware import (
    end_screw_block,
    end_screw_cuts,
    end_screw_pilot,
    end_screw_wall_chamfer,
)
from .front_ledge import front_ledge_runs
from .support import front_support_cuts, support_obstacles, support_runs
from .ir import (
    emitter_bore,
    ir_window_opening,
    ir_window_rebate,
    ir_window_step,
)
from .keypad import keypad_outline_groove, keypad_recess_cut
from .mic import mic_bore, mic_duct, mic_face
from .qwiic import qwiic_slot, qwiic_knockout_panel, qwiic_knockout_tabs
from .reset import reset_bore, reset_chamfer, reset_guide
from .shape import (
    _cut,
    _fuse,
    _isect,
    _offset_face,
    _profiles,
    _ring,
    _slab,
)
from .stack import (
    CAVITY_FRONT,
    COUNTERBORE_TOP,
    front_face,
    LAP_IN,
    LAP_OUT,
    MERGE,
    SHELL_SEAM,
    SHELL_FRONT,
    SKIRT_BOTTOM,
    SKIRT_OUT,
    STIFFENED_WALL,
    SUPPORT_TOP,
    face_body,
)
from .usb import round_usb_boot_rim, usb_boot_pocket, usb_slot
from .wheel_ring import (
    led_ring_bore_round_cut,
    led_ring_channel,
    led_ring_flange_relief,
    led_ring_lobe_fills,
    led_ring_lobes,
    wheel_lip_relief,
    wheel_opening,
)


def front_edge_round(fdm=False):
    """Top-edge size in plan: the FDM chamfer leg, or how far the recessed
    front's face rolls into each end wall.

    Here rather than read at the edge operation so checks/fdm.py can ask for the
    number it is about to measure on the built shell without restating the
    choice."""
    return params.EDGE_R_FRONT_FDM if fdm else params.FACE_END_ROLL


def skirt_relief():
    """What the back gives up so its lap can close over the skirt: everything its
    wall has inboard of the lap, over the skirt's height and a fit below it."""
    return [
        _ring(
            params.BOARD_FIT - 6,
            LAP_IN,
            SKIRT_BOTTOM - params.SKIRT_FIT,
            SHELL_SEAM + 1,
        )
    ]


def seam_shadow():
    """The shadow groove round the outer top edge of the back's lap.

    A rectangular band SEAM_SHADOW_DEPTH into the outer wall and SEAM_SHADOW_H
    down from the seam, unbroken round the whole perimeter. Both fronts pair
    with this one back, so the line is the same on either. The front shoulder
    overhangs the groove and forms its ceiling."""
    depth, height = params.SEAM_SHADOW_DEPTH, params.SEAM_SHADOW_H
    if depth <= 0:
        raise ValueError(f"SEAM_SHADOW_DEPTH {depth} must be above zero")
    if height <= 0:
        raise ValueError(f"SEAM_SHADOW_H {height} must be above zero")
    wall = LAP_OUT - LAP_IN - depth
    if wall < params.LAP_MIN_WALL:
        raise ValueError(
            f"SEAM_SHADOW_DEPTH {depth} leaves {wall:.2f} of back lap, under "
            f"LAP_MIN_WALL {params.LAP_MIN_WALL}"
        )
    return [_ring(LAP_OUT - depth, LAP_OUT + 1, SHELL_SEAM - height, SHELL_SEAM + 1)]


def skirt_cuts():
    """What turns the front's wall below the parting plane into the skirt: the
    cavity carried down past it, and everything outboard of the skirt, which is
    the space the back's lap closes into."""
    return [
        _slab(_offset_face(params.BOARD_FIT), SKIRT_BOTTOM - 1, SHELL_SEAM),
        _ring(SKIRT_OUT, LAP_OUT + 6, SKIRT_BOTTOM - 1, SHELL_SEAM),
    ]


def corner_tangent_y():
    """(min, max) Y of the board profile's straight long sides, where the four
    corner arcs meet them."""
    sides = [
        edge.bounding_box()
        for edge in board.board_profile().outer_wire().edges()
        if edge.geom_type == GeomType.LINE and edge.bounding_box().size.X < 1e-6
    ]
    return min(b.min.Y for b in sides), max(b.max.Y for b in sides)


def _side_strip(stations, back, z0, z1):
    """One prism per long side, as [-x, +x], between a face through `stations`
    and a constant `back` offset, extruded over z0..z1.

    `stations` is a list of (y, offset) pairs in y order. Each offset, like
    `back`, runs outward from that side's straight board edge. A profile-offset
    band on a straight side is a rectangle, so this matches one exactly there,
    and the strip cannot reach into a corner arc the way a clipped ring does.
    """
    if any(offset >= back for _, offset in stations):
        raise ValueError("a side strip's face reaches its back")
    box = board.board_profile().bounding_box()
    y0, y1 = stations[0][0], stations[-1][0]
    out = []
    for side, edge in ((-1, box.min.X), (1, box.max.X)):
        plan = Polygon(
            *((edge + side * offset, y) for y, offset in stations),
            (edge + side * back, y1),
            (edge + side * back, y0),
            align=None,
        )
        out.append(_slab(plan, z0, z1))
    return out


def skirt_stiffener_taper_span():
    """The y span over which each side of the stiffener tapers out from its
    full thickness to the plain board fit at the IR corner tangent."""
    run = params.SIDE_SKIRT_THICKEN_RUN
    yt0, yt1 = corner_tangent_y()
    if not 0 < run < yt1 - yt0:
        raise ValueError(
            f"SIDE_SKIRT_THICKEN_RUN {run} must be above zero and below the "
            f"{yt1 - yt0:.2f} straight side"
        )
    return yt1 - run, yt1


def skirt_stiffener():
    """Inward wall material clear of the board's edge, round the grip end and
    up both long sides, as one solid.

    A constant offset band, so the grip corners carry it without a step. Short
    of the IR corner tangents it tapers to the plain board fit, so the IR corner
    arcs and the IR end skirt keep that fit. The clip lies on the straight
    sides, where the band is a rectangle, so it leaves no slice.

    It runs from the skirt bottom to the cavity ceiling, so the inner wall has
    no step at the seam."""
    fit, thick = params.BOARD_FIT, STIFFENED_WALL
    ya, yt1 = skirt_stiffener_taper_span()
    box = board.board_profile().bounding_box()
    reach = fit + MERGE + 1
    clip_y0 = box.min.Y - reach
    clip = Pos(
        box.center().X, (clip_y0 + ya) / 2, (SKIRT_BOTTOM + CAVITY_FRONT) / 2
    ) * Box(box.size.X + 2 * reach, ya - clip_y0, CAVITY_FRONT - SKIRT_BOTTOM + 2)
    band = _ring(thick, fit + MERGE, SKIRT_BOTTOM, CAVITY_FRONT)
    tapers = _side_strip(
        [(ya, thick), (yt1, fit)], fit + MERGE, SKIRT_BOTTOM, CAVITY_FRONT
    )
    return _fuse(_isect(band, clip), *tapers)


def side_catch_y():
    """Catch station near the lengthwise centre of the board."""
    box = board.board_profile().bounding_box()
    y = box.center().Y + params.SIDE_CATCH_CENTER_OFFSET
    if not box.min.Y < y - params.SIDE_CATCH_W / 2 < y + params.SIDE_CATCH_W / 2 < box.max.Y:
        raise ValueError("side catch pocket reaches a board end")
    return y


@functools.cache
def side_catch_relief_top():
    """Top of the front skirt's support relief under either side catch.

    Read off the built cuts, not SUPPORT_TOP, so a support change that lifts the
    relief into a pocket or a detent fails here."""
    y = side_catch_y()
    y0, y1 = y - params.SIDE_CATCH_W / 2, y + params.SIDE_CATCH_W / 2
    tops = [
        cut.bounding_box().max.Z
        for cut in front_support_cuts()
        if cut.bounding_box().min.Y < y1 and cut.bounding_box().max.Y > y0
    ]
    return max(tops, default=SUPPORT_TOP)


def side_catch_bottom():
    """Bottom of the pocket floor, SIDE_CATCH_LOWER_LAND above the built
    support relief. The release ramp runs down from here to the skirt face.

    The pocket sits as low as that lower lip allows, so the skirt land above it
    stays long."""
    z0 = side_catch_relief_top() + params.SIDE_CATCH_LOWER_LAND
    land = SHELL_SEAM - (z0 + params.SIDE_CATCH_H)
    if land < params.SIDE_CATCH_UPPER_LAND_MIN:
        raise ValueError(
            f"side catch pocket leaves {land:.3f} of skirt above it, below "
            f"SIDE_CATCH_UPPER_LAND_MIN {params.SIDE_CATCH_UPPER_LAND_MIN}"
        )
    return z0


def _side_catch_clear_of_relief(z, what):
    floor = max(side_catch_relief_top(), SUPPORT_TOP)
    if z <= floor:
        raise ValueError(
            f"side catch {what} at z {z:.3f} is not above the support relief "
            f"top {floor:.3f}"
        )


def _side_catch_slope():
    angle = params.SIDE_CATCH_FLANK_ANGLE
    if not 0 < angle < 90:
        raise ValueError("SIDE_CATCH_FLANK_ANGLE must be between 0 and 90 degrees")
    return math.tan(math.radians(angle))


def side_catch_ramp_rises():
    """Heights of the two ramps that the front skirt carries for a side rib:
    the lead-in on the skirt's bottom edge, then the release ramp from the
    skirt face to the pocket floor. Both are cuts, so neither one is a thin
    printed feature."""
    slope = _side_catch_slope()
    ramp = params.SIDE_CATCH_RAMP
    engage = params.SIDE_CATCH_D - params.SKIRT_FIT
    guide = ramp + params.SIDE_CATCH_LEAD_CHAMFER
    if guide <= engage:
        raise ValueError(
            f"SIDE_CATCH_RAMP and SIDE_CATCH_LEAD_CHAMFER give {guide:.2f} of "
            f"lead-in, not more than the rib's {engage:.2f} reach past the "
            "skirt face, so a square edge meets a square edge"
        )
    lead = ramp / slope
    release = params.SIDE_CATCH_POCKET_DEPTH / slope
    flat = params.SIDE_CATCH_LOWER_LAND - lead - release
    if flat + 1e-9 < params.PCBWAY_MIN_FEATURE:
        raise ValueError(
            f"the two side catch ramps leave {flat:.3f} of flat face on the "
            f"lower lip, under PCBWAY_MIN_FEATURE {params.PCBWAY_MIN_FEATURE}"
        )
    return lead, release


def _side_catch_section(points, length):
    """A prism along the seam at the catch station from (x, z) section points."""
    plane = Plane(origin=(0, side_catch_y(), 0), x_dir=(1, 0, 0), z_dir=(0, -1, 0))
    return extrude(plane * Polygon(*points, align=None), amount=length / 2, both=True)


def side_catch_pockets():
    """Blind pockets, each one plain prism along the seam. The section has a
    flat floor, a flat top, and one release ramp that runs from the skirt face
    to the floor. The pocket has no round, no bevel and no step, so it has no
    small detail to print."""
    box = board.board_profile().bounding_box()
    z0 = side_catch_bottom()
    z1 = z0 + params.SIDE_CATCH_H
    if z1 >= SHELL_SEAM:
        raise ValueError("side catch pocket reaches the top of the skirt")
    depth = params.SIDE_CATCH_POCKET_DEPTH
    wall = SKIRT_OUT - depth - STIFFENED_WALL
    if wall + 1e-9 < params.SIDE_CATCH_WALL_MIN:
        raise ValueError(
            f"side catch pocket leaves {wall:.3f} of skirt behind its floor, "
            f"under SIDE_CATCH_WALL_MIN {params.SIDE_CATCH_WALL_MIN}"
        )
    _, release = side_catch_ramp_rises()
    _side_catch_clear_of_relief(z0 - release, "release ramp bottom")
    out = []
    for side, edge in ((-1, box.min.X), (1, box.max.X)):
        # The ramp and the top run on past the skirt face, the ramp on its
        # own slope.
        out.append(_side_catch_section(
            [
                (edge + side * (SKIRT_OUT + MERGE), z0 - release * (1 + MERGE / depth)),
                (edge + side * (SKIRT_OUT - depth), z0),
                (edge + side * (SKIRT_OUT - depth), z1),
                (edge + side * (SKIRT_OUT + MERGE), z1),
            ],
            params.SIDE_CATCH_W,
        ))
    return out


def side_catch_lead_ins():
    """Lead-in ramps on the front skirt's bottom outer edge under each side
    catch, as long as the pocket. The square rib has no ramp of its own, so
    this ramp spreads the two walls as the skirt goes down over the rib."""
    box = board.board_profile().bounding_box()
    ramp = params.SIDE_CATCH_RAMP
    rise, _ = side_catch_ramp_rises()
    z0 = side_catch_relief_top()
    y = side_catch_y()
    y0, y1 = y - params.SIDE_CATCH_W / 2, y + params.SIDE_CATCH_W / 2
    for cut in front_support_cuts():
        span = cut.bounding_box()
        if span.min.Y < y1 and span.max.Y > y0 and not (
            span.min.Y < y0 - 1 and span.max.Y > y1 + 1
        ):
            raise ValueError(
                "a support relief ends under a side catch, so the skirt has no "
                "flat bottom edge for the lead-in over SIDE_CATCH_W"
            )
    # Only just under the relief top: the skirt can stand again lower down.
    below = 0.05
    out = []
    for side, edge in ((-1, box.min.X), (1, box.max.X)):
        out.append(_side_catch_section(
            [
                (edge + side * (SKIRT_OUT - ramp * (1 + below / rise)), z0 - below),
                (edge + side * (SKIRT_OUT + MERGE), z0 + rise * (1 + MERGE / ramp)),
                (edge + side * (SKIRT_OUT + MERGE), z0 - below),
            ],
            params.SIDE_CATCH_W,
        ))
    return out


def side_catch_detent_z():
    """Bottom and top of each side rib.

    Its lower tip corner stands SIDE_CATCH_PRELOAD, measured radially, inside
    the release ramp. That sets the bottom. SIDE_CATCH_LAND_H sets the
    height."""
    depth = params.SIDE_CATCH_D
    height = params.SIDE_CATCH_LAND_H
    preload = params.SIDE_CATCH_PRELOAD
    engage = depth - params.SKIRT_FIT
    for name, value in (("SIDE_CATCH_D", depth), ("SIDE_CATCH_LAND_H", height)):
        if value + 1e-9 < params.PCBWAY_MIN_FEATURE:
            raise ValueError(
                f"{name} {value} is under PCBWAY_MIN_FEATURE "
                f"{params.PCBWAY_MIN_FEATURE}, so the rib can fail to print"
            )
    if not 0 < preload < engage:
        raise ValueError(
            f"SIDE_CATCH_PRELOAD {preload} must be above zero and below the "
            f"rib's {engage:.2f} reach past the skirt face"
        )
    floor_gap = params.SIDE_CATCH_POCKET_DEPTH - engage
    if floor_gap + 1e-9 < params.PCBWAY_ASSEMBLY_CLEARANCE:
        raise ValueError(f"side catch rib tip clears the pocket floor by only {floor_gap:.3f} mm")
    pocket0 = side_catch_bottom()
    pocket1 = pocket0 + params.SIDE_CATCH_H
    z0 = pocket0 - (preload + floor_gap) / _side_catch_slope()
    z1 = z0 + height
    if z1 > pocket1 - params.SIDE_CATCH_FIT + 1e-9:
        raise ValueError(
            f"side rib top at z {z1:.3f} is within SIDE_CATCH_FIT of the "
            f"pocket top at {pocket1:.3f}"
        )
    return z0, z1


def side_catch_detent_centre():
    """Mid-height of each side rib."""
    z0, z1 = side_catch_detent_z()
    return (z0 + z1) / 2


def side_catch_detents():
    """Ribs on the back lap, one for each side catch. A rib is square but for
    one chamfer of SIDE_CATCH_LEAD_CHAMFER on its top tip corner, which guides
    the skirt over it. Under the chamfer the rib still has PCBWAY_MIN_FEATURE
    of depth. Its lower tip corner is square and bears on the release ramp of
    the pocket under a light preload, so the catch holds the seam closed."""
    box = board.board_profile().bounding_box()
    z0, z1 = side_catch_detent_z()
    _side_catch_clear_of_relief(z0, "rib bottom")
    depth = params.SIDE_CATCH_D
    lead = params.SIDE_CATCH_LEAD_CHAMFER
    if not 0 < lead < z1 - z0:
        raise ValueError("SIDE_CATCH_LEAD_CHAMFER does not fit the rib height")
    if depth - lead + 1e-9 < params.PCBWAY_MIN_FEATURE:
        raise ValueError(
            f"SIDE_CATCH_LEAD_CHAMFER {lead} leaves {depth - lead:.3f} of rib "
            f"depth, under PCBWAY_MIN_FEATURE {params.PCBWAY_MIN_FEATURE}"
        )
    length = params.SIDE_CATCH_W - 2 * params.SIDE_CATCH_FIT
    if length + 1e-9 < params.PCBWAY_MIN_FEATURE:
        raise ValueError("side rib is shorter than PCBWAY_MIN_FEATURE")
    out = []
    for side, edge in ((-1, box.min.X), (1, box.max.X)):
        base = edge + side * (LAP_IN + MERGE)
        tip = edge + side * (LAP_IN - depth)
        out.append(_side_catch_section(
            [
                (base, z0),
                (tip, z0),
                (tip, z1 - lead),
                (tip + side * lead, z1),
                (base, z1),
            ],
            length,
        ))
    return out


def grip_skirt_relief():
    """Shave the hidden skirt around the grip end for closing clearance.

    The shave follows the corner arcs to where the long sides start, then fades
    out along each side over GRIP_SKIRT_RELIEF_RUN, so it ends without a -Y
    facing step in the skirt face."""
    run = params.GRIP_SKIRT_RELIEF_RUN
    if run <= 0:
        raise ValueError("GRIP_SKIRT_RELIEF_RUN must be above zero")
    box = board.board_profile().bounding_box()
    side_y, _ = corner_tangent_y()
    z0, z1 = SKIRT_BOTTOM - 0.1, SHELL_SEAM
    relieved = SKIRT_OUT - params.GRIP_SKIRT_RELIEF
    band = _ring(relieved, SKIRT_OUT + MERGE, z0, z1)
    clip_y0 = box.min.Y - 2 * (params.WALL + MERGE)
    clip = Pos(
        box.center().X,
        (clip_y0 + side_y) / 2,
        (SKIRT_BOTTOM + SHELL_SEAM) / 2,
    ) * Box(
        box.size.X + 2 * (params.WALL + MERGE),
        side_y - clip_y0,
        SHELL_SEAM - SKIRT_BOTTOM + 0.2,
    )
    tapers = _side_strip(
        [(side_y, relieved), (side_y + run, SKIRT_OUT)], SKIRT_OUT + MERGE, z0, z1
    )
    return _fuse(_isect(band, clip), *tapers)


CATCH_Z0 = SKIRT_BOTTOM + params.CATCH_RISE
"""Bottom of each window, and so the top of the skirt that catches under a detent."""


def catch_x():
    """Where the two windows sit across the IR end wall.

    The -x one is CATCH_SPACING off the centreline as it always was. The +x one
    cannot be: D1's bore is in this same face, and the mirrored position lands
    on it, so that window is placed off the bore instead and takes whichever of
    the two is further -x.
    """
    cx = board.board_profile().bounding_box().center().X
    clear = (
        emitter_bore().bounding_box().min.X
        - params.CATCH_EMITTER_CLEAR
        - params.CATCH_W / 2
    )
    return [
        cx - params.CATCH_SPACING / 2,
        min(cx + params.CATCH_SPACING / 2, clear),
    ]


def qwiic_skirt_relief():
    """Join the port to its support reliefs without a thin skirt tongue."""
    obstacle = next(solid for name, solid in support_obstacles() if name == "J2")
    bounds = obstacle.bounding_box()
    opening = qwiic_slot().bounding_box()
    if not bounds.min.Y < opening.min.Y < opening.max.Y < bounds.max.Y:
        raise ValueError("J2 support keepout does not contain the Qwiic opening")
    floor = SKIRT_BOTTOM - MERGE
    roof = opening.max.Z + params.QWIIC_SKIRT_CLEARANCE
    if params.SKIRT_TRANSITION_CHAMFER <= 0:
        return Pos(bounds.center().X, bounds.center().Y, (floor + roof) / 2) * Box(
            bounds.size.X, bounds.size.Y, roof - floor,
        )
    if not 0 < params.SKIRT_LEAD_ANGLE < 90:
        raise ValueError("SKIRT_LEAD_ANGLE must be between 0 and 90 degrees")
    run = (roof - SKIRT_BOTTOM) / math.tan(math.radians(params.SKIRT_LEAD_ANGLE))
    left = bounds.min.Y - params.SKIRT_LEAD_FIT
    right = bounds.max.Y + params.SKIRT_LEAD_FIT
    plane = Plane(origin=(bounds.min.X, 0, 0), x_dir=(0, 1, 0), z_dir=(1, 0, 0))
    profile = plane * Polygon(
        (left - run, floor), (right + run, floor),
        (right + run, SKIRT_BOTTOM), (right, roof),
        (left, roof), (left - run, SKIRT_BOTTOM), align=None,
    )
    return extrude(profile, amount=bounds.size.X, dir=(1, 0, 0))


@cache.solid
def skirt_lead_in_cuts():
    """Return material removed from the skirt for the folding lead-ins."""
    if params.SKIRT_TRANSITION_CHAMFER <= 0:
        return Compound([])
    skirt = _fuse(
        _ring(params.BOARD_FIT, SKIRT_OUT, SKIRT_BOTTOM, SHELL_SEAM),
        skirt_stiffener(),
    )
    cuts = front_support_cuts()
    skirt = _cut(skirt, *cuts, qwiic_skirt_relief())
    original = skirt
    tolerance = 1e-5
    profiles = []
    for cut in cuts:
        box = cut.bounding_box()
        height = box.max.Z - SKIRT_BOTTOM
        profiles.extend(
            ((box.min.Y, SKIRT_BOTTOM, height, -1),
             (box.max.Y, SKIRT_BOTTOM, height, 1))
        )
    if not 0 < params.SKIRT_LEAD_ANGLE < 90:
        raise ValueError("SKIRT_LEAD_ANGLE must be between 0 and 90 degrees")
    slope = math.tan(math.radians(params.SKIRT_LEAD_ANGLE))
    wedges = []
    for edge_y, bottom, height, direction in profiles:
        run = height / slope
        for edge in original.edges():
            box = edge.bounding_box()
            if not (
                box.size.X > tolerance
                and box.size.Y < tolerance
                and box.size.Z < tolerance
                and abs(box.min.Z - bottom) < tolerance
                and abs(edge.center().Y - edge_y) < tolerance
            ):
                continue
            plane = Plane(
                origin=(box.min.X - MERGE, edge_y, bottom),
                x_dir=(0, 1, 0), z_dir=(1, 0, 0),
            )
            # Start the ramp slightly into the skirt, with a short flat cut back
            # to the support break. The same Y relief applies in each direction.
            fit = params.SKIRT_LEAD_FIT
            points = [
                (0, 0),
                (direction * (run + fit), 0),
                (direction * fit, height),
                (0, height),
            ]
            wedge = plane * Polygon(*points, align=None)
            wedges.append(extrude(wedge, amount=box.size.X + 2 * MERGE, dir=(1, 0, 0)))
    y0, y1 = skirt_stiffener_taper_span()
    for wedge in wedges:
        box = wedge.bounding_box()
        if box.min.Y < y1 and box.max.Y > y0:
            raise ValueError(
                f"a skirt lead-in at y {box.min.Y:.3f} to {box.max.Y:.3f} "
                f"reaches the stiffener's IR-end taper at y {y0:.3f} to {y1:.3f}, "
                "so SIDE_SKIRT_THICKEN_RUN is too long"
            )
    skirt = _cut(skirt, *wedges)
    # A lead-in removes material only. Keep the catch lands outside this operation.
    return _cut(original, skirt)


def catch_windows():
    """Two rounded rectangles through the plain skirt at the IR end."""
    edge = board.board_profile().bounding_box().max.Y
    y = edge + (params.BOARD_FIT + SKIRT_OUT) / 2
    reach = (SKIRT_OUT - params.BOARD_FIT) / 2 + 0.3
    out = []
    for x in catch_x():
        plane = Plane(
            origin=(x, y, CATCH_Z0 + params.CATCH_H / 2),
            x_dir=(1, 0, 0),
            z_dir=(0, 1, 0),
        )
        sketch = plane * RectangleRounded(params.CATCH_W, params.CATCH_H, params.CATCH_R)
        out.append(extrude(sketch, amount=reach, both=True))
    return out


def catch_detents():
    """A wedge on the inside of the lap behind each window, thickest at its base.

    Built as the window's own profile, inset by the fit, intersected with the
    wedge. A plain rectangle lofted to a sliver is simpler and is what this was
    first: it fouled all four rounded corners and stood proud of the window's top,
    which is what the shells-mate pass reported.

    The nose keeps a vertical land CATCH_NOSE_LAND tall over the catch face, and
    the lead-in slope runs from the top of that land to the lap's inner face at
    the detent's top. A slope down to the catch face itself leaves a knife edge
    that PCBWay flags.
    """
    edge = board.board_profile().bounding_box().max.Y
    face = edge + LAP_IN
    base, tip = face + MERGE, face - params.CATCH_D
    f = params.CATCH_FIT
    z0, z1 = CATCH_Z0 + f, CATCH_Z0 + params.CATCH_H - f
    land = params.CATCH_NOSE_LAND
    if not 0 <= land < z1 - z0:
        raise ValueError(
            f"CATCH_NOSE_LAND {land} is not under the detent's own height "
            f"{z1 - z0:.2f}, so no lead-in slope is left"
        )
    # The detent stands in along -Y at this end, so tip is below base in y and
    # every span below is taken as a magnitude. Rectangle and extrude both
    # refuse a negative one.
    reach = abs(tip - base)
    out = []
    for x in catch_x():
        plane = Plane(
            origin=(x, (base + tip) / 2, (z0 + z1) / 2), x_dir=(1, 0, 0), z_dir=(0, -1, 0)
        )
        profile = plane * RectangleRounded(
            params.CATCH_W - 2 * f, params.CATCH_H - 2 * f, max(params.CATCH_R - f, 0.2)
        )
        prism = extrude(profile, amount=reach / 2 + 1, both=True)
        full = Rectangle(params.CATCH_W + 2, reach)
        sections = [Pos(x, (base + tip) / 2, z0) * full]
        if land > 0:
            sections.append(Pos(x, (base + tip) / 2, z0 + land) * full)
        sections.append(
            Pos(x, (base + face) / 2, z1) * Rectangle(params.CATCH_W + 2, abs(base - face))
        )
        wedge = loft(sections, ruled=True)
        out.append(_isect(prism, wedge))
    return out


def shared_cuts():
    """The USB, USB boot, Qwiic, and emitter cuts pass through both shells."""
    return [usb_slot(), usb_boot_pocket(), qwiic_slot(), emitter_bore()]


@cache.solid
def back_shell(one_piece=False):
    """The back shell. `one_piece` fuses the IR window into it.

    The one-piece back is for a clear SLA print, so the demo set needs no
    separate window. The fused window fills both the pane and flange gaps.
    ir_window_step() replaces the opening and the rebate, so U2's beam
    crosses IR_WINDOW_T plus IR_WINDOW_FLANGE_T, as through the insert. Everything else is the back's,
    so the same front and screw fit it.

    Light reaches U2 only through the part's own material. A dyed or opaque
    print of it blinds U2, so a Somos Ledo or other opaque back must use the
    two-part build.
    """
    exterior = back_body(0, 0, 0, SHELL_SEAM)
    # Inset by the wall and lifted by the floor, so the shell keeps its thickness
    # around the rounded corner instead of thinning into it.
    cavity = back_body(params.WALL, params.FLOOR, params.FLOOR, SHELL_SEAM + 1)
    shell = _cut(exterior, cavity, *skirt_relief(), *seam_shadow())

    # U2 receives through this shell's floor. Its opening and inside flange
    # rebate stay back-only; D1 and USB retain their shared end-wall cuts.
    shell = _fuse(
        shell,
        *support_runs(),
        *catch_detents(),
        *side_catch_detents(),
        reset_guide(),
    )
    window = (
        [ir_window_step()]
        if one_piece
        else [ir_window_opening(), ir_window_rebate()]
    )
    shell = _cut(
        shell,
        *shared_cuts(),
        *window,
        *end_screw_cuts(),
        end_screw_wall_chamfer(),
    )
    shell = _fuse(shell, qwiic_knockout_panel(), *qwiic_knockout_tabs())
    shell = round_usb_boot_rim(shell, exterior)
    return _cut(shell, reset_bore(), reset_chamfer())


def _cap_face_hole_cut(ref, fdm=False):
    """Face-hole prism plus a tapered mouth following this front's height.

    The recessed front meets a key hole at different Z around its perimeter,
    so a post-boolean edge chamfer is a fragmented non-planar loop that OCCT
    cannot chamfer reliably. Build a ruled taper on the face height at each
    outline point instead. The straight prism beneath it preserves the guide
    and the counterbore shoulder preserves the cap's retention.

    The taper is cap_face_hole_lead_in(), whose slope counterbore_land() also
    reads, so the land arithmetic sees the surface this cut leaves.
    """
    x, y = board.components()[ref][:2]
    return _fuse(
        _key_prism(x, y, cap_face_hole(ref), CAVITY_FRONT - 1, SHELL_FRONT + 1),
        cap_face_hole_lead_in(ref, fdm),
    )


def _front_cuts(fdm):
    """Every cut of the front's main boolean that the wheel does not set."""
    parts = board.components()
    # Every key takes two holes now: the counterbore its cap's flange rides in,
    # and the narrower hole through the face land above that. The face hole runs
    # the full depth rather than stopping at the shoulder, which is harmless
    # because it is strictly inside the counterbore.
    keys = []
    for ref in board.refs("SW"):
        x, y = parts[ref][:2]
        keys.append(
            _key_prism(x, y, cap_counterbore(ref), CAVITY_FRONT - 1, COUNTERBORE_TOP)
        )
        keys.append(_cap_face_hole_cut(ref, fdm))
    return [
        end_screw_pilot(),
        *catch_windows(),
        *side_catch_pockets(),
        *side_catch_lead_ins(),
        mic_bore(fdm),
        *keys,
        keypad_outline_groove() if fdm else keypad_recess_cut(),
        *shared_cuts(),
    ]


def _wheel_cuts(fdm, one_piece):
    """The cuts round the wheel. front_shell() makes them last."""
    return [
        wheel_opening(CAVITY_FRONT - 1, SHELL_FRONT + 1, fdm),
        led_ring_bore_round_cut() if one_piece else led_ring_channel(fdm),
        wheel_lip_relief(),
    ]


def _reach(cuts, solids):
    """The cuts whose bounding box reaches the bounding box of one of `solids`."""
    boxes = [solid.bounding_box() for solid in solids]

    def apart(a, b):
        return any(
            getattr(a.min, axis) > getattr(b.max, axis) + 0.01
            or getattr(b.min, axis) > getattr(a.max, axis) + 0.01
            for axis in "XYZ"
        )

    return [
        cut for cut in cuts
        if any(not apart(cut.bounding_box(), box) for box in boxes)
    ]


@cache.solid
def front_blank(fdm=False):
    """The front shell before the cuts round the wheel.

    Nothing here reads a parameter of the wheel opening, the LED ring or the
    ring insert. So a change to the ring keeps this blob, and front_shell()
    only makes the last cuts again. Those cuts are most of what an experiment
    on the ring changes, and this body is most of what a front costs to build.
    """
    # The body is built to its own face and finished there before any key or
    # wheel hole is cut into it: the only top edge loop is the outer perimeter,
    # so its chamfer or roll cannot land on an aperture's own edge.
    face = front_face(fdm)
    inner, outer = _profiles()
    if fdm:
        body = _slab(outer, SKIRT_BOTTOM, face)
        top_edges = [e for e in body.edges() if e.bounding_box().min.Z > face - 0.01]
        body = chamfer(top_edges, front_edge_round(True))
    else:
        body = face_body()
    shell = _cut(body, _slab(inner, SHELL_SEAM - 0.01, CAVITY_FRONT), *skirt_cuts())

    # The mic hears through the board, so the inlet is on the front. A duct down
    # to the board keeps it coupled to the board's own port hole instead of to
    # the whole cavity, and mic_bore() drills the funnel through it as one solid,
    # opening in the keypad recess's own curved floor rather than SHELL_FRONT.
    # The duct goes in solid: see mic_duct() for why it cannot be the tube it was.
    # On the recessed front the post stops inside the ceiling. A post top at the
    # crown touches the face tangentially along the crown line.
    shell = _fuse(
        shell,
        mic_duct(face if fdm else (CAVITY_FRONT + mic_face()) / 2),
        skirt_stiffener(),
        end_screw_block(),
        *front_ledge_runs(),
    )
    # No local pocket for D1 any more. It sat on the front of the board once,
    # its dome standing taller than the keypad region's own ceiling; on the
    # back it clears the front shell entirely except for the leads bent up
    # through the board, which stop well under CAVITY_FRONT.
    # The support ledges cross the skirt plane to reach the back lap. Match their
    # derived breaks in the skirt so the shells can close around them.
    shell = _cut(
        shell,
        *front_support_cuts(),
        qwiic_skirt_relief(),
        *skirt_lead_in_cuts().solids(),
        grip_skirt_relief(),
    )

    return _cut(shell, *_front_cuts(fdm))


@cache.solid
def front_shell(fdm=False, one_piece=False):
    """The front shell. `fdm` swaps the one cut the face is finished with.

    Everything under the face is identical between the two, and deliberately
    so: the same ledges, ceiling, holes, counterbores, ducts and skirt, so a
    cap, a pad and a back shell fit either one. Two things differ, both on the
    outer plane. The recessed front takes keypad_recess_cut(), the dish the keys
    sit in with a round-topped chamfer round its rim (params.RECESS_CHAMFER_W);
    the FDM front takes keypad_outline_groove(), that same recess's plan
    outline as a shallow slot, and stays flat everywhere else, because a dish
    that shallow over a span that wide cannot be printed face down and face down
    is the only way to print this part without support on its one cosmetic
    surface. And that face is built at front_face(fdm) rather than at
    SHELL_FRONT: flattening the dish at the raised level would keep every bit of
    material the dish removed, so the FDM face lands at the sunken level instead
    and the part comes out as slim as the one it stands in for. Its top edge
    carries a 45 degree chamfer where the recessed front has a round, leaving
    flat face outside the finer groove. See
    params.FDM_FACE_DROP, params.FDM_OUTLINE_W and params.EDGE_R_FRONT_FDM.

    The recessed front's face is not flat. It is the superellipse that
    face_z() states, crown at SHELL_FRONT, rolled down into every wall to
    FACE_WALL_TOP. face_body() builds it. The FDM face stays flat, because it
    prints face down.

    `one_piece` is the recessed front with led_ring_insert() fused into it, as
    one solid for a clear SLS or SLA print. Each fit between the two parts
    closes to an overlap:

    - This front keeps shell material across the ring bore. The face over the
      ring follows the dish with no joint line.
    - This front does not cut led_ring_flange_relief(), so the flange and
      the shell over it are one material.
    - Outside the flange rim, the dome ring stops RING_LOBE_FIT under the
      cavity ceiling. led_ring_lobe_fills() closes that gap. They go in before
      the key cuts, so a counterbore over the ring stays open.

    The ring's inner edge takes the insert's round. led_ring_bore_round_cut()
    cuts the same led_ring_bore_round() arc that ends the insert's top.

    The build is front_blank() and then the cuts round the wheel. A set
    difference does not depend on the order of its cuts, so the shell is the
    same solid as one boolean with every cut. On the one-piece front, the fills
    go into a blank that already has its key cuts. So _reach() gives the cuts
    of _front_cuts() that reach a fill, and those cuts run again.

    The arcs of the dome ring go in after every cut, so no cut changes them
    and the dome stays as the insert has it. The feet stay out, because a
    fused ring cannot come loose. Everything else is the recessed front's, so
    a cap, a pad and a back shell fit it.

    Light reaches the face only through the part's own material, and the whole
    front then glows, not only the ring. A dyed or opaque print of it lights
    nothing, so a Somos Taurus or other opaque shell must use the two-part
    build.
    """
    if fdm and one_piece:
        raise ValueError(
            "the one-piece front is the recessed front, so it has no FDM version"
        )
    # Each step below is one boolean with all of its tools. A boolean on the
    # finished blank is slow, and one for each tool made the one-piece front
    # cost four times as much. The tools of one step do not touch each other.
    shell = front_blank(fdm=True) if fdm else front_blank()
    if one_piece:
        fills = led_ring_lobe_fills()
        again = _reach(_front_cuts(False), fills)
        shell = shell.fuse(*fills)
        if again:
            shell = shell.cut(*again)
    shell = shell.cut(*_wheel_cuts(fdm, one_piece))
    if one_piece:
        shell = shell.fuse(*led_ring_lobes())
    elif not fdm:
        shell = shell.cut(led_ring_flange_relief())
    shell = shell.clean()
    return shell
