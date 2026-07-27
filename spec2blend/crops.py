"""Cut each part's thumbnail out of the source sheet.

The crops are dropped into the .blend as image empties next to the matching
proxy, so you have the actual pictured part on screen while you model over the
placeholder. Needs Pillow; without it the pipeline just skips this step.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from .schema import ProjectSpec


def available() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def write_crops(
    spec: ProjectSpec,
    image_path: str | Path,
    out_dir: str | Path,
    padding: float = 0.01,
) -> List[Path]:
    """Write one `<part-slug>.png` per part that has a thumbnail box."""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Pillow is required for thumbnail crops: pip install pillow") from exc

    image_path = Path(image_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    written: List[Path] = []
    with Image.open(image_path) as img:
        img = img.convert("RGBA")
        width, height = img.size

        for part in spec.parts:
            box = part.thumbnail_bbox
            if box is None:
                continue

            # Normalised coordinates, clamped and padded a little so the crop
            # isn't shaved tight against the part.
            x0 = max(0.0, min(box.x0, box.x1) - padding)
            y0 = max(0.0, min(box.y0, box.y1) - padding)
            x1 = min(1.0, max(box.x0, box.x1) + padding)
            y1 = min(1.0, max(box.y0, box.y1) + padding)
            if x1 - x0 < 1e-3 or y1 - y0 < 1e-3:
                continue

            crop = img.crop(
                (round(x0 * width), round(y0 * height), round(x1 * width), round(y1 * height))
            )
            path = out_dir / f"{part.slug}.png"
            crop.save(path)
            written.append(path)

    return written
