import math
from copy import copy
from unittest.mock import Mock

import cairocffi
import pytest

from libqtile import images
from libqtile.backend.wayland.drawer import Drawer
from test.test_images import SVGS, png_img_24, rgba_pixel_data  # noqa: F401


class FakeDrawer(Drawer):
    def __init__(self, image_surface, output_scale, monkeypatch):
        self._image_surface = image_surface
        win = Mock()
        win.scale = output_scale
        win.width = image_surface.get_width()
        win.height = image_surface.get_height()
        sentinel = object()
        win.surface = sentinel
        self._win = win
        self._width = image_surface.get_width()
        self._height = image_surface.get_height()
        self._reset_surface()

        real_from_pointer = cairocffi.Surface._from_pointer

        def fake_from_pointer(ptr, incref=False):
            if ptr is sentinel:
                return image_surface
            return real_from_pointer(ptr, incref)

        monkeypatch.setattr(cairocffi.Surface, "_from_pointer", staticmethod(fake_from_pointer))


@pytest.fixture(scope="function")
def svg_img():
    return images.Img.from_path(SVGS[0])


@pytest.fixture
def drawer(monkeypatch):
    image_surface = cairocffi.ImageSurface(cairocffi.FORMAT_ARGB32, 24, 24)
    d = FakeDrawer(image_surface, 1.5, monkeypatch)
    return d, image_surface


# Lets assume icon size is 16 x 16 and output scale factor is 1.5. Therefore we
# want to draw the icon at 24 x 24 (16 x 1.5 = 24). if our icon has been scaled
# correctly, it will exactly match the original image
def test_hidpi_svg_scaling(svg_img, drawer):
    assert svg_img.width == 24
    assert svg_img.height == 24
    # Snapshot svg_img before any scaling
    img0 = copy(svg_img)
    # Set icon image size
    svg_img.resize(height=16)
    d, image_surface = drawer
    d.draw_image(svg_img)
    d._draw()
    assert bytes(img0.surface.get_data()) == bytes(image_surface.get_data())


def test_hidpi_png_scaling(png_img_24, drawer):  # noqa:F811
    assert png_img_24.width == 24
    assert png_img_24.height == 24
    img0 = copy(png_img_24)
    png_img_24.resize(height=16)
    d, image_surface = drawer
    d.draw_image(png_img_24)
    d._draw()
    assert bytes(img0.surface.get_data()) == bytes(image_surface.get_data())


def test_hidpi_pixel_data_scaling(rgba_pixel_data, drawer):  # noqa:F811
    img = images.Img.from_data(rgba_pixel_data, cairocffi.FORMAT_ARGB32, 24, 24)
    assert img.width == 24
    assert img.height == 24
    img0 = copy(img)
    img.resize(height=16)
    d, image_surface = drawer
    d.draw_image(img)
    d._draw()
    assert bytes(img0.surface.get_data()) == bytes(image_surface.get_data())


def test_hidpi_img_paint_mask(svg_img, drawer):
    assert svg_img.width == 24
    assert svg_img.height == 24
    # Snapshot svg_img before any scaling
    img0 = copy(svg_img)
    red_img0 = img0.paint_mask("#ff0000")
    # Set icon image size
    svg_img.resize(height=16)
    svg_img.paint_mask("#ff0000")
    d, image_surface = drawer
    d.draw_image(svg_img)
    d._draw()
    assert bytes(red_img0.surface.get_data()) == bytes(image_surface.get_data())


def test_hidpi_img_paste(svg_img, rgba_pixel_data, drawer):  # noqa:F811
    assert svg_img.width == 24
    assert svg_img.height == 24
    overlay = images.Img.from_data(rgba_pixel_data, cairocffi.FORMAT_ARGB32, 24, 24)
    assert overlay.width == 24
    assert overlay.height == 24

    expected_result = bytearray(svg_img.surface.get_data())
    overlay_data = bytes(overlay.surface.get_data())
    for i in range(0, len(overlay_data), 4):
        if overlay_data[i + 3] != 0:
            expected_result[i : i + 4] = overlay_data[i : i + 4]

    svg_img.resize(height=16)
    overlay.resize(height=16)
    svg_img.paste(overlay)
    d, image_surface = drawer
    d.draw_image(svg_img)
    d._draw()
    assert bytes(image_surface.get_data()) == expected_result


def test_draw_image_does_not_mutate_resources(svg_img, rgba_pixel_data, drawer):  # noqa:F811
    overlay = images.Img.from_data(rgba_pixel_data, cairocffi.FORMAT_ARGB32, 24, 24)
    svg_img.paste(overlay)

    original_resource_width = svg_img._resources[0].width
    original_resource_height = svg_img._resources[0].height

    d, image_surface = drawer
    d.draw_image(svg_img)

    # draw_image should not mutate the original's resources
    assert svg_img._resources[0].width == original_resource_width
    assert svg_img._resources[0].height == original_resource_height


@pytest.mark.parametrize("output_scale", [1, 1.5, 1.25, 2])
def test_adjacent_draws_tile_whole_pixels(output_scale, monkeypatch):
    """Two opaque widgets meeting at an odd logical x leave no partly covered pixel."""
    width, height, split = 21, 5, 7  # logical sizes; 7 * 1.5 = 10.5 falls inside a pixel
    buf_width = int(width * output_scale)
    buf_height = int(height * output_scale)
    image_surface = cairocffi.ImageSurface(cairocffi.FORMAT_ARGB32, buf_width, buf_height)
    d = FakeDrawer(image_surface, output_scale, monkeypatch)
    d._win.width = width
    d._win.height = height
    d.width = width
    d.height = height

    d.clear("#ff0000")
    d._draw(offsetx=0, width=split)
    d.clear("#0000ff")
    d._draw(offsetx=split, width=width - split)

    image_surface.flush()
    data = image_surface.get_data()
    stride = image_surface.get_stride()
    edge = math.floor(split * output_scale + 0.5)
    for y in range(buf_height):
        for x in range(buf_width):
            b, g, r, a = data[y * stride + 4 * x : y * stride + 4 * x + 4]
            assert a == 255, f"pixel ({x}, {y}) is partly transparent"
            expected = (255, 0, 0) if x < edge else (0, 0, 255)
            assert (r, g, b) == expected, f"pixel ({x}, {y}) mixes both widgets"
