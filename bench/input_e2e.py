#!/usr/bin/env python3
"""End-to-end checks against a headless osmund-wm: input regions, released objects, virtual keyboards, and a screen
whose scale changes while apps are open.

Usage: input_e2e.py [path/to/osmund-wm]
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
from gpu_parity import Painter  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
W, H = 800, 600
# Keys numbered from 9 up, as wtype does: keycode 1 would be Escape in our own keymap
OWN_CODES = b"xkb_keymap {\nxkb_keycodes { minimum = 8; maximum = 255; <K1> = 9; };\nxkb_types { include \"complete\" };\nxkb_compatibility { include \"complete\" };\nxkb_symbols { key <K1> { [ b ] }; };\n};\0"
EVDEV_CODES = OWN_CODES.replace(b"<K1> = 9", b"<AE01> = 10").replace(b"<K1>", b"<AE01>")
failures: list[str] = []


def check(name: str, ok: bool, info: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    if not ok:
        failures.append(name)


class App(Painter):
    def setup(self) -> None:
        super().setup()
        self.seat = self.bind("wl_seat", 5)
        self.pointer, self.keyboard = self.new(), self.new()
        self.req(self.seat, 0, struct.pack("<I", self.pointer))
        self.req(self.seat, 1, struct.pack("<I", self.keyboard))

    def got(self, obj: int, op: int) -> list[bytes]:
        """Event bodies for `obj`/`op` since the last `clear`, after everything sent so far has been handled."""
        for _ in range(3):  # actions run after the batch that queued them
            assert self.roundtrip(), f"disconnected: {self.error}"
            time.sleep(0.02)
        return [b for o, p, b in self.events if o == obj and p == op]

    def clear(self) -> None:
        self.got(0, 0)
        self.events.clear()

    def overlay(self, buf: int) -> int:
        surf = self.panel(W, H)
        self.req(surf, 1, struct.pack("<Iii", buf, 0, 0))
        return surf


class Hands(Painter):
    """A virtual mouse and keyboard."""

    def setup(self) -> None:
        seat, vp, vk = self.bind("wl_seat", 5), self.bind("zwlr_virtual_pointer_manager_v1", 2), self.bind("zwp_virtual_keyboard_manager_v1", 1)
        self.mouse, self.keys = self.new(), self.new()
        self.req(vp, 0, struct.pack("<II", 0, self.mouse))
        self.req(vk, 0, struct.pack("<II", seat, self.keys))

    def move(self, x: int, y: int) -> None:
        self.req(self.mouse, 1, struct.pack("<5I", 0, x, y, W, H))
        self.roundtrip()

    def scroll(self, steps: int) -> None:
        self.req(self.mouse, 5, struct.pack("<I", 0))
        self.req(self.mouse, 7, struct.pack("<IIii", 0, 0, steps * 15 * 256, steps))
        self.req(self.mouse, 4)
        self.roundtrip()

    def keymap(self, text: bytes) -> None:
        fd = os.memfd_create("keymap")
        os.write(fd, text)
        self.req(self.keys, 0, struct.pack("<II", 1, len(text)), fd)
        os.close(fd)

    def key(self, code: int) -> None:
        for state in (1, 0):
            self.req(self.keys, 1, struct.pack("<III", 0, code, state))
        self.roundtrip()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_in_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", str(W), "--height", str(H)], env=env, stdout=subprocess.PIPE, stderr=open(f"{rt}/err", "w"), text=True)
        try:
            ready = wm.stdout.readline()
            path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1)
            ipc_path = re.search(r"ipc=(\S*)", ready).group(1)

            def ipc(cmd: str) -> str:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(5)
                s.connect(ipc_path)
                s.sendall(cmd.encode())
                out = b""
                while chunk := s.recv(65536):
                    out += chunk
                return out.decode()

            app, over, hands = App(path), App(path), Hands(path)
            for c in (app, over, hands):
                c.setup()
            # An overlay closes under the pointer after its app released the wl_pointer. libwayland has handed the id to
            # something else by then, and ends the connection if a `leave` arrives for it.
            gone = App(path)
            gone.setup()
            lay = gone.overlay(gone.shm_buffer(W, H, 0, lambda x, y: 0))
            gone.req(lay, 6)
            gone.roundtrip()
            hands.move(200, 200)
            entered = bool(gone.got(gone.pointer, 0))
            gone.req(gone.pointer, 1)
            gone.req(lay + 1, 7)  # the overlay closes: its zwlr_layer_surface_v1, then its wl_surface
            gone.req(lay, 0)
            gone.clear()
            hands.move(201, 200)
            check("a released pointer gets no leave", entered and not gone.got(gone.pointer, 1), entered)
            gone.s.close()

            win = app.toplevel()
            app.show(win, app.shm_buffer(8, 8, 1, lambda x, y: 0xFF203040), 8, 8, dst=(W, H))
            ov = over.overlay(over.shm_buffer(8, 8, 0, lambda x, y: 0))
            v = over.new()
            over.req(over.vp, 1, struct.pack("<II", v, ov))
            over.req(v, 2, struct.pack("<ii", W, H))
            empty = over.new()
            over.req(over.comp, 1, struct.pack("<I", empty))
            over.req(ov, 5, struct.pack("<I", empty))
            over.req(ov, 6)
            over.roundtrip()

            app.clear()
            over.clear()
            hands.move(400, 300)
            check("an overlay with an empty input region is click-through", len(app.got(app.pointer, 0)) == 1 and not over.got(over.pointer, 0))
            # A region covering only the left half, minus a hole
            half = over.new()
            over.req(over.comp, 1, struct.pack("<I", half))
            over.req(half, 1, struct.pack("<iiii", 0, 0, 400, H))
            over.req(half, 2, struct.pack("<iiii", 100, 100, 50, 50))
            over.req(ov, 5, struct.pack("<I", half))
            over.roundtrip()
            hands.move(50, 300)
            check("a new region waits for the commit", not over.got(over.pointer, 0))
            over.req(ov, 6)
            over.roundtrip()
            hands.move(51, 300)
            check("inside its region the overlay gets the pointer", len(over.got(over.pointer, 0)) == 1)
            over.clear()
            app.clear()
            hands.move(120, 120)
            check("and in a subtracted hole the window underneath does", len(app.got(app.pointer, 0)) == 1 and len(over.got(over.pointer, 1)) == 1)
            over.req(ov, 5, struct.pack("<I", 0))
            over.req(ov, 6)
            over.roundtrip()
            hands.move(700, 300)
            check("a null region means the whole surface again", len(over.got(over.pointer, 0)) == 1)

            # The overlay closes and its client reuses the ids at once, as libwayland does
            old = (over.pointer, over.keyboard, ov)
            over.req(over.pointer, 1)
            over.req(over.keyboard, 0)
            over.req(ov, 0)
            over.roundtrip()
            over.events.clear()
            hands.move(10, 10)
            hands.key(30)
            hands.move(700, 500)
            stray = [(o, p) for o, p, _ in over.events + [e for i in old for e in [(i, "leave", b)  for b in over.got(i, 1)]] if o in old]
            check("released objects get no more events", not stray and over.error is None, stray)
            app.clear()
            hands.move(300, 300)
            hands.move(301, 300)
            check("the window underneath has the pointer back", bool(app.got(app.pointer, 2)), app.events[-5:])

            app.clear()
            hands.scroll(2)
            hands.scroll(-1)
            steps = [struct.unpack("<Ii", b) for b in app.got(app.pointer, 8)]
            px = [struct.unpack("<IIi", b)[1:] for b in app.got(app.pointer, 4)]
            check("a virtual wheel scrolls the app", steps == [(0, 2), (0, -1)] and px == [(0, 30 * 256), (0, -15 * 256)], (steps, px))
            check("and the virtual mouse survives it", hands.roundtrip() and hands.error is None, hands.error)

            app.clear()
            hands.keymap(OWN_CODES)
            hands.key(1)
            maps, keys = app.got(app.keyboard, 0), app.got(app.keyboard, 3)
            check("a virtual keyboard's own keymap reaches the app before its keys", len(maps) == 1 and struct.unpack("<II", maps[0])[1] == len(OWN_CODES) and len(keys) == 2, (maps, keys))
            check("and its key is not mistaken for one of ours", struct.unpack("<IIII", keys[0])[2] == 1 if keys else False)
            hands.key(1)
            check("the keymap is sent once", len(app.got(app.keyboard, 0)) == 1)
            app.clear()
            hands.req(hands.keys, 2, struct.pack("<IIII", 4, 0, 0, 0))
            hands.roundtrip()
            mods = app.got(app.keyboard, 4)
            check("virtual modifiers reach the app (wtype -M ctrl)", bool(mods) and struct.unpack("<5I", mods[-1])[1] == 4, mods)
            buf = hands.new()
            shm = hands.bind("wl_shm", 1)
            fd = os.memfd_create("px")
            os.write(fd, b"\0" * 4096)
            hands.req(shm, 0, struct.pack("<Ii", buf, 4096), fd)
            os.close(fd)
            check("the keymap's file is not left for the next request", hands.roundtrip() and hands.error is None, hands.error)

            app.clear()
            hands.req(hands.keys, 2, struct.pack("<IIII", 0, 0, 0, 0))
            hands.keymap(EVDEV_CODES)
            ipc("keyword bind SUPER, 2, togglefloating")
            before = json.loads(ipc("j/clients"))[0]["floating"]
            hands.req(hands.keys, 2, struct.pack("<IIII", 64, 0, 0, 0))
            hands.key(3)
            check("a keyboard with standard keycodes triggers key bindings", json.loads(ipc("j/clients"))[0]["floating"] != before)
            app.clear()
            hands.req(hands.keys, 3)
            hands.roundtrip()
            mods = app.got(app.keyboard, 4)
            check("removing it releases the modifiers it held", bool(mods) and struct.unpack("<5I", mods[-1])[1] == 0, mods)

            # The scale changes while a bar sits idle: it must hear everything without committing first
            bar = App(path)
            bar.setup()
            out = bar.bind("wl_output", 4)
            xmgr, xout = bar.bind("zxdg_output_manager_v1", 3), bar.new()
            bar.req(xmgr, 1, struct.pack("<II", xout, out))
            surf, ls = bar.new(), bar.new()
            fmgr = bar.bind("wp_fractional_scale_manager_v1", 1)
            fs = bar.new()
            bar.req(bar.comp, 0, struct.pack("<I", surf))
            bar.req(bar.layer, 0, struct.pack("<IIIII", ls, surf, 0, 2, 4) + b"bar\0")
            bar.req(ls, 0, struct.pack("<II", 0, 24))
            bar.req(ls, 1, struct.pack("<I", 1 | 4 | 8))
            bar.req(fmgr, 1, struct.pack("<II", fs, surf))
            bar.req(surf, 6)
            bar.req(ls, 6, bar.configured(ls)[:4])
            bar.show(surf, bar.shm_buffer(8, 8, 1, lambda x, y: 0), 8, 8, dst=(W, 24))
            bar.clear()
            ipc(f"keyword monitor ,{W}x{H}@60,0x0,2")
            word = lambda obj, op: [struct.unpack(f"<{len(b) // 4}I", b) for b in bar.got(obj, op)]  # noqa: E731
            check("a new scale is announced on the output", word(out, 3) == [(2,)] and word(out, 2) != [], word(out, 3))
            check("with its new logical size", word(xout, 1) == [(W // 2, H // 2)], word(xout, 1))
            order = [(o, p) for o, p, _ in bar.events if o in (out, xout)]
            check("and `done` last", order[-1:] == [(out, 2)], order)
            check("an idle bar gets its new width", [c[1:] for c in word(ls, 0)] == [(W // 2, 24)], word(ls, 0))
            check("and its new scale", word(fs, 0) == [(240,)], word(fs, 0))
            # Screen power, by protocol and by hyprctl: both say the same
            pm, power = bar.bind("zwlr_output_power_manager_v1", 1), bar.new()
            bar.req(pm, 0, struct.pack("<II", power, out))
            check("the output power starts as on", word(power, 0) == [(1,)], word(power, 0))
            bar.clear()
            bar.req(power, 0, struct.pack("<I", 0))
            check("a client can switch the screen off, and is told", word(power, 0) == [(0,)] and json.loads(ipc("j/monitors"))[0]["dpmsStatus"] is False, word(power, 0))
            bar.clear()
            ipc("dispatch dpms on")
            check("and hears when something else switches it on", word(power, 0) == [(1,)] and json.loads(ipc("j/monitors"))[0]["dpmsStatus"] is True, word(power, 0))
            check("an unknown monitor is an error", ipc("dispatch dpms off NOPE-1") != "ok" and json.loads(ipc("j/monitors"))[0]["dpmsStatus"] is True)

            # Scrolling through an osmund-wm running in a window of this one
            os.mkdir(f"{rt}/in", 0o700)
            nest = subprocess.Popen([WM, "--backend", "wayland"], env={**env, "XDG_RUNTIME_DIR": f"{rt}/in", "WAYLAND_DISPLAY": path}, stdout=subprocess.PIPE, text=True)
            try:
                inner = App(f"{rt}/in/" + re.search(r"socket=(\S*)", nest.stdout.readline()).group(1))
                inner.setup()
                w2 = inner.toplevel()
                inner.show(w2, inner.shm_buffer(8, 8, 1, lambda x, y: 0xFF402030), 8, 8, dst=(300, 300))
                got = []
                for i in range(40):  # until its window is up under the pointer
                    hands.move(*[(W * k // 8, H // 2 + i) for k in (2, 6)][i % 2])
                    hands.scroll(3)
                    got = [struct.unpack("<Ii", b) for b in inner.got(inner.pointer, 8)]
                    if got:
                        break
                    time.sleep(0.1)
                check("and scrolling reaches apps in a nested session", got[:1] == [(0, 3)], got)
                inner.s.close()
            finally:
                nest.send_signal(signal.SIGTERM)
                nest.wait(5)
            late = App(path)
            late.setup()
            o2 = late.bind("wl_output", 4)
            check("an app opened afterwards sees the new scale", [struct.unpack("<I", b)[0] for b in late.got(o2, 3)] == [2])
            bar.clear()
            ipc(f"keyword monitor ,{W}x{H}@60,0x0,2")
            check("setting the same scale again announces nothing", not word(out, 3) and not word(ls, 0))
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
        said = Path(f"{rt}/err").read_text()
        check("it says who stopped it", f"signal 15 from process {os.getpid()} (python3" in said, said)
    print("FAILED: " + ", ".join(failures) if failures else "input: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
