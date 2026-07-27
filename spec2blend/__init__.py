"""spec2blend -- turn a 3D-printing spec sheet image into a Blender project.

Pipeline::

    image  --(vision)-->  spec.json  --(bpy)-->  project.blend [+ STLs]

The middle step is a plain, hand-editable JSON document (:mod:`spec2blend.schema`),
so you can correct the machine's reading of the sheet before any geometry exists.
"""

__version__ = "0.1.0"

__all__ = ["schema", "extract", "runner", "crops", "colors"]
