"""Build a .blend file from a project spec. Runs inside Blender.

Invoked either by :mod:`spec2blend.runner` as::

    blender --background --factory-startup --python build_scene.py -- --spec s.json --out o.blend

or directly from Blender's Text Editor (see ``emit_script``), or in-process via
the ``bpy`` PyPI module.

Scene units are set so **1 Blender unit == 1 millimetre**, which is what
slicers expect from an exported STL. Every part is built at its real size.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy

# Allow `python build_scene.py` from inside Blender, where the package may not
# be importable yet.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from spec2blend import shapes  # type: ignore
    from spec2blend.shapes import BuildContext  # type: ignore
else:
    from . import shapes
    from .shapes import BuildContext


# --------------------------------------------------------------------------
# scene setup
# --------------------------------------------------------------------------


def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def setup_units() -> None:
    """1 Blender unit = 1 mm, displayed in millimetres."""
    unit = bpy.context.scene.unit_settings
    unit.system = "METRIC"
    unit.scale_length = 0.001
    unit.length_unit = "MILLIMETERS"


def make_collection(name: str, parent=None):
    coll = bpy.data.collections.new(name)
    (parent or bpy.context.scene.collection).children.link(coll)
    return coll


def find_layer_collection(name: str, root=None):
    root = root or bpy.context.view_layer.layer_collection
    if root.collection.name == name:
        return root
    for child in root.children:
        found = find_layer_collection(name, child)
        if found:
            return found
    return None


# --------------------------------------------------------------------------
# layout
# --------------------------------------------------------------------------


def _bbox_size(ob) -> tuple[float, float, float]:
    """World-space bounding box of an object *before* modifiers."""
    xs = [v[0] for v in ob.bound_box]
    ys = [v[1] for v in ob.bound_box]
    zs = [v[2] for v in ob.bound_box]
    return (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))


def layout_row(objects, gap_factor: float = 0.35, axis: int = 0) -> None:
    """Lay parts out along one axis, spaced by their own size."""
    widths = [_bbox_size(ob)[axis] for ob in objects]
    gap = (max(widths) if widths else 1.0) * gap_factor
    total = sum(widths) + gap * max(len(objects) - 1, 0)
    cursor = -total / 2
    for ob, w in zip(objects, widths):
        loc = list(ob.location)
        loc[axis] = cursor + w / 2
        ob.location = loc
        cursor += w + gap


def layout_grid(objects, gap_factor: float = 0.35) -> None:
    if not objects:
        return
    cols = max(1, int(math.ceil(math.sqrt(len(objects)))))
    sizes = [_bbox_size(ob) for ob in objects]
    cell_x = max(s[0] for s in sizes) * (1 + gap_factor)
    cell_y = max(s[1] for s in sizes) * (1 + gap_factor)
    rows = int(math.ceil(len(objects) / cols))
    for i, ob in enumerate(objects):
        col, row = i % cols, i // cols
        ob.location = (
            (col - (cols - 1) / 2) * cell_x,
            ((rows - 1) / 2 - row) * cell_y,
            ob.location.z,
        )


LAYOUTS = {
    "exploded": lambda objs: layout_row(objs, gap_factor=0.35, axis=0),
    "stacked": lambda objs: layout_row(objs, gap_factor=0.35, axis=2),
    "grid": layout_grid,
    "origin": lambda objs: None,
}


# --------------------------------------------------------------------------
# extras
# --------------------------------------------------------------------------


def add_notes_text(spec: dict) -> None:
    """Park the non-geometric information in a Text datablock inside the .blend."""
    lines = [f"# {spec.get('title', 'Project')}", ""]
    if spec.get("summary"):
        lines += [spec["summary"], ""]

    overall = spec.get("overall_size_mm")
    if overall:
        lines += [
            "## Overall size",
            f"{overall.get('x')} x {overall.get('y')} x {overall.get('z')} mm (W x D x H)",
            "",
        ]

    if spec.get("parts"):
        lines.append("## Printed parts")
        for p in spec["parts"]:
            size = p.get("size_mm") or {}
            dims = f"{size.get('x')} x {size.get('y')} x {size.get('z')} mm"
            bits = [f"{p.get('id')}. {p.get('name')} x{p.get('quantity', 1)}", dims]
            if p.get("color"):
                bits.append(str(p["color"]))
            if p.get("print_orientation"):
                bits.append(f"print: {p['print_orientation']}")
            lines.append("- " + " | ".join(bits))
        lines.append("")

    if spec.get("hardware"):
        lines.append("## Hardware")
        for h in spec["hardware"]:
            spec_txt = f" ({h['spec']})" if h.get("spec") else ""
            lines.append(f"- {h.get('name')} x{h.get('quantity', 1)}{spec_txt}")
        lines.append("")

    if spec.get("assembly_steps"):
        lines.append("## Assembly")
        for i, step in enumerate(spec["assembly_steps"], 1):
            lines.append(f"{i}. {step}")
        lines.append("")

    ps = spec.get("print_settings") or {}
    if any(ps.values()):
        lines.append("## Print settings")
        for key, value in ps.items():
            if value:
                lines.append(f"- {key.replace('_', ' ')}: {value}")
        lines.append("")

    lines += [
        "---",
        "Generated by spec2blend. Geometry is parametric *proxy* geometry at the",
        "stated real-world dimensions -- correct scale and part inventory, not a",
        "reconstruction of the pictured shapes. Model over it, then export STL.",
    ]

    text = bpy.data.texts.new("PROJECT_NOTES.md")
    text.write("\n".join(lines))


def add_reference_images(spec: dict, crops_dir: Path, collection) -> int:
    """Drop each part's cropped thumbnail behind it as an image empty."""
    added = 0
    for part in spec.get("parts", []):
        crop = crops_dir / f"{part['_slug']}.png"
        if not crop.exists():
            continue
        ob = _image_empty(f"REF_{part['_slug']}", crop)
        if ob is None:
            continue
        size = part.get("size_mm") or {}
        ob.empty_display_size = float(size.get("x") or 40.0)
        # Part objects are named after their slug.
        target = bpy.data.objects.get(part["_slug"])
        if target is not None:
            ob.location = (target.location.x, target.location.y + float(size.get("y") or 20) * 1.2,
                           target.location.z)
        ob.rotation_euler = (math.radians(90), 0, 0)
        shapes.adopt(ob, collection)
        added += 1
    return added


def _image_empty(name: str, path: Path):
    try:
        image = bpy.data.images.load(str(path), check_existing=True)
        ob = bpy.data.objects.new(name, None)
        ob.empty_display_type = "IMAGE"
        ob.data = image
        bpy.context.scene.collection.objects.link(ob)
        return ob
    except Exception as exc:  # pragma: no cover - depends on build flags
        print(f"[spec2blend] could not add reference image {path}: {exc}")
        return None


def add_camera_and_lights(objects) -> None:
    """A camera aimed at the parts, plus a three-point-ish light rig."""
    from mathutils import Vector

    # matrix_world is lazily evaluated: without this, every object still reports
    # the position it had before the layout ran and the camera frames the origin.
    bpy.context.view_layer.update()

    if objects:
        xs, ys, zs = [], [], []
        for ob in objects:
            for corner in ob.bound_box:
                world = ob.matrix_world @ Vector(corner)
                xs.append(world.x)
                ys.append(world.y)
                zs.append(world.z)
        center = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
        extent = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 1.0)
    else:
        center, extent = (0.0, 0.0, 0.0), 100.0

    target = bpy.data.objects.new("VIEW_TARGET", None)
    target.location = center
    target.empty_display_size = extent * 0.02
    bpy.context.scene.collection.objects.link(target)

    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = 40  # wide enough that a full parts layout fits the frame
    cam_data.clip_start = extent * 0.001
    cam_data.clip_end = extent * 20
    cam = bpy.data.objects.new("Camera", cam_data)
    cam.location = (center[0] - extent * 0.35, center[1] - extent * 1.5, center[2] + extent * 0.75)
    bpy.context.scene.collection.objects.link(cam)
    constraint = cam.constraints.new(type="TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    bpy.context.scene.camera = cam

    # Lamp power is in watts against a 1-unit-per-metre assumption, but a scene
    # measured in millimetres puts the lamps hundreds of units away -- so power
    # has to scale with the square of the scene size to stay correctly exposed.
    for name, offset, energy in (
        ("Key", (-1.0, -1.0, 1.4), 30.0),
        ("Fill", (1.3, -0.8, 0.4), 12.0),
        ("Rim", (0.2, 1.4, 0.9), 16.0),
    ):
        light_data = bpy.data.lights.new(f"{name}Light", type="AREA")
        light_data.energy = energy * (extent ** 2)
        light_data.size = extent * 0.8
        light = bpy.data.objects.new(f"{name}Light", light_data)
        light.location = (
            center[0] + offset[0] * extent,
            center[1] + offset[1] * extent,
            center[2] + offset[2] * extent,
        )
        light_constraint = light.constraints.new(type="TRACK_TO")
        light_constraint.target = target
        light_constraint.track_axis = "TRACK_NEGATIVE_Z"
        light_constraint.up_axis = "UP_Y"
        bpy.context.scene.collection.objects.link(light)

    world = bpy.data.worlds.new("World")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = (0.09, 0.10, 0.12, 1.0)
        bg.inputs["Strength"].default_value = 1.0
    bpy.context.scene.world = world


# --------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------


def export_stls(objects, out_dir: Path, parts_collection=None) -> list[Path]:
    """One STL per part, modifiers applied, 1 unit = 1 mm."""
    out_dir.mkdir(parents=True, exist_ok=True)
    part_names = {o.name for o in parts_collection.objects} if parts_collection else None
    written: list[Path] = []
    for ob in objects:
        if ob.type != "MESH":
            continue
        shapes.select_only(ob)
        # Children include real sub-parts (an eye's pupil) *and* Boolean
        # cutters. Only the former belong in the export.
        for child in ob.children:
            if child.type != "MESH":
                continue
            if part_names is not None and child.name not in part_names:
                continue
            child.select_set(True)
        path = out_dir / f"{ob.name}.stl"
        try:
            bpy.ops.wm.stl_export(
                filepath=str(path), export_selected_objects=True, apply_modifiers=True
            )
        except AttributeError:
            # Blender < 4.2 shipped the STL exporter as a Python add-on.
            try:
                bpy.ops.preferences.addon_enable(module="io_mesh_stl")
            except Exception:
                pass
            bpy.ops.export_mesh.stl(filepath=str(path), use_selection=True, use_mesh_modifiers=True)
        written.append(path)
    return written


def render_preview(path: Path, samples: int = 48) -> None:
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.filepath = str(path)
    scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)


# --------------------------------------------------------------------------
# main build
# --------------------------------------------------------------------------


def build(spec: dict, opts) -> dict:
    reset_scene()
    setup_units()

    parts_coll = make_collection("Parts")
    cutters_coll = make_collection("Cutters")
    ctx = BuildContext(parts_coll, cutters_coll)

    ordered = sorted(
        spec.get("parts", []),
        key=lambda p: (p.get("assembly_index") if p.get("assembly_index") is not None else p.get("id", 0),
                       p.get("id", 0)),
    )

    built = []
    for part in ordered:
        part = dict(part)
        part["_slug"] = _slug(part)
        part["_name"] = part["_slug"]
        try:
            ob = shapes.build(part, ctx)
        except Exception as exc:
            print(f"[spec2blend] FAILED to build part {part.get('name')!r}: {exc}")
            continue
        _tag(ob, part)
        built.append(ob)
        print(f"[spec2blend] built {ob.name} ({part.get('shape')})")

    LAYOUTS.get(opts.layout, LAYOUTS["exploded"])(built)

    if opts.reference_crops:
        crops = Path(opts.reference_crops)
        if crops.is_dir():
            refs = make_collection("Reference")
            spec_with_slugs = dict(spec)
            spec_with_slugs["parts"] = [dict(p, _slug=_slug(p)) for p in spec.get("parts", [])]
            n = add_reference_images(spec_with_slugs, crops, refs)
            print(f"[spec2blend] added {n} reference image(s)")

    add_notes_text(spec)
    add_camera_and_lights(built)

    # Cutters stay in the file (they drive the Booleans) but out of the way.
    layer = find_layer_collection("Cutters")
    if layer is not None:
        layer.hide_viewport = True

    out_path = Path(opts.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(out_path))
    print(f"[spec2blend] wrote {out_path}")

    result = {"blend": str(out_path), "parts_built": len(built), "stl": [], "render": None}

    if opts.stl_dir:
        stls = export_stls(built, Path(opts.stl_dir), parts_collection=parts_coll)
        result["stl"] = [str(p) for p in stls]
        print(f"[spec2blend] exported {len(stls)} STL file(s) to {opts.stl_dir}")

    if opts.render:
        render_preview(Path(opts.render), samples=opts.render_samples)
        result["render"] = str(Path(opts.render).resolve())
        print(f"[spec2blend] rendered preview to {opts.render}")

    return result


def _slug(part: dict) -> str:
    safe = "".join(c if c.isalnum() else "_" for c in str(part.get("name", "Part"))).strip("_")
    return f"{int(part.get('id', 0)):02d}_{safe}"


def _tag(ob, part: dict) -> None:
    """Carry the spec metadata into the .blend as custom properties."""
    for key in ("id", "name", "quantity", "color", "material", "shape",
                "print_orientation", "wall_thickness_mm", "notes"):
        value = part.get(key)
        if value is not None:
            ob[f"part_{key}"] = value


def parse_args(argv=None):
    if argv is None:
        argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(prog="build_scene")
    parser.add_argument("--spec", required=True, help="Path to the project spec JSON")
    parser.add_argument("--out", required=True, help="Path of the .blend file to write")
    parser.add_argument("--layout", default="exploded", choices=sorted(LAYOUTS))
    parser.add_argument("--reference-crops", default=None,
                        help="Directory of <part-slug>.png crops to place as reference images")
    parser.add_argument("--stl-dir", default=None, help="Also export one STL per part here")
    parser.add_argument("--render", default=None, help="Also render a preview PNG here")
    parser.add_argument("--render-samples", type=int, default=48)
    return parser.parse_args(argv)


def main(argv=None) -> dict:
    opts = parse_args(argv)
    spec = json.loads(Path(opts.spec).read_text())
    return build(spec, opts)


if __name__ == "__main__":
    main()
