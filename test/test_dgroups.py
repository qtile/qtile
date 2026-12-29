import time

import pytest

import libqtile
from test.helpers import Retry, window_command


class DGroupsConfig(libqtile.confreader.Config):
    auto_fullscreen = True
    groups = [libqtile.config.Group("a"), libqtile.config.Group("b")]
    layouts = [libqtile.layout.MonadTall()]
    floating_layout = libqtile.resources.default_config.floating_layout
    keys = []
    mouse = []
    screens = []


class DGroupsSpawnConfig(DGroupsConfig):
    groups = [
        libqtile.config.Group("a"),
        libqtile.config.Group("b", spawn=[window_command("spawned")]),
    ]


class DGroupsLayoutOptsConfig(DGroupsConfig):
    groups = [
        libqtile.config.Group(
            "a",
            layout="monadtall",
            layout_opts={"align": libqtile.layout.MonadTall._right},
        ),
        libqtile.config.Group(
            "b",
            layout="monadtall",
            layout_opts={"align": lambda lo: setattr(lo, "align", lo._right)},
        ),
        libqtile.config.Group("c", layout="monadtall"),
    ]


dgroups_config = pytest.mark.parametrize("manager", [DGroupsConfig], indirect=True)
dgroups_spawn_config = pytest.mark.parametrize("manager", [DGroupsSpawnConfig], indirect=True)
dgroups_layout_opts_config = pytest.mark.parametrize(
    "manager", [DGroupsLayoutOptsConfig], indirect=True
)


@dgroups_config
def test_dgroup_persist(manager):
    # create dgroup
    gname = "c"
    manager.c.addgroup(gname, persist=True)

    # switch to dgroup
    manager.c.group[gname].toscreen()

    # start window
    one = manager.test_window("test1")

    # close window
    manager.kill_window(one)

    # an empty group is destroyed after 1 s, unless it persists
    time.sleep(1.2)

    # check if dgroup still exists
    assert len(manager.c.get_groups()) == 3


@dgroups_config
def test_dgroup_nonpersist(manager):
    # create dgroup
    gname = "c"
    manager.c.addgroup(gname)

    # switch to dgroup
    manager.c.group[gname].toscreen()

    # start window
    one = manager.test_window("test1")

    # close window
    manager.kill_window(one)

    # an empty group is destroyed after 1 s
    @Retry(ignore_exceptions=(RuntimeError,))
    def assert_destroyed():
        if len(manager.c.get_groups()) != 2:
            raise RuntimeError("group still exists")

    assert_destroyed()


@dgroups_spawn_config
def test_dgroup_spawn_in_group(manager, backend_name):
    if backend_name == "wayland":
        pytest.skip("TODO: X11 only for now.")

    manager.wait_for_window("spawned")
    assert not manager.c.group["a"].info()["windows"]
    assert manager.c.group["b"].info()["windows"]


@dgroups_layout_opts_config
@pytest.mark.parametrize(
    "group,expected_x",
    [
        ("a", 0),  # layout_opts value applied: stack on the left
        ("b", 0),  # layout_opts callable applied
        ("c", None),  # no layout_opts: default (main pane on the left)
    ],
)
def test_static_group_layout_opts(manager, group, expected_x):
    manager.c.group[group].toscreen()
    manager.test_window("one")
    manager.test_window("two")
    x = manager.c.window.info()["x"]
    if expected_x is None:
        assert x != 0
    else:
        assert x == expected_x
