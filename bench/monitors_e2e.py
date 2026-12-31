#!/usr/bin/env python3
"""Several monitors, each with its own workspace: focus, moving workspaces and windows between them, and removing one.

Usage: monitors_e2e.py [path/to/osmund-wm]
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
from layers_e2e import Panels  # noqa: E402

REG = 2  # the registry's object id in every test client


class Screens(Panels):
    """An app that follows the monitors: which there are, and which one its window is on."""

    def setup(self) -> None:
        super().setup()
        self.outs: dict[int, dict] = {}  # by wl_output id
        self.gone: list[int] = []
        self.log: list[tuple] = []
        self.known: set[int] = set()
        self.sync()

    def sync(self) -> None:
        for _ in range(3):
            assert self.roundtrip(), f"disconnected: {self.error}"
            self.read()
        self.roundtrip()
        self.read()

    def read(self) -> None:
        for o, op, b in self.events:
            if (o, op) == (REG, 1):
                self.gone.append(struct.unpack("<I", b)[0])
            elif o in self.outs:
                d = self.outs[o]
                if op == 0:
                    d["at"] = struct.unpack_from("<ii", b)
                elif op == 1:
                    d["mode"] = struct.unpack_from("<Iii", b)[1:]
                elif op == 2:
                    d["done"] = d.get("done", 0) + 1
                elif op == 3:
                    d["scale"] = struct.unpack("<i", b)[0]
                elif op == 4:
                    d["name"] = b[4:].split(b"\0")[0].decode()
            elif op in (0, 1) and len(b) == 4 and struct.unpack("<I", b)[0] in self.outs:
                self.log.append((o, ["enter", "leave"][op], self.outs[struct.unpack("<I", b)[0]].get("name")))
        for name, iface, ver in self.advertised():
            if iface == "wl_output" and name not in self.known:
                self.known.add(name)
                i = self.new()
                n = b"wl_output\0\0\0"
                self.outs[i] = {"global": name}
                self.req(REG, 0, struct.pack("<II", name, 10) + n + struct.pack("<II", 4, i))
        self.events.clear()

    def advertised(self) -> list[tuple]:
        self.seen = getattr(self, "seen", [])
        for o, op, b in self.events:
            if (o, op) == (REG, 0):
                name, n = struct.unpack_from("<II", b)
                self.seen.append((name, b[8 : 8 + n - 1].decode(), struct.unpack_from("<I", b, 8 + (n + 3) // 4 * 4)[0]))
        return self.seen

    def named(self) -> dict:
        return {d["name"]: d for d in self.outs.values() if "name" in d and d["global"] not in self.gone}


WM = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "build" / "osmund-wm")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_mo_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        conf = Path(f"{rt}/hypr.conf")
        conf.write_text("workspace = 7, monitor:RIGHT-1\nanimations {\n enabled = false\n}\n")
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

            def do(what: str) -> str:
                return ipc("dispatch " + what)

            events = socket.socket(socket.AF_UNIX)
            events.connect(ipc_path.replace(".socket.sock", ".socket2.sock"))
            time.sleep(0.1)

            def heard() -> list[str]:
                time.sleep(0.05)
                events.setblocking(False)
                try:
                    return events.recv(65536).decode().splitlines()
                except BlockingIOError:
                    return []

            def shows() -> dict:
                return {m["name"]: m["activeWorkspace"]["id"] for m in json.loads(ipc("j/monitors"))}

            def focus() -> str:
                return next(m["name"] for m in json.loads(ipc("j/monitors")) if m["focused"])

            def where() -> dict:
                """Each window: its workspace, monitor id and place."""
                return {w["title"]: (w["workspace"]["id"], w["monitor"], w["at"][0]) for w in json.loads(ipc("j/clients"))}

            def homes() -> dict:
                return {w["id"]: w["monitor"] for w in json.loads(ipc("j/workspaces"))}

            apps = {}

            def app(title: str) -> None:
                c = apps[title] = Panels(path)
                c.setup()
                surf = c.toplevel()
                b = title.encode() + b"\0"
                c.req(surf + 2, 2, len(b).to_bytes(4, "little") + b + b"\0" * (-len(b) % 4))
                c.show(surf, c.shm_buffer(8, 8, 1, lambda x, y: 0xFF405060), 8, 8, dst=(200, 200))
                c.roundtrip()

            first = focus()
            eye = Screens(path)
            eye.setup()
            check("an app sees the one monitor", list(eye.named()) == [first] and eye.named()[first]["mode"] == (1000, 800), eye.outs)
            check("a second monitor opens with an unused workspace", ipc("output create RIGHT-1, 1600x1200@60, auto, 2") == "ok" and shows() == {first: 1, "RIGHT-1": 2}, shows())
            eye.sync()
            right = eye.named().get("RIGHT-1", {})
            check("a running app hears of the new one, its place, size and scale", (right.get("at"), right.get("mode"), right.get("scale"), right.get("done")) == ((1000, 0), (1600, 1200), 2, 1), eye.outs)
            app("a")
            heard()
            check("focusing it by direction", do("focusmonitor r") == "ok" and focus() == "RIGHT-1", focus())
            check("is announced", any(e.startswith("focusedmon>>RIGHT-1,2") for e in heard()))
            app("b")
            w = where()
            check("a window opens on the focused one", w["a"][:2] == (1, 0) and w["b"][:2] == (2, 1), w)
            check("at that monitor's place", w["b"][2] >= 1000, w)
            do("focusmonitor -1")
            check("each keeps its workspace when the focus moves", focus() == first and shows() == {first: 1, "RIGHT-1": 2} and json.loads(ipc("j/activewindow"))["title"] == "a", (focus(), shows()))

            do("workspace 2")
            check("going to a workspace shown elsewhere goes to that monitor", focus() == "RIGHT-1" and shows() == {first: 1, "RIGHT-1": 2}, (focus(), shows()))
            do("workspace 4")
            check("an unused one opens on the current monitor", shows() == {first: 1, "RIGHT-1": 4} and homes()[2] == "RIGHT-1", (shows(), homes()))
            do(f"focusmonitor {first}")
            do("workspace 2")
            check("a hidden one with windows returns to its own monitor", focus() == "RIGHT-1" and shows() == {first: 1, "RIGHT-1": 2}, (focus(), shows()))
            do(f"focusmonitor {first}")
            do("workspace 7")
            check("a workspace rule picks the monitor", focus() == "RIGHT-1" and shows()["RIGHT-1"] == 7, (focus(), shows()))
            do("workspace 2")

            do(f"swapactiveworkspaces {first} RIGHT-1")
            w = where()
            check("swapping trades workspaces with their windows", shows() == {first: 2, "RIGHT-1": 1} and w["a"][:2] == (1, 1) and w["b"][:2] == (2, 0), (shows(), w))
            check("and leaves the focus on the monitor", focus() == "RIGHT-1" and json.loads(ipc("j/activewindow"))["title"] == "a", focus())
            heard()
            do(f"movecurrentworkspacetomonitor {first}")
            w = where()
            check("moving the current workspace takes the focus along", focus() == first and shows()[first] == 1 and w["a"][1] == 0, (focus(), shows(), w))
            check("the other monitor shows something else", shows()["RIGHT-1"] not in (1, 2), shows())
            check("and it is announced", any(e == f"moveworkspace>>1,{first}" for e in heard()))
            do("moveworkspacetomonitor 2 RIGHT-1")
            check("moving a hidden one only changes where it belongs", focus() == first and shows()[first] == 1 and homes()[2] == "RIGHT-1" and where()["b"][1] == 1, (homes(), where()))
            do("focusworkspaceoncurrentmonitor 2")
            check("a workspace can be brought here", focus() == first and shows()[first] == 2 and where()["b"][1] == 0, (shows(), where()))
            do("movewindow mon:RIGHT-1")
            w = where()
            check("a window can be sent to a monitor", focus() == "RIGHT-1" and w["b"][1] == 1 and w["b"][0] == shows()["RIGHT-1"], (focus(), w, shows()))
            check("an unknown monitor is an error", do("focusmonitor NOPE-1") != "ok" and do("moveworkspacetomonitor 1 NOPE-1") != "ok" and do("movewindow mon:NOPE-1") != "ok")

            # Where an app's own window is
            do("workspace 5")
            here = focus()
            there = first if here != first else "RIGHT-1"
            surf = eye.toplevel()
            eye.show(surf, eye.shm_buffer(8, 8, 1, lambda x, y: 0xFF605040), 8, 8, dst=(200, 200))
            eye.sync()
            check("a window is told which monitor it is on", eye.log == [(surf, "enter", here)], eye.log)
            eye.log.clear()
            do(f"movewindow mon:{there}")
            eye.sync()
            check("and when it moves to another", sorted(eye.log) == sorted([(surf, "leave", here), (surf, "enter", there)]), eye.log)
            eye.req(surf + 2, 0)
            eye.req(surf + 1, 0)
            eye.req(surf, 0)
            eye.sync()
            ipc("keyword monitor RIGHT-1,1600x1200@60,1000x0,1")
            eye.sync()
            check("a new scale is announced for that monitor only", eye.named()["RIGHT-1"]["scale"] == 1 and eye.named()[first]["done"] == 1 and eye.named()["RIGHT-1"]["done"] == 2, eye.outs)
            ipc("keyword monitor RIGHT-1,1600x1200@60,1000x0,2")
            do("focusmonitor RIGHT-1")

            # A bar on each: reserved space stays with its own monitor
            bars = Panels(path)
            bars.setup()
            bars.panel_at("right-bar", 2, 0, 40, 13, 40)
            bars.roundtrip()
            do(f"focusmonitor {first}")
            r = {m["name"]: m["reserved"] for m in json.loads(ipc("j/monitors"))}
            check("a bar reserves space on its own monitor only", r == {first: [0, 0, 0, 0], "RIGHT-1": [0, 40, 0, 0]}, r)
            lay = json.loads(ipc("j/layers"))
            check("and is listed there, at that monitor's width", [p["w"] for lv in lay["RIGHT-1"]["levels"].values() for p in lv] == [800] and not [p for lv in lay[first]["levels"].values() for p in lv], lay)

            # Panels that ask for a monitor get it, wherever the focus is, and close with it
            out = next(i for i, d in eye.outs.items() if d.get("name") == "RIGHT-1")
            ps, pl = eye.new(), eye.new()
            eye.req(eye.comp, 0, struct.pack("<I", ps))
            eye.req(eye.layer, 0, struct.pack("<IIIII", pl, ps, out, 2, 5) + b"dock\0\0\0\0")
            eye.req(pl, 0, struct.pack("<II", 0, 30))
            eye.req(pl, 1, struct.pack("<I", 14))
            eye.req(ps, 6)
            eye.roundtrip()
            eye.roundtrip()
            size = [struct.unpack("<III", b)[1:] for o, op, b in eye.events if (o, op) == (pl, 0)]
            lay = json.loads(ipc("j/layers"))
            on = [m for m in lay for lv in lay[m]["levels"].values() for p in lv if p["namespace"] == "dock"]
            check("a panel opens on the monitor it asks for", focus() == first and on == ["RIGHT-1"] and size == [(800, 30)], (focus(), on, size))

            do("focusmonitor RIGHT-1")
            check("removing a monitor keeps its windows", ipc("output remove RIGHT-1") == "ok" and focus() == first and set(where()) == {"a", "b"} and {v[1] for v in where().values()} == {0}, (focus(), where()))
            do(f"workspace {where()['b'][0]}")
            closed = []
            for _ in range(3):
                eye.roundtrip()
                closed += [1 for o, op, b in eye.events if (o, op) == (pl, 1)]
                eye.read()
            check("apps hear that it is gone", list(eye.named()) == [first], (eye.gone, eye.outs))
            lay = json.loads(ipc("j/layers"))
            check("the panel made for it closes, the other bar moves along", closed == [1] and [p["namespace"] for lv in lay[first]["levels"].values() for p in lv] == ["right-bar"], (closed, lay))
            check("and its workspaces can still be opened", json.loads(ipc("j/activewindow")).get("title") == "b", shows())
            check("every app is still connected", eye.roundtrip() and all(c.roundtrip() and c.error is None for c in apps.values()))
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "monitors: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
