"""Check the nominal closed V3 assembly across its supported configurations."""

from itertools import combinations
from zlib import crc32

from build123d import Compound, Pos, import_step

import board
import case
import params

from .clearance import DISTANCE_TOLERANCE, gaps_beside_contact, pair_clearance
from .common import Problem


CLEARANCE_PARTITIONS = 4


def _pcb_parts():
    parts = {
        ref: solids[0] if len(solids) == 1 else Compound(solids)
        for ref, solids in sorted(board.placement_groups().items())
        if solids
    }
    for ref, envelope in case.switch_bodies():
        parts.setdefault(ref, envelope)
    missing = sorted(board.components().keys() - parts.keys())
    parts["PCB"] = _nominal_pcb()
    return parts, missing


def _nominal_pcb():
    # KiCad exports the core without copper and mask, so the STEP body is
    # thinner than the real board. Fuse a lifted copy to reach BOARD_THICKNESS.
    body = import_step(board.BOARD_ONLY_STEP).solids()[0]
    box = body.bounding_box()
    lift = box.min.Z + params.BOARD_THICKNESS - box.max.Z
    if lift <= DISTANCE_TOLERANCE:
        return body
    if lift >= box.size.Z:
        raise ValueError("Board STEP body is under half of BOARD_THICKNESS")
    return body.fuse(Pos(0, 0, lift) * body).clean()


def _printed_parts(solids):
    parts = {
        "SLA front": (solids.front, "case-front"),
        "one-piece SLA front": (solids.front_one_piece, "case-front-one-piece"),
        "FDM front": (solids.front_fdm, "case-front-fdm"),
        "back shell": (solids.back, "case-back"),
        "one-piece SLA back": (solids.back_one_piece, "case-back-one-piece"),
        "IR window": (solids.window, "ir-window"),
        "LED ring insert": (solids.ring_insert, "ring-insert"),
        "end screw": (solids.screw, "case-screw"),
        "battery envelope": (case.cell_envelope(), None),
    }
    for label, stem, pad in (
        ("moulded pad", "case-pad", solids.pad),
        ("FDM pad", "case-pad-fdm", solids.pad_fdm),
        ("TPU pad", "case-pad-tpu", solids.pad_tpu),
        ("blank TPU pad", "case-pad-tpu-blank", solids.pad_tpu_blank),
    ):
        # The common export contains both physically separate pad lobes.
        lobes = sorted(pad.solids(), key=lambda lobe: lobe.bounding_box().center().Y)
        if len(lobes) != 2:
            raise ValueError(f"{label}: expected two pad lobes, found {len(lobes)}")
        grid, second = lobes
        parts[f"{label} grid lobe"] = (grid, stem)
        parts[f"{label} SW1/SW2 lobe"] = (second, stem)
    for caps, name, suffix in (
        (solids.caps, "keycap", ""),
        (solids.caps_plain, "blank keycap", "-blank"),
    ):
        for ref, cap in caps.items():
            parts[f"{ref} {name}"] = (cap, f"cap-{ref.lower()}{suffix}")
    return parts


def _builds(parts):
    pads = {
        name: (f"{name} grid lobe", f"{name} SW1/SW2 lobe")
        for name in ("moulded pad", "FDM pad", "TPU pad", "blank TPU pad")
    }
    caps = tuple(part for part in parts if part.endswith(" keycap") and " blank " not in part)
    blank_caps = tuple(part for part in parts if part.endswith(" blank keycap"))
    sla_controls = (
        ("caps", (*pads["moulded pad"], *caps)),
        ("blank caps", (*pads["moulded pad"], *blank_caps)),
        ("TPU", pads["TPU pad"]),
        ("blank TPU", pads["blank TPU pad"]),
    )
    for front_name, front, controls in (
        ("SLA", ("SLA front", "LED ring insert"), sla_controls),
        ("fused SLA", ("one-piece SLA front",), sla_controls),
        ("FDM", ("FDM front",), (("FDM pad", pads["FDM pad"]),)),
    ):
        for control_name, control_parts in controls:
            for back_name, back in (
                ("window back", ("back shell", "IR window")),
                ("fused back", ("one-piece SLA back",)),
            ):
                label = f"{front_name} / {control_name} / {back_name}"
                yield label, (*front, *back, "end screw", "battery envelope", *control_parts)


def _has_designed_contact(first, second):
    pair = {first, second}
    front = any(name.endswith(" front") for name in pair)
    back = bool(pair & {"back shell", "one-piece SLA back"})
    for pad, keyed in ((first, second), (second, first)):
        if not pad.endswith(" lobe"):
            continue
        ref = keyed.split()[0]
        if keyed != ref and not keyed.endswith(" keycap"):
            continue
        island = "grid" if pad.endswith(" grid lobe") else "second"
        if ref in case.island_refs(island):
            return True
    return (
        (front and back)
        or (front and any(name.endswith(" lobe") for name in pair))
        or ("end screw" in pair and (front or back))
        or ("PCB" in pair and front)
        or pair == {"back shell", "IR window"}
    )


def mating_clearance_audit(solids, partition):
    """Measure each co-installed pair once, including designed contact pairs.

    A designed contact pair gets a second reading: every other face pair of
    it that is not in contact and is under the minimum.

    Board parts are measured against enclosure and battery geometry. The
    soldered board already forms an assembly, so its internal pairs are out
    of scope. The battery and switches are modelled as envelopes.
    """
    minimum = params.PCBWAY_ASSEMBLY_CLEARANCE
    pcb, missing = _pcb_parts()
    parts = _printed_parts(solids)
    parts.update({name: (shape, "board") for name, shape in pcb.items()})
    pairs = {}
    builds = list(_builds(parts))
    for label, installed in builds:
        for first, second in combinations(installed, 2):
            pairs.setdefault(tuple(sorted((first, second))), []).append(label)
        for first in installed:
            for second in pcb:
                pairs.setdefault((first, second), []).append(label)

    # Use a stable bucket so nearby names and related heavy pairs spread across
    # workers, without moving existing pairs when an assembly part is added.
    pairs = {
        pair: variants for pair, variants in pairs.items()
        if crc32(repr(pair).encode()) % CLEARANCE_PARTITIONS == partition
    }
    problems = [
        Problem(f"{ref}: no PCB model or envelope to measure")
        for ref in missing
    ] if partition == 0 else []
    boxes = {name: shape.bounding_box() for name, (shape, _) in parts.items()}
    for (first, second), variants in pairs.items():
        first_shape, first_stem = parts[first]
        second_shape, second_stem = parts[second]
        where = (
            "all builds" if len(variants) == len(builds)
            else f"{len(variants)} builds" if len(variants) > 1
            else variants[0]
        )
        label = f"{first} / {second}"
        try:
            reading = pair_clearance(
                first_shape, second_shape, minimum,
                first_box=boxes[first], second_box=boxes[second],
            )
        except (ValueError, RuntimeError) as exc:
            problems.append(Problem(f"{label}: clearance unavailable ({exc}) [{where}]"))
            continue
        if reading is None:
            continue
        gap, point = reading
        designed = gap <= DISTANCE_TOLERANCE and _has_designed_contact(first, second)
        contact = ", pair includes a designed contact" if designed else ""
        problems.append(Problem(
            f"{label}: {gap:.6f} mm minimum, needs {minimum:.2f} mm"
            f"{contact} [{where}]",
            at=point,
            part=first_stem or second_stem,
        ))
        if not designed:
            continue
        # The seat reads zero, so it hides any other close region of the pair.
        try:
            beside = gaps_beside_contact(first_shape, second_shape, minimum)
        except (ValueError, RuntimeError) as exc:
            problems.append(Problem(
                f"{label}: gaps beside the designed contact unavailable ({exc}) [{where}]"
            ))
            continue
        if beside:
            places = {tuple(round(value, 1) for value in at) for _, at in beside}
            problems.append(Problem(
                f"{label}: {beside[0][0]:.6f} mm gap beside the designed contact, "
                f"needs {minimum:.2f} mm, {len(places)} places up to "
                f"{beside[-1][0]:.6f} mm [{where}]",
                at=beside[0][1],
                part=first_stem or second_stem,
            ))
    return problems, len(pairs), len(builds)
