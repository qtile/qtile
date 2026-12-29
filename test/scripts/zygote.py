"""Fork server shared by the test window scripts"""

import json
import os
import select
import signal as signals
import socket
import sys
import traceback


def zygote(fd, main):
    """Fork a window for every request received on the socket `fd`

    Starting the interpreter and loading libraries is most of the cost of a
    window, and the test suite starts ~1800 of them, so the zygote does all of
    it once and then forks. `main(argv)` is what runs in each child. The zygote
    holds no connection to a display server, so its children work with
    whichever one the request names, including a compositor started later.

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
                run_child(request, fds, main)
            for stdio in fds:
                os.close(stdio)
            pidfd = os.pidfd_open(pid)
            children[pidfd] = pid
            socket.send_fds(sock, [json.dumps({"pid": pid}).encode()], [pidfd])


def run_child(request, stdio, main):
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
