from __future__ import annotations

import math
from typing import TYPE_CHECKING

import cairocffi

from libqtile.backend.base import drawer

if TYPE_CHECKING:
    from libqtile.backend.wayland.window import Internal


class Drawer(drawer.Drawer):
    """
    A helper class for drawing and text layout.

    1. We stage drawing operations locally in memory using a cairo RecordingSurface.
    2. Then apply these operations to the windows's underlying ImageSurface.
    """

    _win: Internal

    def __init__(self, win: Internal, width: int, height: int):
        drawer.Drawer.__init__(self, win, width, height)

    def _draw(
        self,
        offsetx: int = 0,
        offsety: int = 0,
        width: int | None = None,
        height: int | None = None,
        src_x: int = 0,
        src_y: int = 0,
    ) -> None:
        if offsetx > self._win.width:
            return

        # Make sure geometry doesn't extend beyond texture
        if width is None:
            width = self.width
        if width > self._win.width - offsetx:
            width = self._win.width - offsetx
        if height is None:
            height = self.height
        if height > self._win.height - offsety:
            height = self._win.height - offsety

        scale = self._win.scale

        # Paint recorded operations to our window's underlying ImageSurface
        # Allocation could have failed or surface may have been destroyed, NULL check
        if not self._win.surface:
            return
        surface = cairocffi.Surface._from_pointer(self._win.surface, True)  # type: ignore[attr-defined]
        # Map the logical rectangle onto whole buffer pixels so that widget edges
        # never fall inside a pixel at fractional scales. Neighbouring widgets
        # round their shared edge identically, so they still tile exactly.
        x0 = math.floor(offsetx * scale + 0.5)
        y0 = math.floor(offsety * scale + 0.5)
        x1 = math.floor((offsetx + width) * scale + 0.5)
        y1 = math.floor((offsety + height) * scale + 0.5)
        if width <= 0 or height <= 0 or x1 <= x0 or y1 <= y0:
            return

        with cairocffi.Context(surface) as context:
            context.set_operator(cairocffi.OPERATOR_SOURCE)
            context.translate(x0, y0)
            # Scale the cairo surface by (approximately) its output (display) scale
            context.scale((x1 - x0) / width, (y1 - y0) / height)
            # Adjust the source surface position by src_x and src_y e.g. if we want
            # to render part of the surface in a different position
            context.set_source_surface(self.surface, -src_x, -src_y)
            context.rectangle(0, 0, width, height)
            context.fill()

        self._win.set_buffer_with_damage(offsetx, offsety, width, height)
