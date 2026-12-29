import contextlib
import os
import select
import subprocess

import pytest
import xcffib
import xcffib.testing
import xcffib.xproto
import xcffib.xtest

from libqtile.backend.x11.core import Core
from libqtile.backend.x11.xcbq import Connection
from test.helpers import (
    HEIGHT,
    SECOND_HEIGHT,
    SECOND_WIDTH,
    WIDTH,
    Backend,
    BareConfig,
    Retry,
    TestManager,
)

_MOD_KEYSYMS = {"super": 0xFFEB, "shift": 0xFFE1, "control": 0xFFE3, "alt": 0xFFE9}


@Retry(ignore_exceptions=(xcffib.ConnectionException,), return_on_fail=True)
def can_connect_x11(disp=":0", *, ok=None):
    if ok is not None and not ok():
        raise AssertionError()

    conn = xcffib.connect(display=disp)
    conn.disconnect()
    return True


def start_x11(args):
    """Start an X server that picks its own display, and return both

    With -displayfd the server chooses a free display itself, and reports it
    once it is ready. Choosing one beforehand is racy: two pytest-xdist workers
    can end up with the same one.
    """
    r, w = os.pipe()
    try:
        proc = subprocess.Popen([*args, "-displayfd", str(w)], pass_fds=[w])
    except BaseException:
        os.close(r)
        raise
    finally:
        os.close(w)
    with open(r) as f:
        if not select.select([f], [], [], 30)[0]:
            proc.kill()
            raise AssertionError(f"{args[0]} did not come up in time, killed: {proc.wait()}")
        display = f.readline().strip()
    if not display:
        raise AssertionError(f"Unable to start {args[0]}, quit with return code {proc.wait()}")
    return proc, f":{display}"


def stop_x11_server(proc):
    # SIGTERM, so that the server removes its own socket
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


@contextlib.contextmanager
def xvfb():
    proc, display = start_x11(["Xvfb", "-screen", "0", f"{WIDTH}x{HEIGHT}x16"])
    old = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = display
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = old
        stop_x11_server(proc)


@pytest.fixture(scope="session")
def display():  # noqa: F841
    with xvfb():
        yield os.environ["DISPLAY"]


def start_x11_and_poll_connection(args, display):
    proc = subprocess.Popen(args)

    if can_connect_x11(display, ok=lambda: proc.poll() is None):
        return proc

    # we weren't able to get a display up
    if proc.poll() is None:
        raise AssertionError(f"Unable to connect to running {args[0]}")
    else:
        raise AssertionError(
            f"Unable to start {args[0]}, quit with return code {proc.returncode}"
        )


def stop_x11(proc, display, display_file):
    # Kill xephyr only if it is running
    if proc is not None:
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    # clean up the lock file for the display we allocated
    try:
        display_file.close()
        os.remove(xcffib.testing.lock_path(int(display[1:])))
    except OSError:
        pass


class Xephyr:
    """Spawn Xephyr instance

    Set-up a Xephyr instance with the given parameters.  The Xephyr instance
    must be started, and then stopped.
    """

    def __init__(self, outputs, xoffset=None, xtrace=False):
        self.outputs = outputs
        if xoffset is None:
            self.xoffset = WIDTH
        else:
            self.xoffset = xoffset

        self.proc = None  # Handle to Xephyr instance, subprocess.Popen object
        self.display = None

        self.xtrace = xtrace
        self.xtrace_proc = None
        self.xtrace_display = None
        self.xtrace_display_file = None
        self.xephyr_display = None

    def __enter__(self):
        try:
            self.start_xephyr()
        except:  # noqa: E722
            self.stop_xephyr()
            raise

        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb):
        self.stop_xephyr()

    def start_xephyr(self):
        """Start Xephyr instance

        Starts the Xephyr instance and sets the `self.display` to the display
        which is used to setup the instance.
        """
        # build up arguments
        args = [
            "Xephyr",
            "-name",
            "qtile_test",
            "-ac",
            "-screen",
            f"{WIDTH}x{HEIGHT}",
        ]
        if self.outputs == 2:
            args.extend(
                [
                    "-origin",
                    f"{self.xoffset},0",
                    "-screen",
                    f"{SECOND_WIDTH}x{SECOND_HEIGHT}",
                ]
            )
            args.extend(["+xinerama"])
            args.extend(["-extension", "RANDR"])

        self.proc, self.display = start_x11(args)
        self.xephyr_display = self.display

        if self.xtrace:
            # because we run Xephyr without auth and xtrace requires auth, we
            # need to add some x11 auth here for the Xephyr display our xtrace
            # will fail:
            subprocess.check_call(["xauth", "generate", self.xephyr_display])
            display, self.xtrace_display_file = xcffib.testing.find_display()
            self.xtrace_display = f":{display}"
            self.display = self.xtrace_display
            args = [
                "xtrace",
                "--timestamps",
                "-k",
                "-d",
                self.xephyr_display,
                "-D",
                self.xtrace_display,
            ]
            self.xtrace_proc = start_x11_and_poll_connection(args, self.xtrace_display)

    def stop_xephyr(self):
        if self.proc is not None:
            stop_x11_server(self.proc)
        if self.xtrace:
            stop_x11(self.xtrace_proc, self.xtrace_display, self.xtrace_display_file)


@contextlib.contextmanager
def x11_environment(outputs, **kwargs):
    """This backend needs a Xephyr instance running"""
    with xvfb():
        with Xephyr(outputs, **kwargs) as x:
            yield x


@pytest.fixture(scope="function")
def xmanager(request, xephyr):
    """
    This replicates the `manager` fixture except that the x11 backend is hard-coded. We
    cannot simply parametrize the `backend_name` fixture module-wide because it gets
    parametrized by `pytest_generate_tests` in test/conftest.py and only one of these
    parametrize calls can be used.
    """
    config = getattr(request, "param", BareConfig)
    backend = XBackend({"DISPLAY": xephyr.display}, args=[xephyr.display])

    with TestManager(backend, request.config.getoption("--debuglog")) as manager:
        manager.display = xephyr.display
        manager.start(config)
        yield manager


@pytest.fixture(scope="function")
def xmanager_nospawn(request, xephyr):
    """
    This replicates the `manager` fixture except that the x11 backend is hard-coded. We
    cannot simply parametrize the `backend_name` fixture module-wide because it gets
    parametrized by `pytest_generate_tests` in test/conftest.py and only one of these
    parametrize calls can be used.
    """
    backend = XBackend({"DISPLAY": xephyr.display}, args=[xephyr.display])

    with TestManager(backend, request.config.getoption("--debuglog")) as manager:
        manager.display = xephyr.display
        yield manager


@pytest.fixture(scope="function")
def conn(xmanager):
    conn = Connection(xmanager.display)
    yield conn
    conn.finalize()


class XBackend(Backend):
    name = "x11"

    def __init__(self, env, args=()):
        self.env = env
        self.args = args
        self.core = Core
        self.manager = None

    @Retry(ignore_exceptions=(xcffib.ConnectionException,))
    def create(self):
        # the server resets when its last client disconnects, and refuses
        # connections while it does
        return super().create()

    @contextlib.contextmanager
    def _xtest(self):
        conn = Connection(self.env["DISPLAY"])
        root = conn.default_screen.root.wid
        xtest = conn.conn(xcffib.xtest.key)
        yield conn, root, xtest
        # A round trip rather than a flush: the server must have processed the
        # fake input before qtile is asked to sync, or the sync can overtake it.
        conn.conn.core.GetInputFocus().reply()
        self.manager.c.sync()
        conn.finalize()

    def fake_motion(self, x, y):
        """Move pointer to the specified coordinates"""
        with self._xtest() as (_, root, xtest):
            xtest.FakeInput(6, 0, xcffib.xproto.Time.CurrentTime, root, x, y, 0)

    # May be useful when testing multiple screens, since fake_motion gets stuck
    # crossing screen boundaries
    def warp_pointer(self, x, y):
        with self._xtest() as (conn, root, _):
            conn.conn.core.WarpPointer(
                xcffib.xproto.Window._None,
                root,
                0,
                0,
                0,
                0,
                x,
                y,
            )

    def fake_click(self, x, y):
        """Click at the specified coordinates"""
        with self._xtest() as (_, root, xtest):
            xtest.FakeInput(6, 0, xcffib.xproto.Time.CurrentTime, root, x, y, 0)
            xtest.FakeInput(4, 1, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)
            xtest.FakeInput(5, 1, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)

    def fake_button_press(self, button=1):
        with self._xtest() as (_, root, xtest):
            xtest.FakeInput(4, button, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)

    def fake_button_release(self, button=1):
        with self._xtest() as (_, root, xtest):
            xtest.FakeInput(5, button, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)

    def fake_key_press(self, keysym):
        with self._xtest() as (conn, root, xtest):
            keycode = conn.keysym_to_keycode(keysym)[0]
            xtest.FakeInput(2, keycode, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)

    def fake_key_release(self, keysym):
        with self._xtest() as (conn, root, xtest):
            keycode = conn.keysym_to_keycode(keysym)[0]
            xtest.FakeInput(3, keycode, xcffib.xproto.Time.CurrentTime, root, 0, 0, 0)

    def hold_modifier(self, name):
        self.fake_key_press(_MOD_KEYSYMS[name])

    def release_modifier(self, name):
        self.fake_key_release(_MOD_KEYSYMS[name])

    def fake_scroll(self, steps=1):
        button = 5 if steps > 0 else 4
        for _ in range(abs(steps)):
            self.fake_button_press(button)
            self.fake_button_release(button)

    def wait_for_xid(self, wid):
        """Wait for qtile to manage a window mapped by the test's own X connection"""
        self.manager.c.sync()
        wids = [w["id"] for w in self.manager.c.windows()]
        assert wid in wids, f"window {wid} has not appeared"

    def get_all_windows(self):
        """Get a list of all windows in ascending order of Z position

        Windows that are neither on screen nor known to qtile are skipped: a
        client that is connected but showing nothing (an idle ClientPool
        client, say) owns a few of those. Unmapped windows qtile does know
        about are kept, since a layout that shows one window at a time
        (Max) unmaps the rest and tests still expect to see them here.
        """
        known = {w["id"] for w in self.manager.c.windows()} if self.manager else set()
        conn = Connection(self.env["DISPLAY"])
        root = conn.default_screen.root.wid
        q = conn.conn.core.QueryTree(root).reply()
        # send every request before reading a reply, one round trip for all
        cookies = [(wid, conn.conn.core.GetWindowAttributes(wid)) for wid in q.children]
        wins = [
            wid
            for wid, cookie in cookies
            if wid in known or cookie.reply().map_state == xcffib.xproto.MapState.Viewable
        ]
        conn.finalize()
        return wins
