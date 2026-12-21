import math

import pytest

from libqtile.backend.wayland._ffi import lib

BIG = 1 << 20  # view size large enough not to clamp


def scale_box(x, y, width, height, scale, buffer_width=BIG, buffer_height=BIG):
    box = lib.qw_util_scale_box_outward(x, y, width, height, scale, buffer_width, buffer_height)
    return box.x, box.y, box.width, box.height


def test_scale_box_outward_bar_widget():
    # A bar widget at logical x=209 with width 25 spans buffer x 313.5..351 at
    # 1.5x; the damage has to include the half-covered first pixel and run to 351.
    assert scale_box(209, 0, 25, 28, 1.5) == (313, 0, 38, 42)


@pytest.mark.parametrize("scale", [1, 2, 3])
def test_scale_box_outward_integer_scale(scale):
    assert scale_box(7, 3, 11, 5, scale) == (7 * scale, 3 * scale, 11 * scale, 5 * scale)


def test_scale_box_outward_clamps_to_buffer():
    # A 1707 logical px wide view is a 2560 px buffer at 1.5x (2560.5 truncated).
    assert scale_box(0, 0, 1707, 28, 1.5, 1707, 28) == (0, 0, 2560, 42)


@pytest.mark.parametrize("scale", [1.25, 1.5, 1.75])
def test_scale_box_outward_covers_touched_pixels(scale):
    for x in range(12):
        for width in range(1, 12):
            bx, _, bwidth, _ = scale_box(x, 0, width, 1, scale)
            # Buffer pixel p spans [p, p + 1) and is touched if it overlaps
            # [x * scale, (x + width) * scale).
            first = math.floor(x * scale)
            last = math.ceil((x + width) * scale) - 1
            assert bx <= first and bx + bwidth > last, (x, width)
