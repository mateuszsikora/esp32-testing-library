"""firmware/timer_wake sleeps twice with a 2 s timer wake: each wake is a boot of its own, after a
DEEPSLEEP_RESET, with the timer as its wake cause and the boot count in RTC memory going on. A run
in which the chip never wakes fails here rather than halting at its end. `board.wait_for_wake`
runs the board through each sleep to that boot, and `board.sleeps` says when each sleep began and
what it armed. The same on the classic ESP32, the ESP32-S3, the ESP32-C3 and the ESP32-C6, each on
its devkit profile, whose deep sleep esp32sim models from mikroverk/esp32sim#487 (#229, G1). Needs
`make firmware` (timer_wake, its builds for the three chips, and hello_world for a boot that is no
wake)."""

from itertools import pairwise

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces import BoardOff, NeverHappened
from esp32tl.interfaces.board import DEEPSLEEP_RESET, POWERON_RESET
from esp32tl.interfaces.console import Console
from esp32tl.units import Duration, ms, seconds

pytestmark = pytest.mark.app_path("../firmware/timer_wake")

BOOT = rb"timer_wake: boot=(\d+) rom=(\d+) wake=(\d+)"
# esp_sleep_wakeup_cause_t in ESP-IDF v5.3: ESP_SLEEP_WAKEUP_UNDEFINED and ESP_SLEEP_WAKEUP_TIMER
UNDEFINED, TIMER = 0, 4
SLEEP = seconds(2)
# From a boot's start to its sleep's: the boot of the image and app_main, 45 ms on the pin on the
# classic chip.
BOOT_TIME = seconds(0.1)
# Each chip and its devkit profile; the classic chip's is the default.
CHIPS = [
    ("esp32", None),
    ("esp32s3", "esp32-s3-devkitc"),
    ("esp32c3", "esp32-c3-devkitm"),
    ("esp32c6", "esp32-c6-devkitc"),
]


def boot(console: Console) -> tuple[int, int, int]:
    number, rom, wake = console.expect(BOOT, timeout=SLEEP + BOOT_TIME).groups()
    return int(number), int(rom), int(wake)


# The most two slice boundaries are apart while the chip runs: a millisecond, and the few bus cycles
# by which `run` can return past the slice's end at a CPU clock below 240 MHz (protocol 6.1); 13 ns
# on CI's ESP-IDF v5.3.6 image. 1 us is room for that.
SLICE = ms(1) + Duration(1_000)
# How much shorter than the interval it printed the wake can come after the sleep's `latest`:
# ESP-IDF counts the interval from `esp_deep_sleep_start()`, less DEEP_SLEEP_TIME_OVERHEAD_US,
# 400 us at 160 MHz (`components/esp_hw_support/sleep_modes.c`), and the sleep begins up to the
# 1 ms between two slice boundaries before `latest`; the RTC's slow clock running late
# (`tests/test_deep_sleep.py`) only makes the wake later. Measured with ESP-IDF v5.5.5: 0.46 and
# 0.54 ms short.
SHORT = ms(2)
# From the line the firmware prints before it sleeps to the sleep's `latest`: the rest of
# `esp_deep_sleep_start()`'s work, then up to the 1 ms to the next slice boundary. Measured with
# ESP-IDF v5.5.5: 0.2 and 0.6 ms.
TO_SLEEP = ms(2)


def on_chip(chip: str, profile: str | None) -> type:
    """The tests of `firmware/timer_wake` on `chip`, with its devkit profile and the image built
    for it."""
    # the classic chip's image and profile are the module's and the plugin's defaults
    marks = []
    if profile is not None:
        marks = [
            pytest.mark.board_profile(profile),
            pytest.mark.app_path("../firmware/timer_wake", build_dir=f"build-{chip}"),
        ]

    class Tests:
        def test_a_timer_wake_boots_the_chip_again_after_its_sleep(
            self, board: Esp32Sim, console: Console
        ) -> None:
            board.power_on()
            assert boot(console) == (1, POWERON_RESET, UNDEFINED)
            assert boot(console) == (2, DEEPSLEEP_RESET, TIMER)
            assert boot(console) == (3, DEEPSLEEP_RESET, TIMER)
            console.expect("timer_wake: done", timeout=1)

            boots = board.boots
            assert [b.cause for b in boots] == [POWERON_RESET, DEEPSLEEP_RESET, DEEPSLEEP_RESET]
            for before, after in pairwise(boots):
                assert SLEEP <= after.at - before.at <= SLEEP + BOOT_TIME

        def test_wait_for_wake_runs_the_board_through_its_sleep_to_the_wake(
            self, board: Esp32Sim, console: Console
        ) -> None:
            board.power_on()
            assert boot(console) == (1, POWERON_RESET, UNDEFINED)
            console.expect_exact("timer_wake: sleeping 2000 ms", timeout=1)
            turns = board.link.turns
            wake = board.wait_for_wake(within=SLEEP + BOOT_TIME)
            assert wake == board.boot and (wake.number, wake.cause) == (2, DEEPSLEEP_RESET)
            assert wake.reason == "DEEPSLEEP_RESET"
            assert SLEEP <= wake.at - board.boots[0].at <= SLEEP + BOOT_TIME
            # The clock stands at the turn the reset brought, at most 1 ms after it, and the
            # sleep took no turn of its own: wait_until would have looked 20 times.
            assert wake.at <= board.now <= wake.at + ms(1)
            assert board.link.turns - turns <= 2
            # What the firmware prints after the wake is still to come.
            assert boot(console) == (2, DEEPSLEEP_RESET, TIMER)
            console.expect_exact("timer_wake: sleeping 2000 ms", timeout=1)
            assert board.wait_for_wake(within=SLEEP + BOOT_TIME).number == 3
            assert boot(console) == (3, DEEPSLEEP_RESET, TIMER)

        def test_a_boot_that_sleeps_keeps_its_uptime_zero_through_the_wake(
            self, board: Esp32Sim, console: Console
        ) -> None:
            board.power_on()
            assert boot(console) == (1, POWERON_RESET, UNDEFINED)
            console.expect_exact("timer_wake: sleeping 2000 ms", timeout=1)
            first = board.boot
            zero = board.uptime_zero(first)
            assert zero is not None
            if chip == "esp32":
                # the classic chip's LACT, started by the application some tens of milliseconds
                # into the boot
                assert first.at < zero.earliest <= zero.latest <= zero.earliest + ms(1)
            else:
                # SYSTIMER, which counts from the reset, read to within a 16 MHz tick; esp32sim
                # keeps it counting through the sleep, which leaves the zero where it was
                assert zero.earliest <= first.at <= zero.latest < zero.earliest + Duration(63)
            wake = board.wait_for_wake(within=SLEEP + BOOT_TIME)
            # The zero still dates every stamp the boot took, in a record read now and through
            # the lookup: on the classic chip the sleep stopped the counter before the wake's
            # reset.
            assert board.boots[0].uptime_zero == zero == board.uptime_zero(first)
            assert boot(console) == (2, DEEPSLEEP_RESET, TIMER)
            console.expect_exact("timer_wake: sleeping 2000 ms", timeout=1)
            woken = board.uptime_zero(wake)
            assert woken is not None
            if chip == "esp32":
                assert wake.at < woken.earliest <= woken.latest <= woken.earliest + ms(1)
            else:
                assert woken.earliest <= wake.at <= woken.latest < woken.earliest + Duration(63)
            assert [b.uptime_zero for b in board.boots] == [zero, woken]

        def test_wait_for_wake_raises_never_happened_for_a_board_that_does_not_sleep(
            self, board: Esp32Sim, console: Console
        ) -> None:
            board.power_on()
            # Two sleeps, two wakes; the third boot returns from app_main.
            for _ in range(2):
                board.wait_for_wake(within=SLEEP + BOOT_TIME)
            console.expect("timer_wake: done", timeout=1)
            start = board.now
            with pytest.raises(NeverHappened) as raised:
                board.wait_for_wake(within=seconds(5))
            assert str(raised.value) == (
                f"a wake from deep sleep did not happen within 5 s: waited from {start} to"
                f" {start + seconds(5)} of the board's time"
            )
            assert board.now == start + seconds(5) and len(board.boots) == 3

        def test_each_sleep_is_recorded_with_the_timer_it_armed_and_the_wake_comes_at_its_interval(
            self, board: Esp32Sim, console: Console
        ) -> None:
            board.power_on()
            boots, sleeps = board.boots, board.sleeps
            first = board.next_sleep()
            assert repr(first) == "the next deep sleep"
            line = board.wait_until(
                console.line(r"^timer_wake: sleeping (\d+) ms$"), within=seconds(1)
            )
            interval = ms(int(line[1]))
            asleep = board.wait_until(first, within=TO_SLEEP)
            assert asleep == board.sleeps[0] and asleep.boot == 1
            assert asleep.wakes == {"timer"}
            # between two slice boundaries, the second after the line that came before it
            assert asleep.earliest <= asleep.latest <= asleep.earliest + SLICE
            assert line.at <= asleep.latest
            # the condition looks at sleeps after its call only, and returns the same one again
            assert first() == asleep
            second = board.next_sleep()
            assert second() is None
            console.expect("timer_wake: done", timeout=2 * (SLEEP + BOOT_TIME))
            assert second() == board.sleeps[1]

            # the third boot returns from app_main: two sleeps, one in each of the first two boots
            assert [s.boot for s in sleeps] == [1, 2]
            for sleep in sleeps:
                assert sleep.wakes == {"timer"}
                wake = boots[sleep.boot]
                assert wake.cause == DEEPSLEEP_RESET
                assert interval - SHORT <= wake.at - sleep.latest <= interval + ms(1)

    for mark in marks:
        mark(Tests)
    Tests.__name__ = Tests.__qualname__ = f"TestOn{chip.upper()}"
    return Tests


TestOnESP32, TestOnESP32S3, TestOnESP32C3, TestOnESP32C6 = (
    on_chip(chip, profile) for chip, profile in CHIPS
)


def test_wait_for_wake_needs_a_board_that_is_on(board: Esp32Sim) -> None:
    with pytest.raises(BoardOff, match=r"call board.power_on\(\) first"):
        board.wait_for_wake(within=SLEEP)
    board.power_on()
    with pytest.raises(TypeError, match=r"board.wait_for_wake: within takes a Duration"):
        board.wait_for_wake(within=2)  # type: ignore[arg-type]
    board.power_off()
    with pytest.raises(BoardOff, match=r"waits for a board that is on"):
        board.wait_for_wake(within=SLEEP)


@pytest.mark.app_path("../firmware/hello_world")
def test_wait_for_wake_fails_on_a_boot_that_is_no_wake(board: Esp32Sim) -> None:
    # hello_world restarts with esp_restart() 10 s after it boots.
    board.power_on()
    with pytest.raises(AssertionError) as raised:
        board.wait_for_wake(within=seconds(15))
    restart = board.boot
    assert (restart.number, restart.reason) == (2, "SW_CPU_RESET")
    assert str(raised.value) == (
        f"board.wait_for_wake: boot 2 at {restart.at} is SW_CPU_RESET (reset cause 12), not a"
        " wake from deep sleep (DEEPSLEEP_RESET)"
    )
    # The run's log says it too, as a step of the test.
    assert "a wake from deep sleep: boot 2 is SW_CPU_RESET, not a wake" in board.report(run=True)
