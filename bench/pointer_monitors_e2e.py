#!/usr/bin/env python3
"""The pointer, dragged windows and the keyboard across two monitors, unlocked and locked.

Usage: pointer_monitors_e2e.py [path/to/osmund-wm]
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
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import Hands, check, failures  # noqa: E402
from monitors_e2e import Screens  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
# The left monitor is 1000x800. The right one is 1600x1200 at 2x: 800x600 on the desktop, so the left reaches further down
DESK = (1800, 800)
LEFT, RIGHT = "HEADLESS-1", "RIGHT-1"


class Mouse(Hands):
    def to(self, x: int, y: int) -> None:
        self.req(self.mouse, 1, struct.pack("<5I", 0, x, y, *DESK))
        self.roundtrip()

    def by(self, dx: int, dy: int) -> None:
        self.req(self.mouse, 0, struct.pack("<Iii", 0, dx * 256, dy * 256))
        self.roundtrip()

    def button(self, down: bool) -> None:
        self.req(self.mouse, 2, struct.pack("<III", 0, 272, int(down)))
        self.roundtrip()


class App(Screens):
    def window(self, colour: int) -> int:
        self.win = self.toplevel()
        self.show(self.win, self.shm_buffer(8, 8, 1, lambda x, y: colour), 8, 8, dst=(400, 300))
        self.sync()
        return self.win

    def heard(self, obj: int, op: int) -> list[bytes]:
        for _ in range(3):
            assert self.roundtrip(), f"disconnected: {self.error}"
            time.sleep(0.02)
        out = [b for o, p, b in self.events if (o, p) == (obj, op)]
        return out

    def at(self) -> tuple | None:
        """Where the pointer last entered or moved on this app, in its window's pixels."""
        e, m = self.heard(self.pointer, 0), self.heard(self.pointer, 2)
        self.events.clear()
        if m:
            return tuple(v // 256 for v in struct.unpack("<Iii", m[-1])[1:])
        return tuple(v // 256 for v in struct.unpack("<IIii", e[-1])[2:]) if e else None


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_pm_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        conf = Path(f"{rt}/hypr.conf")
        conf.write_text("general {\n gaps_in = 0\n gaps_out = 0\n border_size = 0\n}\nanimations {\n enabled = false\n}\nbindm = SUPER, mouse:272, movewindow\n")
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", "1000", "--height", "800", "--config", str(conf)], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            ready = wm.stdout.readline()
            path, ipc_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1), re.search(r"ipc=(\S*)", ready).group(1)

            def ipc(cmd: str) -> str:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(5)
                s.connect(ipc_path)
                s.sendall(cmd.encode())
                out = b""
                while chunk := s.recv(65536):
                    out += chunk
                return out.decode()

            focus = lambda: next(m["name"] for m in json.loads(ipc("j/monitors")) if m["focused"])  # noqa: E731
            client = lambda i: json.loads(ipc("j/clients"))[i]  # noqa: E731
            ipc("output create RIGHT-1, 1600x1200@60, 1000x0, 2")
            left, right, hand = App(path), App(path), Mouse(path)
            for c in (left, right, hand):
                c.setup()
            left.window(0xFF204060)
            ipc("dispatch focusmonitor r")
            right.window(0xFF604020)
            ipc("dispatch focusmonitor l")
            left.events.clear()
            right.events.clear()

            hand.to(300, 200)
            check("the pointer is on the left", focus() == LEFT and left.at() == (300, 200), (focus(), left.events[-3:]))
            hand.to(1300, 200)
            got = right.at()
            check("moving right of it reaches the other monitor, at the right place", focus() == RIGHT and got == (300, 200), (focus(), got))
            left.heard(left.pointer, 1)
            check("and leaves the first app", any((o, p) == (left.pointer, 1) for o, p, _ in left.events), left.events[-3:])
            left.events.clear()
            hand.by(-310, 50)
            got = left.at()
            check("small moves cross the edge too", focus() == LEFT and got == (990, 250), (focus(), got))
            hand.to(900, 700)
            hand.by(300, 0)
            got = left.at()
            check("where there is no monitor beside it, the edge stops it", focus() == LEFT and got == (999, 700), (focus(), got))

            hand.to(900, 300)
            hand.button(True)
            hand.by(300, 0)
            check("holding a button, as when selecting text, keeps it here", focus() == LEFT and left.at() == (999, 300), focus())
            hand.button(False)
            ipc("dispatch focusmonitor r")
            hand.by(0, 0)
            hand.by(1, 0)
            got = right.at()
            check("focusing a monitor by key takes the pointer there", focus() == RIGHT and got == (401, 300), (focus(), got))

            # Dragging a window over the edge
            hand.to(300, 200)
            ipc("dispatch togglefloating")
            before = client(0)
            left.events.clear()
            left.log.clear()
            hand.req(hand.keys, 2, struct.pack("<IIII", 64, 0, 0, 0))  # Super
            hand.roundtrip()
            x, y = before["at"][0] + 50, before["at"][1] + 50
            hand.to(x, y)
            hand.button(True)
            for px in range(x, 1100, 40):
                hand.to(px, y)
            hand.to(1100, y)
            mid = client(0)
            hand.button(False)
            hand.req(hand.keys, 2, struct.pack("<IIII", 0, 0, 0, 0))
            hand.roundtrip()
            after = client(0)
            left.sync()
            check("a dragged window changes monitor and workspace with it", focus() == RIGHT and mid["monitor"] == 1 and after["workspace"]["id"] == client(1)["workspace"]["id"], (before, after))
            check("without jumping", after["at"] == [before["at"][0] + 1100 - x, before["at"][1]] and after["size"] == before["size"], (before["at"], after["at"]))
            check("and learns its new monitor", left.log[-1:] == [(left.win, "enter", RIGHT)], left.log)
            check("it has the focus", json.loads(ipc("j/activewindow"))["address"] == after["address"])

            # A virtual pointer can be tied to one monitor
            tied = Screens(path)
            tied.setup()
            seat, vpm, vp = tied.bind("wl_seat", 5), tied.bind("zwlr_virtual_pointer_manager_v1", 2), tied.new()
            out = next(i for i, d in tied.outs.items() if d.get("name") == LEFT)
            tied.req(vpm, 2, struct.pack("<III", seat, out, vp))
            tied.req(vp, 1, struct.pack("<5I", 0, 50, 50, 100, 100))
            tied.sync()
            check("a virtual pointer tied to a monitor stays on it", focus() == LEFT and tied.error is None, (focus(), tied.error))

            # Locked: the pointer and the keyboard go to the lock screen of the monitor the pointer is on
            lock = App(path)
            lock.setup()
            lk = lock.new()
            lock.req(lock.bind("ext_session_lock_manager_v1", 1), 1, struct.pack("<I", lk))
            lock.roundtrip()
            surfs = {}
            for name in (LEFT, RIGHT):
                o = next(i for i, d in lock.outs.items() if d.get("name") == name)
                surf, ls = lock.new(), lock.new()
                lock.req(lock.comp, 0, struct.pack("<I", surf))
                lock.req(lk, 1, struct.pack("<III", ls, surf, o))
                lock.roundtrip()
                serial, lw, lh = next(struct.unpack("<III", b) for ob, op, b in lock.events if (ob, op) == (ls, 0))
                lock.req(ls, 1, struct.pack("<I", serial))
                lock.show(surf, lock.shm_buffer(8, 8, 1, lambda x, y: 0xFF101010), 8, 8, dst=(lw, lh))
                lock.roundtrip()
                surfs[name] = surf

            def keys_go() -> int:
                """The surface typing goes to, as far as the lock screen knows: the last one entered and not left."""
                on = 0
                for o, op, b in lock.events:
                    if o == lock.keyboard and op == 1:
                        on = struct.unpack_from("<II", b)[1]
                    elif o == lock.keyboard and op == 2 and struct.unpack("<II", b)[1] == on:
                        on = 0
                return on

            lock.heard(0, 0)
            check("locked, typing goes to the lock screen on the pointer's monitor", keys_go() == surfs[LEFT], (keys_go(), surfs))
            hand.to(1300, 200)
            lock.heard(0, 0)
            check("and follows the pointer to the other one", keys_go() == surfs[RIGHT], (keys_go(), surfs))
            late = App(path)
            late.setup()
            late.window(0xFF00FF00)
            n = len(lock.heard(lock.keyboard, 3))
            hand.key(30)
            check("a window opening while locked doesn't take the keyboard away", keys_go() == surfs[RIGHT] and len(lock.heard(lock.keyboard, 3)) == n + 2, (keys_go(), n, len(lock.heard(lock.keyboard, 3))))
            check("and hears nothing that is typed", not late.heard(late.keyboard, 3) and not late.heard(late.keyboard, 1) and not left.heard(left.keyboard, 3))
            lock.req(lk, 2)
            lock.roundtrip()
            hand.key(30)
            check("unlocked, typing goes to the apps again", any(c.heard(c.keyboard, 3) for c in (left, right, late)))
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "pointer across monitors: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
