"""Parametric proxy geometry, built with `bpy`.

This module only runs *inside* Blender (it imports `bpy`), so it deliberately
avoids pydantic and every other third-party dependency -- parts arrive as plain
dicts straight out of the spec JSON.

Every builder returns one object whose bounding box matches the part's stated
millimetre dimensions. Holes and cavities are left as live Boolean/Solidify
modifiers pointing at hidden cutter objects, so the result stays editable:
change the cutter, the part follows. Exporters evaluate modifiers, so STL
output already has the holes.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional

import bpy

from . import colors

# --------------------------------------------------------------------------
# low-level helpers
# --------------------------------------------------------------------------


def adopt(ob: "bpy.types.Object", collection: "bpy.types.Collection") -> "bpy.types.Object":
    """Move `ob` out of whatever collection bpy.ops dropped it in."""
    for coll in list(ob.users_collection):
        coll.objects.unlink(ob)
    collection.objects.link(ob)
    return ob


def deselect_all() -> None:
    """Clear the selection, including objects hidden in the viewport.

    `bpy.ops.object.select_all(action="DESELECT")` skips hidden objects, so a
    cutter that was selected at creation time and then hidden stays selected
    forever -- and silently rides along in every 'selected objects only' export.
    """
    for ob in bpy.context.view_layer.objects:
        try:
            ob.select_set(False)
        except RuntimeError:  # not selectable in this view layer
            pass


def select_only(ob: "bpy.types.Object") -> None:
    deselect_all()
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob


def apply_scale(ob: "bpy.types.Object") -> None:
    select_only(ob)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)


def fit_bbox(ob: "bpy.types.Object", x: float, y: float, z: float) -> None:
    """Rescale mesh data in place so the bounding box is exactly x/y/z mm.

    Deformations like tapering shrink the silhouette, and a part whose printed
    size doesn't match the number on the sheet is worse than useless.
    """
    if ob.type != "MESH" or not ob.data.vertices:
        return
    verts = ob.data.vertices
    for axis, target in enumerate((x, y, z)):
        lo = min(v.co[axis] for v in verts)
        hi = max(v.co[axis] for v in verts)
        span = hi - lo
        if span <= 1e-9:
            continue
        factor = target / span
        mid = (hi + lo) / 2
        for v in verts:
            v.co[axis] = (v.co[axis] - mid) * factor


def shade_smooth(ob: "bpy.types.Object") -> None:
    if ob.type != "MESH":
        return
    for poly in ob.data.polygons:
        poly.use_smooth = True


def join(objects: List["bpy.types.Object"]) -> "bpy.types.Object":
    """Join a list of mesh objects into the first one."""
    objects = [o for o in objects if o is not None]
    if len(objects) == 1:
        return objects[0]
    deselect_all()
    for ob in objects:
        ob.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.join()
    return objects[0]


def curve_to_mesh(ob: "bpy.types.Object") -> "bpy.types.Object":
    select_only(ob)
    bpy.ops.object.convert(target="MESH")
    return bpy.context.view_layer.objects.active


def add_boolean(
    ob: "bpy.types.Object",
    cutter: "bpy.types.Object",
    name: str = "cut",
    operation: str = "DIFFERENCE",
) -> None:
    mod = ob.modifiers.new(name=name, type="BOOLEAN")
    mod.operation = operation
    mod.object = cutter
    # EXACT is slower but survives coplanar faces, which cutters produce constantly.
    mod.solver = "EXACT"


# -- primitives -------------------------------------------------------------


def _cube(name: str, size_x: float, size_y: float, size_z: float, location=(0, 0, 0)):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    ob.scale = (size_x, size_y, size_z)
    apply_scale(ob)
    return ob


def _cylinder(name: str, radius: float, depth: float, location=(0, 0, 0),
              vertices: int = 64, rotation=(0, 0, 0)):
    bpy.ops.mesh.primitive_cylinder_add(
        radius=radius, depth=depth, vertices=vertices, location=location, rotation=rotation
    )
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    return ob


def _sphere(name: str, radius: float, location=(0, 0, 0), segments: int = 48, rings: int = 24):
    bpy.ops.mesh.primitive_uv_sphere_add(
        radius=radius, segments=segments, ring_count=rings, location=location
    )
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    shade_smooth(ob)
    return ob


def _ellipsoid(name: str, sx: float, sy: float, sz: float, location=(0, 0, 0)):
    ob = _sphere(name, 1.0, location=location)
    ob.scale = (sx, sy, sz)
    apply_scale(ob)
    shade_smooth(ob)
    return ob


# --------------------------------------------------------------------------
# build context
# --------------------------------------------------------------------------


class BuildContext:
    """Collections + material cache shared by every builder."""

    def __init__(self, parts_collection, cutters_collection):
        self.parts = parts_collection
        self.cutters = cutters_collection
        self._materials: Dict[str, "bpy.types.Material"] = {}

    # -- materials ---------------------------------------------------------

    def material(self, color_name: Optional[str], material_name: Optional[str] = None,
                 secondary: bool = False) -> "bpy.types.Material":
        key = f"{color_name or 'default'}|{material_name or ''}|{'2' if secondary else '1'}"
        if key in self._materials:
            return self._materials[key]

        label = (color_name or "Default").title()
        if secondary:
            label += " Accent"
        if material_name:
            label = f"{label} {material_name.upper()}"

        mat = bpy.data.materials.new(name=label)
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf is not None:
            rgba = (
                colors.linear_rgba_secondary(color_name)
                if secondary
                else colors.linear_rgba(color_name)
            )
            bsdf.inputs["Base Color"].default_value = rgba
            metallic = colors.is_metallic(color_name, material_name)
            _set_input(bsdf, "Metallic", 1.0 if metallic else 0.0)
            # Printed PLA is matte-ish; hardware is polished.
            _set_input(bsdf, "Roughness", 0.28 if metallic else 0.55)
        mat.diffuse_color = (
            colors.linear_rgba_secondary(color_name) if secondary else colors.linear_rgba(color_name)
        )
        self._materials[key] = mat
        return mat

    # -- object plumbing ---------------------------------------------------

    def register_part(self, ob, part: dict, secondary_material: bool = False):
        adopt(ob, self.parts)
        mat = self.material(part.get("color"), part.get("material"), secondary=secondary_material)
        ob.data.materials.clear()
        ob.data.materials.append(mat)
        return ob

    def register_cutter(self, ob, owner=None):
        """Stash a Boolean operand out of the way.

        The cutter is parented to the part it cuts. Without that, laying the
        parts out moves the part away from its cutter and every hole silently
        stops cutting -- the modifier stays in the stack and quietly does
        nothing.
        """
        adopt(ob, self.cutters)
        ob.display_type = "WIRE"
        ob.hide_render = True
        if owner is not None:
            ob.parent = owner
            ob.matrix_parent_inverse = owner.matrix_world.inverted()
        return ob


def _set_input(node, name: str, value) -> None:
    """Principled BSDF socket names drift between Blender versions."""
    socket = node.inputs.get(name)
    if socket is not None:
        socket.default_value = value


# --------------------------------------------------------------------------
# shape builders
# --------------------------------------------------------------------------


def _dims(part: dict) -> tuple[float, float, float]:
    size = part.get("size_mm") or {}
    x = float(size.get("x") or 20.0)
    y = float(size.get("y") or 20.0)
    z = float(size.get("z") or 20.0)
    return max(x, 0.1), max(y, 0.1), max(z, 0.1)


def _wall(part: dict, default: float) -> float:
    w = part.get("wall_thickness_mm")
    try:
        w = float(w)
    except (TypeError, ValueError):
        return default
    return w if w > 0 else default


def build_shell(part: dict, ctx: BuildContext):
    """Hollow rounded enclosure, open on the +Y face.

    `size_mm` is the size of the finished part, i.e. *after* the opening is
    cut. So the source ellipsoid is built deeper than the stated depth and the
    cut brings it back -- otherwise the printed part comes out shallower than
    the number on the sheet.
    """
    x, y, z = _dims(part)
    wall = _wall(part, max(1.5, min(x, y, z) * 0.03))
    open_fraction = min(max(float(part.get("_open_fraction", 0.35)), 0.0), 0.8)

    full_depth = y / max(1.0 - open_fraction, 0.2)
    ob = _ellipsoid(part["_name"], x / 2, full_depth / 2, z / 2)
    ctx.register_part(ob, part)

    solid = ob.modifiers.new(name="wall", type="SOLIDIFY")
    solid.thickness = wall
    solid.offset = -1.0  # thicken inwards, so the outside stays at the stated size

    # Everything past y == cut_at is removed; what remains is exactly `y` deep.
    cut_at = y - full_depth / 2
    cutter = _cube(
        f"{part['_name']}_opening", x * 1.5, full_depth, z * 1.5,
        location=(0, cut_at + full_depth / 2, 0),
    )
    ctx.register_cutter(cutter, owner=ob)
    add_boolean(ob, cutter, name="opening")
    return ob


def build_ring(part: dict, ctx: BuildContext):
    """Annular bezel: outer cylinder minus inner cylinder."""
    x, y, z = _dims(part)
    outer_r = max(x, y) / 2
    wall = _wall(part, max(1.5, outer_r * 0.14))
    inner_r = max(outer_r - wall, outer_r * 0.2)

    ob = _cylinder(part["_name"], outer_r, z)
    ctx.register_part(ob, part)
    bore = _cylinder(f"{part['_name']}_bore", inner_r, z * 3)
    ctx.register_cutter(bore, owner=ob)
    add_boolean(ob, bore, name="bore")
    return ob


def _spiral_curve(name: str, r_start: float, r_end: float, turns: float,
                  bar_radius: float, starts: int, depth: float):
    curve = bpy.data.curves.new(name, type="CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = bar_radius
    curve.bevel_resolution = 4
    curve.use_fill_caps = True

    steps = max(48, int(turns * 64))
    for start in range(starts):
        phase = (2 * math.pi / starts) * start
        spline = curve.splines.new("POLY")
        spline.points.add(steps - 1)
        for i in range(steps):
            t = i / (steps - 1)
            angle = phase + t * turns * 2 * math.pi
            r = r_start + (r_end - r_start) * t
            spline.points[i].co = (r * math.cos(angle), r * math.sin(angle), 0.0, 1.0)

    ob = bpy.data.objects.new(name, curve)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def build_spiral_grill(part: dict, ctx: BuildContext):
    """Spiral-bar fan grill: a swept double spiral inside a rim."""
    x, y, z = _dims(part)
    outer_r = max(x, y) / 2
    bar_r = max(0.6, z * 0.35)
    turns = float(part.get("_turns", 3.5))
    starts = int(part.get("_starts", 2))

    spiral = _spiral_curve(
        f"{part['_name']}_spiral",
        r_start=outer_r * 0.10,
        r_end=outer_r - bar_r * 1.2,
        turns=turns,
        bar_radius=bar_r,
        starts=starts,
        depth=z,
    )
    spiral = curve_to_mesh(spiral)

    # Rim: a shallow ring the spiral terminates into.
    rim = _cylinder(f"{part['_name']}_rim", outer_r, z)
    rim_bore = _cylinder(f"{part['_name']}_rim_bore", outer_r - max(1.5, outer_r * 0.06), z * 3)
    ctx.register_cutter(rim_bore)
    add_boolean(rim, rim_bore, name="rim_bore")
    select_only(rim)
    bpy.ops.object.modifier_apply(modifier="rim_bore")
    bpy.data.objects.remove(rim_bore, do_unlink=True)

    # Hub: the centre boss the spiral springs from.
    hub = _cylinder(f"{part['_name']}_hub", outer_r * 0.12, z)

    ob = join([rim, spiral, hub])
    ob.name = part["_name"]
    ctx.register_part(ob, part)
    return ob


def build_radial_grill(part: dict, ctx: BuildContext):
    """Concentric rings tied together by radial spokes."""
    x, y, z = _dims(part)
    outer_r = max(x, y) / 2
    bar = max(0.8, z * 0.4)
    ring_count = int(part.get("_rings", 4))
    spoke_count = int(part.get("_spokes", 8))

    pieces = []
    for i in range(ring_count):
        r = outer_r * (0.25 + 0.75 * (i + 1) / ring_count)
        outer = _cylinder(f"ring_{i}", r, z)
        inner = _cylinder(f"ring_{i}_bore", max(r - bar, 0.2), z * 3)
        ctx.register_cutter(inner)
        add_boolean(outer, inner, name="bore")
        select_only(outer)
        bpy.ops.object.modifier_apply(modifier="bore")
        bpy.data.objects.remove(inner, do_unlink=True)
        pieces.append(outer)

    for i in range(spoke_count):
        angle = (2 * math.pi / spoke_count) * i
        spoke = _cube(f"spoke_{i}", outer_r, bar, z, location=(0, 0, 0))
        spoke.location = (outer_r / 2 * math.cos(angle), outer_r / 2 * math.sin(angle), 0)
        spoke.rotation_euler = (0, 0, angle)
        pieces.append(spoke)

    hub = _cylinder("hub", outer_r * 0.15, z)
    pieces.append(hub)

    ob = join(pieces)
    ob.name = part["_name"]
    ctx.register_part(ob, part)
    return ob


def build_disc(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    ob = _cylinder(part["_name"], max(x, y) / 2, z)
    ctx.register_part(ob, part)
    return ob


def build_sphere(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    ob = _ellipsoid(part["_name"], x / 2, y / 2, z / 2)
    ctx.register_part(ob, part)
    return ob


def build_eye(part: dict, ctx: BuildContext):
    """Eyeball with a pupil set into a pocket on its front (-Y) face.

    The pupil is a separate printed piece, so it gets its own object and its
    own material. It sits *in* a recess rather than bulging out of the ball:
    a proud pupil would push the part past the diameter on the sheet, and it
    would print as a ball balanced on a ball.
    """
    x, y, z = _dims(part)
    radius_y = y / 2
    ob = _ellipsoid(part["_name"], x / 2, radius_y, z / 2)
    ctx.register_part(ob, part)

    pupil_r = min(x, z) * 0.30
    depth = radius_y * 0.22

    # Cylinder lying along Y, straddling the front pole, so the pocket it
    # leaves behind has a flat floor at y = -radius_y + depth.
    recess = _cylinder(
        f"{part['_name']}_recess", pupil_r, depth * 2,
        location=(0, -radius_y, 0), rotation=(math.pi / 2, 0, 0),
    )
    ctx.register_cutter(recess, owner=ob)
    add_boolean(ob, recess, name="pupil_recess")

    # The plug that fills it, flush with the front pole -- visible head on,
    # and entirely inside the eyeball's bounding box.
    pupil = _cylinder(
        f"{part['_name']}_pupil", pupil_r * 0.96, depth,
        location=(0, -radius_y + depth / 2, 0), rotation=(math.pi / 2, 0, 0),
    )
    ctx.register_part(pupil, part, secondary_material=True)
    pupil.parent = ob
    pupil.matrix_parent_inverse = ob.matrix_world.inverted()
    return ob


def build_blob(part: dict, ctx: BuildContext):
    """Organic tapered lump for hands, feet, limbs."""
    x, y, z = _dims(part)
    ob = _ellipsoid(part["_name"], x / 2, y / 2, z / 2)

    # Taper towards the top so it reads as a limb rather than an egg.
    top = z / 2
    bottom = -z / 2
    tip = float(part.get("_tip_scale", 0.62))
    for v in ob.data.vertices:
        t = (v.co.z - bottom) / max(top - bottom, 1e-6)
        factor = 1.0 + (tip - 1.0) * (t ** 1.6)
        v.co.x *= factor
        v.co.y *= factor
    # Tapering pulls the silhouette in, so restore the stated bounding box.
    fit_bbox(ob, x, y, z)
    shade_smooth(ob)
    ctx.register_part(ob, part)
    return ob


def build_frame(part: dict, ctx: BuildContext):
    """Flat frame: big centre hole, four corner screw holes."""
    x, y, z = _dims(part)
    ob = _cube(part["_name"], x, y, z)
    ctx.register_part(ob, part)

    bore = _cylinder(f"{part['_name']}_bore", min(x, y) * 0.40, z * 3)
    ctx.register_cutter(bore, owner=ob)
    add_boolean(ob, bore, name="bore")

    hole_r = float(part.get("_hole_diameter_mm", 3.4)) / 2
    inset = min(x, y) * 0.10 + hole_r
    for i, (sx, sy) in enumerate(((1, 1), (1, -1), (-1, 1), (-1, -1))):
        hole = _cylinder(
            f"{part['_name']}_hole_{i}", hole_r, z * 3,
            location=(sx * (x / 2 - inset), sy * (y / 2 - inset), 0),
        )
        ctx.register_cutter(hole, owner=ob)
        add_boolean(ob, hole, name=f"hole_{i}")
    return ob


def build_panel(part: dict, ctx: BuildContext):
    """Flat plate with a row of vent slots."""
    x, y, z = _dims(part)
    ob = _cube(part["_name"], x, y, z)
    ctx.register_part(ob, part)

    count = int(part.get("_slots", 7))
    margin = min(x, y) * 0.14
    span = z if z > y else y  # slots run across the long face
    slot_w = x - margin * 2
    pitch = (y - margin * 2) / max(count, 1)
    slot_d = pitch * 0.5
    for i in range(count):
        cy = -y / 2 + margin + pitch * (i + 0.5)
        slot = _cube(f"{part['_name']}_slot_{i}", slot_w, slot_d, span * 3, location=(0, cy, 0))
        ctx.register_cutter(slot, owner=ob)
        add_boolean(ob, slot, name=f"slot_{i}")
    return ob


def build_plate(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    ob = _cube(part["_name"], x, y, z)
    ctx.register_part(ob, part)
    return ob


build_box = build_plate


def build_cylinder(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    ob = _cylinder(part["_name"], max(x, y) / 2, z)
    ctx.register_part(ob, part)
    return ob


def build_tube(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    outer_r = max(x, y) / 2
    wall = _wall(part, max(1.0, outer_r * 0.18))
    ob = _cylinder(part["_name"], outer_r, z)
    ctx.register_part(ob, part)
    bore = _cylinder(f"{part['_name']}_bore", max(outer_r - wall, 0.2), z * 3)
    ctx.register_cutter(bore, owner=ob)
    add_boolean(ob, bore, name="bore")
    return ob


def build_fan(part: dict, ctx: BuildContext):
    """Axial fan stand-in: square body, round bore, hub, corner mount holes."""
    x, y, z = _dims(part)
    ob = _cube(part["_name"], x, y, z)
    ctx.register_part(ob, part)

    bore = _cylinder(f"{part['_name']}_bore", min(x, y) * 0.47, z * 3)
    ctx.register_cutter(bore, owner=ob)
    add_boolean(ob, bore, name="bore")

    hole_r = 2.1
    inset = min(x, y) * 0.06 + hole_r
    for i, (sx, sy) in enumerate(((1, 1), (1, -1), (-1, 1), (-1, -1))):
        hole = _cylinder(
            f"{part['_name']}_mount_{i}", hole_r, z * 3,
            location=(sx * (x / 2 - inset), sy * (y / 2 - inset), 0),
        )
        ctx.register_cutter(hole, owner=ob)
        add_boolean(ob, hole, name=f"mount_{i}")

    hub = _cylinder(f"{part['_name']}_hub", min(x, y) * 0.16, z * 0.8)
    ctx.register_part(hub, part)
    hub.parent = ob
    return ob


def build_screw(part: dict, ctx: BuildContext):
    """Shank plus head.

    Hardware is specified the way the packet is labelled ("M3 x 8mm"), so here
    `size_mm.x/y` is the *thread* diameter and the head deliberately overhangs
    it. `size_mm.z` is still the overall length.
    """
    x, y, z = _dims(part)
    shank_r = max(x, y) / 2
    head_r = shank_r * 1.7
    head_h = min(z * 0.35, shank_r * 1.6)
    # Stated size is the overall envelope, so the shank gives up the head's height.
    shank_len = max(z - head_h, z * 0.2)
    shank = _cylinder(part["_name"], shank_r, shank_len, vertices=24,
                      location=(0, 0, -z / 2 + shank_len / 2))
    head = _cylinder(f"{part['_name']}_head", head_r, head_h,
                     location=(0, 0, z / 2 - head_h / 2), vertices=24)
    ob = join([shank, head])
    ob.name = part["_name"]
    ctx.register_part(ob, part)
    return ob


def build_insert(part: dict, ctx: BuildContext):
    x, y, z = _dims(part)
    outer_r = max(x, y) / 2
    ob = _cylinder(part["_name"], outer_r, z, vertices=24)
    ctx.register_part(ob, part)
    bore = _cylinder(f"{part['_name']}_bore", outer_r * 0.55, z * 3, vertices=24)
    ctx.register_cutter(bore, owner=ob)
    add_boolean(ob, bore, name="bore")
    return ob


BUILDERS: Dict[str, Callable[[dict, BuildContext], "bpy.types.Object"]] = {
    "shell": build_shell,
    "ring": build_ring,
    "spiral_grill": build_spiral_grill,
    "radial_grill": build_radial_grill,
    "disc": build_disc,
    "sphere": build_sphere,
    "eye": build_eye,
    "blob": build_blob,
    "frame": build_frame,
    "panel": build_panel,
    "plate": build_plate,
    "box": build_box,
    "cylinder": build_cylinder,
    "tube": build_tube,
    "fan": build_fan,
    "screw": build_screw,
    "insert": build_insert,
}


def build(part: dict, ctx: BuildContext) -> "bpy.types.Object":
    """Dispatch to the right builder, falling back to a plain block."""
    kind = (part.get("shape") or "box").lower()
    builder = BUILDERS.get(kind, build_box)
    return builder(part, ctx)
