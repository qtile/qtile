from __future__ import annotations

import asyncio
import contextlib
import select
import time
import typing
from abc import ABCMeta, abstractmethod
from collections.abc import Callable
from typing import Any

from libqtile import config, hook
from libqtile.backend.base.idle_inhibit import IdleInhibitorManager
from libqtile.backend.base.idle_notify import IdleNotifier
from libqtile.command.base import CommandObject, ItemT, expose_command
from libqtile.config import Screen
from libqtile.group import _Group

if typing.TYPE_CHECKING:
    from libqtile.backend.base import Internal
    from libqtile.core.manager import Qtile


def drain_fd(
    fd: int | None, dispatch: Callable[[], None], *, settle: float = 0.02, timeout: float = 1.0
) -> None:
    """Call `dispatch` until `fd` stops producing new data for `settle` seconds.

    This lets a round-trip response (e.g. a client acking a compositor request,
    or another process reacting to an event we just caused) arrive and get
    processed before giving up, bounded overall by `timeout`.
    """
    dispatch()
    if fd is None:
        return
    # A closed fd stays "readable" forever, which would spin dispatch() in a
    # tight loop until the timeout; stop as soon as the peer hangs up instead.
    hangup = select.POLLHUP | select.POLLERR | select.POLLNVAL | getattr(select, "POLLRDHUP", 0)
    poller = select.poll()
    poller.register(fd, select.POLLIN | hangup)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = poller.poll(settle * 1000)
        if not events:
            return
        dispatch()
        if any(revents & hangup for _, revents in events):
            return


class Core(CommandObject, metaclass=ABCMeta):
    painter: Any
    supports_restarting: bool = True
    qtile: Qtile
    idle_inhibitor_manager: IdleInhibitorManager[Any]
    idle_notifier: IdleNotifier
    screen_change_timer: asyncio.TimerHandle | None = None
    fd: int | None = None

    @property
    @abstractmethod
    def name(self) -> str:
        """The name of the backend"""

    def _items(self, name: str) -> ItemT:
        return None

    def _select(self, name, sel):
        return None

    @abstractmethod
    def finalize(self):
        """Destructor/Clean up resources"""

    @property
    @abstractmethod
    def display_name(self) -> str:
        pass

    @abstractmethod
    def setup_listener(self) -> None:
        """Setup a listener for the given qtile instance"""

    @abstractmethod
    def remove_listener(self) -> None:
        """Setup a listener for the given qtile instance"""

    def update_desktops(self, groups: list[_Group], index: int) -> None:
        """Set the current desktops of the window manager"""

    @abstractmethod
    def get_output_info(self) -> list[config.Output]:
        """Get the output information"""

    @abstractmethod
    def grab_key(self, key: config.Key | config.KeyChord) -> tuple[int, int]:
        """Configure the backend to grab the key event"""

    @abstractmethod
    def ungrab_key(self, key: config.Key | config.KeyChord) -> tuple[int, int]:
        """Release the given key event"""

    @abstractmethod
    def ungrab_keys(self) -> None:
        """Release the grabbed key events"""

    @abstractmethod
    def grab_button(self, mouse: config.Mouse) -> int:
        """Configure the backend to grab the mouse event"""

    def ungrab_buttons(self) -> None:
        """Release the grabbed button events"""

    def grab_pointer(self) -> None:
        """Configure the backend to grab mouse events"""

    def ungrab_pointer(self) -> None:
        """Release grabbed pointer events"""

    def on_config_load(self, initial: bool) -> None:
        """
        Respond to config loading. `initial` will be `True` if Qtile just started.
        """

    def warp_pointer(self, x: int, y: int) -> None:
        """Warp the pointer to the given coordinates relative."""

    @contextlib.contextmanager
    def masked(self):
        """A context manager to suppress window events while operating on many windows."""
        yield

    def create_internal(
        self, x: int, y: int, width: int, height: int, depth: int = 32
    ) -> Internal:
        """Create an internal window controlled by Qtile."""
        raise NotImplementedError  # Only error when called, not when instantiating class

    def focus_by_click(self, x, y, window=None):
        """Bring a window to the front

        Parameters
        ==========
        x, y: int
            Click coordinates
        """
        qtile = self.qtile
        assert qtile is not None

        if window:
            hook.fire("client_focus_by_click", window)

            if qtile.config.bring_front_click and (
                qtile.config.bring_front_click != "floating_only"
                or getattr(window, "floating", False)
            ):
                window.bring_to_front()

            try:
                if window.group.screen is not qtile.current_screen:
                    qtile.focus_screen(window.group.screen.index, warp=False)
                qtile.current_group.focus(window, warp=False)
                window._ungrab_click()
            except AttributeError:
                # probably clicked an internal window
                screen = qtile.find_screen(x, y)
                if screen:
                    qtile.focus_screen(screen.index, warp=False)

        else:
            # clicked on root window
            screen = qtile.find_screen(x, y)
            if screen:
                self._grab_click_on_current_window()
                qtile.focus_screen(screen.index, warp=False)

    def flush(self) -> None:
        """If needed, flush the backend's event queue."""

    def fire_screen_change(self, event: Any = None) -> None:
        if self.screen_change_timer is not None:
            self.screen_change_timer.cancel()
            self.screen_change_timer = None

        # the wayland backend generates a screen change event when the initial
        # output is created in Core.__init__(), before the Qtile instance is
        # attached to the core; there is nothing to debounce yet, so fire the
        # hook directly
        qtile = getattr(self, "qtile", None)
        if qtile is None:
            hook.fire("screen_change", event)
            return

        timeout = qtile.config.screen_change_debounce_timeout
        if timeout > 0:
            self.screen_change_timer = qtile.call_later(
                timeout, self.debounced_screen_change, event
            )
        else:
            hook.fire("screen_change", event)

    def debounced_screen_change(self, event: Any) -> None:
        self.screen_change_timer = None
        hook.fire("screen_change", event)

    def update_output_areas(self) -> None:
        """Send details of screen areas to the core."""

    def simulate_keypress(self, modifiers: list[str], key: str) -> None:
        """Simulate a keypress with given modifiers"""

    def keysym_from_name(self, name: str) -> int:
        """Get the keysym for a key from its name"""
        raise NotImplementedError

    def get_mouse_position(self) -> tuple[int, int]:
        """Get mouse coordinates."""
        raise NotImplementedError

    @expose_command()
    def info(self) -> dict[str, Any]:
        """Get basic information about the running backend."""
        return {"backend": self.name, "display_name": self.display_name}

    def check_screen_fullscreen_background(self, screen: Screen | None = None) -> None:
        """Toggles fullscreen background if any window on the screen is fullscreen."""
        # Wayland only

    def update_backend_log_level(self) -> None:
        """Update the backend log level based on Qtile's log level."""
        # Wayland only

    @property
    def inhibited(self) -> bool:
        if not hasattr(self, "_inhibited"):
            self._inhibited = False

        return self._inhibited

    @inhibited.setter
    def inhibited(self, value: bool):
        if value != self.inhibited:
            self._inhibited = value
            hook.fire("idle_inhibitor_change", value)

    @expose_command()
    def set_idle_inhibitor(self) -> None:
        """Create a global idle inhibitor."""
        self.idle_inhibitor_manager.add_global_inhibitor()

    @expose_command()
    def remove_idle_inhibitor(self) -> None:
        """Remove global idle inhibitor."""
        self.idle_inhibitor_manager.remove_global_inhibitor()

    @expose_command()
    def get_idle_inhibitors(self, active_only: bool = False) -> list[str]:
        """Return list of inhibitors."""
        return [
            f"{inhibitor!r}"
            for inhibitor in self.idle_inhibitor_manager.inhibitors
            if not active_only or (active_only and inhibitor.check())
        ]
