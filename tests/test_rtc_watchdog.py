"""firmware/rtc_watchdog on the classic ESP32: its RTC watchdog armed into deep sleep, and RTC_CNTL
across `board.reset(kind=...)`, as esp32sim models them from mikroverk/esp32sim#491 on (pin
`b6d2b84`), where two ESP32-D0WDQ6 v1.0 boards measured them. A RESET_SYSTEM stage in the sleep
resets nothing, and the timer wakes the chip; a RESET_RTC stage ends the sleep with cause 16, after
which SLEEP_EN and DG_WRAP_PD_EN read 0 and the next boot's sleep is recorded only when it comes;
WDT_PAUSE_IN_SLP holds the watchdog through the sleep. The RTC watchdog's reset returns RTC_CNTL
and the RTC slow-clock counter to their power-on values and keeps RTC slow memory; a panic's keeps
all three. The S3's and the C3's model still resets at a RESET_SYSTEM stage in deep sleep, which
nothing here claims of their silicon. Needs `make firmware` (rtc_watchdog)."""

import re
from dataclasses import dataclass

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.board import DEEPSLEEP_RESET, POWERON_RESET
from esp32tl.interfaces.console import Console
from esp32tl.units import Duration, ms, seconds

pytestmark = pytest.mark.app_path("../firmware/rtc_watchdog")

BOOT = re.compile(
    r"^rtc_watchdog: boot=(\d+) rom=(\d+) wake=(\d+) SLEEP_EN=(\d) DG_WRAP_PD_EN=(\d)"
    r" STORE0=0x([0-9a-f]{8}) rtc=(\d+)$"
)
SLEEPING = re.compile(r"^rtc_watchdog: sleeping (\d+) ms$")
# The ROM's reset reasons (esp_rom/esp32/include/esp32/rom/rtc.h) and esp_sleep_wakeup_cause_t.
SW_CPU_RESET, RTCWDT_RTC_RESET = 12, 16
UNDEFINED, TIMER = 0, 4
# What the firmware writes into RTC_CNTL_STORE0 from its fourth boot on.
MAGIC = 0x5E5510F1
# Stage 0's timeout: 75,000 ticks of the 150 kHz RTC slow clock.
STAGE = seconds(0.5)
# How much shorter than its interval a timer wake can come after the line before the sleep:
# ESP-IDF takes DEEP_SLEEP_TIME_OVERHEAD_US, 400 us at 160 MHz, off the interval
# (`components/esp_hw_support/sleep_modes.c`), as in `tests/test_timer_wake.py`.
SHORT = ms(2)


@dataclass(frozen=True)
class Printed:
    """What one boot printed first, and when the line ended."""

    at: Duration
    number: int
    rom: int
    wake: int
    sleep_bits: tuple[int, int]
    store0: int
    rtc: int


def printed(console: Console) -> list[Printed]:
    return [
        Printed(
            line.at,
            int(m[1]),
            int(m[2]),
            int(m[3]),
            (int(m[4]), int(m[5])),
            int(m[6], 16),
            int(m[7]),
        )
        for line in console.lines(BOOT)
        if (m := line.match) is not None
    ]


def test_the_rtc_watchdog_in_deep_sleep_resets_as_on_the_chip(
    board: Esp32Sim, console: Console
) -> None:
    board.power_on()
    console.expect_exact("rtc_watchdog: waiting", timeout=5)
    boots = printed(console)
    assert [(b.number, b.rom, b.wake) for b in boots] == [
        (1, POWERON_RESET, UNDEFINED),
        # the RESET_SYSTEM stage came 0.5 s into the 1 s sleep and reset nothing
        (2, DEEPSLEEP_RESET, TIMER),
        # the RESET_RTC stage came 0.5 s into the 2 s sleep
        (3, RTCWDT_RTC_RESET, UNDEFINED),
        # WDT_PAUSE_IN_SLP held the same stage through the 1 s sleep
        (4, DEEPSLEEP_RESET, TIMER),
    ]
    # cause 16 returned RTC_CNTL to its power-on values, the two sleep bits with it
    assert boots[2].sleep_bits == (0, 0)
    assert [(b.cause, b.idf_reason) for b in board.boots] == [
        (POWERON_RESET, "ESP_RST_POWERON"),
        (DEEPSLEEP_RESET, "ESP_RST_DEEPSLEEP"),
        (RTCWDT_RTC_RESET, "ESP_RST_WDT"),
        (DEEPSLEEP_RESET, "ESP_RST_DEEPSLEEP"),
    ]

    sleeping = console.lines(SLEEPING)
    assert [int(line[1]) for line in sleeping] == [1000, 2000, 1000]
    woke = [board.boots[i + 1].at - line.at for i, line in enumerate(sleeping)]
    assert woke[0] >= seconds(1) - SHORT and woke[2] >= seconds(1) - SHORT, woke
    # the stage was armed just before the line, which takes a few milliseconds to send
    assert STAGE - seconds(0.1) <= woke[1] <= STAGE + ms(1), woke
    # one sleep in each of the first three boots, each recorded after the line before it: none at
    # the start of the boot after the RTC watchdog's reset
    sleeps = board.sleeps
    assert [(s.boot, s.wakes) for s in sleeps] == [(n, frozenset({"timer"})) for n in (1, 2, 3)]
    for sleep, line in zip(sleeps, sleeping, strict=True):
        assert line.at <= sleep.latest


def test_the_rtc_watchdog_s_reset_returns_the_rtc_registers_to_power_on(
    board: Esp32Sim, console: Console
) -> None:
    board.power_on()
    console.expect_exact("rtc_watchdog: waiting", timeout=5)
    board.reset(kind="panic")
    console.expect_exact("rtc_watchdog: waiting", timeout=2)
    board.reset(kind="rtc_wdt")
    console.expect_exact("rtc_watchdog: waiting", timeout=2)
    boots = printed(console)
    assert [(b.number, b.rom) for b in boots[3:]] == [
        (4, DEEPSLEEP_RESET),
        (5, SW_CPU_RESET),
        # the count in RTC slow memory went on: the RTC watchdog's reset keeps it
        (6, RTCWDT_RTC_RESET),
    ]
    power_on, before, panicked, reset = boots[0], boots[3], boots[4], boots[5]
    assert power_on.store0 != MAGIC
    # the panic's reset kept STORE0 and the slow-clock counter
    assert panicked.store0 == MAGIC
    assert panicked.rtc > before.rtc
    # the RTC watchdog's returned both to power-on
    assert reset.store0 == power_on.store0
    assert reset.rtc < panicked.rtc
