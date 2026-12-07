"""amigentd's turns (HANDS, opcode 58), built for the PC with gcc (1.8.0).

The part between "/* ---- turns (1.8.0)" and "/* ---- notice queue" is plain C;
a small driver runs a script of steps against it and prints each answer.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef long LONG; typedef unsigned long ULONG; typedef unsigned char UBYTE; typedef short BOOL;
typedef unsigned short UWORD;
#define TRUE 1
#define FALSE 0
"""

MAIN = r"""
/* Steps, each one argument, fields split by ':':
 *   take:name:kind:prio:secs:flags:now[:why]   check:name:kind:now
 *   give:name:now   end   leave:name   off:0|1   person:ms   presence:ms */
int main(int argc, char **argv)
{
    int i;
    char msg[300], buf[400], *f[9];

    for (i = 1; i < argc; i++) {
        int n = 0;
        char *p;
        LONG r = 0;

        strcpy(buf, argv[i]);
        for (p = strtok(buf, ":"); p && n < 9; p = strtok(NULL, ":"))
            f[n++] = p;
        msg[0] = 0;
        if (!strcmp(f[0], "take"))
            r = turn_take(f[1], (UBYTE)f[2][0], (UBYTE)atoi(f[3]), (ULONG)atol(f[4]), (UWORD)atoi(f[5]),
                          n > 7 ? f[7] : "", (ULONG)atol(f[6]), msg, sizeof(msg));
        else if (!strcmp(f[0], "check"))
            r = turn_check(f[1], (UBYTE)(f[2][0] == '-' ? 0 : f[2][0]), (ULONG)atol(f[3]), msg, sizeof(msg));
        else if (!strcmp(f[0], "give"))
            r = turn_give(f[1], (ULONG)atol(f[2]));
        else if (!strcmp(f[0], "end"))
            r = turn_end();
        else if (!strcmp(f[0], "leave"))
            turn_leave(f[1]);
        else if (!strcmp(f[0], "off"))
            hands_off = (BOOL)atoi(f[1]);
        else if (!strcmp(f[0], "person"))
            person_ms = (ULONG)atol(f[1]);
        else if (!strcmp(f[0], "presence"))
            presence_ms = (ULONG)atol(f[1]);
        else if (!strcmp(f[0], "place")) {
            printf("%ld\n", (long)turn_place(f[1]));
            continue;
        }
        printf("%ld|%s\n", (long)r, msg);
    }
    return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- turns (1.8.0)"):code.index("/* ---- notice queue")]
    folder = tmp_path_factory.mktemp("turns")
    src = folder / "turns.c"
    src.write_text(PRELUDE + part + MAIN, encoding="latin-1")
    exe = folder / "turns"
    done = subprocess.run(["gcc", "-std=c89", "-Wall", "-Werror", "-Wno-unused-function", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run(exe, *steps):
    done = subprocess.run([str(exe), *steps], capture_output=True, text=True, encoding="latin-1")
    assert done.returncode == 0
    return [line.split("|", 1) if "|" in line else [line, ""] for line in done.stdout.splitlines()]


def test_nobody_holding_means_everybody_may_act(harness):
    out = run(harness, "check:Claude:A:1000", "check::-:1000", "check:Viewer:P:1000")
    assert [r for r, _ in out] == ["0", "0", "0"]


def test_a_turn_keeps_the_others_off_and_says_who_and_why(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000:installing WHDLoad",
              "check:Claude:A:2000", "check:Codex:A:2000", "check::-:2000", "check:Anna:P:2000")
    assert out[0] == ["0", ""]
    assert out[1][0] == "0"
    assert out[2][0] == "3"
    assert out[2][1].startswith("busy: Claude has this Amiga for 59 s more (priority 50): installing WHDLoad")
    assert out[2][1].endswith("Ask for a turn to wait in line")
    assert out[3][0] == "3"  # an old client without a name waits too
    assert out[4][0] == "0"  # a person always may


def test_a_turn_runs_out_by_itself(harness):
    out = run(harness, "take:Claude:A:50:10:0:1000", "check:Codex:A:10999", "check:Codex:A:11000")
    assert [r for r, _ in out[1:]] == ["3", "0"]


def test_the_line_goes_by_priority_then_by_waiting_time(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000",
              "take:Codex:A:20:60:1:2000", "take:Gemini:A:20:60:1:3000", "take:Raytracer:S:80:60:1:4000",
              "place:Raytracer", "place:Codex", "place:Gemini")
    assert [r for r, _ in out[1:4]] == ["3", "3", "3"]
    assert out[1][1].endswith("You are #1 in line")
    assert out[3][1].endswith("You are #1 in line")  # priority 80 goes before both
    assert [r for r, _ in out[4:]] == ["1", "2", "3"]


def test_when_the_turn_ends_the_first_in_line_comes_next(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000", "take:Codex:A:20:60:1:2000",
              "give:Claude:3000", "check:Gemini:A:3100", "take:Gemini:A:20:60:0:3100",
              "take:Codex:A:20:60:1:3200", "check:Gemini:A:3300")
    assert out[2][0] == "1"
    assert out[3] == ["3", "busy: Codex is next in line. Ask for a turn to wait in line"]
    assert out[4][0] == "3"
    assert out[5] == ["0", ""]
    assert out[6][0] == "3"


def test_a_place_in_line_goes_when_its_owner_stops_asking(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000", "take:Codex:A:20:60:1:2000",
              "give:Claude:3000", "check:Gemini:A:21999", "check:Gemini:A:22001")
    assert [r for r, _ in out[3:]] == ["3", "0"]


def test_a_higher_priority_takes_over_and_the_other_is_told_once(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000",
              "take:Codex:A:50:60:2:2000",  # same priority: no takeover
              "take:Backup:S:90:60:2:3000:nightly backup",
              "check:Claude:A:8000", "check:Claude:A:9000")
    assert out[1][0] == "3"
    assert out[2] == ["0", "took over from Claude"]
    assert out[3][1].startswith("taken: Backup took over this Amiga 5 s ago (nightly backup). busy: Backup has")
    assert out[4][1].startswith("busy: Backup has")


def test_hands_off_stops_every_agent_but_not_a_person(harness):
    out = run(harness, "off:1", "check:Claude:A:1000", "check::-:1000", "check:Anna:P:1000",
              "take:Claude:A:50:60:0:1000", "check:Claude:A:1000", "off:0", "check:Claude:A:1000")
    assert out[1][0] == "3" and out[1][1].startswith("handsoff:")
    assert out[2][0] == "3"
    assert out[3][0] == "0"
    assert out[5][0] == "3"  # even with a turn
    assert out[7][0] == "0"


def test_the_person_at_the_amiga_holds_named_agents_back_for_a_moment(harness):
    out = run(harness, "person:10000", "check:Claude:A:11000", "check::-:11000", "check:Claude:A:13000",
              "presence:0", "check:Claude:A:11000")
    assert out[1] == ["3", "person: someone is using the Amiga's mouse or keyboard; try again in 2 s"]
    assert out[2][0] == "0"  # old clients never learnt to wait for that
    assert out[3][0] == "0"
    assert out[5][0] == "0"


def test_a_person_taking_a_turn_gets_the_top_priority_and_agents_at_most_99(harness):
    out = run(harness, "take:Claude:A:255:60:0:1000", "take:Anna:P:0:60:2:2000", "take:Codex:A:250:60:2:3000")
    assert out[0][0] == "0"
    assert out[1] == ["0", "took over from Claude"]
    assert out[2][0] == "3"  # 99 is not more than a person's 100


def test_turn_lengths_are_capped_and_zero_means_the_default(harness):
    out = run(harness, "take:Claude:A:50:0:0:0", "check:Codex:A:299999", "check:Codex:A:300000",
              "take:Claude:A:50:99999:0:400000", "check:Codex:A:3999999", "check:Codex:A:4000000")
    assert [r for r, _ in out[1:3]] == ["3", "0"]
    assert [r for r, _ in out[4:]] == ["3", "0"]


def test_names_with_tabs_cannot_break_the_answer_lines(harness):
    out = run(harness, "take:Cla\tude:A:50:60:0:1000:a\twhy", "check:Codex:A:1000")
    assert "\t" not in out[1][1]
    assert out[1][1].startswith("busy: Cla ude has")


def test_end_frees_the_amiga_from_whoever_has_it(harness):
    out = run(harness, "take:Claude:A:50:60:0:1000", "end", "check:Codex:A:1100", "end")
    assert [r for r, _ in out] == ["0", "1", "0", "0"]
