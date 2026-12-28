"""
This file contains various helpers and basic variables for the test suite.

Defining them here rather than in conftest.py avoids issues with circular imports
between test/conftest.py and test/backend/<backend>/conftest.py files.
"""

import atexit
import contextlib
import ctypes
import ctypes.util
import faulthandler
import functools
import gc
import itertools
import json
import logging
import multiprocessing
import os
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from abc import ABCMeta, abstractmethod
from pathlib import Path

import cffi.api

from libqtile import command, config, ipc, layout, pangocffi
from libqtile.backend import base
from libqtile.confreader import Config
from libqtile.core.manager import Qtile
from libqtile.lazy import lazy
from libqtile.log_utils import init_log, logger
from libqtile.resources import default_config

# the sizes for outputs
WIDTH = 800
HEIGHT = 600
SECOND_WIDTH = 640
SECOND_HEIGHT = 480

LOG_PIPE_BUFFER_SIZE = 128 * 1024

max_sleep = 5.0
sleep_time = 0.005

WINDOW_SCRIPT = Path(__file__).parent / "scripts" / "window.py"
XWINDOW_SCRIPT = WINDOW_SCRIPT.with_name("xwindow.py")

# test/scripts/window.py opens the fifo named by this environment variable and
# writes to it once its window has reached the display server. It is a path
# rather than an inherited fd because the window may be spawned by qtile itself
# (e.g. scratchpad dropdowns) rather than by the test.
READY_FIFO_ENV = "QTILE_TEST_READY_FIFO"
READY_DIR = Path(tempfile.mkdtemp(prefix="qtile-test-ready-"))
atexit.register(shutil.rmtree, READY_DIR, ignore_errors=True)
ready_ids = itertools.count()


def ready_fifo(name=None):
    """Return the path of a ready fifo for `name`, creating it if needed.

    Without a name, a fresh fifo is created.
    """
    if name is None:
        name = f"window-{next(ready_ids)}"
    path = READY_DIR / name
    if not path.exists():
        os.mkfifo(path)
    return path


def wait_for_ready(path, proc=None, timeout=10):
    """Wait until a window signals on the ready fifo `path`.

    If `proc` is given, fail as soon as that process exits without signalling.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    pidfd = os.pidfd_open(proc.pid) if proc is not None else None
    try:
        fds = [fd] if pidfd is None else [fd, pidfd]
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(f"{path} did not become ready in time")
            readable, _, _ = select.select(fds, [], [], remaining)
            if fd in readable:
                if not os.read(fd, 16):
                    raise AssertionError(f"{path} closed without signalling ready")
                return
            if pidfd in readable:
                raise AssertionError(
                    f"process exited (code {proc.wait()}) "
                    "before signalling that its window was ready"
                )
    finally:
        os.close(fd)
        if pidfd is not None:
            os.close(pidfd)


def window_argv(name, wm_class="TestWindow", wm_type="normal"):
    """Arguments for test/scripts/window.py"""
    return ["--name", wm_class, name, wm_type]


def window_args(name, wm_class="TestWindow", wm_type="normal"):
    """A command to run test/scripts/window.py"""
    return [sys.executable, WINDOW_SCRIPT.as_posix(), *window_argv(name, wm_class, wm_type)]


def window_command(name, **kwargs):
    """A shell command for qtile itself to spawn a test window

    Use TestManager.wait_for_window(name) to wait for the window. The ready
    fifo is passed via env(1), since the test doesn't control the environment.
    """
    env = f"{READY_FIFO_ENV}={ready_fifo(name).as_posix()}"
    return shlex.join(["env", env, *window_args(name, **kwargs)])


class Retry:
    def __init__(
        self,
        ignore_exceptions=(),
        dt=sleep_time,
        tmax=max_sleep,
        return_on_fail=False,
    ):
        self.ignore_exceptions = ignore_exceptions
        self.dt = dt
        self.tmax = tmax
        self.return_on_fail = return_on_fail
        self.last_failure = None

    def __call__(self, fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            tmax = time.time() + self.tmax
            dt = self.dt
            ignore_exceptions = self.ignore_exceptions

            while time.time() <= tmax:
                try:
                    return fn(*args, **kwargs)
                except ignore_exceptions as e:
                    self.last_failure = e
                except AssertionError:
                    break
                time.sleep(dt)
                dt *= 1.5
            if self.return_on_fail:
                return False
            else:
                raise self.last_failure

        return wrapper


class BareConfig(Config):
    auto_fullscreen = True
    groups = [config.Group("a"), config.Group("b"), config.Group("c"), config.Group("d")]
    layouts = [layout.stack.Stack(num_stacks=1), layout.stack.Stack(num_stacks=2)]
    floating_layout = default_config.floating_layout
    keys = [
        config.Key(
            ["control"],
            "k",
            lazy.layout.up(),
        ),
        config.Key(
            ["control"],
            "j",
            lazy.layout.down(),
        ),
    ]
    mouse = []
    screens = [config.Screen()]
    follow_mouse_focus = False
    reconfigure_screens = False


class Backend(metaclass=ABCMeta):
    """A base class to help set up backends passed to TestManager"""

    def __init__(self, env, args=()):
        self.env = env
        self.args = args

    def create(self):
        """This is used to instantiate the Core"""
        return self.core(*self.args)

    def configure(self, manager):
        """This is used to do any post-startup configuration with the manager"""

    @abstractmethod
    def fake_click(self, x, y):
        """Click at the specified coordinates"""

    @abstractmethod
    def get_all_windows(self):
        """Get a list of all windows in ascending order of Z position"""


class BlockingClient(ipc.Client):
    """An IPC client on a plain blocking socket

    ipc.Client starts and tears down an asyncio event loop for every message,
    and the tests send tens of thousands of them.
    """

    def send(self, msg):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10)
            try:
                sock.connect(self.socket_path)
            except (ConnectionRefusedError, FileNotFoundError):
                raise ipc.IPCError(f"Could not open {self.socket_path}")
            try:
                sock.sendall(ipc._IPC.pack(msg, is_json=self.is_json))
                sock.shutdown(socket.SHUT_WR)
                data = bytearray()
                while chunk := sock.recv(1 << 16):
                    data += chunk
            except TimeoutError:
                raise ipc.IPCError("Server not responding")
        return ipc._IPC.unpack(bytes(data), is_json=self.is_json)[0]


class CommandInterface(command.interface.IPCCommandInterface):
    """An IPC command interface that checks each command only once

    The interactive client asks qtile for its list of commands before every
    single call, only to raise SelectError early if the command is missing.
    Commands belong to classes, so what one qtile had the next one has too. If
    a layout or widget lacks a command that another had, qtile still says so,
    as a CommandError when the command is called.
    """

    known = set()

    def has_command(self, node, command):
        key = tuple(name for name, _ in node.selectors), command
        if key not in self.known:
            if not super().has_command(node, command):
                return False
            self.known.add(key)
        return True


@Retry(ignore_exceptions=(ipc.IPCError,), return_on_fail=True)
def can_connect_qtile(socket_path, *, ok=None):
    if ok is not None and not ok():
        raise AssertionError()

    ipc_client = BlockingClient(socket_path)
    ipc_command = command.interface.IPCCommandInterface(ipc_client)
    client = command.client.InteractiveCommandClient(ipc_command)
    val = client.status()
    if val == "OK":
        return True
    return False


class WindowZygote:
    """Client for `scripts/window.py --zygote`, which forks test windows

    Starting the interpreter and loading GTK is most of the cost of a test
    window, and the suite starts ~1800 of them. The zygote pays for it once.
    It is started on first use, and there is one per process, so one per
    pytest-xdist worker.
    """

    def __init__(self, script):
        self.script = script
        self.sock = None
        self.proc = None
        self.env = None
        self.statuses = {}

    def _start(self, env):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        # Requests only carry how a child's environment differs from this one
        self.env = env.copy()
        with theirs:
            self.proc = subprocess.Popen(
                [sys.executable, self.script.as_posix(), "--zygote", str(theirs.fileno())],
                env=self.env,
                pass_fds=[theirs.fileno()],
                stdin=subprocess.DEVNULL,
            )
        self.sock = ours

    def _receive(self):
        message, fds, _, _ = socket.recv_fds(self.sock, 1 << 16, 1)
        if not message:
            raise AssertionError("the test window zygote exited")
        reply = json.loads(message)
        if "status" in reply:
            self.statuses[reply["pid"]] = reply["status"]
        return reply, fds

    def spawn(self, argv, env, pipes=False):
        """Fork a `window.py` with `argv` and environment `env`

        With `pipes`, its stdin and stdout are pipes, as with
        `subprocess.Popen(stdin=PIPE, stdout=PIPE, text=True)`.
        """
        if self.sock is None:
            self._start(env)

        if pipes:
            stdin_r, stdin_w = os.pipe()
            stdout_r, stdout_w = os.pipe()
            stdio = [stdin_r, stdout_w, 2]
        else:
            stdio = [0, 1, 2]
        request = {
            "argv": [str(a) for a in argv],
            "env": {k: v for k, v in env.items() if self.env.get(k) != v},
            "unset": [k for k in self.env if k not in env],
        }
        socket.send_fds(self.sock, [json.dumps(request).encode()], stdio)

        reply, fds = self._receive()
        while "status" in reply:
            reply, fds = self._receive()
        # a status left over from an earlier child that had the same pid
        self.statuses.pop(reply["pid"], None)

        proc = ForkedWindow(self, reply["pid"], fds[0])
        if pipes:
            os.close(stdin_r)
            os.close(stdout_w)
            proc.stdin = open(stdin_w, "w", buffering=1)
            proc.stdout = open(stdout_r)
        return proc

    def exit_status(self, pid):
        """The exit status of the child `pid`, which must have exited"""
        while pid not in self.statuses:
            self._receive()
        return self.statuses.pop(pid)

    def close(self):
        if self.sock is not None:
            # shutdown, not just close: a forked qtile that is still around has
            # inherited this socket and would keep it open
            self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
            self.proc.wait()
            self.sock = self.proc = self.env = None
            self.statuses.clear()


class ForkedWindow:
    """A window process forked by WindowZygote, standing in for subprocess.Popen

    It is not our child, so it is watched through a pidfd, and its exit status
    comes from the zygote.
    """

    def __init__(self, zygote, pid, pidfd):
        self.zygote = zygote
        self.pid = pid
        self.pidfd = pidfd
        self.returncode = None
        self.stdin = None
        self.stdout = None

    def poll(self):
        if self.returncode is None and select.select([self.pidfd], [], [], 0)[0]:
            self._reap()
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            if not select.select([self.pidfd], [], [], timeout)[0]:
                raise subprocess.TimeoutExpired(f"window.py (pid {self.pid})", timeout)
            self._reap()
        return self.returncode

    def _reap(self):
        self.returncode = self.zygote.exit_status(self.pid)
        os.close(self.pidfd)

    def send_signal(self, sig):
        if self.returncode is None:
            # like Popen, ignore a process that has exited but is not reaped yet
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(self.pidfd, sig)

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.send_signal(signal.SIGKILL)


window_zygote = WindowZygote(WINDOW_SCRIPT)
atexit.register(window_zygote.close)

xwindow_zygote = WindowZygote(XWINDOW_SCRIPT)
atexit.register(xwindow_zygote.close)


class ClientPool:
    """A pool of pre-warmed `scripts/window.py` clients, forked by WindowZygote.

    The zygote makes a client cheap to start, but the child still has to
    connect to the display and realize a window. The pool gets that out of the
    way before a test asks: a replacement client is started as soon as one is
    handed out, so it warms up alongside the test that took its predecessor.

    Clients are pooled per display and window class, since GTK fixes the
    program class from `--name` when it is imported.
    """

    # Warm clients cost CPU up front. That is a win when cores are idle and a
    # loss when they are not, so a machine with few cores can set
    # QTILE_TEST_CLIENT_POOL=0 and go back to starting clients on demand.
    #
    # The pool is per process, so under pytest-xdist every worker has its own.
    # The default is a budget for the whole run rather than per worker: with
    # many workers the cores are already busy running tests, and a fixed size
    # each would multiply the idle clients by the worker count.
    size = int(
        os.environ.get(
            "QTILE_TEST_CLIENT_POOL",
            max(1, 4 // int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", 1))),
        )
    )

    def __init__(self):
        self.ready = {}

    @staticmethod
    def _key(env, wmclass):
        return (
            env.get("DISPLAY"),
            env.get("WAYLAND_DISPLAY"),
            env.get("GDK_BACKEND"),
            wmclass,
        )

    @staticmethod
    def _start(env, wmclass):
        return window_zygote.spawn(["--name", wmclass, "--prewarm"], env, pipes=True)

    def take(self, env, wmclass, args, extra_env=None):
        """Return a client process that is mapping a window with `args`.

        `extra_env` is applied to the client's environment once it is handed
        out, for what is only known per window (such as its ready fifo).
        """
        key = self._key(env, wmclass)
        # Clients of another display cannot be reused, and their server is
        # gone, so drop them rather than keep them warm.
        for stale in [k for k in self.ready if k[:2] != key[:2]]:
            self._drain(self.ready.pop(stale))
        queue = self.ready.setdefault(key, [])

        # A client whose X server has gone away is dead but still queued.
        proc = None
        while queue and proc is None:
            candidate = queue.pop(0)
            if candidate.poll() is None:
                proc = candidate
            else:
                candidate.stdin.close()
                candidate.stdout.close()
        if proc is None:
            proc = self._start(env, wmclass)
        # Refill first, so the new clients warm up while this test runs.
        while len(queue) < self.size:
            queue.append(self._start(env, wmclass))

        if proc.stdout.readline() != "READY\n":
            raise AssertionError("pooled test client did not start")
        message = {"args": args, "env": extra_env or {}}
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        proc.stdout.close()
        return proc

    @staticmethod
    def _drain(queue):
        for proc in queue:
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait()

    def close(self):
        for queue in self.ready.values():
            self._drain(queue)
        self.ready.clear()


client_pool = ClientPool()
atexit.register(client_pool.close)


def x11_drain(fd, dispatch, **kwargs):
    """drain_fd() for X11, which can ask the server instead of waiting

    drain_fd() considers the queue settled once it has been quiet for 20 ms.
    On X11 the reply to a request comes after every event that earlier requests
    caused, so round trip until one brings no new events. The second quiet round
    is for a client that has just exited: the server may only notice after
    answering us. A short wait remains for clients that react to an event.
    """
    core = dispatch.__self__
    handled = 0
    handle_event = core.handle_event

    def count(event):
        nonlocal handled
        handled += 1
        return handle_event(event)

    core.handle_event = count
    try:
        quiet = 0
        deadline = time.monotonic() + 1
        while quiet < 2 and time.monotonic() < deadline:
            before = handled
            core.conn.conn.core.GetInputFocus().reply()
            dispatch()
            quiet = quiet + 1 if handled == before else 0
    finally:
        del core.handle_event
    base_drain_fd(fd, dispatch, settle=0.002)


base_drain_fd = base.drain_fd


def run_qtile_command(*argv):
    """Run the `qtile` command line `argv`, and return its exit code and stdout

    This forks instead of starting an interpreter, so libqtile, and libcst for
    the migrations, are only imported once. It is still a process of its own:
    loading a config leaves modules behind.
    """
    from libqtile.scripts import main

    with tempfile.TemporaryFile() as out:

        def run():
            os.dup2(out.fileno(), 1)
            sys.stdout = open(1, "w", closefd=False)
            sys.argv = ["qtile", *map(str, argv)]
            main.main()
            sys.stdout.flush()

        # Not os.fork(): from Python 3.15 on it raises if warnings are errors,
        # as they are for our own modules, and pytest has other threads.
        proc = multiprocessing.get_context("fork").Process(target=run)
        proc.start()
        proc.join()
        out.seek(0)
        return proc.exitcode, out.read().decode()


class StartupCaches:
    """Do once, before forking, what every forked qtile would do again

    qtile only pays for these at startup, but the suite starts it ~900 times,
    each time from a pytest process that has never done them:

    - cffi parses every C type string it meets with pycparser, at ~5 ms each,
      and caches the result on the FFI object.
    - ctypes.util.find_library() runs ld and gcc.

    Each qtile reports the types it had to parse over a pipe, and we parse them
    here, so that the next one inherits them.
    """

    def __init__(self):
        self.pipe = None

    def before_fork(self):
        if self.pipe is None:
            r, w = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w, False)
            self.pipe = r, w
            ctypes.util.find_library = functools.cache(ctypes.util.find_library)
            ctypes.util.find_library("xcb-cursor")
        try:
            learnt = os.read(self.pipe[0], 1 << 16)
        except BlockingIOError:
            return
        # fork() keeps addresses, so an FFI object has the same id() on both sides
        ffis = {
            id(value): value
            for module in list(sys.modules.values())
            for value in list(getattr(module, "__dict__", {}).values())
            if type(value) is cffi.api.FFI
        }
        # typeof() holds a lock of the FFI object while it parses. If the garbage
        # collector ran in there and freed a pango layout, looking up
        # g_object_unref would wait for that same lock forever.
        gc_was_enabled = gc.isenabled()
        gc.disable()
        try:
            for line in learnt.splitlines():
                ffi_id, cdecl = json.loads(line)
                if ffi_id in ffis:
                    ffis[ffi_id].typeof(cdecl)
        finally:
            if gc_was_enabled:
                gc.enable()

    def in_child(self):
        """Report the C types that this process has to parse"""
        parse = cffi.api.FFI._typeof_locked

        def report(ffi, cdecl):
            if cdecl not in ffi._parsed_types:
                # The pipe is shared, but writes this small are atomic. If it is
                # full, the type is simply reported by a later qtile.
                with contextlib.suppress(BlockingIOError):
                    os.write(self.pipe[1], json.dumps([id(ffi), cdecl]).encode() + b"\n")
            return parse(ffi, cdecl)

        cffi.api.FFI._typeof_locked = report


startup_caches = StartupCaches()


class TestManager:
    """Spawn a Qtile instance

    Setup a Qtile server instance on the given display, with the given socket
    and log files.  The Qtile server must be started, and then stopped when it
    is done.  Windows can be spawned for the Qtile instance to interact with
    with various `.test_*` methods.
    """

    def __init__(self, backend, debug_log):
        self.backend = backend
        self.log_level = logging.DEBUG if debug_log else logging.INFO
        self.backend.manager = self

        self.proc = None
        self.c = None
        self.testwindows = []
        self.logspipe = None

    def timeout_handler(self, signum, frame):
        os.kill(self.proc.pid, signal.SIGUSR2)
        subprocess.run(["ps", "awfux"], stdout=sys.stderr)
        old = self._old_sigalrm_handler
        if callable(old):
            old(signum, frame)

    def __enter__(self):
        """Set up resources"""
        faulthandler.enable(all_threads=True)
        faulthandler.register(signal.SIGUSR2, all_threads=True)
        self._old_sigalrm_handler = signal.getsignal(signal.SIGALRM)
        signal.signal(signal.SIGALRM, self.timeout_handler)
        faulthandler.register(signal.SIGALRM, all_threads=True, chain=True)
        self._sockfile = tempfile.NamedTemporaryFile()
        self.sockfile = self._sockfile.name
        return self

    def __exit__(self, _exc_type, _exc_value, _exc_tb):
        """Clean up resources"""
        self.terminate()
        self._sockfile.close()
        if self.logspipe is not None:
            os.close(self.logspipe)

    def get_log_buffer(self):
        """Returns any logs that have been written to qtile's log buffer up to this point."""
        # default pipe size on linux is 64k. we probably won't write
        # 64k of logs, but in the event that we do, qtile will hang in
        # write(). but thanks to e1d2dab16903 ("switch semantics of sigusr2
        # to stack dumping") hopefully we will see it's hung in a log write and
        # look at this. if we do write 64k of logs, we can do some F_SETPIPE_SZ
        # fiddling with the buffer size to grow it to whatever github allows.
        return os.read(self.logspipe, 64 * 1024).decode("utf-8")

    def _drain_logs(self):
        if self.logspipe is None:
            return ""
        chunks = []
        while True:
            readable, _, _ = select.select([self.logspipe], [], [], 0)
            if not readable:
                break
            try:
                data = os.read(self.logspipe, 64 * 1024)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks).decode("utf-8", "replace")

    def _dump_logs(self, header):
        logs = self._drain_logs()
        if logs:
            print(f"{header}\n{logs}", file=sys.stderr)

    def start(self, config_class, no_spawn=False, state=None):
        # the x server emits a real ScreenChangeNotify shortly after startup;
        # debouncing it would fire the screen_change hook (and possibly
        # reconfigure_screens()) at an arbitrary point mid-test, so configs
        # that aren't explicitly testing the debounce opt out of it.
        if not hasattr(config_class, "screen_change_debounce_timeout"):
            config_class.screen_change_debounce_timeout = 0

        multiprocessing.set_start_method("fork", force=True)
        readlogs, writelogs = os.pipe()
        rpipe, wpipe = multiprocessing.Pipe()

        startup_caches.before_fork()

        class Server(ipc.Server):
            async def start(self):
                await super().start()
                wpipe.send(None)

        def run_qtile():
            try:
                rpipe.close()
                startup_caches.in_child()
                ipc.Server = Server
                os.close(readlogs)
                os.environ.pop("DISPLAY", None)
                os.environ.pop("WAYLAND_DISPLAY", None)
                init_log(self.log_level)

                formatter = logging.Formatter("%(levelname)s - %(message)s")
                handler = logging.StreamHandler(os.fdopen(writelogs, "w"))
                handler.setFormatter(formatter)
                logger.addHandler(handler)

                # We've just fork()ed from the pytest process. If that process
                # rendered any text (lots of the unit tests do), Pango spun up a
                # "[pango] fontcon" helper thread to load fonts, and fork() did
                # not copy it. Loading an as-yet-uncached font here would then
                # block forever in g_cond_wait waiting on that missing thread --
                # qtile would hang right after the compositor starts. Drop the
                # inherited font map so this process builds its own.
                pangocffi.reset_font_map()
                if self.backend.name == "x11":
                    base.drain_fd = x11_drain
                kore = self.backend.create()
                os.environ.update(self.backend.env)
                from libqtile.core.lifecycle import lifecycle

                Qtile(
                    kore,
                    config_class(),
                    socket_path=self.sockfile,
                    no_spawn=no_spawn,
                    state=state,
                ).loop()
                lifecycle._atexit()
            except Exception:
                wpipe.send(traceback.format_exc())
            finally:
                if os.environ.get("QTILE_LSAN_ENABLE"):
                    try:
                        # libasan must be loaded via LD_PRELOAD
                        lib = ctypes.CDLL(None)
                        getattr(lib, "__sanitizer_set_report_path")(b"lsan.log")
                        getattr(lib, "__lsan_do_recoverable_leak_check")()
                    except (OSError, AttributeError) as e:
                        print(f"error: {type(e).__name__}: {e}")
                        traceback.print_exc()
                wpipe.close()

        self.proc = multiprocessing.Process(target=run_qtile)
        self.proc.start()
        wpipe.close()
        os.close(writelogs)
        self.logspipe = readlogs

        # First, wait for the IPC server to start, or for a traceback
        try:
            error = "timed out"
            # Not max_sleep: a group that spawns something blocks qtile until
            # `qtile launch` has started, which takes seconds on a busy machine.
            # Giving up leaves the spawned window to all the tests that follow.
            if rpipe.poll(30):
                try:
                    error = rpipe.recv()
                except EOFError:
                    error = "qtile exited"
            if error is None:
                ipc_client = BlockingClient(self.sockfile)
                ipc_command = CommandInterface(ipc_client)
                self.c = command.client.InteractiveCommandClient(ipc_command)
                self.backend.configure(self)
                return
            self._dump_logs("qtile failed to start; captured std* output:")
            raise AssertionError(f"Error launching qtile, traceback:\n{error}")
        finally:
            rpipe.close()

    def create_manager(self, config_class):
        """Create a Qtile manager instance in this thread

        This should only be used when it is known that the manager will throw
        an error and the returned manager should not be started, otherwise this
        will likely block the thread.
        """
        init_log(self.log_level)
        kore = self.backend.create()
        config = config_class()
        for attr in dir(default_config):
            if not hasattr(config, attr):
                setattr(config, attr, getattr(default_config, attr))

        return Qtile(kore, config, socket_path=self.sockfile)

    def terminate(self):
        if self.proc is None:
            print("qtile is not alive", file=sys.stderr)
        else:
            # try to send SIGTERM and wait up to 10 sec to quit
            self.proc.terminate()
            self.proc.join(10)

            if self.proc.is_alive():
                # uh oh, we're hung somewhere. give it another second to print
                # some stack traces
                os.kill(self.proc.pid, signal.SIGUSR2)
                self.proc.join(1)
                print("Killing qtile forcefully", file=sys.stderr)
                # desperate times... this probably messes with multiprocessing...
                try:
                    os.kill(self.proc.pid, signal.SIGKILL)
                    self.proc.join()
                except OSError:
                    # The process may have died due to some other error
                    pass

            if self.proc.exitcode:
                print(f"qtile exited with exitcode: {self.proc.exitcode:d}", file=sys.stderr)
                self._dump_logs("qtile log output before exit:")

            self.proc = None

        # On Wayland qtile is the compositor, so pooled clients are connected
        # to it and die with it. The next compositor reuses the display name,
        # so they would not even look stale.
        if self.backend.name == "wayland":
            client_pool.close()

        for proc in self.testwindows[:]:
            proc.terminate()
            proc.wait()

            self.testwindows.remove(proc)

    def wait_for_window(self, name):
        """Wait for a window that qtile spawned using window_command(name)"""
        wait_for_ready(ready_fifo(name))
        self.c.sync()
        assert name in [w["name"] for w in self.c.windows()], f"no window named {name}"

    def create_window_process(self, *args, **kwargs):
        """Starts a program which opens a window

        Spawns a new subprocess for a command that opens a window, given by the
        arguments to this method. Waits for the process to signal that its
        window has reached the display server, and then checks that qtile
        manages a window belonging to that process (according to _NET_WM_PID on
        X11, or the client's credentials on Wayland).
        """
        if not args:
            raise AssertionError("Trying to run nothing! (missing arguments)")
        return self._start_window(lambda env: subprocess.Popen(args, env=env, **kwargs))

    def pooled_window(self, *argv):
        """Like fork_window(), with a client that is already warmed up"""

        def start(env):
            # the client was started before this window's fifo existed
            fifo = env.pop(READY_FIFO_ENV)
            return client_pool.take(env, argv[1], list(argv), {READY_FIFO_ENV: fifo})

        return self._start_window(start)

    def fork_window(self, *argv, pipes=False):
        """Like create_window_process(), for test/scripts/window.py `argv`

        The process is forked by the WindowZygote, which is much faster than
        starting it. With `pipes`, its stdin and stdout are text pipes.
        QTILE_TEST_FORK_WINDOWS=0 starts it as a plain subprocess instead.
        """
        if os.environ.get("QTILE_TEST_FORK_WINDOWS", "1") == "0":
            kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "text": True}
            return self.create_window_process(
                sys.executable, WINDOW_SCRIPT.as_posix(), *argv, **(kwargs if pipes else {})
            )
        return self._start_window(lambda env: window_zygote.spawn(argv, env, pipes))

    def _start_window(self, start):
        """Run `start(env)` to start a window process, and wait for its window"""
        before = {w["id"] for w in self.c.windows()}
        fifo = ready_fifo()
        # Ensure the client only uses the test display
        env = os.environ.copy()
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.update(self.backend.env)
        env[READY_FIFO_ENV] = fifo.as_posix()
        proc = start(env)
        self.testwindows.append(proc)

        try:
            wait_for_ready(fifo, proc)
        finally:
            fifo.unlink()

        self.c.sync()
        new = {w["id"] for w in self.c.windows()} - before
        pids = [int(self.c.window[wid].eval("self.get_pid()")) for wid in new]
        assert proc.pid in pids, f"no window for pid {proc.pid}"
        return proc

    def kill_window(self, proc):
        """Kill a window and check that qtile unmaps it

        Kills a window created by calling one of the `self.test*` methods,
        ensuring that qtile removes it from the `windows` attribute.
        """
        assert proc in self.testwindows, "Given process is not a spawned window"
        start = len(self.c.windows())
        proc.terminate()
        proc.wait()
        self.testwindows.remove(proc)

        self.c.sync()
        assert len(self.c.windows()) < start, "Window could not be killed..."

    def test_window(
        self,
        name,
        floating=False,
        wm_type="normal",
        new_title=None,
        urgent=False,
        export_sni=False,
        print_clicks=False,
    ):
        """
        Create a simple window in X or Wayland. If `floating` is True then the wmclass
        is set to "dialog", which triggers auto-floating based on `default_float_rules`.
        `wm_type` can be changed from "normal" to "notification", which creates a window
        that not only floats but does not grab focus.

        Setting `export_sni` to True will publish a simplified StatusNotifierItem interface
        on DBus.

        Windows created with this method must have their process killed explicitly, no
        matter what type they are.
        """
        os.environ.pop("GDK_BACKEND", None)
        wmclass = "dialog" if floating else "TestWindow"
        args = window_argv(name, wmclass, wm_type)
        if new_title:
            args += ["--new-title", new_title]
        if urgent:
            args.append("--urgent")
            # Set GDK_BACKEND to x11, since in wayland, the window requieres
            # of an input event which cannot be passed to the headless session
            os.environ["GDK_BACKEND"] = "x11"
        if export_sni:
            args.append("--export-sni-interface")
        if print_clicks:
            args.append("--print-clicks")
            # window.py exits on EOF on stdin in this mode, so give it a pipe

        plain = not (new_title or urgent or export_sni or print_clicks)
        if plain and self.backend.name == "x11":
            return self._start_window(lambda env: xwindow_zygote.spawn(args, env))

        # Pooled clients have already realized a window, and their stdin is
        # used up by the time they map one
        pooled = wm_type == "normal" and not urgent and not export_sni and not print_clicks
        if pooled and client_pool.size:
            return self.pooled_window(*args)
        return self.fork_window(*args, pipes=print_clicks)

    def test_notification(self, name="notification"):
        return self.test_window(name, wm_type="notification")

    def groupconsistency(self):
        groups = self.c.get_groups()
        screens = self.c.get_screens()
        seen = set()
        for g in groups.values():
            scrn = g["screen"]
            if scrn is not None:
                if scrn in seen:
                    raise AssertionError("Screen referenced from more than one group.")
                seen.add(scrn)
                assert screens[scrn]["group"] == g["name"]
        assert len(seen) == len(screens), "Not all screens had an attached group."


def assert_window_died(client, window_info):
    client.sync()
    wid = window_info["id"]
    assert wid not in set([x["id"] for x in client.windows()]), f"window {wid} still here"


def window_by_name(client, name):
    return client.window[{w["name"]: w["id"] for w in client.windows()}[name]]


def close_window(client, wid=None):
    """Close a window via window.kill() and wait until qtile has unmanaged it.

    kill() only asks the client to close itself (WM_DELETE_WINDOW /
    xdg_toplevel.close); the window goes away once that external process
    reacts. test/scripts/window.py round-trips with the display server after
    its window is destroyed and then exits, so wait for the process to exit
    (via a pidfd, since it may not be our child) and then sync() to process the
    resulting unmap.
    """
    win = client.window if wid is None else client.window[wid]
    info = win.info()
    pidfd = os.pidfd_open(int(win.eval("self.get_pid()")))
    try:
        win.kill()
        readable, _, _ = select.select([pidfd], [], [], 10)
        assert readable, f"window {info['id']}'s process did not exit after kill()"
    finally:
        os.close(pidfd)
    assert_window_died(client, info)
