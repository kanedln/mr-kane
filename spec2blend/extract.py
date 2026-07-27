"""Read a 3D-printing spec sheet image into a :class:`ProjectSpec`.

Uses the Claude API's vision + structured outputs, so the model fills in the
pydantic schema directly instead of returning prose we then have to parse.

The output is a *first draft*. Sheets state overall dimensions and a parts
list, but rarely a per-part bounding box, so some sizes are the model's
estimate from the drawings. That is exactly why the pipeline stops here and
writes JSON: read it, fix the numbers you care about, then build.
"""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path
from typing import Optional

import anthropic

from .schema import ProjectSpec

DEFAULT_MODEL = "claude-opus-5"

# Claude's high-resolution vision tops out here; anything larger just costs
# more image tokens for no extra detail.
MAX_IMAGE_EDGE = 2576

MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

SYSTEM_PROMPT = """\
You are a mechanical-design assistant that reads 3D-printing project sheets \
(the poster-style documents that show renders, dimensions, a parts list, an \
exploded view and assembly steps) and converts them into structured data for a \
CAD pipeline.

Rules:

1. Read numbers off the sheet wherever they are printed. Overall dimensions, \
fan sizes, screw specs, wall thickness and print settings are usually stated \
explicitly -- use those exact values, do not round them.

2. For per-part `size_mm`, the sheet usually does NOT state a bounding box per \
part. Estimate each one from the dimensioned views and the exploded diagram, \
scaling against the stated overall dimensions. Be consistent: the parts must \
plausibly fit together inside the overall envelope. `size_mm` is the part's \
own bounding box, in millimetres, in its natural upright orientation \
(x = width, y = depth, z = height).

3. `shape` must be the enum member whose silhouette is closest to the pictured \
part. These are deliberately crude proxies -- pick the nearest one rather than \
forcing an exact match. A hollow body or enclosure is `shell`; a bezel or trim \
ring is `ring`; a fan grill with spiral bars is `spiral_grill` and one with \
concentric rings plus spokes is `radial_grill`; organic lumps such as hands, \
feet or limbs are `blob`; a flat part with a large central opening and mounting \
holes is `frame`; a flat cover with vents is `panel`.

4. `assembly_index` should follow the assembly instructions, 0-based, so an \
exploded view can be laid out in the order the parts go together.

5. `thumbnail_bbox` is where that part's small product photo sits in the parts \
list, as fractions of the image width and height (0-1), with (x0, y0) at the \
top-left. Give this only for parts that have their own thumbnail, and keep the \
box tight around the part.

6. Record every non-printed item (fan, screws, inserts, magnets, cables) under \
`hardware`, not `parts`. `parts` is only things that get printed.

7. If a value genuinely is not on the sheet and cannot be estimated, leave the \
field null rather than inventing it. Never leave `size_mm` null -- an estimate \
is required there.
"""

USER_PROMPT = """\
Convert this 3D-printing spec sheet into the structured project schema.

Work through it in this order: overall dimensions and specifications first, \
then the parts list, then the exploded/section views to estimate each part's \
size and shape, then the assembly steps, hardware and print settings.
"""


class ExtractionRefused(RuntimeError):
    """Claude's safety classifiers declined the request."""


def encode_image(path: Path) -> tuple[str, str]:
    """Return (base64 data, media type), downscaling oversized images."""
    suffix = path.suffix.lower()
    media_type = MEDIA_TYPES.get(suffix)
    if media_type is None:
        raise ValueError(
            f"Unsupported image type {suffix!r}. Use one of: {', '.join(sorted(MEDIA_TYPES))}"
        )

    raw = path.read_bytes()

    try:
        from PIL import Image  # optional dependency
    except ImportError:
        return base64.standard_b64encode(raw).decode("utf-8"), media_type

    with Image.open(io.BytesIO(raw)) as img:
        if max(img.size) <= MAX_IMAGE_EDGE:
            return base64.standard_b64encode(raw).decode("utf-8"), media_type
        scale = MAX_IMAGE_EDGE / max(img.size)
        resized = img.convert("RGB").resize(
            (round(img.width * scale), round(img.height * scale)), Image.LANCZOS
        )
        buffer = io.BytesIO()
        resized.save(buffer, format="PNG")
        return base64.standard_b64encode(buffer.getvalue()).decode("utf-8"), "image/png"


def extract(
    image_path: str | Path,
    model: str = DEFAULT_MODEL,
    client: Optional["anthropic.Anthropic"] = None,
    max_tokens: int = 16000,
    extra_instructions: Optional[str] = None,
) -> ProjectSpec:
    """Read `image_path` and return a populated :class:`ProjectSpec`."""
    image_path = Path(image_path)
    if not image_path.is_file():
        raise FileNotFoundError(image_path)

    data, media_type = encode_image(image_path)
    # A bare client resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or an
    # `ant auth login` profile -- don't demand an env var that may not be how
    # this machine is set up.
    client = client or anthropic.Anthropic()

    prompt = USER_PROMPT
    if extra_instructions:
        prompt += f"\n\nAdditional instructions from the user:\n{extra_instructions}\n"

    response = client.messages.parse(
        model=model,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": data,
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        output_format=ProjectSpec,
    )

    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) if details else None
        raise ExtractionRefused(
            f"Claude declined to process this image (category: {category or 'unspecified'})."
        )
    if response.stop_reason == "max_tokens":
        raise RuntimeError(
            "Ran out of output tokens before the spec was complete. "
            "Retry with a larger --max-tokens."
        )

    spec = response.parsed_output
    if spec is None:
        raise RuntimeError("Model response did not parse into a ProjectSpec.")

    spec.source_image = str(image_path)
    return spec


def api_key_present() -> bool:
    """Cheap pre-flight so the CLI can fail before encoding a 5MB image."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    config_dir = Path(os.environ.get("ANTHROPIC_CONFIG_DIR", Path.home() / ".config" / "anthropic"))
    return (config_dir / "credentials").is_dir()
