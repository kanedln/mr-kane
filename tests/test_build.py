"""End-to-end checks for the Blender build step.

Runs inside Blender's Python. Two ways to invoke it:

    pip install bpy && python tests/test_build.py          # bpy as a module
    blender --background --python tests/test_build.py      # a real Blender

What it asserts, per part:
  * an object was actually created;
  * the *evaluated* bounding box (modifiers applied, as an exporter sees it)
    matches the millimetre size in the spec;
  * every Boolean modifier still has its operand and genuinely removes
    geometry -- the failure mode that motivated this file was holes that
    silently stopped cutting once the parts were laid out.
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

from spec2blend import build_scene  # noqa: E402

TOLERANCE_MM = 0.05


class Options:
    """Stand-in for the argparse namespace build_scene.build expects."""

    def __init__(self, out, layout="exploded", stl_dir=None):
        self.out = out
        self.layout = layout
        self.reference_crops = None
        self.stl_dir = stl_dir
        self.render = None
        self.render_samples = 16


def stl_bbox(path: Path):
    """Read a binary STL's triangle count and bounding box, without Blender."""
    data = path.read_bytes()
    count = struct.unpack("<I", data[80:84])[0]
    if count == 0:
        return 0, None
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for i in range(count):
        base = 84 + i * 50 + 12  # skip the 12-byte normal
        for vertex in range(3):
            offset = base + vertex * 12
            for axis, value in enumerate(struct.unpack("<3f", data[offset:offset + 12])):
                lo[axis] = min(lo[axis], value)
                hi[axis] = max(hi[axis], value)
    return count, [hi[a] - lo[a] for a in range(3)]


def evaluated_dims(ob, part_names=None):
    """Bounding box of the finished part, exactly as an exporter sees it.

    Some parts are assemblies of more than one object (an eye is a ball plus a
    separate pupil plug), so the size of the part is the union of the object
    and any child that is itself a part -- but never a Boolean cutter.
    """
    depsgraph = bpy.context.evaluated_depsgraph_get()
    members = [ob]
    for child in ob.children:
        if child.type != "MESH":
            continue
        if part_names is None or child.name in part_names:
            members.append(child)

    corners = []
    polys = 0
    for member in members:
        evaluated = member.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            corners += [evaluated.matrix_world @ v.co for v in mesh.vertices]
            polys += len(mesh.polygons)
        finally:
            evaluated.to_mesh_clear()

    if not corners:
        return None, 0
    dims = Vector(
        (
            max(c.x for c in corners) - min(c.x for c in corners),
            max(c.y for c in corners) - min(c.y for c in corners),
            max(c.z for c in corners) - min(c.z for c in corners),
        )
    )
    return dims, polys


def base_poly_count(ob, part_names=None):
    """Polygons before modifiers, over the same object set as evaluated_dims."""
    total = len(ob.data.polygons)
    for child in ob.children:
        if child.type != "MESH":
            continue
        if part_names is None or child.name in part_names:
            total += len(child.data.polygons)
    return total


def run(spec_path: Path, out_path: Path, layout: str = "exploded", stl_dir: Path = None):
    spec = json.loads(spec_path.read_text())
    build_scene.build(spec, Options(str(out_path), layout=layout, stl_dir=stl_dir))

    parts_collection = bpy.data.collections.get("Parts")
    part_names = {o.name for o in parts_collection.objects} if parts_collection else None

    failures: list[str] = []
    checked = 0

    for part in spec["parts"]:
        slug = build_scene._slug(part)
        ob = bpy.data.objects.get(slug)
        if ob is None:
            failures.append(f"{slug}: no object was created")
            continue

        want = part["size_mm"]
        dims, poly_count = evaluated_dims(ob, part_names)
        if dims is None:
            failures.append(f"{slug}: evaluated mesh is empty")
            continue

        # Screws are specified like the packet says ("M3 x 8mm"): x/y is the
        # thread diameter and the head is allowed to overhang it.
        axes = "z" if part.get("shape") == "screw" else "xyz"
        for key in axes:
            axis = "xyz".index(key)
            got, expected = dims[axis], float(want[key])
            if abs(got - expected) > TOLERANCE_MM:
                failures.append(
                    f"{slug}: {key} is {got:.3f}mm, spec says {expected:.3f}mm"
                )

        # A Boolean that lost its operand, or that no longer overlaps the part,
        # stays in the stack and quietly does nothing.
        booleans = [m for m in ob.modifiers if m.type == "BOOLEAN"]
        for mod in booleans:
            if mod.object is None:
                failures.append(f"{slug}: boolean '{mod.name}' has no cutter object")
        if booleans and poly_count <= base_poly_count(ob, part_names):
            failures.append(
                f"{slug}: {len(booleans)} boolean(s) changed nothing "
                f"({base_poly_count(ob, part_names)} -> {poly_count} polys) -- cutters probably "
                f"missed the part"
            )

        # The exported STL is the actual deliverable, so check the file on disk
        # rather than trusting that the exporter saw what we selected.
        stl_note = ""
        if stl_dir is not None:
            stl_path = Path(stl_dir) / f"{slug}.stl"
            if not stl_path.exists():
                failures.append(f"{slug}: no STL was exported")
            else:
                tris, stl_dims = stl_bbox(stl_path)
                if stl_dims is None:
                    failures.append(f"{slug}: exported STL is empty")
                else:
                    for axis, key in enumerate("xyz"):
                        if abs(stl_dims[axis] - dims[axis]) > TOLERANCE_MM:
                            failures.append(
                                f"{slug}: STL {key} is {stl_dims[axis]:.2f}mm but the "
                                f"scene object is {dims[axis]:.2f}mm -- the export "
                                f"picked up geometry that isn't part of this part"
                            )
                    stl_note = f", stl {tris} tris"

        checked += 1
        print(f"  ok  {slug:22s} {dims[0]:7.2f} x {dims[1]:7.2f} x {dims[2]:7.2f} mm  "
              f"({poly_count} polys, {len(booleans)} boolean{stl_note})")

    return checked, failures


def main() -> int:
    print("== all_shapes fixture ==")
    checked, failures = run(
        Path(__file__).parent / "all_shapes.spec.json",
        Path("/tmp/spec2blend_test_shapes.blend"),
        stl_dir=Path("/tmp/spec2blend_test_stl"),
    )

    print("== example project ==")
    checked2, failures2 = run(
        ROOT / "examples" / "poliwhirl_desk_fan.spec.json",
        Path("/tmp/spec2blend_test_example.blend"),
    )

    failures += failures2
    total = checked + checked2

    print()
    if failures:
        print(f"FAILED: {len(failures)} problem(s) across {total} parts")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"PASSED: {total} parts built at the right size, booleans live, STLs clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
