# SPDX-License-Identifier: MIT
"""Messages between `ns2ds5 config` and a running relay: both ends of the socket.
What can be asked is in remote.py.

Protocol: a Unix stream socket, one JSON object per line each way.
Requests carry "cmd"; every request gets exactly one reply with "ok" (and "re"
naming the cmd). Unsolicited messages carry "ev" instead (state stream, pad
presses, pad list changes).

The server is non-blocking and polled from the relay loop -- no threads, so
the relay's SDL and uhid handling stay single-threaded.
"""
import json
import os
import select
import socket
import time

RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/ns2ds5-{os.getuid()}",
                           "ns2ds5")
DEFAULT_PATH = os.path.join(RUNTIME_DIR, "control.sock")
MAX_LINE = 1 << 16
REPLY_TIMEOUT = 2.0


class Refused(Exception):
    """A request that cannot be done, with the reason as shown to the user."""


class Client:
    def __init__(self, sock):
        self.sock = sock
        self.rbuf = b""
        self.wbuf = b""
        self.watch = False       # wants {"ev": "state"} messages
        self.identify = False    # wants {"ev": "press"} from every pad

    def send(self, obj):
        self.wbuf += json.dumps(obj, separators=(",", ":")).encode() + b"\n"
        # A client that stops reading must not grow us without bound.
        if len(self.wbuf) > 4 * MAX_LINE:
            raise ConnectionError("client not reading")


class Server:
    """handler(client, request) -> reply dict. Replies get "ok": True unless
    they set it; an exception becomes {"ok": False, "error": ...}."""

    def __init__(self, path, handler):
        self.path = path
        self.handler = handler
        self.clients = []
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        if os.path.exists(path):
            # A live relay answers; a stale socket from a crash does not.
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                if probe.connect_ex(path) == 0:
                    raise RuntimeError(f"another relay is already running ({path})")
            os.unlink(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        os.chmod(path, 0o600)
        self.sock.listen(4)
        self.sock.setblocking(False)

    def poll(self):
        """Accept, read, dispatch and flush without blocking."""
        while True:
            try:
                s, _ = self.sock.accept()
            except BlockingIOError:
                break
            s.setblocking(False)
            self.clients.append(Client(s))
        for c in list(self.clients):
            try:
                self._read(c)
                self._flush(c)
            except (OSError, ConnectionError, ValueError):
                self._drop(c)

    def _read(self, c):
        while True:
            try:
                data = c.sock.recv(65536)
            except BlockingIOError:
                return
            if not data:
                raise ConnectionError("closed")
            c.rbuf += data
            if len(c.rbuf) > MAX_LINE and b"\n" not in c.rbuf:
                raise ValueError("line too long")
            while b"\n" in c.rbuf:
                line, c.rbuf = c.rbuf.split(b"\n", 1)
                if line.strip():
                    self._dispatch(c, line)

    def _dispatch(self, c, line):
        try:
            req = json.loads(line)
            cmd = req["cmd"]
        except (ValueError, KeyError, TypeError):
            c.send({"ok": False, "error": "bad request"})
            return
        try:
            reply = self.handler(c, req) or {}
            reply.setdefault("ok", True)
        except Refused as e:
            reply = {"ok": False, "error": str(e)}
        except Exception as e:                      # report, don't kill the relay
            reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        reply["re"] = cmd
        c.send(reply)

    def _flush(self, c):
        while c.wbuf:
            try:
                n = c.sock.send(c.wbuf)
            except BlockingIOError:
                return
            c.wbuf = c.wbuf[n:]

    def _drop(self, c):
        c.sock.close()
        self.clients.remove(c)

    def broadcast(self, obj, want=lambda c: True):
        for c in list(self.clients):
            if want(c):
                try:
                    c.send(obj)
                except ConnectionError:
                    self._drop(c)

    def close(self):
        for c in list(self.clients):
            self._drop(c)
        self.sock.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


class Connection:
    """The config tool's end. Requests wait for their reply; events that arrive
    meanwhile are kept for poll_events()."""

    def __init__(self, path=DEFAULT_PATH):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self.buf = b""
        self.events = []

    def fileno(self):
        return self.sock.fileno()

    def _receive(self, timeout):
        """The next messages; none if the time ran out."""
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65536)
        except (BlockingIOError, TimeoutError):
            return []
        if not data:
            raise ConnectionError("relay went away")
        *lines, self.buf = (self.buf + data).split(b"\n")
        return [json.loads(line) for line in lines]

    def request(self, cmd, **kw):
        self.sock.settimeout(REPLY_TIMEOUT)
        self.sock.sendall(json.dumps(dict(kw, cmd=cmd)).encode() + b"\n")
        deadline = time.monotonic() + REPLY_TIMEOUT
        reply = None
        while reply is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"relay did not answer {cmd!r}")
            for msg in self._receive(left):
                if "ev" in msg:
                    self.events.append(msg)
                elif msg.get("re") == cmd:
                    reply = msg
        return reply

    def poll_events(self):
        """Every event received so far, without blocking."""
        while select.select([self.sock], [], [], 0)[0]:
            self.events += [m for m in self._receive(0) if "ev" in m]
        events, self.events = self.events, []
        return events

    def close(self):
        self.sock.close()
