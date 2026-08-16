import runpy
from pathlib import Path

import pytest

from libqtile import config, confreader, utils
from libqtile.bar import Bar
from libqtile.config import Output, Screen, ScreenRect
from libqtile.widget import TextBox

configs_dir = Path(__file__).resolve().parent / "configs"


def load_config(name):
    f = confreader.Config(configs_dir / name)
    f.load()
    return f


def test_validate():
    # bad key
    f = load_config("basic.py")
    f.keys[0].key = "nonexistent"
    with pytest.raises(confreader.ConfigError):
        f.validate()

    # bad modifier
    f = load_config("basic.py")
    f.keys[0].modifiers = ["nonexistent"]
    with pytest.raises(confreader.ConfigError):
        f.validate()


def test_basic():
    f = load_config("basic.py")
    assert f.keys


def test_syntaxerr():
    with pytest.raises(SyntaxError):
        load_config("syntaxerr.py")


def test_falls_back():
    f = load_config("basic.py")
    # We just care that it has a default, we don't actually care what the
    # default is; don't assert anything at all about the default in case
    # someone changes it down the road.
    assert hasattr(f, "follow_mouse_focus")


def test_reload_config_with_local_submodule(tmp_path):
    config_file = tmp_path / "config.py"
    helper_file = tmp_path / "helper.py"
    child_file = tmp_path / "child.py"
    entrypoint = tmp_path / "entrypoint.py"
    config_file.write_text("from helper import get_value\nwmname = get_value()\n")
    helper_file.write_text("import child\ndef get_value():\n    return child.VALUE\n")
    child_file.write_text("VALUE = 'before'\n")
    entrypoint.write_text(
        f"""
import importlib
import os
import sys
import time

sys.path.insert(0, {str(tmp_path)!r})
from libqtile import confreader

config = confreader.Config({str(config_file)!r})
config.load()
assert config.wmname == "before"

with open({str(child_file)!r}, "w") as child:
    child.write("VALUE = 'after'\\n")
now = time.time() + 2
os.utime({str(child_file)!r}, (now, now))
importlib.invalidate_caches()
config.load()
assert config.wmname == "after"
"""
    )

    runpy.run_path(str(entrypoint), run_name="__main__")


def cmd(x):
    return None


def test_ezkey():
    key = config.EzKey("M-A-S-a", cmd, cmd)
    modkey, altkey = (config.EzConfig.modifier_keys[i] for i in "MA")
    assert key.modifiers == [modkey, altkey, "shift"]
    assert key.key == "a"
    assert key.commands == (cmd, cmd)

    key = config.EzKey("M-<Tab>", cmd)
    assert key.modifiers == [modkey]
    assert key.key == "Tab"
    assert key.commands == (cmd,)

    with pytest.raises(utils.QtileError):
        config.EzKey("M--", cmd)

    with pytest.raises(utils.QtileError):
        config.EzKey("Z-Z-z", cmd)

    with pytest.raises(utils.QtileError):
        config.EzKey("asdf", cmd)

    with pytest.raises(utils.QtileError):
        config.EzKey("M-a-A", cmd)


def test_ezclick_ezdrag():
    btn = config.EzClick("M-1", cmd)
    assert btn.button == "Button1"
    assert btn.modifiers == [config.EzClick.modifier_keys["M"]]

    btn = config.EzDrag("A-2", cmd)
    assert btn.button == "Button2"
    assert btn.modifiers == [config.EzClick.modifier_keys["A"]]


def test_screen_underbar_methods():
    one = config.Screen(x=10, y=10, width=10, height=10)
    two = config.Screen(x=20, y=20, width=20, height=20)

    assert hash(one) != hash(two)
    assert hash(one) == hash(one)
    assert one != two
    assert one == one


def test_screen_serial_ordering_the_order(manager_nospawn, minimal_conf_noscreen, monkeypatch):
    # no serial numbers in config is ordered in config order
    minimal_conf_noscreen.screens = [Screen(), Screen()]

    def the_order(self) -> list[Output]:
        return [
            Output(None, None, None, "a", ScreenRect(0, 0, 800, 600)),
            Output(None, None, None, "b", ScreenRect(800, 0, 800, 600)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", the_order
    )
    manager_nospawn.start(minimal_conf_noscreen)
    assert manager_nospawn.c.screen[0].info()["serial"] == "a"
    assert manager_nospawn.c.screen[1].info()["serial"] == "b"


def make_screen(text: str = "") -> Screen:
    screen = Screen(top=Bar([TextBox(text)], 10))
    return screen


def test_generate_screens_too_few(manager_nospawn, minimal_conf_noscreen, monkeypatch):
    # generate_screens returns fewer screens than outputs; extra outputs should
    # get default Screen() objects
    def gen_screens(outputs: list[Output]) -> list[Screen]:
        # Only return one screen even though there are two outputs
        return [make_screen(text="first")]

    minimal_conf_noscreen.generate_screens = staticmethod(gen_screens)

    def two_outputs(self) -> list[Output]:
        return [
            Output("DP-1", None, None, "serial_a", ScreenRect(0, 0, 800, 600)),
            Output("DP-2", None, None, "serial_b", ScreenRect(800, 0, 800, 600)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", two_outputs
    )
    manager_nospawn.start(minimal_conf_noscreen)

    # First screen should use the generated screen config
    assert manager_nospawn.c.screen[0].bar["top"].widget["textbox"].get() == "first"
    assert manager_nospawn.c.screen[0].info()["serial"] == "serial_a"

    # Second screen should be a default Screen (auto-created, no custom bar)
    assert manager_nospawn.c.screen[1].info()["serial"] == "serial_b"
    # Verify both screens exist
    assert len(manager_nospawn.c.get_screens()) == 2


def test_generate_screens_too_many(manager_nospawn, minimal_conf_noscreen, monkeypatch):
    # generate_screens returns more screens than outputs; extra screens should
    # be ignored
    def gen_screens(outputs: list[Output]) -> list[Screen]:
        # Return three screens even though there's only one output
        return [
            make_screen(text="first"),
            make_screen(text="second"),
            make_screen(text="third"),
        ]

    minimal_conf_noscreen.generate_screens = staticmethod(gen_screens)

    def one_output(self) -> list[Output]:
        return [
            Output("DP-1", None, None, "serial_a", ScreenRect(0, 0, 800, 600)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", one_output
    )
    manager_nospawn.start(minimal_conf_noscreen)

    # Only one screen should exist (matching the single output)
    assert len(manager_nospawn.c.get_screens()) == 1
    assert manager_nospawn.c.screen[0].bar["top"].widget["textbox"].get() == "first"
    assert manager_nospawn.c.screen[0].info()["serial"] == "serial_a"


def test_generate_screens_serial_matching(manager_nospawn, minimal_conf_noscreen, monkeypatch):
    # generate_screens can inspect output serial numbers and return screens
    # in a specific order based on them
    def gen_screens(outputs: list[Output]) -> list[Screen]:
        screens = []
        for output in outputs:
            if output.serial == "monitor_left":
                screens.append(make_screen(text="left_config"))
            elif output.serial == "monitor_right":
                screens.append(make_screen(text="right_config"))
            else:
                screens.append(Screen())
        return screens

    minimal_conf_noscreen.generate_screens = staticmethod(gen_screens)

    def two_outputs(self) -> list[Output]:
        return [
            Output("DP-1", None, None, "monitor_left", ScreenRect(0, 0, 800, 600)),
            Output("DP-2", None, None, "monitor_right", ScreenRect(800, 0, 800, 600)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", two_outputs
    )
    manager_nospawn.start(minimal_conf_noscreen)

    # Verify screens got the correct config based on their serial number
    assert manager_nospawn.c.screen[0].bar["top"].widget["textbox"].get() == "left_config"
    assert manager_nospawn.c.screen[0].info()["serial"] == "monitor_left"
    assert manager_nospawn.c.screen[1].bar["top"].widget["textbox"].get() == "right_config"
    assert manager_nospawn.c.screen[1].info()["serial"] == "monitor_right"


def test_generate_screens_reuses_existing_screens(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    # When screens are reconfigured, and generate_screens returns a new Screen
    # object for an existing output, the existing Screen object must be reused
    # (with the new configuration adopted onto it)
    minimal_conf_noscreen.generate_screens = staticmethod(
        lambda outputs: [make_screen(text=o.port) for o in outputs]
    )

    def two_outputs(self) -> list[Output]:
        # DP-1 is always present; the second output can be swapped from the test
        second = getattr(self, "second_port", "DP-2")
        return [
            Output("DP-1", None, None, None, ScreenRect(0, 0, 800, 600)),
            Output(second, None, None, None, ScreenRect(800, 0, 800, 600)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", two_outputs
    )
    manager_nospawn.start(minimal_conf_noscreen)

    assert manager_nospawn.c.screen[0].info()["port"] == "DP-1"
    assert manager_nospawn.c.screen[1].info()["port"] == "DP-2"
    assert manager_nospawn.c.screen.info()["index"] == 0

    screen_0_id_before = manager_nospawn.c.eval("id(self.screens[0])")
    screen_1_id_before = manager_nospawn.c.eval("id(self.screens[1])")
    current_screen_id_before = manager_nospawn.c.eval("id(self.current_screen)")

    # Swap DP-2 for DP-3, then reconfigure
    manager_nospawn.c.eval("setattr(self.core, 'second_port', 'DP-3')")
    manager_nospawn.c.reconfigure_screens()

    assert manager_nospawn.c.screen[0].info()["port"] == "DP-1"
    assert manager_nospawn.c.screen[1].info()["port"] == "DP-3"

    screen_0_id_after = manager_nospawn.c.eval("id(self.screens[0])")
    screen_1_id_after = manager_nospawn.c.eval("id(self.screens[1])")
    assert screen_0_id_after == screen_0_id_before  # DP-1 reused
    assert screen_1_id_after != screen_1_id_before  # DP-2 -> DP-3, new Screen

    # Groups must reference live Screen objects
    assert manager_nospawn.c.eval("all(s.group.screen is s for s in self.screens)") == "True"

    # current_screen object hasn't changed
    assert manager_nospawn.c.eval("id(self.current_screen)") == current_screen_id_before

    # Replaced screens' bars must have been finalized: one bar window per
    # remaining screen, no leaks from reconfigure
    assert len(manager_nospawn.c.internal_windows()) == 2


def test_reconfigure_screens_recovers_after_current_screen_is_removed(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    minimal_conf_noscreen.groups = [config.Group("1"), config.Group("2"), config.Group("3")]
    minimal_conf_noscreen.generate_screens = staticmethod(
        lambda outputs: [Screen() for _ in outputs]
    )

    def outputs(self) -> list[Output]:
        if getattr(self, "one_output", False):
            return [Output("HEADLESS-2", None, None, None, ScreenRect(0, 0, 1280, 720))]
        return [
            Output("HEADLESS-2", None, None, None, ScreenRect(0, 0, 1280, 720)),
            Output("HEADLESS-1", None, None, None, ScreenRect(1280, 0, 1280, 720)),
        ]

    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info", outputs
    )
    manager_nospawn.start(minimal_conf_noscreen)
    manager_nospawn.c.eval("self.focus_screen(1)")

    # Remove the focused output, then move a group while the stale screen is
    # still referenced. The next reconfiguration must recover that reference.
    manager_nospawn.c.eval("setattr(self.core, 'one_output', True)")
    manager_nospawn.c.reconfigure_screens()
    manager_nospawn.c.eval("self.groups_map['3'].toscreen()")

    # Restoring the output should create a valid current screen and keep the
    # moved group attached to one of the live screens.
    manager_nospawn.c.eval("setattr(self.core, 'one_output', False)")
    manager_nospawn.c.reconfigure_screens()

    assert (
        manager_nospawn.c.eval(
            "self.current_screen is self.screens[0] or self.current_screen is self.screens[1]"
        )
        == "True"
    )
    assert (
        manager_nospawn.c.eval(
            "self.groups_map['3'].screen is self.screens[0] or self.groups_map['3'].screen is self.screens[1]"
        )
        == "True"
    )
    assert manager_nospawn.c.eval("self.screens[0].group is not self.screens[1].group") == "True"


def _two_outputs(self) -> list[Output]:
    # Tests set self.core.outputs to "both", "second" or "none" to simulate
    # monitors being unplugged.
    first = Output("HEADLESS-2", None, None, None, ScreenRect(0, 0, 1280, 720))
    second = Output("HEADLESS-1", None, None, None, ScreenRect(1280, 0, 1280, 720))
    return {"both": [first, second], "second": [second], "none": []}[
        getattr(self, "outputs", "both")
    ]


def test_reconfigure_screens_keeps_focus_on_recreated_screen(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    # Without screens or generate_screens, every reconfigure creates new
    # Screen objects. Focus must stay on the screen for the same output.
    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info",
        _two_outputs,
    )
    manager_nospawn.start(minimal_conf_noscreen)
    manager_nospawn.c.eval("self.focus_screen(1)")

    manager_nospawn.c.reconfigure_screens()

    assert manager_nospawn.c.eval("self.current_screen.index") == "1"


def test_reconfigure_screens_hides_group_of_removed_static_screen(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    minimal_conf_noscreen.groups = [config.Group("1"), config.Group("2"), config.Group("3")]
    minimal_conf_noscreen.screens = [Screen(), Screen()]
    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info",
        _two_outputs,
    )
    manager_nospawn.start(minimal_conf_noscreen)

    # Unplug the first monitor. The stale Screen still compares equal to the
    # live one (same output), so its group must be hidden by identity.
    manager_nospawn.c.eval("setattr(self.core, 'outputs', 'second')")
    manager_nospawn.c.reconfigure_screens()

    assert manager_nospawn.c.eval("[g.name for g in self.groups if g.screen]") == "['1']"


def test_reconfigure_screens_recovers_after_all_outputs_removed(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    minimal_conf_noscreen.groups = [config.Group("1"), config.Group("2"), config.Group("3")]
    minimal_conf_noscreen.generate_screens = staticmethod(
        lambda outputs: [Screen() for _ in outputs]
    )
    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info",
        _two_outputs,
    )
    manager_nospawn.start(minimal_conf_noscreen)

    # e.g. closing the lid with the dock unplugged, then plugging back in.
    manager_nospawn.c.eval("setattr(self.core, 'outputs', 'none')")
    manager_nospawn.c.reconfigure_screens()
    # Key bindings and new windows still need a current group while no output
    # is connected.
    assert manager_nospawn.c.eval("self.current_group.name") == "1"
    manager_nospawn.c.eval("setattr(self.core, 'outputs', 'both')")
    manager_nospawn.c.reconfigure_screens()

    assert (
        manager_nospawn.c.eval("all(getattr(s, 'group', None) for s in self.screens)") == "True"
    )
    assert manager_nospawn.c.eval("self.screens[0].group is not self.screens[1].group") == "True"


def test_reconfigure_screens_fires_hooks_when_focus_moves(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    minimal_conf_noscreen.generate_screens = staticmethod(
        lambda outputs: [Screen() for _ in outputs]
    )
    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info",
        _two_outputs,
    )
    manager_nospawn.start(minimal_conf_noscreen)
    manager_nospawn.c.eval(
        "from libqtile import hook; self.screen_changes = []; "
        "hook.subscribe.current_screen_change(lambda q=self: q.screen_changes.append(1))"
    )

    # Screen 0 (HEADLESS-2) is focused. Unplugging it moves focus to the
    # remaining monitor.
    manager_nospawn.c.eval("setattr(self.core, 'outputs', 'second')")
    manager_nospawn.c.reconfigure_screens()

    assert manager_nospawn.c.eval("len(self.screen_changes)") == "1"


def test_reconfigure_screens_keeps_group_on_unconfigured_output(
    manager_nospawn, minimal_conf_noscreen, monkeypatch
):
    # One configured screen (as in the default config) and two monitors: the
    # second monitor's Screen must survive a reconfigure, or its group is
    # treated as stale and its windows are hidden.
    minimal_conf_noscreen.groups = [config.Group("1"), config.Group("2"), config.Group("3")]
    minimal_conf_noscreen.screens = [Screen()]
    monkeypatch.setattr(
        f"libqtile.backend.{manager_nospawn.backend.name}.core.Core.get_output_info",
        _two_outputs,
    )
    manager_nospawn.start(minimal_conf_noscreen)
    manager_nospawn.c.eval("self.focus_screen(1)")
    proc = manager_nospawn.test_window("one")

    manager_nospawn.c.reconfigure_screens()

    assert manager_nospawn.c.eval("self.current_screen.index") == "1"
    assert manager_nospawn.c.eval("self.screens[1].group.screen is self.screens[1]") == "True"
    assert (
        manager_nospawn.c.eval("self.windows_map[self.current_window.wid].is_visible()") == "True"
    )
    manager_nospawn.kill_window(proc)
