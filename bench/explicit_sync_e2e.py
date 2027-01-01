#!/usr/bin/env python3
"""End-to-end check of wp_linux_drm_syncobj_v1 against a headless osmund-wm.

The client drives a real DRM timeline itself, so every step is deterministic:
  1. a frame whose acquire point has not signalled is not shown, and other clients keep working
  2. it is shown once the point signals
  3. its release point signals when the next buffer replaces it, not before
  4. invalid commits are protocol errors
  5. a client that dies with an unsignalled acquire point does no harm

Exits 77 (skipped) when no render node supports timelines, as on CI runners.
Usage: explicit_sync_e2e.py [path/to/osmund-wm]
"""
import array
import fcntl
import glob
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
W, H = 1920, 1080
RED, GREEN, BLUE = 0xFFFF0000, 0xFF00FF00, 0xFF0000FF


def iowr(nr: int, size: int) -> int:
    return (3 << 30) | (size << 16) | (0x64 << 8) | nr


class Timeline:
    """A DRM syncobj timeline created and signalled by this script."""

    def __init__(self, node: int) -> None:
        self.node = node
        self.handle = struct.unpack("II", fcntl.ioctl(node, iowr(0xBF, 8), struct.pack("II", 0, 0)))[0]

    def export(self) -> int:
        return struct.unpack("IIiI", fcntl.ioctl(self.node, iowr(0xC1, 16), struct.pack("IIiI", self.handle, 0, -1, 0)))[2]

    def _array(self, nr: int, point: int) -> int:
        hs, ps = array.array("I", [self.handle]), array.array("Q", [point])
        fcntl.ioctl(self.node, iowr(nr, 24), struct.pack("QQII", hs.buffer_info()[0], ps.buffer_info()[0], 1, 0))
        return ps[0]

    def signal(self, point: int) -> None:
        self._array(0xCD, point)

    def value(self) -> int:
        return self._array(0xCB, 0)


def open_node() -> int | None:
    for path in sorted(glob.glob("/dev/dri/renderD*")):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            if struct.unpack("QQ", fcntl.ioctl(fd, iowr(0x0C, 16), struct.pack("QQ", 0x14, 0)))[1] == 1:
                return fd
            os.close(fd)
        except OSError:
            continue
    return None


class Client:
    """Just enough Wayland to map a fullscreen window with dmabuf buffers and explicit sync."""

    def __init__(self, path: str) -> None:
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(path)
        self.s.settimeout(3)
        self.next, self.buf, self.error, self.globals = 2, b"", None, {}
        self.events: list[tuple[int, int, bytes]] = []
        self.reg = self.new()
        self.req(1, 1, struct.pack("<I", self.reg))
        self.roundtrip()

    def new(self) -> int:
        self.next += 1
        return self.next - 1

    def req(self, obj: int, op: int, data: bytes = b"", fd: int | None = None) -> None:
        msg = struct.pack("<II", obj, (8 + len(data)) << 16 | op) + data
        anc = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))] if fd is not None else []
        self.s.sendmsg([msg], anc)

    def pump(self) -> bool:
        try:
            data = self.s.recv(65536)
        except (TimeoutError, ConnectionResetError):
            return False
        if not data:
            return False
        self.buf += data
        while len(self.buf) >= 8:
            obj, head = struct.unpack("<II", self.buf[:8])
            if len(self.buf) < head >> 16:
                break
            body, self.buf = self.buf[8 : head >> 16], self.buf[head >> 16 :]
            op = head & 0xFFFF
            if obj == 1 and op == 0:
                self.error = struct.unpack("<II", body[:8])
            elif obj == self.reg and op == 0:
                name, n = struct.unpack("<II", body[:8])
                self.globals[body[8 : 8 + n - 1].decode()] = name
            self.events.append((obj, op, body))
        return True

    def roundtrip(self) -> bool:
        cb = self.new()
        self.req(1, 0, struct.pack("<I", cb))
        while not any(e[0] == cb for e in self.events):
            if not self.pump():
                return False
        return True

    def bind(self, iface: str, ver: int) -> int:
        oid, raw = self.new(), iface.encode() + b"\0"
        self.req(self.reg, 0, struct.pack("<II", self.globals[iface], len(raw)) + raw + b"\0" * (-len(raw) % 4) + struct.pack("<II", ver, oid))
        return oid

    def map_window(self) -> None:
        comp, base = self.bind("wl_compositor", 4), self.bind("xdg_wm_base", 1)
        self.dmabuf = self.bind("zwp_linux_dmabuf_v1", 3)
        self.surf, xs, top = self.new(), self.new(), self.new()
        self.req(comp, 0, struct.pack("<I", self.surf))
        self.req(base, 2, struct.pack("<II", xs, self.surf))
        self.req(xs, 1, struct.pack("<I", top))
        self.req(self.surf, 6)
        while not (serial := next((b for o, op, b in self.events if o == xs and op == 0), None)):
            assert self.pump(), "no xdg_surface.configure"
        self.req(xs, 4, serial)
        self.sync = self.bind("wp_linux_drm_syncobj_manager_v1", 1)
        self.ssurf = self.new()
        self.req(self.sync, 1, struct.pack("<II", self.ssurf, self.surf))

    def timeline(self, t: Timeline) -> int:
        oid, fd = self.new(), t.export()
        self.req(self.sync, 2, struct.pack("<I", oid), fd)
        os.close(fd)
        return oid

    def buffer(self, argb: int) -> int:
        fd = os.memfd_create("px")  # the compositor maps the plane, so a memfd stands in for a linear dmabuf
        os.write(fd, struct.pack("<I", argb) * (W * H))
        params, buf = self.new(), self.new()
        self.req(self.dmabuf, 1, struct.pack("<I", params))
        self.req(params, 1, struct.pack("<IIIII", 0, 0, W * 4, 0, 0), fd)
        self.req(params, 3, struct.pack("<IiiII", buf, W, H, 0x34325258, 0))
        os.close(fd)
        return buf

    def commit(self, buf: int | None, acquire: tuple[int, int] | None, release: tuple[int, int] | None) -> None:
        for op, p in ((1, acquire), (2, release)):
            if p:
                self.req(self.ssurf, op, struct.pack("<III", p[0], p[1] >> 32, p[1] & 0xFFFFFFFF))
        if buf is not None:
            self.req(self.surf, 1, struct.pack("<Iii", buf, 0, 0))
            self.req(self.surf, 2, struct.pack("<iiii", 0, 0, W, H))
        self.req(self.surf, 6)


def main() -> int:
    node = open_node()
    if node is None:
        print("SKIP: no render node with timeline syncobj support")
        return 77
    failures: list[str] = []

    def check(name: str, ok: bool, info: object = "") -> None:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory(prefix="osw_sync_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", str(W), "--height", str(H)], env=env, stdout=subprocess.PIPE, text=True)
        try:
            ready = wm.stdout.readline()
            ipc_path = re.search(r"ipc=(\S*)", ready).group(1)
            wl_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1)

            def centre() -> int:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(5)
                s.connect(ipc_path)
                s.sendall(b"j/readback")
                out = b""
                while chunk := s.recv(65536):
                    out += chunk
                return json.loads(out)["center_argb"]

            def wait_for(cond, secs: float = 2.0) -> bool:
                end = time.monotonic() + secs
                while time.monotonic() < end:
                    if cond():
                        return True
                    time.sleep(0.01)
                return False

            c = Client(wl_path)
            if "wp_linux_drm_syncobj_manager_v1" not in c.globals:
                print("FAIL explicit sync is not advertised")
                return 1
            c.map_window()
            acq, rel = Timeline(node), Timeline(node)
            ta, tr = c.timeline(acq), c.timeline(rel)
            red, green, blue = c.buffer(RED), c.buffer(GREEN), c.buffer(BLUE)

            acq.signal(1)
            c.commit(red, (ta, 1), (tr, 1))
            check("a ready frame is shown", wait_for(lambda: centre() == RED), hex(centre()))
            check("its buffer is not released while on screen", rel.value() == 0, rel.value())

            c.commit(green, (ta, 2), (tr, 2))
            time.sleep(0.3)
            check("an unfinished frame is not shown", centre() == RED, hex(centre()))
            check("nor is the old buffer released", rel.value() == 0, rel.value())
            other = Client(wl_path)
            check("other clients keep working meanwhile", other.roundtrip())
            cpu0 = sum(map(int, Path(f"/proc/{wm.pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]))
            time.sleep(0.5)
            cpu1 = sum(map(int, Path(f"/proc/{wm.pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]))
            check("waiting uses no CPU", cpu1 - cpu0 <= 1, f"{cpu1 - cpu0} ticks in 0.5 s")

            acq.signal(2)
            check("the frame appears once its GPU work is done", wait_for(lambda: centre() == GREEN), hex(centre()))
            check("the replaced buffer is released", wait_for(lambda: rel.value() == 1), rel.value())

            # The client may destroy its timeline object while a point on it is still pending
            c.req(tr, 0)
            acq.signal(3)
            tr2 = c.timeline(rel)
            c.commit(blue, (ta, 3), (tr2, 3))
            check("a point outlives its timeline object", wait_for(lambda: rel.value() == 2), rel.value())
            c.commit(None, None, None)
            check("a commit without a buffer needs no points", c.roundtrip() and c.error is None, c.error)
            c.req(c.surf, 0)
            check("destroying the surface releases its buffer", wait_for(lambda: rel.value() == 3), rel.value())

            def expect_error(name: str, code: int, points) -> None:
                e = Client(wl_path)
                e.map_window()
                a, r = Timeline(node), Timeline(node)
                a.signal(9)
                ea, er = e.timeline(a), e.timeline(r)
                e.commit(*points(e, ea, er))
                e.roundtrip()
                check(f"{name} is a protocol error", e.error == (e.ssurf, code), e.error)

            expect_error("a missing acquire point", 4, lambda e, a, r: (e.buffer(RED), None, (r, 1)))
            expect_error("a missing release point", 5, lambda e, a, r: (e.buffer(RED), (a, 1), None))
            expect_error("acquire at or after release", 6, lambda e, a, r: (e.buffer(RED), (a, 5), (a, 5)))
            expect_error("points without a buffer", 3, lambda e, a, r: (None, (a, 1), (r, 1)))

            d = Client(wl_path)
            d.map_window()
            never = Timeline(node)
            tn = d.timeline(never)
            d.commit(d.buffer(RED), (tn, 1), (tn, 2))
            time.sleep(0.1)
            d.s.close()
            fresh = Client(wl_path)
            check("a client that dies while waiting does no harm", fresh.roundtrip() and wm.poll() is None)
            fds = len(os.listdir(f"/proc/{wm.pid}/fd"))
            for _ in range(20):
                t = Client(wl_path)
                t.map_window()
                x = Timeline(node)
                x.signal(1)
                tx = t.timeline(x)
                t.commit(t.buffer(RED), (tx, 1), (tx, 2))
                t.roundtrip()
                t.s.close()
            check("no fd leak over 20 clients", wait_for(lambda: len(os.listdir(f"/proc/{wm.pid}/fd")) <= fds), f"{fds} -> {len(os.listdir(f'/proc/{wm.pid}/fd'))}")
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print(f"{'FAILED: ' + ', '.join(failures) if failures else 'explicit sync: all checks passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
