#!/usr/bin/env python3
"""Full screen and maximised windows: what is drawn, who gets the keyboard, and what the apps are told.

Usage: fullscreen_e2e.py [path/to/osmund-wm] [cpu|gpu|software]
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
from input_e2e import check, failures  # noqa: E402
from pointer_monitors_e2e import App, Mouse  # noqa: E402

WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")
RENDERER = sys.argv[2] if len(sys.argv) > 2 else "cpu"
W, H = 1000, 800
BAR, OVER, RED, GREEN, BLUE = "405060", "405061", "aa0000", "00aa00", "0000aa"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_fs_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        conf = Path(f"{rt}/hypr.conf")
        conf.write_text("general {\n gaps_in = 5\n gaps_out = 10\n border_size = 2\n}\nanimations {\n enabled = false\n}\nwindowrulev2 = float, title:^(dialog)$\nwindowrulev2 = workspace 5 silent, title:^(elsewhere)$\n")
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", str(W), "--height", str(H), "--config", str(conf), "--renderer", RENDERER], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            ready = wm.stdout.readline()
            path, ipc_path = f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1), re.search(r"ipc=(\S*)", ready).group(1)

            def ipc(cmd: str) -> str:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(10)
                s.connect(ipc_path)
                s.sendall(cmd.encode())
                out = b""
                while chunk := s.recv(65536):
                    out += chunk
                return out.decode()

            def do(what: str) -> None:
                ipc("dispatch " + what)

            def seen(*places) -> list[str]:
                subprocess.run(["grim", "-t", "ppm", f"{rt}/o"], env={**env, "WAYLAND_DISPLAY": Path(path).name}, timeout=30, check=True)
                raw = Path(f"{rt}/o").read_bytes()
                m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+\d+\s", raw)
                return [raw[m.end() + (y * int(m[1]) + x) * 3 :][:3].hex() for x, y in places]

            def win(title: str) -> dict:
                return next(w for w in json.loads(ipc("j/clients")) if w["title"] == title)

            def active() -> str:
                return json.loads(ipc("j/activewindow")).get("title", "")

            apps = {}

            def app(title: str, colour: str, dst=(2000, 2000)) -> App:
                c = apps[title] = App(path)
                c.setup()
                # The title comes before the first commit, as with real apps, so that window rules see it
                c.win, xs, top = c.new(), c.new(), c.new()
                c.req(c.comp, 0, struct.pack("<I", c.win))
                c.req(c.base, 2, struct.pack("<II", xs, c.win))
                c.req(xs, 1, struct.pack("<I", top))
                b = title.encode() + b"\0"
                c.req(top, 2, struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4))
                c.req(c.win, 6)
                c.req(xs, 4, c.configured(xs))
                c.show(c.win, c.shm_buffer(8, 8, 1, lambda x, y: 0xFF000000 | int(colour, 16)), 8, 8, dst=dst)
                c.sync()
                return c

            def told(c: App) -> tuple:
                """The last size and states a window was given."""
                for _ in range(2):
                    c.roundtrip()
                d = [d for o, op, d in c.events if (o, op) == (c.win + 2, 0)][-1]
                return (*struct.unpack_from("<ii", d), sorted(struct.unpack(f"<{(len(d) - 12) // 4}I", d[12:])))

            bars = App(path)
            bars.setup()
            bars.panel_at("bar", 2, 0, 30, 13, 30)
            red, green = app("red", RED), app("green", GREEN)
            bar, left, right, edge = (500, 15), (250, 400), (750, 400), (0, 799)
            before = (win("red")["at"], win("red")["size"], win("green")["at"], win("green")["size"])
            check("two windows and a bar", seen(bar, left, right) == [BAR, RED, GREEN], seen(bar, left, right))

            do("fullscreen 0")
            got = seen(bar, left, right, edge, (999, 0))
            check("full screen covers everything, the bar too", got == [GREEN] * 5, got)
            check("the app is told the size of the screen, and that it is full screen", told(green) == (W, H, [2, 4]), told(green))
            w = win("green")
            check("and so is anyone who asks", (w["at"], w["size"], w["fullscreen"]) == ([0, 0], [W, H], 2), w)
            check("the window behind keeps its place", (win("red")["at"], win("red")["size"]) == before[:2], win("red"))

            hand = Mouse(path)
            hand.setup()
            hand.req(hand.mouse, 1, struct.pack("<5I", 0, 500, 15, W, H))
            hand.roundtrip()
            check("the pointer reaches it where the bar was", green.at() == (500, 15), None)

            late = app("late", BLUE)
            check("a window that opens now stays behind, without the keyboard", seen(left, right) == [GREEN] * 2 and active() == "green", (seen(left, right), active()))
            dlg = app("dialog", "aaaaaa")
            d = win("dialog")
            mid = (d["at"][0] + d["size"][0] // 2, d["at"][1] + d["size"][1] // 2)
            check("but a dialog opens in front, with the keyboard", seen(mid, edge) == ["aaaaaa", GREEN] and active() == "dialog", (seen(mid, edge), active()))
            dlg.s.close()
            time.sleep(0.2)
            check("and when it closes the keyboard goes back", active() == "green" and seen(mid) == [GREEN], (active(), seen(mid)))
            late.s.close()
            time.sleep(0.2)

            over = App(path)
            over.setup()
            over.panel_at("notice", 3, 200, 40, 1)
            check("an overlay, as for notifications, still shows", seen((500, 50)) == [BAR], seen((500, 50)))
            over.s.close()
            time.sleep(0.2)

            do("fullscreen 0")
            check("leaving puts everything back", (win("red")["at"], win("red")["size"], win("green")["at"], win("green")["size"]) == before and seen(bar, left, right) == [BAR, RED, GREEN], seen(bar, left, right))
            check("and the app knows", told(green)[2] == [4, 5, 6, 7, 8], told(green))

            do("fullscreen 1")
            got = seen(bar, left, right, edge)
            check("maximised leaves the bar and the gaps", got[:3] == [BAR, GREEN, GREEN] and got[3] != GREEN, got)
            w = win("green")
            check("and fills the rest", (w["at"], w["size"], w["fullscreen"]) == ([10, 40], [W - 20, H - 50], 1), w)
            check("the app is told that it is maximised", told(green)[2] == [1, 4], told(green))
            do("fullscreen 0")
            check("from there it can go full screen", seen(bar, left) == [GREEN] * 2 and win("green")["fullscreen"] == 2, win("green"))

            do("focuswindow title:red")
            got = seen(bar, left, right)
            check("focusing a window behind brings it out, so nobody types blind", active() == "red" and got == [BAR, RED, GREEN], (active(), got))

            away = app("elsewhere", BLUE)
            check("an app that opens on a hidden workspace isn't left waiting", win("elsewhere")["workspace"]["id"] == 5 and away.error is None and active() == "red", win("elsewhere"))
            away.s.close()

            red.req(red.win + 2, 11, struct.pack("<I", 0))
            red.roundtrip()
            check("an app can ask for full screen itself", seen(bar, right) == [RED] * 2 and told(red)[2] == [2, 4], (seen(bar, right), told(red)))
            red.req(red.win + 2, 12)
            red.req(red.win + 2, 9)
            red.roundtrip()
            check("and to be maximised instead", seen(bar, right) == [BAR, RED] and told(red)[2] == [1, 4], (seen(bar, right), told(red)))
            red.req(red.win + 2, 10)
            red.roundtrip()
            check("and back", seen(bar, left, right) == [BAR, RED, GREEN], seen(bar, left, right))

            do("fullscreen 0")
            do("workspace 2")
            check("other workspaces are not affected", seen(bar)[0] == BAR, seen(bar))
            do("workspace 1")
            check("and it is still full screen on return", seen(bar, right) == [RED] * 2, seen(bar, right))
            ipc("output create RIGHT-1, 800x600@60, auto, 1")
            do("focusmonitor RIGHT-1")
            time.sleep(0.1)
            subprocess.run(["grim", "-o", "HEADLESS-1", "-t", "ppm", f"{rt}/o"], env={**env, "WAYLAND_DISPLAY": Path(path).name}, timeout=30, check=True)
            raw = Path(f"{rt}/o").read_bytes()
            m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+\d+\s", raw)
            check("it stays so while another monitor has the focus", raw[m.end() + (15 * W + 500) * 3 :][:3].hex() == RED and win("red")["size"] == [W, H], win("red"))
            do("focusmonitor HEADLESS-1")
            red.s.close()
            time.sleep(0.2)
            check("when it closes the others are back", seen(bar) == [BAR] and active() == "green" and seen(left) == [GREEN], (seen(bar, left), active()))
            other = app("other", BLUE)
            other.events.clear()
            green.events.clear()
            a = ipc("dispatch closewindow pid:999999")
            other.roundtrip()
            green.roundtrip()
            asked = lambda c: any((o, op) == (c.win + 2, 1) for o, op, _ in c.events)  # noqa: E731
            check("closing a window that isn't there closes no other", a != "ok" and not asked(other) and not asked(green), a)
            do("closewindow title:^(green)$")
            other.roundtrip()
            green.roundtrip()
            check("closing one by title asks that one", asked(green) and not asked(other))
            check("every app is still connected", green.roundtrip() and green.error is None and bars.roundtrip() and bars.error is None)
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "full screen: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
