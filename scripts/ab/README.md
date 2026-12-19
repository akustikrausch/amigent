# A/B measurement of remote desktop clients

These tools measure any remote desktop client for the Amiga the same way: by the
pixels it shows on the PC. The Amiga runs a known picture, the PC reads the
client's window and injects input, and the analysis compares runs. Nothing in it
depends on how a client works inside.

| file | runs on | what |
|---|---|---|
| `abscene.c` | Amiga | a window with a tick counter, a response block, a colour patch and a scene |
| `abcap.cs` | Windows | finds abscene on the PC screen, captures it, injects keys or mouse moves |
| `ab_analyze.py` | PC | figures and a table from the captures and abscene's logs |

Build: `build_abscene.sh` (vbcc cross compiler in `/opt/vbcc`, NDK 3.2 headers in
`/opt/ndk-dl/Include_H`) and `build_abcap.sh` (the C# compiler that comes with
Windows). Neither binary is committed.

## What is measured

| figure | how |
|---|---|
| updates/s, gap median/p95/max | changes of the tick counter the client shows; abscene ticks 50 times a second |
| ticks not shown | counter steps of more than one |
| key latency | from the injected key to the first capture with the new press count and colour |
| drag latency, drop | from each injected move to the window strip at that place; from release to the final place |
| colour | the 16 patches against their exact 24-bit values, at start and end |
| traffic | the PC's network adapter, all of it |
| Amiga ticks late, idle CPU taken | abscene's log: ticks drawn late, and a meter at priority -5 against a run with no client |

Limits: a capture is what Windows composes, so every time is known to one display
refresh (about 16.7 ms at 60 Hz). Latency is the whole way round: client, network
both ways, Amiga, display. How old a shown picture is cannot be told without one
clock on both sides. Traffic includes whatever else the PC sends.

## Check on the PC alone (synthetic)

    scripts/ab/abcap.exe selftest --out selftest.csv
    python3 scripts/ab/ab_analyze.py scripts/ab/selftest.csv

A small window draws what abscene draws, without focus and without injected
input, and is measured like a client. It checks capture, decoding and analysis.
`tests/test_ab_analyze.py` checks the analysis on made-up captures. Neither says
anything about an Amiga.

## The real comparison (hardware)

Same Amiga, same screen mode, same WiFi, same PC, client windows at 1:1 scale
(no browser zoom, no scaling in the client). Modes: 1366×768 in 32 bit, then in
24 bit.

1. Copy `abscene` to the Amiga, for example `RAM:abscene`.
2. Baseline without any client: `abscene SCENE text SECONDS 60 LOG RAM:base-text.log`
   (and the same for every scene). Nothing connected to the screen meanwhile.
3. For each client (Amigent 1.8.0, the Amigent 1.8.1 candidate, the other client):
   - start the client, show the Amiga 1:1, bring its window to the front;
   - start abscene with the scene, for example
     `abscene SCENE text SECONDS 70 LEFT 300 TOP 150 LOG RAM:amigent181-text-1.log`;
   - on the PC: `abcap.exe locate` (must find the strip), then
     `abcap.exe run --window "<title part>" --scene text --seconds 60 --keys 300-700 --out amigent181-text-1.csv`;
   - fetch the log next to the CSV with the same name.
4. Scenes and PC input:

   | scene | abscene | abcap |
   |---|---|---|
   | static | `SCENE static` (1 tick/s) | `--keys 300-700` |
   | text | `SCENE text` | `--keys 300-700` |
   | high | `SCENE high` | `--keys 300-700` |
   | pointer | `SCENE pointer` | `--circle <x>,<y>` on the client's picture of the window body |
   | drag | `SCENE drag` | `--drag <x>,<y>,200` on the client's picture of the title bar |

5. 3 to 5 runs each, client order alternating (A B C, C B A, ...).
6. `python3 scripts/ab/ab_analyze.py *.csv --baseline base-text.log` per scene.

By hand: starting and placing each client, bringing it to the front, starting
abscene on the Amiga (or through the Amigent command line, which costs a moment of
CPU before the run). abcap only injects while the named window is in front and
notes when it was not.

Time: about 70 s a run plus a minute to switch; 5 scenes × 3 clients × 3 runs plus
baselines is about two and a half hours per screen mode. A short set (text, high
and drag, 3 runs) takes about an hour.

Figures from these runs are marked "hardware" in the table; selftest and test
figures are "synthetic".
