"""The picture ring and hang record of amiga_watchdog (1.8.0)."""

import json

from PIL import Image

from amigent import blackbox


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def test_a_hang_writes_the_last_pictures_and_notes_the_return(monkeypatch, private_config):
    monkeypatch.setattr(blackbox.paths, "FOLDER", private_config)
    monkeypatch.setenv("AMIGENT_POWER_STATE_CMD", "echo on")
    clock = Clock()
    answers = {"up": True}
    told = []

    def grab():
        if not answers["up"]:
            raise OSError("timed out")
        return Image.new("RGB", (1920, 1080), (int(clock.t) % 255, 0, 0))

    dog = blackbox.Watchdog("A1200", grab, every=2, keep=3, silent=10, clock=clock,
                            on_hang=lambda w: told.append(("hang", w)),
                            on_back=lambda w, s: told.append(("back", s)))
    for _ in range(5):
        dog.step()
        clock.t += 2
    assert len(dog.frames) == 3  # only the newest kept
    answers["up"] = False
    for _ in range(4):  # 8 s: not yet a hang
        dog.step()
        clock.t += 2
    assert told == []
    dog.step()
    clock.t += 2
    assert told and told[0][0] == "hang"
    where = told[0][1]
    info = json.loads((where / "info.json").read_text())
    assert info["machine"] == "A1200" and info["error"] == "timed out" and info["power"] == "on"
    assert len(info["pictures"]) == 3 and all((where / p).exists() for p in info["pictures"])
    assert Image.open(where / info["pictures"][-1]).width == blackbox.WIDTH
    dog.step()  # still down: no second record
    assert len(dog.records) == 1
    answers["up"] = True
    clock.t += 30
    dog.step()
    assert told[-1][0] == "back" and told[-1][1] >= 40
    info = json.loads((where / "info.json").read_text())
    assert info["gone_seconds"] >= 40 and info["back"]
    found = blackbox.recorded("A1200")
    assert found and found[0]["folder"] == str(where)


def test_no_power_command_means_no_power_state(monkeypatch):
    monkeypatch.delenv("AMIGENT_POWER_STATE_CMD", raising=False)
    monkeypatch.delenv("AMIGENT_POWER_CMD", raising=False)
    assert blackbox.power_state() == ""


def test_a_failure_before_the_first_answer_is_not_a_hang(private_config, monkeypatch):
    monkeypatch.setattr(blackbox.paths, "FOLDER", private_config)
    clock = Clock()

    def grab():
        raise OSError("refused")

    dog = blackbox.Watchdog("X", grab, silent=2, clock=clock)
    for _ in range(5):
        dog.step()
        clock.t += 5
    assert dog.records == []


def test_the_on_off_power_command_is_never_asked_for_a_state(monkeypatch, tmp_path):
    """A script made for on and off could switch the Amiga off when asked anything else."""
    flag = tmp_path / "called"
    monkeypatch.delenv("AMIGENT_POWER_STATE_CMD", raising=False)
    monkeypatch.setenv("AMIGENT_POWER_CMD", f"touch {flag}")
    assert blackbox.power_state() == "" and not flag.exists()


def test_a_failing_record_does_not_end_the_watch(monkeypatch, private_config):
    monkeypatch.setattr(blackbox.paths, "FOLDER", private_config)
    dog = blackbox.Watchdog("X", lambda: None, every=0.5)

    def broken():
        raise OSError("disk full")

    dog.step = broken
    dog.start()
    import time
    time.sleep(1.2)
    assert dog.running and "disk full" in dog.last_error
    dog.stop()
