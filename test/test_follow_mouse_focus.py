import pytest

from libqtile import config
from libqtile.lazy import lazy
from test.conftest import dualmonitor
from test.test_manager import ManagerConfig


class FollowMouseFocus(ManagerConfig):
    mouse = [
        config.Click(["mod4"], "Button1"),
        config.Drag(
            ["mod4"],
            "Button3",
            lazy.window.set_position_floating(),
            start=lazy.window.get_position(),
        ),
    ]
    follow_mouse_focus = True


class FollowMouseFocusFalse(FollowMouseFocus):
    follow_mouse_focus = False


class FollowMouseFocusClickOrDragOnly(FollowMouseFocus):
    follow_mouse_focus = "click_or_drag_only"


@pytest.fixture
def follow_mouse_focus(request):
    return request.param


follow_mouse_focus_config = pytest.mark.parametrize(
    "manager, follow_mouse_focus",
    [
        (FollowMouseFocus, True),
        (FollowMouseFocusFalse, False),
        (FollowMouseFocusClickOrDragOnly, "click_or_drag_only"),
    ],
    indirect=True,
)


@follow_mouse_focus_config
def test_follow_mouse_focus(manager, follow_mouse_focus):
    manager.test_window("one")
    manager.c.window.set_position_floating(50, 50)
    manager.c.window.set_size_floating(50, 50)

    manager.test_window("two")
    manager.c.window.set_position_floating(150, 50)
    manager.c.window.set_size_floating(50, 50)

    # Last focused windows
    assert_window = manager.c.window.info()["name"]

    # Go to window one
    manager.backend.fake_motion(55, 55)
    if follow_mouse_focus is True:
        assert_window = "one"
    assert manager.c.window.info()["name"] == assert_window
    # Send fake Drag event
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(3)
    manager.backend.fake_motion(65, 65)
    manager.backend.fake_button_release(3)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_window = "one"
    assert manager.c.window.info()["name"] == assert_window

    # Go to window two
    manager.backend.fake_motion(155, 55)
    if follow_mouse_focus is True:
        assert_window = "two"
    assert manager.c.window.info()["name"] == assert_window
    # Send fake Click event
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(1)
    manager.backend.fake_button_release(1)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_window = "two"
    assert manager.c.window.info()["name"] == assert_window


@dualmonitor
@follow_mouse_focus_config
def test_follow_mouse_focus_across_screens(manager, follow_mouse_focus):
    manager.test_window("one")
    manager.c.window.set_position_floating(50, 50)
    manager.c.window.set_size_floating(50, 50)

    manager.c.to_screen(1)
    manager.test_window("two")
    manager.c.window.set_position_floating(850, 50)
    manager.c.window.set_size_floating(50, 50)

    assert manager.c.screen[0].group.info()["windows"] == ["one"]
    assert manager.c.screen[1].group.info()["windows"] == ["two"]

    # Last focused windows
    assert_window = manager.c.window.info()["name"]

    # Go to window one
    manager.backend.warp_pointer(55, 55)
    if follow_mouse_focus is True:
        assert_window = "one"
    assert manager.c.window.info()["name"] == assert_window
    # Send fake Drag event
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(3)
    manager.backend.fake_button_release(3)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_window = "one"
    assert manager.c.window.info()["name"] == assert_window

    # Go to window two
    manager.backend.warp_pointer(855, 55)
    if follow_mouse_focus is True:
        assert_window = "two"
    assert manager.c.window.info()["name"] == assert_window
    # Send fake Click event
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(1)
    manager.backend.fake_button_release(1)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_window = "two"
    assert manager.c.window.info()["name"] == assert_window


@dualmonitor
@follow_mouse_focus_config
def test_follow_mouse_focus_focus_screen(manager, follow_mouse_focus):
    """Focus the screen on pointer enter for follow mouse focus"""
    if manager.backend.name == "x11":
        pytest.skip("Not implemented for x11 yet")

    manager.test_window("one")
    manager.c.window.set_position_floating(50, 50)
    manager.c.window.set_size_floating(50, 50)
    assert manager.c.screen.info()["index"] == 0

    # Move to empty screen 1
    manager.backend.warp_pointer(805, 45)
    if follow_mouse_focus is True:
        assert manager.c.screen.info()["index"] == 1

        manager.test_window("two")
        manager.c.window.set_position_floating(850, 50)
        manager.c.window.set_size_floating(50, 50)
        assert manager.c.window.info()["name"] == "two"

        # Move back to screen 0, but outside of window one
        manager.backend.warp_pointer(45, 45)
        assert manager.c.screen.info()["index"] == 0
        assert manager.c.window.info()["name"] == "one"

    else:
        assert manager.c.screen.info()["index"] == 0


@dualmonitor
@follow_mouse_focus_config
def test_follow_mouse_focus_on_static(manager, follow_mouse_focus):
    manager.test_window("one")
    manager.c.window.static(0, 50, 50, 50, 50)

    manager.test_window("two")
    manager.c.window.static(1, 50, 50, 50, 50)

    assert manager.c.screen[0].group.info()["windows"] == []
    assert manager.c.screen[1].group.info()["windows"] == []

    # Last focused screen
    assert_screen = manager.c.screen.info()["index"]

    # Go to window two
    manager.backend.warp_pointer(855, 55)
    if follow_mouse_focus is True:
        assert_screen = 1
    assert manager.c.screen.info()["index"] == assert_screen
    # Send fake Drag event
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(3)
    manager.backend.fake_button_release(3)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_screen = 1
    assert manager.c.screen.info()["index"] == assert_screen

    # Go to window one
    manager.backend.warp_pointer(55, 55)
    if follow_mouse_focus is True:
        assert_screen = 0
    assert manager.c.screen.info()["index"] == assert_screen
    manager.backend.hold_modifier("super")
    manager.backend.fake_button_press(1)
    manager.backend.fake_button_release(1)
    manager.backend.release_modifier("super")
    if follow_mouse_focus == "click_or_drag_only":
        assert_screen = 0
    assert manager.c.screen.info()["index"] == assert_screen
