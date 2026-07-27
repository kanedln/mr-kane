"""Command line entry point.

    spec2blend convert sheet.png -o fan.blend      # image -> spec -> .blend
    spec2blend extract sheet.png -o fan.spec.json  # image -> spec, stop there
    spec2blend build fan.spec.json -o fan.blend    # spec -> .blend, no API call
    spec2blend emit-script fan.spec.json           # script to run inside Blender
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .runner import BuildOptions, BlenderNotFound


# --------------------------------------------------------------------------
# shared arguments
# --------------------------------------------------------------------------


def add_build_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-o", "--out", default=None, help="Path of the .blend to write")
    parser.add_argument(
        "--layout",
        default="exploded",
        choices=["exploded", "grid", "stacked", "origin"],
        help="How to arrange the parts (default: exploded, in assembly order)",
    )
    parser.add_argument("--stl-dir", default=None, help="Also export one STL per part here")
    parser.add_argument("--render", default=None, help="Also render a preview PNG here")
    parser.add_argument("--render-samples", type=int, default=48)
    parser.add_argument("--blender", default=None, help="Path to the Blender executable")
    parser.add_argument(
        "--prefer-bpy-module",
        action="store_true",
        help="Use the `bpy` Python module even if a Blender executable is available",
    )


def report(label: str, path) -> None:
    print(f"  {label:<16} {path}")


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_extract(args) -> int:
    from .extract import ExtractionRefused, extract
    from . import crops as crops_mod

    image = Path(args.image)
    out = Path(args.out) if args.out else image.with_suffix(".spec.json")

    print(f"Reading {image} with {args.model} ...")
    try:
        spec = extract(
            image,
            model=args.model,
            max_tokens=args.max_tokens,
            extra_instructions=args.notes,
        )
    except ExtractionRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    spec.save(out)
    print(f"\n{spec.title}: {len(spec.parts)} printed part(s), {len(spec.hardware)} hardware item(s)")
    report("spec", out)

    if args.crops:
        crops_dir = Path(args.crops)
        if not crops_mod.available():
            print("  (skipping thumbnail crops: pip install pillow)")
        else:
            written = crops_mod.write_crops(spec, image, crops_dir)
            report("crops", f"{len(written)} file(s) in {crops_dir}")

    print("\nCheck the numbers in the spec before building -- per-part sizes are estimates.")
    return 0


def cmd_build(args) -> int:
    from . import runner
    from .schema import ProjectSpec

    spec_path = Path(args.spec)
    spec = ProjectSpec.load(spec_path)  # validate before spinning up Blender
    out = Path(args.out) if args.out else spec_path.with_suffix("").with_suffix(".blend")

    opts = BuildOptions(
        spec=spec_path,
        out=out,
        layout=args.layout,
        reference_crops=Path(args.reference_crops) if args.reference_crops else None,
        stl_dir=Path(args.stl_dir) if args.stl_dir else None,
        render=Path(args.render) if args.render else None,
        render_samples=args.render_samples,
    )

    print(f"Building {len(spec.parts)} part(s) from {spec_path} ...")
    try:
        via = runner.build(opts, blender=args.blender, prefer_module=args.prefer_bpy_module)
    except BlenderNotFound as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    print(f"\nBuilt via {via}")
    report("blend", out)
    if opts.stl_dir:
        report("stl", opts.stl_dir)
    if opts.render:
        report("render", opts.render)
    return 0


def cmd_convert(args) -> int:
    """extract + build, the one-shot path."""
    from .extract import ExtractionRefused, extract
    from . import crops as crops_mod, runner

    image = Path(args.image)
    out = Path(args.out) if args.out else image.with_suffix(".blend")
    spec_path = Path(args.spec_out) if args.spec_out else out.with_suffix(".spec.json")

    print(f"Reading {image} with {args.model} ...")
    try:
        spec = extract(
            image, model=args.model, max_tokens=args.max_tokens, extra_instructions=args.notes
        )
    except ExtractionRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    spec.save(spec_path)
    print(f"\n{spec.title}: {len(spec.parts)} printed part(s), {len(spec.hardware)} hardware item(s)")
    for part in spec.ordered_parts():
        size = part.size_mm
        print(f"  {part.id:>2}. {part.name:<24} {part.shape.value:<13} "
              f"{size.x:g} x {size.y:g} x {size.z:g} mm")
    report("spec", spec_path)

    crops_dir = None
    if not args.no_crops and crops_mod.available():
        crops_dir = Path(args.crops) if args.crops else out.parent / f"{out.stem}_refs"
        written = crops_mod.write_crops(spec, image, crops_dir)
        if written:
            report("crops", f"{len(written)} file(s) in {crops_dir}")
        else:
            crops_dir = None

    opts = BuildOptions(
        spec=spec_path,
        out=out,
        layout=args.layout,
        reference_crops=crops_dir,
        stl_dir=Path(args.stl_dir) if args.stl_dir else None,
        render=Path(args.render) if args.render else None,
        render_samples=args.render_samples,
    )

    print("\nBuilding scene ...")
    try:
        via = runner.build(opts, blender=args.blender, prefer_module=args.prefer_bpy_module)
    except BlenderNotFound as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(f"\nThe spec was still written to {spec_path} -- "
              f"run `spec2blend build {spec_path}` once Blender is available.",
              file=sys.stderr)
        return 3

    print(f"\nBuilt via {via}")
    report("blend", out)
    if opts.stl_dir:
        report("stl", opts.stl_dir)
    if opts.render:
        report("render", opts.render)
    print("\nOpen the .blend, read PROJECT_NOTES.md in the Text Editor, and model over "
          "the proxies.")
    return 0


def cmd_emit_script(args) -> int:
    from . import runner
    from .schema import ProjectSpec

    spec_path = Path(args.spec).resolve()
    ProjectSpec.load(spec_path)
    out = Path(args.out) if args.out else spec_path.with_name(f"{spec_path.stem}_build.py")
    blend = Path(args.blend) if args.blend else spec_path.with_suffix("").with_suffix(".blend")

    opts = BuildOptions(spec=spec_path, out=blend.resolve(), layout=args.layout)
    path = runner.emit_script(opts, out)
    report("script", path)
    print("\nOpen Blender, switch an area to the Text Editor, Text > Open this file, "
          "then Run Script (Alt+P).")
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spec2blend",
        description="Turn a 3D-printing spec sheet image into a Blender project.",
    )
    parser.add_argument("--version", action="version", version=f"spec2blend {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # convert -------------------------------------------------------------
    convert = sub.add_parser("convert", help="image -> spec -> .blend, in one go")
    convert.add_argument("image", help="The spec sheet image")
    convert.add_argument("--spec-out", default=None, help="Where to write the intermediate spec")
    convert.add_argument("--model", default="claude-opus-5")
    convert.add_argument("--max-tokens", type=int, default=16000)
    convert.add_argument("--notes", default=None,
                         help="Extra instructions for the reading step, e.g. 'the body is hollow'")
    convert.add_argument("--crops", default=None, help="Directory for part thumbnail crops")
    convert.add_argument("--no-crops", action="store_true", help="Skip thumbnail crops")
    add_build_args(convert)
    convert.set_defaults(func=cmd_convert)

    # extract -------------------------------------------------------------
    extract_cmd = sub.add_parser("extract", help="image -> spec JSON only (no Blender needed)")
    extract_cmd.add_argument("image")
    extract_cmd.add_argument("-o", "--out", default=None)
    extract_cmd.add_argument("--model", default="claude-opus-5")
    extract_cmd.add_argument("--max-tokens", type=int, default=16000)
    extract_cmd.add_argument("--notes", default=None)
    extract_cmd.add_argument("--crops", default=None, help="Also write part thumbnail crops here")
    extract_cmd.set_defaults(func=cmd_extract)

    # build ---------------------------------------------------------------
    build_cmd = sub.add_parser("build", help="spec JSON -> .blend (no API call)")
    build_cmd.add_argument("spec")
    build_cmd.add_argument("--reference-crops", default=None,
                           help="Directory of part thumbnail crops to place in the scene")
    add_build_args(build_cmd)
    build_cmd.set_defaults(func=cmd_build)

    # emit-script ---------------------------------------------------------
    emit = sub.add_parser("emit-script",
                          help="write a script to run from Blender's Text Editor")
    emit.add_argument("spec")
    emit.add_argument("-o", "--out", default=None)
    emit.add_argument("--blend", default=None, help="Path the script should save the .blend to")
    emit.add_argument("--layout", default="exploded",
                      choices=["exploded", "grid", "stacked", "origin"])
    emit.set_defaults(func=cmd_emit_script)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
