"""How the remote desktop feels on a real Amiga, in numbers.

    python3 scripts/bench_live.py <name or address>               amigentd on 6801
    python3 scripts/bench_live.py <name or address> --port 6811   a second copy
    python3 scripts/bench_live.py <name or address> --json out.json

Starts a Viewer with a stand-in page, opens console windows on the Amiga's front
screen through a command channel and measures what the page gets: how long a
window takes to appear and to be complete, how often the picture changes while
text runs and the pointer moves, and how long input takes. Needs a Workbench in
front and leaves nothing open. Nobody should use the Amiga meanwhile.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from bench_viewer import Page  # noqa: E402

from amigent.channel import Commands  # noqa: E402
from amigent.viewer import Viewer  # noqa: E402


class LivePage(Page):
    """Also keeps when which tiles came."""

    def __init__(self, port, token):
        self.log: list = []  # (time, set of (x, y))
        super().__init__(port, token)

    def _tiles(self, data):
        before = dict(self.tiles)
        super()._tiles(data)
        self.log.append((time.perf_counter(), {k for k, v in self.tiles.items() if before.get(k) is not v}))

    def since(self, start, box=None):
        """Times of messages that touched box (x0, y0, x1, y1) since start."""
        out = []
        for at, tiles in list(self.log):
            if at >= start and (box is None or any(
                    x + 64 > box[0] and x < box[2] and y + 64 > box[1] and y < box[3] for x, y in tiles)):
                out.append(at)
        return out


def updates(times, seconds) -> float:
    """Visible changes a second: messages within one 60 Hz picture count once."""
    return len({int(t * 60) for t in times}) / seconds


def median(values):
    return statistics.median(values) if values else float("nan")


def run(host: str, port: int) -> dict:
    out: dict = {}
    ctl = Commands(host, 6800, port)
    ctl.person = True  # the pointer moves meanwhile: an agent's commands would be refused
    viewer = Viewer(host, screen_port=port)
    viewer.start(0)
    t0 = time.perf_counter()
    page = LivePage(viewer.port, viewer.token)
    stop = threading.Event()
    try:
        while not viewer.screen.width and time.perf_counter() - t0 < 20:
            time.sleep(0.01)
        w, h = viewer.screen.width, viewer.screen.height
        if not w:
            raise SystemExit("no picture from the Amiga")
        every = {(x, y) for y in range(0, h, 64) for x in range(0, w, 64)}
        done = page.wait(lambda: every <= page.tiles.keys(), 60)
        out.update(screen=f"{w}x{h}", protocol=viewer.screen.protocol, full_picture=(done or t0 + 60) - t0)
        time.sleep(2)

        # windows, with the pointer far away and moving as a hand does
        def wiggle():
            n = 0
            while not stop.is_set():
                n += 1
                page.send({"t": "move", "x": int(120 + 60 * math.cos(n / 9)), "y": int(h - 160 + 60 * math.sin(n / 9))})
                time.sleep(1 / 60)
        mover = threading.Thread(target=wiggle, daemon=True)
        mover.start()
        ww, wh = min(700, w // 2), min(400, h // 2)
        box = ((w - ww) // 2, h // 5, (w + ww) // 2, h // 5 + wh)  # clear of clocks in the corners
        first, whole = [], []
        for line, where in (("Echo bench*NList S: LFORMAT %n*NWait 2", "bench-window"),
                            ("List C:*NList LIBS:*NList C:", "bench-text")):
            ctl.exec(f'Echo >RAM:{where} "{line}"')
        # the window opens somewhere in the first half second and is full soon after
        for i in range(5):
            start = time.perf_counter()
            ctl.exec(f'Run <NIL: >"CON:{box[0]}/{box[1]}/{ww}/{wh}/bench {i}" Execute RAM:bench-window')
            time.sleep(3.5)
            hits = page.since(start, box)
            if hits:
                first.append(hits[0] - start)
                # what closing it uncovers comes after the two seconds' wait
                whole.append(next((a for a, b in zip(hits, hits[1:]) if b - a > 1), hits[-1]) - start)
        out["window_first_ms"], out["window_whole_ms"] = 1000 * median(first), 1000 * median(whole)

        # running text with the pointer moving: how often does the picture change?
        start = time.perf_counter()
        ctl.exec(f'Run <NIL: >"CON:{box[0]}/{box[1]}/{ww}/{wh}/bench" Execute RAM:bench-text')
        time.sleep(3)
        times = page.since(start, box)
        span = max(times) - min(times) if len(times) > 1 else 1
        out["text_updates_per_s"] = updates(times, max(span, 0.25))
        gaps = [b - a for a, b in zip(times, times[1:])]
        out["text_longest_gap_ms"] = 1000 * max(gaps, default=float("nan"))
        stop.set()
        mover.join()
        time.sleep(2)

        # one key into a shell, as a hand types: when does the character show?
        ctl.exec(f'NewShell "CON:{box[0]}/{box[1]}/{ww}/{wh}/bench"')
        page.send({"t": "move", "x": box[0] + ww // 2, "y": box[1] + wh // 2})
        time.sleep(3)
        shown = []
        for i in range(20):
            start = time.perf_counter()
            for down in (True, False):
                page.send({"t": "key", "code": 0x32, "down": down, "q": 0})  # x
            time.sleep(0.35 + 0.017 * i)
            if hits := page.since(start, box):
                shown.append(hits[0] - start)
        for _ in range(20):
            for down in (True, False):
                page.send({"t": "key", "code": 0x41, "down": down, "q": 0})  # backspace
            time.sleep(0.03)
        page.send({"t": "text", "s": "endcli\n"})
        out["key_to_picture_ms"] = 1000 * median(shown)
        out["key_to_picture_worst_ms"] = 1000 * max(shown, default=float("nan"))
        out["keys_shown"] = len(shown)
        out["input_answer_ms"] = viewer.rtt
        time.sleep(3)

        b0, start = page.bytes, time.perf_counter()
        time.sleep(5)
        out["idle_page_Bps"] = (page.bytes - b0) / (time.perf_counter() - start)
        c = ctl.exec("CPU", timeout=5).output.strip().splitlines()
        out["cpu"] = c[0] if c else ""
    finally:
        stop.set()
        ctl.exec("Delete RAM:bench-window RAM:bench-text QUIET")
        viewer.retire()
        ctl.close()
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("host")
    p.add_argument("--port", type=int, default=6801)
    p.add_argument("--json")
    args = p.parse_args()
    result = run(args.host, args.port)
    for key, value in result.items():
        print(f"{key:22} {value:.0f}" if isinstance(value, float) and value > 10 else f"{key:22} {value}")
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()
