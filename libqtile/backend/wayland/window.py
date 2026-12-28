from __future__ import annotations

import typing

import libqtile.backend.base.window as base
from libqtile import hook, utils
from libqtile.backend.base import FloatStates
from libqtile.backend.base.window import WindowType
from libqtile.backend.wayland.drawer import Drawer
from libqtile.command.base import (
    CommandError,
    CommandObject,
    ItemT,
    expose_command,
)
from libqtile.core.manager import Qtile
from libqtile.group import _Group
from libqtile.log_utils import logger
from libqtile.utils import ColorsType, rgb

try:
    # Continue if ffi not built, so that docs can be built without wayland deps.
    from libqtile.backend.wayland._ffi import ffi, lib
except ModuleNotFoundError:
    print("Warning: Wayland backend not built. Backend will not run.")
    # Continue if ffi not built, so that docs can be built without wayland deps.
    # Provide a stub for FFI to keep going
    from libqtile.backend.wayland.ffi_stub import ffi, lib

if typing.TYPE_CHECKING:
    from libqtile.backend.wayland.core import Core


def get_ease(ease_name: str | None) -> int:
    if ease_name is None:
        return lib.QW_EASE_OUT_CUBIC
    name = f"QW_EASE_{ease_name.upper()}"
    return getattr(lib, name, lib.QW_EASE_OUT_CUBIC)


def resolve_animation(
    qtile: Qtile,
    which: str,
    duration: int | None,
    ease: str | None,
) -> tuple[int, str]:
    """
    Resolve duration/ease for an animation, falling back through
    wl_<which>_* config values to wl_default_* to hardcoded defaults.
    """
    anim = qtile.config.wl_animation
    if anim is None:
        return 0, "out_cubic"

    specific = getattr(anim, which, None)
    resolved = specific if specific is not None else anim.default

    resolved_duration = duration if duration is not None else resolved.duration
    resolved_ease = ease if ease is not None else resolved.ease
    return resolved_duration, resolved_ease


class Base(base._Window):
    def __init__(self, qtile: Qtile, ptr: ffi.CData, wid: int):
        base._Window.__init__(self)
        self.qtile = qtile
        self._group: _Group | None = None
        # TODO: why are there 2 groups here?
        self._ptr = ptr
        self._wid = wid
        self._wm_class: str | None = None
        self._wm_instance: str | None = None
        self._wm_role: str | None = None
        self.bordercolor: ColorsType | None = None
        self.borderwidth = 0
        # TODO: what is this?
        self.defunct = False
        self.group: _Group | None = None
        self.core: Core = typing.cast("Core", qtile.core)
        # Just in case
        self._opacity = 1.0
        if self._ptr != ffi.NULL:
            self._ptr.opacity = 1.0

    def _grab_click(self) -> None:
        lib.qw_view_grab_click(self._ptr)

    def _ungrab_click(self) -> None:
        lib.qw_view_ungrab_click(self._ptr)

    def reparent(self, layer: int) -> None:
        if self.layer() == layer:
            return
        lib.qw_view_reparent(self._ptr, layer)

    @property
    def opacity(self) -> float:
        """The opacity of this window."""
        return self._opacity

    @opacity.setter
    def opacity(self, opacity: float) -> None:
        # Clamp the given opacity
        opacity = max(0.0, min(1.0, opacity))
        self._opacity = opacity
        if self._ptr:
            lib.qw_view_set_opacity(self._ptr, opacity)

    @expose_command()
    def layer(self) -> int:
        return lib.qw_view_get_layer(self._ptr)

    @expose_command()
    def keep_above(self, enable: bool | None = None) -> None:
        is_enabled = self.layer() == lib.LAYER_KEEPABOVE
        if enable is None:
            enable = not is_enabled

        if enable:
            self.reparent(lib.LAYER_KEEPABOVE)
        else:
            self.reparent(lib.LAYER_LAYOUT)

    @expose_command()
    def keep_below(self, enable: bool | None = None) -> None:
        is_enabled = self.layer() == lib.LAYER_KEEPBELOW
        if enable is None:
            enable = not is_enabled
        if enable:
            self.reparent(lib.LAYER_KEEPBELOW)
            self.move_to_bottom()
        else:
            self.reparent(lib.LAYER_LAYOUT)
            self.move_to_bottom()

    @expose_command()
    def move_to_top(self) -> None:
        lib.qw_view_raise_to_top(self._ptr)

    @expose_command()
    def move_up(self, force: bool = False) -> None:
        lib.qw_view_move_up(self._ptr)

    @expose_command()
    def move_down(self, force: bool = False) -> None:
        lib.qw_view_move_down(self._ptr)

    @expose_command()
    def move_to_bottom(self) -> None:
        lib.qw_view_lower_to_bottom(self._ptr)

    @expose_command()
    def bring_to_front(self) -> None:
        self.reparent(lib.LAYER_BRINGTOFRONT)
        lib.qw_view_raise_to_top(self._ptr)

    @property
    def wid(self) -> int:
        return self._wid

    @property
    def x(self) -> int:
        return self._ptr.x

    @x.setter
    def x(self, x: int) -> None:
        self._ptr.x = x

    @property
    def y(self) -> int:
        return self._ptr.y

    @y.setter
    def y(self, y: int) -> None:
        self._ptr.y = y

    @property
    def width(self) -> int:
        return self._ptr.width

    @width.setter
    def width(self, width: int) -> None:
        self._ptr.width = width

    @property
    def height(self) -> int:
        return self._ptr.height

    @height.setter
    def height(self, height: int) -> None:
        self._ptr.height = height

    @property
    def urgent(self) -> bool:
        return self._ptr.urgent

    @urgent.setter
    def urgent(self, urgent: bool) -> None:
        needs_hook = self._ptr.urgent != urgent
        self._ptr.urgent = urgent
        if needs_hook:
            hook.fire("client_urgent_hint_changed", self)

    def kill(self, duration: int | None = None, ease: str | None = None) -> None:
        """
        Kill the window.

        Parameters
        ==========
        duration : int | None
            The duration of the kill animation in milliseconds. If None,
            the value from `wl_kill_duration` or `wl_default_duration` in the config is used.
        ease : str | None
            The easing function for the kill animation. If None,
            the value from `wl_kill_ease` or `wl_default_ease` in the config is used.
        """
        duration, ease = resolve_animation(self.qtile, "kill", duration, ease)

        if self.defunct:
            return

        self.core.finish_anim_callbacks(self.wid)

        if self.group:
            group_ref = self.group
            group_ref.remove(self)

            self.defunct = True
            self.group = None

        self.core.forget_anim_state(self.wid)

        self._ptr.kill(self._ptr, duration, get_ease(ease))

    def hide(self) -> None:
        self._ptr.hide(self._ptr)
        self.core.check_inhibited()

    def unhide(self) -> None:
        self._ptr.unhide(self._ptr)
        self.core.check_inhibited()

    @expose_command()
    def place(
        self,
        x: int | None,
        y: int | None,
        width: int | None,
        height: int | None,
        borderwidth: int | None = None,
        bordercolor: ColorsType | None = None,
        above: bool = False,
        margin: int | list[int] | None = None,
        respect_hints: bool = False,
        duration: int | None = None,
        ease: str | None = None,
    ) -> None:
        """
        Place the window.

        Parameters
        ==========
        x : int | None
            The x coordinate of the window.
        y : int | None
            The y coordinate of the window.
        width : int | None
            The width of the window.
        height : int | None
            The height of the window.
        borderwidth : int | None
            The border width of the window.
        bordercolor : ColorsType | None
            The border color of the window.
        above : bool
            Whether to place the window above other windows.
        margin : int | list[int] | None
            The margin around the window.
        respect_hints : bool
            Whether to respect window hints.
        duration : int | None
            The duration of the move/resize animation in milliseconds. If None,
            the value from `wl_spawn_duration` or `wl_default_duration` in the config is used.
        ease : str | None
            The easing function for the animation. If None,
            the value from `wl_spawn_ease` or `wl_default_ease` in the config is used.
        """
        # Adjust the placement to account for layout margins, if there are any.
        # TODO: is respect_hints only for X11?
        assert ffi is not None
        if x is None:
            x = self.x
        if y is None:
            y = self.y
        if bordercolor is None:
            bordercolor = self.bordercolor
        if borderwidth is None:
            borderwidth = borderwidth or 0
        if width is None:
            width = self.width
        if height is None:
            height = self.height
        if margin is not None:
            if isinstance(margin, int):
                margin = [margin] * 4
            x += margin[3]
            y += margin[0]
            width -= margin[1] + margin[3]
            height -= margin[0] + margin[2]

        # TODO: respect hints

        duration, ease = resolve_animation(self.qtile, "spawn", duration, ease)

        if self.group is not None and self.group.screen is not None:
            self.float_x = x - self.group.screen.x
            self.float_y = y - self.group.screen.y
        n = 0
        c_layers = ffi.NULL
        if bordercolor is not None:
            if isinstance(bordercolor, list):
                # multiple border colors
                if all(isinstance(x, str) or isinstance(x, tuple) for x in bordercolor):
                    colors = bordercolor
                else:
                    pass
                    # TODO: Check validation logic, handle this case
            else:
                colors = [bordercolor]
            n = len(colors)

            # Allocate array of qw_border
            c_layers = ffi.new(f"struct qw_border[{n}]")

            base_width = borderwidth // n
            remainder = borderwidth % n

            for i, bc in enumerate(colors):
                # Set type RECT
                c_layers[i].type = lib.QW_BORDER_RECT

                # Set width, distribute remainder
                c_layers[i].width = base_width + (1 if i < remainder else 0)

                # Convert python color to RGBA float[4]
                rgba = rgb(bc)

                # Copy RGBA into c struct color field
                # Each edge is set to the same colour
                for side in range(4):
                    for j in range(4):
                        c_layers[i].rect.color[side][j] = rgba[j]

        self.bordercolor = bordercolor
        self.borderwidth = borderwidth
        self.core.bump_anim_generation(self.wid)
        self._ptr.place(
            self._ptr,
            x,
            y,
            width,
            height,
            c_layers,
            n,
            int(above),
            duration,
            get_ease(ease),
        )

    @expose_command()
    def focus(self, warp: bool = True) -> None:
        # re-grab button events on the previously focused window,
        # but only un-grab them on focus by click
        old = lib.qw_server_active_view(self.core.qw)
        if old != ffi.NULL and old.wid != ffi.NULL and old.wid in self.qtile.windows_map:
            old_win = self.qtile.windows_map[old.wid]
            if isinstance(old_win, Window):
                old_win._grab_click()

        self.core.focus_window(self)

        if warp and self.qtile.config.cursor_warp:
            self.qtile.core.warp_pointer(
                self.x + self.width // 2,
                self.y + self.height // 2,
            )

        if self.urgent:
            self.urgent = False
            hook.fire("client_urgent_hint_changed", self)

        if self.group and self.group.current_window is not self:
            self.group.focus(self)

        hook.fire("client_focus", self)

    def handle_pointer_notify_enter(self, sx: int, sy: int) -> None:
        pass

    def handle_pointer_notify_leave(self, sx: int, sy: int) -> None:
        pass

    def handle_pointer_notify_motion(self, sx: int, sy: int) -> bool:
        return False

    def handle_button_press(self, button: int, mask: int, x: int, y: int) -> bool:
        # Focus window, then let the client see the click
        self.core.focus_by_click(x, y, window=self)
        return False

    def handle_button_release(self, button: int, mask: int, x: int, y: int) -> bool:
        return False


class Internal(Base, base.Internal):
    def __init__(self, qtile: Qtile, ptr: ffi.CData, wid: int):
        Base.__init__(self, qtile, lib.qw_internal_view_get_base(ptr), wid)
        base.Internal.__init__(self)
        ptr.base.wid = wid
        self._internal_ptr = ptr
        self._killed = False
        self._grab_click()

    @property
    def surface(self) -> ffi.CData:
        # qw_internal_view_kill() frees the C view struct, so once killed
        # self._internal_ptr dangles and reading image_surface yields stale
        # non-NULL garbage that crashes cairo_surface_reference in the drawer.
        # Report no surface so callers' existing NULL guard skips drawing.
        if self._killed:
            return ffi.NULL
        return ffi.cast("void *", self._internal_ptr.image_surface)

    @property
    def scale(self) -> float:
        return self._internal_ptr.scale

    def finalize(self) -> None:
        self.hide()

    def create_drawer(self, width: int, height: int) -> Drawer:
        """Create a Drawer that draws to this window."""
        return Drawer(self, width, height)

    def set_buffer_with_damage(self, offsetx: int, offsety: int, width: int, height: int) -> None:
        lib.qw_internal_view_set_buffer_with_damage(
            self._internal_ptr, offsetx, offsety, width, height
        )

    def handle_pointer_notify_enter(self, x, y) -> None:
        self.qtile.hovered_window = self
        self.process_pointer_enter(x, y)

    def handle_pointer_notify_leave(self, x, y) -> None:
        self.process_pointer_leave(x, y)

    def handle_pointer_notify_motion(self, x, y) -> bool:
        self.process_pointer_motion(x, y)
        return True

    def handle_button_press(self, button: int, mask: int, x: int, y: int) -> bool:
        self.process_button_click(
            int(self.core.qw_cursor.cursor.x - self.x),
            int(self.core.qw_cursor.cursor.y - self.y),
            int(button),
        )
        return True

    def handle_button_release(self, button: int, mask: int, x: int, y: int) -> bool:
        self.process_button_release(
            int(self.core.qw_cursor.cursor.x - self.x),
            int(self.core.qw_cursor.cursor.y - self.y),
            int(button),
        )
        return True

    @expose_command()
    def kill(self, duration: int | None = None, ease: str | None = None) -> None:
        """
        Kill the internal window.

        Parameters
        ==========
        duration : int | None
            The duration of the kill animation in milliseconds. If None,
            the value from `wl_kill_duration` or `wl_default_duration` in the config is used.
        ease : str | None
            The easing function for the kill animation. If None,
            the value from `wl_kill_ease` or `wl_default_ease` in the config is used.
        """
        if not self._killed:
            duration, ease = resolve_animation(self.qtile, "kill", duration, ease)

            if self.defunct:
                return

            if self.group:
                group_ref = self.group
                group_ref.remove(self)

                self.defunct = True
                self.group = None

            self._ptr.kill(self._ptr, duration, get_ease(ease))
            self._killed = True
            self._ptr = None
            self._internal_ptr = None
        if self.wid in self.qtile.windows_map:
            # It will be present during config reloads; absent during shutdown as this
            # will follow graceful_shutdown
            del self.qtile.windows_map[self.wid]

    @expose_command()
    def info(self) -> dict:
        """Return a dictionary of info."""
        return dict(
            x=self.x,
            y=self.y,
            width=self.width,
            height=self.height,
            id=self.wid,
        )


@ffi.def_extern()
def request_focus_cb(userdata: ffi.CData) -> int:
    win = ffi.from_handle(userdata)
    if win.handle_request_focus():
        return 1
    return 0


@ffi.def_extern()
def request_close_cb(userdata: ffi.CData) -> int:
    win = ffi.from_handle(userdata)
    if win.handle_request_close():
        return 1
    return 0


@ffi.def_extern()
def request_fullscreen_cb(fullscreen: bool, userdata: ffi.CData) -> int:
    win = ffi.from_handle(userdata)
    if win.handle_request_fullscreen(fullscreen):
        return 1
    return 0


@ffi.def_extern()
def request_maximize_cb(maximize: bool, userdata: ffi.CData) -> int:
    win = ffi.from_handle(userdata)
    if win.handle_request_maximize(maximize):
        return 1
    return 0


@ffi.def_extern()
def request_minimize_cb(minimize: bool, userdata: ffi.CData) -> int:
    win = ffi.from_handle(userdata)
    if win.handle_request_minimize(minimize):
        return 1
    return 0


@ffi.def_extern()
def set_title_cb(title: ffi.CData, userdata: ffi.CData) -> None:
    win = ffi.from_handle(userdata)
    win.handle_set_title(ffi.string(title).decode())


@ffi.def_extern()
def set_app_id_cb(app_id: ffi.CData, userdata: ffi.CData) -> None:
    win = ffi.from_handle(userdata)
    win.handle_set_app_id(ffi.string(app_id).decode())


class Window(Base, base.Window):
    def __init__(self, qtile: Qtile, ptr: ffi.CData, wid: int):
        Base.__init__(self, qtile, ptr, wid)
        base.Window.__init__(self)

        self.float_x: int | None = None
        self.float_y: int | None = None
        self._float_width: int = 0
        self._float_height: int = 0
        self._float_state = FloatStates.NOT_FLOATING
        # TODO: destroy?
        self._userdata = ffi.new_handle(self)
        ptr.cb_data = self._userdata
        ptr.request_focus_cb = lib.request_focus_cb
        ptr.request_close_cb = lib.request_close_cb
        ptr.request_maximize_cb = lib.request_maximize_cb
        ptr.request_minimize_cb = lib.request_minimize_cb
        ptr.request_fullscreen_cb = lib.request_fullscreen_cb
        ptr.set_title_cb = lib.set_title_cb
        ptr.set_app_id_cb = lib.set_app_id_cb
        self._grab_click()

    def handle_request_focus(self) -> bool:
        logger.debug("Focusing window from external request")
        return self.activate()

    def handle_request_close(self) -> bool:
        self.kill()
        return True

    def handle_request_fullscreen(self, fullscreen: bool) -> bool:
        if self.qtile.config.auto_fullscreen:
            if self.fullscreen != fullscreen:
                self.fullscreen = fullscreen
                return True
        return False

    def handle_request_maximize(self, maximize: bool) -> bool:
        self.maximized = maximize
        return True

    def handle_request_minimize(self, minimize: bool) -> bool:
        self.minimized = minimize
        return True

    def handle_set_title(self, title: str) -> None:
        logger.debug("Signal: xdgwindow set_title")
        if title != self.name:
            self.name = title
            # TODO: Handle foreign-toplevel-management?
            hook.fire("client_name_updated", self)

    def handle_set_app_id(self, app_id: str) -> None:
        logger.debug("Signal: xdgwindow set_app_id")
        self._wm_class = app_id
        # TODO: Handle foreign-toplevel-management?

    def get_wm_class(self) -> list | None:
        wm_class = []
        if self._wm_instance:
            wm_class.append(self._wm_instance)
        if self._wm_class:
            wm_class.append(self._wm_class)

        return wm_class or None

    def get_wm_role(self) -> str | None:
        return self._wm_role or None

    @expose_command()
    def is_visible(self) -> bool:
        return lib.qw_view_is_visible(self._ptr)

    def handle_pointer_notify_enter(self, x, y) -> None:
        self.qtile.hovered_window = self
        hook.fire("client_mouse_enter", self)
        self._focus_on_pointer_enter()

    @expose_command()
    def static(
        self,
        screen: int | None = None,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        # The concrete Window class must fire the client_managed hook after it's
        # completed any custom logic.
        if screen is None:
            screen_obj = self.qtile.current_screen
        else:
            screen_obj = self.qtile.screens[screen]
        self.defunct = True
        if self.group:
            self.group.remove(self)

        # Keep track of user-specified geometry to support X11.
        # Respect configure requests only if these are `None` here.
        conf_x = x
        conf_y = y
        conf_width = width
        conf_height = height

        if x is None:
            x = self.x + self.borderwidth
        else:
            x += screen_obj.x
        if y is None:
            y = self.y + self.borderwidth
        else:
            y += screen_obj.y
        if width is None:
            width = self.width
        if height is None:
            height = self.height

        win = self._to_static(conf_x, conf_y, conf_width, conf_height)

        # Remove references to original window
        self._ptr = None
        self._userdata = None

        # TODO: pass over ftm

        win.screen = screen_obj
        win.unhide()
        win.place(x, y, width, height, 0, None)
        self.qtile.windows_map[self.wid] = win

        # TODO: pointer constraints

        hook.fire("client_managed", win)

    def _to_static(
        self,
        x: int | None,
        y: int | None,
        width: int | None,
        height: int | None,
    ) -> Static:
        return Static(
            self.qtile,
            self._ptr,
            self._wid,
        )

    def _is_scratchpad(self, group):
        return group is not None and hasattr(group, "dropdowns")

    @expose_command()
    def togroup(
        self,
        group_name: str | None = None,
        switch_group: bool = False,
        toggle: bool = False,
        duration: int | None = None,
        ease: str | None = None,
    ) -> None:
        """
        Move window to a specified group

        Also switch to that group if switch_group is True.

        If `toggle` is True and and the specified group is already on the screen,
        use the last used group as target instead.

        Parameters
        ==========
        group_name : str | None
            The name of the group to move the window to.
        switch_group : bool
            Whether to switch to the group after moving the window.
        toggle : bool
            Whether to toggle between groups.
        duration : int | None
            The duration of the slide animation in milliseconds. If None,
            the value from `wl_slide_group_duration` or `wl_dropdown_duration`
            (depending on whether it's a scratchpad) or `wl_default_duration` in the config is used.
        ease : str | None
            The easing function for the animation. If None,
            the value from `wl_slide_group_ease` or `wl_dropdown_ease`
            (depending on whether it's a scratchpad) or `wl_default_ease` in the config is used.
        """
        # Finish a previous migration before choosing another target. A pending
        # move may have temporarily detached the window from its group.
        self.core.finish_anim_callbacks(self.wid)

        if group_name is None:
            group = self.qtile.current_group
        else:
            if group_name not in self.qtile.groups_map:
                raise CommandError(f"No such group: {group_name}")
            group = self.qtile.groups_map[group_name]

        if self.group is group:
            if toggle and group.screen and group.screen.previous_group:
                group = group.screen.previous_group
            else:
                return

        target_is_scratchpad = self._is_scratchpad(group)
        source_is_scratchpad = self._is_scratchpad(self.group) or (
            self.group is None and not target_is_scratchpad and getattr(self, "floating", False)
        )

        if target_is_scratchpad or source_is_scratchpad:
            self._togroup_scratchpad(group, duration, ease, target_is_scratchpad)
        elif self.group:
            self._togroup_slide(group, switch_group, toggle, duration, ease)
        else:
            group.add(self)

    def seed_anim_offset(self, dx: int, dy: int, duration: int, ease: str) -> None:
        """Seed the animation start position with an offset without changing logical geometry."""
        if self._ptr:
            lib.qw_anim_seed_offset(self._ptr, dx, dy, duration, get_ease(ease))

    def animate_to(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        duration: int | None,
        ease: str,
        on_complete=None,
        seed: tuple[int, int] | None = None,
    ) -> None:
        """
        Move/resize the window, then optionally run on_complete once the
        visual transition finishes (immediately if duration == 0).
        """
        self.place(
            x,
            y,
            width,
            height,
            self.borderwidth,
            self.bordercolor,
            duration=duration,
            ease=ease,
        )

        if seed is not None and duration is not None:
            self.seed_anim_offset(seed[0], seed[1], duration=duration, ease=ease)

        if on_complete is None:
            return
        if duration == 0:
            on_complete()
        else:
            self.core.register_anim_complete(self.wid, on_complete)

    def _detach_from_group(self, old_group):
        """Remove self from old_group's bookkeeping immediately, so remaining
        windows reflow right away instead of waiting for the slide to finish."""
        if old_group:
            old_group.remove(self)
            dgroups = getattr(self.qtile, "dgroups", None)
            if dgroups and old_group.name in dgroups.groups_map:
                if not dgroups.groups_map[old_group.name].persist and len(old_group.windows) <= 0:
                    self.group = old_group
                    dgroups._del(self)
                    self.group = None

    def _attach_to_group(self, group, switch_group=False, toggle=False):
        group.add(self)
        if switch_group:
            group.toscreen(toggle=toggle)

    def _move_between_groups(self, group, old_group=None, switch_group=False, toggle=False):
        self._detach_from_group(old_group or self.group)
        self._attach_to_group(group, switch_group=switch_group, toggle=toggle)

    def _togroup_slide(self, group, switch_group, toggle, duration, ease):
        if self.group is None:
            return

        duration, ease = resolve_animation(self.qtile, "slide", duration, ease)
        old_group = self.group

        try:
            old_index = self.qtile.groups.index(old_group)
            new_index = self.qtile.groups.index(group)
        except ValueError:
            self._move_between_groups(group, switch_group=switch_group, toggle=toggle)
            return

        direction = 1 if new_index > old_index else -1
        screen = old_group.screen or self.qtile.current_screen
        if direction == 1:
            target_x = screen.dx + screen.dwidth
        else:
            target_x = screen.dx - self.width
        orig_x = self.x

        self._detach_from_group(old_group)

        def finish():
            self.x = orig_x
            if group.screen and self.x < group.screen.x:
                self.x += group.screen.x
            self.hide()
            self._attach_to_group(group, switch_group=switch_group, toggle=toggle)

        self.animate_to(
            target_x,
            self.y,
            self.width,
            self.height,
            duration=duration,
            ease=ease,
            on_complete=finish,
        )

    def _togroup_scratchpad(self, group, duration, ease, target_is_scratchpad):
        duration, ease = resolve_animation(self.qtile, "dropdown", duration, ease)
        group_screen = self.group.screen if self.group is not None else None
        screen = group_screen if group_screen is not None else self.qtile.current_screen
        hidden_y = screen.y - self.height if screen is not None else self.y - self.height

        if target_is_scratchpad:

            def finish():
                self.hide()
                self._move_between_groups(group)

            self.animate_to(
                self.x,
                hidden_y,
                self.width,
                self.height,
                duration=duration,
                ease=ease,
                on_complete=finish,
            )
        else:
            self._move_between_groups(group)
            self.unhide()
            self.animate_to(
                self.x,
                self.y,
                self.width,
                self.height,
                duration=duration,
                ease=ease,
                seed=(0, hidden_y - self.y),
            )

    def _items(self, name: str) -> ItemT:
        if name == "group":
            return True, []
        if name == "layout":
            if self.group:
                return True, list(range(len(self.group.layouts)))
            return None
        if name == "screen":
            if self.group and self.group.screen:
                return True, []
        return None

    def _select(self, name: str, sel: str | int | None) -> CommandObject | None:
        if name == "group":
            return self.group
        elif name == "layout":
            if sel is None:
                return self.group.layout if self.group else None
            else:
                return utils.lget(self.group.layouts, int(sel)) if self.group else None
        elif name == "screen":
            return self.group.screen if self.group else None
        return None

    @property
    def group(self) -> _Group | None:
        return self._group

    @group.setter
    def group(self, group: _Group | None) -> None:
        self._group = group

    @property
    def skip_taskbar(self) -> bool:
        return bool(self._ptr.skip_taskbar)

    @skip_taskbar.setter
    def skip_taskbar(self, value: bool) -> None:
        self._ptr.skip_taskbar = value

    @expose_command()
    def get_position(self) -> tuple[int, int]:
        return int(self._ptr.x), int(self._ptr.y)

    @expose_command()
    def get_size(self) -> tuple[int, int]:
        return int(self._ptr.width), int(self._ptr.height)

    def has_fixed_size(self) -> bool:
        return self._ptr.has_fixed_size(self._ptr)

    def get_pid(self) -> int:
        return int(self._ptr.get_pid(self._ptr))

    def get_wm_type(self) -> str:
        return ffi.string(self._ptr.get_wm_type(self._ptr)).decode()

    def is_transient_for(self) -> WindowType | None:
        wid = int(self._ptr.get_parent(self._ptr))
        return self.qtile.windows_map.get(wid, None)

    def get_new_layer(self, state: FloatStates) -> int:
        if self.qtile.config.floats_kept_above and state == FloatStates.FLOATING:
            return lib.LAYER_KEEPABOVE
        if state == FloatStates.MAXIMIZED:
            return lib.LAYER_MAX
        if state == FloatStates.FULLSCREEN:
            return lib.LAYER_FULLSCREEN
        return lib.LAYER_LAYOUT

    @expose_command()
    def move_up(self, force: bool = False) -> None:
        if force and self.layer() == lib.LAYER_KEEPBELOW:
            new_layer = self.get_new_layer(self._float_state)
            self.reparent(new_layer)
        lib.qw_view_move_up(self._ptr)

    @expose_command()
    def move_down(self, force: bool = False) -> None:
        if force and self.layer() == lib.LAYER_KEEPABOVE:
            new_layer = self.get_new_layer(self._float_state)
            self.reparent(new_layer)
        lib.qw_view_move_down(self._ptr)

    @expose_command()
    def info(self) -> dict:
        """Return a dictionary of info."""
        # TODO: complete implementation
        float_info = {
            "x": self.float_x,
            "y": self.float_y,
            "width": self._float_width,
            "height": self._float_height,
        }
        return dict(
            name=self.name,
            x=self.x,
            y=self.y,
            width=self.width,
            height=self.height,
            group=self.group.name if self.group else None,
            id=self.wid,
            wm_class=self.get_wm_class(),
            # shell can be either "XDG" or "XWayland" or "layer"?
            shell=ffi.string(self._ptr.shell).decode() if self._ptr.shell != ffi.NULL else "",
            float_info=float_info,
            floating=self._float_state != FloatStates.NOT_FLOATING,
            maximized=self._float_state == FloatStates.MAXIMIZED,
            minimized=self._float_state == FloatStates.MINIMIZED,
            fullscreen=self._float_state == FloatStates.FULLSCREEN,
            opacity=self.opacity,
        )

    @property
    def floating(self) -> bool:
        return self._float_state != FloatStates.NOT_FLOATING

    @floating.setter
    def floating(self, do_float: bool) -> None:
        if do_float and self._float_state == FloatStates.NOT_FLOATING:
            if self.is_placed():
                screen = self.group.screen  # type: ignore[union-attr] # see is_placed()
                if not self._float_width:  # These might start as 0
                    self._float_width = self.width
                    self._float_height = self.height
                self._reconfigure_floating(
                    screen.x + self.float_x,
                    screen.y + self.float_y,
                    self._float_width,
                    self._float_height,
                )

                # Make sure floating window is placed above other LAYOUT windows
                self.move_to_top()
            else:
                # if we are setting floating early, e.g. from a hook, we don't have a screen yet
                self._float_state = FloatStates.FLOATING
            if self.layer() != lib.LAYER_KEEPABOVE and self.qtile.config.floats_kept_above:
                self.keep_above(enable=True)
        elif (not do_float) and self._float_state != FloatStates.NOT_FLOATING:
            self.reparent(lib.LAYER_LAYOUT)
            if self._float_state == FloatStates.FLOATING:
                # store last size
                self._float_width = self.width
                self._float_height = self.height
            old_state = self._float_state
            self._float_state = FloatStates.NOT_FLOATING
            self._update_fullscreen(False, old_state)
            self._update_maximized(False, old_state)
            self._update_minimized(False, old_state)
            if self.group:
                self.group.mark_floating(self, False)
            hook.fire("float_change")

    def _update_fullscreen(self, do_full: bool, old_state: FloatStates) -> None:
        if not (do_full or old_state == FloatStates.FULLSCREEN):
            return

        self._ptr.update_fullscreen(self._ptr, do_full)

        if self.group and self.group.screen:
            screen = self.group.screen
        else:
            screen = None

        self.qtile.core.check_screen_fullscreen_background(screen)
        self.core.check_inhibited()

    def _update_maximized(self, do_max: bool, old_state: FloatStates) -> None:
        if do_max or old_state == FloatStates.MAXIMIZED:
            self._ptr.update_maximized(self._ptr, do_max)

    @property
    def minimized(self) -> bool:
        return self._float_state == FloatStates.MINIMIZED

    @minimized.setter
    def minimized(self, do_minimize: bool) -> None:
        if do_minimize:
            if self._float_state != FloatStates.MINIMIZED:
                self._reconfigure_floating(new_float_state=FloatStates.MINIMIZED)
        else:
            if self._float_state == FloatStates.MINIMIZED:
                self.floating = False

    def _update_minimized(self, do_min: bool, old_state: FloatStates) -> None:
        if do_min or old_state == FloatStates.MINIMIZED:
            self._ptr.update_minimized(self._ptr, do_min)

    def _reconfigure_floating(
        self,
        x: int | None = None,
        y: int | None = None,
        w: int | None = None,
        h: int | None = None,
        new_float_state: FloatStates = FloatStates.FLOATING,
        duration: int | None = None,
    ) -> None:
        if self._float_state != new_float_state:
            old_state = self._float_state
            self._float_state = new_float_state
            self.reparent(self.get_new_layer(new_float_state))
            if self.group:  # may be not, if it's called from hook
                self.group.mark_floating(self, True)
            self._update_fullscreen(new_float_state == FloatStates.FULLSCREEN, old_state)
            self._update_maximized(new_float_state == FloatStates.MAXIMIZED, old_state)
            self._update_minimized(new_float_state == FloatStates.MINIMIZED, old_state)

            hook.fire("float_change")
        if new_float_state == FloatStates.MINIMIZED:
            self.hide()
        else:
            self.place(
                x,
                y,
                w,
                h,
                self.borderwidth,
                self.bordercolor,
                above=False,
                respect_hints=True,
                duration=duration,
            )

    def _tweak_float(
        self,
        x: int | None = None,
        y: int | None = None,
        dx: int = 0,
        dy: int = 0,
        w: int | None = None,
        h: int | None = None,
        dw: int = 0,
        dh: int = 0,
        duration: int | None = None,
    ) -> None:
        if x is None:
            x = self.x
        x += dx

        if y is None:
            y = self.y
        y += dy

        if w is None:
            w = self.width
        w += dw

        if h is None:
            h = self.height
        h += dh

        if h < 0:
            h = 0
        if w < 0:
            w = 0

        screen = self.qtile.find_closest_screen(x + w // 2, y + h // 2)
        if self.group and screen is not None and screen != self.group.screen:
            self.group.remove(self, force=True)
            self.qtile.focus_screen(screen.index)
            screen.group.add(self, force=True)

        self._reconfigure_floating(x, y, w, h, duration=duration)

    @expose_command()
    def move_floating(self, dx: int, dy: int) -> None:
        self._tweak_float(dx=dx, dy=dy)

    @expose_command()
    def resize_floating(self, dw: int, dh: int) -> None:
        self._tweak_float(dw=dw, dh=dh)

    @expose_command()
    def set_position_floating(self, x: int, y: int) -> None:
        self._tweak_float(x=x, y=y, duration=0)

    @expose_command()
    def set_position(self, x: int, y: int) -> None:
        if self.floating:
            self._tweak_float(x=x, y=y)
            return

        if self.group:
            cx = self.core.qw_cursor.cursor.x
            cy = self.core.qw_cursor.cursor.y
            for window in self.group.windows:
                if (
                    window is not self
                    and not window.floating
                    and window.x <= cx <= (window.x + window.width)
                    and window.y <= cy <= (window.y + window.height)
                ):
                    self.group.layout.swap(self, window)
                    return

    @expose_command()
    def set_size_floating(self, w: int, h: int) -> None:
        self._tweak_float(w=w, h=h, duration=0)

    @expose_command()
    def toggle_floating(self) -> None:
        self.floating = not self.floating

    @expose_command()
    def enable_floating(self) -> None:
        self.floating = True

    @expose_command()
    def disable_floating(self) -> None:
        self.floating = False

    @expose_command()
    def toggle_maximize(self) -> None:
        self.maximized = not self.maximized

    @expose_command()
    def toggle_minimize(self) -> None:
        self.minimized = not self.minimized

    @expose_command()
    def toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen

    @expose_command()
    def enable_fullscreen(self) -> None:
        self.fullscreen = True

    @expose_command()
    def disable_fullscreen(self) -> None:
        self.fullscreen = False


class Static(Base, base.Static):
    def __init__(self, qtile: Qtile, ptr: ffi.CData, wid: int):
        Base.__init__(self, qtile, ptr, wid)
        base.Static.__init__(self)
        self.screen = qtile.current_screen
        self.x = 0
        self.y = 0
        self._width = 0
        self._height = 0
        # TODO: opacity, idle_inhibitors, ftm

        self._userdata = ffi.new_handle(self)
        ptr.cb_data = self._userdata
        ptr.request_focus_cb = ffi.NULL
        ptr.request_close_cb = ffi.NULL
        ptr.request_maximize_cb = ffi.NULL
        ptr.request_minimize_cb = ffi.NULL
        ptr.request_fullscreen_cb = ffi.NULL
        ptr.set_title_cb = lib.set_title_cb
        ptr.set_app_id_cb = lib.set_app_id_cb

        if self._ptr.title != ffi.NULL:
            self.name = ffi.string(self._ptr.title).decode()
        if self._ptr.app_id != ffi.NULL:
            self._wm_class = ffi.string(self._ptr.app_id).decode()

    def handle_set_title(self, title: str) -> None:
        logger.debug("Signal: static window set_title")
        if title != self.name:
            self.name = title
            # TODO: Handle foreign-toplevel-management?
            hook.fire("client_name_updated", self)

    def handle_set_app_id(self, app_id: str) -> None:
        logger.debug("Signal: static window set_app_id")
        self._wm_class = app_id
        # TODO: Handle foreign-toplevel-management?

    @property
    def wid(self) -> int:
        return self._wid

    def place(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        borderwidth: int,
        bordercolor: ColorsType | None,
        above: bool = False,
        margin: int | list[int] | None = None,
        respect_hints: bool = False,
        duration: int | None = None,
        ease: str | None = None,
    ) -> None:
        """
        Place the static window.

        Parameters
        ==========
        x : int
            The x coordinate of the window.
        y : int
            The y coordinate of the window.
        width : int
            The width of the window.
        height : int
            The height of the window.
        borderwidth : int
            The border width of the window.
        bordercolor : ColorsType | None
            The border color of the window.
        above : bool
            Whether to place the window above other windows.
        margin : int | list[int] | None
            The margin around the window.
        respect_hints : bool
            Whether to respect window hints.
        duration : int | None
            The duration of the move/resize animation in milliseconds. If None,
            the value from `wl_spawn_duration` or `wl_default_duration` in the config is used.
        ease : str | None
            The easing function for the animation. If None,
            the value from `wl_spawn_ease` or `wl_default_ease` in the config is used.
        """
        self.x = x
        self.y = y
        self._width = width
        self._height = height

        duration, ease = resolve_animation(self.qtile, "spawn", duration, ease)

        n = 0
        self.core.bump_anim_generation(self.wid)
        self._ptr.place(
            self._ptr,
            x,
            y,
            width,
            height,
            ffi.NULL,
            n,
            int(above),
            duration,
            get_ease(ease),
        )

    @expose_command()
    def info(self) -> dict:
        """Return a dictionary of info."""
        info = base.Static.info(self)
        info["shell"] = (
            ffi.string(self._ptr.shell).decode() if self._ptr.shell != ffi.NULL else ""
        )
        return info

    def handle_pointer_notify_enter(self, x, y) -> None:
        self.qtile.hovered_window = self
        if (
            self.qtile.config.follow_mouse_focus is True
            and self.screen
            and self.qtile.current_screen != self.screen
        ):
            self.qtile.focus_screen(self.screen.index, False)
