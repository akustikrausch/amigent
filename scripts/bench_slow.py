"""What the remote desktop costs a slow Amiga, and how it feels there.

    python3 scripts/bench_slow.py <name or address> [--port 6811] [--runs 3]

For a 7 MHz machine with a 640x256 Workbench in front, real or emulated (WinUAE:
cpu_speed=real, and the emulator must keep up: Windows slows the timers of programs
in the background down, then everything here looks worse than it is). Types a file
into a window and starts commands while a stand-in page watches, with the pointer
still and moving, and types into a Shell. Nobody should use the Amiga meanwhile.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_live import LivePage, updates  # noqa: E402

from amigent.channel import Commands  # noqa: E402
from amigent.viewer import Viewer  # noqa: E402

BOX = (170, 51, 490, 179)
WINDOW = f"CON:{BOX[0]}/{BOX[1]}/{BOX[2] - BOX[0]}/{BOX[3] - BOX[1]}"
TEXT = f'Type >"{WINDOW}/bench" S:Startup-Sequence'


def once(host: str, port: int) -> dict:
    out: dict = {}
    ctl = Commands(host, 6800, port)
    ctl.person = True  # the pointer moves meanwhile: an agent's commands would be refused

    def run(command: str) -> float:
        start = time.perf_counter()
        ctl.exec(command, timeout=120)
        return time.perf_counter() - start

    run('Echo >RAM:bench-window "Echo bench*NWait 2"')
    out["text alone s"] = min(run(TEXT) for _ in range(2))
    viewer = Viewer(host, screen_port=port)
    begin = time.perf_counter()
    viewer.start(0)
    page = LivePage(viewer.port, viewer.token)
    stop = threading.Event()
    try:
        every = {(x, y) for y in range(0, 256, 64) for x in range(0, 640, 64)}
        out["first picture s"] = (page.wait(lambda: every <= page.tiles.keys(), 60) or begin + 60) - begin
        time.sleep(5)

        def both(how: str) -> None:
            starts = []
            for i in range(4):
                starts.append(run(f'Run <NIL: >"{WINDOW}/b{i}" Execute RAM:bench-window'))
                time.sleep(5.5)
            out[f"{how}: a command starts s"] = statistics.median(starts)
            start = time.perf_counter()
            out[f"{how}: text s"] = took = run(TEXT)
            times = [t for t in page.since(start, BOX) if t < start + took]
            out[f"{how}: changes/s"] = updates(times, took)

        def wiggle() -> None:
            n = 0
            while not stop.is_set():
                n += 1
                page.send({"t": "move", "x": int(60 + 30 * math.cos(n / 9)), "y": int(215 + 25 * math.sin(n / 9))})
                time.sleep(1 / 60)

        both("pointer still")
        mover = threading.Thread(target=wiggle, daemon=True)
        mover.start()
        time.sleep(1)
        both("pointer moving")
        stop.set()
        mover.join()
        time.sleep(3)

        def key(code: int) -> None:
            for down in (True, False):
                page.send({"t": "key", "code": code, "down": down, "q": 0})

        run(f'NewShell "{WINDOW}/bench"')
        page.send({"t": "move", "x": 330, "y": 115})
        time.sleep(4)
        shown = []
        for i in range(16):
            start = time.perf_counter()
            key(0x32)  # x
            time.sleep(0.5 + 0.017 * i)
            if hits := page.since(start, BOX):
                shown.append(hits[0] - start)
        for _ in range(17):
            key(0x41)  # backspace
            time.sleep(0.05)
        time.sleep(1)
        page.send({"t": "text", "s": "endcli\n"})
        time.sleep(2)
        out["a key shows ms"] = 1000 * statistics.median(shown) if shown else float("nan")
        out["slowest key ms"] = 1000 * max(shown, default=float("nan"))
        out["keys shown of 16"] = len(shown)
    finally:
        stop.set()
        viewer.retire()
        ctl.exec("Delete RAM:bench-window QUIET", timeout=60)
        ctl.close()
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("host")
    p.add_argument("--port", type=int, default=6801)
    p.add_argument("--runs", type=int, default=1)
    args = p.parse_args()
    results = [once(args.host, args.port) for _ in range(args.runs)]
    for name in results[0]:
        values = [r[name] for r in results]
        print(f"{name:34}{statistics.median(values):9.2f}   {' '.join(f'{v:.2f}' for v in values)}")


if __name__ == "__main__":
    main()
