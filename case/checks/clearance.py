"""Find the minimum gap between parts in their assembled positions."""

import functools
import math

from build123d import Vertex
from rtree.index import Index, Property

import cache

from . import verdicts


DISTANCE_TOLERANCE = 1e-6

CONTACT_GAP = 1e-3
"""A face pair nearer than this is part of a contact, not a gap beside one."""

SEAT_TANGENT = 0.1
"""Largest cosine between a reading and a face normal that still counts as a
reading along that face."""


def _box_gap(first, second):
    return math.hypot(*(
        max(0.0, first_min - second_max, second_min - first_max)
        for first_min, first_max, second_min, second_max in zip(
            first.min, first.max, second.min, second.max
        )
    ))


def _box_contains(outer, inner):
    return all(
        outer_min - DISTANCE_TOLERANCE <= inner_min
        and inner_max <= outer_max + DISTANCE_TOLERANCE
        for outer_min, outer_max, inner_min, inner_max in zip(
            outer.min, outer.max, inner.min, inner.max
        )
    )


def _contained_point(source, source_box, target, target_box):
    source_solids = source.solids()
    if len(source_solids) == 1 and not _box_contains(target_box, source_box):
        return None

    for solid in source_solids:
        box = source_box if len(source_solids) == 1 else solid.bounding_box()
        if not _box_contains(target_box, box):
            continue
        vertices = solid.vertices()
        point = vertices[0].center() if vertices else solid.faces()[0].position_at(0.5, 0.5)
        if any(candidate.is_inside(point) for candidate in target.solids()):
            return tuple(point)
    return None


@functools.cache
def _indexed_faces(shape):
    faces = tuple((face, face.bounding_box()) for face in shape.faces())
    if not faces:
        raise ValueError("Solid has no faces")
    entries = (
        (index, (*box.min, *box.max), None)
        for index, (_, box) in enumerate(faces)
    )
    return faces, Index(entries, properties=Property(dimension=3))


def _candidate_faces(first, second, minimum):
    first_faces, first_index = _indexed_faces(first)
    second_faces, second_index = _indexed_faces(second)
    if len(first_faces) > len(second_faces):
        first_faces, second_faces, second_index = second_faces, first_faces, first_index

    candidates = []
    for first_id, (_, first_box) in enumerate(first_faces):
        query = (
            *(coordinate - minimum for coordinate in first_box.min),
            *(coordinate + minimum for coordinate in first_box.max),
        )
        for second_id in second_index.intersection(query):
            _, second_box = second_faces[second_id]
            lower_bound = _box_gap(first_box, second_box)
            if lower_bound + DISTANCE_TOLERANCE < minimum:
                candidates.append((lower_bound, first_id, second_id))

    for lower_bound, first_id, second_id in sorted(candidates):
        yield lower_bound, first_faces[first_id][0], second_faces[second_id][0]


def _clearance_distance(first, second, first_box, second_box, minimum):
    if _box_gap(first_box, second_box) == 0:
        # Nested solids can have separate surfaces and still share material.
        contained = (
            _contained_point(first, first_box, second, second_box)
            or _contained_point(second, second_box, first, first_box)
        )
        if contained is not None:
            return 0.0, contained

    limit = minimum
    closest = None
    for lower_bound, first_face, second_face in _candidate_faces(first, second, minimum):
        if lower_bound + DISTANCE_TOLERANCE >= limit:
            break
        gap, on_first, on_second = first_face.distance_to_with_closest_points(second_face)
        point = tuple((on_first + on_second) / 2)
        if not all(math.isfinite(value) for value in (gap, *point)) or gap < 0:
            raise ValueError("CAD returned an invalid distance or witness point")
        if gap < limit:
            limit = gap
            closest = gap, point
    return closest


def _along_seat(first, second, first_face, second_face, on_first, on_second):
    """Tell if a reading runs along a seat and does not cross a gap.

    A seat surface can be several faces. A wall that meets the seat touches
    one of them, and its edge reads a distance to the next one, along the
    seat. In such a reading, one end touches the other part, and the reading
    is tangent to the face that holds the opposite end. A reading across a
    gap is not tangent to a face of the other part.
    """
    direction = (on_second - on_first).normalized()
    for witness, other, face, at in (
        (on_first, second, second_face, on_second),
        (on_second, first, first_face, on_first),
    ):
        if abs(face.normal_at(at).dot(direction)) > SEAT_TANGENT:
            continue
        if Vertex(*witness).distance_to(other) <= CONTACT_GAP:
            return True
    return False


def _gaps_beside_contact(first, second, minimum):
    # _candidate_faces() gives the faces of the part with fewer faces first.
    if len(_indexed_faces(first)[0]) > len(_indexed_faces(second)[0]):
        first, second = second, first
    readings = []
    for _, first_face, second_face in _candidate_faces(first, second, minimum):
        gap, on_first, on_second = first_face.distance_to_with_closest_points(second_face)
        point = tuple((on_first + on_second) / 2)
        if not all(math.isfinite(value) for value in (gap, *point)) or gap < 0:
            raise ValueError("CAD returned an invalid distance or witness point")
        if not CONTACT_GAP < gap or gap + DISTANCE_TOLERANCE >= minimum:
            continue
        if _along_seat(first, second, first_face, second_face, on_first, on_second):
            continue
        readings.append((gap, point))
    return sorted(readings)


def _clearance_subject(first, second, minimum):
    identities = cache.identity(first), cache.identity(second)
    if all(identities):
        return repr((*identities, minimum))
    return None


def pair_clearance(first, second, minimum, *, first_box=None, second_box=None):
    """Return the gap and its midpoint when two assembled parts are too close.

    A gap at or above the minimum returns None. Contact and overlap have zero
    clearance, even at an intentional seat or interference fit.
    """
    if not first or not second:
        raise ValueError("Missing solid")
    if first_box is None:
        first_box = first.bounding_box()
    if second_box is None:
        second_box = second.bounding_box()
    if _box_gap(first_box, second_box) + DISTANCE_TOLERANCE >= minimum:
        return None

    reading = verdicts.measured(
        _clearance_distance, _clearance_subject(first, second, minimum),
        first, second, first_box, second_box, minimum,
    )
    if reading is not None and reading[0] + DISTANCE_TOLERANCE < minimum:
        return reading
    return None


def gaps_beside_contact(first, second, minimum):
    """Return each (gap, midpoint) that a pair in contact keeps under the minimum.

    pair_clearance() gives one reading for a pair, so a seat hides every other
    close region of the same pair. This reads each face pair by itself. It
    keeps a face pair that stands more than CONTACT_GAP apart and less than
    the minimum. A face pair that touches at one place reads as contact for
    its full area. A reading that runs along the seat, from a contact to the
    next face of the same seat surface, is not a gap.
    """
    if not first or not second:
        raise ValueError("Missing solid")
    return verdicts.measured(
        _gaps_beside_contact, _clearance_subject(first, second, minimum),
        first, second, minimum,
    )
