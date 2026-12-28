# Copyright (c) 2018 Sean Vig
#
# This file contains code copied or adapted from pywlroots,
# which is licensed under the MIT License.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights to
# use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
# of the Software, and to permit persons to whom the Software is furnished to do
# so, subject to the following conditions:
#
# - Redistributions of source code must retain the above copyright notice, this
#   list of conditions and the following disclaimers.
#
# - Redistributions in binary form must reproduce the above copyright notice,
#   this list of conditions and the following disclaimers in the documentation
#   and/or other materials provided with the distribution.
#
# - Neither the names of the developers nor the names of its contributors may be
#   used to endorse or promote products derived from this Software without
#   specific prior written permission.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# CONTRIBUTORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
#
# Modifications Copyright (c) 2025 The Qtile Project
#
# Licensed under the MIT License.
# See the LICENSE file in the root of this repository for details.

import asyncio
import contextlib
import functools
import logging
import operator
import os
import signal
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from libqtile import config, hook, utils
from libqtile.backend import base
from libqtile.backend.wayland import inputs
from libqtile.backend.wayland.idle_inhibit import IdleInhibitorManager
from libqtile.backend.wayland.idle_notify import IdleNotifier
from libqtile.backend.wayland.window import Base, Internal, Static, Window, resolve_animation
from libqtile.command.base import allow_when_locked, expose_command
from libqtile.config import Output, Screen, ScreenRect
from libqtile.group import _Group
from libqtile.images import Img
from libqtile.log_utils import logger
from libqtile.utils import ColorType, reap_zombies, rgb

try:
    from libqtile.backend.wayland._ffi import ffi, lib

except ModuleNotFoundError:
    print("Warning: Wayland backend not built. Backend will not run.")

    from libqtile.backend.wayland.ffi_stub import ffi, lib


def translate_masks(modifiers: list[str]) -> int:
    """
    Translate a modifier mask specified as a list of strings into an or-ed
    bit representation.
    """
    masks = []
    assert ffi is not None
    assert lib is not None
    for i in modifiers:
        code = int(lib.qw_util_get_modifier_code(i.lower().encode()))
        if code == -1:
            raise utils.QtileError(f"unknown modifier: {i}")
        masks.append(code)
    if masks:
        return functools.reduce(operator.or_, masks)
    else:
        return 0


@ffi.def_extern()
def log_cb(importance: int, formatted_str: ffi.CData) -> None:
    """Callback that logs the string at the given level"""
    log_str = ffi.string(formatted_str).decode()
    if importance == lib.WLR_ERROR:
        logger.error(log_str)
    elif importance == lib.WLR_INFO:
        logger.info(log_str)
    elif importance == lib.WLR_DEBUG:
        logger.debug(log_str)


@ffi.def_extern()
def keyboard_key_cb(keysym: int, mask: int, userdata: ffi.CData) -> int:
    core = ffi.from_handle(userdata)
    if core.handle_keyboard_key(keysym, mask):
        return 1
    return 0


@ffi.def_extern()
def manage_view_cb(view: ffi.CData, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_manage_view(view)


@ffi.def_extern()
def unmanage_view_cb(view: ffi.CData, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_unmanage_view(view)


@ffi.def_extern()
def cursor_button_cb(
    button: int,
    mask: int,
    pressed: bool,
    grabbed: bool,
    x: int,
    y: int,
    wid: int,
    userdata: ffi.CData,
) -> int:
    core = ffi.from_handle(userdata)
    if core.handle_cursor_button(button, mask, pressed, grabbed, x, y, wid):
        return 1
    return 0


@ffi.def_extern()
def pointer_event_cb(wid: int, sx: int, sy: int, event_type: int, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_pointer_event(wid, sx, sy, event_type)


@ffi.def_extern()
def on_screen_change_cb(userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_screen_change()


@ffi.def_extern()
def on_screen_reserve_space_cb(output: ffi.CData, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_screen_reserve_space(output)


@ffi.def_extern()
def view_activation_cb(view: ffi.CData, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_view_activation(view)


@ffi.def_extern()
def on_input_device_added_cb(userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.handle_input_device_added()


@ffi.def_extern()
def focus_current_window_cb(userdata: ffi.CData) -> bool:
    core = ffi.from_handle(userdata)
    return core.handle_focus_current_window()


@ffi.def_extern()
def on_session_lock_cb(locked: bool, userdata: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    core.set_locked(locked)


@ffi.def_extern()
def get_current_output_dims_cb(userdata: ffi.CData) -> ffi.CData:
    core = ffi.from_handle(userdata)
    return core.handle_get_current_output_dims()


@ffi.def_extern()
def add_idle_inhibitor_cb(
    userdata: ffi.CData,
    inhibitor: ffi.CData,
    view: ffi.CData,
    is_layer_surface: bool,
    is_session_lock_surface: bool,
) -> bool:
    core = ffi.from_handle(userdata)
    if view != ffi.NULL:
        window = ffi.from_handle(view)
    else:
        window = None
    return core.handle_new_idle_inhibitor(
        inhibitor, window, is_layer_surface, is_session_lock_surface
    )


@ffi.def_extern()
def remove_idle_inhibitor_cb(userdata: ffi.CData, inhibitor: ffi.CData) -> bool:
    core = ffi.from_handle(userdata)
    return core.handle_remove_idle_inhibitor(inhibitor)


@ffi.def_extern()
def check_inhibited_cb(userdata: ffi.CData) -> bool:
    core = ffi.from_handle(userdata)
    return core.check_inhibited()


@ffi.def_extern()
def get_qtile_config_cb(userdata: ffi.CData) -> ffi.CData:
    core = ffi.from_handle(userdata)
    return core.get_config()


@ffi.def_extern()
def idle_state_change_cb(userdata: ffi.CData, seconds: int, is_idle: bool) -> None:
    core = ffi.from_handle(userdata)
    core.handle_idle_state_change(seconds, is_idle)


@ffi.def_extern()
def workspace_manager_group_action_cb(userdata: ffi.CData, groupname: str, action: int) -> None:
    group = ffi.string(groupname).decode()
    if not group:
        return

    core = ffi.from_handle(userdata)

    if action == lib.WORKSPACE_GROUP_ACTIVATE:
        core.handle_workspace_manager_group_activate(group)
    elif action == lib.WORKSPACE_GROUP_REMOVE:
        core.handle_workspace_manager_group_remove(group)
    elif action == lib.WORKSPACE_GROUP_CREATE_WORKSPACE:
        core.handle_workspace_manager_group_create_workspace(group)


@ffi.def_extern()
def on_system_bell_cb(userdata: ffi.CData, view: ffi.CData) -> None:
    core = ffi.from_handle(userdata)
    if view != ffi.NULL:
        window = ffi.from_handle(view)
        wid = window.wid
    else:
        wid = -1
    core.handle_system_bell(wid)


@ffi.def_extern()
def anim_complete_cb(wid: int, cb_data: ffi.CData) -> None:
    core = ffi.from_handle(cb_data)
    core.on_animation_complete(wid)


def get_wlr_log_level() -> int:
    if logger.level <= logging.DEBUG:
        return lib.WLR_DEBUG
    elif logger.level <= logging.INFO:
        return lib.WLR_INFO
    elif logger.level <= logging.ERROR:
        return lib.WLR_ERROR
    return lib.WLR_SILENT


class Core(base.Core):
    supports_restarting: bool = False
    idle_inhibitor_manager: IdleInhibitorManager
    idle_notifier: IdleNotifier

    def __init__(self) -> None:
        # this Internal window receives keyboard input, e.g. via the Prompt widget.
        self.focused_internal: base.Internal | None = None

        """Setup the Wayland core backend"""
        lib.qw_log_init(get_wlr_log_level(), lib.log_cb)
        self.qw = lib.qw_server_create()
        if not self.qw:
            sys.exit(1)

        xwayland_display_name_ptr = lib.qw_server_xwayland_display_name(self.qw)
        if xwayland_display_name_ptr != ffi.NULL:
            os.environ["DISPLAY"] = ffi.string(xwayland_display_name_ptr).decode()
        else:
            os.environ.pop("DISPLAY", None)
        self._output_reserved_space: dict[Screen, tuple[int, int, int, int]] = {}
        self.current_window = None
        self._userdata = ffi.new_handle(self)
        self.qw.cb_data = self._userdata
        self.qw.keyboard_key_cb = lib.keyboard_key_cb
        self.qw.manage_view_cb = lib.manage_view_cb
        self.qw.unmanage_view_cb = lib.unmanage_view_cb
        self.qw.cursor_button_cb = lib.cursor_button_cb
        self.qw.pointer_event_cb = lib.pointer_event_cb
        self.qw.on_screen_change_cb = lib.on_screen_change_cb
        self.qw.on_screen_reserve_space_cb = lib.on_screen_reserve_space_cb
        self.qw.view_activation_cb = lib.view_activation_cb
        self.qw.view_activation_cb_data = self._userdata
        self.qw.on_input_device_added_cb = lib.on_input_device_added_cb
        self.qw.focus_current_window_cb = lib.focus_current_window_cb
        self.qw.on_session_lock_cb = lib.on_session_lock_cb
        self.qw.get_current_output_dims_cb = lib.get_current_output_dims_cb
        self.qw.add_idle_inhibitor_cb = lib.add_idle_inhibitor_cb
        self.qw.remove_idle_inhibitor_cb = lib.remove_idle_inhibitor_cb
        self.qw.check_inhibited_cb = lib.check_inhibited_cb
        self.qw.get_qtile_config_cb = lib.get_qtile_config_cb
        self.qw.idle_state_change_cb = lib.idle_state_change_cb
        self.qw.workspace_manager_group_action_cb = lib.workspace_manager_group_action_cb
        self.qw.on_system_bell_cb = lib.on_system_bell_cb
        if not lib.qw_server_start(self.qw):
            sys.exit(1)
        os.environ["WAYLAND_DISPLAY"] = self.display_name
        self.qw_cursor = lib.qw_server_get_cursor(self.qw)
        self.qw.anim_complete_cb = lib.anim_complete_cb
        self._anim_complete_callbacks: dict[int, list[tuple[int, Callable[[], None]]]] = {}
        self._anim_generation: dict[int, int] = defaultdict(int)

        self.painter = Painter(self)
        self._locked = False
        self.idle_inhibitor_manager = IdleInhibitorManager(self)
        self.idle_notifier = IdleNotifier(self)

        # Hooks to group events for the workspace manager protocol
        hook.subscribe.addgroup(self.handle_addgroup)
        hook.subscribe.delgroup(self.handle_delgroup)
        hook.subscribe.client_urgent_hint_changed(self.handle_urgency)
        hook.subscribe.changegroup(self.handle_group_changes)
        hook.subscribe.setgroup(self.handle_group_changes)

    def update_backend_log_level(self) -> None:
        """Update the wlr log level based on Qtile's log level."""
        lib.qw_log_init(get_wlr_log_level(), lib.log_cb)

    def clear_focus(self) -> None:
        """Clear focus so that there is no focused window"""
        lib.qw_server_keyboard_clear_focus(self.qw)

    def new_wid(self) -> int:
        """Get a new unique window ID"""
        return max(self.qtile.windows_map.keys(), default=0) + 1

    # Callback to fetch qtile config parameters from wayc
    # Add additional parameters as needed (server.h: struct qw_qtile_config)
    def get_config(self) -> ffi.CData:
        theme = self.qtile.config.wl_xcursor_theme
        theme_buf = ffi.new("char[]", theme.encode()) if theme is not None else ffi.NULL
        config = ffi.new(
            "struct qw_qtile_config *",
            {
                "wl_xcursor_theme": theme_buf,
                "wl_xcursor_size": self.qtile.config.wl_xcursor_size,
            },
        )
        # References to keep alive for c caller
        self._config_keepalive = [theme_buf, config]
        return config

    def on_config_load(self, initial: bool) -> None:
        # Apply input device configuration
        if self.qtile.config.wl_input_rules:
            inputs.configure_input_devices(self.qw, self.qtile.config.wl_input_rules)

        # Set xcursor environment variables from Python before calling into C.
        # This avoids calling setenv() from C code, which is not thread-safe with
        # respect to getenv() calls that may happen concurrently (e.g. from
        # fontconfig/pango initialization in a glib worker thread). See #5818.
        os.environ["XCURSOR_SIZE"] = str(self.qtile.config.wl_xcursor_size)
        theme = self.qtile.config.wl_xcursor_theme
        if theme is not None:
            os.environ["XCURSOR_THEME"] = theme

        # Apply xcursor settings
        lib.qw_cursor_configure_xcursor(self.qw_cursor)

        self.update_drag_polling_rate()
        hook.subscribe.current_screen_change(self.update_drag_polling_rate)

        if initial:
            # This backend does not support restarting
            return

        managed_wins = [w for w in self.qtile.windows_map.values() if isinstance(w, Window)]
        for win in managed_wins:
            group = None
            if win.group:
                if win.group.name in self.qtile.groups_map:
                    # Put window on group with same name as its old group if one exists
                    group = self.qtile.groups_map[win.group.name]
                else:
                    # Otherwise place it on the group at the same index
                    for i, old_group in self.qtile._state.groups:  # type: ignore
                        if i < len(self.qtile.groups):
                            name = old_group[0]
                            if win.group.name == name:
                                group = self.qtile.groups[i]
                if win in win.group.windows:
                    # Remove window from old group
                    win.group.remove(win)
            if group is None:
                # Falling back to current group if none found
                group = self.qtile.current_group
            group.add(win)
            if group == self.qtile.current_group:
                win.unhide()
            else:
                win.hide()

    def handle_input_device_added(self) -> None:
        if not hasattr(self, "qtile"):
            return
        if self.qtile.config.wl_input_rules:
            inputs.configure_input_devices(self.qw, self.qtile.config.wl_input_rules)

        # TODO: Also configure devices when a new device is added

    def handle_screen_change(self) -> None:
        self.fire_screen_change(None)

    def get_screen_for_output(self, output: ffi.CData) -> Screen:
        for screen in self.qtile.screens:
            # Outputs alias if they have the same (x, y) and share the same Screen, so
            # we don't need to check the if the width and height match the Screen's.
            if screen.x == output.x and screen.y == output.y:
                return screen

        return self.qtile.current_screen

    def handle_get_current_output_dims(self) -> ffi.CData:
        output_dims = ffi.new("struct wlr_box *")
        output_dims.x = self.qtile.current_screen.x
        output_dims.y = self.qtile.current_screen.y
        output_dims.width = self.qtile.current_screen.width
        output_dims.height = self.qtile.current_screen.height

        # Dereference to pass by value
        return output_dims[0]

    def handle_screen_reserve_space(self, output: ffi.CData) -> None:
        if not hasattr(self, "qtile") or self.qtile is None:
            return
        screen = self.get_screen_for_output(output)
        # TODO: is full_area correct here?
        # the old backend used ow and oh
        new_reserved_space = (
            output.layer_area.x - output.x,  # left
            output.x
            + output.full_area.width
            - output.layer_area.x
            - output.layer_area.width,  # right
            output.layer_area.y - output.y,  # top
            output.y
            + output.full_area.height
            - output.layer_area.y
            - output.layer_area.height,  # bottom
        )

        old_reserved = self._output_reserved_space.get(screen, (0, 0, 0, 0))
        delta = tuple(new - old for new, old in zip(new_reserved_space, old_reserved))
        # TODO: this is always True now I think, maybe remove the if?
        if any(delta):
            self.qtile.reserve_space(delta, screen)
            self._output_reserved_space[screen] = new_reserved_space

    def update_output_areas(self) -> None:
        assert self.qtile is not None
        for screen in self.qtile.screens:
            lib.qw_server_set_output_usable_area(
                self.qw,
                screen.x,
                screen.y,
                screen.dx,
                screen.dy,
                screen.dwidth,
                screen.dheight,
            )

    def handle_pointer_notify_motion(self, x, y) -> bool:
        self.qtile.process_button_motion(
            int(self.qw_cursor.cursor.x), int(self.qw_cursor.cursor.y)
        )
        return True

    def handle_pointer_event(self, wid: int, sx: int, sy: int, event_type: int) -> None:
        # Always handle motion while dragging
        if event_type == lib.QW_POINTER_MOTION and self.qtile._drag is not None:
            self.handle_pointer_notify_motion(sx, sy)
            return

        win = self.qtile.windows_map.get(wid)
        if win is None or not isinstance(win, Base):
            return

        if event_type == lib.QW_POINTER_ENTER:
            win.handle_pointer_notify_enter(sx, sy)
        elif event_type == lib.QW_POINTER_LEAVE:
            win.handle_pointer_notify_leave(sx, sy)
        elif event_type == lib.QW_POINTER_MOTION:
            if not win.handle_pointer_notify_motion(sx, sy):
                self.handle_pointer_notify_motion(sx, sy)

    def update_drag_polling_rate(self):
        rate = self.qtile.current_screen.drag_polling_rate or 0
        lib.qw_cursor_drag_polling_rate(self.qw_cursor, rate)
        logger.debug(f"drag_polling_rate updated: {rate}")

    def handle_cursor_button(
        self, button: int, mask: int, pressed: bool, grabbed: bool, x: int, y: int, wid: int
    ) -> bool:
        win = self.qtile.windows_map.get(wid)

        if pressed:
            if win is None or not isinstance(win, Base):
                self.focus_by_click(x, y)
                if wid == -1:
                    hook.fire("root_window_click", x, y, button)
                return self.qtile.process_button_click(button, mask, x, y)

            if grabbed:
                self.qtile.process_button_click(button, mask, x, y)
                return True

            return win.handle_button_press(button, mask, x, y)
        else:
            if self.qtile.process_button_release(button, mask):
                return True

            if win is None or not isinstance(win, Base):
                if wid != -1:
                    # pressed window no longer exists
                    return True
                return False

            return win.handle_button_release(button, mask, x, y)

    @expose_command
    def get_cursor_shape_v1(self) -> str:
        """
        Get the current cursor shape name from cursor-shape-v1 protocol.

        Returns None if the cursor has no shape name set.
        """
        cursor = self.qw_cursor
        if cursor.current_shape_name == ffi.NULL:
            return "default"
        return ffi.string(cursor.current_shape_name).decode("utf-8")

    def handle_manage_view(self, view: ffi.CData) -> None:
        wid = self.new_wid()
        view.wid = wid

        win = Window(self.qtile, view, wid)
        if view.title != ffi.NULL:
            win.name = ffi.string(view.title).decode()
        if view.app_id != ffi.NULL:
            win._wm_class = ffi.string(view.app_id).decode()
        if view.instance != ffi.NULL:
            win._wm_instance = ffi.string(view.instance).decode()
        if view.role != ffi.NULL:
            win._wm_role = ffi.string(view.role).decode()
        win._float_width = win.width  # todo: should we be using getter/setter for _float_width
        win._float_height = win.height

        self.qtile.manage(win)
        if win.group and win.group.screen:
            self.check_screen_fullscreen_background(win.group.screen)

    def handle_unmanage_view(self, view: ffi.CData) -> None:
        win = self.qtile.windows_map.get(view.wid)
        self.qtile.unmanage(view.wid)
        if isinstance(win, (Window, Static)):
            win._ptr = None
        self.check_screen_fullscreen_background()

    def handle_keyboard_key(self, keysym: int, mask: int) -> bool:
        _, handled = self.qtile.process_key_event(keysym, mask)

        if not handled and self.focused_internal:
            self.focused_internal.process_key_press(keysym)
            handled = True

        return handled

    def handle_focus_current_window(self) -> bool:
        group = self.qtile.current_screen.group
        if group.current_window:
            group.focus(group.current_window, warp=self.qtile.config.cursor_warp)
            return True
        else:
            return False

    def focus_window(self, win: Base) -> None:
        if self.qw.exclusive_layer != ffi.NULL:
            logger.debug("Keyboard focus withheld: focus is fixed to exclusive layer surface.")
            return

        if isinstance(win, base.Internal):
            self.focused_internal = win
            lib.qw_server_keyboard_clear_focus(self.qw)
            return

        if self.focused_internal:
            self.focused_internal = None

        # TODO logic incomplete
        win._ptr.focus(win._ptr, False)  # What is the second argument?

    def _grab_click_on_current_window(self) -> None:
        """Grab button events on the current window.

        Called before switching screens to ensure clicks on the now-unfocused
        window will be intercepted to refocus it.
        """
        win = self.qtile.current_window
        if win:
            # In wayland backend, current_window is always an wayland Window
            assert isinstance(win, Window)
            win._grab_click()

    def handle_view_activation(self, view: ffi.CData) -> None:
        """Handle view urgency notification"""
        wid = view.wid
        win = self.qtile.lookup_client(wid)
        if win is not None:
            win.activate_by_config()

    def finalize(self) -> None:
        lib.qw_server_finalize(self.qw)

    @property
    def display_name(self) -> str:
        return ffi.string(self.qw.socket).decode()

    def create_internal(
        self, x: int, y: int, width: int, height: int, depth: int = 32
    ) -> base.Internal:
        ptr = lib.qw_server_internal_view_new(self.qw, x, y, width, height)
        if not ptr:
            raise RuntimeError("failed creating internal view")
        wid = self.new_wid()
        internal = Internal(self.qtile, ptr, wid)
        self.qtile.manage(internal)
        return internal

    def get_output_info(self) -> list[Output]:
        outputs = []

        @ffi.callback("void(int, int, int, int, struct wlr_output *)")
        def loop(x: int, y: int, width: int, height: int, wlr_output: ffi.CData) -> None:
            serial_str = (
                ffi.string(wlr_output.serial).decode() if wlr_output.serial != ffi.NULL else None
            )
            port_str = (
                ffi.string(wlr_output.name).decode() if wlr_output.name != ffi.NULL else None
            )
            make_str = (
                ffi.string(wlr_output.make).decode() if wlr_output.make != ffi.NULL else None
            )
            model_str = (
                ffi.string(wlr_output.model).decode() if wlr_output.model != ffi.NULL else None
            )
            rect = ScreenRect(x, y, width, height)
            outputs.append(Output(port_str, make_str, model_str, serial_str, rect))

        lib.qw_server_loop_output_dims(self.qw, loop)

        return outputs

    def lookup_key(self, key: config.Key | config.KeyChord) -> tuple[int, int]:
        """Find the keysym and the modifier mask for the given key"""
        if isinstance(key.key, str):
            keysym = lib.qwu_keysym_from_name(key.key.encode())
            if keysym == lib.XKB_KEY_NoSymbol:
                raise utils.QtileError(f"Unknown keysym: {key.key}")

        else:
            keysym = lib.qw_server_get_sym_from_code(self.qw, key.key)
            if keysym == lib.XKB_KEY_NoSymbol:
                raise utils.QtileError(f"Unknown keycode: {key.key}")

        modmask = translate_masks(key.modifiers) & ~lib.QW_IGNORED_MODIFIERS
        return keysym, modmask

    def get_code_from_sym(self, keysym: int) -> int | None:
        xkb_code = lib.qw_server_get_code_from_sym(self.qw, keysym)
        if xkb_code == lib.XKB_KEYCODE_INVALID:
            return None
        else:
            return xkb_code

    def get_button_code(self, button: int) -> int:
        return lib.qw_util_get_button_code(button)

    def grab_key(self, key: config.Key | config.KeyChord) -> tuple[int, int]:
        keysym, modmask = self.lookup_key(key)
        lib.qw_server_grab_key(self.qw, keysym, modmask)
        return keysym, modmask

    def ungrab_key(self, key: config.Key | config.KeyChord) -> tuple[int, int]:
        keysym, modmask = self.lookup_key(key)
        lib.qw_server_ungrab_key(self.qw, keysym, modmask)
        return keysym, modmask

    def ungrab_keys(self) -> None:
        lib.qw_server_ungrab_all(self.qw)

    def grab_button(self, mouse: config.Mouse) -> int:
        modmask = translate_masks(mouse.modifiers) & ~lib.QW_IGNORED_MODIFIERS
        lib.qw_server_grab_button(self.qw, mouse.button_code, modmask)
        return modmask

    def ungrab_buttons(self) -> None:
        lib.qw_server_ungrab_buttons(self.qw)

    def grab_pointer(self) -> None:
        """Consume new button presses until the drag ends."""
        lib.qw_cursor_grab_pointer(self.qw_cursor, True)

    def ungrab_pointer(self) -> None:
        lib.qw_cursor_grab_pointer(self.qw_cursor, False)

    def warp_pointer(self, x: int, y: int, motion: bool = False) -> None:
        """Warp the pointer to the coordinates in relative to the output layout"""
        lib.qw_cursor_warp_cursor(self.qw_cursor, x, y, motion)

    @contextlib.contextmanager
    def masked(self) -> Generator:
        lib.qw_cursor_mask_pointer_events(self.qw_cursor, True)
        yield
        lib.qw_cursor_mask_pointer_events(self.qw_cursor, False)
        # Update pointer focus without cursor motion
        lib.qw_cursor_update_pointer_focus(self.qw_cursor)

    @property
    def name(self) -> str:
        return "wayland"

    def setup_listener(self) -> None:
        """Setup a listener for the given qtile instance"""
        logger.debug("Adding io watch")
        self.fd = lib.qw_server_get_event_loop_fd(self.qw)
        if self.fd:
            asyncio.get_running_loop().add_reader(self.fd, self._poll)
            asyncio.get_running_loop().add_signal_handler(signal.SIGCHLD, reap_zombies)
        else:
            raise RuntimeError("Failed to get Wayland event loop file descriptor.")

    def remove_listener(self) -> None:
        """Remove the listener from the given event loop"""
        if self.fd is not None:
            logger.debug("Removing io watch")
            loop = asyncio.get_running_loop()
            loop.remove_reader(self.fd)
            self.fd = None

    def _poll(self) -> None:
        lib.qw_server_poll(self.qw)

    @expose_command()
    @allow_when_locked
    def flush(self) -> None:
        self._poll()

    def graceful_shutdown(self) -> None:
        """Try to close windows gracefully before exiting"""
        # Copy in case the dictionary changes during the loop
        for win in self.qtile.windows_map.copy().values():
            win.kill()

        # give everyone a little time to exit and write their state. but don't
        # sleep forever (1s).
        end = time.time() + 1
        while time.time() < end:
            self._poll()
            if not self.qtile.windows_map:
                break

    def keysym_from_name(self, name: str) -> int:
        """Get the keysym for a key from its name"""
        return lib.qwu_keysym_from_name(name.encode())

    def simulate_keypress(self, modifiers: list[str], key: str) -> None:
        """Simulates a keypress on the focused window."""
        keysym = lib.qwu_keysym_from_name(key.encode())
        mods = translate_masks(modifiers) & ~lib.QW_IGNORED_MODIFIERS

        self.handle_keyboard_key(keysym, mods)

    def set_locked(self, locked: bool) -> None:
        if locked != self._locked:
            if locked:
                hook.fire("locked")
            else:
                hook.fire("unlocked")
        self._locked = locked

    def get_mouse_position(self) -> tuple[int, int]:
        """Get mouse coordinates."""
        return int(self.qw_cursor.cursor.x), int(self.qw_cursor.cursor.y)

    @expose_command()
    def set_keymap(
        self,
        layout: str | None = None,
        options: str | None = None,
        variant: str | None = None,
    ) -> None:
        """
        Set the keymap for the current keyboard.

        The options correspond to xkbcommon configuration environmental variables and if
        not specified are taken from the environment. Acceptable values are strings
        identical to those accepted by the env variables.
        """
        lib.qw_server_set_keymap(
            self.qw,
            ffi.new("char[]", (layout or "").encode()),
            ffi.new("char[]", (options or "").encode()),
            ffi.new("char[]", (variant or "").encode()),
        )

    @expose_command()
    @allow_when_locked
    def change_vt(self, vt: int) -> bool:
        """Change virtual terminal to that specified"""
        success = lib.qw_server_change_vt(self.qw, vt)
        if not success:
            logger.warning("Could not change VT to: %s", vt)
        return success

    @expose_command()
    def hide_cursor(self) -> None:
        """Hide the cursor."""
        lib.qw_cursor_hide(self.qw_cursor)

    @expose_command()
    def unhide_cursor(self) -> None:
        """Unhide the cursor."""
        lib.qw_cursor_show(self.qw_cursor)

    @expose_command()
    def get_inputs(self) -> dict[str, list[dict[str, str]]]:
        """Get information on all input devices."""
        info: defaultdict[str, list[dict]] = defaultdict(list)

        @ffi.callback(
            "void(struct qw_input_device *input_device, char *name, int type, int vendor, int product)"
        )
        def input_device_cb(
            input_device: ffi.CData, name: ffi.CData, type: int, vendor: int, product: int
        ) -> None:
            name_dec = ffi.string(name).decode()
            type_key, identifier = inputs.input_get_info(
                input_device, name_dec, type, vendor, product
            )
            type_info = dict(
                name=name_dec,
                identifier=identifier,
            )
            info[type_key].append(type_info)

        lib.qw_server_loop_input_devices(self.qw, input_device_cb)
        return dict(info)

    @expose_command()
    def query_tree(self) -> list[int]:
        """Get IDs of all mapped windows in ascending Z order."""
        wids = []

        @ffi.callback("void(int)")
        def loop(wid: int) -> None:
            wids.append(wid)

        lib.qw_server_loop_visible_views(self.qw, loop)
        return wids

    @expose_command()
    def stacking_info(self) -> dict[str, Any]:
        tree = {}
        node_map = {}

        @ffi.callback("void(uintptr_t, uintptr_t, struct scene_node_info)")
        def on_node(node_ptr: ffi.CData, parent_ptr: ffi.CData, info: ffi.CData) -> None:
            node_id = int(node_ptr)
            parent_id = int(parent_ptr) if parent_ptr else None

            node = {
                "name": ffi.string(info.name).decode(),
                "id": node_id,
                "enabled": bool(info.enabled),
                "x": info.x,
                "y": info.y,
                "type": ffi.string(info.type).decode(),
                "wid": getattr(info, "view_wid", None) or None,
                "children": [],
            }

            node_map[node_id] = node

            if parent_id is None:
                tree.update(node)
            else:
                parent = node_map[parent_id]
                parent["children"].append(node)

        lib.qw_server_traverse_scene_graph(self.qw, on_node)

        return tree

    @expose_command()
    @allow_when_locked
    def session_lock_status(self) -> bool:
        """Returns True if server is currently locked."""
        return self._locked

    def check_screen_fullscreen_background(self, screen: Screen | None = None) -> None:
        """Toggles fullscreen background if any window on the screen is fullscreen."""
        if screen is None:
            screens = self.qtile.screens
        else:
            screens = [screen]

        for s in screens:
            if not s.group:
                continue
            enabled = any(w.fullscreen for w in s.group.windows)
            lib.qw_server_set_output_fullscreen_background(self.qw, s.x, s.y, enabled)

    def handle_idle_state_change(self, seconds: int, is_idle: bool) -> None:
        if is_idle:
            self.idle_notifier.handle_timeout(seconds)
        else:
            self.idle_notifier.handle_resume()

    def handle_new_idle_inhibitor(
        self,
        inhibitor: ffi.CData,
        window: Window,
        is_layer_surface: bool,
        is_session_lock_surface: bool,
    ) -> bool:
        return self.idle_inhibitor_manager.add_extension_inhibitor(
            inhibitor, window, is_layer_surface, is_session_lock_surface
        )

    def handle_remove_idle_inhibitor(self, inhibitor: ffi.CData) -> bool:
        return self.idle_inhibitor_manager.remove_extension_inhibitor(inhibitor)

    def check_inhibited(self) -> None:
        self.idle_inhibitor_manager.check()

    @property
    def inhibited(self) -> bool:
        return super().inhibited

    @inhibited.setter
    def inhibited(self, value: bool) -> None:
        if value != self.inhibited:
            lib.qw_server_set_inhibited(self.qw, value)
            self._inhibited = value
            hook.fire("idle_inhibitor_change", value)

    @expose_command
    def idle_notify_activity(self) -> None:
        lib.qw_server_idle_notify_activity(self.qw)

    def fake_click(self, button=1) -> None:
        lib.qw_cursor_fake_click(self.qw_cursor, button)

    def add_dummy_input_devices(self) -> None:
        lib.qw_server_add_dummy_input_devices(self.qw)

    @expose_command
    def test_destroy_output(self, index: int) -> None:
        """Destroy the nth output at runtime. Only available in an active test."""
        lib.qw_server_test_destroy_output(self.qw, index)

    def _update_workspace_state(self, group: _Group) -> None:
        # Group is active if it's allocated to a screen
        active = group.screen is not None

        # Groups with an empty label or scratchpads should be marked as hidden
        # This is same behaviour as GroupBox widget
        hidden = group.label == "" or hasattr(group, "dropdowns")

        # Check if any window in the group is flagged as urgent
        urgent = any(win.urgent for win in group.windows)

        label = group.label if group.label is not None else ""

        lib.qw_workspace_set_state(
            self.qw, group.name.encode(), label.encode(), active, hidden, urgent
        )

    def handle_addgroup(self, groupname: str) -> None:
        group = self.qtile.groups_map[groupname]
        group_id = group.name
        group_name = group.label or groupname

        lib.qw_workspace_manager_create_workspace(self.qw, group_id.encode(), group_name.encode())

    def handle_delgroup(self, groupname: str) -> None:
        lib.qw_workspace_manager_delete_workspace(self.qw, groupname.encode())

    def handle_urgency(self, client: Window) -> None:
        if not client.group:
            return

        self._update_workspace_state(client.group)

    def handle_group_changes(self) -> None:
        for group in self.qtile.groups_map.values():
            self._update_workspace_state(group)

    def handle_workspace_manager_group_activate(self, groupname: str) -> None:
        group = self.qtile.groups_map.get(groupname)
        if group is None:
            return
        group.toscreen()

    def handle_workspace_manager_group_remove(self, groupname: str) -> None:
        self.qtile.delete_group(groupname)

    def handle_workspace_manager_group_create_workspace(self, groupname: str) -> None:
        self.qtile.add_group(groupname, label=groupname)

    def handle_system_bell(self, wid: int) -> None:
        window = self.qtile.windows_map.get(wid, None)
        hook.fire("system_bell", window)

    def bump_anim_generation(self, wid: int) -> None:
        """Carry completion callbacks forward when a placement replaces an animation."""
        self._anim_generation[wid] += 1
        generation = self._anim_generation[wid]
        callbacks = self._anim_complete_callbacks.get(wid, [])
        if callbacks:
            self._anim_complete_callbacks[wid] = [
                (generation, callback) for _, callback in callbacks
            ]

    def forget_anim_state(self, wid: int) -> None:
        """Drop per-window animation bookkeeping once a window is destroyed."""
        self._anim_generation.pop(wid, None)
        self._anim_complete_callbacks.pop(wid, None)

    def finish_anim_callbacks(self, wid: int) -> None:
        """Finish pending animation callbacks before starting another group move."""
        generation = self._anim_generation.get(wid)
        callbacks = self._anim_complete_callbacks.pop(wid, [])
        for cb_generation, callback in callbacks:
            if cb_generation == generation:
                callback()

    def _run_anim_callbacks(self, wid: int, generation: int) -> None:
        if self._anim_generation.get(wid) != generation:
            return

        callbacks = self._anim_complete_callbacks.pop(wid, [])
        for cb_generation, callback in callbacks:
            if cb_generation == generation:
                callback()

    def register_anim_complete(self, wid: int, callback: Callable[[], None]) -> None:
        gen = self._anim_generation.get(wid, 0)
        self._anim_complete_callbacks.setdefault(wid, []).append((gen, callback))

    def on_animation_complete(self, wid: int) -> None:
        gen = self._anim_generation.get(wid)
        if gen is None:
            return

        self.qtile.call_soon(self._run_anim_callbacks, wid, gen)

    def animate_group_switch(self, screen, old_group, new_group, warp) -> None:
        if old_group is new_group:
            super().animate_group_switch(screen, old_group, new_group, warp)
            return

        duration, ease = resolve_animation(self.qtile, "slide", None, None)
        if duration == 0:
            super().animate_group_switch(screen, old_group, new_group, warp)
            return

        try:
            old_index = self.qtile.groups.index(old_group)
            new_index = self.qtile.groups.index(new_group)
        except ValueError:
            super().animate_group_switch(screen, old_group, new_group, warp)
            return

        direction = 1 if new_index > old_index else -1
        offset = screen.width * direction

        sliding_out = list(old_group.windows)
        old_group.screen = None

        if sliding_out:
            remaining = len(sliding_out)

            def _on_slide_out_done():
                nonlocal remaining
                remaining -= 1
                if remaining == 0 and old_group.screen is None:
                    old_group.hide()

            for win in sliding_out:
                win.animate_to(
                    win.x - offset,
                    win.y,
                    win.width,
                    win.height,
                    duration=duration,
                    ease=ease,
                    on_complete=_on_slide_out_done,
                )
        else:
            old_group.hide()

        new_group.set_screen(screen, warp)
        for win in new_group.windows:
            win.animate_to(
                win.x,
                win.y,
                win.width,
                win.height,
                duration=duration,
                ease=ease,
            )
            win.seed_anim_offset(offset, 0, duration, ease)


class Painter:
    """
    Helper class to manage displaying wallpaper image and solid colours
    on a `Screen`.
    """

    def __init__(self, core: Core):
        self.core = core
        self._mode_map = {
            "stretch": lib.WALLPAPER_MODE_STRETCH,
            "fill": lib.WALLPAPER_MODE_FILL,
            "center": lib.WALLPAPER_MODE_CENTER,
        }

    def fill(self, screen: Screen, background: ColorType) -> None:
        col = ffi.new("float[4]", rgb(background))
        lib.qw_server_paint_background_color(self.core.qw, screen.x, screen.y, col)

    def paint(self, screen: Screen, image_path: str, mode: str | None = None) -> None:
        filename = Path(image_path).expanduser().resolve()
        if not filename.exists():
            logger.warning("Wallpaper image not found: %s", image_path)
            return

        surface = Img.from_path(image_path).default_surface
        surface_pointer = ffi.cast("cairo_surface_t *", surface._pointer)
        w_mode = self._mode_map.get(mode or "stretch", lib.WALLPAPER_MODE_STRETCH)
        lib.qw_server_paint_wallpaper(self.core.qw, screen.x, screen.y, surface_pointer, w_mode)

        # Destroy the surface
        surface.finish()
