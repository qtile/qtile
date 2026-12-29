"""
A plain X11 window without a toolkit, for the tests that just need a window

It takes the same arguments as window.py, which it stands in for:

    python xwindow.py --name <class> <title> <type>

A GTK client takes ~75 ms of CPU time to get to its first window, most of it for
theming that no test looks at. This one sets the same properties on its window,
as far as qtile reads them, and is there in a few milliseconds.
"""

import os
import sys

import xcffib
import xcffib.xproto as xproto

ICON = [16, 16] + [0xFF336699] * 256  # width, height, ARGB pixels

EVENTS = (
    xproto.EventMask.KeyPress
    | xproto.EventMask.ButtonPress
    | xproto.EventMask.ButtonRelease
    | xproto.EventMask.EnterWindow
    | xproto.EventMask.FocusChange
    | xproto.EventMask.StructureNotify
)

ATOMS = [
    "UTF8_STRING",
    "WM_DELETE_WINDOW",
    "WM_PROTOCOLS",
    "WM_TAKE_FOCUS",
    "_NET_WM_ICON",
    "_NET_WM_NAME",
    "_NET_WM_PID",
    "_NET_WM_PING",
    "_NET_WM_WINDOW_TYPE",
    "_NET_WM_WINDOW_TYPE_NORMAL",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
]

INPUT_HINT, STATE_HINT = 1, 2
NORMAL_STATE = 1


class Window:
    def __init__(self, display, wm_class, title, wm_type):
        self.conn = xcffib.connect(display)
        self.core = self.conn.core
        self.screen = self.conn.get_setup().roots[self.conn.pref_screen]
        cookies = [(a, self.core.InternAtom(False, len(a), a)) for a in ATOMS]
        self.atoms = atoms = {a: cookie.reply().atom for a, cookie in cookies}

        self.wid = self.conn.generate_id()
        self.core.CreateWindow(
            self.screen.root_depth,
            self.wid,
            self.screen.root,
            0,
            0,
            100,
            100,
            0,
            xproto.WindowClass.InputOutput,
            self.screen.root_visual,
            xproto.CW.BackPixel | xproto.CW.EventMask,
            [self.screen.white_pixel, EVENTS],
        )
        atom = xproto.Atom
        text = title.encode()
        classes = f"{wm_class}\0{wm_class[:1].upper()}{wm_class[1:]}\0".encode()
        host = os.uname().nodename.encode()
        protocols = [atoms[a] for a in ("WM_DELETE_WINDOW", "WM_TAKE_FOCUS", "_NET_WM_PING")]
        kind = atoms[f"_NET_WM_WINDOW_TYPE_{wm_type.upper()}"]
        self.set(atom.WM_CLASS, atom.STRING, 8, classes)
        self.set(atom.WM_NAME, atom.STRING, 8, text)
        self.set(atoms["_NET_WM_NAME"], atoms["UTF8_STRING"], 8, text)
        self.set(atom.WM_CLIENT_MACHINE, atom.STRING, 8, host)
        self.set(atoms["_NET_WM_PID"], atom.CARDINAL, 32, [os.getpid()])
        self.set(atoms["_NET_WM_WINDOW_TYPE"], atom.ATOM, 32, [kind])
        self.set(atoms["_NET_WM_ICON"], atom.CARDINAL, 32, ICON)
        self.set(atoms["WM_PROTOCOLS"], atom.ATOM, 32, protocols)
        hints = [INPUT_HINT | STATE_HINT, 1, NORMAL_STATE, 0, 0, 0, 0, 0, 0]
        self.set(atom.WM_HINTS, atom.WM_HINTS, 32, hints)

    def set(self, name, type_, fmt, value):
        self.core.ChangeProperty(
            xproto.PropMode.Replace, self.wid, name, type_, fmt, len(value), value
        )

    def sync(self):
        self.core.GetInputFocus().reply()

    def run(self):
        """Handle events until the window manager asks us to close"""
        while True:
            event = self.conn.wait_for_event()
            if not isinstance(event, xproto.ClientMessageEvent):
                continue
            if event.type != self.atoms["WM_PROTOCOLS"]:
                continue
            protocol, timestamp = event.data.data32[:2]
            if protocol == self.atoms["WM_DELETE_WINDOW"]:
                return
            if protocol == self.atoms["WM_TAKE_FOCUS"]:
                self.core.SetInputFocus(xproto.InputFocus.Parent, self.wid, timestamp)
            elif protocol == self.atoms["_NET_WM_PING"]:
                event.window = self.screen.root
                mask = xproto.EventMask.SubstructureNotify | xproto.EventMask.SubstructureRedirect
                self.core.SendEvent(False, self.screen.root, mask, event.pack())
            self.conn.flush()

    def close(self):
        # Round-trip before exiting: tests take our exit to mean that qtile has
        # been told that the window is gone.
        self.core.DestroyWindow(self.wid)
        self.sync()
        self.conn.disconnect()


def main(argv):
    _, wm_class, title, wm_type = argv
    window = Window(os.environ["DISPLAY"], wm_class, title, wm_type)
    window.core.MapWindow(window.wid)
    window.sync()

    ready_fifo = os.environ.get("QTILE_TEST_READY_FIFO")
    if ready_fifo is not None:
        with open(ready_fifo, "w") as f:
            f.write("ready\n")

    window.run()
    window.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--zygote"]:
        from zygote import zygote

        # cffi parses each C type the first time it is used, which takes longer
        # than all the rest: go through it once here rather than in every child
        Window(os.environ["DISPLAY"], "warmup", "warmup", "normal").close()
        zygote(int(sys.argv[2]), main)
    else:
        main(sys.argv[1:])
