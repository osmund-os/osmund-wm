#!/usr/bin/env python3
"""Checks that osmund-wm is safe as a real login session, in a virtual machine (see vm.py).

  - keys never reach the text console underneath, and the console works again after an exit, a crash or kill -9
  - Ctrl+Alt+F2 shows another console that can be typed on, and Ctrl+Alt+F1 brings the session back
  - when it cannot run a session it exits with an error, so the login can fall back to another desktop

Usage: login_safety.py KERNEL [path/to/osmund-wm] [output directory]
"""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vm import UID, VM  # noqa: E402

KERNEL = sys.argv[1]
WM = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent.parent / "build" / "osmund-wm"
OUT = Path(sys.argv[3]) if len(sys.argv) > 3 else None

# As a login script would: run the compositor, and start something else if it fails.
# `cat` stands in for the fallback desktop and catches any key that leaked into the console meanwhile.
SESSION = """
export HOME=/home/tester
echo $XDG_SESSION_ID >/share/session-id
[ -e /share/no-wm ] && exec sleep 1000
/share/osmund-wm --backend drm --renderer cpu --config /share/hypr.conf >>/share/wm.log 2>>/share/wm.err
echo $? >/share/wm.rc
exec cat >/share/fallback
"""
CONF = "general {\n    layout = dwindle\n}\nanimations {\n    enabled = false\n}\n"
KBMODE = "python3 -c \"import fcntl,struct,os;print(struct.unpack('i',fcntl.ioctl(os.open('/dev/tty%d',os.O_RDWR|os.O_NOCTTY),0x4B44,b'\\0'*4))[0])\""
K_OFF = "4"
failures: list[str] = []


def check(name: str, ok: bool, info: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"), flush=True)
    if not ok:
        failures.append(name)


def eventually(f, secs: float = 8) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if f():
            return True
        time.sleep(0.1)
    return False


def shot(vm: VM, name: str) -> None:
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
        vm.screenshot(OUT / f"{name}.png")


def client(vm: VM, name: str) -> None:
    vm.run(
        f"cd /home/tester; W=$(ls /run/user/{UID} | grep -E '^wayland-[0-9]+$' | head -1); "
        f"setsid setpriv --reuid {UID} --regid {UID} --clear-groups env HOME=/home/tester XDG_RUNTIME_DIR=/run/user/{UID} WAYLAND_DISPLAY=$W foot sh -c 'cat >{name}' >/dev/null 2>&1 &"
    )
    # However slow the machine is, the window is ready once it has echoed an Enter
    def answers() -> bool:
        vm.keys("ret")
        time.sleep(0.3)
        return bool(target.read_text() if (target := vm.share / Path(name).name).exists() else "")

    eventually(answers, 60)


def hyprctl(vm: VM, command: str) -> str:
    code = (
        "import re,socket;s=socket.socket(socket.AF_UNIX);s.settimeout(5);"
        "s.connect(re.search(r'ipc=(\\S*)',open('/share/wm.log').read())[1]);"
        f"s.sendall({command!r}.encode());print(s.recv(65536).decode())"
    )
    return vm.run(f'python3 -c "{code}"')


def without_screen() -> None:
    vm = VM(KERNEL, SESSION, {"osmund-wm": WM}, [])
    (vm.share / "hypr.conf").write_text(CONF)
    try:
        f = vm.share / "wm.rc"
        check("without a screen it exits with an error, not a black screen", eventually(lambda: f.exists() and f.read_text().strip() == "1", 30), (vm.share / "wm.err").read_text() if (vm.share / "wm.err").exists() else "")
        check("and says why", "no usable screen" in (vm.share / "wm.err").read_text(), (vm.share / "wm.err").read_text())
    finally:
        vm.close()


def main() -> int:
    blind = threading.Thread(target=without_screen)
    blind.start()
    vm = VM(KERNEL, SESSION, {"osmund-wm": WM}, ["-device", "virtio-vga,xres=1280,yres=800", "-device", "virtio-mouse-pci"])
    share = vm.share
    (share / "hypr.conf").write_text(CONF)
    try:
        read = lambda f: (share / f).read_text(errors="replace") if (share / f).exists() else ""  # noqa: E731
        up = eventually(lambda: "READY" in read("wm.log"), 40)
        check("starts as a login session", up, read("wm.err") + read("session.log"))
        if not up:
            blind.join()
            return 1
        check("on the real screen", "DrmKms" in read("wm.log"), read("wm.log"))
        check("the console keyboard is off", vm.run(KBMODE % 1) == K_OFF, vm.run(KBMODE % 1))
        client(vm, "/share/typed")
        vm.type("secret one\n")
        check("typing reaches the window", eventually(lambda: read("typed").lstrip() == "secret one\n"), repr(read("typed")))
        shot(vm, "1-session")

        r = vm.run(f"setpriv --reuid {UID} --regid {UID} --clear-groups env XDG_SESSION_ID=$(cat /share/session-id) XDG_RUNTIME_DIR=/run/user/{UID} timeout 10 /share/osmund-wm --backend drm; echo rc=$?")
        check("a second compositor is refused, with an error", "rc=1" in r and "another desktop" in r, r)

        vm.run("setsid sh -c 'exec cat </dev/tty2 >/share/tty2' >/dev/null 2>&1 & sleep 0.2")
        vm.keys("ctrl", "alt", "f2")
        active = lambda: vm.run("cat /sys/class/tty/tty0/active")  # noqa: E731
        check("Ctrl+Alt+F2 shows another console", eventually(lambda: active() == "tty2"), active())
        check("which can be typed on", vm.run(KBMODE % 2) != K_OFF, vm.run(KBMODE % 2))
        vm.type("on two\n")
        check("and gets the keys", eventually(lambda: "on two" in read("tty2")), repr(read("tty2")))
        check("while the session gets none", read("typed").lstrip() == "secret one\n", repr(read("typed")))
        shot(vm, "2-other-console")
        cpu = lambda: int(vm.run("set -- $(cat /proc/$(pidof osmund-wm)/stat); echo $((${14} + ${15}))"))  # noqa: E731
        a = cpu()
        time.sleep(1)
        check("and it idles in the background", cpu() - a <= 2, cpu() - a)
        vm.keys("ctrl", "alt", "f1")
        check("Ctrl+Alt+F1 comes back", eventually(lambda: active() == "tty1"), active())
        time.sleep(0.5)
        vm.type("again\n")
        check("typing works again", eventually(lambda: read("typed").lstrip() == "secret one\nagain\n"), repr(read("typed")))
        check("with the console keyboard off", vm.run(KBMODE % 1) == K_OFF)
        shot(vm, "3-back")

        # The kernel's own view of the screen, not what osmund-wm says about it
        lit = lambda: vm.run("grep -h . /sys/class/drm/card*-*/enabled")  # noqa: E731
        check("dpms off is accepted", hyprctl(vm, "dispatch dpms off") == "ok")
        check("and the screen really goes off", eventually(lambda: lit() == "disabled"), lit())
        shot(vm, "4-screen-off")
        a = cpu()
        vm.type("dark\n")
        time.sleep(1)
        check("it stays off while typing, without drawing", lit() == "disabled" and cpu() - a <= 4, (lit(), cpu() - a))
        vm.keys("ctrl", "alt", "f2")
        eventually(lambda: active() == "tty2")
        vm.keys("ctrl", "alt", "f1")
        eventually(lambda: active() == "tty1")
        time.sleep(1)
        check("and stays off when coming back from another console", lit() == "disabled", lit())
        hyprctl(vm, "dispatch dpms on")
        check("dpms on lights it again", eventually(lambda: lit() == "enabled"), lit())
        shot(vm, "4-screen-on")

        vm.run("kill -9 $(pidof osmund-wm)")
        check("kill -9: the login falls back", eventually(lambda: read("wm.rc").strip() == "137"), read("wm.rc"))
        check("and the console keyboard is back on", eventually(lambda: vm.run(KBMODE % 1) != K_OFF))
        vm.type("fallback\n")
        check("and works, with no earlier key leaked into it", eventually(lambda: read("fallback") == "fallback\n"), repr(read("fallback")))

        def restart(how: str) -> str:
            for f in ("wm.rc", "wm.log", "wm.err", "fallback"):
                (share / f).unlink(missing_ok=True)
            return vm.run(f"systemctl stop osm-session; sleep 0.5; {how}; systemctl start --no-block osm-session")

        restart("true")
        check("starts again", eventually(lambda: "READY" in read("wm.log"), 15), read("wm.err"))
        vm.run("kill -TERM $(pidof osmund-wm)")
        check("a normal exit reports success", eventually(lambda: read("wm.rc").strip() == "0"), read("wm.rc"))
        check("and gives the console back", eventually(lambda: vm.run(KBMODE % 1) != K_OFF))

        r = vm.run(f"setpriv --reuid {UID} --regid {UID} --clear-groups env DBUS_SYSTEM_BUS_ADDRESS=unix:path=/none XDG_RUNTIME_DIR=/run/user/{UID} timeout 10 /share/osmund-wm --backend drm; echo rc=$?")
        check("without logind it exits with an error", "rc=1" in r and "cannot control" in r, r)
    finally:
        vm.close()

    blind.join()
    print("FAILED: " + ", ".join(failures) if failures else "login safety: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
