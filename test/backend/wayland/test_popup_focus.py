import pytest

from libqtile.backend.x11.xkeysyms import keysyms
from test.helpers import BareConfig, Retry, window_by_name


class PopupFollowMouseFocusConfig(BareConfig):
    follow_mouse_focus = True


pytestmark = [
    pytest.mark.parametrize("test_client", ["popup"], indirect=True),
    pytest.mark.parametrize("wmanager", [PopupFollowMouseFocusConfig], indirect=True),
]


@Retry(ignore_exceptions=(AssertionError,))
def wait_for_windows(wmanager, count):
    assert len(wmanager.c.windows()) == count


@Retry(ignore_exceptions=(AssertionError,))
def assert_popup_done(client):
    client.assert_true("get_popup_done")


def assert_keypress(client, key):
    lines = client.send_read_until("get_keypress", "OK")
    assert lines
    assert lines[0] == f"key: {key}"


def keycode(wmanager, keysym):
    code = wmanager.c.eval(f"self.core.get_code_from_sym({keysym})")
    assert code != "None"
    return int(code) - 8  # evdev code


def test_grabbing_popup_holds_focus_until_click(wmanager, test_client):
    """A grabbing popup keeps focus until the user clicks another window."""
    other = test_client.clone()

    test_client.assert_ok("show win_a")
    wait_for_windows(wmanager, 1)
    other.assert_ok("show win_b")
    wait_for_windows(wmanager, 2)

    win_a = window_by_name(wmanager.c, "win_a")
    win_b = window_by_name(wmanager.c, "win_b")
    win_a.set_position_floating(50, 50)
    win_b.set_position_floating(400, 50)

    # Move onto window A and confirm it receives keyboard input.
    wmanager.backend.fake_motion(200, 200)
    assert wmanager.c.window.info()["name"] == "win_a"
    wmanager.backend.fake_key_press(keysyms["a"])
    wmanager.backend.fake_key_release(keysyms["a"])
    assert_keypress(test_client, keycode(wmanager, keysyms["a"]))
    test_client.assert_ok("clear_keypress")

    # Open a grabbing popup. Its client should still receive keys while the
    # grab is active.
    test_client.assert_ok("popup")
    wmanager.backend.fake_key_press(keysyms["b"])
    wmanager.backend.fake_key_release(keysyms["b"])
    assert_keypress(test_client, keycode(wmanager, keysyms["b"]))
    test_client.assert_ok("clear_keypress")

    # Hovering over window B must not move focus or dismiss the popup.
    wmanager.backend.fake_motion(550, 200)
    assert wmanager.c.window.info()["name"] == "win_a"
    wmanager.backend.fake_key_press(keysyms["c"])
    wmanager.backend.fake_key_release(keysyms["c"])
    assert_keypress(test_client, keycode(wmanager, keysyms["c"]))
    test_client.assert_ok("clear_keypress")
    assert_keypress(other, 0)
    test_client.assert_false("get_popup_done")

    # Clicking window B dismisses the popup and transfers keyboard focus.
    wmanager.backend.fake_button_press(1)
    wmanager.backend.fake_button_release(1)
    assert_popup_done(test_client)
    assert wmanager.c.window.info()["name"] == "win_b"
    wmanager.backend.fake_key_press(keysyms["d"])
    wmanager.backend.fake_key_release(keysyms["d"])
    assert_keypress(other, keycode(wmanager, keysyms["d"]))
    other.assert_ok("clear_keypress")

    # Window A must not receive the key.
    assert_keypress(test_client, 0)

    # Follow-mouse-focus must resume once the popup grab has gone.
    wmanager.backend.fake_motion(200, 200)
    assert wmanager.c.window.info()["name"] == "win_a"


def test_internal_focus_dismisses_xdg_popup(wmanager, test_client):
    """Focusing an internal window dismisses previous window's popup(s)."""
    test_client.assert_ok("show win_a")
    wait_for_windows(wmanager, 1)

    win_a = window_by_name(wmanager.c, "win_a")
    win_a.set_position_floating(50, 50)

    # Focus the client and open a grabbing popup.
    wmanager.backend.fake_motion(200, 200)
    assert wmanager.c.window.info()["name"] == "win_a"
    test_client.assert_ok("popup")

    # Create an internal window and mimic the Prompt widget grabbing the keyboard.
    wmanager.c.eval("self._test_internal = self.core.create_internal(0, 0, 10, 10)")
    wmanager.c.eval("self._test_internal.unhide()")
    wmanager.c.eval("self._internal_keys = []")
    wmanager.c.eval("self._test_internal.process_key_press = self._internal_keys.append")
    wmanager.c.eval("self._test_internal.focus(False)")

    # The popup grab must be dismissed rather than left active.
    assert_popup_done(test_client)

    # The internal window receives keys at the Qtile level.
    wmanager.backend.fake_key_press(keysyms["a"])
    wmanager.backend.fake_key_release(keysyms["a"])
    assert wmanager.c.eval("self._internal_keys") == f"[{keysyms['a']}]"


def test_hide_dismisses_xdg_popup(wmanager, test_client):
    """Hiding a window dismisses its popup(s)."""
    test_client.assert_ok("show win_a")
    wait_for_windows(wmanager, 1)

    win_a = window_by_name(wmanager.c, "win_a")
    win_a.set_position_floating(50, 50)

    # Focus the client and open a grabbing popup.
    wmanager.backend.fake_motion(200, 200)
    assert wmanager.c.window.info()["name"] == "win_a"
    test_client.assert_ok("popup")

    # Hiding the parent window must dismiss the popup
    wid = wmanager.c.window.info()["id"]
    wmanager.c.eval(f"self.windows_map[{wid}].hide()")
    assert_popup_done(test_client)
