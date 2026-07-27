"""Data model for a 3D-printable project extracted from a spec sheet image.

The whole pipeline is built around one JSON document that conforms to
:class:`ProjectSpec`.  The vision step produces it, the Blender step consumes
it, and a human can hand-edit it in between (that middle step is the point --
the extraction is a first draft, not an oracle).
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class SpecModel(BaseModel):
    """Base for every spec model.

    `validate_assignment` matters here because editing a spec in Python is a
    normal part of the workflow -- `part.thumbnail_bbox = {...}` should either
    coerce to the right type or fail loudly, not quietly store a dict that
    blows up three steps later.
    """

    model_config = ConfigDict(validate_assignment=True)


class ShapeKind(str, Enum):
    """Parametric proxy shapes we know how to build in Blender.

    A part is matched to whichever of these best describes its silhouette.
    The generated geometry is a starting point with correct real-world
    dimensions -- not a reconstruction of the pictured part.
    """

    SHELL = "shell"          # hollow rounded enclosure, open on one side
    RING = "ring"            # annular bezel / trim ring
    SPIRAL_GRILL = "spiral_grill"  # spiral-bar fan grill
    RADIAL_GRILL = "radial_grill"  # concentric rings + radial spokes
    DISC = "disc"            # solid flat disc
    SPHERE = "sphere"        # ball
    EYE = "eye"              # ball with a contrasting inset pupil
    BLOB = "blob"            # organic tapered lump (hands, feet, limbs)
    FRAME = "frame"          # flat frame with a big centre hole + corner holes
    PANEL = "panel"          # flat plate with vent slots (doors, covers)
    PLATE = "plate"          # plain flat plate
    BOX = "box"              # rectangular block
    CYLINDER = "cylinder"    # solid cylinder
    TUBE = "tube"            # hollow cylinder
    FAN = "fan"              # axial fan body: square block, round bore, hub
    SCREW = "screw"          # shank + head
    INSERT = "insert"        # heat-set insert / bushing


class Vec3(SpecModel):
    """Bounding-box dimensions in millimetres (X = width, Y = depth, Z = height)."""

    x: float = Field(description="Width in millimetres")
    y: float = Field(description="Depth in millimetres")
    z: float = Field(description="Height in millimetres")

    def as_tuple(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)

    @property
    def longest(self) -> float:
        return max(self.x, self.y, self.z)


class BBox(SpecModel):
    """Normalised (0-1) box in source-image space: (x0, y0) top-left."""

    x0: float
    y0: float
    x1: float
    y1: float


class Part(SpecModel):
    """One printed part from the sheet's parts list."""

    id: int = Field(description="Part number as printed on the sheet, 1-based")
    name: str = Field(description="Part name, e.g. 'Rear Shell'")
    quantity: int = Field(default=1, description="How many to print")
    shape: ShapeKind = Field(description="Closest parametric proxy shape")
    size_mm: Vec3 = Field(description="Overall bounding box of this part in mm")
    color: Optional[str] = Field(
        default=None, description="Colour name from the sheet, e.g. 'Blue'"
    )
    material: Optional[str] = Field(
        default=None, description="Filament/material, e.g. 'PLA'"
    )
    wall_thickness_mm: Optional[float] = Field(
        default=None, description="Wall thickness where the sheet states one"
    )
    print_orientation: Optional[str] = Field(
        default=None, description="Orientation note, e.g. 'Open side up'"
    )
    assembly_index: Optional[int] = Field(
        default=None, description="Position in assembly order, 0-based, for exploded layout"
    )
    thumbnail_bbox: Optional[BBox] = Field(
        default=None,
        description="Where this part's thumbnail sits in the source image, normalised 0-1",
    )
    notes: Optional[str] = Field(default=None, description="Anything else worth keeping")

    @property
    def slug(self) -> str:
        safe = "".join(c if c.isalnum() else "_" for c in self.name).strip("_")
        return f"{self.id:02d}_{safe}"


class HardwareItem(SpecModel):
    """Non-printed hardware (screws, inserts, magnets, electronics)."""

    name: str
    quantity: int = 1
    spec: Optional[str] = Field(default=None, description="e.g. 'M3 x 8mm socket head'")


class PrintSettings(SpecModel):
    layer_height_mm: Optional[str] = None
    infill: Optional[str] = None
    walls: Optional[str] = None
    top_bottom_layers: Optional[str] = None


class ProjectSpec(SpecModel):
    """Everything we managed to read off the spec sheet."""

    title: str
    summary: Optional[str] = None
    overall_size_mm: Optional[Vec3] = None
    parts: List[Part] = Field(default_factory=list)
    hardware: List[HardwareItem] = Field(default_factory=list)
    assembly_steps: List[str] = Field(default_factory=list)
    print_settings: Optional[PrintSettings] = None
    source_image: Optional[str] = Field(
        default=None, description="Path to the image this was extracted from"
    )

    # -- convenience ------------------------------------------------------

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2, exclude_none=True))
        return path

    @classmethod
    def load(cls, path: str | Path) -> "ProjectSpec":
        return cls.model_validate(json.loads(Path(path).read_text()))

    def ordered_parts(self) -> List[Part]:
        """Parts in assembly order, falling back to sheet order."""
        return sorted(
            self.parts,
            key=lambda p: (p.assembly_index if p.assembly_index is not None else p.id, p.id),
        )
