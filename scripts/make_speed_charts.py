"""Draw docs/screenshots/speed-lan.svg and how-it-waits.svg: the remote desktop in a home network.

Usage: make_speed_charts.py

The figures are medians of scripts/bench_live.py, four runs with 1.8.0 and nine with
1.9.0 on both sides, on the same accelerated A1200 over WiFi (docs/PERFORMANCE.md).
Change them here after a new measurement.
"""

from __future__ import annotations

from pathlib import Path

ROWS = [  # what, which way is good, 1.8.0, 1.9.0, unit, digits for each
    ("Picture changes a second", "while text scrolls; more is better", 1.2, 9.5, "", (1, 1)),
    ("A new window is complete after", "less is better", 1.1, 0.5, " s", (1, 1)),
    ("Longest time the picture stands still", "while text scrolls; less is better", 1.4, 0.4, " s", (1, 1)),
    ("Slowest of 20 typed keys to show", "less is better", 0.37, 0.14, " s", (2, 2)),
]
OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
W, LEFT, BARS = 760, 290, 390
STYLE = """<style>
  .bg{fill:#fcfcfb}.title{fill:#0b0b0b;font-size:17px;font-weight:600}
  .sub{fill:#52514e;font-size:12px}.case{fill:#0b0b0b;font-size:13px}
  .value{fill:#0b0b0b;font-size:12px;font-variant-numeric:tabular-nums}
  .axis{stroke:#c3c2b7;stroke-width:1}.old{fill:#8f8d84}.new{fill:#2a78d6}
  .ask{stroke:#8f8d84}.tell{stroke:#2a78d6}.ask,.tell{stroke-width:2;fill:none}
  .open{fill:#2a78d6;opacity:.16}.gap{fill:#8f8d84;opacity:.22}.change{fill:#eb6834}
  @media (prefers-color-scheme: dark){
    .bg{fill:#1a1a19}.title,.case,.value{fill:#f0efec}.sub{fill:#c3c2b7}
    .axis{stroke:#4a4a46}.old{fill:#8f8d84}.new{fill:#3987e5}.tell{stroke:#3987e5}
    .open{fill:#3987e5;opacity:.25}.change{fill:#d95926}}
</style>"""


def head(height: int, title: str, desc: str) -> list[str]:
    return [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" height="{height}" '
            'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" role="img" aria-labelledby="t d">',
            f'<title id="t">{title}</title>', f'<desc id="d">{desc}</desc>', STYLE,
            f'<rect class="bg" width="{W}" height="{height}" rx="10"/>',
            f'<text class="title" x="20" y="32">{title}</text>']


def text(x: float, y: float, words: str, cls: str = "sub", anchor: str = "start") -> str:
    return f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}">{words}</text>'


def bar(y: float, width: float, cls: str, label: str) -> str:
    return (f'<path class="{cls}" d="M{LEFT} {y}h{width - 4:.1f}a4 4 0 0 1 4 4v8a4 4 0 0 1 -4 4h-{width - 4:.1f}z"/>'
            + text(LEFT + width + 7, y + 12.5, label, "value"))


def speed() -> str:
    shown = [(r[0], *(f"{v:.{d}f}{r[4]}" for v, d in zip(r[2:4], r[5]))) for r in ROWS]
    title = "The remote desktop in a home network"
    out = head(96 + 62 * len(ROWS), title, "; ".join(f"{n}: {a} with 1.8.0, {b} with 1.9.0" for n, a, b in shown) + ".")
    out += [text(20, 52, "The same accelerated A1200, 1920×1080 Workbench, WiFi. Each pair of bars has its own scale."),
            f'<rect class="old" x="{LEFT}" y="64" width="12" height="12" rx="3"/>', text(LEFT + 18, 74.5, "Amigent 1.8.0"),
            f'<rect class="new" x="{LEFT + 120}" y="64" width="12" height="12" rx="3"/>',
            text(LEFT + 138, 74.5, "Amigent 1.9.0")]
    for i, ((name, note, old, new, _, _), (_, a, b)) in enumerate(zip(ROWS, shown)):
        y = 96 + 62 * i
        top = max(old, new)
        out += [text(LEFT - 14, y + 13, name, "case", "end"), text(LEFT - 14, y + 30, note, "sub", "end"),
                bar(y, BARS * old / top, "old", a), bar(y + 18, BARS * new / top, "new", b),
                f'<line class="axis" x1="{LEFT}" y1="{y - 4}" x2="{LEFT}" y2="{y + 38}"/>']
    return "\n".join([*out, "</svg>"]) + "\n"


def lane(y: int, name: str, x0: int, x1: int) -> list[str]:
    return [text(20, y + 4, name, "case"), f'<line class="axis" x1="{x0}" y1="{y}" x2="{x1}" y2="{y}"/>']


def arrow(x0: float, y0: float, x1: float, y1: float, cls: str) -> str:
    return f'<path class="{cls}" marker-end="url(#{cls})" d="M{x0} {y0}L{x1} {y1}"/>'


def waits() -> str:
    title = "Why changes show sooner"
    out = head(392, title, "Up to 1.8.0 the PC asks for the whole screen every half second, so a change waits for the "
               "next question. From 1.9.0 one question stays open and the Amiga answers when something changes.")
    out.append("<defs>" + "".join(
        f'<marker id="{c}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8" '
        f'markerUnits="userSpaceOnUse" orient="auto"><path class="{f}" d="M0 0L8 4L0 8z"/></marker>'
        for c, f in (("ask", "old"), ("tell", "new"))) + "</defs>")
    x0, x1 = 90, 735
    changes = (215, 430, 600)
    # up to 1.8.0: questions at fixed times
    out.append(text(20, 62, "Up to 1.8.0: the PC asks for the whole screen every half second", "case"))
    pc, amiga = 92, 166
    asks = (110, 325, 540)
    for change in changes:
        seen = next((a for a in (*asks, 755) if a > change), 755) + 36
        out.append(f'<rect class="gap" x="{change}" y="{pc}" width="{min(seen, x1) - change}" height="{amiga - pc}"/>')
    out += lane(pc, "PC", x0, x1) + lane(amiga, "Amiga", x0, x1)
    for at in asks:
        out += [arrow(at, pc + 1, at + 17, amiga - 2, "ask"), arrow(at + 19, amiga - 1, at + 36, pc + 2, "ask")]
    out += [f'<circle class="change" cx="{c}" cy="{amiga}" r="5"/>' for c in changes]
    out.append(text(x0, amiga + 26, "A change on the screen (orange) waits for the next question."))
    # from 1.9.0: one open question
    out.append(text(20, 240, "From 1.9.0: one question stays open, the Amiga answers when something changes", "case"))
    pc, amiga = 270, 344
    begin = 110
    for change in (*changes, None):
        stop = change if change else x1
        out.append(f'<rect class="open" x="{begin + 17}" y="{amiga - 9}" width="{stop - begin - 17}" height="18" rx="4"/>')
        begin = (change or 0) + 22
    out += lane(pc, "PC", x0, x1) + lane(amiga, "Amiga", x0, x1)
    out.append(arrow(110, pc + 1, 127, amiga - 2, "tell"))
    for change in changes:
        out += [arrow(change + 3, amiga - 5, change + 20, pc + 2, "tell"),
                arrow(change + 22, pc + 1, change + 39, amiga - 2, "tell"),
                f'<circle class="change" cx="{change}" cy="{amiga}" r="5"/>']
    out.append(text(x0, amiga + 28, "The question waits on the Amiga (blue), so the change is on its way at once."))
    return "\n".join([*out, "</svg>"]) + "\n"


if __name__ == "__main__":
    for name, svg in (("speed-lan.svg", speed()), ("how-it-waits.svg", waits())):
        (OUT / name).write_text(svg, encoding="utf-8")
        print(OUT / name)
