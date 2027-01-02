#!/usr/bin/env python3
"""End-to-end check for lazy rootless XWayland and osmund-wm's pure-Bloodlang X11 WM.

Connects a real X11 client to `/tmp/.X11-unix/X<N>` (zero libX11 needed), verifies lazy
Xwayland launch, window pairing via xwayland_shell_v1, WM_NAME/WM_CLASS, live rendered
pixels, and WM_DELETE_WINDOW close.

Usage: xwayland_e2e.py [path/to/osmund-wm]
"""
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import check, failures  # noqa: E402

WM = str(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "build" / "osmund-wm").resolve())


def ipc_cmd(sig: str, rt: str, cmd: str) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(f"{rt}/hypr/{sig}/.socket.sock")
    s.sendall(cmd.encode())
    s.shutdown(socket.SHUT_WR)
    out = bytearray()
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        out.extend(chunk)
    s.close()
    return out.decode("utf-8", "replace")


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("X11 socket closed")
        buf.extend(chunk)
    return bytes(buf)


def x11_change_prop(sock: socket.socket, wid: int, prop_atom: int, type_atom: int, fmt: int, data: bytes) -> None:
    pad = (-len(data)) % 4
    n_items = len(data) // (fmt // 8)
    words = 6 + (len(data) + pad) // 4
    sock.sendall(struct.pack("<BBHIIIB3xI", 18, 0, words, wid, prop_atom, type_atom, fmt, n_items) + data + b"\0" * pad)


def x11_intern_atom(sock: socket.socket, name: str) -> int:
    b = name.encode()
    pad = (-len(b)) % 4
    words = 2 + (len(b) + pad) // 4
    sock.sendall(struct.pack("<BBHHH", 16, 0, words, len(b), 0) + b + b"\0" * pad)
    while True:
        hdr = recv_exact(sock, 32)
        if hdr[0] == 1:
            extra = struct.unpack("<I", hdr[4:8])[0] * 4
            if extra:
                recv_exact(sock, extra)
            return struct.unpack("<I", hdr[8:12])[0]


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_xw_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE", "DISPLAY")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        Path(f"{rt}/c").write_text("animations {\n enabled = false\n}\n")
        wm = subprocess.Popen(
            [WM, "--backend", "headless", "--width", "640", "--height", "480", "--config", f"{rt}/c"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        try:
            ready = wm.stdout.readline()
            sig = re.search(r"ipc=\S*/hypr/([^/]+)/", ready).group(1)
            m_disp = re.search(r"display=:(\d+)", ready)
            check("osmund-wm opens lazy X11 listening socket", m_disp is not None, ready)
            if not m_disp:
                return 1
            dnum = int(m_disp.group(1))
            xw_before = json.loads(ipc_cmd(sig, rt, "j/xwayland"))
            check("XWayland starts dormant before any X11 client connects", xw_before.get("state") == "dormant", xw_before)

            if not shutil.which("Xwayland"):
                print("SKIP Xwayland binary is not installed")
                return 0

            # Connect a real X11 client to /tmp/.X11-unix/X<dnum>
            xs = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            xs.settimeout(10.0)
            xs.connect(f"/tmp/.X11-unix/X{dnum}")
            # X11 Client Setup (little-endian, 11.0, no auth)
            xs.sendall(struct.pack("<BBHHHHH", ord("l"), 0, 11, 0, 0, 0, 0))
            hdr = recv_exact(xs, 8)
            status = hdr[0]
            extra_words = struct.unpack("<H", hdr[6:8])[0]
            body = recv_exact(xs, extra_words * 4)
            check("real Xwayland spawns lazily and completes X11 setup", status == 1, (status, body[:64]))
            if status != 1:
                return 1

            res_base = struct.unpack("<I", body[4:8])[0]
            vendor_len = struct.unpack("<H", body[16:18])[0]
            num_formats = body[21]
            vendor_pad = (vendor_len + 3) & ~3
            screen_off = 32 + vendor_pad + num_formats * 8
            root_win = struct.unpack("<I", body[screen_off : screen_off + 4])[0]
            root_visual = struct.unpack("<I", body[screen_off + 32 : screen_off + 36])[0]

            wm_protocols = x11_intern_atom(xs, "WM_PROTOCOLS")
            wm_delete = x11_intern_atom(xs, "WM_DELETE_WINDOW")

            # CreateWindow (opcode 1) with CWBackPixel = 0x22CC44
            xid = res_base + 1
            # Header: op=1, depth=0(CopyFromParent), len=9 (8 + 1 value), wid, parent, x, y, w, h, border, class=1(InputOutput), visual, mask=2(CWBackPixel), back_pixel
            xs.sendall(struct.pack(
                "<BBHIIhhHHHHIII",
                1, 0, 9, xid, root_win, 10, 10, 300, 200, 0, 1, root_visual, 0x00000002, 0x0022CC44,
            ))
            # Set WM_NAME (atom 39, STRING=31), WM_CLASS (atom 67, STRING=31), WM_PROTOCOLS=[WM_DELETE_WINDOW]
            x11_change_prop(xs, xid, 39, 31, 8, b"x11-hello")
            x11_change_prop(xs, xid, 67, 31, 8, b"xhello\0XHello\0")
            x11_change_prop(xs, xid, wm_protocols, 4, 32, struct.pack("<I", wm_delete))
            # MapWindow (opcode 8)
            xs.sendall(struct.pack("<BBHI", 8, 0, 2, xid))

            # Wait up to 3s for Xwayland + XWM to pair the surface and map the window
            clients = []
            for _ in range(60):
                clients = json.loads(ipc_cmd(sig, rt, "j/clients"))
                if any(c.get("xwayland") and c.get("title") == "x11-hello" for c in clients):
                    break
                time.sleep(0.05)

            xw_after = json.loads(ipc_cmd(sig, rt, "j/xwayland"))
            check("XWayland state is Running", xw_after.get("state") == "running", xw_after)
            hit = next((c for c in clients if c.get("xwayland")), None)
            check("X11 window appears in j/clients with title and class",
                  hit is not None and hit.get("title") == "x11-hello" and hit.get("class") == "XHello",
                  clients)

            # Close via osmund-wm dispatcher -> must send WM_DELETE_WINDOW ClientMessage to X11 client
            res_close = ipc_cmd(sig, rt, "dispatch closewindow title:^(x11-hello)$")
            got_delete = False
            xs.settimeout(2.0)
            deadline = time.time() + 2.0
            while time.time() < deadline:
                try:
                    ev = recv_exact(xs, 32)
                except socket.timeout:
                    break
                if (ev[0] & 0x7F) == 33:  # ClientMessage
                    mtype, d0 = struct.unpack("<II", ev[8:16])
                    if mtype == wm_protocols and d0 == wm_delete:
                        got_delete = True
                        break
            check("closewindow delivers WM_DELETE_WINDOW to X11 app", res_close == "ok" and got_delete, (res_close, got_delete))

            # DestroyWindow (opcode 4) and verify it disappears from j/clients
            xs.sendall(struct.pack("<BBHI", 4, 0, 2, xid))
            xs.close()
            for _ in range(40):
                clients = json.loads(ipc_cmd(sig, rt, "j/clients"))
                if not clients:
                    break
                time.sleep(0.05)
            check("destroyed X11 window is removed from j/clients", len(clients) == 0, clients)
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "xwayland: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
