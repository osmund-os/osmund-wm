#!/usr/bin/env python3
"""End-to-end check for osmund-wm's pure-Bloodlang seatd client against a mock seatd socket.

Usage: seatd_e2e.py [path/to/osmund-wm]
"""
import array
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

WM = str(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "build" / "osmund-wm").resolve())

CLIENT_OPEN_SEAT = 1
CLIENT_CLOSE_SEAT = 2
CLIENT_OPEN_DEVICE = 3
CLIENT_CLOSE_DEVICE = 4

SERVER_SEAT_OPENED = 0x8001
SERVER_SEAT_CLOSED = 0x8002
SERVER_DEVICE_OPENED = 0x8003
SERVER_DEVICE_CLOSED = 0x8004
SERVER_ENABLE_SEAT = 0x8006
SERVER_ERROR = 0xFFFF


def recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return b""
        buf.extend(chunk)
    return bytes(buf)


def send_pkt(conn: socket.socket, op: int, body: bytes = b"", fd: int | None = None) -> None:
    pkt = struct.pack("<HH", op, len(body)) + body
    if fd is None:
        conn.sendall(pkt)
    else:
        conn.sendmsg([pkt], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])


def run_mock_seatd(sock_path: str, seen: list, reject: bool = False) -> threading.Thread:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(2)
    srv.settimeout(10.0)

    def worker() -> None:
        try:
            conn, _ = srv.accept()
            conn.settimeout(5.0)
            dev_id = 1
            with conn:
                while True:
                    hdr = recv_exact(conn, 4)
                    if not hdr:
                        break
                    op, sz = struct.unpack("<HH", hdr)
                    body = recv_exact(conn, sz) if sz else b""
                    seen.append((op, body))
                    if op == CLIENT_OPEN_SEAT:
                        if reject:
                            send_pkt(conn, SERVER_ERROR, struct.pack("<i", 13))
                            break
                        name = b"seat0\0"
                        send_pkt(conn, SERVER_SEAT_OPENED, struct.pack("<H", len(name)) + name)
                        send_pkt(conn, SERVER_ENABLE_SEAT)
                    elif op == CLIENT_OPEN_DEVICE:
                        plen = struct.unpack("<H", body[:2])[0]
                        path = body[2 : 2 + plen].rstrip(b"\0").decode("utf-8", "replace")
                        seen.append(("open_path", path))
                        null_fd = os.open("/dev/null", os.O_RDWR)
                        try:
                            send_pkt(conn, SERVER_DEVICE_OPENED, struct.pack("<i", dev_id), fd=null_fd)
                        finally:
                            os.close(null_fd)
                        dev_id += 1
                    elif op == CLIENT_CLOSE_DEVICE:
                        send_pkt(conn, SERVER_DEVICE_CLOSED)
                    elif op == CLIENT_CLOSE_SEAT:
                        try:
                            send_pkt(conn, SERVER_SEAT_CLOSED)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        break
        finally:
            srv.close()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return t


def main() -> int:
    failures: list[str] = []

    def check(label: str, ok: bool, detail: object = "") -> None:
        if ok:
            print(f"PASS {label}")
        else:
            print(f"FAIL {label}: {detail}")
            failures.append(label)

    with tempfile.TemporaryDirectory(prefix="osw_seatd_") as rt:
        os.chmod(rt, 0o700)
        sock_ok = f"{rt}/seatd.sock"
        seen: list = []
        t = run_mock_seatd(sock_ok, seen, reject=False)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(
            XDG_RUNTIME_DIR=rt,
            HOME=rt,
            DBUS_SYSTEM_BUS_ADDRESS="unix:path=/nonexistent/dbus",
            LIBSEAT_BACKEND="seatd",
            SEATD_SOCK=sock_ok,
        )
        r = subprocess.run([WM, "--backend", "drm"], env=env, capture_output=True, text=True, timeout=15)
        t.join(timeout=5)
        ops = [x[0] for x in seen if isinstance(x[0], int)]
        opened_paths = [x[1] for x in seen if x[0] == "open_path"]
        check("seatd handshake opens seat", CLIENT_OPEN_SEAT in ops, (ops, r.stderr))
        check("seatd closes seat cleanly on exit", CLIENT_CLOSE_SEAT in ops, (ops, r.stderr))
        if Path("/sys/class/drm/card0/dev").exists() or Path("/sys/class/drm/card1/dev").exists():
            check("seatd opens and releases DRM card devices", CLIENT_OPEN_DEVICE in ops and CLIENT_CLOSE_DEVICE in ops and any(p.startswith("/dev/dri/card") for p in opened_paths), (ops, opened_paths))
        check("exits cleanly when mock DRM device has no screens", r.returncode == 1 and "no usable screen" in r.stderr, (r.returncode, r.stderr))

        sock_err = f"{rt}/seatd-err.sock"
        seen_err: list = []
        t2 = run_mock_seatd(sock_err, seen_err, reject=True)
        env["SEATD_SOCK"] = sock_err
        r2 = subprocess.run([WM, "--backend", "drm"], env=env, capture_output=True, text=True, timeout=15)
        t2.join(timeout=5)
        check("seatd error fails closed with seat error message", r2.returncode == 1 and "cannot control this login session" in r2.stderr, (r2.returncode, r2.stderr))

    print("FAILED: " + ", ".join(failures) if failures else "seatd: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
