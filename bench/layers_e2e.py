#!/usr/bin/env python3
"""Where panels go: reserved space, stacking bars, margins, centring, and which one gets the pointer.

Usage: layers_e2e.py [path/to/osmund-wm]
"""
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import App, Hands, check, failures  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
# The size of input_e2e's virtual mouse space too
W, H = 800, 600
TOP, BOTTOM, LEFT, RIGHT = 1, 2, 4, 8
ALL = 15


class Panels(App):
    def panel_at(self, name: str, level: int, w: int, h: int, anchor: int, zone: int = 0, margin=(0, 0, 0, 0), keyboard: int = 0) -> tuple[int, int]:
        """Opens a panel, and draws it at the size it is given."""
        surf, ls = self.new(), self.new()
        self.req(self.comp, 0, struct.pack("<I", surf))
        n = name.encode() + b"\0"
        self.req(self.layer, 0, struct.pack("<IIIII", ls, surf, 0, level, len(n)) + n + b"\0" * (-len(n) % 4))
        self.req(ls, 0, struct.pack("<II", w, h))
        self.req(ls, 1, struct.pack("<I", anchor))
        self.req(ls, 2, struct.pack("<i", zone))
        self.req(ls, 3, struct.pack("<iiii", *margin))
        self.req(ls, 4, struct.pack("<I", keyboard))
        self.req(surf, 6)
        serial, gw, gh = struct.unpack("<III", self.configured(ls)[:12])
        self.req(ls, 6, struct.pack("<I", serial))
        self.show(surf, self.shm_buffer(8, 8, 1, lambda x, y: 0xFF405060), 8, 8, dst=(gw, gh))
        self.sizes = getattr(self, "sizes", {}) | {name: (gw, gh)}
        return surf, ls


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_ls_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", str(W), "--height", str(H)], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            ready = wm.stdout.readline()
            path, ipc_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1), re.search(r"ipc=(\S*)", ready).group(1)

            def rects() -> dict:
                s = socket.socket(socket.AF_UNIX)
                s.connect(ipc_path)
                s.sendall(b"j/layers")
                out = b""
                while chunk := s.recv(65536):
                    out += chunk
                return {p["namespace"]: (p["x"], p["y"], p["w"], p["h"]) for lv in next(iter(json.loads(out).values()))["levels"].values() for p in lv}

            c, hands = Panels(path), Hands(path)
            c.setup()
            hands.setup()
            # The phone's layout: bars reserve space, then a window over everything opens
            c.panel_at("home", 0, 0, 0, ALL, -1)
            c.panel_at("bar", 2, 0, 44, TOP | LEFT | RIGHT, 44)
            nav, _ = c.panel_at("nav", 2, 0, 52, BOTTOM | LEFT | RIGHT, 52)
            page, page_ls = c.panel_at("page", 2, 0, 0, ALL, 0, keyboard=1)
            c.roundtrip()
            r = rects()
            room = (0, 44, W, H - 96)
            check("a panel that ignores reserved space fills the screen", r["home"] == (0, 0, W, H) and c.sizes["home"] == (W, H), (r["home"], c.sizes["home"]))
            check("one that doesn't fits between the bars", r["page"] == room, r["page"])
            check("and is told that size", c.sizes["page"] == room[2:], c.sizes["page"])

            def lands(x: int, y: int) -> int:
                """The surface a click at x, y goes to."""
                hands.move(1, H // 2)
                c.clear()
                hands.move(x, y)
                for state in (1, 0):
                    hands.req(hands.mouse, 2, struct.pack("<III", 0, 272, state))
                hands.roundtrip()
                got = c.got(c.pointer, 0)
                where = struct.unpack("<II", got[-1][:8])[1] if got else page
                return where if len(c.got(c.pointer, 3)) == 2 else 0

            check("the bottom bar still gets clicks", lands(W // 2, H - 20) == nav, (lands(W // 2, H - 20), nav, page))
            check("and the page gets its own", lands(W // 2, H // 2) == page)

            # Asking for that exact height, as some shells do, must give the same place
            c.req(page_ls, 0, struct.pack("<II", W, H - 96))
            c.req(page, 6)
            c.roundtrip()
            check("a fixed size between two edges is centred in the free space", rects()["page"] == room, rects()["page"])
            c.req(page_ls, 0, struct.pack("<II", 0, 0))
            c.req(page_ls, 3, struct.pack("<iiii", 10, 20, 30, 40))  # top right bottom left
            c.clear()
            c.req(page, 6)
            c.roundtrip()
            want = (40, 54, W - 60, H - 96 - 40)
            sized = [struct.unpack("<III", b)[1:] for b in c.got(page_ls, 0)]
            check("margins come off both sides", rects()["page"] == want and sized[-1:] == [want[2:]], (rects()["page"], sized))
            c.req(page_ls, 3, struct.pack("<iiii", 0, 0, 0, 0))
            c.req(page, 6)
            c.roundtrip()

            # A second bar goes under the first, and everything flexible makes room
            c.clear()
            tabs, tabs_ls = c.panel_at("tabs", 2, 0, 30, TOP | LEFT | RIGHT, 30)
            c.roundtrip()
            r = rects()
            check("a second bar stacks below the first", r["tabs"] == (0, 44, W, 30), r["tabs"])
            check("an open page makes room for it", r["page"] == (0, 74, W, H - 126), r["page"])
            c.panel_at("side", 2, 60, 0, LEFT | TOP | BOTTOM, 60)
            c.roundtrip()
            check("a side bar fits between them", rects()["side"] == (0, 74, 60, H - 126) and rects()["page"] == (60, 74, W - 60, H - 126), rects())
            c.panel_at("toast", 3, 200, 50, TOP | RIGHT, 0, (8, 8, 0, 0))
            c.panel_at("corner", 3, 40, 40, BOTTOM | RIGHT, 40)
            c.panel_at("osd", 3, 100, 60, 0)
            c.roundtrip()
            r = rects()
            check("a corner panel sits inside the free space", r["toast"] == (W - 208, 82, 200, 50), r["toast"])
            check("and can't reserve any", r["page"] == (60, 74, W - 60, H - 126) and r["corner"] == (W - 40, H - 92, 40, 40), (r["page"], r["corner"]))
            check("one with no edges is centred in it", r["osd"] == (60 + (W - 60 - 100) // 2, 74 + (H - 126 - 60) // 2, 100, 60), r["osd"])

            # Hyprland's `addreserved` (measured on 0.53.3): panels stay out of it too, unless they ask for the whole screen
            def ipc(cmd: str) -> None:
                s = socket.socket(socket.AF_UNIX)
                s.connect(ipc_path)
                s.sendall(cmd.encode())
                s.recv(99)

            was = rects()
            ipc("keyword monitor ,addreserved,100,0,150,0")
            r = rects()
            check("added reserved space pushes bars in", r["bar"] == (150, 100, W - 150, 44) and r["tabs"] == (150, 144, W - 150, 30), (r["bar"], r["tabs"]))
            check("and panels between them", r["page"] == (210, 174, W - 210, H - 226), r["page"])
            check("but not one that takes the whole screen", r["home"] == (0, 0, W, H), r["home"])
            ipc("keyword monitor ,addreserved,0,0,0,0")
            check("and all go back", rects() == was, rects())

            c.clear()
            c.req(tabs_ls, 7)
            c.req(tabs, 0)
            c.roundtrip()
            sized = [struct.unpack("<III", b)[1:] for b in c.got(page_ls, 0)]
            check("closing a bar gives its space back", rects()["page"] == (60, 44, W - 60, H - 96) and sized[-1:] == [(W - 60, H - 96)], (rects()["page"], sized))
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "layers: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
