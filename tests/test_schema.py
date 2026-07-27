"""Checks that need neither Blender nor an API key.

Run with: python tests/test_schema.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from spec2blend import colors  # noqa: E402
from spec2blend.schema import ProjectSpec, ShapeKind  # noqa: E402

failures: list[str] = []


def check(condition: bool, message: str) -> None:
    if condition:
        print(f"  ok  {message}")
    else:
        failures.append(message)
        print(f"  FAIL {message}")


def builder_names_from_source() -> set[str]:
    """Read the BUILDERS registry without importing bpy."""
    tree = ast.parse((ROOT / "spec2blend" / "shapes.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "BUILDERS":
            return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if getattr(target, "id", None) == "BUILDERS":
                    return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
    return set()


def main() -> int:
    print("== specs load and round-trip ==")
    for path in [
        ROOT / "examples" / "poliwhirl_desk_fan.spec.json",
        ROOT / "tests" / "all_shapes.spec.json",
    ]:
        spec = ProjectSpec.load(path)
        check(len(spec.parts) > 0, f"{path.name}: {len(spec.parts)} parts parsed")

        out = Path("/tmp/spec2blend_roundtrip.json")
        spec.save(out)
        again = ProjectSpec.load(out)
        check(
            again.model_dump(exclude_none=True) == spec.model_dump(exclude_none=True),
            f"{path.name}: survives save/load unchanged",
        )
        check(
            all(p.size_mm.longest > 0 for p in spec.parts),
            f"{path.name}: every part has a non-zero size",
        )

    print("\n== every shape in the schema can actually be built ==")
    builders = builder_names_from_source()
    missing = {k.value for k in ShapeKind} - builders
    check(not missing, f"all {len(ShapeKind)} ShapeKind values have a builder"
                       + (f" (missing: {sorted(missing)})" if missing else ""))
    stray = builders - {k.value for k in ShapeKind}
    check(not stray, "no builder registered for a shape the schema can't express"
                     + (f" (stray: {sorted(stray)})" if stray else ""))

    print("\n== the extraction contract ==")
    try:
        from pydantic import TypeAdapter

        from anthropic.lib._parse._transform import transform_schema

        schema = transform_schema(TypeAdapter(ProjectSpec).json_schema())
        check(schema.get("additionalProperties") is False,
              "ProjectSpec converts to a valid structured-output schema")
        enum = schema.get("$defs", {}).get("ShapeKind", {}).get("enum", [])
        check(set(enum) == {k.value for k in ShapeKind},
              "the model is constrained to exactly the buildable shapes")
    except ImportError as exc:
        print(f"  skip structured-output check ({exc})")

    print("\n== colours ==")
    check(colors.resolve("Blue") != colors.DEFAULT_COLOR, "named colours resolve")
    check(colors.resolve("chartreuse-ish") == colors.DEFAULT_COLOR,
          "unknown colours fall back instead of raising")
    check(colors.resolve("White / Black") == colors.NAMED_COLORS["white"],
          "two-tone colours take the first named colour")
    check(colors.secondary("White / Black") == colors.NAMED_COLORS["black"],
          "two-tone colours expose the second as the accent")
    check(colors.is_metallic("Silver", "steel"), "hardware reads as metallic")
    check(not colors.is_metallic("Blue", "PLA"), "printed parts do not")

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        return 1
    print("PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
