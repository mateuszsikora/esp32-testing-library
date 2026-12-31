"""The scenarios of tools/sd_poll, one test each, with every read of its slow blocks 100 ms late,
and Arduino-ESP32's SD library on a slow card: tools/sd_poll/compare.py runs them with two runners,
on the build ESP32TL_SDPOLL_BUILD names. Not part of the suite."""

import json
import os
import re
from collections.abc import Iterable
from pathlib import Path

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.sd_card import SdCard
from esp32tl.interfaces.uart import Uart
from esp32tl.sources.model import Model, Timed
from esp32tl.units import Duration, ms

# Each build: its directory, and the board profile its pins are of. The last two are of the Arduino
# sketch alone, which takes its own directory (`test_arduino`).
DEVKIT = "esp32-devkitc"
BUILDS = {
    "esp32": ("build", DEVKIT),
    "esp32_80": ("build-esp32_80", DEVKIT),
    "esp32s3": ("build-esp32s3", "esp32-s3.toml"),
    "esp32c3": ("build-esp32c3", "esp32-c3.toml"),
    "esp32c6": ("build-esp32c6", "esp32-c6.toml"),
    "esp32_160": ("build-esp32_160", DEVKIT),
    "esp32_240": ("build-esp32_240", DEVKIT),
}
BUILD = os.environ.get("ESP32TL_SDPOLL_BUILD", "esp32")
directory, profile = BUILDS[BUILD]
pytestmark = [
    pytest.mark.app_path(".", build_dir=directory),
    pytest.mark.board_profile(profile)
    if profile == DEVKIT
    else pytest.mark.board_profile(path=profile),
]

DELAY = ms(100)
SLOW = 1000


class Sender(Model):
    """A byte every 7.3 ms from `start` on, and when the firmware echoed each."""

    def __init__(self) -> None:
        self.next: Duration | None = None
        self.sent: list[int] = []
        self.echoed: list[int] = []

    def start(self, at: Duration, count: int) -> None:
        self.next, self.left = at, count

    def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
        self.echoed += [at.ns] * len(data)
        return ()

    def poll(self, now: Duration) -> Iterable[Timed]:
        if self.next is None or now < self.next:
            return ()
        at = self.next
        self.sent.append(at.ns)
        self.left -= 1
        self.next = at + ms(7.3) if self.left else None
        return [(at, b"x")]

    def quiet_until(self) -> Duration | None:
        return self.next

    def latency(self) -> Duration | None:
        return None


def run(board: Esp32Sim, sd_card: SdCard, console: Console, scenario: str) -> dict[str, object]:
    sd_card.insert(sd_card.image(size_mb=32).build())
    slow = sd_card.delay("read", DELAY, blocks=range(SLOW, SLOW + 100))
    board.power_on()
    console.expect_exact("SDPOLL ready", timeout=10)
    console.sendline(scenario)
    console.expect_exact("SDPOLL done", timeout=30)
    said: dict[str, object] = {}
    for line in console.lines(r"^SDPOLL \w+ .*="):
        _, name, *fields = line.text.split()
        said[name] = {k: int(v) for k, v in (f.split("=") for f in fields)}
    said["hits"] = [[h.at.ns, h.blocks.start] for h in slow.hits]
    return said


def keep(said: dict[str, object]) -> None:
    Path(os.environ["ESP32TL_SDPOLL_OUT"]).write_text(json.dumps(said))


def test_alone(board: Esp32Sim, sd_card: SdCard, console: Console) -> None:
    """The scenario ESP32TL_SDPOLL_SCENARIO names, which needs nothing but the card."""
    keep(run(board, sd_card, console, os.environ["ESP32TL_SDPOLL_SCENARIO"]))


@pytest.mark.app_path("arduino", build_dir=f".pio/build/{BUILD}")
def test_arduino(board: Esp32Sim, sd_card: SdCard, console: Console) -> None:
    """Arduino-ESP32's SD library, the operation the scenario names 20 ms late each time."""
    op = os.environ["ESP32TL_SDPOLL_SCENARIO"].split()[1]
    card = sd_card.image(size_mb=32).build()
    sd_card.insert(card)
    slow = sd_card.delay("read" if op == "read" else "write", ms(20)) if op != "plain" else None
    board.power_on()
    console.expect_exact("SDPOLL done", timeout=60)
    said: dict[str, object] = {}
    for line in console.lines(r"^SDPOLL \w+ .*="):
        _, name, *fields = line.text.split()
        said[name] = {k: int(v) for k, v in (f.split("=") for f in fields)}
    said["hits"] = [[h.at.ns, h.blocks.start] for h in slow.hits] if slow else []
    keep(said)


def test_hci(board: Esp32Sim, sd_card: SdCard, console: Console, bt: Bluetooth) -> None:
    keep(run(board, sd_card, console, "hci"))


def test_uart(board: Esp32Sim, sd_card: SdCard, console: Console) -> None:
    sender = Sender()
    uart: Uart = board.uart("gnss")
    uart.model(sender)
    sd_card.insert(sd_card.image(size_mb=32).build())
    slow = sd_card.delay("read", DELAY, blocks=range(SLOW, SLOW + 100))
    board.power_on()
    console.expect_exact("SDPOLL ready", timeout=10)
    console.sendline("uart")
    console.expect_exact("SDPOLL reading", timeout=10)
    sender.start(board.now + ms(2), 50)
    console.expect_exact("SDPOLL done", timeout=30)
    trips = [b - a for a, b in zip(sender.sent, sender.echoed, strict=True)]
    [read] = console.lines(r"^SDPOLL read .*took=")
    took = re.search(r"took=(\d+)", read.text)
    assert took
    keep(
        {
            "read": {"took": int(took[1])},
            "echo": {"n": len(trips), "min": min(trips) // 1000, "max": max(trips) // 1000},
            "trips_ns": trips,
            "hits": [[h.at.ns, h.blocks.start] for h in slow.hits],
        }
    )
