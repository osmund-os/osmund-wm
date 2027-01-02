#!/usr/bin/env python3
"""End-to-end check for the Wayland protocols xdg-desktop-portal-osmund uses:
  1. ext_output_image_capture_source_manager_v1 + ext_image_copy_capture_manager_v1 (unfocused monitor)
  2. ext_foreign_toplevel_image_capture_source_manager_v1 + ext_image_copy_capture_manager_v1 (specific window)
  3. hyprland_global_shortcuts_manager_v1 (register_shortcut + pressed/released)

Usage: portal_e2e.py [path/to/osmund-wm]
"""
import json
import mmap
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import check, failures  # noqa: E402
from layers_e2e import Panels  # noqa: E402

WM = str(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "build" / "osmund-wm").resolve())


def wl_str(s: str) -> bytes:
    b = s.encode() + b"\0"
    return struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4)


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


def make_shm_capture_buf(c: Panels, w: int, h: int) -> tuple[int, mmap.mmap]:
    stride = w * 4
    size = stride * h
    fd = os.memfd_create("portal_cap")
    os.ftruncate(fd, size)
    mem = mmap.mmap(fd, size)
    pool = c.new()
    c.req(c.shm, 0, struct.pack("<Ii", pool, size), fd=fd)
    os.close(fd)
    buf = c.new()
    c.req(pool, 0, struct.pack("<Iiiiii", buf, 0, w, h, stride, 1))
    return buf, mem


def capture_session(c: Panels, mgr: int, src: int, opts: int = 0) -> tuple[int, int, int, list[int]]:
    sess = c.new()
    c.req(mgr, 0, struct.pack("<III", sess, src, opts))
    c.roundtrip()
    c.roundtrip()
    bw, bh = 0, 0
    for o, op, body in c.events:
        if o == sess and op == 0 and len(body) >= 8:
            bw, bh = struct.unpack("<II", body[:8])
    if bw <= 0 or bh <= 0:
        return 0, 0, 0, []
    buf, mem = make_shm_capture_buf(c, bw, bh)
    frame = c.new()
    c.req(sess, 0, struct.pack("<I", frame))
    c.req(frame, 1, struct.pack("<I", buf))
    c.req(frame, 2, struct.pack("<iiii", 0, 0, bw, bh))
    c.req(frame, 3, b"")
    c.roundtrip()
    c.roundtrip()
    ops = [op for o, op, _ in c.events if o == frame]
    mid = ((bh // 2) * bw + (bw // 2)) * 4
    px = struct.unpack("<I", mem[mid : mid + 4])[0] & 0xFFFFFF
    mem.close()
    c.req(frame, 0, b"")
    c.req(sess, 1, b"")
    return bw, bh, px, ops


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_portal_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        Path(f"{rt}/c").write_text(
            "animations {\n enabled = false\n}\n"
            "general {\n gaps_in = 0\n gaps_out = 0\n border_size = 0\n}\n"
            "bind = SUPER, P, global, org.osmund.PortalTest:push_to_talk\n"
        )
        wm = subprocess.Popen(
            [WM, "--backend", "headless", "--width", "320", "--height", "240", "--config", f"{rt}/c"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        try:
            ready = wm.stdout.readline()
            wl_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1)
            sig = re.search(r"ipc=\S*/hypr/([^/]+)/", ready).group(1)

            # Add a second monitor RIGHT-1 (400x300)
            ipc_cmd(sig, rt, "output create RIGHT-1, 400x300@60, auto, 1")
            time.sleep(0.1)

            # Open a RED window on HEADLESS-1 and a BLUE window on RIGHT-1
            red_app = Panels(wl_path)
            red_app.setup()
            s_red = red_app.toplevel()
            red_app.req(s_red + 2, 2, wl_str("red-win"))
            red_app.show(s_red, red_app.shm_buffer(160, 120, 1, lambda x, y: 0xFFCC2222), 160, 120)
            red_app.roundtrip()

            ipc_cmd(sig, rt, "dispatch focusmonitor RIGHT-1")
            blue_app = Panels(wl_path)
            blue_app.setup()
            s_blue = blue_app.toplevel()
            blue_app.req(s_blue + 2, 2, wl_str("blue-win"))
            blue_app.show(s_blue, blue_app.shm_buffer(400, 300, 1, lambda x, y: 0xFF2244CC), 400, 300)
            blue_app.roundtrip()

            # Focus back to HEADLESS-1 so RIGHT-1 is unfocused
            ipc_cmd(sig, rt, "dispatch focusmonitor HEADLESS-1")
            time.sleep(0.1)

            portal = Panels(wl_path)
            portal.setup()
            check("advertises output & toplevel image capture source managers",
                  "ext_output_image_capture_source_manager_v1" in portal.globals
                  and "ext_foreign_toplevel_image_capture_source_manager_v1" in portal.globals
                  and "ext_image_copy_capture_manager_v1" in portal.globals,
                  sorted(portal.globals.keys()))

            # Bind all wl_outputs and find RIGHT-1 (400x200)
            out_mgr = portal.bind("ext_output_image_capture_source_manager_v1", 1)
            win_mgr = portal.bind("ext_foreign_toplevel_image_capture_source_manager_v1", 1)
            cap_mgr = portal.bind("ext_image_copy_capture_manager_v1", 1)
            tl_list = portal.bind("ext_foreign_toplevel_list_v1", 1)
            gs_mgr = portal.bind("hyprland_global_shortcuts_manager_v1", 1)

            # Bind every advertised wl_output via a fresh registry
            reg2 = portal.new()
            portal.req(1, 1, struct.pack("<I", reg2))
            portal.roundtrip()
            outputs = []
            for o, op, body in list(portal.events):
                if o == reg2 and op == 0 and len(body) >= 8:
                    name, nlen = struct.unpack("<II", body[:8])
                    iface = body[8 : 8 + nlen].rstrip(b"\0").decode("utf-8", "replace")
                    off = 8 + ((nlen + 3) & ~3)
                    ver = struct.unpack("<I", body[off : off + 4])[0]
                    if iface == "wl_output":
                        oid = portal.new()
                        portal.req(reg2, 0, struct.pack("<I", name) + wl_str("wl_output") + struct.pack("<II", min(ver, 4), oid))
                        outputs.append(oid)
            portal.roundtrip()
            portal.roundtrip()

            right_out = 0
            for o, op, body in portal.events:
                if o in outputs and op == 4:  # wl_output.name
                    nlen = struct.unpack("<I", body[:4])[0]
                    oname = body[4 : 4 + nlen].rstrip(b"\0").decode("utf-8", "replace")
                    if oname == "RIGHT-1":
                        right_out = o
            check("found RIGHT-1 wl_output", right_out != 0, outputs)

            # 1. Capture unfocused RIGHT-1 via ext_output_image_capture_source_manager_v1
            src_out = portal.new()
            portal.req(out_mgr, 0, struct.pack("<II", src_out, right_out))
            bw, bh, px, fops = capture_session(portal, cap_mgr, src_out, opts=0)
            check("output image copy captures unfocused RIGHT-1 at its size with blue pixels",
                  (bw, bh) == (400, 300) and px == 0x2244CC and 0 in fops and 1 in fops and 2 in fops and 3 in fops,
                  (bw, bh, hex(px), fops))

            # 2. Capture red-win via ext_foreign_toplevel_image_capture_source_manager_v1
            handles: dict[int, str] = {}
            for o, op, body in portal.events:
                if o == tl_list and op == 0 and len(body) >= 4:
                    handles[struct.unpack("<I", body[:4])[0]] = ""
            for o, op, body in portal.events:
                if o in handles and op == 2 and len(body) >= 4:  # title (opcode 2)
                    nlen = struct.unpack("<I", body[:4])[0]
                    handles[o] = body[4 : 4 + nlen].rstrip(b"\0").decode("utf-8", "replace")
            red_handle = next((h for h, t in handles.items() if t == "red-win"), 0)
            check("ext_foreign_toplevel_list_v1 lists red-win", red_handle != 0, handles)
            if red_handle:
                src_win = portal.new()
                portal.req(win_mgr, 0, struct.pack("<II", src_win, red_handle))
                wbw, wbh, wpx, wfops = capture_session(portal, cap_mgr, src_win, opts=0)
                check("toplevel image copy captures red-win pixels directly",
                      (wbw, wbh) == (160, 120) and wpx == 0xCC2222 and 3 in wfops,
                      (wbw, wbh, hex(wpx), wfops))

            # 3. Register and trigger a global shortcut via hyprland_global_shortcuts_manager_v1
            sc_obj = portal.new()
            portal.req(gs_mgr, 0, struct.pack("<I", sc_obj) + wl_str("push_to_talk") + wl_str("org.osmund.PortalTest") + wl_str("PTT") + wl_str("Super+P"))
            portal.roundtrip()
            portal.events.clear()
            ipc_cmd(sig, rt, "dispatch global org.osmund.PortalTest:push_to_talk")
            portal.roundtrip()
            gs_ops = [op for o, op, _ in portal.events if o == sc_obj]
            check("global shortcut delivers pressed event", 0 in gs_ops, gs_ops)

            # Also verify virtual keyboard press+release triggers both pressed(0) and released(1)
            vk_mgr = portal.bind("zwp_virtual_keyboard_manager_v1", 1)
            seat = portal.bind("wl_seat", 5)
            vk = portal.new()
            portal.req(vk_mgr, 0, struct.pack("<II", seat, vk))
            portal.roundtrip()
            portal.events.clear()
            # KEY_LEFTMETA = 125, KEY_P = 25 (virtual_keyboard.key is opcode 1)
            portal.req(vk, 1, struct.pack("<III", 1, 125, 1))
            portal.req(vk, 1, struct.pack("<III", 2, 25, 1))
            portal.req(vk, 1, struct.pack("<III", 3, 25, 0))
            portal.req(vk, 1, struct.pack("<III", 4, 125, 0))
            portal.roundtrip()
            portal.roundtrip()
            vk_ops = [op for o, op, _ in portal.events if o == sc_obj]
            check("global shortcut keybind delivers both pressed and released", 0 in vk_ops and 1 in vk_ops, vk_ops)
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "portal: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
