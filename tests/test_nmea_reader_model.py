"""nmea_reader, unmodified, fed by a GNSS receiver the test describes: a fix, a move over a
kilometre, the fix lost and coming back, in both hemispheres, on the test's clock. What it prints
is read as console lines and compared, in units, with where the receiver is."""

from pathlib import Path

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.console import Console, ConsoleLine
from esp32tl.interfaces.gnss import Gnss
from esp32tl.units import (
    EAST,
    NORTH,
    Position,
    about,
    km,
    km_h,
    m,
    minutes,
    ms,
    seconds,
)

pytestmark = pytest.mark.app_path("../firmware/nmea_reader")

WARSAW = Position(52.229677, 21.012233)
BUENOS_AIRES = Position(-34.6037, -58.3816)

# What nmea_reader prints for a fix: "fix acquired lat=… lon=…" for the first, "fix lat=… lon=…"
# for every later one (validation-firmware-user.md).
FIRST_FIX = r"^fix acquired lat=(?P<lat>\S+) lon=(?P<lon>\S+)$"
FIX = r"^fix lat=(?P<lat>\S+) lon=(?P<lon>\S+)$"


def reported(line: ConsoleLine) -> Position:
    """The position a fix line reports."""
    return Position(float(line["lat"]), float(line["lon"]))


def test_reports_where_the_receiver_is(board: Esp32Sim, gnss: Gnss, console: Console) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()

    first = board.wait_until(console.line(FIRST_FIX), within=seconds(5))

    assert first.text == "fix acquired lat=52.229677 lon=21.012233"
    # The first epoch goes in at 1 s; the driver reads its RMC after 125 ms at 9600 baud.
    assert first.at == about(seconds(1), within=ms(200))
    assert board.link.warnings == []


def test_reports_the_southern_and_western_hemispheres(
    board: Esp32Sim, gnss: Gnss, console: Console
) -> None:
    gnss.fix(at=BUENOS_AIRES)
    board.power_on()

    first = board.wait_until(console.line(FIRST_FIX), within=seconds(5))

    assert first.text == "fix acquired lat=-34.603700 lon=-58.381600"


def test_follows_the_receiver_as_it_moves(board: Esp32Sim, gnss: Gnss, console: Console) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()
    board.wait(seconds(10))

    gnss.move(heading=NORTH, speed=km_h(36))  # 10 m/s
    board.wait(minutes(1) + seconds(40))  # 1 km
    assert gnss.position == about(WARSAW.moved(NORTH, km(1)), within=m(0.001))

    latest = board.wait_until(console.line(FIX), within=seconds(2))
    assert reported(latest).distance_to(WARSAW) == about(km(1), within=m(15))
    # The epoch at 110 s, to the microdegree the firmware prints: 11 cm of latitude.
    assert reported(latest) == about(WARSAW.moved(NORTH, km(1)), within=m(0.2))


def test_reads_a_receiver_of_several_systems(
    board: Esp32Sim, gnss: Gnss, console: Console, tmp_path: Path
) -> None:
    tap = gnss.tap(tmp_path / "gnss.jsonl")
    gnss.fix(at=WARSAW, systems={"gps": 9, "glonass": 0})
    gnss.move(heading=NORTH, speed=km_h(36))  # 10 m/s
    board.power_on()
    board.wait_until(console.line(FIRST_FIX), within=seconds(5))

    board.wait(seconds(3))
    gnss.degrade(systems={"gps": 9, "glonass": 5, "beidou": 7})
    changed_at = board.now
    line = board.wait_until(console.line(FIX), within=seconds(2))
    board.wait(ms(500))  # the rest of the epoch

    # The motion the fix had goes on.
    epoch_at = seconds(round(line.at.seconds))
    assert reported(line) == about(WARSAW.moved(NORTH, m(10) * epoch_at.seconds), within=m(0.2))
    # The four epochs before the change and the one after it: the sum in the GGA, and a GSA for
    # each system, by its ID.
    epochs = [(t, data) for t, way, data in tap.events if way == "in"]
    assert [t < changed_at.ns for t, _ in epochs] == [True] * 4 + [False]
    for t, data in epochs:
        before = t < changed_at.ns
        assert data.startswith(b"$GNRMC,")
        assert (b",1,09,0.90,0.0,M," if before else b",1,21,0.90,0.0,M,") in data
        ids = [gsa.split(b",")[-1][:1] for gsa in data.split(b"$GNGSA,")[1:]]
        assert ids == ([b"1", b"2"] if before else [b"1", b"2", b"4"])
    assert board.link.warnings == []


def test_says_nothing_while_the_receiver_has_no_fix(
    board: Esp32Sim, gnss: Gnss, console: Console
) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()
    board.wait_until(console.line(FIRST_FIX), within=seconds(5))

    gnss.lose_fix()
    lost_at = board.now
    any_fix = console.line("^fix")
    board.wait(seconds(30))

    assert any_fix() is None
    assert console.lines(since=lost_at) == []
    # The receiver went on talking: 30 epochs without a fix.
    assert gnss.receiver().sent >= 31


def test_reports_again_when_the_fix_comes_back(
    board: Esp32Sim, gnss: Gnss, console: Console
) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()
    board.wait(seconds(5))
    gnss.lose_fix()
    board.wait(seconds(20))

    elsewhere = WARSAW.moved(EAST, km(2))
    gnss.fix(at=elsewhere)
    back_at = board.now

    line = board.wait_until(console.line(FIX), within=seconds(5))
    # 25 s is an epoch's instant, and the fix holds from it: that epoch has it. Its RMC is in the
    # FIFO after 70 ms at 9600 baud, but more sentences follow without a pause, so ESP-IDF's driver
    # reads it at the 120th byte, after 125 ms.
    assert back_at == seconds(25)
    assert line.at - back_at == about(ms(125), within=ms(5))
    assert reported(line) == about(elsewhere, within=m(0.2))


def test_hears_nothing_while_the_receiver_is_silent(
    board: Esp32Sim, gnss: Gnss, console: Console
) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()
    board.wait_until(console.line(FIRST_FIX), within=seconds(5))

    gnss.go_silent()
    silent = console.line(FIX)
    board.wait(seconds(10))
    assert silent() is None

    gnss.resume()
    assert board.wait_until(console.line(FIX), within=seconds(2)).text == (
        "fix lat=52.229677 lon=21.012233"
    )


def test_the_receiver_loses_its_power_with_the_board_and_keeps_its_fix(
    board: Esp32Sim, gnss: Gnss, console: Console
) -> None:
    gnss.fix(at=WARSAW)
    board.power_on()
    board.wait_until(console.line(FIRST_FIX), within=seconds(5))
    # between two epochs: the bytes of one still on the line would be dropped, as unrouted_rx
    board.wait(ms(500))
    board.power_off()
    received = board.log.traffic["uart.gnss"].bytes_in
    board.wait(seconds(10))
    assert board.log.traffic["uart.gnss"].bytes_in == received, "no power, no sentences"
    board.power_on()
    # a fresh boot, and the receiver's first epoch after the power came back
    again = board.wait_until(console.line(FIRST_FIX), within=seconds(5))
    assert reported(again) == about(WARSAW, within=m(1))
    assert board.link.warnings == []
