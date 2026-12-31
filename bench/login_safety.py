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


def sleeps_and_wakes() -> None:
    """A real suspend to RAM. The shared folder does not survive it, so what follows goes over a serial line. Plain VGA:
    virtio's own driver loses its buffers in S3, whatever runs on it."""
    vm = VM(KERNEL, SESSION, {"osmund-wm": WM}, ["-device", "VGA,xres=1280,yres=800"], serial=True)
    (vm.share / "hypr.conf").write_text(CONF)
    try:
        vm.wait(lambda: (vm.share / "wm.log").exists() and "READY" in (vm.share / "wm.log").read_text(), 40, "the session")
        client(vm, "/share/ready")
        vm.run("cp $(command -v busybox) /run/busybox; stty -F /dev/ttyS1 raw -echo; setsid /run/busybox sh </dev/ttyS1 >/dev/ttyS1 2>&1 &")
        vm.run(
            f"W=$(ls /run/user/{UID} | grep -E '^wayland-[0-9]+$' | head -1); setsid setpriv --reuid {UID} --regid {UID} --clear-groups "
            f"env HOME=/run/user/{UID} XDG_RUNTIME_DIR=/run/user/{UID} WAYLAND_DISPLAY=$W foot sh -c 'cat >/run/user/{UID}/typed' >/dev/null 2>&1 &"
        )
        typed = lambda: vm.serial(f"/run/busybox cat /run/user/{UID}/typed").strip()  # noqa: E731
        eventually(lambda: (vm.type("x\n"), time.sleep(0.5), "x" in typed())[-1], 60)
        time.sleep(0.5)
        # /usr is a shared folder too: a program that touched a page of its own file for the first time after waking would
        # hang on it. Read every file they have mapped into memory first. That includes systemd-sleep, which freezes the
        # session before sleeping and thaws it afterwards; the host's sleep hooks would run from /usr, so they are left out.
        vm.run("mount -t tmpfs none /usr/lib/systemd/system-sleep; F=/usr/lib/systemd/systemd-sleep; cat $F $(ldd $F | busybox awk '/=> \\// {print $3}') >/dev/null")
        vm.run("for p in 1 $(pidof osmund-wm foot cat dbus-daemon systemd-logind); do busybox awk '$6 ~ /^\\// {print $6}' /proc/$p/maps; done | sort -u | while read -r f; do [ -f \"$f\" ] && cat \"$f\" >/dev/null; done")
        before, after = vm.dir / "before.png", vm.dir / "after.png"
        vm.screenshot(before)
        # The serial line is off while asleep and loses what is sent to it, so the machine says when it is back
        # A long line can lose characters on its way into a busy machine, so only a short name is sent.
        vm.run("cat >/run/nap <<'E'\necho asking; systemctl suspend 2>&1; echo asked $?\nuntil /run/busybox dmesg | /run/busybox grep -q 'PM: suspend exit'; do /run/busybox sleep 0.1; done\nE")
        vm.serial_start(". /run/nap")
        status = lambda: vm.cmd("query-status")["return"]["status"]  # noqa: E731
        asleep = eventually(lambda: status() == "suspended", 45)
        check("suspends", asleep, status())
        if not asleep:
            print("serial line:", repr(vm.serial_so_far()))
            print(vm.run("systemctl list-jobs --no-pager; systemctl status systemd-suspend --no-pager | tail -12; journalctl -b -u systemd-logind --no-pager | tail -5; dmesg | tail -12", 40))
            return
        vm.cmd("system_wakeup")
        vm.serial_result()

        def same() -> bool:
            vm.screenshot(after)
            return after.read_bytes() == before.read_bytes()

        check("after waking, the picture is back", eventually(same, 15))

        # The kernel reconnects the keyboard in the background after waking and drops what is typed before that, so type
        # again, as a person would
        def arrives() -> bool:
            vm.type("awake\n")
            time.sleep(0.3)
            return typed().endswith("awake")

        ok = eventually(arrives, 20)
        check("and typing works", ok, "" if ok else [typed(), vm.serial(
            "/run/busybox grep . /sys/fs/cgroup/user.slice/cgroup.events; for p in 1 $(/run/busybox pidof osmund-wm systemd-sleep systemd-logind); do echo; /run/busybox head -c 60 /proc/$p/stat; echo; /run/busybox cat /proc/$p/stack; done; /run/busybox dmesg | /run/busybox tail -3")])
        check("and shows", eventually(lambda: not same()))
        shot(vm, "5-awake")
    except (TimeoutError, OSError) as e:
        check("the suspend test runs to its end", False, e)
    finally:
        vm.close()


def main() -> int:
    blind = threading.Thread(target=without_screen)
    blind.start()
    sleeper = threading.Thread(target=sleeps_and_wakes)
    sleeper.start()
    vm = VM(KERNEL, SESSION, {"osmund-wm": WM}, ["-device", "virtio-vga,xres=1280,yres=800", "-device", "virtio-mouse-pci"])
    share = vm.share
    (share / "hypr.conf").write_text(CONF)
    try:
        read = lambda f: (share / f).read_text(errors="replace") if (share / f).exists() else ""  # noqa: E731
        up = eventually(lambda: "READY" in read("wm.log"), 40)
        check("starts as a login session", up, read("wm.err") + read("session.log"))
        if not up:
            blind.join()
            sleeper.join()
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

        # Many times over: keys, focus and logind's messages can arrive in any order around a switch
        stuck = []
        for i in range(15):
            vm.keys("ctrl", "alt", "f2")
            eventually(lambda: active() == "tty2")
            vm.keys("ctrl", "alt", "f1")
            eventually(lambda: active() == "tty1")
            time.sleep(0.4)
            word = "abcdefghijklmno"[i] * 3
            vm.type(word + "\n")
            if not eventually(lambda: read("typed").endswith(word + "\n"), 5):
                stuck.append(i)
                break
        check("and every time after that", not stuck, (stuck, read("typed")[-20:], vm.run("dmesg | grep segfault")))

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
    sleeper.join()
    print("FAILED: " + ", ".join(failures) if failures else "login safety: all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
