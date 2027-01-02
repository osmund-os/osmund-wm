#!/usr/bin/env python3
"""The command tool, as `osmund-wm ctl` and under the name `hyprctl`. Compared with the real hyprctl where that is installed.

Usage: ctl_e2e.py [path/to/osmund-wm]
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from input_e2e import check, failures  # noqa: E402
from layers_e2e import Panels  # noqa: E402

WM = str(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "build" / "osmund-wm").resolve())


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="osw_ct_") as rt:
        os.chmod(rt, 0o700)
        env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")}
        env.update(XDG_RUNTIME_DIR=rt, HOME=rt)
        Path(f"{rt}/c").write_text("animations {\n enabled = false\n}\n")
        os.symlink(WM, f"{rt}/hyprctl")
        wm = subprocess.Popen([WM, "--backend", "headless", "--width", "1000", "--height", "800", "--config", f"{rt}/c"], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            ready = wm.stdout.readline()
            sig = re.search(r"ipc=\S*/hypr/([^/]+)/", ready).group(1)
            here = {**env, "HYPRLAND_INSTANCE_SIGNATURE": sig}

            def run(tool: list[str], *args: str, e: dict | None = None) -> tuple[int, str]:
                r = subprocess.run([*tool, *args], env=e or here, capture_output=True, text=True, timeout=60)
                return r.returncode, r.stdout

            ctl, alias = [WM, "ctl"], [f"{rt}/hyprctl"]
            app = Panels(f"{rt}/" + re.search(r"socket=(\S*)", ready).group(1))
            app.setup()
            for title in ("one", "two"):
                s = app.toplevel()
                b = title.encode() + b"\0"
                app.req(s + 2, 2, len(b).to_bytes(4, "little") + b + b"\0" * (-len(b) % 4))
                app.show(s, app.shm_buffer(8, 8, 1, lambda x, y: 0xFF405060), 8, 8, dst=(200, 200))
            app.roundtrip()

            rc, out = run(ctl, "clients", "-j")
            clients = json.loads(out)
            check("it lists windows", rc == 0 and sorted(w["title"] for w in clients) == ["one", "two"], out[:200])
            check("and does so under the other name too", run(alias, "-j", "clients") == (rc, out))
            addr = next(w["address"] for w in clients if w["title"] == "one")
            run(ctl, "--batch", f"dispatch setfloating address:{addr} ; dispatch resizewindowpixel exact 420 310,address:{addr} ; dispatch movewindowpixel exact 115 75,address:{addr}")
            after = next(w for w in json.loads(run(ctl, "-j", "clients")[1]) if w["address"] == addr)
            check("resizewindowpixel and movewindowpixel place a floating window", after["floating"] and after["size"] == [420, 310] and after["at"] == [115, 75], after)
            run(ctl, "dispatch", "movewindowpixel", f"-15 25,title:^(one)$")
            after2 = next(w for w in json.loads(run(ctl, "-j", "clients")[1]) if w["address"] == addr)
            check("relative movewindowpixel by title moves it", after2["at"] == [100, 100], after2)
            check("it does what a key binding does", run(alias, "dispatch", "workspace", "3") == (0, "ok\n") and json.loads(run(ctl, "-j", "activeworkspace")[1])["id"] == 3)
            check("several commands at once", run(alias, "--batch", "dispatch workspace 1 ; keyword general:gaps_out 7")[0] == 0 and json.loads(run(ctl, "getoption", "general:gaps_out", "-j")[1])["int"] == 7)
            long = " ; ".join(["dispatch workspace 2"] * 900 + ["dispatch workspace 5"])
            run(alias, "--batch", long)
            check("a very long batch is carried out to its end", json.loads(run(ctl, "-j", "activeworkspace")[1])["id"] == 5, len(long))
            check("quiet prints nothing", run(alias, "-q", "reload") == (0, ""))
            check("a program keeps its own flags", run(ctl, "dispatch", "exec", f"touch {rt}/made -j --help")[0] == 0)
            nowhere = {k: v for k, v in here.items() if k != "HYPRLAND_INSTANCE_SIGNATURE"}
            check("not knowing which session is an error", run(ctl, "clients", e=nowhere)[0] == 1)
            check("one can be given by number or signature", run(ctl, "-i", "0", "-j", "clients", e=nowhere)[1] == run(ctl, "-j", "clients")[1] == run(ctl, "-i", sig, "-j", "clients", e=nowhere)[1])
            check("one that isn't there is an error", run(ctl, "-i", "gone", "clients")[0] == 4)
            check("without a command it explains itself", run(ctl)[0] == 1 and "usage" in run(ctl, "--help")[1])

            real = shutil.which("hyprctl")
            if real and Path(real).resolve() != Path(WM):
                for args in (["clients", "-j"], ["-j", "monitors"], ["monitors", "all", "-j"], ["layers", "-j"], ["activewindow", "-j"], ["workspaces", "-j"], ["getoption", "general:border_size", "-j"], ["version"], ["binds", "-j"],
                             ["dispatch", "togglefloating"], ["dispatch", "resizeactive", "-20", "0"], ["dispatch", "nosuchthing"], ["keyword", "general:gaps_in", "3"], ["--batch", "dispatch cyclenext ; dispatch togglefloating"]):
                    a, b = run([real], *args), run(alias, *args)
                    check("same as the real one: " + " ".join(args), a[0] == b[0] and a[1].strip() == b[1].strip(), (a[0], a[1][:160], b[0], b[1][:160]))
                check("and without a session", run([real], "-i", "gone", "clients")[0] != 0 and run([real], "clients", e=nowhere)[0] == run(alias, "clients", e=nowhere)[0], run([real], "clients", e=nowhere))
            else:
                print("SKIP the real hyprctl is not installed")
        finally:
            wm.send_signal(signal.SIGTERM)
            wm.wait(5)
    print("FAILED: " + ", ".join(failures) if failures else "ctl: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
