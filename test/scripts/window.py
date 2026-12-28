#!/usr/bin/env python3
"""
This creates a minimal window using GTK that works the same in both X11 or Wayland.

GTK sets the window class via `--name <class>`, and then we manually set the window
title and type. Therefore this is intended to be called as:

    python window.py --name <class> <title> <type>

where <type> is "normal" or "notification"

The window will close itself if it receives a key press when launched with --urgent.

The test suite starts most windows through `python window.py --zygote <fd>`
instead, see zygote().
"""
# flake8: noqa

import argparse
import json
import os
import select
import signal as signals
import socket
import subprocess
import sys
import traceback
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from dbus_fast import Message
from dbus_fast.auth import Authenticator
from dbus_fast.constants import MessageType, PropertyAccess
from dbus_fast.glib.message_bus import MessageBus, _AuthLineSource
from dbus_fast.service import ServiceInterface, dbus_property, method, signal
from gi.repository import GdkPixbuf, GLib

# Imported by import_gtk(), once the environment points at the display server:
# importing Gdk already connects to it (PyGObject's override calls
# Gdk.init_check()), which the zygote must never do.
Gdk = Gtk = None

ICON = Path(__file__).parent / "qtile_icon.rgba"


# This patch is needed to address the issue described here:
# https://github.com/altdesktop/python-dbus-next/issues/113
# Once dbus_fast incorporates this patch.
class PatchedMessageBus(MessageBus):
    def _authenticate(self, authenticate_notify):
        self._stream.write(b"\0")
        first_line = self._auth._authentication_start()
        if first_line is not None:
            if type(first_line) is not str:
                raise AuthError("authenticator gave response not type str")
            self._stream.write(f"{first_line}\r\n".encode())
            self._stream.flush()

        def line_notify(line):
            try:
                resp = self._auth._receive_line(line)
                self._stream.write(Authenticator._format_line(resp))
                self._stream.flush()
                if resp == "BEGIN":
                    self._readline_source.destroy()
                    authenticate_notify(None)
                    return True
            except Exception as e:
                authenticate_notify(e)
                return True

        readline_source = _AuthLineSource(self._stream)
        readline_source.set_callback(line_notify)
        readline_source.add_unix_fd(self._fd, GLib.IO_IN)
        readline_source.attach(self._main_context)
        self._readline_source = readline_source


class SNItem(ServiceInterface):
    """
    Simplified StatusNotifierItem interface.

    Only exports methods, properties and signals required by
    StatusNotifier widget.
    """

    def __init__(self, window, *args):
        ServiceInterface.__init__(self, *args)
        self.window = window
        self.fullscreen = False

        with open(ICON, "rb") as f:
            self.icon = f.read()

        arr = bytearray(self.icon)
        for i in range(0, len(arr), 4):
            r, g, b, a = arr[i : i + 4]
            arr[i] = a
            arr[i + 1 : i + 4] = bytearray([r, g, b])

        self.icon = bytes(arr)

    @method()
    def Activate(self, x: "i", y: "i"):
        if self.fullscreen:
            self.window.unfullscreen()
        else:
            self.window.fullscreen()

        self.fullscreen = not self.fullscreen

    @dbus_property(PropertyAccess.READ)
    def IconName(self) -> "s":
        return ""

    @dbus_property(PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":
        return [[32, 32, self.icon]]

    @dbus_property(PropertyAccess.READ)
    def AttentionIconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(PropertyAccess.READ)
    def OverlayIconPixmap(self) -> "a(iiay)":
        return []

    @signal()
    def NewIcon(self):
        pass

    @signal()
    def NewAttentionIcon(self):
        pass

    @signal()
    def NewOverlayIcon(self):
        pass


def build_parser():
    # GTK consumes the `--name <class>` args
    parser = argparse.ArgumentParser(
        description="Create a minimal GTK window for X11 or Wayland."
    )
    parser.add_argument(
        "--name", dest="window_class", default=None, help="Window class (used by GTK)"
    )
    parser.add_argument("title", nargs="?", default="TestWindow", help="Window title")
    parser.add_argument(
        "type",
        nargs="?",
        default="normal",
        choices=["normal", "notification"],
        help="Window type",
    )
    parser.add_argument(
        "--new-title", dest="new_title", default=None, help="New window title after delay"
    )
    parser.add_argument(
        "--export-sni-interface",
        dest="sni",
        action="store_true",
        help="Export StatusNotifierItem interface",
    )
    parser.add_argument(
        "--urgent", dest="urgent", action="store_true", help="Set urgency after delay"
    )
    parser.add_argument(
        "--print-clicks",
        dest="print_clicks",
        action="store_true",
        help="Print 'button <n>' to stdout for each mouse press received",
    )
    parser.add_argument(
        "--prewarm",
        dest="prewarm",
        action="store_true",
        help="Realize a throwaway window, print READY, then wait for a JSON "
        "object with the actual arguments and environment on stdin",
    )
    return parser


def prewarm():
    """Do what the first window of a process pays for, then wait for a request

    The window is destroyed again: the theme and visual it loaded stay, while
    the X window would show up for the tests that look at all windows.
    """
    win = Gtk.Window()
    win.realize()
    win.destroy()
    print("READY", flush=True)
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    request = json.loads(line)
    os.environ.update(request["env"])
    return request["args"]


def setup_environment():
    if not os.environ.get("GDK_BACKEND"):
        # This is needed otherwise the window will use any Wayland session
        # it can find even if WAYLAND_DISPLAY is not set.
        if os.environ.get("WAYLAND_DISPLAY"):
            os.environ["GDK_BACKEND"] = "wayland"
        else:
            os.environ["GDK_BACKEND"] = "x11"

    # Disable GTK ATK bridge, which appears to trigger errors with e.g. test_strut_handling
    # https://wiki.gnome.org/Accessibility/Documentation/GNOME2/Mechanics
    os.environ["NO_AT_BRIDGE"] = "1"


def import_gtk(argv):
    global Gdk, Gtk

    # GTK takes `--name` from sys.argv when it is initialized
    sys.argv = [sys.argv[0], *argv]
    from gi.repository import Gdk, Gtk


def build_window(args):
    win = Gtk.Window(title=args.title)
    win.set_default_size(100, 100)

    def on_key_press(widget, event):
        pass

    if args.new_title:

        def gtk_set_title(*_):
            win.set_title(args.new_title)

        # Time before renaming title
        GLib.timeout_add(500, gtk_set_title)

    if args.urgent:

        def on_key_press(widget, event):
            # In wayland, do not quit on 'z' to use it as input event
            if os.environ["GDK_BACKEND"] == "wayland" and event.keyval == Gdk.KEY_z:
                return
            Gtk.main_quit()

        def on_focus_in(widget, event):
            if os.environ["GDK_BACKEND"] == "wayland":
                # Send 'z' key as input event to the window
                subprocess.run(["wtype", "z"])
            else:
                win.set_urgency_hint(False)

        def gtk_set_urgency_hint(*_):
            if os.environ["GDK_BACKEND"] == "wayland":
                # To send the xdg-activation request activate event,
                # a keyboard or mouse event is needed before this.
                win.present()
            else:
                win.set_urgency_hint(True)

        def on_focus_out(widget, event):
            # Time before changing urgency
            GLib.timeout_add(500, gtk_set_urgency_hint)

        win.connect("focus-in-event", on_focus_in)
        win.connect("focus-out-event", on_focus_out)

    icon = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "../../libqtile/resources", "logo.png")
    )
    if os.path.isfile(icon):
        # Small on purpose: qtile converts _NET_WM_ICON pixel by pixel in
        # Python, which takes ~40 ms for the logo at its full 400x202
        win.set_icon(GdkPixbuf.Pixbuf.new_from_file_at_size(icon, 16, 16))

    if args.type == "notification":
        if os.environ["GDK_BACKEND"] == "wayland":
            try:
                gi.require_version("GtkLayerShell", "0.1")
                from gi.repository import GtkLayerShell
            except ValueError:
                sys.exit(1)
            win.add(Gtk.Label(label="This is a test notification"))
            # layer shell has to be set up before the window is realized, which
            # is why notification windows are never taken from the client pool
            GtkLayerShell.init_for_window(win)

        else:
            win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)

    elif args.type == "normal":
        win.set_type_hint(Gdk.WindowTypeHint.NORMAL)

    if args.sni:
        bus = PatchedMessageBus().connect_sync()

        item = SNItem(win, "org.kde.StatusNotifierItem")

        # Export interfaces on the bus
        bus.export("/StatusNotifierItem", item)

        # Request the service name
        bus.request_name_sync(f"test.qtile.window-{args.title.replace(' ', '-')}")

        msg = bus.call_sync(  # noqa: F841
            Message(
                message_type=MessageType.METHOD_CALL,
                destination="org.freedesktop.StatusNotifierWatcher",
                interface="org.freedesktop.StatusNotifierWatcher",
                path="/StatusNotifierWatcher",
                member="RegisterStatusNotifierItem",
                signature="s",
                body=[bus.unique_name],
            )
        )

    if args.print_clicks:

        def on_button_press(widget, event):
            if event.type == Gdk.EventType.BUTTON_PRESS:
                print(f"button {event.button}", flush=True)

        win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        win.connect("button-press-event", on_button_press)

        def on_stdin(fd, condition):
            line = sys.stdin.readline()
            if line == "" or line.strip() == "quit":  # EOF or explicit quit
                Gtk.main_quit()
                return False  # remove the watch
            return True

        GLib.io_add_watch(sys.stdin.fileno(), GLib.IO_IN | GLib.IO_HUP, on_stdin)

    win.connect("destroy", Gtk.main_quit)
    win.connect("key-press-event", on_key_press)
    return win


def signal_ready(win, ready_fifo):
    """Write to `ready_fifo` once qtile has everything it needs to manage `win`

    That is not once the window is visually mapped, since the compositor/WM may
    legitimately manage this window without ever mapping it (e.g. an exclusive
    group immediately reassigning it to a group that isn't on screen). sync()
    round-trips with the server, so by the time it returns our requests are not
    just sent but already processed there.
    """
    display = Gdk.Display.get_default()

    def write():
        display.sync()
        fifo_fd = os.open(ready_fifo, os.O_WRONLY)
        os.write(fifo_fd, b"ready\n")
        os.close(fifo_fd)

    if os.environ["GDK_BACKEND"] != "wayland":
        write()
        return

    # On Wayland a window is only managed once it has content, and we can't
    # draw until the compositor has answered our first commit with a configure.
    # So wait for the first frame that has actually been drawn (after-paint
    # also fires for frames without a draw).
    clock = win.get_window().get_frame_clock()
    drawn = False

    def on_draw(*_):
        nonlocal drawn
        drawn = True
        return False

    def on_after_paint(clock):
        if drawn:
            clock.disconnect(after_paint_id)
            write()

    win.connect_after("draw", on_draw)
    after_paint_id = clock.connect("after-paint", on_after_paint)


def main(argv):
    setup_environment()
    import_gtk(argv)
    args = build_parser().parse_args(argv)
    if args.prewarm:
        args = build_parser().parse_args(prewarm())

    win = build_window(args)
    win.show_all()

    ready_fifo = os.environ.get("QTILE_TEST_READY_FIFO")
    if ready_fifo is not None:
        signal_ready(win, ready_fifo)

    Gtk.main()

    # Round-trip with the display server before exiting so that our window's
    # destruction has been processed there (and qtile told about it) by the
    # time this process is seen to exit: tests use our exit to know that
    # qtile has unmanaged the window.
    Gdk.Display.get_default().sync()


def zygote(fd):
    """Fork a window for every request received on the socket `fd`

    Starting the interpreter and loading GTK and its dependencies is most of
    the cost of a window, and the test suite starts ~1800 of them, so the
    zygote does all of it once and then forks. It must not connect to a display
    server (that happens in each child, see import_gtk()), which also means its
    children work with whichever display server the request names, including
    a compositor started after the zygote.

    A request is a JSON object {"argv": [...], "env": {...}, "unset": [...]},
    where "env" and "unset" are how the child's environment differs from the
    zygote's, along with the child's stdin, stdout and stderr as file
    descriptors. The reply is
    {"pid": pid}, along with a pidfd for the child. When a child exits, the
    zygote reaps it and sends {"pid": pid, "status": exit code}. The zygote
    exits once the other end of the socket is closed.
    """
    # a Ctrl-C in the terminal is for the test run, which closes the socket
    signals.signal(signals.SIGINT, signals.SIG_IGN)
    sock = socket.socket(fileno=fd)

    # Load the typelibs: the Python side of a later `import Gtk` is then cheap
    repository = gi.Repository.get_default()
    repository.require("Gdk", "3.0", 0)
    repository.require("Gtk", "3.0", 0)

    children = {}  # pidfd -> pid
    while True:
        readable, _, _ = select.select([sock, *children], [], [])
        for ready in readable:
            if ready is not sock:
                pid = children.pop(ready)
                os.close(ready)
                _, status = os.waitpid(pid, 0)
                reply = {"pid": pid, "status": os.waitstatus_to_exitcode(status)}
                sock.send(json.dumps(reply).encode())
                continue

            message, fds, _, _ = socket.recv_fds(sock, 1 << 16, 3)
            if not message:
                return
            request = json.loads(message)
            sys.stdout.flush()
            sys.stderr.flush()
            pid = os.fork()
            if pid == 0:
                sock.close()
                for pidfd in children:
                    os.close(pidfd)
                run_child(request, fds)
            for stdio in fds:
                os.close(stdio)
            pidfd = os.pidfd_open(pid)
            children[pidfd] = pid
            socket.send_fds(sock, [json.dumps({"pid": pid}).encode()], [pidfd])


def run_child(request, stdio):
    """Become the window that `request` asks for, in a child of the zygote"""
    status = 1
    try:
        signals.signal(signals.SIGINT, signals.default_int_handler)
        for target, fd in enumerate(stdio):
            os.dup2(fd, target)
            os.close(fd)
        for name in request["unset"]:
            os.environ.pop(name, None)
        os.environ.update(request["env"])
        main(request["argv"])
        status = 0
    except SystemExit as e:
        status = e.code if isinstance(e.code, int) else int(e.code is not None)
    except BaseException:
        traceback.print_exc()
    finally:
        # skip the zygote's own cleanup (atexit handlers and the like)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(status)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--zygote"]:
        zygote(int(sys.argv[2]))
    else:
        main(sys.argv[1:])
