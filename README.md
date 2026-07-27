# spec2blend

Turn a 3D-printing spec sheet image into a Blender project you can model in and
print from.

```
  sheet.png  ──vision──▶  fan.spec.json  ──Blender──▶  fan.blend  ──▶  STLs
                              ▲
                     edit this by hand
```

The middle step is the point. Reading a poster is not the same as knowing a
part's geometry, so the pipeline stops at a plain JSON document you can check
and correct before any geometry exists.

## What you get

Running it on a spec sheet produces a `.blend` where:

* **every part exists as its own object, at its real millimetre size** — scene
  units are configured so 1 Blender unit = 1 mm, which is what slicers expect
  from an exported STL;
* parts are **laid out in assembly order**, so the scene reads as an exploded
  view;
* each part carries its **spec metadata as custom properties** (part number,
  quantity, colour, material, print orientation, notes) — visible in the Object
  Properties panel;
* holes, bores, vents and cavities are **live Boolean and Solidify modifiers**
  pointing at hidden cutter objects, so they stay editable — move a cutter and
  the hole follows;
* materials are set up per colour from the sheet's colour guide;
* the parts list, hardware, assembly steps and print settings are saved as a
  **`PROJECT_NOTES.md` text datablock inside the .blend**;
* optionally, each part's **thumbnail from the sheet is placed in the scene as a
  reference image** next to its proxy.

## What you don't get

**The geometry is parametric proxy geometry, not a reconstruction.** A spec
sheet shows a part from two or three angles at postage-stamp size; that does not
determine its shape. What the tool gets right is the part inventory, the real
dimensions, the colours, the assembly order and the metadata — the tedious,
error-prone bookkeeping. The shapes themselves are correctly-sized blocks,
shells, rings and grills for you to model over.

If you want a reconstruction of an existing physical object, you want
photogrammetry, not this.

## Install

```bash
pip install -r requirements.txt
```

You also need Blender, in any of three forms — the tool finds whichever you have:

| | |
|---|---|
| a `blender` executable | preferred; found on `PATH`, or set `BLENDER_PATH` |
| `pip install bpy` | Blender as a Python module (needs a matching Python: 3.11 for Blender 4.2) |
| neither | use `spec2blend emit-script` and run the result from Blender's Text Editor |

For the vision step you need Claude API access — an `ANTHROPIC_API_KEY`, or an
`ant auth login` profile. The `build` command needs neither.

## Use

```bash
# the whole thing
python -m spec2blend convert sheet.png -o fan.blend

# or step by step, so you can fix the numbers in between
python -m spec2blend extract sheet.png -o fan.spec.json
$EDITOR fan.spec.json
python -m spec2blend build fan.spec.json -o fan.blend
```

Useful flags:

```bash
--layout exploded|grid|stacked|origin   # how to arrange the parts
--stl-dir ./stl                         # also export one STL per part
--render preview.png                    # also render a preview
--notes "the body is hollow, 3mm walls" # extra guidance for the reading step
--reference-crops ./refs                # place part thumbnails in the scene
```

No Blender on your machine at all:

```bash
python -m spec2blend emit-script fan.spec.json -o build_it.py
# then in Blender: Text Editor > Open > build_it.py > Run Script
```

## The spec file

`ProjectSpec` (see `spec2blend/schema.py`) is the contract between the two
halves. A part looks like this:

```json
{
  "id": 1,
  "name": "Rear Shell",
  "quantity": 1,
  "shape": "shell",
  "size_mm": { "x": 125.0, "y": 62.0, "z": 112.0 },
  "color": "Blue",
  "material": "PLA",
  "wall_thickness_mm": 2.75,
  "print_orientation": "Open side up",
  "assembly_index": 0
}
```

`size_mm` is the part's own bounding box in millimetres, upright: x = width,
y = depth, z = height. This is the number the build step guarantees — the
`.blend` and the exported STL will measure exactly that. (One documented
exception: for `shape: "screw"`, x/y is the thread diameter, as hardware is
normally specified, and the head overhangs it.)

`shape` picks the proxy builder. The 17 available:

| | |
|---|---|
| `shell` | hollow rounded enclosure, open on one face |
| `ring` | annular bezel / trim ring |
| `spiral_grill` | fan grill with swept spiral bars |
| `radial_grill` | concentric rings plus radial spokes |
| `disc` `plate` `box` `cylinder` `tube` `sphere` | the plain primitives |
| `eye` | ball with a contrasting pupil set into a pocket |
| `blob` | organic tapered lump — hands, feet, limbs |
| `frame` | flat frame, big central opening, corner mounting holes |
| `panel` | flat cover with vent slots |
| `fan` | axial fan body: square block, round bore, hub, mount holes |
| `screw` `insert` | hardware proxies |

Anything unrecognised falls back to a correctly-sized block, so an unfamiliar
part never breaks the build.

Several builders take optional hints, as `_`-prefixed keys on the part:
`_open_fraction` (shell), `_turns` / `_starts` (spiral grill), `_rings` /
`_spokes` (radial grill), `_slots` (panel), `_tip_scale` (blob),
`_hole_diameter_mm` (frame).

## Tests

```bash
python tests/test_schema.py   # no Blender, no network
python tests/test_build.py    # needs Blender or the bpy module
```

`test_build.py` builds every shape kind plus the worked example and checks that
each part's **evaluated** bounding box — modifiers applied, as an exporter sees
it — matches the spec to 0.05 mm, that no Boolean has quietly stopped cutting,
and that each exported STL contains that part and nothing else. Those three
assertions exist because each one caught a real bug: cutters left behind by the
layout, cutters riding along in exports, and a pupil that pushed an eye past its
stated diameter.

## Worked example

`examples/` has the spec for a 145 mm desk fan with 11 printed parts, taken
from `examples/poliwhirl_desk_fan.png`:

```bash
python -m spec2blend build examples/poliwhirl_desk_fan.spec.json \
    -o /tmp/fan.blend --layout grid --render /tmp/fan.png
```

## Layout

```
spec2blend/
  schema.py       the ProjectSpec contract (pydantic)
  extract.py      image -> spec, via Claude vision + structured outputs
  crops.py        cut each part's thumbnail out of the sheet (Pillow)
  shapes.py       the 17 parametric builders            [runs inside Blender]
  build_scene.py  scene assembly, layout, export        [runs inside Blender]
  colors.py       colour names -> materials             [runs inside Blender]
  runner.py       find Blender, or fall back gracefully
  cli.py          command line
```

`shapes.py`, `build_scene.py` and `colors.py` import `bpy` and nothing else
third-party, so they work inside a stock Blender with no `pip install` needed.
